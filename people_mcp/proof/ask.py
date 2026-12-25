"""What a question asks for, read on its own. It never sees the query that was run until the two are compared."""
from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from .count import FIRST, LAST, Spec, shift

# What people call things. Written out here again on purpose: the app's own list of nicknames is one of the things being checked.
NICK: dict[str, tuple[str, str]] = {
    **dict.fromkeys(("defense", "dod", "pentagon", "department of war", "defense department"), ("d", "DOD")), **dict.fromkeys(("homeland security", "homeland", "dhs"), ("d", "HS")),
    **dict.fromkeys(("treasury", "treasury department"), ("d", "TR")), **dict.fromkeys(("hhs", "health and human services", "health & human services"), ("d", "HE")),
    **dict.fromkeys(("agriculture", "usda", "agriculture department"), ("d", "AG")), **dict.fromkeys(("commerce", "commerce department"), ("d", "CM")), **dict.fromkeys(("labor", "dol", "labor department"), ("d", "DL")),
    **dict.fromkeys(("nasa", "space agency", "national aeronautics and space administration"), ("d", "NN")),
    "army": ("a", "AR"), "navy": ("a", "NV"), "air force": ("a", "AF"),
    **dict.fromkeys(("census", "census bureau"), ("o", "CM63")), **dict.fromkeys(("noaa",), ("o", "CM54")), **dict.fromkeys(("uspto", "patent office", "patent and trademark office"), ("o", "CM56")), "nist": ("o", "CM57"),
    **dict.fromkeys(("irs", "internal revenue service"), ("o", "TR93")), "fda": ("o", "HE36"), "nih": ("o", "HE38"), "cdc": ("o", "HE39"), "cms": ("o", "HE70"), "forest service": ("o", "AG11"),
    "cbp": ("o", "HSBD"), "tsa": ("o", "HSBC"), "fema": ("o", "HSCB"), "ice": ("o", "HSBB"), "cisa": ("o", "HSCA"), "uscis": ("o", "HSAB"), "secret service": ("o", "HSAD"), "coast guard": ("o", "HSAC"),
    "mint": ("o", "TRAD"), "osha": ("o", "DLSH"), "msha": ("o", "DLMS"), "bls": ("o", "DLLS"), "space force": ("o", "AF4G"), "corps of engineers": ("o", "ARCE"), "army corps of engineers": ("o", "ARCE"),
    "goddard": ("o", "NN51"), "langley": ("o", "NN23"), "stennis": ("o", "NN64"), "johnson space center": ("o", "NN72"), "kennedy space center": ("o", "NN76"), "marshall space flight center": ("o", "NN62"),
    "glenn research center": ("o", "NN22"), "ames research center": ("o", "NN21"), "armstrong flight research center": ("o", "NN24"), "nasa headquarters": ("o", "NN10"),
}
STATES = (lambda t: dict(zip(t[::2], (n.replace("_", " ") for n in t[1::2]))))((
    "AL Alabama AK Alaska AZ Arizona AR Arkansas CA California CO Colorado CT Connecticut DE Delaware DC District_of_Columbia FL Florida GA Georgia HI Hawaii ID Idaho IL Illinois IN Indiana IA Iowa KS Kansas KY Kentucky LA Louisiana "
    "ME Maine MD Maryland MA Massachusetts MI Michigan MN Minnesota MS Mississippi MO Missouri MT Montana NE Nebraska NV Nevada NH New_Hampshire NJ New_Jersey NM New_Mexico NY New_York NC North_Carolina ND North_Dakota OH Ohio OK Oklahoma "
    "OR Oregon PA Pennsylvania PR Puerto_Rico RI Rhode_Island SC South_Carolina SD South_Dakota TN Tennessee TX Texas UT Utah VT Vermont VA Virginia WA Washington WV West_Virginia WI Wisconsin WY Wyoming GU Guam").split())
_CASED = {"ice": "ICE", "cms": "CMS"}  # words on their own unless they are in capitals
_NOISE = re.compile(r"^(?:the )?(?:department of the |department of |united states |u\.?s\.? |us )")
_DASH = re.compile(r"[^a-z0-9&]+")


@lru_cache(50_000)
def plain(name: str) -> str:
    text = _DASH.sub(" ", (name or "").lower().replace("&", " and ").replace("'", "")).strip()
    text = re.sub(r"\bu s\b", "us", text)
    while (cut := _NOISE.sub("", text)) != text:
        text = cut
    return re.sub(r"\s+", " ", text)


