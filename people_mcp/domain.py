"""Core domain types, policy constants, and whitelisted SQL dimension specs.

Every SQL column/expression fragment in the codebase is declared as a constant
here so tool arguments can never inject column names or arbitrary SQL.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

MIN_CELL = 5
REDACTED = "REDACTED"
SUPPRESSED_NOTE = (
    f"suppressed cells (value None) are hidden either because n < {MIN_CELL} or via "
    "secondary suppression (hiding the next smallest cell so totals cannot be subtracted "
    f"to expose a small cell); never assume a suppressed cell has fewer than {MIN_CELL} people"
)

MAX_GROUP_BY = 3
MAX_FILTER_VALUES = 50
MAX_VALUE_LEN = 120
PERIOD_RE = re.compile(r"^\d{6}$")

ScopeColumn = Literal["sub_agency_code", "agency_code"]

SUPERVISORY_STATUSES: tuple[str, ...] = (
    "SUPERVISOR OR MANAGER",
    "SUPERVISOR (CSRA)",
    "MANAGEMENT OFFICIAL (CSRA)",
)
SUPERVISORY_SQL_LIST = ", ".join(f"'{s}'" for s in SUPERVISORY_STATUSES)

def service_years_sql(period: str, table: str = "") -> str:
    """Years of federal service at the end of a month, from the leave date. `period` is a yyyymm column.

    OPM's own length_of_service_years changed in early 2026. Until then it left out the military time of most veterans, and
    from March 2026 it counts all of it, so a year-to-year change in it is mostly the change in the count. The leave date
    has included creditable military time all along. Cut to two decimals, never rounded up past a whole year.
    """
    t = f"{table}." if table else ""
    days = f"date_diff('day', try_cast({t}service_computation_date_leave as date), last_day(strptime({period} || '01', '%Y%m%d')::date))"
    return f"(floor({days} / 365.25 * 100) / 100)"


TENURE_EXPR = (
    "case when service_years is null then 'unknown' "
    "when service_years < 1 then '00-01 yrs' "
    "when service_years < 3 then '01-03 yrs' "
    "when service_years < 5 then '03-05 yrs' "
    "when service_years < 10 then '05-10 yrs' "
    "when service_years < 20 then '10-20 yrs' "
    "else '20+ yrs' end"
)


class AccessDenied(Exception):
    """Raised when a caller requests data or an action outside their policy."""


@dataclass(frozen=True)
class RolePolicy:
    """Capabilities and scope granularity for a role modeled on Workday security groups."""

    name: str
    scope_level: ScopeColumn
    can_see_pay: bool
    can_propose_reorg: bool
    description: str


ROLES: dict[str, RolePolicy] = {
    "SubAgency_HRBP": RolePolicy(
        name="SubAgency_HRBP",
        scope_level="sub_agency_code",
        can_see_pay=True,
        can_propose_reorg=True,
        description="Constrained to one sub-agency. Can view pay and draft reorg proposals inside it.",
    ),
    "Agency_Comp_Analyst": RolePolicy(
        name="Agency_Comp_Analyst",
        scope_level="agency_code",
        can_see_pay=True,
        can_propose_reorg=False,
        description="Scoped to one agency (all sub-agencies). Can view pay; cannot draft reorgs.",
    ),
    "Unit_Manager_NoComp": RolePolicy(
        name="Unit_Manager_NoComp",
        scope_level="sub_agency_code",
        can_see_pay=False,
        can_propose_reorg=False,
        description="Constrained to one sub-agency. Counts only; pay fields redacted and pay tools refused.",
    ),
}


@dataclass(frozen=True)
class Principal:
    """Authenticated caller identity bound once at server startup."""

    id: str
    role: RolePolicy
    scope_column: ScopeColumn
    scope_value: str
    description: str = ""

    def as_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "role": self.role.name,
            "scope": {self.scope_column: self.scope_value},
        }


@dataclass(frozen=True)
class DimensionSpec:
    """Whitelisted mapping from a public tool dimension name to constant SQL fragments."""

    select_exprs: tuple[str, ...]
    filter_expr: str


DIMENSIONS: dict[str, DimensionSpec] = {
    "agency": DimensionSpec(("agency_code", "agency"), "agency_code"),
    "sub_agency": DimensionSpec(("sub_agency_code", "sub_agency"), "sub_agency_code"),
    "occupation_series": DimensionSpec(
        ("occupational_series_code", "occupational_series"), "occupational_series_code"
    ),
    "occupation_group": DimensionSpec(("occupational_group",), "occupational_group"),
    "occupation_category": DimensionSpec(("occupational_category",), "occupational_category"),
    "pay_plan": DimensionSpec(("pay_plan_code",), "pay_plan_code"),
    "grade": DimensionSpec(("grade",), "grade"),
    "supervisory_status": DimensionSpec(("supervisory_status",), "supervisory_status"),
    "work_schedule": DimensionSpec(("work_schedule",), "work_schedule"),
    "age_bracket": DimensionSpec(("age_bracket",), "age_bracket"),
    "duty_state": DimensionSpec(("duty_state",), "duty_state"),
    "tenure_band": DimensionSpec((TENURE_EXPR,), TENURE_EXPR),
}

SEPARATION_DIMENSIONS: dict[str, DimensionSpec] = {
    "separation_category": DimensionSpec(("separation_category",), "separation_category"),
    "drp_indicator": DimensionSpec(("drp_indicator",), "drp_indicator"),
}


def column_alias(expr: str) -> str:
    """Return the output column name for a constant SQL select expression."""
    return "tenure_band" if expr == TENURE_EXPR else expr
