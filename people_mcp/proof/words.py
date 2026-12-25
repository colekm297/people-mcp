"""Each number in the words, charts, tables and files, tied back to its agency, measure, unit and direction in the second count."""
from __future__ import annotations

import bisect
import csv
import io
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from .ask import EXITS, STATES, Asked, Name, Reader, _loose, _when, fits, plain
from .codes import HIDE_UNDER as HIDE
from .count import FIGURES, MONTHLY, People, Spec, Verdict, hidden_label, same

FAMILY = {
    "headcount": "size", "hc_start": "size", "net_change": "change", "net_change_pct": "change", "headcount_change": "change", "hires": "hired", "hiring_rate_pct": "hired", "pathways_hires": "early", "early_career_share_pct": "early",
    "transfers_in": "moved", "transfers_out": "moved", "separations": "left", "total_sep_rate_pct": "left", "monthly_sep_rate_pct": "left", "core_vol_quits": "quit", "core_vol_attrition_pct": "quit", "core_vol_rate_pct": "quit", "drp_quits": "deferred",
    "drp_exits": "deferred", "drp_takeup_pct": "deferred", "drp_rate_pct": "deferred", "drp_retirements": "deferred", "core_retirements": "retired", "core_retirement_pct": "retired", "involuntary_rif": "let_go", "involuntary_rif_pct": "let_go",
    "reductions_in_force": "laid_off", "backfill_ratio": "backfill", "span_of_control": "span", "span_shift": "span", "manager_share_pct": "bosses", "senior_band_pct": "senior", "stem_pct": "stem", "retirement_risk_pct": "near", "permanent_pct": "lasting",
    "adv_degree_pct": "degree", "union_coverage_pct": "union", "recorded_net_flow": "flow", "change_not_in_records": "gap", "share_pct": "share", "stem_drain_ratio": "stem", "senior_drain_ratio": "senior", "restructuring_impact_score": "score",
    "total_seps": "left", "total_hires": "hired", "engineers": "engineers", "engineering_jobs": "engineering",
}
LABELS: tuple[tuple[str, re.Pattern[str]], ...] = tuple((k, re.compile(p, re.I)) for k, p in (
    ("gap", r"not in (?:opm's )?(?:hire|the hire)"), ("flow", r"hires minus|net flow"), ("backfill", r"backfill|hires per (?:separation|exit)"), ("span", r"\bspan\b|per manager"), ("near", r"retirement[- ](?:eligible|risk|cliff)|near(?:ing)? retirement"),
    ("score", r"impact score"), ("early", r"early[- ]career|pathways"), ("deferred", r"deferred|\bdrp\b|buyout"), ("quit", r"\bquit|\bvoluntary"), ("retired", r"retire"), ("laid_off", r"lay-?offs?|laid off|reductions? in force"),
    ("let_go", r"involuntary|\brif\b|terminat|fired|firing"), ("moved", r"transfer"), ("left", r"separation|\bexits?\b|\bleft\b|departure|attrition|turnover"), ("hired", r"\bhir(?:e|es|ed|ing)\b|accession"), ("engineering", r"engineering jobs|jobs in engineering|engineering and architecture"), ("engineers", r"\bengineers?\b"),
    ("senior", r"senior"), ("stem", r"\bstem\b"), ("lasting", r"permanent"), ("bosses", r"manager share|supervisor share|managers"), ("degree", r"degree"), ("union", r"union"), ("share", r"\bshare\b|distribution"),
    ("change", r"\bnet\b|change|chg|growth|shrink|shift"), ("size", r"headcount|employees|\bhc\b|staff|workforce|people|active"),
))


def family(label: str) -> str:
    return next((k for k, p in LABELS if p.search(label or "")), "")


def _fam(figure: str) -> str:
    """The measure behind a figure. A custom query's columns are read by their names."""
    return family(figure[4:].replace("_", " ")) if figure.startswith("sql:") else FAMILY.get(figure, "")


def unit_of(figure: str) -> str:
    if figure.startswith("sql:"):
        return "pct" if re.search(r"pct|percent|share|(?<![a-z])rate", figure) else "ratio" if re.search(r"(?<![a-z])ratio", figure) else "count"
    return "pct" if figure.endswith("_pct") else "score" if figure.endswith("_score") else "ratio" if figure in ("backfill_ratio", "span_of_control", "span_shift", "stem_drain_ratio", "senior_drain_ratio") else "count"


_FORMAT = {"count": "count", "int": "count", "pct": "pct", "ratio": "ratio", "score": "score", "x": "ratio"}


@dataclass(frozen=True)
class Fact:
    who: str  # "" when the number is for everyone the request covers
    key: Any
    figure: str
    value: float
    places: int
    table: int


@lru_cache(64)
def _any_of(forms: tuple[str, ...]) -> re.Pattern[str]:
    return re.compile(r"(?<![a-z0-9])(?:" + "|".join(f"({_loose(f)})" for f in forms) + r")(?![a-z0-9])")


@dataclass
class Table:
    """One checked table, ready to be read against what was written about it."""
    verdict: Verdict
    kind: str  # d, a, o, or "" when its groups aren't agencies
    result: dict[str, Any]

    @property
    def spec(self) -> Spec:
        return self.verdict.spec  # type: ignore[return-value]


