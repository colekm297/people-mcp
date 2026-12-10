"""FastMCP transport adapter for People MCP.

Binds one authenticated caller once at startup (via `PEOPLE_MCP_CALLER` in local
runs; in production this comes from an OAuth/SSO session mapped to HRIS security
groups). No MCP tool accepts a caller, role, or scope parameter from the model.

Run:
    PEOPLE_MCP_CALLER=commerce_comp python -m people_mcp.server
"""
from __future__ import annotations

from typing import Annotated, Any

from mcp.server.fastmcp import FastMCP
from pydantic import Field

from .domain import AccessDenied, Principal
from .rbac import caller_from_env
from .service import PeopleService

SERVER_INSTRUCTIONS = (
    "Read-only US federal workforce analytics (OPM record-level data, Commerce and Labor). "
    "Results are filtered in server code to the caller's security scope before reaching the model; "
    "cells under 5 people are suppressed (null), and a second larger cell may also be suppressed "
    "(secondary suppression) to prevent subtraction from totals; never assume a suppressed cell "
    "has fewer than 5 people. Compensation may be REDACTED for the caller's role. Do not attempt "
    "to infer suppressed or redacted values. Reorg proposals generate DRAFT "
    "files for human HRIS review only and never load changes into any system. Org change "
    "proposals are staged as PENDING_CONFIRMATION; only a person can confirm them."
)

Filters = Annotated[
    dict[str, Any] | None,
    Field(
        description=(
            "Optional {dimension: value or [values]}. Allowed dimensions: agency, sub_agency, "
            "occupation_series (4-digit code), occupation_group, occupation_category, pay_plan, "
            "grade, supervisory_status, work_schedule, age_bracket, duty_state (2-letter), tenure_band."
        )
    ),
]
AsOf = Annotated[str | None, Field(description="Month-end snapshot YYYYMM. Default: latest loaded.")]


def create_server(service: PeopleService, principal: Principal) -> FastMCP:
    """Build a FastMCP server instance bound to a single Principal and PeopleService."""
    mcp = FastMCP("people-mcp", instructions=SERVER_INSTRUCTIONS)

    @mcp.tool()
    def whoami() -> dict[str, Any]:
        """Return the bound caller identity, role capabilities, org scope, and loaded periods."""
        return service.whoami(principal)

    @mcp.tool()
    def list_org_units() -> dict[str, Any]:
        """List agencies and sub-agencies within the caller's security scope."""
        return service.list_org_units(principal)

    @mcp.tool()
    def headcount(
        group_by: Annotated[list[str] | None, Field(description="Up to 3 dimensions")] = None,
        filters: Filters = None,
        as_of: AsOf = None,
        include_pay: bool = False,
    ) -> dict[str, Any]:
        """Headcount at a month-end snapshot, optionally grouped. include_pay adds median pay (REDACTED if unauthorized)."""
        return service.headcount(
            principal, group_by=group_by, filters=filters, as_of=as_of, include_pay=include_pay
        )

    @mcp.tool()
    def pay_summary(
        group_by: Annotated[list[str] | None, Field(description="Up to 3 dimensions")] = None,
        filters: Filters = None,
        as_of: AsOf = None,
    ) -> dict[str, Any]:
        """Pay distribution (p25, median, p75, mean of annualized adjusted basic pay). Refused for roles without pay access."""
        return service.pay_summary(principal, group_by=group_by, filters=filters, as_of=as_of)

    @mcp.tool()
    def attrition(
        group_by: Annotated[
            str | None,
            Field(description="One dimension, or separation_category / drp_indicator"),
        ] = None,
        filters: Filters = None,
        start: Annotated[str | None, Field(description="First month YYYYMM")] = None,
        end: Annotated[str | None, Field(description="Last month YYYYMM")] = None,
    ) -> dict[str, Any]:
        """Monthly separations, accessions, and separation rate, plus a window summary."""
        return service.attrition(
            principal, group_by=group_by, filters=filters, start=start, end=end
        )

    @mcp.tool()
    def occupation_mix(
        filters: Filters = None,
        as_of: AsOf = None,
        level: Annotated[str, Field(description="series | group | category")] = "series",
        top_n: int = 15,
    ) -> dict[str, Any]:
        """Top occupations with headcount share and suppressed-safe remainder."""
        return service.occupation_mix(
            principal, filters=filters, as_of=as_of, level=level, top_n=top_n
        )

    @mcp.tool()
    def tenure_distribution(filters: Filters = None, as_of: AsOf = None) -> dict[str, Any]:
        """Headcount and share by length-of-service band."""
        return service.tenure_distribution(principal, filters=filters, as_of=as_of)

    @mcp.tool()
    def compare_units(
        units: Annotated[list[str], Field(description="2..15 sub_agency codes, e.g. ['CM63', 'CM54']")],
        as_of: AsOf = None,
    ) -> dict[str, Any]:
        """Compare sub-agencies side by side: headcount, median tenure, supervisor share, separation rate, median pay."""
        return service.compare_units(principal, units=units, as_of=as_of)

    @mcp.tool()
    def propose_reorg_eib(
        source_sub_agency: str,
        target_org: Annotated[
            str, Field(description="Existing sub_agency code, or the name of a new organization")
        ],
        effective_date: Annotated[str, Field(description="ISO date YYYY-MM-DD, in the future")],
        selection: Annotated[
            dict[str, Any] | None,
            Field(
                description=(
                    "Position selection filters: occupation_series, duty_state, grade, "
                    "supervisory_status, work_schedule"
                )
            ),
        ] = None,
        reason: str = "Reorganization",
    ) -> dict[str, Any]:
        """Validate a proposed reorg and write a DRAFT Workday-style EIB spreadsheet + diff for HRIS admin review."""
        return service.propose_reorg_eib(
            principal,
            source_sub_agency=source_sub_agency,
            target_org=target_org,
            effective_date=effective_date,
            selection=selection,
            reason=reason,
        )

    @mcp.tool()
    def propose_org_change(
        idempotency_key: Annotated[
            str,
            Field(
                description=(
                    "Caller-chosen key, 8..128 chars of [A-Za-z0-9._:-]. Reuse the same key when "
                    "retrying the same request; a retry returns the original proposal and never "
                    "creates a second one."
                )
            ),
        ],
        source_sub_agency: str,
        target_org: Annotated[
            str, Field(description="Existing sub_agency code, or the name of a new organization")
        ],
        effective_date: Annotated[str, Field(description="ISO date YYYY-MM-DD, in the future")],
        selection: Annotated[
            dict[str, Any] | None,
            Field(
                description=(
                    "Position selection filters: occupation_series, duty_state, grade, "
                    "supervisory_status, work_schedule"
                )
            ),
        ] = None,
        reason: str = "Reorganization",
    ) -> dict[str, Any]:
        """Stage an org change as PENDING_CONFIRMATION. This never applies the change: a person must
        review it and confirm it outside this server's tools. Show the person the summary and next_step."""
        return service.propose_org_change(
            principal,
            idempotency_key=idempotency_key,
            source_sub_agency=source_sub_agency,
            target_org=target_org,
            effective_date=effective_date,
            selection=selection,
            reason=reason,
        )

    # confirm_org_change is deliberately NOT registered: the model can ask, never commit.
    return mcp


def main() -> None:
    try:
        principal = caller_from_env()  # fail fast before loading DB if identity is missing/invalid
    except AccessDenied as exc:
        raise SystemExit(f"people-mcp: {exc}") from None
    service = PeopleService.from_settings()
    create_server(service, principal).run()


if __name__ == "__main__":
    main()
