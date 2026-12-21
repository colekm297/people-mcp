"""Layer 3: Quarterly Hierarchical Driver Attribution Engine.

Links real OPM FEVS organizational climate indices (2024 levels plus the
2022 -> 2024 climate momentum) and real workforce structure traits (span of
control, retirement exposure, AI task exposure, role complexity, permanent
share, senior-band concentration) to 2025-2026 outcomes (Core Voluntary
Attrition, Deferred Resignation Take-Up, Total Separation Rate, and Net
Headcount Change).

Statistical honesty built in:
  * every driver carries a deterministic 200-draw bootstrap 95% interval
    (np.random.default_rng(42)),
  * every model reports a 5-fold out-of-sample R-squared next to the
    in-sample one, with a plain-English fit tier,
  * when a requested sub-cut lacks enough independent observations or
    predictor variance to clear the statistical floor, the engine falls back
    to the parent Department or Enterprise model and says so.

Also exposes ``diagnose_bureau`` (why is this bureau above or below what the
enterprise model expects) and ``compute_threshold_curve`` (headcount-balanced
bins that expose non-linear inflection points).
"""
from __future__ import annotations

import math
from typing import Any

import duckdb
import numpy as np

from .semantic import get_playbook_for_driver
from .taxonomy import MAJOR_FUNCTIONS

MIN_UNITS_FOR_MODEL = 10
MIN_FUNCTION_CELLS = 12
MIN_UNIT_HEADCOUNT = 100
MIN_FUNCTION_CELL_HEADCOUNT = 35
RIDGE_ALPHA = 12.0
BOOTSTRAP_ITERATIONS = 200
BOOTSTRAP_SEED = 42
CV_FOLDS = 5
CV_REPEATS = 5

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

MOMENTUM_COLUMNS: tuple[str, ...] = (
    "eei_delta_22_24",
    "leaders_delta_22_24",
    "workload_delta_22_24",
    "intent_delta_22_24",
)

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
    ("eei_delta_22_24", "Engagement Momentum (EEI, 2022 to 2024)", "Climate Momentum (FEVS 2022-2024)"),
    ("leaders_delta_22_24", "Leadership-Trust Momentum (2022 to 2024)", "Climate Momentum (FEVS 2022-2024)"),
    ("workload_delta_22_24", "Workload-Sustainability Momentum (2022 to 2024)", "Climate Momentum (FEVS 2022-2024)"),
    ("intent_delta_22_24", "Intent-to-Leave Momentum (2022 to 2024)", "Climate Momentum (FEVS 2022-2024)"),
    ("span_of_control", "Manager Span of Control (ICs/Manager)", "Structure (OPM)"),
    ("retirement_risk_pct", "Retirement-Cliff Exposure (55+ / 20+ yrs)", "Structure (OPM)"),
    ("avg_ai_exposure", "Observed AI Task Exposure (Anthropic Index)", "Skills & AI"),
    ("avg_job_zone", "Role Complexity (O*NET Job Zone)", "Skills & AI"),
    ("permanent_pct", "Permanent Workforce Share", "Structure (OPM)"),
    ("senior_band_pct", "Senior-Band Concentration (GS-14/15 & SES)", "Structure (OPM)"),
]

# Columns the threshold curve can bin on beyond the model predictors.
EXTRA_CURVE_SPECS: list[tuple[str, str, str]] = [
    ("avg_automation_pct", "AI Task Automation Share (Anthropic Index)", "Skills & AI"),
    ("avg_augmentation_pct", "AI Task Augmentation Share (Anthropic Index)", "Skills & AI"),
]

QUARTER_WINDOWS: dict[str, tuple[str, str, str]] = {
    "full_window": ("202509", "202609", "Full 13-Month Window (Sep 2025 – Sep 2026)"),
    "2025Q4": ("202510", "202512", "Q4 2025 (Oct – Dec 2025)"),
    "2026Q1": ("202601", "202603", "Q1 2026 (Jan – Mar 2026)"),
    "2026Q2": ("202604", "202606", "Q2 2026 (Apr – Jun 2026)"),
    "2026Q3": ("202607", "202609", "Q3 2026 (Jul – Sep 2026)"),
}

_FEVS_BASE_COLUMNS = (
    "fevs_match_level", "fevs_respondents", "eei_overall", "eei_leaders_lead", "eei_supervisors",
    "eei_intrinsic_work", "global_satisfaction", "pay_satisfaction", "workload_reasonable",
    "innovation_climate", "learning_development", "intent_to_leave_pct",
)


def _prev_month(yyyymm: str) -> str:
    y, m = int(yyyymm[:4]), int(yyyymm[4:])
    if m == 1:
        return f"{y - 1}12"
    return f"{y}{m - 1:02d}"


def _table_columns(con: duckdb.DuckDBPyConnection, table: str) -> set[str]:
    try:
        return {str(r[0]) for r in con.execute(f"DESCRIBE {table}").fetchall()}
    except Exception:  # pragma: no cover - table missing in a partial build
        return set()


def _fevs_select_sql(con: duckdb.DuckDBPyConnection) -> str:
    """FEVS select list that tolerates missing 2022->2024 momentum columns."""
    have = _table_columns(con, "fevs_subagency")
    parts = [f"f.{c}" for c in _FEVS_BASE_COLUMNS]
    parts += [f"f.{c}" if c in have else f"CAST(NULL AS DOUBLE) AS {c}" for c in MOMENTUM_COLUMNS]
    return ",\n            ".join(parts)


