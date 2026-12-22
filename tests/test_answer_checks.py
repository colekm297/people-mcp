"""The model's prose is held to the turn's own tables. Every case is an error or a near miss from real answers.

No warehouse needed, so CI runs these.
"""
from __future__ import annotations

import pytest

from people_mcp.analytics import answer_checks as checks
from people_mcp.analytics.chat import _ENTITY_ALIASES, _short_name
from people_mcp.analytics.registry import period_fields, reconcile_headcount


def department(name, code, headcount, start, hires, separations, drp, rate, layoffs=0, involuntary=0):
    return {"name": name, "code": code, "headcount": headcount, "hc_start": start, "net_change": headcount - start,
            "net_change_pct": round(100 * (headcount - start) / start, 1), "hires": hires, "separations": separations,
            "drp_exits": drp, "total_sep_rate_pct": rate, "drp_takeup_pct": round(200 * drp / (headcount + start), 2),
            "reductions_in_force": layoffs, "involuntary_rif": involuntary}


ROWS = [
    department("DEPARTMENT OF DEFENSE", "DOD", 668724, 732350, 46318, 62212, 10443, 8.88, 6, 7926),
    department("DEPARTMENT OF COMMERCE", "CM", 41300, 42400, 5022, 5320, 348, 12.71, 0, 844),
    department("DEPARTMENT OF LABOR", "DL", 11168, 13693, 626, 1989, 887, 16.0, 0, 32),
    department("DEPARTMENT OF HEALTH AND HUMAN SERVICES", "HE", 72959, 79000, 4000, 7500, 242, 9.83, 335, 1567),
]


def source(base="202509", start="202510", end="202609", rows=ROWS, **extra):
    totals = {"total_net_change": -116999, "total_hires": 93472, "total_seps": 118610,
              "total_involuntary_rif": 16001, "total_reductions_in_force": 380,
              **reconcile_headcount(net_change=-116999, hires=93472, separations=118610, base=base, end=end,
                                    includes_defense=True, by_bureau=False)}
    return [("query_workforce_summary", {}, {"rows": rows, "totals": totals, **period_fields(base, start, end), **extra})]


def settle(prose, sources=None, said=""):
    return checks.settle(prose, sources or source(), _short_name, _ENTITY_ALIASES, said)


def corrections(prose, sources=None, said=""):
    return checks.problems(prose, sources or source(), _short_name, _ENTITY_ALIASES, said)


# --- hires, exits and headcount -------------------------------------------------

def test_the_reported_contradiction_cannot_be_shown():
    out = settle("Total separations (118,610) exceeded new hires (93,472), resulting in a net workforce reduction of 116,999 "
                 "from October 2025 to September 2026.")
    assert "resulting in" not in out
    assert "while headcount fell by 116,999" in out
    assert "-25,138" in out and "-91,861" in out and "not in OPM's hire and exit records" in out


@pytest.mark.parametrize("claim", [
    ", driving a net headcount decrease of 116,999", ", leading to a workforce decline of 116,999",
    ", for a net reduction of 116,999 employees", ", which caused a headcount drop of 116,999",
])
def test_causal_wording_is_removed_and_the_gap_is_stated(claim):
    out = settle(f"October 2025 to September 2026 saw 93,472 hires and 118,610 exits{claim}.")
    assert claim.strip(", ") not in out and "-91,861" in out


def test_an_answer_that_already_explains_the_gap_is_left_alone():
    prose = ("From October 2025 to September 2026 there were 93,472 hires and 118,610 separations, a recorded net flow of -25,138. "
             "Headcount fell by 116,999. The other -91,861 is not in the records.\n\n"
             "The main buyout wave of September 2025 is not counted.")
    assert settle(prose) == prose


def test_hiring_is_not_credited_for_a_rise_it_does_not_explain():
    sources = source("202603", "202604", "202606")
    sources[0][2]["totals"].update(total_net_change=6960, **reconcile_headcount(
        net_change=6960, hires=29164, separations=27335, base="202603", end="202606", includes_defense=True, by_bureau=False))
    out = settle("Headcount rose by 6,960 in Q2 2026, driven largely by hiring in Defense.", sources)
    assert out.startswith("Headcount rose by 6,960 in Q2 2026.")


