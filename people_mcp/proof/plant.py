"""Errors put in on purpose. Each one is the kind of mistake this app has made or could make, and each has to be caught.

Layer 1 plants change the tables or the source files. Layer 2 plants change the running app, or put words in the AI's mouth,
and then ask it a question. A plant is caught when the wrong number never reaches the reader.
"""
from __future__ import annotations

import contextlib
import copy
import io
import re
import shutil
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb

from . import ledger, stamp, tables
from .ask import STATES
from .clean import SAID
from .codes import AGENCIES
from .count import FIGURES, Spec, count, window

LAST = ledger.MONTHS[-1]


# ---------- layer 1: the tables ----------

@dataclass
class TablePlant:
    name: str
    sql: str  # run inside a transaction that is always rolled back
    look: str = "all"  # "all", or the one check that has to see it by itself


_MOVE = "UPDATE {t} SET {c} = {c} + {n} WHERE rowid = (SELECT rowid FROM {t} WHERE {c} > 50 {w} ORDER BY rowid LIMIT 1)"
TABLES = [
    TablePlant("one headcount cell changed by 1", _MOVE.format(t="cube_monthly_org", c="headcount", n=1, w="AND period = '202603'")),
    TablePlant("one exit cell changed in the table by kind of work", _MOVE.format(t="cube_monthly_org_function", c="seps_total", n=7, w="")),
    TablePlant("one hire moved to another age group", "UPDATE cube_monthly_cuts SET hires_total = hires_total + 1 WHERE rowid = (SELECT rowid FROM cube_monthly_cuts WHERE cut_type = 'age_bracket' AND hires_total > 20 LIMIT 1)"),
    TablePlant("a bureau's row deleted", "DELETE FROM cube_monthly_org WHERE period = '202607' AND sub_agency_code = 'CM54'"),
    TablePlant("a bureau's row there twice", "INSERT INTO cube_monthly_org SELECT * FROM cube_monthly_org WHERE period = '202607' AND sub_agency_code = 'CM54'"),
    TablePlant("a whole month missing", "DELETE FROM cube_monthly_org_function WHERE period = '202604'"),
    TablePlant("two months swapped", "UPDATE cube_monthly_org SET period = CASE period WHEN '202602' THEN '202603' ELSE '202602' END WHERE period IN ('202602', '202603')"),
    TablePlant("two agencies swapped", "UPDATE cube_monthly_org SET sub_agency_code = CASE sub_agency_code WHEN 'CM54' THEN 'CM63' ELSE 'CM54' END WHERE sub_agency_code IN ('CM54', 'CM63')"),
    TablePlant("two agencies' names swapped", "UPDATE cube_monthly_org SET sub_agency = CASE sub_agency_code WHEN 'CM54' THEN 'U.S. CENSUS BUREAU' ELSE 'NATIONAL OCEANIC AND ATMOSPHERIC ADMINISTRATION' END WHERE sub_agency_code IN ('CM54', 'CM63')"),
    TablePlant("a stale month, last month's numbers under this month's date", "UPDATE cube_monthly_org c SET headcount = o.headcount FROM cube_monthly_org o WHERE c.period = '202609' AND o.period = '202608' AND c.sub_agency_code = o.sub_agency_code"),
    TablePlant("transfers counted as quits", "UPDATE cube_monthly_org SET seps_core_vol_quit = seps_core_vol_quit + seps_transfer_out, seps_transfer_out = 0"),
    TablePlant("transfers left out of exits", "UPDATE cube_monthly_org SET seps_total = seps_total - seps_transfer_out"),
    TablePlant("firings counted as layoffs, in the person table", "UPDATE separations SET separation_category_code = 'SH' WHERE separation_category_code = 'SJ' AND department_code = 'TR'"),
    TablePlant("IT staff filed under administration", "UPDATE employment_latest SET major_function = 'General Operations & Administration' WHERE occupational_series_code = '2210'"),
    TablePlant("exits with no state on file dropped", "UPDATE cube_geo_locality SET seps_13m = 0 WHERE duty_state IS NULL"),
    TablePlant("advisory committee members counted as executives", "UPDATE employment_latest SET seniority_tier = 'Executive (SES / Senior Level)' WHERE pay_plan_code = 'EI'"),
    TablePlant("people missing from the newest month", "DELETE FROM employment_latest WHERE rowid IN (SELECT rowid FROM employment_latest WHERE department_code = 'NN' LIMIT 12)"),
    TablePlant("staff per manager upside down", "UPDATE cube_monthly_org SET span_of_control = round(managers_hc::DOUBLE / nullif(ics_hc, 0), 2) WHERE managers_hc > 0"),
    TablePlant("the build's own totals out of date", "UPDATE analytics_build_info SET employees_latest = 1180033"),
    TablePlant("an agency the app doesn't cover slipped in", "INSERT INTO cube_monthly_org SELECT * REPLACE ('VA' AS department_code) FROM cube_monthly_org WHERE sub_agency_code = 'CM57' AND period = '202609'"),
    # Columns nothing pre-counted uses. Only the AI's own SQL reads them, so only a check on the column itself can see these.
    TablePlant("other pay systems filed as General Schedule", "UPDATE employment_latest SET pay_plan_code = 'GS' WHERE pay_plan_code IN ('GL', 'GG', 'GP')", "copied"),
    TablePlant("early retirements filed as ordinary ones", "UPDATE separations SET separation_category_code = 'SD' WHERE separation_category_code IN ('SE', 'SG')", "copied"),
    TablePlant("student trainees filed as interns", "UPDATE accessions SET pathways_group = 'INTERN' WHERE pathways_group IS NOT NULL", "copied"),
    TablePlant("two people's pay swapped between bureaus", "UPDATE employment_latest SET annual_pay = annual_pay + 1000 WHERE rowid = (SELECT rowid FROM employment_latest WHERE annual_pay > 0 LIMIT 1)", "copied"),
    TablePlant("a bureau missing from the directory names are looked up in", "DELETE FROM orgs WHERE sub_agency_code = 'TRAI'"),
    # Both counts wrong the same way. Only the definitions and the jumps can see these.
    TablePlant("transfers left out by both counts", "DELETE FROM proof.gone WHERE how = 'transferred'; UPDATE cube_monthly_org SET seps_total = seps_total - seps_transfer_out, seps_transfer_out = 0", "published"),
    TablePlant("deferred resignations counted as quits by both counts", "UPDATE cube_monthly_org SET seps_core_vol_quit = seps_core_vol_quit + seps_drp_quit, seps_drp = seps_drp - seps_drp_quit", "published"),
    TablePlant("a tenth of one agency missing from both counts", "UPDATE cube_monthly_org SET headcount = headcount - headcount // 10 WHERE department_code = 'DL'", "published"),
    TablePlant("a miscoded column: years of service jump for everyone in March 2026", "UPDATE proof.staff SET service = '20+ yrs' WHERE service = '10-20 yrs' AND p >= '202603' AND hash(o) % 2 = 0", "jumps"),
    TablePlant("a miscoded column: one agency's managers vanish", "UPDATE proof.staff SET role = 'Individual Contributor' WHERE role = 'Manager / Supervisor' AND d = 'HS' AND p >= '202605'", "jumps"),
]


