import numpy as np

from gaia_wobble import epoch_fit as ef


def test_recovers_injected_orbit():
    rng = np.random.default_rng(1)
    n = 90
    t = np.sort(rng.uniform(-1000, 1000, n))
    theta = rng.uniform(0, 2 * np.pi, n)
    pf = rng.uniform(-0.7, 0.7, n)
    period, e, phase, A, B, F, G = 420.0, 0.3, 0.2, 0.8, 0.3, -0.2, 0.6
    E = ef.kepler(2 * np.pi * (t / period - phase), e)
    X, Y = np.cos(E) - e, np.sqrt(1 - e**2) * np.sin(E)
    x, y = A * X + F * Y, B * X + G * Y
    sig = np.full(n, 0.05)
    w = (2 + 30 * t / 365.25 + y) * np.sin(theta) + (-1 - 12 * t / 365.25 + x) * np.cos(theta) + 15 * pf + rng.normal(0, 0.05, n)
    r = ef.fit_orbit(ef.Series(1, t, theta, pf, w, sig, 10.0))
    a0 = ef.campbell(A, B, F, G)[0]
    assert abs(r["period_d"] / period - 1) < 0.02 and abs(r["eccentricity"] - e) < 0.05
    assert abs(r["a0_mas"] / a0 - 1) < 0.05 and abs(r["parallax_mas"] - 15) < 0.05


def test_single_star_has_no_strong_signal():
    rng = np.random.default_rng(2)
    n = 80
    t = np.sort(rng.uniform(-1000, 1000, n))
    theta = rng.uniform(0, 2 * np.pi, n)
    pf = rng.uniform(-0.7, 0.7, n)
    w = 5 * pf + 3 * np.sin(theta) + rng.normal(0, 0.1, n)
    r = ef.fit_orbit(ef.Series(2, t, theta, pf, w, np.full(n, 0.1), 10.0))
    assert r["F"] < 10
