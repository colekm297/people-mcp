"""Hires, exits and headcount: every place that shows them says how far apart they are, with the right dates.

Runs on the real warehouse, like test_analytics_platform.py.
"""
from __future__ import annotations

import csv
import io
import json

import duckdb
import pytest
from starlette.testclient import TestClient

from people_mcp.analytics import answer_checks, chat
from people_mcp.analytics.engine import DEFAULT_ANALYTICS_DB, PeopleAnalyticsEngine
from people_mcp.analytics.governance import get_role
from people_mcp.analytics.registry import WINDOW_TOOL_IDS, resolve_window
from people_mcp.analytics.web_server import create_app

pytestmark = pytest.mark.skipif(not DEFAULT_ANALYTICS_DB.exists(), reason="data/analytics.duckdb not built yet")
SCOPES = {"enterprise_analyst": "1=1", "census_hrbp": "sub_agency_code = 'CM63'", "noaa_manager": "sub_agency_code = 'CM54'"}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setattr(chat.urllib.request, "urlopen", lambda *a, **kw: pytest.fail("Unexpected network call"))


@pytest.fixture()
def engine(tmp_path):
    return PeopleAnalyticsEngine(db_path=DEFAULT_ANALYTICS_DB, audit_path=tmp_path / "audit.jsonl")


@pytest.fixture()
def client(tmp_path):
    return TestClient(create_app(DEFAULT_ANALYTICS_DB, tmp_path / "state.sqlite", tmp_path / "audit.jsonl"))


@pytest.mark.parametrize("window", WINDOW_TOOL_IDS)
@pytest.mark.parametrize("role", SCOPES)
def test_every_window_and_role_carries_both_figures_and_the_gap(engine, role, window):
    base, start, end, _ = resolve_window(window)
    with duckdb.connect(str(DEFAULT_ANALYTICS_DB), read_only=True) as db:
        net, hires, exits = db.execute(f"""
            SELECT SUM(headcount) FILTER (period = '{end}') - SUM(headcount) FILTER (period = '{base}'),
                   SUM(hires_total) FILTER (period BETWEEN '{start}' AND '{end}'), SUM(seps_total) FILTER (period BETWEEN '{start}' AND '{end}')
            FROM cube_monthly_org WHERE {SCOPES[role]}""").fetchone()
    for group in ("department", "sub_agency", "major_function"):
        result = engine.query_workforce_summary(get_role(role), group_by=group, window=window, limit=5)
        totals = result["totals"]
        assert (totals["total_net_change"], totals["total_hires"], totals["total_seps"]) == (net, hires, exits), group
        assert (totals["recorded_net_flow"], totals["change_not_in_records"]) == (hires - exits, net - hires + exits)
        assert f"{hires - exits:+,}" in totals["reconciliation"] and f"{abs(net):,}" in totals["reconciliation"]
        assert totals["reconciliation"] in result["caveats"]  # "How this was calculated" reads this list
        assert result["period_months"] == [base, start, end]
        for row in result["rows"]:
            if row.get("change_not_in_records") is not None:
                assert row["net_change"] == row["hires"] - row["separations"] + row["change_not_in_records"]
    trend = engine.query_monthly_trend(get_role(role), window=window)
    if "reconciliation" in trend["summary"]:
        assert (trend["summary"]["net_change"], trend["summary"]["recorded_net_flow"]) == (net, hires - exits)
        assert [r["period"] for r in trend["rows"]][0] == start


def test_the_reason_given_fits_the_window(engine):
    role = get_role("enterprise_analyst")

    def reason(window, **scope):
        return engine.query_workforce_summary(role, window=window, **scope)["totals"]["reconciliation"]

    assert "last day was September 30, 2025" in reason("12m") and "last day was September 30, 2025" in reason("2025q4")
    assert "10,000 Army records are missing" in reason("13m")
    assert "repeats about 13,300 rows" in reason("3m") and "repeats about 13,300 rows" in reason("2026q2")
    assert "OPM does not say why" in reason("2026q1")
    assert "Defense" not in reason("6m", department_codes=["TR"]) and "Army" not in reason("6m", sub_agency_codes=["TR93"])


def test_september_30_exits_explain_octobers_unrecorded_drop():
    """The evidence behind the timing note: bureau by bureau, September buyouts track October's unexplained drop."""
    with duckdb.connect(str(DEFAULT_ANALYTICS_DB), read_only=True) as db:
        r, bureaus = db.execute("""
            WITH b AS (SELECT sub_agency_code, SUM(seps_drp) FILTER (period = '202509') AS wave,
                SUM(headcount) FILTER (period = '202509') - SUM(headcount) FILTER (period = '202510')
                + SUM(hires_total) FILTER (period = '202510') - SUM(seps_total) FILTER (period = '202510') AS unexplained
                FROM cube_monthly_org GROUP BY 1)
            SELECT corr(wave, unexplained), COUNT(*) FROM b WHERE wave >= 200""").fetchone()
    assert bureaus == 70 and r > 0.9


def test_cuts_and_csv_show_the_gap_too(engine, client):
    role = get_role("enterprise_analyst")
    for result in (engine.query_workforce_cut(role, dimension="state", include_attrition=True),
                   engine.query_workforce_cut(role, dimension="age_band", include_attrition=True, window="6m")):
        assert "Recorded hires minus recorded exits" in result["reconciliation"] and result["caveats"][0] == result["reconciliation"]
    export = client.post("/api/export-csv", json={"visual_context": {"tool": "query_workforce_summary", "args": {"window": "12m"}}})
    rows = list(csv.DictReader(io.StringIO(export.text)))
    for row in rows:
        net, flow, gap = (int(row[c]) for c in ("Net Headcount Change", "Recorded Hires Minus Exits", "Headcount Change Not In Hire Or Exit Records"))
        assert flow == int(row["New Hires"]) - int(row["Total Separations"]) and net == flow + gap