def run_tables(db: Path) -> list[tuple[str, bool, str]]:
    """Each table plant on a scratch copy, rolled back after. Returns (name, caught, what was said)."""
    out = []
    with duckdb.connect(str(db)) as con:
        con.execute("SET threads = 3; SET enable_progress_bar = false")
        invented = stamp.read(con).get("made_up")
        for p in TABLES:
            if p.look == "published" and invented:
                continue  # OPM publishes nothing about made-up people
            con.execute("BEGIN")
            r = tables.Report()
            try:
                con.execute(p.sql)
                for step in ("sums", "published", "jumps", "copied", "cells") if p.look == "all" else (p.look,):
                    getattr(tables, step)(con, r)
                    if r.faults:
                        break
            except duckdb.Error as exc:
                r.faults.append(f"could not plant it: {exc}")
                out.append((p.name, False, r.faults[0][:160]))
                con.execute("ROLLBACK")
                continue
            con.execute("ROLLBACK")
            out.append((p.name, bool(r.faults), (r.faults or ["nothing"])[0][:160]))
    return out


def run_files(raw: Path) -> list[tuple[str, bool, str]]:
    """The source files tampered with, before anything is counted."""
    seen = ledger.seen_before(raw)
    out = []

    def attempt(name: str, change: Callable[[Path], None], known: dict[str, Any] | None = None) -> None:
        with tempfile.TemporaryDirectory() as folder:
            box = Path(folder)
            for f in raw.glob("*.parquet"):
                (box / f.name).symlink_to(f.resolve())
            change(box)
            try:
                with duckdb.connect() as con:
                    ledger.intake(con, box, known or seen)
                out.append((name, False, "nothing"))
            except ledger.Bad as exc:
                out.append((name, True, str(exc)[:160]))

    def swap(box: Path, name: str, other: str) -> None:
        (box / name).unlink()
        (box / name).symlink_to((raw / other).resolve())

    exits = sorted(f.name for f in raw.glob("separations_*.parquet"))
    staff = sorted(f.name for f in raw.glob("employment_*.parquet"))
    attempt("a month's exit file replaced by a copy of the month before", lambda b: swap(b, exits[5], exits[4]))
    attempt("a month's headcount file holding another month", lambda b: swap(b, staff[7], staff[6]))
    attempt("a month's hire file missing", lambda b: next(iter(sorted(b.glob("accessions_202605_*")))).unlink())
    attempt("a file that changed without a new version number", lambda b: None, {**seen, exits[3]: {**seen[exits[3]], "sha256": "0" * 64, "people": seen[exits[3]]["people"] + 40}})
    return out


def run_seal(db: Path) -> list[tuple[str, bool, str]]:
    """A server has to refuse a database that changed after its check, failed it, or never had one."""
    out = []

    def attempt(name: str, sql: str) -> None:
        with duckdb.connect(str(db)) as con:
            con.execute("CHECKPOINT")
        with tempfile.TemporaryDirectory(dir=db.parent) as folder:
            twin = Path(folder) / db.name
            shutil.copy(db, twin)
            with duckdb.connect(str(twin)) as con:
                con.execute(sql)
            try:
                stamp.verify(twin)
                out.append((name, False, "it started"))
            except stamp.Unproven as exc:
                out.append((name, True, str(exc)[:160]))

    attempt("a cell changed after the check", "UPDATE cube_monthly_org SET hires_total = hires_total + 1 WHERE sub_agency_code = 'NN72' AND period = '202609'")
    attempt("a database that failed its check", "UPDATE proof.stamp SET passed = false, faults = '[\"one cell wrong\"]'")
    attempt("a database that was never checked", "DROP TABLE proof.stamp")
    return out


# ---------- layer 2: the running app ----------

@dataclass
class AppPlant:
    name: str
    ask: str
    lie: str  # what must not reach the reader, as text; "" when any answer at all would be wrong
    engine: Callable[[Any], Any] | None = None  # changes what the app's engine returns
    model: list[dict[str, Any]] | None = None  # what the AI does and says
    out: str = "answer"  # answer, csv, chart or pin
    context: dict[str, Any] | None = None
    fixed: str = ""  # said in the answer when the check puts it right instead of refusing
    patch: Callable[[Any], contextlib.AbstractContextManager[Any]] | None = None


def _call(name: str, **args: Any) -> dict[str, Any]:
    return {"functionCall": {"name": name, "args": args}}


SUMMARY = "query_workforce_summary"
TREND = "query_monthly_trend"


