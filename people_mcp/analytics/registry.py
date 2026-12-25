"""Single source of truth for analytics dimensions, workforce cuts, and time periods.

Every downstream layer — DuckDB cube builder (`build_db.py`), query engine (`engine.py`),
driver models (`drivers.py`), semantic catalog (`semantic.py`), and conversational analyst
(`chat.py`) — reads dimensions and time periods from this registry so adding a new cut or
window happens in exactly one place.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


# ---------------------------------------------------------------------------
# 1. TIME PERIODS REGISTRY
# ---------------------------------------------------------------------------

ALL_PERIODS: tuple[str, ...] = (
    "202508", "202509", "202510", "202511", "202512", "202601", "202602",
    "202603", "202604", "202605", "202606", "202607", "202608", "202609",
)

DYNAMICS_START_PERIOD = "202509"
DYNAMICS_END_PERIOD = "202609"

MONTH_NAMES: dict[str, str] = {
    "01": "January", "02": "February", "03": "March", "04": "April",
    "05": "May", "06": "June", "07": "July", "08": "August",
    "09": "September", "10": "October", "11": "November", "12": "December",
}


def period_month_name(period: str) -> str:
    """Format YYYYMM (e.g. '202512') as 'December 2025'."""
    p = str(period or "").replace("-", "")[:6]
    if len(p) == 6 and p[4:] in MONTH_NAMES:
        return f"{MONTH_NAMES[p[4:]]} {p[:4]}"
    return str(period or "")


@dataclass(frozen=True)
class TimePeriodSpec:
    id: str
    base_period: str
    start_period: str
    end_period: str
    label: str
    short_label: str
    ui_label: str
    aliases: tuple[str, ...] = ()
    driver_key: str | None = None
    in_topbar_picker: bool = True
    in_filter_panel: bool = True
    phrases: tuple[str, ...] = ()


TIME_PERIODS: tuple[TimePeriodSpec, ...] = (
    TimePeriodSpec(
        id="13m",
        base_period="202508",
        start_period="202509",
        end_period="202609",
        label="All dates (Sep 2025 – Sep 2026)",
        short_label="All dates",
        ui_label="All dates (Sep 2025 – Sep 2026)",
        aliases=("13m", "full", "full_window", "all", "all_dates"),
        driver_key="full_window",
        phrases=("all dates", "sep 2025 to sep 2026", "13 month", "13-month", "13m", "full window", "full 13"),
    ),
    TimePeriodSpec(
        id="12m",
        base_period="202509",
        start_period="202510",
        end_period="202609",
        label="Past year (Oct 2025 – Sep 2026)",
        short_label="Past year",
        ui_label="Past year (Oct 2025 – Sep 2026)",
        aliases=("12m", "rolling_12m", "yoy"),
        driver_key="12m",
        phrases=("past year", "last 12 months", "12 month", "12-month", "12m", "year over year", "yoy"),
    ),
    TimePeriodSpec(
        id="6m",
        base_period="202603",
        start_period="202604",
        end_period="202609",
        label="Past 6 months (Apr – Sep 2026)",
        short_label="Past 6 mo",
        ui_label="Past 6 months",
        aliases=("6m", "rolling_6m"),
        driver_key="6m",
        phrases=("past 6 months", "last 6 months", "6 month", "6-month", "6m", "half year", "past six"),
    ),
    TimePeriodSpec(
        id="3m",
        base_period="202606",
        start_period="202607",
        end_period="202609",
        label="Past 3 months (Jul – Sep 2026)",
        short_label="Past 3 mo",
        ui_label="Past 3 months",
        aliases=("3m", "rolling_3m", "q3", "2026q3"),
        driver_key="2026Q3",
        phrases=("past 3 months", "last 3 months", "3 month", "3-month", "3m", "last quarter", "q3 2026", "past quarter"),
    ),
    TimePeriodSpec(
        id="1m",
        base_period="202608",
        start_period="202609",
        end_period="202609",
        label="Past month (Sep 2026)",
        short_label="Past mo",
        ui_label="Past month (Sep 2026)",
        aliases=("1m", "mom", "latest", "latest_month"),
        driver_key="1m",
        phrases=("past month", "month over month", "mom", "last month", "1 month", "1-month", "one month", "1m"),
    ),
    TimePeriodSpec(
        id="2025q4",
        base_period="202509",
        start_period="202510",
        end_period="202512",
        label="Q4 2025 (Oct – Dec 2025)",
        short_label="Q4 2025",
        ui_label="Q4 2025",
        aliases=("2025q4", "q4"),
        driver_key="2025Q4",
        phrases=("q4 2025", "q4 '25"),
    ),
    TimePeriodSpec(
        id="2026q1",
        base_period="202512",
        start_period="202601",
        end_period="202603",
        label="Q1 2026 (Jan – Mar 2026)",
        short_label="Q1 2026",
        ui_label="Q1 2026",
        aliases=("2026q1", "q1"),
        driver_key="2026Q1",
        phrases=("q1 2026", "q1 '26"),
    ),
    TimePeriodSpec(
        id="2026q2",
        base_period="202603",
        start_period="202604",
        end_period="202606",
        label="Q2 2026 (Apr – Jun 2026)",
        short_label="Q2 2026",
        ui_label="Q2 2026",
        aliases=("2026q2", "q2"),
        driver_key="2026Q2",
        phrases=("q2 2026", "q2 '26"),
    ),
    TimePeriodSpec(
        id="2026ytd",
        base_period="202512",
        start_period="202601",
        end_period="202609",
        label="2026 to date (Jan – Sep 2026)",
        short_label="2026 YTD",
        ui_label="2026 to date (Jan – Sep 2026)",
        aliases=("2026ytd", "2026", "ytd", "ytd2026"),
        driver_key=None,
        in_topbar_picker=False,
        in_filter_panel=False,
        phrases=(
            "2026 ytd",
            "2026 to date",
            "during 2026",
            "in 2026",
            "so far in 2026",
            "throughout 2026",
            "year to date 2026",
            "calendar year 2026",
        ),
    ),
)

DEFAULT_WINDOW_ID = "13m"

_PERIOD_BY_ALIAS: dict[str, TimePeriodSpec] = {}
for _tp in TIME_PERIODS:
    _PERIOD_BY_ALIAS[_tp.id.lower()] = _tp
    for _alias in _tp.aliases:
        _PERIOD_BY_ALIAS[_alias.lower()] = _tp

# Canonical tool enum values (includes 2026q3 alias for backward compatibility)
WINDOW_TOOL_IDS: tuple[str, ...] = (
    "1m", "3m", "6m", "12m", "13m", "2025q4", "2026q1", "2026q2", "2026q3", "2026ytd",
)


def resolve_window(
    window: str = DEFAULT_WINDOW_ID,
    start_period: str | None = None,
    end_period: str | None = None,
) -> tuple[str, str, str, str]:
    """Return (base_emp_period, dyn_start, dyn_end, human_label) for named or custom windows."""
    if start_period and end_period:
        sp = start_period.replace("-", "")[:6]
        ep = end_period.replace("-", "")[:6]
        if sp < DYNAMICS_START_PERIOD:
            sp = DYNAMICS_START_PERIOD
        if ep > DYNAMICS_END_PERIOD:
            ep = DYNAMICS_END_PERIOD
        if sp > ep:
            sp, ep = ep, sp
        idx = ALL_PERIODS.index(sp) if sp in ALL_PERIODS else 1
        base = ALL_PERIODS[max(0, idx - 1)]
        return (base, sp, ep, f"{period_month_name(sp)} to {period_month_name(ep)}" if sp != ep else period_month_name(sp))

    w = (window or DEFAULT_WINDOW_ID).lower().strip()
    if re.fullmatch(r"20\d{4}-20\d{4}", w):  # two months, first and last
        a, b = w.split("-")
        if DYNAMICS_START_PERIOD <= a <= b <= DYNAMICS_END_PERIOD:
            return resolve_window(start_period=a, end_period=b)
    spec = _PERIOD_BY_ALIAS.get(w, _PERIOD_BY_ALIAS[DEFAULT_WINDOW_ID])
    return (spec.base_period, spec.start_period, spec.end_period, spec.label)


def period_fields(base: str, start: str, end: str) -> dict[str, Any]:
    """Exact dates behind a windowed answer: which events count and which two snapshots are compared."""
    events = period_month_name(end) if start == end else f"{period_month_name(start)} to {period_month_name(end)}"
    return {
        "period_months": [base, start, end],
        "period_text": f"Hires and exits dated {events}. Headcount compared at the end of {period_month_name(base)} "
                       f"and the end of {period_month_name(end)}.",
    }


# Known problems in OPM's month-end Defense headcount files, as (which way they push the gap, what is wrong).
# They change any comparison that opens or closes on that month.
_DEFENSE_SNAPSHOT_NOTES: dict[str, tuple[int, str]] = {
    # 16 Defense components (DD07, DD34, DD12, DD63 and others) drop 10% or more for this month and are back in October.
    "202509": (-1, "OPM's September 2025 headcount looks about 13,900 short in 16 Defense components: they drop that month and return in October. A decline measured from September 2025 is understated by about that much."),
    # DD34, DD01, DD06 and ARXF hold about twice their May and July headcount, in repeated rows.
    "202606": (+1, "OPM's June 2026 headcount file repeats about 13,300 rows for four Defense components, so June looks that much too high."),
    # data.opm.gov release notes, 1.17.0, November 4, 2026.
    "202609": (-1, "OPM says about 10,000 Army records are missing from its September 2026 headcount, so September looks that much too low."),
}


# Counted in the raw files: for each month from September 2025 to August 2026, 11% to 57% of its exits came in a
# later month's file. September 2026 is the newest file, so nothing has been added to it yet.
RECENT_MONTHS_NOTE = (
    "The newest months are incomplete. OPM adds late records in later files: every earlier month here gained between "
    "11% and 57% of its exits after its own file came out, so exits for August and September 2026 will rise."
)


def headcount_data_notes(base: str, end: str, includes_defense: bool) -> list[str]:
    """Problems in the source files behind the two snapshots being compared."""
    return [_DEFENSE_SNAPSHOT_NOTES[p][1] for p in (base, end) if includes_defense and p in _DEFENSE_SNAPSHOT_NOTES]


def reconcile_headcount(
    *, net_change: int, hires: int, separations: int, base: str, end: str, includes_defense: bool, by_bureau: bool,
) -> dict[str, Any]:
    """Set recorded hires and exits beside the real headcount change, with the gap and a plain reason.

    The two come from different OPM files. Status counts who is in pay status on the last day of the month.
    Dynamics lists the personnel actions processed. They arrive late and leave out moves between bureaus.
    """
    flow = hires - separations
    gap = net_change - flow
    moved = "did not change" if net_change == 0 else f"{'rose' if net_change > 0 else 'fell'} by {abs(net_change):,}"
    text = f"Recorded hires minus recorded exits is {flow:+,}, and headcount {moved}."
    if gap:
        if base == "202509" and gap < 0:
            # Across 70 bureaus, September deferred resignations track October's unexplained drop (r = 0.92).
            reason = ("Part of it is timing: people whose last day was September 30, 2025 are still in that month's "
                      "headcount and drop out in October without an October exit record.")
        else:
            pushes = [note for month, sign in ((base, -1), (end, +1)) if includes_defense
                      for direction, note in [_DEFENSE_SNAPSHOT_NOTES.get(month, (0, ""))] if direction * sign * gap > 0]
            if not pushes and end == "202609" and gap < 0:
                pushes = ["OPM is still adding late exit records for the newest months."]
            unrecorded = "Moves between bureaus and staff" if by_bureau else "Staff"
            reason = f"One known cause: {pushes[0]}" if pushes else (
                f"OPM does not say why. {unrecorded} going on or off pay status change headcount without a hire or exit record.")
        text += f" The other {gap:+,} is not in OPM's hire and exit records for these dates. {reason}"
    return {"recorded_net_flow": flow, "change_not_in_records": gap, "reconciliation": text}


def driver_quarter_windows() -> dict[str, tuple[str, str, str]]:
    """Build QUARTER_WINDOWS mapping for Layer 3 driver models directly from TIME_PERIODS."""
    out: dict[str, tuple[str, str, str]] = {}
    for tp in TIME_PERIODS:
        if tp.driver_key:
            out[tp.driver_key] = (tp.start_period, tp.end_period, tp.label)
        out.setdefault(tp.id, (tp.start_period, tp.end_period, tp.label))
    return out


def window_period_hints() -> dict[str, str]:
    """Human-readable period range hints for prompt context."""
    return {tp.id: f"{tp.start_period}–{tp.end_period} (baseline {tp.base_period})" for tp in TIME_PERIODS}


def filter_window_options() -> list[dict[str, Any]]:
    """UI filter & top-bar time period picker options derived from TIME_PERIODS."""
    return [
        {
            "id": tp.id,
            "label": tp.ui_label,
            "short_label": tp.short_label,
            "full_label": tp.label,
            "base_period": tp.base_period,
            "start_period": tp.start_period,
            "end_period": tp.end_period,
            "in_topbar": tp.in_topbar_picker,
        }
        for tp in TIME_PERIODS
        if tp.in_filter_panel
    ]


# ---------------------------------------------------------------------------
# 2. DIMENSIONS / DEMOGRAPHIC CUTS REGISTRY
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class DimensionSpec:
    id: str
    column: str
    label: str
    grain: str  # "monthly" | "snapshot" | "endpoint"
    in_monthly_cuts_cube: bool = False
    in_snapshot_cuts_cube: bool = False
    in_workforce_cut_tool: bool = True
    events_supported: bool = True
    pay_analysis_cut: bool = False
    null_fill: str = "Unspecified"
    keywords: tuple[str, ...] = ()
    description: str = ""


DIMENSIONS: tuple[DimensionSpec, ...] = (
    DimensionSpec(
        id="major_function",
        column="major_function",
        label="Major Function",
        grain="monthly",
        in_monthly_cuts_cube=False,  # dedicated cube_monthly_org_function
        in_snapshot_cuts_cube=True,
        in_workforce_cut_tool=False,
        pay_analysis_cut=True,
        description="12 standardized job families mapped from OPM occupational groups and series.",
    ),
    DimensionSpec(
        id="grade_band",
        column="seniority_tier",
        label="Seniority / Grade Band",
        grain="monthly",
        in_monthly_cuts_cube=True,
        in_snapshot_cuts_cube=True,
        pay_analysis_cut=True,
        keywords=("seniority", "grade"),
        description="GS/SES seniority tiers from Entry (GS-1–7) through Senior (GS-14/15) and SES.",
    ),
    DimensionSpec(
        id="tenure_band",
        column="tenure_band",
        label="Tenure Band",
        grain="monthly",
        in_monthly_cuts_cube=True,
        in_snapshot_cuts_cube=True,
        pay_analysis_cut=True,
        keywords=("tenure",),
        description="Length of federal service grouped into standard tenure brackets.",
    ),
    DimensionSpec(
        id="stem_category",
        column="stem_occupation_type",
        label="STEM Occupation Type",
        grain="monthly",
        in_monthly_cuts_cube=True,
        in_snapshot_cuts_cube=True,
        keywords=("stem",),
        description="OPM STEM occupation classification (Science, Technology, Engineering, Math, Health, Other).",
    ),
    DimensionSpec(
        id="ai_exposure_tier",
        column="ai_exposure_tier",
        label="AI Exposure Tier",
        grain="monthly",
        in_monthly_cuts_cube=True,
        in_snapshot_cuts_cube=False,
        null_fill="Unmapped",
        keywords=("ai tier", "exposure tier"),
        description="Anthropic Economic Index observed AI task exposure grouped into Low, Moderate, and High (>=40%).",
    ),
    DimensionSpec(
        id="supervisor_tier",
        column="supervisory_tier",
        label="Supervisory Tier",
        grain="monthly",
        in_monthly_cuts_cube=True,
        in_snapshot_cuts_cube=True,
        keywords=("supervisory", "supervisor", "supervisor tier", "manager tier"),
        description="Individual Contributors, Team Leaders, Managers/Supervisors, and Senior Executives.",
    ),
    DimensionSpec(
        id="education_tier",
        column="education_level_bracket",
        label="Education Level",
        grain="monthly",
        in_monthly_cuts_cube=True,
        in_snapshot_cuts_cube=True,
        pay_analysis_cut=True,
        keywords=("education", "degree"),
        description="Highest completed education level bracket.",
    ),
    DimensionSpec(
        id="age_band",
        column="age_bracket",
        label="Age Bracket",
        grain="monthly",
        in_monthly_cuts_cube=True,
        in_snapshot_cuts_cube=True,
        keywords=("age",),
        description="OPM 5-year age brackets.",
    ),
    DimensionSpec(
        id="work_schedule",
        column="work_schedule_group",
        label="Work Schedule",
        grain="monthly",
        in_monthly_cuts_cube=True,
        in_snapshot_cuts_cube=True,
        keywords=("seasonal", "part-time", "schedule"),
        description="Full-time, part-time, intermittent, and seasonal work schedules.",
    ),
    DimensionSpec(
        id="appointment_type",
        column="appointment_stability",
        label="Appointment Stability",
        grain="monthly",
        in_monthly_cuts_cube=True,
        in_snapshot_cuts_cube=True,
        keywords=("permanent", "term", "contingent", "appointment type"),
        description="Permanent vs. Term / Non-Permanent federal appointments. September 2026 has no usable code for 23,718 of them ('Other / Unspecified'), nearly all temporary: never call those permanent, and use August 2026 (period '202608') for a count of temporary staff.",
    ),
    DimensionSpec(
        id="patco",
        column="occupational_category",
        label="Occupational Category (PATCO)",
        grain="monthly",
        in_monthly_cuts_cube=True,
        in_snapshot_cuts_cube=True,
        keywords=("patco", "occupational category"),
        description="OPM PATCO classification (Professional, Administrative, Technical, Clerical, Other, Blue Collar).",
    ),
    DimensionSpec(
        id="bargaining_unit",
        column="bargaining_unit_status",
        label="Bargaining Unit / Union Status",
        grain="snapshot",
        in_monthly_cuts_cube=False,
        in_snapshot_cuts_cube=True,
        events_supported=False,
        keywords=("union", "bargaining"),
        description="Bargaining unit eligibility and coverage status (employment snapshots only; absent in OPM event feeds).",
    ),
    DimensionSpec(
        id="state",
        column="duty_state",
        label="Duty Station State",
        grain="endpoint",
        in_monthly_cuts_cube=False,
        in_snapshot_cuts_cube=False,
        pay_analysis_cut=True,
        description="Duty station state abbreviation (OPM withholds many Defense/DHS states as REDACTED).",
    ),
    DimensionSpec(
        id="series",
        column="occupational_series_code",
        label="Occupational Series",
        grain="endpoint",
        in_monthly_cuts_cube=False,
        in_snapshot_cuts_cube=False,
        description="4-digit OPM occupational series code.",
    ),
)

CUT_FIELDS: dict[str, str] = {d.id: d.column for d in DIMENSIONS if d.in_workforce_cut_tool}
DIMENSION_BY_ID: dict[str, DimensionSpec] = {d.id: d for d in DIMENSIONS}
DIMENSION_BY_COLUMN: dict[str, DimensionSpec] = {d.column: d for d in DIMENSIONS}
MONTHLY_CUT_DIMENSIONS: tuple[DimensionSpec, ...] = tuple(d for d in DIMENSIONS if d.in_monthly_cuts_cube)
MONTHLY_CUT_COLUMNS: tuple[str, ...] = tuple(d.column for d in MONTHLY_CUT_DIMENSIONS)
SNAPSHOT_CUT_DIMENSIONS: tuple[DimensionSpec, ...] = tuple(d for d in DIMENSIONS if d.in_snapshot_cuts_cube)
SNAPSHOT_CUT_COLUMNS: tuple[str, ...] = tuple(d.column for d in SNAPSHOT_CUT_DIMENSIONS)
PAY_CUT_COLUMNS: tuple[str, ...] = (
    "department",
    "sub_agency",
    *tuple(d.column for d in DIMENSIONS if d.pay_analysis_cut),
    "locality_pay_area",
)


# ---------------------------------------------------------------------------
# 3. WORKFORCE SUB-POPULATION FILTERS (Sidebar & Prompt Guidance)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class WorkforceCutFilter:
    id: str
    label: str
    cut_type: str | None = None
    atomic_where: str = ""
    prompt_hint: str = ""


WORKFORCE_CUT_FILTERS: tuple[WorkforceCutFilter, ...] = (
    WorkforceCutFilter(id="", label="All employees"),
    WorkforceCutFilter(
        id="stem",
        label="STEM roles only",
        cut_type="stem_occupation_type",
        atomic_where="stem_occupation_type NOT IN ('ALL OTHER OCCUPATIONS', 'UNSPECIFIED')",
        prompt_hint="STEM roles only (on atomic views filter stem_occupation_type NOT IN ('ALL OTHER OCCUPATIONS','UNSPECIFIED'), or use query_workforce_cut dimension='stem_category')",
    ),
    WorkforceCutFilter(
        id="non_stem",
        label="Non-STEM roles only",
        cut_type="stem_occupation_type",
        atomic_where="stem_occupation_type IN ('ALL OTHER OCCUPATIONS', 'UNSPECIFIED')",
        prompt_hint="Non-STEM roles only (on atomic views filter stem_occupation_type IN ('ALL OTHER OCCUPATIONS','UNSPECIFIED'), or use query_workforce_cut dimension='stem_category')",
    ),
    WorkforceCutFilter(
        id="supervisors",
        label="Supervisors & Executives",
        cut_type="supervisory_tier",
        atomic_where="supervisory_tier IN ('Manager / Supervisor', 'Senior Executive')",
        prompt_hint="Supervisors & Executives only (on atomic views filter supervisory_tier IN ('Manager / Supervisor','Senior Executive'), or use query_workforce_cut dimension='supervisor_tier')",
    ),
    WorkforceCutFilter(
        id="ics",
        label="Individual Contributors",
        cut_type="supervisory_tier",
        atomic_where="supervisory_tier = 'Individual Contributor'",
        prompt_hint="Individual Contributors only (on atomic views filter supervisory_tier = 'Individual Contributor', or use query_workforce_cut dimension='supervisor_tier')",
    ),
    WorkforceCutFilter(
        id="senior_band",
        label="Senior Band (GS-14/15 & SES)",
        cut_type="seniority_tier",
        atomic_where="seniority_tier IN ('Senior (GS-14 / GS-15)', 'Executive (SES / Senior Level)')",
        prompt_hint="Senior Band GS-14/15 & SES only (on atomic views filter seniority_tier IN ('Senior (GS-14 / GS-15)','Executive (SES / Senior Level)'), or use query_workforce_cut dimension='grade_band')",
    ),
    WorkforceCutFilter(
        id="high_ai",
        label="High AI Exposure roles",
        cut_type="ai_exposure_tier",
        atomic_where="ai_exposure_tier = 'High (>=40%)'",
        prompt_hint="High AI Exposure roles only (on atomic views filter ai_exposure_tier = 'High (>=40%)', or use query_workforce_cut dimension='ai_exposure_tier')",
    ),
)

WORKFORCE_CUT_LABELS: dict[str, str] = {f.id: f.label for f in WORKFORCE_CUT_FILTERS if f.id}
WORKFORCE_CUT_HINTS: dict[str, str] = {f.id: f.prompt_hint for f in WORKFORCE_CUT_FILTERS if f.id}


def filter_workforce_cut_options() -> list[dict[str, str]]:
    return [{"id": f.id, "label": f.label} for f in WORKFORCE_CUT_FILTERS]


def registry_catalog_metadata() -> dict[str, Any]:
    """Expose declarative dimension and time-period metadata for /api/catalog."""
    return {
        "dimensions": [
            {
                "id": d.id,
                "column": d.column,
                "label": d.label,
                "grain": d.grain,
                "monthly_attrition_supported": d.in_monthly_cuts_cube,
                "events_supported": d.events_supported,
                "description": d.description,
            }
            for d in DIMENSIONS
        ],
        "time_periods": filter_window_options(),
    }
