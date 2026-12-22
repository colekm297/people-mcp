"""The statistics behind "what goes with exits": what earns a factor list, and what does not.

Synthetic bureaus, so CI runs these without the warehouse.
"""
from __future__ import annotations

import numpy as np
import pytest

from people_mcp.analytics import drivers
from people_mcp.analytics.answer_checks import claims_cause
from people_mcp.analytics.semantic import DATA_CAVEATS, GLOSSARY_AND_FORMULAS, METRIC_CATALOG, PROMPT_LIBRARY, SUGGESTED_PROMPTS

KEYS = [spec[0] for spec in drivers.PREDICTOR_SPECS]
QUITS = "core_voluntary_attrition_rate"


def bureaus(n=80, outcome=None, seed=7):
    """n bureaus in 8 departments with 18 unrelated scores. `outcome(x, department, rng)` sets the quit rate."""
    rng = np.random.default_rng(seed)
    x = rng.normal(size=(n, len(KEYS)))
    department = np.arange(n) % 8
    y = outcome(x, department, rng) if outcome else rng.normal(size=n)
    return [{**dict(zip(KEYS, x[i])), "eei_overall": float(x[i, :3].mean()), QUITS: float(y[i]), "avg_hc": 1000 + 10 * i,
             "sub_agency_code": f"B{i:03d}", "department_code": f"D{department[i]}"} for i in range(n)]


def test_noise_earns_no_factor_list():
    fit = drivers._fit_model(bureaus(), QUITS)
    assert fit["fit_quality"] == "Not predictive" and fit["drivers"] == [] and not fit["supports_factor_list"]
    assert "do not predict quit rates" in fit["verdict"] and "no order of importance" in fit["verdict"]
    assert not any(r["holds_up_after_testing_all"] for r in fit["relationships"])
    # The penalty is tuned, so noise lands near zero instead of far below it.
    assert -0.15 < fit["cv_r_squared"] < drivers.MIN_HELD_OUT_R2


def test_a_real_pattern_earns_one_and_the_right_factor_leads():
    fit = drivers._fit_model(bureaus(outcome=lambda x, d, rng: 2 * x[:, 4] + rng.normal(size=len(x))), QUITS)
    assert fit["supports_factor_list"] and fit["fit_quality"] == "Strong"
    lead = fit["drivers"][0]
    assert lead["factor_key"] == KEYS[4] and lead["outcome_pp_per_sd_95_low"] > 0 and lead["goes_with"] == "higher quit rates"
    assert fit["relationships"] == []
    # Each estimate is stored beside its own range, and lies inside it.
    for quantity in ("correlation_r", "outcome_pp_per_sd"):
        assert all(d[f"{quantity}_95_low"] <= d[quantity] <= d[f"{quantity}_95_high"] for d in fit["drivers"])


def test_a_fit_that_rests_on_one_bureau_does_not_count():
    def one_outlier(x, d, rng):
        y = rng.normal(size=len(x))
        x[::9, 4] = 8  # nine bureaus share a trait
        y[::9] = 6     # and a high rate, so the trait predicts it until the most extreme one is judged alone
        return y
    assert drivers._fit_model(bureaus(outcome=one_outlier), QUITS)["supports_factor_list"]
    checks = {"random_folds": 0.21, "without_most_extreme_bureau": -0.04, "unseen_departments": None}
    tier, listed, verdict = drivers._judge(checks, 0.8, 47, QUITS)
    assert (tier, listed) == ("Not predictive", False) and "rests on one bureau" in verdict


def test_differences_between_departments_are_not_a_pattern_across_bureaus():
    """Scores that only fingerprint the department predict well at random and fail on a department left out."""
    def by_department(x, d, rng):
        x[:, :8] = np.eye(8)[d] * 4 + 0.1 * x[:, :8]
        return np.array([0, 9, 2, 7, 1, 8, 3, 6.0])[d] + rng.normal(size=len(x)) * 0.3
    fit = drivers._fit_model(bureaus(outcome=by_department), QUITS)
    checks = fit["held_out_checks"]
    assert checks["random_folds"] > 0.8 and checks["unseen_departments"] < 0
    assert fit["fit_quality"] == "Weak" and not fit["supports_factor_list"] and "differences between departments" in fit["verdict"]


