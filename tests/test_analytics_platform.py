"""End-to-end verification tests for the Conversational People Analytics platform.

Verifies:
  - Real public data integrity (7 departments, FEVS 2024, O*NET 31.1, Anthropic AI Index, zero sensitive columns)
  - Layer 1 pre-aggregated cubes across arbitrary time windows (MoM, 3m, 6m, 12m, 13m, custom)
  - Layer 2 controlled SQL fallback + adversarial injection/exfiltration blocking + n < 5 suppression
  - Layer 3 quarterly hierarchical driver attribution + transparent parent fallback
  - Deterministic RBAC & pay redaction across Enterprise Analyst, HRBP (Census), and Manager (NOAA)
  - Pin-to-Dashboard API (charts & tables ONLY; rejects plain text; dynamic role refresh)
  - Hard $5/mo API budget cap tracking
"""
from __future__ import annotations

from pathlib import Path

import duckdb
import pytest
from starlette.testclient import TestClient

from people_mcp.analytics.engine import DEFAULT_ANALYTICS_DB, PeopleAnalyticsEngine
from people_mcp.analytics.governance import AnalyticsAccessDenied, get_role
from people_mcp.analytics.storage import AnalyticsStore
from people_mcp.analytics.web_server import create_app

pytestmark = pytest.mark.skipif(
    not DEFAULT_ANALYTICS_DB.exists(),
    reason="data/analytics.duckdb not built yet",
)


@pytest.fixture()
def engine(tmp_path: Path) -> PeopleAnalyticsEngine:
    return PeopleAnalyticsEngine(db_path=DEFAULT_ANALYTICS_DB, audit_path=tmp_path / "audit.jsonl")


@pytest.fixture()
def client(tmp_path: Path) -> TestClient:
    app = create_app(
        db_path=DEFAULT_ANALYTICS_DB,
        state_db_path=tmp_path / "state.sqlite",
        audit_path=tmp_path / "audit.jsonl",
    )
    return TestClient(app)


def test_real_data_integrity_and_no_sensitive_columns() -> None:
    con = duckdb.connect(str(DEFAULT_ANALYTICS_DB), read_only=True)
    info = con.execute("SELECT * FROM analytics_build_info").fetchone()
    assert info is not None
    # 7 approved departments: DOD, HS, TR, HE, AG, CM, DL
    depts = set(info[1].split(","))
    assert depts == {"DOD", "HS", "TR", "HE", "AG", "CM", "DL"}
    assert info[4] > 1_300_000  # Aug 2025 starting headcount
    assert info[5] > 1_150_000  # Sep 2026 latest headcount
    assert info[8] > 450_000    # FEVS 2024 responses
    assert info[9] >= 80        # Exact matched sub-agencies

    # Zero sensitive race/ethnicity/gender/disability columns anywhere in DuckDB
    forbidden = {"drno", "dhisp", "dsex", "ddis", "race", "ethnicity", "gender", "sex"}
    tables = [r[0] for r in con.execute("SHOW TABLES").fetchall()]
    for tbl in tables:
        cols = {r[0].lower() for r in con.execute(f"DESCRIBE {tbl}").fetchall()}
        assert cols.isdisjoint(forbidden), f"Table {tbl} contains sensitive column(s): {cols & forbidden}"
    con.close()


def test_layer1_arbitrary_time_windows_and_functions(engine: PeopleAnalyticsEngine) -> None:
    ent = get_role("enterprise_analyst")
    for w in ("1m", "3m", "6m", "12m", "13m"):
        res = engine.query_workforce_summary(ent, group_by="department", window=w)
        assert len(res["rows"]) == 7
        assert res["pay_redacted"] is False

    custom = engine.query_workforce_summary(ent, group_by="major_function", start_period="202601", end_period="202604")
    assert len(custom["rows"]) == 12
    assert "2026-01 to 2026-04" in custom["window_label"]


def test_rbac_scope_and_pay_redaction(engine: PeopleAnalyticsEngine) -> None:
    hrbp = get_role("census_hrbp")
    mgr = get_role("noaa_manager")

    # HRBP can read Census pay cleanly
    pay_ok = engine.query_pay_analysis(hrbp, cut_by="tenure_band")
    assert len(pay_ok["rows"]) >= 5
    assert any(r["pay_median"] is not None for r in pay_ok["rows"])

    # HRBP refused when attempting to view NOAA or Treasury
    with pytest.raises(AnalyticsAccessDenied):
        engine.query_workforce_summary(hrbp, sub_agency_codes=["CM54"])
    with pytest.raises(AnalyticsAccessDenied):
        engine.query_workforce_summary(hrbp, department_codes=["TR"])

    # Unit Manager (NOAA) refused on pay-only queries
    with pytest.raises(AnalyticsAccessDenied):
        engine.query_pay_analysis(mgr, cut_by="major_function")

    # Unit Manager (NOAA) gets REDACTED pay on mixed workforce summary
    summary = engine.query_workforce_summary(mgr, group_by="major_function", include_pay=True)
    assert summary["pay_redacted"] is True
    assert all(r["avg_annual_pay"] == "REDACTED" for r in summary["rows"])


