"""Fresh questions made from the data, with answers worked out from the ledger, to see that a right answer is never refused."""
from __future__ import annotations

import random
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .ask import NICK, STATES, plain
from .codes import AGENCIES
from .count import FIGURES, LAST, Counter, Spec, count, shift
from .words import NOBODY

SAID = {"DOD": "Defense", "HS": "Homeland Security", "TR": "Treasury", "HE": "HHS", "AG": "Agriculture", "CM": "Commerce", "DL": "Labor", "NN": "NASA"}
BUREAUS = {"CM63": "the Census Bureau", "CM54": "NOAA", "CM56": "USPTO", "CM57": "NIST", "TR93": "the IRS", "HE36": "the FDA", "HE38": "NIH", "HE39": "the CDC", "AG11": "the Forest Service", "HSBD": "CBP", "HSBC": "the TSA",
           "HSCB": "FEMA", "HSBB": "ICE", "HSAB": "USCIS", "HSAD": "the Secret Service", "HSAC": "the Coast Guard", "DLSH": "OSHA", "DLLS": "the Bureau of Labor Statistics", "ARCE": "the Army Corps of Engineers", "NN51": "Goddard"}
MONTH = "January February March April May June July August September October November December".split()
name = lambda p: f"{MONTH[int(p[4:]) - 1]} {p[:4]}"  # noqa: E731


@dataclass
class Item:
    question: str
    want: str  # the number that has to be in the answer, as printed
    spec: Spec
    figure: str
    role: str = "enterprise_analyst"
    names: tuple[str, ...] = ()  # one of these has to be named
    also: tuple[str, ...] = ()  # more numbers that have to be somewhere in the answer, its charts or its tables


PAIR = {"headcount": "headcount", "hires": "hiring", "separations": "total exits"}


RANKED = (("lost the most people", "net_change", -1), ("hired the most people", "hires", 1), ("had the most quits", "core_vol_quits", 1), ("had the most deferred resignations", "drp_exits", 1), ("had the most exits", "separations", 1),
          ("had the highest hiring rate", "hiring_rate_pct", 1), ("shrank the fastest", "net_change_pct", -1))


def _first(r: random.Random, counter: Counter) -> Item | None:
    """Which one had the most?"""
    words, figure, way = r.choice(RANKED)
    kind = r.choice(("d", "d", "o", "s", "state"))
    when, dates = _dates(r) if kind in ("d", "o") else ("", Spec())
    spec = Spec(by=kind, base=dates.base, first=dates.first, last=dates.last)
    work, places, behind = FIGURES[figure]
    floor = 50 if places and kind == "o" else 5
    people = count(counter.con(), spec)[0]
    held = {k: work(c) for k, c in people.items() if max(c["now"], c["was"]) >= floor and c["now"] >= 5 and str(k).lower() not in NOBODY and not any(0 < c[b] < 5 for b in behind) and work(c) is not None}
    if len(held) < 2 or kind in ("s", "state") and places:
        return None
    ordered = sorted(held, key=lambda k: -way * held[k])
    if held[ordered[0]] * way <= 0 or round(held[ordered[0]], places) == round(held[ordered[1]], places):
        return None
    value = abs(held[ordered[0]])
    if value < 50 and any(0 < c[b] < 5 for c in people.values() for b in behind):
        return None  # a small group hides its nearest neighbour with it, and that can be the winner
    called = (STATES.get(ordered[0], ""),) if kind == "state" else tuple(counter.labels()["any"].get(f"{kind}:{ordered[0]}", ()))
    return Item(f"Which {dict(d='department', o='bureau', s='occupation', state='state')[kind]} {words}{when}?", "" if places else f"{int(value):,}", spec, figure, names=(ordered[0], *called))


SPLITS = {"age": "age bracket", "lasting": "appointment type", "hours": "work schedule", "degree": "education", "band": "grade", "service": "tenure band", "category": "occupational category"}


def _split(r: random.Random, counter: Counter) -> Item | None:
    """One agency's staff by one trait."""
    trait, kind = r.choice(list(SPLITS)), r.choice(("d", "o"))
    code = r.choice(AGENCIES if kind == "d" else list(BUREAUS))
    spec = Spec(by=trait, **{"agencies" if kind == "d" else "bureaus": (code,)})
    people = count(counter.con(), spec)[0]
    groups = sorted((c["now"] for k, c in people.items() if c["now"] and str(k).lower() not in NOBODY), reverse=True)
    if len(groups) < 2 or any(0 < c["now"] < 5 for c in people.values()):
        return None
    return Item(f"Break down headcount at {(SAID if kind == 'd' else BUREAUS)[code]} by {SPLITS[trait]}", f"{groups[0]:,}", spec, "headcount", also=tuple(f"{n:,}" for n in groups[:6]))


