"""Download the Gaia DR4 tables needed for the evaluation of the bet (docs/clarifications_v1.md, section g). Written before the release.

The table and column names of DR4 are not known before the release. The names below follow the DR3 naming; if DR4 differs, only the
names in this file are changed ("Schema-Anpassung", diff in the experiment log). Run the steps in order:

  python -m gaia_wobble.download_dr4 schema   # list the DR4 tables and columns, compare with what we need (no data yet)
  python -m gaia_wobble.download_dr4 types    # counts per nss_solution_type (needed for the type rule, section f)
  python -m gaia_wobble.download_dr4 orbits   # nss_two_body_orbit (+ nss_multiple_orbits if it exists), astrometric orbits only
  python -m gaia_wobble.download_dr4 nearby   # gaia_source, parallax >= 4 mas, 192 HEALPix chunks
  python -m gaia_wobble.download_dr4 links    # dr3_neighbourhood for the DR4 orbit stars and for the stars of all lists
  python -m gaia_wobble.download_dr4 build    # features_dr4.parquet and primary_masses.parquet (evaluate_dr4.build_dr4_inputs)

Archive: GAIA_DR4_TAP_URL (default: ESA archive; the Heidelberg mirror may follow later), schema GAIA_DR4_SCHEMA (default gaiadr4).
IDs stay int64 end to end (download.to_arrow).
"""
import json
import os
import sys

import duckdb
import numpy as np
import pyarrow.parquet as pq
import pyvo
from astropy.table import Table, vstack

from .download import PIX_SPAN, run_async, to_arrow
from .evaluate_bet import DR4_COLUMNS
from .paths import PROCESSED, RAW, REPO

TAP = os.environ.get("GAIA_DR4_TAP_URL", "https://gea.esac.esa.int/tap-server/tap")
SCHEMA = os.environ.get("GAIA_DR4_SCHEMA", "gaiadr4")
OUT = RAW / "dr4"
NEARBY = RAW / "dr4_nearby"

# --- names; a schema adaptation changes only this block
T_SOURCE = "gaia_source"
T_ORBIT = "nss_two_body_orbit"
T_MULTI = "nss_multiple_orbits"     # may not exist
T_LINKS = "dr3_neighbourhood"
T_OPTIONAL = ["nss_masses", "binary_masses"]  # comparison only (MANIFEST: nss_masses as comparison); downloaded if present
SOURCE_COLUMNS = ["source_id", "ra", "dec", "parallax", "parallax_error", "phot_g_mean_mag", "bp_rp"]
ORBIT_COLUMNS = sorted(DR4_COLUMNS["nss_two_body_orbit"])
LINK_COLUMNS = ["dr3_source_id", "dr4_source_id", "angular_distance", "magnitude_difference"]
MIN_PARALLAX = 4.0   # mas; the DR3 sample had parallax >= 5, the margin keeps DR4 counterparts whose parallax moved a little
CHUNK_TIMEOUT = 600  # the archive will be busy after the release
BATCH = 20_000


def _q(sql: str, **kw) -> Table:
    return run_async(sql, url=TAP, wall_clock=kw.pop("wall_clock", CHUNK_TIMEOUT), **kw)


def schema_report() -> dict:
    """Tables of the DR4 schema and the columns we need; written to data/raw/dr4/schema_report.json. Fails loudly on gaps."""
    OUT.mkdir(parents=True, exist_ok=True)
    tables = pyvo.dal.TAPService(TAP).tables
    names = {t.name.split(".", 1)[-1]: t for t in tables if t.name.lower().startswith(SCHEMA.lower() + ".")}
    need = {T_SOURCE: SOURCE_COLUMNS, T_ORBIT: ORBIT_COLUMNS, T_LINKS: LINK_COLUMNS, T_MULTI: ORBIT_COLUMNS}
    rep = {"tap": TAP, "schema": SCHEMA, "tables": sorted(names), "check": {}}
    for t, cols in need.items():
        if t not in names:
            rep["check"][t] = {"present": False}
            continue
        have = {c.name for c in names[t].columns}
        rep["check"][t] = {"present": True, "missing_columns": sorted(set(cols) - have), "columns": sorted(have)}
    for t in T_OPTIONAL:
        if t in names:
            rep["check"][t] = {"present": True, "columns": sorted(c.name for c in names[t].columns)}
    (OUT / "schema_report.json").write_text(json.dumps(rep, indent=2) + "\n")
    for t, c in rep["check"].items():
        print(f"{t}: {'present' if c['present'] else 'MISSING'}" + (f", missing columns {c['missing_columns']}" if c.get("missing_columns") else ""))
    required_ok = all(rep["check"][t]["present"] and not rep["check"][t]["missing_columns"] for t in (T_SOURCE, T_ORBIT, T_LINKS))
    if not required_ok:
        raise SystemExit("required DR4 tables/columns missing: adapt the names block in download_dr4.py (schema adaptation, log the diff)")
    return rep