def test_offline_answers_state_the_gap(client):
    for message in ("Compare hiring and separations by department", "Chart monthly hiring against total separations"):
        body = client.post("/api/chat", json={"message": message, "filters": {"window": "12m"}}).json()
        assert "-24,311" in body["answer_markdown"] and "117,361" in body["answer_markdown"], message
        assert "-93,050" in body["answer_markdown"] and "shrink through attrition" not in body["answer_markdown"]
        assert any("-93,050" in c for c in body["provenance"]["caveats"])


def test_totals_cover_the_scope_not_the_top_rows(engine):
    result = engine.query_workforce_summary(get_role("enterprise_analyst"), group_by="sub_agency", department_codes=["TR"],
                                            window="6m", sort_by="net_change_pct", sort_order="asc", limit=5)
    assert len(result["rows"]) == result["shown_totals"]["groups_shown"] == 5
    assert result["totals"]["total_headcount"] == 83063 and result["totals"]["total_net_change"] == -2151
    assert result["shown_totals"]["total_net_change"] == sum(r["net_change"] for r in result["rows"]) == -264


def test_the_leader_is_ranked_over_every_bureau_not_the_page_shown(engine):
    """Sorted by percentage, the ten rows shown leave out the IRS, which lost the most people."""
    result = engine.query_workforce_summary(get_role("enterprise_analyst"), group_by="sub_agency", sort_by="net_change_pct",
                                            sort_order="asc", limit=10)
    assert "INTERNAL REVENUE SERVICE" not in {r["name"] for r in result["rows"]}
    assert result["lowest"]["net_change"] == {"name": "INTERNAL REVENUE SERVICE", "value": -24189}
    assert result["ranked_over"].startswith("all ") and len(result["rows"]) == 10


def test_the_leader_on_each_measure_is_computed(engine):
    result = engine.query_workforce_summary(get_role("census_hrbp"), group_by="major_function", sort_by="net_change", sort_order="asc")
    assert result["rows"][0]["name"] == "Data, Math & Information Technology"
    assert result["highest"]["separations"] == {"name": "General Operations & Administration", "value": 2638}
    assert result["lowest"]["net_change"]["name"] == "Data, Math & Information Technology"


def test_monthly_averages_are_supplied_and_respect_small_groups(engine):
    average = engine.query_monthly_trend(get_role("enterprise_analyst"), department_codes=["TR"], window="13m")["summary"]["monthly_average"]
    assert (average["separations"], average["hires"]) == (round(30805 / 13), round(5517 / 13))
    small = engine.query_monthly_trend(get_role("enterprise_analyst"), sub_agency_codes=["CM59"], window="6m")["summary"]
    for key, value in small["monthly_average"].items():
        assert small.get(f"total_{key}") is not None or key not in ("hires", "separations"), (key, value)


def test_quartiles_are_described_by_their_edges(engine):
    bins = engine.run_threshold_analysis(get_role("enterprise_analyst"), predictor="workload_reasonable")["bins"]
    assert bins[0]["range"].endswith(" to 63.18") and "predictor_mean" not in bins[0]


def test_layoffs_are_separate_from_other_involuntary_exits(engine, client):
    totals = engine.query_workforce_summary(get_role("enterprise_analyst"))["totals"]
    assert (totals["total_involuntary_rif"], totals["total_reductions_in_force"]) == (16051, 380)
    answer = client.post("/api/chat", json={"message": "How many people were laid off?"}).json()["answer_markdown"]
    history = [{"role": "user", "content": "How many people were laid off?"}, {"role": "assistant", "content": answer}]
    follow = client.post("/api/chat", json={"message": "Which department had the most?", "history": history}).json()["answer_markdown"]
    assert "**Health & Human Services** had the most layoffs of any department" in follow
    assert "**380 employees** were laid off" in answer and "mostly terminations and expired appointments" in answer


def test_bureau_that_was_folded_into_another_is_flagged(engine):
    result = engine.query_workforce_summary(get_role("enterprise_analyst"), group_by="sub_agency", sort_by="net_change", limit=10)
    assert "T2COM" in result["bureau_moves"] and "FUTURES COMMAND" in result["bureau_moves"]
    assert "REVENUE" not in result["bureau_moves"]


# --- the live agent, with only the provider faked --------------------------------------------------

def run_agent(client, monkeypatch, *parts, message="Compare hiring and separations by department over the last year", **body):
    script, seen = iter(parts), []

    def generate(self, payload, turn):
        seen.append(json.loads(json.dumps(payload["contents"])))
        return {"role": "model", "parts": [next(script)]}

    monkeypatch.setattr(chat.ConversationalAnalyst, "llm_mode", lambda self: "gemini")
    monkeypatch.setattr(chat.ConversationalAnalyst, "_generate", generate)
    return client.post("/api/chat", json={"message": message, **body}).json(), seen


def call(name, **args):
    return {"functionCall": {"name": name, "args": args}}


# The chart request the live model sent, word for word. It asked for both measures and got one bar per department.
HIRING_CHART = dict(kind="chart", chart_type="grouped_bar", title="Hiring and Separations by Department",
                    subtitle="Hires vs Separations across the 7 tracked departments (Sep 2025 – Sep 2026)", unit="count", x_key="name",
                    y_keys=["hires", "separations"], columns=["name", "hires", "separations"])


@pytest.mark.parametrize("change", [{}, {"y_keys": ["hires"]}, {"y_keys": ["hires"], "columns": []},
                                    {"y_keys": ["hires"], "columns": [], "title": "Hiring vs Separations (Past Year)"}])