@lru_cache(200_000)
def fits(label: str, official: str, kind: str, code: str) -> bool:
    """Whether a label on a chart or in a sentence can only mean this agency. Shortened is fine, someone else's name is not."""
    said, real = plain(label), plain(official)
    if NICK.get(label.strip().lower(), NICK.get(said)) == (kind, code) or said == real:
        return True
    if (other := NICK.get(label.strip().lower(), NICK.get(said))) and other != (kind, code):
        return False
    words, whole = said.split(), real.split()
    it = iter(whole)
    return bool(words) and len(said) > 2 and all(w in it for w in words)  # its words, in order, with some left out


@dataclass(frozen=True)
class Name:
    start: int
    end: int
    kind: str  # d, a or o, or ? for a name several offices share
    code: str
    text: str


@dataclass
class Asked:
    named: list[Name] = field(default_factory=list)
    kept_out: list[Name] = field(default_factory=list)
    dates: tuple[str, str] | None = None  # first and last month of hires and exits
    month: str = ""  # one month on its own
    beyond: str = ""  # a date this data doesn't reach
    measures: set[str] = field(default_factory=set)
    groups: set[str] = field(default_factory=set)
    work: set[str] = field(default_factory=set)
    floor: tuple[str, int] | None = None
    no_transfers: bool = False  # "not counting transfers"
    with_deferred: bool = False  # "retired, including deferred resignations"
    trait: str = ""  # a trait it asks for outright, such as full-time, as a ledger column
    elsewhere: str = ""  # an agency this data doesn't hold
    moving: bool = False  # asks how much something grew or shrank
    rank: tuple[str, tuple[str, ...]] | None = None  # "most" or "least", and the figures that would each be a fair way to rank it


# Agencies people ask about that this data doesn't hold. In capitals where the letters are also a word.
ELSEWHERE = {name: re.compile(words) for name, words in {
    "Veterans Affairs": r"\bVA\b(?! (?:hiring|state))|(?i:\bveterans affairs\b|\bveterans health administration\b)", "the State Department": r"\bState Department\b|(?i:\bdepartment of state\b)", "Justice": r"\bDOJ\b|\bFBI\b|\bBOP\b|\bDEA\b|\bATF\b|(?i:\b(?:department of justice|justice department|bureau of prisons)\b)",
    "Interior": r"\bDOI\b|(?i:\b(?:department of the interior|interior department|national park service|park service)\b)", "Energy": r"\bDOE\b|(?i:\b(?:department of energy|energy department)\b)", "Transportation": r"\bFAA\b|(?i:\b(?:department of transportation|transportation department)\b)",
    "Education": r"(?i:\b(?:department of education|education department)\b)", "Housing and Urban Development": r"\bHUD\b", "the EPA": r"\bEPA\b|(?i:\benvironmental protection agency\b)", "Social Security": r"\bSSA\b|(?i:\bsocial security administration\b)",
    "GSA": r"\bGSA\b|(?i:\bgeneral services administration\b)", "OPM": r"(?i:\b(?:work|works|working|left|people|staff|employees|hired|headcount) (?:at|in|by|for)? ?OPM\b)", "USAID": r"\bUSAID\b", "the Small Business Administration": r"\bSBA\b|(?i:\bsmall business administration\b)", "the Postal Service": r"\bUSPS\b|(?i:\bpostal service\b(?! agency))",
}.items()}


def _loose(form: str) -> str:
    """A name as people and OPM write it: commas, brackets, dashes, "&" for "and", and an apostrophe or none."""
    word = lambda w: "(?:and|&)" if w == "and" else re.escape(w[:-1]) + "'?s'?" if w.endswith("s") and len(w) > 2 else re.escape(w)  # noqa: E731
    return r"[^a-z0-9&]{1,8}".join(map(word, form.split()))


