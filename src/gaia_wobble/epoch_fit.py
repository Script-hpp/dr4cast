"""Exploratory: look for an orbit in DR4 epoch astrometry. Not part of the bet; lists, manifest and evaluation are not affected.

Steps for one star:
  1. read the along-scan positions (`read_epoch`), one value per field-of-view transit (weighted mean of the CCD values),
  2. remove the single-star motion: position, proper motion, parallax (`fit_single`),
  3. search the rest for a periodic signal: a Keplerian orbit, linear in the Thiele-Innes constants, on a grid of period,
     eccentricity and periastron time, then refined (`fit_orbit`). The single-star terms are fitted together with the orbit.

Model (Gaia convention, scan position angle theta from north through east):
  w = (dalpha* + y) sin(theta) + (ddelta + x) cos(theta) + parallax * f_AL,   x = A X + F Y,  y = B X + G Y.

    python -m gaia_wobble.epoch_fit [file.xml]       # default: ESA pre-release sample, data/raw/dr4_prerelease/
"""
import json
import sys
from dataclasses import dataclass

import numpy as np
from astropy.io.votable import parse_single_table
from scipy.optimize import least_squares
from scipy.stats import f as f_dist

from .paths import PREDICTIONS, RAW

SAMPLE = RAW / "dr4_prerelease" / "GAIA_DR4_PRERELEASE_EPOCH_ASTROMETRY_RAW.xml"
T_REF_YR = 7.5            # years since J2010.0, middle of the DR4 time span (reference time for positions and periastron)
P_MIN, P_MAX = 20.0, 4000.0  # days
CLIP = 5.0                # transits further than this many robust sigma from the single-star or orbit fit are dropped


@dataclass
class Series:
    source_id: int
    t: np.ndarray        # days since the reference time
    theta: np.ndarray    # rad
    plx_factor: np.ndarray
    w: np.ndarray        # mas
    sigma: np.ndarray    # mas
    g_mag: float


def read_epoch(path=SAMPLE) -> dict[int, Series]:
    """Per source: one along-scan value per transit, from the CCD values that AGIS used."""
    a = parse_single_table(str(path)).to_table()
    out = {}
    for sid in np.unique(np.asarray(a["source_id"])):
        rows = a[np.asarray(a["source_id"]) == sid]
        t, theta, pf, w, s = [], [], [], [], []
        for r in rows:
            val = np.ma.filled(np.ma.asarray(r["centroid_pos_al"], float), np.nan)
            err = np.ma.filled(np.ma.asarray(r["centroid_pos_error_al"], float), np.nan)
            use = np.ma.filled(np.ma.asarray(r["used_by_agis_al"], bool), False)
            n = min(len(val), len(err), len(use))
            ok = use[:n] & np.isfinite(val[:n]) & np.isfinite(err[:n]) & (err[:n] > 0)
            if ok.sum() < 3:
                continue
            k = 1 / err[:n][ok] ** 2
            mean = np.sum(k * val[:n][ok]) / k.sum()
            # error of the mean, widened if the CCD values scatter more than their errors say
            chi2 = np.sum(k * (val[:n][ok] - mean) ** 2) / (ok.sum() - 1)
            times = np.ma.filled(np.ma.asarray(r["obs_time_tcb"], float), np.nan)[:n][ok]
            angles = np.ma.filled(np.ma.asarray(r["scan_pos_angle"], float), np.nan)[:n][ok]
            t.append((np.mean(times) / 1e9 / 86400.0) - T_REF_YR * 365.25)
            theta.append(np.radians(angles[0]))
            pf.append(float(r["parallax_factor_al"]))
            w.append(mean)
            s.append(np.sqrt(max(chi2, 1.0) / k.sum()))
        order = np.argsort(t)
        arr = [np.asarray(v, float)[order] for v in (t, theta, pf, w, s)]
        out[int(sid)] = Series(int(sid), arr[0], arr[1], arr[2], arr[3], arr[4], float(np.ma.median(rows["g_mag"])))
    return out


# ---------------------------------------------------------------- linear algebra

