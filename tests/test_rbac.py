"""Allowed, denied, and redacted access behavior per role."""
import pytest

from people_mcp.domain import REDACTED, AccessDenied
from people_mcp.rbac import get_principal, load_principals


def test_principals_load_and_roles_match_scope_level():
    ps = load_principals()
    assert ps["census_hrbp"].role.name == "SubAgency_HRBP"
    assert ps["commerce_comp"].scope_column == "agency_code"
    assert ps["noaa_manager"].role.can_see_pay is False


def test_unknown_caller_refused():
    with pytest.raises(AccessDenied):
        get_principal("ceo")


def test_hrbp_sees_only_own_sub_agency(call, hrbp):
    out = call("headcount", hrbp, group_by=["sub_agency"])
    assert [r["sub_agency_code"] for r in out["rows"]] == ["CM63"]
    assert out["rows"][0]["headcount"] > 1000


def test_hrbp_by_agency_returns_only_own_slice(call, hrbp, comp):
    mine = call("headcount", hrbp)["rows"][0]["headcount"]
    agency = call("headcount", comp)["rows"][0]["headcount"]
    assert mine < agency


def test_comp_analyst_sees_all_commerce_sub_agencies_and_no_labor(call, comp):
    out = call("headcount", comp, group_by=["sub_agency"])
    codes = {r["sub_agency_code"] for r in out["rows"] if r["sub_agency_code"]}
    assert {"CM54", "CM56", "CM63"} <= codes
    assert not any(c.startswith("DL") for c in codes)


def test_comp_analyst_allowed_pay(call, comp):
    out = call("pay_summary", comp, group_by=["sub_agency"])
    assert any(isinstance(r["median"], int) for r in out["rows"])


def test_hrbp_allowed_pay_in_scope(call, hrbp):
    out = call("pay_summary", hrbp)
    assert out["rows"][0]["median"] > 30000


def test_manager_denied_pay_summary(call, manager, tmp_audit):
    with pytest.raises(AccessDenied):
        call("pay_summary", manager)
    assert "access:" in tmp_audit.read_text()


def test_manager_pay_redacted_in_headcount(call, manager):
    out = call("headcount", manager, group_by=["grade"], include_pay=True)
    assert out["redacted_fields"] == ["median_annual_pay"]
    vals = {r["median_annual_pay"] for r in out["rows"]}
    assert vals <= {REDACTED, None}
    assert REDACTED in vals


def test_compare_units_scope_and_pay(call, comp, manager):
    out = call("compare_units", comp, units=["CM54", "CM57"])
    assert all(isinstance(r["median_annual_pay"], int) for r in out["rows"])
    assert all("separation_rate_window_pct" in r for r in out["rows"])
    with pytest.raises(AccessDenied):
        call("compare_units", manager, units=["CM54", "CM57"])


def test_manager_counts_allowed(call, manager):
    out = call("tenure_distribution", manager)
    assert sum(r["headcount"] or 0 for r in out["rows"]) > 1000


def test_hrbp_cannot_compare_outside_unit(call, hrbp):
    with pytest.raises(AccessDenied):
        call("compare_units", hrbp, units=["CM63", "CM56"])


def test_list_org_units_scoped(call, hrbp, comp):
    assert [r["sub_agency_code"] for r in call("list_org_units", hrbp)["rows"]] == ["CM63"]
    assert len(call("list_org_units", comp)["rows"]) >= 10


def test_attrition_scoped_and_rates_sane(call, hrbp):
    out = call("attrition", hrbp)
    summary = out["summary"][0]
    assert 0 < summary["separation_rate_pct"] < 100
    assert summary["months"] == len(out["monthly"])