class Reader:
    def __init__(self, labels: dict[str, dict[str, Any]]) -> None:
        self.labels = labels
        forms: dict[str, set[tuple[str, str]]] = {}
        for key, names in labels["any"].items():
            kind, code = key.split(":", 1)
            if kind in "dao":
                for name in names:
                    forms.setdefault(plain(name), set()).add((kind, code))
        # "Office of the Inspector General" is in eight departments. It is still a name, so a number after it isn't the last agency's.
        self.forms = {f: next(iter(c)) if len(c) == 1 else ("?", "") for f, c in forms.items() if len(f.split()) > 1 and f not in NICK}
        everything = sorted([*NICK, *self.forms], key=len, reverse=True)
        self._pattern = re.compile(r"(?<![a-z0-9])(?:" + "|".join(map(_loose, everything)) + r")(?![a-z0-9])")

    def names(self, text: str, *, shared: bool = False) -> list[Name]:
        low, out = text.lower().replace("’", "'").replace("u.s.", "    "), []
        low += " " * (len(text) - len(low))
        for m in self._pattern.finditer(low):
            said = m[0] if m[0] in NICK else plain(m[0])
            found = NICK.get(said) or self.forms.get(said) or NICK.get(re.sub(r"[\s\-]+", " ", m[0]))
            if not found or (found[0] == "?" and not shared) or (said in _CASED and text[m.start():m.end()] != _CASED[said]):
                continue
            if found == ("d", "NN") and re.search(r"\b(?:departments|agencies)(?: and| plus|,)(?: the)? $", low[:m.start()]):
                continue  # "across the seven departments and NASA" is everyone, not NASA
            if said in ("labor", "commerce", "agriculture", "defense") and re.match(r"\s+(?:market|force|cost|union|relations|contract)", low[m.end():]):
                continue
            out.append(Name(m.start(), m.end(), *found, text[m.start():m.end()]))
        return out

    def read(self, question: str) -> Asked:
        q = Asked()
        low = question.lower().replace("’", "'")
        names = self.names(question)
        for m in _OUT.finditer(low):
            stop = _OUT_END.search(low, m.end())
            end = stop.start() if stop else len(low)
            q.kept_out += [n for n in names if m.end() <= n.start < end and (n.start - m.end() < 30 or q.kept_out)]
        q.named = [n for n in names if n not in q.kept_out]
        q.moving = bool(re.search(r"\b(?:lost|lose|losing|shr[aiu]nk\w*|gr[eo]w\w*|change[ds]?|dropp?\w*|fell|gain\w*)\b", low))
        _when(low, q)
        for kind, words in MEASURES:
            if words.search(low):
                q.measures.add(kind)
        if q.measures & (EXITS | {"hired"}) and not re.search(r"\bheadcount|\bworkforce|\bsize|\bgr[eo]w|\bshr[aiu]nk", low):
            q.measures.discard("headcount")  # "how many people quit" counts quits
        if "deferred" in q.measures and not re.search(r"\bquit|\bother resign|\bregular", low):
            q.measures.discard("quit")
        q.with_deferred = bool(q.measures & {"retired", "quit"}) and bool(re.search(r"\b(?:including|counting|with|plus|along with)\b[^.?]{0,20}\b(?:deferred|drp|buyouts?)", low))
        q.no_transfers = "left" in q.measures and bool(re.search(r"\b(?:not counting|excluding|exclude|without|except(?: for)?|other than|besides|not including|leaving out)\b[^.?]{0,20}\btransfers?\b", low))
        if q.with_deferred:
            q.measures.discard("deferred")  # "retired, including deferred resignations" is a question about retiring
        for by, words in GROUPS:
            if words.search(low):
                q.groups.add(by)
        bare = low
        for n in names:  # "Homeland Security" is an agency, not a kind of work
            bare = bare[:n.start] + " " * (n.end - n.start) + bare[n.end:]
        for work, words in WORKISH.items():
            if work.lower() in low or work.lower().replace("&", "and") in low or words.search(bare):
                q.work.add(work)
        if "survey" in q.measures and not q.measures & (EXITS | {"hired"}):  # the survey has years of its own
            q.groups.discard("month")
            q.dates, q.month, q.beyond = None, "", ""
        q.rank = _rank(low, bare, q)
        q.trait = next((t for t, (_, outright, _) in TRAITS.items() if outright and outright.search(low)), "")
        q.elsewhere = next((name for name, words in ELSEWHERE.items() if words.search(question)), "")
        if m := _FLOOR.search(low):
            n = int(float(m["n"].replace(",", "")) * (1000 if m["k"] else 1))
            q.floor = ("over" if re.match(r"more|over|above|at least|bigger|larger", m["how"]) else "under", n)
        return q


_TOP = re.compile(r"\b(?:the most|most (?:people|staff|employees|workers|hires|exits|quits|layoffs|retirements|departures)|highest|largest|biggest|greatest|fastest|steepest)\b")
_BOTTOM = re.compile(r"\b(?:the least|fewest|lowest|smallest|slowest)\b")
_WHICH = re.compile(r"\b(?:which|what|what's|who|name)\b(?: \w+){0,4}? (?:departments?|agenc(?:y|ies)|bureaus?|sub-?agenc\w+|components?|centers?|offices?|states?|occupations?|job series|functions?|kinds? of work)\b")
_RANKS = {"hired": ("hires", "hiring_rate_pct"), "quit": ("core_vol_quits", "core_vol_attrition_pct"), "deferred": ("drp_exits", "drp_takeup_pct"), "retired": ("core_retirements", "core_retirement_pct"),
          "laid_off": ("reductions_in_force", "involuntary_rif", "involuntary_rif_pct"), "let_go": ("involuntary_rif", "involuntary_rif_pct", "reductions_in_force"), "left": ("separations", "total_sep_rate_pct"), "headcount": ("headcount",)}


