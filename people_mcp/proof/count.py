"""Layer 2's second count: a request in plain terms, counted again from the ledger, and every cell of the answer held against it."""
from __future__ import annotations

import re
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import duckdb

from . import codes, ledger

FIRST, LAST = ledger.MONTHS[0], ledger.MONTHS[-1]
HIDE = codes.HIDE_UNDER


def shift(month: str, by: int) -> str:
    n = int(month[:4]) * 12 + int(month[4:]) - 1 + by
    return f"{n // 12}{n % 12 + 1:02d}"


def window(name: str | None, start: str | None = None, end: str | None = None) -> tuple[str, str, str]:
    """(the month-end headcount is compared from, first month of hires and exits, last month). Worked out from what the name says."""
    if start and end:
        a, b = sorted((start.replace("-", "")[:6], end.replace("-", "")[:6]))
        a, b = max(a, shift(FIRST, 1)), min(b, LAST)
        return shift(a, -1), a, b
    w = (name or "13m").strip().lower()
    if m := re.fullmatch(r"(20\d{4})-(20\d{4})", w):
        return window(None, m[1], m[2])
    if m := re.fullmatch(r"(\d+)m", w):
        a = shift(LAST, 1 - int(m[1]))
    elif m := re.fullmatch(r"(20\d\d)q([1-4])", w):
        a = f"{m[1]}{3 * int(m[2]) - 2:02d}"
        return shift(a, -1), a, shift(a, 2)
    elif m := re.fullmatch(r"(20\d\d)(?:ytd)?", w):
        a = f"{m[1]}01"
    else:
        a = shift(FIRST, 1)
    return shift(a, -1), a, LAST


@dataclass(frozen=True)
class Spec:
    """What was asked for, with no table names in it."""
    by: str = ""  # a ledger column to group on, "month", or nothing for one total
    first: str = shift(FIRST, 1)
    last: str = LAST
    base: str = FIRST
    agencies: tuple[str, ...] = ()
    bureaus: tuple[str, ...] = ()
    work: tuple[str, ...] = ()
    split: str = ""  # with "month": one line per agency or bureau
    more: tuple[tuple[str, tuple[Any, ...]], ...] = ()  # other traits people had to have
    never: tuple[tuple[str, tuple[Any, ...]], ...] = ()  # traits that keep them out

    def where(self) -> tuple[str, list[Any]]:
        parts, params = ["true"], []
        for column, values, keep in (("d", self.agencies, True), ("o", self.bureaus, True), ("work", self.work, True), *((c, v, True) for c, v in self.more), *((c, v, False) for c, v in self.never)):
            if values:
                parts.append(f"{column} {'IN' if keep else 'NOT IN'} ({', '.join('?' * len(values))})")
                params += values
        return " AND ".join(parts), params

    def said(self) -> str:
        bits = [f"by {self.by}" if self.by else "in all"]
        for name, values in (("agencies", self.agencies), ("bureaus", self.bureaus), ("work", self.work), *((c, v) for c, v in self.more), *((f"not {c}", v) for c, v in self.never)):
            if values:
                bits.append(f"{name} {', '.join(map(str, values))}")
        return "; ".join([*bits, f"headcount {self.base} and {self.last}, events {self.first} to {self.last}"])


STAFF_BITS = {
    "bosses": "role IN ('Senior Executive', 'Manager / Supervisor')", "doers": "role = 'Individual Contributor'",
    "senior": "band IN ('Executive (SES / Senior Level)', 'Senior (GS-14 / GS-15)')", "stem": "stem NOT IN ('ALL OTHER OCCUPATIONS', 'UNSPECIFIED')",
    "near": "(age IN ('55-59', '60-64', '65 OR MORE') OR service = '20+ yrs')", "lasting": "lasting = 'Permanent'",
    "advanced": "degree IN ('MASTERS OR PROFESSIONAL DEGREE', 'DOCTORATE DEGREE')", "member": "member = 'ELIGIBLE_IN_BU'", "could_join": "member IN ('ELIGIBLE_IN_BU', 'ELIGIBLE_NOT_IN_BU')",
}
EXIT_BITS = {
    "left": "true", "quit": "NOT deferred AND how = 'quit'", "deferred": "deferred", "deferred_quit": "deferred AND how = 'quit'", "deferred_retired": "deferred AND how = 'retired'",
    "retired": "NOT deferred AND how = 'retired'", "let_go": "NOT deferred AND how IN ('laid off', 'let go')", "laid_off": "NOT deferred AND how = 'laid off'", "moved_out": "NOT deferred AND how = 'transferred'",
    "left_stem": "stem NOT IN ('ALL OTHER OCCUPATIONS', 'UNSPECIFIED')", "left_senior": "band IN ('Executive (SES / Senior Level)', 'Senior (GS-14 / GS-15)')",
}
HIRE_BITS = {"hired": "true", "pathways": "pathways", "moved_in": "how = 'transferred'"}