def _rows(cur: Any) -> list[dict[str, Any]]:
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, row)) for row in cur.fetchall()]


def _fetch_subagency_panel(
    con: duckdb.DuckDBPyConnection,
    start_period: str,
    end_period: str,
    department_code: str | None = None,
    sub_agency_code: str | None = None,
) -> list[dict[str, Any]]:
    """Query sub-agency level outcomes paired with FEVS climate/momentum and structural predictors."""
    base_period = _prev_month(start_period)
    where_parts = ["1=1"]
    extra: list[Any] = []
    if department_code:
        where_parts.append("o.department_code = ?")
        extra.append(department_code)
    if sub_agency_code:
        where_parts.append("o.sub_agency_code = ?")
        extra.append(sub_agency_code)
    where_sql = " AND ".join(where_parts)

    sql = f"""
        WITH win AS (
            SELECT
                department_code,
                ARG_MAX(department, period) AS department,
                agency_code,
                ARG_MAX(agency, period) AS agency,
                sub_agency_code,
                ARG_MAX(sub_agency, period) AS sub_agency,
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
                SUM(job_zone_sum) / NULLIF(SUM(job_zone_n), 0) AS avg_job_zone,
                SUM(auto_share_sum) / NULLIF(SUM(auto_share_n), 0) AS avg_automation_pct,
                SUM(aug_share_sum) / NULLIF(SUM(aug_share_n), 0) AS avg_augmentation_pct
            FROM cube_monthly_org
            WHERE period BETWEEN ? AND ?
            GROUP BY department_code, agency_code, sub_agency_code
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
            o.avg_automation_pct, o.avg_augmentation_pct,
            {_fevs_select_sql(con)}
        FROM win o
        JOIN fevs_subagency f USING (sub_agency_code)
        WHERE {where_sql}
          AND o.avg_hc >= {MIN_UNIT_HEADCOUNT}
          AND f.fevs_match_level = 'sub_agency'
          AND f.fevs_respondents >= 30
    """
    params: list[Any] = [
        base_period, end_period,
        start_period, end_period,
        start_period, end_period,
        start_period, end_period,
        base_period, end_period,
        *extra,
    ]
    return _rows(con.execute(sql, params))


def _fetch_function_panel(
    con: duckdb.DuckDBPyConnection,
    start_period: str,
    end_period: str,
    department_code: str | None = None,
    sub_agency_code: str | None = None,
    major_function: str | None = None,
) -> list[dict[str, Any]]:
    """Query sub_agency x major_function cells with their bureau's FEVS climate attached.

    Climate is measured at bureau level (FEVS does not publish function cuts), so
    every function cell inherits its bureau's climate and momentum scores; the
    structural predictors (span, retirement, AI, job zone, ...) are the cell's own.
    """
    base_period = _prev_month(start_period)
    where_parts = ["1=1"]
    extra_params: list[Any] = []
    if department_code:
        where_parts.append("c.department_code = ?")
        extra_params.append(department_code)
    if sub_agency_code:
        where_parts.append("c.sub_agency_code = ?")
        extra_params.append(sub_agency_code)
    if major_function:
        where_parts.append("c.major_function = ?")
        extra_params.append(major_function)
    where_sql = " AND ".join(where_parts)

    sql = f"""
        WITH cells AS (
            SELECT
                c.department_code, c.sub_agency_code, ARG_MAX(c.sub_agency, c.period) AS sub_agency, c.major_function,
                AVG(c.headcount) AS avg_hc,
                MAX(CASE WHEN c.period = ? THEN c.headcount END) AS hc_start,
                MAX(CASE WHEN c.period = ? THEN c.headcount END) AS hc_end,
                100.0 * SUM(CASE WHEN c.period BETWEEN ? AND ? THEN c.seps_core_vol_quit ELSE 0 END) / NULLIF(AVG(c.headcount), 0) AS core_voluntary_attrition_rate,
                100.0 * SUM(CASE WHEN c.period BETWEEN ? AND ? THEN c.seps_drp ELSE 0 END) / NULLIF(AVG(c.headcount), 0) AS drp_takeup_rate,
                100.0 * SUM(CASE WHEN c.period BETWEEN ? AND ? THEN c.seps_total ELSE 0 END) / NULLIF(AVG(c.headcount), 0) AS total_separation_rate,
                AVG(c.span_of_control) AS span_of_control,
                100.0 * SUM(c.retirement_risk_hc) / NULLIF(SUM(c.headcount), 0) AS retirement_risk_pct,
                100.0 * SUM(c.permanent_hc) / NULLIF(SUM(c.headcount), 0) AS permanent_pct,
                100.0 * SUM(c.senior_band_hc) / NULLIF(SUM(c.headcount), 0) AS senior_band_pct,
                100.0 * SUM(c.ai_exposure_sum) / NULLIF(SUM(c.ai_exposure_n), 0) AS avg_ai_exposure,
                SUM(c.job_zone_sum) / NULLIF(SUM(c.job_zone_n), 0) AS avg_job_zone
            FROM cube_monthly_org_function c
            WHERE c.period BETWEEN ? AND ? AND {where_sql}
            GROUP BY c.department_code, c.sub_agency_code, c.major_function
            HAVING AVG(c.headcount) >= {MIN_FUNCTION_CELL_HEADCOUNT}
        )
        SELECT
            k.*,
            100.0 * (k.hc_end - k.hc_start) / NULLIF(k.hc_start, 0) AS net_headcount_change_pct,
            {_fevs_select_sql(con)}
        FROM cells k
        JOIN fevs_subagency f USING (sub_agency_code)
        WHERE f.fevs_match_level = 'sub_agency'
          AND f.fevs_respondents >= 30
    """
    params: list[Any] = [
        base_period, end_period,
        start_period, end_period,
        start_period, end_period,
        start_period, end_period,
        base_period, end_period,
        *extra_params,
    ]
    rows = _rows(con.execute(sql, params))
    for r in rows:
        r["label"] = f"{r['sub_agency']} · {r['major_function']}"
    return rows