# --- dates ------------------------------------------------------------------------

@pytest.mark.parametrize("wrong,right", [
    ("Headcount fell 10.6% between September 2025 and September 2026.", "between August 2025 and September 2026"),
    ("Defense made 49,296 hires between August 2025 and September 2026.", "between September 2025 and September 2026"),
    ("Defense lost staff to 47,616 exits over the past 12 months.", "from September 2025 to September 2026"),
])
def test_dates_follow_the_window(wrong, right):
    said = "10.6% 49,296 47,616"
    assert right in settle(wrong, source("202508", "202509", "202609"), said)


def test_an_answer_never_claims_the_september_wave_for_a_window_that_starts_later():
    prose = "From September 2025 through September 2026, including the September 2025 Deferred Resignation wave, exits rose."
    assert any("leave September 2025 exits out" in c for c in corrections(prose))
    assert not corrections(prose, source("202508", "202509", "202609"))


def test_an_undated_answer_gets_its_dates():
    assert settle("Labor made 626 hires.", source()).endswith("Hires and exits dated October 2025 to September 2026.")
    assert settle("Labor has 11,168 employees.", source()).endswith("As of the end of September 2026.")


# --- numbers against their rows -------------------------------------------------------

def test_a_neighbouring_rows_rate_is_corrected():
    prose = "**Labor** had the highest total separation rate at 12.71% in September 2026."
    assert corrections(prose) == ["12.71% is total_sep_rate_pct for Commerce, not for Labor. For Labor it is 16.0."]
    assert "16.00%" in settle(prose)


def test_a_false_superlative_names_the_real_leader():
    prose = "**Commerce** recorded the highest number of separations, at 5,320, by September 2026."
    assert "Defense at 62,212" in corrections(prose)[0]
    assert settle(prose).startswith("**Defense** has the highest number of separations, at 62,212.")


def test_an_invented_figure_is_dropped_but_arithmetic_is_not():
    invented = "Labor made 626 hires by September 2026.\n- Exits averaged roughly 10,900 a month."
    assert "10,900 is not in any tool result" in corrections(invented)[0]
    assert "10,900" not in settle(invented)
    assert corrections("Labor fell from 13,693 to 11,168, a drop of 2,525 (-18.4%).") == []
    assert corrections("Commerce and Labor made a combined 5,648 hires.") == []


def test_a_headcount_is_not_reported_as_a_loss():
    out = settle("**Commerce** shrank, falling by **41,300** employees by September 2026.")
    assert "falling by **1,100** employees" in out
    assert corrections("Commerce fell by 1,100, dropping from 42,400 to 41,300.") == []


def test_respectively_is_checked_in_order():
    rows = [{"name": f"{n} OCCUPATIONS", "headcount": h, "net_change_pct": p} for n, h, p in
            (("SCIENCE", 70045, -11.7), ("ENGINEERING", 74124, -11.2), ("MATHEMATICS", 19848, -9.5), ("ALL OTHER", 912131, -10.3))]
    right = "Science and Engineering fell by -11.7% and -11.2%, respectively, while All Other Occupations fell by -10.3%."
    wrong = right.replace("-11.7%", "-9.5%")
    assert corrections(right, source(rows=rows)) == []
    assert corrections(wrong, source(rows=rows)) == [
        "-9.5% is net_change_pct for Mathematics Occupations, not for Science Occupations. The right pairs on net_change_pct: "
        "Science Occupations -11.7; Engineering Occupations -11.2; All Other Occupations -10.3."]
    assert settle(wrong, source(rows=rows)).startswith(right)


BUREAUS = [{"name": name, "net_change": change, "net_change_pct": pct, "headcount": end, "hc_start": end - change} for name, change, pct, end in (
    ("INTERNAL REVENUE SERVICE", -24189, -25.3, 71533), ("UNITED STATES ARMY FUTURES COMMAND", -15898, -99.1, 147),
    ("U.S. ARMY TRAINING AND DOCTRINE COMMAND", -10489, -71.3, 4222), ("NAVAL FACILITIES ENGINEERING COMMAND", -10192, -50.1, 10150),
    ("TRANSPORTATION SECURITY ADMINISTRATION", -6761, -10.6, 57000), ("FOREST SERVICE", -4066, -12.4, 28700))]
