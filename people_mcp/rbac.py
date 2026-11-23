"""Principal loading and deterministic role-based access control predicates.

Roles are modeled on Workday security concepts (constrained security groups on
organizations plus domain policies for compensation). Nothing here connects to
Workday, and nothing about access is ever delegated to the language model.
"""
from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path

from .config import Settings
from .domain import AccessDenied, Principal, ROLES


def load_principals(path: Path | None = None) -> dict[str, Principal]:
    """Load and validate demo principals from JSON."""
    target = path or Settings.from_env().principals_path
    raw = json.loads(target.read_text(encoding="utf-8"))
    principals: dict[str, Principal] = {}
    for pid, spec in raw.items():
        if pid.startswith("_"):
            continue
        role_name = spec["role"]
        if role_name not in ROLES:
            raise ValueError(f"principal {pid}: unknown role {role_name!r}")
        role = ROLES[role_name]
        scope_items = list(spec["scope"].items())
        if len(scope_items) != 1:
            raise ValueError(f"principal {pid}: scope must define exactly one org binding")
        col, val = scope_items[0]
        if col != role.scope_level:
            raise ValueError(
                f"principal {pid}: role {role.name} must be scoped on {role.scope_level}, not {col}"
            )
        principals[pid] = Principal(
            id=pid,
            role=role,
            scope_column=col,
            scope_value=str(val),
            description=spec.get("description", ""),
        )
    return principals


def get_principal(principal_id: str, path: Path | None = None) -> Principal:
    principals = load_principals(path)
    if principal_id not in principals:
        raise AccessDenied(f"unknown caller '{principal_id}'")
    return principals[principal_id]


def caller_from_env(path: Path | None = None) -> Principal:
    pid = os.environ.get("PEOPLE_MCP_CALLER")
    if not pid:
        raise AccessDenied(
            "PEOPLE_MCP_CALLER is not set; the server refuses to start without a caller identity"
        )
    return get_principal(pid, path=path)


def is_sub_agency_in_scope(
    principal: Principal,
    sub_agency_code: str,
    sub_to_agency: Mapping[str, str],
) -> bool:
    if principal.scope_column == "sub_agency_code":
        return sub_agency_code == principal.scope_value
    return sub_to_agency.get(sub_agency_code) == principal.scope_value


def is_agency_in_scope(
    principal: Principal,
    agency_code: str,
    sub_to_agency: Mapping[str, str],
) -> bool:
    if principal.scope_column == "agency_code":
        return agency_code == principal.scope_value
    # A sub-agency principal may name its own parent agency; queries remain narrowed to its sub-agency.
    return sub_to_agency.get(principal.scope_value) == agency_code


def require_pay_access(principal: Principal) -> None:
    if not principal.role.can_see_pay:
        raise AccessDenied(f"role {principal.role.name} cannot view compensation")


def require_reorg_access(principal: Principal) -> None:
    if not principal.role.can_propose_reorg:
        raise AccessDenied(f"role {principal.role.name} cannot propose organization changes")
