import numpy as np
import pandas as pd

from gaia_wobble import evaluate_dr4 as ed


def _sol(types, ti=True):
    n = len(types)
    return pd.DataFrame({"source_id": np.arange(n) + 100, "nss_solution_type": types,
                         "a_thiele_innes": [0.01 if (ti is True or ti[i]) else np.nan for i in range(n)],
                         "b_thiele_innes": 0.0, "f_thiele_innes": 0.0, "g_thiele_innes": 0.01, "parallax": 10.0, "period": 400.0})


def test_solution_type_rule():
    types = ["Orbital", "OrbitalValidated", "OrbitalTargetedSearchValidated", "OrbitalAlternative", "AstroSpectroSB1", "SB1"]
    off, rep = ed.normalise_solution_types(_sol(types, ti=[1, 1, 1, 1, 1, 0]))
    assert off.nss_solution_type.tolist() == ["Orbital", "Orbital", "OrbitalTargetedSearchValidated", "OrbitalAlternative"]
    sens, _ = ed.normalise_solution_types(_sol(types, ti=[1, 1, 1, 1, 1, 0]), sensitivity=True)
    assert "AstroSpectroSB1" not in sens.nss_solution_type.tolist() and len(sens) == 5  # AstroSpectroSB1 -> Orbital, SB1 (no TI) dropped
    assert set(rep.nss_solution_type) == set(types)
    p = _sol(["Orbital", "OrbitalPoorlyConstrained"])
    assert len(ed.normalise_solution_types(p)[0]) == 2 and len(ed.normalise_solution_types(p, strict=True)[0]) == 1


def test_link_direction_and_no_equal_ids():
    # DR4 star 900 has an orbit; two DR3 candidates: 1 at 0.1", 2 at 1.0". Only DR3 star 1 gets the outcome. No id is shared.
    sol = pd.DataFrame({"source_id": [900], "nss_solution_type": ["Orbital"], "a_thiele_innes": 0.01, "b_thiele_innes": 0.0,
                        "f_thiele_innes": 0.0, "g_thiele_innes": 0.01, "parallax": 10.0, "period": 400.0, "m1": 1.0})
    links = pd.DataFrame({"dr3_source_id": [1, 2], "dr4_source_id": [900, 900], "angular_distance": [0.1, 1.0], "magnitude_difference": 0.0})
    o = ed.dr3_outcomes(sol, pd.DataFrame({"source_id": [900], "ms_offset": [0.0]}), links).set_index("source_id")
    assert list(o.index) == [1] and o.loc[1, "y80"] and o.loc[1, "y13_ms"]


def test_build_dr4_inputs(tmp_path):
    rng = np.random.default_rng(0)
    n = 400
    plx = rng.uniform(11, 50, n)  # all within 100 pc
    g = 10 + rng.normal(0, 0.05, n)
    pd.DataFrame({"source_id": np.arange(n, dtype="int64") + 10**15, "parallax": plx, "parallax_error": plx / 50,
                  "phot_g_mean_mag": g - 5 * np.log10(plx) + 10 + 5.0, "bp_rp": 1.05}).to_parquet(tmp_path / "n.parquet")
    info = ed.build_dr4_inputs(str(tmp_path / "n.parquet"), tmp_path / "out", id_offset=0)
    f = pd.read_parquet(tmp_path / "out" / "features_dr4.parquet")
    m = pd.read_parquet(tmp_path / "out" / "primary_masses.parquet")
    assert info["stars"] == n and info["with_ms_offset"] == n and f.source_id.dtype == "int64"
    assert abs(f.ms_offset.median()) < 1e-9          # one colour bin: offset relative to its own median
    assert m.m1.notna().all() and (m.m1 > 0).all()   # abs_g about 15: inside the Mamajek table
