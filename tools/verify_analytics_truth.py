"""Compare read-only analytics facts and public aggregates with the local raw release."""
from __future__ import annotations

import csv
import math
import os
import re
import sys
from pathlib import Path
from statistics import mean

import duckdb

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
DATA = ROOT / "data"
RAW = DATA / "raw"
EXT = RAW / "external"
DEPTS = ("AG", "CM", "DL", "DOD", "HE", "HS", "NN", "TR")
MONTHS = [str(m) for m in (*range(202509, 202513), *range(202601, 202610))]
ENGAGEMENT = (tuple("12345"), tuple("45"))
LEAVING = (tuple("ABCD"), tuple("BCD"))
SURVEYS = {
    2022: "2022_OPM_FEVS_PRDF_revised.csv",
    2023: "2023_OPM_FEVS_PRDF_Redacted.csv",
    2024: "2024_OPM_FEVS_PRDF_rv20261007.csv",
}


def parquet(prefix, months):
    files = []
    for month in months:
        matches = list(RAW.glob(f"{prefix}_{month}_*.parquet"))
        if len(matches) != 1:
            raise ValueError(f"{prefix} {month}: expected one raw file, got {len(matches)}")
        files.append(str(matches[0]))
    return files


def workforce(db, errors):
    # Raw count is a frequency, not necessarily one person per parquet record.
    raw = {}
    for label, months, measures in [
        ("employment", ["202508"], ""),
        ("employment", ["202609"], """, sum(n * (try_cast(annualized_adjusted_basic_pay
            AS DOUBLE) IS NOT NULL)::INT)"""),
        ("separations", MONTHS, """, sum(n) FILTER (drp_indicator='Y'),
            sum(n) FILTER (drp_indicator!='Y' AND separation_category_code='SC')"""),
        ("accessions", MONTHS, ""),
    ]:
        # Release files also contain late actions effective before the window.
        period = "snapshot_yyyymm" if label == "employment" else "personnel_action_effective_date_yyyymm"
        rows = db.execute(f"""
            WITH src AS (SELECT *, "count"::BIGINT AS n FROM read_parquet(?, union_by_name=true))
            SELECT department_code, sum(n) {measures} FROM src
            WHERE department_code IN ? AND {period} IN ? GROUP BY 1
        """, [parquet(label, months), list(DEPTS), months]).fetchall()
        for dept, *values in rows:
            raw.setdefault(dept, []).extend(values)

    facts = """
        WITH starts AS (SELECT department_code, sum(cnt) FROM employment_start GROUP BY 1),
        ends AS (SELECT department_code, sum(cnt), sum(cnt * (annual_pay IS NOT NULL)::INT)
                 FROM employment_latest GROUP BY 1),
        exits AS (SELECT department_code, sum(cnt), sum(cnt) FILTER (drp_indicator='Y'),
                  sum(cnt) FILTER (drp_indicator!='Y' AND separation_category_code='SC')
                  FROM separations GROUP BY 1),
        hires AS (SELECT department_code, sum(cnt) FROM accessions GROUP BY 1)
        SELECT * FROM starts FULL JOIN ends USING(department_code)
        FULL JOIN exits USING(department_code) FULL JOIN hires USING(department_code)
    """
    cube = """
        SELECT department_code, sum(headcount) FILTER(period='202508'),
               sum(headcount) FILTER(period='202609'), sum(pay_reported_hc) FILTER(period='202609'),
               sum(seps_total), sum(seps_drp), sum(seps_core_vol_quit), sum(hires_total)
        FROM {source} WHERE period BETWEEN '202508' AND '202609' {cut} GROUP BY 1
    """
    names = "start end reported_pay separations DRP core_quits accessions".split()
    print("dept", *names)
    for dept in DEPTS:
        if len(raw.get(dept, [])) != len(names):
            raise ValueError(f"{dept}: missing raw workforce measures")
        print(dept, *raw[dept])
    layers = {"facts": facts}
    for table in ("cube_monthly_org", "cube_monthly_org_function"):
        layers[table] = cube.format(source=table, cut="")
    from people_mcp.analytics.registry import MONTHLY_CUT_COLUMNS
    for cut in MONTHLY_CUT_COLUMNS:
        layers[f"cube_monthly_cuts.{cut}"] = cube.format(
            source="cube_monthly_cuts", cut=f"AND cut_type='{cut}'"
        )
    for layer, query in layers.items():
        actual = {d: values for d, *values in db.execute(query).fetchall()}
        if set(actual) != set(DEPTS):
            errors.append(f"{layer}: unexpected/missing departments {set(actual) ^ set(DEPTS)}")
        for dept in DEPTS:
            for key, expected, got in zip(names, raw[dept], actual.get(dept, [])):
                if expected != got:
                    errors.append(f"{layer} {dept} {key}: raw {expected}, stored {got}")
    for i, expected in enumerate((1319480, 1180033)):
        total = sum(row[i] for row in raw.values())
        if total != expected:
            errors.append(f"{names[i]} headcount: expected {expected}, raw {total}")
    for dept in ("DOD", "CM"):
        pct = 100 * raw[dept][2] / raw[dept][1]
        print(f"{dept} pay coverage {pct:.4f}%")
        if (dept == "DOD" and pct != 0) or (dept == "CM" and pct <= 98):
            errors.append(f"{dept} unexpected pay coverage {pct}%")