class Book:
    """Everything the second count knows about the tables behind one answer."""

    def __init__(self, tables: list[Table], labels: dict[str, dict[str, Any]], reader: Reader, custom: list[Fact] | tuple[()] = ()) -> None:
        self.tables, self.labels, self.reader = tables, labels, reader
        self._groups: tuple[re.Pattern[str] | None, list[str]] | None = None
        self.facts: list[Fact] = []
        self.by_value: dict[tuple[str, int], list[Fact]] = {}
        for i, t in enumerate(tables):
            v = t.verdict
            single = self._single(t.spec)
            for key, people in v.truth.items():
                who = str(key[1] or "") if isinstance(key, tuple) else str(key)
                for figure, (work, places, _) in v.figures.items():
                    if (value := work(people)) is not None:
                        self.facts.append(Fact(who if not isinstance(key, tuple) or who else single, key, figure, value, places, i))
            for figure, value in self._totals(t):
                self.facts.append(Fact(single, None, figure, value, 1 if figure.endswith("_pct") else 0, i))
            if t.spec.by == "month":
                for start, (org, got) in ((p, x) for p in {t.spec.base, t.spec.first} for x in self._lines(t, p).items()):
                    self.facts += [Fact(org or single, f"line {start}", figure, value, 1 if figure.endswith("_pct") else 0, i) for figure, value in got.items()]
        self.facts += custom
        for f in self.facts:
            self.by_value.setdefault((unit_of(f.figure), round(abs(f.value))), []).append(f)

    @staticmethod
    def _single(s: Spec) -> str:
        return s.bureaus[0] if len(s.bureaus) == 1 else s.agencies[0] if len(s.agencies) == 1 and not s.bureaus else ""

    @staticmethod
    def _totals(t: Table) -> Iterator[tuple[str, float]]:
        groups = list(t.verdict.truth.values())
        if not groups:
            return
        whole = {k: sum(g[k] for g in groups if k in g) for k in groups[0]}
        if t.spec.by == "month":
            months = {k: c for k, c in t.verdict.truth.items() if isinstance(k, tuple) and k[0] >= t.spec.first}
            whole = {k: sum(g[k] for g in months.values()) for k in groups[0] if k not in ("now", "bosses", "doers")}
            for figure, bit in (("hires", "hired"), ("separations", "left"), ("core_vol_quits", "quit"), ("drp_exits", "deferred"), ("core_retirements", "retired"), ("involuntary_rif", "let_go")):
                if bit in whole:
                    yield figure, whole[bit]
                    yield figure, whole[bit] / max(1, len({k[0] for k in months}))  # what it averages a month
            for figure in ("monthly_sep_rate_pct", "core_vol_rate_pct", "drp_rate_pct"):
                rates = [x for c in months.values() if (x := MONTHLY[figure][0](c)) is not None]
                if rates:
                    yield figure, sum(rates) / len(rates)
            return
        for figure, (work, _, _) in t.verdict.figures.items():
            if figure != "share_pct" and (value := work(whole)) is not None:
                yield figure, value

    @staticmethod
    def _lines(t: Table, start: str) -> dict[str, dict[str, float]]:
        """Each line of a monthly table: where it stood in the month it starts from, where it finished, and what it added up to."""
        out: dict[str, dict[str, float]] = {}
        months = {k: c for k, c in t.verdict.truth.items() if isinstance(k, tuple) and k[0] >= start}
        for org in {k[1] for k in months}:
            a, b = (months[pick(k for k in months if k[1] == org)]["now"] for pick in (min, max))
            line = [months[k] for k in months if k[1] == org and k[0] >= t.spec.first]
            got: dict[str, float] = {"net_change": b - a, **({"net_change_pct": 100 * (b - a) / a} if a else {})}
            for figure, bit in (("hires", "hired"), ("separations", "left"), ("core_vol_quits", "quit"), ("drp_exits", "deferred"), ("core_retirements", "retired"), ("involuntary_rif", "let_go")):
                if line and bit in line[0]:
                    got[figure] = sum(c[bit] for c in line)
            out[str(org or "")] = got
        return out

    def near(self, value: float, places: int, unit: str) -> list[Fact]:
        """The facts a printed number could be, at the precision it was printed."""
        slack = 0.5000001 * 10 ** -places if places or unit != "count" else 0.5
        out = []
        for whole in range(int(abs(value)) - 1, int(abs(value)) + 3):
            for f in self.by_value.get((unit, whole), ()):
                twice = 0.5 * 10 ** -f.places if places and f.places > places else 0  # 5.449 is held as 5.45 and printed as 5.5
                if abs(abs(f.value) - abs(value)) <= max(slack + twice, 0.5000001 * 10 ** -f.places if f.places and places >= f.places else 0):
                    out.append(f)
        return out

    # ---------- who a word in the text is about ----------

    def names(self, text: str) -> list[Name]:
        """Every agency in the text, and every state, job, kind of work or other group the tables are split by."""
        if self._groups is None:
            called: dict[str, str] = {}
            for t in self.tables:
                if not t.kind and t.spec.by != "month":
                    for key in t.verdict.truth:
                        for label in self.group_labels(t.spec.by, str(key)):
                            called.setdefault(label, str(key))
            forms = tuple(sorted((f for f in called if len(f) > 2), key=lambda f: (-len(f), f)))
            self._groups = (_any_of(forms) if forms else None, [called[f] for f in forms])
        out, (pattern, keys) = self.reader.names(text, shared=True), self._groups
        if pattern:
            mine = [Name(m.start(), m.end(), "g", keys[m.lastindex - 1], m[0]) for m in pattern.finditer(text.lower())]
            # "Army" inside "Army Nurse Corps Officer" is the job's name, and "Labor" inside a job title isn't the department
            out = sorted([n for n in out if not any(g.start <= n.start and n.end <= g.end for g in mine)] + [g for g in mine if not any(n.start <= g.start and g.end <= n.end and (n.start, n.end) != (g.start, g.end) for n in out)], key=lambda n: n.start)
        return out

    def group_labels(self, by: str, key: str) -> set[str]:
        """What a state, a job or a kind of work is called in a sentence."""
        if key == "DC":
            return {"district of columbia", "washington d c", "washington dc", "washington district of columbia"}
        said = {STATES.get(key, "")} if by == "state" else set(self.labels["any"].get(f"s:{key}", ())) if by == "s" else {key, key.split(" (")[0]}
        if " / " in (bare := key.split(" (")[0]) and by not in ("s", "state"):  # "term or non-permanent", "managers and supervisors"
            a, b = bare.split(" / ", 1)
            said |= {f"{a}{s} {w} {b}{s}" for w in ("or", "and") for s in ("", "s")} | ({"Non-Permanent"} if b == "Non-Permanent" else set())
        said |= {"65 OR MORE": {"65 or older", "65 and older", "65 and over", "65 or over"}, "LESS THAN 20": {"under 20", "under the age of 20", "younger than 20"}}.get(key, set())
        return {f for n in said if (f := plain(n))}

    def official(self, code: str) -> tuple[str, set[str]]:
        for kind in "doa":
            if names := self.labels["any"].get(f"{kind}:{code}"):
                return kind, names
        return "", {code}

    def is_called(self, label: str, code: str) -> bool:
        kind, names = self.official(code)
        if not kind:
            return plain(label) == plain(code)
        return any(fits(label, n, kind, code) for n in names)


SENTENCES = re.compile(r"(?<!\.[A-Z]\.)(?<!vs\.)(?<=[.!?])\s+(?=[A-Z*\-•\d])|\n+")
CLAIM = re.compile(r"\b(?:most|highest|largest|biggest|greatest|led|leads|leading|top|widest|steepest|sharpest|fastest|fewest|lowest|smallest|least|slowest)\b", re.I)
NUMBER = re.compile(r"(?<![\w.,$/#-])(?P<sign>[-−+–]?)(?P<usd>\$?)(?P<n>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)(?P<unit>\s?(?:%|percent\b|percentage points?\b|pp\b|x\b|K\b|M\b|B\b|(?:million|billion|thousand)\b))?(?![\w])")
_SPLIT = re.compile(r"(?<!\.[A-Z]\.)(?<!vs\.)(?<=[.!?])\s+(?=[A-Z*\-•\d])|\n+")  # not after the "U.S." in "U.S. Army"
_CLAUSE = re.compile(r"[;]|,\s+(?:while|and|but|with|against|whereas|followed by|compared)\b|\bwhile\b|\bwhereas\b|\bbut\b|\bcompared (?:with|to)\b|\bagainst\b")
_YEAR = re.compile(r"^(?:19|20)\d\d$")
_UP = re.compile(r"\b(?:rose|grew|gr[eo]w(?:th|ing)?|gain(?:ed|s)?|added|adding|increas\w+|climb\w*|expand\w*|(?<!take-)(?<!take )(?<!made )up(?! to)|swelled|net gain)\b", re.I)
_DOWN = re.compile(r"\b(?:fell|fall(?:en|ing)?|drop\w*|lost|los(?:e|es|ing)|loss(?:es)?|declin\w+|decreas\w+|shr[aiu]nk\w*|down|cut|fewer|reduc\w+|contract\w+|net loss|smaller)\b", re.I)
_MOST = re.compile(r"\b(?:most|highest|largest|biggest|greatest|led|leads|leading|top|widest|steepest|sharpest|fastest)\b", re.I)
_LEAST = re.compile(r"\b(?:fewest|lowest|smallest|least|slowest|narrowest)\b", re.I)
_HEDGE = re.compile(r"\b(?:next|second|third|followed|among|one of|after|shown|these|of the)\b", re.I)