ARMY = "Army Futures Command and Army Training and Doctrine Command"


@pytest.mark.parametrize("prose", [
    f"{ARMY} fell by 15,898 and 10,489.",
    f"{ARMY} fell by 15,898 (99.1%) and 10,489 (71.3%), respectively.",
    f"{ARMY.replace(' and Army T', ', Army T')} and Naval Facilities Engineering Command fell by 15,898, 10,489 and 10,192.",
    "The IRS lost 24,189, followed by Army Futures Command at 15,898 and the Forest Service at 4,066.",
    "Losses were 24,189 at the IRS, 15,898 at Army Futures Command and 4,066 at the Forest Service.",
    "The IRS fell more than TSA, by 24,189.",
    f"After the IRS, {ARMY} fell by 15,898 and 10,489.",
    "The IRS lost 24,189 employees, more than the 6,761 at TSA.",
    "The IRS lost more than three times as many people (24,189 vs. 6,761).",
    "Both the IRS and TSA lost over 6,000 people, 30,950 combined.",
    "Losses ranged from 4,066 to 24,189 at the Forest Service and the IRS.",
    "The IRS went from 95,722 to 71,533 employees, while TSA went from 63,761 to 57,000.",
    "- **TSA:** fell 6,761.\n- **Other bureaus** fell 15,898 and more.",
    "The Coast Guard Command and TSA lost 15,898 and 6,761 respectively.",  # the first body is not in the table, so nothing is certain
])
def test_figures_beside_their_own_names_are_left_alone(prose):
    assert corrections(prose, source(rows=BUREAUS)) == []


@pytest.mark.parametrize("wrong,right", [
    # The answer that reached a reader: "United States" and "U.S." hid both names from the first version of this check.
    ("- **United States Army Futures Command & U.S. Army Training and Doctrine Command:** Declines of **10,489** and **10,489** respectively.",
     "Declines of **15,898** and **10,489** respectively."),
    (f"{ARMY} fell by 10,489 and 15,898.", "fell by 15,898 and 10,489."),
    (f"{ARMY} fell by 15,898 (71.3%) and 10,489 (99.1%).", "fell by 15,898 (99.1%) and 10,489 (71.3%)."),
    ("The IRS lost 24,189, followed by Army Futures Command at 10,489 and the Forest Service at 4,066.", "Army Futures Command at 15,898"),
    ("Losses were 24,189 at the IRS, 4,066 at Army Futures Command and 15,898 at the Forest Service.",
     "24,189 at the IRS, 15,898 at Army Futures Command and 4,066 at the Forest Service"),
    (f"After the IRS, {ARMY} fell by 10,489 and 10,489.", "fell by 15,898 and 10,489."),
    ("The IRS (6,761) and TSA (24,189) lost the most.", "The IRS (24,189) and TSA (6,761) lost the most."),
    ("**IRS:** Headcount fell sharply. It lost 6,761 people.", "It lost 24,189 people."),
    ("- **TSA**\n  - Net change: 15,898", "- Net change: 6,761"),
])
def test_a_right_figure_beside_the_wrong_name_is_put_right(wrong, right):
    assert corrections(wrong, source(rows=BUREAUS))
    out = settle(wrong, source(rows=BUREAUS))
    assert right in out and corrections(out, source(rows=BUREAUS)) == []


def test_one_figure_is_not_given_to_two_names():
    both = "Army Futures Command and Army Training and Doctrine Command now have 147 employees."
    assert corrections(both, source(rows=BUREAUS)) == [
        "147 on headcount is only United States Army Futures Command. Army Training and Doctrine Command is 4,222. Give each its own figure."]
    assert "147" in settle(both, source(rows=BUREAUS))  # worth asking about, not worth deleting
    assert corrections("The IRS and TSA lost up to 24,189.", source(rows=BUREAUS)) == []


