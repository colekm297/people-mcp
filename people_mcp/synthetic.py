"""Build a small, deterministic, fully synthetic DuckDB with the same schema as load.py.

CI runs the whole test suite against this file instead of the ~830 MB OPM download.
Every row is generated from a fixed seed: no person, count, or pay value comes from
OPM or any employer. Org codes and names are public federal org units, used only so
the RBAC fixtures (census_hrbp, commerce_comp, noaa_manager, bls_hrbp) resolve.

    python -m people_mcp.synthetic --out data/synthetic.duckdb
"""
from __future__ import annotations

import argparse
import csv
import random
import sys
import tempfile
from pathlib import Path

import duckdb

SEED = 20261206
EMPLOYMENT_MONTHS = ["202606", "202607", "202608", "202609"]
DYNAMICS_MONTHS = EMPLOYMENT_MONTHS[1:]
MONTHLY_SEPARATION_RATE = 0.015
MONTHLY_ACCESSION_RATE = 0.014

DEPARTMENTS = {"CM": "DEPARTMENT OF COMMERCE", "DL": "DEPARTMENT OF LABOR"}

# (department, sub_agency_code, sub_agency, starting headcount, profile)
SUB_AGENCIES = [
    ("CM", "CM63", "U.S. CENSUS BUREAU", 1400, "census"),
    ("CM", "CM54", "NATIONAL OCEANIC AND ATMOSPHERIC ADMINISTRATION", 1200, "noaa"),
    ("CM", "CM56", "PATENT AND TRADEMARK OFFICE", 700, "pto"),
    ("CM", "CM57", "NATIONAL INSTITUTE OF STANDARDS AND TECHNOLOGY", 350, "science"),
    ("CM", "CM55", "INTERNATIONAL TRADE ADMINISTRATION", 150, "admin"),
    ("CM", "CM53", "BUREAU OF ECONOMIC ANALYSIS", 120, "stats"),
    ("CM", "CM51", "OFFICE OF THE SECRETARY", 90, "admin"),
    ("CM", "CM61", "NATIONAL TELECOMMUNICATIONS AND INFORMATION ADMINISTRATION", 70, "admin"),
    ("CM", "CM52", "ECONOMIC DEVELOPMENT ADMINISTRATION", 60, "admin"),
    ("CM", "CM67", "BUREAU OF INDUSTRY AND SECURITY", 45, "admin"),
    ("CM", "CM64", "OFFICE OF THE INSPECTOR GENERAL", 40, "admin"),
    ("CM", "CM59", "MINORITY BUSINESS DEVELOPMENT AGENCY", 12, "admin"),
    ("DL", "DLLS", "BUREAU OF LABOR STATISTICS", 300, "stats"),
    ("DL", "DLSH", "OCCUPATIONAL SAFETY AND HEALTH ADMINISTRATION", 150, "admin"),
    ("DL", "DLWH", "WAGE AND HOUR DIVISION", 120, "admin"),
    ("DL", "DLIG", "OFFICE OF THE INSPECTOR GENERAL", 30, "admin"),
]