People = dict[str, int]


_WIDE = frozenset(("d", "a", "o", "work", "s"))  # what the short form of the ledger still knows about each person
_LISTS = (("staff", {"now": "true", **STAFF_BITS}), ("gone", EXIT_BITS), ("joined", HIRE_BITS))


_ONE = ("band", "role", "service", "stem", "degree", "age", "hours", "lasting", "category", "state", "place", "member")  # one more trait at a time


def shorten(con: duckdb.DuckDBPyConnection) -> None:
    """The ledger again in fewer rows, for the questions that need nothing else: one form by job and kind of work, and one for each other trait.
    Made from the ledger, never from the app's tables."""
    for table, bits in _LISTS:
        for trait in _ONE if table == "staff" else ():
            sums = ", ".join(f'coalesce(sum(n) FILTER ({w}), 0)::INT AS "n_{b}"' for b, w in bits.items())
            con.execute(f"CREATE OR REPLACE TABLE proof.staff_by_{trait} AS SELECT p, d, a, o, {trait}, {sums} FROM proof.staff GROUP BY ALL ORDER BY p, d, o")
        sums = ", ".join(f'coalesce(sum(n) FILTER ({w}), 0)::INT AS "n_{b}"' for b, w in bits.items())
        con.execute(f"CREATE OR REPLACE TABLE proof.{table}_short AS SELECT p, d, a, o, work, s, {sums} FROM proof.{table} GROUP BY ALL ORDER BY p, d, o")


def _source(table: str, bits: dict[str, str], spec: Spec) -> tuple[str, list[str]]:
    """Which form of the ledger answers this, and how each count reads there."""
    if {spec.by, spec.split, *(c for c, _ in (*spec.more, *spec.never))} - {"", "month"} <= _WIDE:
        return f"proof.{table}_short", [f'coalesce(sum("n_{b}"), 0)' for b in bits]
    others = ({spec.by, spec.split, *(c for c, _ in (*spec.more, *spec.never))} | ({"work"} if spec.work else set())) - {"", "month", "d", "a", "o"}
    if table == "staff" and len(others) == 1 and (trait := next(iter(others))) in _ONE:
        return f"proof.staff_by_{trait}", [f'coalesce(sum("n_{b}"), 0)' for b in bits]
    return f"proof.{table}", [f"coalesce(sum(n) FILTER ({w}), 0)" for w in bits.values()]


