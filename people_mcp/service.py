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
from .eib import _enforce_preconditions, propose_reorg_eib
from .rbac import require_reorg_access
from .repository import WorkforceRepository
from .staging import StagedChangeStore, assert_no_small_counts, validate_idempotency_key


class PeopleService:
    """Orchestrates repository queries, EIB drafting, and mandatory audit logging."""

    def __init__(
        self,
        repo: WorkforceRepository,
        audit_log: AuditLog | None = None,
        eib_out_dir: Path | None = None,
        staging: StagedChangeStore | None = None,
    ) -> None:
        self.repo = repo
        self.audit = audit_log or AuditLog()
        self._eib_out_dir = eib_out_dir
        self._staging = staging

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> PeopleService:
        cfg = settings or Settings.from_env()
        return cls(
            repo=WorkforceRepository(cfg.db_path),
            audit_log=AuditLog(cfg.audit_log_path),
            eib_out_dir=cfg.eib_out_dir,
            staging=StagedChangeStore(cfg.staging_db_path),
        )

    @property
    def staging(self) -> StagedChangeStore:
        if self._staging is None:
            self._staging = StagedChangeStore(Settings.from_env().staging_db_path)
        return self._staging

    def _guarded(
        self,
        tool_name: str,
        principal: Principal,
        args: dict[str, Any],
        fn: Callable[[], dict[str, Any]],
    ) -> dict[str, Any]:
        """Run fn; audit and re-raise any denial or validation error."""
        try:
            return fn()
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

    def _audit_success(
        self,
        tool_name: str,
        principal: Principal,
        args: dict[str, Any],
        result: dict[str, Any],
        note: str | None = None,
    ) -> None:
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
            note=note,
        )

    def _run_audited(
        self,
        tool_name: str,
        principal: Principal,
        args: dict[str, Any],
        fn: Callable[[], dict[str, Any]],
    ) -> dict[str, Any]:
        result = self._guarded(tool_name, principal, args, fn)
        self._audit_success(tool_name, principal, args, result)
        result["caller"] = principal.as_dict()
        return result

    def _run_audited_write(
        self,
        tool_name: str,
        principal: Principal,
        args: dict[str, Any],
        fn: Callable[[Callable[[dict[str, Any]], None]], dict[str, Any]],
    ) -> dict[str, Any]:
        """Like _run_audited, but fn gets a hook that writes the success audit line
        inside the staging transaction, before COMMIT. A write that never reaches
        the store (a BLOCKED proposal) is audited after fn returns."""
        audited = False

        def on_commit(result: dict[str, Any]) -> None:
            nonlocal audited
            self._audit_success(tool_name, principal, args, result, note=_write_note(result))
            audited = True

        result = self._guarded(tool_name, principal, args, lambda: fn(on_commit))
        if not audited:
            self._audit_success(tool_name, principal, args, result, note=_write_note(result))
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

    # ------------------------------------------------------------------ confirm-before-write
    def propose_org_change(
        self,
        principal: Principal,
        *,
        idempotency_key: str,
        source_sub_agency: str,
        target_org: str,
        effective_date: str,
        selection: dict[str, Any] | None = None,
        reason: str = "Reorganization",
        as_of: str | None = None,
    ) -> dict[str, Any]:
        """Validate an org change and stage it as PENDING_CONFIRMATION. Writes nothing
        to staged_changes; a person must confirm with the returned token."""
        args = _non_default_args(
            idempotency_key=idempotency_key,
            source_sub_agency=source_sub_agency,
            target_org=target_org,
            effective_date=effective_date,
            selection=selection,
            reason=reason,
            as_of=as_of,
        )

        def run(on_commit: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
            validate_idempotency_key(idempotency_key)
            _enforce_preconditions(self.repo, principal, source_sub_agency, target_org, selection)
            period = self.repo.resolve_period(as_of)
            request = {
                "source_sub_agency": source_sub_agency,
                "target_org": target_org,
                "effective_date": effective_date,
                "selection": selection or {},
                "reason": reason,
                "as_of": period,
            }
            draft = propose_reorg_eib(
                self.repo, principal, **{**request, "selection": selection}, write_files=False
            )
            payload = {
                **request,
                "eib_proposal_id": draft["proposal"]["proposal_id"],
                "positions_moving": draft["proposal"]["positions_moving"],
                "checks": draft["proposal"]["checks"],
                "diff": draft["diff"],
                "eib_rows": draft["eib_rows"],
            }
            if draft["proposal"]["status"] == "BLOCKED":
                # Nothing to confirm: no row, no token. Counts were already suppressed by eib.py.
                assert_no_small_counts(payload)
                return {"status": "BLOCKED", "staged": False, **payload,
                        "suppressed_cells": draft["suppressed_cells"]}
            result = self.staging.stage_proposal(
                principal_id=principal.id,
                idempotency_key=idempotency_key,
                request=request,
                build_payload=lambda: payload,
                on_commit=on_commit,
            )
            result["staged"] = False
            result["next_step"] = (
                "A person must review this proposal and run "
                f"`people-mcp-confirm confirm {result['proposal_id']} <confirmation_token>`. "
                "The agent cannot confirm it: no MCP tool commits a change."
            )
            return result

        return self._run_audited_write("propose_org_change", principal, args, run)

    def confirm_org_change(
        self,
        principal: Principal,
        *,
        proposal_id: str,
        confirmation_token: str,
    ) -> dict[str, Any]:
        """Commit a confirmed proposal to staged_changes exactly once. Not exposed over MCP."""
        # The token is a secret step-proof; it is never written to the audit log.
        args = {"proposal_id": proposal_id}

        def authorize(payload: dict[str, Any]) -> None:
            require_reorg_access(principal)
            source = payload["source_sub_agency"]
            if not self.repo.sub_in_scope(principal, source):
                raise AccessDenied(
                    f"source {source} is outside caller scope "
                    f"{principal.scope_column}={principal.scope_value}"
                )

        def run(on_commit: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
            return self.staging.confirm(
                principal_id=principal.id,
                proposal_id=proposal_id,
                confirmation_token=confirmation_token,
                authorize=authorize,
                on_commit=on_commit,
            )

        return self._run_audited_write("confirm_org_change", principal, args, run)

    def get_org_change(self, principal: Principal, *, proposal_id: str) -> dict[str, Any]:
        """Show a stored proposal (without its token) to a person deciding whether to confirm."""

        def run() -> dict[str, Any]:
            require_reorg_access(principal)
            found = self.staging.get(proposal_id) if isinstance(proposal_id, str) else None
            if found is None:
                raise ValueError(f"unknown proposal_id {proposal_id!r}")
            if not self.repo.sub_in_scope(principal, found["source_sub_agency"]):
                raise AccessDenied(f"proposal {proposal_id} is outside caller scope")
            return found

        return self._run_audited("get_org_change", principal, {"proposal_id": proposal_id}, run)


def _write_note(result: dict[str, Any]) -> str:
    if result.get("status") == "BLOCKED":
        return "blocked by validation; nothing staged"
    verb = "idempotent replay" if result.get("replayed") else "new"
    return (
        f"{verb}: proposal_id={result.get('proposal_id')} status={result.get('status')} "
        f"payload_sha256={result.get('payload_sha256')}"
        + (f" change_id={result['change_id']}" if "change_id" in result else "")
    )


def _non_default_args(**kwargs: Any) -> dict[str, Any]:
    return {k: v for k, v in kwargs.items() if v is not None}
