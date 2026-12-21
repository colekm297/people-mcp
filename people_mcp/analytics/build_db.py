"""Build the flagship real-data Conversational People Analytics DuckDB (`data/analytics.duckdb`).

Integrates four 100% real public datasets (zero synthetic data):
  1. OPM Federal Workforce Data (14 monthly employment snapshots Aug 2025–Sep 2026
     + 13 monthly accessions & separations files) across 7 departments (parameterized
     so `--departments ALL` scales cleanly to all 123 federal departments).
  2. OPM Federal Employee Viewpoint Survey (3-year weighted history: 2022, 2023, 2024
     PRDFs — >1.25M scoped weighted responses, 86 exact matched bureaus in 2024,
     plus 2022->2024 climate momentum; ALL sensitive columns dropped on load).
  3. EEOC Official OPM-to-SOC Crosswalk + O*NET 31.1 (Job Zones, Essential Skills,
     Software Skills).
  4. Anthropic Economic Index (Dec 2026 `job_exposure.csv` & `task_penetration.csv`
     + `automation_vs_augmentation_by_task.csv` for task-level AI exposure and
     automation vs. augmentation split).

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
    "fevs2024_zip": "https://www.opm.gov/media/xywc4uyy/2024_opm_fevs_prdf_revised.zip",
    "fevs2023_zip": "https://www.opm.gov/media/knpbcml4/2023_opm_fevs_prdf_revised.zip",
    "fevs2022_zip": "https://www.opm.gov/media/wiohpimz/2022_opm_fevs_prdf_revised.zip",
    "onet_zip": "https://www.onetcenter.org/dl_files/database/db_31_1_csv.zip",
    "eeoc_html": "https://www.eeoc.gov/federal-sector/management-directive/eeoc-federal-sector-occupation-cross-classification-table",
    "aei_job_csv": "https://huggingface.co/datasets/Anthropic/EconomicIndex/resolve/main/labor_market_impacts/2026_12/job_exposure.csv",
    "aei_task_pen_csv": "https://huggingface.co/datasets/Anthropic/EconomicIndex/resolve/main/labor_market_impacts/2026_12/task_penetration.csv",
    "aei_task_match_csv": "https://huggingface.co/datasets/Anthropic/EconomicIndex/resolve/main/labor_market_impacts/2026_12/task_matches.csv",
    "aei_auto_aug_csv": "https://huggingface.co/datasets/Anthropic/EconomicIndex/resolve/main/release_2025_03_27/automation_vs_augmentation_by_task.csv",
}


def _download_if_missing(url: str, dest: Path, offline: bool) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    if offline:
        raise SystemExit(f"Missing cached external file {dest} and --offline was specified")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (PeopleAnalyticsLoader/0.3)"})
    tmp = dest.with_suffix(dest.suffix + ".part")
    with urllib.request.urlopen(req, timeout=300) as r, open(tmp, "wb") as f:
        while chunk := r.read(1 << 20):
            f.write(chunk)
    tmp.rename(dest)
    return dest


def _ensure_external_files(offline: bool) -> dict[str, Path | None]:
    fevs2024 = RAW_EXT / "2024_OPM_FEVS_PRDF_rv20261007.csv"
    fevs2023 = RAW_EXT / "2023_OPM_FEVS_PRDF_Redacted.csv"
    fevs2022 = RAW_EXT / "2022_OPM_FEVS_PRDF_revised.csv"
    for key, target in [("fevs2024_zip", fevs2024), ("fevs2023_zip", fevs2023), ("fevs2022_zip", fevs2022)]:
        if not target.exists() and not offline:
            zp = _download_if_missing(EXTERNAL_URLS[key], RAW_EXT / f"{key}.zip", offline)
            with zipfile.ZipFile(zp) as z:
                for member in z.namelist():
                    if member.endswith(".csv"):
                        target.write_bytes(z.read(member))
                        break
    if not fevs2024.exists():
        raise SystemExit(f"Missing required {fevs2024}")

    return {
        "fevs2024": fevs2024,
        "fevs2023": fevs2023 if fevs2023.exists() else None,
        "fevs2022": fevs2022 if fevs2022.exists() else None,
        "onet_zip": _download_if_missing(EXTERNAL_URLS["onet_zip"], RAW_EXT / "onet_31_1_csv.zip", offline),
        "eeoc_html": _download_if_missing(EXTERNAL_URLS["eeoc_html"], RAW_EXT / "eeoc_crosswalk.html", offline),
        "aei_job_csv": _download_if_missing(EXTERNAL_URLS["aei_job_csv"], RAW_EXT / "aei_job_exposure_2026_12.csv", offline),
        "aei_task_pen_csv": (RAW_EXT / "aei_task_penetration_2026_12.csv") if (RAW_EXT / "aei_task_penetration_2026_12.csv").exists() else None,
        "aei_task_match_csv": (RAW_EXT / "aei_task_matches_2026_12.csv") if (RAW_EXT / "aei_task_matches_2026_12.csv").exists() else None,
        "aei_auto_aug_csv": (RAW_EXT / "aei_auto_aug_by_task.csv") if (RAW_EXT / "aei_auto_aug_by_task.csv").exists() else None,
    }


def _parse_eeoc_crosswalk(eeoc_html_path: Path) -> dict[str, tuple[str, str]]:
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


def _norm_task(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def _load_onet_and_aei(ext: dict[str, Path | None]) -> tuple[dict[str, float], dict[str, dict], dict[str, list[dict]]]:
    """Load Anthropic job exposure, task penetration, automation vs augmentation, & O*NET 31.1."""
    aei_by_soc: dict[str, float] = {}
    with open(ext["aei_job_csv"], encoding="utf-8-sig") as f:  # type: ignore[arg-type]
        for row in csv.DictReader(f):
            soc = row["occ_code"].strip()
            if soc and row.get("observed_exposure") not in (None, ""):
                aei_by_soc[soc] = float(row["observed_exposure"])

    # Task-level penetration (Dec 2026) + Automation vs. Augmentation (Mar 2025)
    task_pen: dict[str, float] = {}
    if ext["aei_task_pen_csv"]:
        with open(ext["aei_task_pen_csv"], encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                k = _norm_task(row.get("task", ""))
                if k and row.get("penetration") not in (None, ""):
                    task_pen[k] = float(row["penetration"])

    task_auto_aug: dict[str, tuple[float, float]] = {}
    if ext["aei_auto_aug_csv"]:
        with open(ext["aei_auto_aug_csv"], encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                k = _norm_task(row.get("task_name", ""))
                if not k:
                    continue
                auto = float(row.get("directive") or 0) + float(row.get("feedback_loop") or 0)
                aug = float(row.get("task_iteration") or 0) + float(row.get("validation") or 0) + float(row.get("learning") or 0)
                tot = auto + aug
                if tot > 0.05:
                    task_auto_aug[k] = (auto / tot, aug / tot)

    # Map tasks to 6-digit SOC via O*NET 31.1 task_statements.csv + task_matches.csv
    tasks_by_soc: dict[str, list[dict]] = {}
    onet_by_soc: dict[str, dict] = {}
    with zipfile.ZipFile(ext["onet_zip"]) as z:  # type: ignore[arg-type]
        jz_acc: dict[str, list[float]] = {}
        with z.open("db_31_1_csv/job_zones.csv") as f:
            for row in csv.DictReader(line.decode("utf-8-sig") for line in f):
                soc6 = row["O*NET-SOC Code"].strip().split(".")[0]
                jz_acc.setdefault(soc6, []).append(float(row["Job Zone"]))

        sk_acc: dict[str, dict[str, list[float]]] = {}
        with z.open("db_31_1_csv/essential_skills.csv") as f:
            for row in csv.DictReader(line.decode("utf-8-sig") for line in f):
                if row.get("Scale ID") != "IM" or row.get("Recommend Suppress") == "Y":
                    continue
                soc6 = row["O*NET-SOC Code"].strip().split(".")[0]
                sk_acc.setdefault(soc6, {}).setdefault(row["Element Name"].strip(), []).append(float(row["Data Value"]))

        sw_acc: dict[str, dict[str, int]] = {}
        with z.open("db_31_1_csv/software_skills.csv") as f:
            for row in csv.DictReader(line.decode("utf-8-sig") for line in f):
                soc6 = row["O*NET-SOC Code"].strip().split(".")[0]
                ex = row.get("Workplace Example", "").strip()
                if not ex:
                    continue
                score = 1 + (3 if row.get("Hot Technology") == "Y" else 0) + (2 if row.get("In Demand") == "Y" else 0)
                if score > sw_acc.setdefault(soc6, {}).get(ex, 0):
                    sw_acc[soc6][ex] = score

        # O*NET task statements joined with Anthropic task penetration & automation/augmentation
        seen_soc_task: set[tuple[str, str]] = set()
        with z.open("db_31_1_csv/task_statements.csv") as f:
            for row in csv.DictReader(line.decode("utf-8-sig") for line in f):
                soc6 = row["O*NET-SOC Code"].strip().split(".")[0]
                task_txt = row.get("Task", "").strip()
                nk = _norm_task(task_txt)
                if not nk or (soc6, nk) in seen_soc_task:
                    continue
                pen = task_pen.get(nk)
                aa = task_auto_aug.get(nk)
                if pen is not None or aa is not None:
                    seen_soc_task.add((soc6, nk))
                    tasks_by_soc.setdefault(soc6, []).append({
                        "task": task_txt,
                        "penetration": round(pen * 100.0, 2) if pen is not None else None,
                        "automation_pct": round(aa[0] * 100.0, 1) if aa else None,
                        "augmentation_pct": round(aa[1] * 100.0, 1) if aa else None,
                    })

    # Compute occupation-level automation vs. augmentation shares from matched tasks
    all_socs = set(jz_acc) | set(sk_acc) | set(sw_acc) | set(tasks_by_soc)
    for soc6 in all_socs:
        jzs = jz_acc.get(soc6, [])
        avg_jz = round(sum(jzs) / len(jzs), 2) if jzs else None
        skills_ranked = sorted(
            ((name, sum(vals) / len(vals)) for name, vals in sk_acc.get(soc6, {}).items()),
            key=lambda kv: (-kv[1], kv[0]),
        )
        sw_ranked = sorted(sw_acc.get(soc6, {}).items(), key=lambda kv: (-kv[1], kv[0]))
        tlist = tasks_by_soc.get(soc6, [])
        tlist.sort(key=lambda t: (t["penetration"] if t["penetration"] is not None else -1.0), reverse=True)
        aa_tasks = [t for t in tlist if t["automation_pct"] is not None]
        avg_auto = round(sum(t["automation_pct"] for t in aa_tasks) / len(aa_tasks), 1) if aa_tasks else None
        avg_aug = round(sum(t["augmentation_pct"] for t in aa_tasks) / len(aa_tasks), 1) if aa_tasks else None
        onet_by_soc[soc6] = {
            "job_zone": avg_jz,
            "top_essential_skills": ", ".join(name for name, _ in skills_ranked[:5]),
            "top_software_skills": ", ".join(name for name, _ in sw_ranked[:5]),
            "automation_share_pct": avg_auto,
            "augmentation_share_pct": avg_aug,
            "top_ai_tasks": tlist[:5],
        }
    return aei_by_soc, onet_by_soc, tasks_by_soc


def _resolve_soc_metrics(
    soc: str,
    aei_by_soc: dict[str, float],
    onet_by_soc: dict[str, dict],
) -> tuple[str, float | None, float | None, str, str, float | None, float | None, list[dict]]:
    if not soc:
        return ("unmatched", None, None, "", "", None, None, [])

    def _agg(keys: list[str]):
        aei_vals = [aei_by_soc[k] for k in keys if k in aei_by_soc]
        jz_vals = [onet_by_soc[k]["job_zone"] for k in keys if k in onet_by_soc and onet_by_soc[k]["job_zone"] is not None]
        auto_vals = [onet_by_soc[k]["automation_share_pct"] for k in keys if k in onet_by_soc and onet_by_soc[k]["automation_share_pct"] is not None]
        aug_vals = [onet_by_soc[k]["augmentation_share_pct"] for k in keys if k in onet_by_soc and onet_by_soc[k]["augmentation_share_pct"] is not None]
        sk_counts: dict[str, int] = {}
        sw_counts: dict[str, int] = {}
        tasks_pool: list[dict] = []
        seen_t: set[str] = set()
        for k in keys:
            info = onet_by_soc.get(k)
            if not info:
                continue
            for item in [s.strip() for s in info["top_essential_skills"].split(",") if s.strip()]:
                sk_counts[item] = sk_counts.get(item, 0) + 1
            for item in [s.strip() for s in info["top_software_skills"].split(",") if s.strip()]:
                sw_counts[item] = sw_counts.get(item, 0) + 1
            for t in info.get("top_ai_tasks", []):
                if t["task"] not in seen_t:
                    seen_t.add(t["task"])
                    tasks_pool.append(t)
        tasks_pool.sort(key=lambda t: (t["penetration"] if t["penetration"] is not None else -1.0), reverse=True)
        return (
            round(sum(aei_vals) / len(aei_vals), 4) if aei_vals else None,
            round(sum(jz_vals) / len(jz_vals), 2) if jz_vals else None,
            ", ".join(k for k, _ in sorted(sk_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:5]),
            ", ".join(k for k, _ in sorted(sw_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:5]),
            round(sum(auto_vals) / len(auto_vals), 1) if auto_vals else None,
            round(sum(aug_vals) / len(aug_vals), 1) if aug_vals else None,
            tasks_pool[:5],
        )

    universe = sorted(set(aei_by_soc) | set(onet_by_soc))
    if soc in aei_by_soc or soc in onet_by_soc:
        return ("exact", *_agg([soc]))
    clean_prefix = soc.replace("X", "").rstrip("0")
    if len(clean_prefix) >= 5:
        hits = [k for k in universe if k.startswith(clean_prefix)]
        if hits:
            return ("broad_group", *_agg(hits))
    if len(soc) >= 4 and soc[3].isdigit():
        hits = [k for k in universe if k.startswith(soc[:4])]
        if hits:
            return ("minor_group", *_agg(hits))
    if len(soc) >= 3:
        hits = [k for k in universe if k.startswith(soc[:3])]
        if hits:
            return ("major_group", *_agg(hits))
    return ("unmatched", None, None, "", "", None, None, [])


def _fevs_metrics_sql(year: int) -> str:
    """Official OPM POSTWT-weighted percent-positive formulas with exact year item numbers."""
    def pos(q: str) -> str:
        return (
            f"100.0 * SUM(CASE WHEN try_cast({q} AS INTEGER) IN (4, 5) THEN wt ELSE 0 END) "
            f"/ NULLIF(SUM(CASE WHEN try_cast({q} AS INTEGER) BETWEEN 1 AND 5 THEN wt ELSE 0 END), 0)"
        )

    if year == 2022:
        # Verified directly from 2022_OPM_FEVS_PRDF_Codebook_r2.xlsx
        sup_qs = ("Q46", "Q48", "Q49", "Q50", "Q52")
        lead_qs = ("Q55", "Q56", "Q57", "Q59", "Q60")
        gs_qs = ("Q43", "Q68", "Q69", "Q70")
        pay_q, rec_q = "Q69", "Q43"
        pc_qs = ("Q19", "Q20", "Q21", "Q22")
        inn_qs = ("Q26", "Q28", "Q29")
        aut_qs = ("Q13", "Q14")
        wl_qs = ("Q5", "Q33", "Q47", "Q61")
        ld_qs = ("Q1", "Q10", "Q46")
    else:
        # 2023 and 2024 share identical official item numbering
        sup_qs = ("Q48", "Q50", "Q51", "Q52", "Q54")
        lead_qs = ("Q57", "Q58", "Q59", "Q61", "Q62")
        gs_qs = ("Q46", "Q70", "Q71", "Q72")
        pay_q, rec_q = "Q71", "Q46"
        pc_qs = ("Q20", "Q21", "Q22", "Q23")
        inn_qs = ("Q27", "Q29", "Q30")
        aut_qs = ("Q13", "Q14")
        wl_qs = ("Q5", "Q34", "Q49", "Q63")
        ld_qs = ("Q1", "Q10", "Q48")

    intr_expr = "(" + " + ".join(f"({pos(q)})" for q in ("Q2", "Q3", "Q4", "Q6", "Q7")) + ") / 5.0"
    lead_expr = "(" + " + ".join(f"({pos(q)})" for q in lead_qs) + ") / 5.0"
    sup_expr = "(" + " + ".join(f"({pos(q)})" for q in sup_qs) + ") / 5.0"
    gs_expr = "(" + " + ".join(f"({pos(q)})" for q in gs_qs) + ") / 4.0"
    pc_expr = "(" + " + ".join(f"({pos(q)})" for q in pc_qs) + ") / 4.0"
    inn_expr = "(" + " + ".join(f"({pos(q)})" for q in inn_qs) + ") / 3.0"
    aut_expr = "(" + " + ".join(f"({pos(q)})" for q in aut_qs) + ") / 2.0"
    wl_expr = "(" + " + ".join(f"({pos(q)})" for q in wl_qs) + ") / 4.0"
    ld_expr = "(" + " + ".join(f"({pos(q)})" for q in ld_qs) + ") / 3.0"

    return f"""
        COUNT(*)::BIGINT AS fevs_respondents,
        ROUND(SUM(wt), 1) AS weighted_n,
        ROUND({intr_expr}, 2) AS eei_intrinsic_work,
        ROUND({lead_expr}, 2) AS eei_leaders_lead,
        ROUND({sup_expr}, 2) AS eei_supervisors,
        ROUND(({intr_expr} + {lead_expr} + {sup_expr}) / 3.0, 2) AS eei_overall,
        ROUND({gs_expr}, 2) AS global_satisfaction,
        ROUND({pos(pay_q)}, 2) AS pay_satisfaction,
        ROUND({pos(rec_q)}, 2) AS org_recommend,
        ROUND({pc_expr}, 2) AS performance_confidence,
        ROUND({inn_expr}, 2) AS innovation_climate,
        ROUND({aut_expr}, 2) AS autonomy,
        ROUND({pos('Q5')}, 2) AS workload_reasonable,
        ROUND({wl_expr}, 2) AS work_life_support,
        ROUND({ld_expr}, 2) AS learning_development,
        ROUND(100.0 * SUM(CASE WHEN DLEAVING IN ('B', 'C', 'D') THEN wt ELSE 0 END)
              / NULLIF(SUM(CASE WHEN DLEAVING IN ('A', 'B', 'C', 'D') THEN wt ELSE 0 END), 0), 2) AS intent_to_leave_pct,
        ROUND(100.0 * SUM(CASE WHEN DLEAVING = 'D' THEN wt ELSE 0 END)
              / NULLIF(SUM(CASE WHEN DLEAVING IN ('A', 'B', 'C', 'D') THEN wt ELSE 0 END), 0), 2) AS intent_leave_gov_pct,
        ROUND(100.0 * SUM(CASE WHEN DLEAVING = 'C' THEN wt ELSE 0 END)
              / NULLIF(SUM(CASE WHEN DLEAVING IN ('A', 'B', 'C', 'D') THEN wt ELSE 0 END), 0), 2) AS intent_transfer_pct
    """


def _build_fevs_tables(con: duckdb.DuckDBPyConnection, ext: dict[str, Path | None], departments: tuple[str, ...] | None) -> tuple[int, int]:
    """Load 2022, 2023, and 2024 OPM FEVS PRDFs (strictly dropping sensitive columns)."""
    if departments:
        allowed_fevs = sorted({ag for d in departments for ag in DEPARTMENT_TO_FEVS_AGENCIES.get(d, (d,))})
        where_ag = "WHERE agency IN (" + ", ".join(f"'{a}'" for a in allowed_fevs) + ")"
    else:
        where_ag = ""

    dept_case = "CASE agency " + " ".join(
        f"WHEN '{ag}' THEN '{dept}'" for ag, dept in sorted(FEVS_AGENCY_TO_DEPARTMENT.items())
    ) + " ELSE agency END"

    con.execute("""
        CREATE TABLE fevs_history_agency (
            survey_year INTEGER, department_code VARCHAR, agency_code VARCHAR,
            fevs_respondents BIGINT, weighted_n DOUBLE,
            eei_intrinsic_work DOUBLE, eei_leaders_lead DOUBLE, eei_supervisors DOUBLE, eei_overall DOUBLE,
            global_satisfaction DOUBLE, pay_satisfaction DOUBLE, org_recommend DOUBLE,
            performance_confidence DOUBLE, innovation_climate DOUBLE, autonomy DOUBLE,
            workload_reasonable DOUBLE, work_life_support DOUBLE, learning_development DOUBLE,
            intent_to_leave_pct DOUBLE, intent_leave_gov_pct DOUBLE, intent_transfer_pct DOUBLE
        )
    """)
    con.execute("""
        CREATE TABLE fevs_history_department (
            survey_year INTEGER, department_code VARCHAR,
            fevs_respondents BIGINT, weighted_n DOUBLE,
            eei_intrinsic_work DOUBLE, eei_leaders_lead DOUBLE, eei_supervisors DOUBLE, eei_overall DOUBLE,
            global_satisfaction DOUBLE, pay_satisfaction DOUBLE, org_recommend DOUBLE,
            performance_confidence DOUBLE, innovation_climate DOUBLE, autonomy DOUBLE,
            workload_reasonable DOUBLE, work_life_support DOUBLE, learning_development DOUBLE,
            intent_to_leave_pct DOUBLE, intent_leave_gov_pct DOUBLE, intent_transfer_pct DOUBLE
        )
    """)

    total_all_years = 0
    n_2024 = 0

    for yr, key in [(2022, "fevs2022"), (2023, "fevs2023"), (2024, "fevs2024")]:
        csv_path = ext.get(key)
        if not csv_path:
            continue
        m_sql = _fevs_metrics_sql(yr)
        has_level1 = (yr == 2024)
        l1_col = "level1 AS fevs_level1," if has_level1 else "NULL::VARCHAR AS fevs_level1,"
        # Project strictly non-sensitive columns ONLY (never DRNO, DHISP, DSEX, DDIS)
        q_cols = [f"Q{i}" for i in range(1, 73) if i not in (15, 16) or yr == 2022 and i == 16 or yr != 2022 and i == 15]
        # Safely pick existing Q columns from the CSV
        avail = {r[0] for r in con.execute(f"DESCRIBE SELECT * FROM read_csv_auto('{csv_path}', sample_size=100)").fetchall()}
        wanted_q = sorted(c for c in avail if re.fullmatch(r"Q\d+", c))
        q_proj = ", ".join(wanted_q)

        con.execute(f"""
            CREATE OR REPLACE TEMP TABLE fevs_yr AS
            SELECT
                {dept_case} AS department_code,
                agency AS fevs_agency_code,
                {l1_col}
                COALESCE(try_cast(POSTWT AS DOUBLE), 1.0) AS wt,
                CASE DSUPER WHEN 'A' THEN 'Non-Supervisor / Team Leader' WHEN 'B' THEN 'Supervisor / Manager / Executive' ELSE 'Unspecified' END AS supervisory_cut,
                CASE DFEDTEN WHEN 'A' THEN '10 yrs or fewer' WHEN 'B' THEN '11-20 yrs' WHEN 'C' THEN '20+ yrs' ELSE 'Unspecified' END AS tenure_cut,
                CASE DAGEGRP WHEN 'A' THEN 'Under 40' WHEN 'B' THEN '40 or Older' ELSE 'Unspecified' END AS age_cut,
                DLEAVING,
                {q_proj}
            FROM read_csv_auto('{csv_path}', all_varchar=true)
            {where_ag}
        """)
        cnt_yr = int(con.execute("SELECT COUNT(*) FROM fevs_yr").fetchone()[0])
        total_all_years += cnt_yr

        con.execute(f"INSERT INTO fevs_history_agency SELECT {yr}, department_code, fevs_agency_code, {m_sql} FROM fevs_yr GROUP BY 1,2,3")
        con.execute(f"INSERT INTO fevs_history_department SELECT {yr}, department_code, {m_sql} FROM fevs_yr GROUP BY 1,2")

        if yr == 2024:
            n_2024 = cnt_yr
            con.execute(f"CREATE TABLE fevs_department AS SELECT department_code, {m_sql} FROM fevs_yr GROUP BY 1")
            con.execute(f"CREATE TABLE fevs_agency AS SELECT department_code, fevs_agency_code AS agency_code, {m_sql} FROM fevs_yr GROUP BY 1, 2")
            con.execute(f"CREATE TABLE fevs_level1_raw AS SELECT department_code, fevs_agency_code AS agency_code, fevs_level1, {m_sql} FROM fevs_yr GROUP BY 1, 2, 3")
            con.execute(f"""
                CREATE TABLE fevs_cuts AS
                SELECT department_code, fevs_agency_code AS agency_code, 'supervisory_tier' AS cut_dimension, supervisory_cut AS cut_value, {m_sql}
                FROM fevs_yr WHERE supervisory_cut <> 'Unspecified' GROUP BY 1,2,3,4
                UNION ALL
                SELECT department_code, fevs_agency_code AS agency_code, 'tenure_band' AS cut_dimension, tenure_cut AS cut_value, {m_sql}
                FROM fevs_yr WHERE tenure_cut <> 'Unspecified' GROUP BY 1,2,3,4
                UNION ALL
                SELECT department_code, fevs_agency_code AS agency_code, 'age_group' AS cut_dimension, age_cut AS cut_value, {m_sql}
                FROM fevs_yr WHERE age_cut <> 'Unspecified' GROUP BY 1,2,3,4
            """)
        con.execute("DROP TABLE fevs_yr")

    # Compute 2022 -> 2024 Agency Climate Momentum table for driver models!
    con.execute("""
        CREATE TABLE fevs_agency_momentum AS
        SELECT
            h24.department_code,
            h24.agency_code,
            h24.eei_overall AS eei_2024,
            h22.eei_overall AS eei_2022,
            ROUND(h24.eei_overall - h22.eei_overall, 2) AS eei_delta_22_24,
            ROUND(h24.eei_leaders_lead - h22.eei_leaders_lead, 2) AS leaders_delta_22_24,
            ROUND(h24.eei_supervisors - h22.eei_supervisors, 2) AS supervisors_delta_22_24,
            ROUND(h24.workload_reasonable - h22.workload_reasonable, 2) AS workload_delta_22_24,
            ROUND(h24.pay_satisfaction - h22.pay_satisfaction, 2) AS pay_sat_delta_22_24,
            ROUND(h24.intent_to_leave_pct - h22.intent_to_leave_pct, 2) AS intent_delta_22_24
        FROM fevs_history_agency h24
        LEFT JOIN fevs_history_agency h22
          ON h24.agency_code = h22.agency_code AND h22.survey_year = 2022
        WHERE h24.survey_year = 2024
    """)

    con.execute("CREATE TABLE fevs_subagency_crosswalk (sub_agency_code VARCHAR, fevs_level1 VARCHAR)")
    con.executemany("INSERT INTO fevs_subagency_crosswalk VALUES (?, ?)", list(OPM_SUBAGENCY_TO_FEVS_LEVEL1.items()))
    return n_2024, total_all_years


def build(departments: tuple[str, ...] | None = DEFAULT_DEPARTMENTS, offline: bool = True, db_path: Path = DEFAULT_ANALYTICS_DB) -> None:
    ext = _ensure_external_files(offline=offline)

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

    dept_filter = "WHERE department_code IN (" + ", ".join(f"'{d}'" for d in departments) + ")" if departments else ""
    dept_and = "AND department_code IN (" + ", ".join(f"'{d}'" for d in departments) + ")" if departments else ""

    print("1/6 Building occupation enrichment + task-level AI exposure & automation/augmentation...", flush=True)
    eeoc = _parse_eeoc_crosswalk(ext["eeoc_html"])  # type: ignore[arg-type]
    aei_by_soc, onet_by_soc, _ = _load_onet_and_aei(ext)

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
            top_software_skills VARCHAR,
            automation_share_pct DOUBLE,
            augmentation_share_pct DOUBLE
        )
    """)
    con.execute("""
        CREATE TABLE occupation_ai_tasks (
            occupational_series_code VARCHAR,
            eeoc_soc_code VARCHAR,
            task_rank INTEGER,
            task_statement VARCHAR,
            task_penetration_pct DOUBLE,
            automation_pct DOUBLE,
            augmentation_pct DOUBLE
        )
    """)
    enr_rows = []
    task_rows = []
    seen_codes: set[str] = set()
    for code, _name in distinct_series:
        if not code or code in seen_codes:
            continue
        seen_codes.add(code)
        soc = eeoc.get(code, ("", ""))[0]
        precision, ai_exp, jz, sk, sw, auto_pct, aug_pct, top_tasks = _resolve_soc_metrics(soc, aei_by_soc, onet_by_soc)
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
        enr_rows.append((code, soc or None, precision, ai_exp, tier, jz, sk, sw, auto_pct, aug_pct))
        for rank, t in enumerate(top_tasks, start=1):
            task_rows.append((code, soc or None, rank, t["task"], t["penetration"], t["automation_pct"], t["augmentation_pct"]))
    con.executemany("INSERT INTO occupation_enrichment VALUES (?,?,?,?,?,?,?,?,?,?)", enr_rows)
    con.executemany("INSERT INTO occupation_ai_tasks VALUES (?,?,?,?,?,?,?)", task_rows)
    print(f"    Enriched {len(enr_rows)} job series and {len(task_rows):,} occupation-task AI profiles.", flush=True)

    print("2/6 Loading 3-year OPM FEVS history (2022, 2023, 2024 weighted, non-sensitive only)...", flush=True)
    n_fevs_2024, n_fevs_all = _build_fevs_tables(con, ext, departments)
    print(f"    Loaded {n_fevs_2024:,} (2024) | {n_fevs_all:,} total (2022-2024) FEVS responses.", flush=True)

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
            COALESCE(e.ai_exposure_tier, 'Unmapped') AS ai_exposure_tier,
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
            COALESCE(e.ai_exposure_tier, 'Unmapped') AS ai_exposure_tier,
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
        {major_function_sql(f'{tbl}.occupational_group_code', f'{tbl}.occupational_series_code')} AS major_function,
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
        COALESCE(e.ai_exposure_tier, 'Unmapped') AS ai_exposure_tier,
        e.job_zone,
        e.automation_share_pct,
        e.augmentation_share_pct,
        COALESCE(try_cast({tbl}."count" AS INTEGER), 1) AS cnt
    """

    con.execute(f"""
        CREATE TABLE employment_latest AS
        SELECT {emp_select_cols('p')}
        FROM read_parquet('{emp_files[-1]}', union_by_name=true) p
        LEFT JOIN occupation_enrichment e ON lpad(trim(p.occupational_series_code), 4, '0') = e.occupational_series_code
        {dept_filter}
    """)
    con.execute(f"""
        CREATE TABLE employment_start AS
        SELECT {emp_select_cols('p')}
        FROM read_parquet('{emp_files[0]}', union_by_name=true) p
        LEFT JOIN occupation_enrichment e ON lpad(trim(p.occupational_series_code), 4, '0') = e.occupational_series_code
        {dept_filter}
    """)

    # Temp tables for monthly cubes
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
            ai_exposure_sum DOUBLE, ai_exposure_n BIGINT, high_ai_hc BIGINT,
            auto_share_sum DOUBLE, auto_share_n BIGINT,
            aug_share_sum DOUBLE, aug_share_n BIGINT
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
    con.execute("""
        CREATE TEMP TABLE emp_monthly_cut (
            period VARCHAR, department_code VARCHAR, agency_code VARCHAR, sub_agency_code VARCHAR,
            cut_type VARCHAR, cut_value VARCHAR,
            headcount BIGINT, pay_reported_hc BIGINT, pay_sum DOUBLE
        )
    """)

    for pf in emp_files:
        con.execute(f"""
            CREATE OR REPLACE TEMP VIEW cur_m AS
            SELECT {emp_select_cols('p')}
            FROM read_parquet('{pf}', union_by_name=true) p
            LEFT JOIN occupation_enrichment e ON lpad(trim(p.occupational_series_code), 4, '0') = e.occupational_series_code
            {dept_filter}
        """)
        con.execute("""
            INSERT INTO emp_monthly_org
            SELECT
                period, department_code, department, agency_code, agency, sub_agency_code, sub_agency,
                SUM(cnt)::BIGINT,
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
                SUM(CASE WHEN COALESCE(observed_ai_exposure, -1) >= 0.40 THEN cnt ELSE 0 END)::BIGINT,
                SUM(COALESCE(automation_share_pct, 0) * cnt),
                SUM(CASE WHEN automation_share_pct IS NOT NULL THEN cnt ELSE 0 END)::BIGINT,
                SUM(COALESCE(augmentation_share_pct, 0) * cnt),
                SUM(CASE WHEN augmentation_share_pct IS NOT NULL THEN cnt ELSE 0 END)::BIGINT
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
        # Extra monthly cut cube: seniority_tier, tenure_band, stem_occupation_type, ai_exposure_tier
        for ctype, ccol in [
            ("seniority_tier", "seniority_tier"),
            ("tenure_band", "tenure_band"),
            ("stem_occupation_type", "stem_occupation_type"),
            ("ai_exposure_tier", "ai_exposure_tier"),
        ]:
            con.execute(f"""
                INSERT INTO emp_monthly_cut
                SELECT period, department_code, agency_code, sub_agency_code, '{ctype}', COALESCE({ccol}, 'Unspecified'),
                       SUM(cnt)::BIGINT, SUM(CASE WHEN annual_pay IS NOT NULL THEN cnt ELSE 0 END)::BIGINT,
                       SUM(COALESCE(annual_pay, 0)::DOUBLE * cnt)
                FROM cur_m
                GROUP BY 1,2,3,4,5,6
            """)

    print("5/6 Joining monthly hires/separations & building multi-dimensional cubes (lossless FULL OUTER JOIN)...", flush=True)
    con.execute("""
        CREATE TABLE cube_monthly_org AS
        WITH sep_m AS (
            SELECT
                period, department_code, MAX(department) AS department,
                agency_code, MAX(agency) AS agency,
                sub_agency_code, MAX(sub_agency) AS sub_agency,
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
            FROM separations GROUP BY 1,2,4,6
        ),
        acc_m AS (
            SELECT
                period, department_code, MAX(department) AS department,
                agency_code, MAX(agency) AS agency,
                sub_agency_code, MAX(sub_agency) AS sub_agency,
                SUM(cnt)::BIGINT AS hires_total,
                SUM(CASE WHEN accession_bucket = 'Competitive New Hire' THEN cnt ELSE 0 END)::BIGINT AS hires_competitive,
                SUM(CASE WHEN accession_bucket = 'Excepted New Hire' THEN cnt ELSE 0 END)::BIGINT AS hires_excepted,
                SUM(CASE WHEN accession_bucket = 'Senior Executive Hire' THEN cnt ELSE 0 END)::BIGINT AS hires_executive,
                SUM(CASE WHEN accession_bucket = 'Transfer In' THEN cnt ELSE 0 END)::BIGINT AS hires_transfer_in,
                SUM(CASE WHEN pathways_group IS NOT NULL THEN cnt ELSE 0 END)::BIGINT AS hires_pathways,
                SUM(CASE WHEN COALESCE(observed_ai_exposure, -1) >= 0.40 THEN cnt ELSE 0 END)::BIGINT AS hires_high_ai
            FROM accessions GROUP BY 1,2,4,6
        ),
        keys AS (
            SELECT period, department_code, agency_code, sub_agency_code,
                   MAX(department) AS department, MAX(agency) AS agency, MAX(sub_agency) AS sub_agency
            FROM (
                SELECT period, department_code, agency_code, sub_agency_code, department, agency, sub_agency FROM emp_monthly_org
                UNION ALL
                SELECT period, department_code, agency_code, sub_agency_code, department, agency, sub_agency FROM acc_m
                UNION ALL
                SELECT period, department_code, agency_code, sub_agency_code, department, agency, sub_agency FROM sep_m
            ) all_k
            GROUP BY 1,2,3,4
        )
        SELECT
            k.period, k.department_code, k.department, k.agency_code, k.agency, k.sub_agency_code, k.sub_agency,
            COALESCE(e.headcount, 0)::BIGINT AS headcount,
            COALESCE(e.executives_hc, 0)::BIGINT AS executives_hc,
            COALESCE(e.managers_hc, 0)::BIGINT AS managers_hc,
            COALESCE(e.team_leads_hc, 0)::BIGINT AS team_leads_hc,
            COALESCE(e.ics_hc, 0)::BIGINT AS ics_hc,
            COALESCE(e.senior_band_hc, 0)::BIGINT AS senior_band_hc,
            COALESCE(e.stem_hc, 0)::BIGINT AS stem_hc,
            COALESCE(e.adv_degree_hc, 0)::BIGINT AS adv_degree_hc,
            COALESCE(e.retirement_risk_hc, 0)::BIGINT AS retirement_risk_hc,
            COALESCE(e.permanent_hc, 0)::BIGINT AS permanent_hc,
            COALESCE(e.term_hc, 0)::BIGINT AS term_hc,
            COALESCE(e.full_time_hc, 0)::BIGINT AS full_time_hc,
            COALESCE(e.union_eligible_hc, 0)::BIGINT AS union_eligible_hc,
            COALESCE(e.union_covered_hc, 0)::BIGINT AS union_covered_hc,
            COALESCE(e.pay_reported_hc, 0)::BIGINT AS pay_reported_hc,
            COALESCE(e.pay_redacted_hc, 0)::BIGINT AS pay_redacted_hc,
            COALESCE(e.pay_sum, 0.0) AS pay_sum,
            e.pay_median, e.pay_p25, e.pay_p75, e.pay_p90, e.sup_pay_median, e.ic_pay_median,
            COALESCE(e.tenure_sum, 0.0) AS tenure_sum,
            COALESCE(e.tenure_n, 0)::BIGINT AS tenure_n,
            COALESCE(e.job_zone_sum, 0.0) AS job_zone_sum,
            COALESCE(e.job_zone_n, 0)::BIGINT AS job_zone_n,
            COALESCE(e.ai_exposure_sum, 0.0) AS ai_exposure_sum,
            COALESCE(e.ai_exposure_n, 0)::BIGINT AS ai_exposure_n,
            COALESCE(e.high_ai_hc, 0)::BIGINT AS high_ai_hc,
            COALESCE(e.auto_share_sum, 0.0) AS auto_share_sum,
            COALESCE(e.auto_share_n, 0)::BIGINT AS auto_share_n,
            COALESCE(e.aug_share_sum, 0.0) AS aug_share_sum,
            COALESCE(e.aug_share_n, 0)::BIGINT AS aug_share_n,
            CASE WHEN COALESCE(e.managers_hc, 0) > 0 THEN ROUND(e.ics_hc::DOUBLE / e.managers_hc, 2) END AS span_of_control,
            CASE WHEN COALESCE(e.tenure_n, 0) > 0 THEN ROUND(e.tenure_sum / e.tenure_n, 2) END AS avg_tenure,
            CASE WHEN COALESCE(e.job_zone_n, 0) > 0 THEN ROUND(e.job_zone_sum / e.job_zone_n, 2) END AS avg_job_zone,
            CASE WHEN COALESCE(e.ai_exposure_n, 0) > 0 THEN ROUND(e.ai_exposure_sum / e.ai_exposure_n, 4) END AS avg_ai_exposure,
            CASE WHEN COALESCE(e.auto_share_n, 0) > 0 THEN ROUND(e.auto_share_sum / e.auto_share_n, 1) END AS avg_automation_pct,
            CASE WHEN COALESCE(e.aug_share_n, 0) > 0 THEN ROUND(e.aug_share_sum / e.aug_share_n, 1) END AS avg_augmentation_pct,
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
        FROM keys k
        LEFT JOIN emp_monthly_org e USING (period, department_code, agency_code, sub_agency_code)
        LEFT JOIN acc_m a USING (period, department_code, agency_code, sub_agency_code)
        LEFT JOIN sep_m s USING (period, department_code, agency_code, sub_agency_code)
    """)

    con.execute("""
        CREATE TABLE cube_monthly_org_function AS
        WITH sep_mf AS (
            SELECT
                period, department_code, MAX(department) AS department,
                agency_code, MAX(agency) AS agency,
                sub_agency_code, MAX(sub_agency) AS sub_agency, major_function,
                SUM(cnt)::BIGINT AS seps_total,
                SUM(CASE WHEN separation_bucket = 'Core Voluntary Quit' THEN cnt ELSE 0 END)::BIGINT AS seps_core_vol_quit,
                SUM(CASE WHEN separation_bucket = 'Deferred Resignation (DRP)' THEN cnt ELSE 0 END)::BIGINT AS seps_drp,
                SUM(CASE WHEN separation_bucket = 'Core Retirement' THEN cnt ELSE 0 END)::BIGINT AS seps_core_retirement,
                SUM(CASE WHEN separation_bucket = 'Involuntary / RIF' THEN cnt ELSE 0 END)::BIGINT AS seps_involuntary_rif,
                SUM(CASE WHEN separation_bucket = 'Transfer Out' THEN cnt ELSE 0 END)::BIGINT AS seps_transfer_out
            FROM separations GROUP BY 1,2,4,6,8
        ),
        acc_mf AS (
            SELECT period, department_code, MAX(department) AS department,
                   agency_code, MAX(agency) AS agency,
                   sub_agency_code, MAX(sub_agency) AS sub_agency, major_function,
                   SUM(cnt)::BIGINT AS hires_total,
                   SUM(CASE WHEN pathways_group IS NOT NULL THEN cnt ELSE 0 END)::BIGINT AS hires_pathways
            FROM accessions GROUP BY 1,2,4,6,8
        ),
        keys AS (
            SELECT period, department_code, agency_code, sub_agency_code, major_function,
                   MAX(department) AS department, MAX(agency) AS agency, MAX(sub_agency) AS sub_agency
            FROM (
                SELECT period, department_code, agency_code, sub_agency_code, major_function, department, agency, sub_agency FROM emp_monthly_org_fn
                UNION ALL
                SELECT period, department_code, agency_code, sub_agency_code, major_function, department, agency, sub_agency FROM acc_mf
                UNION ALL
                SELECT period, department_code, agency_code, sub_agency_code, major_function, department, agency, sub_agency FROM sep_mf
            ) all_k
            GROUP BY 1,2,3,4,5
        )
        SELECT
            k.period, k.department_code, k.department, k.agency_code, k.agency, k.sub_agency_code, k.sub_agency,
            k.major_function,
            COALESCE(e.headcount, 0)::BIGINT AS headcount,
            COALESCE(e.managers_hc, 0)::BIGINT AS managers_hc,
            COALESCE(e.ics_hc, 0)::BIGINT AS ics_hc,
            COALESCE(e.senior_band_hc, 0)::BIGINT AS senior_band_hc,
            COALESCE(e.stem_hc, 0)::BIGINT AS stem_hc,
            COALESCE(e.retirement_risk_hc, 0)::BIGINT AS retirement_risk_hc,
            COALESCE(e.permanent_hc, 0)::BIGINT AS permanent_hc,
            COALESCE(e.pay_reported_hc, 0)::BIGINT AS pay_reported_hc,
            COALESCE(e.pay_sum, 0.0) AS pay_sum,
            e.pay_median,
            COALESCE(e.tenure_sum, 0.0) AS tenure_sum,
            COALESCE(e.tenure_n, 0)::BIGINT AS tenure_n,
            COALESCE(e.job_zone_sum, 0.0) AS job_zone_sum,
            COALESCE(e.job_zone_n, 0)::BIGINT AS job_zone_n,
            COALESCE(e.ai_exposure_sum, 0.0) AS ai_exposure_sum,
            COALESCE(e.ai_exposure_n, 0)::BIGINT AS ai_exposure_n,
            COALESCE(e.high_ai_hc, 0)::BIGINT AS high_ai_hc,
            CASE WHEN COALESCE(e.managers_hc, 0) > 0 THEN ROUND(e.ics_hc::DOUBLE / e.managers_hc, 2) END AS span_of_control,
            COALESCE(a.hires_total, 0)::BIGINT AS hires_total,
            COALESCE(a.hires_pathways, 0)::BIGINT AS hires_pathways,
            COALESCE(s.seps_total, 0)::BIGINT AS seps_total,
            COALESCE(s.seps_core_vol_quit, 0)::BIGINT AS seps_core_vol_quit,
            COALESCE(s.seps_drp, 0)::BIGINT AS seps_drp,
            COALESCE(s.seps_core_retirement, 0)::BIGINT AS seps_core_retirement,
            COALESCE(s.seps_involuntary_rif, 0)::BIGINT AS seps_involuntary_rif,
            COALESCE(s.seps_transfer_out, 0)::BIGINT AS seps_transfer_out
        FROM keys k
        LEFT JOIN emp_monthly_org_fn e USING (period, department_code, agency_code, sub_agency_code, major_function)
        LEFT JOIN acc_mf a USING (period, department_code, agency_code, sub_agency_code, major_function)
        LEFT JOIN sep_mf s USING (period, department_code, agency_code, sub_agency_code, major_function)
    """)

    # Monthly multi-cut cube (lossless union of keys across emp, acc, sep!)
    con.execute("""
        CREATE TABLE cube_monthly_cuts AS
        WITH sep_c AS (
            SELECT period, department_code, agency_code, sub_agency_code, 'seniority_tier' AS cut_type, COALESCE(seniority_tier, 'Unspecified') AS cut_value,
                   SUM(cnt)::BIGINT AS seps_total,
                   SUM(CASE WHEN separation_bucket = 'Core Voluntary Quit' THEN cnt ELSE 0 END)::BIGINT AS seps_core_vol_quit,
                   SUM(CASE WHEN separation_bucket = 'Deferred Resignation (DRP)' THEN cnt ELSE 0 END)::BIGINT AS seps_drp
            FROM separations GROUP BY 1,2,3,4,5,6
            UNION ALL
            SELECT period, department_code, agency_code, sub_agency_code, 'tenure_band', COALESCE(tenure_band, 'Unspecified'),
                   SUM(cnt)::BIGINT,
                   SUM(CASE WHEN separation_bucket = 'Core Voluntary Quit' THEN cnt ELSE 0 END)::BIGINT,
                   SUM(CASE WHEN separation_bucket = 'Deferred Resignation (DRP)' THEN cnt ELSE 0 END)::BIGINT
            FROM separations GROUP BY 1,2,3,4,5,6
            UNION ALL
            SELECT period, department_code, agency_code, sub_agency_code, 'stem_occupation_type', COALESCE(stem_occupation_type, 'Unspecified'),
                   SUM(cnt)::BIGINT,
                   SUM(CASE WHEN separation_bucket = 'Core Voluntary Quit' THEN cnt ELSE 0 END)::BIGINT,
                   SUM(CASE WHEN separation_bucket = 'Deferred Resignation (DRP)' THEN cnt ELSE 0 END)::BIGINT
            FROM separations GROUP BY 1,2,3,4,5,6
            UNION ALL
            SELECT period, department_code, agency_code, sub_agency_code, 'ai_exposure_tier', COALESCE(ai_exposure_tier, 'Unmapped'),
                   SUM(cnt)::BIGINT,
                   SUM(CASE WHEN separation_bucket = 'Core Voluntary Quit' THEN cnt ELSE 0 END)::BIGINT,
                   SUM(CASE WHEN separation_bucket = 'Deferred Resignation (DRP)' THEN cnt ELSE 0 END)::BIGINT
            FROM separations GROUP BY 1,2,3,4,5,6
        ),
        acc_c AS (
            SELECT period, department_code, agency_code, sub_agency_code, 'seniority_tier' AS cut_type, COALESCE(seniority_tier, 'Unspecified') AS cut_value, SUM(cnt)::BIGINT AS hires_total
            FROM accessions GROUP BY 1,2,3,4,5,6
            UNION ALL
            SELECT period, department_code, agency_code, sub_agency_code, 'tenure_band', COALESCE(tenure_band, 'Unspecified'), SUM(cnt)::BIGINT
            FROM accessions GROUP BY 1,2,3,4,5,6
            UNION ALL
            SELECT period, department_code, agency_code, sub_agency_code, 'stem_occupation_type', COALESCE(stem_occupation_type, 'Unspecified'), SUM(cnt)::BIGINT
            FROM accessions GROUP BY 1,2,3,4,5,6
            UNION ALL
            SELECT period, department_code, agency_code, sub_agency_code, 'ai_exposure_tier', COALESCE(ai_exposure_tier, 'Unmapped'), SUM(cnt)::BIGINT
            FROM accessions GROUP BY 1,2,3,4,5,6
        ),
        keys AS (
            SELECT DISTINCT period, department_code, agency_code, sub_agency_code, cut_type, cut_value
            FROM (
                SELECT period, department_code, agency_code, sub_agency_code, cut_type, cut_value FROM emp_monthly_cut
                UNION ALL
                SELECT period, department_code, agency_code, sub_agency_code, cut_type, cut_value FROM acc_c
                UNION ALL
                SELECT period, department_code, agency_code, sub_agency_code, cut_type, cut_value FROM sep_c
            ) all_k
        )
        SELECT
            k.period, k.department_code, k.agency_code, k.sub_agency_code, k.cut_type, k.cut_value,
            COALESCE(e.headcount, 0)::BIGINT AS headcount,
            COALESCE(e.pay_reported_hc, 0)::BIGINT AS pay_reported_hc,
            COALESCE(e.pay_sum, 0.0) AS pay_sum,
            COALESCE(a.hires_total, 0)::BIGINT AS hires_total,
            COALESCE(s.seps_total, 0)::BIGINT AS seps_total,
            COALESCE(s.seps_core_vol_quit, 0)::BIGINT AS seps_core_vol_quit,
            COALESCE(s.seps_drp, 0)::BIGINT AS seps_drp
        FROM keys k
        LEFT JOIN emp_monthly_cut e USING (period, department_code, agency_code, sub_agency_code, cut_type, cut_value)
        LEFT JOIN acc_c a USING (period, department_code, agency_code, sub_agency_code, cut_type, cut_value)
        LEFT JOIN sep_c s USING (period, department_code, agency_code, sub_agency_code, cut_type, cut_value)
    """)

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
        FROM (SELECT * FROM employment_latest UNION ALL SELECT * FROM employment_start) u
        GROUP BY 1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18
    """)

    con.execute("""
        CREATE TABLE cube_geo_locality AS
        WITH emp_g AS (
            SELECT department_code, MAX(department) AS department, agency_code, MAX(agency) AS agency,
                   sub_agency_code, MAX(sub_agency) AS sub_agency, duty_state, locality_pay_area,
                   SUM(cnt)::BIGINT AS headcount,
                   SUM(CASE WHEN annual_pay IS NOT NULL THEN cnt ELSE 0 END)::BIGINT AS pay_reported_hc,
                   SUM(COALESCE(annual_pay, 0)::DOUBLE * cnt) AS pay_sum,
                   QUANTILE_CONT(annual_pay, 0.5) FILTER (WHERE annual_pay IS NOT NULL) AS pay_median
            FROM employment_latest GROUP BY 1,3,5,7,8
        ),
        sep_g AS (
            SELECT department_code, MAX(department) AS department, agency_code, MAX(agency) AS agency,
                   sub_agency_code, MAX(sub_agency) AS sub_agency, duty_state, locality_pay_area,
                   SUM(cnt)::BIGINT AS seps_13m,
                   SUM(CASE WHEN separation_bucket = 'Deferred Resignation (DRP)' THEN cnt ELSE 0 END)::BIGINT AS drp_13m
            FROM separations GROUP BY 1,3,5,7,8
        ),
        acc_g AS (
            SELECT department_code, MAX(department) AS department, agency_code, MAX(agency) AS agency,
                   sub_agency_code, MAX(sub_agency) AS sub_agency, duty_state, locality_pay_area,
                   SUM(cnt)::BIGINT AS hires_13m
            FROM accessions GROUP BY 1,3,5,7,8
        ),
        keys AS (
            SELECT department_code, agency_code, sub_agency_code, duty_state, locality_pay_area,
                   MAX(department) AS department, MAX(agency) AS agency, MAX(sub_agency) AS sub_agency
            FROM (
                SELECT department_code, agency_code, sub_agency_code, duty_state, locality_pay_area, department, agency, sub_agency FROM emp_g
                UNION ALL
                SELECT department_code, agency_code, sub_agency_code, duty_state, locality_pay_area, department, agency, sub_agency FROM acc_g
                UNION ALL
                SELECT department_code, agency_code, sub_agency_code, duty_state, locality_pay_area, department, agency, sub_agency FROM sep_g
            ) all_k
            GROUP BY 1,2,3,4,5
        )
        SELECT k.department_code, k.department, k.agency_code, k.agency, k.sub_agency_code, k.sub_agency,
               k.duty_state, k.locality_pay_area,
               COALESCE(e.headcount, 0)::BIGINT AS headcount,
               COALESCE(e.pay_reported_hc, 0)::BIGINT AS pay_reported_hc,
               COALESCE(e.pay_sum, 0.0) AS pay_sum,
               e.pay_median,
               COALESCE(a.hires_13m, 0)::BIGINT AS hires_13m,
               COALESCE(s.seps_13m, 0)::BIGINT AS seps_13m,
               COALESCE(s.drp_13m, 0)::BIGINT AS drp_13m
        FROM keys k
        LEFT JOIN emp_g e USING (department_code, agency_code, sub_agency_code, duty_state, locality_pay_area)
        LEFT JOIN acc_g a USING (department_code, agency_code, sub_agency_code, duty_state, locality_pay_area)
        LEFT JOIN sep_g s USING (department_code, agency_code, sub_agency_code, duty_state, locality_pay_area)
    """)

    con.execute("""
        CREATE TABLE cube_subfunction_skills AS
        WITH e_end AS (
            SELECT department_code, MAX(department) AS department, agency_code, MAX(agency) AS agency,
                   sub_agency_code, MAX(sub_agency) AS sub_agency, major_function,
                   occupational_series_code, MAX(occupational_series) AS occupational_series,
                   SUM(cnt)::BIGINT AS hc_end,
                   SUM(CASE WHEN annual_pay IS NOT NULL THEN cnt ELSE 0 END)::BIGINT AS pay_reported_hc,
                   SUM(COALESCE(annual_pay, 0)::DOUBLE * cnt) AS pay_sum,
                   QUANTILE_CONT(annual_pay, 0.5) FILTER (WHERE annual_pay IS NOT NULL) AS pay_median
            FROM employment_latest GROUP BY 1,3,5,7,8
        ),
        e_start AS (
            SELECT department_code, MAX(department) AS department, agency_code, MAX(agency) AS agency,
                   sub_agency_code, MAX(sub_agency) AS sub_agency, major_function,
                   occupational_series_code, MAX(occupational_series) AS occupational_series,
                   SUM(cnt)::BIGINT AS hc_start
            FROM employment_start GROUP BY 1,3,5,7,8
        ),
        s_13 AS (
            SELECT department_code, MAX(department) AS department, agency_code, MAX(agency) AS agency,
                   sub_agency_code, MAX(sub_agency) AS sub_agency, major_function,
                   occupational_series_code, MAX(occupational_series) AS occupational_series,
                   SUM(cnt)::BIGINT AS seps_13m,
                   SUM(CASE WHEN separation_bucket = 'Core Voluntary Quit' THEN cnt ELSE 0 END)::BIGINT AS core_quits_13m,
                   SUM(CASE WHEN separation_bucket = 'Deferred Resignation (DRP)' THEN cnt ELSE 0 END)::BIGINT AS drp_13m
            FROM separations GROUP BY 1,3,5,7,8
        ),
        a_13 AS (
            SELECT department_code, MAX(department) AS department, agency_code, MAX(agency) AS agency,
                   sub_agency_code, MAX(sub_agency) AS sub_agency, major_function,
                   occupational_series_code, MAX(occupational_series) AS occupational_series,
                   SUM(cnt)::BIGINT AS hires_13m
            FROM accessions GROUP BY 1,3,5,7,8
        ),
        keys AS (
            SELECT department_code, agency_code, sub_agency_code, major_function, occupational_series_code,
                   MAX(department) AS department, MAX(agency) AS agency,
                   MAX(sub_agency) AS sub_agency, MAX(occupational_series) AS occupational_series
            FROM (
                SELECT department_code, agency_code, sub_agency_code, major_function, occupational_series_code, department, agency, sub_agency, occupational_series FROM e_end
                UNION ALL
                SELECT department_code, agency_code, sub_agency_code, major_function, occupational_series_code, department, agency, sub_agency, occupational_series FROM e_start
                UNION ALL
                SELECT department_code, agency_code, sub_agency_code, major_function, occupational_series_code, department, agency, sub_agency, occupational_series FROM s_13
                UNION ALL
                SELECT department_code, agency_code, sub_agency_code, major_function, occupational_series_code, department, agency, sub_agency, occupational_series FROM a_13
            ) all_k
            GROUP BY 1,2,3,4,5
        )
        SELECT
            k.department_code, k.department, k.agency_code, k.agency,
            k.sub_agency_code, k.sub_agency, k.major_function,
            k.occupational_series_code, k.occupational_series,
            COALESCE(st.hc_start, 0)::BIGINT AS hc_start,
            COALESCE(e.hc_end, 0)::BIGINT AS hc_end,
            COALESCE(e.pay_reported_hc, 0)::BIGINT AS pay_reported_hc,
            COALESCE(e.pay_sum, 0.0) AS pay_sum,
            e.pay_median,
            COALESCE(a.hires_13m, 0)::BIGINT AS hires_13m,
            COALESCE(s.seps_13m, 0)::BIGINT AS seps_13m,
            COALESCE(s.core_quits_13m, 0)::BIGINT AS core_quits_13m,
            COALESCE(s.drp_13m, 0)::BIGINT AS drp_13m,
            en.eeoc_soc_code, en.match_precision,
            en.observed_ai_exposure, en.ai_exposure_tier,
            en.automation_share_pct, en.augmentation_share_pct,
            en.job_zone, en.top_essential_skills, en.top_software_skills
        FROM keys k
        LEFT JOIN e_end e USING (department_code, agency_code, sub_agency_code, major_function, occupational_series_code)
        LEFT JOIN e_start st USING (department_code, agency_code, sub_agency_code, major_function, occupational_series_code)
        LEFT JOIN s_13 s USING (department_code, agency_code, sub_agency_code, major_function, occupational_series_code)
        LEFT JOIN a_13 a USING (department_code, agency_code, sub_agency_code, major_function, occupational_series_code)
        LEFT JOIN occupation_enrichment en USING (occupational_series_code)
    """)

    con.execute("""
        CREATE TABLE orgs AS
        SELECT DISTINCT e.department_code, e.department, e.agency_code, e.agency,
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
            COALESCE(l1.intent_to_leave_pct, ag.intent_to_leave_pct) AS intent_to_leave_pct,
            COALESCE(l1.intent_leave_gov_pct, ag.intent_leave_gov_pct) AS intent_leave_gov_pct,
            COALESCE(l1.intent_transfer_pct, ag.intent_transfer_pct) AS intent_transfer_pct,
            m.eei_delta_22_24, m.leaders_delta_22_24, m.workload_delta_22_24, m.intent_delta_22_24
        FROM orgs o
        LEFT JOIN fevs_level1_raw l1 ON o.fevs_level1 = l1.fevs_level1 AND o.agency_code = l1.agency_code
        LEFT JOIN fevs_agency ag ON o.agency_code = ag.agency_code
        LEFT JOIN fevs_agency_momentum m ON o.agency_code = m.agency_code
    """)

    print("6/6 Creating safe whitelisted views & recording provenance...", flush=True)
    con.execute("CREATE VIEW v_emp_latest AS SELECT * FROM employment_latest")
    con.execute("CREATE VIEW v_emp_start AS SELECT * FROM employment_start")
    con.execute("CREATE VIEW v_separations AS SELECT * FROM separations")
    con.execute("CREATE VIEW v_accessions AS SELECT * FROM accessions")
    con.execute("CREATE VIEW v_cube_monthly_org AS SELECT * FROM cube_monthly_org")
    con.execute("CREATE VIEW v_cube_monthly_org_function AS SELECT * FROM cube_monthly_org_function")
    con.execute("CREATE VIEW v_cube_monthly_cuts AS SELECT * FROM cube_monthly_cuts")
    con.execute("CREATE VIEW v_cube_snapshot_cuts AS SELECT * FROM cube_snapshot_cuts")
    con.execute("CREATE VIEW v_fevs_subagency AS SELECT * FROM fevs_subagency")
    con.execute("CREATE VIEW v_fevs_history AS SELECT * FROM fevs_history_department")
    con.execute("CREATE VIEW v_skills_ai AS SELECT * FROM cube_subfunction_skills")
    con.execute("CREATE VIEW v_ai_tasks AS SELECT * FROM occupation_ai_tasks")

    con.execute("DROP VIEW IF EXISTS cur_m")
    con.execute("DROP TABLE IF EXISTS emp_monthly_org")
    con.execute("DROP TABLE IF EXISTS emp_monthly_org_fn")
    con.execute("DROP TABLE IF EXISTS emp_monthly_cut")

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
            fevs_matched_subagencies BIGINT,
            fevs_2022_2024_respondents BIGINT,
            ai_task_profiles BIGINT
        )
    """)
    con.execute(
        "INSERT INTO analytics_build_info VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        [
            datetime.now(timezone.utc).isoformat(timespec="seconds"),
            ",".join(departments) if departments else "ALL",
            EMPLOYMENT_MONTHS[0],
            EMPLOYMENT_MONTHS[-1],
            int(hc_start),
            int(hc_end),
            int(n_accs),
            int(n_seps),
            int(n_fevs_2024),
            int(n_sub_fevs),
            int(n_fevs_all),
            int(len(task_rows)),
        ],
    )
    con.close()
    tmp_db.replace(db_path)

    size_mb = db_path.stat().st_size / (1024 * 1024)
    print(
        f"DONE: {db_path} ({size_mb:.1f} MB) | HC {hc_start:,} -> {hc_end:,} | "
        f"FEVS 2022-24 {n_fevs_all:,} ({n_fevs_2024:,} in 2024, {n_sub_fevs} exact bureaus) | "
        f"AI tasks {len(task_rows):,}",
        flush=True,
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build Conversational People Analytics DuckDB")
    ap.add_argument("--departments", default=",".join(DEFAULT_DEPARTMENTS))
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--db", type=Path, default=DEFAULT_ANALYTICS_DB)
    args = ap.parse_args(argv)
    depts = None if args.departments.strip().upper() == "ALL" else tuple(
        d.strip().upper() for d in args.departments.split(",") if d.strip()
    )
    build(departments=depts, offline=args.offline, db_path=args.db)
    return 0


if __name__ == "__main__":
    sys.exit(main())