def _rank(low: str, bare: str, q: Asked) -> tuple[str, tuple[str, ...]] | None:
    """"Which department lost the most people?" has one answer, and it is a name."""
    top, bottom = _TOP.search(bare), _BOTTOM.search(bare)
    if bool(top) == bool(bottom) or not _WHICH.search(low) or re.search(r"\bof the (?:\w+ )?(?:largest|biggest|smallest)\b|\b(?:largest|biggest|smallest) (?:\d+ )?(?:departments|agencies|bureaus|states|functions|occupations) (?!are\b|by\b|in\b)\w", low):
        return None
    if q.measures & {"pay", "survey", "ai", "model"} or re.search(r"\b(?:versus|vs|compared?|and (?:which|what|how)|backfill|span|managers?|supervis\w+|stem|senior\w*|pathways?|early[- ]career|month|engineers?|veterans?|risk|eligible|experienced|recent|ratio)\b", low):
        return None
    asked = q.measures - {"headcount"}
    if len(asked) > 1 and asked != {"left", "quit"}:
        return None
    figures = [f for k in asked for f in _RANKS.get(k, ())]
    if re.search(r"\b(?:attrition|turnover)\b", low):
        figures += ["core_vol_attrition_pct", "core_vol_quits"]
    way = "most" if top else "least"
    if re.search(r"\b(?:los(?:t|e|es|ing|s|ses)|shr[aiu]nk\w*|fell|dropp\w*|cut)\b", low):
        return None if way == "least" else ("fell", ("net_change", "net_change_pct", *(figures or ("separations", "total_sep_rate_pct"))))
    if re.search(r"\b(?:gr[eo]w\w*|gain\w*|added)\b", low) and not figures:
        return None if way == "least" else ("most", ("net_change", "net_change_pct"))
    return (way, tuple(figures or ("headcount",))) if figures or "headcount" in q.measures or re.search(r"\b(?:largest|biggest|smallest|people)\b", low) else None


_OUT = re.compile(r"\b(?:excluding|exclude|except(?: for)?|other than|besides|apart from|without|not counting|not including|leaving out|leave out|outside(?: of)?|minus|but not|aside from|ignoring)\b(?: the)?")
_OUT_END = re.compile(r"[?.;]|\b(?:how|what|which|who|did|does|do|was|were|is|are|have|has|show|compare|since|from|in 20)\b")
_FLOOR = re.compile(r"(?P<how>more than|over|above|at least|bigger than|larger than|fewer than|less than|under|below|smaller than)\s+(?P<n>\d[\d,]*(?:\.\d+)?)\s*(?P<k>k|thousand)?\s+(?:people|employees|staff|workers)")
MEASURES: tuple[tuple[str, re.Pattern[str]], ...] = tuple((k, re.compile(p)) for k, p in (
    ("hired", r"\b(?:hir(?:e|es|ed|ing)|accessions?|new staff|recruit\w*|joined)\b"),
    ("deferred", r"\b(?:deferred[- ]resign\w*|drp|buyouts?|fork in the road)\b"),
    ("quit", r"\b(?:quits?|quitting|resign(?:ed|ations?|ing)?|voluntary (?:attrition|turnover|exits?|departures))\b"),
    ("retired", r"\bretir(?:ed|ements?|ing|ees)\b(?![- ](?:risk|eligib|cliff|age|exposure|wave))"),
    ("laid_off", r"\b(?:laid off|lay-?offs?|rifs?|reductions? in force)\b"), ("let_go", r"\b(?:fired|firings?|terminat\w+|involuntar\w+)\b"),
    ("left", r"\b(?:left|leave|leaving|exits?|exited|separations?|departures?|departed|attrition|turnover|losses)\b"),
    ("pay", r"\b(?:pay|paid|salar\w+|earn\w*|payroll|compensation|wages?)\b"), ("survey", r"\b(?:engagement|morale|fevs|survey|satisfaction|trust|workload|burnout)\b"),
    ("ai", r"\b(?:ai|automat\w+|o\*net|skills?)\b"), ("model", r"\b(?:predict\w*|factor model|correlat\w+|regression|tipping point|threshold|diagnos\w+)\b"),
    ("headcount", r"\b(?:headcount|how many (?:people|employees|workers|staff)|workforce|staff(?:ing)?(?: size| levels?)?|shr[aiu]nk\w*|gr[eo]w\w*|size|employees|work (?:at|for|in))\b"),
))
GROUPS: tuple[tuple[str, re.Pattern[str]], ...] = tuple((k, re.compile(p)) for k, p in (
    ("work", r"\b(?:by|across|per|each|for each|which|what|every) (?:the )?(?:\d+ |major |job |all |twelve )*(?:functions?|kinds? of work|job famil(?:y|ies))\b"),
    ("o", r"\b(?:by|across|per|each|for each|which|what|every|top \d+|\d+) (?:the )?(?:\d+ |federal |largest |biggest |all )*(?:bureaus?|sub-?agenc(?:y|ies)|components)\b"),
    ("d", r"\b(?:by|across|per|each|for each|which|every) (?:the )?(?:\d+ |federal |cabinet |all )*(?:departments?)\b"),
    ("month", r"\b(?:monthly|by month|each month|per month|month[- ]by[- ]month|month over month|trend(?:s|line)?|over time)\b"),
    ("state", r"\b(?:by|across|per|each|which) (?:the )?(?:duty )?states?\b"), ("s", r"\b(?:by|across|per|each|which|what) (?:the )?(?:occupations?|job series|job titles?|jobs)\b"),
    ("band", r"\bby (?:pay |gs )?(?:grade|seniority|grade band)s?\b"), ("service", r"\bby (?:tenure|years of service|length of service)\b"), ("age", r"\bby age\b"), ("degree", r"\bby (?:education|degree)\b"),
    ("lasting", r"\bby (?:type of )?appointment\b"), ("hours", r"\bby work schedule\b"), ("category", r"\bby occupational category\b"),
))
_MONTHS = {m: i for i, names in enumerate(("january jan", "february feb", "march mar", "april apr", "may", "june jun", "july jul", "august aug", "september sept sep", "october oct", "november nov", "december dec"), 1) for m in names.split()}
_MON = "(" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\.?"
_FULL = re.compile(rf"\b{_MON}(?: of)?,? (20\d\d)\b")
_HALF = re.compile(rf"\b{_MON} (to|through|and|until|-|–) {_MON},? (20\d\d)\b")
_COUNTS = {w: i for i, w in enumerate("one two three four five six seven eight nine ten eleven twelve thirteen".split(), 1)}