# ---------------------------------------------------------------------------
# Weighted ridge core
# ---------------------------------------------------------------------------

def _ridge_beta(X: np.ndarray, y_z: np.ndarray, wn: np.ndarray) -> np.ndarray:
    """Weighted standardized ridge: argmin sum wn*(y - X b)^2 + alpha*|b|^2."""
    Xw = X * wn[:, None]
    A = X.T @ Xw + RIDGE_ALPHA * np.eye(X.shape[1])
    return np.linalg.solve(A, Xw.T @ y_z)


def _prepare_design(
    rows: list[dict[str, Any]],
    outcome_key: str,
    predictors: list[tuple[str, str, str]],
) -> dict[str, Any] | None:
    """Standardize outcome and predictors with sqrt(headcount) weights."""
    valid = [r for r in rows if r.get(outcome_key) is not None and (r.get("avg_hc") or 0) > 0]
    # DuckDB GROUP BY order is not stable; fix the order so seeded folds/resamples reproduce exactly.
    valid.sort(key=lambda r: (str(r.get("sub_agency_code")), str(r.get("major_function") or "")))
    n = len(valid)
    if n < 6:
        return None

    w_raw = np.array([math.sqrt(max(float(r["avg_hc"]), 1.0)) for r in valid], dtype=float)
    w = w_raw / np.sum(w_raw)
    y_raw = np.array([float(r[outcome_key]) for r in valid], dtype=float)
    y_mean = float(np.sum(w * y_raw))
    y_std = float(math.sqrt(max(np.sum(w * (y_raw - y_mean) ** 2), 1e-12)))
    if y_std < 1e-6:
        return None
    y_z = (y_raw - y_mean) / y_std

    kept: list[tuple[str, str, str]] = []
    raw_cols: list[np.ndarray] = []
    z_cols: list[np.ndarray] = []
    mus: list[float] = []
    sds: list[float] = []
    col_means: list[float] = []
    imputed: list[np.ndarray] = []
    biv_r: list[float] = []

    for col, label, cat in predictors:
        vals = [r.get(col) for r in valid]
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
        kept.append((col, label, cat))
        raw_cols.append(arr)
        z_cols.append(z)
        mus.append(mu)
        sds.append(sd)
        col_means.append(col_mean)
        imputed.append(np.array([v is None for v in vals], dtype=bool))
        biv_r.append(max(-0.99, min(0.99, r_val)))

    if not z_cols:
        return None

    return {
        "valid": valid,
        "n": n,
        "w": w,
        "wn": w * n,  # scale weights to sum to n for an interpretable ridge penalty
        "y_raw": y_raw,
        "y_mean": y_mean,
        "y_std": y_std,
        "y_z": y_z,
        "kept": kept,
        "raw": np.column_stack(raw_cols),
        "X": np.column_stack(z_cols),
        "mu": np.array(mus),
        "sd": np.array(sds),
        "col_means": np.array(col_means),
        "imputed": np.column_stack(imputed),
        "biv_r": biv_r,
    }


def _bootstrap_betas(D: dict[str, Any]) -> np.ndarray:
    """200 deterministic bureau-level resamples; returns (B, p) standardized betas."""
    rng = np.random.default_rng(BOOTSTRAP_SEED)
    n, p = D["n"], D["X"].shape[1]
    out = np.empty((BOOTSTRAP_ITERATIONS, p))
    for b in range(BOOTSTRAP_ITERATIONS):
        idx = rng.integers(0, n, n)
        out[b] = _ridge_beta(D["X"][idx], D["y_z"][idx], D["wn"][idx])
    return out


def _cross_validated_r2(D: dict[str, Any]) -> float | None:
    """Out-of-sample weighted R-squared: 5-fold, repeated over 5 seed-42 shuffles and averaged.

    Each fold re-standardizes on its own training rows, so nothing about the
    held-out bureaus leaks into the fit. Negative values are real: they mean the
    model predicts worse than just using the average.
    """
    n = D["n"]
    if n < 10:
        return None
    rng = np.random.default_rng(BOOTSTRAP_SEED)
    raw, y_raw, w = D["raw"], D["y_raw"], D["w"]
    ybar = float(np.sum(w * y_raw))
    sst = float(np.sum(w * (y_raw - ybar) ** 2))
    if sst < 1e-12:
        return None
    scores: list[float] = []
    for _ in range(CV_REPEATS):  # repeated 5-fold: one random split is too noisy at ~87 units
        order = rng.permutation(n)
        pred = np.full(n, np.nan)
        for f in range(CV_FOLDS):
            test = order[f::CV_FOLDS]
            if len(test) == 0:
                continue
            train = np.setdiff1d(np.arange(n), test)
            wt = w[train] / np.sum(w[train])
            yt = y_raw[train]
            ym = float(np.sum(wt * yt))
            ys = float(math.sqrt(max(np.sum(wt * (yt - ym) ** 2), 1e-12)))
            Xt = raw[train]
            mu = np.sum(wt[:, None] * Xt, axis=0)
            sd = np.sqrt(np.maximum(np.sum(wt[:, None] * (Xt - mu) ** 2, axis=0), 1e-12))
            live = sd >= 1e-5
            Zt = np.where(live, (Xt - mu) / sd, 0.0)
            Zs = np.where(live, (raw[test] - mu) / sd, 0.0)
            beta = _ridge_beta(Zt, (yt - ym) / ys, wt * len(train))
            pred[test] = ym + ys * (Zs @ beta)
        if np.isnan(pred).any():
            return None
        scores.append(1.0 - float(np.sum(w * (y_raw - pred) ** 2)) / sst)
    return float(np.mean(scores))