def test_a_comparison_chart_draws_both_sides(client, monkeypatch, change):
    body, _ = run_agent(client, monkeypatch, call("query_workforce_summary", window="12m"),
                        call("attach_visual", **{**HIRING_CHART, **change}), {"text": "Exits beat hires from October 2025 to September 2026."})
    chart, = body["visuals"]
    assert [s["name"] for s in chart["series"]] == ["New Hires", "Total Separations"]
    assert all(len(s["points"]) == 8 for s in chart["series"]) and chart["unit"] == "count" and chart["chart_type"] == "grouped_bar"
    assert "Past Year" not in chart["title"] and chart["subtitle"].endswith("October 2025 to September 2026")


def test_separations_are_a_count_not_a_ratio():
    assert chat._column_format("separations", [{"separations": 5}]) == "int"  # "sepaRATIOns"
    assert chat._column_format("backfill_ratio", [{"backfill_ratio": 0.5}]) == "ratio"


def test_charts_match_their_titles_and_dates(client, monkeypatch):
    def drawn(**config):
        body, _ = run_agent(client, monkeypatch, call("query_workforce_summary", window="13m"),
                            call("attach_visual", kind="chart", chart_type="horizontal_bar", x_key="name", **config),
                            {"text": "Headcount fell from August 2025 to September 2026."}, message="Compare the departments")
        return body["visuals"][0]

    extra = drawn(title="Buyout Exits by Department", y_keys=["drp_exits", "net_change"])
    assert [s["name"] for s in extra["series"]] == ["Deferred Resignations"] and extra["subtitle"] == "September 2025 to September 2026"
    change = drawn(title="Headcount Change (Sep 2025 – Sep 2026)", y_keys=["net_change"], series_by="name")
    assert len(change["series"]) == 1 and len(change["series"][0]["points"]) == 8
    assert change["title"] == "Headcount Change" and change["subtitle"] == "End of August 2025 to end of September 2026"


def test_one_number_is_not_charted_and_a_table_keeps_the_asked_columns(client, monkeypatch):
    body, seen = run_agent(client, monkeypatch, call("query_workforce_summary", group_by="sub_agency"),
                           call("attach_visual", kind="chart", title="Workforce Change", x_key="name", y_keys=["net_change_pct"]),
                           {"text": "NOAA shrank from August 2025 to September 2026."}, message="How is my workforce changing?", role_id="noaa_manager")
    assert body["visuals"] == [] and seen[-1][-1]["parts"][0]["functionResponse"]["response"]["attached"] is False
    body, _ = run_agent(client, monkeypatch, call("query_workforce_summary"),
                        call("attach_visual", **{**HIRING_CHART, "kind": "table", "columns": ["name", "headcount", "hires", "separations"]}),
                        {"text": "Here is the table as of September 2026."}, message="Put headcount, hires and exits in a table")
    assert [c["key"] for c in body["visuals"][0]["columns"]] == ["name", "headcount", "hires", "separations"]


def test_a_wrong_figure_goes_back_to_the_model_once(client, monkeypatch):
    body, seen = run_agent(
        client, monkeypatch, call("query_workforce_summary", window="12m"),
        {"text": "NASA had the highest separation rate at 12.71% in September 2026."},
        {"text": "NASA had the highest separation rate at 21.58% in September 2026."})
    assert "12.71% is total_sep_rate_pct for Commerce, not for NASA" in seen[-1][-1]["parts"][0]["text"]
    assert "21.58%" in body["answer_markdown"] and "12.71" not in body["answer_markdown"]


def test_sidebar_filters_survive_a_follow_up(client, monkeypatch):
    """The live model dropped the Treasury filter on a follow-up and charted Army bureaus."""
    filters = {"department": "TR", "window": "6m"}
    tool = call("query_workforce_summary", group_by="sub_agency", window="13m")
    done = {"text": "Exits were mostly quits from April 2026 to September 2026."}
    body, seen = run_agent(client, monkeypatch, tool, done, message="Is that quits or retirements?", filters=filters)
    rows = seen[-1][-1]["parts"][0]["functionResponse"]["response"]["rows"]
    assert rows and {r["code"][:2] for r in rows} == {"TR"}
    assert body["visual_context"]["args"]["window"] == "6m" and body["visual_context"]["args"]["departments"] == ["TR"]
    asked = call("query_workforce_summary", window="13m", departments=["CM"])
    body, _ = run_agent(client, monkeypatch, asked, done, message="And Commerce since August 2025 to September 2026?", filters=filters)
    assert body["visual_context"]["args"] == {"window": "13m", "departments": ["CM"]}


@pytest.mark.parametrize("role", ["census_hrbp", "noaa_manager"])
def test_the_prompt_gives_a_scoped_role_no_outside_figures(engine, role):
    """Worked examples in the prompt carried Treasury payroll and Census attrition to every role."""
    prompt = chat._system(get_role(role), engine.governed_schema())
    for figure in ("94,317", "37,852", "22,802", "16,748", "1.46B", "15.0%", "78K"):
        assert figure not in prompt
    assert "including the September 2025" not in prompt


def test_a_question_about_bureaus_is_grouped_by_bureau(client, monkeypatch):
    _, seen = run_agent(client, monkeypatch, call("query_workforce_summary", window="13m", sort_by="net_change", limit=10),
                        {"text": "The IRS lost the most from August 2025 to September 2026."}, message="Which bureaus lost the most people?")
    rows = seen[-1][-1]["parts"][0]["functionResponse"]["response"]["rows"]
    assert rows[0]["name"] == "INTERNAL REVENUE SERVICE"


