"""Deterministic RBAC, Layer 2 controlled SQL fallback, small-cell suppression, and audit logging.

Access control never depends on LLM obedience:
  - Every Layer 1 cube query binds role scope predicates deterministically.
  - Every Layer 2 SQL fallback wraps whitelisted views inside role-scoped CTEs
    that filter org scope and NULL out compensation fields before user SQL runs.
  - Primary + secondary n < 5 small-cell suppression runs post-execution on all results.
  - Every read and every access denial is recorded in a SHA-256 hash-chained audit log.
"""
from __future__ import annotations

import copy
import json
import math
import os
import re
import threading
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb

from ..audit import AuditLog
from ..config import PROJECT_ROOT
from ..domain import MAX_GROUP_BY, MIN_CELL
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
        scope_summary="8 agencies: 7 cabinet departments and NASA (1.20M active employees)",
        can_see_pay=True,
        description="Full read access across Defense, Homeland Security, Treasury, HHS, Agriculture, Commerce, Labor, and NASA with pay benchmarks and n < 5 suppression.",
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
SQL_TIMEOUT_SECONDS = 15.0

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

# Views holding one row per person or per event. Any SELECT that reads one must aggregate it.
_PERSON_VIEWS = frozenset({"v_emp_latest", "v_emp_active", "v_emp_start", "v_accessions", "v_separations"})
_DIRECTORY_COLUMNS = frozenset({"department", "department_code", "agency", "agency_code", "sub_agency", "sub_agency_code"})
# Aggregates that cannot hand back one person's value. MIN, MAX, ANY_VALUE, LIST, STRING_AGG etc. can.
_SAFE_AGGREGATES = frozenset({"count", "count_star", "sum", "avg", "mean", "median", "quantile_cont", "stddev", "stddev_samp"})
# MIN, MAX and ANY_VALUE may still fetch the name that goes with a grouped code.
_LABEL_AGGREGATES = frozenset({"min", "max", "any_value"})
_LABEL_COLUMNS = _DIRECTORY_COLUMNS | {"occupational_series", "occupational_series_code", "major_function"}
_SAFE_MACROS = frozenset({"nullif", "if", "ifnull"})
# Continuous personal attributes: usable in a condition only when small and empty groups look the same.
_SENSITIVE_COLUMNS = frozenset({"annual_pay", "service_years"})
_ROW_KEY = "__row"
NESTED_GROUPS_NOTE = (
    "Groups under 5 people are blank inside this query's inner step, so totals built from them can run slightly low."
)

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
    rid = DEFAULT_ROLE_ID if role_id is None else role_id.strip() if isinstance(role_id, str) else ""
    if rid not in ANALYTICS_ROLES:
        raise AnalyticsAccessDenied("Unknown role.")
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
    population_keys: tuple[str, ...] = (),
    measure_keys: tuple[str, ...] = (),
) -> tuple[int, bool]:
    """Apply deterministic pay redaction and primary+secondary n < 5 suppression.

    `population_keys` are headcounts the server computed itself. They decide the
    masks alongside any visible counts and are removed before rows are returned.
    `measure_keys` are computed columns to blank even when the query turned them into text.
    """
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
    for key in dict.fromkeys([*candidates, *population_keys]):
        if key not in numeric:
            continue
        counts = [{key: row[key] if isinstance(row.get(key), (int, float, Decimal)) else None} for row in rows]
        suppress_small_cells(counts, key, min_cell=MIN_CELL)
        hidden.update(i for i, row in enumerate(counts) if row.get("suppressed"))
    for i in hidden:
        for key in {**numeric, **dict.fromkeys(measure_keys)}:
            rows[i][key] = None
        rows[i]["suppressed"] = True
    for row in rows:
        for key in population_keys:
            row.pop(key, None)
    return len(hidden), bool(restricted)


