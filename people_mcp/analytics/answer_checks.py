"""Deterministic checks on the model's prose before it leaves the server.

The model gets correct tables and still misreads them: a rate from the next row, "the highest" for the
third highest, a headcount change dated from the wrong month. These checks compare the wording with the
turn's own tool results. What can be repaired safely is repaired here. The rest goes back to the model
once with the exact correction, and a sentence that is still wrong after that is dropped.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from functools import lru_cache
from itertools import combinations
from typing import Any, NamedTuple

from .registry import MONTH_NAMES, period_month_name
from .semantic import DEPARTMENTS_META

Source = tuple[str, dict[str, Any], dict[str, Any]]

_HIRES = re.compile(r"\b(?:hir(?:es?|ed|ing)|accessions|backfill\w*)\b", re.IGNORECASE)
_EXITS = re.compile(r"\b(?:separations?|exits?|departures?|departed|departing|quits?|left|leavers|buyouts?|resignations?|terminations?|lay-?offs?|RIFs?)\b", re.IGNORECASE)
_HEADCOUNT = re.compile(r"\b(?:headcount|workforce|employees|staff\w*|personnel|shr[aiu]nk\w*|contract(?:ed|ion)|grew|growth|span|net (?:change|loss|gain))\b", re.IGNORECASE)
_BUYOUT = re.compile(r"\b(?:DRP|deferred resignations?|buyouts?)\b", re.IGNORECASE)

# ---------------------------------------------------------------------------
# Hires, exits and headcount
# ---------------------------------------------------------------------------

_VERBS = (r"result(?:s|ed|ing)? in|(?:leads?|leading|led) to|leaving|producing|yield\w*|driv(?:es?|en|ing)|drove|caus(?:es?|ed|ing)|"
          r"translat\w+ (?:in)?to|amount\w* to|contribut\w+ to|for|mean(?:s|ing)?|creat\w+")
# "..., resulting in a net workforce reduction of 116,999": a cause the files do not support.
_CAUSAL = re.compile(
    rf"[,;]?\s+(?:and |thereby |thus |ultimately |effectively )*(?:{_VERBS})\s+(?:an? |the |its |in )*(?!recorded)(?:\w+ ){{0,2}}"
    r"\*{0,2}(?:net|headcount|workforce|staff(?:ing)?)\b(?! flow)[^.,;\n\d]{0,40}?"
    r"(?P<word>reduc\w+|loss|declin\w+|drop\w*|decreas\w+|change|shrink\w*|contract\w+|gain|growth|increase)\*{0,2}"
    r"(?:\s+(?:of|by)\s+(?P<n>\*{0,2}[-−+]?\d[\d,]*(?:\.\d+)?%?\*{0,2}))?(?:\s+(?:employees|workers|staff|people))?",
    re.IGNORECASE)


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}  # some tools return their summary as a sentence


def _reconciliations(sources: list[Source]) -> Iterator[tuple[int, int, int, str]]:
    """Every (net change, recorded flow, gap, sentence) the turn's tools returned."""
    for _, _, result in sources:
        summary = _dict(result.get("summary"))
        for part in (result, result.get("totals") or {}, summary, *(v for v in summary.values() if isinstance(v, dict))):
            if part.get("reconciliation"):
                flow, gap = part["recorded_net_flow"], part["change_not_in_records"]
                yield flow + gap, flow, gap, part["reconciliation"]


# "Headcount rose by 6,960, driven largely by hiring in Defense" when recorded hires explain under half of it.
_DRIVEN_BY_FLOW = re.compile(
    r",?\s*\b(?:driven|fueled|fuelled|powered|caused)\s+(?:\w+ly\s+|in (?:large )?part\s+)?by\s+(?:\w+\s+){0,3}?"
    r"(?:hir\w+|separations?|exits?|departures?|attrition)\b[^.;\n]*?(?=[.;\n]|,\s+(?:while|and|but|with)\b|$)", re.IGNORECASE)


# "10,192 personnel due to combined exits and retirements", at a bureau whose drop is not in the exit records.
_DUE_TO_EXITS = re.compile(
    r",?\s*\b(?:(?:largely|mainly|mostly|primarily|partly|heavily|entirely)\s+)?(?:driven by|due to|because of|owing to|caused by|as a result of|fueled by)\s+"
    r"[^.;,\n]*?\b(?:exits?|separations?|departures?|retirements?|quits?|resignations?|attrition|buyouts?)\b[^.;,\n]*", re.IGNORECASE)


def _unrecorded_changes(sources: list[Source]) -> list[int]:
    """Headcount changes of rows where most of the change is missing from the hire and exit records."""
    return [row["net_change"] for _, _, r in sources for row in r.get("rows") or [] if isinstance(row, dict)
            and isinstance(row.get("net_change"), int) and isinstance(row.get("change_not_in_records"), int)
            and abs(row["change_not_in_records"]) > 0.5 * abs(row["net_change"])]


def _has(prose: str, number: int) -> bool:
    return bool(number) and re.search(rf"(?<![\d,.]){abs(number):,}(?![\d,]*\d)", prose) is not None


def reconcile(prose: str, sources: list[Source]) -> str:
    """Never let hires and exits explain a headcount change they do not add up to.

    Drops the causal wording, and adds the tool's own sentence when both sides are shown without the gap.
    """
    found = list(_reconciliations(sources))
    if found and all(abs(gap) > 0.5 * abs(net) for net, _, gap, _ in found):
        prose = "".join(_DRIVEN_BY_FLOW.sub("", s) if any(_has(s, net) for net, *_ in found) else s
                        for s in re.split(r"((?<=[.!?])\s+|\n)", prose))
    if missing := _unrecorded_changes(sources):
        prose = "".join(_DUE_TO_EXITS.sub("", s) if any(_has(s, net) for net in missing) else s
                        for s in re.split(r"((?<=[.!?])\s+|\n)", prose))
    if not (_HIRES.search(prose) and _EXITS.search(prose) and any(gap for _, _, gap, _ in found)):
        return prose

    def plain(m: re.Match) -> str:
        if not m["n"]:
            return ""
        up = m["word"].lower() in ("gain", "growth", "increase")
        return f", while headcount {'rose' if up else 'fell'} by {re.sub('[-+−]', '', m['n'])}"

    prose = _CAUSAL.sub(plain, prose)
    for net, flow, gap, text in found:
        if gap and _has(prose, net) and not _has(prose, gap):
            # The flow may already be in the answer. Then only the unexplained part is missing.
            tail = text[text.index("The other"):] if _has(prose, flow) else text
            return f"{prose.rstrip()}\n\n{tail}"
    return prose


# ---------------------------------------------------------------------------
# Dates
# ---------------------------------------------------------------------------

_LAST_YEAR = re.compile(r"\b(?:over|in|during|for|across) the (?:past|last|trailing) (?:12 months|twelve months|year)\b", re.IGNORECASE)


def _periods(sources: list[Source]) -> list[tuple[str, str, str]]:
    return list(dict.fromkeys(tuple(r["period_months"]) for _, _, r in sources if r.get("period_months")))


def fix_dates(prose: str, sources: list[Source]) -> str:
    """Give headcount changes their two month-ends and events their own span, when one window was used."""
    periods = _periods(sources)
    if len(periods) != 1:
        return prose
    base, start, end = periods[0]
    names = {m: period_month_name(m) for m in (base, start, end)}
    if not re.search(rf"\b(?:{'|'.join(MONTH_NAMES.values())})\b|\bQ[1-4]\b", prose):
        # An answer without dates reads as "now". Say what it covers.
        events, snapshots = next(r["period_text"] for _, _, r in sources if r.get("period_text")).split(". ", 1)
        moved = re.search(r"\b(?:fell|rose|grew|declin\w+|dropp\w+|shr[aiu]nk\w*|contract\w+|increas\w+|chang\w+|shift\w*|net)\b", prose, re.IGNORECASE)
        text = [f"{events}."] if _HIRES.search(prose) or _EXITS.search(prose) else []
        text += [snapshots] if moved else []
        prose = f"{prose.rstrip()}\n\n{' '.join(text) or f'As of the end of {names[end]}.'}"

    def swap(sentence: str) -> str:
        """Judge each date by the words before it: a headcount change opens on the base month, events a month later."""
        def pick(m: re.Match) -> str:
            before = re.sub(r"(?i)\bnew employees\b", "", sentence[:m.start()])
            context = before if _HEADCOUNT.search(before) or _HIRES.search(before) or _EXITS.search(before) else sentence
            events = _HIRES.search(context) or _EXITS.search(context)
            headcount = _HEADCOUNT.search(context)
            if bool(events) == bool(headcount):
                return m[0]
            return f"{m[1]} {names[base if headcount else start]}"
        for month in (base, start):
            name, year = names[month].split()
            # "from July to September 2026" leaves the first year out.
            sentence = re.sub(rf"\b(from|between|since)\s+(?:the end of |late |early )?{name}(?:\s+{year})?(?=\s*(?:to|through|and|until|-|\u2013|,|\.|$))",
                              pick, sentence, flags=re.IGNORECASE)
        return sentence

    out = []
    for piece in re.split(r"((?<=[.!?])\s+|\n)", prose):
        piece = swap(piece)
        if (start, end) != ("202510", "202609"):
            span = names[end] if start == end else f"{names[start]} to {names[end]}"
            piece = _LAST_YEAR.sub(f"in {names[end]}" if start == end else f"from {span}", piece)
        out.append(piece)
    prose = "".join(out)
    if start > "202509" and _BUYOUT.search(prose) and "september 2025" not in prose.lower() and base == "202509":
        prose = f"{prose.rstrip()}\n\nThe main buyout wave, in September 2025, falls just before these dates and is not counted."
    return prose