def test_a_short_follow_up_keeps_the_measure_it_follows(client, monkeypatch):
    history = [{"role": "user", "content": "How many layoffs were there?"}, {"role": "assistant", "content": "There were 380."}]
    _, seen = run_agent(client, monkeypatch, {"text": "HHS."}, message="Which department had the most?", history=history)
    assert 'Follow-up to: "How many layoffs were there?"' in seen[0][-1]["parts"][0]["text"]
    for own_measure in ("Which department has the best pay?", "How many people retired?"):
        assert chat._followup_hint(own_measure, history) == ""
    assert chat._followup_hint("Which department had the most?", []) == ""


def test_a_title_that_promises_an_undrawn_measure_is_replaced(client, monkeypatch):
    body, _ = run_agent(client, monkeypatch, call("query_workforce_summary", departments=["TR", "DL"]),
                        call("attach_visual", kind="chart", chart_type="grouped_bar", x_key="name", title="Treasury and Labor Quits and Pay",
                             subtitle="Quits and average pay", y_keys=["core_vol_attrition_pct"]),
                        {"text": "Treasury quits ran higher from September 2025 to September 2026."}, message="Compare Treasury and Labor on quits and pay")
    chart, = body["visuals"]
    assert chart["title"] == "Core Voluntary Quits (%) by Department" and chart["subtitle"] == "September 2025 to September 2026"


# --- survey scores and exits --------------------------------------------------------------------------

OUTCOMES = {"core_voluntary_attrition_rate": "seps_core_vol_quit", "drp_takeup_rate": "seps_drp", "total_separation_rate": "seps_total"}


@pytest.mark.parametrize("window", [w for w in WINDOW_TOOL_IDS])
@pytest.mark.parametrize("outcome", [*OUTCOMES, "net_headcount_change_pct"])
def test_no_window_or_outcome_lists_factors_its_fit_does_not_support(engine, window, outcome):
    result = engine.run_driver_attribution(get_role("enterprise_analyst"), outcome=outcome, quarter=window.upper() if "q" in window else window)
    checks = [v for v in result["held_out_checks"].values() if v is not None]
    assert result["supports_factor_list"] == bool(result["drivers"]) == (not result["relationships"])
    if min(checks) < 0.05 - 0.005:
        assert result["drivers"] == result["top_playbooks"] == []
    assert not answer_checks.claims_cause(result["verdict"]) and "not a person" in result["unit_note"]
    assert "standardized_beta" not in json.dumps(result) and "signal_strength" not in json.dumps(result)


def test_every_reported_correlation_and_rate_matches_the_warehouse(engine):
    result = engine.run_driver_attribution(get_role("enterprise_analyst"))
    with duckdb.connect(str(DEFAULT_ANALYTICS_DB), read_only=True) as db:
        for key in ("eei_overall", "workload_reasonable", "intent_to_leave_pct"):
            r, n = db.execute(f"""
                WITH o AS (SELECT sub_agency_code, AVG(headcount) hc, 100.0 * SUM(seps_core_vol_quit) FILTER (period >= '202509') / AVG(headcount) rate
                           FROM cube_monthly_org GROUP BY 1 HAVING AVG(headcount) >= 100)
                SELECT corr(f.{key}, o.rate), COUNT(*) FROM o JOIN fevs_subagency f USING (sub_agency_code)
                WHERE f.fevs_match_level = 'sub_agency' AND f.fevs_respondents >= 30""").fetchone()
            row = next(x for x in result["relationships"] if x["factor_key"] == key)
            assert n == result["sample_units"] and row["correlation_r"] == pytest.approx(r, abs=0.006)
    scatter = engine.query_bureau_scatter(get_role("enterprise_analyst"), x_metric="eei_overall")["trendline"]
    engagement = result["relationships"][0]
    assert (round(scatter["r"], 2), scatter["r_95_low"], scatter["r_95_high"]) == (engagement["correlation_r"], engagement["correlation_r_95_low"], engagement["correlation_r_95_high"])


def test_a_handful_of_bureaus_shows_no_relationship(engine):
    result = engine.query_bureau_scatter(get_role("enterprise_analyst"), department_codes=["HE"])
    assert 5 <= len(result["rows"]) < 10
    assert "too few" in result["trendline"]["reading"] and "95%" not in chat.ConversationalAnalyst._build_scatter_chart(result, {})["subtitle"]


def test_no_quartile_comparison_claims_a_tipping_point(engine):
    from people_mcp.analytics.drivers import EXTRA_CURVE_SPECS, PREDICTOR_SPECS
    for key, *_ in PREDICTOR_SPECS + EXTRA_CURVE_SPECS:
        for outcome in ("core_voluntary_attrition_rate", "drp_takeup_rate"):
            curve = engine.run_threshold_analysis(get_role("enterprise_analyst"), predictor=key, outcome=outcome)
            assert curve["shape"] in ("no_clear_pattern", "uneven", "steady") and "largest_step" not in curve
            assert (curve["shape"] == "no_clear_pattern") == (curve["chance_of_groups_this_far_apart"] >= 0.05)
            assert "no tipping point" in curve["summary"] or "does not locate a tipping point" in curve["summary"]


ENGAGEMENT = "Does low engagement predict who quits?"


