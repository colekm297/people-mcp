"""Deterministic RBAC, Layer 2 controlled SQL fallback, small-cell suppression, and audit logging.

Access control never depends on LLM obedience:
  - Every Layer 1 cube query binds role scope predicates deterministically.
  - Every Layer 2 SQL fallback wraps whitelisted views inside role-scoped CTEs
    that filter org scope and NULL out compensation fields before user SQL runs.
  - Primary + secondary n < 5 small-cell suppression runs post-execution on all results.
  - Every read and every access denial is recorded in a SHA-256 hash-chained audit log.
"""
from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb

from ..audit import AuditLog
from ..config import PROJECT_ROOT
from ..domain import MIN_CELL
from ..privacy import redact_fields, suppress_small_cells

DEFAULT_ANALYTICS_AUDIT = Path(
    os.environ.get("PEOPLE_ANALYTICS_AUDIT", PROJECT_ROOT / "out" / "analytics_audit.jsonl")
)


class AnalyticsAccessDenied(Exception):
    """Raised when a role attempts to read data outside its deterministic security policy."""


@dataclass(frozen=True)
class AnalyticsRole:
    id: str
    label: str
    short_label: str
    scope_level: str  # "enterprise" | "sub_agency_code"
    scope_value: str | None
    scope_summary: str
    can_see_pay: bool
    description: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "short_label": self.short_label,
            "scope_level": self.scope_level,
            "scope_value": self.scope_value,
            "scope_summary": self.scope_summary,
            "can_see_pay": self.can_see_pay,
            "description": self.description,
        }


ANALYTICS_ROLES: dict[str, AnalyticsRole] = {
    "enterprise_analyst": AnalyticsRole(
        id="enterprise_analyst",
        label="Enterprise Analyst",
        short_label="Enterprise Analyst",
        scope_level="enterprise",
        scope_value=None,
        scope_summary="All 7 federal departments (1.18M active employees)",
        can_see_pay=True,
        description="Full read access across Defense, Homeland Security, Treasury, HHS, Agriculture, Commerce, and Labor with pay benchmarks and n < 5 suppression.",
    ),
    "census_hrbp": AnalyticsRole(
        id="census_hrbp",
        label="HRBP, U.S. Census Bureau",
        short_label="HRBP (Census)",
        scope_level="sub_agency_code",
        scope_value="CM63",
        scope_summary="U.S. Census Bureau only (CM63) | Pay visible",
        can_see_pay=True,
        description="Scoped strictly to U.S. Census Bureau. Compensation visible inside Census; queries touching other bureaus or departments are refused in SQL.",
    ),
    "noaa_manager": AnalyticsRole(
        id="noaa_manager",
        label="Unit Manager, NOAA",
        short_label="Manager (NOAA)",
        scope_level="sub_agency_code",
        scope_value="CM54",
        scope_summary="NOAA only (CM54) | Pay redacted",
        can_see_pay=False,
        description="Scoped strictly to NOAA with compensation disabled. Pay-only questions are refused, pay columns are redacted, and n < 5 small-cell suppression is active.",
    ),
}

DEFAULT_ROLE_ID = "enterprise_analyst"

# Whitelisted ATOMIC views for Layer 2 controlled read-only SQL fallback.
# Pre-aggregated cube_* / v_cube_* summary tables are intentionally excluded so
# double-aggregation (median-of-medians, average-of-averages, rate-of-rates) is
# structurally impossible in on-the-fly SQL; pre-built analytical tools query cubes.
ALLOWED_SQL_VIEWS: dict[str, tuple[str, tuple[str, ...]]] = {
    # view_name: (underlying_table, pay_columns_to_null_if_no_pay)
    "v_emp_latest": ("employment_latest", ("annual_pay",)),
    "v_emp_active": ("employment_latest", ("annual_pay",)),
    "v_emp_start": ("employment_start", ("annual_pay",)),
    "v_separations": ("separations", ("annual_pay",)),
    "v_accessions": ("accessions", ("annual_pay",)),
    "v_fevs_subagency": ("fevs_subagency", ()),
    "v_fevs_history": ("fevs_history_department", ()),
    "v_ai_tasks": ("occupation_ai_tasks", ()),
    "occupation_enrichment": ("occupation_enrichment", ()),
    "dim_occupation": ("occupation_enrichment", ()),
}