def _without(r: random.Random, counter: Counter) -> Item | None:
    """Everyone but one agency."""
    code, (words, figure) = r.choice(AGENCIES), r.choice((("How many people left", "separations"), ("How many people were hired", "hires"), ("How many people quit", "core_vol_quits")))
    spec = Spec(by="d")
    rest = sum(int(FIGURES[figure][0](c) or 0) for k, c in count(counter.con(), spec)[0].items() if k != code)
    return Item(f"{words}, excluding {SAID[code]}?", f"{rest:,}", spec, figure)


def _wider(r: random.Random, counter: Counter) -> Item | None:
    """Two agencies side by side, one agency by kind of work, one agency month by month, or the one with the most."""
    con, shape = counter.con(), r.randrange(6)
    if shape > 3:
        return _split(r, counter) if shape == 4 else _without(r, counter)
    if shape == 3:
        return _first(r, counter)
    when, dates = _dates(r)
    months = {"base": dates.base, "first": dates.first, "last": dates.last}
    if shape == 0:
        kind, pool, said = ("d", list(AGENCIES), SAID) if r.random() < .6 else ("o", list(BUREAUS), BUREAUS)
        a, b = r.sample(pool, 2)
        spec = Spec(by=kind, **{"agencies" if kind == "d" else "bureaus": (a, b)}, **months)
        figure = r.choice(list(PAIR))
        question = f"Compare {said[a]} and {said[b]} on {PAIR[figure]}{when}"
    elif shape == 1:
        a = r.choice(list(AGENCIES))
        spec, figure = Spec(by="work", agencies=(a,), **months), "headcount"
        question = f"Break down headcount at {SAID[a]} by function{when}"
    else:
        from .count import by_month
        code = r.choice(list(BUREAUS))
        spec, figure = Spec(by="month", bureaus=(code,)), r.choice(("hires", "separations"))
        people = {k[0]: c for k, c in by_month(con, spec).items() if k[0] >= spec.first}
        value = FIGURES[figure][0]
        numbers = [int(value(c) or 0) for c in people.values()]
        if any(0 < n < 5 for n in numbers):
            return None
        return Item(f"Chart monthly hires against total exits at {BUREAUS[code]}", f"{numbers[-1]:,}", spec, figure, also=tuple(f"{n:,}" for n in numbers))
    truth = count(con, spec)[0]
    work, _, behind = FIGURES[figure]
    if len(truth) < 2 or any(0 < c[b] < 5 for c in truth.values() for b in (*behind, "now")):
        return None
    numbers = sorted((int(work(c) or 0) for c in truth.values()), reverse=True)[:12]
    return Item(question, f"{numbers[0]:,}", spec, figure, also=tuple(f"{n:,}" for n in numbers))


def _dates(r: random.Random) -> tuple[str, Spec]:
    kind = r.randrange(7)
    if kind == 0:
        return "", Spec()
    if kind == 1:
        return " in fiscal year 2026", Spec(base="202509", first="202510", last=LAST)
    if kind == 2:
        n = r.choice((3, 6, 12))
        return f" in the past {n} months", Spec(base=shift(LAST, -n), first=shift(LAST, 1 - n), last=LAST)
    if kind == 3:
        y, q = r.choice(((2025, 4), (2026, 1), (2026, 2)))
        a = f"{y}{3 * q - 2:02d}"
        return f" in Q{q} {y}", Spec(base=shift(a, -1), first=a, last=shift(a, 2))
    if kind == 4:
        a = f"2026{r.randint(1, 8):02d}"
        return f" since {name(a)}", Spec(base=shift(a, -1), first=a, last=LAST)
    if kind == 5:
        a = r.choice(("202510", "202511", "202601", "202603"))
        b = shift(a, r.randint(2, 5))
        return f" from {name(a)} to {name(b)}", Spec(base=shift(a, -1), first=a, last=b)
    a = shift("202510", r.randint(0, 10))
    return f" in {name(a)}", Spec(base=shift(a, -1), first=a, last=a)


