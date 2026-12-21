"""Layer 3: Quarterly Hierarchical Driver Attribution Engine.

Links real 2024 OPM FEVS organizational climate indices and real workforce
structure traits (span of control, retirement exposure, AI task exposure,
role complexity, permanent share, senior-band concentration) to 2025-2026
outcomes (Core Voluntary Attrition, Deferred Resignation Take-Up, Total
Separation Rate, and Net Headcount Change).

When a requested sub-cut lacks enough independent observations or predictor
variance to clear the statistical floor, automatically falls back to the
parent Department or Enterprise driver model and reports that transparently.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import duckdb
import numpy as np

from .semantic import DRIVER_PLAYBOOKS, get_playbook_for_driver

MIN_UNITS_FOR_MODEL = 10
MIN_UNIT_HEADCOUNT = 100
RIDGE_ALPHA = 12.0

OUTCOME_SPECS: dict[str, dict[str, str]] = {
    "core_voluntary_attrition_rate": {
        "label": "Core Voluntary Attrition Rate",
        "description": "Non-DRP voluntary quits divided by average headcount (%)",
        "higher_is": "worse",
    },
    "drp_takeup_rate": {
        "label": "Deferred Resignation (DRP) Take-Up Rate",
        "description": "DRP exits divided by average headcount (%)",
        "higher_is": "restructuring",
    },
    "total_separation_rate": {
        "label": "Total Separation Rate",
        "description": "All separations divided by average headcount (%)",
        "higher_is": "worse",
    },
    "net_headcount_change_pct": {
        "label": "Net Headcount Change (%)",
        "description": "Percentage change in active headcount across the window",
        "higher_is": "growth",
    },
}

PREDICTOR_SPECS: list[tuple[str, str, str]] = [
    # (column_name, display_label, category)
    ("eei_leaders_lead", "Senior Leadership Trust (Leaders Lead)", "Climate (FEVS 2024)"),
    ("eei_supervisors", "Immediate Supervisor Effectiveness", "Climate (FEVS 2024)"),
    ("eei_intrinsic_work", "Intrinsic Work Meaning & Clarity", "Climate (FEVS 2024)"),
    ("workload_reasonable", "Workload Sustainability", "Climate (FEVS 2024)"),
    ("pay_satisfaction", "Pay Satisfaction", "Climate (FEVS 2024)"),
    ("innovation_climate", "Innovation & Adaptability Climate", "Climate (FEVS 2024)"),
    ("learning_development", "Learning & Skill Development", "Climate (FEVS 2024)"),
    ("intent_to_leave_pct", "2024 Stated Intent to Leave", "Climate (FEVS 2024)"),
    ("span_of_control", "Manager Span of Control (ICs/Manager)", "Structure (OPM)"),
    ("retirement_risk_pct", "Retirement-Cliff Exposure (55+ / 20+ yrs)", "Structure (OPM)"),
    ("avg_ai_exposure", "Observed AI Task Exposure (Anthropic Index)", "Skills & AI"),
    ("avg_job_zone", "Role Complexity (O*NET Job Zone)", "Skills & AI"),
    ("permanent_pct", "Permanent Workforce Share", "Structure (OPM)"),
    ("senior_band_pct", "Senior-Band Concentration (GS-14/15 & SES)", "Structure (OPM)"),
]

QUARTER_WINDOWS: dict[str, tuple[str, str, str]] = {
    "full_window": ("202509", "202609", "Full 13-Month Window (Sep 2025 – Sep 2026)"),
    "2025Q4": ("202510", "202512", "Q4 2025 (Oct – Dec 2025)"),
    "2026Q1": ("202601", "202603", "Q1 2026 (Jan – Mar 2026)"),
    "2026Q2": ("202604", "202606", "Q2 2026 (Apr – Jun 2026)"),
    "2026Q3": ("202607", "202609", "Q3 2026 (Jul – Sep 2026)"),
}


def _prev_month(yyyymm: str) -> str:
    y, m = int(yyyymm[:4]), int(yyyymm[4:])
    if m == 1:
        return f"{y - 1}12"
    return f"{y}{m - 1:02d}"


def _fetch_subagency_panel(
    con: duckdb.DuckDBPyConnection,
    start_period: str,
    end_period: str,
    department_code: str | None = None,
    sub_agency_code: str | None = None,
) -> list[dict[str, Any]]:
    """Query sub-agency level outcomes paired with 2024 FEVS and structural predictors."""
    base_period = _prev_month(start_period)
    where_parts = ["1=1"]
    params: list[Any] = [base_period, end_period, start_period, end_period]
    if department_code:
        where_parts.append("o.department_code = ?")
        params.append(department_code)
    if sub_agency_code:
        where_parts.append("o.sub_agency_code = ?")
        params.append(sub_agency_code)
    where_sql = " AND ".join(where_parts)

    sql = f"""
        WITH win AS (
            SELECT
                department_code, department, agency_code, agency, sub_agency_code, sub_agency,
                AVG(headcount) AS avg_hc,
                MAX(CASE WHEN period = ? THEN headcount END) AS hc_start,
                MAX(CASE WHEN period = ? THEN headcount END) AS hc_end,
                SUM(CASE WHEN period BETWEEN ? AND ? THEN seps_total ELSE 0 END) AS seps_total,
                SUM(CASE WHEN period BETWEEN ? AND ? THEN seps_core_vol_quit ELSE 0 END) AS seps_core_vol_quit,
                SUM(CASE WHEN period BETWEEN ? AND ? THEN seps_drp ELSE 0 END) AS seps_drp,
                AVG(span_of_control) AS span_of_control,
                100.0 * SUM(retirement_risk_hc) / NULLIF(SUM(headcount), 0) AS retirement_risk_pct,
                100.0 * SUM(permanent_hc) / NULLIF(SUM(headcount), 0) AS permanent_pct,
                100.0 * SUM(senior_band_hc) / NULLIF(SUM(headcount), 0) AS senior_band_pct,
                100.0 * SUM(ai_exposure_sum) / NULLIF(SUM(ai_exposure_n), 0) AS avg_ai_exposure,
                SUM(job_zone_sum) / NULLIF(SUM(job_zone_n), 0) AS avg_job_zone
            FROM cube_monthly_org
            GROUP BY 1,2,3,4,5,6
        )
        SELECT
            o.department_code, o.department, o.agency_code, o.sub_agency_code, o.sub_agency,
            o.avg_hc, o.hc_start, o.hc_end,
            100.0 * o.seps_core_vol_quit / NULLIF(o.avg_hc, 0) AS core_voluntary_attrition_rate,
            100.0 * o.seps_drp / NULLIF(o.avg_hc, 0) AS drp_takeup_rate,
            100.0 * o.seps_total / NULLIF(o.avg_hc, 0) AS total_separation_rate,
            100.0 * (o.hc_end - o.hc_start) / NULLIF(o.hc_start, 0) AS net_headcount_change_pct,
            o.span_of_control, o.retirement_risk_pct, o.permanent_pct,
            o.senior_band_pct, o.avg_ai_exposure, o.avg_job_zone,
            f.fevs_match_level, f.fevs_respondents,
            f.eei_overall, f.eei_leaders_lead, f.eei_supervisors, f.eei_intrinsic_work,
            f.global_satisfaction, f.pay_satisfaction, f.workload_reasonable,
            f.innovation_climate, f.learning_development, f.intent_to_leave_pct
        FROM win o
        JOIN fevs_subagency f USING (sub_agency_code)
        WHERE {where_sql}
          AND o.avg_hc >= {MIN_UNIT_HEADCOUNT}
          AND f.fevs_match_level = 'sub_agency'
          AND f.fevs_respondents >= 30
    """
    full_params = [
        base_period,
        end_period,
        start_period,
        end_period,
        start_period,
        end_period,
        start_period,
        end_period,
    ]
    if department_code:
        full_params.append(department_code)
    if sub_agency_code:
        full_params.append(sub_agency_code)
    cur = con.execute(sql, full_params)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, row)) for row in cur.fetchall()]


def _fetch_function_panel(
    con: duckdb.DuckDBPyConnection,
    start_period: str,
    end_period: str,
    department_code: str | None = None,
    sub_agency_code: str | None = None,
) -> list[dict[str, Any]]:
    """Query sub_agency x major_function structural panel for intra-org driver checks."""
    base_period = _prev_month(start_period)
    where_parts = ["1=1"]
    extra_params: list[Any] = []
    if department_code:
        where_parts.append("department_code = ?")
        extra_params.append(department_code)
    if sub_agency_code:
        where_parts.append("sub_agency_code = ?")
        extra_params.append(sub_agency_code)
    where_sql = " AND ".join(where_parts)

    sql = f"""
        SELECT
            department_code, sub_agency_code, sub_agency, major_function,
            AVG(headcount) AS avg_hc,
            MAX(CASE WHEN period = ? THEN headcount END) AS hc_start,
            MAX(CASE WHEN period = ? THEN headcount END) AS hc_end,
            100.0 * SUM(CASE WHEN period BETWEEN ? AND ? THEN seps_core_vol_quit ELSE 0 END) / NULLIF(AVG(headcount), 0) AS core_voluntary_attrition_rate,
            100.0 * SUM(CASE WHEN period BETWEEN ? AND ? THEN seps_drp ELSE 0 END) / NULLIF(AVG(headcount), 0) AS drp_takeup_rate,
            100.0 * SUM(CASE WHEN period BETWEEN ? AND ? THEN seps_total ELSE 0 END) / NULLIF(AVG(headcount), 0) AS total_separation_rate,
            100.0 * (MAX(CASE WHEN period = ? THEN headcount END) - MAX(CASE WHEN period = ? THEN headcount END))
                  / NULLIF(MAX(CASE WHEN period = ? THEN headcount END), 0) AS net_headcount_change_pct,
            AVG(span_of_control) AS span_of_control,
            100.0 * SUM(retirement_risk_hc) / NULLIF(SUM(headcount), 0) AS retirement_risk_pct,
            100.0 * SUM(permanent_hc) / NULLIF(SUM(headcount), 0) AS permanent_pct,
            100.0 * SUM(senior_band_hc) / NULLIF(SUM(headcount), 0) AS senior_band_pct,
            100.0 * SUM(ai_exposure_sum) / NULLIF(SUM(ai_exposure_n), 0) AS avg_ai_exposure,
            SUM(job_zone_sum) / NULLIF(SUM(job_zone_n), 0) AS avg_job_zone
        FROM cube_monthly_org_function
        WHERE {where_sql}
        GROUP BY 1,2,3,4
        HAVING AVG(headcount) >= 35
    """
    params = [
        base_period,
        end_period,
        start_period,
        end_period,
        start_period,
        end_period,
        start_period,
        end_period,
        end_period,
        base_period,
        base_period,
        *extra_params,
    ]
    cur = con.execute(sql, params)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, row)) for row in cur.fetchall()]


def _fit_weighted_ridge(
    rows: list[dict[str, Any]],
    outcome_key: str,
    predictors: list[tuple[str, str, str]],
) -> dict[str, Any]:
    """Fit sqrt(headcount)-weighted standardized Ridge OLS + bivariate correlations."""
    valid_rows = [r for r in rows if r.get(outcome_key) is not None and (r.get("avg_hc") or 0) > 0]
    n = len(valid_rows)
    if n < 6:
        return {"ok": False, "n": n}

    w_raw = np.array([math.sqrt(max(float(r["avg_hc"]), 1.0)) for r in valid_rows], dtype=float)
    w = w_raw / np.sum(w_raw)
    y_raw = np.array([float(r[outcome_key]) for r in valid_rows], dtype=float)
    y_mean = float(np.sum(w * y_raw))
    y_std = float(math.sqrt(max(np.sum(w * (y_raw - y_mean) ** 2), 1e-12)))
    if y_std < 1e-6:
        return {"ok": False, "n": n}
    y_z = (y_raw - y_mean) / y_std

    kept_preds: list[tuple[str, str, str]] = []
    X_cols: list[np.ndarray] = []
    biv_r: list[float] = []

    for col, label, cat in predictors:
        vals = [r.get(col) for r in valid_rows]
        non_null = [float(v) for v in vals if v is not None]
        if len(non_null) < max(6, int(0.7 * n)):
            continue
        col_mean = sum(non_null) / len(non_null)
        arr = np.array([float(v) if v is not None else col_mean for v in vals], dtype=float)
        mu = float(np.sum(w * arr))
        sd = float(math.sqrt(max(np.sum(w * (arr - mu) ** 2), 1e-12)))
        if sd < 1e-5:
            continue
        z = (arr - mu) / sd
        r_val = float(np.sum(w * z * y_z))
        kept_preds.append((col, label, cat))
        X_cols.append(z)
        biv_r.append(max(-0.99, min(0.99, r_val)))

    if not X_cols:
        return {"ok": False, "n": n}

    X = np.column_stack(X_cols)
    W = np.diag(w * n)  # scale weights to sum to n for interpretable Ridge penalty
    p = X.shape[1]
    XtWX = X.T @ W @ X
    XtWy = X.T @ (w * n * y_z)
    beta = np.linalg.solve(XtWX + RIDGE_ALPHA * np.eye(p), XtWy)

    y_hat = X @ beta
    ss_res = float(np.sum(w * (y_z - y_hat) ** 2))
    r_squared = max(0.0, min(0.99, 1.0 - ss_res))

    drivers = []
    for i, (col, label, cat) in enumerate(kept_preds):
        b = float(beta[i])
        r = biv_r[i]
        # Approximate two-sided t-stat on bivariate correlation for plain-English confidence tier
        t_stat = abs(r) * math.sqrt(max(n - 2, 1) / max(1.0 - r * r, 1e-6))
        if t_stat >= 2.6:
            strength = "Strong"
        elif t_stat >= 1.9:
            strength = "Moderate"
        elif t_stat >= 1.2:
            strength = "Suggestive"
        else:
            strength = "Weak"
        # Effect in outcome percentage points per +1 SD increase in predictor
        pp_per_sd = round(b * y_std, 2)
        drivers.append({
            "factor_key": col,
            "factor_label": label,
            "category": cat,
            "standardized_beta": round(b, 3),
            "outcome_pp_per_sd": pp_per_sd,
            "correlation_r": round(r, 3),
            "signal_strength": strength,
            "direction": "increases_outcome" if b > 0 else "reduces_outcome",
            "playbook": get_playbook_for_driver(col),
        })

    drivers.sort(key=lambda d: abs(d["standardized_beta"]), reverse=True)
    return {
        "ok": True,
        "n_units": n,
        "total_employees": int(round(sum(float(r["avg_hc"]) for r in valid_rows))),
        "outcome_mean": round(y_mean, 2),
        "outcome_std": round(y_std, 2),
        "r_squared": round(r_squared, 3),
        "drivers": drivers,
    }


def compute_driver_attribution(
    con: duckdb.DuckDBPyConnection,
    outcome: str = "core_voluntary_attrition_rate",
    quarter: str = "full_window",
    department_code: str | None = None,
    sub_agency_code: str | None = None,
    top_n: int = 8,
) -> dict[str, Any]:
    """Run hierarchical driver attribution with transparent parent-group fallback."""
    if outcome not in OUTCOME_SPECS:
        outcome = "core_voluntary_attrition_rate"
    if quarter not in QUARTER_WINDOWS:
        quarter = "full_window"
    start_p, end_p, window_label = QUARTER_WINDOWS[quarter]

    requested_level = (
        "sub_agency" if sub_agency_code else ("department" if department_code else "enterprise")
    )
    fallback_used = False
    fallback_reason: str | None = None
    model_level = requested_level
    local_profile: dict[str, Any] | None = None

    # Fetch local benchmark profile if user asked about a specific bureau or department
    if sub_agency_code:
        local_rows = _fetch_subagency_panel(con, start_p, end_p, sub_agency_code=sub_agency_code)
        if local_rows:
            local_profile = local_rows[0]
            if not department_code:
                department_code = local_profile.get("department_code")

    fit: dict[str, Any] = {"ok": False}

    # 1. If a single sub-agency was requested: climate cannot be modeled across 1 unit,
    #    so check parent department first, then fall back to 7-department Enterprise!
    if sub_agency_code:
        fallback_used = True
        if department_code:
            dept_rows = _fetch_subagency_panel(con, start_p, end_p, department_code=department_code)
            if len(dept_rows) >= MIN_UNITS_FOR_MODEL:
                fit = _fit_weighted_ridge(dept_rows, outcome, PREDICTOR_SPECS)
                if fit.get("ok"):
                    model_level = "department"
                    fallback_reason = (
                        f"A single bureau ({sub_agency_code}) cannot estimate cross-organization climate "
                        f"drivers on its own; automatically fell back to the parent department model "
                        f"({department_code}, {fit['n_units']} matched bureaus)."
                    )
        if not fit.get("ok"):
            ent_rows = _fetch_subagency_panel(con, start_p, end_p)
            fit = _fit_weighted_ridge(ent_rows, outcome, PREDICTOR_SPECS)
            model_level = "enterprise"
            fallback_reason = (
                f"Sub-agency ({sub_agency_code}) and its parent department had fewer than "
                f"{MIN_UNITS_FOR_MODEL} matched survey bureaus; automatically fell back to the "
                f"7-department Enterprise driver model ({fit.get('n_units', 0)} matched bureaus)."
            )
    elif department_code:
        dept_rows = _fetch_subagency_panel(con, start_p, end_p, department_code=department_code)
        if len(dept_rows) >= MIN_UNITS_FOR_MODEL:
            fit = _fit_weighted_ridge(dept_rows, outcome, PREDICTOR_SPECS)
            model_level = "department"
        if not fit.get("ok"):
            ent_rows = _fetch_subagency_panel(con, start_p, end_p)
            fit = _fit_weighted_ridge(ent_rows, outcome, PREDICTOR_SPECS)
            fallback_used = True
            model_level = "enterprise"
            fallback_reason = (
                f"Department {department_code} has {len(dept_rows)} matched survey bureaus "
                f"(below the {MIN_UNITS_FOR_MODEL}-bureau statistical floor); automatically fell back "
                f"to the 7-department Enterprise model ({fit.get('n_units', 0)} matched bureaus)."
            )
    else:
        ent_rows = _fetch_subagency_panel(con, start_p, end_p)
        fit = _fit_weighted_ridge(ent_rows, outcome, PREDICTOR_SPECS)
        model_level = "enterprise"

    drivers = fit.get("drivers", [])[:top_n]
    # Also attach local structural comparison if a single sub-agency was requested
    local_context = None
    if local_profile:
        local_context = {
            "sub_agency_code": local_profile["sub_agency_code"],
            "sub_agency": local_profile["sub_agency"],
            "outcome_value": round(float(local_profile[outcome]), 2) if local_profile.get(outcome) is not None else None,
            "eei_overall": local_profile.get("eei_overall"),
            "eei_leaders_lead": local_profile.get("eei_leaders_lead"),
            "eei_supervisors": local_profile.get("eei_supervisors"),
            "workload_reasonable": local_profile.get("workload_reasonable"),
            "pay_satisfaction": local_profile.get("pay_satisfaction"),
            "intent_to_leave_pct": local_profile.get("intent_to_leave_pct"),
            "span_of_control": round(float(local_profile["span_of_control"]), 2) if local_profile.get("span_of_control") else None,
            "avg_ai_exposure": round(float(local_profile["avg_ai_exposure"]), 1) if local_profile.get("avg_ai_exposure") else None,
        }

    return {
        "outcome_key": outcome,
        "outcome_label": OUTCOME_SPECS[outcome]["label"],
        "outcome_description": OUTCOME_SPECS[outcome]["description"],
        "quarter": quarter,
        "window_label": window_label,
        "requested_level": requested_level,
        "model_level": model_level,
        "fallback_used": fallback_used,
        "fallback_reason": fallback_reason,
        "sample_units": fit.get("n_units", 0),
        "total_employees_modeled": fit.get("total_employees", 0),
        "outcome_mean_pct": fit.get("outcome_mean"),
        "r_squared": fit.get("r_squared"),
        "drivers": drivers,
        "local_context": local_context,
        "top_playbooks": [
            {"factor": d["factor_label"], "direction": d["direction"], "actions": d["playbook"]}
            for d in drivers[:3]
            if d.get("playbook")
        ],
    }