def count(con: duckdb.DuckDBPyConnection, spec: Spec) -> tuple[dict[Any, People], dict[str, People]]:
    """Everyone in each group: at the first month-end, at the last, and everyone hired or gone between. And the same by agency."""
    where, params = spec.where()
    group = spec.by or "NULL"
    out: dict[Any, People] = {}
    whole: dict[str, People] = {}
    before = {"now": "was", **{b: f"{b}_was" for b in ("bosses", "doers", "stem", "senior")}}
    blank = dict.fromkeys([*before.values(), "now", *STAFF_BITS, *EXIT_BITS, *HIRE_BITS], 0)

    def add(key: Any, agency: str, counts: Iterable[tuple[str, int]]) -> None:
        for people in (out.setdefault(key, dict(blank)), whole.setdefault(agency, dict(blank))):
            for name, n in counts:
                people[name] += n

    held = {"now": "true", **STAFF_BITS}
    source, sums = _source("staff", held, spec)
    for k, d, p, *n in con.execute(f"SELECT {group}, d, p, {', '.join(sums)} FROM {source} WHERE {where} AND p IN (?, ?) GROUP BY 1, 2, 3", [*params, spec.base, spec.last]).fetchall():
        counts = list(zip(held, map(int, n)))
        if p == spec.last:
            add(k, d, counts)
        if p == spec.base:
            add(k, d, [(before[name], v) for name, v in counts if name in before])
    if spec.by == "member" or any(c == "member" for c, _ in (*spec.more, *spec.never)):
        return out, whole  # the hire and exit files don't say who is in a union
    for table, bits in (("gone", EXIT_BITS), ("joined", HIRE_BITS)):
        source, sums = _source(table, bits, spec)
        for k, d, *n in con.execute(f"SELECT {group}, d, {', '.join(sums)} FROM {source} WHERE {where} AND p BETWEEN ? AND ? GROUP BY 1, 2", [*params, spec.first, spec.last]).fetchall():
            add(k, d, list(zip(bits, map(int, n))))
    return out, whole


def by_month(con: duckdb.DuckDBPyConnection, spec: Spec) -> dict[tuple[str, Any], People]:
    """The same for each month, and for each agency or bureau when the request splits them."""
    where, params = spec.where()
    out: dict[tuple[str, Any], People] = {}
    blank = {"now": 0, "bosses": 0, "doers": 0, **dict.fromkeys(EXIT_BITS, 0), **dict.fromkeys(HIRE_BITS, 0)}
    for table, bits in (("staff", {"now": "true", "bosses": STAFF_BITS["bosses"], "doers": STAFF_BITS["doers"]}), ("gone", EXIT_BITS), ("joined", HIRE_BITS)):
        source, sums = _source(table, bits, spec)
        for p, org, *n in con.execute(f"SELECT p, {spec.split or 'NULL'}, {', '.join(sums)} FROM {source} WHERE {where} AND p BETWEEN ? AND ? GROUP BY 1, 2", [*params, spec.base, spec.last]).fetchall():
            out.setdefault((p, org), dict(blank)).update(zip(bits, map(int, n)))
    return out


# ---------- what each published figure is ----------

def _of(a: float, b: float, times: float = 100.0) -> float | None:
    return times * a / b if b else None