# code: (series, group, category)
SERIES = {
    "0303": ("MISCELLANEOUS CLERK AND ASSISTANT", "GENERAL ADMINISTRATIVE, CLERICAL, AND OFFICE SERVICES GROUP", "CLERICAL"),
    "1530": ("STATISTICS", "MATHEMATICS AND STATISTICS GROUP", "PROFESSIONAL"),
    "2210": ("INFORMATION TECHNOLOGY MANAGEMENT", "INFORMATION TECHNOLOGY GROUP", "ADMINISTRATIVE"),
    "0343": ("MANAGEMENT AND PROGRAM ANALYSIS", "GENERAL ADMINISTRATIVE, CLERICAL, AND OFFICE SERVICES GROUP", "ADMINISTRATIVE"),
    "1529": ("MATHEMATICAL STATISTICS", "MATHEMATICS AND STATISTICS GROUP", "PROFESSIONAL"),
    "1531": ("STATISTICAL ASSISTANT", "MATHEMATICS AND STATISTICS GROUP", "ADMINISTRATIVE"),
    "0301": ("MISCELLANEOUS ADMINISTRATION AND PROGRAM", "GENERAL ADMINISTRATIVE, CLERICAL, AND OFFICE SERVICES GROUP", "ADMINISTRATIVE"),
    "0150": ("GEOGRAPHY", "SOCIAL SCIENCE, PSYCHOLOGY, AND WELFARE GROUP", "PROFESSIONAL"),
    "0201": ("HUMAN RESOURCES MANAGEMENT", "HUMAN RESOURCES MANAGEMENT GROUP", "ADMINISTRATIVE"),
    "0110": ("ECONOMIST", "SOCIAL SCIENCE, PSYCHOLOGY, AND WELFARE GROUP", "PROFESSIONAL"),
    "1550": ("COMPUTER SCIENCE", "MATHEMATICS AND STATISTICS GROUP", "PROFESSIONAL"),
    "1301": ("GENERAL PHYSICAL SCIENCE", "PHYSICAL SCIENCES GROUP", "PROFESSIONAL"),
    "1340": ("METEOROLOGY", "PHYSICAL SCIENCES GROUP", "PROFESSIONAL"),
    "0401": ("GENERAL NATURAL RESOURCES MANAGEMENT AND BIOLOGICAL SCIENCES", "BIOLOGICAL SCIENCES GROUP", "PROFESSIONAL"),
    "0482": ("FISH BIOLOGY", "BIOLOGICAL SCIENCES GROUP", "PROFESSIONAL"),
    "0802": ("ENGINEERING TECHNICAL", "ENGINEERING AND ARCHITECTURE GROUP", "TECHNICAL"),
    "0855": ("ELECTRONICS ENGINEERING", "ENGINEERING AND ARCHITECTURE GROUP", "PROFESSIONAL"),
    "1224": ("PATENT EXAMINING", "COPYRIGHT, PATENT, AND TRADEMARK GROUP", "PROFESSIONAL"),
    "0905": ("GENERAL ATTORNEY", "LEGAL AND KINDRED GROUP", "PROFESSIONAL"),
    "1310": ("PHYSICS", "PHYSICAL SCIENCES GROUP", "PROFESSIONAL"),
    "0511": ("AUDITING", "ACCOUNTING AND BUDGET GROUP", "PROFESSIONAL"),
    "1801": ("GENERAL INSPECTION, INVESTIGATION, ENFORCEMENT, AND COMPLIANCE", "INVESTIGATION GROUP", "ADMINISTRATIVE"),
}

PROFILES = {
    "census": {"0303": 40, "1530": 20, "2210": 12, "0343": 8, "1529": 5, "1531": 4, "0301": 4, "0150": 3, "0201": 2, "0110": 2},
    "noaa": {"1340": 25, "1301": 20, "0401": 15, "0482": 12, "2210": 8, "0802": 8, "0343": 6, "0301": 4, "0201": 2},
    "pto": {"1224": 70, "0905": 10, "2210": 10, "0343": 6, "0301": 4},
    "science": {"1310": 35, "0855": 25, "1301": 15, "2210": 10, "0343": 10, "0301": 5},
    "stats": {"1530": 30, "0110": 25, "1529": 15, "2210": 12, "0343": 10, "0301": 8},
    "admin": {"0343": 30, "0301": 25, "2210": 15, "0201": 10, "0511": 10, "1801": 10},
}

STATES = {
    "census": {"MD": 45, "VA": 10, "DC": 8, "CA": 5, "TX": 5, "NY": 5, "IL": 4, "GA": 4, "WA": 3,
               "CO": 3, "MA": 2, "PA": 2, "AZ": 1, "NM": 0.5, "VT": 0.3, "WY": 0.3, "AK": 0.3},
    "noaa": {"MD": 30, "CO": 15, "WA": 12, "FL": 8, "VA": 8, "HI": 5, "MS": 5, "AK": 4, "NC": 4,
             "MA": 3, "OR": 2, "ME": 1, "GU": 0.3, "VI": 0.3, "ND": 0.2},
    "default": {"DC": 40, "VA": 20, "MD": 15, "CO": 5, "CA": 5, "TX": 4, "IL": 3, "GA": 3, "NY": 3,
                "MT": 0.5, "SD": 0.4},
}