@pytest.mark.parametrize("wrong,right", [
    ("Labor recorded **1,989** DRP exits by September 2026.", "Labor recorded **887** DRP exits"),
    ("Labor made 1,989 hires by September 2026.", "Labor made 626 hires"),
    ("Labor had 887 total separations by September 2026.", "Labor had 1,989 total separations"),
])
def test_a_figure_from_the_wrong_column_is_put_right(wrong, right):
    assert corrections(wrong) and right in settle(wrong)
    assert corrections("Labor lost 1,989 people to exits, 887 of them buyouts, and made 626 hires.") == []


def test_a_ranking_does_not_skip_a_bureau():
    ranked = [("query_workforce_summary", {"sort_by": "net_change"}, source(rows=BUREAUS)[0][2])]

    def problems(prose):
        return checks.problems(prose, ranked, _short_name, _ENTITY_ALIASES, "", "Which bureaus lost the most people?")

    listed = f"The IRS lost 24,189, {ARMY} lost 15,898 and 10,489"
    assert any("Naval Facilities Engineering Command is number 4 on net_change" in p for p in problems(f"{listed}. TSA lost 6,761 and the Forest Service 4,066."))
    assert problems(f"{listed}. Naval Facilities Engineering Command lost 10,192.") == problems(f"{listed}.") == []


def test_a_drop_missing_from_the_records_is_not_blamed_on_exits():
    rows = [{**BUREAUS[3], "change_not_in_records": -8100}, {**BUREAUS[0], "change_not_in_records": -1407}]
    out = settle("Naval Facilities Engineering Command fell by 10,192 due to combined voluntary exits and retirements. "
                 "The IRS fell by 24,189 due to buyouts.", source(rows=rows))
    assert "Naval Facilities Engineering Command fell by 10,192." in out and "24,189 due to buyouts" in out


def test_involuntary_exits_are_not_called_layoffs():
    assert "mostly terminations" in corrections("There were 16,001 layoffs by September 2026.")[0]
    assert corrections("There were 380 layoffs among 16,001 involuntary exits by September 2026.") == []


def test_a_layoff_question_gets_the_layoff_count():
    prose = "There were 16,001 involuntary separations, mostly terminations, by September 2026."
    asked = "How many layoffs were there?"
    fix, = checks.problems(prose, source(), _short_name, _ENTITY_ALIASES, asked, asked)
    assert "total_reductions_in_force, 380" in fix
    assert checks.settle(prose, source(), _short_name, _ENTITY_ALIASES, asked, asked).startswith("Layoffs, meaning reductions in force, came to **380**.")


def test_a_layoff_figure_is_checked_for_each_department():
    prose = "By September 2026 HHS reported 335 layoffs, while Labor reported 32 layoffs."
    assert corrections(prose) == ["32 is all involuntary exits, mostly terminations and expired appointments. Layoffs are "
                                  "reductions_in_force only, 380 in total."]


def test_the_leader_is_judged_over_every_group_not_the_page_shown():
    page = [{"name": "ARMY FUTURES COMMAND", "net_change": -15898}, {"name": "ARMY TRAINING COMMAND", "net_change": -10489}]
    ranked = {"lowest": {"net_change": {"name": "INTERNAL REVENUE SERVICE", "value": -24189}}}
    prose = "Army Futures Command and Army Training Command lost the most people, with drops of 15,898 and 10,489 by September 2026."
    assert "Internal Revenue Service" in corrections(prose, source(rows=page, **ranked))[0] or "IRS" in corrections(prose, source(rows=page, **ranked))[0]
    assert corrections(prose, source(rows=page)) == []


def test_a_monthly_average_comes_from_the_tool():
    trend = [("query_monthly_trend", {}, {"rows": [{"month_label": "2026-01", "core_vol_rate_pct": 0.35}],
                                         "summary": {"monthly_average": {"core_vol_rate_pct": 0.31}}, **period_fields("202508", "202509", "202609")})]
    assert corrections("Quits averaged 0.35% monthly through September 2026.", trend)
    assert corrections("Quits averaged 0.31% monthly through September 2026.", trend) == []


