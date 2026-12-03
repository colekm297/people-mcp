"""Workday-style reorg proposal -> DRAFT EIB spreadsheet for human HRIS review.

This module never loads anything into any external system. When validation
passes with no FAIL checks, it writes three local files for human review:
    change_organization_assignments_DRAFT.csv
    validation_report.json
    diff.json

Column names are generic, taken from public descriptions of a Workday
"Change Organization Assignments" EIB load. OPM data has no worker or position
IDs and no manager tree, so rows are keyed by position group (occupational
series + duty state) and Worker/Position remain placeholders for HRIS admins.
"""
from __future__ import annotations

import csv
import hashlib
import json
import re
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from .config import Settings
from .domain import MIN_CELL, AccessDenied, Principal
from .privacy import suppress_scalar
from .rbac import require_reorg_access
from .repository import WorkforceRepository

TO_RESOLVE = "TO BE RESOLVED BY HRIS"
ALLOWED_REASONS = ("Reorganization", "Realignment", "Consolidation", "Transfer of Function")
EIB_COLUMNS = [
    "Spreadsheet Key",
    "Effective Date",
    "Worker",
    "Position",
    "Current Organization",
    "Proposed Organization",
    "Organization Type",
    "Reason",
    "Selection Criteria",
    "Headcount In Group",
    "Load Status",
]
SELECTION_KEYS = frozenset(
    {"occupation_series", "duty_state", "grade", "supervisory_status", "work_schedule"}
)
NEW_ORG_RE = re.compile(r"^[A-Za-z0-9 &,.'()/-]{3,80}$")


def propose_reorg_eib(
    repo: WorkforceRepository,
    principal: Principal,
    *,
    source_sub_agency: str,
    target_org: str,
    effective_date: str,
    selection: dict[str, Any] | None = None,
    reason: str = "Reorganization",
    as_of: str | None = None,
    write_files: bool = True,
    out_root: Path | None = None,
) -> dict[str, Any]:
    """Validate a proposed reorg and produce draft EIB artifacts without loading anything."""
    _enforce_preconditions(repo, principal, source_sub_agency, target_org, selection)
    clean_selection = selection or {}
    period = repo.resolve_period(as_of)

    checks: list[dict[str, str]] = [
        _check("source_in_scope", "PASS", f"{source_sub_agency} {repo.sub_agency_name(source_sub_agency)}")
    ]

    target_is_existing = repo.has_sub_agency(target_org)
    checks.extend(_validate_target(repo, principal, source_sub_agency, target_org, target_is_existing))

    eff_date, date_check = _validate_effective_date(effective_date)
    checks.append(date_check)
    checks.append(_validate_reason(reason))

    groups = repo.select_position_groups(
        principal,
        source_sub_agency=source_sub_agency,
        selection=clean_selection,
        period=period,
    )
    moving = sum(g["n"] for g in groups)
    supervisors = sum(g["n_sup"] or 0 for g in groups)
    checks.extend(_validate_selection_counts(moving, len(groups), supervisors, period))

    eff_str = str(eff_date) if eff_date else effective_date
    src_label = f"{source_sub_agency} {repo.sub_agency_name(source_sub_agency)}"
    target_label = (
        f"{target_org} {repo.sub_agency_name(target_org)}" if target_is_existing else target_org
    )
    rows, small_count = _build_draft_rows(
        groups=groups,
        eff_str=eff_str,
        src_label=src_label,
        target_label=target_label,
        target_is_existing=target_is_existing,
        reason=reason,
        selection=clean_selection,
    )

    diff = _build_diff(
        repo=repo,
        principal=principal,
        source_sub_agency=source_sub_agency,
        src_label=src_label,
        target_org=target_org,
        target_label=target_label,
        target_is_existing=target_is_existing,
        groups=groups,
        moving=moving,
        period=period,
    )

    status = "BLOCKED" if any(c["status"] == "FAIL" for c in checks) else "READY_FOR_HRIS_REVIEW"
    proposal_id = hashlib.sha256(
        json.dumps(
            [principal.id, source_sub_agency, target_org, effective_date, clean_selection, reason, period],
            sort_keys=True,
        ).encode()
    ).hexdigest()[:12]

    report = {
        "proposal_id": proposal_id,
        "status": status,
        "loaded": False,
        "label": (
            "DRAFT PROPOSAL for HRIS admin review. Workday-style EIB template from public "
            "documentation. Not loaded into any system."
        ),
        "requested_by": principal.as_dict(),
        "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source_sub_agency": source_sub_agency,
        "target_org": target_org,
        "effective_date": effective_date,
        "reason": reason,
        "selection": clean_selection,
        "positions_moving": suppress_scalar(moving),
        "checks": checks,
    }

    files: dict[str, str] = {}
    if write_files:
        base_dir = out_root or Settings.from_env().eib_out_dir
        files = _write_artifacts(base_dir / proposal_id, proposal_id, report, diff, rows, status)

    eib_rows = [dict(zip(EIB_COLUMNS, r)) for r in rows] if status != "BLOCKED" else []
    return {
        "proposal": report,
        "diff": diff,
        "eib_columns": EIB_COLUMNS,
        "eib_rows": eib_rows,
        "files": files,
        "suppressed_cells": small_count,
        "redacted_fields": [],
    }