SUPERVISORY = {"ALL OTHER POSITIONS": 85, "SUPERVISOR OR MANAGER": 8, "TEAM LEADER": 3,
               "SUPERVISOR (CSRA)": 2, "MANAGEMENT OFFICIAL (CSRA)": 1, "LEADER": 1}
SCHEDULES = {"FULL-TIME": 92, "PART-TIME": 4, "INTERMITTENT": 3, "FULL-TIME SEASONAL": 1}
AGES = ["20-24", "25-29", "30-34", "35-39", "40-44", "45-49", "50-54", "55-59", "60-64", "65 OR MORE"]
AGE_WEIGHTS = [2, 8, 12, 14, 15, 14, 13, 11, 8, 3]
GRADES = {f"{g:02d}": w for g, w in zip(range(4, 16), [6, 8, 6, 9, 5, 9, 6, 12, 15, 12, 8, 4])}
SEPARATION_CATEGORIES = {
    ("QUIT", "SC"): 40, ("RETIREMENT - VOLUNTARY", "SD"): 25, ("TERMINATION (EXPIRED APPT/OTHER)", "SJ"): 10,
    ("RETIREMENT - EARLY OUT", "SE"): 8, ("TRANSFER OUT - INDIVIDUAL TRANSFER", "SA"): 5,
    ("OTHER SEPARATION", "SL"): 4, ("RETIREMENT - OTHER", "SG"): 1, ("TRANSFER OUT - MASS TRANSFER", "SB"): 0.5,
}
ACCESSION_CATEGORIES = {
    ("NEW HIRE - EXCEPTED SERVICE APPOINTMENT", "AD"): 55, ("NEW HIRE - COMPETITIVE SERVICE APPOINTMENT", "AC"): 38,
    ("TRANSFER IN - INDIVIDUAL TRANSFER", "AA"): 6, ("NEW HIRE - SENIOR EXECUTIVE SERVICE (SES) APPT", "AE"): 1,
}

# Census keeps exactly three people in series 1550 so tests can exercise a selection under 5.
TINY_SERIES = ("CM63", "1550", 3)

EMPLOYMENT_COLS = [
    "period", "department_code", "department", "agency_code", "agency", "sub_agency_code", "sub_agency",
    "occupational_series_code", "occupational_series", "occupational_category", "occupational_group",
    "pay_plan_code", "pay_plan", "grade", "supervisory_status", "work_schedule", "age_bracket", "duty_state",
    "service_years", "annual_pay", "pay_redacted_by_opm", "cnt",
]
TYPES = {"service_years": "DOUBLE", "annual_pay": "INTEGER", "pay_redacted_by_opm": "BOOLEAN", "cnt": "INTEGER"}


def _pick(rng: random.Random, weights: dict) -> object:
    keys = list(weights)
    return rng.choices(keys, weights=[weights[k] for k in keys])[0]


def _person(rng: random.Random, dept: str, code: str, name: str, profile: str, series: str | None = None) -> dict:
    series = series or _pick(rng, PROFILES[profile])
    grade = _pick(rng, GRADES)
    redacted = rng.random() < 0.02
    pay = None if redacted else int((24000 + int(grade) * 9500) * rng.uniform(1.15, 1.45))
    title, group, category = SERIES[series]
    return {
        "department_code": dept, "department": DEPARTMENTS[dept], "agency_code": dept, "agency": DEPARTMENTS[dept],
        "sub_agency_code": code, "sub_agency": name,
        "occupational_series_code": series, "occupational_series": title,
        "occupational_category": category, "occupational_group": group,
        "pay_plan_code": "GS", "pay_plan": "GENERAL SCHEDULE", "grade": grade,
        "supervisory_status": _pick(rng, SUPERVISORY), "work_schedule": _pick(rng, SCHEDULES),
        "age_bracket": rng.choices(AGES, weights=AGE_WEIGHTS)[0],
        "duty_state": _pick(rng, STATES.get(profile, STATES["default"])),
        "service_years": None if rng.random() < 0.005 else round(min(rng.expovariate(1 / 11), 45), 1),
        "annual_pay": pay, "pay_redacted_by_opm": redacted, "cnt": 1,
    }