def test_an_exit_rate_is_not_called_a_share_of_departures():
    assert "0.84% of average headcount" in settle("Buyouts were 0.84% of staff departures at Commerce in September 2026.",
                                                  source(rows=[{**ROWS[1], "drp_takeup_pct": 0.84}]))


@pytest.mark.parametrize("fine", [
    "Defense is by far the largest of these 7 departments, with 668,724 employees in September 2026.",
    "Labor lost staff, a reduction exceeding 18%, by September 2026.",
    "Outside Defense, Commerce made the most hires, at 5,022, by September 2026.",
    "HHS made 4,000 hires and the Department of Labor made 626 by September 2026.",
    "Pay runs from the 25th to the 75th percentile in September 2026.",
])
def test_correct_sentences_raise_nothing(fine):
    assert corrections(fine) == []


def test_figures_already_in_the_conversation_are_allowed():
    prose = "As noted, 23.2% of Homeland Security salaries are public as of September 2026."
    assert corrections(prose) != []
    assert corrections(prose, said="Homeland Security (23.2% coverage)") == []


# --- everything else --------------------------------------------------------------------

VERDICT = "These survey scores do not predict quit rates across these 86 bureaus."
NOBODY = "Each data point is a bureau, not a person, so these results cannot say which employees quit."
FAILED = [("run_driver_attribution", {}, {
    "drivers": [], "supports_factor_list": False, "fit_quality": "Not predictive", "verdict": VERDICT, "cv_r_squared": -0.02, "unit_note": NOBODY,
    "relationships": [{"factor_label": "Overall Engagement (EEI)", "correlation_r": -0.29, "correlation_r_95_low": -0.54, "correlation_r_95_high": -0.05}]})]
WEAK = [("run_driver_attribution", {}, {
    "drivers": [{"factor_label": "Senior Leadership Trust", "outcome_pp_per_sd": 0.31}], "supports_factor_list": True, "fit_quality": "Weak",
    "verdict": "This is a weak fit.", "cv_r_squared": 0.25, "unit_note": NOBODY})]


@pytest.mark.parametrize("claim", [
    "Yes, engagement strongly predicts who quits.",
    "Supervisor effectiveness and workload exert a much stronger downward pull on quits.",
    "Higher AI exposure increases turnover.",
    "Turnover is driven more by supervisor effectiveness than by engagement.",
    "Workload is the strongest predictor of quits.",
])
def test_a_failed_model_supports_no_cause_and_no_ranking(claim):
    assert corrections(claim, FAILED)
    out = settle(claim, FAILED)
    assert out.startswith(VERDICT) and claim not in out


PAY = [("run_driver_attribution", {}, {
    "drivers": [{"factor_label": "Pay Satisfaction", "correlation_r": 0.46, "correlation_r_95_low": 0.18, "correlation_r_95_high": 0.69,
                 "outcome_pp_per_sd": 0.24, "outcome_pp_per_sd_95_low": 0.06, "outcome_pp_per_sd_95_high": 0.37},
                {"factor_label": "Span of Control", "correlation_r": -0.27, "correlation_r_95_low": -0.5, "correlation_r_95_high": 0.02,
                 "outcome_pp_per_sd": -0.23, "outcome_pp_per_sd_95_low": -0.55, "outcome_pp_per_sd_95_high": 0.04}],
    "supports_factor_list": True, "fit_quality": "Weak", "verdict": "This is a weak fit.", "cv_r_squared": 0.25})]


def test_a_correlation_is_not_printed_with_another_quantitys_range():
    """From the live model: r = +0.46 with a range of +0.06 to +0.37, which it lies outside of."""
    wrong = "The fit is weak. Pay satisfaction goes with higher buyout rates (correlation r = +0.46, 95% range +0.06 to +0.37)."
    assert "another quantity's range" in corrections(wrong, PAY)[0] and "+0.18 to +0.69" in corrections(wrong, PAY)[0]
    assert "r = +0.46, 95% range +0.18 to +0.69" in settle(wrong, PAY)
    swapped = "The fit is weak. Pay satisfaction goes with +0.24 pp higher buyout rates per SD (95% range +0.18 to +0.69)."
    assert "+0.24 pp higher buyout rates per SD (95% range +0.06 to +0.37)" in settle(swapped, PAY)
    invented = "The fit is weak. Overall trust goes with higher buyout rates (r = +0.61, 95% range +0.40 to +0.80)."
    assert "0.40" not in settle(invented, PAY)