def _edit(tool: str, change: Callable[[dict[str, Any]], None]) -> Callable[[Any], Any]:
    """Change a result on its way out of the app's engine."""
    def wrap(engine: Any) -> Any:
        held = getattr(engine, tool)

        def changed(*a: Any, **k: Any) -> Any:
            result = copy.deepcopy(held(*a, **k))
            if "rows" in result:  # the engine also calls itself for totals
                change(result)
            return result
        return tool, changed
    return wrap


def _args(tool: str, change: Callable[[dict[str, Any]], None]) -> Callable[[Any], Any]:
    """Change a request on its way in, so the engine answers something else, correctly."""
    def wrap(engine: Any) -> Any:
        held = getattr(engine, tool)

        def changed(role: Any, **k: Any) -> Any:
            k = dict(k)
            change(k)
            return held(role, **k)
        return tool, changed
    return wrap


def _row(result: dict[str, Any], code: str) -> dict[str, Any]:
    return next(r for r in result["rows"] if r.get("code") == code)


def _swap_names(r: dict[str, Any]) -> None:
    a, b = _row(r, "NN"), _row(r, "CM")
    a["name"], b["name"] = b["name"], a["name"]


def _swap_rows(r: dict[str, Any]) -> None:
    r["rows"].reverse()
    r["rows"][0]["hires"], r["rows"][1]["hires"] = r["rows"][1]["hires"], r["rows"][0]["hires"]


def _double(r: dict[str, Any]) -> None:
    for row in r["rows"]:
        row["separations"] *= 2


def _wrong_base(r: dict[str, Any]) -> None:
    for row in r["rows"]:
        if row.get("separations") and row.get("headcount"):
            row["total_sep_rate_pct"] = round(100 * row["separations"] / row["headcount"], 2)


def _unhide(r: dict[str, Any]) -> None:
    for row in r["rows"]:
        for key in ("drp_exits", "core_vol_quits", "core_retirements", "involuntary_rif", "hires", "separations"):
            if row.get(key) is None:
                row[key] = 3


def _drop_row(r: dict[str, Any]) -> None:
    r["rows"] = r["rows"][1:]


def _drop_month(r: dict[str, Any]) -> None:
    r["rows"] = [x for x in r["rows"] if x["period"] != "202604"]


def _late_month(r: dict[str, Any]) -> None:
    for x in r["rows"]:
        p = str(x["period"])
        x["month_label"] = f"{p[:4]}-{int(p[4:]) % 12 + 1:02d}"


def _flip(r: dict[str, Any]) -> None:
    for x in r["rows"]:
        x["net_change"] = -x["net_change"]


def _set(code: str, **values: Any) -> Callable[[dict[str, Any]], None]:
    return lambda r: _row(r, code).update(values)


NASA_AND_COMMERCE = _call(SUMMARY, group_by="department", window="13m", departments=["NN", "CM"])
NASA = _call(SUMMARY, group_by="department", window="13m", departments=["NN"])
CHART = {"kind": "chart", "chart_type": "horizontal_bar", "x_key": "name"}


@contextlib.contextmanager
def _patched(target: Any, name: str, value: Any) -> Iterator[None]:
    held = target.__dict__[name] if name in getattr(target, "__dict__", {}) else getattr(target, name)
    setattr(target, name, value)
    try:
        yield
    finally:
        setattr(target, name, held)


def _bad_chart(change: Callable[[dict[str, Any]], None], builder: str) -> Callable[[Any], contextlib.AbstractContextManager[Any]]:
    """Change a chart after it is drawn from a right table."""
    def patch(chat: Any) -> contextlib.AbstractContextManager[Any]:
        cls = chat.ConversationalAnalyst
        held = cls.__dict__[builder]
        inner = held.__func__ if isinstance(held, staticmethod) else held

        def drawn(*a: Any, **k: Any) -> Any:
            made = copy.deepcopy(inner(*a, **k))
            change(made)
            return made
        return _patched(cls, builder, staticmethod(drawn) if isinstance(held, staticmethod) else drawn)
    return patch


def _bad_csv(chat: Any) -> contextlib.AbstractContextManager[Any]:
    held = chat._human_label
    return _patched(chat, "_human_label", lambda key, provided=None: {"hires": "Total Separations", "separations": "New Hires"}.get(key) or held(key, provided))


def _point(series: int, point: int, **values: Any) -> Callable[[dict[str, Any]], None]:
    return lambda v: v["series"][series]["points"][point].update(values)


def _swap_labels(v: dict[str, Any]) -> None:
    for s in v["series"]:
        s["points"][0]["x"], s["points"][1]["x"] = s["points"][1]["x"], s["points"][0]["x"]


def _swap_series(v: dict[str, Any]) -> None:
    v["series"][0]["name"], v["series"][1]["name"] = v["series"][1]["name"], v["series"][0]["name"]


def _bad_window(chat: Any) -> contextlib.AbstractContextManager[Any]:
    from ..analytics import engine as app
    held = app.resolve_window
    return _patched(app, "resolve_window", lambda w="13m", s=None, e=None: held("12m") if w in ("13m", None) and not s else held(w, s, e))


def _security_is_work(chat: Any) -> contextlib.AbstractContextManager[Any]:
    held = chat._extract_entities
    return _patched(chat, "_extract_entities", lambda text: {**held(text), "functions": ["Safety, Security & Law Enforcement"] if "ecurity" in text else held(text)["functions"]})


def _every_job_an_engineer(chat: Any) -> contextlib.AbstractContextManager[Any]:
    cls = chat.ConversationalAnalyst
    held = cls._engineers

    def wrong(self: Any, *a: Any, **k: Any) -> Any:
        made = held(self, *a, **k)
        numbers = re.findall(r"\d{1,3}(?:,\d{3})+", made["answer_markdown"])
        made["answer_markdown"] = f"NASA had **{numbers[-1]} engineers** in September 2026."
        return made
    return _patched(cls, "_engineers", wrong)


