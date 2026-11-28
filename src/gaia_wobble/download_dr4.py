"""Download the Gaia DR4 tables needed for the evaluation of the bet (docs/clarifications_v1.md, section g). Written before the release.

Table and column names follow ESA's draft DR4 data model (pre-release, file dated 2026-06-26); it can still change. If the archive
differs, only the names block in this file is changed ("Schema-Anpassung", diff in the experiment log). The two names that differ from
what the frozen code expects are renamed in the query (`... AS ...`), so the files on disk keep the expected column names.
Run the steps in order:

  python -m gaia_wobble.download_dr4 schema   # list the DR4 tables and columns, compare with what we need (no data yet)
  python -m gaia_wobble.download_dr4 types    # counts per nss_solution_type (needed for the type rule, section f)
  python -m gaia_wobble.download_dr4 orbits   # nss_two_body_orbit (+ nss_multiple_orbits if it exists), astrometric orbits only
  python -m gaia_wobble.download_dr4 nearby   # gaia_source, parallax >= 4 mas, 192 HEALPix chunks
  python -m gaia_wobble.download_dr4 links    # dr3_neighbourhood for the DR4 orbit stars and for the stars of all lists
  python -m gaia_wobble.download_dr4 build    # features_dr4.parquet and primary_masses.parquet (evaluate_dr4.build_dr4_inputs)

Archive: GAIA_DR4_TAP_URL (default: ESA archive; mirror announced for DR4: https://gaia.aip.de/tap), schema GAIA_DR4_SCHEMA (default
gaiadr4). ESA login (optional, higher limits): GAIA_USER and GAIA_PASSWORD in the environment or in secrets.env (git-ignored).
The credentials are sent only to gea.esac.esa.int over https.
IDs stay int64 end to end (download.to_arrow).
"""
import json
import os
import signal
import sys
import warnings
from functools import lru_cache
from urllib.parse import urlsplit

import duckdb
import numpy as np
import pyarrow.parquet as pq
import pyvo
import requests
from astropy.table import Table, vstack

from .download import PIX_SPAN, _raise_timeout, run_async, to_arrow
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
C_SOL_TYPE = "solution_type"        # DR3: nss_solution_type
C_LINK_DR4 = "source_id"            # dr3_neighbourhood: DR4 id
C_LINK_DR3 = "dr3_source_id"        # dr3_neighbourhood: DR3 id
T_OPTIONAL = ["nss_masses"]  # comparison only (MANIFEST: nss_masses as comparison); downloaded if present
SOURCE_COLUMNS = ["source_id", "ra", "dec", "parallax", "parallax_error", "phot_g_mean_mag", "bp_rp"]
ORBIT_COLUMNS = sorted(DR4_COLUMNS["nss_two_body_orbit"])  # names as the frozen code expects them
LINK_COLUMNS = ["dr3_source_id", "dr4_source_id", "angular_distance", "magnitude_difference"]  # same
MIN_PARALLAX = 4.0   # mas; the DR3 sample had parallax >= 5, the margin keeps DR4 counterparts whose parallax moved a little
CHUNK_TIMEOUT = 600  # the archive will be busy after the release
SYNC_TIMEOUT = 120
LINK_TIMEOUT = 60      # a link batch normally takes seconds; give up early and split it
MAX_ROWS = 45_000  # rows per query, below ESA's anonymous limit of 50,000
BATCH = 2_000      # ids per upload; a failing batch is halved down to MIN_BATCH
MIN_BATCH = 100


def _archive_name(col: str) -> str:
    return {"nss_solution_type": C_SOL_TYPE, "dr4_source_id": C_LINK_DR4, "dr3_source_id": C_LINK_DR3}.get(col, col)


def _select(cols: list[str], prefix: str = "") -> str:
    """Select list in archive names, renamed to the names the frozen code expects."""
    return ", ".join(prefix + _archive_name(c) + (f" AS {c}" if _archive_name(c) != c else "") for c in cols)


ESA_HOST = "gea.esac.esa.int"
ESA_LOGIN = f"https://{ESA_HOST}/tap-server/login"


def _credentials() -> tuple[str, str] | None:
    """GAIA_USER / GAIA_PASSWORD from the environment, else from secrets.env (git-ignored). Never printed."""
    values = {}
    f = REPO / "secrets.env"
    if f.exists():
        for line in f.read_text().splitlines():
            key, sep, value = line.strip().removeprefix("export ").partition("=")
            if sep and key in ("GAIA_USER", "GAIA_PASSWORD"):
                values[key] = value.strip().strip("'\"")
    user = os.environ.get("GAIA_USER") or values.get("GAIA_USER")
    password = os.environ.get("GAIA_PASSWORD") or values.get("GAIA_PASSWORD")
    return (user, password) if user and password else None