def suppress_measures(
    rows: list[dict[str, Any]],
    measures: dict[str, tuple[str, ...]],
    *,
    complementary: bool = True,
) -> int:
    """Blank measures that rest on 1 to 4 people inside a group that is itself large enough to show.

    `measures` maps a count to everything computed from it. With `complementary`, a lone hidden
    count takes the next smallest one with it so a total cannot be subtracted back. Counts whose
    name starts with "_" exist only for this check and are removed. Returns the rows changed.
    """
    changed: set[int] = set()
    for count_key, dependents in measures.items():
        counts = {i: r[count_key] for i, r in enumerate(rows) if isinstance(r.get(count_key), int) and r[count_key] > 0}
        targets = [i for i, n in counts.items() if n < MIN_CELL]
        if complementary and len(targets) == 1 and len(counts) > 1:
            targets.append(min((i for i in counts if i not in targets), key=counts.__getitem__))
        for i in targets:
            for key in (count_key, *dependents):
                if key in rows[i]:
                    rows[i][key] = None
        changed.update(targets)
    for row in rows:
        for count_key in measures:
            if count_key.startswith("_"):
                row.pop(count_key, None)
    return len(changed)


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


class _SqlGuard:
    """Rewrites parsed SQL so no output value can come from fewer than MIN_CELL people.

    The query's own column names prove nothing (`100 AS headcount`, `SUM(cnt) AS grade`),
    so the server counts the people behind every aggregate itself:
      * a SELECT that reads a person-level view must aggregate it with `_SAFE_AGGREGATES`;
      * each aggregate becomes NULL unless at least MIN_CELL people contributed to it,
        which also blinds HAVING and ORDER BY to small counts;
      * the outermost SELECT returns those populations as hidden columns, so the usual
        primary and secondary suppression runs on them.
    Anything the walk does not recognise is refused.
    """

    def __init__(self, con: duckdb.DuckDBPyConnection) -> None:
        self.con = con
        self.referenced: set[str] = set()
        self.populations: list[str] = []
        self.measures: list[int] = []  # positions of computed columns in the outermost SELECT
        self.nested = False  # an inner SELECT read people, so its small groups are already blank for the outer one
        by_type: dict[str, set[str]] = {}
        for name, kind in con.execute("SELECT DISTINCT function_name, function_type FROM duckdb_functions()").fetchall():
            by_type.setdefault(kind, set()).add(name.lower())
        self.aggregates = by_type.get("aggregate", set())
        self.functions = by_type.get("scalar", set()) | _SAFE_MACROS | _SAFE_AGGREGATES

    # -- JSON tree helpers -------------------------------------------------
    def _parse(self, sql: str) -> dict[str, Any]:
        parsed = json.loads(self.con.execute("SELECT json_serialize_sql(?)", [sql]).fetchone()[0])
        if parsed.get("error"):
            raise ValueError(parsed.get("error_message", "Invalid DuckDB query"))
        return parsed

    def _text(self, statement: dict[str, Any]) -> str:
        return self.con.execute("SELECT json_deserialize_sql(?)", [json.dumps(statement)]).fetchone()[0]

    def _expr(self, template: str, **parts: Any) -> dict[str, Any]:
        """Parse a scalar expression and fill its `_name` placeholders with parsed nodes."""
        def fill(node: Any) -> Any:
            if isinstance(node, list):
                return [fill(n) for n in node]
            if not isinstance(node, dict):
                return node
            if node.get("class") == "COLUMN_REF" and node["column_names"][-1].lstrip("_") in parts and node["column_names"][-1].startswith("_"):
                return copy.deepcopy(parts[node["column_names"][-1].lstrip("_")])
            return {k: fill(v) for k, v in node.items()}
        return fill(self._parse(f"SELECT {template}")["statements"][0]["node"]["select_list"][0])

    def _literal(self, node: dict[str, Any]) -> str | None:
        """Text of a constant expression ("0.5", "NULL"), or None when it is not a constant."""
        if node.get("class") != "CONSTANT":
            return None
        shell = self._parse("SELECT 1")
        shell["statements"][0]["node"]["select_list"] = [{**node, "alias": ""}]
        return self._text(shell).removeprefix("SELECT ").strip()

    @staticmethod
    def _arguments(node: dict[str, Any]) -> list[dict[str, Any]]:
        if "arguments" in node:
            return [a["expression"] for a in node["arguments"]]
        return node["children"]

    @staticmethod
    def _walk(node: Any, nested: bool = False):
        """Yield every dict below `node`, entering nested SELECTs only when asked."""
        if isinstance(node, list):
            for child in node:
                yield from _SqlGuard._walk(child, nested)
        elif isinstance(node, dict):
            yield node
            for value in node.values():
                if nested or not (isinstance(value, dict) and value.get("type") == "SELECT_NODE"):
                    yield from _SqlGuard._walk(value, nested)

    @staticmethod
    def _column(node: dict[str, Any]) -> str | None:
        return node["column_names"][-1].lower() if node.get("class") == "COLUMN_REF" else None

    def _sensitive(self, node: Any) -> bool:
        """True when a condition or label uses pay or service years beyond IS [NOT] NULL, nested SELECTs included."""
        if isinstance(node, list):
            return any(self._sensitive(n) for n in node)
        if not isinstance(node, dict) or node.get("type") in ("OPERATOR_IS_NULL", "OPERATOR_IS_NOT_NULL"):
            return False
        if node.get("class") == "COLUMN_REF":
            return node["column_names"][-1].lower() in _SENSITIVE_COLUMNS
        if any(str(c).lower() in _SENSITIVE_COLUMNS for c in node.get("using_columns") or []):
            return True
        return any(self._sensitive(v) for v in node.values())

    # -- statement walk ----------------------------------------------------
    def rewrite(self, sql: str) -> str:
        parsed = self._parse(sql)
        if len(parsed["statements"]) != 1:
            raise AnalyticsAccessDenied("Exactly one SELECT is required.")
        self._visit(parsed["statements"], set(), root=True)
        if not self.referenced:
            raise AnalyticsAccessDenied("Query a governed relation.")
        return self._text(parsed)

    def _visit(self, node: Any, scope: set[str], root: bool = False) -> None:
        if isinstance(node, list):
            for child in node:
                self._visit(child, scope, root)
        if not isinstance(node, dict):
            return
        kind = node.get("type")
        if kind in {"TABLE_FUNCTION", "PIVOT", "RECURSIVE_CTE_NODE", "SET_OPERATION_NODE", "SHOW_REF"}:
            raise AnalyticsAccessDenied("Only ordinary SELECTs over governed relations are permitted.")
        if kind == "SELECT_NODE":
            scope = scope.copy()
            for entry in node.get("cte_map", {}).get("map", []):
                self._visit(entry["value"], scope)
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
                self.referenced.add(name)
        if kind == "SELECT_NODE":
            self._guard_people(node, scope, root)
        for key, value in node.items():
            if key != "cte_map":
                self._visit(value, scope, root and "node" in node and key == "node")

    # -- the population rule -------------------------------------------------
    def _guard_people(self, select: dict[str, Any], scope: set[str], root: bool) -> None:
        source = select.get("from_table") or {}
        tables = [n for n in self._walk(source) if n.get("type") == "BASE_TABLE"]
        people = [t for t in tables if t["table_name"].lower() in _PERSON_VIEWS and t["table_name"].lower() not in scope]
        if not people:
            return
        if len(people) > 1:
            raise ValueError("Aggregate each employee or event view in its own SELECT, then join the results.")
        table = people[0]
        alias = (table.get("alias") or table["table_name"]).lower()
        body = [v for k, v in select.items() if k not in ("cte_map", "from_table")]
        for item in self._walk([body, source], nested=True):
            if item.get("class") == "COLUMN_REF":
                names = [c.lower() for c in item["column_names"]]
                if names == [alias] or any(c.startswith("__") for c in names):
                    raise ValueError("Name the columns to group by. Row-level output is not available.")
        aggregates = []
        for item in self._walk([body, source]):
            cls, name = item.get("class"), str(item.get("function_name") or "").lower()
            if cls == "STAR" or item.get("ref_type") == "NATURAL":
                raise ValueError("Name the columns to group by. Row-level output is not available.")
            if cls == "FUNCTION":
                if name in _LABEL_AGGREGATES and all(self._column(a) in _LABEL_COLUMNS for a in self._arguments(item)):
                    aggregates.append(item)
                    continue
                if name in self.aggregates and name not in _SAFE_AGGREGATES:
                    raise ValueError(f"{name.upper()} can return one person's value. Use COUNT, SUM, AVG, MEDIAN or QUANTILE_CONT.")
                if name not in self.functions:
                    raise ValueError(f"Function {name} is not permitted over employee or event rows.")
                if name in _SAFE_AGGREGATES:
                    aggregates.append(item)
        grouped = bool(select.get("group_expressions")) or select.get("aggregate_handling") == "FORCE_AGGREGATES"
        if not aggregates and not grouped:
            columns = {self._column(n) for n in self._walk([body, source])} - {None}
            distinct = any(m.get("type") == "DISTINCT_MODIFIER" for m in select.get("modifiers") or [])
            plain = all(item.get("class") == "COLUMN_REF" for item in select["select_list"])
            if distinct and plain and columns <= _DIRECTORY_COLUMNS and len(tables) == 1 and source is people[0]:
                return  # list of organizations, no facts about people
            raise ValueError("Include SUM(cnt)::BIGINT AS headcount for each group.")

        self.nested |= not root
        joined = source is not table
        owner = alias.replace('"', '""')

        if root:
            facts = [a for a in aggregates if a["function_name"].lower() not in _LABEL_AGGREGATES]
            self.measures = [i for i, column in enumerate(select["select_list"])
                             if any(part is fact for part in self._walk(column) for fact in facts)]

        def population(condition: dict[str, Any]) -> dict[str, Any]:
            if not joined:
                return self._expr("COUNT(*) FILTER (WHERE _condition)", condition=condition)
            # A join can repeat a person, so count distinct source rows.
            key = f'"{owner}"."{_ROW_KEY}"'
            return self._expr(f"COUNT(DISTINCT {key}) FILTER (WHERE _condition)", condition=condition)

        everyone = population(self._expr("TRUE"))
        hidden = [(everyone, False)]
        for item in aggregates:
            condition = self._contributors(item)
            branches = [n["case_checks"] for n in self._walk(item) if "case_checks" in n]
            strict = self._sensitive([item.get("filter"), [check["when_expr"] for checks in branches for check in checks]])
            count = population(condition)
            hidden.append((count, strict))
            original = {**copy.deepcopy(item), "alias": ""}
            test = "_count >= 5" if strict else "(_count >= 5 OR _count = 0)"
            guarded = self._expr(f"CASE WHEN _everyone >= 5 AND {test} THEN _original END",
                                 everyone=everyone, count=count, original=original)
            guarded["alias"] = item.get("alias", "")
            item.clear()
            item.update(guarded)
        labels = [select.get("where_clause"), select.get("group_expressions"), source,
                  [n for n in select["select_list"] if not any(a is x for a in aggregates for x in self._walk(n))]]
        described = {self._column(n) for n in self._walk(labels[1:2] + labels[3:])} - {None} - _DIRECTORY_COLUMNS
        if self._sensitive(labels) or len(described) > MAX_GROUP_BY:
            # The labels or filter alone would describe someone, so a small group must not appear at all.
            having = select.get("having")
            floor = self._expr("_everyone >= 5", everyone=everyone)
            select["having"] = self._expr("_a AND _b", a=floor, b=having) if having else floor
        if root:
            for count, strict in hidden:
                alias = f"__n{len(self.populations)}"
                # An empty group exposes nobody unless its emptiness answers a question about pay.
                column = copy.deepcopy(count) if strict else self._expr("NULLIF(_count, 0)", count=count)
                column["alias"] = alias
                select["select_list"].append(column)
                self.populations.append(alias)

    @staticmethod
    def _takes_arguments(item: dict[str, Any]) -> bool:
        return item["function_name"].lower() != "count_star"

    def _contributors(self, item: dict[str, Any]) -> dict[str, Any]:
        """Condition selecting exactly the rows that feed one aggregate, or refuse its shape."""
        name = item["function_name"].lower()
        if (item.get("order_bys") or {}).get("orders"):
            raise ValueError("Use MEDIAN(column) or QUANTILE_CONT(column, 0.5) instead of an ordered aggregate.")
        condition = copy.deepcopy(item.get("filter")) or self._expr("TRUE")
        arguments = self._arguments(item) if self._takes_arguments(item) else []
        if name == "quantile_cont":
            level = self._literal(arguments[1]) if len(arguments) == 2 else None
            if level is None or not re.fullmatch(r"0?\.\d+", level) or not 0.1 <= float(level) <= 0.9:
                raise ValueError("QUANTILE_CONT needs one constant between 0.1 and 0.9.")
        elif len(arguments) > 1:
            raise ValueError(f"{name.upper()} takes one argument.")
        return self._expr("_a AND _b", a=condition, b=self._selected(arguments[0])) if arguments else condition

    def _selected(self, value: dict[str, Any]) -> dict[str, Any]:
        """Rows with a value to aggregate. Arbitrary arithmetic could single one person out, so only known shapes pass."""
        cls = value.get("class")
        if cls == "CAST":
            return self._selected(value["child"])
        if cls == "COLUMN_REF":
            return self._expr("_v IS NOT NULL", v={**value, "alias": ""})
        if cls == "CONSTANT":
            return self._expr("TRUE")
        if cls == "FUNCTION" and value["function_name"] == "*":
            sides = self._arguments(value)
            if all(v.get("class") == "COLUMN_REF" for v in sides) and any(v["column_names"][-1].lower() == "cnt" for v in sides):
                return self._expr("_a IS NOT NULL AND _b IS NOT NULL", a=sides[0], b=sides[1])
        if cls == "CASE" and len(value["case_checks"]) == 1:
            otherwise = self._literal(value["else_expr"]) if value.get("else_expr") else "NULL"
            if otherwise is not None and re.fullmatch(r"(?i)null|0+(\.0*)?", otherwise):
                branch = value["case_checks"][0]
                return self._expr("_a AND _b", a=branch["when_expr"], b=self._selected(branch["then_expr"]))
        raise ValueError(
            "Inside an aggregate use a column, column * cnt, or CASE WHEN condition THEN column ELSE 0 END. "
            "Use FILTER (WHERE ...) for other conditions."
        )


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
        proj = [f"rowid AS {_ROW_KEY}"] if vname in _PERSON_VIEWS else []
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