def surveys(db, errors):
    metrics = "eei_overall, eei_leaders_lead, intent_to_leave_pct"
    for year, file in SURVEYS.items():
        # Each question has its own valid-response denominator. Average item scores
        # equally rather than pooling all responses or averaging respondent scores.
        leaders = [55, 56, 57, 59, 60] if year == 2022 else [57, 58, 59, 61, 62]
        supervisors = [46, 48, 49, 50, 52] if year == 2022 else [48, 50, 51, 52, 54]
        items = leaders + supervisors + [2, 3, 4, 6, 7]
        fields = ", ".join(f"Q{i}" for i in items)
        groups = {"CM": [], "TR": []}
        if year == 2024:
            groups["CM63"] = []
        level = "level1" if year == 2024 else "NULL"
        rows = db.execute(f"""
            SELECT agency, {level}, POSTWT::DOUBLE, {fields}, DLEAVING
            FROM read_csv(?, header=true, all_varchar=true)
            WHERE agency IN ('CM','TR')
        """, [str(EXT / file)]).fetchall()
        for dept, bureau, *record in rows:
            groups[dept].append(record)
            if dept == "CM" and bureau == "CM03":
                groups["CM63"].append(record)
        for code, records in groups.items():
            num = [0.] * 16
            den = [0.] * 16
            if not records:
                raise ValueError(f"{year} {code}: no raw survey responses")
            for record in records:
                weight = record[0]
                if not weight or not math.isfinite(weight) or weight < 0:
                    raise ValueError(f"{year} {code}: invalid POSTWT")
                for i, answer in enumerate(record[1:]):
                    valid, positive = LEAVING if i == 15 else ENGAGEMENT
                    if answer in valid:
                        den[i] += weight
                        if answer in positive:
                            num[i] += weight
            scores = [100 * n / d for n, d in zip(num, den)]
            expected = (mean(scores[:15]), mean(scores[:5]), scores[-1])
            print(year, code, *(round(x, 3) for x in expected))
            if code == "CM63":
                source = "fevs_subagency WHERE sub_agency_code='CM63' AND fevs_source_code='CM03'"
            else:
                source = f"fevs_history_department WHERE survey_year={year} AND department_code='{code}'"
            stored = db.execute(f"SELECT {metrics} FROM {source}").fetchall()
            if len(stored) != 1:
                errors.append(f"{year} {code}: expected one match, got {len(stored)}")
                continue
            for key, ref, got in zip(metrics.split(", "), expected, stored[0]):
                if got is None or not math.isclose(ref, got, abs_tol=.02, rel_tol=0):
                    errors.append(f"{year} {code} {key}: raw {ref:.5f}, stored {got}")


def audit(db, errors):
    with (EXT / "aei_job_exposure_2026_12.csv").open(newline="") as file:
        expected = [("15-2051", float(r["observed_exposure"])) for r in csv.DictReader(file)
                    if r["occ_code"] == "15-2051"]
    actual = db.execute("""SELECT eeoc_soc_code, observed_ai_exposure
        FROM occupation_enrichment WHERE occupational_series_code='1560'""").fetchall()
    if len(expected) != 1 or actual != expected:
        errors.append(f"1560 Data Science: raw {expected}, stored {actual}")
    print("1560 Data Science", actual)
    forbidden = re.compile(
        r"(^|_)(drno|dhisp|dsex|ddis|drace|dethnic|dgender|race|racial|ethnic(ity)?|"
        r"hispanic|sex|gender|disabilit(y|ies)|disabled)(code|status|indicator|flag|group|id|\d+)?(_|$)", re.I)
    columns = db.execute("SELECT table_schema, table_name, column_name FROM information_schema.columns").fetchall()
    for schema, table, name in columns:
        if forbidden.search(re.sub(r"([a-z])([A-Z])", r"\1_\2", name)):
            errors.append(f"sensitive column {schema}.{table}.{name}")
    print(f"Checked {len(columns)} table/view columns")


def main():
    errors = []
    db_path = Path(os.environ.get("PEOPLE_ANALYTICS_DB", str(DATA / "analytics.duckdb")))
    with duckdb.connect(str(db_path), read_only=True) as db:
        for check in (workforce, surveys, audit):
            try:
                check(db, errors)
            except (duckdb.Error, OSError, ValueError, ZeroDivisionError) as exc:
                errors.append(f"{check.__name__}: {exc}")
    for error in errors:
        print("FAIL", error, file=sys.stderr)
    if not errors:
        print("PASS: raw analytics reconciliation")
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main())