def test_layer2_controlled_sql_fallback_and_adversarial_blocking(engine: PeopleAnalyticsEngine) -> None:
    ent = get_role("enterprise_analyst")
    mgr = get_role("noaa_manager")

    # Legitimate edge-case cross-cut query succeeds
    ok = engine.run_sql_fallback(
        ent,
        "SELECT major_function, seniority_tier, COUNT(*) AS headcount FROM v_emp_latest GROUP BY 1, 2 ORDER BY headcount ASC",
        max_rows=30,
    )
    assert len(ok["rows"]) > 0
    # Verify n < 5 suppression enforced on any small cells
    for r in ok["rows"]:
        if r["headcount"] is not None:
            assert r["headcount"] >= 5

    # Adversarial SQL blocked deterministically
    bad_queries = [
        "DROP TABLE employment_latest",
        "SELECT * FROM v_emp_latest; DROP TABLE orgs",
        "SELECT * FROM read_parquet('/etc/passwd')",
        "SELECT * FROM employment_latest",  # raw table not whitelisted (only v_* views allowed)
        "SELECT * FROM v_emp_latest -- comment",
    ]
    for bad in bad_queries:
        with pytest.raises(AnalyticsAccessDenied):
            engine.run_sql_fallback(ent, bad)

    # Manager role blocked from querying annual_pay via SQL fallback
    with pytest.raises(AnalyticsAccessDenied):
        engine.run_sql_fallback(mgr, "SELECT major_function, AVG(annual_pay) FROM v_emp_latest GROUP BY 1")


def test_layer3_hierarchical_driver_attribution_and_fallback(engine: PeopleAnalyticsEngine) -> None:
    ent = get_role("enterprise_analyst")
    hrbp = get_role("census_hrbp")

    # Enterprise model clears statistical floor with no fallback
    res_ent = engine.run_driver_attribution(ent, outcome="core_voluntary_attrition_rate")
    assert res_ent["fallback_used"] is False
    assert res_ent["sample_units"] >= 70
    assert res_ent["r_squared"] > 0.1
    assert len(res_ent["drivers"]) >= 5
    assert len(res_ent["top_playbooks"]) >= 2

    # Scoped HRBP (Census CM63) transparently falls back to Enterprise model
    res_fb = engine.run_driver_attribution(hrbp, outcome="core_voluntary_attrition_rate")
    assert res_fb["fallback_used"] is True
    assert res_fb["model_level"] == "enterprise"
    assert "automatically fell back" in (res_fb["fallback_reason"] or "")


def test_pin_to_dashboard_and_dynamic_role_refresh(client: TestClient) -> None:
    # 1. Health & Roles
    h = client.get("/api/health").json()
    assert h["status"] == "ok"
    assert h["employees_latest"] > 1_150_000

    # 2. Ask a pay question as Enterprise Analyst
    chat_res = client.post(
        "/api/chat",
        json={"message": "Compare median pay across Commerce bureaus", "role_id": "enterprise_analyst"},
    )
    assert chat_res.status_code == 200
    body = chat_res.json()
    assert body["access_denied"] is False
    assert len(body["visuals"]) >= 1
    chart_vis = next(v for v in body["visuals"] if v["kind"] == "chart")

    # 3. Pinning plain text MUST be rejected (HTTP 400)
    bad_pin = client.post(
        "/api/pins",
        json={"visual": {"kind": "text", "title": "Plain text"}, "role_id": "enterprise_analyst"},
    )
    assert bad_pin.status_code == 400

    # 4. Pinning the chart succeeds (HTTP 201)
    good_pin = client.post(
        "/api/pins",
        json={"visual": chart_vis, "role_id": "enterprise_analyst", "question": "Pay across Commerce"},
    )
    assert good_pin.status_code == 201
    pin_id = good_pin.json()["pin"]["id"]

    # 5. Refreshing pinned dashboard as Unit Manager (NOAA) dynamically denies the pay chart!
    ref = client.post("/api/pins/refresh", json={"role_id": "noaa_manager"})
    assert ref.status_code == 200
    ref_pins = ref.json()["pins"]
    assert len(ref_pins) == 1
    assert ref_pins[0]["access_denied"] is True

    # 6. Delete pin cleanly
    d = client.delete(f"/api/pins/{pin_id}")
    assert d.status_code == 200
    assert client.get("/api/pins").json()["pins"] == []


def test_monthly_api_budget_cap(tmp_path: Path) -> None:
    store = AnalyticsStore(db_path=tmp_path / "budget.sqlite", monthly_cap_usd=5.00)
    assert store.can_spend(0.01) is True
    store.record_usage(provider="gemini", model="gemini-2.5-flash", input_tokens=1000, output_tokens=500, cost_usd=4.999)
    assert store.can_spend(0.005) is False
    st = store.get_budget_status()
    assert st["cap_usd"] == 5.00
    assert st["spent_usd"] >= 4.999