def _check(name: str, status: str, detail: str) -> dict[str, str]:
    return {"check": name, "status": status, "detail": detail}


def _enforce_preconditions(
    repo: WorkforceRepository,
    principal: Principal,
    source_sub_agency: str,
    target_org: str,
    selection: dict[str, Any] | None,
) -> None:
    require_reorg_access(principal)
    if not isinstance(source_sub_agency, str) or not repo.has_sub_agency(source_sub_agency):
        raise ValueError(f"unknown source sub_agency {source_sub_agency!r}")
    if not repo.sub_in_scope(principal, source_sub_agency):
        raise AccessDenied(
            f"source {source_sub_agency} is outside caller scope "
            f"{principal.scope_column}={principal.scope_value}"
        )
    if selection is not None and not isinstance(selection, dict):
        raise ValueError("selection must be an object")
    bad_keys = set(selection or {}) - SELECTION_KEYS
    if bad_keys:
        raise ValueError(
            f"selection keys {sorted(bad_keys)} not allowed. Allowed: {sorted(SELECTION_KEYS)}"
        )
    if not isinstance(target_org, str):
        raise ValueError("target_org must be a string")


def _validate_target(
    repo: WorkforceRepository,
    principal: Principal,
    source_sub_agency: str,
    target_org: str,
    target_is_existing: bool,
) -> list[dict[str, str]]:
    if target_org == source_sub_agency:
        return [_check("target_differs_from_source", "FAIL", "target equals source")]
    if target_is_existing:
        out = [_check("target_exists", "PASS", f"{target_org} {repo.sub_agency_name(target_org)}")]
        if not repo.sub_in_scope(principal, target_org):
            out.append(
                _check(
                    "target_owner_approval",
                    "WARN",
                    f"{target_org} is outside your scope; its owner must approve before HRIS review",
                )
            )
        if repo.agency_for_sub_agency(target_org) != repo.agency_for_sub_agency(source_sub_agency):
            out.append(
                _check(
                    "cross_agency_move",
                    "WARN",
                    "source and target are in different agencies; this is an inter-agency transfer, not a reorg",
                )
            )
        return out
    if NEW_ORG_RE.match(target_org):
        return [
            _check(
                "target_exists",
                "WARN",
                f"'{target_org}' is not an existing sub-agency; HRIS must create the organization before any load",
            )
        ]
    return [
        _check(
            "target_exists",
            "FAIL",
            "target is neither an existing sub_agency code nor a valid new org name",
        )
    ]


def _validate_effective_date(effective_date: str) -> tuple[date | None, dict[str, str]]:
    try:
        eff = date.fromisoformat(effective_date)
    except (TypeError, ValueError):
        return None, _check(
            "effective_date", "FAIL", f"{effective_date!r} is not an ISO date (YYYY-MM-DD)"
        )
    today = date.today()
    if eff <= today:
        return eff, _check("effective_date", "FAIL", f"{eff} is not in the future")
    if (eff - today).days > 366:
        return eff, _check("effective_date", "FAIL", f"{eff} is more than a year out")
    return eff, _check("effective_date", "PASS", str(eff))


def _validate_reason(reason: str) -> dict[str, str]:
    if reason in ALLOWED_REASONS:
        return _check("reason", "PASS", reason)
    return _check("reason", "FAIL", f"reason must be one of {list(ALLOWED_REASONS)}")


def _validate_selection_counts(
    moving: int, n_groups: int, supervisors: int, period: str
) -> list[dict[str, str]]:
    checks: list[dict[str, str]] = []
    if moving == 0:
        checks.append(_check("selection_non_empty", "FAIL", "selection matches no positions"))
    elif moving < MIN_CELL:
        checks.append(
            _check(
                "selection_size",
                "FAIL",
                f"selection is under {MIN_CELL} people; too small to share. An HRIS admin must handle it directly",
            )
        )
    else:
        checks.append(
            _check("selection_size", "PASS", f"{moving} positions in {n_groups} position groups as of {period}")
        )
    if supervisors:
        checks.append(
            _check(
                "supervisory_positions",
                "WARN",
                f"{_supervisor_count_text(moving, supervisors)} supervisory positions move; "
                "HRIS must assign managers in the new structure",
            )
        )
    checks.append(
        _check(
            "worker_ids",
            "INFO",
            "source data has no worker or position IDs; Worker and Position are left for HRIS to resolve",
        )
    )
    return checks


