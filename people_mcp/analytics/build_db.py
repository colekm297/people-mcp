"""Build the real-data Conversational People Analytics DuckDB (`data/analytics.duckdb`).

Integrates four 100% real public datasets (zero synthetic data):
  1. OPM Federal Workforce Data (14 monthly employment snapshots Aug 2025–Sep 2026
     + 13 monthly accessions & separations files)
  2. OPM Federal Employee Viewpoint Survey (FEVS 2024 PRDF, 674K respondents,
     officially POSTWT-weighted, non-sensitive cuts ONLY — race/gender/ethnicity/
     disability dropped on load)
  3. EEOC Official OPM-to-SOC Crosswalk + O*NET 31.1 (Job Zones, Essential Skills,
     Software Skills)
  4. Anthropic Economic Index (Dec 2026 `job_exposure.csv` observed AI task exposure)

Usage:
    python -m people_mcp.analytics.build_db --offline
    python -m people_mcp.analytics.build_db --departments ALL --offline
"""
from __future__ import annotations

import argparse
import csv
import html
import os
import re
import sys
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import duckdb

from ..config import PROJECT_ROOT
from ..load import DYNAMICS_MONTHS, EMPLOYMENT_MONTHS
from .taxonomy import (
    ACCESSION_BUCKET_SQL,
    APPOINTMENT_STABILITY_SQL,
    DEFAULT_DEPARTMENTS,
    DEPARTMENT_TO_FEVS_AGENCIES,
    FEVS_AGENCY_TO_DEPARTMENT,
    OPM_SUBAGENCY_TO_FEVS_LEVEL1,
    POST_2022_OPM_SERIES_SOC,
    RETIREMENT_RISK_SQL,
    SENIORITY_TIER_SQL,
    SEPARATION_BUCKET_SQL,
    SUPERVISORY_TIER_SQL,
    TENURE_BAND_SQL,
    WORK_SCHEDULE_GROUP_SQL,
    major_function_sql,
)

RAW_OPM = PROJECT_ROOT / "data" / "raw"
RAW_EXT = RAW_OPM / "external"
DEFAULT_ANALYTICS_DB = Path(
    os.environ.get("PEOPLE_ANALYTICS_DB", PROJECT_ROOT / "data" / "analytics.duckdb")
)

EXTERNAL_URLS = {
    "fevs_zip": "https://www.opm.gov/media/xywc4uyy/2024_opm_fevs_prdf_revised.zip",
    "onet_zip": "https://www.onetcenter.org/dl_files/database/db_31_1_csv.zip",
    "eeoc_html": "https://www.eeoc.gov/federal-sector/management-directive/eeoc-federal-sector-occupation-cross-classification-table",
    "aei_csv": "https://huggingface.co/datasets/Anthropic/EconomicIndex/resolve/main/labor_market_impacts/2026_12/job_exposure.csv",
}


def _download_if_missing(url: str, dest: Path, offline: bool) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    if offline:
        raise SystemExit(f"Missing cached external file {dest} and --offline was specified")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (PeopleAnalyticsLoader/0.2)"})
    tmp = dest.with_suffix(dest.suffix + ".part")
    with urllib.request.urlopen(req, timeout=300) as r, open(tmp, "wb") as f:
        while chunk := r.read(1 << 20):
            f.write(chunk)
    tmp.rename(dest)
    return dest


def _ensure_external_files(offline: bool) -> dict[str, Path]:
    fevs_csv = RAW_EXT / "2024_OPM_FEVS_PRDF_rv20261007.csv"
    if not fevs_csv.exists():
        fevs_zip = _download_if_missing(EXTERNAL_URLS["fevs_zip"], RAW_EXT / "fevs2024.zip", offline)
        with zipfile.ZipFile(fevs_zip) as z:
            for member in z.namelist():
                if member.endswith(".csv"):
                    RAW_EXT.mkdir(parents=True, exist_ok=True)
                    fevs_csv.write_bytes(z.read(member))
                    break
    onet_zip = _download_if_missing(EXTERNAL_URLS["onet_zip"], RAW_EXT / "onet_31_1_csv.zip", offline)
    eeoc_html = _download_if_missing(EXTERNAL_URLS["eeoc_html"], RAW_EXT / "eeoc_crosswalk.html", offline)
    aei_csv = _download_if_missing(EXTERNAL_URLS["aei_csv"], RAW_EXT / "aei_job_exposure_2026_12.csv", offline)
    return {
        "fevs_csv": fevs_csv,
        "onet_zip": onet_zip,
        "eeoc_html": eeoc_html,
        "aei_csv": aei_csv,
    }


def _parse_eeoc_crosswalk(eeoc_html_path: Path) -> dict[str, tuple[str, str]]:
    """Parse official EEOC OPM-to-2018-SOC table into {series_4digit: (soc_code, title)}."""
    txt = eeoc_html_path.read_text(encoding="utf-8", errors="replace")
    tables = re.findall(r"<table.*?</table>", txt, re.S)
    if not tables:
        raise RuntimeError(f"No crosswalk table found in {eeoc_html_path}")
    out: dict[str, tuple[str, str]] = {}
    for tr in re.findall(r"<tr.*?</tr>", tables[0], re.S)[1:]:
        cells = [
            html.unescape(re.sub(r"<.*?>", "", c)).strip()
            for c in re.findall(r"<t[hd].*?</t[hd]>", tr, re.S)
        ]
        if len(cells) >= 5:
            series = re.sub(r"[^0-9]", "", cells[0]).zfill(4)
            soc = re.sub(r"[^0-9X-]", "", cells[4])
            if series and soc:
                out[series] = (soc, cells[1].strip())
    for series, (soc, title) in POST_2022_OPM_SERIES_SOC.items():
        out.setdefault(series, (soc, title))
    return out