def _wrong_wave(prose: str, sources: list[Source]) -> str | None:
    periods = _periods(sources)
    if periods and all(start > "202509" for _, start, _ in periods) and re.search(
            r"\binclud\w+[^.;\n]{0,40}\bSept(?:ember|\.)? (?:30, )?2025\b", prose, re.IGNORECASE):
        text = next(r["period_text"] for _, _, r in sources if r.get("period_text"))
        return f"The figures leave September 2025 exits out, so do not say they include them. {text}"
    return None


def _wrong_2026_label(prose: str, sources: list[Source]) -> str | None:
    """Catch labeling a 2025-to-2026 window (such as 12m Oct 2025–Sep 2026) as 'during 2026'."""
    periods = _periods(sources)
    if not periods or not all(start < "202601" for _, start, _ in periods):
        return None
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", prose):
        if re.search(r"\b(?:during|throughout|in|across)\s+2026\b", sentence, re.IGNORECASE) and "2025" not in sentence:
            if not re.search(r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|q[1-3])\w*\s+2026\b", sentence, re.IGNORECASE):
                text = next((r["period_text"] for _, _, r in sources if r.get("period_text")), "")
                return (
                    f"These figures include 2025 months ({text or 'starting in 2025'}), not only calendar year 2026. "
                    "Use window='2026ytd' for January to September 2026 (9 months), or state the exact start and end months."
                )
    return None


# ---------------------------------------------------------------------------
# Numbers against the rows they came from
# ---------------------------------------------------------------------------

_NUMBER = re.compile(r"(?<![\w.,])[-+−–]?\$?(\d(?:[\d,]*\d)?(?:\.\d+)?)(?![\d,]*(?:st|nd|rd|th)\b)\s*(%|x\b|pp\b|[BMK]\b|billion|million|thousand)?", re.IGNORECASE)
_SCALE = {"b": (1e9, 1e3), "billion": (1e9, 1e3), "m": (1e6, 1.0), "million": (1e6, 1.0), "k": (1e3,), "thousand": (1e3,)}
_LABEL_KEYS = ("name", "sub_agency", "department", "major_function", "series_name", "factor_label", "month_label", "label")
_ROW_LISTS = ("rows", "drivers", "relationships", "contributions", "profile", "bins", "top_y_outliers", "top_residual_outliers", "deltas_2022_to_2024",
              "top_automated_tasks", "top_augmented_tasks")
_TOP = re.compile(r"\b(?:the|its|their|federal|overall)\s+(?:\w+\s+){0,2}?(highest|largest|biggest|most|greatest|steepest|sharpest|lowest|smallest|fewest|least)\b"
                  r"|\b(highest|largest|lowest|smallest)\b", re.IGNORECASE)
_NOT_TOP = re.compile(r"\b(?:second|third|next|one of|among|outside|excluding|after|other|civilian|except|besides|behind|followed|also|relative|both|top)\b", re.IGNORECASE)
_LOWEST = ("lowest", "smallest", "fewest", "least")


_HEDGED = re.compile(r"\b(?:over|under|exceed\w*|more than|less than|fewer than|at least|nearly|almost|about|around|roughly|approximately|above|below)\s+\*{0,2}[-\u2212]?\$?$", re.IGNORECASE)


_GENERIC = frozenset("""department office bureau national united states occupations command army navy naval force federal agency
    administration service services center centers general management defense system systems activity other and with""".split())