@pytest.mark.parametrize("prose", [
    "The fit is weak. Pay satisfaction goes with higher buyout rates (r = +0.46, 95% range +0.18 to +0.69).",
    "The fit is weak. Pay satisfaction goes with higher buyout rates: **+0.24 pp per SD** (95% range +0.06 to +0.37).",
    "The fit is weak. Span of control goes with lower buyout rates (r = \u22120.27, with a 95% range from **\u22120.50 to +0.02**).",
])
def test_an_estimate_with_its_own_range_is_left_alone(prose):
    assert corrections(prose, PAY) == [] and settle(prose, PAY) == prose


TREASURY = [("query_workforce_summary", {}, {
    "rows": [{"name": "INTERNAL REVENUE SERVICE", "code": "TR93", "drp_exits": 21125, "net_change": -24189, "separations": 27720, "headcount": 71533}],
    "totals": {"total_drp_exits": 94317, "total_net_change": -139447, "total_seps": 209927, "total_headcount": 1180033}, **period_fields("202508", "202509", "202609")})]


def test_a_share_in_words_is_checked_against_the_table():
    """The IRS's buyouts are a quarter of all buyouts, not of its own drop. The live model wrote the second."""
    wrong = ("The IRS recorded by far the most buyouts, 21,125 from September 2025 to September 2026, "
             "accounting for nearly a quarter of its total workforce reduction.")
    assert "87% of IRS's own net_change" in corrections(wrong, TREASURY)[0] and "22% of all drp_exits" in corrections(wrong, TREASURY)[0]
    out = settle(wrong, TREASURY)
    assert "quarter" not in out and "21,125 from September 2025 to September 2026." in out
    for right in ("nearly a quarter of all buyouts", "over three quarters of its separations", "about three quarters of its own exits"):
        assert corrections(f"The IRS recorded 21,125 buyouts from September 2025 to September 2026, {right}.", TREASURY) == [], right


def test_a_percent_share_of_the_right_total_is_allowed():
    """The live model wrote 22.4% correctly and was told no tool returned it."""
    dates = "from September 2025 to September 2026"
    assert corrections(f"The IRS made up 22.4% of all buyouts {dates}.", TREASURY) == []
    assert corrections(f"The IRS had 21,125 buyouts {dates}, 22.4% of the total.", TREASURY) == []
    assert corrections(f"The IRS drove 92.6% of the 22,802 buyouts at Treasury {dates}.", TREASURY, said="22,802") == []
    assert "22.4% is not in any tool result" in corrections(f"The IRS's buyouts were 22.4% of its headcount drop {dates}.", TREASURY)[0]
    assert "31.0% is not in any tool result" in corrections(f"The IRS made up 31.0% of all buyouts {dates}.", TREASURY)[0]


def test_a_right_share_is_not_mistaken_for_another_rows_rate():
    """Agriculture had 15.0% of all buyouts. Defense's separation rate is also 15.0%, and the repair would have used Agriculture's rate."""
    rows = [{"name": "DEPARTMENT OF DEFENSE", "code": "DOD", "drp_exits": 47616, "total_sep_rate_pct": 14.97},
            {"name": "DEPARTMENT OF THE TREASURY", "code": "TR", "drp_exits": 22802, "total_sep_rate_pct": 31.96},
            {"name": "DEPARTMENT OF AGRICULTURE", "code": "AG", "drp_exits": 14163, "total_sep_rate_pct": 28.25}]
    data = [("query_workforce_summary", {}, {**TREASURY[0][2], "rows": rows})]
    prose = "Defense led with 47,616 DRP exits from September 2025 to September 2026 (50.5% of the total), followed by Treasury (24.2%) and Agriculture (15.0%)."
    assert corrections(prose, data) == []


def test_an_honest_reading_of_a_failed_model_is_left_alone():
    prose = ("No. Survey scores do not predict quits across these bureaus. Bureaus with higher engagement tended to have lower quit rates "
             "(r = -0.29, 95% range -0.54 to -0.05), but that does not show what drives them.")
    assert corrections(prose, FAILED) == [] and settle(prose, FAILED) == prose