@lru_cache(maxsize=1)
def _session() -> requests.Session | None:
    """Logged-in session for the ESA archive; None (anonymous) for every other server or without credentials."""
    url = urlsplit(TAP)
    cred = _credentials()
    if url.scheme != "https" or url.hostname != ESA_HOST or cred is None:
        return None
    session = requests.Session()
    r = session.post(ESA_LOGIN, data={"username": cred[0], "password": cred[1]}, timeout=60, allow_redirects=False)
    if r.status_code != 200:
        raise SystemExit(f"ESA login failed (HTTP {r.status_code}); check GAIA_USER / GAIA_PASSWORD, or remove them to run anonymously")
    print("logged in to the ESA archive", flush=True)
    return session


def _sync(sql: str, wall_clock: int, uploads: dict | None = None) -> Table:
    """One synchronous query. A truncated result (server row limit) is an error, never silently accepted."""
    signal.signal(signal.SIGALRM, _raise_timeout)
    signal.alarm(wall_clock)
    try:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            res = pyvo.dal.TAPService(TAP, session=_session()).run_sync(sql, maxrec=10_000_000, uploads=uploads)
        if any(issubclass(w.category, pyvo.dal.DALOverflowWarning) for w in caught) or str(res.query_status).upper() == "OVERFLOW":
            raise OverflowError("synchronous result truncated by the server")
        return res.to_table()
    finally:
        signal.alarm(0)


def _q(sql: str, wall_clock: int = CHUNK_TIMEOUT, uploads: dict | None = None, tries: int = 5) -> Table:
    """Synchronous first (fast for chunks and batches; in November 2026 asynchronous jobs on the Heidelberg mirror dropped), then an
    asynchronous job (needed where the result exceeds the server's synchronous row limit or the query runs long)."""
    try:
        return _sync(sql, min(wall_clock, SYNC_TIMEOUT), uploads)
    except Exception as e:
        print(f"  synchronous query failed ({type(e).__name__}: {str(e)[:80]}), trying an asynchronous job", flush=True)
    return run_async(sql, url=TAP, wall_clock=wall_clock, uploads=uploads, tries=tries, session=_session())


def schema_report() -> dict:
    """Tables of the DR4 schema and the columns we need; written to data/raw/dr4/schema_report.json. Fails loudly on gaps."""
    OUT.mkdir(parents=True, exist_ok=True)
    tables = pyvo.dal.TAPService(TAP).tables
    names = {t.name.split(".", 1)[-1]: t for t in tables if t.name.lower().startswith(SCHEMA.lower() + ".")}
    orbit = [_archive_name(c) for c in ORBIT_COLUMNS]
    need = {T_SOURCE: SOURCE_COLUMNS, T_ORBIT: orbit, T_LINKS: [C_LINK_DR3, C_LINK_DR4, "angular_distance", "magnitude_difference"],
            T_MULTI: orbit}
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


def _table_exists(name: str) -> bool:
    """Ask the service for its table list. Optional tables are skipped only if they are absent, never because a query failed."""
    full = f"{SCHEMA}.{name}".lower()
    return any(t.name.lower() == full for t in pyvo.dal.TAPService(TAP).tables)


def solution_type_counts() -> dict:
    """All values of the solution type with counts and how many rows carry Thiele-Innes elements (input of the type rule, section f)."""
    OUT.mkdir(parents=True, exist_ok=True)
    res = {}
    for t in (T_ORBIT, T_MULTI):
        if t == T_MULTI and not _table_exists(t):
            print(f"{t}: no such table in {SCHEMA}")
            continue
        try:  # informational step: two tries only, so that a slow archive does not block the download steps
            tab = _q(f"SELECT {_select(['nss_solution_type'])}, COUNT(*) AS n, COUNT(a_thiele_innes) AS n_thiele_innes "
                     f"FROM {SCHEMA}.{t} GROUP BY {C_SOL_TYPE}", tries=2).to_pandas()
        except Exception as e:  # nss_multiple_orbits may not exist
            print(f"{t}: {type(e).__name__}: {str(e)[:120]}")
            continue
        res[t] = {str(r.nss_solution_type): {"n": int(r.n), "n_thiele_innes": int(r.n_thiele_innes)} for r in tab.itertuples()}
    (OUT / "solution_types.json").write_text(json.dumps(res, indent=2, sort_keys=True) + "\n")
    print(json.dumps(res, indent=2, sort_keys=True))
    return res


def _count(from_where: str) -> int:
    return int(_q(f"SELECT COUNT(*) AS n FROM {from_where}")["n"][0])


def _fetch_range(select: str, where: str, lo: int, hi: int) -> list[Table]:
    """All rows of a source_id range. Never trusts the server's row limit (ESA: 50,000 rows for anonymous users, and a
    truncated asynchronous result is not an error): count first, split ranges that are too large or fail, check the count."""
    cond = f"({where}) AND source_id >= {lo} AND source_id < {hi}"
    from_where = f"{select.split(' FROM ', 1)[1]} WHERE {cond}"
    splittable = hi - lo >= 4
    try:
        n = _count(from_where)
        if n <= MAX_ROWS or not splittable:
            tab = _q(f"{select} WHERE {cond}")
            if len(tab) != n:
                raise OverflowError(f"{len(tab)} rows received, {n} expected")
            return [tab]
        print(f"  {n} rows in one range, splitting", flush=True)
    except Exception as e:
        if not splittable or hi - lo <= PIX_SPAN // 4**3:
            raise
        print(f"  range failed ({type(e).__name__}: {str(e)[:80]}), splitting", flush=True)
    step = (hi - lo) // 4
    return [t for k in range(4) for t in _fetch_range(select, where, lo + k * step, lo + (k + 1) * step)]


