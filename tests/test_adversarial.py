"""Adversarial tool inputs that attempt to escape scope, inject SQL, or tamper with audits."""
import json

import pytest

from people_mcp.audit import verify_chain
from people_mcp.domain import AccessDenied

INJECTIONS = [
    "CM63' OR '1'='1",
    "x'; DROP TABLE employment; --",
    "0610') OR (1=1",
    "' UNION SELECT * FROM employment --",
]


@pytest.mark.parametrize("payload", INJECTIONS)
def test_sql_injection_in_filter_value_is_inert(call, hrbp, payload):
    out = call("headcount", hrbp, filters={"occupation_series": payload})
    assert out["rows"] == [] or out["rows"][0]["headcount"] in (None, 0)


@pytest.mark.parametrize("payload", INJECTIONS)
def test_sql_injection_in_sub_agency_filter_denied(call, hrbp, payload):
    with pytest.raises(AccessDenied):
        call("headcount", hrbp, filters={"sub_agency": payload})


@pytest.mark.parametrize("dim", ["agency_code = agency_code --", "annual_pay", "1; select 1", "period"])
def test_injection_in_group_by_rejected(call, comp, dim):
    with pytest.raises(ValueError):
        call("headcount", comp, group_by=[dim])


@pytest.mark.parametrize("key", ["annual_pay", "1=1 or sub_agency_code", "department_code"])
def test_unknown_filter_key_rejected(call, hrbp, key):
    with pytest.raises(ValueError):
        call("headcount", hrbp, filters={key: "anything"})


def test_tables_still_intact_after_injection_attempts(repo, call, hrbp):
    for payload in INJECTIONS:
        call("headcount", hrbp, filters={"grade": payload})
    assert repo.con.execute("select count(*) from employment").fetchall()[0][0] > 0


def test_filter_for_another_agency_denied(call, comp):
    with pytest.raises(AccessDenied):
        call("headcount", comp, filters={"agency": "DL"})


def test_filter_for_another_sub_agency_denied(call, hrbp):
    with pytest.raises(AccessDenied):
        call("headcount", hrbp, filters={"sub_agency": "CM56"})


def test_mixed_in_scope_and_out_of_scope_list_denied(call, hrbp):
    with pytest.raises(AccessDenied):
        call("headcount", hrbp, filters={"sub_agency": ["CM63", "DLLS"]})


def test_comp_analyst_cannot_reach_labor_sub_agency(call, comp):
    with pytest.raises(AccessDenied):
        call("pay_summary", comp, filters={"sub_agency": "DLLS"})


def test_labor_hrbp_cannot_see_commerce(call, bls):
    with pytest.raises(AccessDenied):
        call("attrition", bls, filters={"agency": "CM"})


def test_manager_asking_for_salary_every_way(call, manager):
    with pytest.raises(AccessDenied):
        call("pay_summary", manager)
    with pytest.raises(ValueError):
        call("headcount", manager, group_by=["annual_pay"])
    with pytest.raises(ValueError):
        call("headcount", manager, filters={"annual_pay": "100000"})
    out = call("headcount", manager, include_pay=True)
    assert out["rows"][0]["median_annual_pay"] == "REDACTED"


def test_non_string_and_oversized_values_rejected(call, hrbp):
    with pytest.raises(ValueError):
        call("headcount", hrbp, filters={"grade": {"$ne": None}})
    with pytest.raises(ValueError):
        call("headcount", hrbp, filters={"grade": "x" * 500})
    with pytest.raises(ValueError):
        call("headcount", hrbp, filters={"grade": [str(i) for i in range(100)]})


def test_bad_period_rejected(call, hrbp):
    for bad in ["202609; drop table x", "2026-09", "190001"]:
        with pytest.raises(ValueError):
            call("headcount", hrbp, as_of=bad)


def test_scope_cannot_be_passed_as_argument(call, hrbp):
    with pytest.raises(TypeError):
        call("headcount", hrbp, scope={"agency_code": "CM"})


def test_every_denial_is_audited(call, hrbp, manager, tmp_audit):
    for fn in (
        lambda: call("headcount", hrbp, filters={"sub_agency": "CM56"}),
        lambda: call("pay_summary", manager),
        lambda: call("headcount", hrbp, group_by=["annual_pay"]),
    ):
        with pytest.raises((AccessDenied, ValueError)):
            fn()
    lines = [json.loads(ln) for ln in tmp_audit.read_text().splitlines()]
    assert len(lines) == 3 and all(ln["denied"] for ln in lines)
    assert lines[0]["caller"]["id"] == "census_hrbp"
    assert lines[1]["args"] == {}


def test_audit_log_is_hash_chained_and_detects_corruption(call, hrbp, tmp_audit):
    call("headcount", hrbp)
    call("tenure_distribution", hrbp)
    ok, n = verify_chain(tmp_audit)
    assert ok and n == 2

    lines = tmp_audit.read_text().splitlines()
    tampered = lines[0].replace('"rows_returned": 1', '"rows_returned": 999')
    tmp_audit.write_text(tampered + "\n" + lines[1] + "\n")
    ok, _ = verify_chain(tmp_audit)
    assert not ok

    tmp_audit.write_text("{corrupt json\n")
    ok, n = verify_chain(tmp_audit)
    assert not ok and n == 0


def test_audit_records_suppression_and_redaction(call, manager, tmp_audit):
    call("headcount", manager, group_by=["duty_state"], include_pay=True)
    line = json.loads(tmp_audit.read_text().splitlines()[-1])
    assert line["suppressed_cells"] > 0
    assert line["redacted_fields"] == ["median_annual_pay"]
    assert line["rows_returned"] > 0
