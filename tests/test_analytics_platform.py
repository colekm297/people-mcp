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

from people_mcp.analytics import drivers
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


@pytest.fixture(autouse=True)
def offline_analytics(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)


@pytest.fixture()
def analytics_db():
    with duckdb.connect(str(DEFAULT_ANALYTICS_DB), read_only=True) as db:
        yield db


@pytest.mark.parametrize("sql", [
    "SELECT 1; SELECT 2",
    "SELECT 1 -- comment",
    "SELECT /* comment */ 1",
    "SELECT 1 UNION SELECT 2",
    "DROP TABLE employment_latest",
    "ATTACH ':memory:' AS scratch",
    "COPY (SELECT 1) TO STDOUT",
    "PRAGMA show_tables",
    "SELECT * FROM read_parquet('missing.parquet')",
    "SELECT * FROM read_csv('missing.csv')",
    "SELECT * FROM duckdb_tables()",
    "SELECT * FROM information_schema.tables",
    "SELECT COUNT(*) FROM employment_latest",
    'SELECT COUNT(*) FROM "employment_latest"',
    "SELECT COUNT(*) FROM main.employment_latest",
    "SELECT COUNT(*) FROM v_emp_latest, employment_latest WHERE FALSE",
])
def test_sql_refuses_unsafe_statements(engine, sql):
    with pytest.raises(AnalyticsAccessDenied):
        engine.run_sql_fallback(get_role("enterprise_analyst"), sql)


@pytest.mark.parametrize("sql", [
    "SELECT COUNT(*) AS n FROM v_emp_latest WHERE annual_pay > 120000",
    "SELECT major_function FROM v_emp_latest ORDER BY annual_pay DESC",
    "SELECT department_code FROM v_cube_monthly_org GROUP BY 1 HAVING AVG(pay_median) > 100000",
    "SELECT CASE WHEN annual_pay > 100000 THEN 1 ELSE 0 END FROM v_emp_latest",
])
def test_pay_predicates_denied_before_execution(engine, sql):
    with pytest.raises(AnalyticsAccessDenied):
        engine.run_sql_fallback(get_role("noaa_manager"), sql)


@pytest.mark.parametrize("view", ["v_emp_latest", "v_cube_monthly_org"])
def test_sql_scope_is_enforced_inside_each_relation(engine, view):
    role = get_role("census_hrbp")
    sql = f"SELECT DISTINCT department_code, sub_agency_code FROM {view}"
    assert engine.run_sql_fallback(role, sql)["rows"] == [
        {"department_code": "CM", "sub_agency_code": "CM63"}
    ]
    for condition in ("sub_agency_code = 'CM54'", "sub_agency_code = 'TR93' OR department_code = 'DOD'"):
        assert engine.run_sql_fallback(role, f"{sql} WHERE {condition}")["rows"] == []


def test_primary_and_complementary_suppression(engine, analytics_db):
    sql = """
        SELECT occupational_series_code, SUM(cnt) AS headcount, AVG(annual_pay) AS mean_pay
        FROM v_emp_latest WHERE sub_agency_code='CM63'
        AND occupational_series_code IN ('0610','1654','3502')
        GROUP BY 1 ORDER BY 1
    """
    raw = analytics_db.execute(sql).fetchall()
    assert [r[1] for r in raw] == [3, 5, 9]
    result = engine.run_sql_fallback(get_role("census_hrbp"), sql)
    assert result["cells_suppressed"] == 2
    assert [r["headcount"] for r in result["rows"]] == [None, None, 9]
    assert [r["mean_pay"] for r in result["rows"]] == [None, None, raw[2][2]]


def test_driver_resampling_is_reproducible(analytics_db):
    a, b = (drivers.compute_driver_attribution(analytics_db) for _ in range(2))
    assert a["sample_units"] == 86  # DD16 changed names mid-window, but remains one bureau.
    assert a["cv_r_squared"] == b["cv_r_squared"]
    assert a["cv_r_squared"] <= a["r_squared"] + .05

    def intervals(result):
        return {r["factor_key"]: (r["ci_low"], r["ci_high"]) for r in result["drivers"]}

    assert intervals(a) == intervals(b)
    assert intervals(a) and all(lo <= hi for lo, hi in intervals(a).values())