def _fit_quality(r2_in: float, r2_cv: float | None) -> tuple[str, str]:
    """Plain-English tier from the OUT-OF-SAMPLE number, never the in-sample one."""
    if r2_cv is None:
        return "Not estimable", (
            f"Too few units to cross-validate. In-sample R-squared is {r2_in:.2f}, "
            "which overstates what a new bureau would show; treat this as descriptive only."
        )
    if r2_cv >= 0.40:
        tier = "Strong"
        msg = "predicts held-out bureaus well"
    elif r2_cv >= 0.20:
        tier = "Moderate"
        msg = "predicts held-out bureaus somewhat better than the average"
    elif r2_cv >= 0.05:
        tier = "Weak"
        msg = "barely beats guessing the average on held-out bureaus"
    else:
        tier = "Not predictive"
        msg = "does no better than guessing the average on held-out bureaus"
    note = (
        f"In-sample R-squared {r2_in:.2f} but 5-fold out-of-sample R-squared {r2_cv:.2f}: the model {msg}. "
        "Read the drivers as patterns in this window, not as a forecast."
    )
    return tier, note


def _signal_strength(r: float, n: int) -> str:
    # Approximate two-sided t-stat on the bivariate correlation
    t_stat = abs(r) * math.sqrt(max(n - 2, 1) / max(1.0 - r * r, 1e-6))
    if t_stat >= 2.6:
        return "Strong"
    if t_stat >= 1.9:
        return "Moderate"
    if t_stat >= 1.2:
        return "Suggestive"
    return "Weak"


def _weighted_ols(x: np.ndarray, y: np.ndarray, w: np.ndarray) -> tuple[float, float]:
    xm = float(np.sum(w * x))
    ym = float(np.sum(w * y))
    var = float(np.sum(w * (x - xm) ** 2))
    slope = float(np.sum(w * (x - xm) * (y - ym)) / var) if var > 1e-12 else 0.0
    return slope, ym - slope * xm


def _fit_weighted_ridge(
    rows: list[dict[str, Any]],
    outcome_key: str,
    predictors: list[tuple[str, str, str]],
    *,
    bootstrap: bool = True,
    keep_design: bool = False,
) -> dict[str, Any]:
    """Fit sqrt(headcount)-weighted standardized Ridge OLS + bootstrap CIs + 5-fold CV."""
    D = _prepare_design(rows, outcome_key, predictors)
    if D is None:
        n_valid = len([r for r in rows if r.get(outcome_key) is not None and (r.get("avg_hc") or 0) > 0])
        return {"ok": False, "n": n_valid}

    n, X, y_z, wn, w, y_std = D["n"], D["X"], D["y_z"], D["wn"], D["w"], D["y_std"]
    beta = _ridge_beta(X, y_z, wn)
    y_hat = X @ beta
    ss_res = float(np.sum(w * (y_z - y_hat) ** 2))
    r_squared = max(0.0, min(0.99, 1.0 - ss_res))

    cv_r2 = _cross_validated_r2(D)
    fit_tier, fit_note = _fit_quality(r_squared, cv_r2)

    if bootstrap:
        boots = _bootstrap_betas(D)
        lo, hi = np.percentile(boots * y_std, [2.5, 97.5], axis=0)
        sign_stab = np.mean(np.sign(boots) == np.sign(beta), axis=0)
    else:
        lo = hi = sign_stab = None

    drivers = []
    for i, (col, label, cat) in enumerate(D["kept"]):
        b = float(beta[i])
        r = D["biv_r"][i]
        pp_per_sd = round(b * y_std, 2)
        d: dict[str, Any] = {
            "factor_key": col,
            "factor_label": label,
            "category": cat,
            "standardized_beta": round(b, 3),
            "outcome_pp_per_sd": pp_per_sd,
            "correlation_r": round(r, 3),
            "signal_strength": _signal_strength(r, n),
            "direction": "increases_outcome" if b > 0 else "reduces_outcome",
            "playbook": get_playbook_for_driver(col),
        }
        if lo is not None:
            ci_low, ci_high = round(float(lo[i]), 2), round(float(hi[i]), 2)
            d["ci_low"] = ci_low
            d["ci_high"] = ci_high
            d["ci_excludes_zero"] = bool(ci_low > 0 or ci_high < 0)
            d["bootstrap_sign_stability_pct"] = round(100.0 * float(sign_stab[i]), 1)
        drivers.append(d)

    order = sorted(range(len(drivers)), key=lambda i: abs(drivers[i]["standardized_beta"]), reverse=True)
    drivers = [drivers[i] for i in order]

    # Scatter of the #1 driver vs the outcome across every modeled unit
    top_idx = order[0]
    top_col, top_label, _ = D["kept"][top_idx]
    xs = D["raw"][:, top_idx]
    slope, intercept = _weighted_ols(xs, D["y_raw"], w)
    scatter_points = [
        {
            "x": round(float(xs[k]), 2),
            "y": round(float(D["y_raw"][k]), 2),
            "n": int(round(float(row["avg_hc"]))),
            "label": row.get("label") or row.get("sub_agency") or row.get("sub_agency_code"),
            "department_code": row.get("department_code"),
        }
        for k, row in enumerate(D["valid"])
    ]
    xm = float(np.sum(w * xs))
    xsd = float(math.sqrt(max(np.sum(w * (xs - xm) ** 2), 1e-12)))
    scatter = {
        "scatter_points": scatter_points,
        "scatter_trendline": {
            "slope": round(slope, 4),
            "intercept": round(intercept, 3),
            "weighted_r": round(float(D["biv_r"][top_idx]), 3),
            "x_min": round(float(np.min(xs)), 2),
            "x_max": round(float(np.max(xs)), 2),
        },
        "scatter_predictor": {
            "factor_key": top_col,
            "factor_label": top_label,
            "x_sd": round(xsd, 3),
        },
    }

    out: dict[str, Any] = {
        "ok": True,
        "n_units": n,
        "total_employees": int(round(sum(float(r["avg_hc"]) for r in D["valid"]))),
        "outcome_mean": round(D["y_mean"], 2),
        "outcome_std": round(y_std, 2),
        "r_squared": round(r_squared, 3),
        "cv_r_squared": None if cv_r2 is None else round(cv_r2, 3),
        "fit_quality": fit_tier,
        "fit_quality_note": fit_note,
        "drivers": drivers,
        **scatter,
    }
    if keep_design:
        out["_design"] = D
        out["_beta"] = beta
    return out