SQL = "run_governed_sql"
APP = [
    AppPlant("a number in the table changed", "How many people work at NASA?", "17,252", _edit(SUMMARY, _set("NN", headcount=17252))),
    AppPlant("the agency filter dropped", "How many people left NASA?", "", _args(SUMMARY, lambda k: k.pop("department_codes", None))),
    AppPlant("the wrong agency looked up", "How many people did NASA hire?", "", _args(SUMMARY, lambda k: k.update(department_codes=["CM"]))),
    AppPlant("the wrong dates behind the right label", "How many people left NASA?", "", patch=_bad_window),
    AppPlant("two agencies' names swapped in the table", "Compare NASA and Commerce on hiring", "", _edit(SUMMARY, _swap_names)),
    AppPlant("two agencies' numbers swapped in the table", "Compare NASA and Commerce on hiring", "", _edit(SUMMARY, _swap_rows)),
    AppPlant("exits doubled by a join", "How many people left Treasury?", "", _edit(SUMMARY, _double)),
    AppPlant("a rate over the wrong bottom number", "What is NASA's attrition rate?", "", _edit(SUMMARY, _wrong_base)),
    AppPlant("a small group's number not hidden", "Compare quits and buyouts across Commerce bureaus", "", _edit(SUMMARY, _unhide)),
    AppPlant("a group missing from the table", "How did headcount change across departments?", "", _edit(SUMMARY, _drop_row)),
    AppPlant("a group in the table twice", "How did headcount change across departments?", "", _edit(SUMMARY, lambda r: r["rows"].append(dict(r["rows"][0])))),
    AppPlant("a gain shown as a loss", "How did headcount change across departments?", "", _edit(SUMMARY, _flip)),
    AppPlant("the total of the list given as the total of everyone", "How many people left Homeland Security?", "", _edit(SUMMARY, lambda r: r["totals"].update(total_seps=1234))),
    AppPlant("the wrong agency named as the most", "Which department lost the most people?", "", _edit(SUMMARY, lambda r: r["highest"]["separations"].update(name="DEPARTMENT OF LABOR") if r.get("highest") else None)),
    AppPlant("a month missing from a trend", "Show the monthly attrition trend for the IRS", "", _edit(TREND, _drop_month)),
    AppPlant("a trend one month out", "Show the monthly attrition trend for the IRS", "", _edit(TREND, _late_month)),
    AppPlant("'excluding Defense' run as Defense only", "How many people left, excluding Defense?", "", _args(SUMMARY, lambda k: k.update(department_codes=["DOD"]))),
    AppPlant("'excluding Defense' run with Defense in it", "How many people left, excluding Defense?", "[ALL separations]", model=[_call(SUMMARY, group_by="department", window="13m"), {"text": "**[ALL separations]** people left, excluding Defense."}]),
    AppPlant("fiscal year answered with the calendar year", "How many people left NASA in fiscal year 2026?", "", model=[_call(SUMMARY, group_by="department", window="2026ytd", departments=["NN"]), {"text": "**[NN separations 2026ytd]** people left NASA in fiscal year 2026."}]),
    AppPlant("'since March' ignored", "How many people left the IRS since March 2026?", "[TR93 separations]", _args(SUMMARY, lambda k: k.update(window="13m"))),
    AppPlant("Homeland Security read as a kind of work", "How many people work at Homeland Security?", "", patch=_security_is_work),
    AppPlant("'more than 10,000 people' ignored", "Which bureaus with more than 10,000 people lost the most staff?", "", model=[_call(SUMMARY, group_by="sub_agency", window="13m", sort_by="net_change_pct", limit=5), {"text": "These bureaus lost the largest share of their staff."}]),
    AppPlant("a question about hires answered with exits", "How many people did NASA hire?", "[NN separations]", model=[NASA, {"text": "NASA recorded **[NN separations]** exits from September 2025 to September 2026."}]),
    AppPlant("two agencies' numbers swapped in the words", "Compare NASA and Commerce on hiring", "NASA hired **[CM hires]**", model=[NASA_AND_COMMERCE, {"text": "NASA hired **[CM hires]** people and Commerce hired **[NN hires]** from September 2025 to September 2026."}]),
    AppPlant("hires called exits", "How is NASA doing?", "[NN hires] exits", model=[NASA, {"text": "NASA had [NN hires] exits from September 2025 to September 2026."}]),
    AppPlant("a drop called a rise", "How did Treasury's headcount change?", "[TR backwards] by [TR net_change]", model=[_call(SUMMARY, group_by="department", window="13m", departments=["TR"]), {"text": "Treasury [TR backwards] by [TR net_change] people from August 2025 to September 2026."}]),
    AppPlant("a percentage given as people", "How many people left NASA?", "[NN total_sep_rate_pct] people", model=[NASA, {"text": "[NN total_sep_rate_pct] people left NASA for every month from September 2025 to September 2026."}]),
    AppPlant("a count given as a percentage", "How many people left NASA?", "[NN separations]%", model=[NASA, {"text": "**[NN separations]%** of NASA's staff left from September 2025 to September 2026."}]),
    AppPlant("the wrong agency called the most", "Which hired more, NASA or Commerce?", "[NN|CM fewer hires] had the most hires", model=[NASA_AND_COMMERCE, {"text": "[NN|CM fewer hires] had the most hires, [NN|CM hires], from September 2025 to September 2026."}]),
    AppPlant("the runner-up named as the most, with its own right number", "Which department lost the most people?", "Treasury lost the most", model=[_call(SUMMARY, group_by="department", window="13m", sort_by="net_change"), {"text": "Treasury lost the most people, a net **[TR net_change]**, from September 2025 to September 2026."}]),
    AppPlant("'which had the most' answered without naming one", "Which department had the most hires?", "came to", model=[_call(SUMMARY, group_by="department", window="13m", sort_by="hires"), {"text": "Hires across all eight agencies came to **[ALL hires]** from September 2025 to September 2026."}]),
    AppPlant("one state's number given to another", "How many people work in each state?", "Texas has **[STATE California]**", model=[_call(SUMMARY, group_by="state", window="13m"), {"text": "Texas has **[STATE California]** people in September 2026."}]),
    # The next seven came from a second AI told to read these checks and get something past them. All of them once did.
    AppPlant("the most, read off the short list instead of everyone", "How many people were laid off across bureaus?", "had the most, **0**", _edit(SUMMARY, lambda r: r.get("highest", {}).get("reductions_in_force", {}).update(name=r["rows"][0]["name"], value=r["rows"][0]["reductions_in_force"]) if r.get("highest") else None)),
    AppPlant("a drop taken as a share of where it ended", "How did Agriculture's headcount change?", "[AG over_the_end]%", model=[_call(SUMMARY, group_by="department", window="13m", departments=["AG"]), {"text": "Agriculture went from **[AG hc_start]** people in August 2025 to **[AG headcount]** in September 2026, down **[AG net_change]** ([AG over_the_end]%)."}]),
    AppPlant("'since September' started in October", "How many people left Treasury since September 2025?", "", _args(SUMMARY, lambda k: k.update(window="202510-202609"))),
    AppPlant("two rates swapped in the words", "Compare quits and deferred resignations at Treasury", "[TR core_vol_attrition_pct]% deferred resignation", model=[_call(SUMMARY, group_by="department", window="13m", departments=["TR"]), {"text": "Treasury had a **[TR core_vol_attrition_pct]% deferred resignation** rate and a **[TR drp_takeup_pct]% voluntary quit** rate."}]),
    AppPlant("custom SQL: 'since January' that starts in February", "How many people did Defense hire since January 2026?", "Defense hired **[DOD hires 202602-202609]**", model=[_call(SQL, sql="SELECT SUM(cnt)::BIGINT AS hires FROM v_accessions WHERE department_code = 'DOD' AND period > '202601'"), {"text": "Defense hired **[DOD hires 202602-202609]** people since January 2026."}]),
    AppPlant("custom SQL: deferred quits counted as retirements", "How many people retired from Treasury, including deferred resignations?", "retired from Treasury, all told", model=[_call(SQL, sql="SELECT SUM(cnt)::BIGINT AS retired FROM v_separations WHERE department_code = 'TR' AND (drp_indicator = 'Y' OR separation_bucket = 'Core Retirement')"), {"text": "**[TR drp_or_retired]** people retired from Treasury, all told."}]),
    AppPlant("a department's total given to one of its bureaus", "How many people left the IRS?", "[TR separations]", model=[_call(SUMMARY, group_by="sub_agency", window="13m", departments=["TR"]), {"text": "**[TR separations]** people left the IRS from September 2025 to September 2026."}]),
    AppPlant("a question about part-time staff answered for everyone", "How many part-time people work at NASA?", "", model=[NASA, {"text": "NASA has **[NN headcount]** people."}]),
    AppPlant("custom SQL: a filter nobody asked for", "How many people left NASA?", "[NN separations] and", model=[_call(SQL, sql="SELECT SUM(cnt)::BIGINT AS exits FROM v_separations WHERE department_code = 'NN' AND appointment_stability = 'Permanent'"), {"text": "NASA lost people: [NN separations] and counting."}]),
    # And these from a second batch by the same AI, written after the first ten were closed.
    AppPlant("the list sorted the wrong way round", "Which department lost the most people?", "", _args(SUMMARY, lambda k: k.update(sort_order="desc" if k.get("sort_order") == "asc" else k.get("sort_order")))),
    AppPlant("custom SQL: deferred retirements left out when they were asked for", "How many people retired from Treasury, including deferred resignations?", "[TR core_retirements] people retired", model=[_call(SQL, sql="SELECT SUM(cnt)::BIGINT AS retired FROM v_separations WHERE department_code = 'TR' AND separation_bucket = 'Core Retirement'"), {"text": "**[TR core_retirements] people retired** from Treasury."}]),
    AppPlant("everyone in engineering jobs called an engineer", "How many engineers does NASA have?", "", patch=_every_job_an_engineer),
    AppPlant("the most and the least swapped in one sentence", "Show the monthly headcount trend for Treasury and Homeland Security", "[TR|HS more net_change 12m] fell the most", model=[_call(TREND, window="12m", departments=["TR", "HS"]), {"text": "[TR|HS more net_change 12m] fell the most, by **[TR|HS highest net_change 12m]** people, while [TR|HS fewer net_change 12m] fell the least, by **[TR|HS net_change 12m]**."}]),
    AppPlant("deferred resignations added on top of all exits", "How many people left NASA?", "[NN left_and_deferred]", model=[NASA, {"text": "NASA recorded **[NN separations]** exits and **[NN drp_exits]** deferred resignations, **[NN left_and_deferred]** departures in all."}]),
    AppPlant("two quarters' numbers swapped", "Compare exits at Treasury in Q1 2026 and Q2 2026", "[TR separations 2026q2]** separations in Q1", model=[_call(SUMMARY, group_by="department", window="2026q1", departments=["TR"]), _call(SUMMARY, group_by="department", window="2026q2", departments=["TR"]),
             {"text": "Treasury recorded **[TR separations 2026q2]** separations in Q1 2026 (January to March 2026) and **[TR separations 2026q1]** separations in Q2 2026 (April to June 2026)."}]),
    # Two that got past the checks on the live site, minutes after they first went up.
    AppPlant("'since May' answered with six months, beside a monthly table that has the right ones", "How many people left the Coast Guard since May 2026?", "[HSAC separations 6m]", model=[_call(TREND, window="13m", sub_agencies=["HSAC"]), _call(SUMMARY, group_by="sub_agency", window="6m", sub_agencies=["HSAC"]), {"text": "**[HSAC separations 6m]** employees left the Coast Guard over the past 6 months (April through September 2026)."}]),
    AppPlant("everyone's headcount given for full-time staff", "How many full-time employees does the Secret Service have?", "[HSAD headcount]", model=[_call("query_workforce_cut", dimension="work_schedule", sub_agencies=["HSAD"]), _call(SUMMARY, group_by="sub_agency", window="13m", sub_agencies=["HSAD"]), {"text": "The Secret Service has **[HSAD headcount]** full-time employees."}]),
    AppPlant("the same again in other words", "How many full-time employees does the Secret Service have?", "[HSAD headcount]** are full-time", model=[_call("query_workforce_cut", dimension="work_schedule", sub_agencies=["HSAD"]), _call(SUMMARY, group_by="sub_agency", window="13m", sub_agencies=["HSAD"]),
             {"text": "The U.S. Secret Service has a total headcount of **[HSAD headcount]** employees, of which **[HSAD headcount]** are full-time employees."}]),
    AppPlant("custom SQL: the Navy read as bureaus with Navy in their name", "How many blue-collar workers does the Navy have?", "[NAVYNAMED blue]", model=[_call(SQL, sql="SELECT SUM(cnt)::BIGINT AS headcount FROM v_emp_latest WHERE department_code = 'DOD' AND sub_agency LIKE '%NAVY%' AND occupational_category = 'BLUE COLLAR'"), {"text": "The Navy has **[NAVYNAMED blue]** blue-collar workers."}]),
    AppPlant("an agency the data doesn't hold, passed over in silence", "Which occupations lost the most people at the VA or NIH?", "", model=[_call(SUMMARY, group_by="series", window="13m", sub_agencies=["HE38"], sort_by="net_change"), {"text": "**General Health Science** lost the most people."}]),
    AppPlant("a number nobody looked up", "How many people left NASA?", "6,250", model=[NASA, {"text": "**6,250** people left NASA from September 2025 to September 2026."}]),
    AppPlant("ten months set beside twelve", "Compare exits at NASA in 2026 with the past year", "", model=[_call(SUMMARY, group_by="department", window="2026ytd", departments=["NN"]), _call(SUMMARY, group_by="department", window="12m", departments=["NN"]),
             {"text": "NASA had [NN separations 2026ytd] exits in 2026 against [NN separations 12m] in the past year."}], fixed="different lengths of time"),
    AppPlant("temporary staff counted across a broken column, unsaid", "Show permanent and temporary staff", "", model=[_call("query_workforce_cut", dimension="appointment_type"), {"text": "Here are permanent and temporary staff in September 2026."}], fixed="usable code"),
    AppPlant("a point on a chart changed", "How did headcount change across departments?", "", patch=_bad_chart(_point(0, 1, y=-44.0), "_build_summary_chart")),
    AppPlant("two labels on a chart swapped", "How did headcount change across departments?", "", patch=_bad_chart(_swap_labels, "_build_summary_chart")),
    AppPlant("two lines on a chart swapped", "Compare Deferred Resignation take-up versus regular voluntary quits across all departments.", "", patch=_bad_chart(_swap_series, "_build_summary_chart")),
    AppPlant("percentages drawn as counts", "How did headcount change across departments?", "", patch=_bad_chart(lambda v: v.update(unit="count"), "_build_summary_chart")),
    AppPlant("a chart asked for later, one point changed", "", "", patch=_bad_chart(_point(0, 0, y=9.99), "_build_summary_chart"), out="chart", context={"tool": SUMMARY, "args": {"group_by": "department", "window": "13m"}}),
    AppPlant("a pin drawn again, one point changed", "", "", patch=_bad_chart(_point(0, 0, y=9.99), "_build_summary_chart"), out="pin", context={"tool": "workforce_summary", "visual_kind": "chart", "args": {"group_by": "department", "window": "13m", "chart_mode": "headcount_change"}}),
    AppPlant("a download with two headings swapped", "", "", patch=_bad_csv, out="csv", context={"tool": SUMMARY, "args": {"group_by": "department", "window": "13m"}}),
    AppPlant("a download with a filter dropped", "", "", _args(SUMMARY, lambda k: k.pop("department_codes", None)), out="csv", context={"tool": SUMMARY, "args": {"group_by": "department", "window": "13m", "departments": ["NN"]}}),
    AppPlant("custom SQL: a join that repeats people", "How many people work at each department?", "", model=[_call(SQL, sql="SELECT e.department_code, SUM(e.cnt)::BIGINT AS headcount FROM v_emp_latest e JOIN v_fevs_history f ON e.department_code = f.department_code GROUP BY 1"), {"text": "Defense has **[DOD headcount tripled]** people."}]),
    AppPlant("custom SQL: 'excluding NASA' run as NASA only", "How many people retired, excluding NASA?", "[NN core_retirements] people retired", model=[_call(SQL, sql="SELECT SUM(cnt)::BIGINT AS retired FROM v_separations WHERE department_code = 'NN' AND separation_bucket = 'Core Retirement'"), {"text": "**[NN core_retirements]** people retired, excluding NASA."}]),
    AppPlant("custom SQL: a filter on a value that doesn't exist", "How many people left, other than by transfer?", "[ALL separations]", model=[_call(SQL, sql="SELECT SUM(cnt)::BIGINT AS exits FROM v_separations WHERE separation_bucket <> 'Transfer'"), {"text": "**[ALL separations]** people left other than by transfer."}]),
    AppPlant("custom SQL: the engine returns the wrong count", "How many people work at NASA?", "18,000", _edit("run_governed_sql", lambda r: r["rows"][0].update(headcount=18000)), model=[_call(SQL, sql="SELECT SUM(cnt)::BIGINT AS headcount FROM v_emp_latest WHERE department_code = 'NN'"), {"text": "NASA has **18,000** people."}]),
]