ASK: tuple[tuple[str, str], ...] = (("How many people work at {a}?", "headcount"), ("How many people did {a} hire{w}?", "hires"), ("How many people left {a}{w}?", "separations"), ("How many people quit {a}{w}?", "core_vol_quits"),
                                   ("How many people took deferred resignation at {a}{w}?", "drp_exits"), ("How many people retired from {a}{w}?", "core_retirements"), ("How many people were laid off at {a}{w}?", "reductions_in_force"),
                                   ("how many hires did {a} make{w}", "hires"), ("How many employees does {a} have?", "headcount"), ("How many exits did {a} have{w}?", "separations"))


def make(counter: Counter, n: int, seed: int | None = None) -> list[Item]:
    """Random agency, dates and measure. Nothing here is a fixed list, so the app can't have been tuned to it."""
    r, con, out = random.Random(seed), counter.con(), []
    while len(out) < n:
        if r.random() < .25:
            if item := _wider(r, counter):
                out.append(item)
            continue
        words, figure = r.choice(ASK)
        kind, code = ("d", r.choice(AGENCIES)) if r.random() < .4 else ("o", r.choice(list(BUREAUS)))
        when, dates = _dates(r) if "{w}" in words else ("", Spec())
        who = {"agencies": (code,)} if kind == "d" else {"bureaus": (code,)}
        spec = Spec(by=kind, base=dates.base, first=dates.first, last=dates.last, **who)
        people = count(con, spec)[0].get(code)
        if not people:
            continue
        work, _, behind = FIGURES[figure]
        value = int(work(people) or 0)
        hidden = any(0 < people[b] < 5 for b in behind)
        role = "enterprise_analyst"
        if code in ("CM63", "CM54") and r.random() < .5:
            role = {"CM63": "census_hrbp", "CM54": "noaa_manager"}[code]
        question = words.format(a=SAID[code] if kind == "d" else BUREAUS[code], w=when)
        out.append(Item(question, "hidden" if hidden else f"{value:,}", spec, figure, role))
    return out


def _drawn(node: Any) -> list[float]:
    if isinstance(node, dict):
        return [x for v in node.values() for x in _drawn(v)]
    if isinstance(node, list):
        return [x for v in node for x in _drawn(v)]
    return [node] if isinstance(node, int) and not isinstance(node, bool) else []


def holds(item: Item, answer: str, visuals: list[dict[str, Any]] | None = None) -> bool:
    """Whether the number that was wanted is in what was said."""
    text = answer.replace("*", "")
    if item.names and not any(plain(n) in plain(text) or NICK.get(w) and NICK[w][1] == item.names[0] for n in item.names[1:] for w in (*(x for x in NICK if NICK[x][1] == item.names[0] and re.search(rf"\b{re.escape(x)}\b", text, re.I)), "")):
        return False
    if item.names and not item.want:
        return True
    if item.also:
        held = {f"{int(x):,}" for x in _drawn(visuals or [])}
        return all(w in held or re.search(rf"(?<![\d,.]){re.escape(w)}(?![\d,]*\d)", text) for w in item.also)
    return "hidden" in text if item.want == "hidden" else bool(re.search(rf"(?<![\d,.]){re.escape(item.want)}(?![\d,]*\d)", text))


@dataclass
class Score:
    asked: int = 0
    right: int = 0
    refused: int = 0
    false_alarms: list[str] = None  # type: ignore[assignment]
    wrong: list[str] = None  # type: ignore[assignment]
    ms: list[float] = None  # type: ignore[assignment]


def run(ask: Callable[[str, str], dict[str, Any]], bare: Callable[[str, str], dict[str, Any]] | None, items: list[Item]) -> Score:
    """Ask each one. A refusal counts as a false alarm when the answer behind it held the right number all along."""
    s = Score(false_alarms=[], wrong=[], ms=[])
    for item in items:
        got = ask(item.question, item.role)
        s.asked += 1
        check = (got.get("provenance") or {}).get("double_check") or {}
        if check.get("ms"):
            s.ms.append(check["ms"])
        text = str(got.get("answer_markdown") or got)
        if check.get("status") == "failed":
            s.refused += 1
            behind = bare(item.question, item.role) if bare else {}
            if holds(item, str(behind.get("answer_markdown")), behind.get("visuals")):
                s.false_alarms.append(f"{item.question} -> {text[:140]}")
            else:
                s.wrong.append(f"refused, and the app really was wrong: {item.question} (wanted {item.want}) -> {text[:140]}")
        elif holds(item, text, got.get("visuals")):
            s.right += 1
        else:
            s.wrong.append(f"{item.question} (wanted {item.want}) -> {text[:160]}")
    return s
