"""Layer 3: do 2024 survey scores and workforce traits line up with 2025-2026 exits, bureau by bureau?

Links OPM FEVS climate scores (2024 levels and the 2022 -> 2024 change) and workforce traits
(span of control, retirement exposure, AI task exposure, role complexity, permanent share,
senior-band share) to four outcomes: voluntary quits, deferred resignations, all separations
and headcount change. Each row is one bureau, so nothing here describes individual people.

How a result earns its wording:
  * The ridge penalty is chosen inside each training fold, never on the held-out bureaus.
  * Fit is judged on held-out bureaus (5-fold, 40 seeded shuffles), again without the most extreme
    bureau, and again on whole departments the model has not seen.
  * Factors are listed only when all three beat guessing the average. Otherwise the raw
    one-at-a-time correlations are returned, in a fixed order, with 95% ranges and a correction for
    testing all of them at once.
  * A sub-cut that is too small falls back to its parent group and says so. This is a fallback
    between separate models, not a multilevel model.

Also exposes ``diagnose_bureau`` (how one bureau compares) and ``compute_threshold_curve``
(does the outcome differ across headcount-balanced bins by more than chance).
"""
from __future__ import annotations

import math
from typing import Any, NamedTuple

import duckdb
import numpy as np

from .registry import driver_quarter_windows
from .semantic import get_playbook_for_driver
from .taxonomy import MAJOR_FUNCTIONS

MIN_UNITS_FOR_MODEL = 10
MIN_FUNCTION_CELLS = 12
MIN_UNIT_HEADCOUNT = 100
MIN_FUNCTION_CELL_HEADCOUNT = 35
RIDGE_ALPHAS = (1.0, 3.0, 10.0, 30.0, 100.0, 300.0, 1000.0, 3000.0)
RESAMPLES = 1000  # 200 left only 5 draws in each 2.5% tail
SEED = 42
CV_FOLDS = 5
CV_REPEATS = 40  # one shuffle of 86 bureaus can move R-squared by 0.1 or more
MIN_HELD_OUT_R2 = 0.05  # below this the model is no better than guessing the average

UNIT_NOTE = "Each data point is a bureau, not a person, so these results cannot say which employees quit."