_FORBIDDEN_SQL_RE = re.compile(
    r"\b("
    r"insert|update|delete|drop|create|alter|truncate|replace|merge|attach|detach|"
    r"copy|export|import|pragma|call|execute|prepare|install|load|set|reset|union|"
    r"read_parquet|read_csv|read_csv_auto|read_json|glob|parquet_scan|"
    r"getenv|query|query_table|read_blob|read_text|duckdb_\w*|sqlite_\w*|information_schema|pg_catalog|current_setting|temp\.|main\.|memory\."
    r")\b",
    re.IGNORECASE,
)

_COUNT_COL_NAMES = {
    "total_staff", "n_staff", "emp_count", "headcount", "hc", "hc_start", "hc_end", "cnt", "n", "count", "employees",
    "separations", "seps", "seps_total", "seps_core_vol_quit", "seps_drp",
    "hires", "hires_total", "respondents", "fevs_respondents",
}

_PAY_COL_FRAGMENTS = ("pay", "salary", "comp", "wage")


def get_role(role_id: str | None) -> AnalyticsRole:
    rid = (role_id or DEFAULT_ROLE_ID).strip()
    if rid not in ANALYTICS_ROLES:
        raise AnalyticsAccessDenied(f"Unknown role '{rid}'")
    return ANALYTICS_ROLES[rid]


def get_audit_log(path: Path | None = None) -> AuditLog:
    target = path or DEFAULT_ANALYTICS_AUDIT
    target.parent.mkdir(parents=True, exist_ok=True)
    return AuditLog(target)


def check_pay_access(role: AnalyticsRole) -> None:
    if not role.can_see_pay:
        raise AnalyticsAccessDenied(
            f"{role.label} does not have compensation access. Switch to Enterprise Analyst or HRBP (Census) to view pay benchmarks."
        )


def check_org_scope(
    role: AnalyticsRole,
    *,
    department_codes: list[str] | None = None,
    agency_codes: list[str] | None = None,
    sub_agency_codes: list[str] | None = None,
    sub_to_dept: dict[str, str] | None = None,
) -> None:
    """Enforce deterministic organization scope before executing any query."""
    if role.scope_level == "enterprise":
        return
    allowed_sub = role.scope_value
    own_dept = (sub_to_dept or {}).get(allowed_sub or "", "CM")

    if sub_agency_codes:
        bad = [s for s in sub_agency_codes if s != allowed_sub]
        if bad:
            raise AnalyticsAccessDenied(
                f"{role.label} is scoped strictly to {allowed_sub} and cannot access {', '.join(bad)}."
            )
    if department_codes:
        bad_d = [d for d in department_codes if d != own_dept]
        if bad_d:
            raise AnalyticsAccessDenied(
                f"{role.label} is scoped strictly to {allowed_sub} (within Commerce) and cannot access department {', '.join(bad_d)}."
            )
    if agency_codes:
        bad_a = [a for a in agency_codes if a != own_dept]
        if bad_a:
            raise AnalyticsAccessDenied(
                f"{role.label} is scoped strictly to {allowed_sub} and cannot access agency {', '.join(bad_a)}."
            )


def scope_sql_where(role: AnalyticsRole, alias: str = "") -> tuple[str, list[Any]]:
    """Return a bound SQL predicate enforcing role org scope."""
    if role.scope_level == "enterprise":
        return ("1=1", [])
    prefix = f"{alias}." if alias else ""
    return (f"{prefix}sub_agency_code = ?", [role.scope_value])