def _supervisor_count_text(moving: int, supervisors: int) -> str:
    """Show the supervisor count only when it and the non-supervisor remainder
    are both safe, so neither can be read off or recovered by subtraction."""
    rest = moving - supervisors
    if supervisors >= MIN_CELL and (rest == 0 or rest >= MIN_CELL):
        return str(supervisors)
    return "some"


def _build_draft_rows(
    *,
    groups: list[dict[str, Any]],
    eff_str: str,
    src_label: str,
    target_label: str,
    target_is_existing: bool,
    reason: str,
    selection: dict[str, Any],
) -> tuple[list[list[Any]], int]:
    big = [g for g in groups if g["n"] >= MIN_CELL]
    small = [g for g in groups if g["n"] < MIN_CELL]
    org_type = "Existing" if target_is_existing else "New (to be created)"
    sel_prefix = "; ".join(f"{k}={v}" for k, v in sorted(selection.items()))

    rows: list[list[Any]] = []
    for idx, grp in enumerate(big, start=1):
        crit = (
            f"occupational_series={grp['occupational_series_code']} "
            f"({grp['occupational_series']}); duty_state={grp['duty_state']}"
        )
        rows.append(
            [
                idx,
                eff_str,
                TO_RESOLVE,
                TO_RESOLVE,
                src_label,
                target_label,
                org_type,
                reason,
                f"{sel_prefix}; {crit}" if sel_prefix else crit,
                grp["n"],
                "DRAFT - NOT LOADED",
            ]
        )

    if small:
        small_n = sum(g["n"] for g in small)
        crit = (
            (f"{sel_prefix}; " if sel_prefix else "")
            + f"remaining {len(small)} position groups (each under {MIN_CELL})"
        )
        rows.append(
            [
                len(rows) + 1,
                eff_str,
                TO_RESOLVE,
                TO_RESOLVE,
                src_label,
                target_label,
                org_type,
                reason,
                crit,
                small_n if small_n >= MIN_CELL else f"<{MIN_CELL}",
                "DRAFT - NOT LOADED",
            ]
        )
    return rows, len(small)


def _build_diff(
    *,
    repo: WorkforceRepository,
    principal: Principal,
    source_sub_agency: str,
    src_label: str,
    target_org: str,
    target_label: str,
    target_is_existing: bool,
    groups: list[dict[str, Any]],
    moving: int,
    period: str,
) -> dict[str, Any]:
    src_before = repo.sub_agency_headcount(principal, sub_agency=source_sub_agency, period=period)
    target_visible = (not target_is_existing) or repo.sub_in_scope(principal, target_org)
    tgt_before = (
        repo.sub_agency_headcount(principal, sub_agency=target_org, period=period)
        if (target_is_existing and target_visible)
        else 0
    )

    series_totals: dict[str, int] = {}
    for grp in groups:
        key = f"{grp['occupational_series_code']} {grp['occupational_series']}"
        series_totals[key] = series_totals.get(key, 0) + grp["n"]
    top_series = [
        {"occupational_series": k, "moving": v}
        for k, v in sorted(series_totals.items(), key=lambda kv: -kv[1])
        if v >= MIN_CELL
    ][:10]

    moving_cell = suppress_scalar(moving)
    return {
        "as_of": period,
        "source": {
            "org": src_label,
            "before": suppress_scalar(src_before),
            # A hidden move must also hide "after", or before - after recovers it.
            "after": suppress_scalar(src_before - moving) if moving_cell else None,
            "change": -moving_cell if moving_cell else None,
        },
        "target": (
            {
                "org": target_label,
                "before": suppress_scalar(tgt_before),
                "after": suppress_scalar(tgt_before + moving) if moving_cell else None,
                "change": moving_cell,
            }
            if target_visible
            else {
                "org": target_label,
                "before": "OUTSIDE CALLER SCOPE",
                "after": "OUTSIDE CALLER SCOPE",
                "change": moving_cell,
            }
        ),
        "top_series_moving": top_series,
    }


def _write_artifacts(
    dest_dir: Path,
    proposal_id: str,
    report: dict[str, Any],
    diff: dict[str, Any],
    rows: list[list[Any]],
    status: str,
) -> dict[str, str]:
    dest_dir.mkdir(parents=True, exist_ok=True)
    report_path = dest_dir / "validation_report.json"
    diff_path = dest_dir / "diff.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    diff_path.write_text(json.dumps(diff, indent=2), encoding="utf-8")

    files = {"validation_report": str(report_path), "diff": str(diff_path)}
    if status != "BLOCKED":
        csv_path = dest_dir / "change_organization_assignments_DRAFT.csv"
        with open(csv_path, "w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow([f"# DRAFT for HRIS review. Not loaded. proposal_id={proposal_id}"])
            writer.writerow(EIB_COLUMNS)
            writer.writerows(rows)
        files["eib_draft_csv"] = str(csv_path)
    return files