def _when(low: str, q: Asked) -> None:
    """The dates in a question. Fiscal years start in October, calendar years in January, and the two are never mixed up here."""
    month = lambda m: f"{m[2]}{_MONTHS[m[1]]:02d}"  # noqa: E731
    low = _HALF.sub(lambda m: f"{m[1]} {m[4]} {m[2]} {m[3]} {m[4]}", low)  # "between January and June 2026" means both in 2026
    found = [(m.start(), m.end(), month(m)) for m in _FULL.finditer(low)]
    if m := re.search(r"\b(?:fiscal(?: year)?|fy) ?'?(20)?(\d\d)\b(?: ?q([1-4]))?", low) or re.search(r"\bq([1-4]) (?:of )?(?:fiscal(?: year)?|fy) ?'?(20)?(\d\d)\b", low):
        g = m.groups()
        year, quarter = (int("20" + g[1]), g[2]) if m.re.pattern.startswith(r"\b(?:fiscal") else (int("20" + g[2]), g[0])
        first = f"{year - 1}10" if not quarter else shift(f"{year - 1}10", 3 * (int(quarter) - 1))
        q.dates = (first, shift(first, 2 if quarter else 11))
    elif m := re.search(r"\bq([1-4])(?: of)? ?'?(20\d\d|\d\d)\b|\b(20\d\d) ?q([1-4])\b", low):
        year, quarter = (m[3], m[4]) if m[3] else ("20" + m[2][-2:], m[1])
        first = f"{year}{3 * int(quarter) - 2:02d}"
        q.dates = (first, shift(first, 2))
    elif len(found) > 1 and re.search(r"\b(?:from|between)\b|\bto\b|\bthrough\b|[-–]", low[max(0, found[0][0] - 12):found[1][0]]):
        q.dates = (found[0][2], found[1][2])
    elif found and re.search(r"\b(?:since|after|from)\s+(?:the end of\s+)?$", low[:found[0][0]]):
        q.dates = (found[0][2], LAST)
    elif len(found) == 1:
        q.month = found[0][2]
    elif m := re.search(r"\b(?:past|last|previous|trailing|latest) (\d+|" + "|".join(_COUNTS) + r") months?\b", low):
        n = int(m[1]) if m[1].isdigit() else _COUNTS[m[1]]
        q.dates = (shift(LAST, 1 - n), LAST)
    elif re.search(r"\b(?:past|last|previous|over the) year\b|\byear over year\b", low):
        q.dates = (shift(LAST, -11), LAST)
    elif re.search(r"\b(?:past|last|latest|most recent) month\b|\bmonth over month\b", low):
        q.dates = (LAST, LAST)
    elif re.search(r"\b(?:past|last) quarter\b", low):
        q.dates = (shift(LAST, -2), LAST)
    elif m := re.search(r"\b(?:in|during|for|throughout|calendar year|so far in) (20\d\d)\b(?!\s*(?:[-–/]|to|through|and)\s*20)", low):
        q.dates = (f"{m[1]}01", min(f"{m[1]}12", LAST))
    elif re.search(r"\bthis year\b|\byear to date\b", low):
        q.dates = (f"{LAST[:4]}01", LAST)
    elif m := re.search(r"\bsince (20\d\d)\b", low):
        q.dates = (f"{m[1]}01", LAST)
    earliest = min([d for d in ((q.dates or ("",))[0], q.month) if d], default="")
    if earliest and earliest < FIRST or (q.month or (q.dates or ("", ""))[1]) > LAST:
        q.beyond = earliest if earliest and earliest < FIRST else (q.month or q.dates[1])