def single_design(s: Series) -> np.ndarray:
    """Columns: dalpha*, ddelta, parallax, pm_alpha*, pm_delta (per year)."""
    sn, cs, yr = np.sin(s.theta), np.cos(s.theta), s.t / 365.25
    return np.column_stack([sn, cs, s.plx_factor, yr * sn, yr * cs])


def solve(X: np.ndarray, w: np.ndarray, sigma: np.ndarray) -> tuple[np.ndarray, np.ndarray, float]:
    beta = np.linalg.lstsq(X / sigma[:, None], w / sigma, rcond=None)[0]
    res = w - X @ beta
    return beta, res, float(np.sum((res / sigma) ** 2))


def jitter(X: np.ndarray, w: np.ndarray, sigma: np.ndarray) -> float:
    """Extra noise (mas) that brings the reduced chi2 of a linear fit to 1; 0 if it is already below."""
    dof = len(w) - X.shape[1]
    red = lambda j: solve(X, w, np.hypot(sigma, j))[2] / dof
    if red(0.0) <= 1:
        return 0.0
    lo, hi = 0.0, 1.0
    while red(hi) > 1:
        hi *= 2
    for _ in range(50):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if red(mid) > 1 else (lo, mid)
    return hi


def fit_single(s: Series) -> dict:
    X = single_design(s)
    beta, res, chi2 = solve(X, s.w, s.sigma)
    dof = len(s.w) - X.shape[1]
    return {"beta": beta, "residuals": res, "chi2_red": chi2 / dof, "jitter_mas": jitter(X, s.w, s.sigma),
            "rms_mas": float(np.std(res))}


# ---------------------------------------------------------------- orbit

def kepler(M: np.ndarray, e) -> np.ndarray:
    """Eccentric anomaly (Newton iteration); `e` may broadcast against `M`."""
    M = np.mod(M, 2 * np.pi)
    E = np.where(np.asarray(e) > 0.8, np.pi, M)
    for _ in range(30):
        E = E - (E - e * np.sin(E) - M) / (1 - e * np.cos(E))
    return E


def orbit_design(s: Series, period: float, e: float, phase: float) -> np.ndarray:
    """Single-star columns plus the four Thiele-Innes columns B, G (east) and A, F (north). `phase`: periastron, in periods."""
    E = kepler(2 * np.pi * (s.t / period - phase), e)
    X, Y = np.cos(E) - e, np.sqrt(1 - e**2) * np.sin(E)
    sn, cs = np.sin(s.theta), np.cos(s.theta)
    return np.column_stack([single_design(s), X * sn, Y * sn, X * cs, Y * cs])


def grid_search(s: Series, sigma: np.ndarray) -> tuple[float, float, float, float]:
    """Best (period, e, phase, chi2) on a grid. Frequency steps resolve a tenth of a cycle over the time span."""
    span = s.t.max() - s.t.min()
    freqs = np.arange(1 / P_MAX, 1 / P_MIN, 0.1 / span)
    e_grid = np.array([0.0, 0.2, 0.4, 0.6, 0.8])
    phases = np.arange(16) / 16
    base = single_design(s) / sigma[:, None]
    Q = np.linalg.qr(base)[0]
    y = s.w / sigma
    y = y - Q @ (Q.T @ y)                      # residuals of the single-star fit
    sn, cs = np.sin(s.theta) / sigma, np.cos(s.theta) / sigma
    ee, pp = (a.ravel() for a in np.meshgrid(e_grid, phases, indexing="ij"))
    best = (np.nan, 0.0, 0.0, np.inf)
    for f in freqs:
        E = kepler(2 * np.pi * (s.t[None, :] * f - pp[:, None]), ee[:, None])
        X = np.cos(E) - ee[:, None]
        Y = np.sqrt(1 - ee[:, None] ** 2) * np.sin(E)
        D = np.stack([X * sn, Y * sn, X * cs, Y * cs], axis=2)       # (combos, n, 4)
        D = D - np.einsum("nk,mk,cmj->cnj", Q, Q, D, optimize=True)  # project out the single-star terms
        G = np.einsum("cni,cnj->cij", D, D) + 1e-12 * np.eye(4)
        b = np.einsum("cni,n->ci", D, y)
        gain = np.einsum("ci,ci->c", b, np.linalg.solve(G, b[..., None])[..., 0])
        i = int(np.argmax(gain))
        chi2 = float(y @ y - gain[i])
        if chi2 < best[3]:
            best = (1 / f, float(ee[i]), float(pp[i]), chi2)
    return best


