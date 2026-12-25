"""Unified governed analytics engine: Layer 1 Cubes + Layer 2 SQL Fallback + Layer 3 Drivers.

Every method takes an `AnalyticsRole`, enforces deterministic org-scope and pay
policies BEFORE returning rows, applies primary + secondary n < 5 suppression,
and writes to the tamper-evident SHA-256 audit log.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import duckdb

from ..config import PROJECT_ROOT
from ..domain import MIN_CELL, REDACTED
from ..privacy import suppress_scalar
from .answer_checks import spoken_forms
from .drivers import MIN_UNITS_FOR_MODEL, QUARTER_WINDOWS, UNIT_NOTE, compute_driver_attribution, correlation_with_range
from .governance import (
    ALLOWED_SQL_VIEWS,
    AnalyticsAccessDenied,
    AnalyticsRole,
    apply_disclosure_controls,
    check_org_scope,
    check_pay_access,
    execute_controlled_sql,
    get_audit_log,
    scope_sql_where,
    suppress_measures,
)
from .registry import (
    ALL_PERIODS,
    CUT_FIELDS,
    MONTHLY_CUT_COLUMNS,
    SNAPSHOT_CUT_COLUMNS,
    RECENT_MONTHS_NOTE,
    headcount_data_notes,
    period_fields,
    reconcile_headcount,
    resolve_window,
)
from .semantic import (
    DEPARTMENTS_META,
    get_catalog_payload,
    get_relevant_caveats,
    lookup_metric,
)
from .taxonomy import DEFAULT_DEPARTMENTS, MAJOR_FUNCTIONS

DEFAULT_ANALYTICS_DB = Path(
    os.environ.get("PEOPLE_ANALYTICS_DB", PROJECT_ROOT / "data" / "analytics.duckdb")
)

# Register rolling windows in QUARTER_WINDOWS (canonical quarters already loaded from registry).
for _window in ("1m", "3m", "6m", "12m", "13m"):
    QUARTER_WINDOWS.setdefault(_window, resolve_window(_window)[1:])


# People behind each published measure, and everything computed from that count.
_PEOPLE_BEHIND: dict[str, tuple[str, ...]] = {
    "hires": ("hiring_rate_pct", "backfill_ratio", "early_career_share_pct", "recorded_net_flow", "change_not_in_records"),
    "pathways_hires": ("early_career_share_pct",),
    "separations": ("total_sep_rate_pct", "monthly_sep_rate_pct", "backfill_ratio", "recorded_net_flow", "change_not_in_records"),
    "core_vol_quits": ("core_vol_attrition_pct", "core_vol_rate_pct"),
    "drp_exits": ("drp_takeup_pct", "drp_rate_pct"),
    "core_retirements": ("core_retirement_pct",),
    "involuntary_rif": ("involuntary_rif_pct",),
    "reductions_in_force": (),
    "hc_start": ("net_change", "net_change_pct", "change_not_in_records", "span_shift", "hiring_rate_pct", "total_sep_rate_pct",
                 "core_vol_attrition_pct", "drp_takeup_pct", "core_retirement_pct", "involuntary_rif_pct"),
    "_paid": ("avg_annual_pay", "pay_coverage_pct"),
}


def _add_flow_columns(rows: list[dict[str, Any]]) -> None:
    """Show recorded hires minus exits, and what they leave unexplained, beside each headcount change."""
    for r in rows:
        if "net_change" not in r and "period" not in r and None not in (r.get("headcount"), r.get("hc_start")):
            r["net_change"] = r["headcount"] - r["hc_start"]
        if None in (r.get("hires"), r.get("separations")):
            continue
        r["recorded_net_flow"] = r["hires"] - r["separations"]
        if None not in (r.get("headcount"), r.get("hc_start")):
            r["change_not_in_records"] = r["headcount"] - r["hc_start"] - r["recorded_net_flow"]


def _reconcile_rows(
    rows: list[dict[str, Any]], base: str, end: str, depts: list[str], *, by_bureau: bool = False
) -> dict[str, Any]:
    """Reconcile the groups shown as one total. Empty when a total would rest on under 5 people."""
    shown = [r for r in rows if not r.get("suppressed")]
    hires, seps = (sum(int(r.get(k) or 0) for r in shown) for k in ("hires", "separations"))
    if not shown or suppress_scalar(hires) is None or suppress_scalar(seps) is None:
        return {}
    return reconcile_headcount(
        net_change=sum(int(r.get("headcount") or 0) - int(r.get("hc_start") or 0) for r in shown),
        hires=hires, separations=seps, base=base, end=end, includes_defense="DOD" in depts, by_bureau=by_bureau,
    )


_RANKED = ("headcount", "net_change", "net_change_pct", "hires", "separations", "drp_exits", "core_vol_quits", "core_retirements",
           "involuntary_rif", "reductions_in_force", "hiring_rate_pct", "total_sep_rate_pct", "core_vol_attrition_pct", "drp_takeup_pct", "backfill_ratio",
           "avg_annual_pay", "span_of_control", "retirement_risk_pct", "ai_exposure_pct", "pay_median", "eei_overall",
           "eei_leaders_lead", "eei_supervisors", "global_satisfaction", "pay_satisfaction", "workload_reasonable",
           "innovation_climate", "learning_development", "intent_to_leave_pct", "restructuring_impact_score")


def _extremes(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """The top and bottom group on each measure, so nobody has to scan the rows for "the most"."""
    out: dict[str, dict[str, Any]] = {"highest": {}, "lowest": {}}
    for key in _RANKED:
        seen = [(r[key], str(r.get("name") or "")) for r in rows if isinstance(r.get(key), (int, float)) and not r.get("suppressed")
                and str(r.get("name") or "").lower() not in ("unspecified", "unmapped", "redacted", "unknown")]
        if len(seen) > 1:
            for side, pick in (("highest", max), ("lowest", min)):
                value, name = pick(seen)
                out[side][key] = {"name": name, "value": value}
    return out if out["highest"] else {}


# Bureaus whose staff were moved into a new one during the data window. ART2 gained 23,240 people in September 2026
# with six net recorded hires, the month ARAF and ARTC fell by 21,085.
_KNOWN_MOVES = {"ARAF": "ART2", "ARTC": "ART2"}


def _bureau_moves(rows: list[dict[str, Any]], base: str) -> dict[str, Any]:
    """Name bureaus where most of a large change has no hires or exits behind it.

    From a September 2025 opening, that is also what the September 30 exits look like, so only known moves count.
    """
    moved = [r for r in rows if (base != "202509" or r.get("code") in _KNOWN_MOVES) and r.get("change_not_in_records") is not None and abs(r.get("net_change") or 0) >= 500
             and abs(r["change_not_in_records"]) > 0.6 * abs(r["net_change"]) and r["change_not_in_records"] * r["net_change"] > 0]
    if not moved:
        return {}
    text = ("Most of the headcount change at " + ", ".join(str(r.get("name")) for r in moved)
            + " is not in the hire and exit records, which is what staff moving to another bureau looks like.")
    if any(r.get("code") in _KNOWN_MOVES for r in moved):
        text += (" In OPM's files, Army Futures Command and Army Training and Doctrine Command staff move to the Army "
                 "Transformation and Training Command (T2COM) in 2026.")
    return {"bureau_moves": text}


def _headcount_caveats(caveats: list[str], reconciled: dict[str, Any], base: str, end: str, depts: list[str]) -> list[str]:
    """Reconciliation and source problems first, in the list "How this was calculated" shows."""
    return [*([reconciled["reconciliation"]] if reconciled else []),
            *headcount_data_notes(base, end, "DOD" in depts),
            *([RECENT_MONTHS_NOTE] if end == "202609" else []), *caveats]


EVENT_COUNT_SORTS = ("hires", "separations", "drp_exits", "core_vol_quits", "core_retirements")


class PeopleAnalyticsEngine:
    """Governed read-only analytics engine over `data/analytics.duckdb`."""

    def __init__(self, db_path: Path | None = None, audit_path: Path | None = None) -> None:
        self.db_path = db_path or DEFAULT_ANALYTICS_DB
        self.audit_path = audit_path
        self._sub_to_dept_cache: dict[str, str] | None = None
        self._bureau_names: dict[str, str] | None = None

    def _connect(self) -> duckdb.DuckDBPyConnection:
        if not self.db_path.exists():
            raise FileNotFoundError(
                f"Analytics database not found at {self.db_path}. Run `python -m people_mcp.analytics.build_db --offline`."
            )
        return duckdb.connect(str(self.db_path), read_only=True)

    def _sub_to_dept(self, con: duckdb.DuckDBPyConnection) -> dict[str, str]:
        if self._sub_to_dept_cache is None:
            rows = con.execute("SELECT sub_agency_code, department_code FROM orgs").fetchall()
            self._sub_to_dept_cache = {r[0]: r[1] for r in rows}
        return self._sub_to_dept_cache

    def bureau_names(self) -> dict[str, str]:
        """Every bureau name as people write it, to its code. Names shared by several departments are left out."""
        if self._bureau_names is None:
            with self._connect() as con:
                rows = con.execute("SELECT DISTINCT sub_agency_code, sub_agency FROM orgs WHERE sub_agency IS NOT NULL").fetchall()
            seen: dict[str, set[str]] = {}
            for code, name in rows:
                for form in spoken_forms(name):
                    seen.setdefault(form, set()).add(code)
            self._bureau_names = {form: codes.copy().pop() for form, codes in seen.items() if len(codes) == 1 and len(form) > 2}
        return self._bureau_names

    def _audit(self, role: AnalyticsRole, tool: str, args: dict[str, Any], decision: str, summary: dict[str, Any] | None = None, reason: str | None = None) -> None:
        s = summary or {}
        get_audit_log(self.audit_path).record(
            caller=role.as_dict(),
            tool=tool,
            args=args,
            rows_returned=int(s.get("rows", 0)),
            denied=reason if decision == "deny" else None,
            suppressed_cells=int(s.get("suppressed", 0)),
            redacted_fields=["pay"] if s.get("pay_redacted") else [],
            note=str(s) if s and decision != "deny" else None,
        )

    def get_build_info(self) -> dict[str, Any]:
        with self._connect() as con:
            cur = con.execute("SELECT * FROM analytics_build_info LIMIT 1")
            cols = [d[0] for d in cur.description]
            row = cur.fetchone()
            return dict(zip(cols, row)) if row else {}

    def resolve_org_filters(
        self,
        role: AnalyticsRole,
        department_codes: list[str] | None = None,
        sub_agency_codes: list[str] | None = None,
    ) -> tuple[str, list[Any], list[str]]:
        """Validate scope and build bound SQL predicates for org filtering."""
        with self._connect() as con:
            s2d = self._sub_to_dept(con)
        try:
            check_org_scope(
                role,
                department_codes=department_codes,
                sub_agency_codes=sub_agency_codes,
                sub_to_dept=s2d,
            )
        except AnalyticsAccessDenied as exc:
            self._audit(role, "scope_check", {"departments": department_codes, "sub_agencies": sub_agency_codes}, "deny", reason=str(exc))
            raise

        parts: list[str] = []
        params: list[Any] = []
        s_sql, s_params = scope_sql_where(role)
        parts.append(s_sql)
        params.extend(s_params)
        if department_codes:
            placeholders = ", ".join("?" for _ in department_codes)
            parts.append(f"department_code IN ({placeholders})")
            params.extend(department_codes)
        if sub_agency_codes:
            placeholders = ", ".join("?" for _ in sub_agency_codes)
            parts.append(f"sub_agency_code IN ({placeholders})")
            params.extend(sub_agency_codes)
        depts = department_codes or (
            [s2d.get(role.scope_value or "", "CM")] if role.scope_value
            else sorted({s2d[s] for s in sub_agency_codes or [] if s in s2d}) or list(DEFAULT_DEPARTMENTS))
        return " AND ".join(parts), params, depts

    # ------------------------------------------------------------------
    # LAYER 1: PRE-AGGREGATED CUBE QUERIES
    # ------------------------------------------------------------------

    def query_workforce_summary(
        self,
        role: AnalyticsRole,
        *,
        group_by: str = "department",  # department | sub_agency | major_function
        window: str = "13m",
        start_period: str | None = None,
        end_period: str | None = None,
        department_codes: list[str] | None = None,
        sub_agency_codes: list[str] | None = None,
        major_functions: list[str] | None = None,
        include_pay: bool = True,
        sort_by: str = "headcount",
        sort_order: str | None = None,
        positive_only: bool = False,
        min_headcount: int | None = None,
        limit: int = 20,
        _totals_only: bool = False,
    ) -> dict[str, Any]:
        """Core Layer 1 cube query covering Attrition, DRP, Hiring, Backfill, Org Structure, Pay, & AI."""
        base_p, dyn_s, dyn_e, w_label = resolve_window(window, start_period, end_period)
        where_sql, params, depts = self.resolve_org_filters(
            role, department_codes=department_codes, sub_agency_codes=sub_agency_codes
        )

        if group_by in ("state", "series"):
            return self._endpoint_cut(
                role, group_by, where_sql, params, depts, limit, major_functions,
                (base_p, dyn_s, dyn_e, w_label), include_pay, sort_by,
                sort_order=sort_order, positive_only=positive_only, min_headcount=min_headcount,
            )

        # Pick optimal cube
        use_fn_cube = group_by == "major_function" or bool(major_functions)
        table = "cube_monthly_org_function" if use_fn_cube else "cube_monthly_org"

        if major_functions:
            ph = ", ".join("?" for _ in major_functions)
            where_sql += f" AND major_function IN ({ph})"
            params.extend(major_functions)

        # Group strictly by canonical code and take latest label via ARG_MAX so mid-year renames
        # (like DD16 Department of Defense -> Department of War Education Activity) never split a bureau.
        gb_map = {
            "department": ("department_code", "ARG_MAX(department, period)"),
            "agency": ("agency_code", "ARG_MAX(agency, period)"),
            "sub_agency": ("sub_agency_code", "ARG_MAX(sub_agency, period)"),
            "major_function": ("major_function", "major_function"),
        }
        code_expr, name_expr = gb_map.get(group_by, gb_map["department"])
        gb_cols = (f"{code_expr} AS code", f"{name_expr} AS name")
        gb_exprs = [code_expr]

        pay_cols_sql = ""
        if role.can_see_pay and include_pay:
            pay_cols_sql = """
                ROUND(SUM(CASE WHEN period = ? THEN pay_sum ELSE 0 END)
                      / NULLIF(SUM(CASE WHEN period = ? THEN pay_reported_hc ELSE 0 END), 0), 0) AS avg_annual_pay,
                ROUND(100.0 * SUM(CASE WHEN period = ? THEN pay_reported_hc ELSE 0 END)
                      / NULLIF(SUM(CASE WHEN period = ? THEN headcount ELSE 0 END), 0), 1) AS pay_coverage_pct,
                SUM(CASE WHEN period = ? THEN pay_reported_hc ELSE 0 END)::BIGINT AS _paid,
            """
        else:
            pay_cols_sql = ""

        extra_org_cols = ""
        if not use_fn_cube:
            extra_org_cols = """
                SUM(CASE WHEN period BETWEEN ? AND ? THEN seps_drp_quit ELSE 0 END)::BIGINT AS drp_quits,
                SUM(CASE WHEN period BETWEEN ? AND ? THEN seps_drp_retire ELSE 0 END)::BIGINT AS drp_retirements,
                SUM(CASE WHEN period BETWEEN ? AND ? THEN hires_transfer_in ELSE 0 END)::BIGINT AS transfers_in,
                SUM(CASE WHEN period BETWEEN ? AND ? THEN seps_transfer_out ELSE 0 END)::BIGINT AS transfers_out,
                ROUND(100.0 * SUM(CASE WHEN period = ? THEN union_covered_hc ELSE 0 END)
                      / NULLIF(SUM(CASE WHEN period = ? THEN union_eligible_hc ELSE 0 END), 0), 1) AS union_coverage_pct,
                ROUND(100.0 * SUM(CASE WHEN period = ? THEN adv_degree_hc ELSE 0 END)
                      / NULLIF(SUM(CASE WHEN period = ? THEN headcount ELSE 0 END), 0), 1) AS adv_degree_pct,
            """

        sql = f"""
            WITH agg AS (
                SELECT
                    {gb_cols[0]}, {gb_cols[1]},
                    SUM(CASE WHEN period = ? THEN headcount ELSE 0 END)::BIGINT AS hc_start,
                    SUM(CASE WHEN period = ? THEN headcount ELSE 0 END)::BIGINT AS headcount,
                    AVG(period_hc) AS avg_hc,
                    SUM(CASE WHEN period = ? THEN managers_hc ELSE 0 END)::BIGINT AS managers_hc,
                    SUM(CASE WHEN period = ? THEN ics_hc ELSE 0 END)::BIGINT AS ics_hc,
                    SUM(CASE WHEN period = ? THEN managers_hc ELSE 0 END)::BIGINT AS managers_start,
                    SUM(CASE WHEN period = ? THEN ics_hc ELSE 0 END)::BIGINT AS ics_start,
                    ROUND(100.0 * SUM(CASE WHEN period = ? THEN senior_band_hc ELSE 0 END)
                          / NULLIF(SUM(CASE WHEN period = ? THEN headcount ELSE 0 END), 0), 1) AS senior_band_pct,
                    ROUND(100.0 * SUM(CASE WHEN period = ? THEN stem_hc ELSE 0 END)
                          / NULLIF(SUM(CASE WHEN period = ? THEN headcount ELSE 0 END), 0), 1) AS stem_pct,
                    ROUND(100.0 * SUM(CASE WHEN period = ? THEN retirement_risk_hc ELSE 0 END)
                          / NULLIF(SUM(CASE WHEN period = ? THEN headcount ELSE 0 END), 0), 1) AS retirement_risk_pct,
                    ROUND(100.0 * SUM(CASE WHEN period = ? THEN permanent_hc ELSE 0 END)
                          / NULLIF(SUM(CASE WHEN period = ? THEN headcount ELSE 0 END), 0), 1) AS permanent_pct,
                    ROUND(SUM(CASE WHEN period = ? THEN tenure_sum ELSE 0 END)
                          / NULLIF(SUM(CASE WHEN period = ? THEN tenure_n ELSE 0 END), 0), 1) AS avg_tenure_yrs,
                    ROUND(100.0 * SUM(CASE WHEN period = ? THEN ai_exposure_sum ELSE 0 END)
                          / NULLIF(SUM(CASE WHEN period = ? THEN ai_exposure_n ELSE 0 END), 0), 1) AS ai_exposure_pct,
                    ROUND(100.0 * SUM(CASE WHEN period = ? THEN high_ai_hc ELSE 0 END)
                          / NULLIF(SUM(CASE WHEN period = ? THEN headcount ELSE 0 END), 0), 1) AS high_ai_share_pct,
                    ROUND(SUM(CASE WHEN period = ? THEN job_zone_sum ELSE 0 END)
                          / NULLIF(SUM(CASE WHEN period = ? THEN job_zone_n ELSE 0 END), 0), 2) AS role_complexity_jz,
                    {pay_cols_sql}
                    SUM(CASE WHEN period BETWEEN ? AND ? THEN hires_total ELSE 0 END)::BIGINT AS hires,
                    SUM(CASE WHEN period BETWEEN ? AND ? THEN hires_pathways ELSE 0 END)::BIGINT AS pathways_hires,
                    SUM(CASE WHEN period BETWEEN ? AND ? THEN seps_total ELSE 0 END)::BIGINT AS separations,
                    SUM(CASE WHEN period BETWEEN ? AND ? THEN seps_core_vol_quit ELSE 0 END)::BIGINT AS core_vol_quits,
                    SUM(CASE WHEN period BETWEEN ? AND ? THEN seps_drp ELSE 0 END)::BIGINT AS drp_exits,
                    SUM(CASE WHEN period BETWEEN ? AND ? THEN seps_core_retirement ELSE 0 END)::BIGINT AS core_retirements,
                    SUM(CASE WHEN period BETWEEN ? AND ? THEN seps_involuntary_rif ELSE 0 END)::BIGINT AS involuntary_rif
                FROM (
                    SELECT *,
                           SUM(headcount) OVER (PARTITION BY period, {gb_exprs[0]}) AS period_hc
                    FROM {table}
                    WHERE {where_sql}
                      AND period BETWEEN ? AND ?
                ) t
                GROUP BY {gb_exprs[0]}
            )
            SELECT
                code, name, hc_start, headcount,
                (headcount - hc_start)::BIGINT AS net_change,
                ROUND(100.0 * (headcount - hc_start) / NULLIF(hc_start, 0), 1) AS net_change_pct,
                ROUND(ics_hc::DOUBLE / NULLIF(managers_hc, 0), 2) AS span_of_control,
                ROUND((ics_hc::DOUBLE / NULLIF(managers_hc, 0)) - (ics_start::DOUBLE / NULLIF(managers_start, 0)), 2) AS span_shift,
                ROUND(100.0 * managers_hc / NULLIF(headcount, 0), 1) AS manager_share_pct,
                senior_band_pct, stem_pct, retirement_risk_pct, permanent_pct,
                avg_tenure_yrs, ai_exposure_pct, high_ai_share_pct, role_complexity_jz,
                {"avg_annual_pay, pay_coverage_pct, _paid," if (role.can_see_pay and include_pay) else ""}
                hires, pathways_hires,
                ROUND(100.0 * hires / NULLIF((hc_start + headcount) / 2.0, 0), 2) AS hiring_rate_pct,
                ROUND(100.0 * pathways_hires / NULLIF(hires, 0), 1) AS early_career_share_pct,
                separations, core_vol_quits, drp_exits, core_retirements, involuntary_rif,
                ROUND(100.0 * separations / NULLIF((hc_start + headcount) / 2.0, 0), 2) AS total_sep_rate_pct,
                ROUND(100.0 * core_vol_quits / NULLIF((hc_start + headcount) / 2.0, 0), 2) AS core_vol_attrition_pct,
                ROUND(100.0 * drp_exits / NULLIF((hc_start + headcount) / 2.0, 0), 2) AS drp_takeup_pct,
                ROUND(100.0 * core_retirements / NULLIF((hc_start + headcount) / 2.0, 0), 2) AS core_retirement_pct,
                ROUND(100.0 * involuntary_rif / NULLIF((hc_start + headcount) / 2.0, 0), 2) AS involuntary_rif_pct,
                ROUND(hires::DOUBLE / NULLIF(separations, 0), 2) AS backfill_ratio
            FROM agg
            WHERE headcount > 0 OR hc_start > 0
        """

        # Build exact bound parameter list
        q_params: list[Any] = [
            base_p, dyn_e,  # hc_start, headcount
            dyn_e, dyn_e, base_p, base_p,  # managers/ics end & start
            dyn_e, dyn_e,  # senior_band
            dyn_e, dyn_e,  # stem
            dyn_e, dyn_e,  # retirement_risk
            dyn_e, dyn_e,  # permanent
            dyn_e, dyn_e,  # tenure
            dyn_e, dyn_e,  # ai_exposure
            dyn_e, dyn_e,  # high_ai
            dyn_e, dyn_e,  # job_zone
        ]
        if role.can_see_pay and include_pay:
            q_params.extend([dyn_e] * 5)
        q_params.extend([
            dyn_s, dyn_e,  # hires
            dyn_s, dyn_e,  # pathways
            dyn_s, dyn_e,  # seps
            dyn_s, dyn_e,  # core_vol_quits
            dyn_s, dyn_e,  # drp
            dyn_s, dyn_e,  # core_ret
            dyn_s, dyn_e,  # invol_rif
            *params,
            base_p, dyn_e,
        ])

        allowed_sorts = {
            "headcount": ("headcount", "DESC"),
            "drp_takeup_pct": ("drp_takeup_pct", "DESC"),
            "core_vol_attrition_pct": ("core_vol_attrition_pct", "DESC"),
            "total_sep_rate_pct": ("total_sep_rate_pct", "DESC"),
            "net_change_pct": ("net_change_pct", "ASC"),
            "net_change": ("net_change", "ASC"),
            "span_of_control": ("span_of_control", "DESC"),
            "span_shift": ("span_shift", "DESC"),
            "ai_exposure_pct": ("ai_exposure_pct", "DESC"),
            "avg_annual_pay": ("avg_annual_pay", "DESC") if (role.can_see_pay and include_pay) else ("headcount", "DESC"),
            "hiring_rate_pct": ("hiring_rate_pct", "DESC"),
            "backfill_ratio": ("backfill_ratio", "DESC"),
            "retirement_risk_pct": ("retirement_risk_pct", "DESC"),
            "early_career_share_pct": ("early_career_share_pct", "DESC"),
            "senior_band_pct": ("senior_band_pct", "DESC"),
            **{key: (key, "DESC") for key in EVENT_COUNT_SORTS},
        }
        sort_col, default_dir = allowed_sorts.get(sort_by, ("headcount", "DESC"))
        if sort_order and sort_order.lower() in ("asc", "desc"):
            sort_dir = sort_order.upper()
        elif positive_only and sort_by in ("net_change_pct", "net_change"):
            sort_dir = "DESC"
        else:
            sort_dir = default_dir
        order_clause = f"{sort_col} {sort_dir} NULLS LAST, headcount DESC, code ASC"

        # Prevent suppressed (<5) or tiny dissolved units from consuming ranking LIMIT slots before disclosure controls.
        post_filters: list[str] = []
        if positive_only:
            post_filters.append("net_change > 0")
            post_filters.append("hc_start >= 25")
            post_filters.append("headcount >= 5")
        elif min_headcount is not None:
            post_filters.append(f"headcount >= {max(5, int(min_headcount))}")
        elif sort_by in EVENT_COUNT_SORTS or sort_by == "reductions_in_force":
            pass  # a bureau that has since closed still had its exits
        elif group_by == "sub_agency" and sort_by != "headcount" and not sub_agency_codes:
            post_filters.append("headcount >= 5")
            if sort_by in ("net_change_pct", "drp_takeup_pct", "core_vol_attrition_pct", "total_sep_rate_pct", "hiring_rate_pct", "backfill_ratio", "retirement_risk_pct", "ai_exposure_pct"):
                post_filters.append("GREATEST(headcount, hc_start) >= 50")
        post_where = f" WHERE {' AND '.join(post_filters)}" if post_filters else ""
        sql = f"SELECT * FROM ({sql}) AS final_q{post_where} ORDER BY {order_clause}"

        with self._connect() as con:
            cur = con.execute(sql, q_params)
            cols = [d[0] for d in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]
            # involuntary_rif is mostly terminations and expired appointments. Layoffs proper are category SH.
            layoffs = dict(con.execute(
                f"SELECT {code_expr}, SUM(cnt)::BIGINT FROM separations WHERE {where_sql} AND period BETWEEN ? AND ? "
                "AND separation_category_code = 'SH' AND drp_indicator <> 'Y' GROUP BY 1", [*params, dyn_s, dyn_e]).fetchall())
        for r in rows:
            r["reductions_in_force"] = int(layoffs.get(r["code"], 0))
        if sort_by == "reductions_in_force":
            sort_col = sort_by
            rows.sort(key=lambda r: r[sort_by], reverse=(sort_order or "desc").lower() != "asc")

        # If caller asked for pay without pay access, explicitly redact pay column so user sees live redaction!
        pay_redacted = False
        if include_pay and not role.can_see_pay:
            for r in rows:
                r["avg_annual_pay"] = REDACTED
            pay_redacted = True

        suppressed, _ = apply_disclosure_controls(rows, role, count_key="headcount")
        visible = [r for r in rows if not r.get("suppressed")]
        tot_seps = sum(int(r.get("separations") or 0) for r in visible)
        tot_drp = sum(int(r.get("drp_exits") or 0) for r in visible)
        tot_quits = sum(int(r.get("core_vol_quits") or 0) for r in visible)
        tot_ret = sum(int(r.get("core_retirements") or 0) for r in visible)
        tot_rif = sum(int(r.get("involuntary_rif") or 0) for r in visible)
        tot_hc = sum(int(r.get("headcount") or 0) for r in visible)
        tot_start = sum(int(r.get("hc_start") or 0) for r in visible)
        totals = {
            "total_headcount": tot_hc,
            "total_start_headcount": tot_start,
            "total_net_change": tot_hc - tot_start,
            "total_net_change_pct": round(100.0 * (tot_hc - tot_start) / tot_start, 1) if tot_start else 0.0,
            "total_seps": tot_seps,
            "total_drp_exits": tot_drp,
            "total_core_vol_quits": tot_quits,
            "total_core_retirements": tot_ret,
            "total_involuntary_rif": tot_rif,
            "total_reductions_in_force": sum(int(r.get("reductions_in_force") or 0) for r in visible),
            "total_other_seps": max(0, tot_seps - tot_drp - tot_quits - tot_ret - tot_rif),
            "total_hires": sum(int(r.get("hires") or 0) for r in visible),
        }
        reconciled = _reconcile_rows(rows, base_p, dyn_e, depts, by_bureau=bool(sub_agency_codes) or role.scope_level != "enterprise")
        totals.update(reconciled)
        _add_flow_columns(rows)
        moves = _bureau_moves(rows[:int(limit)], base_p) if group_by == "sub_agency" else {}
        suppress_measures(rows, _PEOPLE_BEHIND)
        for key in ("total_seps", "total_drp_exits", "total_core_vol_quits", "total_core_retirements",
                    "total_involuntary_rif", "total_reductions_in_force", "total_other_seps", "total_hires"):
            totals[key] = suppress_scalar(totals[key])
        if _totals_only:
            return {"totals": totals}
        ranked = {**_extremes(rows), "ranked_over": f"all {len(rows)} groups" + (" that pass the filter" if post_filters else "")
                  + (", leaving out hidden values" if any(r.get("suppressed") for r in rows) else "")}
        # A hidden value's place in the order would give away its size, so those rows go last, by name.
        rows = [r for r in rows if r.get(sort_col) is not None] + sorted((r for r in rows if r.get(sort_col) is None), key=lambda r: str(r["name"]))
        everything, rows = len(rows), rows[:int(limit)]
        suppressed = sum(1 for r in rows if r.get("suppressed") or any(k in r and r[k] is None for k in _PEOPLE_BEHIND))
        shown_totals = {}
        if group_by != "department" or post_filters or len(rows) < everything:
            # Totals describe the whole scope. A top-10 list summed on its own once read as "Treasury fell by 264".
            shown_totals = {"shown_totals": {"groups_shown": len(rows), **{
                name: suppress_scalar(abs(value)) and value for name, value in (
                    (name, sum(int(r.get(key) or 0) for r in rows)) for name, key in (
                        ("total_headcount", "headcount"), ("total_net_change", "net_change"), ("total_hires", "hires"),
                        ("total_seps", "separations"), ("total_drp_exits", "drp_exits")))}}}
            totals = self.query_workforce_summary(
                role, group_by="department", window=window, start_period=start_period, end_period=end_period,
                department_codes=department_codes, sub_agency_codes=sub_agency_codes, major_functions=major_functions,
                include_pay=False, limit=100, _totals_only=True)["totals"]
            reconciled = {k: totals[k] for k in ("recorded_net_flow", "change_not_in_records", "reconciliation") if "reconciliation" in totals}
        self._audit(
            role,
            "query_workforce_summary",
            {"group_by": group_by, "window": window, "departments": department_codes, "sub_agencies": sub_agency_codes},
            "allow",
            summary={"rows": len(rows), "suppressed": suppressed, "pay_redacted": pay_redacted},
        )
        caveat_tags = ["opm"]
        if sort_by == "avg_annual_pay":
            caveat_tags.append("pay")
        if sort_by == "ai_exposure_pct":
            caveat_tags.append("ai")
        return {
            "layer": "Layer 1 Pre-Aggregated Cube",
            "window_label": w_label,
            **period_fields(base_p, dyn_s, dyn_e),
            "group_by": group_by,
            "totals": totals,
            **shown_totals,
            **ranked,
            **moves,
            "rows": rows,
            "cells_suppressed": suppressed,
            "pay_redacted": pay_redacted,
            "datasets": ["OPM Federal Workforce Data (Aug 2025 – Sep 2026)"],
            "caveats": [*moves.values(), *_headcount_caveats(
                get_relevant_caveats(caveat_tags, depts), reconciled, base_p, dyn_e, depts)],
        }

    def query_monthly_trend(
        self,
        role: AnalyticsRole,
        *,
        window: str | None = None,
        department_codes: list[str] | None = None,
        sub_agency_codes: list[str] | None = None,
        major_functions: list[str] | None = None,
    ) -> dict[str, Any]:
        """Return 14-month headcount, hiring, core quits, DRP, and span-of-control trend."""
        where_sql, params, depts = self.resolve_org_filters(
            role, department_codes=department_codes, sub_agency_codes=sub_agency_codes
        )
        table = "cube_monthly_org_function" if major_functions else "cube_monthly_org"
        if major_functions:
            ph = ", ".join("?" for _ in major_functions)
            where_sql += f" AND major_function IN ({ph})"
            params.extend(major_functions)

        # The month before the window opens is read too, so the first month has a change to show.
        base, start, end, label = resolve_window(window)
        where_sql += " AND period BETWEEN ? AND ?"
        params.extend([base, end])
        if not window:
            start = base

        split_col = None
        split_name_expr = None
        if sub_agency_codes and len(sub_agency_codes) > 1 and not major_functions:
            split_col = "sub_agency_code"
            split_name_expr = "ARG_MAX(sub_agency, period)"
        elif department_codes and len(department_codes) > 1:
            split_col = "department_code"
            split_name_expr = "ARG_MAX(department, period)"

        if split_col:
            sql = f"""
                SELECT
                    period,
                    {split_col},
                    {split_name_expr} AS name,
                    SUM(headcount)::BIGINT AS headcount,
                    ROUND(SUM(ics_hc)::DOUBLE / NULLIF(SUM(managers_hc), 0), 2) AS span_of_control,
                    SUM(hires_total)::BIGINT AS hires,
                    SUM(seps_total)::BIGINT AS separations,
                    SUM(seps_core_vol_quit)::BIGINT AS core_vol_quits,
                    SUM(seps_drp)::BIGINT AS drp_exits,
                    SUM(seps_core_retirement)::BIGINT AS core_retirements,
                    SUM(seps_involuntary_rif)::BIGINT AS involuntary_rif
                FROM {table}
                WHERE {where_sql}
                GROUP BY period, {split_col}
                ORDER BY period ASC, {split_col} ASC
            """
        else:
            sql = f"""
                SELECT
                    period,
                    SUM(headcount)::BIGINT AS headcount,
                    ROUND(SUM(ics_hc)::DOUBLE / NULLIF(SUM(managers_hc), 0), 2) AS span_of_control,
                    SUM(hires_total)::BIGINT AS hires,
                    SUM(seps_total)::BIGINT AS separations,
                    SUM(seps_core_vol_quit)::BIGINT AS core_vol_quits,
                    SUM(seps_drp)::BIGINT AS drp_exits,
                    SUM(seps_core_retirement)::BIGINT AS core_retirements,
                    SUM(seps_involuntary_rif)::BIGINT AS involuntary_rif
                FROM {table}
                WHERE {where_sql}
                GROUP BY period
                ORDER BY period ASC
            """
        with self._connect() as con:
            cur = con.execute(sql, params)
            cols = [d[0] for d in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]

        for r in rows:
            p = str(r["period"])
            r["month_label"] = f"{p[:4]}-{p[4:]}"
            hc = r.get("headcount") or 0
            r["monthly_sep_rate_pct"] = round(100.0 * (r.get("separations") or 0) / hc, 2) if hc else 0.0
            r["core_vol_rate_pct"] = round(100.0 * (r.get("core_vol_quits") or 0) / hc, 2) if hc else 0.0
            r["drp_rate_pct"] = round(100.0 * (r.get("drp_exits") or 0) / hc, 2) if hc else 0.0

        if split_col:
            # A bureau OPM renamed partway through is still one line, under its newest name. It used to become two, each with part of the total.
            latest = {r[split_col]: r["name"] for r in rows}
            for r in rows:
                r["name"] = latest[r[split_col]]

        opening: dict[Any, int] = {}
        for r in rows:
            org = r.get(split_col) if split_col else None
            if org in opening:
                r["hc_start"] = opening[org]
            opening[org] = int(r.get("headcount") or 0)
        rows = [r for r in rows if str(r["period"]) >= start]

        suppressed, _ = apply_disclosure_controls(rows, role, count_key="headcount")

        def _summarize_months(mrows: list[dict[str, Any]]) -> dict[str, Any]:
            vis = [r for r in mrows if not r.get("suppressed")]
            if not vis:
                return {}
            min_h = min(vis, key=lambda r: int(r.get("hires") or 0))
            max_h = max(vis, key=lambda r: int(r.get("hires") or 0))
            max_s = max(vis, key=lambda r: int(r.get("separations") or 0))
            max_d = max(vis, key=lambda r: int(r.get("drp_exits") or 0))
            max_r = max(vis, key=lambda r: float(r.get("monthly_sep_rate_pct") or 0.0))
            events = [r for r in vis if r.get("hc_start") is not None]
            opened = events[0]["hc_start"] if events else None
            flows = {}
            if opened is not None and len(vis) == len(mrows):
                whole = [{"headcount": vis[-1]["headcount"], "hc_start": opened,
                          "hires": sum(int(r.get("hires") or 0) for r in events),
                          "separations": sum(int(r.get("separations") or 0) for r in events)}]
                org_dept = mrows[0].get("department_code")
                flows = {
                    "opening_headcount": suppress_scalar(opened), "closing_headcount": suppress_scalar(vis[-1]["headcount"]),
                    "net_change": vis[-1]["headcount"] - opened,
                    **_reconcile_rows(whole, base, end, [org_dept] if org_dept else depts, by_bureau=bool(sub_agency_codes)),
                }
            return {
                **flows,
                **({"recent_months": RECENT_MONTHS_NOTE} if end == "202609" else {}),
                "total_months": len(vis),
                # No average rests on under 5 people, whether it is a count or the rate built on it.
                "monthly_average": {k: round(sum(float(r.get(k) or 0) for r in events) / len(events), d) for k, count, d in (
                    ("hires", "hires", 0), ("separations", "separations", 0), ("core_vol_quits", "core_vol_quits", 0),
                    ("drp_exits", "drp_exits", 0), ("monthly_sep_rate_pct", "separations", 2),
                    ("core_vol_rate_pct", "core_vol_quits", 2), ("drp_rate_pct", "drp_exits", 2))
                    if suppress_scalar(sum(int(r.get(count) or 0) for r in events)) is not None} if len(events) > 1 else {},
                "months_hires_exceeded": [r["month_label"] for r in vis if int(r.get("hires") or 0) > int(r.get("separations") or 0)],
                "months_hires_exceed_seps": sum(1 for r in vis if int(r.get("hires") or 0) > int(r.get("separations") or 0)),
                "months_seps_exceed_hires": sum(1 for r in vis if int(r.get("separations") or 0) > int(r.get("hires") or 0)),
                "total_hires": suppress_scalar(sum(int(r.get("hires") or 0) for r in vis)),
                "total_separations": suppress_scalar(sum(int(r.get("separations") or 0) for r in vis)),
                "min_hires_month": min_h["month_label"],
                "min_hires": suppress_scalar(int(min_h.get("hires") or 0)),
                "max_hires_month": max_h["month_label"],
                "max_hires": suppress_scalar(int(max_h.get("hires") or 0)),
                "max_seps_month": max_s["month_label"],
                "max_seps": suppress_scalar(int(max_s.get("separations") or 0)),
                "max_drp_month": max_d["month_label"],
                "max_drp_exits": suppress_scalar(int(max_d.get("drp_exits") or 0)),
                "max_sep_rate_month": max_r["month_label"],
                "max_sep_rate_pct": (float(max_r.get("monthly_sep_rate_pct") or 0.0)
                                     if suppress_scalar(int(max_r.get("separations") or 0)) is not None else None),
            }

        if split_col:
            _add_flow_columns(rows)
            by_org: dict[str, list[dict[str, Any]]] = {}
            for r in rows:
                by_org.setdefault(str(r.get("name") or r.get(split_col) or ""), []).append(r)
            summary = {org: _summarize_months(mrows) for org, mrows in by_org.items()}
            suppressed += sum(suppress_measures(mrows, _PEOPLE_BEHIND) for mrows in by_org.values())
        else:
            _add_flow_columns(rows)
            summary = _summarize_months(rows)
            suppressed += suppress_measures(rows, _PEOPLE_BEHIND)

        for r in rows:  # hc_start only fed the change columns
            before = r.pop("hc_start", None)
            r["headcount_change"] = None if None in (before, r.get("headcount")) else r["headcount"] - before
        self._audit(role, "query_monthly_trend", {"departments": department_codes, "sub_agencies": sub_agency_codes}, "allow", {"rows": len(rows)})
        return {
            "layer": "Layer 1 Pre-Aggregated Cube",
            "rows": rows,
            "summary": summary,
            "window_label": label if window else "Aug 2025 – Sep 2026",
            **period_fields(base, start if window else "202509", end),
            "cells_suppressed": suppressed,
            "pay_redacted": False,
            "datasets": ["OPM Federal Workforce Data (Aug 2025 – Sep 2026)"],
            "caveats": _headcount_caveats(get_relevant_caveats(["opm", "drp"], depts),
                                          summary if summary.get("reconciliation") else {}, base, end, depts),
        }

    def query_pay_analysis(
        self,
        role: AnalyticsRole,
        *,
        cut_by: str = "department",  # department | sub_agency | major_function | tenure_band | seniority_tier | locality_pay_area
        department_codes: list[str] | None = None,
        sub_agency_codes: list[str] | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        """Dedicated compensation benchmarks, quantiles, compression, and supervisor premium."""
        try:
            check_pay_access(role)
        except AnalyticsAccessDenied as exc:
            self._audit(role, "query_pay_analysis", {"cut_by": cut_by}, "deny", reason=str(exc))
            raise

        where_sql, params, depts = self.resolve_org_filters(
            role, department_codes=department_codes, sub_agency_codes=sub_agency_codes
        )

        dim_map = {
            "department": ("department_code", "department"),
            "sub_agency": ("sub_agency_code", "sub_agency"),
            "major_function": ("major_function", "major_function"),
            "tenure_band": ("tenure_band", "tenure_band"),
            "seniority_tier": ("seniority_tier", "seniority_tier"),
            "education_level_bracket": ("education_level_bracket", "education_level_bracket"),
            "locality_pay_area": ("locality_pay_area", "locality_pay_area"),
            "duty_state": ("duty_state", "duty_state"),
        }
        if cut_by not in dim_map:
            raise ValueError("Unsupported pay dimension")
        code_col, name_col = dim_map[cut_by]

        sql = f"""
            SELECT
                {code_col} AS code,
                {name_col} AS name,
                SUM(cnt)::BIGINT AS headcount,
                SUM(CASE WHEN annual_pay IS NOT NULL THEN cnt ELSE 0 END)::BIGINT AS pay_reported_hc,
                ROUND(100.0 * SUM(CASE WHEN annual_pay IS NOT NULL THEN cnt ELSE 0 END) / NULLIF(SUM(cnt), 0), 1) AS pay_coverage_pct,
                ROUND(QUANTILE_CONT(annual_pay, 0.25) FILTER (WHERE annual_pay IS NOT NULL), 0) AS pay_p25,
                ROUND(QUANTILE_CONT(annual_pay, 0.50) FILTER (WHERE annual_pay IS NOT NULL), 0) AS pay_median,
                ROUND(QUANTILE_CONT(annual_pay, 0.75) FILTER (WHERE annual_pay IS NOT NULL), 0) AS pay_p75,
                ROUND(QUANTILE_CONT(annual_pay, 0.90) FILTER (WHERE annual_pay IS NOT NULL), 0) AS pay_p90,
                ROUND(
                    (QUANTILE_CONT(annual_pay, 0.90) FILTER (WHERE annual_pay IS NOT NULL))
                    / NULLIF(QUANTILE_CONT(annual_pay, 0.25) FILTER (WHERE annual_pay IS NOT NULL), 0),
                    2
                ) AS p90_p25_ratio,
                ROUND(QUANTILE_CONT(annual_pay, 0.50) FILTER (WHERE annual_pay IS NOT NULL AND supervisory_tier IN ('Senior Executive', 'Manager / Supervisor')), 0) AS supervisor_median_pay,
                ROUND(QUANTILE_CONT(annual_pay, 0.50) FILTER (WHERE annual_pay IS NOT NULL AND supervisory_tier = 'Individual Contributor'), 0) AS ic_median_pay,
                COUNT(annual_pay) FILTER (WHERE supervisory_tier IN ('Senior Executive', 'Manager / Supervisor'))::BIGINT AS _supervisors_paid,
                COUNT(annual_pay) FILTER (WHERE supervisory_tier = 'Individual Contributor')::BIGINT AS _ics_paid
            FROM employment_latest
            WHERE {where_sql}
            GROUP BY 1, 2
            HAVING SUM(cnt) > 0
            ORDER BY CASE WHEN '{cut_by}' = 'tenure_band' THEN
                CASE {code_col}
                    WHEN 'Under 1 yr' THEN 1 WHEN '1-3 yrs' THEN 2 WHEN '3-5 yrs' THEN 3
                    WHEN '5-10 yrs' THEN 4 WHEN '10-20 yrs' THEN 5 WHEN '20+ yrs' THEN 6 ELSE 7
                END
            ELSE 0 END ASC, pay_median DESC NULLS LAST, code ASC
            LIMIT {int(limit)}
        """
        with self._connect() as con:
            cur = con.execute(sql, params)
            cols = [d[0] for d in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]

        for r in rows:
            sup_p = r.get("supervisor_median_pay")
            ic_p = r.get("ic_median_pay")
            r["supervisor_premium_pct"] = round(100.0 * (sup_p - ic_p) / ic_p, 1) if (sup_p and ic_p) else None

        suppressed, _ = apply_disclosure_controls(rows, role, count_key="headcount")
        # Medians do not add up to a total, so no second cell needs hiding with them.
        suppress_measures(rows, {"_supervisors_paid": ("supervisor_median_pay", "supervisor_premium_pct"),
                                 "_ics_paid": ("ic_median_pay", "supervisor_premium_pct")}, complementary=False)
        # Also suppress pay quantiles when 1..4 staff have non-redacted pay even if headcount >= 5
        small_pay_idxs = [i for i, r in enumerate(rows) if isinstance(r.get("pay_reported_hc"), (int, float)) and 0 < r["pay_reported_hc"] < 5]
        if small_pay_idxs:
            if len(small_pay_idxs) == 1:
                cands = [i for i, r in enumerate(rows) if i not in small_pay_idxs and isinstance(r.get("pay_reported_hc"), (int, float)) and r["pay_reported_hc"] >= 5]
                if cands:
                    small_pay_idxs.append(min(cands, key=lambda idx: rows[idx]["pay_reported_hc"]))
            for idx in small_pay_idxs:
                for col in ("pay_reported_hc", "pay_coverage_pct", "pay_p25", "pay_median", "pay_p75", "pay_p90", "p90_p25_ratio", "supervisor_median_pay", "ic_median_pay", "supervisor_premium_pct"):
                    rows[idx][col] = None
                suppressed += 1
        self._audit(role, "query_pay_analysis", {"cut_by": cut_by, "departments": department_codes}, "allow", {"rows": len(rows), "suppressed": suppressed})
        coverage = {}
        if role.scope_level == "enterprise":
            # Follow-ups such as "why is Defense missing?" compare departments the query itself did not return.
            with self._connect() as con:
                coverage = {"public_pay_coverage_pct": dict(con.execute(
                    "SELECT department, ROUND(100.0 * COUNT(annual_pay) / COUNT(*), 1) FROM employment_latest GROUP BY 1 ORDER BY 1").fetchall())}
        return {
            "layer": "Layer 1 Pre-Aggregated Cube",
            "cut_by": cut_by,
            **coverage,
            **_extremes(rows),
            "rows": rows,
            "cells_suppressed": suppressed,
            "pay_redacted": False,
            "datasets": ["OPM Federal Workforce Data (Sep 2026)"],
            "caveats": get_relevant_caveats(["opm", "pay"], depts),
        }

    def query_payroll_impact(
        self,
        role: AnalyticsRole,
        *,
        group_by: str = "department",  # department | sub_agency | major_function
        window: str = "13m",
        start_period: str | None = None,
        end_period: str | None = None,
        department_codes: list[str] | None = None,
        sub_agency_codes: list[str] | None = None,
        major_functions: list[str] | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        """Annualized base payroll impact of DRP buyouts, total exits vs. hires, and active payroll shifts."""
        try:
            check_pay_access(role)
        except AnalyticsAccessDenied as exc:
            self._audit(role, "query_payroll_impact", {"group_by": group_by, "window": window}, "deny", reason=str(exc))
            raise

        base_p, dyn_s, dyn_e, w_label = resolve_window(window, start_period, end_period)
        where_sql, params, depts = self.resolve_org_filters(
            role, department_codes=department_codes, sub_agency_codes=sub_agency_codes
        )
        if major_functions:
            ph = ", ".join("?" for _ in major_functions)
            where_sql += f" AND major_function IN ({ph})"
            params.extend(major_functions)

        if group_by == "sub_agency":
            code_col, name_expr = "sub_agency_code", "ARG_MAX(sub_agency, period)"
            cube_tbl = "cube_monthly_org_function" if major_functions else "cube_monthly_org"
        elif group_by == "major_function":
            code_col, name_expr = "major_function", "major_function"
            cube_tbl = "cube_monthly_org_function"
        else:
            group_by = "department"
            code_col, name_expr = "department_code", "MAX(department)"
            cube_tbl = "cube_monthly_org_function" if major_functions else "cube_monthly_org"

        sql = f"""
            WITH sep AS (
                SELECT
                    {code_col} AS code,
                    {name_expr} AS name,
                    SUM(cnt)::BIGINT AS total_seps,
                    SUM(CASE WHEN annual_pay IS NOT NULL THEN cnt ELSE 0 END)::BIGINT AS sep_pay_reported,
                    SUM(CASE WHEN annual_pay IS NOT NULL THEN annual_pay * cnt ELSE 0 END) AS sep_payroll,
                    ROUND(QUANTILE_CONT(annual_pay, 0.50) FILTER (WHERE annual_pay IS NOT NULL), 0) AS sep_median_pay,
                    SUM(CASE WHEN drp_indicator = 'Y' THEN cnt ELSE 0 END)::BIGINT AS drp_exits,
                    SUM(CASE WHEN drp_indicator = 'Y' AND annual_pay IS NOT NULL THEN cnt ELSE 0 END)::BIGINT AS drp_pay_reported,
                    SUM(CASE WHEN drp_indicator = 'Y' AND annual_pay IS NOT NULL THEN annual_pay * cnt ELSE 0 END) AS drp_payroll,
                    ROUND(QUANTILE_CONT(annual_pay, 0.50) FILTER (WHERE drp_indicator = 'Y' AND annual_pay IS NOT NULL), 0) AS drp_median_pay,
                    ROUND(AVG(annual_pay) FILTER (WHERE drp_indicator = 'Y' AND annual_pay IS NOT NULL), 0) AS drp_mean_pay
                FROM separations
                WHERE {where_sql} AND period BETWEEN ? AND ?
                GROUP BY {code_col}
            ),
            acc AS (
                SELECT
                    {code_col} AS code,
                    {name_expr} AS name,
                    SUM(cnt)::BIGINT AS total_hires,
                    SUM(CASE WHEN annual_pay IS NOT NULL THEN cnt ELSE 0 END)::BIGINT AS hire_pay_reported,
                    SUM(CASE WHEN annual_pay IS NOT NULL THEN annual_pay * cnt ELSE 0 END) AS hire_payroll,
                    ROUND(QUANTILE_CONT(annual_pay, 0.50) FILTER (WHERE annual_pay IS NOT NULL), 0) AS hire_median_pay
                FROM accessions
                WHERE {where_sql} AND period BETWEEN ? AND ?
                GROUP BY {code_col}
            ),
            snap AS (
                SELECT
                    {code_col} AS code,
                    {name_expr} AS name,
                    SUM(CASE WHEN period = ? THEN headcount ELSE 0 END)::BIGINT AS hc_start,
                    SUM(CASE WHEN period = ? THEN headcount ELSE 0 END)::BIGINT AS hc_end,
                    SUM(CASE WHEN period = ? THEN pay_reported_hc ELSE 0 END)::BIGINT AS pay_hc_start,
                    SUM(CASE WHEN period = ? THEN pay_reported_hc ELSE 0 END)::BIGINT AS pay_hc_end,
                    SUM(CASE WHEN period = ? THEN pay_sum ELSE 0 END) AS payroll_start,
                    SUM(CASE WHEN period = ? THEN pay_sum ELSE 0 END) AS payroll_end
                FROM {cube_tbl}
                WHERE {where_sql} AND period IN (?, ?)
                GROUP BY {code_col}
            ),
            keys AS (
                SELECT code, name FROM snap
                UNION
                SELECT code, name FROM sep
                UNION
                SELECT code, name FROM acc
            ),
            dedup AS (
                SELECT code, MAX(name) AS name FROM keys GROUP BY code
            )
            SELECT
                d.code,
                d.name,
                COALESCE(snap.hc_end, 0)::BIGINT AS headcount,
                COALESCE(sep.drp_exits, 0)::BIGINT AS drp_exits,
                COALESCE(sep.drp_pay_reported, 0)::BIGINT AS drp_pay_reported,
                ROUND(100.0 * COALESCE(sep.drp_pay_reported, 0) / NULLIF(COALESCE(sep.drp_exits, 0), 0), 1) AS drp_pay_coverage_pct,
                CASE WHEN COALESCE(sep.drp_pay_reported, 0) > 0 THEN ROUND(sep.drp_payroll / 1e6, 1) ELSE NULL END AS drp_reported_payroll_m,
                sep.drp_median_pay,
                sep.drp_mean_pay,
                COALESCE(sep.total_seps, 0)::BIGINT AS total_seps,
                COALESCE(sep.sep_pay_reported, 0)::BIGINT AS _sep_pay_reported,
                CASE WHEN COALESCE(sep.sep_pay_reported, 0) > 0 THEN ROUND(sep.sep_payroll / 1e6, 1) ELSE NULL END AS sep_reported_payroll_m,
                sep.sep_median_pay,
                COALESCE(acc.total_hires, 0)::BIGINT AS total_hires,
                COALESCE(acc.hire_pay_reported, 0)::BIGINT AS _hire_pay_reported,
                CASE WHEN COALESCE(acc.hire_pay_reported, 0) > 0 THEN ROUND(acc.hire_payroll / 1e6, 1) ELSE NULL END AS hire_reported_payroll_m,
                acc.hire_median_pay,
                CASE WHEN COALESCE(sep.sep_pay_reported, 0) > 0 OR COALESCE(acc.hire_pay_reported, 0) > 0
                     THEN ROUND((COALESCE(sep.sep_payroll, 0) - COALESCE(acc.hire_payroll, 0)) / 1e6, 1)
                     ELSE NULL END AS net_flow_payroll_m,
                COALESCE(snap.pay_hc_start, 0)::BIGINT AS _pay_hc_start,
                COALESCE(snap.pay_hc_end, 0)::BIGINT AS _pay_hc_end,
                CASE WHEN COALESCE(snap.pay_hc_start, 0) > 0 THEN ROUND(snap.payroll_start / 1e6, 1) ELSE NULL END AS active_payroll_start_m,
                CASE WHEN COALESCE(snap.pay_hc_end, 0) > 0 THEN ROUND(snap.payroll_end / 1e6, 1) ELSE NULL END AS active_payroll_end_m,
                CASE WHEN COALESCE(snap.pay_hc_start, 0) > 0 AND COALESCE(snap.pay_hc_end, 0) > 0
                     THEN ROUND((snap.payroll_end - snap.payroll_start) / 1e6, 1)
                     ELSE NULL END AS active_payroll_delta_m,
                ROUND(100.0 * COALESCE(snap.pay_hc_end, 0) / NULLIF(COALESCE(snap.hc_end, 0), 0), 1) AS active_pay_coverage_pct
            FROM dedup d
            LEFT JOIN snap ON d.code = snap.code
            LEFT JOIN sep ON d.code = sep.code
            LEFT JOIN acc ON d.code = acc.code
            WHERE COALESCE(snap.hc_end, 0) > 0 OR COALESCE(sep.total_seps, 0) > 0
            ORDER BY drp_reported_payroll_m DESC NULLS LAST, drp_exits DESC, d.code ASC
            LIMIT {int(limit)}
        """
        full_params = [
            *params, dyn_s, dyn_e,
            *params, dyn_s, dyn_e,
            base_p, dyn_e, base_p, dyn_e, base_p, dyn_e,
            *params, base_p, dyn_e,
        ]
        totals_sql = f"""
            WITH sep AS (
                SELECT
                    SUM(cnt)::BIGINT AS total_seps,
                    SUM(CASE WHEN annual_pay IS NOT NULL THEN cnt ELSE 0 END)::BIGINT AS sep_pay_reported,
                    SUM(CASE WHEN annual_pay IS NOT NULL THEN annual_pay * cnt ELSE 0 END) AS sep_payroll,
                    ROUND(QUANTILE_CONT(annual_pay, 0.50) FILTER (WHERE annual_pay IS NOT NULL), 0) AS sep_median_pay,
                    SUM(CASE WHEN drp_indicator = 'Y' THEN cnt ELSE 0 END)::BIGINT AS drp_exits,
                    SUM(CASE WHEN drp_indicator = 'Y' AND annual_pay IS NOT NULL THEN cnt ELSE 0 END)::BIGINT AS drp_pay_reported,
                    SUM(CASE WHEN drp_indicator = 'Y' AND annual_pay IS NOT NULL THEN annual_pay * cnt ELSE 0 END) AS drp_payroll,
                    ROUND(QUANTILE_CONT(annual_pay, 0.50) FILTER (WHERE drp_indicator = 'Y' AND annual_pay IS NOT NULL), 0) AS drp_median_pay,
                    ROUND(AVG(annual_pay) FILTER (WHERE drp_indicator = 'Y' AND annual_pay IS NOT NULL), 0) AS drp_mean_pay
                FROM separations
                WHERE {where_sql} AND period BETWEEN ? AND ?
            ),
            acc AS (
                SELECT
                    SUM(cnt)::BIGINT AS total_hires,
                    SUM(CASE WHEN annual_pay IS NOT NULL THEN cnt ELSE 0 END)::BIGINT AS hire_pay_reported,
                    SUM(CASE WHEN annual_pay IS NOT NULL THEN annual_pay * cnt ELSE 0 END) AS hire_payroll,
                    ROUND(QUANTILE_CONT(annual_pay, 0.50) FILTER (WHERE annual_pay IS NOT NULL), 0) AS hire_median_pay
                FROM accessions
                WHERE {where_sql} AND period BETWEEN ? AND ?
            ),
            snap AS (
                SELECT
                    SUM(CASE WHEN period = ? THEN pay_reported_hc ELSE 0 END)::BIGINT AS pay_hc_start,
                    SUM(CASE WHEN period = ? THEN pay_reported_hc ELSE 0 END)::BIGINT AS pay_hc_end,
                    SUM(CASE WHEN period = ? THEN pay_sum ELSE 0 END) AS payroll_start,
                    SUM(CASE WHEN period = ? THEN pay_sum ELSE 0 END) AS payroll_end
                FROM {cube_tbl}
                WHERE {where_sql} AND period IN (?, ?)
            )
            SELECT
                COALESCE(sep.drp_exits, 0)::BIGINT AS drp_exits,
                COALESCE(sep.drp_pay_reported, 0)::BIGINT AS drp_pay_reported,
                ROUND(100.0 * COALESCE(sep.drp_pay_reported, 0) / NULLIF(COALESCE(sep.drp_exits, 0), 0), 1) AS drp_pay_coverage_pct,
                CASE WHEN COALESCE(sep.drp_pay_reported, 0) > 0 THEN ROUND(sep.drp_payroll / 1e6, 1) ELSE NULL END AS drp_reported_payroll_m,
                sep.drp_median_pay,
                sep.drp_mean_pay,
                COALESCE(sep.total_seps, 0)::BIGINT AS total_seps,
                COALESCE(sep.sep_pay_reported, 0)::BIGINT AS _sep_pay_reported,
                CASE WHEN COALESCE(sep.sep_pay_reported, 0) > 0 THEN ROUND(sep.sep_payroll / 1e6, 1) ELSE NULL END AS sep_reported_payroll_m,
                sep.sep_median_pay,
                COALESCE(acc.total_hires, 0)::BIGINT AS total_hires,
                COALESCE(acc.hire_pay_reported, 0)::BIGINT AS _hire_pay_reported,
                CASE WHEN COALESCE(acc.hire_pay_reported, 0) > 0 THEN ROUND(acc.hire_payroll / 1e6, 1) ELSE NULL END AS hire_reported_payroll_m,
                acc.hire_median_pay,
                CASE WHEN COALESCE(sep.sep_pay_reported, 0) > 0 OR COALESCE(acc.hire_pay_reported, 0) > 0
                     THEN ROUND((COALESCE(sep.sep_payroll, 0) - COALESCE(acc.hire_payroll, 0)) / 1e6, 1)
                     ELSE NULL END AS net_flow_payroll_m,
                COALESCE(snap.pay_hc_start, 0)::BIGINT AS _pay_hc_start,
                COALESCE(snap.pay_hc_end, 0)::BIGINT AS _pay_hc_end,
                CASE WHEN COALESCE(snap.pay_hc_start, 0) > 0 THEN ROUND(snap.payroll_start / 1e6, 1) ELSE NULL END AS active_payroll_start_m,
                CASE WHEN COALESCE(snap.pay_hc_end, 0) > 0 THEN ROUND(snap.payroll_end / 1e6, 1) ELSE NULL END AS active_payroll_end_m,
                CASE WHEN COALESCE(snap.pay_hc_start, 0) > 0 AND COALESCE(snap.pay_hc_end, 0) > 0
                     THEN ROUND((snap.payroll_end - snap.payroll_start) / 1e6, 1)
                     ELSE NULL END AS active_payroll_delta_m,
                CASE WHEN COALESCE(snap.pay_hc_start, 0) > 0 AND COALESCE(snap.pay_hc_end, 0) > 0 AND COALESCE(snap.payroll_start, 0) > 0
                     THEN ROUND(100.0 * (snap.payroll_end - snap.payroll_start) / snap.payroll_start, 1)
                     ELSE NULL END AS active_payroll_delta_pct
            FROM sep, acc, snap
        """
        totals_params = [
            *params, dyn_s, dyn_e,
            *params, dyn_s, dyn_e,
            base_p, dyn_e, base_p, dyn_e,
            *params, base_p, dyn_e,
        ]
        with self._connect() as con:
            cur = con.execute(sql, full_params)
            cols = [d[0] for d in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]
            t_cur = con.execute(totals_sql, totals_params)
            t_cols = [d[0] for d in t_cur.description]
            t_row = t_cur.fetchone()
            totals = dict(zip(t_cols, t_row)) if t_row else {}

        suppressed, _ = apply_disclosure_controls(rows, role, count_key="headcount")

        # Per-measure paid-record and event-count n < 5 primary + secondary suppression (rows + totals)
        def _is_small(val: Any) -> bool:
            return isinstance(val, (int, float)) and 0 < val < 5

        def _suppress_group(count_key: str, fields: tuple[str, ...]) -> int:
            added = 0
            primary = [i for i, r in enumerate(rows) if _is_small(r.get(count_key))]
            targets = list(primary)
            if len(primary) == 1:
                cands = [i for i, r in enumerate(rows) if i not in primary and isinstance(r.get(count_key), (int, float)) and r[count_key] >= 5]
                if cands:
                    targets.append(min(cands, key=lambda idx: rows[idx][count_key]))
            for idx in targets:
                changed = False
                for col in fields:
                    if rows[idx].get(col) is not None:
                        rows[idx][col] = None
                        changed = True
                if changed:
                    added += 1
            if totals and _is_small(totals.get(count_key)):
                for col in fields:
                    if col in totals:
                        totals[col] = None
            return added

        # Suppress each pay & event family by its own underlying count (including derived ratios & net flow)
        suppressed += _suppress_group(
            "drp_exits",
            ("drp_exits", "drp_pay_reported", "drp_pay_coverage_pct", "drp_reported_payroll_m", "drp_median_pay", "drp_mean_pay"),
        )
        suppressed += _suppress_group(
            "drp_pay_reported",
            ("drp_pay_reported", "drp_pay_coverage_pct", "drp_reported_payroll_m", "drp_median_pay", "drp_mean_pay"),
        )
        suppressed += _suppress_group(
            "total_seps",
            ("total_seps", "sep_reported_payroll_m", "sep_median_pay", "net_flow_payroll_m"),
        )
        suppressed += _suppress_group(
            "_sep_pay_reported",
            ("sep_reported_payroll_m", "sep_median_pay", "net_flow_payroll_m"),
        )
        suppressed += _suppress_group(
            "total_hires",
            ("total_hires", "hire_reported_payroll_m", "hire_median_pay", "net_flow_payroll_m"),
        )
        suppressed += _suppress_group(
            "_hire_pay_reported",
            ("hire_reported_payroll_m", "hire_median_pay", "net_flow_payroll_m"),
        )
        suppressed += _suppress_group(
            "_pay_hc_start",
            ("active_payroll_start_m", "active_payroll_delta_m", "active_payroll_delta_pct"),
        )
        suppressed += _suppress_group(
            "_pay_hc_end",
            ("active_payroll_end_m", "active_payroll_delta_m", "active_payroll_delta_pct", "active_pay_coverage_pct"),
        )

        # Strip internal helper counts before returning rows/totals to chat, charts, or CSV
        for r in rows:
            for hidden_k in ("_sep_pay_reported", "_hire_pay_reported", "_pay_hc_start", "_pay_hc_end"):
                r.pop(hidden_k, None)
        for hidden_k in ("_sep_pay_reported", "_hire_pay_reported", "_pay_hc_start", "_pay_hc_end"):
            totals.pop(hidden_k, None)

        self._audit(
            role,
            "query_payroll_impact",
            {"group_by": group_by, "window": window, "departments": department_codes},
            "allow",
            {"rows": len(rows), "suppressed": suppressed},
        )
        return {
            "layer": "Layer 1 Atomic Payroll + Snapshot Cube",
            "group_by": group_by,
            "window": window,
            "window_label": w_label,
            **period_fields(base_p, dyn_s, dyn_e),
            "base_period": base_p,
            "start_period": dyn_s,
            "end_period": dyn_e,
            "totals": totals,
            "rows": rows,
            "cells_suppressed": suppressed,
            "pay_redacted": False,
            "datasets": [f"OPM Federal Workforce Data ({w_label})"],
            "caveats": get_relevant_caveats(["opm", "pay", "drp", "payroll_impact"], depts),
        }

    def query_skills_ai(
        self,
        role: AnalyticsRole,
        *,
        group_by: str = "major_function",  # major_function | sub_function | department | ai_exposure_tier
        department_codes: list[str] | None = None,
        sub_agency_codes: list[str] | None = None,
        major_functions: list[str] | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        """Skills, O*NET 31.1 Role Complexity, Top Software Skills, and Anthropic AI Exposure."""
        where_sql, params, depts = self.resolve_org_filters(
            role, department_codes=department_codes, sub_agency_codes=sub_agency_codes
        )
        if major_functions:
            ph = ", ".join("?" for _ in major_functions)
            where_sql += f" AND major_function IN ({ph})"
            params.extend(major_functions)

        pay_expr = (
            "ROUND(SUM(pay_sum) / NULLIF(SUM(pay_reported_hc), 0), 0) AS avg_annual_pay, SUM(pay_reported_hc)::BIGINT AS _paid,"
            if role.can_see_pay
            else ""
        )
        people_expr = "SUM(core_quits_13m)::BIGINT AS _quits, SUM(drp_13m)::BIGINT AS _drp, SUM(hires_13m)::BIGINT AS _hires, SUM(hc_start)::BIGINT AS _start,"

        if group_by in ("series", "sub_function"):
            sql = f"""
                SELECT
                    occupational_series_code AS code,
                    occupational_series AS name,
                    MAX(major_function) AS major_function,
                    SUM(hc_end)::BIGINT AS headcount,
                    ROUND(100.0 * MAX(observed_ai_exposure), 1) AS ai_exposure_pct,
                    MAX(ai_exposure_tier) AS ai_exposure_tier,
                    MAX(automation_share_pct) AS automation_share_pct,
                    MAX(augmentation_share_pct) AS augmentation_share_pct,
                    MAX(job_zone) AS role_complexity_jz,
                    MAX(match_precision) AS crosswalk_precision,
                    MAX(top_essential_skills) AS top_essential_skills,
                    MAX(top_software_skills) AS top_software_skills,
                    {pay_expr} {people_expr}
                    ROUND(100.0 * SUM(core_quits_13m) / NULLIF((SUM(hc_start) + SUM(hc_end)) / 2.0, 0), 2) AS core_vol_attrition_pct,
                    ROUND(100.0 * SUM(drp_13m) / NULLIF((SUM(hc_start) + SUM(hc_end)) / 2.0, 0), 2) AS drp_takeup_pct,
                    ROUND(100.0 * SUM(hires_13m) / NULLIF((SUM(hc_start) + SUM(hc_end)) / 2.0, 0), 2) AS hiring_rate_pct
                FROM cube_subfunction_skills
                WHERE {where_sql}
                GROUP BY 1, 2
                HAVING SUM(hc_end) >= 5
                ORDER BY ai_exposure_pct DESC NULLS LAST, headcount DESC
                LIMIT {int(limit)}
            """
        else:
            gb_col = {
                "major_function": ("major_function", "major_function"),
                "department": ("department_code", "department"),
                "sub_agency": ("sub_agency_code", "sub_agency"),
                "ai_exposure_tier": ("ai_exposure_tier", "ai_exposure_tier"),
            }.get(group_by, ("major_function", "major_function"))
            sql = f"""
                SELECT
                    {gb_col[0]} AS code,
                    {gb_col[1]} AS name,
                    SUM(hc_end)::BIGINT AS headcount,
                    ROUND(100.0 * SUM(COALESCE(observed_ai_exposure, 0) * hc_end)
                          / NULLIF(SUM(CASE WHEN observed_ai_exposure IS NOT NULL THEN hc_end ELSE 0 END), 0), 1) AS ai_exposure_pct,
                    ROUND(SUM(COALESCE(automation_share_pct, 0) * hc_end)
                          / NULLIF(SUM(CASE WHEN automation_share_pct IS NOT NULL THEN hc_end ELSE 0 END), 0), 1) AS automation_share_pct,
                    ROUND(SUM(COALESCE(augmentation_share_pct, 0) * hc_end)
                          / NULLIF(SUM(CASE WHEN augmentation_share_pct IS NOT NULL THEN hc_end ELSE 0 END), 0), 1) AS augmentation_share_pct,
                    ROUND(100.0 * SUM(CASE WHEN COALESCE(observed_ai_exposure, -1) >= 0.40 THEN hc_end ELSE 0 END)
                          / NULLIF(SUM(hc_end), 0), 1) AS high_ai_share_pct,
                    ROUND(SUM(COALESCE(job_zone, 0) * hc_end)
                          / NULLIF(SUM(CASE WHEN job_zone IS NOT NULL THEN hc_end ELSE 0 END), 0), 2) AS role_complexity_jz,
                    {pay_expr} {people_expr}
                    ROUND(100.0 * SUM(core_quits_13m) / NULLIF((SUM(hc_start) + SUM(hc_end)) / 2.0, 0), 2) AS core_vol_attrition_pct,
                    ROUND(100.0 * SUM(drp_13m) / NULLIF((SUM(hc_start) + SUM(hc_end)) / 2.0, 0), 2) AS drp_takeup_pct,
                    ROUND(100.0 * SUM(hires_13m) / NULLIF((SUM(hc_start) + SUM(hc_end)) / 2.0, 0), 2) AS hiring_rate_pct,
                    ROUND(100.0 * (SUM(hc_end) - SUM(hc_start)) / NULLIF(SUM(hc_start), 0), 1) AS net_change_pct
                FROM cube_subfunction_skills
                WHERE {where_sql}
                GROUP BY 1, 2
                HAVING SUM(hc_end) > 0
                ORDER BY ai_exposure_pct DESC NULLS LAST
                LIMIT {int(limit)}
            """

        with self._connect() as con:
            cur = con.execute(sql, params)
            cols = [d[0] for d in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]

        pay_redacted = False
        if not role.can_see_pay:
            for r in rows:
                r["avg_annual_pay"] = REDACTED
            pay_redacted = True

        suppressed, _ = apply_disclosure_controls(rows, role, count_key="headcount")
        suppressed += suppress_measures(rows, {
            "_quits": ("core_vol_attrition_pct",), "_drp": ("drp_takeup_pct",), "_hires": ("hiring_rate_pct",),
            "_start": ("net_change_pct", "core_vol_attrition_pct", "drp_takeup_pct", "hiring_rate_pct"),  # it could be worked back from the change
            "_paid": ("avg_annual_pay",),
        })
        self._audit(role, "query_skills_ai", {"group_by": group_by, "departments": department_codes}, "allow", {"rows": len(rows), "suppressed": suppressed})
        return {
            "layer": "Layer 1 Pre-Aggregated Cube",
            "group_by": group_by,
            "rows": rows,
            "cells_suppressed": suppressed,
            "pay_redacted": pay_redacted,
            "datasets": [
                "OPM Federal Workforce Data (Aug 2025 – Sep 2026)",
                "EEOC OPM-to-SOC Crosswalk",
                "O*NET 31.1 (Dec 2026)",
                "Anthropic Economic Index (Dec 2026)",
            ],
            "caveats": get_relevant_caveats(["opm", "ai", "pay"], depts),
        }

    def query_fevs_climate(
        self,
        role: AnalyticsRole,
        *,
        level: str = "department",  # department | sub_agency | cut
        cut_dimension: str | None = None,  # supervisory_tier | tenure_band | age_group
        department_codes: list[str] | None = None,
        sub_agency_codes: list[str] | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        """Query weighted 2024 OPM FEVS organizational climate, engagement, and intent to leave."""
        where_sql, params, depts = self.resolve_org_filters(
            role, department_codes=department_codes, sub_agency_codes=sub_agency_codes
        )

        if sub_agency_codes or role.scope_level == "sub_agency_code":
            level = "sub_agency"

        with self._connect() as con:
            if level == "cut" and cut_dimension in ("supervisory_tier", "tenure_band", "age_group"):
                dept_where = (
                    "AND department_code IN (" + ", ".join("?" for _ in department_codes) + ")"
                    if department_codes
                    else ""
                )
                c_params = [cut_dimension, *(department_codes or [])]
                sql = f"""
                    SELECT
                        cut_value AS name,
                        SUM(fevs_respondents)::BIGINT AS fevs_respondents,
                        ROUND(SUM(eei_overall * weighted_n) / NULLIF(SUM(weighted_n), 0), 1) AS eei_overall,
                        ROUND(SUM(eei_leaders_lead * weighted_n) / NULLIF(SUM(weighted_n), 0), 1) AS eei_leaders_lead,
                        ROUND(SUM(eei_supervisors * weighted_n) / NULLIF(SUM(weighted_n), 0), 1) AS eei_supervisors,
                        ROUND(SUM(eei_intrinsic_work * weighted_n) / NULLIF(SUM(weighted_n), 0), 1) AS eei_intrinsic_work,
                        ROUND(SUM(global_satisfaction * weighted_n) / NULLIF(SUM(weighted_n), 0), 1) AS global_satisfaction,
                        ROUND(SUM(pay_satisfaction * weighted_n) / NULLIF(SUM(weighted_n), 0), 1) AS pay_satisfaction,
                        ROUND(SUM(workload_reasonable * weighted_n) / NULLIF(SUM(weighted_n), 0), 1) AS workload_reasonable,
                        ROUND(SUM(innovation_climate * weighted_n) / NULLIF(SUM(weighted_n), 0), 1) AS innovation_climate,
                        ROUND(SUM(learning_development * weighted_n) / NULLIF(SUM(weighted_n), 0), 1) AS learning_development,
                        ROUND(SUM(intent_to_leave_pct * weighted_n) / NULLIF(SUM(weighted_n), 0), 1) AS intent_to_leave_pct
                    FROM fevs_cuts
                    WHERE cut_dimension = ? {dept_where}
                    GROUP BY 1
                    ORDER BY eei_overall DESC
                """
                cur = con.execute(sql, c_params)
            elif level == "department":
                d_where = (
                    "WHERE f.department_code IN (" + ", ".join("?" for _ in department_codes) + ")"
                    if department_codes
                    else ""
                )
                sql = f"""
                    SELECT
                        f.department_code AS code,
                        COALESCE(o.department, f.department_code) AS name,
                        f.fevs_respondents,
                        f.eei_overall, f.eei_leaders_lead, f.eei_supervisors, f.eei_intrinsic_work,
                        f.global_satisfaction, f.pay_satisfaction, f.performance_confidence,
                        f.workload_reasonable, f.innovation_climate, f.learning_development,
                        f.intent_to_leave_pct, f.intent_leave_gov_pct
                    FROM fevs_department f
                    LEFT JOIN (SELECT DISTINCT department_code, department FROM orgs) o USING (department_code)
                    {d_where}
                    ORDER BY f.eei_overall DESC
                    LIMIT {int(limit)}
                """
                cur = con.execute(sql, department_codes or [])
            else:
                sql = f"""
                    SELECT
                        f.sub_agency_code AS code,
                        f.sub_agency AS name,
                        f.department_code,
                        f.fevs_match_level,
                        f.fevs_respondents,
                        f.eei_overall, f.eei_leaders_lead, f.eei_supervisors, f.eei_intrinsic_work,
                        f.global_satisfaction, f.pay_satisfaction, f.performance_confidence,
                        f.workload_reasonable, f.innovation_climate, f.learning_development,
                        f.intent_to_leave_pct, f.intent_leave_gov_pct
                    FROM fevs_subagency f
                    WHERE {where_sql}
                      AND f.fevs_respondents IS NOT NULL
                    ORDER BY f.eei_overall DESC
                    LIMIT {int(limit)}
                """
                cur = con.execute(sql, params)
            cols = [d[0] for d in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]

        suppressed, _ = apply_disclosure_controls(rows, role, count_key="fevs_respondents")
        self._audit(role, "query_fevs_climate", {"level": level, "cut_dimension": cut_dimension}, "allow", {"rows": len(rows)})
        return {
            "layer": "Layer 1 Pre-Aggregated Cube",
            "level": level,
            **_extremes(rows),
            "rows": rows,
            "cells_suppressed": suppressed,
            "pay_redacted": False,
            "datasets": ["OPM Federal Employee Viewpoint Survey (FEVS 2024, Weighted)"],
            "caveats": get_relevant_caveats(["fevs"], depts),
        }

    def query_snapshot_cut(
        self,
        role: AnalyticsRole,
        *,
        dimension: str,
        department_codes: list[str] | None = None,
        sub_agency_codes: list[str] | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        """Slice latest workforce across any non-sensitive cut declared in registry.SNAPSHOT_CUT_COLUMNS."""
        allowed_dims = set(SNAPSHOT_CUT_COLUMNS)
        if dimension not in allowed_dims:
            dimension = "seniority_tier"

        where_sql, params, depts = self.resolve_org_filters(
            role, department_codes=department_codes, sub_agency_codes=sub_agency_codes
        )
        pay_sql = (
            "ROUND(SUM(pay_sum) FILTER (period='202609') / NULLIF(SUM(pay_reported_hc) FILTER (period='202609'), 0), 0) AS avg_annual_pay, SUM(pay_reported_hc) FILTER (period='202609')::BIGINT AS _paid,"
            if role.can_see_pay
            else ""
        )
        sql = f"""
            SELECT
                {dimension} AS name,
                SUM(CASE WHEN period = '202508' THEN headcount ELSE 0 END)::BIGINT AS hc_start,
                SUM(CASE WHEN period = '202609' THEN headcount ELSE 0 END)::BIGINT AS headcount,
                ROUND(100.0 * (SUM(CASE WHEN period = '202609' THEN headcount ELSE 0 END)
                               - SUM(CASE WHEN period = '202508' THEN headcount ELSE 0 END))
                      / NULLIF(SUM(CASE WHEN period = '202508' THEN headcount ELSE 0 END), 0), 1) AS net_change_pct,
                {pay_sql}
                ROUND(100.0 * SUM(CASE WHEN period = '202609' THEN ai_exposure_sum ELSE 0 END)
                      / NULLIF(SUM(CASE WHEN period = '202609' THEN ai_exposure_n ELSE 0 END), 0), 1) AS ai_exposure_pct,
                ROUND(SUM(CASE WHEN period = '202609' THEN tenure_sum ELSE 0 END)
                      / NULLIF(SUM(CASE WHEN period = '202609' THEN tenure_n ELSE 0 END), 0), 1) AS avg_tenure_yrs
            FROM cube_snapshot_cuts
            WHERE {where_sql}
            GROUP BY 1
            HAVING SUM(CASE WHEN period = '202609' THEN headcount ELSE 0 END) > 0
            ORDER BY headcount DESC
            LIMIT {int(limit)}
        """
        with self._connect() as con:
            cur = con.execute(sql, params)
            cols = [d[0] for d in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]

        total_hc = sum(r["headcount"] for r in rows if r.get("headcount")) or 1
        for r in rows:
            if r.get("headcount") is not None:
                r["share_pct"] = round(100.0 * r["headcount"] / total_hc, 1)

        suppressed, pay_redacted = apply_disclosure_controls(rows, role, count_key="headcount")
        suppressed += suppress_measures(rows, _PEOPLE_BEHIND)
        self._audit(role, "query_snapshot_cut", {"dimension": dimension}, "allow", {"rows": len(rows), "suppressed": suppressed})
        return {
            "layer": "Layer 1 Pre-Aggregated Cube",
            "dimension": dimension,
            "rows": rows,
            "cells_suppressed": suppressed,
            "pay_redacted": pay_redacted,
            "datasets": ["OPM Federal Workforce Data (Aug 2025 & Sep 2026)", "Anthropic Economic Index (Dec 2026)"],
            "caveats": get_relevant_caveats(["opm", "pay", "ai"], depts),
        }

    def query_restructuring_impact(
        self,
        role: AnalyticsRole,
        *,
        department_codes: list[str] | None = None,
        sub_agency_codes: list[str] | None = None,
        sort_by: str = "restructuring_impact_score",
        sort_order: str | None = None,
        limit: int = 15,
    ) -> dict[str, Any]:
        """Composite Restructuring Impact Score & Attrition-Adjusted Talent Drain by bureau."""
        where_sql, params, depts = self.resolve_org_filters(
            role, department_codes=department_codes, sub_agency_codes=sub_agency_codes
        )
        allowed_r_sorts = {
            "restructuring_impact_score": ("restructuring_impact_score", "DESC"),
            "stem_drain_ratio": ("stem_drain_ratio", "DESC"),
            "senior_drain_ratio": ("senior_drain_ratio", "DESC"),
            "drp_takeup_pct": ("drp_takeup_pct", "DESC"),
            "involuntary_rif_pct": ("involuntary_rif_pct", "DESC"),
            "backfill_ratio": ("backfill_ratio", "ASC"),
            "net_change_pct": ("net_change_pct", "ASC"),
        }
        r_col, r_default_dir = allowed_r_sorts.get(sort_by, ("restructuring_impact_score", "DESC"))
        r_dir = sort_order.upper() if sort_order and sort_order.lower() in ("asc", "desc") else r_default_dir
        sql = f"""
            WITH b AS (
                SELECT
                    department_code, sub_agency_code AS code, ARG_MAX(sub_agency, period) AS name,
                    SUM(CASE WHEN period = '202508' THEN headcount ELSE 0 END)::BIGINT AS hc_start,
                    SUM(CASE WHEN period = '202609' THEN headcount ELSE 0 END)::BIGINT AS headcount,
                    SUM(CASE WHEN period BETWEEN '202509' AND '202609' THEN hires_total ELSE 0 END)::BIGINT AS hires,
                    SUM(CASE WHEN period BETWEEN '202509' AND '202609' THEN seps_total ELSE 0 END)::BIGINT AS separations,
                    SUM(CASE WHEN period BETWEEN '202509' AND '202609' THEN seps_drp ELSE 0 END)::BIGINT AS drp_exits,
                    SUM(CASE WHEN period BETWEEN '202509' AND '202609' THEN seps_involuntary_rif ELSE 0 END)::BIGINT AS involuntary_rif,
                    SUM(CASE WHEN period = '202508' THEN stem_hc ELSE 0 END)::DOUBLE / NULLIF(SUM(CASE WHEN period = '202508' THEN headcount ELSE 0 END), 0) AS stem_base_share,
                    SUM(CASE WHEN period BETWEEN '202509' AND '202609' THEN seps_stem ELSE 0 END)::DOUBLE / NULLIF(SUM(CASE WHEN period BETWEEN '202509' AND '202609' THEN seps_total ELSE 0 END), 0) AS stem_sep_share,
                    SUM(CASE WHEN period = '202508' THEN senior_band_hc ELSE 0 END)::DOUBLE / NULLIF(SUM(CASE WHEN period = '202508' THEN headcount ELSE 0 END), 0) AS senior_base_share,
                    SUM(CASE WHEN period BETWEEN '202509' AND '202609' THEN seps_senior_band ELSE 0 END)::DOUBLE / NULLIF(SUM(CASE WHEN period BETWEEN '202509' AND '202609' THEN seps_total ELSE 0 END), 0) AS senior_sep_share
                FROM cube_monthly_org
                WHERE {where_sql}
                GROUP BY department_code, sub_agency_code
                HAVING SUM(CASE WHEN period = '202508' THEN headcount ELSE 0 END) >= 250
            )
            SELECT
                code, name, department_code, hc_start, headcount,
                ROUND(100.0 * (headcount - hc_start) / NULLIF(hc_start, 0), 1) AS net_change_pct,
                ROUND(100.0 * drp_exits / NULLIF((hc_start + headcount) / 2.0, 0), 1) AS drp_takeup_pct,
                ROUND(100.0 * involuntary_rif / NULLIF((hc_start + headcount) / 2.0, 0), 1) AS involuntary_rif_pct,
                ROUND(hires::DOUBLE / NULLIF(separations, 0), 2) AS backfill_ratio,
                ROUND(stem_sep_share / NULLIF(stem_base_share, 0), 2) AS stem_drain_ratio,
                ROUND(senior_sep_share / NULLIF(senior_base_share, 0), 2) AS senior_drain_ratio,
                ROUND(
                    GREATEST(0, -100.0 * (headcount - hc_start) / NULLIF(hc_start, 0)) * 0.45
                    + (100.0 * drp_exits / NULLIF((hc_start + headcount) / 2.0, 0)) * 0.35
                    + (100.0 * involuntary_rif / NULLIF((hc_start + headcount) / 2.0, 0)) * 0.20,
                    1
                ) AS restructuring_impact_score,
                drp_exits AS _drp, involuntary_rif AS _rif, hires AS _hires, separations AS _seps,
                headcount - hc_start AS net_change, headcount - hc_start - hires + separations AS change_not_in_records
            FROM b
            ORDER BY {r_col} {r_dir} NULLS LAST, headcount DESC, code ASC
        """
        with self._connect() as con:
            cur = con.execute(sql, params)
            cols = [d[0] for d in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]

        suppressed, _ = apply_disclosure_controls(rows, role, count_key="headcount")
        suppress_measures(rows, {
            "_drp": ("drp_takeup_pct",), "_rif": ("involuntary_rif_pct",),
            "_hires": ("backfill_ratio", "change_not_in_records"), "_seps": ("backfill_ratio", "change_not_in_records"),
        })
        # "Highest" is over every bureau of 250 people or more. It was read off the short list, so it named the wrong one.
        ranked = {**_extremes(rows), "ranked_over": f"all {len(rows)} bureaus that had 250 people or more"}
        rows = ([r for r in rows if r.get(r_col) is not None] + [r for r in rows if r.get(r_col) is None])[:int(limit)]
        moves = _bureau_moves(rows, "202508")
        suppressed = sum(1 for r in rows if r.get("suppressed") or any(r.get(k) is None for k in ("drp_takeup_pct", "involuntary_rif_pct", "backfill_ratio")))
        self._audit(role, "query_restructuring_impact", {"departments": department_codes}, "allow", {"rows": len(rows)})
        return {
            "layer": "Layer 1 Pre-Aggregated Cube",
            **ranked,
            **moves,
            **period_fields("202508", "202509", "202609"),
            "rows": rows,
            "cells_suppressed": suppressed,
            "pay_redacted": False,
            "datasets": ["OPM Federal Workforce Data (Aug 2025 – Sep 2026)"],
            "caveats": [*moves.values(), *get_relevant_caveats(["opm", "drp"], depts)],
        }

    # ------------------------------------------------------------------
    # LAYER 2: CONTROLLED READ-ONLY SQL FALLBACK
    # ------------------------------------------------------------------

    def governed_schema(self) -> str:
        # Strictly atomic employee/event/entity views — pre-aggregated cubes are excluded from run_governed_sql
        names = (
            "v_emp_active",
            "v_emp_start",
            "v_separations",
            "v_accessions",
            "v_fevs_subagency",
            "v_fevs_history",
            "v_ai_tasks",
            "occupation_enrichment",
        )
        descriptions = []
        with self._connect() as con:
            for name in names:
                table = ALLOWED_SQL_VIEWS[name][0]
                cols = con.execute(f"DESCRIBE {table}").fetchall()
                descriptions.append(f"{name}(" + ", ".join(f"{c[0]} {c[1]}" for c in cols) + ")")
        return "\n".join(descriptions)

    def run_governed_sql(self, role: AnalyticsRole, sql: str) -> dict[str, Any]:
        return self.run_sql_fallback(role, sql, max_rows=80)

    def run_sql_fallback(self, role: AnalyticsRole, sql: str, max_rows: int = 60) -> dict[str, Any]:
        """Run a controlled read-only SQL query over whitelisted views under strict RBAC & n < 5."""
        with self._connect() as con:
            res = execute_controlled_sql(con, role, sql, max_rows=max_rows, audit_path=self.audit_path)
        return {
            "layer": "Layer 2 Controlled SQL Fallback",
            **res,
            "datasets": ["OPM Federal Workforce Data", "OPM FEVS 2024", "O*NET 31.1", "Anthropic Economic Index (Dec 2026)"],
            "caveats": get_relevant_caveats(["opm", "pay", "fevs", "ai"]) + ([res["note"]] if res.get("note") else []),
        }

    # ------------------------------------------------------------------
    # LAYER 3: BUREAU FACTOR MODEL & SEMANTIC CATALOG
    # ------------------------------------------------------------------

    def run_driver_attribution(
        self,
        role: AnalyticsRole,
        *,
        outcome: str = "core_voluntary_attrition_rate",
        quarter: str = "full_window",
        department_code: str | None = None,
        sub_agency_code: str | None = None,
        major_function: str | None = None,
    ) -> dict[str, Any]:
        """Which factors go with an outcome across bureaus, when the held-out fit supports naming any."""
        with self._connect() as con:
            s2d = self._sub_to_dept(con)
            try:
                check_org_scope(
                    role,
                    department_codes=[department_code] if department_code else None,
                    sub_agency_codes=[sub_agency_code] if sub_agency_code else None,
                    sub_to_dept=s2d,
                )
            except AnalyticsAccessDenied as exc:
                self._audit(role, "run_driver_attribution", {"outcome": outcome, "department": department_code, "sub_agency": sub_agency_code}, "deny", reason=str(exc))
                raise

            effective_sub = role.scope_value if role.scope_level == "sub_agency_code" else sub_agency_code
            effective_dept = None if effective_sub else department_code
            res = compute_driver_attribution(
                con,
                outcome=outcome,
                quarter=quarter,
                department_code=effective_dept,
                sub_agency_code=effective_sub,
                major_function=major_function,
            )

            if res["model_level"] == "department" and res["sample_units"] < 12:
                parent = compute_driver_attribution(con, outcome=outcome, quarter=quarter)
                parent.update(
                    fallback_used=True,
                    fallback_reason=f"Only {res['sample_units']} matched bureaus (minimum 12). "
                                    "The model automatically fell back to the enterprise population.",
                    requested_level=res["requested_level"], local_context=res.get("local_context"),
                )
                res = parent

        self._audit(
            role,
            "run_driver_attribution",
            {"outcome": outcome, "quarter": quarter, "department": effective_dept, "sub_agency": effective_sub},
            "allow",
            summary={"model_level": res["model_level"], "fallback_used": res["fallback_used"], "sample_units": res["sample_units"]},
        )
        return {
            "layer": "Layer 3 Bureau Factor Model",
            **res,
            "datasets": [
                "OPM Federal Employee Viewpoint Survey (FEVS 2024)",
                "OPM Federal Workforce Data (Aug 2025 – Sep 2026)",
                "O*NET 31.1",
                "Anthropic Economic Index (Dec 2026)",
            ],
            "caveats": get_relevant_caveats(["opm", "fevs", "ai", "driver", "diagnos"]),
        }

    def query_fevs_history(
        self,
        role: AnalyticsRole,
        *,
        department_codes: list[str] | None = None,
    ) -> dict[str, Any]:
        """Return 3-year weighted OPM FEVS history (2022, 2023, 2024) by department."""
        if role.scope_value:
            reason = "FEVS history is only available at department level, outside your bureau scope."
            self._audit(role, "query_fevs_history", {}, "deny", reason=reason)
            raise AnalyticsAccessDenied(reason)
        _where, _params, depts = self.resolve_org_filters(role, department_codes=department_codes)
        effective_depts = department_codes
        d_where = (
            "WHERE h.department_code IN (" + ", ".join("?" for _ in effective_depts) + ")"
            if effective_depts
            else ""
        )
        sql = f"""
            SELECT
                h.survey_year,
                h.department_code AS code,
                COALESCE(o.department, h.department_code) AS name,
                h.fevs_respondents,
                h.eei_overall, h.eei_leaders_lead, h.eei_supervisors, h.eei_intrinsic_work,
                h.global_satisfaction, h.pay_satisfaction, h.workload_reasonable,
                h.innovation_climate, h.learning_development, h.intent_to_leave_pct
            FROM fevs_history_department h
            LEFT JOIN (SELECT DISTINCT department_code, department FROM orgs) o USING (department_code)
            {d_where}
            ORDER BY h.survey_year ASC, h.eei_overall DESC
        """
        with self._connect() as con:
            cur = con.execute(sql, effective_depts or [])
            cols = [d[0] for d in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]

        # Deterministic 2022 -> 2024 deltas per department so the model never miscounts trends.
        by_code: dict[str, dict[int, dict[str, Any]]] = {}
        for r in rows:
            by_code.setdefault(str(r["code"]), {})[int(r["survey_year"])] = r
        deltas_2022_to_2024: list[dict[str, Any]] = []
        for code, yr_map in by_code.items():
            r22 = yr_map.get(2022)
            r24 = yr_map.get(2024)
            if not (r22 and r24):
                continue
            def _diff(k: str) -> float | None:
                v22, v24 = r22.get(k), r24.get(k)
                return round(float(v24) - float(v22), 1) if (v22 is not None and v24 is not None) else None
            deltas_2022_to_2024.append({
                "code": code,
                "name": r24.get("name") or r22.get("name") or code,
                "eei_2022": r22.get("eei_overall"),
                "eei_2024": r24.get("eei_overall"),
                "eei_delta_22_24_pp": _diff("eei_overall"),
                "leaders_2022": r22.get("eei_leaders_lead"),
                "leaders_2024": r24.get("eei_leaders_lead"),
                "leaders_delta_22_24_pp": _diff("eei_leaders_lead"),
                "workload_delta_22_24_pp": _diff("workload_reasonable"),
                "intent_delta_22_24_pp": _diff("intent_to_leave_pct"),
            })
        deltas_2022_to_2024.sort(key=lambda d: (d["eei_delta_22_24_pp"] if d["eei_delta_22_24_pp"] is not None else 999))
        declining_eei = [d["name"] for d in deltas_2022_to_2024 if (d["eei_delta_22_24_pp"] or 0) < 0]
        declining_leaders = [d["name"] for d in deltas_2022_to_2024 if (d["leaders_delta_22_24_pp"] or 0) < 0]

        self._audit(role, "query_fevs_history", {"departments": effective_depts}, "allow", {"rows": len(rows)})
        return {
            "layer": "Layer 1 Pre-Aggregated Cube",
            "rows": rows,
            "deltas_2022_to_2024": deltas_2022_to_2024,
            "departments_declining_eei": declining_eei,
            "departments_declining_leaders_trust": declining_leaders,
            "cells_suppressed": 0,
            "pay_redacted": False,
            "datasets": ["OPM Federal Employee Viewpoint Survey (2022, 2023, 2024 Weighted)"],
            "caveats": get_relevant_caveats(["fevs"], depts),
        }

    def query_ai_tasks(
        self,
        role: AnalyticsRole,
        *,
        major_functions: list[str] | None = None,
        department_codes: list[str] | None = None,
        sub_agency_codes: list[str] | None = None,
        limit: int = 18,
        series: str | None = None,
    ) -> dict[str, Any]:
        """Task-level AI penetration & Automation vs. Augmentation split (Anthropic Economic Index)."""
        where_sql, params, depts = self.resolve_org_filters(
            role, department_codes=department_codes, sub_agency_codes=sub_agency_codes
        )
        if series:
            where_sql += " AND s.occupational_series_code = ?"
            params.append(series.zfill(4))
        if major_functions:
            ph = ", ".join("?" for _ in major_functions)
            where_sql += f" AND s.major_function IN ({ph})"
            params.extend(major_functions)

        sql = f"""
            WITH scoped_series AS (
                SELECT occupational_series_code, MAX(occupational_series) AS series_name,
                       MAX(major_function) AS major_function, SUM(hc_end)::BIGINT AS headcount
                FROM cube_subfunction_skills s
                WHERE {where_sql}
                GROUP BY 1
                HAVING SUM(hc_end) >= 25
            )
            SELECT
                ss.major_function,
                ss.occupational_series_code AS series_code,
                ss.series_name,
                ss.headcount,
                t.task_statement,
                t.task_penetration_pct,
                t.automation_pct,
                t.augmentation_pct
            FROM scoped_series ss
            JOIN occupation_ai_tasks t USING (occupational_series_code)
            WHERE t.task_penetration_pct IS NOT NULL AND t.task_penetration_pct > 0
            ORDER BY t.task_penetration_pct DESC, ss.headcount DESC
            LIMIT {int(limit)}
        """
        with self._connect() as con:
            cur = con.execute(sql, params)
            cols = [d[0] for d in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]

            auto_sql = sql.replace(
                "WHERE t.task_penetration_pct IS NOT NULL AND t.task_penetration_pct > 0\n            ORDER BY t.task_penetration_pct DESC, ss.headcount DESC",
                "WHERE t.automation_pct IS NOT NULL AND t.automation_pct >= 50\n            ORDER BY t.automation_pct DESC, t.task_penetration_pct DESC",
            ).replace(f"LIMIT {int(limit)}", "LIMIT 6")
            cur_auto = con.execute(auto_sql, params)
            auto_rows = [dict(zip(cols, r)) for r in cur_auto.fetchall()]

            aug_sql = sql.replace(
                "WHERE t.task_penetration_pct IS NOT NULL AND t.task_penetration_pct > 0\n            ORDER BY t.task_penetration_pct DESC, ss.headcount DESC",
                "WHERE t.augmentation_pct IS NOT NULL AND t.augmentation_pct >= 50\n            ORDER BY t.augmentation_pct DESC, t.task_penetration_pct DESC",
            ).replace(f"LIMIT {int(limit)}", "LIMIT 6")
            cur_aug = con.execute(aug_sql, params)
            aug_rows = [dict(zip(cols, r)) for r in cur_aug.fetchall()]

        suppressed, _ = apply_disclosure_controls(rows, role, count_key="headcount")
        apply_disclosure_controls(auto_rows, role, count_key="headcount")
        apply_disclosure_controls(aug_rows, role, count_key="headcount")
        self._audit(role, "query_ai_tasks", {"functions": major_functions}, "allow", {"rows": len(rows)})
        return {
            "layer": "Layer 1 Pre-Aggregated Cube",
            "rows": rows,
            "top_automated_tasks": auto_rows,
            "top_augmented_tasks": aug_rows,
            "cells_suppressed": suppressed,
            "pay_redacted": False,
            "datasets": [
                "OPM Federal Workforce Data (Sep 2026)",
                "O*NET 31.1 Task Statements",
                "Anthropic Economic Index (Dec 2026 Task Penetration & Automation/Augmentation)",
            ],
            "caveats": get_relevant_caveats(["opm", "ai"], depts),
        }

    def query_monthly_cut_attrition(
        self,
        role: AnalyticsRole,
        *,
        cut_type: str = "seniority_tier",  # seniority_tier | tenure_band | stem_occupation_type | ai_exposure_tier
        window: str = "13m",
        start_period: str | None = None,
        end_period: str | None = None,
        department_codes: list[str] | None = None,
        sub_agency_codes: list[str] | None = None,
    ) -> dict[str, Any]:
        """Arbitrary time-window attrition, DRP, and hiring rates across any registry monthly cut dimension."""
        if cut_type not in MONTHLY_CUT_COLUMNS:
            cut_type = "seniority_tier"
        base_p, dyn_s, dyn_e, w_label = resolve_window(window, start_period, end_period)
        where_sql, params, depts = self.resolve_org_filters(
            role, department_codes=department_codes, sub_agency_codes=sub_agency_codes
        )
        pay_sql = (
            "ROUND(SUM(CASE WHEN period = ? THEN pay_sum ELSE 0 END) / NULLIF(SUM(CASE WHEN period = ? THEN pay_reported_hc ELSE 0 END), 0), 0) AS avg_annual_pay, "
            "SUM(CASE WHEN period = ? THEN pay_reported_hc ELSE 0 END)::BIGINT AS _paid,"
            if role.can_see_pay
            else ""
        )
        sql = f"""
            WITH agg AS (
                SELECT
                    cut_value AS name,
                    SUM(CASE WHEN period = ? THEN headcount ELSE 0 END)::BIGINT AS hc_start,
                    SUM(CASE WHEN period = ? THEN headcount ELSE 0 END)::BIGINT AS headcount,
                    {pay_sql}
                    SUM(CASE WHEN period BETWEEN ? AND ? THEN hires_total ELSE 0 END)::BIGINT AS hires,
                    SUM(CASE WHEN period BETWEEN ? AND ? THEN seps_total ELSE 0 END)::BIGINT AS separations,
                    SUM(CASE WHEN period BETWEEN ? AND ? THEN seps_core_vol_quit ELSE 0 END)::BIGINT AS core_vol_quits,
                    SUM(CASE WHEN period BETWEEN ? AND ? THEN seps_drp ELSE 0 END)::BIGINT AS drp_exits
                FROM cube_monthly_cuts
                WHERE cut_type = ? AND {where_sql} AND period BETWEEN ? AND ?
                GROUP BY 1
            )
            SELECT
                name, hc_start, headcount,
                ROUND(100.0 * (headcount - hc_start) / NULLIF(hc_start, 0), 1) AS net_change_pct,
                {"avg_annual_pay, _paid," if role.can_see_pay else ""}
                hires, separations, core_vol_quits, drp_exits,
                ROUND(100.0 * hires / NULLIF((hc_start + headcount) / 2.0, 0), 2) AS hiring_rate_pct,
                ROUND(100.0 * core_vol_quits / NULLIF((hc_start + headcount) / 2.0, 0), 2) AS core_vol_attrition_pct,
                ROUND(100.0 * drp_exits / NULLIF((hc_start + headcount) / 2.0, 0), 2) AS drp_takeup_pct,
                ROUND(hires::DOUBLE / NULLIF(separations, 0), 2) AS backfill_ratio
            FROM agg
            WHERE headcount > 0
            ORDER BY headcount DESC
        """
        q_params: list[Any] = [base_p, dyn_e]
        if role.can_see_pay:
            q_params.extend([dyn_e] * 3)
        q_params.extend([dyn_s, dyn_e, dyn_s, dyn_e, dyn_s, dyn_e, dyn_s, dyn_e, cut_type, *params, base_p, dyn_e])

        with self._connect() as con:
            cur = con.execute(sql, q_params)
            cols = [d[0] for d in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]

        unmapped_note = None
        if cut_type == "ai_exposure_tier":
            unmapped_rows = [r for r in rows if str(r.get("name") or "").strip().lower() in ("unmapped", "unspecified", "")]
            if unmapped_rows:
                u_hc = sum(int(r.get("headcount") or 0) for r in unmapped_rows)
                u_seps = sum(int(r.get("separations") or 0) for r in unmapped_rows)
                unmapped_note = (
                    f"Excluded {u_hc:,} active employees and {u_seps:,} separation records whose occupation code "
                    "had no SOC/Anthropic AI exposure mapping (avoiding distorted rate artifacts on unmapped records)."
                )
                rows = [r for r in rows if str(r.get("name") or "").strip().lower() not in ("unmapped", "unspecified", "")]

        suppressed, pay_redacted = apply_disclosure_controls(rows, role, count_key="headcount")
        reconciled = _reconcile_rows(rows, base_p, dyn_e, depts, by_bureau=bool(sub_agency_codes))
        _add_flow_columns(rows)
        suppressed += suppress_measures(rows, _PEOPLE_BEHIND)
        self._audit(role, "query_monthly_cut_attrition", {"cut_type": cut_type, "window": window}, "allow", {"rows": len(rows), "suppressed": suppressed})
        out = {
            "layer": "Layer 1 Pre-Aggregated Cube",
            "cut_type": cut_type,
            "window_label": w_label,
            **period_fields(base_p, dyn_s, dyn_e),
            **reconciled,
            **_extremes(rows),
            "rows": rows,
            "cells_suppressed": suppressed,
            "pay_redacted": pay_redacted,
            "datasets": ["OPM Federal Workforce Data (Aug 2025 – Sep 2026)", "Anthropic Economic Index (Dec 2026)"],
            "caveats": _headcount_caveats(get_relevant_caveats(["opm", "drp", "ai"], depts), reconciled, base_p, dyn_e, depts),
        }
        if unmapped_note:
            out["unmapped_note"] = unmapped_note
        return out

    def query_bureau_scatter(
        self,
        role: AnalyticsRole,
        *,
        x_metric: str = "eei_leaders_lead",
        y_metric: str = "core_vol_attrition_pct",
        department_codes: list[str] | None = None,
    ) -> dict[str, Any]:
        """Cross-bureau scatter dataset (86 matched bureaus) with OLS trendline & correlation."""
        where_sql, params, depts = self.resolve_org_filters(role, department_codes=department_codes)
        x_allowed = {
            "eei_leaders_lead": ("f.eei_leaders_lead", "2024 Senior Leadership Trust (% Positive)"),
            "eei_supervisors": ("f.eei_supervisors", "2024 Supervisor Effectiveness (% Positive)"),
            "eei_overall": ("f.eei_overall", "2024 Employee Engagement Index (% Positive)"),
            "workload_reasonable": ("f.workload_reasonable", "2024 Reasonable Workload (% Positive)"),
            "pay_satisfaction": ("f.pay_satisfaction", "2024 Pay Satisfaction (% Positive)"),
            "intent_to_leave_pct": ("f.intent_to_leave_pct", "2024 Stated Intent to Leave (%)"),
            "ai_exposure_pct": ("ROUND(ARG_MIN(100.0 * o.ai_exposure_sum / NULLIF(o.ai_exposure_n, 0), o.period), 1)", "Observed AI Task Exposure (%)"),
            "span_of_control": ("ROUND(ARG_MIN(o.span_of_control, o.period), 2)", "Manager Span of Control (ICs/Manager)"),
        }
        y_allowed = {
            "total_sep_pct": ("ROUND(100.0 * SUM(o.seps_total) / NULLIF(AVG(o.headcount), 0), 2)", "Total Separation Rate (%)"),
            "core_vol_attrition_pct": ("ROUND(100.0 * SUM(CASE WHEN o.period BETWEEN '202509' AND '202609' THEN o.seps_core_vol_quit ELSE 0 END) / NULLIF(AVG(o.headcount), 0), 2)", "2025–2026 Core Voluntary Attrition (%)"),
            "drp_takeup_pct": ("ROUND(100.0 * SUM(CASE WHEN o.period BETWEEN '202509' AND '202609' THEN o.seps_drp ELSE 0 END) / NULLIF(AVG(o.headcount), 0), 2)", "2025–2026 Deferred Resignation Rate (%)"),
            "net_change_pct": ("ROUND(100.0 * (MAX(CASE WHEN o.period='202609' THEN o.headcount END) - MAX(CASE WHEN o.period='202508' THEN o.headcount END)) / NULLIF(MAX(CASE WHEN o.period='202508' THEN o.headcount END), 0), 1)", "14-Month Net Headcount Change (%)"),
        }
        for metric, col in (("retirement_risk_pct", "retirement_risk_hc"), ("permanent_pct", "permanent_hc"),
                            ("senior_band_pct", "senior_band_hc"), ("stem_pct", "stem_hc")):
            x_allowed[metric] = (f"ARG_MIN(100.0 * o.{col} / NULLIF(o.headcount, 0), o.period)", metric.replace("_", " "))
        for metric in ("eei_intrinsic_work", "innovation_climate", "learning_development", "global_satisfaction",
                       "performance_confidence", "autonomy", "work_life_support", "org_recommend",
                       "eei_delta_22_24", "leaders_delta_22_24", "workload_delta_22_24", "intent_delta_22_24"):
            x_allowed[metric] = (f"MAX(f.{metric})", metric.replace("_", " "))
        if x_metric not in x_allowed or y_metric not in y_allowed:
            raise ValueError("Unsupported scatter metric")
        x_expr, x_label = x_allowed[x_metric]
        y_expr, y_label = y_allowed.get(y_metric, y_allowed["core_vol_attrition_pct"])

        sql = f"""
            SELECT
                o.sub_agency_code AS code,
                ARG_MAX(o.sub_agency, o.period) AS name,
                o.department_code,
                ROUND(AVG(o.headcount), 0)::BIGINT AS headcount,
                {x_expr} AS x_val,
                {y_expr} AS y_val
            FROM cube_monthly_org o
            JOIN fevs_subagency f USING (sub_agency_code)
            WHERE {where_sql.replace('sub_agency_code', 'o.sub_agency_code').replace('department_code', 'o.department_code')}
              AND f.fevs_match_level = 'sub_agency'
              AND f.fevs_respondents >= 30
            GROUP BY o.sub_agency_code, o.department_code,
                     f.eei_leaders_lead, f.eei_supervisors, f.eei_overall,
                     f.workload_reasonable, f.pay_satisfaction, f.intent_to_leave_pct
            HAVING AVG(o.headcount) >= 100
        """
        with self._connect() as con:
            cur = con.execute(sql, params)
            cols = [d[0] for d in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]

        pts = [r for r in rows if r["x_val"] is not None and r["y_val"] is not None]
        trendline = None
        if len(pts) >= 5:
            import numpy as np
            pts.sort(key=lambda r: str(r["code"]))  # one order, so the resampled range matches the factor model's
            xs = np.array([float(r["x_val"]) for r in pts])
            ys = np.array([float(r["y_val"]) for r in pts])
            if np.std(xs) > 1e-6 and np.std(ys) > 1e-6:
                slope, intercept = np.polyfit(xs, ys, 1)
                r_val = float(np.corrcoef(xs, ys)[0, 1])
                enough = len(pts) >= MIN_UNITS_FOR_MODEL
                _, r_low, r_high = correlation_with_range(xs, ys) if enough else (0.0, -1.0, 1.0)
                clear = r_low > 0 or r_high < 0
                trendline = {
                    "slope": round(float(slope), 4), "intercept": round(float(intercept), 4), "r": round(r_val, 3),
                    "r_95_low": round(r_low, 2), "r_95_high": round(r_high, 2),
                    "reading": f"Only {len(pts)} bureaus are in scope, too few to show a relationship either way." if not enough else (
                        f"r = {r_val:+.2f}, 95% range {r_low:+.2f} to {r_high:+.2f}. "
                        + (f"The two tend to move {'together' if r_val > 0 else 'in opposite directions'} across bureaus. A straight line fits "
                           f"{100 * r_val**2:.0f}% of the variation. This is one pair out of many that could be checked, and it does not show a cause."
                           if clear else "The range includes zero, so this does not show a relationship.")),
                }
                for r in pts:
                    pred = float(slope) * float(r["x_val"]) + float(intercept)
                    r["residual_pp"] = round(float(r["y_val"]) - pred, 2)

        pts.sort(key=lambda r: (-float(r["y_val"]), -int(r.get("headcount") or 0), str(r.get("code") or "")))
        top_y_outliers = [
            {
                "code": r["code"],
                "name": r["name"],
                "department_code": r["department_code"],
                "headcount": r["headcount"],
                "x_val": r["x_val"],
                "y_val": r["y_val"],
                **({"residual_pp": r["residual_pp"]} if "residual_pp" in r else {}),
            }
            for r in pts[:5]
        ]
        top_residual_outliers = sorted(
            [r for r in pts if "residual_pp" in r],
            key=lambda r: -float(r["residual_pp"]),
        )[:5]

        self._audit(role, "query_bureau_scatter", {"x": x_metric, "y": y_metric}, "allow", {"rows": len(pts)})
        return {
            "layer": "Layer 3 Bureau Scatter",
            "x_label": x_label,
            "y_label": y_label,
            "rows": pts,
            "top_y_outliers": top_y_outliers,
            "top_residual_outliers": [
                {"code": r["code"], "name": r["name"], "x_val": r["x_val"], "y_val": r["y_val"], "residual_pp": r["residual_pp"]}
                for r in top_residual_outliers
            ],
            "trendline": trendline,
            "unit_note": UNIT_NOTE,
            "cells_suppressed": 0,
            "pay_redacted": False,
            "datasets": ["OPM FEVS 2024", "OPM Federal Workforce Data (Aug 2025 – Sep 2026)", "Anthropic Economic Index (Dec 2026)"],
            "caveats": get_relevant_caveats(["opm", "fevs", "ai"], depts),
        }

    def run_bureau_diagnostic(
        self,
        role: AnalyticsRole,
        sub_agency_code: str,
        *,
        outcome: str = "core_voluntary_attrition_rate",
        quarter: str = "full_window",
    ) -> dict[str, Any]:
        """One bureau against the average, and against the model where the model earns an expectation."""
        from .drivers import diagnose_bureau
        with self._connect() as con:
            s2d = self._sub_to_dept(con)
            try:
                check_org_scope(role, sub_agency_codes=[sub_agency_code], sub_to_dept=s2d)
            except AnalyticsAccessDenied as exc:
                self._audit(role, "run_bureau_diagnostic", {"sub_agency_code": sub_agency_code}, "deny", reason=str(exc))
                raise
            res = diagnose_bureau(con, sub_agency_code, outcome=outcome, quarter=quarter)
        self._audit(role, "run_bureau_diagnostic", {"sub_agency_code": sub_agency_code, "outcome": outcome}, "allow", {"rows": 1})
        return {
            "layer": "Layer 3 Bureau Outlier Diagnostic",
            **res,
            "actual_rate_pct": res.get("actual_pct"),
            "in_sample_fitted_expected_pct": res.get("predicted_pct"),
            "leave_one_out_held_out_expected_pct": res.get("loo_predicted_pct"),
            "leave_one_out_residual_pp": res.get("loo_residual_pp"),
            "enterprise_average_benchmark_pct": res.get("benchmark_pct"),
            "datasets": ["OPM FEVS 2022–2024", "OPM Federal Workforce Data (Aug 2025 – Sep 2026)", "O*NET 31.1", "Anthropic Economic Index (Dec 2026)"],
            "caveats": get_relevant_caveats(["opm", "fevs", "ai", "driver", "diagnos"]),
        }

    def run_threshold_analysis(
        self,
        role: AnalyticsRole,
        *,
        predictor: str = "workload_reasonable",
        outcome: str = "core_voluntary_attrition_rate",
        quarter: str = "full_window",
    ) -> dict[str, Any]:
        """Outcome across headcount-balanced quartiles, with a test of whether they differ by more than chance."""
        if role.scope_value:
            reason = "Cross-bureau threshold analysis requires enterprise scope."
            self._audit(role, "run_threshold_analysis", {}, "deny", reason=reason)
            raise AnalyticsAccessDenied(reason)
        from .drivers import compute_threshold_curve
        with self._connect() as con:
            res = compute_threshold_curve(con, predictor=predictor, outcome=outcome, quarter=quarter)
        for b in res.get("bins", []):
            # The model once gave a bin's mean as its upper edge. The edges are what an answer needs.
            b.pop("predictor_mean", None)
            b["range"] = f"{b['predictor_min']:g} to {b['predictor_max']:g}"
        self._audit(role, "run_threshold_analysis", {"predictor": predictor, "outcome": outcome}, "allow", {"rows": len(res.get("bins", []))})
        return {
            "layer": "Layer 3 Quartile Comparison",
            **res,
            "datasets": ["OPM FEVS 2024", "OPM Federal Workforce Data (Aug 2025 – Sep 2026)", "Anthropic Economic Index (Dec 2026)"],
            "caveats": get_relevant_caveats(["opm", "fevs", "ai", "driver", "diagnos"]),
        }

    def lookup_semantic(self, query: str) -> dict[str, Any]:
        return {
            "layer": "Layer 3 Semantic Catalog",
            "matches": lookup_metric(query),
            "catalog": get_catalog_payload(),
        }

    def query_workforce_cut(
        self, role: AnalyticsRole, *, dimension: str, include_attrition: bool = False,
        window: str = "13m", department_codes: list[str] | None = None,
        sub_agency_codes: list[str] | None = None, limit: int = 80,
    ) -> dict[str, Any]:
        field = CUT_FIELDS[dimension]
        org = dict(department_codes=department_codes, sub_agency_codes=sub_agency_codes)
        if field in MONTHLY_CUT_COLUMNS and (include_attrition or field == "ai_exposure_tier"):
            return self.query_monthly_cut_attrition(role, cut_type=field, window=window, **org)
        if not include_attrition and dimension not in ("state", "series"):
            return self.query_snapshot_cut(role, dimension=field, limit=limit, **org)
        where, params, depts = self.resolve_org_filters(role, **org)
        return self._endpoint_cut(role, dimension, where, params, depts, limit, None,
                                  resolve_window(window) if include_attrition else None)

    def query_engineers(self, role: AnalyticsRole, *, department_codes: list[str] | None = None, sub_agency_codes: list[str] | None = None) -> dict[str, Any]:
        """Engineers by job title in the newest month, and everyone in engineering jobs, technicians and trainees included."""
        where, params, depts = self.resolve_org_filters(role, department_codes=department_codes, sub_agency_codes=sub_agency_codes)
        sql = f"""SELECT sum(cnt) FILTER (WHERE major_function = 'Engineering & Architecture' AND stem_occupation_type = 'ENGINEERING OCCUPATIONS' AND occupational_series NOT ILIKE '%ARCHITECTURE%')::BIGINT AS engineers,
            sum(cnt) FILTER (WHERE major_function = 'Engineering & Architecture')::BIGINT AS engineering_jobs, sum(cnt)::BIGINT AS headcount, max(department) AS department, max(sub_agency) AS sub_agency
            FROM employment_latest WHERE {where}"""
        with self._connect() as con:
            cur = con.execute(sql, params)
            row = dict(zip([d[0] for d in cur.description], cur.fetchone()))
        counts = [row["engineers"] or 0, (row["engineering_jobs"] or 0) - (row["engineers"] or 0), (row["headcount"] or 0) - (row["engineers"] or 0)]
        small = any(0 < n < 5 for n in counts)
        if small:
            row.update(engineers=None, engineering_jobs=None)
        self._audit(role, "query_engineers", {"departments": department_codes, "sub_agencies": sub_agency_codes}, "allow", {"rows": 1, "suppressed": int(small)})
        return {"layer": "Layer 1 Snapshot and Event Aggregates", "rows": [row], "sql_executed": sql, "cells_suppressed": int(small), "pay_redacted": False, "window_label": "September 2026",
                "datasets": ["OPM Federal Workforce Data (Sep 2026)"], "caveats": get_relevant_caveats(["opm"], depts)}

    def _endpoint_cut(
        self, role, dimension, where, params, depts, limit, functions, periods,
        include_pay=True, sort_by="headcount", *, sort_order=None, positive_only=False, min_headcount=None,
    ):
        """Aggregate each fact independently. Joining raw events to snapshots would multiply counts."""
        field = CUT_FIELDS[dimension]
        if functions:
            where += " AND major_function IN (" + ", ".join("?" for _ in functions) + ")"
            params.extend(functions)
        if periods and periods[:3] != ("202508", "202509", "202609"):
            raise ValueError("Only the full 13m window has both headcount endpoints for this cut. "
                             "Use governed SQL for event counts alone or ask for a 13m rate.")
        if periods and dimension == "bargaining_unit":
            raise ValueError("Events lack bargaining unit. Only snapshot headcounts are available.")
        label = "MAX(occupational_series)" if dimension == "series" else field
        pay = include_pay and role.can_see_pay
        pay_expr = "ROUND(SUM(annual_pay * cnt) / NULLIF(SUM(cnt) FILTER (annual_pay IS NOT NULL), 0), 0)" if pay else "NULL"
        paid_expr = "(SUM(cnt) FILTER (annual_pay IS NOT NULL))::BIGINT" if pay else "NULL"
        ai_select = ""
        ai_join = ""
        if dimension == "series":
            ai_select = ", ROUND(100.0 * oe.observed_ai_exposure, 1) AS ai_exposure_pct, oe.job_zone AS role_complexity_jz"
            ai_join = (
                "LEFT JOIN (SELECT occupational_series_code, MAX(observed_ai_exposure) AS observed_ai_exposure, "
                "MAX(job_zone) AS job_zone FROM occupation_enrichment GROUP BY 1) oe ON active.code = oe.occupational_series_code"
            )
        events_on = ""
        metrics = ""
        if periods:
            events_on = f"""
                LEFT JOIN (SELECT {field} AS code, SUM(cnt)::BIGINT AS hires
                           FROM accessions WHERE {where} GROUP BY 1) h ON active.code = h.code
                LEFT JOIN (SELECT {field} AS code, SUM(cnt)::BIGINT AS separations,
                    SUM(cnt) FILTER (separation_bucket='Core Voluntary Quit')::BIGINT AS core_vol_quits,
                    SUM(cnt) FILTER (separation_bucket='Deferred Resignation (DRP)')::BIGINT AS drp_exits
                    FROM separations WHERE {where} GROUP BY 1) s ON active.code = s.code
            """
            metrics = """
                , COALESCE(h.hires,0) AS hires, COALESCE(s.separations,0) AS separations,
                COALESCE(s.core_vol_quits,0) AS core_vol_quits, COALESCE(s.drp_exits,0) AS drp_exits,
                ROUND(200.0 * COALESCE(s.core_vol_quits,0) / NULLIF(active.headcount+b.hc_start,0),2) AS core_vol_attrition_pct,
                ROUND(200.0 * COALESCE(s.drp_exits,0) / NULLIF(active.headcount+b.hc_start,0),2) AS drp_takeup_pct,
                ROUND(200.0 * COALESCE(s.separations,0) / NULLIF(active.headcount+b.hc_start,0),2) AS total_sep_rate_pct,
                ROUND(200.0 * COALESCE(h.hires,0) / NULLIF(active.headcount+b.hc_start,0),2) AS hiring_rate_pct,
                ROUND(COALESCE(h.hires,0)::DOUBLE / NULLIF(s.separations,0),2) AS backfill_ratio
            """
        valid_sorts = {"headcount", "net_change", "net_change_pct", "hires", "separations", "core_vol_quits", "drp_exits", "core_vol_attrition_pct", "drp_takeup_pct",
                       "total_sep_rate_pct", "hiring_rate_pct", "backfill_ratio"}
        if dimension == "series":
            valid_sorts.add("ai_exposure_pct")
        if pay:
            valid_sorts.add("avg_annual_pay")
        if sort_by not in valid_sorts:
            # It used to sort by size and say nothing, so "the occupations nearest retirement" was a list of the biggest ones.
            raise ValueError(f"Groups by {dimension} can't be ranked by {sort_by}. Rank by one of: {', '.join(sorted(valid_sorts))}.")
        order = "(headcount - hc_start)" if sort_by == "net_change" else sort_by
        if sort_order and sort_order.lower() in ("asc", "desc"):
            sort_dir = sort_order.upper()
        elif positive_only and sort_by in ("net_change", "net_change_pct"):
            sort_dir = "DESC"
        else:
            sort_dir = "ASC" if sort_by in ("net_change", "net_change_pct") else "DESC"
        post_conds: list[str] = []
        if positive_only:
            post_conds.append("headcount > COALESCE(hc_start, 0) AND COALESCE(hc_start, 0) >= 25 AND headcount >= 5")
        elif min_headcount is not None:
            post_conds.append(f"headcount >= {max(5, int(min_headcount))}")
        elif order != "headcount":
            post_conds.append("headcount >= 5")
        post_where = f" WHERE {' AND '.join(post_conds)}" if post_conds else ""
        sql = f"""
            WITH active AS (
                SELECT {field} AS code, {label} AS name, SUM(cnt)::BIGINT AS headcount,
                       {pay_expr} AS avg_annual_pay, {paid_expr} AS _paid
                FROM employment_latest WHERE {where} GROUP BY 1
            ),
            joined AS (
                SELECT active.code, active.name, COALESCE(b.hc_start, 0) AS hc_start, active.headcount, active.avg_annual_pay, active._paid,
                       ROUND(100.0 * active.headcount / SUM(active.headcount) OVER (),1) AS share_pct,
                       ROUND(100.0 * (active.headcount - b.hc_start) / NULLIF(b.hc_start,0),1) AS net_change_pct
                       {ai_select}
                       {metrics}
                FROM active
                LEFT JOIN (SELECT {field} AS code, SUM(cnt)::BIGINT AS hc_start
                           FROM employment_start WHERE {where} GROUP BY 1) b ON active.code = b.code
                {ai_join}
                {events_on}
            )
            SELECT * FROM joined{post_where}
            ORDER BY {order} {sort_dir} NULLS LAST, headcount DESC, code
        """
        with self._connect() as con:
            cur = con.execute(sql, params * (4 if periods else 2))
            columns = [d[0] for d in cur.description]
            rows = [dict(zip(columns, row)) for row in cur.fetchall()]
        suppressed, redacted = apply_disclosure_controls(rows, role, count_key="headcount")
        reconciled = _reconcile_rows(rows, periods[0], periods[2], depts) if periods else {}
        _add_flow_columns(rows)
        suppress_measures(rows, _PEOPLE_BEHIND)
        # "The most" is over every group, not over the ones that fit in the list. It was read off the short list before.
        ranked = {**_extremes(rows), "ranked_over": f"all {len(rows)} groups"}
        rows = ([r for r in rows if r.get(sort_by) is not None] + [r for r in rows if r.get(sort_by) is None])[:int(limit)]
        suppressed = sum(1 for r in rows if r.get("suppressed") or any(k in r and r[k] is None for k in _PEOPLE_BEHIND))
        self._audit(role, "endpoint_cut", {"dimension": dimension}, "allow",
                    {"rows": len(rows), "suppressed": suppressed, "pay_redacted": redacted})
        caveats = _headcount_caveats(get_relevant_caveats(["opm"] + (["ai"] if dimension == "series" else []), depts),
                                     reconciled, "202508", "202609", depts)
        if dimension == "state":
            caveats.append("OPM withholds many duty states. Reported state totals are incomplete.")
        return {"layer": "Layer 1 Snapshot and Event Aggregates", "rows": rows, **reconciled, **ranked,
                **(period_fields(*periods[:3]) if periods else {}),
                "window_label": periods[3] if periods else "September 2026", "dimension": dimension,
                "group_by": dimension, "cells_suppressed": suppressed, "pay_redacted": redacted,
                "datasets": ["OPM Federal Workforce Data (Aug 2025 – Sep 2026)"] + (["O*NET 31.1", "Anthropic Economic Index (Dec 2026)"] if dimension == "series" else []),
                "caveats": caveats}