WORKISH = {w: re.compile(p) for w, p in {
    "Healthcare & Clinical": r"\b(?:health ?care|clinical|medical|nurs\w+|doctors?|physicians?|pharmac\w+)\b", "Science & Research": r"\b(?:scien\w+|research\w*|biolog\w+|chemists?)\b",
    "Engineering & Architecture": r"\b(?:engineer\w*|architect\w*)\b", "Data, Math & Information Technology": r"\b(?:data scien\w+|data analysts?|data (?:&|and|,) ?math\w*|information technology|it (?:staff|roles|workforce|workers|specialists|jobs)|tech|software|cyber\w*|mathemati\w+|statistician\w*)\b",
    "Legal, Regulatory & Compliance": r"\b(?:legal|lawyers?|attorneys?|regulatory|compliance)\b", "Safety, Security & Law Enforcement": r"\b(?:law enforcement|security|safety|police|guards?|fire(?:fighters?)?)\b",
    "Finance, Accounting & Economics": r"\b(?:financ\w+|account\w+|budget\w*|econom\w+|auditors?)\b", "General Operations & Administration": r"\b(?:operations|admin\w*)\b", "Human Resources & Talent": r"\b(?:human resources|hr|talent)\b",
    "Supply Chain, Logistics & Transportation": r"\b(?:supply chain|logistics|transportation)\b", "Communications, Education & Public Affairs": r"\b(?:communications|teachers?|public affairs|education (?:staff|jobs|workers|roles))\b",
    "Facilities, Maintenance & Skilled Trades": r"\b(?:facilities|maintenance|trades?)\b"}.items()}
# A trait a query can pick people by. First: words that would make sense of picking by it. Second: words that ask for it outright.
_ON = lambda *words: tuple(re.compile(w) if w else None for w in words)  # noqa: E731
TRAITS: dict[str, tuple[re.Pattern[str], re.Pattern[str] | None, str]] = {k: (*_ON(a, b), said) for k, (a, b, said) in {
    "hours": (r"full[- ]time|part[- ]time|season|intermittent|schedule|hours", r"\b(?:full|part)[- ]time\b", "full-time or part-time staff"),
    "lasting": (r"permanent|tempor|\btemps?\b|\bterm\b|appointment|career", r"\b(?:permanent|temporary) (?:staff|employees|workers|people|jobs|appointments|positions)\b", "permanent or temporary staff"),
    "member": (r"union|bargain", r"\bunion(?:ized| members?)?\b|\bbargaining unit", "union staff"),
    "degree": (r"degree|ph\.?d|doctora|master|bachelor|college|educat|diploma|graduate", r"\b(?:ph\.?ds?|doctorates?|master'?s|bachelor'?s)\b|\bcollege degrees?\b", "a degree"),
    "age": (r"\bage[ds]?\b|\bold(?:er|est)?\b|\byoung\w*|\b(?:under|over) \d\d\b|twenties|thirties|retire", r"\b(?:under|over) (?:the age of )?[2-7]\d\b(?![\d,]| (?:people|employees|staff|percent|years of service|workers))|\byears old\b", "an age"),
    "service": (r"tenure|service|experience|\bnew\w*|\blong\w*|years", r"\byears of service\b", "years of service"),
    "near": (r"retir|eligib|\bold", None, ""), "role": (r"manag|supervis|leader|executive|\bboss|individual contributor|\bses\b", r"\bhow many (?:managers|supervisors|executives)\b", "managers"),
    "band": (r"\bgs\b|\bgs[- ]?\d|grade|senior|junior|executive|\bses\b|career|entry|level|wage", r"\bgs[- ]?\d+\b", "a grade"), "grade": (r"\bgs\b|\bgs[- ]?\d|grade|senior|junior|level", None, ""),
    "pay_plan_code": (r"collar|trade|\bgs\b|\bgs[- ]?\d|general schedule|\bses\b|pay plan|wage|executive|grade", None, ""), "stem": (r"stem\b|engineer|scien|tech|math|health", r"\bstem\b", "STEM staff"),
    "category": (r"collar|clerical|professional|administrative|technical|trade", r"\b(?:blue|white)[- ]collar\b", "blue-collar or white-collar staff"), "veteran_indicator": (r"veteran", r"\bveterans?\b(?! (?:affairs|health))", "veterans"),
    "state": (r"\bstates?\b|\blive|\blocat|\bwhere\b|\bwashington\b|\bdc\b|\bd\.c\.|" + "|".join(rf"\b{s.lower()}\b" for s in STATES.values()), "|".join(rf"\b{s.lower()}\b" for s in STATES.values() if s != "Washington"), "one state"),
    "place": (r"area|metro|\bcity\b|cities|where|locat|region|based|washington|\bin [a-z]+", None, ""),
}.items()}
_KIND = {"retired": lambda how, flag: how == "retired", "quit": lambda how, flag: how == "quit", "deferred": lambda how, flag: flag, "laid_off": lambda how, flag: how == "laid off", "let_go": lambda how, flag: how in ("laid off", "let go")}


