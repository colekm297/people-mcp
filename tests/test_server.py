"""End-to-end FastMCP server tests: tool schemas, caller binding, and live tool calls."""
import asyncio
import json

import pytest

from people_mcp.audit import verify_chain
from people_mcp.server import create_server

EXPECTED_TOOLS = {
    "whoami",
    "list_org_units",
    "headcount",
    "pay_summary",
    "attrition",
    "occupation_mix",
    "tenure_distribution",
    "compare_units",
    "propose_reorg_eib",
    "propose_org_change",
}


def test_mcp_registers_all_tools_with_no_caller_or_scope_arguments(service, comp):
    mcp = create_server(service, comp)
    tools = asyncio.run(mcp.list_tools())
    assert {t.name for t in tools} == EXPECTED_TOOLS
    forbidden = {"caller", "principal", "role", "scope", "scope_column", "scope_value"}
    for tool in tools:
        props = set(tool.inputSchema.get("properties", {}))
        assert props.isdisjoint(forbidden), f"{tool.name} exposes forbidden args {props & forbidden}"


def test_mcp_whoami_is_audited(service, hrbp, tmp_audit):
    mcp = create_server(service, hrbp)
    content, payload = asyncio.run(mcp.call_tool("whoami", {}))
    assert payload["id"] == "census_hrbp"
    assert payload["can_propose_reorg"] is True
    ok, n = verify_chain(tmp_audit)
    assert ok and n == 1
    entry = json.loads(tmp_audit.read_text().splitlines()[0])
    assert entry["tool"] == "whoami" and entry["denied"] is None


def test_mcp_headcount_redacts_pay_for_manager_and_audits(service, manager, tmp_audit):
    mcp = create_server(service, manager)
    _, payload = asyncio.run(mcp.call_tool("headcount", {"group_by": ["occupation_group"], "include_pay": True}))
    assert payload["redacted_fields"] == ["median_annual_pay"]
    assert all(r["median_annual_pay"] in ("REDACTED", None) for r in payload["rows"])
    ok, n = verify_chain(tmp_audit)
    assert ok and n == 1


def test_mcp_refuses_pay_summary_for_manager_and_logs_denial(service, manager, tmp_audit):
    mcp = create_server(service, manager)
    with pytest.raises(Exception, match="cannot view compensation"):
        asyncio.run(mcp.call_tool("pay_summary", {}))
    ok, n = verify_chain(tmp_audit)
    assert ok and n == 1
    entry = json.loads(tmp_audit.read_text().splitlines()[0])
    assert entry["tool"] == "pay_summary" and entry["denied"].startswith("access:")


def test_analytics_tools_are_served_over_mcp_with_the_role_bound_outside():
    """The Federal Brief's agent reads data through this server, so its contract is tested without the warehouse."""
    from people_mcp.analytics.chat import DATA_TOOLS
    from people_mcp.analytics.governance import AnalyticsAccessDenied, get_role
    from people_mcp.server import call_analytics_tool, create_analytics_server
    from mcp.shared.memory import create_connected_server_and_client_session

    seen = []

    def query(role, name, args):
        seen.append((role.id, name, args))
        if name == "query_pay_analysis":
            raise AnalyticsAccessDenied("no pay access")
        if name == "run_governed_sql":
            raise ValueError("bad sql")
        return {"rows": [{"name": "NOAA", "headcount": 9872, "pay": None}]}

    server = create_analytics_server(get_role("noaa_manager"), DATA_TOOLS, query)

    async def listed():
        async with create_connected_server_and_client_session(server) as client:
            return (await client.list_tools()).tools

    tools = asyncio.run(listed())
    assert len(tools) == 16 and "attach_visual" not in {t.name for t in tools}
    for tool in tools:
        assert tool.inputSchema["type"] == "object"
        assert {"role", "role_id", "caller", "scope"}.isdisjoint(tool.inputSchema["properties"])

    # A role smuggled in as an argument is only an argument. The bound role is what the query receives.
    assert call_analytics_tool(server, "query_workforce_summary", {"role_id": "enterprise_analyst"}) == (
        {"rows": [{"name": "NOAA", "headcount": 9872, "pay": None}]}, False)
    assert call_analytics_tool(server, "query_pay_analysis", {}) == ({"error": "no pay access", "access_denied": True}, True)
    assert call_analytics_tool(server, "run_governed_sql", {"sql": "x"}) == ({"error": "bad sql", "access_denied": False}, True)
    assert {role for role, _, _ in seen} == {"noaa_manager"}