def solution_type_counts() -> dict:
    """All values of nss_solution_type with counts and how many rows carry Thiele-Innes elements (input of the type rule, section f)."""
    OUT.mkdir(parents=True, exist_ok=True)
    res = {}
    for t in (T_ORBIT, T_MULTI):
        try:
            tab = _q(f"SELECT nss_solution_type, COUNT(*) AS n, COUNT(a_thiele_innes) AS n_thiele_innes "
                     f"FROM {SCHEMA}.{t} GROUP BY nss_solution_type").to_pandas()
        except Exception as e:  # nss_multiple_orbits may not exist
            print(f"{t}: {type(e).__name__}: {str(e)[:120]}")
            continue
        res[t] = {str(r.nss_solution_type): {"n": int(r.n), "n_thiele_innes": int(r.n_thiele_innes)} for r in tab.itertuples()}
    (OUT / "solution_types.json").write_text(json.dumps(res, indent=2, sort_keys=True) + "\n")
    print(json.dumps(res, indent=2, sort_keys=True))
    return res


def _chunked(select: str, where: str, parts_dir, wall_clock: int = CHUNK_TIMEOUT) -> None:
    """One query per level-2 HEALPix source_id range (source_id encodes the position, as in every Gaia release)."""
    parts_dir.mkdir(parents=True, exist_ok=True)
    for hp in range(192):
        out = parts_dir / f"hp2_{hp:03d}.parquet"
        if out.exists():
            continue
        lo, hi = hp * PIX_SPAN, (hp + 1) * PIX_SPAN
        tab = to_arrow(_q(f"{select} WHERE ({where}) AND source_id >= {lo} AND source_id < {hi}", wall_clock=wall_clock))
        if tab.num_rows:
            ids = tab["source_id"].to_numpy()
            assert ((ids >= lo) & (ids < hi)).all(), "source_id outside its HEALPix range: DR4 ids do not encode HEALPix as expected"
        pq.write_table(tab, out.with_suffix(".tmp"))
        out.with_suffix(".tmp").rename(out)
        print(f"hp {hp:3d}: {tab.num_rows} rows", flush=True)


def _merge_parts(parts_dir, out) -> int:
    n = duckdb.sql(f"SELECT count(*) FROM '{parts_dir}/*.parquet'").fetchone()[0]
    duckdb.sql(f"COPY (SELECT * FROM '{parts_dir}/*.parquet' ORDER BY source_id) TO '{out}' (FORMAT parquet)")
    return int(n)


def download_orbits() -> None:
    """Astrometric orbit solutions only: types starting with 'Orbital' or rows with Thiele-Innes elements (covers renamed types)."""
    where = "nss_solution_type LIKE 'Orbital%' OR a_thiele_innes IS NOT NULL"
    for t, required in ((T_ORBIT, True), (T_MULTI, False)):
        out = OUT / f"{t}.parquet"
        if out.exists():
            continue
        try:
            _chunked(f"SELECT {', '.join(ORBIT_COLUMNS)} FROM {SCHEMA}.{t}", where, OUT / f"{t}_parts")
        except Exception as e:
            if required:
                raise
            print(f"{t} not downloaded ({type(e).__name__}: {str(e)[:120]}); evaluate_dr4 runs without it")
            continue
        print(f"{t}: {_merge_parts(OUT / f'{t}_parts', out)} rows")
    for t in T_OPTIONAL:
        out = OUT / f"{t}.parquet"
        if out.exists():
            continue
        try:
            tab = to_arrow(_q(f"SELECT * FROM {SCHEMA}.{t}", wall_clock=1800))
            pq.write_table(tab, out)
            print(f"{t}: {tab.num_rows} rows (comparison only)")
        except Exception as e:
            print(f"{t}: not available ({type(e).__name__})")


