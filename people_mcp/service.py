"""Audited application service boundary for all People MCP operations.

Every operation (including `whoami`, denials, and validation errors) passes
through `_run_audited` so no code path can bypass the hash-chained audit log.
"""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from .audit import AuditLog
from .config import Settings
from .domain import AccessDenied, Principal
from .eib import propose_reorg_eib
from .repository import WorkforceRepository


class PeopleService:
    """Orchestrates repository queries, EIB drafting, and mandatory audit logging."""

    def __init__(
        self,
        repo: WorkforceRepository,
        audit_log: AuditLog | None = None,
        eib_out_dir: Path | None = None,
    ) -> None:
        self.repo = repo
        self.audit = audit_log or AuditLog()
        self._eib_out_dir = eib_out_dir

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> PeopleService:
        cfg = settings or Settings.from_env()
        return cls(
            repo=WorkforceRepository(cfg.db_path),
            audit_log=AuditLog(cfg.audit_log_path),
            eib_out_dir=cfg.eib_out_dir,
        )

    def _run_audited(
        self,
        tool_name: str,
        principal: Principal,
        args: dict[str, Any],
        fn: Callable[[], dict[str, Any]],
    ) -> dict[str, Any]:
        try:
            result = fn()
        except AccessDenied as exc:
            self.audit.record(
                caller=principal.as_dict(),
                tool=tool_name,
                args=args,
                denied=f"access: {exc}",
            )
            raise
        except ValueError as exc:
            self.audit.record(
                caller=principal.as_dict(),
                tool=tool_name,
                args=args,
                denied=f"invalid: {exc}",
            )
            raise

        rows = result.get("rows")
        if rows is None:
            rows = result.get("eib_rows", [])
        self.audit.record(
            caller=principal.as_dict(),
            tool=tool_name,
            args=args,
            rows_returned=len(rows) if isinstance(rows, list) else 0,
            suppressed_cells=int(result.get("suppressed_cells", 0)),
            redacted_fields=list(result.get("redacted_fields", [])),
        )
        result["caller"] = principal.as_dict()
        return result

    def whoami(self, principal: Principal) -> dict[str, Any]:
        return self._run_audited(
            "whoami",
            principal,
            {},
            lambda: {
                **principal.as_dict(),
                "role_description": principal.role.description,
                "can_see_pay": principal.role.can_see_pay,
                "can_propose_reorg": principal.role.can_propose_reorg,
                "employment_snapshots": [self.repo.periods[0], self.repo.periods[-1]],
                "dynamics_months": [self.repo.dyn_periods[0], self.repo.dyn_periods[-1]],
            },
        )

    def list_org_units(self, principal: Principal) -> dict[str, Any]:
        return self._run_audited(
            "list_org_units",
            principal,
            {},
            lambda: self.repo.list_org_units(principal),
        )

    def headcount(
        self,
        principal: Principal,
        *,
        group_by: list[str] | str | None = None,
        filters: dict[str, Any] | None = None,
        as_of: str | None = None,
        include_pay: bool = False,
    ) -> dict[str, Any]:
        args = _non_default_args(
            group_by=group_by, filters=filters, as_of=as_of, include_pay=include_pay
        )
        return self._run_audited(
            "headcount",
            principal,
            args,
            lambda: self.repo.headcount(
                principal,
                group_by=group_by,
                filters=filters,
                as_of=as_of,
                include_pay=include_pay,
            ),
        )

    def pay_summary(
        self,
        principal: Principal,
        *,
        group_by: list[str] | str | None = None,
        filters: dict[str, Any] | None = None,
        as_of: str | None = None,
    ) -> dict[str, Any]:
        args = _non_default_args(group_by=group_by, filters=filters, as_of=as_of)
        return self._run_audited(
            "pay_summary",
            principal,
            args,
            lambda: self.repo.pay_summary(
                principal, group_by=group_by, filters=filters, as_of=as_of
            ),
        )

    def attrition(
        self,
        principal: Principal,
        *,
        group_by: str | list[str] | None = None,
        filters: dict[str, Any] | None = None,
        start: str | None = None,
        end: str | None = None,
    ) -> dict[str, Any]:
        args = _non_default_args(group_by=group_by, filters=filters, start=start, end=end)
        return self._run_audited(
            "attrition",
            principal,
            args,
            lambda: self.repo.attrition(
                principal, group_by=group_by, filters=filters, start=start, end=end
            ),
        )

    def occupation_mix(
        self,
        principal: Principal,
        *,
        filters: dict[str, Any] | None = None,
        as_of: str | None = None,
        level: str = "series",
        top_n: int = 15,
    ) -> dict[str, Any]:
        args = _non_default_args(filters=filters, as_of=as_of, level=level, top_n=top_n)
        return self._run_audited(
            "occupation_mix",
            principal,
            args,
            lambda: self.repo.occupation_mix(
                principal, filters=filters, as_of=as_of, level=level, top_n=top_n
            ),
        )

    def tenure_distribution(
        self,
        principal: Principal,
        *,
        filters: dict[str, Any] | None = None,
        as_of: str | None = None,
    ) -> dict[str, Any]:
        args = _non_default_args(filters=filters, as_of=as_of)
        return self._run_audited(
            "tenure_distribution",
            principal,
            args,
            lambda: self.repo.tenure_distribution(principal, filters=filters, as_of=as_of),
        )

    def compare_units(
        self,
        principal: Principal,
        *,
        units: list[str],
        as_of: str | None = None,
    ) -> dict[str, Any]:
        args = _non_default_args(units=units, as_of=as_of)
        return self._run_audited(
            "compare_units",
            principal,
            args,
            lambda: self.repo.compare_units(principal, units=units, as_of=as_of),
        )

    def propose_reorg_eib(
        self,
        principal: Principal,
        *,
        source_sub_agency: str,
        target_org: str,
        effective_date: str,
        selection: dict[str, Any] | None = None,
        reason: str = "Reorganization",
        as_of: str | None = None,
        write_files: bool = True,
    ) -> dict[str, Any]:
        args = _non_default_args(
            source_sub_agency=source_sub_agency,
            target_org=target_org,
            effective_date=effective_date,
            selection=selection,
            reason=reason,
            as_of=as_of,
            write_files=write_files,
        )
        return self._run_audited(
            "propose_reorg_eib",
            principal,
            args,
            lambda: propose_reorg_eib(
                self.repo,
                principal,
                source_sub_agency=source_sub_agency,
                target_org=target_org,
                effective_date=effective_date,
                selection=selection,
                reason=reason,
                as_of=as_of,
                write_files=write_files,
                out_root=self._eib_out_dir,
            ),
        )


def _non_default_args(**kwargs: Any) -> dict[str, Any]:
    return {k: v for k, v in kwargs.items() if v is not None}