def test_a_weak_fit_is_called_weak():
    assert settle("Leadership trust goes with higher buyout rates (+0.31 pp per SD).", WEAK).startswith("This is a weak fit.")
    fine = "The fit is weak. Leadership trust goes with higher buyout rates (+0.31 pp per SD)."
    assert settle(fine, WEAK) == fine
    assert "increases" not in settle("The fit is weak. Leadership trust increases buyouts by 0.31 pp per SD.", WEAK)


def test_the_share_of_shuffles_is_not_the_chance_a_pattern_is_random():
    curve = [("run_threshold_analysis", {}, {"ok": True, "bins": [], "shape": "no_clear_pattern", "chance_of_groups_this_far_apart": 0.35, "summary": "35%"})]
    assert settle("There is no clear pattern (**35%** chance of random variation).", curve) == "There is no clear pattern (35% of random shuffles look this uneven)."


def test_advice_is_not_reported_as_a_finding():
    """Word for word from the live model. It had read the app's own recommended actions, not any records."""
    advice = [("get_metric_definitions_and_playbooks", {}, {"matches": [], "playbooks": {}})]
    prose = ("OPM files are de-identified, so these models cannot predict which staff members are flight risks.\n\n"
             "At the enterprise level, however, OPM records show that departures concentrate most heavily among:\n"
             "- **Mid-career and senior professionals (GS-14/15):** Specialists facing private-sector salary gaps.\n"
             "- **STEM and specialized scientific series:** Roles with high external market demand.\n\nAsk for quit rates by bureau instead.")
    assert any("only definitions" in c for c in corrections(prose, advice))
    out = settle(prose, advice)
    assert "cannot predict which staff" in out and "Ask for quit rates" in out
    assert not any(word in out for word in ("concentrate", "GS-14", "STEM", "salary"))
    assert settle(prose, source()).count("concentrate") == 1  # a turn with data is judged by its figures instead
    meaning = "The Employee Engagement Index is the average of three survey scores."
    assert settle(meaning, advice) == meaning


def test_flight_risk_questions_are_told_nobody_is_identifiable():
    out = checks.settle("Defense has 668,724 employees as of September 2026.", source(), _short_name, _ENTITY_ALIASES, "", "So which employees are a flight risk?")
    assert out.startswith("This data has no named or individual employees")
    assert not checks.has_figures("These 7 departments cannot be used to name anyone in 2026.") and checks.has_figures("It lost 24,189.")


def test_a_question_about_who_is_told_the_data_are_bureaus():
    def answer(asked, prose=VERDICT):
        return checks.settle(prose, FAILED, _short_name, _ENTITY_ALIASES, "", asked)
    assert answer("Does low engagement predict who quits?").endswith(NOBODY)
    assert answer("Do survey scores predict quits?") == VERDICT
    said = f"{VERDICT} They describe bureaus, not which people quit."
    assert answer("Which employees quit?", said) == said


def test_quartiles_scatters_and_bureau_comparisons_carry_their_verdict():
    curve = [("run_threshold_analysis", {}, {"ok": True, "bins": [], "shape": "no_clear_pattern", "summary": "There is no clear pattern."})]
    assert settle("Quits are highest in the lowest quartile.", curve).startswith("There is no clear pattern.")
    assert settle("Workload shows no tipping point.", curve) == "Workload shows no tipping point."
    line = {"r": -0.1, "r_95_low": -0.3, "r_95_high": 0.1, "reading": "The range includes zero, so this does not show a relationship."}
    assert settle("Higher trust goes with fewer quits.", [("query_bureau_scatter", {}, {"trendline": line})]).endswith(line["reading"])
    bureau = [("run_bureau_diagnostic", {}, {"ok": True, "supports_factor_list": False, "profile": [], "reason_note": "The model cannot say why."})]
    assert settle("Census has fewer permanent staff than the average bureau.", bureau).endswith("cannot say why.")