def _load_onet_and_aei(onet_zip: Path, aei_csv: Path) -> tuple[dict[str, float], dict[str, dict]]:
    """Load Anthropic observed AI exposure by 6-digit SOC + O*NET 31.1 job zones & skills."""
    aei_by_soc: dict[str, float] = {}
    with open(aei_csv, encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            soc = row["occ_code"].strip()
            if soc and row.get("observed_exposure") not in (None, ""):
                aei_by_soc[soc] = float(row["observed_exposure"])

    onet_by_soc: dict[str, dict] = {}
    with zipfile.ZipFile(onet_zip) as z:
        # 1. Job Zones (1-5 complexity)
        jz_acc: dict[str, list[float]] = {}
        with z.open("db_31_1_csv/job_zones.csv") as f:
            for row in csv.DictReader(line.decode("utf-8-sig") for line in f):
                soc6 = row["O*NET-SOC Code"].strip().split(".")[0]
                jz_acc.setdefault(soc6, []).append(float(row["Job Zone"]))

        # 2. Essential Skills (Importance scale IM)
        sk_acc: dict[str, dict[str, list[float]]] = {}
        with z.open("db_31_1_csv/essential_skills.csv") as f:
            for row in csv.DictReader(line.decode("utf-8-sig") for line in f):
                if row.get("Scale ID") != "IM" or row.get("Recommend Suppress") == "Y":
                    continue
                soc6 = row["O*NET-SOC Code"].strip().split(".")[0]
                name = row["Element Name"].strip()
                sk_acc.setdefault(soc6, {}).setdefault(name, []).append(float(row["Data Value"]))

        # 3. Software Skills (prioritize Hot Technology & In Demand)
        sw_acc: dict[str, dict[str, int]] = {}
        with z.open("db_31_1_csv/software_skills.csv") as f:
            for row in csv.DictReader(line.decode("utf-8-sig") for line in f):
                soc6 = row["O*NET-SOC Code"].strip().split(".")[0]
                ex = row.get("Workplace Example", "").strip()
                if not ex:
                    continue
                score = 1 + (3 if row.get("Hot Technology") == "Y" else 0) + (2 if row.get("In Demand") == "Y" else 0)
                prev = sw_acc.setdefault(soc6, {}).get(ex, 0)
                if score > prev:
                    sw_acc[soc6][ex] = score

    all_socs = set(jz_acc) | set(sk_acc) | set(sw_acc)
    for soc6 in all_socs:
        jzs = jz_acc.get(soc6, [])
        avg_jz = round(sum(jzs) / len(jzs), 2) if jzs else None
        skills_ranked = sorted(
            ((name, sum(vals) / len(vals)) for name, vals in sk_acc.get(soc6, {}).items()),
            key=lambda kv: (-kv[1], kv[0]),
        )
        top_skills = ", ".join(name for name, _ in skills_ranked[:5])
        sw_ranked = sorted(sw_acc.get(soc6, {}).items(), key=lambda kv: (-kv[1], kv[0]))
        top_sw = ", ".join(name for name, _ in sw_ranked[:5])
        onet_by_soc[soc6] = {
            "job_zone": avg_jz,
            "top_essential_skills": top_skills,
            "top_software_skills": top_sw,
        }
    return aei_by_soc, onet_by_soc


def _resolve_soc_metrics(
    soc: str,
    aei_by_soc: dict[str, float],
    onet_by_soc: dict[str, dict],
) -> tuple[str, float | None, float | None, str, str]:
    """Match 2018 SOC code (exact -> broad -> minor -> major group) cleanly."""
    if not soc:
        return ("unmatched", None, None, "", "")

    def _agg(keys: list[str]) -> tuple[float | None, float | None, str, str]:
        aei_vals = [aei_by_soc[k] for k in keys if k in aei_by_soc]
        jz_vals = [onet_by_soc[k]["job_zone"] for k in keys if k in onet_by_soc and onet_by_soc[k]["job_zone"] is not None]
        # Aggregate top skills by frequency across matched SOCs
        sk_counts: dict[str, int] = {}
        sw_counts: dict[str, int] = {}
        for k in keys:
            info = onet_by_soc.get(k)
            if not info:
                continue
            for item in [s.strip() for s in info["top_essential_skills"].split(",") if s.strip()]:
                sk_counts[item] = sk_counts.get(item, 0) + 1
            for item in [s.strip() for s in info["top_software_skills"].split(",") if s.strip()]:
                sw_counts[item] = sw_counts.get(item, 0) + 1
        top_sk = ", ".join(k for k, _ in sorted(sk_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:5])
        top_sw = ", ".join(k for k, _ in sorted(sw_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:5])
        return (
            round(sum(aei_vals) / len(aei_vals), 4) if aei_vals else None,
            round(sum(jz_vals) / len(jz_vals), 2) if jz_vals else None,
            top_sk,
            top_sw,
        )

    universe = sorted(set(aei_by_soc) | set(onet_by_soc))
    if soc in aei_by_soc or soc in onet_by_soc:
        return ("exact", *_agg([soc]))

    # Broad group prefix (e.g. 19-5010 -> 19-501, 19-30XX -> 19-30)
    clean_prefix = soc.replace("X", "").rstrip("0")
    if len(clean_prefix) >= 5:
        hits = [k for k in universe if k.startswith(clean_prefix)]
        if hits:
            return ("broad_group", *_agg(hits))

    # Minor group (first 5 chars, e.g. 43-4X -> 43-4)
    if len(soc) >= 4 and soc[3].isdigit():
        minor = soc[:4]
        hits = [k for k in universe if k.startswith(minor)]
        if hits:
            return ("minor_group", *_agg(hits))

    # Major group (first 3 chars, e.g. 25- or 49-)
    if len(soc) >= 3:
        major = soc[:3]
        hits = [k for k in universe if k.startswith(major)]
        if hits:
            return ("major_group", *_agg(hits))

    return ("unmatched", None, None, "", "")


def _build_fevs_tables(con: duckdb.DuckDBPyConnection, fevs_csv: Path, departments: tuple[str, ...] | None) -> int:
    """Load 2024 OPM FEVS PRDF (dropping ALL sensitive columns) and compute weighted scores."""
    # Helper SQL expression for official OPM percent-positive (4 or 5 on 1-5 scale, POSTWT weighted)
    def pos(q: str) -> str:
        return (
            f"100.0 * SUM(CASE WHEN try_cast({q} as integer) IN (4, 5) THEN wt ELSE 0 END) "
            f"/ NULLIF(SUM(CASE WHEN try_cast({q} as integer) BETWEEN 1 AND 5 THEN wt ELSE 0 END), 0)"
        )

    # Filter FEVS to selected departments if scoped
    if departments:
        allowed_fevs = sorted({ag for d in departments for ag in DEPARTMENT_TO_FEVS_AGENCIES.get(d, (d,))})
        where_ag = "WHERE agency IN (" + ", ".join(f"'{a}'" for a in allowed_fevs) + ")"
    else:
        where_ag = ""

    # Strictly project ONLY non-sensitive columns (NEVER select DRNO, DHISP, DSEX, DDIS)
    dept_case_lines = ["CASE agency"]
    for fevs_ag, dept in sorted(FEVS_AGENCY_TO_DEPARTMENT.items()):
        dept_case_lines.append(f"  WHEN '{fevs_ag}' THEN '{dept}'")
    dept_case_lines.append("  ELSE agency END")
    dept_case = "\n".join(dept_case_lines)

    con.execute(f"""
        CREATE TEMP TABLE fevs_clean AS
        SELECT
            {dept_case} AS department_code,
            agency AS fevs_agency_code,
            level1 AS fevs_level1,
            COALESCE(try_cast(POSTWT AS DOUBLE), 1.0) AS wt,
            CASE DSUPER
                WHEN 'A' THEN 'Non-Supervisor / Team Leader'
                WHEN 'B' THEN 'Supervisor / Manager / Executive'
                ELSE 'Unspecified'
            END AS supervisory_cut,
            CASE DFEDTEN
                WHEN 'A' THEN '10 yrs or fewer'
                WHEN 'B' THEN '11-20 yrs'
                WHEN 'C' THEN '20+ yrs'
                ELSE 'Unspecified'
            END AS tenure_cut,
            CASE DAGEGRP
                WHEN 'A' THEN 'Under 40'
                WHEN 'B' THEN '40 or Older'
                ELSE 'Unspecified'
            END AS age_cut,
            DLEAVING,
            Q1, Q2, Q3, Q4, Q5, Q6, Q7, Q10, Q13, Q14,
            Q20, Q21, Q22, Q23, Q27, Q29, Q30, Q34, Q46,
            Q48, Q49, Q50, Q51, Q52, Q54, Q57, Q58, Q59,
            Q61, Q62, Q63, Q70, Q71, Q72, Q86, Q87, Q88, Q89, Q90
        FROM read_csv_auto('{fevs_csv}', all_varchar=true)
        {where_ag}
    """)

    metrics_select = f"""
        COUNT(*)::BIGINT AS fevs_respondents,
        ROUND(SUM(wt), 1) AS weighted_n,
        ROUND((({pos('Q2')}) + ({pos('Q3')}) + ({pos('Q4')}) + ({pos('Q6')}) + ({pos('Q7')})) / 5.0, 2) AS eei_intrinsic_work,
        ROUND((({pos('Q57')}) + ({pos('Q58')}) + ({pos('Q59')}) + ({pos('Q61')}) + ({pos('Q62')})) / 5.0, 2) AS eei_leaders_lead,
        ROUND((({pos('Q48')}) + ({pos('Q50')}) + ({pos('Q51')}) + ({pos('Q52')}) + ({pos('Q54')})) / 5.0, 2) AS eei_supervisors,
        ROUND((
            (({pos('Q2')}) + ({pos('Q3')}) + ({pos('Q4')}) + ({pos('Q6')}) + ({pos('Q7')})) / 5.0 +
            (({pos('Q57')}) + ({pos('Q58')}) + ({pos('Q59')}) + ({pos('Q61')}) + ({pos('Q62')})) / 5.0 +
            (({pos('Q48')}) + ({pos('Q50')}) + ({pos('Q51')}) + ({pos('Q52')}) + ({pos('Q54')})) / 5.0
        ) / 3.0, 2) AS eei_overall,
        ROUND((({pos('Q46')}) + ({pos('Q70')}) + ({pos('Q71')}) + ({pos('Q72')})) / 4.0, 2) AS global_satisfaction,
        ROUND({pos('Q71')}, 2) AS pay_satisfaction,
        ROUND({pos('Q46')}, 2) AS org_recommend,
        ROUND((({pos('Q20')}) + ({pos('Q21')}) + ({pos('Q22')}) + ({pos('Q23')})) / 4.0, 2) AS performance_confidence,
        ROUND((({pos('Q27')}) + ({pos('Q29')}) + ({pos('Q30')})) / 3.0, 2) AS innovation_climate,
        ROUND((({pos('Q13')}) + ({pos('Q14')})) / 2.0, 2) AS autonomy,
        ROUND({pos('Q5')}, 2) AS workload_reasonable,
        ROUND((({pos('Q5')}) + ({pos('Q34')}) + ({pos('Q49')}) + ({pos('Q63')})) / 4.0, 2) AS work_life_support,
        ROUND((({pos('Q1')}) + ({pos('Q10')}) + ({pos('Q48')})) / 3.0, 2) AS learning_development,
        ROUND((({pos('Q86')}) + ({pos('Q87')}) + ({pos('Q88')}) + ({pos('Q89')}) + ({pos('Q90')})) / 5.0, 2) AS employee_experience,
        ROUND(100.0 * SUM(CASE WHEN DLEAVING IN ('B', 'C', 'D') THEN wt ELSE 0 END)
              / NULLIF(SUM(CASE WHEN DLEAVING IN ('A', 'B', 'C', 'D') THEN wt ELSE 0 END), 0), 2) AS intent_to_leave_pct,
        ROUND(100.0 * SUM(CASE WHEN DLEAVING = 'D' THEN wt ELSE 0 END)
              / NULLIF(SUM(CASE WHEN DLEAVING IN ('A', 'B', 'C', 'D') THEN wt ELSE 0 END), 0), 2) AS intent_leave_gov_pct,
        ROUND(100.0 * SUM(CASE WHEN DLEAVING = 'C' THEN wt ELSE 0 END)
              / NULLIF(SUM(CASE WHEN DLEAVING IN ('A', 'B', 'C', 'D') THEN wt ELSE 0 END), 0), 2) AS intent_transfer_pct
    """

    con.execute(f"""
        CREATE TABLE fevs_department AS
        SELECT department_code, {metrics_select}
        FROM fevs_clean
        GROUP BY department_code
    """)

    con.execute(f"""
        CREATE TABLE fevs_agency AS
        SELECT department_code, fevs_agency_code AS agency_code, {metrics_select}
        FROM fevs_clean
        GROUP BY department_code, fevs_agency_code
    """)

    con.execute(f"""
        CREATE TABLE fevs_level1_raw AS
        SELECT department_code, fevs_agency_code AS agency_code, fevs_level1, {metrics_select}
        FROM fevs_clean
        GROUP BY department_code, fevs_agency_code, fevs_level1
    """)

    # Non-sensitive FEVS cuts (supervisory tier, tenure band, age group)
    con.execute(f"""
        CREATE TABLE fevs_cuts AS
        SELECT department_code, fevs_agency_code AS agency_code, 'supervisory_tier' AS cut_dimension,
               supervisory_cut AS cut_value, {metrics_select}
        FROM fevs_clean WHERE supervisory_cut <> 'Unspecified'
        GROUP BY 1, 2, 3, 4
        UNION ALL
        SELECT department_code, fevs_agency_code AS agency_code, 'tenure_band' AS cut_dimension,
               tenure_cut AS cut_value, {metrics_select}
        FROM fevs_clean WHERE tenure_cut <> 'Unspecified'
        GROUP BY 1, 2, 3, 4
        UNION ALL
        SELECT department_code, fevs_agency_code AS agency_code, 'age_group' AS cut_dimension,
               age_cut AS cut_value, {metrics_select}
        FROM fevs_clean WHERE age_cut <> 'Unspecified'
        GROUP BY 1, 2, 3, 4
    """)

    # Persist sub-agency crosswalk table
    con.execute("CREATE TABLE fevs_subagency_crosswalk (sub_agency_code VARCHAR, fevs_level1 VARCHAR)")
    con.executemany(
        "INSERT INTO fevs_subagency_crosswalk VALUES (?, ?)",
        list(OPM_SUBAGENCY_TO_FEVS_LEVEL1.items()),
    )

    n_fevs = con.execute("SELECT COUNT(*) FROM fevs_clean").fetchone()[0]
    con.execute("DROP TABLE fevs_clean")
    return int(n_fevs)


def build(departments: tuple[str, ...] | None = DEFAULT_DEPARTMENTS, offline: bool = True, db_path: Path = DEFAULT_ANALYTICS_DB) -> None:
    """Build the full real-data analytics DuckDB with Layer 1 cubes & safe views."""
    ext = _ensure_external_files(offline=offline)

    # Locate OPM parquets
    def _find_parquets(kind: str, months: list[str]) -> list[Path]:
        found = []
        for m in months:
            hits = sorted(RAW_OPM.glob(f"{kind}_{m}_*.parquet"))
            if not hits:
                raise SystemExit(f"Missing OPM parquet for {kind} {m} in {RAW_OPM}")
            found.append(hits[-1])
        return found

    emp_files = _find_parquets("employment", EMPLOYMENT_MONTHS)
    sep_files = _find_parquets("separations", DYNAMICS_MONTHS)
    acc_files = _find_parquets("accessions", DYNAMICS_MONTHS)

    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_db = db_path.with_suffix(".building.duckdb")
    tmp_db.unlink(missing_ok=True)
    con = duckdb.connect(str(tmp_db))

    dept_filter = (
        "WHERE department_code IN (" + ", ".join(f"'{d}'" for d in departments) + ")"
        if departments
        else ""
    )
    dept_and = (
        "AND department_code IN (" + ", ".join(f"'{d}'" for d in departments) + ")"
        if departments
        else ""
    )
    fn_sql = major_function_sql("occupational_group_code", "occupational_series_code")

    print("1/6 Building occupation enrichment (EEOC + O*NET 31.1 + Anthropic Economic Index)...", flush=True)
    eeoc = _parse_eeoc_crosswalk(ext["eeoc_html"])
    aei_by_soc, onet_by_soc = _load_onet_and_aei(ext["onet_zip"], ext["aei_csv"])

    # Gather all distinct occupational series present in latest employment
    distinct_series = con.execute(
        f"SELECT DISTINCT lpad(trim(occupational_series_code), 4, '0'), occupational_series FROM read_parquet('{emp_files[-1]}')"
    ).fetchall()
    con.execute("""
        CREATE TABLE occupation_enrichment (
            occupational_series_code VARCHAR PRIMARY KEY,
            eeoc_soc_code VARCHAR,
            match_precision VARCHAR,
            observed_ai_exposure DOUBLE,
            ai_exposure_tier VARCHAR,
            job_zone DOUBLE,
            top_essential_skills VARCHAR,
            top_software_skills VARCHAR
        )
    """)
    enr_rows = []
    seen_codes = set()
    for code, _name in distinct_series:
        if not code or code in seen_codes:
            continue
        seen_codes.add(code)
        soc = eeoc.get(code, ("", ""))[0]
        precision, ai_exp, jz, sk, sw = _resolve_soc_metrics(soc, aei_by_soc, onet_by_soc)
        if code in POST_2022_OPM_SERIES_SOC and precision == "exact":
            precision = "post2022_exact"
        if ai_exp is None:
            tier = "Unmapped"
        elif ai_exp >= 0.40:
            tier = "High AI Exposure (>=40%)"
        elif ai_exp >= 0.15:
            tier = "Moderate AI Exposure (15-39%)"
        else:
            tier = "Low AI Exposure (<15%)"
        enr_rows.append((code, soc or None, precision, ai_exp, tier, jz, sk, sw))
    con.executemany("INSERT INTO occupation_enrichment VALUES (?,?,?,?,?,?,?,?)", enr_rows)

    print("2/6 Loading OPM FEVS 2024 (674K -> scoped weighted indices, non-sensitive only)...", flush=True)
    n_fevs = _build_fevs_tables(con, ext["fevs_csv"], departments)
    print(f"    Loaded {n_fevs:,} FEVS 2024 responses.", flush=True)

    print("3/6 Loading OPM separations & accessions (13 months)...", flush=True)
    sep_list = "[" + ", ".join(f"'{p}'" for p in sep_files) + "]"
    acc_list = "[" + ", ".join(f"'{p}'" for p in acc_files) + "]"

    con.execute(f"""
        CREATE TABLE separations AS
        SELECT
            s.personnel_action_effective_date_yyyymm AS period,
            s.department_code, s.department,
            s.agency_code, s.agency,
            s.agency_subelement_code AS sub_agency_code,
            s.agency_subelement AS sub_agency,
            {major_function_sql('s.occupational_group_code', 's.occupational_series_code')} AS major_function,
            lpad(trim(s.occupational_series_code), 4, '0') AS occupational_series_code,
            s.occupational_series,
            s.occupational_category,
            s.stem_occupation_type,
            s.education_level_bracket,
            s.pay_plan_code, s.grade,
            {SENIORITY_TIER_SQL} AS seniority_tier,
            {SUPERVISORY_TIER_SQL} AS supervisory_tier,
            try_cast(s.length_of_service_years AS DOUBLE) AS service_years,
            {TENURE_BAND_SQL.replace('service_years', 'try_cast(s.length_of_service_years AS DOUBLE)')} AS tenure_band,
            s.age_bracket,
            {WORK_SCHEDULE_GROUP_SQL} AS work_schedule_group,
            {APPOINTMENT_STABILITY_SQL} AS appointment_stability,
            s.duty_station_state_abbreviation AS duty_state,
            s.locality_pay_area,
            try_cast(s.annualized_adjusted_basic_pay AS INTEGER) AS annual_pay,
            s.annualized_adjusted_basic_pay = 'REDACTED' AS pay_redacted_by_opm,
            s.separation_category_code, s.separation_category,
            s.drp_indicator,
            {SEPARATION_BUCKET_SQL} AS separation_bucket,
            e.observed_ai_exposure,
            e.ai_exposure_tier,
            e.job_zone,
            COALESCE(try_cast(s."count" AS INTEGER), 1) AS cnt
        FROM read_parquet({sep_list}, union_by_name=true) s
        LEFT JOIN occupation_enrichment e
          ON lpad(trim(s.occupational_series_code), 4, '0') = e.occupational_series_code
        WHERE s.personnel_action_effective_date_yyyymm BETWEEN '{DYNAMICS_MONTHS[0]}' AND '{DYNAMICS_MONTHS[-1]}'
          {dept_and}
    """)

    con.execute(f"""
        CREATE TABLE accessions AS
        SELECT
            a.personnel_action_effective_date_yyyymm AS period,
            a.department_code, a.department,
            a.agency_code, a.agency,
            a.agency_subelement_code AS sub_agency_code,
            a.agency_subelement AS sub_agency,
            {major_function_sql('a.occupational_group_code', 'a.occupational_series_code')} AS major_function,
            lpad(trim(a.occupational_series_code), 4, '0') AS occupational_series_code,
            a.occupational_series,
            a.occupational_category,
            a.stem_occupation_type,
            a.education_level_bracket,
            a.pay_plan_code, a.grade,
            {SENIORITY_TIER_SQL} AS seniority_tier,
            {SUPERVISORY_TIER_SQL} AS supervisory_tier,
            try_cast(a.length_of_service_years AS DOUBLE) AS service_years,
            {TENURE_BAND_SQL.replace('service_years', 'try_cast(a.length_of_service_years AS DOUBLE)')} AS tenure_band,
            a.age_bracket,
            {WORK_SCHEDULE_GROUP_SQL} AS work_schedule_group,
            {APPOINTMENT_STABILITY_SQL} AS appointment_stability,
            a.duty_station_state_abbreviation AS duty_state,
            a.locality_pay_area,
            try_cast(a.annualized_adjusted_basic_pay AS INTEGER) AS annual_pay,
            a.annualized_adjusted_basic_pay = 'REDACTED' AS pay_redacted_by_opm,
            a.accession_category_code, a.accession_category,
            {ACCESSION_BUCKET_SQL} AS accession_bucket,
            a.pathways_group,
            e.observed_ai_exposure,
            e.ai_exposure_tier,
            e.job_zone,
            COALESCE(try_cast(a."count" AS INTEGER), 1) AS cnt
        FROM read_parquet({acc_list}, union_by_name=true) a
        LEFT JOIN occupation_enrichment e
          ON lpad(trim(a.occupational_series_code), 4, '0') = e.occupational_series_code
        WHERE a.personnel_action_effective_date_yyyymm BETWEEN '{DYNAMICS_MONTHS[0]}' AND '{DYNAMICS_MONTHS[-1]}'
          {dept_and}
    """)

    print("4/6 Building Layer 1 monthly pre-aggregated cubes across all 14 OPM snapshots...", flush=True)
    emp_select_cols = lambda tbl: f"""
        {tbl}.snapshot_yyyymm AS period,
        {tbl}.department_code, {tbl}.department,
        {tbl}.agency_code, {tbl}.agency,
        {tbl}.agency_subelement_code AS sub_agency_code,
        {tbl}.agency_subelement AS sub_agency,
        {fn_sql.replace('occupational_group_code', f'{tbl}.occupational_group_code').replace('occupational_series_code', f'{tbl}.occupational_series_code')} AS major_function,
        lpad(trim({tbl}.occupational_series_code), 4, '0') AS occupational_series_code,
        {tbl}.occupational_series,
        {tbl}.occupational_category,
        {tbl}.stem_occupation_type,
        {tbl}.education_level_bracket,
        {tbl}.pay_plan_code, {tbl}.grade,
        {SENIORITY_TIER_SQL.replace('pay_plan_code', f'{tbl}.pay_plan_code').replace('grade', f'{tbl}.grade')} AS seniority_tier,
        {SUPERVISORY_TIER_SQL.replace('pay_plan_code', f'{tbl}.pay_plan_code').replace('supervisory_status_code', f'{tbl}.supervisory_status_code')} AS supervisory_tier,
        try_cast({tbl}.length_of_service_years AS DOUBLE) AS service_years,
        {TENURE_BAND_SQL.replace('service_years', f'try_cast({tbl}.length_of_service_years AS DOUBLE)')} AS tenure_band,
        {tbl}.age_bracket,
        {RETIREMENT_RISK_SQL.replace('age_bracket', f'{tbl}.age_bracket').replace('service_years', f'try_cast({tbl}.length_of_service_years AS DOUBLE)')} AS retirement_risk,
        {WORK_SCHEDULE_GROUP_SQL.replace('work_schedule_code', f'{tbl}.work_schedule_code')} AS work_schedule_group,
        {APPOINTMENT_STABILITY_SQL.replace('appointment_type_code', f'{tbl}.appointment_type_code')} AS appointment_stability,
        {tbl}.bargaining_unit_status,
        {tbl}.duty_station_state_abbreviation AS duty_state,
        {tbl}.locality_pay_area,
        {tbl}.core_based_statistical_area AS metro_area,
        try_cast({tbl}.annualized_adjusted_basic_pay AS INTEGER) AS annual_pay,
        {tbl}.annualized_adjusted_basic_pay = 'REDACTED' AS pay_redacted_by_opm,
        {tbl}.veteran_indicator,
        e.observed_ai_exposure,
        e.ai_exposure_tier,
        e.job_zone,
        COALESCE(try_cast({tbl}."count" AS INTEGER), 1) AS cnt
    """

    # Build latest (Sep 2026) and start (Aug 2025) record-level snapshots for Layer 2 SQL fallback
    con.execute(f"""
        CREATE TABLE employment_latest AS
        SELECT {emp_select_cols('p')}
        FROM read_parquet('{emp_files[-1]}', union_by_name=true) p
        LEFT JOIN occupation_enrichment e
          ON lpad(trim(p.occupational_series_code), 4, '0') = e.occupational_series_code
        {dept_filter}
    """)
    con.execute(f"""
        CREATE TABLE employment_start AS
        SELECT {emp_select_cols('p')}
        FROM read_parquet('{emp_files[0]}', union_by_name=true) p
        LEFT JOIN occupation_enrichment e
          ON lpad(trim(p.occupational_series_code), 4, '0') = e.occupational_series_code
        {dept_filter}
    """)

    # Aggregate all 14 monthly employment snapshots one file at a time (low RAM, blazing fast!)
    con.execute("""
        CREATE TEMP TABLE emp_monthly_org (
            period VARCHAR, department_code VARCHAR, department VARCHAR,
            agency_code VARCHAR, agency VARCHAR, sub_agency_code VARCHAR, sub_agency VARCHAR,
            headcount BIGINT, executives_hc BIGINT, managers_hc BIGINT, team_leads_hc BIGINT, ics_hc BIGINT,
            senior_band_hc BIGINT, stem_hc BIGINT, adv_degree_hc BIGINT, retirement_risk_hc BIGINT,
            permanent_hc BIGINT, term_hc BIGINT, full_time_hc BIGINT,
            union_eligible_hc BIGINT, union_covered_hc BIGINT,
            pay_reported_hc BIGINT, pay_redacted_hc BIGINT,
            pay_sum DOUBLE, pay_median DOUBLE, pay_p25 DOUBLE, pay_p75 DOUBLE, pay_p90 DOUBLE,
            sup_pay_median DOUBLE, ic_pay_median DOUBLE,
            tenure_sum DOUBLE, tenure_n BIGINT,
            job_zone_sum DOUBLE, job_zone_n BIGINT,
            ai_exposure_sum DOUBLE, ai_exposure_n BIGINT, high_ai_hc BIGINT
        )
    """)
    con.execute("""
        CREATE TEMP TABLE emp_monthly_org_fn (
            period VARCHAR, department_code VARCHAR, department VARCHAR,
            agency_code VARCHAR, agency VARCHAR, sub_agency_code VARCHAR, sub_agency VARCHAR,
            major_function VARCHAR,
            headcount BIGINT, managers_hc BIGINT, ics_hc BIGINT,
            senior_band_hc BIGINT, stem_hc BIGINT, retirement_risk_hc BIGINT, permanent_hc BIGINT,
            pay_reported_hc BIGINT, pay_sum DOUBLE, pay_median DOUBLE,
            tenure_sum DOUBLE, tenure_n BIGINT,
            job_zone_sum DOUBLE, job_zone_n BIGINT,
            ai_exposure_sum DOUBLE, ai_exposure_n BIGINT, high_ai_hc BIGINT
        )
    """)

    for pf in emp_files:
        con.execute(f"""
            CREATE OR REPLACE TEMP VIEW cur_m AS
            SELECT {emp_select_cols('p')}
            FROM read_parquet('{pf}', union_by_name=true) p
            LEFT JOIN occupation_enrichment e
              ON lpad(trim(p.occupational_series_code), 4, '0') = e.occupational_series_code
            {dept_filter}
        """)
        con.execute("""
            INSERT INTO emp_monthly_org
            SELECT
                period, department_code, department, agency_code, agency, sub_agency_code, sub_agency,
                SUM(cnt)::BIGINT AS headcount,
                SUM(CASE WHEN supervisory_tier = 'Senior Executive' THEN cnt ELSE 0 END)::BIGINT,
                SUM(CASE WHEN supervisory_tier IN ('Senior Executive', 'Manager / Supervisor') THEN cnt ELSE 0 END)::BIGINT,
                SUM(CASE WHEN supervisory_tier = 'Team Leader' THEN cnt ELSE 0 END)::BIGINT,
                SUM(CASE WHEN supervisory_tier = 'Individual Contributor' THEN cnt ELSE 0 END)::BIGINT,
                SUM(CASE WHEN seniority_tier IN ('Executive (SES / Senior Level)', 'Senior (GS-14 / GS-15)') THEN cnt ELSE 0 END)::BIGINT,
                SUM(CASE WHEN stem_occupation_type NOT IN ('ALL OTHER OCCUPATIONS', 'UNSPECIFIED') THEN cnt ELSE 0 END)::BIGINT,
                SUM(CASE WHEN education_level_bracket IN ('MASTERS OR PROFESSIONAL DEGREE', 'DOCTORATE DEGREE') THEN cnt ELSE 0 END)::BIGINT,
                SUM(CASE WHEN retirement_risk THEN cnt ELSE 0 END)::BIGINT,
                SUM(CASE WHEN appointment_stability = 'Permanent' THEN cnt ELSE 0 END)::BIGINT,
                SUM(CASE WHEN appointment_stability = 'Term / Non-Permanent' THEN cnt ELSE 0 END)::BIGINT,
                SUM(CASE WHEN work_schedule_group = 'Full-Time' THEN cnt ELSE 0 END)::BIGINT,
                SUM(CASE WHEN bargaining_unit_status IN ('ELIGIBLE_IN_BU', 'ELIGIBLE_NOT_IN_BU') THEN cnt ELSE 0 END)::BIGINT,
                SUM(CASE WHEN bargaining_unit_status = 'ELIGIBLE_IN_BU' THEN cnt ELSE 0 END)::BIGINT,
                SUM(CASE WHEN annual_pay IS NOT NULL THEN cnt ELSE 0 END)::BIGINT,
                SUM(CASE WHEN pay_redacted_by_opm THEN cnt ELSE 0 END)::BIGINT,
                SUM(COALESCE(annual_pay, 0)::DOUBLE * cnt),
                QUANTILE_CONT(annual_pay, 0.5) FILTER (WHERE annual_pay IS NOT NULL),
                QUANTILE_CONT(annual_pay, 0.25) FILTER (WHERE annual_pay IS NOT NULL),
                QUANTILE_CONT(annual_pay, 0.75) FILTER (WHERE annual_pay IS NOT NULL),
                QUANTILE_CONT(annual_pay, 0.90) FILTER (WHERE annual_pay IS NOT NULL),
                QUANTILE_CONT(annual_pay, 0.5) FILTER (WHERE annual_pay IS NOT NULL AND supervisory_tier IN ('Senior Executive', 'Manager / Supervisor')),
                QUANTILE_CONT(annual_pay, 0.5) FILTER (WHERE annual_pay IS NOT NULL AND supervisory_tier = 'Individual Contributor'),
                SUM(COALESCE(service_years, 0) * cnt),
                SUM(CASE WHEN service_years IS NOT NULL THEN cnt ELSE 0 END)::BIGINT,
                SUM(COALESCE(job_zone, 0) * cnt),
                SUM(CASE WHEN job_zone IS NOT NULL THEN cnt ELSE 0 END)::BIGINT,
                SUM(COALESCE(observed_ai_exposure, 0) * cnt),
                SUM(CASE WHEN observed_ai_exposure IS NOT NULL THEN cnt ELSE 0 END)::BIGINT,
                SUM(CASE WHEN COALESCE(observed_ai_exposure, -1) >= 0.40 THEN cnt ELSE 0 END)::BIGINT
            FROM cur_m
            GROUP BY 1,2,3,4,5,6,7
        """)
        con.execute("""
            INSERT INTO emp_monthly_org_fn
            SELECT
                period, department_code, department, agency_code, agency, sub_agency_code, sub_agency,
                major_function,
                SUM(cnt)::BIGINT,
                SUM(CASE WHEN supervisory_tier IN ('Senior Executive', 'Manager / Supervisor') THEN cnt ELSE 0 END)::BIGINT,
                SUM(CASE WHEN supervisory_tier = 'Individual Contributor' THEN cnt ELSE 0 END)::BIGINT,
                SUM(CASE WHEN seniority_tier IN ('Executive (SES / Senior Level)', 'Senior (GS-14 / GS-15)') THEN cnt ELSE 0 END)::BIGINT,
                SUM(CASE WHEN stem_occupation_type NOT IN ('ALL OTHER OCCUPATIONS', 'UNSPECIFIED') THEN cnt ELSE 0 END)::BIGINT,
                SUM(CASE WHEN retirement_risk THEN cnt ELSE 0 END)::BIGINT,
                SUM(CASE WHEN appointment_stability = 'Permanent' THEN cnt ELSE 0 END)::BIGINT,
                SUM(CASE WHEN annual_pay IS NOT NULL THEN cnt ELSE 0 END)::BIGINT,
                SUM(COALESCE(annual_pay, 0)::DOUBLE * cnt),
                QUANTILE_CONT(annual_pay, 0.5) FILTER (WHERE annual_pay IS NOT NULL),
                SUM(COALESCE(service_years, 0) * cnt),
                SUM(CASE WHEN service_years IS NOT NULL THEN cnt ELSE 0 END)::BIGINT,
                SUM(COALESCE(job_zone, 0) * cnt),
                SUM(CASE WHEN job_zone IS NOT NULL THEN cnt ELSE 0 END)::BIGINT,
                SUM(COALESCE(observed_ai_exposure, 0) * cnt),
                SUM(CASE WHEN observed_ai_exposure IS NOT NULL THEN cnt ELSE 0 END)::BIGINT,
                SUM(CASE WHEN COALESCE(observed_ai_exposure, -1) >= 0.40 THEN cnt ELSE 0 END)::BIGINT
            FROM cur_m
            GROUP BY 1,2,3,4,5,6,7,8
        """)

    print("5/6 Joining monthly hires/separations & building multi-dimensional cubes...", flush=True)
    con.execute("""
        CREATE TABLE cube_monthly_org AS
        WITH sep_m AS (
            SELECT
                period, department_code, agency_code, sub_agency_code,
                SUM(cnt)::BIGINT AS seps_total,
                SUM(CASE WHEN separation_bucket = 'Core Voluntary Quit' THEN cnt ELSE 0 END)::BIGINT AS seps_core_vol_quit,
                SUM(CASE WHEN separation_bucket = 'Deferred Resignation (DRP)' THEN cnt ELSE 0 END)::BIGINT AS seps_drp,
                SUM(CASE WHEN drp_indicator = 'Y' AND separation_category_code = 'SC' THEN cnt ELSE 0 END)::BIGINT AS seps_drp_quit,
                SUM(CASE WHEN drp_indicator = 'Y' AND separation_category_code IN ('SD','SE','SG') THEN cnt ELSE 0 END)::BIGINT AS seps_drp_retire,
                SUM(CASE WHEN separation_bucket = 'Core Retirement' THEN cnt ELSE 0 END)::BIGINT AS seps_core_retirement,
                SUM(CASE WHEN separation_bucket = 'Involuntary / RIF' THEN cnt ELSE 0 END)::BIGINT AS seps_involuntary_rif,
                SUM(CASE WHEN separation_bucket = 'Transfer Out' THEN cnt ELSE 0 END)::BIGINT AS seps_transfer_out,
                SUM(CASE WHEN separation_bucket = 'Other Separation' THEN cnt ELSE 0 END)::BIGINT AS seps_other,
                SUM(CASE WHEN stem_occupation_type NOT IN ('ALL OTHER OCCUPATIONS', 'UNSPECIFIED') THEN cnt ELSE 0 END)::BIGINT AS seps_stem,
                SUM(CASE WHEN seniority_tier IN ('Executive (SES / Senior Level)', 'Senior (GS-14 / GS-15)') THEN cnt ELSE 0 END)::BIGINT AS seps_senior_band,
                SUM(CASE WHEN COALESCE(observed_ai_exposure, -1) >= 0.40 THEN cnt ELSE 0 END)::BIGINT AS seps_high_ai
            FROM separations
            GROUP BY 1,2,3,4
        ),
        acc_m AS (
            SELECT
                period, department_code, agency_code, sub_agency_code,
                SUM(cnt)::BIGINT AS hires_total,
                SUM(CASE WHEN accession_bucket = 'Competitive New Hire' THEN cnt ELSE 0 END)::BIGINT AS hires_competitive,
                SUM(CASE WHEN accession_bucket = 'Excepted New Hire' THEN cnt ELSE 0 END)::BIGINT AS hires_excepted,
                SUM(CASE WHEN accession_bucket = 'Senior Executive Hire' THEN cnt ELSE 0 END)::BIGINT AS hires_executive,
                SUM(CASE WHEN accession_bucket = 'Transfer In' THEN cnt ELSE 0 END)::BIGINT AS hires_transfer_in,
                SUM(CASE WHEN pathways_group IS NOT NULL THEN cnt ELSE 0 END)::BIGINT AS hires_pathways,
                SUM(CASE WHEN COALESCE(observed_ai_exposure, -1) >= 0.40 THEN cnt ELSE 0 END)::BIGINT AS hires_high_ai
            FROM accessions
            GROUP BY 1,2,3,4
        )
        SELECT
            e.*,
            CASE WHEN e.managers_hc > 0 THEN ROUND(e.ics_hc::DOUBLE / e.managers_hc, 2) END AS span_of_control,
            CASE WHEN e.tenure_n > 0 THEN ROUND(e.tenure_sum / e.tenure_n, 2) END AS avg_tenure,
            CASE WHEN e.job_zone_n > 0 THEN ROUND(e.job_zone_sum / e.job_zone_n, 2) END AS avg_job_zone,
            CASE WHEN e.ai_exposure_n > 0 THEN ROUND(e.ai_exposure_sum / e.ai_exposure_n, 4) END AS avg_ai_exposure,
            COALESCE(a.hires_total, 0)::BIGINT AS hires_total,
            COALESCE(a.hires_competitive, 0)::BIGINT AS hires_competitive,
            COALESCE(a.hires_excepted, 0)::BIGINT AS hires_excepted,
            COALESCE(a.hires_executive, 0)::BIGINT AS hires_executive,
            COALESCE(a.hires_transfer_in, 0)::BIGINT AS hires_transfer_in,
            COALESCE(a.hires_pathways, 0)::BIGINT AS hires_pathways,
            COALESCE(a.hires_high_ai, 0)::BIGINT AS hires_high_ai,
            COALESCE(s.seps_total, 0)::BIGINT AS seps_total,
            COALESCE(s.seps_core_vol_quit, 0)::BIGINT AS seps_core_vol_quit,
            COALESCE(s.seps_drp, 0)::BIGINT AS seps_drp,
            COALESCE(s.seps_drp_quit, 0)::BIGINT AS seps_drp_quit,
            COALESCE(s.seps_drp_retire, 0)::BIGINT AS seps_drp_retire,
            COALESCE(s.seps_core_retirement, 0)::BIGINT AS seps_core_retirement,
            COALESCE(s.seps_involuntary_rif, 0)::BIGINT AS seps_involuntary_rif,
            COALESCE(s.seps_transfer_out, 0)::BIGINT AS seps_transfer_out,
            COALESCE(s.seps_other, 0)::BIGINT AS seps_other,
            COALESCE(s.seps_stem, 0)::BIGINT AS seps_stem,
            COALESCE(s.seps_senior_band, 0)::BIGINT AS seps_senior_band,
            COALESCE(s.seps_high_ai, 0)::BIGINT AS seps_high_ai
        FROM emp_monthly_org e
        LEFT JOIN acc_m a USING (period, department_code, agency_code, sub_agency_code)
        LEFT JOIN sep_m s USING (period, department_code, agency_code, sub_agency_code)
    """)

    con.execute("""
        CREATE TABLE cube_monthly_org_function AS
        WITH sep_mf AS (
            SELECT
                period, department_code, agency_code, sub_agency_code, major_function,
                SUM(cnt)::BIGINT AS seps_total,
                SUM(CASE WHEN separation_bucket = 'Core Voluntary Quit' THEN cnt ELSE 0 END)::BIGINT AS seps_core_vol_quit,
                SUM(CASE WHEN separation_bucket = 'Deferred Resignation (DRP)' THEN cnt ELSE 0 END)::BIGINT AS seps_drp,
                SUM(CASE WHEN separation_bucket = 'Core Retirement' THEN cnt ELSE 0 END)::BIGINT AS seps_core_retirement,
                SUM(CASE WHEN separation_bucket = 'Involuntary / RIF' THEN cnt ELSE 0 END)::BIGINT AS seps_involuntary_rif,
                SUM(CASE WHEN separation_bucket = 'Transfer Out' THEN cnt ELSE 0 END)::BIGINT AS seps_transfer_out
            FROM separations
            GROUP BY 1,2,3,4,5
        ),
        acc_mf AS (
            SELECT
                period, department_code, agency_code, sub_agency_code, major_function,
                SUM(cnt)::BIGINT AS hires_total,
                SUM(CASE WHEN pathways_group IS NOT NULL THEN cnt ELSE 0 END)::BIGINT AS hires_pathways
            FROM accessions
            GROUP BY 1,2,3,4,5
        )
        SELECT
            e.*,
            CASE WHEN e.managers_hc > 0 THEN ROUND(e.ics_hc::DOUBLE / e.managers_hc, 2) END AS span_of_control,
            COALESCE(a.hires_total, 0)::BIGINT AS hires_total,
            COALESCE(a.hires_pathways, 0)::BIGINT AS hires_pathways,
            COALESCE(s.seps_total, 0)::BIGINT AS seps_total,
            COALESCE(s.seps_core_vol_quit, 0)::BIGINT AS seps_core_vol_quit,
            COALESCE(s.seps_drp, 0)::BIGINT AS seps_drp,
            COALESCE(s.seps_core_retirement, 0)::BIGINT AS seps_core_retirement,
            COALESCE(s.seps_involuntary_rif, 0)::BIGINT AS seps_involuntary_rif,
            COALESCE(s.seps_transfer_out, 0)::BIGINT AS seps_transfer_out
        FROM emp_monthly_org_fn e
        LEFT JOIN acc_mf a USING (period, department_code, agency_code, sub_agency_code, major_function)
        LEFT JOIN sep_mf s USING (period, department_code, agency_code, sub_agency_code, major_function)
    """)

    # Multi-dimensional snapshot cuts cube (start & latest)
    con.execute("""
        CREATE TABLE cube_snapshot_cuts AS
        SELECT
            period, department_code, department, agency_code, agency, sub_agency_code, sub_agency,
            major_function, occupational_category, stem_occupation_type, education_level_bracket,
            seniority_tier, supervisory_tier, tenure_band, age_bracket,
            work_schedule_group, appointment_stability, bargaining_unit_status,
            SUM(cnt)::BIGINT AS headcount,
            SUM(CASE WHEN annual_pay IS NOT NULL THEN cnt ELSE 0 END)::BIGINT AS pay_reported_hc,
            SUM(COALESCE(annual_pay, 0)::DOUBLE * cnt) AS pay_sum,
            QUANTILE_CONT(annual_pay, 0.5) FILTER (WHERE annual_pay IS NOT NULL) AS pay_median,
            SUM(COALESCE(service_years, 0) * cnt) AS tenure_sum,
            SUM(CASE WHEN service_years IS NOT NULL THEN cnt ELSE 0 END)::BIGINT AS tenure_n,
            SUM(COALESCE(observed_ai_exposure, 0) * cnt) AS ai_exposure_sum,
            SUM(CASE WHEN observed_ai_exposure IS NOT NULL THEN cnt ELSE 0 END)::BIGINT AS ai_exposure_n,
            SUM(COALESCE(job_zone, 0) * cnt) AS job_zone_sum,
            SUM(CASE WHEN job_zone IS NOT NULL THEN cnt ELSE 0 END)::BIGINT AS job_zone_n
        FROM (
            SELECT * FROM employment_latest
            UNION ALL
            SELECT * FROM employment_start
        ) u
        GROUP BY 1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18
    """)

    # Geographic & Locality Pay cube
    con.execute("""
        CREATE TABLE cube_geo_locality AS
        WITH emp_g AS (
            SELECT
                department_code, department, agency_code, agency, sub_agency_code, sub_agency,
                duty_state, locality_pay_area,
                SUM(cnt)::BIGINT AS headcount,
                SUM(CASE WHEN annual_pay IS NOT NULL THEN cnt ELSE 0 END)::BIGINT AS pay_reported_hc,
                SUM(COALESCE(annual_pay, 0)::DOUBLE * cnt) AS pay_sum,
                QUANTILE_CONT(annual_pay, 0.5) FILTER (WHERE annual_pay IS NOT NULL) AS pay_median
            FROM employment_latest
            GROUP BY 1,2,3,4,5,6,7,8
        ),
        sep_g AS (
            SELECT department_code, agency_code, sub_agency_code, duty_state, locality_pay_area,
                   SUM(cnt)::BIGINT AS seps_13m,
                   SUM(CASE WHEN separation_bucket = 'Deferred Resignation (DRP)' THEN cnt ELSE 0 END)::BIGINT AS drp_13m
            FROM separations
            GROUP BY 1,2,3,4,5
        ),
        acc_g AS (
            SELECT department_code, agency_code, sub_agency_code, duty_state, locality_pay_area,
                   SUM(cnt)::BIGINT AS hires_13m
            FROM accessions
            GROUP BY 1,2,3,4,5
        )
        SELECT
            e.*,
            COALESCE(a.hires_13m, 0)::BIGINT AS hires_13m,
            COALESCE(s.seps_13m, 0)::BIGINT AS seps_13m,
            COALESCE(s.drp_13m, 0)::BIGINT AS drp_13m
        FROM emp_g e
        LEFT JOIN acc_g a USING (department_code, agency_code, sub_agency_code, duty_state, locality_pay_area)
        LEFT JOIN sep_g s USING (department_code, agency_code, sub_agency_code, duty_state, locality_pay_area)
    """)

    # Sub-Function (633+ series) + Skills + AI Exposure cube
    con.execute("""
        CREATE TABLE cube_subfunction_skills AS
        WITH e_end AS (
            SELECT department_code, department, agency_code, agency, sub_agency_code, sub_agency,
                   major_function, occupational_series_code, occupational_series,
                   SUM(cnt)::BIGINT AS hc_end,
                   SUM(CASE WHEN annual_pay IS NOT NULL THEN cnt ELSE 0 END)::BIGINT AS pay_reported_hc,
                   SUM(COALESCE(annual_pay, 0)::DOUBLE * cnt) AS pay_sum,
                   QUANTILE_CONT(annual_pay, 0.5) FILTER (WHERE annual_pay IS NOT NULL) AS pay_median
            FROM employment_latest
            GROUP BY 1,2,3,4,5,6,7,8,9
        ),
        e_start AS (
            SELECT department_code, agency_code, sub_agency_code, occupational_series_code,
                   SUM(cnt)::BIGINT AS hc_start
            FROM employment_start
            GROUP BY 1,2,3,4
        ),
        s_13 AS (
            SELECT department_code, agency_code, sub_agency_code, occupational_series_code,
                   SUM(cnt)::BIGINT AS seps_13m,
                   SUM(CASE WHEN separation_bucket = 'Core Voluntary Quit' THEN cnt ELSE 0 END)::BIGINT AS core_quits_13m,
                   SUM(CASE WHEN separation_bucket = 'Deferred Resignation (DRP)' THEN cnt ELSE 0 END)::BIGINT AS drp_13m
            FROM separations
            GROUP BY 1,2,3,4
        ),
        a_13 AS (
            SELECT department_code, agency_code, sub_agency_code, occupational_series_code,
                   SUM(cnt)::BIGINT AS hires_13m
            FROM accessions
            GROUP BY 1,2,3,4
        )
        SELECT
            e.department_code, e.department, e.agency_code, e.agency,
            e.sub_agency_code, e.sub_agency, e.major_function,
            e.occupational_series_code, e.occupational_series,
            COALESCE(st.hc_start, 0)::BIGINT AS hc_start,
            e.hc_end,
            e.pay_reported_hc, e.pay_sum, e.pay_median,
            COALESCE(a.hires_13m, 0)::BIGINT AS hires_13m,
            COALESCE(s.seps_13m, 0)::BIGINT AS seps_13m,
            COALESCE(s.core_quits_13m, 0)::BIGINT AS core_quits_13m,
            COALESCE(s.drp_13m, 0)::BIGINT AS drp_13m,
            en.eeoc_soc_code, en.match_precision,
            en.observed_ai_exposure, en.ai_exposure_tier,
            en.job_zone, en.top_essential_skills, en.top_software_skills
        FROM e_end e
        LEFT JOIN e_start st USING (department_code, agency_code, sub_agency_code, occupational_series_code)
        LEFT JOIN s_13 s USING (department_code, agency_code, sub_agency_code, occupational_series_code)
        LEFT JOIN a_13 a USING (department_code, agency_code, sub_agency_code, occupational_series_code)
        LEFT JOIN occupation_enrichment en USING (occupational_series_code)
    """)

    # Org reference table + matched fevs_subagency table
    con.execute("""
        CREATE TABLE orgs AS
        SELECT DISTINCT
            e.department_code, e.department, e.agency_code, e.agency,
            e.sub_agency_code, e.sub_agency, x.fevs_level1
        FROM employment_latest e
        LEFT JOIN fevs_subagency_crosswalk x USING (sub_agency_code)
    """)

    con.execute("""
        CREATE TABLE fevs_subagency AS
        SELECT
            o.department_code, o.department, o.agency_code, o.agency,
            o.sub_agency_code, o.sub_agency,
            CASE WHEN l1.fevs_level1 IS NOT NULL THEN 'sub_agency' ELSE 'agency_fallback' END AS fevs_match_level,
            COALESCE(l1.fevs_level1, o.agency_code) AS fevs_source_code,
            COALESCE(l1.fevs_respondents, ag.fevs_respondents) AS fevs_respondents,
            COALESCE(l1.weighted_n, ag.weighted_n) AS weighted_n,
            COALESCE(l1.eei_overall, ag.eei_overall) AS eei_overall,
            COALESCE(l1.eei_leaders_lead, ag.eei_leaders_lead) AS eei_leaders_lead,
            COALESCE(l1.eei_supervisors, ag.eei_supervisors) AS eei_supervisors,
            COALESCE(l1.eei_intrinsic_work, ag.eei_intrinsic_work) AS eei_intrinsic_work,
            COALESCE(l1.global_satisfaction, ag.global_satisfaction) AS global_satisfaction,
            COALESCE(l1.pay_satisfaction, ag.pay_satisfaction) AS pay_satisfaction,
            COALESCE(l1.org_recommend, ag.org_recommend) AS org_recommend,
            COALESCE(l1.performance_confidence, ag.performance_confidence) AS performance_confidence,
            COALESCE(l1.innovation_climate, ag.innovation_climate) AS innovation_climate,
            COALESCE(l1.autonomy, ag.autonomy) AS autonomy,
            COALESCE(l1.workload_reasonable, ag.workload_reasonable) AS workload_reasonable,
            COALESCE(l1.work_life_support, ag.work_life_support) AS work_life_support,
            COALESCE(l1.learning_development, ag.learning_development) AS learning_development,
            COALESCE(l1.employee_experience, ag.employee_experience) AS employee_experience,
            COALESCE(l1.intent_to_leave_pct, ag.intent_to_leave_pct) AS intent_to_leave_pct,
            COALESCE(l1.intent_leave_gov_pct, ag.intent_leave_gov_pct) AS intent_leave_gov_pct,
            COALESCE(l1.intent_transfer_pct, ag.intent_transfer_pct) AS intent_transfer_pct
        FROM orgs o
        LEFT JOIN fevs_level1_raw l1
          ON o.fevs_level1 = l1.fevs_level1 AND o.agency_code = l1.agency_code
        LEFT JOIN fevs_agency ag
          ON o.agency_code = ag.agency_code
    """)

    print("6/6 Creating safe whitelisted views & recording provenance...", flush=True)
    con.execute("CREATE VIEW v_emp_latest AS SELECT * FROM employment_latest")
    con.execute("CREATE VIEW v_emp_start AS SELECT * FROM employment_start")
    con.execute("CREATE VIEW v_separations AS SELECT * FROM separations")
    con.execute("CREATE VIEW v_accessions AS SELECT * FROM accessions")
    con.execute("CREATE VIEW v_cube_monthly_org AS SELECT * FROM cube_monthly_org")
    con.execute("CREATE VIEW v_cube_monthly_org_function AS SELECT * FROM cube_monthly_org_function")
    con.execute("CREATE VIEW v_cube_snapshot_cuts AS SELECT * FROM cube_snapshot_cuts")
    con.execute("CREATE VIEW v_fevs_subagency AS SELECT * FROM fevs_subagency")
    con.execute("CREATE VIEW v_skills_ai AS SELECT * FROM cube_subfunction_skills")

    # Drop temp helper tables
    con.execute("DROP VIEW IF EXISTS cur_m")
    con.execute("DROP TABLE IF EXISTS emp_monthly_org")
    con.execute("DROP TABLE IF EXISTS emp_monthly_org_fn")

    hc_start = con.execute("SELECT SUM(cnt) FROM employment_start").fetchone()[0]
    hc_end = con.execute("SELECT SUM(cnt) FROM employment_latest").fetchone()[0]
    n_seps = con.execute("SELECT SUM(cnt) FROM separations").fetchone()[0]
    n_accs = con.execute("SELECT SUM(cnt) FROM accessions").fetchone()[0]
    n_sub_fevs = con.execute("SELECT COUNT(*) FROM fevs_subagency WHERE fevs_match_level = 'sub_agency'").fetchone()[0]

    con.execute("""
        CREATE TABLE analytics_build_info (
            built_at_utc VARCHAR,
            departments VARCHAR,
            period_start VARCHAR,
            period_end VARCHAR,
            employees_start BIGINT,
            employees_latest BIGINT,
            accessions_13m BIGINT,
            separations_13m BIGINT,
            fevs_2024_respondents BIGINT,
            fevs_matched_subagencies BIGINT
        )
    """)
    con.execute(
        "INSERT INTO analytics_build_info VALUES (?,?,?,?,?,?,?,?,?,?)",
        [
            datetime.now(timezone.utc).isoformat(timespec="seconds"),
            ",".join(departments) if departments else "ALL",
            EMPLOYMENT_MONTHS[0],
            EMPLOYMENT_MONTHS[-1],
            int(hc_start),
            int(hc_end),
            int(n_accs),
            int(n_seps),
            int(n_fevs),
            int(n_sub_fevs),
        ],
    )
    con.close()
    tmp_db.replace(db_path)

    size_mb = db_path.stat().st_size / (1024 * 1024)
    print(
        f"DONE: {db_path} ({size_mb:.1f} MB) | "
        f"HC {hc_start:,} -> {hc_end:,} | Acc {n_accs:,} | Sep {n_seps:,} | "
        f"FEVS {n_fevs:,} ({n_sub_fevs} exact matched bureaus)",
        flush=True,
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build Conversational People Analytics DuckDB")
    ap.add_argument(
        "--departments",
        default=",".join(DEFAULT_DEPARTMENTS),
        help="Comma-separated department codes or ALL (default: DOD,HS,TR,HE,AG,CM,DL)",
    )
    ap.add_argument("--offline", action="store_true", help="Use cached files only")
    ap.add_argument("--db", type=Path, default=DEFAULT_ANALYTICS_DB, help="Output DuckDB path")
    args = ap.parse_args(argv)
    depts = None if args.departments.strip().upper() == "ALL" else tuple(
        d.strip().upper() for d in args.departments.split(",") if d.strip()
    )
    build(departments=depts, offline=args.offline, db_path=args.db)
    return 0


if __name__ == "__main__":
    sys.exit(main())