def test_the_engagement_question_gets_a_plain_no(client, monkeypatch):
    """The answer the live model gave, word for word, on the tool result as it is now."""
    claims = ("Turnover is driven more strongly by immediate supervisor effectiveness, workload sustainability, and AI task exposure.\n\n"
              "- **Stronger Retention Drivers:** Immediate supervisor effectiveness and workload exert a much stronger downward pull on core voluntary attrition.\n"
              "- **AI Task Exposure:** Higher observed AI exposure increases core voluntary turnover, a key pressure point.")
    chart = dict(kind="chart", chart_type="horizontal_bar", title="Drivers of Core Voluntary Attrition", unit="ratio", x_key="factor_label", y_keys=["standardized_beta"])
    body, seen = run_agent(client, monkeypatch, call("run_driver_attribution", outcome="core_vol_attrition_pct"), call("attach_visual", **chart),
                           {"text": claims}, {"text": claims}, message=ENGAGEMENT)
    sent = json.dumps(seen[1])
    assert "do not predict quit rates" in sent and "standardized_beta" not in sent and '"top_playbooks": []' in sent
    answer = body["answer_markdown"]
    assert answer.startswith("These survey scores and workforce traits do not predict quit rates") and "not a person" in answer
    assert not any(word in answer.lower() for word in ("driven", "pull", "increases", "pressure"))
    visual, = body["visuals"]
    assert visual["title"] == "Each Survey Score Against Quit Rates" and visual["unit"] == "score"
    points = visual["series"][0]["points"]
    assert points[0]["x"] == "Overall Engagement (EEI)" and all(p["meta"]["ci_low"] <= p["y"] <= p["meta"]["ci_high"] for p in points)


def test_offline_answers_about_exits_claim_no_cause(client):
    for question in (ENGAGEMENT, "What drives attrition?", "What predicts deferred resignations in Defense?", "Diagnose IRS on deferred resignations",
                     "Why is Census an outlier on attrition?", "Is there a workload tipping point for quits?", "Plot 2024 leadership trust vs. voluntary attrition"):
        body = client.post("/api/chat", json={"message": question}).json()
        prose = body["answer_markdown"].replace("tipping point", "")
        assert not any(answer_checks.claims_cause(s) for s in answer_checks._sentences(prose)), prose
        titles = " ".join(f"{v['title']} {v['subtitle']}" for v in body["visuals"])
        assert not answer_checks.claims_cause(titles), titles


# --- a rewrite must not break what was right ------------------------------------------------------------

def test_a_correct_first_draft_beats_a_rewrite_that_breaks_it(client, monkeypatch):
    """"Fell by 15,898 and 10,489" came back from a correction as "10,489 and 10,489"."""
    right = ("After the IRS, the United States Army Futures Command and U.S. Army Training and Doctrine Command fell by 15,898 and 10,489 "
             "from August 2025 to September 2026.")
    asked = call("query_workforce_summary", window="13m", group_by="sub_agency", sort_by="net_change", sort_order="asc", limit=10)
    body, seen = run_agent(client, monkeypatch, asked, {"text": right}, message="Which bureaus lost the most people?")
    assert len(seen) == 2 and right[:-1] in body["answer_markdown"]  # no correction is asked for
    broken = right.replace("15,898", "10,489")
    invented = f"{right} The IRS lost 31,313."
    body, seen = run_agent(client, monkeypatch, asked, {"text": invented}, {"text": f"{broken} The IRS lost 31,313."}, message="Which bureaus lost the most people?")
    assert len(seen) == 3 and "15,898 and 10,489" in body["answer_markdown"] and "31,313" not in body["answer_markdown"]


def test_tool_results_with_hidden_cells_say_so_neutrally(client, monkeypatch):
    wrong = "NIST (fewer than 5 layoffs) and others are blank as of September 2026."
    body, seen = run_agent(client, monkeypatch, call("query_workforce_summary", window="13m", group_by="sub_agency", departments=["CM"]),
                           {"text": wrong}, {"text": wrong}, message="Which Commerce bureaus had layoffs?")
    assert "hidden to protect small groups" in json.dumps(seen[1])
    assert "fewer than 5" not in body["answer_markdown"] and "hidden to protect small groups" in body["answer_markdown"]


# --- bureaus by name -------------------------------------------------------------------------------------

def test_a_bureau_can_be_asked_for_by_name(client, engine, monkeypatch):
    names = ["Army Futures Command", "Army Training and Doctrine Command", "Naval Facilities Engineering Command"]
    question = f"Compare the headcount change at {names[0]}, {names[1]} and {names[2]}."
    text = f"{names[0]}, {names[1]} and {names[2]} fell by 15,898, 10,489 and 10,192 from August 2025 to September 2026."
    body, seen = run_agent(client, monkeypatch, call("query_workforce_summary", window="13m", group_by="sub_agency", sub_agencies=names), {"text": text}, message=question)
    assert body["answer_markdown"].startswith(text) and len(seen) == 2
    # Offline, "Engineering" and "Facilities" in a bureau's name are not job functions.
    monkeypatch.undo()
    monkeypatch.setenv("GEMINI_API_KEY", "")
    offline = client.post("/api/chat", json={"message": question}).json()
    assert "Engineering & Architecture" not in offline["answer_markdown"]
    assert {p["x"] for v in offline["visuals"] for s in v["series"] for p in s["points"]} >= {"Army Training and Doctrine Command", "Naval Facilities Engineering Command"}


def test_an_unknown_or_outside_bureau_name_is_not_an_empty_answer(engine):
    analyst = chat.ConversationalAnalyst(engine, None)
    with pytest.raises(ValueError, match="Close names: army futures command"):
        analyst._query(get_role("enterprise_analyst"), "query_workforce_summary", {"sub_agencies": ["Army Future Command"]})
    for name in ("Internal Revenue Service", "TR93", "No Such Bureau"):
        with pytest.raises(chat.AnalyticsAccessDenied):
            analyst._query(get_role("noaa_manager"), "query_workforce_summary", {"sub_agencies": [name]})