NOBODY = frozenset(("redacted", "unspecified", "invalid", "no data reported", "unknown", "none", ""))  # OPM's words for a record with no group


@dataclass
class Slip:
    """Something written that the second count doesn't bear out."""
    sentence: str
    why: str


def _worth_checking(m: re.Match[str], text: str) -> bool:
    n, unit = m["n"], (m["unit"] or "").strip()
    after, before = text[m.end():m.end() + 24].lower(), text[max(0, m.start() - 24):m.start()].lower()
    if re.search(r"\b(?:bureaus?|agencies|agency|departments?|groups?|units?|those|ones|components?) (?:with|of|over|having|employing)(?: at least| more than| over| under| fewer than| a minimum of)?[ *]+$", text[max(0, m.start() - 60):m.start()], re.I) and int(float(n.replace(",", ""))) % 50 == 0:
        return False  # "among bureaus with at least 1,000 people" is where the line was drawn
    if unit or m["usd"] or "," in n or "." in n or m["sign"] == "+":
        return True
    if n == "0" and re.match(r"\*{0,2} (?:exits?|hires?|people|quits?|deferred|separations?|retirements?|layoffs?)\b", after):
        return True  # "0 exits" is a claim, and a hidden number is not a zero
    if int(n) >= 13 and re.match(r"\*{0,2} (?:in|at) (?:the )?[A-Z]", text[m.end():m.end() + 24]) and not re.search(r"(?:^|[ (])(?:gs|step|level|top|page)[- ]?$", before):
        return True  # "107 in Virginia"
    if int(n) >= 13 and re.search(r"\b(?:down|up|by)[ *]+$", before) and not re.match(r"[*]* ?(?:%|percent|month|year|day)", after):
        return True
    if _YEAR.match(n) or re.search(r"(?:january|february|march|april|may|june|july|august|september|october|november|december|sept?|oct|nov|dec|jan|feb|aug)\.? $", before):
        return False
    if re.search(r"(?:gs|top|q|fy|of|n <|under|title|layer|step)[- ]?$", before) or re.match(r"[- ]?(?:month|mo\b|year|yr|week|day|department|agenc|function|bureau|group|kinds|of the|of \d|st\b|nd\b|rd\b|th\b|people\b(?= or more)|cabinet)", after):
        return False
    counted = r"(?:people|persons?|employees|staff|workers|hires?|hired|exits?|quits?|left|separations?|retire\w*|layoffs?|engineers|active|deferred|new|were|jobs|months|departures?|resignations?|losses)\b"
    return bool(re.match(rf"\*{{0,2}}\s+{counted}", after) or re.search(r"\b(?:hired|lost|left|quit|retired|added|gained|cut|only|just|total(?:ed|ing)?) $", before)) and int(n) >= 13