def wrong_people(question: str, q: Asked, kinds: list[set[tuple[str, bool]]], only: set[str], uses: set[str]) -> list[str]:
    """Whether a custom query counted the kind of exit, hire or person the question is about."""
    low, out = question.lower(), []
    for trait in sorted(only):
        if trait in TRAITS and not TRAITS[trait][0].search(low):
            out.append(f"the query only counts some people by {trait.replace('_', ' ')}, which the question never asked for")
    asked = q.measures & set(_KIND)
    if kinds and q.with_deferred and any(how in ("quit", "retired") for k in kinds for how, _ in k) and not any(flag for k in kinds for _, flag in k):
        out.append("the question asks for deferred resignations to be counted in, and the query leaves them out")
    if kinds and asked and all(how in ("quit", "retired", "laid off", "let go", "transferred", "other") for k in kinds for how, _ in k):
        together = len(asked) > 1 and re.search(r"\b(?:and|or|plus|both|combined)\b", low)
        fits_one = any(k and (any(all(_KIND[m](*x) for x in k) for m in asked) or together and all(any(_KIND[m](*x) for m in asked) for x in k)) for k in kinds)
        if not fits_one:
            out.append(f"the question is about people who {WHO_LEFT[sorted(asked)[0]]}, and the query counts other kinds of exit with them")
    elif "kind" in only and kinds and not asked:
        if "left" in q.measures and not _OUT.search(low) and not any({("quit", False), ("retired", False)} <= k for k in kinds):
            out.append("the question is about everyone who left, and the query only counts some kinds of exit")
        if "hired" in q.measures and "left" not in q.measures and not re.search(r"competitive|excepted|executive|\bses\b|pathways|intern|student|transfer|graduate|early", low):
            out.append("the question is about everyone hired, and the query only counts some kinds of hire")
    return out


WHO_LEFT = {"retired": "retired", "quit": "quit", "deferred": "took deferred resignation", "laid_off": "were laid off", "let_go": "were let go"}


def left_unasked(question: str, q: Asked, have: set[str]) -> str:
    """A trait the question asks for outright that nothing looked at, so the number is for everyone."""
    low = question.lower()
    if q.measures & {"pay", "survey", "ai", "model"} or not q.measures & (EXITS | {"hired", "headcount"}):
        return ""
    return next((f"the question asks about {said}, and the numbers are for everyone" for trait, (_, outright, said) in TRAITS.items() if outright and outright.search(low) and trait not in have
                 and not (trait in ("role", "band") and have & {"role", "band", "pay_plan_code", "grade"})), "")


EXITS = {"left", "quit", "deferred", "retired", "laid_off", "let_go"}


