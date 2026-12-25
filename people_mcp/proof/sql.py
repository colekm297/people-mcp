"""A query the AI wrote itself: taken apart, and asked again of the ledger in the ledger's own terms.

A query over one table of people, however it filters, groups or divides, can be counted twice. Anything else (a join, a step
inside a step, pay) can't yet. It gets two guards instead, and the answer says it was not double-checked.
"""
from __future__ import annotations

import json
from typing import Any

from . import codes
from .count import FIRST, LAST, Counter, Spec, Verdict, hidden_label, same, shift

PEOPLE = {"v_emp_latest": ("staff", LAST), "v_emp_active": ("staff", LAST), "v_emp_start": ("staff", FIRST), "v_separations": ("gone", ""), "v_accessions": ("joined", "")}
_BUCKET = ("CASE WHEN deferred THEN 'Deferred Resignation (DRP)' WHEN how = 'quit' THEN 'Core Voluntary Quit' WHEN how = 'retired' THEN 'Core Retirement' WHEN how IN ('laid off', 'let go') THEN 'Involuntary / RIF' "
           "WHEN how = 'transferred' THEN 'Transfer Out' ELSE 'Other Separation' END")
_CAME = "CASE how WHEN 'competitive' THEN 'Competitive New Hire' WHEN 'excepted' THEN 'Excepted New Hire' WHEN 'executive' THEN 'Senior Executive Hire' WHEN 'transferred' THEN 'Transfer In' END"
_NAMED = lambda kind, column: f"(SELECT arg_max(name, name) FROM proof.labels l WHERE l.kind = '{kind}' AND l.code = {column})"  # noqa: E731
COLUMNS: dict[str, str] = {
    "period": "p", "department_code": "d", "agency_code": "a", "sub_agency_code": "o", "major_function": "work", "occupational_series_code": "s", "seniority_tier": "band", "supervisory_tier": "role", "tenure_band": "service",
    "stem_occupation_type": "stem", "education_level_bracket": "degree", "age_bracket": "age", "work_schedule_group": "hours", "appointment_stability": "lasting", "occupational_category": "category", "duty_state": "state",
    "locality_pay_area": "place", "bargaining_unit_status": "member", "retirement_risk": "(age IN ('55-59', '60-64', '65 OR MORE') OR service = '20+ yrs')",
}
ONLY = {"gone": {"separation_bucket": _BUCKET, "drp_indicator": "CASE WHEN deferred THEN 'Y' ELSE 'N' END", "separation_category_code": "code"}, "joined": {"accession_bucket": _CAME, "accession_category_code": "code", "pathways_group": "program"}, "staff": {}}
KINDS = {"separation_bucket", "drp_indicator", "separation_category_code", "separation_category", "accession_bucket", "accession_category_code", "accession_category", "pathways_group"}
SAFE = {"round": "round", "nullif": "nullif", "coalesce": "coalesce", "abs": "abs", "upper": "upper", "lower": "lower", "~~": "LIKE", "!~~": "NOT LIKE", "~~*": "ILIKE", "!~~*": "NOT ILIKE", "+": "+", "-": "-", "*": "*", "/": "/", "concat": "concat", "||": "||"}
COMPARE = {"COMPARE_EQUAL": "=", "COMPARE_NOTEQUAL": "<>", "COMPARE_GREATERTHAN": ">", "COMPARE_LESSTHAN": "<", "COMPARE_GREATERTHANOREQUALTO": ">=", "COMPARE_LESSTHANOREQUALTO": "<="}


class Unreadable(Exception):
    """This one can't be asked again yet. Not a fault in the answer, only a limit of the check."""


def _children(node: dict[str, Any]) -> list[dict[str, Any]]:
    """The arguments of a call. DuckDB has laid these out in two ways over its versions."""
    if "arguments" in node:
        return [a["expression"] for a in node["arguments"]]
    return node.get("children") or []


def _constant(node: dict[str, Any]) -> tuple[bool, Any]:
    if node.get("class") != "CONSTANT":
        return False, None
    if "literal" in node:
        kind, text = node["literal"].get("kind"), node["literal"].get("text")
        return True, None if kind == "NULL" else text if kind == "STRING" else float(text) if kind == "NUMERIC" or "." in str(text) else int(text)
    value = node["value"]
    return True, None if value.get("is_null") else value.get("value")


def _walk(node: Any) -> Any:
    if isinstance(node, dict):
        yield node
        for v in node.values():
            yield from _walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v)


