"""Independent verification: recompute headline figures straight from the raw
OPM parquet files in data/raw (bypassing people.duckdb and WorkforceRepository)
and assert exact agreement with the query layer.
"""
from __future__ import annotations

import glob
import sys
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw"
sys.path.insert(0, str(ROOT))

from people_mcp.rbac import get_principal
from people_mcp.repository import WorkforceRepository


def parquet_for(dataset: str, month: str) -> str:
    matches = sorted(glob.glob(str(RAW / f"{dataset}_{month}_*.parquet")))
    if not matches:
        raise SystemExit(f"missing raw parquet for {dataset} {month}")
    return matches[-1]


def main() -> int:
    con = duckdb.connect()
    repo = WorkforceRepository()

    def raw_hc(month: str, col: str, val: str) -> int:
        return con.execute(
            f"select sum(cast(count as int)) from read_parquet('{parquet_for('employment', month)}') where {col} = ?",
            [val],
        ).fetchall()[0][0]

    sep_files = [
        parquet_for("separations", m)
        for m in [
            "202509", "202510", "202511", "202512", "202601", "202602", "202603",
            "202604", "202605", "202606", "202607", "202608", "202609",
        ]
    ]

    checks: list[tuple[str, int, int]] = []
    for pid, col, val in [
        ("commerce_comp", "agency_code", "CM"),
        ("census_hrbp", "agency_subelement_code", "CM63"),
        ("noaa_manager", "agency_subelement_code", "CM54"),
    ]:
        principal = get_principal(pid)
        checks.append((f"{pid} headcount 202609", raw_hc("202609", col, val), repo.headcount(principal)["rows"][0]["headcount"]))
        checks.append((f"{pid} headcount 202509", raw_hc("202509", col, val), repo.headcount(principal, as_of="202509")["rows"][0]["headcount"]))
        raw_sep = con.execute(
            f"select sum(cast(count as int)) from read_parquet({sep_files!r}, union_by_name=true) "
            f"where {col} = ? and personnel_action_effective_date_yyyymm between '202509' and '202609'",
            [val],
        ).fetchall()[0][0]
        checks.append((f"{pid} separations 13m", raw_sep, repo.attrition(principal)["summary"][0]["separations"]))

    comp = get_principal("commerce_comp")
    raw_med = con.execute(
        f"select median(try_cast(annualized_adjusted_basic_pay as int))::int "
        f"from read_parquet('{parquet_for('employment', '202609')}') "
        "where agency_code = 'CM' and occupational_group = 'COPYRIGHT, PATENT, AND TRADEMARK GROUP'"
    ).fetchall()[0][0]
    got_med = [
        r
        for r in repo.headcount(comp, group_by=["occupation_group"], include_pay=True)["rows"]
        if r["occupational_group"] == "COPYRIGHT, PATENT, AND TRADEMARK GROUP"
    ][0]["median_annual_pay"]
    checks.append(("Commerce patent group median pay", raw_med, got_med))

    raw_drp = con.execute(
        f"select sum(cast(count as int)) from read_parquet({sep_files!r}, union_by_name=true) "
        "where agency_code = 'CM' and drp_indicator = 'Y' and personnel_action_effective_date_yyyymm = '202509'"
    ).fetchall()[0][0]
    got_drp = [
        r
        for r in repo.attrition(comp, group_by="drp_indicator")["monthly"]
        if r["month"] == "202509" and r["drp_indicator"] == "Y"
    ][0]["separations"]
    checks.append(("Commerce DRP separations Sep 2025", raw_drp, got_drp))

    failures = 0
    for name, raw, got in checks:
        ok = raw == got
        failures += not ok
        print(f"{'OK  ' if ok else 'FAIL'} {name}: raw={raw} query_layer={got}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
