"""Confirm-before-write staging for organization changes.

An agent may *propose* an organization change. Nothing is written to the staged
changes table until a person confirms that exact proposal with its one-time
confirmation token. The base OPM DuckDB is opened read-only everywhere and is
never touched: staged changes live in a separate SQLite file.

Guarantees, each covered by tests/test_staged_writes.py:

* Idempotency: a proposal is keyed by (principal_id, idempotency_key). A retry
  with the same key and the same request returns the stored proposal instead of
  creating a second one. The same key with a different request is refused.
* Single apply: staged_changes.proposal_id is UNIQUE, and confirmation runs in a
  `BEGIN IMMEDIATE` transaction, so concurrent or repeated confirmations write
  one row at most.
* Audit before commit: the success audit line is written inside the SQLite
  transaction, before COMMIT. If the audit write fails, the transaction rolls
  back, so no staged row can exist without its audit record.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .domain import MIN_CELL, AccessDenied

PENDING = "PENDING_CONFIRMATION"
CONFIRMED = "CONFIRMED"
LOAD_STATUS = "STAGED - NOT LOADED"
IDEMPOTENCY_KEY_RE = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")

_SCHEMA = """
create table if not exists proposals (
    proposal_id        text primary key,
    principal_id       text not null,
    idempotency_key    text not null,
    request_sha256     text not null,
    payload_json       text not null,
    payload_sha256     text not null,
    confirmation_token text not null,
    status             text not null check (status in ('PENDING_CONFIRMATION', 'CONFIRMED')),
    created_utc        text not null,
    confirmed_utc      text,
    confirmed_by       text,
    unique (principal_id, idempotency_key)
);
create table if not exists staged_changes (
    change_id      integer primary key autoincrement,
    proposal_id    text not null unique references proposals(proposal_id),
    payload_json   text not null,
    payload_sha256 text not null,
    staged_by      text not null,
    staged_utc     text not null,
    load_status    text not null
);
"""


class IdempotencyConflict(ValueError):
    """The idempotency key was already used for a different request."""


class ConfirmationMismatch(AccessDenied):
    """The confirmation token does not match the proposal."""


class DisclosureError(RuntimeError):
    """A count under MIN_CELL reached a staged payload. Fails closed."""


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def sha256_hex(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def validate_idempotency_key(key: Any) -> str:
    if not isinstance(key, str) or not IDEMPOTENCY_KEY_RE.match(key):
        raise ValueError("idempotency_key must be 8..128 chars of [A-Za-z0-9._:-]")
    return key


def assert_no_small_counts(payload: dict[str, Any]) -> None:
    """Refuse to stage or return a payload that carries any count in 1..MIN_CELL-1."""

    def check(label: str, value: Any) -> None:
        if isinstance(value, bool) or not isinstance(value, int):
            return
        if 0 < abs(value) < MIN_CELL:
            raise DisclosureError(f"{label}={value} is under the {MIN_CELL}-person threshold")

    check("positions_moving", payload.get("positions_moving"))
    diff = payload.get("diff") or {}
    for side in ("source", "target"):
        for field in ("before", "after", "change"):
            check(f"diff.{side}.{field}", (diff.get(side) or {}).get(field))
    for row in diff.get("top_series_moving") or []:
        check("diff.top_series_moving", row.get("moving"))
    for row in payload.get("eib_rows") or []:
        check("eib_rows.Headcount In Group", row.get("Headcount In Group"))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class StagedChangeStore:
    """SQLite-backed proposals and staged_changes tables, safe across processes."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as con:
            con.executescript(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        con.row_factory = sqlite3.Row
        con.execute("pragma foreign_keys = on")
        return con

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        con = self._connect()
        try:
            con.execute("begin immediate")
            try:
                yield con
            except BaseException:
                con.execute("rollback")
                raise
            con.execute("commit")
        finally:
            con.close()

    # ------------------------------------------------------------------ propose
    def stage_proposal(
        self,
        *,
        principal_id: str,
        idempotency_key: str,
        request: dict[str, Any],
        build_payload: Callable[[], dict[str, Any]],
        on_commit: Callable[[dict[str, Any]], None],
    ) -> dict[str, Any]:
        """Create a PENDING proposal, or replay the one already stored under this key."""
        request_sha = sha256_hex(request)
        with self._tx() as con:
            row = con.execute(
                "select * from proposals where principal_id = ? and idempotency_key = ?",
                [principal_id, idempotency_key],
            ).fetchone()
            if row is not None:
                if row["request_sha256"] != request_sha:
                    raise IdempotencyConflict(
                        f"idempotency_key {idempotency_key!r} was already used for a different request"
                    )
                result = self._proposal_result(row, replayed=True)
            else:
                payload = build_payload()
                assert_no_small_counts(payload)
                proposal_id = "chg_" + hashlib.sha256(
                    f"{principal_id}\0{idempotency_key}".encode()
                ).hexdigest()[:16]
                con.execute(
                    "insert into proposals (proposal_id, principal_id, idempotency_key, request_sha256, "
                    "payload_json, payload_sha256, confirmation_token, status, created_utc) "
                    "values (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [
                        proposal_id,
                        principal_id,
                        idempotency_key,
                        request_sha,
                        canonical_json(payload),
                        sha256_hex(payload),
                        secrets.token_urlsafe(24),
                        PENDING,
                        _now(),
                    ],
                )
                row = con.execute(
                    "select * from proposals where proposal_id = ?", [proposal_id]
                ).fetchone()
                result = self._proposal_result(row, replayed=False)
            on_commit(result)
        return result

    # ------------------------------------------------------------------ confirm
    def confirm(
        self,
        *,
        principal_id: str,
        proposal_id: str,
        confirmation_token: str,
        authorize: Callable[[dict[str, Any]], None],
        on_commit: Callable[[dict[str, Any]], None],
    ) -> dict[str, Any]:
        """Commit a PENDING proposal to staged_changes exactly once."""
        if not isinstance(proposal_id, str) or not isinstance(confirmation_token, str):
            raise ValueError("proposal_id and confirmation_token must be strings")
        with self._tx() as con:
            row = con.execute("select * from proposals where proposal_id = ?", [proposal_id]).fetchone()
            if row is None:
                raise ValueError(f"unknown proposal_id {proposal_id!r}")
            # Scope and role first, so an out-of-scope caller learns nothing from token checks.
            authorize(json.loads(row["payload_json"]))
            if not hmac.compare_digest(row["confirmation_token"], confirmation_token):
                raise ConfirmationMismatch(f"confirmation token does not match proposal {proposal_id}")

            replayed = row["status"] == CONFIRMED
            if not replayed:
                now = _now()
                con.execute(
                    "insert into staged_changes (proposal_id, payload_json, payload_sha256, staged_by, "
                    "staged_utc, load_status) values (?, ?, ?, ?, ?, ?)",
                    [proposal_id, row["payload_json"], row["payload_sha256"], principal_id, now, LOAD_STATUS],
                )
                con.execute(
                    "update proposals set status = ?, confirmed_utc = ?, confirmed_by = ? "
                    "where proposal_id = ? and status = ?",
                    [CONFIRMED, now, principal_id, proposal_id, PENDING],
                )
            change = con.execute(
                "select * from staged_changes where proposal_id = ?", [proposal_id]
            ).fetchone()
            result = {
                "proposal_id": proposal_id,
                "status": CONFIRMED,
                "replayed": replayed,
                "change_id": change["change_id"],
                "payload_sha256": change["payload_sha256"],
                "staged_by": change["staged_by"],
                "staged_utc": change["staged_utc"],
                "load_status": change["load_status"],
                "loaded": False,
            }
            on_commit(result)
        return result

    # ------------------------------------------------------------------ read
    def get(self, proposal_id: str) -> dict[str, Any] | None:
        with self._connect() as con:
            row = con.execute("select * from proposals where proposal_id = ?", [proposal_id]).fetchone()
        if row is None:
            return None
        out = self._proposal_result(row, replayed=False, include_token=False)
        out.pop("replayed")
        out["confirmed_by"] = row["confirmed_by"]
        out["confirmed_utc"] = row["confirmed_utc"]
        return out

    def counts(self) -> dict[str, int]:
        with self._connect() as con:
            return {
                "proposals": con.execute("select count(*) from proposals").fetchone()[0],
                "staged_changes": con.execute("select count(*) from staged_changes").fetchone()[0],
            }

    @staticmethod
    def _proposal_result(
        row: sqlite3.Row, *, replayed: bool, include_token: bool = True
    ) -> dict[str, Any]:
        out: dict[str, Any] = {
            "proposal_id": row["proposal_id"],
            "status": row["status"],
            "replayed": replayed,
            "idempotency_key": row["idempotency_key"],
            "payload_sha256": row["payload_sha256"],
            "created_utc": row["created_utc"],
            **json.loads(row["payload_json"]),
        }
        if include_token and row["status"] == PENDING:
            out["confirmation_token"] = row["confirmation_token"]
        return out