def download_nearby() -> None:
    _chunked(f"SELECT {', '.join(SOURCE_COLUMNS)} FROM {SCHEMA}.{T_SOURCE}", f"parallax >= {MIN_PARALLAX}", NEARBY)


def list_ids() -> np.ndarray:
    """DR3 ids whose link status goes into the report: both frozen lists, the control stars, the competitor lists."""
    rel = REPO / "release" / "v1"
    ids = [duckdb.sql(f"SELECT source_id FROM read_csv('{rel}/{n}.csv', comment='#', header=true)").fetchnumpy()["source_id"]
           for n in ("list1_substellar", "list2_planets")]
    ids.append(duckdb.sql(f"SELECT source_id FROM '{PROCESSED}/labels_control_dr3.parquet'").fetchnumpy()["source_id"])
    for n in ("exodnn", "kiefer", "sahlmann_gomez"):
        p = RAW / "competitors" / f"{n}.parquet"
        if p.exists():
            ids.append(duckdb.sql(f"SELECT source_id FROM '{p}' WHERE source_id IS NOT NULL").fetchnumpy()["source_id"])
    return np.unique(np.concatenate(ids).astype("int64"))


def _links_for(ids: np.ndarray, side: str) -> list[Table]:
    q = (f"SELECT {', '.join('n.' + c for c in LINK_COLUMNS)} FROM {SCHEMA}.{T_LINKS} AS n "
         f"JOIN tap_upload.ids AS u ON u.source_id = n.{side}")
    parts = []
    for i in range(0, len(ids), BATCH):
        parts.append(_q(q, uploads={"ids": Table({"source_id": ids[i: i + BATCH]})}, wall_clock=1800))
        print(f"links via {side}: {min(i + BATCH, len(ids))}/{len(ids)} ids, {sum(len(p) for p in parts)} rows", flush=True)
    return parts


def download_links() -> None:
    """(a) all links of DR4 stars with an astrometric orbit (decides the outcomes), (b) all links of the listed DR3 stars (unlinked report)."""
    out = OUT / f"{T_LINKS}.parquet"
    if out.exists():
        return
    sol = [str(OUT / f"{t}.parquet") for t in (T_ORBIT, T_MULTI) if (OUT / f"{t}.parquet").exists()]
    dr4_ids = duckdb.sql(f"SELECT DISTINCT source_id FROM read_parquet({sol}) ORDER BY 1").fetchnumpy()["source_id"].astype("int64")
    parts = _links_for(dr4_ids, "dr4_source_id") + _links_for(list_ids(), "dr3_source_id")
    tab = to_arrow(vstack(parts))
    duckdb.register("t", tab)
    duckdb.sql(f"COPY (SELECT DISTINCT * FROM t ORDER BY dr4_source_id, dr3_source_id) TO '{out}' (FORMAT parquet)")
    print(f"{T_LINKS}: {duckdb.sql(f'SELECT count(*) FROM {chr(39)}{out}{chr(39)}').fetchone()[0]} rows")


if __name__ == "__main__":
    steps = sys.argv[1:] or ["schema", "types", "orbits", "nearby", "links", "build"]
    for s in steps:
        print(f"=== {s}", flush=True)
        if s == "schema":
            schema_report()
        elif s == "types":
            solution_type_counts()
        elif s == "orbits":
            download_orbits()
        elif s == "nearby":
            download_nearby()
        elif s == "links":
            download_links()
        elif s == "build":
            from .evaluate_dr4 import build_dr4_inputs
            print(build_dr4_inputs(f"{NEARBY}/*.parquet", OUT))
        else:
            raise SystemExit(f"unknown step {s}")
