"""SQLite persistence for pinned dashboard visuals, chat sessions, and the $5/mo API spend cap."""
from __future__ import annotations

import fcntl
import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..config import PROJECT_ROOT

DEFAULT_STATE_DB = Path(
    os.environ.get("PEOPLE_ANALYTICS_STATE_DB", PROJECT_ROOT / "out" / "analytics_app.sqlite")
)
DEFAULT_MONTHLY_CAP_USD = float(os.environ.get("PEOPLE_ANALYTICS_MONTHLY_CAP_USD", "5.00"))


class AnalyticsStore:
    """Thread-safe SQLite backing store for pins, sessions, and API budget accounting."""

    def __init__(self, db_path: Path | None = None, monthly_cap_usd: float = DEFAULT_MONTHLY_CAP_USD) -> None:
        self.db_path = db_path or DEFAULT_STATE_DB
        self.monthly_cap_usd = float(monthly_cap_usd)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(str(self.db_path), timeout=15)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode=WAL")
        return con

    def _init_schema(self) -> None:
        with self._connect() as con:
            con.executescript("""
                CREATE TABLE IF NOT EXISTS pins (
                    id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    pinned_role_id TEXT NOT NULL,
                    question TEXT NOT NULL,
                    visual_kind TEXT NOT NULL CHECK(visual_kind IN ('chart', 'table')),
                    title TEXT NOT NULL,
                    visual_json TEXT NOT NULL,
                    provenance_json TEXT NOT NULL,
                    position INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS api_usage (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    month_yyyymm TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    model TEXT NOT NULL,
                    input_tokens INTEGER NOT NULL DEFAULT 0,
                    output_tokens INTEGER NOT NULL DEFAULT 0,
                    cost_usd REAL NOT NULL DEFAULT 0.0
                );
                CREATE INDEX IF NOT EXISTS idx_api_usage_month ON api_usage(month_yyyymm);

                CREATE TABLE IF NOT EXISTS chat_sessions (
                    id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    role_id TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS chat_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    payload_json TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_chat_messages_session ON chat_messages(session_id);
            """)

    # --- Pinned Dashboard Visuals (Strictly Charts & Tables ONLY) ---

    def add_pin(
        self,
        *,
        visual: dict[str, Any],
        role_id: str,
        question: str = "",
        provenance: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        kind = visual.get("kind")
        if kind not in ("chart", "table"):
            raise ValueError("Only charts and tables can be pinned to the dashboard.")
        pin_id = f"pin_{uuid.uuid4().hex[:10]}"
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        title = str(visual.get("title") or "Untitled Visual").strip()
        with self._connect() as con:
            con.execute("BEGIN IMMEDIATE")
            max_pos = con.execute("SELECT COALESCE(MAX(position), -1) FROM pins").fetchone()[0]
            con.execute(
                """
                INSERT INTO pins (id, created_at, pinned_role_id, question, visual_kind, title, visual_json, provenance_json, position)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    pin_id,
                    now,
                    role_id,
                    question,
                    kind,
                    title,
                    json.dumps(visual),
                    json.dumps(provenance or {}),
                    int(max_pos) + 1,
                ),
            )
        return self.get_pin(pin_id)  # type: ignore[return-value]

    def get_pin(self, pin_id: str) -> dict[str, Any] | None:
        with self._connect() as con:
            row = con.execute("SELECT * FROM pins WHERE id = ?", (pin_id,)).fetchone()
            return self._row_to_pin(row) if row else None

    def list_pins(self) -> list[dict[str, Any]]:
        with self._connect() as con:
            rows = con.execute("SELECT * FROM pins ORDER BY position ASC, created_at DESC, id ASC").fetchall()
            return [self._row_to_pin(r) for r in rows]

    def delete_pin(self, pin_id: str) -> bool:
        with self._connect() as con:
            cur = con.execute("DELETE FROM pins WHERE id = ?", (pin_id,))
            return cur.rowcount > 0

    def reorder_pins(self, pin_ids: list[str]) -> None:
        with self._connect() as con:
            con.execute("BEGIN IMMEDIATE")
            existing = [r["id"] for r in con.execute(
                "SELECT id FROM pins ORDER BY position ASC, created_at DESC, id ASC"
            )]
            known = set(existing)
            ordered = dict.fromkeys(pid for pid in [*pin_ids, *existing] if pid in known)
            con.executemany("UPDATE pins SET position = ? WHERE id = ?", enumerate(ordered))

    @staticmethod
    def _row_to_pin(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "created_at": row["created_at"],
            "pinned_role_id": row["pinned_role_id"],
            "question": row["question"],
            "visual_kind": row["visual_kind"],
            "title": row["title"],
            "visual": json.loads(row["visual_json"]),
            "provenance": json.loads(row["provenance_json"]),
            "position": row["position"],
        }

    # --- Hard Monthly API Budget Cap ($5/mo default) ---

    @staticmethod
    def _current_month() -> str:
        return datetime.now(timezone.utc).strftime("%Y%m")

    def get_budget_status(self, month: str | None = None) -> dict[str, Any]:
        m = month or self._current_month()
        with self._connect() as con:
            row = con.execute(
                """
                SELECT COUNT(*) AS calls,
                       COALESCE(SUM(input_tokens), 0) AS in_tok,
                       COALESCE(SUM(output_tokens), 0) AS out_tok,
                       COALESCE(SUM(cost_usd), 0.0) AS spent
                FROM api_usage WHERE month_yyyymm = ?
                """,
                (m,),
            ).fetchone()
        spent = round(float(row["spent"]), 10)
        remaining = round(max(0.0, self.monthly_cap_usd - spent), 10)
        return {
            "month": m,
            "calls": int(row["calls"]),
            "input_tokens": int(row["in_tok"]),
            "output_tokens": int(row["out_tok"]),
            "spent_usd": spent,
            "cap_usd": self.monthly_cap_usd,
            "remaining_usd": remaining,
            "cap_reached": spent >= self.monthly_cap_usd,
        }

    def can_spend(self, estimated_usd: float = 0.005) -> bool:
        status = self.get_budget_status()
        return (status["spent_usd"] + estimated_usd) <= self.monthly_cap_usd

    @contextmanager
    def budget_round(self):
        """Serialize check, provider call and accounting across workers sharing this ledger."""
        with open(str(self.db_path) + ".budget.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def record_usage(
        self,
        *,
        provider: str,
        model: str,
        input_tokens: int,
        output_tokens: int,
        cost_usd: float,
    ) -> dict[str, Any]:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        m = self._current_month()
        with self._connect() as con:
            con.execute(
                """
                INSERT INTO api_usage (month_yyyymm, created_at, provider, model, input_tokens, output_tokens, cost_usd)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (m, now, provider, model, int(input_tokens), int(output_tokens), float(cost_usd)),
            )
        return self.get_budget_status(m)

    # --- Chat Sessions ---

    def save_turn(
        self,
        *,
        session_id: str,
        role_id: str,
        user_message: str,
        assistant_payload: dict[str, Any],
    ) -> None:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._connect() as con:
            con.execute(
                """
                INSERT INTO chat_sessions (id, created_at, updated_at, role_id)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET updated_at = excluded.updated_at, role_id = excluded.role_id
                """,
                (session_id, now, now, role_id),
            )
            con.execute(
                "INSERT INTO chat_messages (session_id, created_at, role, content, payload_json) VALUES (?, ?, ?, ?, ?)",
                (session_id, now, "user", user_message, None),
            )
            con.execute(
                "INSERT INTO chat_messages (session_id, created_at, role, content, payload_json) VALUES (?, ?, ?, ?, ?)",
                (
                    session_id,
                    now,
                    "assistant",
                    str(assistant_payload.get("answer_markdown", "")),
                    json.dumps(assistant_payload),
                ),
            )
