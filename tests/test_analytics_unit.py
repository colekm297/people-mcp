"""Unit tests for the conversational analytics store, governance, registry, and catalog.

Runs cleanly without the full 129 MB OPM DuckDB warehouse so CI verifies
analytics storage, visitor isolation, budget accounting, and RBAC definitions
on every push.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from people_mcp.analytics.governance import ANALYTICS_ROLES, get_role
from people_mcp.analytics.registry import DIMENSIONS, TIME_PERIODS, resolve_window
from people_mcp.analytics.semantic import get_catalog_payload
from people_mcp.analytics.storage import AnalyticsStore, dedupe_visuals


def test_visitor_isolation_and_legacy_sqlite_migration(tmp_path: Path) -> None:
    db = tmp_path / "legacy.sqlite"
    # Create a legacy pre-visitor_id schema to verify idempotent ALTER TABLE migration
    with sqlite3.connect(str(db)) as con:
        con.executescript(
            """
            CREATE TABLE pins (
                id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                pinned_role_id TEXT NOT NULL,
                question TEXT NOT NULL,
                visual_kind TEXT NOT NULL,
                title TEXT NOT NULL,
                visual_json TEXT NOT NULL,
                provenance_json TEXT NOT NULL,
                position INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE chat_sessions (
                id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                role_id TEXT NOT NULL
            );
            """
        )

    store = AnalyticsStore(db_path=db, monthly_cap_usd=5.0)
    vis_a = {"id": "v1", "kind": "chart", "title": "Chart A", "query_spec": {"tool": "workforce_summary", "args": {}}}
    vis_b = {"id": "v2", "kind": "table", "title": "Table B", "query_spec": {"tool": "pay_analysis", "args": {}}}

    pin_a = store.add_pin(visual=vis_a, role_id="enterprise_analyst", question="Q A", visitor_id="visitor_aaaa111122223333")
    pin_b = store.add_pin(visual=vis_b, role_id="enterprise_analyst", question="Q B", visitor_id="visitor_bbbb111122223333")

    assert [p["id"] for p in store.list_pins(visitor_id="visitor_aaaa111122223333")] == [pin_a["id"]]
    assert [p["id"] for p in store.list_pins(visitor_id="visitor_bbbb111122223333")] == [pin_b["id"]]
    assert store.get_pin(pin_a["id"], visitor_id="visitor_bbbb111122223333") is None
    assert store.delete_pin(pin_a["id"], visitor_id="visitor_bbbb111122223333") is False
    assert store.get_pin(pin_a["id"], visitor_id="visitor_aaaa111122223333") is not None

    # Session isolation + cross-visitor write protection
    store.save_turn(
        session_id="sess_alpha",
        role_id="enterprise_analyst",
        user_message="How did headcount change?",
        assistant_payload={"answer_markdown": "Down 10.6%", "visuals": []},
        visitor_id="visitor_aaaa111122223333",
    )
    assert store.session_belongs_to_other("sess_alpha", visitor_id="visitor_bbbb111122223333") is True
    assert store.session_belongs_to_other("sess_alpha", visitor_id="visitor_aaaa111122223333") is False
    assert store.list_sessions(role_id="enterprise_analyst", visitor_id="visitor_bbbb111122223333") == []
    assert store.get_session("sess_alpha", visitor_id="visitor_bbbb111122223333") is None
    assert store.delete_session("sess_alpha", visitor_id="visitor_bbbb111122223333") is False
    assert store.append_visual_to_message(
        session_id="sess_alpha",
        message_id=None,
        visual=vis_b,
        visitor_id="visitor_bbbb111122223333",
    ) is False

    with pytest.raises(PermissionError):
        store.save_turn(
            session_id="sess_alpha",
            role_id="enterprise_analyst",
            user_message="Hijack",
            assistant_payload={"answer_markdown": "Nope", "visuals": []},
            visitor_id="visitor_bbbb111122223333",
        )


def test_budget_cap_and_dedupe_and_catalog(tmp_path: Path) -> None:
    store = AnalyticsStore(db_path=tmp_path / "budget.sqlite", monthly_cap_usd=1.0)
    assert store.can_spend(0.5) is True
    status = store.record_usage(provider="gemini", model="gemini-2.5-flash", input_tokens=1000, output_tokens=500, cost_usd=1.0)
    assert status["cap_reached"] is True
    assert store.can_spend(0.01) is False

    dup = dedupe_visuals([
        {"kind": "chart", "title": "Old", "query_spec": {"tool": "workforce_summary", "args": {"chart_mode": "net_change"}}},
        {"kind": "chart", "title": "New", "query_spec": {"tool": "workforce_summary", "args": {"chart_mode": "headcount_change"}}},
    ])
    assert len(dup) == 1
    assert dup[0]["title"] == "New"

    assert set(ANALYTICS_ROLES) == {"enterprise_analyst", "census_hrbp", "noaa_manager"}
    assert get_role("noaa_manager").can_see_pay is False
    assert len(DIMENSIONS) >= 8
    assert any(p.id == "13m" for p in TIME_PERIODS)
    assert resolve_window("13m")[0] == "202508"
    cat = get_catalog_payload()
    total_prompts = sum(len(g["prompts"]) for g in cat["prompt_library"])
    assert total_prompts >= 30