@pytest.mark.parametrize("bureau", ["TR93", "CM63"])
def test_bureau_decomposition_and_held_out_outcome(analytics_db, monkeypatch, bureau):
    result = drivers.diagnose_bureau(analytics_db, bureau)
    assert result["ok"] and result["contributions"]
    total = sum(f["contribution_pp"] for f in result["contributions"])
    assert total == pytest.approx(result["predicted_pct"] - result["benchmark_pct"], abs=.15)
    loo = result["loo_predicted_pct"]
    assert loo is not None and loo != result["predicted_pct"]
    assert result["actual_pct"] - loo == pytest.approx(result["loo_residual_pp"], abs=.015)

    # Change only the held-out outcome. It must affect the full fit but never its LOO prediction.
    fetch = drivers._fetch_subagency_panel

    def perturb(*args, **kwargs):
        panel = fetch(*args, **kwargs)
        row = next(r for r in panel if r["sub_agency_code"] == bureau)
        row[result["outcome_key"]] += 10
        return panel

    monkeypatch.setattr(drivers, "_fetch_subagency_panel", perturb)
    changed = drivers.diagnose_bureau(analytics_db, bureau)
    assert changed["predicted_pct"] != result["predicted_pct"]
    assert changed["loo_predicted_pct"] == loo


def test_workload_bins_cover_modeled_population(analytics_db):
    model = drivers.compute_driver_attribution(analytics_db)
    curve = drivers.compute_threshold_curve(analytics_db, predictor="workload_reasonable")
    assert curve["ok"] and len(curve["bins"]) == 4
    bins = curve["bins"]
    total = model["total_employees_modeled"]
    assert .95 * total < sum(b["employees"] for b in bins) <= total + 2
    assert sum(b["n_bureaus"] for b in bins) == model["sample_units"]
    assert all(.2 < b["employees"] / total < .3 for b in bins)
    assert all(a["predictor_max"] <= b["predictor_min"] for a, b in zip(bins, bins[1:]))


def test_function_model_and_sparse_department_fallback(analytics_db):
    function = "Legal, Regulatory & Compliance"
    full = drivers.compute_driver_attribution(analytics_db, major_function=function)
    sparse = drivers.compute_driver_attribution(analytics_db, department_code="CM", major_function=function)
    assert full["model_level"] == "function" and not full["fallback_used"]
    assert full["drivers"] and full["sample_units"] >= drivers.MIN_FUNCTION_CELLS
    assert sparse["fallback_used"] and sparse["function_scope"] == "enterprise"
    assert function in sparse["fallback_reason"] and "CM" in sparse["fallback_reason"]
    assert sparse["drivers"] == full["drivers"]


def ask(client, message, **kwargs):
    response = client.post("/api/chat", json={"message": message, "role_id": "enterprise_analyst", **kwargs})
    assert response.status_code == 200, response.text
    body = response.json()
    assert not body["access_denied"] and body["answer_markdown"].strip()
    return body


def test_noaa_quick_fact_is_prose(client):
    body = ask(client, "How many people work at NOAA?")
    answer = body["answer_markdown"]
    assert body["visuals"] == []
    assert "NOAA" in answer and "9,872" in answer and len(answer.split()) < 100


@pytest.mark.parametrize("message,tool,kind", [
    ("Diagnose why IRS is an outlier on attrition", "bureau_diagnostic", "diverging"),
    ("Plot 2024 leadership trust vs. voluntary attrition", "bureau_scatter", "scatter"),
    ("Show 2022 to 2024 engagement trend", "fevs_history", "line"),
    ("Which tasks in Data, Math & IT are automated vs. augmented by AI?", "ai_tasks", "table"),
    ("Break down separations by reason across departments", "workforce_summary", "stacked_bar"),
    ("At what workload threshold does attrition spike?", "threshold_analysis", "grouped_bar"),
])
def test_chat_structured_answers(client, analytics_db, message, tool, kind):
    visuals = ask(client, message)["visuals"]
    visual = next(v for v in visuals if v["query_spec"]["tool"] == tool and v.get("chart_type", v["kind"]) == kind)
    args = visual["query_spec"]["args"]
    assert visual["title"]
    if kind == "table":
        rows = visual["rows"]
        assert rows and all(r["task_statement"] and r["major_function"] == "Data, Math & Information Technology"
                            for r in rows)
        assert any(r["automation_pct"] is not None and r["augmentation_pct"] is not None for r in rows)
        return
    series = visual["series"]
    assert series and all(s["points"] for s in series)
    points = series[0]["points"]
    if kind == "diverging":
        assert args["sub_agency_code"] == "TR93"
    elif kind == "scatter":
        assert args["x_metric"] == "eei_leaders_lead" and args["y_metric"] == "core_vol_attrition_pct"
        eligible = analytics_db.execute("""
            SELECT count(*) FROM fevs_subagency WHERE fevs_match_level='sub_agency'
            AND fevs_respondents >= 30 AND eei_leaders_lead IS NOT NULL AND sub_agency_code IN (
                SELECT sub_agency_code FROM cube_monthly_org GROUP BY 1 HAVING avg(headcount) >= 100)
        """).fetchone()[0]
        assert len(points) == eligible == 86
    elif kind == "line":
        assert len(series) == 7
        assert all([str(p["x"]) for p in s["points"]] == ["2022", "2023", "2024"] for s in series)
    elif kind == "stacked_bar":
        assert len(series) >= 3 and all(len(s["points"]) == 7 for s in series)
    else:
        assert args["predictor"] == "workload_reasonable" and len(points) == 4


