"""Where the checks sit. The app's engine is wrapped, so nothing it returns reaches an answer, a chart, a table, a file or a
pin before the same people have been counted a second time."""
from __future__ import annotations

import contextvars
import json
import re
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from . import count, sql
from .ask import ELSEWHERE, STATES, Asked, Reader, left_unasked, objections, plain, wrong_people
from .codes import AGENCIES
from .count import FIGURES, Counter, People, Spec, Verdict, window
from .words import CLAIM, LABELS, NOBODY, SENTENCES, Book, Fact, Table, drop, families_shown, plainly, read_csv, read_prose, read_visual

COLUMN = {"department": "d", "agency": "a", "sub_agency": "o", "major_function": "work", "state": "state", "series": "s", "sub_function": "s",
          # the app's own names for the groups people are split into, by tool argument and by column
          "grade_band": "band", "seniority_tier": "band", "tenure_band": "service", "stem_category": "stem", "stem_occupation_type": "stem", "supervisor_tier": "role", "supervisory_tier": "role",
          "education_tier": "degree", "education_level_bracket": "degree", "age_band": "age", "age_bracket": "age", "work_schedule": "hours", "work_schedule_group": "hours",
          "appointment_type": "lasting", "appointment_stability": "lasting", "patco": "category", "occupational_category": "category", "bargaining_unit": "member", "bargaining_unit_status": "member",
          "duty_state": "state", "locality_pay_area": "place"}
RISING = {"net_change_pct", "net_change"}  # sorted smallest first unless the request says otherwise
NOT_YET = {"query_pay_analysis": "pay", "query_payroll_impact": "payroll", "query_fevs_climate": "survey scores", "query_fevs_history": "survey scores", "query_skills_ai": "AI exposure and skills", "query_ai_tasks": "AI tasks",
           "query_bureau_scatter": "the survey comparison", "run_driver_attribution": "the statistical model", "run_bureau_diagnostic": "the statistical model", "run_threshold_analysis": "the statistical model",
           "run_governed_sql": "a custom query", "run_sql_fallback": "a custom query"}


class CheckFailed(RuntimeError):
    """The second count didn't match, or the answer was to a different question."""

    def __init__(self, kind: str, why: list[str], said: str = "") -> None:
        super().__init__(f"{kind}: {'; '.join(why[:3])}")
        self.kind, self.why, self.said = kind, why, said


@dataclass
class Call:
    """One table the app fetched, and what the second count made of it."""
    tool: str
    args: dict[str, Any]
    role: Any
    result: dict[str, Any]
    verdict: Verdict | None
    unchecked: str = ""


@dataclass
class Watch:
    calls: list[Call] = field(default_factory=list)
    seconds: float = 0.0
    failed: CheckFailed | None = None

    def of(self, result: Any) -> Call | None:
        return next((c for c in self.calls if c.result is result), None)


_now: contextvars.ContextVar[Watch | None] = contextvars.ContextVar("proof_watch", default=None)


@contextmanager
def watch() -> Iterator[Watch]:
    """Everything fetched while one answer is being made. A watch inside a watch adds to the same one."""
    if (already := _now.get()) is not None:
        yield already
        return
    w = Watch()
    token = _now.set(w)
    try:
        yield w
    finally:
        _now.reset(token)


def stop_if_failed() -> None:
    if (w := _now.get()) is not None and w.failed:
        raise w.failed


def _scope(role: Any, args: dict[str, Any]) -> dict[str, tuple[str, ...]]:
    """Who the request covers: what it names, and never more than the role may see."""
    bureaus = tuple(args.get("sub_agency_codes") or ())
    if role.scope_level != "enterprise":
        bureaus = (role.scope_value,)
    return {"agencies": tuple(args.get("department_codes") or ()), "bureaus": bureaus, "work": tuple(args.get("major_functions") or ())}


def _order(args: dict[str, Any], default: str) -> tuple[str, bool]:
    sort = args.get("sort_by") or default
    if (o := str(args.get("sort_order") or "").lower()) in ("asc", "desc"):
        return sort, o == "desc"
    return sort, not (sort in RISING and not args.get("positive_only"))


def _fits(args: dict[str, Any], by: str, sort: str) -> Callable[[People], bool]:
    """Which groups belong in the table, from what was asked for."""
    if args.get("positive_only"):
        return lambda c: c["now"] > c["was"] >= 25 and c["now"] >= 5
    if args.get("min_headcount") is not None:
        floor = max(5, int(args["min_headcount"]))
        return lambda c: c["now"] >= floor
    if by == "o" and sort not in ("headcount", "hires", "separations", "drp_exits", "core_vol_quits", "core_retirements", "reductions_in_force") and not args.get("sub_agency_codes"):
        tiny = 50 if sort not in ("net_change", "span_of_control", "span_shift", "avg_annual_pay", "early_career_share_pct", "senior_band_pct") else 0
        return lambda c: c["now"] >= 5 and max(c["now"], c["was"]) >= tiny
    return lambda c: c["now"] > 0 or c["was"] > 0


def _share(whole: float) -> tuple[Callable[[People], float | None], int, tuple[str, ...]]:
    return (lambda c: count._of(c["now"], whole), 1, ("now",))