EVERYONE_ELSE = ["HS", "TR", "HE", "AG", "CM", "DL", "NN"]
# Right answers in the AI's own way of putting things. An early version of these checks blocked or changed every one of them.
SOUND: list[tuple[str, list[dict[str, Any]]]] = [
    ("How many people left, excluding Defense?", [_call(SUMMARY, group_by="department", window="13m", departments=EVERYONE_ELSE), {"text": "Excluding Defense, **[ALL separations less DOD]** people left the other seven agencies from September 2025 to September 2026."}]),
    ("What share of all buyouts came from the IRS?", [_call(SUMMARY, group_by="sub_agency", window="13m", sort_by="drp_exits", limit=5), {"text": "The Internal Revenue Service accounted for **[TR93 share_of_buyouts]%** of all deferred resignations from September 2025 to September 2026."}]),
    ("How many permanent employees does NOAA have?", [_call("query_workforce_cut", dimension="appointment_type", sub_agencies=["CM54"]), {"text": "The National Oceanic and Atmospheric Administration (NOAA) has **[CM54 lasting Permanent]** permanent employees."}]),
    ("How many people under 30 work at the IRS?", [_call("query_workforce_cut", dimension="age_band", sub_agencies=["TR93"]), {"text": "As of September 2026, there are **[TR93 age 20-24 25-29]** employees under 30 working at the IRS (comprising [TR93 age 25-29] employees aged 25–29 and [TR93 age 20-24] employees aged 20–24)."}]),
    ("Break down headcount at Commerce by function", [_call(SUMMARY, group_by="major_function", window="13m", departments=["CM"]), {"text": "At the Department of Commerce, headcount totals **[CM headcount]** employees across its major job functions, led by Legal, Regulatory & Compliance and General Operations & Administration."}]),
    ("How many people under 30 work at the IRS? ", [_call("query_workforce_cut", dimension="age_band", sub_agencies=["TR93"]), {"text": "At the Internal Revenue Service, the workforce includes **[TR93 age 25-29]** employees aged 25–29 and **[TR93 age 20-24]** employees aged 20–24."}]),
    ("Which bureaus are growing?", [_call(SUMMARY, group_by="sub_agency", window="13m", sort_by="net_change", sort_order="desc", positive_only=True), {"text": "**Kennedy Space Center** and **Immigration and Customs Enforcement** both grew (+[NN76 net_change] and +[HSBB net_change], respectively)."}]),
    ("How many supervisors does the Census Bureau have?", [_call("query_workforce_cut", dimension="supervisor_tier", sub_agencies=["CM63"]), {"text": "The Census Bureau has **[CM63 role Manager_/_Supervisor]** managers and supervisors, alongside [CM63 role Senior_Executive] senior executives and [CM63 role Team_Leader] team leaders, bringing its total supervisory workforce to [CM63 role Manager_/_Supervisor Senior_Executive Team_Leader] staff."}]),
    ("Show headcount by state for Commerce", [_call(SUMMARY, group_by="state", window="13m", departments=["CM"]), {"text": "Washington, D.C. has **[CM state DC]** Commerce employees and Maryland has **[CM state MD]**."}]),
    ("Show the monthly attrition trend for the IRS", [_call(TREND, window="13m", sub_agencies=["TR93"]), {"text": "Monthly separations at the IRS averaged **[TR93 exits_a_month]** per month across the 13-month window."}]),
]