def test_followup_changes_department_preserving_topic(client):
    initial = "Show 2022 to 2024 engagement trend for Commerce"
    first = ask(client, initial)
    assert first["visuals"][0]["query_spec"]["args"]["department_codes"] == ["CM"]
    follow = ask(client, "what about Treasury?", history=[
        {"role": "user", "content": initial},
        {"role": "assistant", "content": first["answer_markdown"]},
    ])
    chart = follow["visuals"][0]
    assert chart["query_spec"]["tool"] == "fevs_history"
    assert [s["name"] for s in chart["series"]] == ["Treasury"]
    assert len(chart["series"][0]["points"]) == 3


def test_pin_reorder_persists_across_requests(client):
    ids = []
    for message in ("Show 2022 to 2024 engagement trend", "Compare median pay across Commerce bureaus",
                    "At what workload threshold does attrition spike?"):
        visual = ask(client, message)["visuals"][0]
        response = client.post("/api/pins", json={"visual": visual, "question": message})
        assert response.status_code == 201
        ids.append(response.json()["pin"]["id"])
    order = [ids[1], ids[0], ids[2]]
    saved = client.post("/api/pins/reorder", json={"pin_ids": order})
    assert saved.status_code == 200
    assert saved.json()["pin_ids"] == order
    listed = client.get("/api/pins")
    assert listed.status_code == 200
    pins = listed.json()["pins"]
    assert [p["id"] for p in pins] == order
    assert all("visual" not in p for p in pins)


def test_denied_pin_refresh_omits_cached_pay_series(client):
    question = "Compare median pay across Commerce bureaus"
    chart = next(v for v in ask(client, question)["visuals"] if v["kind"] == "chart")
    assert chart["series"][0]["points"]
    pinned = client.post("/api/pins", json={
        "role_id": "enterprise_analyst", "visual": chart, "question": question,
    })
    assert pinned.status_code == 201
    response = client.post("/api/pins/refresh", json={"role_id": "noaa_manager"})
    assert response.status_code == 200
    pin, = response.json()["pins"]
    assert pin["access_denied"] is True
    assert not (pin.get("visual") or {}).get("series")


@pytest.mark.parametrize("by_function", [False, True])
def test_quarterly_panel_uses_only_opening_and_quarter_snapshots(analytics_db, by_function):
    function = "Legal, Regulatory & Compliance"
    table = "cube_monthly_org_function" if by_function else "cube_monthly_org"
    if by_function:
        rows = drivers._fetch_function_panel(analytics_db, "202607", "202609", major_function=function)
    else:
        rows = drivers._fetch_subagency_panel(analytics_db, "202607", "202609")
    irs = next(r for r in rows if r["sub_agency_code"] == "TR93")
    expected_hc, quits = analytics_db.execute(f"""
        SELECT avg(headcount), sum(seps_core_vol_quit) FILTER (period >= '202607')
        FROM {table} WHERE sub_agency_code = 'TR93' AND period BETWEEN '202606' AND '202609'
        {"AND major_function = ?" if by_function else ""}
    """, [function] if by_function else []).fetchone()
    assert irs["avg_hc"] == pytest.approx(expected_hc)
    assert irs["core_voluntary_attrition_rate"] == pytest.approx(100 * quits / expected_hc)