class Query:
    def __init__(self, counter: Counter, sql: str) -> None:
        self.counter, self.con = counter, counter.con()
        parsed = json.loads(self.con.execute("SELECT json_serialize_sql(?)", [sql]).fetchone()[0])
        if parsed.get("error"):
            raise Unreadable("it can't be parsed")
        self.node = parsed["statements"][0]["node"]
        self.tables = [str(n["table_name"]) for n in _walk(self.node) if n.get("type") == "BASE_TABLE"]
        self.joins = [n for n in _walk(self.node) if n.get("type") == "JOIN"]
        self.steps = [m["key"] for m in (self.node.get("cte_map") or {}).get("map") or [] if isinstance(m, dict) and "key" in m]

    # ---------- the guards, for every query ----------

    def faults(self) -> list[str]:
        return [*self._made_up_values(), *self._doubled()]

    def _made_up_values(self) -> list[str]:
        """A filter on a value that isn't in the data returns nothing, or everything but it, and looks like an answer."""
        out = []
        for n in _walk(self.node):
            column, values = None, []
            if n.get("class") == "COMPARISON" and n.get("type") in ("COMPARE_EQUAL", "COMPARE_NOTEQUAL"):
                column, values = n["left"], [n["right"]]
            elif n.get("type") in ("COMPARE_IN", "COMPARE_NOT_IN"):
                column, *values = _children(n)
            if not column or column.get("class") != "COLUMN_REF":
                continue
            name = column["column_names"][-1].lower()
            known = self._values(name)
            for v in values:
                ok, value = _constant(v)
                if ok and known is not None and isinstance(value, str) and value not in known:
                    out.append(f"it filters {name} on {value!r}, which isn't in the data")
        return out

    def _values(self, name: str) -> set[str] | None:
        if name in ("department", "agency", "sub_agency"):
            return {r[0] for r in self.con.execute("SELECT name FROM proof.labels WHERE kind = ?", [name[0] if name != "sub_agency" else "o"]).fetchall()}
        expression = COLUMNS.get(name) or ONLY["gone"].get(name) or ONLY["joined"].get(name)
        if not expression or name in ("retirement_risk", "occupational_series_code"):
            return None
        table = "gone" if name in ONLY["gone"] else "joined" if name in ONLY["joined"] else "staff"
        return {str(r[0]) for r in self.con.execute(f"SELECT DISTINCT {expression} FROM proof.{table}").fetchall()} | {"UNSPECIFIED", "Unspecified", "Other Accession"}

    def _doubled(self) -> list[str]:
        """A join has to match each person at most once, or every person on the other side is counted again."""
        out = []
        people = {"staff", "gone", "joined"}
        for j in self.joins:
            sides = [s for s in (j.get("left") or {}, j.get("right") or {}) if s.get("type") == "BASE_TABLE"]
            raw = [s for s in sides if PEOPLE.get(str(s["table_name"]), ("",))[0] in people]
            if len(raw) == 2:
                out.append("it joins two lists of people to each other, which counts people more than once")
            elif len(raw) == 1 and len(sides) == 2:
                other = next(s for s in sides if s is not raw[0])
                keys = self._keys(j, str(other.get("alias") or other["table_name"]))
                name = str(other["table_name"])
                if name in self.steps or not keys:
                    continue
                held = {"occupation_enrichment", "dim_occupation", "v_fevs_subagency", "v_fevs_history", "v_ai_tasks"}
                if name in held:
                    real = {"dim_occupation": "occupation_enrichment", "v_fevs_subagency": "fevs_subagency", "v_fevs_history": "fevs_history_department", "v_ai_tasks": "occupation_ai_tasks"}.get(name, name)
                    rows, distinct = self.con.execute(f"SELECT count(*), count(DISTINCT ({', '.join(keys)})) FROM {real}").fetchone()
                    if rows != distinct and not self._one_year():
                        out.append(f"it joins people to {name}, which matches some of them {rows / distinct:.1f} times over")
        return out

    def _one_year(self) -> bool:
        return any(n.get("class") == "COLUMN_REF" and n["column_names"][-1].lower() in ("survey_year", "task_rank") for n in _walk(self.node.get("where_clause")) if isinstance(n, dict))

    @staticmethod
    def _keys(join: dict[str, Any], alias: str) -> list[str]:
        if join.get("using_columns"):
            return [str(c) for c in join["using_columns"]]
        out = []
        for n in _walk(join.get("condition")):
            if n.get("class") == "COLUMN_REF" and len(n["column_names"]) == 2 and n["column_names"][0].lower() == alias.lower():
                out.append(n["column_names"][1])
        return out

    def spec(self) -> Spec:
        """The request in plain terms: whom the query is limited to, whom it leaves out, its dates and its groups."""
        agencies: list[str] = []
        bureaus: list[str] = []
        work: list[str] = []
        never: list[tuple[str, tuple[Any, ...]]] = []
        first, last = FIRST, LAST
        by_name = {(k, n): c for k, c, n in self.con.execute("SELECT kind, code, name FROM proof.labels").fetchall()}
        kinds = {"department_code": "d", "department": "d", "sub_agency_code": "o", "sub_agency": "o", "agency_code": "a", "agency": "a", "major_function": "work"}
        top = self.node.get("where_clause") or {}
        for part in _children(top) if top.get("type") == "CONJUNCTION_AND" else [top] if top else []:
            column, values, keep = None, [], True
            if part.get("class") == "COMPARISON":
                column, values, keep = part["left"], [part["right"]], part["type"] != "COMPARE_NOTEQUAL"
            elif part.get("type") in ("COMPARE_IN", "COMPARE_NOT_IN"):
                column, *values = _children(part)
                keep = part["type"] == "COMPARE_IN"
            elif part.get("class") == "BETWEEN":
                column, values = part["input"], [part["lower"], part["upper"]]
            if not column or column.get("class") != "COLUMN_REF":
                continue
            name, said = column["column_names"][-1].lower(), [v for ok, v in map(_constant, values) if ok]
            if name == "period" and said:
                how, said = part.get("type"), sorted(str(x) for x in said)
                if how in ("COMPARE_GREATERTHAN", "COMPARE_GREATERTHANOREQUALTO"):  # "> '202601'" starts in February
                    first = max(first, shift(said[0], 1) if how == "COMPARE_GREATERTHAN" else said[0])
                elif how in ("COMPARE_LESSTHAN", "COMPARE_LESSTHANOREQUALTO"):
                    last = min(last, shift(said[0], -1) if how == "COMPARE_LESSTHAN" else said[0])
                elif keep:
                    first, last = max(first, said[0]), min(last, said[-1])
            elif name in kinds and said:
                kind = kinds[name]
                codes = [by_name.get((kind, str(v)), str(v)) for v in said]
                if not keep:
                    never.append((kind, tuple(codes)))
                else:
                    {"d": agencies, "o": bureaus, "work": work, "a": agencies}[kind].extend(codes if kind != "a" else [])
        groups = [kinds.get(n["column_names"][-1].lower(), COLUMNS.get(n["column_names"][-1].lower(), "")) for n in self.node.get("select_list") or [] if n.get("class") == "COLUMN_REF"]
        by = next((g for g in groups if g in ("d", "o", "a", "work", "s", "state")), "month" if "p" in groups else next((g for g in groups if g), ""))
        jobs = tuple(("s", tuple(str(v) for v in said)) for said in self._jobs(top))
        return Spec(by=by, more=jobs, agencies=tuple(agencies), bureaus=tuple(bureaus), work=tuple(work), never=tuple(never), first=max(first, shift(FIRST, 1)), last=last, base=shift(first, -1) if first > FIRST else FIRST)

    def bureaus(self) -> list[frozenset[str]]:
        """The bureaus each of this query's agency tests lets in, in every step of it. "sub_agency LIKE '%NAVY%'" is three of the Navy's twenty."""
        places = {"department_code", "department", "agency_code", "agency", "sub_agency_code", "sub_agency"}
        tests: list[list[dict[str, Any]]] = []
        for n in _walk(self.node):
            if n.get("type") == "SELECT_NODE" and (top := n.get("where_clause")):
                tests.append(_children(top) if top.get("type") == "CONJUNCTION_AND" else [top])
            if n.get("class") == "CASE":
                tests += [[c["when_expr"]] for c in n["case_checks"]]
        out, held = [], getattr(self, "table", "staff")
        self.table = "staff"
        for parts in tests:
            mine = [p for p in parts if (seen := {n["column_names"][-1].lower() for n in _walk(p) if n.get("class") == "COLUMN_REF"}) and seen <= places]
            if mine:
                self.params = []
                try:
                    where = " AND ".join(self._sql(p) for p in mine)
                    out.append(frozenset(r[0] for r in self.con.execute(f"SELECT DISTINCT o FROM proof.names WHERE {where}", self.params).fetchall()))
                except (Unreadable, KeyError, TypeError):
                    continue
        self.table = held
        return out

    def _jobs(self, top: dict[str, Any]) -> list[list[Any]]:
        """Occupations the query is limited to, by code or by name."""
        out = []
        for part in _walk(top):
            if part.get("class") in ("COMPARISON", "FUNCTION") or part.get("type") == "COMPARE_IN":
                parts = [part["left"], part["right"]] if "left" in part else _children(part)
                if parts and parts[0].get("class") == "COLUMN_REF" and parts[0]["column_names"][-1].lower() in ("occupational_series_code", "occupational_series"):
                    out.append([v for ok, v in map(_constant, parts[1:]) if ok])
        return out

    def kinds(self) -> list[set[tuple[str, bool]]]:
        """The kinds of exit or hire each returned number is made of. Empty when they are on rows of their own, or can't be told."""
        if self.table not in ("gone", "joined") or any(n.get("class") == "COLUMN_REF" and n["column_names"][-1].lower() in KINDS for n in self.node["select_list"]):
            return []
        flag, out = "deferred" if self.table == "gone" else "pathways", []
        for item in self.node["select_list"]:
            for call in (n for n in _walk(item) if n.get("class") == "FUNCTION" and n.get("function_name") in ("sum", "count", "count_star")):
                self.params = []
                limits = [self._sql(call["filter"])] if call.get("filter") else []
                for case in (c for c in _children(call) if c.get("class") == "CASE"):
                    limits.append("(" + " OR ".join(self._sql(w["when_expr"]) for w in case["case_checks"]) + ")")
                if self.node.get("where_clause"):
                    limits.append(self._sql(self.node["where_clause"]))
                out.append({(str(a), bool(b)) for a, b in self.con.execute(f"SELECT DISTINCT how, {flag} FROM proof.{self.table} WHERE {' AND '.join(limits or ['true'])}", self.params).fetchall()})
        return out

    def word(self, kinds: set[tuple[str, bool]]) -> str:
        """What a mix of exits or hires is called."""
        hows = {how for how, _ in kinds}
        if self.table == "joined":
            return "hires"
        if kinds and all(flag for _, flag in kinds):
            return "deferred resignations"
        return {("quit",): "quits", ("retired",): "retirements", ("laid off",): "layoffs"}.get(tuple(hows), "involuntary exits" if hows <= {"laid off", "let go"} else "exits") if hows else ""

    def traits(self, *parts: str) -> set[str]:
        """The traits this query looks at in those parts of it, as ledger columns."""
        used = {n["column_names"][-1].lower() for n in _walk([self.node.get(p) for p in parts]) if n.get("class") == "COLUMN_REF"}
        return ({COLUMNS[c] for c in used if c in COLUMNS and c != "retirement_risk"} | ({"near"} if "retirement_risk" in used else set()) | ({"service"} if "service_years" in used else set()) | (used & {"pay_plan_code", "grade", "veteran_indicator"}) | ({"kind"} if used & KINDS else set()))

    # ---------- the second count ----------

    def again(self, bureau: str | None) -> tuple[list[str], dict[tuple[Any, ...], dict[str, Any]], list[str]]:
        """(group columns, {group: {column: value}}, value columns), counted from the ledger."""
        n = self.node
        source = n.get("from_table") or {}
        if n.get("type") != "SELECT_NODE" or self.steps or source.get("type") != "BASE_TABLE" or str(source["table_name"]) not in PEOPLE:
            raise Unreadable("a query with steps or joins")
        self.table, month = PEOPLE[str(source["table_name"])]
        self.params: list[Any] = []
        items = n["select_list"]
        names = [str(i.get("alias") or (i.get("column_names") or [""])[-1] or self._printed(i)) for i in items]
        grouped = {i for i, item in enumerate(items) if not self._sums(item)}
        for g in n.get("group_expressions") or []:
            ok, at = _constant(g)
            if ok and int(at) - 1 not in grouped:
                raise Unreadable("a grouping that isn't in the result")
        select = [self._sql(i) for i in items]
        where = ["true"]
        if n.get("where_clause"):
            where.append(self._sql(n["where_clause"]))
        if month:
            where.append(f"p = '{month}'")
        if bureau:
            where.append("o = ?")
            self.params.append(bureau)
        keys = ", ".join(str(i + 1) for i in sorted(grouped))
        rows = self.con.execute(f"SELECT {', '.join(select)}, sum(n) AS __people FROM proof.{self.table} WHERE {' AND '.join(where)}" + (f" GROUP BY {keys}" if keys else ""), self.params).fetchall()
        key_names, value_names = [names[i] for i in sorted(grouped)], [names[i] for i in range(len(names)) if i not in grouped]
        return key_names, {tuple(r[i] for i in sorted(grouped)): {**dict(zip(names, r)), "__people": r[-1]} for r in rows}, value_names

    @staticmethod
    def _printed(item: dict[str, Any]) -> str:
        return str(item.get("function_name") or "value")

    @staticmethod
    def _sums(node: Any) -> bool:
        return any(n.get("class") == "FUNCTION" and n.get("function_name") in ("sum", "count", "count_star", "avg", "median", "min", "max", "quantile_cont", "any_value") for n in _walk(node))

    def _sql(self, n: dict[str, Any]) -> str:
        kind, type_ = n.get("class"), n.get("type")
        if kind == "CONSTANT":
            ok, value = _constant(n)
            self.params.append(value)
            return "?" if isinstance(value, str) else self._bare(value)
        if kind == "COLUMN_REF":
            name = n["column_names"][-1].lower()
            if name == "cnt":
                return "n"
            if name in ("department", "agency", "sub_agency"):
                return _NAMED({"department": "d", "agency": "a", "sub_agency": "o"}[name], {"department": "d", "agency": "a", "sub_agency": "o"}[name])
            if name == "occupational_series":
                return "(SELECT max(name) FROM proof.jobs j WHERE j.s = proof." + self.table + ".s)"
            expression = COLUMNS.get(name) or ONLY[self.table].get(name)
            if not expression or name == "bargaining_unit_status" and self.table != "staff":
                raise Unreadable(f"the column {name}")
            return expression
        if kind == "COMPARISON" and type_ in COMPARE and n["left"].get("class") == "COLUMN_REF" and n["left"]["column_names"][-1].lower() == "service_years":
            ok, years = _constant(n["right"])
            marks = {floor: band for floor, band in codes.SERVICE}
            if not ok or years not in marks or type_ not in ("COMPARE_GREATERTHANOREQUALTO", "COMPARE_LESSTHAN"):
                raise Unreadable("years of service that don't fall on a band's edge")
            bands = [band for floor, band in marks.items() if (floor >= years) == (type_ == "COMPARE_GREATERTHANOREQUALTO")]
            return "(service IN (" + ", ".join(f"'{b}'" for b in bands) + "))"
        if kind == "COMPARISON" and type_ in COMPARE:
            return f"({self._sql(n['left'])} {COMPARE[type_]} {self._sql(n['right'])})"
        if kind == "CONJUNCTION":
            return "(" + (" AND " if type_ == "CONJUNCTION_AND" else " OR ").join(self._sql(c) for c in _children(n)) + ")"
        if kind == "BETWEEN":
            return f"({self._sql(n['input'])} BETWEEN {self._sql(n['lower'])} AND {self._sql(n['upper'])})"
        if kind == "OPERATOR":
            parts = [self._sql(c) for c in _children(n)]
            if type_ in ("COMPARE_IN", "COMPARE_NOT_IN"):
                return f"({parts[0]} {'NOT ' if 'NOT' in type_ else ''}IN ({', '.join(parts[1:])}))"
            if type_ in ("OPERATOR_IS_NULL", "OPERATOR_IS_NOT_NULL"):
                return f"({parts[0]} IS {'NOT ' if 'NOT' in type_ else ''}NULL)"
            if type_ == "OPERATOR_NOT":
                return f"(NOT {parts[0]})"
            if type_ == "OPERATOR_COALESCE":
                return f"coalesce({', '.join(parts)})"
        if kind == "CASE":
            whens = " ".join(f"WHEN {self._sql(c['when_expr'])} THEN {self._sql(c['then_expr'])}" for c in n["case_checks"])
            return f"(CASE {whens} ELSE {self._sql(n['else_expr'])} END)"
        if kind == "CAST":
            return f"({self._sql(n['child'])})::DOUBLE"
        if kind == "FUNCTION" and not n.get("distinct"):
            name, parts = n["function_name"], _children(n)
            only = f" FILTER ({self._sql(n['filter'])})" if n.get("filter") and name in ("sum", "count", "count_star") else ""
            if name == "count_star" or name == "count" and not parts:
                return f"sum(n){only}"
            if name == "sum":
                return f"{self._weighted(parts[0], only)}"
            if name in SAFE:
                said = [self._sql(p) for p in parts]
                word = SAFE[name]
                return f"({said[0]} {word} {said[1]})" if not word.isalpha() or "LIKE" in word else f"{word}({', '.join(said)})"
        raise Unreadable(f"{(n.get('function_name') or type_ or kind)}")

    def _weighted(self, part: dict[str, Any], only: str) -> str:
        """sum(cnt), or sum of a CASE that ends in cnt or 1. A ledger row is several people, so a 1 stands for all of them."""
        if part.get("class") == "COLUMN_REF" and part["column_names"][-1].lower() == "cnt":
            return f"sum(n){only}"
        if part.get("class") == "CASE":
            def worth(x: dict[str, Any]) -> str:
                ok, value = _constant(x)
                if ok and value in (0, 1, None):
                    return "n" if value == 1 else "0"
                if x.get("class") == "COLUMN_REF" and x["column_names"][-1].lower() == "cnt":
                    return "n"
                raise Unreadable("a sum of something other than people")
            whens = " ".join(f"WHEN {self._sql(c['when_expr'])} THEN {worth(c['then_expr'])}" for c in part["case_checks"])
            return f"sum(CASE {whens} ELSE {worth(part['else_expr'])} END){only}"
        raise Unreadable("a sum of something other than people")

    def _bare(self, value: Any) -> str:
        self.params.pop()
        return "NULL" if value is None else repr(value)


