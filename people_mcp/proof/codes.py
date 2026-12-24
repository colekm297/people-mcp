"""What OPM's codes mean, written from OPM's code lists (data.opm.gov/data-standards) and not from the app's own tables.

A code that isn't listed here stops the build. The app's build puts an unknown code in a catch-all group and says nothing.
"""
from __future__ import annotations

AGENCIES = ("AG", "CM", "DL", "DOD", "HE", "HS", "NN", "TR")
HIDE_UNDER = 5

# Kinds of work, as the two-digit occupational groups in each.
WORK: dict[str, str] = {
    "Healthcare & Clinical": "06 07",
    "Science & Research": "01 04 13",
    "Engineering & Architecture": "08",
    "Data, Math & Information Technology": "15 22",
    "Legal, Regulatory & Compliance": "09 12 19",
    "Safety, Security & Law Enforcement": "18",
    "Finance, Accounting & Economics": "05 11",
    "General Operations & Administration": "00 03",
    "Human Resources & Talent": "02",
    "Supply Chain, Logistics & Transportation": "20 21 57 69 70 99",
    "Communications, Education & Public Affairs": "10 14 17 39 44",
    "Facilities, Maintenance & Skilled Trades": "16 25 26 28 31 33 34 35 36 37 38 40 41 42 43 46 47 48 50 52 53 54 58 65 66 73 74 76 82 86 88",
}
# Police, guards, corrections and firefighters sit in OPM's miscellaneous and biology groups. Here they count as security.
GUARDS = frozenset("0006 0007 0017 0018 0019 0080 0081 0082 0083 0084 0085 0086 0089 0090 0456".split())
_GROUP = {code: work for work, codes in WORK.items() for code in codes.split()}
NO_JOB = ("INVALID", "NO DATA REPORTED", "")  # OPM's own words for a record with no usable occupation. The app counts these as general administration.


def work_of(group: str | None, series: str | None) -> str | None:
    if (series or "").strip().rjust(4, "0") in GUARDS:
        return "Safety, Security & Law Enforcement"
    code = (group or "").strip()
    if code in NO_JOB:
        return "General Operations & Administration"
    return _GROUP.get(code.rjust(2, "0"))


_GRADED = frozenset("GS GG GM GL GW GP".split())
_TRADES = frozenset("WG WL WS WD WN".split())
_TOP = frozenset("ES EX SL ST AL".split())  # executives, senior-level, scientific and administrative law judges
# Not executives: EF is a consultant and EI an advisory committee member. The app counted 1,938 of them as executives until 12-24.


def band_of(plan: str | None, grade: str | None) -> str:
    """Grade bands. A number only means a grade on the General Schedule and its close relatives."""
    if plan in _TOP:
        return "Executive (SES / Senior Level)"
    if plan in _TRADES:
        return "Federal Wage System"
    if plan in _GRADED:
        text = (grade or "").strip()
        step = int(text) if text.isdigit() else 0
        for floor, name in ((14, "Senior (GS-14 / GS-15)"), (12, "Mid-Senior (GS-12 / GS-13)"), (9, "Mid-Level (GS-9 to GS-11)"), (1, "Early Career (GS-1 to GS-8)")):
            if step >= floor:
                return name
    return "Specialized / Banded Pay Plan"


STATUS = {"2": "boss", "4": "boss", "5": "boss", "6": "lead", "7": "lead", "8": "staff", "*": "staff"}


def role_of(plan: str | None, status: str | None) -> str | None:
    if plan in ("ES", "EX", "SL", "ST"):
        return "Senior Executive"
    return {"boss": "Manager / Supervisor", "lead": "Team Leader", "staff": "Individual Contributor"}.get(STATUS.get((status or "*").strip(), ""))


HOURS = {"F": "Full-Time", "P": "Part-Time", "S": "Part-Time", "G": "Seasonal / Intermittent", "Q": "Seasonal / Intermittent", "J": "Seasonal / Intermittent",
         "T": "Seasonal / Intermittent", "I": "Seasonal / Intermittent", "R": "Other", "B": "Other", "*": "Other", "": "Other"}
LASTING = {**dict.fromkeys("10 15 30 32 35 36 38 50 55 67".split(), "Permanent"), **dict.fromkeys("20 40 42 44 45 46 48 60 68".split(), "Term / Non-Permanent"),
           "*": "Other / Unspecified", "": "Other / Unspecified"}


def hours_of(code: str | None) -> str | None:
    return HOURS.get((code or "").strip())


def lasting_of(code: str | None) -> str | None:
    return LASTING.get((code or "").strip())


# How people leave. A deferred resignation is one whatever form it took: OPM marks it in its own column.
LEFT = {"SC": "quit", "SD": "retired", "SE": "retired", "SG": "retired", "SH": "laid off", "SJ": "let go", "SA": "transferred", "SB": "transferred", "SK": "other", "SL": "other"}
JOINED = {"AC": "competitive", "AD": "excepted", "AE": "executive", "AA": "transferred", "AB": "transferred"}

NOT_STEM = ("ALL OTHER OCCUPATIONS", "UNSPECIFIED")
ADVANCED = ("MASTERS OR PROFESSIONAL DEGREE", "DOCTORATE DEGREE")
OLDER = ("55-59", "60-64", "65 OR MORE")
IN_UNION, COULD_JOIN = ("ELIGIBLE_IN_BU",), ("ELIGIBLE_IN_BU", "ELIGIBLE_NOT_IN_BU")
KNOWN: dict[str, frozenset[str]] = {
    "stem": frozenset(("ALL OTHER OCCUPATIONS", "ENGINEERING OCCUPATIONS", "SCIENCE OCCUPATIONS", "TECHNOLOGY OCCUPATIONS", "HEALTH OCCUPATIONS", "MATHEMATICS OCCUPATIONS", "UNSPECIFIED", "NO DATA REPORTED")),
    "degree": frozenset(("HIGH SCHOOL OR LESS", "SOME COLLEGE OR ASSOCIATES DEGREE", "BACHELORS DEGREE", *ADVANCED, "NO DATA REPORTED", "INVALID")),
    "age": frozenset(("LESS THAN 20", "20-24", "25-29", "30-34", "35-39", "40-44", "45-49", "50-54", *OLDER, "UNSPECIFIED", "NO DATA REPORTED", "INVALID")),
    "category": frozenset(("ADMINISTRATIVE", "PROFESSIONAL", "CLERICAL", "BLUE COLLAR", "TECHNICAL", "OTHER WHITE COLLAR", "INVALID", "NO DATA REPORTED")),
    "member": frozenset(("REDACTED", "NOT_ELIGIBLE", *COULD_JOIN, "UNKNOWN")),
}
SERVICE = ((20, "20+ yrs"), (10, "10-20 yrs"), (5, "5-10 yrs"), (3, "3-5 yrs"), (1, "1-3 yrs"), (0, "Under 1 yr"))  # years reached, band


def service_sql(days: str) -> str:
    """The band for a number of days served. Someone passes a mark on the day the years are complete, at 365.25 days a year."""
    steps = " ".join(f"WHEN {days} >= {years} * 365.25 THEN '{band}'" for years, band in SERVICE if years)
    return f"CASE WHEN {days} IS NULL THEN 'Unknown' {steps} ELSE 'Under 1 yr' END"
