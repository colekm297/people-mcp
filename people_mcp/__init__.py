"""People MCP: access-controlled workforce analytics MCP server over real OPM data."""
from __future__ import annotations

from .audit import AuditLog, verify_chain
from .config import Settings
from .domain import MIN_CELL, REDACTED, ROLES, AccessDenied, Principal, RolePolicy
from .repository import WorkforceRepository
from .service import PeopleService

__all__ = [
    "AccessDenied",
    "AuditLog",
    "MIN_CELL",
    "PeopleService",
    "Principal",
    "REDACTED",
    "ROLES",
    "RolePolicy",
    "Settings",
    "WorkforceRepository",
    "verify_chain",
]