def test_an_answer_without_figures_is_not_sent_to_fetch_some(client, monkeypatch):
    prose = "These models cannot identify which individual employees across these 7 federal departments might leave."
    body, seen = run_agent(client, monkeypatch, {"text": prose}, message="So which employees are a flight risk?")
    assert body["answer_markdown"] == prose and len(seen) == 1


# --- rankings by count ------------------------------------------------------------------------------------

COUNTS = {"drp_exits": "seps_drp", "core_vol_quits": "seps_core_vol_quit", "core_retirements": "seps_core_retirement", "separations": "seps_total", "hires": "hires_total"}


@pytest.mark.parametrize("sort_by", COUNTS)
def test_the_most_buyouts_quits_or_hires_can_be_asked_for(engine, sort_by):
    """The tool once refused these, and the model's own SQL counted every exit as a buyout."""
    with duckdb.connect(str(DEFAULT_ANALYTICS_DB), read_only=True) as db:
        expected = db.execute(f"SELECT sub_agency_code, SUM({COUNTS[sort_by]}) n FROM cube_monthly_org WHERE period >= '202509' GROUP BY 1 ORDER BY n DESC LIMIT 5").fetchall()
    result = chat.ConversationalAnalyst(engine, None)._query(
        get_role("enterprise_analyst"), "query_workforce_summary", {"group_by": "sub_agency", "sort_by": sort_by, "limit": 5})
    assert [(r["code"], r[sort_by]) for r in result["rows"]] == expected


def test_a_hidden_value_gives_nothing_away_by_its_place_in_the_order(engine):
    rows = engine.query_workforce_summary(get_role("enterprise_analyst"), group_by="sub_agency", department_codes=["HE"], sort_by="reductions_in_force", limit=50)["rows"]
    shown = [r["reductions_in_force"] for r in rows]
    hidden = [r["name"] for r in rows if r["reductions_in_force"] is None]
    assert len(hidden) >= 2 and shown[-len(hidden):] == [None] * len(hidden) and hidden == sorted(hidden)
    assert shown[:-len(hidden)] == sorted(shown[:-len(hidden)], reverse=True)


def test_a_count_of_every_exit_cannot_be_labelled_buyouts(engine):
    analyst, role = chat.ConversationalAnalyst(engine, None), get_role("enterprise_analyst")

    def sql(select, where=""):
        return analyst._query(role, "run_governed_sql", {"sql": f"SELECT sub_agency, {select} FROM v_separations {where} GROUP BY sub_agency ORDER BY 2 DESC LIMIT 5"})

    for alias in ("drp_exits", "buyouts", "core_quits", "retirements", "layoffs"):
        with pytest.raises(ValueError, match="would count every kind of exit"):
            sql(f"SUM(cnt)::BIGINT AS {alias}")
    assert sql("SUM(cnt)::BIGINT AS separations")["rows"][0]["separations"] == 27720
    assert sql("SUM(cnt)::BIGINT AS drp_exits", "WHERE drp_indicator = 'Y'")["rows"][0]["drp_exits"] == 21125
    assert sql("SUM(CASE WHEN separation_bucket = 'Core Voluntary Quit' THEN cnt ELSE 0 END)::BIGINT AS core_quits")["rows"]
    assert "'Deferred Resignation (DRP)'" in sql("SUM(cnt)::BIGINT AS drp_exits", "WHERE drp_indicator = 'Yes'")["note"]


def unfinished(client, monkeypatch, *parts, message, error=None):
    """The model runs these replies, then returns nothing usable: empty content, or an error from the provider."""
    script = iter(parts)

    def generate(self, payload, turn):
        part = next(script, None)
        if part is None and error:
            raise error
        return {"role": "model", "parts": [part]} if part else {}

    monkeypatch.setattr(chat.ConversationalAnalyst, "llm_mode", lambda self: "gemini")
    monkeypatch.setattr(chat.ConversationalAnalyst, "_generate", generate)
    body = client.post("/api/chat", json={"message": message}).json()
    assert "could not be finished" not in body["answer_markdown"] and len(body["visuals"]) == 1
    return body["answer_markdown"]


TENURE = "Which tenure group has the highest quit rate?"
BY_TENURE = (call("query_workforce_cut", dimension="tenure_band", include_attrition=True, window="13m"),
             call("attach_visual", kind="chart", chart_type="horizontal_bar", title="Quit Rate by Tenure Group", x_key="name", y_keys=["core_vol_attrition_pct"]))


def test_a_draft_that_needed_a_correction_is_repaired_not_thrown_away(client, monkeypatch):
    """The live model's draft was right but for "of the groups shown". It sent no usable rewrite, and the reader got no answer."""
    draft = "The **1-3 years** tenure group has the highest quit rate, at **8.76%**, from September 2025 to September 2026."
    answer = unfinished(client, monkeypatch, *BY_TENURE, {"text": draft}, message=TENURE)
    assert answer.startswith(draft) and "cover only the groups shown" in answer
    echoed = unfinished(client, monkeypatch, *BY_TENURE, {"text": draft}, {"text": '```json\n{"kind": "chart", "title": "Quit Rate"}\n```'}, message=TENURE)
    assert echoed == answer


@pytest.mark.parametrize("error", [None, chat._BudgetReached("cap"), ValueError("bad reply")])
def test_with_no_draft_the_answer_is_written_from_the_table(client, monkeypatch, error):
    answer = unfinished(client, monkeypatch, *BY_TENURE, message=TENURE, error=error)
    assert answer.startswith("**1-3 yrs** has the highest quit rate, at **8.76%**. Next: 3-5 yrs (5.97%), 5-10 yrs (4.39%), 10-20 yrs (2.19%), 20+ yrs (")
    assert "cover only the groups shown" in answer


