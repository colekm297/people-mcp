"""Shared pytest fixtures wired through the same PeopleService boundary used by MCP."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from people_mcp.audit import AuditLog
from people_mcp.rbac import get_principal
from people_mcp.repository import WorkforceRepository
from people_mcp.service import PeopleService

DB = Path(
    os.environ.get("PEOPLE_MCP_DB", Path(__file__).resolve().parent.parent / "data" / "people.duckdb")
)


@pytest.fixture(scope="session")
def repo():
    if not DB.exists():
        pytest.skip("data/people.duckdb missing; run `make data`")
    return WorkforceRepository(DB)


@pytest.fixture(autouse=True)
def tmp_audit(tmp_path, monkeypatch):
    path = tmp_path / "audit.jsonl"
    monkeypatch.setenv("PEOPLE_MCP_AUDIT", str(path))
    monkeypatch.setenv("PEOPLE_MCP_OUT", str(tmp_path / "eib"))
    return path


@pytest.fixture
def service(repo, tmp_audit, tmp_path):
    return PeopleService(repo=repo, audit_log=AuditLog(tmp_audit), eib_out_dir=tmp_path / "eib")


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