def apply_disclosure_controls(
    rows: list[dict[str, Any]],
    role: AnalyticsRole,
    count_key: str | None = None,
    pay_keys: tuple[str, ...] = (),
) -> tuple[int, bool]:
    """Apply deterministic pay redaction and primary+secondary n < 5 suppression."""
    keys = dict.fromkeys(k for row in rows for k in row)
    restricted = tuple(
        k for k in keys if not role.can_see_pay and (
            k in pay_keys or (
                any(frag in k.lower() for frag in _PAY_COL_FRAGMENTS)
                and not any(x in k.lower() for x in ("satisfaction", "locality", "plan", "complexity"))
            )
        )
    )
    if restricted:
        redact_fields(rows, restricted)

    # A group can contain several counts and an integer dimension before any
    # of them. Determine each suppression mask on the unmodified population.
    numeric = {}
    for key in keys:
        values = [r[key] for r in rows if r.get(key) is not None]
        if any(isinstance(v, (int, float, Decimal)) and not isinstance(v, bool) for v in values):
            numeric[key] = values
    candidates = [count_key] if count_key else [
        key for key, values in numeric.items()
        if key.lower() in _COUNT_COL_NAMES or (
            all(isinstance(v, int) and v >= 0 for v in values)
            and key.lower() not in {"period", "survey_year", "year", "month", "grade", "job_zone"}
        )
    ]
    hidden = set()
    for key in candidates:
        if key not in numeric:
            continue
        counts = [{key: row[key] if isinstance(row.get(key), (int, float, Decimal)) else None} for row in rows]
        suppress_small_cells(counts, key, min_cell=MIN_CELL)
        hidden.update(i for i, row in enumerate(counts) if row.get("suppressed"))
    for i in hidden:
        for key in numeric:
            rows[i][key] = None
        rows[i]["suppressed"] = True
    return len(hidden), bool(restricted)


def validate_readonly_sql(sql: str) -> str:
    """Validate that a Layer 2 fallback SQL query is strictly a single safe SELECT."""
    cleaned = sql.strip().rstrip(";").strip()
    if not cleaned:
        raise AnalyticsAccessDenied("SQL query cannot be empty.")
    if ";" in cleaned:
        raise AnalyticsAccessDenied("Multiple SQL statements are not permitted.")
    if "--" in cleaned or "/*" in cleaned:
        raise AnalyticsAccessDenied("SQL comments are not permitted in controlled queries.")
    low = cleaned.lower()
    if not re.match(r"^(select|with)\s", low):
        raise AnalyticsAccessDenied("Only read-only SELECT queries are permitted.")
    m = _FORBIDDEN_SQL_RE.search(cleaned)
    if m:
        raise AnalyticsAccessDenied(f"Forbidden SQL operation or function: {m.group(1)}")

    # Block quoted or schema-qualified table identifiers (e.g. "employment_latest", main.employment_latest)
    if re.search(r"\b(?:from|join)\s+[\"`\[]", low) or re.search(r"\b(?:from|join)\s+[a-zA-Z_][a-zA-Z0-9_]*\.", low):
        raise AnalyticsAccessDenied("Quoted or schema-qualified table references are not permitted.")

    # Verify every FROM/JOIN table identifier is either a whitelisted view or a CTE defined in the query
    cte_names = set(re.findall(r"(?:with|,)\s*([a-zA-Z_][a-zA-Z0-9_]*)\s+as\s*\(", low))
    referenced = set(re.findall(r"\b(?:from|join)\s+([a-zA-Z_][a-zA-Z0-9_]*)", low))
    # Also reject comma-joins (FROM v_emp_latest, employment_latest)
    if re.search(r"\bfrom\s+[a-zA-Z_][a-zA-Z0-9_]*(?:\s+(?:as\s+)?[a-zA-Z_][a-zA-Z0-9_]*)?\s*,", low):
        raise AnalyticsAccessDenied("Comma-separated FROM joins are not permitted; use explicit JOIN syntax.")
    illegal = [t for t in referenced if t not in ALLOWED_SQL_VIEWS and t not in cte_names]
    if illegal:
        cube_refs = [t for t in illegal if "cube" in t or t == "v_skills_ai"]
        if cube_refs:
            raise AnalyticsAccessDenied(
                f"Pre-aggregated summary tables ({', '.join(sorted(cube_refs))}) are not permitted in run_governed_sql "
                "to prevent double-aggregation (median-of-medians / rate-of-rates). Use pre-built analytical tools for cubes "
                f"or query atomic views directly: {', '.join(sorted(ALLOWED_SQL_VIEWS))}."
            )
        raise AnalyticsAccessDenied(
            f"Query referenced non-whitelisted table(s): {', '.join(sorted(illegal))}. "
            f"Allowed atomic views: {', '.join(sorted(ALLOWED_SQL_VIEWS))}."
        )
    return cleaned