def test_cause_words_outside_the_model_tools_are_not_policed():
    prose = "Buyouts reduced headcount at Labor, which made 626 hires by September 2026."
    assert corrections(prose) == []


# --- hidden values ----------------------------------------------------------------------

HIDDEN = source(cells_suppressed=2)


@pytest.mark.parametrize("claim,left", [
    ("Labor's layoffs are suppressed because it has fewer than 5 employees.", "Labor's layoffs are suppressed to protect small groups."),
    ("Labor (fewer than five layoffs) is blank.", "Labor (hidden to protect small groups) is blank."),
    ("Labor is hidden (n < 5).", "Labor is hidden to protect small groups."),
    ("Labor had under 5 layoffs.", "Some values are hidden to protect small groups."),
])
def test_an_answer_never_says_how_many_people_a_hidden_value_covers(claim, left):
    prose = f"Commerce made 5,022 hires by September 2026. {claim}"
    assert any("hidden value covers" in c for c in corrections(prose, HIDDEN))
    out = settle(prose, HIDDEN)
    assert left in out and "5 " not in out.replace("5,022 ", "") and "five" not in out


def test_a_hidden_value_is_not_called_zero():
    prose = "Health and Human Services had 335 layoffs by September 2026, and all other departments recorded **0**."
    assert any("hidden, not zero" in c for c in corrections(prose, HIDDEN))
    assert "recorded **0** or a value hidden to protect small groups" in settle(prose, HIDDEN)
    assert not any("hidden, not zero" in c for c in corrections(prose))


def test_the_highest_group_may_be_a_hidden_one():
    """Quits were highest under one year of tenure, at 15.7%, but that group was hidden and 1 to 3 years was named instead."""
    rows = [{"name": "1-3 yrs", "headcount": 95466, "core_vol_attrition_pct": 8.24}, {"name": "3-5 yrs", "headcount": 114625, "core_vol_attrition_pct": 5.68},
            {"name": "Under 1 yr", "headcount": None, "core_vol_attrition_pct": None, "suppressed": True}]
    prose = "Staff with 1 to 3 years of tenure have the highest quit rate, at 8.24%, as of September 2026."
    hiding = source(rows=rows, cells_suppressed=1)
    assert any("of the groups shown" in c for c in corrections(prose, hiding))
    assert "cover only the groups shown" in settle(prose, hiding)
    said = "Of the groups shown, staff with 1 to 3 years have the highest quit rate, at 8.24%, as of September 2026."
    assert settle(said, hiding) == said
    assert "groups shown" not in settle(prose, source(rows=rows[:2]))


def test_the_hiding_rule_can_be_explained_whole():
    rule = "A value is hidden when it rests on fewer than 5 people, plus a second one so the first cannot be worked out."
    assert checks.settle(rule, [], _short_name, _ENTITY_ALIASES, "", "Why is that blank?") == rule
    assert "fewer" not in checks.settle("It is blank because fewer than 5 people were hired.", [], _short_name, _ENTITY_ALIASES, "", "Why is that blank?")


def test_a_tool_whose_summary_is_a_sentence_does_not_crash_the_checks():
    curve = [("run_threshold_analysis", {}, {"bins": [{"label": "Q1", "outcome_pct": 5.26}], "summary": "Quits fall as workload improves."})]
    assert settle("Quits peak at 5.26% in the lowest quartile.", curve) == "Quits peak at 5.26% in the lowest quartile."


def test_the_pay_caveat_only_stays_on_answers_that_show_pay():
    caveat = "OPM figures cover annualized base + locality pay only."
    assert caveat not in settle(f"Labor made 626 hires by September 2026.\n\n{caveat}")
    assert caveat in settle(f"Median pay is $138,024 as of September 2026.\n\n{caveat}", said="$138,024")


def test_the_chart_follows_the_result_the_answer_is_about():
    about = ("run_governed_sql", {}, {"rows": [{"occupational_series": "AUDITING", "name": "AUDITING"}]})
    noise = ("query_workforce_cut", {}, {"rows": [{"name": "NURSE"}, {"name": "POLICE"}]})
    assert checks.most_relevant_last([about, noise], "Auditing shrank.", _short_name)[-1] is about
