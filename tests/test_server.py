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