@pytest.mark.parametrize("checks,tier,listed", [
    ((0.45, 0.42, 0.41), "Strong", True),
    ((0.45, 0.42, 0.21), "Moderate", True),
    ((0.45, 0.12, 0.30), "Weak", True),
    ((0.45, 0.42, 0.02), "Weak", False),
    ((0.04, 0.30, 0.30), "Not predictive", False),
    ((-0.20, 0.30, None), "Not predictive", False),
    ((None, None, None), "Not estimable", False),
])
def test_the_weakest_held_out_check_decides(checks, tier, listed):
    named = dict(zip(("random_folds", "without_most_extreme_bureau", "unseen_departments"), checks))
    got_tier, got_listed, verdict = drivers._judge(named, 0.9, 80, QUITS)
    assert (got_tier, got_listed) == (tier, listed) and not claims_cause(verdict)


def test_nothing_about_a_held_out_bureau_reaches_the_fit():
    rng = np.random.default_rng(3)
    raw, y, w = rng.normal(size=(60, 5)), rng.normal(size=60), np.full(60, 1 / 60)
    raw[0, 0], train = np.nan, np.arange(1, 60)
    before = drivers._fit_ridge(raw[train], y[train], w[train])
    assert before.fill[0] == pytest.approx(raw[train, 0].mean())  # missing values are filled from the training rows
    everything = drivers._fit_ridge(np.vstack([raw, [100] * 5]), np.append(y, 100), np.full(61, 1 / 61))
    assert not np.allclose(before.mu, everything.mu)
    score = drivers._held_out_r2(raw, y, w, [np.array([0])])
    miss, base = (y[0] - before.predict(raw[:1])[0]) ** 2, (y[0] - y[train].mean()) ** 2
    assert score == pytest.approx(1 - miss / base)  # against the training average, not one that includes the held-out bureau


def test_the_penalty_grows_when_there_is_nothing_to_find():
    rng = np.random.default_rng(5)
    raw, w = rng.normal(size=(80, 18)), np.full(80, 1 / 80)
    noise = drivers._fit_ridge(raw, rng.normal(size=80), w)
    signal = drivers._fit_ridge(raw, raw @ np.ones(18) + rng.normal(size=80) * 0.1, w)
    assert signal.alpha == min(drivers.RIDGE_ALPHAS) < noise.alpha


def test_the_ridge_matches_its_textbook_form():
    rng = np.random.default_rng(11)
    raw, w = rng.normal(size=(40, 4)), rng.uniform(1, 3, 40)
    y = raw @ [1, 0, -1, 2] + rng.normal(size=40)
    fit = drivers._fit_ridge(raw, y, w, alpha=12.0)
    wt = w / w.sum()
    Z = (raw - wt @ raw) / np.sqrt(wt @ (raw - wt @ raw) ** 2)
    W = np.diag(wt * 40)
    assert np.allclose(fit.beta, np.linalg.solve(Z.T @ W @ Z + 12 * np.eye(4), Z.T @ W @ (y - wt @ y)))


def test_testing_many_scores_at_once_is_allowed_for():
    """One in 20 unrelated scores clears an ordinary 95% range by luck. The joint test keeps that from being news."""
    lucky = [r for seed in range(12) for r in drivers._relationships(bureaus(seed=seed), QUITS)]
    assert any(r["correlation_excludes_zero"] for r in lucky)
    assert sum(r["holds_up_after_testing_all"] for r in lucky) <= 3  # 12 runs of 19 scores
    order = [r["factor_key"] for r in lucky[:19]]
    assert order == ["eei_overall", *KEYS]  # never sorted by size


def test_definitions_and_prompts_claim_no_cause():
    words = [text for caveat in ("model_validation_honesty", "bureau_diagnostics_association", "fevs_2024_final_baseline") for text in [DATA_CAVEATS[caveat]]]
    words += [m[k] for c in METRIC_CATALOG for m in c["metrics"] for k in ("name", "definition")
              if m["id"] in ("climate_attrition_drivers", "driver_model_validation", "bureau_outlier_diagnostics", "non_linear_threshold_analysis")]
    words += [GLOSSARY_AND_FORMULAS["driver_model"][k] for k in ("term", "meaning", "formula")]
    # Ridge "effects" in the method notes describe the estimator. Everything else must not read as a cause.
    assert [w for w in words if claims_cause(w.replace("shrinks effects", "").replace("tipping point", "").replace("Tipping-Point", ""))] == []
    asked = [p["prompt"] + p["title"] for group in PROMPT_LIBRARY for p in group["prompts"]] + [p["prompt"] + p["label"] for p in SUGGESTED_PROMPTS]
    assert [q for q in asked if any(word in q.lower() for word in ("what drives", "what drove", "drivers", "push it up"))] == []