def campbell(A: float, B: float, F: float, G: float) -> tuple[float, float]:
    """Photocentre semi-major axis a0 (mas) and inclination (deg) from the Thiele-Innes constants."""
    u = (A**2 + B**2 + F**2 + G**2) / 2
    v = A * G - B * F
    a0 = np.sqrt(u + np.sqrt(max(u**2 - v**2, 0)))
    return float(a0), float(np.degrees(np.arccos(np.clip(v / a0**2, -1, 1))))


def fit_orbit(s: Series) -> dict:
    single = fit_single(s)
    med = np.median(single["residuals"])
    mad = 1.4826 * np.median(np.abs(single["residuals"] - med))
    keep = np.abs(single["residuals"] - med) < CLIP * max(mad, np.median(s.sigma))  # gross outliers only
    q = Series(s.source_id, s.t[keep], s.theta[keep], s.plx_factor[keep], s.w[keep], s.sigma[keep], s.g_mag)
    # noise floor: typical CCD-level errors understate the transit-to-transit scatter; 0.05 mas keeps weights sane
    sigma = np.hypot(q.sigma, 0.05)
    period, e, phase, _ = grid_search(q, sigma)

    def resid(p, j=sigma):
        X = orbit_design(q, p[0], p[1], p[2])
        return solve(X, q.w, j)[1] / j

    r = least_squares(resid, [period, e, phase], bounds=([P_MIN, 0.0, phase - 1], [P_MAX * 1.2, 0.95, phase + 1]),
                      x_scale=[period * 0.02, 0.05, 0.05])
    period, e, phase = r.x
    X = orbit_design(q, period, e, phase)
    extra = jitter(X, q.w, q.sigma)
    sig = np.hypot(q.sigma, max(extra, 1e-6))
    beta, res, chi2 = solve(X, q.w, sig)
    chi2_single = solve(single_design(q), q.w, sig)[2]
    dof = len(q.w) - 12                                   # 5 single-star + 4 linear orbit + 3 nonlinear
    F = max((chi2_single - chi2) / 7, 0) / (chi2 / dof)   # 7 extra parameters
    a0, inc = campbell(A=beta[7], B=beta[5], F=beta[8], G=beta[6])  # columns 5..8 are B, G, A, F
    return {"n_transits": int(len(q.w)), "n_dropped": int((~keep).sum()), "period_d": float(period), "eccentricity": float(e),
            "a0_mas": a0, "inclination_deg": inc, "parallax_mas": float(beta[2]),
            "rms_single_mas": float(np.std(solve(single_design(q), q.w, sig)[1])), "rms_orbit_mas": float(np.std(res)),
            "jitter_orbit_mas": float(extra), "jitter_single_mas": float(single["jitter_mas"]), "F": float(F),
            "p_value_naive": float(f_dist.sf(F, 7, dof)),  # ignores the search over periods, so it is optimistic
            "period_over_span": float(period / (q.t.max() - q.t.min()))}


def main(path=SAMPLE) -> list[dict]:
    rows = []
    for sid, s in read_epoch(path).items():
        r = {"source_id": sid, "g_mag": round(s.g_mag, 2), **fit_orbit(s)}
        rows.append(r)
        print(f"{sid:>20d} G {r['g_mag']:5.1f} n {r['n_transits']:3d} | rms {r['rms_single_mas']:7.3f} -> {r['rms_orbit_mas']:6.3f} mas | "
              f"P {r['period_d']:8.1f} d  e {r['eccentricity']:.2f}  a0 {r['a0_mas']:7.3f} mas  plx {r['parallax_mas']:7.3f} | "
              f"F {r['F']:8.1f}", flush=True)
    out = PREDICTIONS / "epoch_fit"
    out.mkdir(parents=True, exist_ok=True)
    (out / "fits.json").write_text(json.dumps(rows, indent=1) + "\n")
    return rows


if __name__ == "__main__":
    main(*sys.argv[1:2])