def test_the_table_is_read_the_way_the_question_asks(client, monkeypatch):
    lost = call("query_workforce_summary", window="13m", group_by="sub_agency", sort_by="net_change", sort_order="asc", limit=10)
    answer = unfinished(client, monkeypatch, lost, call("attach_visual", kind="chart", title="Largest Losses", x_key="name", y_keys=["net_change"]),
                        message="Which bureaus lost the most people?")
    assert answer.startswith("**IRS** has the largest drop in headcount, at **24,189**. Next: United States Army Futures Command (15,898)")
    buyouts = call("query_workforce_summary", window="13m", group_by="sub_agency", sort_by="drp_exits", limit=5)
    assert unfinished(client, monkeypatch, buyouts, message="Rank the five bureaus with the most buyouts.").startswith(
        "**IRS** has the highest number of buyout exits, at **21,125**. Next: Air Force Materiel Command (4,378), Forest Service (4,002), Naval Sea Systems Command (3,044), Army Corps of Engineers (2,793).")
    # Seen live when the budget ran out: the IRS's own rate, 25.26%, was given as its share.
    assert unfinished(client, monkeypatch, buyouts, message="What share of all buyouts came from the IRS?").startswith("**IRS** had **21,125** of the 97,731 buyout exits, or **21.6%**.")
    survey = unfinished(client, monkeypatch, call("run_driver_attribution", outcome="core_vol_attrition_pct"), message="Do survey scores predict quits?")
    assert survey.startswith("These survey scores and workforce traits do not predict quit rates")


def test_an_empty_first_reply_is_retried(client, monkeypatch):
    replies = iter([{}, {"parts": [call("query_workforce_summary", window="13m", group_by="department")]}, {"parts": [{"text": "Headcount fell from August 2025 to September 2026."}]}])
    monkeypatch.setattr(chat.ConversationalAnalyst, "llm_mode", lambda self: "gemini")
    monkeypatch.setattr(chat.ConversationalAnalyst, "_generate", lambda self, payload, turn: {"role": "model", **next(replies)})
    body = client.post("/api/chat", json={"message": "How did headcount change?"}).json()
    assert body["answer_markdown"].startswith("Headcount fell") and body["provenance"]["llm_mode"] == "gemini"


# --- a named comparison is about the named -----------------------------------------------------------------

@pytest.mark.parametrize("question,group,names", [
    ("Compare quits at Naval Sea Systems Command and Air Force Materiel Command.", "sub_agency", {"Naval Sea Systems Command", "Air Force Materiel Command"}),
    ("Compare quits at Defense and Treasury.", "department", {"Defense", "Treasury"}),
])
def test_a_named_comparison_charts_only_the_named(client, monkeypatch, question, group, names):
    """The live model fetched 50 Defense bureaus to compare two, and the chart drew twelve."""
    wide = dict(window="13m", group_by=group, limit=50, **({"departments": ["DOD"]} if group == "sub_agency" else {}))
    body, _ = run_agent(client, monkeypatch, call("query_workforce_summary", **wide),
                        call("attach_visual", kind="chart", chart_type="horizontal_bar", title="Quits", x_key="name", y_keys=["core_vol_quits"]),
                        {"text": "Quits from September 2025 to September 2026."}, message=question)
    chart, = body["visuals"]
    assert {p["x"] for p in chart["series"][0]["points"]} == names
    # The model's chart request still quotes the call as it sent it, and may list columns without y_keys.
    wanted = ["name", "core_vol_quits", "core_retirements", "drp_exits"]
    body, _ = run_agent(client, monkeypatch, call("query_workforce_summary", **wide),
                        call("attach_visual", kind="chart", chart_type="grouped_bar", title="Exits", x_key="name", columns=[{"key": k} for k in wanted],
                             source_tool="query_workforce_summary", source_args=wide),
                        {"text": "Quits from September 2025 to September 2026."}, message=question)
    assert [s["name"] for s in body["visuals"][0]["series"]] == ["Core Voluntary Quits", "Core Retirements", "Deferred Resignations"]
    pinned = chat.ConversationalAnalyst(PeopleAnalyticsEngine(), None).execute_visual_spec(get_role("enterprise_analyst"), chart["query_spec"])
    assert {p["x"] for p in pinned["series"][0]["points"]} == names


def test_a_comparison_with_everyone_else_stays_wide(client, monkeypatch):
    body, _ = run_agent(client, monkeypatch, call("query_workforce_summary", window="13m", group_by="department"),
                        call("attach_visual", kind="chart", chart_type="horizontal_bar", title="Quits", x_key="name", y_keys=["core_vol_quits"]),
                        {"text": "Quits from September 2025 to September 2026."}, message="How do Defense and Treasury quits compare with the other departments?")
    assert len(body["visuals"][0]["series"][0]["points"]) == 8


def test_maths_marks_around_a_number_are_removed():
    assert chat._split_answer("r = +0.46, 95% range $+0.18$ to $+0.69$.")[0] == "r = +0.46, 95% range +0.18 to +0.69."
    assert chat._split_answer("Pay ranges from $90,000 to $120,000.")[0] == "Pay ranges from $90,000 to $120,000."


@pytest.mark.parametrize("question,args", [
    ("How many of those were buyouts?", {}), ("Why did headcount drop?", {}), ("Give me an overview", {}), ("Compare hiring and separations by department", {}),
    ("Which bureau had the lowest quit rate?", {"group_by": "sub_agency", "sort_by": "core_vol_attrition_pct", "limit": 5}),
])
def test_an_unclear_question_is_not_guessed_at_from_the_table(engine, question, args):
    turn = chat._Turn(get_role("enterprise_analyst"), question)
    turn.asked = question
    analyst = chat.ConversationalAnalyst(engine, None)
    turn.sources.append(("query_workforce_summary", args, analyst._query(turn.role, "query_workforce_summary", {"window": "13m", **args})))
    assert chat._in_words(turn) == ""
    turn.asked = "So which employees are a flight risk?"
    assert "no named or individual employees" in chat._in_words(turn)