def recount(counter: Counter, sql: str, result: dict[str, Any], bureau: str | None) -> tuple[Verdict | None, str]:
    """(the verdict, or None when it can't be counted twice, and what stopped it)."""
    v = Verdict()
    try:
        q = Query(counter, sql)
    except Unreadable as exc:
        return None, str(exc)
    v.wrong += q.faults() if result.get("rows") else []  # with nothing found, the app already tells the model which values exist
    v.bureaus = q.bureaus() if not v.wrong else []
    if q.node.get("type") == "SELECT_NODE" and not q.steps:
        v.spec, v.only, v.uses = q.spec(), q.traits("where_clause"), q.traits("where_clause", "select_list")
    if v.wrong:
        return v, ""
    try:
        keys, truth, values = q.again(bureau)
    except (Unreadable, KeyError, IndexError, TypeError) as exc:
        v.skipped.add("the rest")
        return (v if v.spec or v.bureaus else None), str(exc)
    except Exception as exc:  # the ledger refused what the parser let through: a limit of the check, not of the answer
        return None, type(exc).__name__
    try:
        v.kinds = q.kinds()
        if len(v.kinds) == len(values):
            v.about = {name: q.word(k) for name, k in zip(values, v.kinds)}
    except (Unreadable, KeyError, TypeError):
        v.kinds = []
    renamed = {n for (n,) in q.con.execute("SELECT name FROM proof.labels WHERE (kind, code) IN (SELECT (kind, code) FROM proof.labels GROUP BY kind, code HAVING count(*) > 1)").fetchall()}
    for r in result.get("rows") or []:
        key = tuple(r.get(k) for k in keys)
        if any(x in renamed for x in key):
            v.skipped.add("the rest")  # a bureau OPM renamed during the year has a row under each name here, and one in the second count
            continue
        mine = truth.get(key)
        if mine is None:
            mine = next((m for k, m in truth.items() if all(str(a) == str(b) for a, b in zip(k, key))), None)
        label = " / ".join(str(x) for x in key) or "the total"
        if mine is None:
            if all(x is None for x in r.values()):
                continue
            v.wrong.append(f"{label} is in the result, and nobody fits it")
            continue
        for name in values:
            shown = r.get(name)
            if shown is None or not isinstance(shown, (int, float)):
                continue
            v.cells += 1
            true = mine[name]
            places = len(str(shown).split(".")[1]) if isinstance(shown, float) and "." in str(shown) and "e" not in str(shown) else 0
            if isinstance(shown, int) and 0 < shown < 5 and mine["__people"] >= 0 and name.lower() not in ("rank", "n_groups"):
                v.leaks.append(f"{name} for {label} is a count under five")
            elif true is None or not same(shown, float(true), min(places, 6)) and abs(float(shown) - float(true)) > 1e-6 * max(1, abs(float(true))):
                v.wrong.append(f"{name} for {label}: shown {hidden_label(shown)}, counted again {hidden_label(None if true is None else float(true))}")
    return v, ""