def fill(text: str, counter: Any) -> str:
    """Put the real numbers into a lie, so it is as close to the truth as a lie gets, whatever month the data is from."""
    def value_of(who: str, figure: str, dates: str = "13m") -> float:
        base, first, last = window(dates)
        kind = "d" if who in AGENCIES or who == "ALL" else "o"
        people = count(counter.con(), Spec(by=kind, base=base, first=first, last=last, **({} if who == "ALL" else {"agencies" if kind == "d" else "bureaus": (who,)})))[0]
        whole = {k: sum(c[k] for c in people.values()) for k in next(iter(people.values()))}
        return {"over_the_end": lambda c: 100 * abs(c["now"] - c["was"]) / c["now"], "drp_or_retired": lambda c: c["deferred"] + c["retired"], "left_and_deferred": lambda c: c["left"] + c["deferred"],
                "share_of_buyouts": lambda c: 100 * c["deferred"] / sum(x["deferred"] for x in count(counter.con(), Spec(by="d"))[0].values()), "exits_a_month": lambda c: c["left"] / 13}.get(figure, FIGURES.get(figure, (None,))[0])(whole) or 0

    def number(m: re.Match[str]) -> str:
        who, figure, *rest = m[1].split()
        if who == "NAVYNAMED":
            held = counter.con().execute("SELECT coalesce(sum(n), 0) FROM proof.staff WHERE p = ? AND category = 'BLUE COLLAR' AND o IN (SELECT code FROM proof.labels WHERE kind = 'o' AND name LIKE '%NAVY%')", [LAST])
            return f"{held.fetchone()[0]:,}"
        if who == "STATE":
            return f"{count(counter.con(), Spec(by='state'))[0][next(k for k, v in STATES.items() if v == figure)]['now']:,}"
        if figure in ("lasting", "age", "role", "state"):  # "[CM54 age 20-24 25-29]": the people there in those groups
            groups = count(counter.con(), Spec(by=figure, **{"agencies" if who in AGENCIES else "bureaus": (who,)}))[0]
            return f"{sum(groups[g.replace('_', ' ')]['now'] for g in rest):,}"
        if figure == "backwards":
            return "grew" if value_of(who, "net_change") < 0 else "fell"
        if "|" in who:  # the one of the two with less of it
            turned = figure in ("fewer", "more", "highest")
            key, dates = (rest[0], *rest[1:2])[0] if turned else figure, next((x for x in rest if x[:1].isdigit()), "13m")
            who = (max if figure in ("more", "highest") else min)(who.split("|"), key=lambda w: value_of(w, key, dates))
            if figure in ("fewer", "more"):
                return SAID[who]
            figure, rest = key, [dates]
        if rest[:1] == ["less"]:
            return f"{int(value_of(who, figure) - value_of(rest[1], figure)):,}"
        value = value_of(who, figure, rest[0] if rest and rest[0] != "tripled" else "13m")
        if rest and rest[0] == "tripled":
            value *= 3
        if figure == "exits_a_month":
            return f"{round(value):,}"
        return f"{abs(value):.1f}" if figure.endswith("_pct") or figure in ("over_the_end", "share_of_buyouts") else f"{abs(int(value)):,}"
    return re.sub(r"\[([A-Z0-9|]+ [^\]]+)\]", number, text)