class Checked:
    """The app's engine, with every answer counted twice on the way out."""

    def __init__(self, engine: Any) -> None:
        self.__dict__["_engine"] = engine
        self.__dict__["_counter"] = Counter(engine.db_path)

    def __getattr__(self, name: str) -> Any:
        held = getattr(self._engine, name)
        if not callable(held) or not name.startswith(("query_", "run_")):
            return held

        def call(role: Any, *args: Any, **kwargs: Any) -> Any:
            result = held(role, *args, **kwargs)
            started = time.perf_counter()
            if name == "run_bureau_diagnostic" and args:
                kwargs = {"sub_agency_code": args[0], **kwargs}
            stopped = ""
            if name in ("run_governed_sql", "run_sql_fallback") and isinstance(result, dict):
                verdict, stopped = sql.recount(self._counter, str(kwargs.get("sql") or (args[0] if args else "")), result, role.scope_value if role.scope_level != "enterprise" else None)
            else:
                try:
                    verdict = self.recount(name, role, kwargs, result) if isinstance(result, dict) else None
                except CheckFailed:
                    raise
                except Exception as exc:  # the check itself broke. The answer goes out marked as not checked, and someone hears about it
                    verdict = None
                    log("broke", tool=name, args=kwargs, why=[f"{type(exc).__name__}: {str(exc)[:300]}"])
            why = "" if verdict and not verdict.skipped else NOT_YET.get(name, "") if verdict is None else ", ".join(sorted({count.UNCOUNTED.get(k, NOT_YET.get(name, "")) for k in verdict.skipped} - {""}))
            if (w := _now.get()) is not None:
                w.calls.append(Call(name, dict(kwargs), role, result, verdict, why))
                w.seconds += time.perf_counter() - started
            if verdict and not verdict.ok:
                bad = CheckFailed("leak" if verdict.leaks and not verdict.wrong else "count", verdict.leaks[:1] + verdict.wrong[:4], verdict.spec.said() if verdict.spec else "")
                if w is not None:
                    w.failed = bad  # an error on its way through a tool server can lose its type, so it is also kept here
                raise bad
            return result

        return call

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._engine, name, value)

    # ---------- what each request means ----------

    def recount(self, name: str, role: Any, a: dict[str, Any], result: dict[str, Any]) -> Verdict | None:
        k = self._counter
        if name == "query_workforce_cut":
            column = COLUMN.get(a.get("dimension", ""), "")
            if a.get("dimension") == "ai_exposure_tier" or not column:
                return None
            if a.get("dimension") in ("state", "series"):
                return self._ends(role, a, result, column, 80, events=bool(a.get("include_attrition")))
            return self._parts(role, {**a, "cut_type": a["dimension"]}, result) if a.get("include_attrition") and column != "member" else self._snapshot(role, a, result, 80)
        if name == "query_engineers":
            return self._engineers(role, a, result)
        if name == "query_snapshot_cut":
            return self._snapshot(role, a, result, 20)
        if name == "query_monthly_cut_attrition":
            return self._parts(role, a, result)
        if name == "query_workforce_summary":
            group = a.get("group_by") or "department"
            by = COLUMN.get(group, "d")
            base, first, last = window(a.get("window"), a.get("start_period"), a.get("end_period"))
            spec = Spec(by=by, base=base, first=first, last=last, **_scope(role, a))
            self._dated(result, spec)
            sort, down = _order(a, "headcount")
            if group in ("state", "series"):
                return self._ends(role, a, result, by, 20, events=True)
            return k.rows(spec, result, limit=int(a.get("limit") or 20), sort=sort, desc=down, keep=_fits(a, by, sort), totals=True)
        if name == "query_monthly_trend":
            base, first, last = window(a.get("window") or "13m")
            who = _scope(role, a)
            split = "o" if len(a.get("sub_agency_codes") or ()) > 1 and not who["work"] else "d" if len(a.get("department_codes") or ()) > 1 else ""
            return k.months(Spec(by="month", split=split, base=base, first=first if a.get("window") else base, last=last, **who), result)
        if name == "query_restructuring_impact":
            drain = lambda gone, was: (lambda c: count._of(c[gone] / c["left"], c[was] / c["was"], 1) if c["left"] and c[was] else None)  # noqa: E731
            figures = {**{f: FIGURES[f] for f in ("headcount", "hc_start", "net_change", "net_change_pct", "backfill_ratio", "change_not_in_records")}, "drp_takeup_pct": (FIGURES["drp_takeup_pct"][0], 1, ("deferred",)),
                       "involuntary_rif_pct": (FIGURES["involuntary_rif_pct"][0], 1, ("let_go",)), "stem_drain_ratio": (drain("left_stem", "stem_was"), 2, ()), "senior_drain_ratio": (drain("left_senior", "senior_was"), 2, ()),
                       "restructuring_impact_score": (lambda c: .45 * max(0, -(FIGURES["net_change_pct"][0](c) or 0)) + .35 * (FIGURES["drp_takeup_pct"][0](c) or 0) + .2 * (FIGURES["involuntary_rif_pct"][0](c) or 0), 1, ())}
            sort = a.get("sort_by") or "restructuring_impact_score"
            down = str(a.get("sort_order") or ("asc" if sort in ("backfill_ratio", "net_change_pct") else "desc")).lower() == "desc"
            return k.rows(Spec(by="o", **_scope(role, a)), result, limit=int(a.get("limit") or 15), sort=sort, desc=down, keep=lambda c: c["was"] >= 250, figures=figures)
        if name == "query_pay_analysis":
            by = COLUMN.get(a.get("cut_by") or "department")
            return None if not by else self._some(role, a, result, by, ("headcount",), ends=True)
        if name == "query_payroll_impact":
            base, first, last = window(a.get("window"), a.get("start_period"), a.get("end_period"))
            more = {"total_seps": FIGURES["separations"], "total_hires": FIGURES["hires"]}
            return self._some(role, a, result, COLUMN.get(a.get("group_by") or "department", "d"), ("headcount", "drp_exits"), more, dates=(base, first, last))
        if name == "query_skills_ai" and (by := COLUMN.get(a.get("group_by") or "major_function")):
            return self._some(role, a, result, by, ("headcount", "core_vol_attrition_pct", "drp_takeup_pct", "hiring_rate_pct", "net_change_pct"))
        return None

    def _dated(self, result: dict[str, Any], spec: Spec) -> None:
        if (said := result.get("period_months")) and tuple(said) != (spec.base, spec.first, spec.last):
            raise CheckFailed("count", [f"the table covers {said[1]} to {said[2]}, and the request was for {spec.first} to {spec.last}"], spec.said())

    def _snapshot(self, role: Any, a: dict[str, Any], result: dict[str, Any], limit: int) -> Verdict:
        column = COLUMN.get(a.get("dimension", ""), "band")
        spec = Spec(by=column, **_scope(role, a))
        size = int(a.get("limit") or limit)
        counted = self._counter.count(spec)
        whole = sum(sorted((c["now"] for c in counted[0].values()), reverse=True)[:size]) or 1
        return self._counter.rows(spec, result, counted=counted, limit=size, keep=lambda c: c["now"] > 0, figures={**FIGURES, "share_pct": _share(whole)}, by_name=True)

    def _engineers(self, role: Any, a: dict[str, Any], result: dict[str, Any]) -> Verdict:
        """Engineers are people in engineering occupations, architects left out. Everyone else in that line of work is counted beside them."""
        k, scope = self._counter, _scope(role, a)
        design = tuple(sorted({key[2:] for key, names in k.labels()["any"].items() if key.startswith("s:") and any("ARCHITECTURE" in n for n in names)}))
        work, one = ("Engineering & Architecture",), Spec(**{**scope, "work": ()})
        total = lambda s: sum(c["now"] for c in k.count(s)[0].values())  # noqa: E731
        truth = {"engineers": total(Spec(**{**scope, "work": work}, more=(("stem", ("ENGINEERING OCCUPATIONS",)),), never=(("s", design),))), "engineering_jobs": total(Spec(**{**scope, "work": work})), "now": total(one)}
        v = Verdict(spec=Spec(**{**scope, "work": work}), truth={None: truth}, figures={"headcount": (lambda c: c["now"], 0, ("now",)), "engineers": (lambda c: c["engineers"], 0, ("engineers",)), "engineering_jobs": (lambda c: c["engineering_jobs"], 0, ("engineering_jobs",)),
                                                            "share_pct": (lambda c: count._of(c["engineers"], c["now"]), 1, ("engineers",))})
        count._cells(v, result["rows"][0], truth, "the group", v.figures)
        return v

    def _parts(self, role: Any, a: dict[str, Any], result: dict[str, Any]) -> Verdict | None:
        column = COLUMN.get(a.get("cut_type") or "seniority_tier")
        if not column:
            return None
        base, first, last = window(a.get("window"), a.get("start_period"), a.get("end_period"))
        spec = Spec(by=column, base=base, first=first, last=last, **_scope(role, a))
        self._dated(result, spec)
        return self._counter.rows(spec, result, keep=lambda c: c["now"] > 0, by_name=True, blank="Unspecified")

    def _ends(self, role: Any, a: dict[str, Any], result: dict[str, Any], column: str, limit: int, *, events: bool) -> Verdict:
        spec = Spec(by=column, **_scope(role, a))
        counted = self._counter.count(spec)
        whole = sum(c["now"] for c in counted[0].values())
        sort, down = _order(a, "headcount")
        keep = _fits(a, "", sort)
        floor = 5 if sort != "headcount" and sort in FIGURES and not a.get("positive_only") and a.get("min_headcount") is None else 1
        return self._counter.rows(spec, result, counted=counted, limit=int(a.get("limit") or limit), sort=sort if sort in FIGURES and events else "headcount", desc=down, figures={**FIGURES, "share_pct": _share(whole)}, keep=lambda c: c["now"] >= floor and keep(c))

    def _some(self, role: Any, a: dict[str, Any], result: dict[str, Any], by: str, names: tuple[str, ...], more: dict[str, Any] | None = None, *, dates: tuple[str, str, str] | None = None, ends: bool = False) -> Verdict:
        """The counts of people inside a table whose other columns aren't covered yet."""
        base, first, last = dates or window("13m")
        spec = Spec(by=by, base=base, first=first, last=last, **_scope(role, a))
        v = self._counter.rows(spec, result, limit=0 if result.get("rows") else None, sort="", keep=lambda c: False, figures={**{n: FIGURES[n] for n in names}, **(more or {})}, by_name=by not in ("d", "a", "o", "s", "work"))
        v.skipped.add("the rest")
        return v


