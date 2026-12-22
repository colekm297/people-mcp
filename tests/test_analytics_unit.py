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


def test_gcs_budget_ledger_persists_across_cold_starts_and_retries_412(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Simulated Cloud Run scale-to-zero: a brand-new SQLite /tmp DB retains monthly spend via GCS."""
    import io
    import json
    import urllib.error
    from people_mcp.analytics import storage as st

    bucket_objs: dict[str, tuple[bytes, int]] = {}
    injected_412 = {"done": False}

    class _FakeResp:
        def __init__(self, body: bytes, headers: dict[str, str] | None = None) -> None:
            self._body = body
            self.headers = headers or {}
        def read(self) -> bytes:
            return self._body
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=5.0):
        url = req.full_url
        if "computeMetadata" in url:
            return _FakeResp(json.dumps({"access_token": "tok_test", "expires_in": 3600}).encode())
        if "/download/storage/v1/b/" in url:
            obj = url.split("/o/")[1].split("?")[0]
            if obj not in bucket_objs:
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO(b""))
            data, gen = bucket_objs[obj]
            return _FakeResp(data, {"x-goog-generation": str(gen)})
        if "/upload/storage/v1/b/" in url:
            params = dict(p.split("=", 1) for p in url.split("?", 1)[1].split("&"))
            obj = params["name"]
            want_gen = int(params["ifGenerationMatch"])
            cur_gen = bucket_objs[obj][1] if obj in bucket_objs else 0
            if not injected_412["done"] and cur_gen > 0:
                injected_412["done"] = True
                raise urllib.error.HTTPError(url, 412, "Precondition Failed", {}, io.BytesIO(b""))
            if want_gen != cur_gen:
                raise urllib.error.HTTPError(url, 412, "Precondition Failed", {}, io.BytesIO(b""))
            bucket_objs[obj] = (req.data, cur_gen + 1)
            return _FakeResp(b"{}")
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(st.urllib.request, "urlopen", fake_urlopen)

    # Instance 1 records $3.00 then "scales to zero" (ephemeral /tmp DB wiped)
    s1 = AnalyticsStore(db_path=tmp_path / "inst1.sqlite", monthly_cap_usd=5.0, budget_gcs_uri="gs://test-bucket/budget")
    assert s1.get_budget_status()["storage"] == "gcs"
    assert s1.can_spend(0.5) is True
    st1 = s1.record_usage(provider="gemini", model="gemini-2.5-flash", input_tokens=100, output_tokens=50, cost_usd=3.0)
    assert st1["calls"] == 1 and st1["spent_usd"] == 3.0

    # Instance 2 starts cold with a brand-new empty SQLite file — must still see $3.00 spent!
    s2 = AnalyticsStore(db_path=tmp_path / "inst2.sqlite", monthly_cap_usd=5.0, budget_gcs_uri="gs://test-bucket/budget")
    assert s2.get_budget_status()["spent_usd"] == 3.0
    st2 = s2.record_usage(provider="gemini", model="gemini-2.5-flash", input_tokens=200, output_tokens=100, cost_usd=2.1)
    assert injected_412["done"] is True
    assert st2["calls"] == 2 and st2["spent_usd"] == 5.1 and st2["cap_reached"] is True
    assert s2.can_spend(0.01) is False

    # Fail closed if GCS is unreachable during can_spend()
    def broken_urlopen(req, timeout=5.0):
        raise urllib.error.URLError("offline")
    monkeypatch.setattr(st.urllib.request, "urlopen", broken_urlopen)
    assert s2.can_spend(0.01) is False



def test_a_session_never_moves_between_roles(tmp_path: Path) -> None:
    """One visitor, two roles: pay answers saved as Enterprise Analyst stay out of the NOAA role."""
    store = AnalyticsStore(db_path=tmp_path / "roles.sqlite")
    turn = {"session_id": "sess_pay", "user_message": "Median pay?", "visitor_id": "v1"}
    store.save_turn(role_id="enterprise_analyst", assistant_payload={"answer_markdown": "$177,025"}, **turn)
    assert store.session_belongs_to_other("sess_pay", visitor_id="v1", role_id="noaa_manager") is True
    assert store.session_belongs_to_other("sess_pay", visitor_id="v1", role_id="enterprise_analyst") is False
    with pytest.raises(PermissionError):
        store.save_turn(role_id="noaa_manager", assistant_payload={"answer_markdown": "ok"}, **turn)
    assert store.get_session("sess_pay", role_id="noaa_manager", visitor_id="v1") is None

    pay_chart = {"kind": "chart", "title": "Pay", "query_spec": {"tool": "pay_analysis", "args": {}}}
    store.save_turn(session_id="sess_noaa", role_id="noaa_manager", user_message="Headcount?",
                    assistant_payload={"answer_markdown": "9,872"}, visitor_id="v1")
    assert store.append_visual_to_message(session_id="sess_noaa", message_id=None, visual=pay_chart,
                                          visitor_id="v1", role_id="enterprise_analyst") is False


def test_measures_resting_on_a_few_people_are_blanked_with_a_complement() -> None:
    from people_mcp.analytics.governance import suppress_measures

    rows = [{"name": "A", "headcount": 900, "drp_exits": 3, "drp_takeup_pct": 0.33, "_paid": 1, "avg_annual_pay": 63320},
            {"name": "B", "headcount": 800, "drp_exits": 9, "drp_takeup_pct": 1.13, "_paid": 700, "avg_annual_pay": 80000},
            {"name": "C", "headcount": 700, "drp_exits": 40, "drp_takeup_pct": 5.71, "_paid": 600, "avg_annual_pay": 70000},
            {"name": "D", "headcount": 600, "drp_exits": 0, "drp_takeup_pct": 0.0, "_paid": 0, "avg_annual_pay": None}]
    changed = suppress_measures(rows, {"drp_exits": ("drp_takeup_pct",), "_paid": ("avg_annual_pay",)})
    assert changed == 3
    # The lone count of 3 takes the next smallest with it, or total - visible would return it. Zero stays zero.
    assert [r["drp_exits"] for r in rows] == [None, None, 40, 0]
    assert [r["drp_takeup_pct"] for r in rows] == [None, None, 5.71, 0.0]
    assert [r["avg_annual_pay"] for r in rows] == [None, 80000, None, None]
    assert [r["headcount"] for r in rows] == [900, 800, 700, 600]
    assert all("_paid" not in r for r in rows)


def test_every_setting_in_the_dockerfile_is_read_by_the_code() -> None:
    import re

    root = Path(__file__).resolve().parent.parent
    names = set(re.findall(r"PEOPLE_ANALYTICS_[A-Z_]+", (root / "Dockerfile").read_text()))
    code = "".join(p.read_text() for p in (root / "people_mcp").rglob("*.py"))
    assert names and not [n for n in names if f'"{n}"' not in code]
