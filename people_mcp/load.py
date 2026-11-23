"""Download OPM Federal Workforce Data (FWD) record-level files and load a scoped DuckDB.

Source: https://data.opm.gov/get-data/api-access  (no authentication required)
  list:     GET https://data.opm.gov/api/v1/files/{dataset}?current=true
  download: GET https://data.opm.gov/api/v1/files/{dataset}/{year}/{month}/{version}/download

Each monthly employment file is the whole federal civilian workforce (about 2 million
rows, 26 to 75 MiB of parquet). We keep only the departments listed in SCOPE_DEPARTMENTS
so the database stays small and the demo stays fast. Raw files are cached in data/raw/.

Usage:
    python -m people_mcp.load            # download (cached) + build data/people.duckdb
    python -m people_mcp.load --offline  # build from data/raw only
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import duckdb

from .config import PROJECT_ROOT, Settings

RAW = PROJECT_ROOT / "data" / "raw"
API = "https://data.opm.gov/api/v1/files"
UA = "people-mcp-loader/0.1 (open data research)"

# Department of Commerce and Department of Labor. Two departments so that
# cross-department access attempts hit real rows that must be refused.
SCOPE_DEPARTMENTS = ("CM", "DL")

# 14 month-end snapshots give 13 monthly attrition denominators. The window starts
# at September 2025 so it includes the deferred resignation separations dated 2025-09-30.
EMPLOYMENT_MONTHS = [
    "202508", "202509", "202510", "202511", "202512", "202601", "202602", "202603",
    "202604", "202605", "202606", "202607", "202608", "202609",
]
DYNAMICS_MONTHS = EMPLOYMENT_MONTHS[1:]  # Sep 2025 through Sep 2026


def _get_json(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def list_files(dataset: str) -> dict[str, dict]:
    rows = _get_json(f"{API}/{dataset}?current=true")
    return {f"{r['year']}{r['month']}": r for r in rows}


def download(dataset: str, meta: dict, offline: bool) -> Path:
    RAW.mkdir(parents=True, exist_ok=True)
    path = RAW / f"{meta['filename']}.parquet"
    if path.exists() and path.stat().st_size > 0:
        return path
    if offline:
        raise SystemExit(f"missing {path} and --offline was given")
    url = f"{API}/{dataset}/{meta['year']}/{meta['month']}/{meta['version']}/download"
    print(f"  downloading {url}", flush=True)
    tmp = path.with_suffix(".part")
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=600) as r, open(tmp, "wb") as f:
        while chunk := r.read(1 << 20):
            f.write(chunk)
    tmp.rename(path)
    return path


def _offline_meta(dataset: str, months: list[str]) -> dict[str, dict]:
    out = {}
    for m in months:
        hits = sorted(RAW.glob(f"{dataset}_{m}_*.parquet"))
        if hits:
            fn = hits[-1].stem
            out[m] = {"filename": fn, "year": m[:4], "month": m[4:], "version": int(fn.rsplit("_", 1)[1]), "publishDate": None}
    return out


def build(offline: bool = False) -> None:
    datasets = {"employment": EMPLOYMENT_MONTHS, "separations": DYNAMICS_MONTHS, "accessions": DYNAMICS_MONTHS}
    files: dict[str, list[tuple[dict, Path]]] = {}
    for ds, months in datasets.items():
        meta = _offline_meta(ds, months) if offline else list_files(ds)
        missing = [m for m in months if m not in meta]
        if missing:
            raise SystemExit(f"{ds}: OPM has no current file for {missing}")
        files[ds] = [(meta[m], download(ds, meta[m], offline)) for m in months]

    db_path = Settings.from_env().db_path
    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_db = db_path.with_suffix(".building.duckdb")
    tmp_db.unlink(missing_ok=True)
    con = duckdb.connect(str(tmp_db))
    depts = ", ".join(f"'{d}'" for d in SCOPE_DEPARTMENTS)  # constants, not user input

    # Dynamics files hold the actions processed in that file's month. Some carry an older
    # effective date (late processing; the 2025-12-31 deferred resignations were mostly
    # processed in January 2026). Attrition is counted by EFFECTIVE month, and only
    # actions effective inside the loaded window are kept. The file month is kept too.
    file_month = r"regexp_extract(filename, '_(\d{6})_\d+\.parquet$', 1)"
    period_col = {"employment": "snapshot_yyyymm", "separations": "personnel_action_effective_date_yyyymm",
                  "accessions": "personnel_action_effective_date_yyyymm"}
    con.execute("""create table sources (dataset varchar, period varchar, filename varchar, version integer,
                   publish_date varchar, url varchar, rows_national bigint, rows_loaded bigint)""")
    for ds, items in files.items():
        paths = [str(p) for _, p in items]
        plist = "[" + ", ".join(f"'{p}'" for p in paths) + "]"
        # union_by_name: monthly files occasionally differ by a column.
        con.execute(f"""
            create table raw_{ds} as
            select * from read_parquet({plist}, union_by_name=true, filename=true)
            where department_code in ({depts})
        """)
        for meta, p in items:
            n_nat = con.execute(f"select count(*) from read_parquet('{p}')").fetchall()[0][0]
            n_scope = con.execute(f"select count(*) from raw_{ds} where filename = ?", [str(p)]).fetchall()[0][0]
            url = f"{API}/{ds}/{meta['year']}/{meta['month']}/{meta['version']}/download"
            con.execute("insert into sources values (?,?,?,?,?,?,?,?)",
                        [ds, f"{meta['year']}{meta['month']}", meta["filename"], int(meta["version"]),
                         meta.get("publishDate"), url, n_nat, n_scope])
        extra = {
            "employment": "",
            "separations": ", separation_category, separation_category_code, drp_indicator, "
                           f"{file_month} as file_month",
            "accessions": ", accession_category, accession_category_code, "
                          f"{file_month} as file_month",
        }[ds]
        con.execute(f"""
            create table {ds} as
            select
                {period_col[ds]}                         as period,
                department_code, department,
                agency_code, agency,
                agency_subelement_code                    as sub_agency_code,
                agency_subelement                         as sub_agency,
                occupational_series_code, occupational_series,
                occupational_category, occupational_group,
                pay_plan_code, pay_plan, grade,
                supervisory_status, work_schedule, age_bracket,
                duty_station_state_abbreviation           as duty_state,
                try_cast(length_of_service_years as double) as service_years,
                try_cast(annualized_adjusted_basic_pay as integer) as annual_pay,
                annualized_adjusted_basic_pay = 'REDACTED' as pay_redacted_by_opm,
                try_cast("count" as integer)              as cnt
                {extra}
            from raw_{ds}
            {"" if ds == "employment" else "where personnel_action_effective_date_yyyymm between '" + DYNAMICS_MONTHS[0] + "' and '" + DYNAMICS_MONTHS[-1] + "'"}
        """)
        if ds != "employment":
            dropped = con.execute(f"select count(*) from raw_{ds}").fetchall()[0][0] - con.execute(f"select count(*) from {ds}").fetchall()[0][0]
            con.execute("create table if not exists dynamics_dropped (dataset varchar, rows bigint, reason varchar)")
            con.execute("insert into dynamics_dropped values (?, ?, ?)",
                        [ds, dropped, f"effective month before {DYNAMICS_MONTHS[0]} (late-processed)"])
            print(f"  {ds}: {dropped} in-scope rows dropped (effective before {DYNAMICS_MONTHS[0]})")
        con.execute(f"drop table raw_{ds}")

    # Org reference table, built from what is actually in the data (no invented units).
    con.execute("""
        create table orgs as
        select distinct department_code, department, agency_code, agency, sub_agency_code, sub_agency
        from employment where period = (select max(period) from employment)
    """)
    con.execute("create table load_info as select ? as loaded_at_utc, ? as departments",
                [datetime.now(timezone.utc).isoformat(timespec="seconds"), ",".join(SCOPE_DEPARTMENTS)])
    con.close()
    tmp_db.replace(db_path)

    con = duckdb.connect(str(db_path), read_only=True)
    for row in con.execute("select dataset, count(*), min(period), max(period), sum(rows_national), sum(rows_loaded) from sources group by 1 order by 1").fetchall():
        print(f"{row[0]:12s} files={row[1]:3d} {row[2]}..{row[3]} national_rows={row[4]:,} loaded_rows={row[5]:,}")
    print(f"wrote {db_path}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--offline", action="store_true", help="build from cached data/raw files only")
    args = ap.parse_args(argv)
    build(offline=args.offline)
    return 0


if __name__ == "__main__":
    sys.exit(main())