# ---------------------------------------------------------------------------
# Hierarchical driver attribution
# ---------------------------------------------------------------------------

def _resolve_function(name: str | None) -> str | None:
    if not name:
        return None
    key = name.strip().lower()
    for f in MAJOR_FUNCTIONS:
        if f.lower() == key:
            return f
    for f in MAJOR_FUNCTIONS:  # tolerant partial match, e.g. "Finance"
        if key in f.lower():
            return f
    return None


def compute_driver_attribution(
    con: duckdb.DuckDBPyConnection,
    outcome: str = "core_voluntary_attrition_rate",
    quarter: str = "full_window",
    department_code: str | None = None,
    sub_agency_code: str | None = None,
    top_n: int = 8,
    major_function: str | None = None,
) -> dict[str, Any]:
    """Run hierarchical driver attribution with transparent parent-group fallback."""
    if outcome not in OUTCOME_SPECS:
        outcome = "core_voluntary_attrition_rate"
    if quarter not in QUARTER_WINDOWS:
        quarter = "full_window"
    start_p, end_p, window_label = QUARTER_WINDOWS[quarter]

    fn = _resolve_function(major_function)
    requested_level = (
        "function" if major_function else
        "sub_agency" if sub_agency_code else ("department" if department_code else "enterprise")
    )
    fallback_used = False
    fallback_reason: str | None = None
    model_level = requested_level
    function_scope: str | None = None
    local_profile: dict[str, Any] | None = None

    # Fetch local benchmark profile if user asked about a specific bureau or department
    if sub_agency_code:
        local_rows = _fetch_subagency_panel(con, start_p, end_p, sub_agency_code=sub_agency_code)
        if local_rows:
            local_profile = local_rows[0]
            if not department_code:
                department_code = local_profile.get("department_code")

    fit: dict[str, Any] = {"ok": False}

    def ent_fit() -> dict[str, Any]:
        return _fit_weighted_ridge(_fetch_subagency_panel(con, start_p, end_p), outcome, PREDICTOR_SPECS)

    if major_function:
        # Function-level structural model: sub_agency x major_function cells.
        if fn is None:
            fit = ent_fit()
            fallback_used, model_level = True, "enterprise"
            fallback_reason = (
                f"'{major_function}' is not one of the 12 executive functions; automatically fell back "
                f"to the Enterprise model ({fit.get('n_units', 0)} matched bureaus)."
            )
        else:
            scopes: list[tuple[str, str | None]] = []
            if department_code:
                scopes.append(("department", department_code))
            scopes.append(("enterprise", None))
            n_seen: dict[str, int] = {}
            for scope_name, dept in scopes:
                cells = _fetch_function_panel(con, start_p, end_p, department_code=dept, major_function=fn)
                n_seen[scope_name] = len(cells)
                if len(cells) >= MIN_FUNCTION_CELLS:
                    cand = _fit_weighted_ridge(cells, outcome, PREDICTOR_SPECS)
                    if cand.get("ok"):
                        fit, model_level, function_scope = cand, "function", scope_name
                        break
            if fit.get("ok"):
                if function_scope == "enterprise" and department_code:
                    fallback_used = True
                    fallback_reason = (
                        f"{department_code} has only {n_seen.get('department', 0)} {fn} bureau cells "
                        f"(below the {MIN_FUNCTION_CELLS}-cell floor); automatically fell back to the "
                        f"Enterprise {fn} model ({fit['n_units']} bureau cells)."
                    )
            else:
                fit = ent_fit()
                fallback_used, model_level = True, "enterprise"
                fallback_reason = (
                    f"Only {n_seen.get('enterprise', 0)} bureau cells have a {fn} workforce of "
                    f"{MIN_FUNCTION_CELL_HEADCOUNT}+ (below the {MIN_FUNCTION_CELLS}-cell floor); automatically "
                    f"fell back to the Enterprise bureau model ({fit.get('n_units', 0)} matched bureaus)."
                )
    elif sub_agency_code:
        # A single sub-agency cannot estimate climate drivers on its own: parent department, then Enterprise.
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
            fit = ent_fit()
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
            fit = ent_fit()
            fallback_used = True
            model_level = "enterprise"
            fallback_reason = (
                f"Department {department_code} has {len(dept_rows)} matched survey bureaus "
                f"(below the {MIN_UNITS_FOR_MODEL}-bureau statistical floor); automatically fell back "
                f"to the 7-department Enterprise model ({fit.get('n_units', 0)} matched bureaus)."
            )
    else:
        fit = ent_fit()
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
            "eei_delta_22_24": local_profile.get("eei_delta_22_24"),
            "leaders_delta_22_24": local_profile.get("leaders_delta_22_24"),
            "workload_delta_22_24": local_profile.get("workload_delta_22_24"),
            "intent_delta_22_24": local_profile.get("intent_delta_22_24"),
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
        "requested_function": fn,
        "function_scope": function_scope,
        "fallback_used": fallback_used,
        "fallback_reason": fallback_reason,
        "sample_units": fit.get("n_units", 0),
        "total_employees_modeled": fit.get("total_employees", 0),
        "outcome_mean_pct": fit.get("outcome_mean"),
        "r_squared": fit.get("r_squared"),
        "cv_r_squared": fit.get("cv_r_squared"),
        "fit_quality": fit.get("fit_quality"),
        "fit_quality_note": fit.get("fit_quality_note"),
        "bootstrap": {"iterations": BOOTSTRAP_ITERATIONS, "seed": BOOTSTRAP_SEED, "interval": "95% percentile"},
        "cv_folds": CV_FOLDS,
        "drivers": drivers,
        "local_context": local_context,
        "scatter_points": fit.get("scatter_points", []),
        "scatter_trendline": fit.get("scatter_trendline"),
        "scatter_predictor": fit.get("scatter_predictor"),
        "top_playbooks": [
            {"factor": d["factor_label"], "direction": d["direction"], "actions": d["playbook"]}
            for d in drivers[:3]
            if d.get("playbook")
        ],
    }