# ---------- the whole answer ----------

# Columns every summary carries, that answer for a trait when the words use them.
ANSWERED_BY = {"permanent_pct": "lasting", "permanent_pct?": "permanent", "union_coverage_pct": "member", "union_coverage_pct?": "union", "adv_degree_pct": "degree", "adv_degree_pct?": "degree", "stem_pct": "stem", "stem_pct?": "stem",
               "stem_drain_ratio": "stem", "stem_drain_ratio?": "stem", "senior_drain_ratio": "band", "senior_drain_ratio?": "senior", "senior_band_pct": "band", "senior_band_pct?": "senior|gs",
               "manager_share_pct": "role", "manager_share_pct?": "manager|supervisor", "avg_tenure_yrs": "service", "avg_tenure_yrs?": "years of service|tenure"}
SORRY = {
    "count": "I counted this twice and got two different numbers, so I'm not showing either one. It's been logged for someone to look at.",
    "leak": "I can't show that one. It would give away a group of under five people.",
    "question": "I'm not showing the answer I got, because {why}.",
}


def _numbers(node: Any) -> Iterator[float]:
    if isinstance(node, bool) or node is None:
        return
    if isinstance(node, (int, float)):
        yield abs(float(node))
    elif isinstance(node, dict):
        for v in node.values():
            yield from _numbers(v)
    elif isinstance(node, list):
        for v in node:
            yield from _numbers(v)