_CLAUSES = re.compile(r";\s+|,\s+(?:while|whereas|but|compared with)\s+", re.IGNORECASE)
_UNRANKED = re.compile(r"^(?:unspecified|unmapped|redacted|unknown)", re.IGNORECASE)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[*_`]", "", text).replace("&", "and").replace("’", "'")).lower()


def _same(value: float, shown: str, unit: str) -> bool:
    digits = shown.replace(",", "")
    places = len(digits.split(".")[1]) if "." in digits else 0
    return any(abs(abs(value) / scale - float(digits)) <= 0.500001 * 10 ** -places for scale in _SCALE.get(unit.lower(), (1.0,)))


def _numbers(node: Any) -> Iterator[float]:
    if isinstance(node, dict):
        for v in node.values():
            yield from _numbers(v)
    elif isinstance(node, list):
        for v in node:
            yield from _numbers(v)
    elif isinstance(node, bool) or node is None:
        return
    elif isinstance(node, (int, float)):
        yield float(node)
    elif isinstance(node, str):
        yield from (float(m[1].replace(",", "")) for m in _NUMBER.finditer(node))


class _Mention(NamedTuple):
    start: int
    end: int
    label: str


_SERVICE = re.compile(r"^(?:the |united states |u\.s\. |us )+")


def spoken_forms(name: str) -> Iterator[str]:
    """How a name is written in prose: without "United States" or its acronym, or as the acronym alone."""
    full = _norm(name)
    acronym = re.search(r"\(([A-Z][A-Z0-9]{2,})\)", name)
    if acronym:
        yield acronym[1].lower()
    bare = re.sub(r"\s*\([^)]*\)", "", full).strip()
    for form in (full, bare, _SERVICE.sub("", bare)):
        yield form


def plain_name(name: str) -> str:
    """The shortest spoken form, for looking a name up."""
    return list(spoken_forms(name))[-1]


@lru_cache(maxsize=8192)
def name_pattern(name: str) -> re.Pattern[str]:
    words = [r"(?:and|&)" if w == "and" else re.escape(w).replace("'", "['’]") for w in name.split()]
    return re.compile(r"(?<!\w)" + r"[\s*_]+".join(words) + r"s?(?!\w)", re.IGNORECASE)


class _Table:
    """The turn's rows by name, and every number that belongs to no single row."""

    def __init__(self, sources: list[Source], short_name: Callable[[str], str], aliases: dict[str, list[str]]) -> None:
        self.rows: dict[str, list[dict[str, Any]]] = {}
        self.names: dict[str, str] = {}
        self.shared: list[float] = []
        self.totals: dict[str, Any] = {}
        self.columns: set[str] = set()
        self.ranked: dict[str, list[tuple[float, str]]] = {}
        self.averages: list[float] = []
        for _, _, result in sources:
            lists = [result[k] for k in _ROW_LISTS if isinstance(result.get(k), list)]
            summary = _dict(result.get("summary"))
            by_org = [{"name": k, **v} for k, v in summary.items() if isinstance(v, dict)]
            for row in [r for rows in [*lists, by_org] for r in rows if isinstance(r, dict)]:
                label = next((str(row[k]) for k in _LABEL_KEYS if row.get(k)), "")
                self.rows.setdefault(label, []).append(row)
                self.columns.update(row)
                known = [label, short_name(label), *aliases.get(str(row.get("code") or row.get("sub_agency_code") or row.get("department_code") or ""), [])]
                for form in (f for name in known for f in spoken_forms(name)):
                    if len(form) > 1:
                        self.names.setdefault(form, label)
            self.totals.update(_dict(result.get("totals")))
            for side in ("highest", "lowest"):
                for key, top in _dict(result.get(side)).items():
                    self.ranked.setdefault(key, []).append((top["value"], top["name"]))
            for part in (summary, *(v for v in summary.values() if isinstance(v, dict))):
                self.averages += _numbers(part.get("monthly_average"))
            self.shared += _numbers({k: v for k, v in result.items() if k not in _ROW_LISTS and not (k == "summary" and by_org)})

        # "Science" and "Engineering" for Science Occupations and Engineering Occupations.
        short = {label: _norm(short_name(label)).split() for label in self.rows}
        firsts = [words[0] for words in short.values() if words]
        for label, words in short.items():
            if len(words) == 2 and words[1] in _GENERIC and words[0] not in _GENERIC and firsts.count(words[0]) == 1:
                self.names.setdefault(words[0], label)

    def mentions(self, sentence: str) -> list[_Mention]:
        """Rows named in a sentence, where they are named. Longest names match first, so Defense is not found inside Defense Logistics Agency."""
        text, found = sentence, []
        for name in sorted(self.names, key=len, reverse=True):
            for m in name_pattern(name).finditer(text):
                found.append(_Mention(m.start(), m.end(), self.names[name]))
                text = text[:m.start()] + "\0" * (m.end() - m.start()) + text[m.end():]
        return sorted(found)

    def named(self, sentence: str) -> list[str]:
        return list(dict.fromkeys(m.label for m in self.mentions(sentence)))

    def hinted(self, label: str, sentence: str, short_name: Callable[[str], str]) -> bool:
        """True when a distinctive word of the row's name is there: "Science" for Science Occupations."""
        words = [w for w in re.findall(r"[a-z]{4,}", _norm(short_name(label))) if w not in _GENERIC]
        plain = _norm(sentence)
        return any(re.search(rf"\b{w}", plain) for w in words)

    def owners(self, shown: str, unit: str) -> dict[str, list[str]]:
        """Which rows hold this number, and under which columns."""
        out: dict[str, list[str]] = {}
        for label, rows in self.rows.items():
            keys = [k for row in rows for k, v in row.items() if isinstance(v, (int, float)) and not isinstance(v, bool) and _same(v, shown, unit)]
            if unit == "%":
                keys += ["backfill_ratio" for row in rows if isinstance(row.get("backfill_ratio"), (int, float)) and _same(100 * row["backfill_ratio"], shown, unit)]
            if keys and label:
                out[label] = keys
        return out


def _sentences(prose: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])(?<!\bU\.S\.)(?<!\bD\.C\.)(?<!\bvs\.)\s+(?=[A-Z*\-•])|\n", prose) if s.strip()]


PLAIN_KEYS = {
    "headcount": "headcount", "net_change": "headcount change", "net_change_pct": "headcount change rate", "hires": "number of hires",
    "separations": "number of separations", "drp_exits": "number of buyout exits", "core_vol_quits": "number of quits",
    "core_retirements": "number of retirements", "hiring_rate_pct": "hiring rate", "total_sep_rate_pct": "separation rate",
    "core_vol_attrition_pct": "quit rate", "drp_takeup_pct": "buyout rate", "backfill_ratio": "backfill ratio", "pay_median": "median pay",
}


class _Error(NamedTuple):
    sentence: str
    correction: str
    repaired: str | None  # the sentence with the right figure, when that is certain
    certain: bool = True  # False when the wording could be read another way: worth asking about, not worth deleting


# "A, B and C": nothing between two names but list punctuation. An acronym may follow a name.
_LISTED = re.compile(r"^[\s,*_/]*(?:\([A-Z0-9&-]{2,}\))?[\s,*_/]*(?:(?:and|or|plus|as well as|along with)\b|&)?[\s*_]*(?:the\b|both\b)?[\s*_]*(?:U\.S\.)?[\s*_]*$", re.IGNORECASE)
# "15,898 and 10,489", "15,898 (99.1%) and 10,489 (40.2%)"
_LISTED_FIGURES = re.compile(r"^[\s*_%xpp]*(?:employees|people|staff|workers|personnel)?[\s*_]*(?:\([^)]*\))?[\s*_,]*(?:and|&)?[\s*_]*(?:by\s+)?[\s*_]*[-+−–]?\$?$", re.IGNORECASE)
# "24,189 employees at the IRS": the figure belongs to the name after it.
_OF_NEXT = re.compile(r"^[\s*_%)]*(?:pp\b|x\b)?\s*(?:[a-z]+\s+){0,3}?(?:in|at|for|from|by|of|within|among|during)\s+(?:both\s+)?(?:the\s+)?[\s*_]*(?:U\.S\.\s*)?$|^[\s*_%]*\($", re.IGNORECASE)
_RANGE = re.compile(r"\b(?:between|from|ranging)\b[^.;]{0,30}$", re.IGNORECASE)
# A name the tools did not return, such as a bureau outside the rows shown.
_OTHER_BODY = re.compile(
    r"\b(?:[A-Z][\w.'-]*\s+(?:(?:of|and|the|for|&)\s+)*)+(?:Command|Service|Agency|Administration|Bureau|Office|Cent(?:er|re)s?|Department|Institutes?|"
    r"Corps|Activity|Fleet|Systems?|Forces?|Guard|Division)\b|\b(?!DRP|OPM|FEVS|RIFs?|STEM|EEI|SES|FY|CI|SD|USD)[A-Z][A-Z0-9]{2,}\b")


_VERSUS = re.compile(r"\b(?:vs\.?|versus|compared (?:with|to)|against|than)\s+(?:the\s+)?\*{0,2}[-+\u2212]?\$?$", re.IGNORECASE)
_ASIDE = re.compile(r"\b(?:after|behind|besides|unlike|outside|excluding|except|following|beyond|like|than)\s+(?:the\s+)?[*_]*$", re.IGNORECASE)


def _runs(sentence: str, mentions: list[_Mention]) -> list[tuple[int, int, list[str]]]:
    """Names listed together, as one group each."""
    runs: list[tuple[int, int, list[str]]] = []
    for m in mentions:
        aside = runs and "," in sentence[runs[-1][1]:m.start] and _ASIDE.search(sentence[:runs[-1][0]])  # "After the IRS, TSA and ..."
        if runs and not aside and _LISTED.match(sentence[runs[-1][1]:m.start]):
            start, _, labels = runs[-1]
            runs[-1] = (start, m.end, labels if m.label in labels else [*labels, m.label])
        else:
            runs.append((m.start, m.end, [m.label]))
    return runs


def _claims(sentence: str, mentions: list[_Mention], figures: list[re.Match]) -> list[tuple[list[str], bool]]:
    """For each figure, the names it could belong to, and whether the wording settles it.

    Two names and two figures in a row pair off in order, with or without "respectively". Otherwise a
    figure belongs to the names just before it, or to the name after it in "24,189 at the IRS".
    """
    runs = _runs(sentence, mentions)
    if not runs:
        return [([], False) for _ in figures]
    home: list[tuple[int, bool]] = []
    for i, f in enumerate(figures):
        before = max((k for k, run in enumerate(runs) if run[1] <= f.start()), default=None)
        after = before + 1 if before is not None else 0
        reach = min(figures[i + 1].start() if i + 1 < len(figures) else len(sentence), len(sentence))
        to_next = after < len(runs) and runs[after][0] <= reach and _OF_NEXT.match(sentence[f.end():runs[after][0]]) is not None
        if before is None or to_next:
            home.append((after if after < len(runs) else before, to_next))
        else:
            # "A fell more than B, by 24,189": B is nearer, but nothing has been said about A yet.
            unit = f[2] or ""
            told = before == 0 or any(runs[before - 1][1] <= g.start() < runs[before][0] and (g[2] or "") == unit for g in figures)
            home.append((before, told))
    out: list[tuple[list[str], bool]] = []
    for i, f in enumerate(figures):
        if i and re.fullmatch(r"[\s*_%]*(?:[a-z]+\s+){0,2}\([\s*_]*[-+−–]?\$?", sentence[figures[i - 1].end():f.start(1)]):
            out.append(out[-1])  # "15,898 (99.1%)" is one claim about one name
            continue
        k, settled = home[i]
        labels = runs[k][2]
        if len(labels) == 1 and runs[k][1] <= f.start() and _VERSUS.search(sentence[:f.start(1)]):
            out.append(([], False))  # "AFMC saw nearly double (1,573 vs. 842)": the second figure is someone else's
            continue
        if len(labels) == 1:
            nearby = [*labels, *(runs[k - 1][2] if k and not settled else [])]
            out.append((nearby, settled))
            continue
        same = [j for j, g in enumerate(figures) if home[j][0] == k and (g[2] or "") == (f[2] or "")]
        said_in_order = "respectively" in sentence.lower()
        in_a_row = all(_LISTED_FIGURES.match(sentence[figures[a].end(1) + len(figures[a][2] or ""):figures[b].start(1)]) for a, b in zip(same, same[1:]))
        if len(same) == len(labels) and (said_in_order or in_a_row) and not _RANGE.search(sentence[:figures[same[0]].start()]):
            out.append(([labels[same.index(i)]], True))
        elif said_in_order and len(same) % len(labels) == 0:
            out.append(([labels[same.index(i) % len(labels)]], True))
        else:
            out.append((labels, False))
    return out


def _trivial(number: re.Match) -> bool:
    """Years, small counts such as "7 departments" and single digits carry no claim to check."""
    whole = number[1].replace(",", "")
    return not number[2] and "." not in whole and (float(whole) <= 31 or re.fullmatch(r"20\d\d", whole) is not None)


_LOSS = re.compile(r"\b(?:fell|falling|fallen|declin\w+|dropp\w+|los(?:t|ing|s)|shed\w*|shrank|shrinking|reduc\w+|cut)\s+(?:(?!from\b|to\b)\w+\s+){0,2}?(?:by|of|over|about|nearly)?\s*\*{0,2}$", re.IGNORECASE)
_LAYOFF = re.compile(r"\blay-?offs?\b|\blaid off\b|\bRIFs?\b|\breductions?[- ]in[- ]force\b", re.IGNORECASE)


def _change(row: dict[str, Any]) -> float | None:
    if isinstance(row.get("net_change"), (int, float)):
        return row["net_change"]
    if None in (row.get("headcount"), row.get("hc_start")) or not isinstance(row.get("headcount"), (int, float)):
        return None
    return row["headcount"] - row["hc_start"]


def _derived(shown: str, unit: str, others: list[float], same_unit: list[float]) -> bool:
    """A total, difference, share or percent change of other numbers in the same sentence."""
    if any(_same(sum(group), shown, unit) for size in range(2, min(len(same_unit), 5) + 1) for group in combinations(same_unit[:6], size)):
        return True
    pairs = [(a, b) for i, a in enumerate(others) for j, b in enumerate(others) if i != j]
    return any(_same(v, shown, unit) for a, b in pairs for v in (
        a - b, *((a / b, 100 * a / b, 100 * (a - b) / b) if b else ())))


def row_errors(
    prose: str, sources: list[Source], short_name: Callable[[str], str], aliases: dict[str, list[str]], said: str = "",
) -> list[_Error]:
    """Numbers given to the wrong row, numbers no tool returned, and false claims of highest or lowest.

    `said` is the conversation so far. A figure repeated from it is not a new claim.
    """
    table = _Table(sources, short_name, aliases)
    known = [*table.shared, *_numbers(said), *(v for rows in table.rows.values() for v in _numbers(rows))]
    known += [100 * row["backfill_ratio"] for rows in table.rows.values() for row in rows if isinstance(row.get("backfill_ratio"), (int, float))]  # "replaced 18% of exits"
    loose = [*table.shared, *_numbers(said)]
    errors: list[_Error] = []
    parent: tuple[int, list[str]] = (0, [])
    for line in prose.split("\n"):
        # "**IRS:** It lost 24,189. Separations reached 27,720." keeps talking about the IRS, and so do bullets nested under it.
        indent = len(line) - len(line.lstrip())
        carried = parent[1] if indent > parent[0] else []
        for sentence in _sentences(line):
            mentions = table.mentions(sentence)
            everyone = list(dict.fromkeys(m.label for m in mentions))
            found = [m for m in _NUMBER.finditer(sentence) if not _trivial(m) and not _LEVEL.match(sentence[m.start():])]
            errors += _figure_errors(sentence, table, mentions, found, carried, known, loose, short_name)
            errors += _ranking_errors(sentence, table, everyone, found, short_name)
            if mentions:
                carried = everyone if len(everyone) == 1 else []
        if line.strip() and indent <= parent[0]:
            parent = (indent, carried)
    return errors


# A sentence that goes on about the name before it: "It lost 24,189", or a nested "- Net change: -24,189".
_STILL = re.compile(r"\s*(?:[-*•]\s+)?[*_]*(?:(?:it|its|the (?:bureau|agency|department|command))\b|(?:net change|headcount|hires|separations|exits|quits|buyouts?)[*_]*:)", re.IGNORECASE)
_SHARED_FIGURE = re.compile(r"\bfrom\s+\*{0,2}[-\u2212$\d]|\b(?:between|combined|together|total|led|behind|than|versus|vs|compared|gap|difference|average|up to|as (?:high|much|many) as|range\w*|respectively|near|outside|excluding|except|unlike|besides|after|followed)\b", re.IGNORECASE)
# What a figure is said to count, by the words right after it: (words, what its column name must contain, the main column)
_MEASURES = tuple((re.compile(rf"^[\s*_]*(?:(?:total|core|new|recorded|voluntary|early|2025|of the|its)\s+){{0,3}}(?:{words})\b", re.IGNORECASE), part, column) for words, part, column in (
    (r"DRP|buyouts?|deferred resignations?", "drp", "drp_exits"), (r"quits", "quit", "core_vol_quits"),
    (r"retirements|retirees", "retire", "core_retirements"), (r"(?:new )?hires|accessions", "hire", "hires"), (r"total separations|separations", "sep", "separations")))
_AT_LEAST = re.compile(r"\b(?:over|more than|at least|above|exceed\w*|upwards of)\s+\*{0,2}[-\u2212]?\$?$", re.IGNORECASE)


def has_figures(prose: str) -> bool:
    """Whether an answer states anything a tool should back. "These 7 departments" and years do not."""
    return any(not _trivial(m) for m in _NUMBER.finditer(prose))


_LEVEL = re.compile(r"95%\s+(?:bootstrap\s+)?(?:range|interval|confidence|CI)\b", re.IGNORECASE)  # not a finding


def _figure_errors(
    sentence: str, table: _Table, mentions: list[_Mention], found: list[re.Match], carried: list[str], known: list[float],
    loose: list[float], short_name: Callable[[str], str],
) -> list[_Error]:
    """Each figure against the row it is attached to."""
    errors: list[_Error] = []
    plain = _norm(sentence)
    everyone = list(dict.fromkeys(m.label for m in mentions))
    cuts = [0, *(m.end() for m in _CLAUSES.finditer(sentence)), len(sentence)]
    values = [float(m[1].replace(",", "")) for m in found]
    claims = _claims(sentence, mentions, found) if mentions else [(carried, _STILL.match(sentence) is not None) for _ in found]
    blanked = sentence
    for m in mentions:
        blanked = blanked[:m.start] + " " * (m.end - m.start) + blanked[m.end:]
    stranger = _OTHER_BODY.search(blanked) is not None
    for i, m in enumerate(found):
        shown, unit = m[1], m[2] or ""
        hedged = _HEDGED.search(sentence[:m.start()]) is not None
        left, right = next((a, b) for a, b in zip(cuts, cuts[1:]) if a <= m.start() < b)
        clause = sentence[left:right]
        subjects, settled = claims[i]
        if len(subjects) == 1 and settled and not unit and _LOSS.search(sentence[:m.start(1)]):
            # "falling by 912,131" when that is how many people are left
            for row in table.rows[subjects[0]]:
                change = _change(row)
                if change and any(_same(row.get(k) or 0, shown, "") for k in ("headcount", "hc_start")) and not _same(change, shown, ""):
                    errors.append(_Error(sentence, f"{shown} is the headcount of {short_name(subjects[0])}. The change is {change:+,}.",
                                         sentence[:m.start(1)] + f"{abs(change):,}" + sentence[m.end(1):]))
                    break
        if _LAYOFF.search(sentence) and "reductions_in_force" in table.columns:
            broad = [*([table.totals.get("total_involuntary_rif")] if table.totals else []),
                     *(row.get("involuntary_rif") for rows in table.rows.values() for row in rows)]
            narrow = [*([table.totals.get("total_reductions_in_force")] if table.totals else []),
                      *(row.get("reductions_in_force") for rows in table.rows.values() for row in rows)]
            wide = re.search(r"\binvoluntar|\bterminat|\bexpired", clause, re.IGNORECASE)
            if any(v and _same(v, shown, unit) for v in broad) and not any(v and _same(v, shown, unit) for v in narrow) and not wide:
                errors.append(_Error(
                    sentence, f"{shown} is all involuntary exits, mostly terminations and expired appointments. Layoffs are "
                    f"reductions_in_force only, {table.totals.get('total_reductions_in_force') or 'suppressed'} in total.", None))
                continue
        if any(r.start("range") <= m.start() < r.end("range") for r in _WITH_RANGE.finditer(sentence)):
            continue  # the ends of a 95% range are checked against their own estimate
        if unit == "%" and _table_share(values[i], shown, sentence[m.end():], subjects, values, table):
            continue  # a right share can match another row's rate by coincidence
        if not any(_same(v, shown, unit) for v in known):
            near = hedged and "averag" not in plain and any(
                abs(abs(v) / scale - values[i]) <= 0.03 * values[i] for v in known for scale in _SCALE.get(unit.lower(), (1.0,)))
            if _AT_LEAST.search(sentence[:m.start()]) and values[i] % 100 == 0 and subjects and all(
                    any(values[i] <= abs(v) <= 5 * values[i] for v in _numbers(table.rows[name])) for name in subjects):
                continue  # "both lost over 6,000"
            same_unit = [values[j] for j, x in enumerate(found) if j != i and (x[2] or "") == unit]
            combined = any(_same(sum(table.rows[s][0].get(k) or 0 for s in everyone), shown, unit)
                           for k, v in (table.rows[everyone[0]][0].items() if len(everyone) > 1 else ()) if isinstance(v, (int, float)))
            if not near and not combined and not _derived(
                    shown, unit, [v for j, v in enumerate(values) if j != i], same_unit):
                errors.append(_Error(sentence, f"{m[0].strip()} is not in any tool result. Use a figure a tool returned, or leave it out.", None))
            continue
        if table.averages and re.search(r"\baverag", clause, re.IGNORECASE) and "month" in clause.lower() and not any(
                _same(v, shown, unit) for v in [*table.averages, *_numbers(table.totals)]):
            errors.append(_Error(sentence, f"{m[0].strip()} is not a monthly average a tool returned. Use monthly_average, or leave it out.", None))
            continue
        owners = table.owners(shown, unit)
        if hedged or not subjects or not owners:
            continue
        if len(subjects) == 1 and settled and subjects[0] in owners and not any(_same(v, shown, unit) for v in loose):
            # "9,809 buyouts" when 9,809 is that bureau's total exits
            for words, part, column in _MEASURES:
                row = table.rows[subjects[0]][0]
                if words.match(sentence[m.end(1):]) and not any(part in k for k in owners[subjects[0]]) and isinstance(row.get(column), (int, float)):
                    right = f"{row[column]:,}"
                    errors.append(_Error(sentence, f"{m[0].strip()} is {owners[subjects[0]][0]} for {short_name(subjects[0])}. Its {column} is {right}.",
                                         None if unit else sentence[:m.start(1)] + right + sentence[m.end(1):]))
                    break
        if set(owners) & set(subjects):
            lone = len(subjects) > 1 and sum(claims[j][0] == subjects and (x[2] or "") == unit for j, x in enumerate(found)) == 1
            others = [s for s in subjects if s not in owners] if lone else []
            key = next(iter(owners[next(s for s in subjects if s in owners)]))
            listed = any(run[2] == subjects for run in _runs(sentence, mentions))
            if others and listed and not settled and not _SHARED_FIGURE.search(sentence) and all(isinstance(table.rows[s][0].get(key), (int, float)) for s in others):
                errors.append(_Error(sentence, f"{m[0].strip()} on {key} is only {short_name(next(s for s in subjects if s in owners))}. "
                                     + " ".join(f"{short_name(s)} is {table.rows[s][0][key]:,}." for s in others) + " Give each its own figure.", None, False))
            continue
        in_order = settled and len(subjects) == 1 and len(everyone) > 1
        if not in_order and (stranger or any(o not in subjects and table.hinted(o, clause, short_name) for o in owners)):
            continue  # another body is named, perhaps the owner in a form the table does not know
        if any(_same(v, shown, unit) for v in loose):
            continue
        # The column is the one that also fits the sentence's other figures.
        def fits(key: str) -> int:
            return sum(1 for j, x in enumerate(found) for s in claims[j][0]
                       for row in table.rows[s] if isinstance(row.get(key), (int, float)) and _same(row[key], x[1], x[2] or ""))
        other, key = max(((o, k) for o, keys in owners.items() for k in keys), key=lambda pair: fits(pair[1]))
        truth = [row[key] for row in table.rows[subjects[0]] if isinstance(row.get(key), (int, float))]
        repaired = None
        if settled and len(subjects) == 1 and len(truth) == 1:
            places = len(shown.split(".")[1]) if "." in shown else 0
            repaired = sentence[:m.start(1)] + f"{abs(truth[0]):,.{places}f}" + sentence[m.end(1):]
        # Every name with its own figure, so a rewrite cannot give one name the other's number.
        pairs = [f"{short_name(s)} {row[key]:,}" for s in everyone for row in table.rows[s][:1] if isinstance(row.get(key), (int, float))]
        right = (f" The right pairs on {key}: {'; '.join(pairs)}." if len(pairs) > 1
                 else f" For {short_name(subjects[0])} it is {truth[0]:,}." if truth else "")
        errors.append(_Error(
            sentence, f"{m[0].strip()} is {key} for {short_name(other)}, not for {short_name(subjects[0])}.{right}", repaired, settled))
    return errors


def _ranking_errors(
    sentence: str, table: _Table, everyone: list[str], found: list[re.Match], short_name: Callable[[str], str],
) -> list[_Error]:
    """False claims of highest, lowest or most."""
    errors: list[_Error] = []
    if everyone:
        top = _TOP.search(sentence)
        subjects = everyone
        if len(subjects) > 1 and top and top.start() > sentence.lower().find(" and ") > 0 and not _NOT_TOP.search(sentence[:top.start()]):
            # "Army Futures Command and TRADOC lost the most people": the real leader has to be one of them.
            number = next((m for m in found if m.start() >= top.end()), None)
            for key in table.owners(number[1], number[2] or "").get(subjects[0], [])[:1] if number else []:
                own = [r[key] for r in table.rows[subjects[0]] if isinstance(r.get(key), (int, float))]
                ends = [e for e in table.ranked.get(key, []) if own and (e[0] < 0) == (own[0] < 0)]
                leader = max(ends, key=lambda e: abs(e[0]), default=None)
                if leader and abs(leader[0]) > max(abs(v) for v in own) and leader[1] not in subjects:
                    errors.append(_Error(sentence, f"The most on {key} is {short_name(leader[1])} at {leader[0]:,}, not {short_name(subjects[0])}.", None))
        if len(subjects) == 1 and top and not _NOT_TOP.search(sentence):
            claim = (top[1] or top[2]).lower()
            after = [m for m in found if m.start() >= top.end()]
            # "the largest absolute decline, dropping 5.2% (139 people)" is about the 139.
            between = sentence[top.start():after[0].start()].lower() if after else ""
            wanted = ([m for m in after if m[2] != "%"] if "absolute" in between
                      else [m for m in after if m[2] == "%"] if re.search(r"\bpercent|\brate\b|\bshare\b", between) else after)
            number = next(iter(wanted or after), None)
            keys = table.owners(number[1], number[2] or "").get(subjects[0]) if number else None
            if keys:
                column = [(row[keys[0]], label) for label, rows in table.rows.items() for row in rows
                          if isinstance(row.get(keys[0]), (int, float)) and not row.get("suppressed") and not _UNRANKED.match(label)]
                own = [v for v, label in column if label == subjects[0]]
                column += [e for e in table.ranked.get(keys[0], []) if not _UNRANKED.match(e[1])]  # groups beyond the rows shown
                # "The largest drop" is the most negative value.
                shrinking = bool(own) and own[0] < 0
                ends = [min(column) if (claim in _LOWEST) != shrinking else max(column)] if column else []
                if len(column) > 1 and own and not any(v in (e[0] for e in ends) for v in own):
                    value, best = ends[0]
                    label = PLAIN_KEYS.get(keys[0])
                    errors.append(_Error(
                        sentence, f"{short_name(subjects[0])} is not the {claim} on {keys[0]}. That is {short_name(best)} at {value:,}.",
                        f"**{short_name(best)}** has the {claim} {label}, at {value:,}{'%' if keys[0].endswith('_pct') else ''}." if label else None))
    return errors


# "0.40% of staff departures" for a rate whose base is headcount.
_SHARE_OF_EXITS = re.compile(
    r"(\*{0,2}\d+(?:\.\d+)?%\*{0,2})( of (?:all |total |its |the |staff |overall |bureau |employee )*(?:departures|separations|exits))\b", re.IGNORECASE)


def fix_rate_base(prose: str, sources: list[Source]) -> str:
    """Exit rates divide by average headcount. Say so when the model calls one a share of departures."""
    rates = [v for _, _, r in sources for row in r.get("rows") or [] if isinstance(row, dict)
             for k, v in row.items() if isinstance(v, (int, float)) and k in (
                 "drp_takeup_pct", "core_vol_attrition_pct", "core_retirement_pct", "involuntary_rif_pct", "total_sep_rate_pct")]
    return _SHARE_OF_EXITS.sub(
        lambda m: f"{m[1]} of average headcount" if any(_same(v, m[1].strip("*%"), "%") for v in rates) else m[0], prose)


# ---------------------------------------------------------------------------
# Entry points for the agent loop
# ---------------------------------------------------------------------------

_MODEL_TOOLS = ("run_driver_attribution", "run_threshold_analysis", "run_bureau_diagnostic", "query_bureau_scatter")
_FACTOR = re.compile(
    r"\b(?:engagement|survey|scores?|climate|trust|leaders?hip|supervisors?|workload|satisfaction|intent|exposure|AI|span|permanent|retirement|"
    r"senior-band|complexity|innovation|learning|momentum|factors?|traits?|model|predict\w*|correlat\w*)\b", re.IGNORECASE)
_CAUSE = re.compile(
    r"\b(?:drives?|driving|driven|drove|drivers?|caus(?:e|es|ed|ing)|increas(?:es|ed|ing)|reduc(?:es|ed|ing)|rais(?:es|ed|ing)|boost\w*|"
    r"lower(?:s|ed|ing)|pull(?:s|ed|ing)?|push(?:es|ed|ing)?|exert\w*|pressures?|impact\w*|influenc\w*|effects?|affect\w*|protect(?:s|ive|ed)|"
    r"fuel(?:s|ed|ing)?|contribut\w+ to|leads? to|led to|result(?:s|ed|ing)? in|shap(?:es|ed)|curb\w*|suppress(?:es|ing)|because of|due to|tipping point)\b", re.IGNORECASE)
_NEGATED = re.compile(r"\b(?:no|not|nor|never|none|neither|cannot|can't|doesn't|don't|didn't|isn't|aren't|without|rather than|nothing|unable)\b", re.IGNORECASE)
_RANKED = re.compile(
    r"\b(?:strong(?:est|er)|top|leading|main|key|primary|biggest|largest|most important|dominant|critical|clearest)\b[^.;:\n]{0,40}"
    r"\b(?:drivers?|predictors?|factors?|links?|relationships?|correlat\w+|associations?|signals?)\b", re.IGNORECASE)
_CLAIMS_FIT = re.compile(r"\b(?:strongly|significantly|clearly|reliably)\s+(?:predict|explain|associat|link|correlat)\w*|\brobust\b|\byes\b,[^.]{0,120}\bpredict", re.IGNORECASE)
_SAYS_NO = re.compile(
    r"\b(?:not|n't|cannot|no better|worse than|never)\b[^.\n]{0,80}\b(?:predict\w*|guess\w*|forecast\w*)|\bno\b[^.\n]{0,40}\bpredict\w*|\bnot predictive\b|"
    r"\bfails? to predict|\bpredict\w*[^.\n]{0,60}\bno better", re.IGNORECASE)
_WHO = re.compile(r"\bwho\b|\b(?:which|what)\s+(?:kinds? of\s+)?(?:employees|people|staff|workers|individuals)\b|\bflight risks?\b|\bindividuals?\b", re.IGNORECASE)
# "OPM records show that departures concentrate among senior staff", when no tool returned any records
_FINDING = re.compile(
    r"\b(?:records?|data|OPM|figures|numbers|evidence|trends?|patterns?)\b[^.:\n]{0,40}\b(?:show|indicate|reveal|suggest|confirm|point)s?\b|"
    r"\b(?:concentrat\w+|most (?:common|heavily|likely)|highest|elevated)\b[^.\n]{0,60}\b(?:among|in)\b", re.IGNORECASE)


def _unbacked_findings(prose: str, sources: list[Source]) -> list[str]:
    """Findings stated in a turn where only definitions were read. A line that introduces bullets takes them with it."""
    if not sources or any(name != "get_metric_definitions_and_playbooks" for name, _, _ in sources):
        return []
    out, taking = [], False
    for line in prose.split("\n"):
        bullet = re.match(r"\s*[-*•]\s", line) is not None
        if taking and bullet:
            out.append(line)
        elif line.strip():
            claims = [s for s in _sentences(line) if _FINDING.search(s) and not _NEGATED.search(s)]
            out += claims
            taking = bool(claims) and line.rstrip(" *").endswith(":")
    return out


WHO_WILL = re.compile(
    r"\bflight risks?\b|\b(?:who|which (?:employees|people|staff|workers|individuals))\b[^?.]{0,40}\b(?:will|might|may|likely|about to|going to|at risk|planning)\b", re.IGNORECASE)
NOBODY = "This data has no named or individual employees, and nothing here can say who will leave."
_NOT_PEOPLE = re.compile(r"\b(?:which|individual|specific|who)\b[^.\n]{0,40}\b(?:people|employees?|staff|quits?|person)\b|\bnot (?:a )?(?:person|people|employees|individuals)\b|\bbureaus?, not\b", re.IGNORECASE)


def claims_cause(text: str) -> bool:
    """A cause word that is not being denied: "drives quits", but not "this does not show what drives quits"."""
    return any(not _NEGATED.search(text[:m.start()]) for m in _CAUSE.finditer(text))


def _model_results(sources: list[Source]) -> list[dict[str, Any]]:
    return [r for name, _, r in sources if name in _MODEL_TOOLS and r.get("ok") is not False]


def _overclaims(prose: str, sources: list[Source]) -> list[tuple[str, str]]:
    """Sentences that turn a pattern across bureaus into a cause, a ranking or a prediction."""
    if not _model_results(sources):
        return []
    weak = any(r.get("supports_factor_list") is False for r in _model_results(sources))
    out = []
    for sentence in _sentences(prose):
        denied = _NEGATED.search(sentence) is not None
        if _FACTOR.search(sentence) and claims_cause(sentence):
            out.append((sentence, "It uses a cause word for a pattern across bureaus. Say one goes with the other, or drop it."))
        elif weak and not denied and (_RANKED.search(sentence) or _CLAIMS_FIT.search(sentence)):
            out.append((sentence, "It ranks or endorses factors, and the held-out fit does not support that. Drop the ranking."))
    return out


_NO_PATTERN = re.compile(r"\bno (?:clear|real|consistent|reliable|evidence|sign|tipping|single)\b|\bchance\b|\b(?:not|n't)\b[^.\n]{0,40}\b(?:show|clear|differ|locate|evidence)", re.IGNORECASE)
_NO_REASON = re.compile(r"\bnot (?:the )?(?:reasons?|causes?|explanations?)\b|\b(?:cannot|can't|does not|doesn't|unable to)\b[^.\n]{0,40}\b(?:why|explain|predict)", re.IGNORECASE)
_UNSURE = re.compile(r"\bincludes? zero\b|\btoo few\b|\bcross(?:es)? zero\b|\bno (?:clear|real|reliable)\b|\b(?:not|n't)\b[^.\n]{0,40}\b(?:show|clear|relationship)|\blittle\b", re.IGNORECASE)


def _missing_verdict(prose: str, sources: list[Source]) -> tuple[str, bool] | None:
    """What the answer must say and does not, and whether it belongs at the top."""
    for name, _, result in sources:
        if name not in _MODEL_TOOLS or result.get("ok") is False:
            continue
        line = result.get("trendline") or {}
        if name == "run_driver_attribution" and result.get("verdict"):
            if not result.get("supports_factor_list") and not _SAYS_NO.search(prose):
                return result["verdict"], True
            if result.get("fit_quality") == "Weak" and not re.search(r"\bweak", prose, re.IGNORECASE):
                return result["verdict"], True
        elif name == "run_threshold_analysis" and result.get("shape") == "no_clear_pattern" and not _NO_PATTERN.search(prose):
            return result["summary"], True
        elif name == "run_bureau_diagnostic" and result.get("reason_note") and not _NO_REASON.search(prose):
            return result["reason_note"], False
        elif name == "query_bureau_scatter" and line.get("reading") and line["r_95_low"] <= 0 <= line["r_95_high"] and not _UNSURE.search(prose):
            return line["reading"], False
    return None


# ---------------------------------------------------------------------------
# Hidden cells
# ---------------------------------------------------------------------------

_FEW = r"(?:(?:fewer|less) than|under|below)\s+\*{0,2}(?:5|five)\*{0,2}\b|(?:<|&lt;)\s*5\b|\b(?:1|one)\s*(?:to|-|–)\s*(?:4|four)\b|\bn\s*<\s*5\b"
_PEOPLE = r"(?:\s+(?:employees|people|staff|workers|individuals|members|persons|cases|records|hires|exits|separations|layoffs|quits|departures|buyouts|retirements|respondents))?"
_SMALL_CLAIM = re.compile(rf"(?:{_FEW}){_PEOPLE}", re.IGNORECASE)
_HIDDEN_NOTE = "Some values are hidden to protect small groups."


# The rule itself, told whole: "under 5 people, plus a second value so the first cannot be worked out".
_WHOLE_RULE = re.compile(r"\b(?:second|another|neighbo\w+|plus|larger|more than (?:5|five))\b", re.IGNORECASE)
_ABOUT_HIDDEN = re.compile(r"\b(?:blank|hidden|suppress\w*|withheld|missing|privacy|n/a)\b", re.IGNORECASE)


def _sizes_hidden_cells(prose: str, sources: list[Source], asked: str = "") -> list[str]:
    """Sentences that say how many people a hidden value covers. Some cover dozens and are hidden for a neighbor's sake."""
    if not (any(r.get("cells_suppressed") for _, _, r in sources) or _ABOUT_HIDDEN.search(asked)):
        return []
    return [s for s in _sentences(prose) if _SMALL_CLAIM.search(s) and not _WHOLE_RULE.search(s)]


_REST_ZERO = re.compile(
    r"(\b(?:all (?:the )?other|every other|the (?:rest|others|remaining)|remaining|other (?:tracked )?\w* ?(?:bureaus|departments|agencies|functions|groups|offices))\b[^.;\n]*?)"
    r"(\b(?:recorded|reported|had|saw|made|registered|show(?:ed)?|with|at)\s+\*{0,2}(?:0|zero|none|no)\b\*{0,2})(?!\s*(?:or|\())", re.IGNORECASE)


def _hidden_called_zero(prose: str, sources: list[Source]) -> list[str]:
    """"All other bureaus recorded 0", when some of their values are hidden."""
    return [s for s in _sentences(prose) if _REST_ZERO.search(s)] if any(r.get("cells_suppressed") for _, _, r in sources) else []


_ONLY_SHOWN = "Some groups are hidden to protect small groups, so highest and lowest cover only the groups shown."


def _ranks_past_hidden(prose: str, sources: list[Source]) -> bool:
    """A "highest" read off a table where another group's value is hidden and could be higher."""
    if re.search(r"\b(?:groups?|bureaus|functions|departments|those|values) shown\b|\bhidden\b", prose, re.IGNORECASE):
        return False
    rows = [r for _, _, result in sources if result.get("cells_suppressed") for r in result.get("rows") or [] if isinstance(r, dict)]
    for sentence in _sentences(prose):
        top = _TOP.search(sentence)
        number = next((m for m in _NUMBER.finditer(sentence) if top and m.start() >= top.end() and not _trivial(m)), None)
        if number:
            keys = {k for row in rows for k, v in row.items() if isinstance(v, (int, float)) and not isinstance(v, bool) and _same(v, number[1], number[2] or "")}
            if any(k in row and row[k] is None for k in keys for row in rows if k.endswith("_pct")):
                return True
    return False


# "a 35% chance of random variation", for how often shuffled bureaus look this uneven
_CHANCE = re.compile(r"\*{0,2}(\d+(?:\.\d+)?%)\*{0,2}\s+(?:chance|probability|likelihood)\b(?:\s+(?:of|that)\b[^.,;()\n]*)?", re.IGNORECASE)


def _neutral(sentence: str) -> str | None:
    """The sentence with its reason put neutrally, when the claim is an aside. None means drop it."""
    said = re.sub(rf"((?:hidden|blank|suppressed)\s+)?\([^()]*?(?:{_FEW}){_PEOPLE}[^()]*\)",
                  lambda m: f"{m[1]}to protect small groups" if m[1] else "(hidden to protect small groups)", sentence, flags=re.IGNORECASE)
    said = re.sub(rf"\s*,?\s*\b(?:because|since|as|due to|for having)\b[^.;,]*?(?:{_FEW}){_PEOPLE}[^.;,]*", " to protect small groups", said, flags=re.IGNORECASE)
    return said if not _SMALL_CLAIM.search(said) and re.search(r"\b(?:hidden|suppress\w*|withheld|masked|blank)\b", said, re.IGNORECASE) else None


# "r = +0.46, 95% range +0.06 to +0.37": the last number before the range is the estimate it belongs to
_SIGNED = r"[-+−–]?\d+(?:\.\d+)?"
_WITH_RANGE = re.compile(
    rf"(?P<est>{_SIGNED})(?P<unit>\s*(?:pp|%))?(?P<mid>[^\d\n]{{0,40}}?)(?P<range>(?:,\s*|\()?(?:with an? |and an? )?(?:a )?\*{{0,2}}95%[^\d\n+−–-]{{0,40}}(?P<low>{_SIGNED})\s*(?:pp|%)?\s*\*{{0,2}}\s*(?:to|and|,|–|-)\s*\*{{0,2}}(?P<high>{_SIGNED})\s*(?:pp|%)?\*{{0,2}}\)?)", re.IGNORECASE)


def _estimates(node: Any, label: str = "") -> Iterator[tuple[str, str, float, float, float]]:
    """Every (name, quantity, estimate, low, high) the tools returned. A range is stored as <quantity>_95_low and _95_high."""
    if isinstance(node, dict):
        label = str(node.get("factor_label") or label)
        for key in node:
            if key.endswith("_95_low") and isinstance(node.get(key[:-7]), (int, float)):
                yield label, key[:-7], node[key[:-7]], node[key], node[key[:-7] + "_95_high"]
        for value in node.values():
            yield from _estimates(value, label)
    elif isinstance(node, list):
        for value in node:
            yield from _estimates(value, label)


def _signed(text: str) -> float:
    return float(re.sub("[−–]", "-", text))


def _range_errors(prose: str, sources: list[Source]) -> list[_Error]:
    """An estimate printed with another quantity's range, such as a correlation with the range of a model effect."""
    known = [e for _, _, result in sources for e in _estimates(result)]
    errors = []

    def close(value: float, text: str) -> bool:
        places = len(text.split(".")[1]) if "." in text else 0
        return abs(value - _signed(text)) <= 0.500001 * 10 ** -places

    for sentence in _sentences(prose) if known else []:
        for m in _WITH_RANGE.finditer(sentence):
            points = "pp" in (m["unit"] or "").lower()
            fits = [e for e in known if close(e[2], m["est"]) and (e[1].startswith(("outcome_pp", "gap_pp")) == points)]
            if any(close(e[3], m["low"]) and close(e[4], m["high"]) for e in fits):
                continue
            plain = _norm(sentence)
            named = [e for e in fits if e[0] and any(form in plain for form in spoken_forms(e[0]))]
            ranges = {(e[3], e[4]) for e in (named or fits)}
            what = "the correlation" if not points else "that estimate"
            if len(ranges) == 1:
                low, high = next(iter(ranges))
                fixed = sentence[:m.start("low")] + f"{low:+.2f}" + sentence[m.end("low"):m.start("high")] + f"{high:+.2f}" + sentence[m.end("high"):]
                errors.append(_Error(sentence, f"{m['low']} to {m['high']} is another quantity's range. The 95% range of {what} {m['est']} is {low:+.2f} to {high:+.2f}.", fixed))
            else:
                bare = sentence[:m.start("range")].rstrip(" ,(") + sentence[m.end("range"):]
                errors.append(_Error(sentence, f"No tool returned {m['low']} to {m['high']} as the range of {m['est']}. Give each estimate its own range, or none.", bare))
    return errors


# ---------------------------------------------------------------------------
# Shares in words
# ---------------------------------------------------------------------------

_FRACTIONS = {"a quarter": .25, "one quarter": .25, "one-quarter": .25, "a third": 1 / 3, "one third": 1 / 3, "one-third": 1 / 3, "half": .5, "a half": .5,
              "two thirds": 2 / 3, "two-thirds": 2 / 3, "three quarters": .75, "three-quarters": .75, "a fifth": .2, "one fifth": .2, "one-fifth": .2,
              "a tenth": .1, "one-tenth": .1}
_SHARE = re.compile(
    rf"(?P<lead>,?\s*(?:and\s+)?(?:accounting for|representing|making up|comprising|equal to|equivalent to|or|which is)\s+)?(?P<hedge>(?:nearly|almost|about|around|roughly|approximately|just under|just over|over|more than)\s+)?"
    rf"(?P<share>{'|'.join(sorted(map(re.escape, _FRACTIONS), key=len, reverse=True))})\s+of\s+(?P<whose>its|the \w+'s|their|all|the|total|every)?\s*(?P<base>[^.,;:()\n]{{0,60}})", re.IGNORECASE)
# (what the words count, the row column, the total column)
COUNTED = tuple((re.compile(words, re.IGNORECASE), column, total) for words, column, total in (
    (r"\b(?:DRP|buyouts?|deferred resignations?)\b", "drp_exits", "total_drp_exits"), (r"\bquits\b", "core_vol_quits", "total_core_vol_quits"),
    (r"\bretire\w*", "core_retirements", "total_core_retirements"), (r"\b(?:hires|hiring)\b", "hires", "total_hires"),
    (r"\b(?:workforce|headcount|staff|employee|net|personnel)\s+(?:reduction|loss|losses|decline|drop|decrease|cut|contraction|change)s?\b", "net_change", "total_net_change"),
    (r"\b(?:separations?|exits?|departures?)\b", "separations", "total_seps"),
    (r"\b(?:workforce|headcount|staff|employees|personnel)\b", "headcount", "total_headcount")))


def _table_share(value: float, shown: str, after: str, subjects: list[str], values: list[float], table: _Table) -> bool:
    """"22.4% of all buyouts": one count over its own total, from the table or the sentence. A named base must be the one used."""
    base = re.match(r"[\s*]*of\s+(?P<whose>its|their|\w+'s)?(?P<base>[^.,;:()\n]{0,60})", after, re.IGNORECASE)
    named = next(((c, t) for words, c, t in COUNTED if base and words.search(base["base"])), None)
    for _, column, total in COUNTED:
        for subject in subjects:
            row = table.rows[subject][0]
            if not isinstance(row.get(column), (int, float)):
                continue
            own = row.get(named[0]) if named else None
            wholes = [own] if base and base["whose"] else [table.totals.get(total), *values] if not named or named[0] == column else []
            if any(isinstance(w, (int, float)) and w and _same(100 * row[column] / w, shown, "%") for w in wholes):
                return True
        whole = table.totals.get(total)
        if isinstance(whole, (int, float)) and whole and not (base and base["whose"]) and (not named or named[0] == column) and any(
                _same(100 * v / whole, shown, "%") for v in values if v != value and v > 100):
            return True
    return False


def _share_errors(
    prose: str, sources: list[Source], short_name: Callable[[str], str], aliases: dict[str, list[str]],
) -> list[_Error]:
    """"Nearly a quarter of its total workforce reduction", for buyouts that are a quarter of all buyouts."""
    table = _Table(sources, short_name, aliases)
    errors: list[_Error] = []
    for line in prose.split("\n"):
        carried: list[str] = []
        for sentence in _sentences(line):
            named = table.named(sentence) or carried
            carried = named if len(named) == 1 else []
            for m in _SHARE.finditer(sentence):
                part = max(((hit.start(), c, t) for words, c, t in COUNTED for hit in words.finditer(sentence[:m.start("share")])), default=None)
                base = next(((c, t) for words, c, t in COUNTED if words.search(m["base"])), None)
                if len(named) != 1 or not base or not part or not table.rows.get(named[0]):
                    continue
                row = table.rows[named[0]][0]
                count = row.get(part[1])
                own, everyone = row.get(base[0]), table.totals.get(base[1])
                if not isinstance(count, (int, float)):
                    continue
                mine = (m["whose"] or "").lower() in ("its", "their") or (m["whose"] or "").lower().endswith("'s")
                shares = {name: abs(count / whole) for name, whole in ((f"{short_name(named[0])}'s own", own), ("the whole scope's", everyone))
                          if isinstance(whole, (int, float)) and whole}
                right = shares.get(f"{short_name(named[0])}'s own" if mine else "the whole scope's")
                hedge = (m["hedge"] or "").lower()
                above, below = (0.15, 0.01) if "over" in hedge or "more" in hedge else (0.01, 0.06) if re.search("nearly|almost|under", hedge) else (0.04, 0.04)
                claimed = _FRACTIONS[m["share"].lower()]
                if right is None or claimed - below <= right <= claimed + above:
                    continue
                same = table.totals.get(part[2])
                if isinstance(same, (int, float)) and same and part[1] != base[0]:
                    shares = {**shares, "all": count / same}
                facts = "; ".join(f"{100 * abs(v):.0f}% of {k} {part[1] if k == 'all' else base[0]}" for k, v in shares.items())
                fixed = sentence[:m.start()] + sentence[m.end():] if m["lead"] else None
                errors.append(_Error(sentence, f"\"{m['share']} of {(m['whose'] or '')} {m['base'].strip()}\" is wrong. {short_name(named[0])}'s {part[1]} is {facts}. "
                                               "Use one of those or drop the share.", fixed))
    return errors


def _missing_layoffs(prose: str, sources: list[Source], asked: str) -> int | None:
    """The layoff count, when the question asks for layoffs and the answer gives only the wider involuntary figure."""
    if not _LAYOFF.search(asked):
        return None
    for _, _, result in reversed(sources):
        count = _dict(result.get("totals")).get("total_reductions_in_force")
        if count and not any(_same(v, f"{count}", "") for v in _numbers(prose)):
            return int(count)
    return None


def problems(
    prose: str, sources: list[Source], short_name: Callable[[str], str], aliases: dict[str, list[str]], said: str = "", asked: str = "",
) -> list[str]:
    """Corrections only the model can make, for one rewrite."""
    wave = _wrong_wave(prose, sources)
    bad_2026 = _wrong_2026_label(prose, sources)
    verdict = _missing_verdict(prose, sources)
    found = [e.correction for e in [*_range_errors(prose, sources), *_share_errors(prose, sources, short_name, aliases),
                                    *row_errors(prose, sources, short_name, aliases, said)]]
    layoffs = _missing_layoffs(prose, sources, asked)
    claims = [f'"{sentence.strip()[:160]}": {why}' for sentence, why in _overclaims(prose, sources)]
    return [*([wave] if wave else []),
            *([bad_2026] if bad_2026 else []),
            *([f"The question is about layoffs. Lead with total_reductions_in_force, {layoffs:,}, and say who had the most of those."] if layoffs else []),
            *([f'{"Open with" if verdict[1] else "Add"} this in plain words: "{verdict[0]}"'] if verdict else []),
            *claims[:4],
            *(["Do not say how many people a hidden value covers. Some cover more than 5 and are hidden so another cannot be worked out. "
               'Write "hidden to protect small groups".'] if _sizes_hidden_cells(prose, sources, asked) else []),
            *(["No data was queried, only definitions and advice. Drop the statements about what the data or records show, or query the data first."]
              if _unbacked_findings(prose, sources) else []),
            *(["Some of the other values are hidden, not zero. Say the rest are zero or hidden."] if _hidden_called_zero(prose, sources) else []),
            *(["A hidden group could be higher or lower. Say 'of the groups shown'."] if _ranks_past_hidden(prose, sources) else []),
            *([skipped] if (skipped := _skipped_in_ranking(prose, sources, short_name, aliases, asked)) else []),
            *list(dict.fromkeys(found))[:5]]


_ASKS_RANKING = re.compile(r"\b(?:most|highest|largest|biggest|top|greatest|worst|lowest|fewest|smallest|least|fastest|steepest)\b", re.IGNORECASE)


def _skipped_in_ranking(
    prose: str, sources: list[Source], short_name: Callable[[str], str], aliases: dict[str, list[str]], asked: str,
) -> str | None:
    """A bureau left out of the middle of a "who lost the most" list, so the next one reads as if it came next."""
    if not _ASKS_RANKING.search(asked):
        return None
    for source in reversed(sources):
        rows, key = source[2].get("rows") or [], (source[1] or {}).get("sort_by")
        order = [r for r in rows if isinstance(r, dict) and isinstance(r.get(key), (int, float)) and r.get("name")]
        if len(order) < 4 or sorted((r[key] for r in order), reverse=order[0][key] > order[-1][key]) != [r[key] for r in order]:
            continue
        named = set(_Table([source], short_name, aliases).named(prose))
        for rank, row in enumerate(order[:len(named) - 1]):
            if row["name"] not in named and any(r["name"] in named for r in order[rank + 1:]):
                return f"{short_name(row['name'])} is number {rank + 1} on {key} at {row[key]:,} and is missing from the list. Add it, or drop the ones after it."
    return None


def count_errors(
    prose: str, sources: list[Source], short_name: Callable[[str], str], aliases: dict[str, list[str]], said: str = "",
) -> int:
    """Figures and claims known to be wrong, to compare a rewrite with the draft it replaces."""
    return (len(_overclaims(prose, sources)) + len(_range_errors(prose, sources)) + len(_share_errors(prose, sources, short_name, aliases))
            + sum(e.certain for e in row_errors(prose, sources, short_name, aliases, said)))


def _swap(prose: str, sentence: str, fixed: str) -> str:
    bullet = re.match(r"\s*(?:[-*\u2022]\s+)?", sentence)[0]
    return prose.replace(sentence, fixed if not fixed or fixed.startswith(bullet) else bullet + fixed)


def settle(
    prose: str, sources: list[Source], short_name: Callable[[str], str], aliases: dict[str, list[str]], said: str = "", asked: str = "",
) -> str:
    """Final repairs, after the model had its chance: put the right figure in, or drop the sentence."""
    for _ in range(12):  # one at a time, because a sentence can hold two wrong figures
        error = next((e for e in [*_range_errors(prose, sources), *_share_errors(prose, sources, short_name, aliases),
                                  *row_errors(prose, sources, short_name, aliases, said)] if e.certain), None)
        if error is None:
            break
        prose = _swap(prose, error.sentence, error.repaired or "")
    for sentence, _why in _overclaims(prose, sources):
        prose = _swap(prose, sentence, "")
    for finding in _unbacked_findings(prose, sources):
        prose = prose.replace(finding, "")
    sized = _sizes_hidden_cells(prose, sources, asked)
    for sentence in sized:
        prose = _swap(prose, sentence, _neutral(sentence) or "")
    if sized and not re.search(r"to protect small groups", prose):
        prose = f"{prose.rstrip()}\n\n{_HIDDEN_NOTE}"
    for sentence in _hidden_called_zero(prose, sources):
        prose = prose.replace(sentence, _REST_ZERO.sub(lambda m: f"{m[1]}{m[2]} or a value hidden to protect small groups", sentence))
    if _ranks_past_hidden(prose, sources):
        prose = f"{prose.rstrip()}\n\n{_ONLY_SHOWN}"
    if any(name == "run_threshold_analysis" for name, _, _ in sources):
        prose = _CHANCE.sub(r"\1 of random shuffles look this uneven", prose)
    verdict = _missing_verdict(prose, sources)
    if not _sentences(prose) and not verdict:
        return "I couldn't verify those figures. Please narrow the question."
    if layoffs := _missing_layoffs(prose, sources, asked):
        prose = f"Layoffs, meaning reductions in force, came to **{layoffs:,}**.\n\n{prose}"
    if verdict:
        prose = f"{verdict[0]}\n\n{prose}" if verdict[1] else f"{prose.rstrip()}\n\n{verdict[0]}"
    if WHO_WILL.search(asked) and not _NOT_PEOPLE.search(prose):
        prose = f"{NOBODY}\n\n{prose}"
    elif _WHO.search(asked) and not _NOT_PEOPLE.search(prose):
        if note := next((r["unit_note"] for r in _model_results(sources) if r.get("unit_note")), None):
            prose = f"{prose.rstrip()}\n\n{note}"
    if "$" not in prose:  # the pay caveat only belongs to an answer that shows pay
        prose = re.sub(r"(?im)^[^\n]*\bOPM (?:salary |pay )?figures cover annualized base[^\n]*$", "", prose)
    prose = re.sub(r"\n[ \t]*[-*\u2022]?[ \t]*(?=\n|$)", "\n", prose)
    prose = fix_rate_base(fix_dates(reconcile(prose, sources), sources), sources)
    return re.sub(r"\n{3,}", "\n\n", prose).strip()


def most_relevant_last(sources: list[Source], prose: str, short_name: Callable[[str], str]) -> list[Source]:
    """Order results so the one whose rows the answer talks about is charted, not merely the last one run."""
    text = _norm(prose)

    def overlap(source: Source) -> float:
        rows = [r for r in source[2].get("rows") or [] if isinstance(r, dict)][:12]
        names = [_norm(short_name(str(next((r[k] for k in _LABEL_KEYS if r.get(k)), "")))) for r in rows]
        return sum(1 for n in names if len(n) > 2 and n in text) / len(names) if names else 0.0

    return [s for _, s in sorted(enumerate(sources), key=lambda item: (overlap(item[1]), item[0]))]


def entity_aliases(bureau_aliases: dict[str, tuple[str, str]]) -> dict[str, list[str]]:
    """Common names people use for a department or bureau code."""
    out = {code: [meta["name"], meta["short_name"]] for code, meta in DEPARTMENTS_META.items()}
    for alias, (code, name) in bureau_aliases.items():
        out.setdefault(code, []).extend([alias, name])
    out.setdefault("HE", []).append("HHS")
    out.setdefault("HS", []).append("DHS")
    return out