def read_prose(prose: str, book: Book, asked: Asked, question: str, extra: Iterable[str] = (), loose: Iterable[float] = (), money: bool = False) -> list[Slip]:
    """Every number in the text. Is it in the second count, for this agency, as this measure, in this unit, this way up?"""
    slips: list[Slip] = []
    if not book.facts:
        return slips
    allowed = {m["n"] for t in (question, *extra) for m in NUMBER.finditer(t)}
    others = sorted(set(loose))  # figures the app looked up that aren't counts of people, so they aren't covered here
    for raw in _SPLIT.split(prose):
        text = re.sub(r"\*\*|__|`", "", re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", raw)).strip()
        if not text:
            continue
        names = book.names(text)
        numbers = [m for m in NUMBER.finditer(text) if _worth_checking(m, text)]
        seen: list[tuple[float, str]] = []
        for m in numbers:
            digits = m["n"].replace(",", "")
            value, places = float(digits), len(digits.split(".")[1]) if "." in digits else 0
            unit_text = (m["unit"] or "").strip().lower()
            if unit_text in ("k", "thousand", "m", "million", "b", "billion"):
                continue  # rounded by the writer; the exact figure beside it is what gets checked
            unit = "pct" if unit_text in ("%", "percent", "percentage point", "percentage points", "pp") else "ratio" if unit_text == "x" else "count"
            if m["usd"]:
                if not money:
                    slips.append(Slip(raw, f"${m['n']} is money, and nothing about money was looked up"))
                continue
            matches = book.near(value, places, "ratio") + book.near(value, places, "score") if unit == "count" and places else book.near(value, places, unit)
            if unit == "ratio" and value == 1:
                continue  # one for one is a yardstick, not a finding
            if not matches:
                if _holds(others, value, places):
                    seen.append((value, unit))
                    continue
                other = [u for u in ("pct", "count", "ratio") if u != unit and (places or u == "count") and book.near(value, places, u)]
                if other and unit == "count":
                    slips.append(Slip(raw, f"{m['n']} is a {'percentage' if other[0] == 'pct' else other[0]}, and it's written as a number of people"))
                elif other and unit == "pct" and places == 0:
                    slips.append(Slip(raw, f"{m['n']} is a number of people, and it's written as a percentage"))
                elif m["n"] not in allowed and not (m["n"] == "23,718" and "usable code" in text) and not _worked_out(value, places, unit, [(float(x["n"].replace(",", "")), "count") for x in NUMBER.finditer(text) if x.start() != m.start() and not (x["unit"] or "").strip() and not x["usd"] and "." not in x["n"] and not _YEAR.match(x["n"])], book) \
                        and not (unit == "pct" and _share_of_all(m, text, names, value, places, book)):
                    slips.append(Slip(raw, f"{m[0].strip()} isn't in the data that was looked up"))
                seen.append((value, unit))
                continue
            seen.append((value, unit))
            if small := next((f for f in matches if unit == "count" and not places and 0 < abs(f.value) < HIDE and all(0 < abs(x.value) < HIDE and _fam(x.figure) not in ("change", "flow", "gap") for x in matches)), None):
                slips.append(Slip(raw, f"a count under {HIDE} is written out ({small.figure})"))
                continue
            said = family(_tail(m, text)) if value == 0 and unit == "count" else ""
            if said == "left":  # "Deferred Resignations (0 exits)" is about the kind named just before
                said = next((k for k in map(family, reversed(re.split(r"[,;:.()]", text[max(0, m.start() - 48):m.start()]))) if k in ("quit", "deferred", "retired", "laid_off", "let_go")), said)
            if said and not any(_fam(f.figure) == said and f.value == 0 for f in matches):
                slips.append(Slip(raw, f"{m[0].strip()} {said} is written, and it isn't zero"))
                continue
            mates = [(float(x["n"].replace(",", "")), "count") for x in NUMBER.finditer(text) if x.start() != m.start() and not (x["unit"] or "").strip() and not x["usd"] and "." not in x["n"] and not _YEAR.match(x["n"])]
            if why := (not _worked_out(value, places, unit, mates, book) and _wrong_owner(m, text, names, matches, book)) or _only_part(m, text, matches) or _wrong_time(m, text, numbers, matches, book) or _wrong_measure(m, text, matches, names, book) or _wrong_way(m, text, matches):
                slips.append(Slip(raw, why))
        cuts = [0, *(c.start() for c in re.finditer(r",? \b(?:while|whereas|but|and)\b", text)), len(text)] if _MOST.search(text) and _LEAST.search(text) else [0, len(text)]
        for a, b in zip(cuts, cuts[1:]):  # "X fell the most, while Y fell the least" is two claims
            part = text[a:b]
            if why := _wrong_rank(part, book.names(part), [x for x in NUMBER.finditer(part) if _worth_checking(x, part)], book):
                slips.append(Slip(raw, why))
    return slips


_WHEN = re.compile(r"\bq[1-4] (?:of )?(?:fy ?|fiscal (?:year )?)?20\d\d\b|\b20\d\d ?q[1-4]\b|\b(?:fiscal year|fy) ?20\d\d\b|\b(?:from |between )?(?:%s)[a-z]*\.? 20\d\d (?:to|through|and|-|–) (?:%s)[a-z]*\.? 20\d\d\b" % (("jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec",) * 2), re.I)


def _wrong_time(m: re.Match[str], text: str, numbers: list[re.Match[str]], matches: list[Fact], book: Book) -> str:
    """Two tables for two stretches of time, and one's number given as the other's."""
    spans = {i: (t.spec.first, t.spec.last) for i, t in enumerate(book.tables)}
    if len(set(spans.values())) < 2 or any(f.table < 0 for f in matches):
        return ""
    after = next((x.start() for x in numbers if x.start() > m.start()), len(text))
    before = max((x.end() for x in numbers if x.end() <= m.start()), default=0)
    said = _WHEN.search(text[m.end():after]) or _WHEN.search(text[before:m.start()])
    if not said:
        return ""
    asked = Asked()
    _when(re.sub(r"[–]", "to", said[0].lower()), asked)
    if not asked.dates or asked.dates not in spans.values() or any(spans[f.table] == asked.dates for f in matches):
        return ""
    for f in matches:
        if any(g.table >= 0 and spans[g.table] == asked.dates and (g.figure, g.who) == (f.figure, f.who) for g in book.facts):
            return f"{m[0].strip()} is given for {said[0]}, and it is the number for other months"
    return ""


def _only_part(m: re.Match[str], text: str, matches: list[Fact]) -> str:
    """A query split two ways, and one cell of it given as the whole: "107 in Virginia", when 107 is Virginia's rows for one pay area."""
    said, cells = plain(text), [str(f.key).split(" / ") for f in matches if f.table < 0 and f.key]
    if len(cells) < len(matches) or not cells:
        return ""
    for parts in cells:
        rest = [p for p in parts if not re.fullmatch(r"[A-Z0-9]{2,4}", p) and p.isupper() is False or "," in p]
        told = lambda p: plain(p) in said or plain(STATES.get(p, p)) in said  # noqa: E731
        if len(parts) < 2 or all(told(p) for p in parts) or not any(told(p) for p in parts) or not rest:
            return ""
    return f"{m[0].strip()} is only one part of that group"


def _share_of_all(m: re.Match[str], text: str, names: list[Any], value: float, places: int, book: Book) -> bool:
    """"The IRS took 21.6% of all buyouts": its count over everyone's."""
    if not re.search(r"\bof (?:all|the|every|total)\b|\bshare\b|\baccount", text, re.I) or not (owner := _owner(m, text, names)):
        return False
    whole = {(f.figure, f.table): f.value for f in book.facts if f.key is None and f.value}
    return any(abs(100 * f.value / whole[f.figure, f.table] - value) <= 0.51 * 10 ** -places for f in book.facts if f.who == owner.code and f.key is not None and unit_of(f.figure) == "count" and (f.figure, f.table) in whole)


def _holds(ordered: list[float], value: float, places: int) -> bool:
    slack = 0.5000001 * 10 ** -places if places else 0.5
    i = bisect.bisect_left(ordered, value - slack)
    return i < len(ordered) and ordered[i] <= value + slack


def _worked_out(value: float, places: int, unit: str, seen: list[tuple[float, str]], book: Book) -> bool:
    """A sum, a difference or a share of numbers already in the sentence, or a total of the rows."""
    counts = [v for v, u in seen if u == "count"]
    slack = 0.5000001 * 10 ** -places if places else 0.51
    if unit == "count":
        return (any(abs(abs(a - b) - value) <= slack or abs(a + b - value) <= slack and _apart(a, b, book) for i, a in enumerate(counts) for b in counts[i + 1:])
                or (len(counts) > 2 and abs(sum(counts) - value) <= slack and all(_apart(a, b, book) for i, a in enumerate(counts) for b in counts[i + 1:])))
    if unit == "pct":
        bases = [f.value for f in book.facts if f.key is None and unit_of(f.figure) == "count" and f.value] + counts
        said = {v: book.near(v, 0, "count") for v in {*counts, *bases}}
        starts = lambda v: any(f.figure == "hc_start" or isinstance(f.key, tuple) and f.figure == "headcount" and f.key[0] == book.tables[f.table].spec.base for f in said[v])  # noqa: E731
        ends = lambda v: bool(said[v]) and not starts(v) and any(_fam(f.figure) == "size" for f in said[v])  # noqa: E731
        change = lambda v: bool(said[v]) and all(_fam(f.figure) in ("change", "flow", "gap") for f in said[v])  # noqa: E731
        # A share can be of anything. A change is only ever a percentage of where it started.
        return (any(b and abs(100 * a / b - value) <= slack for a in counts for b in bases if not (change(a) and ends(b)))
                or any(b and abs(100 * abs(a - b) / b - value) <= slack for a in counts for b in counts if not (starts(a) and ends(b))))
    return any(b and abs(a / b - value) <= slack for a in counts for b in counts)


_INSIDE = {"left": {"quit", "deferred", "retired", "let_go", "laid_off", "moved"}, "let_go": {"laid_off"}, "hired": {"early", "moved"}, "size": {"stem", "senior", "bosses", "near", "lasting", "engineers", "engineering"}, "engineering": {"engineers"}}


def _apart(a: float, b: float, book: Book) -> bool:
    """Whether two counts can be added. Everyone who left already includes everyone who took deferred resignation."""
    mine, other = book.near(a, 0, "count"), book.near(b, 0, "count")
    if not mine or not other:
        return True
    for f in mine:
        for g in other:
            p, q = _fam(f.figure), _fam(g.figure)
            if (f.who, f.key) != (g.who, g.key) and p == q and f.key is not None and g.key is not None or f.who == g.who and p != q and q not in _INSIDE.get(p, ()) and p not in _INSIDE.get(q, ()) and {p, q} <= {"quit", "deferred", "retired", "let_go", "laid_off", "moved"}:
                return True
    return False


_AGAINST = re.compile(r"(?P<a>\d[\d,.]*)(?:%|\s(?:percent|people|hires|exits))?[* ]*(?:versus|vs\.?|against|compared (?:with|to))[* ]*(?P<b>\d[\d,.]*)")


def _owner(m: re.Match[str], text: str, names: list[Any]) -> Any:
    """The agency a number belongs to: the nearest one before it in its own part of the sentence, or the one after "at" or "in"."""
    cuts = [0, *(c.start() for c in _CLAUSE.finditer(text)), len(text)]
    left = max(c for c in cuts if c <= m.start())
    after = [n for n in names if n.start >= m.end()]
    if after and (gap := text[m.end():after[0].start]) and len(gap) < 60 and not re.search(r"[,;:()]", gap) and re.search(r"\b(?:at|in|for|from|across|left|leave|quit|joined)\b(?: the)?\s*$", gap) and not NUMBER.search(gap) and not _CLAUSE.search(gap):
        return after[0]
    if after and after[0].kind == "g" and re.fullmatch(r"[* ]*(?:(?:active|federal|total) )?(?:employees|people|staff|workers|jobs|positions|roles)?[* ]*(?:(?:who )?(?:are|were|is|have|work)|aged|with|on|at|in|of|working (?:in|at))?(?: the)?[* ]*", text[m.end():after[0].start]):
        return after[0]
    before = [n for n in names if n.end <= m.start()]
    if (pair := _AGAINST.search(text)) and len({n.code for n in names if n.end <= pair.start()}) == 2:  # "Treasury lost a bigger share than Commerce (32% versus 17%)"
        first, second = [n for i, n in enumerate(names) if n.end <= pair.start() and n.code not in {x.code for x in names[:i]}][:2]
        if m.start() in (pair.start("a"), pair.start("b")):
            return first if m.start() == pair.start("a") else second
    while len(before) > 1 and re.search(r"\b(?:than|versus|vs\.?|unlike|compared (?:with|to)|against)(?: the)?[* ]*(?:department of (?:the )?)?[* ]*$", text[max(0, before[-1].start - 40):before[-1].start], re.I) and re.search(r",\s", text[before[-1].end:m.start()]):
        before.pop()  # "NASA hired faster than Commerce, taking on 4,579" is about NASA
    figures = [x for x in NUMBER.finditer(text) if _worth_checking(x, text)]
    if len(before) > 1 and len(figures) > 1 and not any(before[-2].start < x.start() < before[-1].end for x in figures):
        # "A, B and C fell by 15,898, 10,489 and 10,192": the last names go with the numbers, in order
        run = [x for x in figures if x.start() >= before[-1].end and re.fullmatch(r"(?:[\s,*%–−-]|and|by|to|\d[\d,.]*)*", text[figures[0].start() if figures[0].start() >= before[-1].end else x.start():x.start()])]
        if len(run) > 1 and m.start() in [x.start() for x in run] and len(before) >= len(run):
            return before[-len(run):][[x.start() for x in run].index(m.start())]
    inside = [n for n in before if n.start >= left]
    # A trait is only a number's owner when the two stand side by side. Agencies carry through a sentence, traits don't.
    touching = lambda n: n.kind != "g" or n.start >= m.end() or len(gap := text[n.end:m.start()]) <= 28 and not re.search(r"[.;\d]", gap)  # noqa: E731
    if inside:
        near = [n for n in inside if touching(n)]
        return near[-1] if near else None
    return before[-1] if before and touching(before[-1]) else None


def _wrong_owner(m: re.Match[str], text: str, names: list[Any], matches: list[Fact], book: Book) -> str:
    owner = _owner(m, text, names)
    if "respectively" in text and any(f.who in {n.code for n in names} for f in matches):
        return ""  # "A and B fell by 85 and 96, respectively": both are named, and the order is a matter of grammar
    if re.search(r"\b(?:agency|department|parent|government|total|its)(?:'s|’s)?[* ]*$", text[:m.start()][-30:]) and owner is not None and owner.kind == "o" and any(f.who == book.labels["home"].get(owner.code) for f in matches):
        return ""  # "the IRS drove most of the department's 22,802"
    if owner is None or owner.kind == "?" or any(f.who == "" or f.who == owner.code or f.table >= 0 and Book._single(book.tables[f.table].spec) == owner.code for f in matches):
        return ""  # its own number, or a part of it: "NOAA has 9,664 permanent employees"
    if (m["unit"] or "").strip() in ("%", "percent") and _share_of_all(m, text, names, float(m["n"].replace(",", "")), len(m["n"].split(".")[1]) if "." in m["n"] else 0, book):
        return ""
    if owner.kind == "d" and any(book.labels["home"].get(f.who) == owner.code for f in matches) and re.search(r"\b(?:bureaus?|offices?|centers?|component|agency|agencies|part|unit|command|administration|service|its)\b", text, re.I):
        return ""  # "Commerce's biggest bureau has 71,533"
    if owner.kind == "o" and all(f.who == book.labels["home"].get(owner.code) for f in matches):
        return f"{m[0].strip()} is given to {owner.text}, and it belongs to the whole department"
    held = {f.figure: f for f in book.facts if f.who == owner.code}
    for f in matches:
        if (own := held.get(f.figure)) and not same(abs(f.value), abs(own.value), f.places):
            real = next(iter(sorted(book.official(f.who)[1])), f.who)
            return f"{m[0].strip()} is given to {owner.text}, and it belongs to {real}"
    return ""


def _tail(m: re.Match[str], text: str) -> str:
    """The few words after a number, up to where the sentence turns to something else."""
    return re.split(r"[,.;:()]|\b(?:and|out of|against|versus|vs|to|than|while|from|in|at|over)\b|\bof\b(?= [\d*])|\d", text[m.end():m.end() + 48])[0]


def _wrong_measure(m: re.Match[str], text: str, matches: list[Fact], names: list[Any], book: Book) -> str:
    """The word right after a number says what it counts."""
    if (m["unit"] or "").strip() == "x":
        return ""  # a ratio is of two measures, so the words after it name the other one
    if (m["unit"] or "").strip() in ("%", "percent"):
        return _wrong_rate(m, text, matches, book)
    if "." in m["n"]:
        return ""
    tail = _tail(m, text)
    said = family(re.sub(r"(?:minus|total|recorded|regular|core|new|active|average) ", "", tail)) if tail.strip() else ""
    if not said or said in ("share", "senior", "degree", "bosses", "union", "change"):
        return ""
    if any(f.key is not None and not isinstance(f.key, tuple) and (label := plain(str(f.key))) and label in plain(tail) for f in matches):
        return ""  # the group's own name: "9,664 permanent employees"
    mine = {_fam(f.figure) for f in matches}
    kin = {"left": {"left", "quit", "deferred", "retired", "let_go", "laid_off", "moved", "flow"}, "size": {"size", "change", "left", "hired", "quit", "deferred", "retired", "let_go", "laid_off", "engineers", "engineering", "stem", "senior", "gap", "flow", "early", "moved", "bosses"},
           "let_go": {"let_go", "laid_off"}, "hired": {"hired", "early", "flow", "backfill"}, "quit": {"quit", "deferred"} if re.search(r"deferred|drp|buyout", text, re.I) else {"quit"}}.get(said, {said})
    if mine & kin:
        return ""
    who = {f.who for f in matches}
    if any(_fam(f.figure) == said and f.who in who for f in book.facts):
        return f"{m[0].strip()} is called {tail.strip() or said}, and it counts something else ({next(iter(matches)).figure})"
    return ""


_LEAD_IN = re.compile(r"[\d;(]|,|\b(?:and|versus|vs|while|but|against|from|at)\b")


def _wrong_rate(m: re.Match[str], text: str, matches: list[Fact], book: Book) -> str:
    """A rate's own name is right after it ("23.7% DRP take-up") or right before it ("a quit rate of 4.1%")."""
    if re.match(r"[* ]*of (?:all|the|every|its|total|average|those)\b", text[m.end():]):
        return ""  # a share of something, not a rate
    for near in (_tail(m, text), _LEAD_IN.split(re.sub(r"(?:\b(?:of|at|was|is|to|about|only|just|reached|hit)|[\s:*]|\bvs\.?)+$", "", text[max(0, m.start() - 60):m.start()]))[-1]):
        said = family(re.sub(r"\b(?:average|overall|regular|core|total) ", "", near)) if near.strip() else ""
        if said not in ("deferred", "quit", "retired", "let_go", "left", "hired", "change"):
            continue
        kin = {"let_go": {"let_go", "laid_off"}, "left": {"left", "quit"} if re.search(r"voluntary|attrition|turnover", near, re.I) else {"left"}, "hired": {"hired", "early"}, "deferred": {"deferred"} | ({"quit"} if re.search(r"\b(?:not|excluding|without|besides)\b", near, re.I) else set())}.get(said, {said})
        if kin & {_fam(f.figure) for f in matches}:
            return ""
        who = {f.who for f in matches}
        if any(_fam(f.figure) == said and unit_of(f.figure) == "pct" and f.who in who for f in book.facts):
            return f"{m[0].strip()} is called {near.strip()}, and it is a different rate ({matches[0].figure})"
        return ""
    return ""


def _wrong_way(m: re.Match[str], text: str, matches: list[Fact]) -> str:
    moves = [f for f in matches if _fam(f.figure) in ("change", "flow")]
    by = re.search(r"\b(\w+)(?: by)(?: about| almost| nearly| roughly| just| only)? $", text[:m.start()])  # "grew by 341" can only mean a change
    if not moves or len({f.value > 0 for f in moves}) > 1 or len(moves) < len(matches) and not (by and (_UP.search(by[1]) or _DOWN.search(by[1]))):
        return ""
    if m["sign"] in "+" and m["sign"] and moves[0].value < 0 or m["sign"] in ("-", "−", "–") and moves[0].value > 0:
        return f"{m[0].strip()} has the wrong sign"
    cuts = [0, *(c.start() for c in _CLAUSE.finditer(text)), len(text)]
    near = text[max(m.start() - 60, max(c for c in cuts if c <= m.start())):min(m.end() + 40, min(c for c in cuts if c >= m.end()))]
    up, down = _UP.search(near), _DOWN.search(near)
    if moves[0].value < 0 and up and not down:
        return f"{m[0].strip()} is a drop, and the sentence says it went up"
    if moves[0].value > 0 and down and not up:
        return f"{m[0].strip()} is a gain, and the sentence says it went down"
    return ""


def _wrong_rank(text: str, names: list[Any], numbers: list[re.Match[str]], book: Book) -> str:
    """'NASA had the most hires, 4,579.' Is that the most of the groups on the table?"""
    most, least = _MOST.search(text), _LEAST.search(text)
    if not (bool(most) ^ bool(least)) or not numbers or not names or _HEDGE.search(text[:(most or least).start()]):  # type: ignore[union-attr]
        return ""
    m = numbers[0]
    verb = text[max(0, (most or least).start() - 16):(most or least).start()]  # type: ignore[union-attr]
    if _UP.search(verb) or _DOWN.search(verb):
        # "shrank the most: from 61,620 to 55,106, down 6,514" is about the change, wherever it stands
        part = text[(most or least).start():]  # type: ignore[union-attr]
        part = part[:cut.start()] if (cut := _CLAUSE.search(part)) else part
        kind = "pct" if re.search(r"fastest|steepest|percent", part, re.I) else "count"
        changes = [x for x in numbers[:4] if ("pct" if (x["unit"] or "").strip() == "%" else "count") == kind
                   and any(_fam(f.figure) == "change" for f in book.near(float(x["n"].replace(",", "")), len(x["n"].split(".")[1]) if "." in x["n"] else 0, kind))]
        if not changes:
            return ""
        m = changes[0]
    return _beaten(m, text, names, book, most, least)


def _beaten(m: re.Match[str], text: str, names: list[Any], book: Book, most: re.Match[str] | None, least: re.Match[str] | None) -> str:
    owner = _owner(m, text, names)
    verb = text[max(0, (most or least).start() - 16):(most or least).start()]  # type: ignore[union-attr]
    moved = bool(_UP.search(verb) or _DOWN.search(verb))
    if owner is None or abs(m.start() - (most or least).start()) > 90:  # type: ignore[union-attr]
        return ""
    value = float(m["n"].replace(",", ""))
    unit = "pct" if (m["unit"] or "").strip() == "%" else "ratio" if (m["unit"] or "").strip() == "x" else "count"
    for f in book.near(value, len(m["n"].split(".")[1]) if "." in m["n"] else 0, unit):
        if f.table < 0:
            continue
        t = book.tables[f.table]
        if isinstance(f.key, str) and f.key.startswith("line ") and f.who == owner.code and t.spec.split and t.spec.by == "month":
            between = text[min(m.start(), (most or least).start()):max(m.end(), (most or least).end()) + 30]  # type: ignore[union-attr]
            others = [got[f.figure] for got in Book._lines(t, f.key.split()[1]).values() if f.figure in got]
            if len(others) > 1 and _fam(f.figure) == "change" and (moved or family(between) == "change" or _UP.search(between) or _DOWN.search(between)):
                down = bool(_DOWN.search(text)) or f.value < 0
                best = min(others) if bool(most) == down else max(others)
                return f"{owner.text} isn't the {(most or least)[0].lower()} for {f.figure}" if abs(f.value - best) > 0.06 else ""  # type: ignore[index]
        if f.who != owner.code or f.key is None or isinstance(f.key, tuple) or t.kind != ("" if owner.kind == "g" else owner.kind) or moved and _fam(f.figure) == "size":
            continue
        between = text[min(m.start(), (most or least).start()):max(m.end(), (most or least).end()) + 30]  # type: ignore[union-attr]
        if family(between) != _fam(f.figure) and not (moved and _fam(f.figure) == "change"):
            continue
        work, places, behind = t.verdict.figures[f.figure]
        floor = 50 if unit != "count" else 0
        rows = {r.get("code", r.get("name")): r for r in t.result.get("rows") or []}
        # Everyone in the request is a rival, listed or not. Only a number too small to show can't be.
        rivals = [x for k, c in t.verdict.truth.items() if str(k).lower() not in NOBODY and (not t.verdict.fits or k in t.verdict.fits) and (k not in rows or rows[k].get(f.figure) is not None) and max(c.get("now", 0), c.get("was", 0)) >= floor and (c.get("now", 0) >= HIDE or unit == "count")
                  and not any(0 < c.get(b, 0) < HIDE for b in behind) and (x := work(c)) is not None]
        if len(rivals) < 2:
            continue
        falling = _fam(f.figure) == "change" and (_DOWN.search(text) or f.value < 0)
        best = min(rivals) if bool(most) == bool(falling) else max(rivals)
        beaten = f.value > best + 10 ** -places if best == min(rivals) else f.value < best - 10 ** -places
        return f"{owner.text} isn't the {(most or least)[0].lower()} for {f.figure}" if beaten else ""  # type: ignore[index]
    return ""


# ---------- charts, tables and files ----------

def _groups_called(label: Any, t: Table, book: Book) -> list[Any]:
    out = []
    for key in t.verdict.truth:
        if isinstance(key, tuple):
            month = f"{key[0][:4]}-{key[0][4:]}"
            if str(label) in (month, key[0]):
                out.append(key)
        elif t.kind in ("d", "a", "o"):
            if book.is_called(str(label), str(key)):
                out.append(key)
        elif t.spec.by == "s":
            if plain(str(label)) in {plain(n) for n in book.labels["any"].get(f"s:{key}", ())} or str(label) == key:
                out.append(key)
        elif str(label).strip().lower() == str(key).strip().lower():
            out.append(key)
    return out


def _named_figures(name: str, unit: str, t: Table, config: dict[str, Any], about: str) -> list[str]:
    said = family(name) or family(about)
    fits_unit = [f for f in t.verdict.figures if unit_of(f) == unit]
    if said:
        close = [f for f in fits_unit if FAMILY.get(f) == said]
        if said == "change" and not close:
            close = [f for f in fits_unit if FAMILY.get(f) == "change"]
        if said == "size":
            close = [f for f in close if (f == "hc_start") == bool(re.search(r"start", name, re.I))] or close
        return close
    return [f for f in fits_unit if f in (config.get("y_keys") or [])]


def read_visual(visual: dict[str, Any], tables: list[Table], book: Book) -> tuple[list[str], int, bool]:
    """(what is wrong with it, cells checked, whether anything in it could be checked)."""
    best: tuple[list[str], int, bool] | None = None
    for t in tables:
        wrong, cells = _table_visual(visual, t, book) if visual.get("kind") == "table" else _chart_visual(visual, t, book)
        if cells and (best is None or (len(wrong), -cells) < (len(best[0]), -best[1])):
            best = (wrong, cells, True)
    return best or ([], 0, False)


def _chart_visual(visual: dict[str, Any], t: Table, book: Book) -> tuple[list[str], int]:
    wrong, cells = [], 0
    unit = _FORMAT.get(str(visual.get("unit") or "count"), "")
    config = (visual.get("query_spec") or {}).get("render_config") or {}
    about = f"{visual.get('y_label') or ''} {visual.get('title') or ''} {visual.get('x_label') or ''}"
    for series in visual.get("series") or []:
        name = str(series.get("name") or "")
        lines = _line_keys(name, t, book)  # a line per agency carries the measure in its title
        figures = _named_figures("" if lines else name, unit, t, config, about)
        if not figures:
            continue
        for p in series.get("points") or []:
            keys = _groups_called(p.get("x"), t, book)
            if lines:
                keys = [k for k in keys if k in lines]
            if not keys:
                if t.spec.by == "month" or t.kind:
                    wrong.append(f"{p.get('x')} is on the chart and not in the request")
                continue
            if p.get("y") is None:
                continue
            cells += 1
            good = [(k, f) for k in keys for f in figures if same(p["y"], t.verdict.figures[f][0](t.verdict.truth[k]), t.verdict.figures[f][1])]
            if not good:
                truth = t.verdict.figures[figures[0]][0](t.verdict.truth[keys[0]])
                wrong.append(f"{name or about.strip()} for {p.get('x')} is drawn as {hidden_label(p['y'])}, counted again {hidden_label(truth)}")
                continue
            people = [t.verdict.truth[k] for k, _ in good]
            if any(0 < c[b] < HIDE for c, (_, f) in zip(people, good) for b in t.verdict.figures[f][2]):
                wrong.append(f"{p.get('x')} rests on under {HIDE} people")
            if isinstance(p.get("n"), int):
                cells += 1
                if 0 < p["n"] < HIDE:
                    wrong.append(f"the count behind {p.get('x')} is under {HIDE}")
                elif not any(p["n"] in c.values() for c in people):
                    wrong.append(f"the count behind {p.get('x')} is {hidden_label(p['n'])}, and nothing there is")
    return wrong, cells


def _line_keys(name: str, t: Table, book: Book) -> set[Any]:
    if not name or t.spec.by != "month" or not t.spec.split:
        return set()
    return {k for k in t.verdict.truth if isinstance(k, tuple) and k[1] and book.is_called(name, str(k[1]))}


def _table_visual(visual: dict[str, Any], t: Table, book: Book) -> tuple[list[str], int]:
    wrong, cells = [], 0
    columns = [c for c in visual.get("columns") or [] if isinstance(c, dict)]
    for c in columns:
        key, said = str(c.get("key")), family(str(c.get("label") or ""))
        if key in t.verdict.figures and said and said != FAMILY.get(key) and not (said == "size" and FAMILY.get(key) in ("size", "change")) and not (said == "change" and FAMILY.get(key) == "span"):
            wrong.append(f"the column {c.get('label')} holds {key}")
        if key in t.verdict.figures and _FORMAT.get(str(c.get("format"))) not in (None, unit_of(key)):
            wrong.append(f"the column {c.get('label')} is printed as {c.get('format')}")
    for r in visual.get("rows") or []:
        label = r.get("month_label") if t.spec.by == "month" else r.get("name")
        keys = _groups_called(label, t, book)
        if t.spec.by == "month" and t.spec.split:
            keys = [k for k in keys if k[1] == r.get("department_code" if t.spec.split == "d" else "sub_agency_code")]
        elif r.get("code") in t.verdict.truth:
            keys = [r["code"]] if r["code"] in keys else []
        if not keys:
            if t.kind or t.spec.by == "month":
                wrong.append(f"{label} is in the table and not in the request, or isn't its name")
            continue
        for c in columns:
            key = c.get("key")
            if key not in t.verdict.figures or r.get(key) is None:
                continue
            cells += 1
            work, places, behind = t.verdict.figures[key]
            if not any(same(r[key], work(t.verdict.truth[k]), places) for k in keys):
                wrong.append(f"{c.get('label')} for {label} is {hidden_label(r[key])}, counted again {hidden_label(work(t.verdict.truth[keys[0]]))}")
            elif all(any(0 < t.verdict.truth[k][b] < HIDE for b in behind) for k in keys):
                wrong.append(f"{c.get('label')} for {label} rests on under {HIDE} people")
    return wrong, cells


def read_csv(text: str, t: Table, book: Book) -> tuple[list[str], int]:
    """A download, read back the way the person who opens it will: by its headings."""
    wrong, cells = [], 0
    rows = list(csv.reader(io.StringIO(text)))
    head, body = rows[0], rows[1:]
    names = [i for i, h in enumerate(head) if h in ("Organization", "Month", "Department", "Bureau", "Group", "Job Function")]
    figures: dict[int, list[str]] = {}
    for i, h in enumerate(head):
        said = "" if re.search(r"\bpay|payroll|salary|\$|exposure|tenure|complexity|coverage", h, re.I) else family(h)  # not covered yet
        unit = "pct" if "%" in h else "ratio" if re.search(r"ratio|span|backfill", h, re.I) else "count"
        if said and (close := [f for f in t.verdict.figures if FAMILY.get(f) == said and unit_of(f) == unit]):
            figures[i] = [f for f in close if (f == "hc_start") == h.startswith("Starting")] or close if said == "size" else close
    for r in body:
        keys = None
        for i in names:
            if i >= len(r):
                continue
            here = {k for k in t.verdict.truth if (k[0] == r[i] or f"{k[0][:4]}-{k[0][4:]}" == r[i] or k[1] == r[i]) if isinstance(k, tuple)} or {k for k in t.verdict.truth if k == r[i]} | set(_groups_called(r[i], t, book))
            if here:
                keys = here if keys is None else (keys & here or keys)
        if not keys:
            wrong.append(f"{r[names[0]] if names else 'a row'} is in the file and not in the request")
            continue
        for i, fs in figures.items():
            if i >= len(r) or r[i] in ("", "Suppressed"):
                continue
            cells += 1
            shown = float(r[i])
            if not any(same(shown, t.verdict.figures[f][0](t.verdict.truth[k]), t.verdict.figures[f][1]) for f in fs for k in keys):
                wrong.append(f"{head[i]} for {r[names[0]]} is {hidden_label(shown)} in the file, counted again {hidden_label(t.verdict.figures[fs[0]][0](t.verdict.truth[next(iter(keys))]))}")
    return wrong, cells


def families_shown(prose: str, visuals: list[dict[str, Any]], book: Book) -> set[str]:
    """Every measure an answer actually gives a number for, in its words, its charts or its tables."""
    out: set[str] = set()
    for raw in _SPLIT.split(prose):
        text = re.sub(r"\*\*|__|`", "", raw)
        for m in NUMBER.finditer(text):
            if not _worth_checking(m, text) and int(float(m["n"].replace(",", ""))) < HIDE:
                continue
            places = len(m["n"].split(".")[1]) if "." in m["n"] else 0
            unit = "pct" if (m["unit"] or "").strip() in ("%", "percent") else "ratio" if (m["unit"] or "").strip() == "x" else "count"
            found = {_fam(f.figure) for f in book.near(float(m["n"].replace(",", "")), places, unit)}
            near = {k for k, p in LABELS if p.search(text)}
            out |= found & near or found if len(found) == 1 else found & near
    for v in visuals:
        for c in v.get("columns") or []:
            out.add(FAMILY.get(str(c.get("key")), ""))
        for s in v.get("series") or []:
            out.add(family(str(s.get("name") or "")) or family(str(v.get("title") or "")))
            out.add(family(str(v.get("title") or "")))
    return out - {""}


# ---------- putting it right ----------

def plainly(book: Book, asked: Asked, short: Any) -> str:
    """The answer written straight from the second count, for when the words around it couldn't be trusted."""
    pick = {"hired": "hires", "quit": "core_vol_quits", "deferred": "drp_exits", "retired": "core_retirements", "laid_off": "reductions_in_force", "let_go": "involuntary_rif", "left": "separations"}
    wanted = [pick[m] for m in pick if m in asked.measures] or (["net_change"] if asked.moving else ["headcount"])
    say = {"net_change": "people, net", "headcount": "people", "hires": "hired", "core_vol_quits": "quit", "drp_exits": "took deferred resignation", "core_retirements": "retired", "reductions_in_force": "laid off", "involuntary_rif": "fired, laid off or at the end of a term", "separations": "left"}
    for t in book.tables:
        s = t.spec
        if s.by == "month" or not s.by or asked.trait and s.by != asked.trait and asked.trait not in {c for c, _ in s.more}:
            continue  # a checked number for a different question is still the wrong answer
        if asked.dates and wanted != ["headcount"] and (s.first, s.last) != asked.dates:
            continue
        key = lambda r, t=t: r.get("code") if r.get("code") in t.verdict.truth else r.get("name")  # noqa: E731
        rows = [r for r in t.result.get("rows") or [] if key(r) in t.verdict.truth and not r.get("suppressed")]
        if asked.rank:
            rows = [r for r in rows if str(key(r)).lower() not in (*NOBODY, "ndr")]
        if not t.kind and s.by != "s" and not asked.moving and not asked.measures & {"hired", *EXITS} and "headcount" in t.verdict.figures:
            wanted = ["headcount"]
        if not rows:
            continue
        if asked.rank and wanted[0] in t.verdict.figures:  # "which had the most" is answered in order, whatever order the table was in
            work, down = t.verdict.figures[wanted[0]][0], asked.rank[0] != "most"
            rows.sort(key=lambda r: (r.get(wanted[0]) is None, (1 if down else -1) * (work(t.verdict.truth[key(r)]) or 0)))
        span = f"{_month(s.first)} through {_month(s.last)}"
        parts = []
        many = 5 if t.kind or s.by == "s" else 14  # ages, grades and the like are only worth seeing whole
        for r in rows[:many]:
            bits = [f"{r[f]:{'+,' if f == 'net_change' else ','}} {say[f]}" for f in wanted if isinstance(r.get(f), int)]
            if bits:
                parts.append(f"{({**STATES, 'REDACTED': 'State withheld by OPM', 'NDR': 'No state reported'}.get(str(r['name']), str(r['name'])) if s.by == 'state' else short(r['name']) if t.kind or s.by == 's' else r['name'])}: {', '.join(bits)}")
        if parts:
            return (f"In {_month(s.last)}" if wanted == ["headcount"] else f"From {span}") + (f" at {short(where)}" if (where := next(iter(sorted(book.official(book._single(s))[1])), "") if book._single(s) else "") else "") + ", counted twice:\n\n" + "\n".join(f"- {p}" for p in parts) + (f"\n\nThe other {len(rows) - many} are in the table." if len(rows) > many else "")
    return ""


def _month(p: str) -> str:
    return ("January February March April May June July August September October November December".split()[int(p[4:]) - 1]) + f" {p[:4]}"


def drop(prose: str, slips: list[Slip]) -> str:
    """The text without the sentences that were wrong."""
    for s in slips:
        prose = prose.replace(s.sentence, "")
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]{2,}", " ", prose)).strip()


__all__ = ["EXITS", "MONTHLY", "People", "Table", "Book", "Slip", "read_prose", "read_visual", "read_csv", "plainly", "drop", "FIGURES"]