# ---------------------------------------------------------------------------
# Bureau outlier diagnostics
# ---------------------------------------------------------------------------

def diagnose_bureau(
    con: duckdb.DuckDBPyConnection,
    sub_agency_code: str,
    outcome: str = "core_voluntary_attrition_rate",
    quarter: str = "full_window",
) -> dict[str, Any]:
    """Explain one bureau's gap to what the Enterprise model expects, factor by factor.

    contribution_j = beta_j * z_j * y_std, in outcome percentage points. The
    contributions sum exactly to (predicted - federal benchmark); the residual
    (actual - predicted) is what the model cannot explain.
    """
    if outcome not in OUTCOME_SPECS:
        outcome = "core_voluntary_attrition_rate"
    if quarter not in QUARTER_WINDOWS:
        quarter = "full_window"
    start_p, end_p, window_label = QUARTER_WINDOWS[quarter]

    rows = _fetch_subagency_panel(con, start_p, end_p)
    fit = _fit_weighted_ridge(rows, outcome, PREDICTOR_SPECS, bootstrap=False, keep_design=True)
    base = {
        "sub_agency_code": sub_agency_code,
        "outcome_key": outcome,
        "outcome_label": OUTCOME_SPECS[outcome]["label"],
        "quarter": quarter,
        "window_label": window_label,
    }
    if not fit.get("ok"):
        return {**base, "ok": False, "error": "Enterprise model could not be fit for this window."}

    D, beta = fit["_design"], fit["_beta"]
    idx = next((i for i, r in enumerate(D["valid"]) if r["sub_agency_code"] == sub_agency_code), None)
    if idx is None:
        return {
            **base, "ok": False,
            "error": (
                f"{sub_agency_code} is not in the modeled set (needs an exact FEVS bureau match, "
                f"30+ respondents and {MIN_UNIT_HEADCOUNT}+ average employees)."
            ),
        }
    row = D["valid"][idx]
    y_std, y_mean, n = D["y_std"], D["y_mean"], D["n"]

    z_i = D["X"][idx]
    contrib = beta * z_i * y_std
    predicted = y_mean + float(np.sum(contrib))
    actual = float(D["y_raw"][idx])
    residual = actual - predicted

    all_pred = y_mean + (D["X"] @ beta) * y_std
    resid_all = D["y_raw"] - all_pred
    w = D["w"]
    resid_sd = float(math.sqrt(max(np.sum(w * (resid_all - np.sum(w * resid_all)) ** 2), 1e-12)))

    # Honest check: refit without this bureau and predict it out-of-sample.
    loo_pred = loo_resid = None
    D2 = _prepare_design([r for r in rows if r["sub_agency_code"] != sub_agency_code], outcome, PREDICTOR_SPECS)
    if D2 is not None:
        b2 = _ridge_beta(D2["X"], D2["y_z"], D2["wn"])
        z2 = []
        for j, (col, _l, _c) in enumerate(D2["kept"]):
            v = row.get(col)
            v = D2["col_means"][j] if v is None else float(v)
            z2.append((v - D2["mu"][j]) / D2["sd"][j])
        loo_pred = D2["y_mean"] + D2["y_std"] * float(np.array(z2) @ b2)
        loo_resid = actual - loo_pred

    contributions = []
    for j, (col, label, cat) in enumerate(D["kept"]):
        c = float(contrib[j])
        contributions.append({
            "factor_key": col,
            "factor_label": label,
            "category": cat,
            "bureau_value": round(float(D["raw"][idx, j]), 2),
            "federal_benchmark_value": round(float(D["mu"][j]), 2),
            "z_score": round(float(z_i[j]), 2),
            "standardized_beta": round(float(beta[j]), 3),
            "contribution_pp": round(c, 2),
            "effect": "raises_outcome" if c > 0 else "lowers_outcome",
            "imputed": bool(D["imputed"][idx, j]),
            "playbook": get_playbook_for_driver(col),
        })
    contributions.sort(key=lambda d: abs(d["contribution_pp"]), reverse=True)
    above = [c for c in contributions if c["contribution_pp"] > 0][:3]
    below = [c for c in contributions if c["contribution_pp"] < 0][:3]

    higher_is = OUTCOME_SPECS[outcome]["higher_is"]
    resid_z = residual / resid_sd
    if abs(resid_z) < 0.5:
        verdict = "in_line_with_model"
    else:
        verdict = "above_expected" if residual > 0 else "below_expected"

    pct_rank = 100.0 * float(np.mean(D["y_raw"] < actual))
    resid_rank = 100.0 * float(np.mean(resid_all < residual))
    label_unit = OUTCOME_SPECS[outcome]["label"]
    top_up = above[0]["factor_label"] if above else None
    headline = (
        f"{row['sub_agency']} runs {actual:.1f}% {label_unit.lower()} against {predicted:.1f}% expected by the "
        f"Enterprise model ({residual:+.1f} pp, {pct_rank:.0f}th percentile of {n} bureaus)."
    )
    if top_up:
        headline += f" Biggest factor pushing it above the federal benchmark: {top_up} ({above[0]['contribution_pp']:+.1f} pp)."

    return {
        **base,
        "ok": True,
        "sub_agency": row["sub_agency"],
        "department_code": row["department_code"],
        "department": row.get("department"),
        "sample_units": n,
        "outcome_higher_is": higher_is,
        "actual_pct": round(actual, 2),
        "predicted_pct": round(predicted, 2),
        "residual_pp": round(residual, 2),
        "benchmark_pct": round(y_mean, 2),
        "benchmark_label": "Square-root headcount-weighted federal average across modeled bureaus",
        "gap_to_benchmark_pp": round(actual - y_mean, 2),
        "residual_sd_pp": round(resid_sd, 2),
        "residual_z": round(resid_z, 2),
        "verdict": verdict,
        "percentile_rank": round(pct_rank, 1),
        "residual_percentile_rank": round(resid_rank, 1),
        "loo_predicted_pct": None if loo_pred is None else round(loo_pred, 2),
        "loo_residual_pp": None if loo_resid is None else round(loo_resid, 2),
        "r_squared": fit["r_squared"],
        "cv_r_squared": fit["cv_r_squared"],
        "fit_quality": fit["fit_quality"],
        "fit_quality_note": fit["fit_quality_note"],
        "contributions": contributions,
        "top_factors_above_benchmark": above,
        "top_factors_below_benchmark": below,
        "playbook_actions": [
            {"factor": c["factor_label"], "contribution_pp": c["contribution_pp"], "actions": c["playbook"]}
            for c in above
            if c["playbook"]
        ],
        "headline": headline,
    }


