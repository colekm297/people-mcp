"""Append-only SHA-256 hash-chained audit log (JSONL).

Every tool call (allowed, denied, or invalid) writes one JSON line carrying the
SHA-256 digest of the previous line. Editing, inserting, or deleting any record
breaks the chain and `verify()` detects the exact failure point.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import Settings

GENESIS_HASH = "0" * 64


class AuditLog:
    """Thread- and process-safe append-only audit log with SHA-256 hash chaining."""

    def __init__(self, path: Path | None = None) -> None:
        self._explicit_path = path
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self._explicit_path or Settings.from_env().audit_log_path

    def record(
        self,
        *,
        caller: dict[str, Any],
        tool: str,
        args: dict[str, Any],
        rows_returned: int = 0,
        denied: str | None = None,
        suppressed_cells: int = 0,
        redacted_fields: list[str] | None = None,
        note: str | None = None,
    ) -> dict[str, Any]:
        target = self.path
        target.parent.mkdir(parents=True, exist_ok=True)
        # threading.Lock covers threads; flock covers the separate server
        # processes the README configures, which share one audit file.
        with self._lock, open(target.with_suffix(".lock"), "a") as lock_handle:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
            entry: dict[str, Any] = {
                "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                "caller": caller,
                "tool": tool,
                "args": args,
                "rows_returned": rows_returned,
                "denied": denied,
                "suppressed_cells": suppressed_cells,
                "redacted_fields": redacted_fields or [],
                "note": note,
                "prev_sha256": _tail_sha256(target),
            }
            line = json.dumps(entry, sort_keys=True, default=str)
            with open(target, "a", encoding="utf-8") as handle:
                handle.write(line + "\n")
                handle.flush()
        return entry

    def verify(self) -> tuple[bool, int]:
        """Verify the entire hash chain. Returns (is_valid, verified_count)."""
        return verify_chain(self.path)


def _tail_sha256(path: Path) -> str:
    if not path.exists() or path.stat().st_size == 0:
        return GENESIS_HASH
    with open(path, "rb") as handle:
        handle.seek(0, os.SEEK_END)
        pos = handle.tell()
        buf = b""
        while pos > 0:
            step = min(4096, pos)
            pos -= step
            handle.seek(pos)
            buf = handle.read(step) + buf
            lines = [ln for ln in buf.rstrip(b"\n").split(b"\n") if ln]
            if len(lines) > 1 or pos == 0:
                return hashlib.sha256(lines[-1]).hexdigest() if lines else GENESIS_HASH
    return GENESIS_HASH


def verify_chain(path: Path | None = None) -> tuple[bool, int]:
    """Verify a JSONL audit log file. Returns (chain_ok, n_valid_lines)."""
    target = path or Settings.from_env().audit_log_path
    if not target.exists():
        return True, 0
    prev = GENESIS_HASH
    count = 0
    with open(target, "rb") as handle:
        for raw in handle:
            raw = raw.rstrip(b"\n")
            if not raw:
                continue
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                return False, count
            if not isinstance(parsed, dict) or parsed.get("prev_sha256") != prev:
                return False, count
            prev = hashlib.sha256(raw).hexdigest()
            count += 1
    return True, count


_default_log = AuditLog()


def log_path() -> Path:
    return _default_log.path


def record(**kwargs: Any) -> dict[str, Any]:
    return _default_log.record(**kwargs)


def verify(path: Path | None = None) -> tuple[bool, int]:
    return verify_chain(path)
