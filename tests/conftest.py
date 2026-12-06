"""Shared pytest fixtures wired through the same PeopleService boundary used by MCP."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from people_mcp.audit import AuditLog
from people_mcp.rbac import get_principal
from people_mcp.repository import WorkforceRepository
from people_mcp.service import PeopleService
from people_mcp.staging import StagedChangeStore

DB = Path(
    os.environ.get("PEOPLE_MCP_DB", Path(__file__).resolve().parent.parent / "data" / "people.duckdb")
)


# CI sets PEOPLE_MCP_REQUIRE_DB=1: a missing database or any skipped test fails the run,
# so a green check always means every test executed.
REQUIRE_DB = os.environ.get("PEOPLE_MCP_REQUIRE_DB") == "1"


@pytest.fixture(scope="session")
def repo():
    if not DB.exists():
        if REQUIRE_DB:
            pytest.fail(f"{DB} missing and PEOPLE_MCP_REQUIRE_DB=1")
        pytest.skip("data/people.duckdb missing; run `make data` or `make fixture`")
    return WorkforceRepository(DB)


def pytest_sessionfinish(session, exitstatus):
    if not REQUIRE_DB:
        return
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    skipped = len(reporter.stats.get("skipped", [])) if reporter else 0
    if skipped:
        print(f"\nPEOPLE_MCP_REQUIRE_DB=1: {skipped} test(s) skipped; failing the run")
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


@pytest.fixture(autouse=True)
def tmp_audit(tmp_path, monkeypatch):
    path = tmp_path / "audit.jsonl"
    monkeypatch.setenv("PEOPLE_MCP_AUDIT", str(path))
    monkeypatch.setenv("PEOPLE_MCP_OUT", str(tmp_path / "eib"))
    monkeypatch.setenv("PEOPLE_MCP_STAGING", str(tmp_path / "staged_changes.sqlite"))
    return path


@pytest.fixture
def service(repo, tmp_audit, tmp_path):
    return PeopleService(
        repo=repo,
        audit_log=AuditLog(tmp_audit),
        eib_out_dir=tmp_path / "eib",
        staging=StagedChangeStore(tmp_path / "staged_changes.sqlite"),
    )


@pytest.fixture
def hrbp():
    return get_principal("census_hrbp")


@pytest.fixture
def comp():
    return get_principal("commerce_comp")


@pytest.fixture
def manager():
    return get_principal("noaa_manager")


@pytest.fixture
def bls():
    return get_principal("bls_hrbp")


@pytest.fixture
def call(service):
    """Invoke a PeopleService method through the audited application boundary."""
    def _call(name, principal, **kwargs):
        return getattr(service, name)(principal, **kwargs)
    return _call
