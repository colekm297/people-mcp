"""EIB proposal: validation, scope enforcement, and the never-load guarantee."""
import csv
import json
from datetime import date, timedelta

import pytest

from people_mcp import eib
from people_mcp.domain import MIN_CELL, AccessDenied

FUTURE = str(date.today() + timedelta(days=60))
PAST = str(date.today() - timedelta(days=1))


@pytest.fixture
def propose(service):
    def _propose(principal, **kwargs):
        return service.propose_reorg_eib(principal, **kwargs)
    return _propose


def test_valid_proposal_to_new_org_writes_draft(propose, hrbp):
    out = propose(
        hrbp,
        source_sub_agency="CM63",
        target_org="Census Data Science Office",
        effective_date=FUTURE,
        selection={"occupation_series": "1530"},
    )
    rep = out["proposal"]
    assert rep["status"] == "READY_FOR_HRIS_REVIEW"
    assert rep["loaded"] is False
    assert "DRAFT" in rep["label"] and "public documentation" in rep["label"]
    statuses = {c["check"]: c["status"] for c in rep["checks"]}
    assert statuses["target_exists"] == "WARN"
    with open(out["files"]["eib_draft_csv"], encoding="utf-8") as handle:
        rows = list(csv.reader(handle))
    assert rows[0][0].startswith("# DRAFT")
    assert rows[1] == eib.EIB_COLUMNS
    for r in rows[2:]:
        assert r[2] == eib.TO_RESOLVE and r[3] == eib.TO_RESOLVE
        assert r[-1] == "DRAFT - NOT LOADED"


def test_diff_balances(propose, hrbp):
    out = propose(
        hrbp,
        source_sub_agency="CM63",
        target_org="Census Data Science Office",
        effective_date=FUTURE,
        selection={"occupation_series": "1530"},
    )
    diff = out["diff"]
    moving = out["proposal"]["positions_moving"]
    assert diff["source"]["before"] - diff["source"]["after"] == moving
    assert diff["target"]["after"] - diff["target"]["before"] == moving
    shown = [r["Headcount In Group"] for r in out["eib_rows"]]
    assert sum(x for x in shown if isinstance(x, int)) <= moving


def test_no_eib_row_below_min_cell(propose, hrbp):
    out = propose(
        hrbp,
        source_sub_agency="CM63",
        target_org="Census Field Ops West",
        effective_date=FUTURE,
    )
    for r in out["eib_rows"]:
        v = r["Headcount In Group"]
        assert (isinstance(v, int) and v >= MIN_CELL) or v == f"<{MIN_CELL}"


def test_past_date_blocks_and_writes_no_csv(propose, hrbp):
    out = propose(hrbp, source_sub_agency="CM63", target_org="New Office", effective_date=PAST)
    assert out["proposal"]["status"] == "BLOCKED"
    assert "eib_draft_csv" not in out["files"]
    rep = json.loads(open(out["files"]["validation_report"], encoding="utf-8").read())
    assert any(c["check"] == "effective_date" and c["status"] == "FAIL" for c in rep["checks"])


def test_bad_date_format_blocks(propose, hrbp):
    out = propose(hrbp, source_sub_agency="CM63", target_org="New Office", effective_date="next tuesday")
    assert out["proposal"]["status"] == "BLOCKED"


def test_bad_reason_blocks(propose, hrbp):
    out = propose(
        hrbp,
        source_sub_agency="CM63",
        target_org="New Office",
        effective_date=FUTURE,
        reason="because",
    )
    assert out["proposal"]["status"] == "BLOCKED"


def test_target_equals_source_blocks(propose, hrbp):
    out = propose(hrbp, source_sub_agency="CM63", target_org="CM63", effective_date=FUTURE)
    assert out["proposal"]["status"] == "BLOCKED"


def test_tiny_selection_blocks(propose, hrbp, repo):
    row = repo.con.execute(
        "select occupational_series_code, sum(cnt) n from employment "
        "where period = ? and sub_agency_code = 'CM63' group by 1 having sum(cnt) between 1 and 4 limit 1",
        [repo.periods[-1]],
    ).fetchall()
    if not row:
        pytest.skip("no tiny series in current data")
    out = propose(
        hrbp,
        source_sub_agency="CM63",
        target_org="New Office",
        effective_date=FUTURE,
        selection={"occupation_series": row[0][0]},
    )
    assert out["proposal"]["status"] == "BLOCKED"
    assert out["proposal"]["positions_moving"] is None


def test_empty_selection_blocks(propose, hrbp):
    out = propose(
        hrbp,
        source_sub_agency="CM63",
        target_org="New Office",
        effective_date=FUTURE,
        selection={"duty_state": "ZZ"},
    )
    assert out["proposal"]["status"] == "BLOCKED"


def test_target_outside_scope_warns_and_hides_its_headcount(propose, hrbp):
    out = propose(
        hrbp,
        source_sub_agency="CM63",
        target_org="CM53",
        effective_date=FUTURE,
        selection={"occupation_series": "1530"},
    )
    checks = {c["check"]: c["status"] for c in out["proposal"]["checks"]}
    assert checks["target_owner_approval"] == "WARN"
    assert out["diff"]["target"]["before"] == "OUTSIDE CALLER SCOPE"


def test_cross_agency_target_warns(propose, hrbp):
    out = propose(
        hrbp,
        source_sub_agency="CM63",
        target_org="DLLS",
        effective_date=FUTURE,
        selection={"occupation_series": "1530"},
    )
    checks = {c["check"]: c["status"] for c in out["proposal"]["checks"]}
    assert checks["cross_agency_move"] == "WARN"


def test_source_outside_scope_denied(propose, hrbp):
    with pytest.raises(AccessDenied):
        propose(hrbp, source_sub_agency="CM56", target_org="New Office", effective_date=FUTURE)


def test_roles_without_reorg_right_denied(propose, comp, manager):
    for principal in (comp, manager):
        with pytest.raises(AccessDenied):
            propose(principal, source_sub_agency="CM54", target_org="New Office", effective_date=FUTURE)


def test_selection_cannot_smuggle_scope_or_pay(propose, hrbp):
    for sel in ({"sub_agency": "CM56"}, {"annual_pay": "100000"}, {"agency": "DL"}):
        with pytest.raises(ValueError):
            propose(
                hrbp,
                source_sub_agency="CM63",
                target_org="New Office",
                effective_date=FUTURE,
                selection=sel,
            )


def test_eib_has_no_pay_columns(propose, hrbp):
    out = propose(
        hrbp,
        source_sub_agency="CM63",
        target_org="New Office",
        effective_date=FUTURE,
        selection={"occupation_series": "1530"},
    )
    assert not any("pay" in c.lower() or "salary" in c.lower() for c in out["eib_columns"])


def test_proposal_is_audited(propose, hrbp, tmp_audit):
    propose(
        hrbp,
        source_sub_agency="CM63",
        target_org="New Office",
        effective_date=FUTURE,
        selection={"occupation_series": "1530"},
    )
    line = json.loads(tmp_audit.read_text().splitlines()[-1])
    assert line["tool"] == "propose_reorg_eib" and line["denied"] is None