def objections(q: Asked, specs: list[Spec], homes: dict[str, str], agencies_of: dict[str, str], *, sidebar: Spec | None = None, before: Iterable[Name] = (), earlier_work: Iterable[str] = (), taken_out: Iterable[str] = ()) -> list[str]:
    """Every way the queries that were run differ from what the question asked."""
    out: list[str] = []
    if not specs:
        return out

    def covers(s: Spec, n: Name) -> str:
        """'filter' when the query is about this agency, 'row' when it is one of the rows, 'part' when it is lost in a total."""
        bureaus = {n.code} if n.kind == "o" else {o for o, d in homes.items() if (d if n.kind == "d" else agencies_of.get(o)) == n.code}
        if s.bureaus:
            return "filter" if set(s.bureaus) & bureaus else ""
        home = n.code if n.kind == "d" else homes.get(n.code) if n.kind == "o" else next((homes[o] for o in bureaus), None)
        if s.agencies and home not in s.agencies:
            return ""
        if n.kind == "d" and s.agencies:
            return "filter" if len(s.agencies) == 1 or s.by == "d" or s.split == "d" else "part"
        return "row" if s.by == {"d": "d", "a": "a", "o": "o"}[n.kind] or s.split == n.kind else "part"

    for n in q.named:
        how = {covers(s, n) for s in specs}
        if not how & {"filter", "row"}:
            out.append(f"the question names {n.text}, and " + ("the numbers are for everyone together" if "part" in how else "the numbers are for somewhere else"))
    strangers = []
    for s in specs:
        picked = [("d", c) for c in s.agencies] + [("o", c) for c in s.bureaus]
        known = {(n.kind, n.code) for n in (*q.named, *before)} | ({("d", c) for c in sidebar.agencies} | {("o", c) for c in sidebar.bureaus} if sidebar else set())
        if q.named and picked and not any(p in known or (p[0] == "o" and (("d", homes.get(p[1])) in known or ("a", agencies_of.get(p[1])) in known)) or (p[0] == "d" and any(homes.get(c) == p[1] for k, c in known if k == "o")) or (p[0] == "d" and p[1] == "DOD" and any(k == "a" for k, _ in known)) for p in picked):
            strangers.append(picked[0][1])
    if strangers and len(strangers) == sum(bool(s.agencies or s.bureaus) for s in specs):
        out.append(f"the numbers are for {strangers[0]}, which the question never mentions")
    for n in q.kept_out:
        kept = [how for s in specs if not any(c in ("d", "a", "o") and n.code in v for c, v in s.never) and (how := covers(s, n))]
        if kept and all(k == "filter" for k in kept):
            out.append(f"the question leaves out {n.text}, and the numbers are {n.text}'s own")
        elif kept and n.code not in taken_out:
            out.append(f"the question leaves out {n.text}, and the numbers include it")
    if q.beyond:
        out.append(f"the question is about {q.beyond[:4]}-{q.beyond[4:]}, and this data runs from {FIRST[:4]}-{FIRST[4:]} to {LAST[:4]}-{LAST[4:]}")
    elif q.dates:
        a, b = q.dates
        events = q.measures & (EXITS | {"hired"})  # hires and exits belong to the months they happened in; a headcount has a month either side
        fine = any((s.by == "month" and s.base <= a and s.last >= b) or (s.last == b and (s.first == a or (not events or a <= FIRST) and (s.base == a or s.first == shift(a, 1)))) or (s.first <= FIRST and a <= FIRST and s.last == b) for s in specs)
        if not fine:
            out.append(f"the question asks about {a[:4]}-{a[4:]} to {b[:4]}-{b[4:]}, and the numbers cover {specs[0].first[:4]}-{specs[0].first[4:]} to {specs[0].last[:4]}-{specs[0].last[4:]}")
    elif q.month:
        events = q.measures & (EXITS | {"hired"})
        if not any((s.by == "month" and s.base <= q.month <= s.last) or (s.first == s.last == q.month) or (not events and q.month in (s.base, s.last)) or (events and s.last == q.month and s.first != s.last and "month" in q.groups) for s in specs):
            out.append(f"the question asks about {q.month[:4]}-{q.month[4:]}, and the numbers cover {specs[0].first[:4]}-{specs[0].first[4:]} to {specs[0].last[:4]}-{specs[0].last[4:]}")
    for by in q.groups:
        if not any(s.by == by or s.split == by or (by == "d" and s.by == "a") or (by == "month" and s.by == "month") for s in specs):
            if by not in ("d", "o"):
                out.append(f"the question asks for numbers by {SAID[by]}, and there are none")
    for s in specs:
        asked_for = q.work | set(sidebar.work if sidebar else ()) | set(earlier_work)
        if s.work and not set(s.work) & asked_for:
            out.append(f"the numbers are only for {s.work[0]}, which the question never asked for")
    if q.work and not any(set(s.work) & q.work or s.by in ("work", "s") or any(c in ("s", "stem") for c, _ in s.more) for s in specs):
        out.append(f"the question asks about {next(iter(q.work))}, and the numbers aren't limited to it")
    return list(dict.fromkeys(out))


SAID = {"work": "kind of work", "month": "month", "state": "state", "s": "occupation", "band": "grade", "service": "years of service", "age": "age", "degree": "education", "lasting": "appointment type", "hours": "work schedule", "category": "occupational category", "o": "bureau", "d": "department"}