_mean = lambda c: (c["was"] + c["now"]) / 2  # noqa: E731
# figure: (how it is worked out, decimals shown, the counts of people it rests on)
FIGURES: dict[str, tuple[Callable[[People], float | None], int, tuple[str, ...]]] = {
    "headcount": (lambda c: c["now"], 0, ("now",)), "hc_start": (lambda c: c["was"], 0, ("was",)),
    "net_change": (lambda c: c["now"] - c["was"], 0, ("now", "was")), "net_change_pct": (lambda c: _of(c["now"] - c["was"], c["was"]), 1, ("now", "was")),
    "span_of_control": (lambda c: _of(c["doers"], c["bosses"], 1), 2, ()), "manager_share_pct": (lambda c: _of(c["bosses"], c["now"]), 1, ()),
    "span_shift": (lambda c: c["doers"] / c["bosses"] - c["doers_was"] / c["bosses_was"] if c["bosses"] and c["bosses_was"] else None, 2, ()),
    "senior_band_pct": (lambda c: _of(c["senior"], c["now"]), 1, ()), "stem_pct": (lambda c: _of(c["stem"], c["now"]), 1, ()),
    "retirement_risk_pct": (lambda c: _of(c["near"], c["now"]), 1, ()), "permanent_pct": (lambda c: _of(c["lasting"], c["now"]), 1, ()),
    "adv_degree_pct": (lambda c: _of(c["advanced"], c["now"]), 1, ()), "union_coverage_pct": (lambda c: _of(c["member"], c["could_join"]), 1, ()),
    "hires": (lambda c: c["hired"], 0, ("hired",)), "pathways_hires": (lambda c: c["pathways"], 0, ("pathways",)),
    "transfers_in": (lambda c: c["moved_in"], 0, ()), "transfers_out": (lambda c: c["moved_out"], 0, ()),
    "hiring_rate_pct": (lambda c: _of(c["hired"], _mean(c)), 2, ("hired",)), "early_career_share_pct": (lambda c: _of(c["pathways"], c["hired"]), 1, ("pathways", "hired")),
    "separations": (lambda c: c["left"], 0, ("left",)), "core_vol_quits": (lambda c: c["quit"], 0, ("quit",)), "drp_exits": (lambda c: c["deferred"], 0, ("deferred",)),
    "drp_quits": (lambda c: c["deferred_quit"], 0, ()), "drp_retirements": (lambda c: c["deferred_retired"], 0, ()),
    "core_retirements": (lambda c: c["retired"], 0, ("retired",)), "involuntary_rif": (lambda c: c["let_go"], 0, ("let_go",)), "reductions_in_force": (lambda c: c["laid_off"], 0, ("laid_off",)),
    "total_sep_rate_pct": (lambda c: _of(c["left"], _mean(c)), 2, ("left",)), "core_vol_attrition_pct": (lambda c: _of(c["quit"], _mean(c)), 2, ("quit",)),
    "drp_takeup_pct": (lambda c: _of(c["deferred"], _mean(c)), 2, ("deferred",)), "core_retirement_pct": (lambda c: _of(c["retired"], _mean(c)), 2, ("retired",)),
    "involuntary_rif_pct": (lambda c: _of(c["let_go"], _mean(c)), 2, ("let_go",)), "backfill_ratio": (lambda c: _of(c["hired"], c["left"], 1), 2, ("hired", "left")),
    "recorded_net_flow": (lambda c: c["hired"] - c["left"], 0, ("hired", "left")), "change_not_in_records": (lambda c: c["now"] - c["was"] - c["hired"] + c["left"], 0, ("hired", "left")),
}
MONTHLY: dict[str, tuple[Callable[[People], float | None], int, tuple[str, ...]]] = {
    **{k: FIGURES[k] for k in ("headcount", "span_of_control", "hires", "separations", "core_vol_quits", "drp_exits", "core_retirements", "involuntary_rif", "recorded_net_flow")},
    "monthly_sep_rate_pct": (lambda c: _of(c["left"], c["now"]), 2, ("left",)), "core_vol_rate_pct": (lambda c: _of(c["quit"], c["now"]), 2, ("quit",)), "drp_rate_pct": (lambda c: _of(c["deferred"], c["now"]), 2, ("deferred",)),
}


def same(shown: Any, true: float | None, places: int) -> bool:
    """Equal as printed. One side may round a half up and the other to even, so half a last digit is allowed either way."""
    if true is None:
        return shown in (None, 0, 0.0)
    return isinstance(shown, (int, float)) and not isinstance(shown, bool) and abs(float(shown) - true) <= (0.5000001 * 10 ** -places if places else 1e-9)


def hidden_label(n: float | None) -> str:
    return "nothing" if n is None else f"under {HIDE}" if 0 < abs(n) < HIDE else f"{n:,.2f}".rstrip("0").rstrip(".") if isinstance(n, float) else f"{n:,}"


@dataclass
class Verdict:
    """What the second count made of one table."""
    cells: int = 0
    wrong: list[str] = field(default_factory=list)
    leaks: list[str] = field(default_factory=list)
    skipped: set[str] = field(default_factory=set)
    spec: Spec | None = None
    truth: dict[Any, People] = field(default_factory=dict)
    names: dict[Any, str] = field(default_factory=dict)
    figures: dict[str, Any] = field(default_factory=dict)
    kinds: list[set[tuple[str, bool]]] = field(default_factory=list)  # for a custom query: the kinds of exit or hire behind each number it returned
    fits: set[Any] = field(default_factory=set)  # the groups that belong in the table, listed or not
    about: dict[str, str] = field(default_factory=dict)  # and what each of its columns counts, in a word
    bureaus: list[frozenset[str]] = field(default_factory=list)  # the bureaus each of its tests on an agency lets in
    only: set[str] = field(default_factory=set)  # the traits it limits people to
    uses: set[str] = field(default_factory=set)  # every trait it looks at

    @property
    def ok(self) -> bool:
        return not self.wrong and not self.leaks