def _sql_relations(con: duckdb.DuckDBPyConnection, sql: str) -> set[str]:
    """Check parsed relations as well as the lexical guard, including nested joins."""
    parsed = json.loads(con.execute("SELECT json_serialize_sql(?)", [sql]).fetchone()[0])
    if parsed.get("error"):
        raise ValueError(parsed.get("error_message", "Invalid DuckDB query"))
    statements = parsed["statements"]
    if len(statements) != 1:
        raise AnalyticsAccessDenied("Exactly one SELECT is required.")
    referenced: set[str] = set()

    def visit(node, scope):
        if isinstance(node, list):
            for child in node:
                visit(child, scope)
        if not isinstance(node, dict):
            return
        kind = node.get("type")
        if kind == "SELECT_NODE":
            scope = scope.copy()
            for entry in node.get("cte_map", {}).get("map", []):
                visit(entry["value"], scope)
                name = entry["key"].lower()
                if name in ALLOWED_SQL_VIEWS:
                    raise AnalyticsAccessDenied("A CTE cannot shadow a governed relation.")
                scope.add(name)
        if kind == "BASE_TABLE":
            name = node["table_name"].lower()
            if node.get("schema_name") or node.get("catalog_name"):
                raise AnalyticsAccessDenied("Qualified tables are not permitted.")
            if name not in scope:
                if name not in ALLOWED_SQL_VIEWS:
                    raise AnalyticsAccessDenied("Only governed relations are permitted.")
                referenced.add(name)
        if kind in {"TABLE_FUNCTION", "PIVOT", "RECURSIVE_CTE_NODE", "SET_OPERATION_NODE"}:
            raise AnalyticsAccessDenied("Only ordinary SELECTs over governed relations are permitted.")
        for key, value in node.items():
            if key != "cte_map":
                visit(value, scope)

    visit(statements, set())
    if not referenced:
        raise AnalyticsAccessDenied("Query a governed relation.")
    return referenced


def _build_scoped_cte_preamble(
    con: duckdb.DuckDBPyConnection,
    role: AnalyticsRole,
    referenced_views: set[str],
) -> tuple[str, list[Any]]:
    """Build leading scoped CTEs shadowing every referenced v_* view with bound RBAC predicates."""
    ctes: list[str] = []
    params: list[Any] = []
    for vname in sorted(referenced_views):
        if vname not in ALLOWED_SQL_VIEWS:
            continue
        base_table, pay_cols = ALLOWED_SQL_VIEWS[vname]
        # Fetch actual columns of base table to project safely
        cols = [r[0] for r in con.execute(f"DESCRIBE {base_table}").fetchall()]
        proj = []
        for c in cols:
            if not role.can_see_pay and c in pay_cols:
                proj.append(f"NULL AS {c}")
            else:
                proj.append(c)
        where_sql, w_params = scope_sql_where(role)
        # Tables without sub_agency_code (like v_fevs_history or v_ai_tasks) stay read-only safe
        if "sub_agency_code" not in cols:
            if role.scope_value and "department_code" in cols:
                raise AnalyticsAccessDenied("Department-wide data are outside your bureau scope.")
            ctes.append(f"{vname} AS (SELECT {', '.join(proj)} FROM {base_table})")
        else:
            ctes.append(f"{vname} AS (SELECT {', '.join(proj)} FROM {base_table} WHERE {where_sql})")
            params.extend(w_params)
    return ",\n".join(ctes), params