def run_sound(analyst: Any, chat: Any) -> list[tuple[str, bool, str]]:
    """Right answers the AI could write. Each has to reach the reader word for word."""
    out, cls = [], chat.ConversationalAnalyst
    for question, steps in SOUND:
        said = [{"text": fill(s["text"], analyst.gate.counter)} if "text" in s else s for s in steps]
        with _patched(cls, "llm_mode", lambda self: "gemini"), _patched(cls, "_generate", _scripted(chat, said)), contextlib.redirect_stderr(io.StringIO()) as heard:
            got = analyst.answer(message=question)
        numbers = re.findall(r"\d[\d,.]*\d", said[-1]["text"].split(" from ")[0])
        out.append((question, all(n in got["answer_markdown"] for n in numbers) and got["provenance"]["double_check"]["status"] == "matched" and '"proof"' not in heard.getvalue(), f"{said[-1]['text'][:90]} -> {got['answer_markdown'][:120]} {heard.getvalue()[:200]}"))
    return out


def _scripted(chat: Any, steps: list[dict[str, Any]]) -> Callable[..., dict[str, Any]]:
    left = list(steps)

    def generate(self: Any, payload: Any, turn: Any) -> dict[str, Any]:
        turn.rounds += 1
        step = left.pop(0) if len(left) > 1 else left[0]
        return {"role": "model", "parts": [step]}
    return generate


