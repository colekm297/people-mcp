"""SQLite persistence for pinned dashboard visuals, chat sessions, and the $5/mo API spend cap."""
from __future__ import annotations

import fcntl
import json
import os
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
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
_METADATA_TOKEN_URL = "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"


class _GCSMonthlyBudgetLedger:
    """Zero-dependency GCS JSON API ledger with generation-match atomic updates.

    Survives Cloud Run scale-to-zero cold starts and container redeploys so the
    monthly API spend cap is strictly enforced across container lifecycles.
    """

    def __init__(self, gcs_uri: str, *, timeout: float = 5.0) -> None:
        raw = gcs_uri.strip()
        if not raw.startswith("gs://"):
            raise ValueError(f"Expected gs:// URI for budget ledger, got {raw!r}")
        rest = raw[5:].strip("/")
        parts = rest.split("/", 1)
        self.bucket = parts[0]
        self.prefix = parts[1].strip("/") if len(parts) > 1 else ""
        self.timeout = timeout
        self._tok_lock = threading.Lock()
        self._token: str = ""
        self._token_expiry: float = 0.0

    def _object_name(self, month: str) -> str:
        leaf = f"budget-{month}.json"
        return f"{self.prefix}/{leaf}" if self.prefix else leaf

    def _get_token(self) -> str:
        with self._tok_lock:
            now = time.monotonic()
            if self._token and now < self._token_expiry:
                return self._token
            req = urllib.request.Request(
                _METADATA_TOKEN_URL,
                headers={"Metadata-Flavor": "Google"},
                method="GET",
            )
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            self._token = str(data["access_token"])
            expires_in = max(60, int(data.get("expires_in", 300)))
            self._token_expiry = now + expires_in - 60
            return self._token

    def read_month(self, month: str) -> tuple[dict[str, Any], int]:
        token = self._get_token()
        obj = urllib.parse.quote(self._object_name(month), safe="")
        url = f"https://storage.googleapis.com/download/storage/v1/b/{self.bucket}/o/{obj}?alt=media"
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"}, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                gen = int(resp.headers.get("x-goog-generation", "0") or 0)
                body = json.loads(resp.read().decode("utf-8"))
                return {
                    "month": month,
                    "calls": int(body.get("calls", 0)),
                    "input_tokens": int(body.get("input_tokens", 0)),
                    "output_tokens": int(body.get("output_tokens", 0)),
                    "spent_usd": round(float(body.get("spent_usd", 0.0)), 10),
                }, gen
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return {
                    "month": month,
                    "calls": 0,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "spent_usd": 0.0,
                }, 0
            raise

    def record_usage(
        self,
        *,
        month: str,
        input_tokens: int,
        output_tokens: int,
        cost_usd: float,
        max_retries: int = 6,
    ) -> dict[str, Any]:
        obj = urllib.parse.quote(self._object_name(month), safe="")
        for attempt in range(max_retries):
            cur, gen = self.read_month(month)
            updated = {
                "month": month,
                "calls": cur["calls"] + 1,
                "input_tokens": cur["input_tokens"] + int(input_tokens),
                "output_tokens": cur["output_tokens"] + int(output_tokens),
                "spent_usd": round(cur["spent_usd"] + float(cost_usd), 10),
                "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
            token = self._get_token()
            url = (
                f"https://storage.googleapis.com/upload/storage/v1/b/{self.bucket}/o"
                f"?uploadType=media&name={obj}&ifGenerationMatch={gen}"
            )
            payload = json.dumps(updated).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=payload,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    resp.read()
                return updated
            except urllib.error.HTTPError as exc:
                if exc.code == 412 and attempt + 1 < max_retries:
                    continue
                raise
        raise RuntimeError("Failed to atomically update GCS budget ledger after retries")


_LEGACY_CHART_MODES = {"net_change": "headcount_change", "span": "span_of_control", "hiring": "hiring_vs_seps"}


def normalize_visual_spec_key(visual: dict[str, Any]) -> str:
    """Canonical dedup key for a visual's query_spec (normalizes legacy chart_mode and arg aliases)."""
    kind = str((visual or {}).get("kind") or "")
    qspec = (visual or {}).get("query_spec")
    if not isinstance(qspec, dict):
        return json.dumps({"kind": kind, "title": (visual or {}).get("title"), "id": (visual or {}).get("id")}, sort_keys=True)
    tool = str(qspec.get("tool") or "").removeprefix("query_").removeprefix("run_")
    raw_args = dict(qspec.get("args") or {})
    if "departments" in raw_args and "department_codes" not in raw_args:
        raw_args["department_codes"] = raw_args.pop("departments")
    if "sub_agencies" in raw_args and "sub_agency_codes" not in raw_args:
        raw_args["sub_agency_codes"] = raw_args.pop("sub_agencies")
    if "chart_mode" in raw_args:
        cm = str(raw_args["chart_mode"])
        raw_args["chart_mode"] = _LEGACY_CHART_MODES.get(cm, cm)
    for display_key in ("limit", "sort_by"):
        raw_args.pop(display_key, None)
    norm_args = {k: v for k, v in raw_args.items() if v is not None}
    rc = qspec.get("render_config")
    norm_rc = None
    if isinstance(rc, dict):
        if kind == "table":
            norm_rc = {k: v for k, v in rc.items() if k in ("title", "subtitle", "columns")}
        else:
            norm_rc = rc
    return json.dumps(
        {"kind": kind, "visual_kind": qspec.get("visual_kind") or kind, "tool": tool, "args": norm_args, "render_config": norm_rc},
        sort_keys=True,
        default=str,
    )


def dedupe_visuals(visuals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Deduplicate visuals by normalized spec key while preserving distinct tables and chart modes."""
    seen: dict[str, int] = {}
    out: list[dict[str, Any]] = []
    for vis in visuals or []:
        if not isinstance(vis, dict):
            continue
        key = normalize_visual_spec_key(vis)
        if key in seen:
            out[seen[key]] = vis
        else:
            seen[key] = len(out)
            out.append(vis)
    return out


class AnalyticsStore:
    """Thread-safe SQLite backing store for pins, sessions, and API budget accounting."""

    def __init__(
        self,
        db_path: Path | None = None,
        monthly_cap_usd: float = DEFAULT_MONTHLY_CAP_USD,
        budget_gcs_uri: str | None = None,
    ) -> None:
        self.db_path = db_path or DEFAULT_STATE_DB
        self.monthly_cap_usd = float(monthly_cap_usd)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        gcs_uri = (
            budget_gcs_uri
            if budget_gcs_uri is not None
            else os.environ.get("PEOPLE_ANALYTICS_BUDGET_GCS_URI", "").strip()
        )
        self._gcs_budget = _GCSMonthlyBudgetLedger(gcs_uri) if gcs_uri else None
        self._last_gcs_status: dict[str, dict[str, Any]] = {}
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
                    position INTEGER NOT NULL DEFAULT 0,
                    visitor_id TEXT NOT NULL DEFAULT 'default'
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
                    role_id TEXT NOT NULL,
                    visitor_id TEXT NOT NULL DEFAULT 'default'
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
            for tbl in ("pins", "chat_sessions"):
                cols = {r[1] for r in con.execute(f"PRAGMA table_info({tbl})").fetchall()}
                if "visitor_id" not in cols:
                    con.execute(f"ALTER TABLE {tbl} ADD COLUMN visitor_id TEXT NOT NULL DEFAULT 'default'")
            con.execute("CREATE INDEX IF NOT EXISTS idx_pins_visitor ON pins(visitor_id, position)")
            con.execute(
                "CREATE INDEX IF NOT EXISTS idx_chat_sessions_visitor ON chat_sessions(visitor_id, role_id, updated_at)"
            )

    # --- Pinned Dashboard Visuals (Strictly Charts & Tables ONLY) ---

    def add_pin(
        self,
        *,
        visual: dict[str, Any],
        role_id: str,
        question: str = "",
        provenance: dict[str, Any] | None = None,
        visitor_id: str = "default",
    ) -> dict[str, Any]:
        kind = visual.get("kind")
        if kind not in ("chart", "table"):
            raise ValueError("Only charts and tables can be pinned to the dashboard.")
        pin_id = f"pin_{uuid.uuid4().hex[:10]}"
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        title = str(visual.get("title") or "Untitled Visual").strip()
        vid = visitor_id or "default"
        with self._connect() as con:
            con.execute("BEGIN IMMEDIATE")
            max_pos = con.execute(
                "SELECT COALESCE(MAX(position), -1) FROM pins WHERE visitor_id = ?",
                (vid,),
            ).fetchone()[0]
            con.execute(
                """
                INSERT INTO pins (id, created_at, pinned_role_id, question, visual_kind, title, visual_json, provenance_json, position, visitor_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    vid,
                ),
            )
        return self.get_pin(pin_id, visitor_id=vid)  # type: ignore[return-value]

    def get_pin(self, pin_id: str, *, visitor_id: str = "default") -> dict[str, Any] | None:
        vid = visitor_id or "default"
        with self._connect() as con:
            row = con.execute(
                "SELECT * FROM pins WHERE id = ? AND visitor_id = ?",
                (pin_id, vid),
            ).fetchone()
            return self._row_to_pin(row) if row else None

    def list_pins(self, *, visitor_id: str = "default") -> list[dict[str, Any]]:
        vid = visitor_id or "default"
        with self._connect() as con:
            rows = con.execute(
                "SELECT * FROM pins WHERE visitor_id = ? ORDER BY position ASC, created_at DESC, id ASC",
                (vid,),
            ).fetchall()
            return [self._row_to_pin(r) for r in rows]

    def delete_pin(self, pin_id: str, *, visitor_id: str = "default") -> bool:
        vid = visitor_id or "default"
        with self._connect() as con:
            cur = con.execute("DELETE FROM pins WHERE id = ? AND visitor_id = ?", (pin_id, vid))
            return cur.rowcount > 0

    def reorder_pins(self, pin_ids: list[str], *, visitor_id: str = "default") -> None:
        vid = visitor_id or "default"
        with self._connect() as con:
            con.execute("BEGIN IMMEDIATE")
            existing = [r["id"] for r in con.execute(
                "SELECT id FROM pins WHERE visitor_id = ? ORDER BY position ASC, created_at DESC, id ASC",
                (vid,),
            )]
            known = set(existing)
            ordered = dict.fromkeys(pid for pid in [*pin_ids, *existing] if pid in known)
            con.executemany(
                "UPDATE pins SET position = ? WHERE id = ? AND visitor_id = ?",
                ((pos, pid, vid) for pos, pid in enumerate(ordered)),
            )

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

    def _format_budget_status(
        self,
        *,
        month: str,
        calls: int,
        input_tokens: int,
        output_tokens: int,
        spent_usd: float,
        backend: str,
    ) -> dict[str, Any]:
        spent = round(float(spent_usd), 10)
        remaining = round(max(0.0, self.monthly_cap_usd - spent), 10)
        return {
            "month": month,
            "calls": int(calls),
            "input_tokens": int(input_tokens),
            "output_tokens": int(output_tokens),
            "spent_usd": spent,
            "cap_usd": self.monthly_cap_usd,
            "remaining_usd": remaining,
            "cap_reached": spent >= self.monthly_cap_usd,
            "storage": backend,
        }

    def get_budget_status(self, month: str | None = None) -> dict[str, Any]:
        m = month or self._current_month()
        if self._gcs_budget is not None:
            try:
                data, _ = self._gcs_budget.read_month(m)
                status = self._format_budget_status(
                    month=m,
                    calls=data["calls"],
                    input_tokens=data["input_tokens"],
                    output_tokens=data["output_tokens"],
                    spent_usd=data["spent_usd"],
                    backend="gcs",
                )
                self._last_gcs_status[m] = status
                return status
            except Exception:
                if m in self._last_gcs_status:
                    return self._last_gcs_status[m]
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
        return self._format_budget_status(
            month=m,
            calls=int(row["calls"]),
            input_tokens=int(row["in_tok"]),
            output_tokens=int(row["out_tok"]),
            spent_usd=float(row["spent"]),
            backend="sqlite",
        )

    def can_spend(self, estimated_usd: float = 0.005) -> bool:
        m = self._current_month()
        if self._gcs_budget is not None:
            try:
                data, _ = self._gcs_budget.read_month(m)
                status = self._format_budget_status(
                    month=m,
                    calls=data["calls"],
                    input_tokens=data["input_tokens"],
                    output_tokens=data["output_tokens"],
                    spent_usd=data["spent_usd"],
                    backend="gcs",
                )
                self._last_gcs_status[m] = status
                return (status["spent_usd"] + estimated_usd) <= self.monthly_cap_usd
            except Exception:
                # Fail closed when durable GCS budget ledger is configured but unreachable
                return False
        status = self.get_budget_status(m)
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
        if self._gcs_budget is not None:
            updated = self._gcs_budget.record_usage(
                month=m,
                input_tokens=int(input_tokens),
                output_tokens=int(output_tokens),
                cost_usd=float(cost_usd),
            )
            status = self._format_budget_status(
                month=m,
                calls=updated["calls"],
                input_tokens=updated["input_tokens"],
                output_tokens=updated["output_tokens"],
                spent_usd=updated["spent_usd"],
                backend="gcs",
            )
            self._last_gcs_status[m] = status
            return status
        return self.get_budget_status(m)

    # --- Chat Sessions ---

    def session_belongs_to_other(
        self, session_id: str, *, visitor_id: str = "default", role_id: str | None = None
    ) -> bool:
        """True when another visitor, or the same visitor under another role, owns this session."""
        vid = visitor_id or "default"
        with self._connect() as con:
            row = con.execute("SELECT visitor_id, role_id FROM chat_sessions WHERE id = ?", (session_id,)).fetchone()
            return bool(row and (row["visitor_id"] != vid or (role_id and row["role_id"] != role_id)))

    def save_turn(
        self,
        *,
        session_id: str,
        role_id: str,
        user_message: str,
        assistant_payload: dict[str, Any],
        visitor_id: str = "default",
    ) -> int:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        vid = visitor_id or "default"
        with self._connect() as con:
            existing = con.execute("SELECT visitor_id, role_id FROM chat_sessions WHERE id = ?", (session_id,)).fetchone()
            if existing and existing["visitor_id"] != vid:
                raise PermissionError("Session belongs to another visitor.")
            if existing and existing["role_id"] != role_id:
                # Relabelling the session would hand its earlier answers to the new role.
                raise PermissionError("Session belongs to another role.")
            con.execute(
                """
                INSERT INTO chat_sessions (id, created_at, updated_at, role_id, visitor_id)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET updated_at = excluded.updated_at
                """,
                (session_id, now, now, role_id, vid),
            )
            con.execute(
                "INSERT INTO chat_messages (session_id, created_at, role, content, payload_json) VALUES (?, ?, ?, ?, ?)",
                (session_id, now, "user", user_message, None),
            )
            cur = con.execute(
                "INSERT INTO chat_messages (session_id, created_at, role, content, payload_json) VALUES (?, ?, ?, ?, ?)",
                (
                    session_id,
                    now,
                    "assistant",
                    str(assistant_payload.get("answer_markdown", "")),
                    json.dumps(assistant_payload),
                ),
            )
            msg_id = int(cur.lastrowid or 0)
            if msg_id:
                stored = {**assistant_payload, "message_id": msg_id}
                con.execute(
                    "UPDATE chat_messages SET payload_json = ? WHERE id = ?",
                    (json.dumps(stored), msg_id),
                )
            return msg_id

    def append_visual_to_message(
        self,
        *,
        session_id: str,
        message_id: int | None,
        visual: dict[str, Any],
        visitor_id: str = "default",
        role_id: str | None = None,
    ) -> bool:
        """Persist an on-demand 'Visualize this' chart into a saved turn of the same visitor and role."""
        if not session_id:
            return False
        vid = visitor_id or "default"
        with self._connect() as con:
            owned = con.execute(
                "SELECT role_id FROM chat_sessions WHERE id = ? AND visitor_id = ?",
                (session_id, vid),
            ).fetchone()
            if not owned or (role_id and owned["role_id"] != role_id):
                return False
            if message_id:
                row = con.execute(
                    "SELECT id, payload_json FROM chat_messages WHERE id = ? AND session_id = ? AND role = 'assistant'",
                    (int(message_id), session_id),
                ).fetchone()
            else:
                row = con.execute(
                    "SELECT id, payload_json FROM chat_messages WHERE session_id = ? AND role = 'assistant' ORDER BY id DESC LIMIT 1",
                    (session_id,),
                ).fetchone()
            if not row or not row["payload_json"]:
                return False
            try:
                payload = json.loads(row["payload_json"])
            except Exception:
                return False
            visuals = list(payload.get("visuals") or [])
            new_kind = visual.get("kind")
            new_tool = str((visual.get("query_spec") or {}).get("tool") or "").removeprefix("query_").removeprefix("run_")
            new_key = normalize_visual_spec_key(visual)
            cleaned = []
            replaced = False
            for v in visuals:
                if not isinstance(v, dict):
                    continue
                v_spec = v.get("query_spec") or {}
                v_tool = str(v_spec.get("tool") or "").removeprefix("query_").removeprefix("run_")
                v_mode = (v_spec.get("args") or {}).get("chart_mode")
                same_spec = normalize_visual_spec_key(v) == new_key
                same_chart_slot = (
                    new_kind == "chart"
                    and v.get("kind") == "chart"
                    and (v_mode in _LEGACY_CHART_MODES or (new_tool and v_tool == new_tool))
                )
                if same_spec or same_chart_slot:
                    if not replaced:
                        cleaned.append(visual)
                        replaced = True
                    continue
                cleaned.append(v)
            if not replaced:
                cleaned.append(visual)
            payload["visuals"] = dedupe_visuals(cleaned)
            con.execute(
                "UPDATE chat_messages SET payload_json = ? WHERE id = ?",
                (json.dumps(payload), int(row["id"])),
            )
            return True

    def list_sessions(
        self,
        *,
        role_id: str | None = None,
        limit: int = 30,
        visitor_id: str = "default",
    ) -> list[dict[str, Any]]:
        vid = visitor_id or "default"
        with self._connect() as con:
            params: list[Any] = [vid]
            where = "WHERE s.visitor_id = ?"
            if role_id:
                where += " AND s.role_id = ?"
                params.append(role_id)
            params.append(int(limit))
            rows = con.execute(
                f"""
                SELECT
                    s.id,
                    s.created_at,
                    s.updated_at,
                    s.role_id,
                    (SELECT m.content FROM chat_messages m
                     WHERE m.session_id = s.id AND m.role = 'user'
                     ORDER BY m.id ASC LIMIT 1) AS first_question,
                    (SELECT COUNT(*) FROM chat_messages m
                     WHERE m.session_id = s.id AND m.role = 'user') AS turn_count
                FROM chat_sessions s
                {where}
                ORDER BY s.updated_at DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
        out = []
        for r in rows:
            title = str(r["first_question"] or "Untitled conversation").strip()
            if len(title) > 72:
                title = title[:69].rstrip() + "..."
            out.append({
                "id": r["id"],
                "title": title,
                "created_at": r["created_at"],
                "updated_at": r["updated_at"],
                "role_id": r["role_id"],
                "turn_count": int(r["turn_count"] or 0),
            })
        return out

    def get_session(
        self,
        session_id: str,
        *,
        role_id: str | None = None,
        visitor_id: str = "default",
    ) -> dict[str, Any] | None:
        vid = visitor_id or "default"
        with self._connect() as con:
            sess = con.execute(
                "SELECT * FROM chat_sessions WHERE id = ? AND visitor_id = ?",
                (session_id, vid),
            ).fetchone()
            if not sess:
                return None
            if role_id and sess["role_id"] != role_id:
                return None
            msgs = con.execute(
                "SELECT id, created_at, role, content, payload_json FROM chat_messages WHERE session_id = ? ORDER BY id ASC",
                (session_id,),
            ).fetchall()
        messages = []
        for m in msgs:
            payload = None
            if m["payload_json"]:
                try:
                    payload = json.loads(m["payload_json"])
                except Exception:
                    payload = None
            messages.append({
                "id": m["id"],
                "created_at": m["created_at"],
                "role": m["role"],
                "content": m["content"],
                "payload": payload,
            })
        return {
            "id": sess["id"],
            "created_at": sess["created_at"],
            "updated_at": sess["updated_at"],
            "role_id": sess["role_id"],
            "messages": messages,
        }

    def delete_session(self, session_id: str, *, visitor_id: str = "default") -> bool:
        vid = visitor_id or "default"
        with self._connect() as con:
            owned = con.execute(
                "SELECT 1 FROM chat_sessions WHERE id = ? AND visitor_id = ?",
                (session_id, vid),
            ).fetchone()
            if not owned:
                return False
            con.execute("DELETE FROM chat_messages WHERE session_id = ?", (session_id,))
            cur = con.execute("DELETE FROM chat_sessions WHERE id = ? AND visitor_id = ?", (session_id, vid))
            return cur.rowcount > 0