OUTCOME_SPECS: dict[str, dict[str, str]] = {
    "core_voluntary_attrition_rate": {
        "label": "Core Voluntary Attrition Rate",
        "description": "Non-DRP voluntary quits divided by average headcount (%)",
        "plain": "quit rates",
        "higher_is": "worse",
    },
    "drp_takeup_rate": {
        "label": "Deferred Resignation (DRP) Take-Up Rate",
        "description": "DRP exits divided by average headcount (%)",
        "plain": "deferred resignation rates",
        "higher_is": "restructuring",
    },
    "total_separation_rate": {
        "label": "Total Separation Rate",
        "description": "All separations divided by average headcount (%)",
        "plain": "total separation rates",
        "higher_is": "worse",
    },
    "net_headcount_change_pct": {
        "label": "Net Headcount Change (%)",
        "description": "Percentage change in active headcount across the window",
        "plain": "headcount changes",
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

# The index is the average of its three parts, which are already predictors, so it stays out of the model.
ENGAGEMENT_SPEC = ("eei_overall", "Overall Engagement (EEI)", "Climate (FEVS 2024)")

# Columns the threshold curve can bin on beyond the model predictors.
EXTRA_CURVE_SPECS: list[tuple[str, str, str]] = [
    ENGAGEMENT_SPEC,
    ("avg_automation_pct", "AI Task Automation Share (Anthropic Index)", "Skills & AI"),
    ("avg_augmentation_pct", "AI Task Augmentation Share (Anthropic Index)", "Skills & AI"),
]

QUARTER_WINDOWS: dict[str, tuple[str, str, str]] = driver_quarter_windows()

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
                -- Traits come from each bureau's first month here. An average over the window would
                -- include months after the exits it is compared with.
                ARG_MIN(span_of_control, period) AS span_of_control,
                ARG_MIN(100.0 * retirement_risk_hc / NULLIF(headcount, 0), period) AS retirement_risk_pct,
                ARG_MIN(100.0 * permanent_hc / NULLIF(headcount, 0), period) AS permanent_pct,
                ARG_MIN(100.0 * senior_band_hc / NULLIF(headcount, 0), period) AS senior_band_pct,
                ARG_MIN(100.0 * ai_exposure_sum / NULLIF(ai_exposure_n, 0), period) AS avg_ai_exposure,
                ARG_MIN(job_zone_sum / NULLIF(job_zone_n, 0), period) AS avg_job_zone,
                ARG_MIN(auto_share_sum / NULLIF(auto_share_n, 0), period) AS avg_automation_pct,
                ARG_MIN(aug_share_sum / NULLIF(aug_share_n, 0), period) AS avg_augmentation_pct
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
                ARG_MIN(c.span_of_control, c.period) AS span_of_control,
                ARG_MIN(100.0 * c.retirement_risk_hc / NULLIF(c.headcount, 0), c.period) AS retirement_risk_pct,
                ARG_MIN(100.0 * c.permanent_hc / NULLIF(c.headcount, 0), c.period) AS permanent_pct,
                ARG_MIN(100.0 * c.senior_band_hc / NULLIF(c.headcount, 0), c.period) AS senior_band_pct,
                ARG_MIN(100.0 * c.ai_exposure_sum / NULLIF(c.ai_exposure_n, 0), c.period) AS avg_ai_exposure,
                ARG_MIN(c.job_zone_sum / NULLIF(c.job_zone_n, 0), c.period) AS avg_job_zone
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

class _Ridge(NamedTuple):
    alpha: float
    beta: np.ndarray  # outcome points per 1 SD of each predictor
    fill: np.ndarray
    mu: np.ndarray
    sd: np.ndarray  # infinite where a predictor does not vary, so it contributes nothing
    y_mean: float

    def z(self, raw: np.ndarray) -> np.ndarray:
        return (np.where(np.isnan(raw), self.fill, raw) - self.mu) / self.sd

    def predict(self, raw: np.ndarray) -> np.ndarray:
        return self.y_mean + self.z(raw) @ self.beta


def _fit_ridge(raw: np.ndarray, y: np.ndarray, w: np.ndarray, alpha: float | None = None) -> _Ridge:
    """Weighted standardized ridge. Filling, scaling and the penalty all come from these rows only.

    Without `alpha`, the penalty is the one that best predicts each row when that row is left out.
    """
    wt = w / w.sum()
    known = ~np.isnan(raw)
    fill = np.where(known, raw, 0.0).sum(axis=0) / np.maximum(known.sum(axis=0), 1)
    X = np.where(known, raw, fill)
    mu = wt @ X
    sd = np.sqrt(np.maximum(wt @ (X - mu) ** 2, 0.0))
    sd = np.where(sd < 1e-5, np.inf, sd)
    y_mean = float(wt @ y)
    root = np.sqrt(wt * len(y))  # weights sum to n, so the penalty means the same at every sample size
    A, t = (X - mu) / sd * root[:, None], (y - y_mean) * root
    U, s, Vt = np.linalg.svd(A, full_matrices=False)
    Ut = U.T @ t
    if alpha is None:
        def left_out_error(a: float) -> float:
            shrink = s**2 / (s**2 + a)
            leverage = U**2 @ shrink + wt  # the last term is the average, which each row also moves
            return float(np.sum(((t - U @ (shrink * Ut)) / (1.0 - np.minimum(leverage, 0.99))) ** 2))
        alpha = min(RIDGE_ALPHAS, key=left_out_error)
    return _Ridge(alpha, Vt.T @ (s / (s**2 + alpha) * Ut), fill, mu, sd, y_mean)


def _held_out_r2(raw: np.ndarray, y: np.ndarray, w: np.ndarray, folds: list[np.ndarray]) -> float:
    """R-squared on held-out rows, against guessing the training rows' average."""
    miss = base = 0.0
    for test in folds:
        train = np.setdiff1d(np.arange(len(y)), test)
        fit = _fit_ridge(raw[train], y[train], w[train])
        miss += float(np.sum(w[test] * (y[test] - fit.predict(raw[test])) ** 2))
        base += float(np.sum(w[test] * (y[test] - fit.y_mean) ** 2))
    return 1.0 - miss / base if base > 1e-12 else 0.0


def _cross_validated_r2(raw: np.ndarray, y: np.ndarray, w: np.ndarray) -> float | None:
    """Five folds, averaged over seeded shuffles. Negative means worse than guessing the average."""
    n = len(y)
    if n < 10:
        return None
    rng = np.random.default_rng(SEED)
    orders = (rng.permutation(n) for _ in range(CV_REPEATS))
    return float(np.mean([_held_out_r2(raw, y, w, [o[f::CV_FOLDS] for f in range(CV_FOLDS)]) for o in orders]))


def _validate(raw: np.ndarray, y: np.ndarray, w: np.ndarray, departments: list[str]) -> dict[str, float | None]:
    """Held-out fit three ways: at random, without the most extreme unit, and on unseen departments."""
    n = len(y)
    keep = np.arange(n) != int(np.argmax(w * (y - np.average(y, weights=w)) ** 2))
    groups = np.array(departments)
    names = np.unique(groups)
    return {
        "random_folds": _cross_validated_r2(raw, y, w),
        "without_most_extreme_bureau": _cross_validated_r2(raw[keep], y[keep], w[keep]),
        "unseen_departments": _held_out_r2(raw, y, w, [np.flatnonzero(groups == g) for g in names]) if len(names) >= 3 else None,
    }


def _judge(checks: dict[str, float | None], r2_in: float, n: int, outcome: str) -> tuple[str, bool, str]:
    """(tier, whether factors may be listed, the verdict in plain words).

    The lowest of the three held-out checks decides. The fit on the bureaus it was trained on never does.
    """
    plain = OUTCOME_SPECS[outcome]["plain"]
    cv, alone, unseen = checks["random_folds"], checks["without_most_extreme_bureau"], checks["unseen_departments"]
    if cv is None:
        return "Not estimable", False, (
            f"There are too few bureaus ({n}) to test the model on ones it has not seen, so there is no order of importance to give.")

    def against_average(value: float) -> str:
        return "worse than" if value < -MIN_HELD_OUT_R2 else "no better than"

    no = f"These survey scores and workforce traits do not predict {plain} across these {n} bureaus."
    if cv < MIN_HELD_OUT_R2:
        text = (f"{no} On bureaus it has not seen, the model does {against_average(cv)} guessing the average (cross-validated R² {cv:.2f}, "
                f"against {r2_in:.2f} on the bureaus it was fitted to), so there is no order of importance to give.")
        if alone is not None and alone >= MIN_HELD_OUT_R2:
            text += f" Leaving out the single most extreme bureau lifts that only to {alone:.2f}, which is weak."
        return "Not predictive", False, text
    if alone is not None and alone < MIN_HELD_OUT_R2:
        return "Not predictive", False, (
            f"{no} The fit rests on one bureau: cross-validated R² is {cv:.2f} with every bureau and {alone:.2f} without the most extreme one, "
            "so there is no order of importance to give.")
    if unseen is not None and unseen < MIN_HELD_OUT_R2:
        return "Weak", False, (
            f"The fit is weak at best, so there is no order of importance to give. Cross-validated R² for {plain} is {cv:.2f}, but on a department "
            f"the model has not seen it is {unseen:.2f}, {against_average(unseen)} guessing the average. What it picks up is mostly differences between departments.")
    lowest = min(v for v in (cv, alone, unseen) if v is not None)
    hardest = f", and {lowest:.2f} on the hardest of the held-out checks" if round(lowest, 2) < round(cv, 2) else ""
    tier = "Strong" if lowest >= 0.40 else "Moderate" if lowest >= 0.20 else "Weak"
    return tier, True, (
        f"This is a {tier.lower()} fit: cross-validated R² {cv:.2f}{hardest}, against {r2_in:.2f} "
        f"on the bureaus it was fitted to. The factors listed go together with {plain}. That does not show they cause them.")


def correlation_with_range(x: np.ndarray, y: np.ndarray) -> tuple[float, float, float]:
    """Plain correlation with a 95% range from resampling the rows. Every row counts once."""
    rng = np.random.default_rng(SEED)
    idx = rng.integers(0, len(x), (RESAMPLES, len(x)))
    xb, yb = x[idx], y[idx]
    xb, yb = xb - xb.mean(axis=1, keepdims=True), yb - yb.mean(axis=1, keepdims=True)
    scale = np.sqrt((xb**2).sum(axis=1) * (yb**2).sum(axis=1))
    r = (xb * yb).sum(axis=1)[scale > 0] / scale[scale > 0]
    low, high = np.percentile(r, [2.5, 97.5])
    return float(np.corrcoef(x, y)[0, 1]), float(low), float(high)


def _relationships(rows: list[dict[str, Any]], outcome_key: str) -> list[dict[str, Any]]:
    """Each score on its own against the outcome, in a fixed order that says nothing about size.

    `holds_up` asks whether a correlation this large would still be rare if all of them were tested
    on shuffled outcomes at once (a permutation test on the largest correlation).
    """
    y = np.array([float(r[outcome_key]) for r in rows])
    out: list[dict[str, Any]] = []
    columns: list[np.ndarray] = []
    for col, label, cat in [ENGAGEMENT_SPEC, *PREDICTOR_SPECS]:
        have = np.array([r.get(col) is not None for r in rows])
        if have.sum() < max(6, int(0.7 * len(rows))):
            continue
        x = np.array([float(r[col]) for r, ok in zip(rows, have) if ok])
        if np.std(x) < 1e-5 or np.std(y[have]) < 1e-6:
            continue
        r_value, low, high = correlation_with_range(x, y[have])
        filled = np.zeros(len(rows))
        filled[have] = (x - x.mean()) / x.std()
        columns.append(filled)
        out.append({"factor_key": col, "factor_label": label, "category": cat, "correlation_r": round(r_value, 2),
                    "correlation_r_95_low": round(low, 2), "correlation_r_95_high": round(high, 2),
                    "correlation_excludes_zero": bool(low > 0 or high < 0)})
    if out:
        rng = np.random.default_rng(SEED)
        Z, yz = np.column_stack(columns) / len(y), (y - y.mean()) / y.std()
        largest = np.array([np.abs(yz[rng.permutation(len(y))] @ Z).max() for _ in range(RESAMPLES)])
        for row, seen in zip(out, np.abs(yz @ Z)):
            row["holds_up_after_testing_all"] = bool(np.mean(largest >= seen - 1e-12) < 0.05)
    return out


def _relationships_note(found: list[dict[str, Any]]) -> str:
    total, held = len(found), [r["factor_label"] for r in found if r["holds_up_after_testing_all"]]
    clear = sum(r["correlation_excludes_zero"] for r in found)
    return (f"Correlations across bureaus, one score at a time, in a fixed order. {clear} of {total} have a 95% range that excludes zero. "
            + (f"After allowing for testing all {total} at once, {len(held)} still stand{'s' if len(held) == 1 else ''} out: {', '.join(held)}."
               if held else f"After allowing for testing all {total} at once, none stands out from chance."))


def _prepare_design(rows: list[dict[str, Any]], outcome_key: str) -> dict[str, Any] | None:
    """Rows, outcome, predictors and sqrt(headcount) weights. Nothing is filled or scaled here."""
    valid = [r for r in rows if r.get(outcome_key) is not None and (r.get("avg_hc") or 0) > 0]
    # DuckDB GROUP BY order is not stable; fix the order so seeded folds/resamples reproduce exactly.
    valid.sort(key=lambda r: (str(r.get("sub_agency_code")), str(r.get("major_function") or "")))
    n = len(valid)
    if n < 6:
        return None
    y = np.array([float(r[outcome_key]) for r in valid])
    w = np.sqrt([max(float(r["avg_hc"]), 1.0) for r in valid])
    w = w / w.sum()
    y_std = math.sqrt(float(w @ (y - w @ y) ** 2))
    kept, columns = [], []
    for spec in PREDICTOR_SPECS:
        column = np.array([np.nan if r.get(spec[0]) is None else float(r[spec[0]]) for r in valid])
        if np.sum(~np.isnan(column)) >= max(6, int(0.7 * n)) and np.nanstd(column) >= 1e-5:
            kept.append(spec)
            columns.append(column)
    if not kept or y_std < 1e-6:
        return None
    return {"valid": valid, "n": n, "y": y, "w": w, "y_std": y_std, "kept": kept, "raw": np.column_stack(columns)}


def _resampled_effects(D: dict[str, Any], fit: _Ridge) -> np.ndarray:
    """Refit on resampled bureaus at the chosen penalty. Effects stay in points per full-sample SD."""
    rng = np.random.default_rng(SEED)
    out = np.empty((RESAMPLES, len(fit.beta)))
    unit = np.where(np.isinf(fit.sd), 0.0, fit.sd)
    for b in range(RESAMPLES):
        idx = rng.integers(0, D["n"], D["n"])
        again = _fit_ridge(D["raw"][idx], D["y"][idx], D["w"][idx], fit.alpha)
        out[b] = again.beta / again.sd * unit
    return out


def _fit_model(rows: list[dict[str, Any]], outcome_key: str, *, factors: bool = True) -> dict[str, Any]:
    """Fit, test on held-out bureaus, and list factors only when that test supports it."""
    D = _prepare_design(rows, outcome_key)
    if D is None:
        n_valid = len([r for r in rows if r.get(outcome_key) is not None and (r.get("avg_hc") or 0) > 0])
        return {"ok": False, "n": n_valid}
    raw, y, w, n = D["raw"], D["y"], D["w"], D["n"]
    fit = _fit_ridge(raw, y, w)
    r2_in = max(0.0, 1.0 - float(w @ (y - fit.predict(raw)) ** 2) / D["y_std"] ** 2)
    checks = _validate(raw, y, w, [str(r.get("department_code")) for r in D["valid"]])
    tier, supported, verdict = _judge(checks, r2_in, n, outcome_key)

    out: dict[str, Any] = {
        "ok": True,
        "n_units": n,
        "total_employees": int(round(sum(float(r["avg_hc"]) for r in D["valid"]))),
        "outcome_mean": round(fit.y_mean, 2),
        "r_squared": round(r2_in, 3),
        "cv_r_squared": None if checks["random_folds"] is None else round(checks["random_folds"], 3),
        "held_out_checks": {k: None if v is None else round(v, 2) + 0.0 for k, v in checks.items()},
        "fit_quality": tier,
        "supports_factor_list": supported,
        "verdict": verdict,
        "drivers": [],
        "relationships": [],
        "_design": D,
        "_fit": fit,
    }
    if not factors:
        return out
    if not supported:
        found = _relationships(D["valid"], outcome_key)
        return {**out, "relationships": found, "relationships_note": _relationships_note(found)}

    effects = _resampled_effects(D, fit)
    low, high = np.percentile(effects, [2.5, 97.5], axis=0)
    stable = np.mean(np.sign(effects) == np.sign(fit.beta), axis=0)
    for i, (col, label, cat) in enumerate(D["kept"]):
        have = ~np.isnan(raw[:, i])
        clear = bool(round(float(low[i]), 2) > 0 or round(float(high[i]), 2) < 0)
        r_value, r_low, r_high = correlation_with_range(raw[have, i], y[have])
        out["drivers"].append({
            "factor_key": col,
            "factor_label": label,
            "category": cat,
            "goes_with": f"{'higher' if fit.beta[i] > 0 else 'lower'} {OUTCOME_SPECS[outcome_key]['plain']}",
            "outcome_pp_per_sd": round(float(fit.beta[i]), 2),
            "outcome_pp_per_sd_95_low": round(float(low[i]), 2),
            "outcome_pp_per_sd_95_high": round(float(high[i]), 2),
            "outcome_pp_per_sd_excludes_zero": clear,
            "bootstrap_sign_stability_pct": round(100.0 * float(stable[i]), 1),
            "correlation_r": round(r_value, 2),
            "correlation_r_95_low": round(r_low, 2),
            "correlation_r_95_high": round(r_high, 2),
            "playbook": get_playbook_for_driver(col) if clear else [],
        })
    out["drivers"].sort(key=lambda d: abs(d["outcome_pp_per_sd"]), reverse=True)
    return out


# ---------------------------------------------------------------------------
# Model with parent-group fallback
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
    major_function: str | None = None,
) -> dict[str, Any]:
    """Fit the smallest group that can support a model, falling back to its parent and saying so."""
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
        return _fit_model(_fetch_subagency_panel(con, start_p, end_p), outcome)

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
                    cand = _fit_model(cells, outcome)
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
                fit = _fit_model(dept_rows, outcome)
                if fit.get("ok"):
                    model_level = "department"
                    fallback_reason = (
                        f"A single bureau ({sub_agency_code}) cannot be compared across organizations "
                        f"on its own; automatically fell back to the parent department model "
                        f"({department_code}, {fit['n_units']} matched bureaus)."
                    )
        if not fit.get("ok"):
            fit = ent_fit()
            model_level = "enterprise"
            fallback_reason = (
                f"Sub-agency ({sub_agency_code}) and its parent department had fewer than "
                f"{MIN_UNITS_FOR_MODEL} matched survey bureaus; automatically fell back to the "
                f"7-department Enterprise model ({fit.get('n_units', 0)} matched bureaus)."
            )
    elif department_code:
        dept_rows = _fetch_subagency_panel(con, start_p, end_p, department_code=department_code)
        if len(dept_rows) >= MIN_UNITS_FOR_MODEL:
            fit = _fit_model(dept_rows, outcome)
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

    drivers = fit.get("drivers", [])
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
        "verdict": fit.get("verdict"),
        "fit_quality": fit.get("fit_quality"),
        "supports_factor_list": fit.get("supports_factor_list", False),
        "cv_r_squared": fit.get("cv_r_squared"),
        "r_squared": fit.get("r_squared"),
        "held_out_checks": fit.get("held_out_checks"),
        "drivers": drivers,
        "relationships": fit.get("relationships", []),
        "relationships_note": fit.get("relationships_note"),
        "unit_note": UNIT_NOTE,
        "local_context": local_context,
        "top_playbooks": [
            {"factor": d["factor_label"], "goes_with": d["goes_with"], "actions": d["playbook"]}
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
    """How far one bureau is from the average, and from the model where the model earns an expectation.

    With a model that holds up on held-out bureaus, contribution_j = beta_j * z_j, and the
    contributions sum to (fitted - average). Otherwise there is no expected value and no factor
    split: only how the bureau ranks and where its workforce and scores differ from the average.
    """
    if outcome not in OUTCOME_SPECS:
        outcome = "core_voluntary_attrition_rate"
    if quarter not in QUARTER_WINDOWS:
        quarter = "full_window"
    start_p, end_p, window_label = QUARTER_WINDOWS[quarter]

    rows = _fetch_subagency_panel(con, start_p, end_p)
    model = _fit_model(rows, outcome, factors=False)
    base = {
        "sub_agency_code": sub_agency_code,
        "outcome_key": outcome,
        "outcome_label": OUTCOME_SPECS[outcome]["label"],
        "quarter": quarter,
        "window_label": window_label,
    }
    if not model.get("ok"):
        return {**base, "ok": False, "error": "Enterprise model could not be fit for this window."}

    D, fit = model["_design"], model["_fit"]
    idx = next((i for i, r in enumerate(D["valid"]) if r["sub_agency_code"] == sub_agency_code), None)
    if idx is None:
        return {
            **base, "ok": False,
            "error": (
                f"{sub_agency_code} is not in the modeled set (needs an exact FEVS bureau match, "
                f"30+ respondents and {MIN_UNIT_HEADCOUNT}+ average employees)."
            ),
        }
    row, y, n = D["valid"][idx], D["y"], D["n"]
    actual, average = float(y[idx]), fit.y_mean
    z = fit.z(D["raw"][idx])
    imputed = np.isnan(D["raw"][idx])
    rank = int(np.sum(y > actual)) + 1
    plain = OUTCOME_SPECS[outcome]["plain"]

    traits = [
        {
            "factor_key": col,
            "factor_label": label,
            "category": cat,
            "bureau_value": round(float(row[col]), 2),
            "average_bureau_value": round(float(fit.mu[j]), 2),
            "z_score": round(float(z[j]), 2),
        }
        for j, (col, label, cat) in enumerate(D["kept"]) if not imputed[j]
    ]
    out = {
        **base,
        "ok": True,
        "sub_agency": row["sub_agency"],
        "department_code": row["department_code"],
        "department": row.get("department"),
        "sample_units": n,
        "outcome_higher_is": OUTCOME_SPECS[outcome]["higher_is"],
        "actual_pct": round(actual, 2),
        "benchmark_pct": round(average, 2),
        "benchmark_label": "Square-root headcount-weighted average across matched bureaus",
        "gap_to_benchmark_pp": round(actual - average, 2),
        "rank_from_highest": rank,
        "percentile_rank": round(100.0 * float(np.mean(y < actual)), 1),
        "fit_quality": model["fit_quality"],
        "supports_factor_list": model["supports_factor_list"],
        "verdict": model["verdict"],
        "cv_r_squared": model["cv_r_squared"],
        "r_squared": model["r_squared"],
        "held_out_checks": model["held_out_checks"],
        "unit_note": UNIT_NOTE,
        "predicted_pct": None,
        "loo_predicted_pct": None,
        "loo_residual_pp": None,
        "contributions": [],
        "profile": [],
        "headline": f"{row['sub_agency']} is at {actual:.1f}% on {OUTCOME_SPECS[outcome]['label'].removesuffix(' (%)').lower()}, against an average of {average:.1f}%. It ranks {rank} of {n} bureaus, highest first.",
    }
    if not model["supports_factor_list"]:
        return {
            **out,
            "profile": sorted(traits, key=lambda t: abs(t["z_score"]), reverse=True)[:6],
            "reason_note": "The model cannot say why, because its fit does not hold up on bureaus or departments it has not seen.",
            "profile_note": "Where this bureau differs most from the average bureau, in standard deviations. These are differences, not reasons.",
        }

    # Refit without this bureau and predict it from the others.
    others = np.arange(n) != idx
    without = _fit_ridge(D["raw"][others], y[others], D["w"][others])
    expected = float(without.predict(D["raw"][idx][None, :])[0])
    parts = {t["factor_key"]: t for t in traits}
    contributions = [
        {
            **parts[col],
            "contribution_pp": round(float(fit.beta[j] * z[j]), 2),
            "goes_with": f"{'higher' if fit.beta[j] * z[j] > 0 else 'lower'} {plain}",
        }
        for j, (col, _label, _cat) in enumerate(D["kept"]) if col in parts
    ]
    contributions.sort(key=lambda d: abs(d["contribution_pp"]), reverse=True)
    return {
        **out,
        "predicted_pct": round(float(fit.predict(D["raw"][idx][None, :])[0]), 2),
        "loo_predicted_pct": round(expected, 2),
        "loo_residual_pp": round(actual - expected, 2),
        "contributions": contributions,
        "contributions_note": (
            "How the model splits its own fitted value, in points above or below the average. The split describes the model, "
            "not causes, and is only as good as the fit."),
        "headline": f"{out['headline']} From the other bureaus, the model would expect {expected:.1f}%.",
    }


# ---------------------------------------------------------------------------
# Threshold analysis
# ---------------------------------------------------------------------------

def compute_threshold_curve(
    con: duckdb.DuckDBPyConnection,
    predictor: str = "workload_reasonable",
    outcome: str = "core_voluntary_attrition_rate",
    quarter: str = "full_window",
    n_bins: int = 4,
) -> dict[str, Any]:
    """Headcount-balanced bins on a predictor: does the outcome differ across them by more than chance?

    Bureaus are sorted by the predictor and cut so every bin holds roughly the same
    number of employees. Each bin reports the pooled (headcount-weighted) outcome and
    DRP rate. Four bins always have a largest step, so none is called a tipping point.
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

    rows.sort(key=lambda r: (float(r[predictor]), str(r["sub_agency_code"])))  # one order, so resamples reproduce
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

    # Could bins this far apart, or a lowest-to-highest gap this large, come from which bureaus happen to be here?
    xs_all = np.array([float(r[predictor]) for r in rows])
    ys_all = np.array([float(r[outcome]) for r in rows])

    def binned(order: np.ndarray, ys: np.ndarray) -> np.ndarray:
        order = order[np.argsort(xs_all[order], kind="stable")]
        h, v = hc[order], ys[order]
        k = np.minimum(((np.cumsum(h) - h / 2.0) / h.sum() * n_bins).astype(int), n_bins - 1)
        size = np.bincount(k, h, n_bins)
        return np.divide(np.bincount(k, h * v, n_bins), size, out=np.full(n_bins, np.nan), where=size > 0)

    n, everyone, rng = len(rows), np.arange(len(rows)), np.random.default_rng(SEED)
    spread_seen = np.ptp(binned(everyone, ys_all))
    shuffled = [np.nan_to_num(np.nanmax(v) - np.nanmin(v)) for v in (binned(everyone, ys_all[rng.permutation(n)]) for _ in range(RESAMPLES))]
    by_chance = float(np.mean(np.array(shuffled) >= spread_seen - 1e-12))
    resampled = np.array([binned(rng.integers(0, n, n), ys_all) for _ in range(RESAMPLES)])
    gap_low, gap_high = (float(v) for v in np.nanpercentile(resampled[:, -1] - resampled[:, 0], [2.5, 97.5]))
    r_value, r_low, r_high = correlation_with_range(xs_all, ys_all)

    vals = [b["outcome_pct"] for b in bins]
    steps = [round(b - a, 2) for a, b in zip(vals, vals[1:])]
    label, category = specs[predictor]
    plain = OUTCOME_SPECS[outcome]["plain"]
    gap = vals[-1] - vals[0]
    differs, slopes = by_chance < 0.05, gap_low > 0 or gap_high < 0
    direction = all(d >= 0 for d in steps) or all(d <= 0 for d in steps)
    shape = "no_clear_pattern" if not differs else "steady" if slopes and direction else "uneven"
    ends = f"{vals[0]:.2f}% in the lowest group and {vals[-1]:.2f}% in the highest ({gap:+.2f} pp, 95% range {gap_low:+.2f} to {gap_high:+.2f})"
    chance = f"Shuffling the bureaus gives groups at least this far apart {by_chance * 100:.0f}% of the time"
    summary = {
        "no_clear_pattern": f"There is no clear pattern and no tipping point. Pooled {plain} are {ends}. {chance}, so the ups and downs between groups may be chance.",
        "uneven": f"The groups differ by more than chance, but not in a straight line. Pooled {plain} are {ends}. {chance}. This does not locate a tipping point.",
        "steady": f"Pooled {plain} are {ends} and move the same way across every group. {chance}. This does not locate a tipping point.",
    }[shape]

    return {
        **base,
        "ok": True,
        "predictor_label": label,
        "predictor_category": category,
        "n_bureaus": n,
        "n_bins": len(bins),
        "total_employees": int(round(total)),
        "binning": "Headcount-balanced: bureaus sorted by predictor, cut into equal-employee bins. A few large bureaus carry most of the weight in each.",
        "verdict": summary,
        "shape": shape,
        "bins": bins,
        "overall_outcome_pct": round(pooled(rows, outcome), 2),
        "gap_pp": round(gap, 2),
        "gap_pp_95_low": round(gap_low, 2),
        "gap_pp_95_high": round(gap_high, 2),
        "chance_of_groups_this_far_apart": round(by_chance, 3),
        "correlation_r": round(r_value, 2),
        "correlation_r_95_low": round(r_low, 2),
        "correlation_r_95_high": round(r_high, 2),
        "summary": summary,
        "unit_note": UNIT_NOTE,
        "caveat": "Bins are bureau-level groupings (association, not causation); each bin holds only a handful of bureaus.",
    }
