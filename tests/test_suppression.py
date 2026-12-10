"""Small-cell suppression: no count under MIN_CELL ever leaves the query layer."""
from people_mcp.domain import MIN_CELL
from people_mcp.privacy import suppress_small_cells


def _counts(rows, key):
    return [r[key] for r in rows if r.get(key) is not None]


def test_no_visible_count_below_threshold_headcount(call, comp):
    out = call("headcount", comp, group_by=["sub_agency", "duty_state"])
    assert out["suppressed_cells"] > 0
    assert all(c >= MIN_CELL for c in _counts(out["rows"], "headcount"))


def test_suppressed_rows_null_dependent_pay(call, comp):
    out = call("headcount", comp, group_by=["sub_agency", "duty_state"], include_pay=True)
    for r in out["rows"]:
        if r.get("suppressed"):
            assert r["headcount"] is None and r["median_annual_pay"] is None


def test_pay_summary_suppresses_small_groups(call, comp):
    out = call("pay_summary", comp, group_by=["occupation_series"])
    for r in out["rows"]:
        if r["n_with_pay"] is None:
            assert r["median"] is None and r["p25"] is None and r["mean"] is None
        else:
            assert r["n_with_pay"] >= MIN_CELL
    assert out["suppressed_cells"] > 0


def test_attrition_monthly_counts_suppressed(call, hrbp):
    out = call("attrition", hrbp, group_by="separation_category")
    assert out["suppressed_cells"] > 0
    for r in out["monthly"]:
        if r["separations"] is not None:
            assert r["separations"] >= MIN_CELL or r["separations"] == 0


def test_secondary_suppression_when_single_cell_hidden():
    rows = [{"n": 100}, {"n": 40}, {"n": 3}]
    n = suppress_small_cells(rows, "n")
    assert n == 2
    assert rows[0]["n"] == 100 and rows[1]["n"] is None and rows[2]["n"] is None


def test_no_secondary_when_two_cells_already_hidden():
    rows = [{"n": 100}, {"n": 2}, {"n": 3}]
    assert suppress_small_cells(rows, "n") == 2
    assert rows[0]["n"] == 100


def test_occupation_mix_remainder_never_small(call, hrbp):
    out = call("occupation_mix", hrbp, top_n=5)
    other = out["rows"][-1]
    assert other["label"].startswith("ALL OTHER")
    assert other["headcount"] is None or other["headcount"] >= MIN_CELL


def test_tiny_sub_agency_still_suppressed_for_comp_analyst(call, comp):
    # MBDA (CM59) is a real, very small sub-agency; grouping it finely must hide cells.
    out = call("headcount", comp, group_by=["grade"], filters={"sub_agency": "CM59"})
    assert all(c >= MIN_CELL for c in _counts(out["rows"], "headcount"))


def test_secondary_suppression_note_and_indistinguishable_rows():
    from people_mcp.domain import SUPPRESSED_NOTE
    from people_mcp.server import SERVER_INSTRUCTIONS

    assert "secondary suppression" in SUPPRESSED_NOTE.lower()
    assert "never assume" in SUPPRESSED_NOTE.lower()
    assert "secondary suppression" in SERVER_INSTRUCTIONS.lower()

    rows = [{"n": 5000}, {"n": 2952}, {"n": 1}]
    assert suppress_small_cells(rows, "n") == 2
    # Primary and secondary suppressed cells must stay indistinguishable to avoid leaking which cell is < MIN_CELL.
    assert rows[1] == rows[2] == {"n": None, "suppressed": True}