# Numbers in a row that aren't counted from people here. They are named on the page as not double-checked.
UNCOUNTED = {"avg_annual_pay": "pay", "pay_coverage_pct": "pay", "avg_tenure_yrs": "years of service", "ai_exposure_pct": "AI exposure", "high_ai_share_pct": "AI exposure", "role_complexity_jz": "job complexity"}


def _cells(v: Verdict, row: dict[str, Any], people: People, label: str, figures: dict[str, Any]) -> None:
    for key, shown in row.items():
        if key not in figures:
            if isinstance(shown, (int, float)) and not isinstance(shown, bool):
                v.skipped.add(key)
            continue
        work, places, behind = figures[key]
        v.cells += 1
        if shown is None:
            continue
        true = work(people)
        if small := [b for b in behind if 0 < people[b] < HIDE]:
            v.leaks.append(f"{key} for {label} rests on under {HIDE} people ({small[0]})")
        elif not same(shown, true, places):
            v.wrong.append(f"{key} for {label}: shown {hidden_label(shown)}, counted again {hidden_label(None if true is None else round(true, places) if places else int(true))}")


def _blank_for_a_reason(v: Verdict, rows: list[dict[str, Any]], truth: dict[Any, People], key: Callable[[dict[str, Any]], Any], figures: dict[str, Any]) -> None:
    """A blank means a small group is being protected. A blank with nothing small anywhere near it is a number that went missing."""
    for name, (_, _, behind) in figures.items():
        blanks = [r for r in rows if name in r and r[name] is None]
        if not blanks or not behind:
            continue
        small = any(0 < p[b] < HIDE or p.get("now", HIDE) < HIDE or 0 < p.get("was", HIDE) < HIDE for p in truth.values() for b in behind)
        if not small and any((p := truth.get(key(r))) and figures[name][0](p) for r in blanks):
            v.wrong.append(f"{name} is blank for {len(blanks)} groups and nothing there is small enough to hide")