def _chunked(select: str, where: str, parts_dir) -> None:
    """One file per level-2 HEALPix source_id range (source_id encodes the position, as in every Gaia release)."""
    parts_dir.mkdir(parents=True, exist_ok=True)
    for hp in range(192):
        out = parts_dir / f"hp2_{hp:03d}.parquet"
        if out.exists():
            continue
        lo, hi = hp * PIX_SPAN, (hp + 1) * PIX_SPAN
        got = _fetch_range(select, where, lo, hi)
        tab = to_arrow(vstack(got) if len(got) > 1 else got[0])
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
    where = f"{C_SOL_TYPE} LIKE 'Orbital%' OR a_thiele_innes IS NOT NULL"
    for t, name, required in ((T_ORBIT, "nss_two_body_orbit", True), (T_MULTI, "nss_multiple_orbits", False)):
        out = OUT / f"{name}.parquet"
        if out.exists():
            continue
        if not required and not _table_exists(t):
            print(f"{t}: no such table in {SCHEMA}; evaluate_dr4 runs without it")
            continue
        _chunked(f"SELECT {_select(ORBIT_COLUMNS)} FROM {SCHEMA}.{t}", where, OUT / f"{t}_parts")
        print(f"{t}: {_merge_parts(OUT / f'{t}_parts', out)} rows")
    for t in T_OPTIONAL:
        out = OUT / f"{t}.parquet"
        if out.exists() or not _table_exists(t):
            continue
        try:
            tab = to_arrow(_q(f"SELECT * FROM {SCHEMA}.{t}", wall_clock=1800, tries=2))
            n = _count(f"{SCHEMA}.{t}")
            if tab.num_rows != n:
                print(f"{t}: truncated by the server ({tab.num_rows} of {n} rows), not saved")
                continue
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


def _links_batch(q: str, ids: np.ndarray) -> list[Table]:
    """One synchronous upload; if the server does not answer or truncates, split in two. Only the smallest batch also tries an
    asynchronous job."""
    upload = {"ids": Table({"source_id": ids})}
    if len(ids) <= MIN_BATCH:
        return [_q(q, uploads=upload, wall_clock=LINK_TIMEOUT, tries=3)]
    try:
        return [_sync(q, LINK_TIMEOUT, upload)]
    except Exception as e:
        print(f"  batch of {len(ids)} failed ({type(e).__name__}), splitting", flush=True)
        half = len(ids) // 2
        return _links_batch(q, ids[:half]) + _links_batch(q, ids[half:])


def _links_for(ids: np.ndarray, side: str) -> None:
    """Links of `ids`, one Parquet per batch in <T_LINKS>_parts, so that an interrupted run continues where it stopped."""
    q = (f"SELECT {_select(LINK_COLUMNS, 'n.')} FROM {SCHEMA}.{T_LINKS} AS n "
         f"JOIN tap_upload.ids AS u ON u.source_id = n.{_archive_name(side)}")
    parts_dir = OUT / f"{T_LINKS}_parts"
    parts_dir.mkdir(parents=True, exist_ok=True)
    for i in range(0, len(ids), BATCH):
        part = parts_dir / f"{side}_{i:08d}.parquet"
        if part.exists():
            continue
        tab = to_arrow(vstack(_links_batch(q, ids[i: i + BATCH])))
        pq.write_table(tab, part.with_suffix(".tmp"))
        part.with_suffix(".tmp").rename(part)
        print(f"links via {side}: {min(i + BATCH, len(ids))}/{len(ids)} ids, {tab.num_rows} rows in this batch", flush=True)


def download_links() -> None:
    """(a) all links of DR4 stars with an astrometric orbit (decides the outcomes), (b) all links of the listed DR3 stars (unlinked report)."""
    out = OUT / "dr3_neighbourhood.parquet"  # file names are fixed by the frozen script, whatever the table is called
    if out.exists():
        return
    sol = [str(OUT / f"{n}.parquet") for n in ("nss_two_body_orbit", "nss_multiple_orbits") if (OUT / f"{n}.parquet").exists()]
    dr4_ids = duckdb.sql(f"SELECT DISTINCT source_id FROM read_parquet({sol}) ORDER BY 1").fetchnumpy()["source_id"].astype("int64")
    _links_for(dr4_ids, "dr4_source_id")
    _links_for(list_ids(), "dr3_source_id")
    duckdb.sql(f"COPY (SELECT DISTINCT * FROM read_parquet('{OUT / f'{T_LINKS}_parts'}/*.parquet', union_by_name=true) "
               f"ORDER BY dr4_source_id, dr3_source_id) TO '{out}' (FORMAT parquet)")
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