def execute_controlled_sql(
    con: duckdb.DuckDBPyConnection,
    role: AnalyticsRole,
    sql: str,
    *,
    max_rows: int = 80,
    audit_path: Path | None = None,
) -> dict[str, Any]:
    """Execute a validated Layer 2 read-only SQL query under strict RBAC & n < 5 suppression."""
    audit = get_audit_log(audit_path)
    try:
        cleaned = validate_readonly_sql(sql)
        low = cleaned.lower()

        # Block explicit compensation queries for no-pay roles
        if not role.can_see_pay and re.search(r"\b(annual_pay|pay_median|pay_p25|pay_p75|pay_p90|pay_sum|sup_pay_median|ic_pay_median)\b", low):
            raise AnalyticsAccessDenied(
                f"{role.label} cannot query compensation columns directly."
            )

        # Prevent weighted average pay from dividing by total headcount (which includes OPM-redacted NULL pay rows)
        if (
            re.search(
                r"sum\s*\([^)]*annual_pay[^)]*\)\s*/\s*(?:nullif\s*\(\s*|cast\s*\(\s*)?sum\s*\(\s*(?:[a-z_][a-z0-9_]*\.)?cnt\s*\)",
                low,
            )
            and not re.search(r"annual_pay\s+is\s+not\s+null", low)
        ):
            raise ValueError(
                "Weighted average annual_pay cannot divide by bare SUM(cnt) because OPM-redacted rows have NULL annual_pay. "
                "Use SUM(annual_pay * cnt) / NULLIF(SUM(CASE WHEN annual_pay IS NOT NULL THEN cnt ELSE 0 END), 0) AS avg_annual_pay "
                "(or call query_pay_analysis)."
            )

        referenced = _sql_relations(con, cleaned)
        preamble, params = _build_scoped_cte_preamble(con, role, referenced)

        # Combine scoped CTE preamble cleanly with user's SELECT or WITH query
        if re.match(r"with\s", low):
            body = cleaned[5:].lstrip()
            wrapped = f"WITH {preamble},\n{body}" if preamble else cleaned
        else:
            wrapped = f"WITH {preamble}\n{cleaned}" if preamble else cleaned

        final_sql = f"SELECT * FROM ({wrapped}) AS _controlled_res LIMIT {int(max_rows)}"
        cur = con.execute(final_sql, params)
        col_names = [d[0] for d in cur.description]
        raw_rows = [dict(zip(col_names, row)) for row in cur.fetchall()]
        # Raw facts must carry a population for disclosure control. Allow the
        # existing distinct organization-directory lookups without a count.
        facts = {"v_emp_latest", "v_emp_start", "v_emp_active", "v_accessions", "v_separations"}
        directory = {"department", "department_code", "agency", "agency_code", "sub_agency", "sub_agency_code"}
        if referenced & facts and not set(col_names) <= directory:
            if not re.search(r"\b(count|count_star|sum)\s*\(", low) or not any(
                "INT" in str(desc[1]) for desc in cur.description
            ):
                raise ValueError("Include SUM(cnt)::BIGINT AS headcount for each group.")
        for row in raw_rows:
            for key, value in row.items():
                if isinstance(value, Decimal):
                    value = float(value)
                if isinstance(value, float) and not math.isfinite(value):
                    value = None
                if not isinstance(value, (int, float, str, bool, type(None))):
                    raise ValueError("Return only scalar numeric or text columns.")
                row[key] = value

        suppressed, pay_redacted = apply_disclosure_controls(raw_rows, role)
        audit.record(
            caller=role.as_dict(),
            tool="controlled_sql_fallback",
            args={"sql": cleaned[:400]},
            rows_returned=len(raw_rows),
            suppressed_cells=suppressed,
            redacted_fields=["pay"] if pay_redacted else [],
        )
        return {
            "columns": col_names,
            "rows": raw_rows,
            "cells_suppressed": suppressed,
            "pay_redacted": pay_redacted,
            "sql_executed": cleaned,
            "role_scope": role.scope_summary,
        }
    except AnalyticsAccessDenied as exc:
        audit.record(
            caller=role.as_dict(),
            tool="controlled_sql_fallback",
            args={"sql": sql[:400]},
            denied=str(exc),
        )
        raise