def _run_with_deadline(con: duckdb.DuckDBPyConnection, sql: str, params: list[Any]) -> list[tuple]:
    """Run one query, stopping it after SQL_TIMEOUT_SECONDS and never echoing row values in errors."""
    timer = threading.Timer(SQL_TIMEOUT_SECONDS, con.interrupt)
    timer.start()
    try:
        return con.execute(sql, params).fetchall()
    except duckdb.InterruptException:
        raise ValueError(f"The query ran longer than {SQL_TIMEOUT_SECONDS:.0f} seconds. Narrow it.") from None
    except (duckdb.ConversionException, duckdb.InvalidInputException, duckdb.OutOfRangeException):
        # These messages quote the offending cell, which can be one person's value.
        raise ValueError("A cast or calculation failed on the data. Check the types.") from None
    finally:
        timer.cancel()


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

        guard = _SqlGuard(con)
        guarded = guard.rewrite(cleaned)
        preamble, params = _build_scoped_cte_preamble(con, role, guard.referenced)

        def scoped(query: str) -> str:
            """Put the role-scoped CTEs in front of the query's own SELECT or WITH."""
            body = f",\n{query[5:].lstrip()}" if re.match(r"(?i)with\s", query) else f"\n{query}"
            return f"SELECT * FROM (WITH {preamble}{body}) AS _controlled_res"

        # Column names and types as the caller wrote them, without the guard's rewriting.
        shape = con.execute(f"DESCRIBE {scoped(cleaned)}", params).fetchall()
        rows = _run_with_deadline(con, f"{scoped(guarded)} LIMIT {int(max_rows)}", params)
        col_names = [d[0] for d in shape]
        raw_rows = [dict(zip([*col_names, *guard.populations], row)) for row in rows]
        # Raw facts must carry a population for disclosure control. Allow the
        # existing distinct organization-directory lookups without a count.
        if guard.populations and not set(col_names) <= _DIRECTORY_COLUMNS:  # an inner step already counted its people
            if not re.search(r"\b(count|count_star|sum)\s*\(", low) or not any("INT" in d[1] for d in shape):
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

        populations = list(guard.populations)
        if guard.nested:
            # An inner step returns NULL for a small group, so count a missing integer as one hidden cell.
            for column in [d[0] for d in shape if "INT" in d[1]]:
                populations.append(f"__inner_{column}")
                for row in raw_rows:
                    row[populations[-1]] = 0 if row[column] is None else row[column]
        suppressed, pay_redacted = apply_disclosure_controls(
            raw_rows, role, population_keys=tuple(populations), measure_keys=tuple(col_names[i] for i in guard.measures)
        )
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
            **({"note": NESTED_GROUPS_NOTE} if guard.nested else {}),
        }
    except AnalyticsAccessDenied as exc:
        audit.record(
            caller=role.as_dict(),
            tool="controlled_sql_fallback",
            args={"sql": sql[:400]},
            denied=str(exc),
        )
        raise