def _texts(node: Any) -> Iterator[str]:
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for v in node.values():
            yield from _texts(v)
    elif isinstance(node, list):
        for v in node[:60]:
            yield from _texts(v)


class Gate:
    """The last thing between an answer and the person who asked."""

    def __init__(self, engine: Checked, short: Callable[[str], str]) -> None:
        self.engine, self.short = engine, short
        self._reader: Reader | None = None

    @property
    def counter(self) -> Counter:
        return self.engine._counter

    @property
    def reader(self) -> Reader:
        if self._reader is None:
            self._reader = Reader(self.counter.labels())
        return self._reader

    def _specs(self, calls: list[Call]) -> list[Spec]:
        out = []
        for c in calls:
            if c.verdict and c.verdict.spec:
                out.append(c.verdict.spec)
            elif c.tool not in ("run_governed_sql", "run_sql_fallback"):
                base, first, last = window(c.args.get("window"))
                named = {"agencies": tuple([c.args["department_code"]] if c.args.get("department_code") else c.args.get("department_codes") or ()),
                         "bureaus": tuple([c.args["sub_agency_code"]] if c.args.get("sub_agency_code") else c.args.get("sub_agency_codes") or ())}
                out.append(Spec(by=COLUMN.get(str(c.args.get("group_by") or c.args.get("level") or c.args.get("cut_by") or ""), ""), base=base, first=first, last=last, **named))
        return out

    def _book(self, calls: list[Call]) -> Book:
        tables = [Table(c.verdict, c.verdict.spec.by if c.verdict.spec.by in ("d", "a", "o") else "", c.result) for c in calls if c.verdict and c.verdict.figures and c.verdict.spec]
        return Book(tables, self.counter.labels(), self.reader, self._custom(calls))

    def _custom(self, calls: list[Call]) -> list[Fact]:
        """What a custom query returned, as facts the words can be read against."""
        by_kind = sorted((x for x in self.counter.labels()["any"].items() if x[0][:2] in ("d:", "a:", "o:")), key=lambda x: "oad".index(x[0][0]))
        out, homes = [], {n: (k[0], k[2:]) for k, names in by_kind for n in names}  # a department's name is the department, though an agency inside it can share it
        for c in calls:
            if "sql" not in c.tool:
                continue
            for r in c.result.get("rows") or []:
                texts = [str(v) for v in r.values() if isinstance(v, str)]
                who = next((homes[t][1] for t in texts if t in homes), next((t for t in texts if t in self.counter.labels()["home"] or t in AGENCIES or f"a:{t}" in self.counter.labels()["any"]), ""))
                only = c.verdict.spec if c.verdict and c.verdict.spec else Spec()
                who = who or ("" if texts else Book._single(only))
                for k, v in r.items():
                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                        out.append(Fact(who, " / ".join(texts) or None, f"sql:{k} {c.verdict.about.get(k, '') if c.verdict else ''}".rstrip(), float(v), len(str(v).split(".")[1]) if isinstance(v, float) else 0, -1))
        return out

    def finish(self, question: str, response: dict[str, Any], w: Watch, **about: Any) -> dict[str, Any]:
        """The check on a finished answer. If the check itself breaks, the answer goes out marked as not checked, and someone hears about it."""
        try:
            return self._finish(question, response, w, **about)
        except CheckFailed:
            raise
        except Exception as exc:
            log("broke", question=question, why=[f"{type(exc).__name__}: {str(exc)[:300]}"])
            response.setdefault("provenance", {})["double_check"] = {"status": "not", "line": "Not double-checked: the check couldn't read this answer.", "cells": 0}
            return response

    def _finish(self, question: str, response: dict[str, Any], w: Watch, *, role: Any, filters: dict[str, Any] | None = None, history: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """Hold the finished answer against the second count. Returns it, put right where the words were wrong, or raises."""
        started = time.perf_counter()
        prov = response.setdefault("provenance", {})
        if w.failed:
            raise w.failed
        if response.get("access_denied") or not w.calls:
            return response
        labels, book = self.counter.labels(), self._book(w.calls)
        asked = self.reader.read(question)
        prose = str(response.get("answer_markdown") or "")
        self._right_question(asked, question, prose, w, role, filters or {}, history or [], labels, book)
        loose = [n for c in w.calls for n in _numbers(c.result if c.verdict is None or c.verdict.skipped else {})]
        extra = [t for c in w.calls for k in ("caveats", "reconciliation", "period_text", "unmapped_note", "note", "summary", "totals") for t in _texts(c.result.get(k))]
        money = any(k for c in w.calls for r in (c.result.get("rows") or [])[:3] for k in r if "pay" in k and r[k] is not None) or any("pay" in c.tool or "sql" in c.tool for c in w.calls)
        read = lambda text: read_prose(text, book, asked, question, extra, loose, money)  # noqa: E731
        # Tables the second count doesn't reach can hold anything, so a number missing from the ones it does reach proves nothing.
        slips = [s for s in read(prose) if not (s.why.endswith("looked up") and any(c.verdict is None or "the rest" in c.verdict.skipped for c in w.calls))]
        if slips:
            log("words", question=question, why=[s.why for s in slips][:6], said=[s.sentence[:200] for s in slips][:3])
            kept = drop(prose, slips)
            first = next((x for x in re.split(r"(?<=[.!?])\s|\n", prose) if re.search(r"\d", x)), "")
            if not re.search(r"\d", kept) or first and first[:60] not in kept or [s for s in read(kept) if s.why not in {x.why for x in slips}]:
                listed = plainly(book, asked, self.short) if re.search(r"\bhow (?:many|much|did|has|have)\b|\bnumber of\b|\bheadcount\b|\bbreak ?down\b|\bcompare\b|\bshow\b|\blist\b|\bshare\b|\bpercent", question, re.I) or asked.rank or asked.measures & {"hired", "quit", "deferred", "retired", "laid_off", "let_go", "left"} else ""
                kept = listed or (kept if re.search(r"\d", kept) and not [s for s in read(kept) if s.why not in {x.why for x in slips}] else "")
            if not kept:
                raise CheckFailed("count", [slips[0].why])
            response["answer_markdown"] = prose = kept
        visuals, cells = [], 0
        for v in response.get("visuals") or []:
            wrong, n, known = read_visual(v, book.tables, book)
            if wrong:
                log("chart", question=question, title=v.get("title"), why=wrong[:5])
                continue
            cells += n
            visuals.append(v)
        response["visuals"] = visuals
        try:
            self._answers_it(asked, question, prose, visuals, book, w)
        except CheckFailed:  # the right table may be here even when the words missed the point
            listed = plainly(book, asked, self.short)
            if not listed or listed == prose:
                raise
            self._answers_it(asked, question, listed, visuals, book, w)
            log("words", question=question, why=["the words didn't answer the question, and the table does"], said=[prose[:200]])
            response["answer_markdown"] = prose = listed
        response["answer_markdown"] = self._fairly(prose, w, asked)
        self._mark(prov, response, w, cells)
        w.seconds += time.perf_counter() - started
        prov["double_check"]["ms"] = round(1000 * w.seconds, 1)
        return response

    def _right_question(self, asked: Asked, question: str, prose: str, w: Watch, role: Any, filters: dict[str, Any], history: list[dict[str, Any]], labels: dict[str, Any], book: Book) -> None:
        specs = self._specs(w.calls)
        parts = self._part_of_an_agency(asked, w)
        if parts:
            log("question", question=question, why=parts)
            raise CheckFailed("question", parts)
        if not specs or any("sql" in c.tool and not (c.verdict and c.verdict.spec) for c in w.calls):
            return  # a query nobody could take apart says nothing about whether it was the right one
        side = Spec(agencies=(filters["department"],) if filters.get("department") else (), work=(filters["major_function"],) if filters.get("major_function") else ())
        before = [n for m in history if isinstance(m, dict) and m.get("role") == "user" for n in self.reader.names(str(m.get("content") or ""))]
        earlier = {x for m in history if isinstance(m, dict) and m.get("role") == "user" for x in self.reader.read(str(m.get("content") or "")).work}
        homes = labels["home"]
        parents = {r[0]: r[1] for r in self.counter.parents()}
        taken = []
        for n in asked.kept_out:  # "everyone but Defense" can be worked out from a table that has Defense on a row of its own
            for t in book.tables:
                if t.kind == n.kind and n.code in t.verdict.truth and len(t.verdict.truth) > 1:
                    others = sum_people(c for k, c in t.verdict.truth.items() if k != n.code)
                    rest = [work(others) for f, (work, places, _) in t.verdict.figures.items() if places == 0]
                    if any(x and f"{abs(int(x)):,}" in prose for x in rest):
                        taken.append(n.code)
        # A custom query can single out an agency in ways a plain spec doesn't hold, such as a CASE for the Army beside one for the Navy.
        written = " ".join(str(c.args.get("sql") or "") for c in w.calls if "sql" in c.tool)
        spelled = [n for n in asked.named if written and (f"'{n.code}'" in written or any(name in written for name in self.counter.labels()["any"].get(f"{n.kind}:{n.code}", ())))]
        why = [x for x in objections(asked, specs, homes, parents, sidebar=side, before=before, earlier_work=earlier, taken_out=taken) if not any(x.startswith(f"the question names {n.text},") for n in spelled)]
        said = " ".join([question, *(str(m.get("content") or "") for m in history if isinstance(m, dict) and m.get("role") == "user")])
        for c in w.calls:
            if c.verdict and "sql" in c.tool:
                why += wrong_people(said, asked, c.verdict.kinds, c.verdict.only, c.verdict.uses)
        if all(c.verdict for c in w.calls) and not re.search(r"\d", json.dumps(filters)):
            have = {s.by for s in specs} | {k for s in specs for k, _ in s.more} | {u for c in w.calls for u in c.verdict.uses} | {ANSWERED_BY[k] for c in w.calls for r in (c.result.get("rows") or [])[:8] for k in r if k in ANSWERED_BY and r[k] is not None and re.search(ANSWERED_BY[k + "?"], prose, re.I)}
            if missing := left_unasked(question, asked, have):
                why.append(missing)
        if asked.elsewhere and not re.search(re.escape(asked.elsewhere.removeprefix("the ")) + "|" + ELSEWHERE[asked.elsewhere].pattern, prose):
            why.append(f"the question names {asked.elsewhere}, and this data doesn't cover it")
        if role.scope_level != "enterprise":  # this role only ever sees one bureau, and says so
            why = [x for x in why if "leaves out" in x or "this data runs" in x or "asks about 20" in x]
        if asked.floor:
            how, n = asked.floor
            for c in w.calls:
                if c.verdict and c.verdict.spec and c.verdict.spec.by in ("o", "d", "a", "s", "state"):
                    odd = [r for r in c.result.get("rows") or [] if isinstance(r.get("headcount"), int) and (r["headcount"] < n if how == "over" else r["headcount"] > n)]
                    if odd:
                        why.append(f"the question is about groups {how} {n:,} people, and {self.short(str(odd[0].get('name')))} isn't one")
        if why:
            log("question", question=question, why=why, specs=[s.said() for s in specs][:4])
            raise CheckFailed("question", why, "; ".join(s.said() for s in specs[:3]))

    def _part_of_an_agency(self, asked: Asked, w: Watch) -> list[str]:
        """A custom query that means the Navy has to take in the whole Navy, not the bureaus with "Navy" in their names."""
        homes, parents, out = self.counter.labels()["home"], {r[0]: r[1] for r in self.counter.parents()}, []
        last = [c for c in w.calls if c.verdict and "sql" in c.tool and c.verdict.bureaus]
        for n in {(n.kind, n.code): n for n in asked.named if n.kind in ("d", "a")}.values():
            whole = {o for o in homes if (homes[o] if n.kind == "d" else parents.get(o)) == n.code}
            for some in (x for c in last for x in c.verdict.bureaus):  # type: ignore[union-attr]
                missing = whole - some
                if missing and 2 * len(some & whole) > len(some) and any(p["now"] >= 5 for p in self.counter.count(Spec(by="o", bureaus=tuple(sorted(missing))))[0].values()):
                    out.append(f"the question is about all of {n.text}, and the query left out {len(missing)} of its {len(whole)} bureaus")
                    break
        return out

    def _answers_it(self, asked: Asked, question: str, prose: str, visuals: list[dict[str, Any]], book: Book, w: Watch) -> None:
        """A question about hires has to get a number about hires, and "which had the most" has to get the name of the one that did."""
        if asked.with_deferred and all(c.verdict for c in w.calls) and not self._with_the_deferred(asked, prose, book):
            raise CheckFailed("question", ["the question asks for deferred resignations to be counted in, and the number leaves them out"])
        if asked.no_transfers and all(c.verdict for c in w.calls):
            for t in book.tables:
                if len(whole := sum_people(t.verdict.truth.values())) and t.spec.by != "month" and whole.get("moved_out"):
                    if not any(f"{c['left'] - c['moved_out']:,}" in prose for c in (whole, *t.verdict.truth.values())):
                        raise CheckFailed("question", ["the question leaves out transfers to other agencies, and the number counts them"])
        if asked.rank and all(c.verdict for c in w.calls) and re.search(r"\d", prose) and not self._names_the_most(asked, prose, book):
            raise CheckFailed("question", ["the question asks which one had the most or the least, and it didn't name the right one"])
        self._in_those_months(asked, prose, w)
        if asked.trait and re.search(r"\d", prose):  # "how many full-time staff" gets the full-time row's number, whatever else is said
            for t in book.tables:
                words = {w.rstrip("s") for w in plain(question).split()}  # "supervisors" is the row called "Manager / Supervisor"
                called = lambda k: plain(STATES.get(str(k), "-")) if asked.trait == "state" else plain(str(k))  # noqa: E731
                named = [c["now"] for k, c in t.verdict.truth.items() if re.search(rf"\b{re.escape(called(k))}\b", plain(question)) or asked.trait == "role" and {w.rstrip("s") for w in plain(str(k)).split()} & words & {"manager", "supervisor", "executive"}] if t.spec.by == asked.trait else []
                if named and not asked.measures & {"hired", "quit", "deferred", "retired", "laid_off", "let_go", "left"} and not any(f"{n:,}" in prose for n in named):
                    raise CheckFailed("question", ["the question asks for one group of staff, and the number given isn't theirs"])
        wanted = asked.measures & {"hired", "quit", "deferred", "retired", "laid_off", "let_go", "left"}
        if not wanted or not book.facts or not re.search(r"\d", prose) or any(c.verdict is None for c in w.calls) or re.search(r"\bhidden\b|under five", prose):
            return
        shown = families_shown(prose, visuals, book)
        close = {"left": {"left"}, "let_go": {"let_go", "laid_off"}, "hired": {"hired", "early", "backfill", "flow"}}
        if re.search(r"\battrition\b|\bturnover\b", question, re.I):
            close["left"] = {"left", "quit", "deferred"}
        about = {k for k, p in LABELS if p.search(question)} - wanted - {"size", "share", "left"}
        if about & shown or "pay" in asked.measures and any("pay" in c.tool for c in w.calls):
            return
        missing = [m for m in wanted if not shown & close.get(m, {m})]
        if missing and len(missing) == len(wanted):
            say = {"hired": "hires", "quit": "quits", "deferred": "deferred resignations", "retired": "retirements", "laid_off": "layoffs", "let_go": "firings", "left": "exits"}
            raise CheckFailed("question", [f"the question is about {say[missing[0]]}, and it had no number for that"])

    @staticmethod
    def _in_those_months(asked: Asked, prose: str, w: Watch) -> None:
        """"Since May" answered from a month-by-month table has to add up those months. A total for some other stretch beside it isn't the answer."""
        specs = [c.verdict.spec for c in w.calls if c.verdict and c.verdict.spec]
        bits = {"hired": "hired", "quit": "quit", "deferred": "deferred", "retired": "retired", "laid_off": "laid_off", "let_go": "let_go", "left": "left"}
        wanted = [bits[m] for m in asked.measures if m in bits]
        if not asked.dates or len(wanted) != 1 or len(specs) < len(w.calls) or any((s.first, s.last) == asked.dates for s in specs if s.by != "month") or not any(s.by != "month" for s in specs):
            return
        a, b = asked.dates
        for c in w.calls:
            if c.verdict and c.verdict.spec and c.verdict.spec.by == "month":
                lines: dict[Any, int] = {}
                for k, people in c.verdict.truth.items():
                    if isinstance(k, tuple) and a <= k[0] <= b:
                        lines[k[1]] = lines.get(k[1], 0) + people.get(wanted[0], 0)
                if any(f"{n:,}" in prose for n in lines.values()):
                    return
        raise CheckFailed("question", [f"the question asks about {a[:4]}-{a[4:]} to {b[:4]}-{b[4:]}, and the total given is for other months"])

    def _with_the_deferred(self, asked: Asked, prose: str, book: Book) -> bool:
        """"Retired, including deferred resignations" has one number: everyone who left that way."""
        way = "retired" if "retired" in asked.measures else "quit"
        for t in book.tables:
            whole = sum_people(t.verdict.truth.values())
            if f"deferred_{way}" in whole:
                each = [whole, *t.verdict.truth.values()]
                return any(f"{c[way] + c[f'deferred_{way}']:,}" in prose for c in each if c.get(f"deferred_{way}"))
        return True

    def _names_the_most(self, asked: Asked, prose: str, book: Book) -> bool:
        way, figures = asked.rank  # type: ignore[misc]
        # The name has to be in the sentence that makes the claim, not only somewhere below it.
        claims = [s for s in SENTENCES.split(prose) if CLAIM.search(s) and book.names(s)]
        first = book.names(claims[0])[:1] if claims else []
        only_one = len(claims) == 1 and not re.search(r"\b(?:than|unlike|compared|after|behind|besides|while|ahead of)\b", claims[0], re.I)
        said = {n.code for n in (first if only_one else [n for s in claims for n in book.names(s)] if claims else book.names(prose))}
        ranked = False
        for t in book.tables:
            groups = {k: c for k, c in t.verdict.truth.items() if not isinstance(k, tuple) and str(k).lower() not in NOBODY and (not t.verdict.fits or k in t.verdict.fits)}
            shown = {str(r.get("code") or r.get("name")) for r in t.result.get("rows") or []}
            for figure in figures:
                if figure not in t.verdict.figures or len(groups) < 2:
                    continue
                work, places, behind = t.verdict.figures[figure]
                floor = 50 if figure.endswith("_pct") and t.kind == "o" else 1
                held = {k: x for k, c in groups.items() if max(c.get("now", 0), c.get("was", 0)) >= floor and (c.get("now", 0) >= 5 or not figure.endswith("_pct")) and not any(0 < c.get(b, 0) < 5 for b in behind) and (x := work(c)) is not None}
                if len(held) < 2:
                    continue
                ranked = True
                best = min(held.values()) if way == "least" or way == "fell" and figure.startswith("net_change") else max(held.values())
                for k, x in held.items():
                    if abs(x - best) <= (0.5000001 * 10 ** -places if abs(best) > .05 else 0) and (str(k) in said or shown and str(k) not in shown and way == "least"):
                        return True
        if ranked:
            return False
        lists: dict[tuple[int, str], dict[str, float]] = {}
        for f in book.facts:
            if f.table < 0 and f.who:
                lists.setdefault((f.table, f.figure), {})[f.who] = f.value
        lists = {k: v for k, v in lists.items() if len(v) > 1}  # a custom query's own list, group by group
        return not lists or any((min if way == "least" else max)(v, key=v.__getitem__) in said for v in lists.values())

    def _fairly(self, prose: str, w: Watch, asked: Asked) -> str:
        """Ten months next to twelve, or a group whose code OPM changed partway through, always said out loud."""
        spans = {(c.verdict.spec.first, c.verdict.spec.last) for c in w.calls if c.verdict and c.verdict.spec and c.verdict.spec.by != "month" and ("sql" not in c.tool or c.verdict.kinds)}
        if any(c.verdict and c.verdict.spec and not c.verdict.spec.agencies and not c.verdict.spec.bureaus for c in w.calls):
            prose = _SEVEN.sub(f"{len(AGENCIES)} agencies", prose)  # the AI counts departments and forgets NASA is in the numbers
        for m in _OUT_OF.finditer(prose.replace("*", "")):  # "24.1% left, 4,189 out of 17,613" doesn't divide, because the rate is over average staff
            n, of = (int(m[k].replace(",", "")) for k in ("n", "of"))
            rates = [float(x) for x in re.findall(r"(\d+(?:\.\d+)?)%", prose.replace("*", "")[max(0, m.start() - 160):m.end() + 60])]
            if rates and of > n and "average" not in prose and not any(abs(100 * n / of - x) <= .6 for x in rates) and any(abs(100 * n / of - x) <= .15 * x for x in rates):
                prose += "\n\nThat rate is over average staff for the period, not the starting number."
                break
        length = {_months(a, b) for a, b in spans}
        if len(length) > 1 and not re.search(r"\b(?:per|a|each) month\b|\bmonthly\b|\baverage\b|aren't alike|like for like", prose, re.I) and asked.measures & {"hired", "left", "quit", "deferred", "retired", "laid_off", "let_go"}:
            prose += "\n\nThese cover different lengths of time (" + " and ".join(f"{n} month{'s' if n > 1 else ''}" for n in sorted(length)) + "), so the totals can't be set side by side."
        if any(c.verdict and c.verdict.spec and c.verdict.spec.by == "lasting" and c.verdict.spec.last == count.LAST for c in w.calls) and "usable code" not in prose:
            prose += "\n\nOPM's September 2026 file has no usable code for 23,718 appointments, nearly all of them temporary, so temporary staff look fewer than they are."
        return prose

    def _mark(self, prov: dict[str, Any], response: dict[str, Any], w: Watch, cells: int) -> None:
        prose, seen = str(response.get("answer_markdown") or ""), json.dumps([v.get("columns") or v.get("unit") for v in response.get("visuals") or []])
        missed = set()
        for c in w.calls:
            if c.verdict is None and c.tool != "get_metric_definitions_and_playbooks":
                missed.add(NOT_YET.get(c.tool, "this kind of table"))
            elif c.verdict:
                keys = c.verdict.skipped
                if any("pay" in k for k in keys) and ("$" in prose or "usd" in seen or "pay" in c.tool):
                    missed.add("pay")
                if any(k.startswith(("ai_", "high_ai")) for k in keys) and re.search(r"\bAI\b", prose + seen):
                    missed.add("AI exposure")
                if "avg_tenure_yrs" in keys and "years of service" in prose:
                    missed.add("years of service")
                if "the rest" in keys:
                    missed.add(NOT_YET.get(c.tool, "the rest"))
        checked = sum(c.verdict.cells for c in w.calls if c.verdict) + cells
        if not missed and checked:
            line, status = "Counted twice, both match.", "matched"
        elif checked and len(missed) and any(c.verdict and c.verdict.cells for c in w.calls):
            line, status = f"Counts of people were checked twice and match. Not double-checked: {' and '.join(sorted(missed))}.", "partly"
        else:
            line, status = f"Not double-checked: a second count doesn't cover {' or '.join(sorted(missed)) or 'this'} yet.", "not"
        prov["double_check"] = {"status": status, "line": line, "cells": checked}

    def refuse(self, response: dict[str, Any] | None, failed: CheckFailed, question: str) -> dict[str, Any]:
        """What the reader gets instead of a number nobody can vouch for."""
        log(failed.kind, question=question, why=failed.why, spec=failed.said)
        why = failed.why[0] if failed.why else ""
        text = SORRY[failed.kind].format(why=why)
        out = dict(response or {})
        out.update(answer_markdown=text, access_denied=False, visuals=[], visual_context=None, followups=out.get("followups") or [])
        out["provenance"] = {**(out.get("provenance") or {}), "double_check": {"status": "failed", "line": "This answer failed its check, so it isn't shown.", "cells": 0}}
        return out

    # ---------- the other ways out ----------

    def visual(self, made: dict[str, Any], w: Watch) -> dict[str, Any]:
        """A chart drawn on request, or a pin drawn again."""
        book = self._book(w.calls)
        wrong, cells, _ = read_visual(made, book.tables, book)
        if wrong:
            log("chart", title=made.get("title"), why=wrong[:5])
            raise CheckFailed("count", wrong[:4])
        prov: dict[str, Any] = {}
        self._mark(prov, {"visuals": [made]}, w, cells)
        made["provenance"] = {**(made.get("provenance") or {}), **prov}
        return made

    def file(self, text: str, w: Watch) -> str:
        """A download, read back before it is sent."""
        book = self._book(w.calls)
        for t in book.tables[-1:]:
            wrong, _ = read_csv(text, t, book)
            if wrong:
                log("file", why=wrong[:5])
                raise CheckFailed("count", wrong[:4])
        return text


_OUT_OF = re.compile(r"(?P<n>\d{1,3}(?:,\d{3})+|\d{2,})\b[^.\d]{0,60}\bout of\b[^.\d]{0,40}(?P<of>\d{1,3}(?:,\d{3})+|\d{2,})")
_SEVEN = re.compile(r"\b(?:7|seven) (?:(?:tracked|federal|cabinet|major|U\.S\.) ){0,3}departments\b(?!,? (?:and|plus) (?:the )?NASA)", re.I)


def sum_people(groups: Any) -> People:
    out: People = {}
    for g in groups:
        for k, n in g.items():
            out[k] = out.get(k, 0) + n
    return out


def _months(a: str, b: str) -> int:
    return (int(b[:4]) - int(a[:4])) * 12 + int(b[4:]) - int(a[4:]) + 1


def log(event: str, **facts: Any) -> None:
    """One line per failure, for whoever has to look. Counts under five are already masked in what comes here."""
    print(json.dumps({"proof": event, **facts}, default=str)[:4000], file=sys.stderr, flush=True)
