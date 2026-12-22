"""Read-only DuckDB repository with deterministic scope enforcement.

Every query executed through this repository injects the caller's organization
scope as a bound SQL parameter before any user-supplied filter is applied.
Column names come strictly from whitelisted constants in `domain.py`.
"""
from __future__ import annotations

import statistics
from pathlib import Path
from typing import Any

import duckdb

from .config import Settings
from .domain import (
    DIMENSIONS,
    MAX_FILTER_VALUES,
    MAX_GROUP_BY,
    MAX_VALUE_LEN,
    MIN_CELL,
    PERIOD_RE,
    SEPARATION_DIMENSIONS,
    SUPERVISORY_SQL_LIST,
    SUPPRESSED_NOTE,
    AccessDenied,
    DimensionSpec,
    Principal,
    column_alias,
)
from .privacy import redact_fields, suppress_scalar, suppress_small_cells
from .rbac import is_agency_in_scope, is_sub_agency_in_scope, require_pay_access


# A group can be large while OPM reports pay for only a few of its people.
MEDIAN_PAY_SQL = f"case when count(annual_pay) >= {MIN_CELL} then median(annual_pay)::integer end"


class WorkforceRepository:
    """Scoped, read-only analytical query layer over the loaded OPM DuckDB."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        path = Path(db_path) if db_path is not None else Settings.from_env().db_path
        if not path.exists():
            raise FileNotFoundError(f"{path} not found. Run `make data` first.")
        self.db_path = path
        self.con = duckdb.connect(str(path), read_only=True)
        self.periods: list[str] = [
            r[0]
            for r in self.con.execute("select distinct period from employment order by 1").fetchall()
        ]
        self.dyn_periods: list[str] = [
            r[0]
            for r in self.con.execute("select distinct period from separations order by 1").fetchall()
        ]
        self.orgs: list[tuple[str, str, str, str]] = self.con.execute(
            "select agency_code, agency, sub_agency_code, sub_agency from orgs"
        ).fetchall()
        self.sub_to_agency: dict[str, str] = {r[2]: r[0] for r in self.orgs}
        self.sub_names: dict[str, str] = {r[2]: r[3] for r in self.orgs}

    # ------------------------------------------------------------------ org metadata & validation
    def has_sub_agency(self, code: str) -> bool:
        return code in self.sub_to_agency

    def sub_agency_name(self, code: str) -> str:
        return self.sub_names[code]

    def agency_for_sub_agency(self, code: str) -> str:
        return self.sub_to_agency[code]

    def sub_in_scope(self, principal: Principal, sub_code: str) -> bool:
        return is_sub_agency_in_scope(principal, sub_code, self.sub_to_agency)

    def resolve_period(self, as_of: str | None, valid_periods: list[str] | None = None) -> str:
        periods = valid_periods or self.periods
        if as_of is None:
            return periods[-1]
        if not isinstance(as_of, str) or not PERIOD_RE.match(as_of):
            raise ValueError("as_of must be YYYYMM")
        if as_of not in periods:
            raise ValueError(f"as_of {as_of} not loaded; available {periods[0]}..{periods[-1]}")
        return as_of

    # ------------------------------------------------------------------ parameterized SQL helpers
    def _query(self, sql: str, params: list[Any]) -> list[dict[str, Any]]:
        cur = self.con.cursor()
        res = cur.execute(sql, params)
        cols = [d[0] for d in res.description]
        return [dict(zip(cols, row)) for row in res.fetchall()]

    @staticmethod
    def _allowed_dimensions(allow_separation: bool) -> dict[str, DimensionSpec]:
        return {**DIMENSIONS, **SEPARATION_DIMENSIONS} if allow_separation else DIMENSIONS

    def _build_where(
        self,
        principal: Principal,
        filters: dict[str, Any] | None,
        *,
        allow_separation: bool = False,
        skip_separation: bool = False,
    ) -> tuple[str, list[Any]]:
        """Build parameterized WHERE SQL. Caller org scope is always first."""
        clauses = [f"{principal.scope_column} = ?"]
        params: list[Any] = [principal.scope_value]
        if filters is None:
            return " and ".join(clauses), params
        if not isinstance(filters, dict):
            raise ValueError("filters must be an object of {dimension: value or [values]}")

        dims = self._allowed_dimensions(allow_separation or skip_separation)
        for key, raw in filters.items():
            if key not in dims:
                raise ValueError(f"unknown filter '{key}'. Allowed: {sorted(dims)}")
            values = raw if isinstance(raw, list) else [raw]
            if not values or len(values) > MAX_FILTER_VALUES:
                raise ValueError(f"filter '{key}' needs 1..{MAX_FILTER_VALUES} values")
            for val in values:
                if not isinstance(val, str) or len(val) > MAX_VALUE_LEN:
                    raise ValueError(
                        f"filter '{key}' values must be strings up to {MAX_VALUE_LEN} chars"
                    )
            if key == "sub_agency":
                denied = [v for v in values if not is_sub_agency_in_scope(principal, v, self.sub_to_agency)]
                if denied:
                    raise AccessDenied(
                        f"sub_agency {denied} is outside caller scope "
                        f"{principal.scope_column}={principal.scope_value}"
                    )
            if key == "agency":
                denied = [v for v in values if not is_agency_in_scope(principal, v, self.sub_to_agency)]
                if denied:
                    raise AccessDenied(
                        f"agency {denied} is outside caller scope "
                        f"{principal.scope_column}={principal.scope_value}"
                    )
            if skip_separation and key in SEPARATION_DIMENSIONS:
                continue
            placeholders = ", ".join("?" for _ in values)
            clauses.append(f"{dims[key].filter_expr} in ({placeholders})")
            params.extend(values)
        return " and ".join(clauses), params

    def _resolve_group_by(
        self, group_by: list[str] | str | None, *, allow_separation: bool = False
    ) -> list[str]:
        if group_by is None:
            return []
        if isinstance(group_by, str):
            group_by = [group_by]
        if not isinstance(group_by, list) or len(group_by) > MAX_GROUP_BY:
            raise ValueError(f"group_by takes up to {MAX_GROUP_BY} dimensions")
        dims = self._allowed_dimensions(allow_separation)
        exprs: list[str] = []
        for dim in group_by:
            if dim not in dims:
                raise ValueError(f"unknown dimension '{dim}'. Allowed: {sorted(dims)}")
            exprs.extend(dims[dim].select_exprs)
        return exprs

    @staticmethod
    def _select_group_sql(exprs: list[str]) -> str:
        return "".join(f"{expr} as {column_alias(expr)}, " for expr in exprs)

    # ------------------------------------------------------------------ analytics queries
    def list_org_units(self, principal: Principal) -> dict[str, Any]:
        rows = [
            {
                "agency_code": agency_code,
                "agency": agency,
                "sub_agency_code": sub_code,
                "sub_agency": sub_name,
            }
            for agency_code, agency, sub_code, sub_name in sorted(self.orgs)
            if self.sub_in_scope(principal, sub_code)
        ]
        return {"rows": rows, "suppressed_cells": 0, "redacted_fields": [], "notes": []}

    def headcount(
        self,
        principal: Principal,
        *,
        group_by: list[str] | str | None = None,
        filters: dict[str, Any] | None = None,
        as_of: str | None = None,
        include_pay: bool = False,
    ) -> dict[str, Any]:
        period = self.resolve_period(as_of)
        gexprs = self._resolve_group_by(group_by)
        where, params = self._build_where(principal, filters)

        pay_sql = f", {MEDIAN_PAY_SQL} as median_annual_pay" if (include_pay and principal.role.can_see_pay) else ""
        group_sql = f"group by {', '.join(column_alias(e) for e in gexprs)} " if gexprs else ""
        sql = (
            f"select {self._select_group_sql(gexprs)}sum(cnt)::integer as headcount{pay_sql} "
            f"from employment where period = ? and {where} "
            f"{group_sql}order by headcount desc"
        )
        rows = self._query(sql, [period, *params])

        redacted: list[str] = []
        if include_pay and not principal.role.can_see_pay:
            redacted = redact_fields(rows, ("median_annual_pay",))

        n_sup = suppress_small_cells(rows, "headcount", ("median_annual_pay",))
        return {
            "as_of": period,
            "rows": rows,
            "suppressed_cells": n_sup,
            "redacted_fields": redacted,
            "notes": [SUPPRESSED_NOTE],
        }

    def pay_summary(
        self,
        principal: Principal,
        *,
        group_by: list[str] | str | None = None,
        filters: dict[str, Any] | None = None,
        as_of: str | None = None,
    ) -> dict[str, Any]:
        require_pay_access(principal)
        period = self.resolve_period(as_of)
        gexprs = self._resolve_group_by(group_by)
        where, params = self._build_where(principal, filters)

        group_sql = f"group by {', '.join(column_alias(e) for e in gexprs)} " if gexprs else ""
        sql = (
            f"select {self._select_group_sql(gexprs)}"
            "count(annual_pay)::integer as n_with_pay, "
            "quantile_cont(annual_pay, 0.25)::integer as p25, "
            "median(annual_pay)::integer as median, "
            "quantile_cont(annual_pay, 0.75)::integer as p75, "
            "avg(annual_pay)::integer as mean, "
            "count(*) filter (where pay_redacted_by_opm)::integer as n_pay_redacted_by_opm "
            f"from employment where period = ? and {where} "
            f"{group_sql}order by n_with_pay desc"
        )
        rows = self._query(sql, [period, *params])
        n_sup = suppress_small_cells(
            rows, "n_with_pay", ("p25", "median", "p75", "mean", "n_pay_redacted_by_opm")
        )
        for row in rows:
            redacted_n = row.get("n_pay_redacted_by_opm")
            if redacted_n is not None and 0 < redacted_n < MIN_CELL:
                row["n_pay_redacted_by_opm"] = None
                n_sup += 1
        return {
            "as_of": period,
            "rows": rows,
            "suppressed_cells": n_sup,
            "redacted_fields": [],
            "notes": [
                SUPPRESSED_NOTE,
                "annualized adjusted basic pay (base + locality), USD",
                "OPM itself redacts pay for some sensitive records; those are excluded and counted",
            ],
        }

    def attrition(
        self,
        principal: Principal,
        *,
        group_by: str | list[str] | None = None,
        filters: dict[str, Any] | None = None,
        start: str | None = None,
        end: str | None = None,
    ) -> dict[str, Any]:
        start_p = self.resolve_period(start or self.dyn_periods[0], self.dyn_periods)
        end_p = self.resolve_period(end or self.dyn_periods[-1], self.dyn_periods)
        if start_p > end_p:
            raise ValueError("start must be <= end")
        if isinstance(group_by, list):
            if len(group_by) > 1:
                raise ValueError("attrition takes at most one group_by dimension")
            group_by = group_by[0] if group_by else None

        sep_only = group_by in SEPARATION_DIMENSIONS
        gexprs = self._resolve_group_by(group_by, allow_separation=True)
        g_sel = self._select_group_sql(gexprs)
        g_names = [column_alias(e) for e in gexprs]
        g_by = "".join(f", {name}" for name in g_names)

        w_sep, p_sep = self._build_where(principal, filters, allow_separation=True)
        w_emp, p_emp = self._build_where(principal, filters, skip_separation=True)

        months = [m for m in self.dyn_periods if start_p <= m <= end_p]
        prev_month = {m: self.periods[self.periods.index(m) - 1] for m in months}

        seps = self._query(
            f"select period, {g_sel}sum(cnt)::integer as n from separations "
            f"where period between ? and ? and {w_sep} group by period{g_by}",
            [start_p, end_p, *p_sep],
        )
        accs = (
            []
            if sep_only
            else self._query(
                f"select period, {g_sel}sum(cnt)::integer as n from accessions "
                f"where period between ? and ? and {w_emp} group by period{g_by}",
                [start_p, end_p, *p_emp],
            )
        )
        base_sel = "" if sep_only else g_sel
        base_by = "" if sep_only else g_by
        month_placeholders = ", ".join("?" for _ in months)
        bases = self._query(
            f"select period, {base_sel}sum(cnt)::integer as n from employment "
            f"where period in ({month_placeholders}) and {w_emp} group by period{base_by}",
            [*[prev_month[m] for m in months], *p_emp],
        )

        def row_key(row: dict[str, Any], names: list[str]) -> tuple[Any, ...]:
            return tuple(row[n] for n in names)

        sep_ix = {(r["period"], *row_key(r, g_names)): r["n"] for r in seps}
        acc_ix = {(r["period"], *row_key(r, g_names)): r["n"] for r in accs}
        base_names = [] if sep_only else g_names
        base_ix = {(r["period"], *row_key(r, base_names)): r["n"] for r in bases}

        all_groups = sorted(
            {k[1:] for k in sep_ix}
            | {k[1:] for k in acc_ix}
            | ({k[1:] for k in base_ix} if not sep_only else set()),
            key=lambda tup: tuple(str(x) for x in tup),
        )
        if not g_names:
            all_groups = [()]

        monthly: list[dict[str, Any]] = []
        summary: list[dict[str, Any]] = []
        for grp in all_groups:
            gdict = dict(zip(g_names, grp))
            total_seps = 0
            starting_counts: list[int] = []
            for m in months:
                s = sep_ix.get((m, *grp), 0)
                a = None if sep_only else acc_ix.get((m, *grp), 0)
                b = base_ix.get((prev_month[m], *(() if sep_only else grp)), 0)
                total_seps += s
                starting_counts.append(b)
                monthly.append(
                    {
                        **gdict,
                        "month": m,
                        "start_headcount": b,
                        "separations": s,
                        "accessions": a,
                        "separation_rate_pct": round(100 * s / b, 2) if b else None,
                    }
                )
            mean_base = statistics.mean(starting_counts) if starting_counts else 0
            summary.append(
                {
                    **gdict,
                    "months": len(months),
                    "separations": total_seps,
                    "mean_start_headcount": round(mean_base),
                    "separation_rate_pct": round(100 * total_seps / mean_base, 2) if mean_base else None,
                }
            )

        n_sup = 0
        for m in months:
            rows_m = [r for r in monthly if r["month"] == m]
            n_sup += suppress_small_cells(rows_m, "separations", ("separation_rate_pct",))
            n_sup += suppress_small_cells([r for r in rows_m if r["accessions"] is not None], "accessions")
            n_sup += suppress_small_cells(rows_m, "start_headcount", ("separation_rate_pct",))
        n_sup += suppress_small_cells(summary, "separations", ("separation_rate_pct",))
        n_sup += suppress_small_cells(summary, "mean_start_headcount", ("separation_rate_pct",))

        notes = [
            SUPPRESSED_NOTE,
            "monthly rate = separations in month / headcount at end of prior month",
            "summary rate = total separations in window / mean starting headcount",
        ]
        if sep_only:
            notes.append(f"grouped by {group_by}: rates use the total headcount as denominator")
        return {
            "window": [start_p, end_p],
            "summary": summary,
            "monthly": monthly,
            "suppressed_cells": n_sup,
            "redacted_fields": [],
            "notes": notes,
            "rows": summary,
        }

    def occupation_mix(
        self,
        principal: Principal,
        *,
        filters: dict[str, Any] | None = None,
        as_of: str | None = None,
        level: str = "series",
        top_n: int = 15,
    ) -> dict[str, Any]:
        level_map = {
            "series": "occupation_series",
            "group": "occupation_group",
            "category": "occupation_category",
        }
        if level not in level_map:
            raise ValueError(f"level must be one of {sorted(level_map)}")
        if not isinstance(top_n, int) or isinstance(top_n, bool) or not 1 <= top_n <= 50:
            raise ValueError("top_n must be an integer 1..50")

        res = self.headcount(principal, group_by=[level_map[level]], filters=filters, as_of=as_of)
        where, params = self._build_where(principal, filters)
        total_all = (
            self._query(
                f"select sum(cnt)::integer as n from employment where period = ? and {where}",
                [res["as_of"], *params],
            )[0]["n"]
            or 0
        )

        shown = res["rows"][:top_n]
        overflow = res["rows"][top_n:]
        suppressed_in_shown = [r for r in shown if r["headcount"] is None]
        remainder_n = total_all - sum(r["headcount"] for r in shown if r["headcount"] is not None)
        for row in shown:
            row["share_pct"] = round(100 * row["headcount"] / total_all, 1) if row["headcount"] else None

        if overflow or suppressed_in_shown:
            other: dict[str, Any] = {
                "label": "ALL OTHER (incl. suppressed)",
                "headcount": remainder_n,
                "share_pct": round(100 * remainder_n / total_all, 1) if total_all else None,
            }
            if remainder_n < MIN_CELL:
                other["headcount"] = None
                other["share_pct"] = None
                other["suppressed"] = True
            shown = [*shown, other]

        return {
            "as_of": res["as_of"],
            "total_headcount": suppress_scalar(total_all, allow_zero=False),
            "rows": shown,
            "suppressed_cells": res["suppressed_cells"],
            "redacted_fields": [],
            "notes": res["notes"],
        }

    def tenure_distribution(
        self,
        principal: Principal,
        *,
        filters: dict[str, Any] | None = None,
        as_of: str | None = None,
    ) -> dict[str, Any]:
        res = self.headcount(principal, group_by=["tenure_band"], filters=filters, as_of=as_of)
        res["rows"].sort(key=lambda r: r["tenure_band"])
        total = sum(r["headcount"] or 0 for r in res["rows"])
        for row in res["rows"]:
            row["share_pct"] = round(100 * row["headcount"] / total, 1) if row["headcount"] else None
        res["notes"].append("tenure = OPM length_of_service_years (creditable federal service)")
        return res

    def compare_units(
        self,
        principal: Principal,
        *,
        units: list[str],
        as_of: str | None = None,
    ) -> dict[str, Any]:
        if not isinstance(units, list) or not 2 <= len(units) <= 15:
            raise ValueError("units must be a list of 2..15 sub_agency codes")
        for unit in units:
            if not isinstance(unit, str) or not self.has_sub_agency(unit):
                raise ValueError(f"unknown sub_agency code {unit!r}")
        denied = [u for u in units if not self.sub_in_scope(principal, u)]
        if denied:
            raise AccessDenied(
                f"units {denied} are outside caller scope {principal.scope_column}={principal.scope_value}"
            )

        period = self.resolve_period(as_of)
        where, params = self._build_where(principal, {"sub_agency": units})
        pay_sql = f", {MEDIAN_PAY_SQL} as median_annual_pay" if principal.role.can_see_pay else ""
        rows = self._query(
            "select sub_agency_code, sub_agency, sum(cnt)::integer as headcount, "
            "round(median(service_years), 1) as median_service_years, "
            f"round(100.0 * sum(cnt) filter (where supervisory_status in ({SUPERVISORY_SQL_LIST})) / sum(cnt), 1) as supervisor_pct"
            f"{pay_sql} "
            f"from employment where period = ? and {where} group by 1, 2 order by headcount desc",
            [period, *params],
        )

        att = self.attrition(principal, group_by="sub_agency", filters={"sub_agency": units})
        att_ix = {r["sub_agency_code"]: r["separation_rate_pct"] for r in att["summary"]}
        for row in rows:
            row["separation_rate_window_pct"] = att_ix.get(row["sub_agency_code"])

        redacted: list[str] = []
        if not principal.role.can_see_pay:
            redacted = redact_fields(rows, ("median_annual_pay",))

        n_sup = suppress_small_cells(
            rows,
            "headcount",
            ("median_service_years", "supervisor_pct", "median_annual_pay", "separation_rate_window_pct"),
        )
        return {
            "as_of": period,
            "attrition_window": att["window"],
            "rows": rows,
            "suppressed_cells": n_sup + att["suppressed_cells"],
            "redacted_fields": redacted,
            "notes": [SUPPRESSED_NOTE],
        }

    # ------------------------------------------------------------------ EIB query support
    def select_position_groups(
        self,
        principal: Principal,
        *,
        source_sub_agency: str,
        selection: dict[str, Any],
        period: str,
    ) -> list[dict[str, Any]]:
        """Return scoped position groups (series x duty_state) for an EIB reorg proposal."""
        where, params = self._build_where(principal, {"sub_agency": source_sub_agency, **selection})
        return self._query(
            "select occupational_series_code, occupational_series, duty_state, "
            "sum(cnt)::integer as n, "
            f"sum(cnt) filter (where supervisory_status in ({SUPERVISORY_SQL_LIST}))::integer as n_sup "
            f"from employment where period = ? and {where} group by 1, 2, 3 order by n desc",
            [period, *params],
        )

    def sub_agency_headcount(
        self, principal: Principal, *, sub_agency: str, period: str
    ) -> int:
        """Return total headcount for a single in-scope sub-agency at `period`."""
        where, params = self._build_where(principal, {"sub_agency": sub_agency})
        rows = self._query(
            f"select sum(cnt)::integer as n from employment where period = ? and {where}",
            [period, *params],
        )
        return rows[0]["n"] or 0
