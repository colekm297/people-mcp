"""Deterministic checks on the model's prose before it leaves the server.

The model gets correct tables and still misreads them: a rate from the next row, "the highest" for the
third highest, a headcount change dated from the wrong month. These checks compare the wording with the
turn's own tool results. What can be repaired safely is repaired here. The rest goes back to the model
once with the exact correction, and a sentence that is still wrong after that is dropped.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Iterator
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


# ---------------------------------------------------------------------------
# Numbers against the rows they came from
# ---------------------------------------------------------------------------

_NUMBER = re.compile(r"(?<![\w.,])[-+−–]?\$?(\d(?:[\d,]*\d)?(?:\.\d+)?)(?![\d,]*(?:st|nd|rd|th)\b)\s*(%|x\b|pp\b|[BMK]\b|billion|million|thousand)?", re.IGNORECASE)
_SCALE = {"b": (1e9, 1e3), "billion": (1e9, 1e3), "m": (1e6, 1.0), "million": (1e6, 1.0), "k": (1e3,), "thousand": (1e3,)}
_LABEL_KEYS = ("name", "sub_agency", "department", "major_function", "series_name", "factor_label", "month_label", "label")
_ROW_LISTS = ("rows", "drivers", "contributions", "bins", "top_y_outliers", "top_residual_outliers", "deltas_2022_to_2024",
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
                for name in known:
                    if len(name) > 1:
                        self.names[_norm(name)] = label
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

    def named(self, sentence: str) -> list[str]:
        """Rows named in a sentence, in order. Longest names match first, so Defense is not found inside Defense Logistics Agency."""
        text, found = _norm(sentence), []
        for name in sorted(self.names, key=len, reverse=True):
            pattern = rf"(?<![\w]){re.escape(name)}s?(?![\w])"
            if m := re.search(pattern, text):
                text = re.sub(pattern, lambda hit: " " * len(hit[0]), text)
                found.append((m.start(), self.names[name]))
        return list(dict.fromkeys(label for _, label in sorted(found)))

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
            if keys:
                out[label] = keys
        return out


def _sentences(prose: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+(?=[A-Z*\-•])|\n", prose) if s.strip()]


_PLAIN_KEYS = {
    "headcount": "headcount", "net_change": "headcount change", "net_change_pct": "headcount change rate", "hires": "number of hires",
    "separations": "number of separations", "drp_exits": "number of buyout exits", "core_vol_quits": "number of quits",
    "core_retirements": "number of retirements", "hiring_rate_pct": "hiring rate", "total_sep_rate_pct": "separation rate",
    "core_vol_attrition_pct": "quit rate", "drp_takeup_pct": "buyout rate", "backfill_ratio": "backfill ratio", "pay_median": "median pay",
}


class _Error(NamedTuple):
    sentence: str
    correction: str
    repaired: str | None  # the sentence with the right figure, when that is certain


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
    errors: list[_Error] = []
    for sentence in _sentences(prose):
        everyone = table.named(sentence)
        plain = _norm(sentence)
        cuts = [0, *(m.end() for m in _CLAUSES.finditer(sentence)), len(sentence)]
        found = [m for m in _NUMBER.finditer(sentence) if not _trivial(m)]
        values = [float(m[1].replace(",", "")) for m in found]
        for i, m in enumerate(found):
            shown, unit = m[1], m[2] or ""
            hedged = _HEDGED.search(sentence[:m.start()]) is not None
            left, right = next((a, b) for a, b in zip(cuts, cuts[1:]) if a <= m.start() < b)
            clause = sentence[left:right]
            subjects = table.named(clause) or (everyone if len(cuts) == 2 else [])
            if "respectively" in clause.lower():
                # "Science and Engineering fell 11.7% and 11.2%, respectively": hold each number to its own name.
                here = [x for x in found if left <= x.start() < right]
                if len(here) == len(subjects):
                    subjects = [subjects[here.index(m)]]
            if len(subjects) == 1 and not unit and _LOSS.search(sentence[:m.start(1)]):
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
            if not any(_same(v, shown, unit) for v in known):
                near = hedged and "averag" not in plain and any(
                    abs(abs(v) / scale - values[i]) <= 0.03 * values[i] for v in known for scale in _SCALE.get(unit.lower(), (1.0,)))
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
            if hedged or not subjects or not owners or set(owners) & set(subjects):
                continue
            if any(_same(v, shown, unit) for v in [*table.shared, *_numbers(said)]):
                continue
            if any(o not in subjects and table.hinted(o, clause, short_name) for o in owners) and "respectively" not in clause.lower():
                continue  # the owner is named in a shortened form
            other, keys = next(iter(owners.items()))
            truth = [row[keys[0]] for s in subjects for row in table.rows[s] if isinstance(row.get(keys[0]), (int, float))]
            repaired = None
            if len(subjects) == 1 and len(truth) == 1:
                places = len(shown.split(".")[1]) if "." in shown else 0
                repaired = sentence[:m.start(1)] + f"{abs(truth[0]):,.{places}f}" + sentence[m.end(1):]
            errors.append(_Error(
                sentence,
                f"{m[0].strip()} is {keys[0]} for {short_name(other)}, not for {short_name(subjects[0])}."
                + (f" For {short_name(subjects[0])} it is {truth[0]:,}." if truth else ""), repaired))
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
                    label = _PLAIN_KEYS.get(keys[0])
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

_PREDICTS = re.compile(r"\b(?:strongly|significantly|clearly|reliably)\s+(?:predict|explain|reduc|driv|affect)\w*|\brobust\b|\byes,[^.]{0,120}\bpredict", re.IGNORECASE)


def _unearned_prediction(prose: str, sources: list[Source]) -> str | None:
    """The driver model's own verdict, when the prose claims more than the held-out fit supports."""
    for _, _, result in sources:
        cv = result.get("cv_r_squared")
        if cv is not None and cv < 0.05 and result.get("fit_quality_note") and _PREDICTS.search(prose):
            return str(result["fit_quality_note"])
    return None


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
    verdict = _unearned_prediction(prose, sources)
    found = [e.correction for e in row_errors(prose, sources, short_name, aliases, said)]
    layoffs = _missing_layoffs(prose, sources, asked)
    return [*([wave] if wave else []),
            *([f"The question is about layoffs. Lead with total_reductions_in_force, {layoffs:,}, and say who had the most of those."] if layoffs else []),
            *([f'The answer claims a prediction the model does not make. Open with this verdict in plain words: "{verdict}"'] if verdict else []),
            *list(dict.fromkeys(found))[:5]]


def settle(
    prose: str, sources: list[Source], short_name: Callable[[str], str], aliases: dict[str, list[str]], said: str = "", asked: str = "",
) -> str:
    """Final repairs, after the model had its chance: put the right figure in, or drop the sentence."""
    for error in row_errors(prose, sources, short_name, aliases, said):
        bullet = re.match(r"\s*(?:[-*\u2022]\s+)?", error.sentence)[0]
        fixed = error.repaired or ""
        rest = prose.replace(error.sentence, fixed if not fixed or fixed.startswith(bullet) else bullet + fixed)
        if len(_sentences(rest)) == 0:
            return "I couldn't verify those figures. Please narrow the question."
        prose = rest
    if layoffs := _missing_layoffs(prose, sources, asked):
        prose = f"Layoffs, meaning reductions in force, came to **{layoffs:,}**.\n\n{prose}"
    verdict = _unearned_prediction(prose, sources)
    if verdict:
        prose = f"{verdict}\n\n{prose}"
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