class Counter:
    """Counts again. One read-only connection to the ledger, shared by every request."""

    def __init__(self, db: Path) -> None:
        self.db, self._con, self._lock = Path(db), None, threading.Lock()
        self._labels: dict[str, dict[str, str]] = {}
        self._held: dict[Spec, Any] = {}

    def con(self) -> duckdb.DuckDBPyConnection:
        with self._lock:
            if self._con is None:
                self._con = duckdb.connect(str(self.db), read_only=True)
            return self._con.cursor()

    def count(self, spec: Spec) -> tuple[dict[Any, People], dict[str, People]]:
        """`count`, remembered. The file never changes while it is open, so neither does the answer."""
        with self._lock:
            held = self._held.get(spec)
        if held is None:
            held = count(self.con(), spec)
            with self._lock:
                if len(self._held) >= 200:
                    self._held.pop(next(iter(self._held)))
                self._held[spec] = held
        return tuple({k: dict(c) for k, c in part.items()} for part in held)  # type: ignore[return-value]

    def labels(self) -> dict[str, dict[str, str]]:
        if not self._labels:
            con = self.con()
            names = con.execute("SELECT o, d, o_name, d_name FROM proof.names").fetchall()
            self._labels = {"o": {r[0]: r[2] for r in names}, "d": {r[1]: r[3] for r in names}, "home": {r[0]: r[1] for r in names}, "any": {}}
            for kind, code, name in con.execute("SELECT kind, code, name FROM proof.labels UNION ALL SELECT 's', s, name FROM proof.jobs").fetchall():
                if name is None:
                    continue
                self._labels["any"].setdefault(f"{kind}:{code}", set()).add(name)
        return self._labels

    def parents(self) -> list[tuple[str, str]]:
        """Each bureau and the agency it sits in, such as Army or Navy inside Defense."""
        if not hasattr(self, "_parents"):
            self._parents = self.con().execute("SELECT o, a FROM proof.names").fetchall()
        return self._parents

    # ---------- one check per kind of table ----------

    def rows(self, spec: Spec, result: dict[str, Any], *, counted: tuple[dict[Any, People], dict[str, People]] | None = None, limit: int | None = None, sort: str = "headcount", desc: bool = True, keep: Callable[[People], bool] = lambda c: c["now"] > 0 or c["was"] > 0,
             figures: dict[str, Any] = FIGURES, by_name: bool = False, blank: str | None = None, totals: bool = False, left_out: Iterable[Any] = ()) -> Verdict:
        v = Verdict(spec=spec)
        truth, whole = counted or self.count(spec)
        if blank is not None and None in truth:
            truth[blank] = truth.pop(None)
        for k in left_out:
            truth.pop(k, None)
        v.truth, rows, labels = truth, result.get("rows") or [], self.labels()
        key = (lambda r: r.get("name")) if by_name else (lambda r: r.get("code", r.get("name")))
        kind = spec.by if spec.by in ("d", "a", "o", "s") else ""
        seen: set[Any] = set()
        for r in rows:
            k = key(r)
            if k in seen:
                v.wrong.append(f"{r.get('name')} is in the table twice")
            seen.add(k)
            if k not in truth:
                v.wrong.append(f"{r.get('name')} is in the table and nobody there fits the request")
                continue
            v.names[k] = str(r.get("name"))
            if kind and r.get("name") not in labels["any"].get(f"{kind}:{k}", set()):
                v.wrong.append(f"{k} is labelled {r.get('name')}, which is not its name")
            if r.get("suppressed"):
                if any(isinstance(r.get(f), (int, float)) for f in ("headcount", "hc_start", "hires", "separations")):
                    v.leaks.append(f"a hidden group ({r.get('name')}) still shows its numbers")
                continue
            _cells(v, r, truth[k], str(r.get("name")), figures)
        _blank_for_a_reason(v, rows, truth, key, figures)
        want = v.fits = {k for k, c in truth.items() if keep(c)}
        if limit is None or len(rows) < limit:
            if missing := want - seen:
                v.wrong.append(f"{len(missing)} groups that fit the request are missing, such as {labels['o'].get(next(iter(sorted(map(str, missing)))), sorted(map(str, missing))[0])}")
        elif sort in figures:
            work, places, behind = figures[sort]
            value = lambda k: None if truth[k]["now"] < HIDE or (places and 0 < truth[k]["was"] < HIDE) or any(0 < truth[k][b] < HIDE for b in behind) else work(truth[k])  # noqa: E731
            shown = {key(r) for r in rows if r.get(sort) is not None}
            inside = [x for k in shown if k in truth and (x := value(k)) is not None]
            outside = [x for k in want - seen if (x := value(k)) is not None]
            slack = 10 ** -places if places else 0
            left = sum(x > min(inside) + slack if desc else x < max(inside) - slack for x in outside) if inside else 0
            if left > (1 if any(value(k) is None for k in want) else 0):  # one can be hidden along with a small group
                v.wrong.append(f"the table says it is the top {len(rows)} by {sort} and leaves out a group that belongs in it")
        self._extremes(v, result, figures, {v.names.get(k, k): k for k in seen}, truth, want, kind, labels)
        if totals:
            self._totals(v, whole, result, rows, key)
        v.figures = figures
        return v

    def _extremes(self, v: Verdict, result: dict[str, Any], figures: dict[str, Any], by_label: dict[str, Any], truth: dict[Any, People], want: set[Any], kind: str, labels: dict[str, Any]) -> None:
        """'The most' and 'the fewest', which the words lean on."""
        for side, pick in (("highest", max), ("lowest", min)):
            for name, best in (result.get(side) or {}).items():
                if name not in figures or not isinstance(best, dict):
                    continue
                same_name = [c for c in truth if best["name"] in labels["any"].get(f"{kind}:{c}", ())] if kind else [c for c in (by_label.get(best["name"]), best["name"]) if c in truth]
                if not same_name:  # several bureaus can share a name, such as each agency's inspector general
                    v.wrong.append(f"{side} {name}: names {best['name']}, which isn't in the request")
                    continue
                work, places, behind = figures[name]
                v.cells += 1
                k = next((c for c in same_name if same(best["value"], work(truth[c]), places)), same_name[0])
                if not same(best["value"], work(truth[k]), places):
                    v.wrong.append(f"{side} {name}: says {best['name']} at {hidden_label(best['value'])}, counted again {hidden_label(work(truth[k]))}")
                    continue
                if not want:
                    continue
                rests = (*behind, "now", "was")
                small = {c for c in want if truth[c]["now"] < HIDE or any(0 < truth[c].get(b, 0) < HIDE for b in rests)}
                clear = [x for c in want - small if (x := work(truth[c])) is not None and str(c).lower() not in ("unspecified", "unmapped", "redacted", "unknown", "none")]
                slack = 10 ** -places / 2 if places else 0
                beyond = sum(x > best["value"] + slack if side == "highest" else x < best["value"] - slack for x in clear)
                if beyond > (2 if small else 0):  # a small group takes its nearest neighbour into hiding with it
                    v.wrong.append(f"{side} {name}: {best['name']} isn't it")

    def _totals(self, v: Verdict, whole: dict[str, People], result: dict[str, Any], rows: list[dict[str, Any]], key: Callable[[dict[str, Any]], Any]) -> None:
        said = result.get("totals") or {}
        hidden = {k for k, c in whole.items() if c["now"] < HIDE}  # an agency left with nobody is hidden like one with three
        if len(hidden) == 1 and len(whole) > 1:
            hidden.add(min((k for k in whole if k not in hidden and whole[k]["now"]), key=lambda k: whole[k]["now"], default=next(iter(hidden))))
        shown = [c for k, c in whole.items() if k not in hidden]
        add = lambda f: sum(c[f] for c in shown)  # noqa: E731
        truth = {"total_headcount": add("now"), "total_start_headcount": add("was"), "total_net_change": add("now") - add("was"), "total_seps": add("left"), "total_drp_exits": add("deferred"), "total_core_vol_quits": add("quit"),
                 "total_core_retirements": add("retired"), "total_involuntary_rif": add("let_go"), "total_reductions_in_force": add("laid_off"), "total_hires": add("hired"),
                 "total_other_seps": add("left") - add("deferred") - add("quit") - add("retired") - add("let_go"), "recorded_net_flow": add("hired") - add("left"),
                 "change_not_in_records": add("now") - add("was") - add("hired") + add("left")}
        for name, true in truth.items():
            if name in said and said[name] is not None:
                v.cells += 1
                if name.startswith("total_") and name not in ("total_net_change", "total_headcount", "total_start_headcount") and 0 < true < HIDE:
                    v.leaks.append(f"{name} rests on under {HIDE} people")
                elif said[name] != true:
                    v.wrong.append(f"{name}: shown {hidden_label(said[name])}, counted again {hidden_label(true)}")
        if (p := said.get("total_net_change_pct")) is not None and not same(p, _of(truth["total_net_change"], truth["total_start_headcount"]), 1):
            v.wrong.append(f"total_net_change_pct: shown {p}")
        part = result.get("shown_totals") or {}
        for name, figure in (("total_headcount", "headcount"), ("total_net_change", "net_change"), ("total_hires", "hires"), ("total_seps", "separations"), ("total_drp_exits", "drp_exits")):
            if part.get(name) is not None:
                v.cells += 1
                true = sum(int(FIGURES[figure][0](v.truth[key(r)]) or 0) for r in rows if key(r) in v.truth and r.get(figure) is not None)
                if part[name] != true:
                    v.wrong.append(f"{name} of the groups shown: shown {hidden_label(part[name])}, counted again {hidden_label(true)}")

    def months(self, spec: Spec, result: dict[str, Any]) -> Verdict:
        con, v = self.con(), Verdict(spec=spec)
        truth = by_month(con, spec)
        rows, labels = result.get("rows") or [], self.labels()
        column = {"d": "department_code", "o": "sub_agency_code"}.get(spec.split)
        want = {k for k in truth if k[0] >= spec.first and truth[k]["now"] + truth[k]["left"] + truth[k]["hired"] > 0}
        seen, lines = set(), {}
        for r in rows:
            k = (str(r.get("period")), r.get(column) if column else None)
            seen.add(k)
            label = f"{r.get('name') or ''} {k[0]}".strip()
            if k not in truth:
                v.wrong.append(f"{label} is in the table and has nobody in it")
                continue
            if r.get("month_label") != f"{k[0][:4]}-{k[0][4:]}":
                v.wrong.append(f"{label} is labelled {r.get('month_label')}")
            if column and r.get("name") not in labels["any"].get(f"{spec.split}:{k[1]}", set()):
                v.wrong.append(f"{k[1]} is labelled {r.get('name')}, which is not its name")
            lines.setdefault(k[1], []).append(r)
            if r.get("suppressed"):
                continue
            _cells(v, r, truth[k], label, MONTHLY)
            v.skipped.discard("headcount_change")
            before = truth.get((shift(k[0], -1), k[1]))
            if r.get("headcount_change") is not None:
                v.cells += 1
                if before is None or r["headcount_change"] != truth[k]["now"] - before["now"]:
                    v.wrong.append(f"headcount_change for {label}: shown {hidden_label(r['headcount_change'])}")
            v.skipped -= {"change_not_in_records"}
        if missing := {k for k in want if k[0] <= spec.last} - seen:
            v.wrong.append(f"{len(missing)} months are missing, such as {min(m[0] for m in missing)}")
        order = [str(r.get("period")) for r in rows]
        if order != sorted(order):
            v.wrong.append("the months are out of order")
        summary = result.get("summary") or {}
        for org, group in lines.items():
            part = summary.get(str(group[0].get("name") or group[0].get(column) or "")) if column else summary
            self._summary(v, part or {}, [(str(r["period"]), truth[(str(r["period"]), org)]) for r in group if not r.get("suppressed") and (str(r["period"]), org) in truth], truth.get((spec.base, org)))
        v.truth, v.figures = truth, MONTHLY
        v.names = {k: k[0] for k in truth}
        return v

    def _summary(self, v: Verdict, said: dict[str, Any], line: list[tuple[str, People]], opened: People | None) -> None:
        if not said or not line:
            return
        tag = lambda p: f"{p[:4]}-{p[4:]}"  # noqa: E731
        total = lambda f: sum(c[f] for _, c in line)  # noqa: E731
        truth: dict[str, Any] = {"total_months": len(line), "total_hires": total("hired"), "total_separations": total("left"),
                                 "months_hires_exceed_seps": sum(c["hired"] > c["left"] for _, c in line), "months_seps_exceed_hires": sum(c["left"] > c["hired"] for _, c in line),
                                 "min_hires": min(c["hired"] for _, c in line), "max_hires": max(c["hired"] for _, c in line), "max_seps": max(c["left"] for _, c in line), "max_drp_exits": max(c["deferred"] for _, c in line),
                                 "months_hires_exceeded": [tag(p) for p, c in line if c["hired"] > c["left"]]}
        for name, true in truth.items():
            if said.get(name) is None:
                continue
            v.cells += 1
            if said[name] != true:
                v.wrong.append(f"{name}: shown {said[name]}, counted again {true if not isinstance(true, int) else hidden_label(true)}")
        for name, f, pick in (("min_hires_month", "hired", min), ("max_hires_month", "hired", max), ("max_seps_month", "left", max), ("max_drp_month", "deferred", max)):
            if said.get(name) and said[name] not in {tag(p) for p, c in line if c[f] == pick(x[f] for _, x in line)}:
                v.wrong.append(f"{name}: says {said[name]}")
        events = [(p, c) for p, c in line if p != FIRST]
        for name, f, places in (("hires", "hired", 0), ("separations", "left", 0), ("core_vol_quits", "quit", 0), ("drp_exits", "deferred", 0)):
            if (shown := (said.get("monthly_average") or {}).get(name)) is not None and events:
                v.cells += 1
                if abs(shown - sum(c[f] for _, c in events) / len(events)) > 0.51:
                    v.wrong.append(f"monthly average {name}: shown {shown}")
        for name, true in (("opening_headcount", opened and opened["now"]), ("closing_headcount", line[-1][1]["now"]), ("net_change", opened and line[-1][1]["now"] - opened["now"]), ("recorded_net_flow", total("hired") - total("left"))):
            if said.get(name) is not None and true is not None:
                v.cells += 1
                if said[name] != true:
                    v.wrong.append(f"{name}: shown {hidden_label(said[name])}, counted again {hidden_label(true)}")