def test_years_of_service_do_not_jump_when_opm_changed_its_column(engine):
    """OPM's own column added veterans' military time in early 2026, and the average went from 12.2 years to 13.7 in a month. The leave date did not."""
    with engine._connect() as con:
        years = [y for _, y in con.execute("select period, sum(tenure_sum) / sum(tenure_n) from cube_monthly_org group by 1 order by 1").fetchall()]
    assert max(abs(b - a) for a, b in zip(years, years[1:])) < 0.2


def test_temporary_staff_come_with_the_appointments_opm_did_not_code(client, engine):
    with engine._connect() as con:
        n = con.execute("select sum(cnt) from employment_latest where appointment_stability not in ('Permanent', 'Term / Non-Permanent')").fetchone()[0]
    for q in ("How many temporary or term employees are there?", "Show permanent vs term appointments by department"):
        assert f"no usable code for {n:,} appointments" in client.post("/api/chat", json={"message": q}).json()["answer_markdown"]
    assert "usable code" not in client.post("/api/chat", json={"message": "How many people work at the IRS?"}).json()["answer_markdown"]


ENGINEERS = "SELECT sum(cnt) FROM employment_latest WHERE major_function = 'Engineering & Architecture' AND stem_occupation_type = 'ENGINEERING OCCUPATIONS' AND occupational_series NOT ILIKE '%ARCHITECTURE%'"


@pytest.mark.parametrize("asked", ["how many engineers does NASA have", "How many engineers does NASA have?", "how many engineers are at nasa right now", "How many engineers work for the space agency?"])
def test_nasa_engineers_are_counted_the_same_with_the_ai_on_or_off(client, engine, monkeypatch, asked):
    with engine._connect() as con:
        assert con.execute(ENGINEERS + " AND department_code = 'NN'").fetchone()[0] == 9761  # counted in OPM's September 2026 file too
    off = client.post("/api/chat", json={"message": asked}).json()
    assert off["answer_markdown"].startswith("NASA had **9,761 engineers** in September 2026, 57% of 17,152 employees.") and "10,600" in off["answer_markdown"]
    monkeypatch.setattr(chat.ConversationalAnalyst, "llm_mode", lambda self: "gemini")
    monkeypatch.setattr(chat.ConversationalAnalyst, "_generate", lambda *a, **k: pytest.fail("no model is needed"))
    assert client.post("/api/chat", json={"message": asked}).json()["answer_markdown"] == off["answer_markdown"]


def test_engineers_elsewhere_and_for_everyone(client, engine):
    with engine._connect() as con:
        commerce, every = (con.execute(ENGINEERS + where).fetchone()[0] for where in (" AND department_code = 'CM'", ""))
    ask = lambda q, role="enterprise_analyst": client.post("/api/chat", json={"message": q, "role_id": role}).json()  # noqa: E731
    assert f"Commerce had **{commerce:,} engineers**" in ask("How many engineers does Commerce have?")["answer_markdown"]
    assert f"**{every:,} engineers**" in ask("How many engineers are there?")["answer_markdown"]
    assert ask("how many engineers does NASA have", "noaa_manager")["access_denied"]
    for longer in ("How many engineers left NASA?", "How many engineers has NASA hired since June?", "How many engineers does the Army have?"):
        assert "had **9,761" not in ask(longer)["answer_markdown"] and "Defense had" not in ask(longer)["answer_markdown"]


def test_what_opm_does_not_say_about_nasa_is_said(client, monkeypatch):
    ask = lambda q: client.post("/api/chat", json={"message": q}).json()["answer_markdown"]  # noqa: E731
    assert "doesn't name NASA" in ask("What is employee engagement at NASA?")
    assert "high school education" in ask("Break down NASA by education level")
    monkeypatch.setattr(chat.ConversationalAnalyst, "llm_mode", lambda self: "gemini")
    monkeypatch.setattr(chat.ConversationalAnalyst, "_generate", lambda *a, **k: pytest.fail("no model is needed"))
    assert client.post("/api/chat", json={"message": "What is employee engagement at NASA?"}).json()["visuals"] == []
    assert ask("What is employee engagement at NASA?") == "OPM's public staff survey file doesn't name NASA, so there is no engagement score for it here."
    monkeypatch.undo()
    assert "NASA" not in ask("Break down Commerce by education level")


def test_nasa_goes_by_its_names():
    names = {n: chat._short_name(n) for n in ("NATIONAL AERONAUTICS AND SPACE ADMINISTRATION", "HEADQUARTERS, NASA", "LYNDON B. JOHNSON SPACE CENTER", "GODDARD SPACE FLIGHT CENTER")}
    assert list(names.values()) == ["NASA", "NASA Headquarters", "Johnson Space Center", "Goddard Space Flight Center"]
    assert chat._extract_entities("pay at nasa")["departments"] == ["NN"] and chat._extract_entities("space agency headcount")["departments"] == ["NN"]


def test_two_agencies_named_are_compared_with_each_other(client):
    ask = lambda q: client.post("/api/chat", json={"message": q}).json()["answer_markdown"]  # noqa: E731
    pay = ask("Compare pay at NASA and Commerce")
    assert "**NASA**" in pay and "**Commerce**" in pay and "Center" not in pay
    assert "at **NASA** is **$" in ask("What is the median pay at NASA?")
    assert "Center" not in ask("Compare NASA and Commerce on headcount")
    assert "Center" in ask("Which NASA center pays the most?")
