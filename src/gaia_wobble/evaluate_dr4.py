"""Evaluation of the bet DR3 -> DR4. Written before the DR4 release (docs/clarifications_v1.md, sections f and g).

The frozen script `evaluate_bet.py` is not changed. Every decision it contains (targets, exclusions, mass estimate, link rule,
metrics) is taken from it by import. This module only does what the frozen script leaves open:

  - builds `features_dr4.parquet` and `primary_masses.parquet` from the DR4 nearby sample (`build_dr4_inputs`),
  - maps the DR4 solution types to the DR3 vocabulary of the frozen code (`normalise_solution_types`, section f),
  - attaches the DR4 outcomes to the DR3 population and runs all comparisons of the MANIFEST in one place (`run`),
  - a rehearsal with DR3 in the role of DR4 and shifted source ids (`rehearsal`), so the whole path runs before the release.

  python -m gaia_wobble.evaluate_dr4                 # the real evaluation (needs data/raw/dr4/, see download_dr4.py)
  python -m gaia_wobble.evaluate_dr4 --rehearsal     # DR3 plays DR4 (data/interim/rehearsal_dr4/)
  python -m gaia_wobble.evaluate_dr4 --neighbours    # only build/refresh the frozen neighbour table of the comparison methods
"""
import json
import sys
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from . import evaluate_bet as eb
from .ablation import PHYSICS
from .download import PIX_SPAN
from .masses import estimate_m2
from .paths import INTERIM, PREDICTIONS, PROCESSED, RAW, REPO
from .physics_features import COLOUR_STEP, main_sequence_grid
from .primary_masses import build_primary_masses

RELEASE = REPO / "release" / "v1"
NB_METHODS = REPO / "release" / "eval_dr4" / "neighbours_methods_dr3.parquet"  # fixed before the release, like the lists' table
OUT = PREDICTIONS / "dr4_eval"
TAU = 2            # rule-based baseline, MANIFEST 0.19
POOL = 3000        # neighbours are known for the top 3,000 of every method (MANIFEST, additional benchmarks)
NB_BATCH = 100     # stars per neighbour query
B_FINAL = 1000     # bootstrap repetitions in the final evaluation (MANIFEST)
SAHLMANN_K = 18    # Sahlmann & Gomez members inside our population (MANIFEST)
RETRACTED_DR3 = {4698424845771339520, 5765846127180770432, 522135261462534528, 1712614124767394816}
FLAGS = ["y80", "y13", "y13_ms", "y80_ms", "y80_targeted", "excluded"]
LISTS = {"list1_substellar": "list1_score", "list2_planets": "list2_score"}
MS_RULE = {"list2_score"}


# ---------------------------------------------------------------- DR4 inputs

def _log(msg: str) -> None:
    import time

    print(time.strftime("%H:%M:%S"), msg, flush=True)


def ms_offset(df: pd.DataFrame) -> pd.Series:
    """Same method as physics_features.add_physics_features: main sequence per release from its own stars within 100 pc."""
    grid = main_sequence_grid(df)
    bins = np.floor(df.bp_rp.clip(-0.4, 4.4) / COLOUR_STEP)
    ms = bins.map(lambda b: np.nan if np.isnan(b) else grid.get(int(b), np.nan))
    return ms - df.abs_g


def build_dr4_inputs(nearby_glob: str, out_root: Path, id_offset: int = 0) -> dict:
    """DR4 nearby sample (source_id, parallax, parallax_error, phot_g_mean_mag, bp_rp) -> features_dr4 and primary_masses.

    Same formulas as features.py (abs_g, dist_pc, parallax_over_error) and physics_features.py (ms_offset);
    m1 by the rule of clarification d (primary_masses.py). `id_offset` is only for the rehearsal.
    """
    out_root.mkdir(parents=True, exist_ok=True)
    df = duckdb.sql(f"""SELECT source_id + {int(id_offset)} AS source_id, parallax, parallax_error, phot_g_mean_mag, bp_rp,
                               parallax / parallax_error AS parallax_over_error, 1000 / parallax AS dist_pc,
                               phot_g_mean_mag + 5 * log10(parallax) - 10 AS abs_g
                        FROM '{nearby_glob}' WHERE parallax > 0""").df()
    if df.source_id.duplicated().any():
        raise ValueError("duplicated source_id in the DR4 nearby sample")
    df["ms_offset"] = ms_offset(df)
    f = out_root / "features_dr4.parquet"
    df.to_parquet(f, index=False)
    n_m1 = build_primary_masses(f, out_root / "primary_masses.parquet")
    return {"stars": len(df), "with_ms_offset": int(df.ms_offset.notna().sum()), "with_m1": n_m1}