# ---------------------------------------------------------------------------
# Non-linear threshold analysis
# ---------------------------------------------------------------------------

def compute_threshold_curve(
    con: duckdb.DuckDBPyConnection,
    predictor: str = "workload_reasonable",
    outcome: str = "core_voluntary_attrition_rate",
    quarter: str = "full_window",
    n_bins: int = 4,
) -> dict[str, Any]:
    """Headcount-balanced bins on a predictor: where does the outcome actually bend?

    Bureaus are sorted by the predictor and cut so every bin holds roughly the same
    number of employees. Each bin reports the pooled (headcount-weighted) outcome and
    DRP rate, so a real threshold shows up as a step rather than being averaged away.
    """
    if outcome not in OUTCOME_SPECS:
        outcome = "core_voluntary_attrition_rate"
    if quarter not in QUARTER_WINDOWS:
        quarter = "full_window"
    start_p, end_p, window_label = QUARTER_WINDOWS[quarter]
    n_bins = max(2, min(int(n_bins), 6))

    specs = {c: (lbl, cat) for c, lbl, cat in [*PREDICTOR_SPECS, *EXTRA_CURVE_SPECS]}
    base = {
        "predictor_key": predictor,
        "outcome_key": outcome,
        "outcome_label": OUTCOME_SPECS[outcome]["label"],
        "quarter": quarter,
        "window_label": window_label,
    }
    if predictor not in specs:
        return {**base, "ok": False, "error": f"Unknown predictor '{predictor}'.", "valid_predictors": sorted(specs)}

    rows = [
        r for r in _fetch_subagency_panel(con, start_p, end_p)
        if r.get(predictor) is not None and r.get(outcome) is not None and (r.get("avg_hc") or 0) > 0
    ]
    if len(rows) < n_bins * 3:
        return {**base, "ok": False, "error": f"Only {len(rows)} bureaus carry '{predictor}'; need {n_bins * 3}+."}

    rows.sort(key=lambda r: float(r[predictor]))
    hc = np.array([float(r["avg_hc"]) for r in rows])
    total = float(hc.sum())
    mid = (np.cumsum(hc) - hc / 2.0) / total  # headcount midpoint of each bureau, 0..1
    bin_of = np.minimum((mid * n_bins).astype(int), n_bins - 1)

    def pooled(rs: list[dict[str, Any]], key: str) -> float:
        h = sum(float(r["avg_hc"]) for r in rs)
        return sum(float(r["avg_hc"]) * float(r[key]) for r in rs if r.get(key) is not None) / h

    bins: list[dict[str, Any]] = []
    for b in range(n_bins):
        members = [r for r, k in zip(rows, bin_of) if k == b]
        if not members:
            continue
        xs = [float(r[predictor]) for r in members]
        bins.append({
            "bin": len(bins) + 1,
            "label": f"Q{len(bins) + 1}",
            "predictor_min": round(min(xs), 2),
            "predictor_max": round(max(xs), 2),
            "predictor_mean": round(pooled(members, predictor), 2),
            "n_bureaus": len(members),
            "employees": int(round(sum(float(r["avg_hc"]) for r in members))),
            "outcome_pct": round(pooled(members, outcome), 2),
            "core_voluntary_attrition_pct": round(pooled(members, "core_voluntary_attrition_rate"), 2),
            "drp_takeup_pct": round(pooled(members, "drp_takeup_rate"), 2),
            "bureau_outcome_min": round(min(float(r[outcome]) for r in members), 2),
            "bureau_outcome_max": round(max(float(r[outcome]) for r in members), 2),
            "bureaus_sample": [r["sub_agency"] for r in sorted(members, key=lambda r: -float(r["avg_hc"]))[:3]],
        })
    if len(bins) >= 1:
        bins[0]["label"] += " (lowest)"
        bins[-1]["label"] += " (highest)" if len(bins) > 1 else ""
    for i, b in enumerate(bins):
        b["step_from_prev_pp"] = None if i == 0 else round(b["outcome_pct"] - bins[i - 1]["outcome_pct"], 2)

    vals = [b["outcome_pct"] for b in bins]
    diffs = [vals[i] - vals[i - 1] for i in range(1, len(vals))]
    total_abs = sum(abs(d) for d in diffs) or 1e-9
    big = max(range(len(diffs)), key=lambda i: abs(diffs[i])) if diffs else 0
    monotonic = all(d >= -1e-9 for d in diffs) or all(d <= 1e-9 for d in diffs)
    big_share = abs(diffs[big]) / total_abs if diffs else 0.0
    if not monotonic:
        lo_i, hi_i = int(np.argmin(vals)), int(np.argmax(vals))
        shape = "u_shaped" if 0 < lo_i < len(vals) - 1 else "inverted_u" if 0 < hi_i < len(vals) - 1 else "non_monotonic"
    elif len(diffs) >= 2 and big_share >= 0.6:
        shape = "threshold"
    else:
        shape = "roughly_linear"

    w = np.sqrt(hc) / np.sqrt(hc).sum()
    xs_all = np.array([float(r[predictor]) for r in rows])
    ys_all = np.array([float(r[outcome]) for r in rows])
    xm, ym = float(np.sum(w * xs_all)), float(np.sum(w * ys_all))
    sx = math.sqrt(max(float(np.sum(w * (xs_all - xm) ** 2)), 1e-12))
    sy = math.sqrt(max(float(np.sum(w * (ys_all - ym) ** 2)), 1e-12))
    corr = float(np.sum(w * (xs_all - xm) * (ys_all - ym)) / (sx * sy))

    label, category = specs[predictor]
    spread = vals[-1] - vals[0]
    summary = (
        f"Moving from the lowest to the highest {label} bin shifts {OUTCOME_SPECS[outcome]['label'].lower()} "
        f"by {spread:+.2f} pp ({vals[0]:.2f}% to {vals[-1]:.2f}%)."
    )
    if shape == "threshold" and diffs:
        a, b = bins[big], bins[big + 1]
        summary += (
            f" Most of that ({big_share * 100:.0f}%) happens in one step, between {label} of "
            f"{a['predictor_max']:.1f} and {b['predictor_min']:.1f} ({diffs[big]:+.2f} pp)."
        )
    elif shape in ("u_shaped", "inverted_u", "non_monotonic"):
        summary += " The relationship is not a straight line; read the bins, not a single slope."

    return {
        **base,
        "ok": True,
        "predictor_label": label,
        "predictor_category": category,
        "n_bureaus": len(rows),
        "n_bins": len(bins),
        "total_employees": int(round(total)),
        "binning": "Headcount-balanced: bureaus sorted by predictor, cut into equal-employee bins",
        "bins": bins,
        "overall_outcome_pct": round(pooled(rows, outcome), 2),
        "spread_pp": round(spread, 2),
        "monotonic": monotonic,
        "shape": shape,
        "largest_step": None if not diffs else {
            "from_bin": bins[big]["label"],
            "to_bin": bins[big + 1]["label"],
            "step_pp": round(diffs[big], 2),
            "share_of_total_movement_pct": round(big_share * 100, 1),
            "predictor_range": [bins[big]["predictor_max"], bins[big + 1]["predictor_min"]],
        },
        "weighted_correlation": round(corr, 3),
        "summary": summary,
        "caveat": "Bins are bureau-level groupings (association, not causation); each bin holds only a handful of bureaus.",
    }