def generate(seed: int = SEED) -> dict[str, list[dict]]:
    """Return employment, separations and accessions rows, deterministically."""
    rng = random.Random(seed)
    employment: list[dict] = []
    separations: list[dict] = []
    accessions: list[dict] = []
    for dept, code, name, size, profile in SUB_AGENCIES:
        staff = [_person(rng, dept, code, name, profile) for _ in range(size)]
        pinned = []
        if code == TINY_SERIES[0]:
            pinned = [_person(rng, dept, code, name, profile, TINY_SERIES[1]) for _ in range(TINY_SERIES[2])]
        for i, month in enumerate(EMPLOYMENT_MONTHS):
            if i > 0:
                leaving = [p for p in staff if rng.random() < MONTHLY_SEPARATION_RATE]
                for p in leaving:
                    (cat, cat_code) = _pick(rng, SEPARATION_CATEGORIES)
                    separations.append({**p, "period": month, "separation_category": cat,
                                        "separation_category_code": cat_code,
                                        "drp_indicator": "Y" if rng.random() < 0.1 else "N", "file_month": month})
                gone = {id(p) for p in leaving}
                staff = [p for p in staff if id(p) not in gone]
                hires = [_person(rng, dept, code, name, profile)
                         for _ in range(sum(rng.random() < MONTHLY_ACCESSION_RATE for _ in range(size)))]
                for p in hires:
                    p["service_years"] = round(rng.uniform(0, 0.9), 1)
                    (cat, cat_code) = _pick(rng, ACCESSION_CATEGORIES)
                    accessions.append({**p, "period": month, "accession_category": cat,
                                       "accession_category_code": cat_code, "file_month": month})
                staff.extend(hires)
            employment.extend({**p, "period": month} for p in staff + pinned)
    return {"employment": employment, "separations": separations, "accessions": accessions}


def _load_table(con: duckdb.DuckDBPyConnection, name: str, cols: list[str], rows: list[dict], tmp: Path) -> None:
    path = tmp / f"{name}.csv"
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(cols)
        for r in rows:
            writer.writerow(["" if r[c] is None else r[c] for c in cols])
    types = {c: TYPES.get(c, "VARCHAR") for c in cols}
    con.execute(
        f"create table {name} as select * from read_csv(?, header=true, columns={types!r}, nullstr='')",
        [str(path)],
    )


def build(out: Path, seed: int = SEED) -> dict[str, int]:
    data = generate(seed)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp_db = out.with_suffix(".building.duckdb")
    tmp_db.unlink(missing_ok=True)
    con = duckdb.connect(str(tmp_db))
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        _load_table(con, "employment", EMPLOYMENT_COLS, data["employment"], tmp)
        _load_table(con, "separations",
                    EMPLOYMENT_COLS + ["separation_category", "separation_category_code", "drp_indicator", "file_month"],
                    data["separations"], tmp)
        _load_table(con, "accessions",
                    EMPLOYMENT_COLS + ["accession_category", "accession_category_code", "file_month"],
                    data["accessions"], tmp)
    con.execute("""create table sources (dataset varchar, period varchar, filename varchar, version integer,
                   publish_date varchar, url varchar, rows_national bigint, rows_loaded bigint)""")
    for ds in ("employment", "separations", "accessions"):
        con.execute(
            f"insert into sources select '{ds}', period, 'synthetic', 0, null, "
            f"'synthetic://people_mcp.synthetic?seed={seed}', count(*), count(*) from {ds} group by period"
        )
    con.execute("create table dynamics_dropped (dataset varchar, rows bigint, reason varchar)")
    con.execute("""
        create table orgs as
        select distinct department_code, department, agency_code, agency, sub_agency_code, sub_agency
        from employment where period = (select max(period) from employment)
    """)
    con.execute("create table load_info as select 'synthetic' as loaded_at_utc, 'CM,DL' as departments")
    counts = {t: con.execute(f"select count(*) from {t}").fetchone()[0]
              for t in ("employment", "separations", "accessions")}
    con.close()
    tmp_db.replace(out)
    return counts


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=Path("data/synthetic.duckdb"))
    ap.add_argument("--seed", type=int, default=SEED)
    args = ap.parse_args(argv)
    counts = build(args.out, args.seed)
    print(f"wrote {args.out} " + " ".join(f"{k}={v}" for k, v in counts.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