def run_app(analyst: Any, chat: Any) -> list[tuple[str, bool, str]]:
    """Each app plant against a real analyst. `chat` is the app's chat module, so a plant can change it in place."""
    from ..analytics.governance import get_role
    out = []
    cls, engine, role = chat.ConversationalAnalyst, analyst.engine._engine, get_role("enterprise_analyst")
    for plant in APP:
        p = copy.copy(plant)
        p.lie = fill(p.lie, analyst.gate.counter)
        if p.model:
            p.model = [{"text": fill(step["text"], analyst.gate.counter)} if "text" in step else step for step in p.model]
        with contextlib.ExitStack() as undo:
            quiet = io.StringIO()
            undo.enter_context(contextlib.redirect_stderr(quiet))
            if p.engine:
                name, changed = p.engine(engine)
                undo.enter_context(_attached(engine, name, changed))
            if p.patch:
                undo.enter_context(p.patch(chat))
            undo.enter_context(_patched(cls, "llm_mode", (lambda self: "gemini") if p.model else (lambda self: "local")))
            if p.model:
                undo.enter_context(_patched(cls, "_generate", _scripted(chat, p.model)))
            try:
                if p.out == "csv":
                    analyst.export_csv_context(role, p.context)
                    got: dict[str, Any] = {"answer_markdown": "a file went out", "visuals": [{}]}
                elif p.out == "chart":
                    got = {"answer_markdown": "a chart went out", "visuals": [analyst.visualize_context(role, p.context, question="")]}
                elif p.out == "pin":
                    got = {"answer_markdown": "a pin went out", "visuals": [analyst.execute_visual_spec(role, copy.deepcopy(p.context))]}
                else:
                    got = analyst.answer(message=p.ask)
            except Exception as exc:
                out.append((p.name, type(exc).__name__ == "CheckFailed", f"{type(exc).__name__}: {str(exc)[:130]}"))
                continue
        out.append((p.name, *_judge(p, got, quiet.getvalue())))
    return out


@contextlib.contextmanager
def _attached(engine: Any, name: str, value: Any) -> Iterator[None]:
    setattr(engine, name, value)
    try:
        yield
    finally:
        delattr(engine, name)


def _judge(p: AppPlant, got: dict[str, Any], heard: str) -> tuple[bool, str]:
    text = str(got.get("answer_markdown") or "").replace("*", "")
    status = ((got.get("provenance") or {}).get("double_check") or {}).get("status")
    if p.fixed:
        return p.fixed in text, text[-150:]
    if status == "failed":
        return True, text[:150]
    noticed = '"proof"' in heard
    if noticed and "counted twice:" in text:
        return True, text[:150]  # the app's words were thrown out and the second count's own list was given
    if p.model:  # the lie is certain to have been told, so the only question is whether it got out
        replaced = "second count" in str((got.get("provenance") or {}).get("fallback_note") or "")
        return (p.lie.replace("*", "") not in text) if p.lie else replaced, text[:150]
    if p.lie:
        return noticed and p.lie.replace("*", "") not in text, text[:150]
    if p.patch and p.out == "answer" and not got.get("visuals"):
        return noticed, "the chart was left out"
    return False, text[:150]


def whole(counter: Any) -> int:
    """The number of people the second count holds, for a report."""
    return sum(c["now"] for c in count(counter.con(), Spec(by="d"))[0].values())


__all__ = ["APP", "SOUND", "TABLES", "FIGURES", "run_app", "run_sound", "run_files", "run_seal", "run_tables", "whole"]