def normalise_solution_types(sol: pd.DataFrame, sensitivity: bool = False, strict: bool = False) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Map DR4 `nss_solution_type` to the vocabulary of the frozen code (clarification f).

    official: `OrbitalTargetedSearch*` / `OrbitalAlternative*` stay as they are (excluded, counted separately by the frozen code);
              every other type starting with `Orbital` counts as `Orbital`; all other types are not a target (as in the backtest,
              where only `Orbital%` solutions were read).
    sensitivity (reported, not official): in addition, every other type with Thiele-Innes elements counts as `Orbital`.
    strict (reported, not official): like official, but `OrbitalPoorlyConstrained` (low significance) is not a target.
    """
    t = sol.nss_solution_type.astype(str)
    targeted = t.str.startswith("OrbitalTargetedSearch") | t.str.startswith("OrbitalAlternative")
    orbital = t.str.startswith("Orbital") & ~targeted
    if strict:
        orbital &= ~t.str.startswith("OrbitalPoorlyConstrained")
    other_ti = ~targeted & ~orbital & sol.a_thiele_innes.notna()
    role = np.select([targeted, orbital, other_ti & sensitivity], ["targeted", "Orbital", "Orbital (sensitivity)"], "not a target")
    mapped = np.where(targeted, t, np.where(role == "not a target", None, "Orbital"))
    rep = (pd.DataFrame({"nss_solution_type": t, "role": role, "ti": sol.a_thiele_innes.notna()})
           .groupby(["nss_solution_type", "role"]).agg(n=("ti", "size"), n_thiele_innes=("ti", "sum")).reset_index())
    keep = pd.notna(mapped)
    return sol[keep].assign(nss_solution_type=mapped[keep]), rep


def load_dr4(root: Path, sensitivity: bool = False, strict: bool = False) -> dict:
    eb.check_dr4_schema(root)
    cols = sorted(eb.DR4_COLUMNS["nss_two_body_orbit"])
    parts = [pd.read_parquet(root / "nss_two_body_orbit.parquet", columns=cols)]
    if (root / "nss_multiple_orbits.parquet").exists():
        parts.append(pd.read_parquet(root / "nss_multiple_orbits.parquet", columns=cols))
    sol, types = normalise_solution_types(pd.concat(parts, ignore_index=True), sensitivity, strict)
    m1 = pd.read_parquet(root / "primary_masses.parquet", columns=["source_id", "m1"])
    sol = sol.merge(m1, on="source_id", how="left")
    feats = pd.read_parquet(root / "features_dr4.parquet", columns=["source_id", "ms_offset"])
    links = pd.read_parquet(root / "dr3_neighbourhood.parquet", columns=["dr3_source_id", "dr4_source_id", "angular_distance", "magnitude_difference"])
    return {"sol": sol, "features": feats, "links": links, "types": types}


def dr3_outcomes(sol: pd.DataFrame, features_dr4: pd.DataFrame, links: pd.DataFrame) -> pd.DataFrame:
    """DR4 outcomes per DR3 star, exactly as the frozen backtest attaches DR3 outcomes to DR2 stars (evaluate_bet.backtest_population):
    one earlier-release star per later-release solution source (smallest distance, then |magnitude difference|), flags combined by max."""
    o = eb.outcomes_from_solutions(sol, features_dr4).rename(columns={"source_id": "dr4_source_id"})
    lk = eb.resolve_links(links, "dr4_source_id", "dr3_source_id")
    o = o.merge(lk, on="dr4_source_id", how="inner").rename(columns={"dr3_source_id": "source_id"})
    return o.groupby("source_id")[FLAGS].max().reset_index()


# ---------------------------------------------------------------- DR3 population and the scores of all methods

def bet_population() -> pd.DataFrame:
    """DR3, parallax_over_error >= 10, with Model A scores computed as in make_lists (same models, features, flags)."""
    from .make_lists import score_population

    pop = score_population().sort_values("source_id", kind="stable").reset_index(drop=True)  # fixed row order: ties, sampling
    extra = duckdb.sql(f"""SELECT source_id, phot_g_mean_mag, ruwe, hg_sig_gaia, has_hgca
                           FROM '{PROCESSED}/features_dr3.parquet' WHERE parallax_over_error >= 10""").df()
    pop = pop.merge(extra, on="source_id", how="left", validate="one_to_one")
    pop["known_planet_nasa"] = pop.known_planet
    pop["known_planet"] = pop.known_dr3_orbit80 | pop.known_planet_nasa  # "new hits" of the bet (MANIFEST, 'Neue Treffer')
    pop["ms_offset_earlier"] = pop.ms_offset
    return _idx(pop)


def _idx(df: pd.DataFrame) -> pd.DataFrame:
    """Index = source_id values, column kept; the index has no name, so merges on 'source_id' stay unambiguous."""
    return df.set_index("source_id", drop=False).rename_axis(None)


def with_outcomes(pop: pd.DataFrame, o: pd.DataFrame) -> pd.DataFrame:
    p = _idx(pop.merge(o, on="source_id", how="left"))
    for c in FLAGS:
        p[c] = p[c].fillna(False).astype(bool)
    return p


def check_lists_match(pop: pd.DataFrame) -> dict:
    """The recomputed scores must equal the scores in the frozen files (same state as at the freeze)."""
    out = {}
    for name, col in LISTS.items():
        lst = read_list(name)
        s = pop.p_a if col == "list1_score" else pop.p_a * pop.p_m2_lt13
        diff = (s.reindex(lst.source_id).round(8).to_numpy() - lst.score.to_numpy())
        out[name] = {"rows": len(lst), "max_abs_score_diff": float(np.nanmax(np.abs(diff))), "missing": int(np.isnan(diff).sum())}
        if out[name]["missing"] or out[name]["max_abs_score_diff"] > 1e-7:
            raise ValueError(f"{name}: recomputed scores differ from the frozen list {out[name]}")
    return out


def read_list(name: str) -> pd.DataFrame:
    return pd.read_csv(RELEASE / f"{name}.csv", comment="#")


def logreg_transfer(apply: pd.DataFrame) -> pd.Series:
    """Logistic regression of the benchmarks (MANIFEST 0.18), trained like Model A on DR2 -> DR3 (five region models, negatives 1:50)
    and applied to DR3 as the mean of the five models, as Model A is."""
    from sklearn.linear_model import LogisticRegression

    from .benchmarks import load_full
    from .model_a import NEG_RATIO, N_FOLDS, SEED, region_folds

    train = load_full().sort_values("source_id", kind="stable").reset_index(drop=True)  # DuckDB row order is not fixed
    folds = region_folds(train.source_id)
    X, y, Xa = train[PHYSICS].to_numpy(float), train.y80.to_numpy(bool), apply[PHYSICS].to_numpy(float)
    preds = []
    for k in range(N_FOLDS):
        rng = np.random.default_rng(SEED + k)
        tr = np.flatnonzero(folds != k)
        pos, neg = tr[y[tr]], tr[~y[tr]]
        tr = np.concatenate([pos, rng.choice(neg, min(len(neg), NEG_RATIO * len(pos)), replace=False)])
        med = np.nanmedian(X[tr], axis=0)
        lo, hi = np.nanpercentile(X[tr], 0.5, axis=0), np.nanpercentile(X[tr], 99.5, axis=0)
        prep = lambda a: np.clip(np.where(np.isnan(a), med, a), lo, hi)
        Xtr = prep(X[tr])
        mu, sd = Xtr.mean(0), Xtr.std(0) + 1e-9
        m = LogisticRegression(C=0.1, class_weight="balanced", max_iter=1000).fit((Xtr - mu) / sd, y[tr])
        preds.append(m.predict_proba((prep(Xa) - mu) / sd)[:, 1])
    return pd.Series(np.mean(preds, axis=0), index=apply.index)


def method_scores(pop: pd.DataFrame, with_logreg: bool = True) -> dict[str, pd.Series]:
    s = {
        "list1_score": pop.p_a,
        "list2_score": pop.p_a * pop.p_m2_lt13,
        "baseline_ruwe": pop.ruwe,
        "baseline_ruwe_z": pop.ruwe_z,
        "rule_based": pop.ruwe_z.where((pop.wobble_ratio < 1) & (pop.ruwe_z > TAU)),
    }
    if with_logreg:
        s["logreg"] = logreg_transfer(pop)
    s.update(eb.competitor_scores(pd.Series(pop.index)))
    for k in ("exodnn", "kiefer", "sahlmann"):
        s[k].index = pop.index
    return s


# ---------------------------------------------------------------- neighbours (2" in DR3) for the top 3,000 of every method

def pools(pop: pd.DataFrame, scores: dict[str, pd.Series]) -> pd.DataFrame:
    parts = []
    for name, sc in scores.items():
        d = sc.dropna()
        if name in MS_RULE:
            d = d[pop.ms_offset_earlier.reindex(d.index) < eb.MS_MAX]
        parts.append(d.sort_values(ascending=False, kind="stable").head(POOL).index.to_series())
    ids = pd.concat(parts).drop_duplicates()
    return pop.loc[ids, ["source_id", "ra", "dec"]]


def neighbour_table(pop: pd.DataFrame, scores: dict[str, pd.Series], query: bool = True) -> pd.Series:
    """Neighbour counts for the union of all pools: the frozen list table, plus NB_METHODS (queried once before the release)."""
    nb = pd.read_parquet(RELEASE / "neighbours_dr3.parquet").set_index("source_id").n
    if NB_METHODS.exists():
        nb = pd.concat([nb, pd.read_parquet(NB_METHODS).set_index("source_id").n])
    nb = nb[~nb.index.duplicated()]
    need = pools(pop, scores)
    missing = need[~need.source_id.isin(nb.index)]
    if len(missing):
        if not query:
            raise ValueError(f"{len(missing)} pool stars without neighbour count; run --neighbours before the release")
        NB_METHODS.parent.mkdir(parents=True, exist_ok=True)
        done = pd.read_parquet(NB_METHODS) if NB_METHODS.exists() else pd.DataFrame({"source_id": pd.Series(dtype="int64"), "n": pd.Series(dtype="int64")})
        for i in range(0, len(missing), NB_BATCH):  # small batches, short timeout, saved after each batch: long uploads hang on the server
            b = missing.iloc[i: i + NB_BATCH]
            got = pd.DataFrame({"source_id": b.source_id.to_numpy("int64"), "n": _neighbours_dr3(b).to_numpy("int64")})
            done = pd.concat([done, got]).drop_duplicates("source_id").sort_values("source_id")
            done.to_parquet(NB_METHODS, index=False)
            if (i // NB_BATCH) % 20 == 0 or i + NB_BATCH >= len(missing):
                print(f"  neighbours: {min(i + NB_BATCH, len(missing))}/{len(missing)}", flush=True)
        nb = pd.concat([nb, done.set_index("source_id").n])
    return nb[~nb.index.duplicated()]


def _neighbours_dr3(df: pd.DataFrame, tries: int = 6, wall_clock: int = 60) -> pd.Series:
    """Number of Gaia DR3 sources within 2" (same query as make_lists.gaia_neighbours). Synchronous and in batches of NB_BATCH:
    in November 2026 the Heidelberg mirror answered 100 uploaded stars in about 5 s and did not answer 200 within 30 s."""
    import signal
    import time

    import pyvo
    from astropy.table import Table

    from .download import _raise_timeout
    from .make_lists import NEIGHBOUR_ARCSEC
    from .neighbour_test import HEIDELBERG

    t = Table({"source_id": df.source_id.to_numpy("int64"), "ra": df.ra.to_numpy(float), "dec": df.dec.to_numpy(float)})
    q = f"""SELECT u.source_id, count(*) AS n FROM TAP_UPLOAD.ids u
            JOIN gaiadr3.gaia_source g ON 1 = CONTAINS(POINT('ICRS', g.ra, g.dec), CIRCLE('ICRS', u.ra, u.dec, {NEIGHBOUR_ARCSEC / 3600}))
            WHERE g.source_id <> u.source_id GROUP BY u.source_id"""
    service = pyvo.dal.TAPService(HEIDELBERG)
    signal.signal(signal.SIGALRM, _raise_timeout)
    for i in range(tries):
        signal.alarm(wall_clock)
        try:
            r = service.run_sync(q, uploads={"ids": t}).to_table().to_pandas().set_index("source_id").n
            return df.source_id.map(r).fillna(0).astype(int)
        except (TimeoutError, ConnectionError, OSError, pyvo.DALServiceError, pyvo.DALFormatError) as e:
            print(f"  {type(e).__name__}, retry {i + 1}/{tries}", flush=True)
            time.sleep(10 * (i + 1))
        finally:
            signal.alarm(0)
    raise RuntimeError("neighbour query failed repeatedly")


# ---------------------------------------------------------------- the evaluation

def region_bootstrap(score: pd.Series, y: pd.Series, B: int) -> dict:
    from .benchmarks import region_bootstrap as rb

    return rb(score.to_numpy(float), y.to_numpy(bool), (score.index.to_numpy() // PIX_SPAN).astype(int), B)


def frozen_list_hits(name: str, outcomes: pd.DataFrame, links: pd.DataFrame) -> dict:
    """The literal bet: the published file in its rank_new order; label-unknown stars stay in place and count as no hit."""
    lst = read_list(name).sort_values("rank_new")
    o = outcomes.set_index("source_id").reindex(lst.source_id)
    out = {"unlinked": eb.unlinked_report(lst.source_id, links, "dr3_source_id")}
    for k in (10, 30, 100, 1000):
        top = o.head(k)
        out[f"top{k}"] = {t: int(top[t].fillna(False).astype(bool).sum()) for t in FLAGS}
    return out


def controls(pop: pd.DataFrame, sol: pd.DataFrame, links: pd.DataFrame, outcomes: pd.DataFrame) -> list[dict]:
    """Gaia-4 b and Gaia-5 b (never in training): rank in list 1 (raw and new) and the DR4 outcome with the estimated mass."""
    ctl = pd.read_parquet(PROCESSED / "labels_control_dr3.parquet")
    raw_rank = pop.p_a.rank(ascending=False, method="min")
    new = pop[~pop.known_planet]
    new_rank = new.p_a.rank(ascending=False, method="min")
    rows = []
    for r in ctl.itertuples():
        sid = int(r.source_id)
        d4 = links[links.dr3_source_id == sid].dr4_source_id.tolist()
        s = sol[sol.source_id.isin(d4)]
        ok = s.m1.notna() & (s.parallax > 0) & (s.period > 0) & s.a_thiele_innes.notna()
        m2 = estimate_m2(s[ok], s.loc[ok, "m1"]) if ok.any() else []
        o = outcomes.set_index("source_id").reindex([sid]).iloc[0]
        rows.append({"name": r.pl_name, "dr3_source_id": sid, "in_population": sid in pop.index,
                     "rank_list1_raw": int(raw_rank.get(sid, -1)), "rank_list1_new": int(new_rank.get(sid, -1)),
                     "known_dr3_orbit80": bool(pop.known_dr3_orbit80.get(sid, False)), "dr4_source_ids": [int(x) for x in d4],
                     "dr4_solution_types": s.nss_solution_type.tolist(), "m2_est_mjup": [float(x) for x in np.asarray(m2)],
                     **{t: bool(o[t]) if pd.notna(o[t]) else None for t in FLAGS}})
    return rows


def frames(x):
    if isinstance(x, pd.DataFrame):
        return json.loads(x.to_json(orient="index"))
    if isinstance(x, dict):
        return {k: frames(v) for k, v in x.items()}
    return x


def run(dr4_root: Path = RAW / "dr4", out_dir: Path = OUT, B: int = B_FINAL, with_logreg: bool = True, sensitivity: bool = True,
        query_neighbours: bool = False) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    d = load_dr4(dr4_root)
    _log(f"DR4 loaded: {len(d['sol']):,} orbit rows, {len(d['links']):,} links")
    pop = bet_population()
    _log(f"DR3 population scored: {len(pop):,}")
    res = {"dr4_root": str(dr4_root), "population_dr3": len(pop), "lists_match": check_lists_match(pop),
           "solution_types": d["types"].to_dict(orient="records")}
    p = p_full = with_outcomes(pop, dr3_outcomes(d["sol"], d["features"], d["links"]))
    res["excluded_label_unknown"] = int(p.excluded.sum())
    res["targeted_search"] = int(p.y80_targeted.sum())
    res["frozen_lists"] = {n: frozen_list_hits(n, p[["source_id"] + FLAGS], d["links"]) for n in LISTS}
    p = p[~p.excluded]
    res["population"] = len(p)
    res["targets"] = {t: int(p[t].sum()) for t in eb.TARGETS}
    res["targets_new"] = {t: int(p.loc[~p.known_planet, t].sum()) for t in eb.TARGETS}

    _log("outcomes attached; scoring all methods")
    scores = method_scores(pop, with_logreg)  # on the whole DR3 population: the pools do not depend on DR4
    nb = neighbour_table(pop, scores, query=query_neighbours)
    _log("neighbours ready; metrics")
    has_nb = p.source_id.map(nb).fillna(0) > 0
    ranked = {k: v for k, v in scores.items() if k not in ("sahlmann",)}
    res["methods"] = {"no_neighbour_filter": eb.ranked_variants(p, ranked, MS_RULE),
                      "neighbour_filter": eb.ranked_variants(p[~has_nb], ranked, MS_RULE)}
    hg = p[p.has_hgca.fillna(False).astype(bool)]
    hg_scores = {k: scores[k] for k in ("list1_score", "baseline_ruwe", "baseline_ruwe_z", "rule_based", "logreg") if k in scores}
    hg_scores["hgca"] = pop.hg_sig_gaia.where(pop.has_hgca.fillna(False).astype(bool))
    res["hgca_subset"] = {"stars": len(hg), "target_coverage": {t: float(hg[t].sum() / max(p[t].sum(), 1)) for t in eb.TARGETS},
                          "no_neighbour_filter": eb.ranked_variants(hg, hg_scores, set()),
                          "neighbour_filter": eb.ranked_variants(hg[~has_nb.reindex(hg.index)], hg_scores, set())}
    res["competitor_subsets"] = {c: {"list1_score_on_subset": eb.ranked_variants(p[scores[c].reindex(p.index).notna()], {"list1_score": scores["list1_score"]}, set())}
                                 for c in ("exodnn", "kiefer")}
    sg = scores["sahlmann"].dropna().index.to_series(index=None)
    res["sahlmann"] = {"set": eb.set_hit_rate(sg, p[["source_id", "y80"]], p.source_id),
                       "list1_top_k": eb.top_k_hit_rate(scores["list1_score"].reindex(p.index), p[["source_id", "y80"]], SAHLMANN_K)}
    res["competitor_unlinked"] = {c: eb.unlinked_report(scores[c].dropna().index.to_series(), d["links"], "dr3_source_id")
                                  for c in ("exodnn", "kiefer", "sahlmann")}
    boot = {}
    for name, t in (("list1_score", "y80"), ("list2_score", "y13_ms"), ("list2_score", "y80_ms"), ("baseline_ruwe_z", "y80"), ("baseline_ruwe", "y80")):
        q = p[~p.known_planet]
        if name in MS_RULE:
            q = q[q.ms_offset_earlier < eb.MS_MAX]
        boot[f"{name}/{t}/new"] = region_bootstrap(scores[name].reindex(q.index), q[t], B)
    _log("bootstrap done")
    res["bootstrap"] = {"B": B, "results": boot}
    res["controls"] = controls(p_full, d["sol"], d["links"], p_full[["source_id"] + FLAGS])
    st = load_dr4(dr4_root, strict=True)
    pt = with_outcomes(pop, dr3_outcomes(st["sol"], st["features"], st["links"]))
    pt = pt[~pt.excluded]
    res["strict_without_poorly_constrained"] = {
        "targets": {t: int(pt[t].sum()) for t in eb.TARGETS},
        "methods_neighbour_filter": {k: {t: v[t]["top"] for t in eb.TARGETS} for k, v in
                                     eb.ranked_variants(pt[~(pt.source_id.map(nb).fillna(0) > 0)], ranked, MS_RULE).items()}}
    if sensitivity:
        ds = load_dr4(dr4_root, sensitivity=True)
        ps = with_outcomes(pop, dr3_outcomes(ds["sol"], ds["features"], ds["links"]))
        ps = ps[~ps.excluded]
        res["sensitivity_solution_types"] = {
            "targets": {t: int(ps[t].sum()) for t in eb.TARGETS},
            "lists": {k: {t: v[t]["top"] for t in eb.TARGETS} for k, v in
                      eb.ranked_variants(ps[~(ps.source_id.map(nb).fillna(0) > 0)], {k: scores[k] for k in LISTS.values()}, MS_RULE).items()}}
    out = frames(res)
    (out_dir / "results.json").write_text(json.dumps(out, indent=1, default=str) + "\n")
    (out_dir / "report.md").write_text(report(out) + "\n")
    return out


def report(r: dict) -> str:
    L = [f"# DR4 evaluation ({r['dr4_root']})", "",
         f"population {r['population']:,} (DR3, parallax_over_error >= 10, label-unknown removed: {r['excluded_label_unknown']:,}; "
         f"targeted searches {r['targeted_search']:,})", f"targets {r['targets']}", f"new targets {r['targets_new']}", "",
         "## Frozen lists (rank_new order, as published)"]
    for n, v in r["frozen_lists"].items():
        L.append(f"- {n}: top100 {v['top100']}, top1000 {v['top1000']}, unlinked {v['unlinked']}")
    L += ["", "## All methods, new hits, with neighbour filter (main metric)", "", "| method | target | hits@100 | hits@1000 | P@100 | n_pos |", "|---|---|---|---|---|---|"]
    for m, tv in r["methods"]["neighbour_filter"].items():
        for t in ("y80", "y13_ms"):
            x = tv[t]["top"]["new"]
            L.append(f"| {m} | {t} | {x['hits@100']} | {x['hits@1000']} | {x['P@100']:.3f} | {x['n_pos']} |")
    L += ["", "## Sahlmann & Gomez (all hits, y80)", f"{r['sahlmann']}", "", "## Control stars"]
    L += [f"- {c['name']}: rank raw {c['rank_list1_raw']}, new {c['rank_list1_new']}, DR4 types {c['dr4_solution_types']}, "
          f"m2 {c['m2_est_mjup']}, y80 {c['y80']}, y13 {c['y13']}" for c in r["controls"]]
    L += ["", "## Bootstrap (95 %)", *(f"- {k}: {v}" for k, v in r["bootstrap"]["results"].items())]
    if "sensitivity_solution_types" in r:
        L += ["", "## Sensitivity: other types with Thiele-Innes counted as Orbital (not official)", f"targets {r['sensitivity_solution_types']['targets']}"]
    if "strict_without_poorly_constrained" in r:
        s = r["strict_without_poorly_constrained"]
        L += ["", "## Strict: OrbitalPoorlyConstrained not a target (not official)", f"targets {s['targets']}",
              *(f"- {m}: y80 new hits@100 {s['methods_neighbour_filter'][m]['y80']['new']['hits@100']}" for m in s["methods_neighbour_filter"])]
    L += ["", "Solution types:", *(f"- {x['nss_solution_type']}: {x['role']}, {x['n']:,} rows ({x['n_thiele_innes']:,} with Thiele-Innes)" for x in r["solution_types"])]
    return "\n".join(L)


# ---------------------------------------------------------------- rehearsal: DR3 plays DR4

def build_rehearsal(root: Path = INTERIM / "rehearsal_dr4", offset: int = 1, decoy_share: float = 0.1, seed: int = 0) -> dict:
    """Write a DR4-shaped directory from DR3 data. Every 'DR4' id is the DR3 id + `offset`, so a step that joins by equal source_id
    (forbidden by the MANIFEST) breaks the rehearsal. A share of the orbit stars gets a second, farther link candidate (decoy)."""
    root.mkdir(parents=True, exist_ok=True)
    info = build_dr4_inputs(f"{RAW}/dr3_nearby/*.parquet", root, id_offset=offset)
    cols = ", ".join(c for c in sorted(eb.DR4_COLUMNS["nss_two_body_orbit"]) if c != "source_id")
    sol = duckdb.sql(f"""SELECT source_id + {offset} AS source_id, {cols} FROM '{RAW}/nss/nss_two_body_orbit.parquet'
                         WHERE nss_solution_type LIKE 'Orbital%'""").df()
    sol = sol[~(sol.source_id - offset).isin(RETRACTED_DR3)]
    sol.to_parquet(root / "nss_two_body_orbit.parquet", index=False)
    from .download_dr4 import list_ids

    ids = np.unique(np.concatenate([sol.source_id.to_numpy() - offset, list_ids()]))
    links = pd.DataFrame({"dr3_source_id": ids, "dr4_source_id": ids + offset, "angular_distance": 0.0, "magnitude_difference": 0.0})
    rng = np.random.default_rng(seed)
    orb = np.unique(sol.source_id.to_numpy())
    pick = rng.choice(orb, int(decoy_share * len(orb)), replace=False)
    decoy = pd.DataFrame({"dr3_source_id": rng.choice(ids, len(pick)), "dr4_source_id": pick, "angular_distance": 1.5, "magnitude_difference": 0.0})
    pd.concat([links, decoy]).to_parquet(root / "dr3_neighbourhood.parquet", index=False)
    info.update({"orbit_rows": len(sol), "links": len(links), "decoys": len(decoy)})
    return info


def rehearsal(B: int = 50, query_neighbours: bool = True) -> dict:
    root = INTERIM / "rehearsal_dr4"
    info = build_rehearsal(root)
    r = run(root, out_dir=INTERIM / "rehearsal_dr4_eval", B=B, query_neighbours=query_neighbours)
    # independent check: outcomes by equal id (allowed here only because DR3 plays DR4), must give the same targets
    f = pd.read_parquet(root / "features_dr4.parquet")
    f3 = duckdb.sql(f"SELECT source_id, ms_offset FROM '{PROCESSED}/features_dr3.parquet'").df()
    m = f.assign(source_id=f.source_id - 1).merge(f3, on="source_id", suffixes=("", "_dr3"))
    sol = pd.read_parquet(root / "nss_two_body_orbit.parquet").merge(pd.read_parquet(root / "primary_masses.parquet"), on="source_id", how="left")
    o = eb.outcomes_from_solutions(sol, f[["source_id", "ms_offset"]])
    o["source_id"] -= 1
    pop = bet_population()
    q = with_outcomes(pop[["source_id", "known_planet"]], o)
    q = q[~q.excluded]
    direct = {t: int(q[t].sum()) for t in eb.TARGETS}
    checks = {"build": info, "targets_runner": r["targets"], "targets_direct": direct, "match": direct == r["targets"],
              "ms_offset_vs_features_dr3": {"stars": len(m), "max_abs_diff": float((m.ms_offset - m.ms_offset_dr3).abs().max()),
                                             "share_equal": float(np.isclose(m.ms_offset, m.ms_offset_dr3, equal_nan=True).mean())}}
    (INTERIM / "rehearsal_dr4_eval" / "checks.json").write_text(json.dumps(checks, indent=1, default=str) + "\n")
    return checks


if __name__ == "__main__":
    if "--rehearsal" in sys.argv:
        print(json.dumps(rehearsal(), indent=1, default=str))
    elif "--neighbours" in sys.argv:
        pop = bet_population()
        neighbour_table(pop, method_scores(pop), query=True)
        print(f"{NB_METHODS}: {len(pd.read_parquet(NB_METHODS))} rows")
    else:
        r = run()
        print((OUT / "report.md").read_text())
