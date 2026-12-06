"""Confirm-before-write staging: RBAC, small-cell suppression, idempotency, confirmation, audit."""
import asyncio
import json
import multiprocessing
import sqlite3
from datetime import date, timedelta
from pathlib import Path

import pytest

from people_mcp.audit import AuditLog, verify_chain
from people_mcp.domain import MIN_CELL, AccessDenied
from people_mcp.server import create_server
from people_mcp.service import PeopleService
from people_mcp.staging import (
    ConfirmationMismatch,
    DisclosureError,
    IdempotencyConflict,
    StagedChangeStore,
    assert_no_small_counts,
)

FUTURE = str(date.today() + timedelta(days=60))
REQUEST = {
    "source_sub_agency": "CM63",
    "target_org": "Census Data Science Office",
    "effective_date": FUTURE,
    "selection": {"occupation_series": "1530"},
}


@pytest.fixture
def propose(service):
    def _propose(principal, key="key-0001", **overrides):
        return service.propose_org_change(principal, idempotency_key=key, **{**REQUEST, **overrides})
    return _propose


def _audit_lines(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def _all_counts(payload):
    """Every integer count a caller could read from a proposal."""
    diff = payload.get("diff") or {}
    vals = [payload.get("positions_moving")]
    for side in ("source", "target"):
        vals += [(diff.get(side) or {}).get(k) for k in ("before", "after", "change")]
    vals += [r["moving"] for r in diff.get("top_series_moving") or []]
    vals += [r["Headcount In Group"] for r in payload.get("eib_rows") or []]
    return [v for v in vals if isinstance(v, int) and not isinstance(v, bool)]


# ---------------------------------------------------------------------- happy path
def test_propose_stages_pending_and_writes_nothing(service, propose, hrbp):
    out = propose(hrbp)
    assert out["status"] == "PENDING_CONFIRMATION"
    assert out["replayed"] is False and out["staged"] is False
    assert out["confirmation_token"] and out["proposal_id"].startswith("chg_")
    assert out["positions_moving"] >= MIN_CELL
    assert service.staging.counts() == {"proposals": 1, "staged_changes": 0}


def test_confirm_commits_exactly_one_staged_row(service, propose, hrbp):
    p = propose(hrbp)
    c = service.confirm_org_change(hrbp, proposal_id=p["proposal_id"], confirmation_token=p["confirmation_token"])
    assert c["status"] == "CONFIRMED" and c["replayed"] is False and c["loaded"] is False
    assert c["payload_sha256"] == p["payload_sha256"]
    assert service.staging.counts() == {"proposals": 1, "staged_changes": 1}


def test_base_opm_database_is_never_mutated(service, propose, hrbp, repo):
    before = repo.con.execute("select count(*), sum(cnt) from employment").fetchall()
    p = propose(hrbp)
    service.confirm_org_change(hrbp, proposal_id=p["proposal_id"], confirmation_token=p["confirmation_token"])
    assert repo.con.execute("select count(*), sum(cnt) from employment").fetchall() == before
    with pytest.raises(Exception):
        repo.con.execute("create table x (i int)")  # opened read-only


# ---------------------------------------------------------------------- RBAC
def test_roles_without_reorg_right_cannot_propose(propose, comp, manager, service):
    for principal in (comp, manager):
        with pytest.raises(AccessDenied):
            propose(principal, source_sub_agency="CM54")
    assert service.staging.counts()["proposals"] == 0


def test_out_of_scope_source_cannot_be_proposed(propose, hrbp, bls, service):
    with pytest.raises(AccessDenied):
        propose(hrbp, source_sub_agency="CM56")
    with pytest.raises(AccessDenied):
        propose(bls)  # Labor HRBP proposing a Census move
    assert service.staging.counts()["proposals"] == 0


def test_confirm_requires_reorg_right_and_scope(service, propose, hrbp, comp, manager, bls):
    p = propose(hrbp)
    for principal in (comp, manager, bls):
        with pytest.raises(AccessDenied) as exc:
            service.confirm_org_change(
                principal, proposal_id=p["proposal_id"], confirmation_token=p["confirmation_token"]
            )
        assert not isinstance(exc.value, ConfirmationMismatch)  # scope is checked before the token
    assert service.staging.counts()["staged_changes"] == 0


def test_show_hides_token_and_respects_scope(service, propose, hrbp, bls):
    p = propose(hrbp)
    shown = service.get_org_change(hrbp, proposal_id=p["proposal_id"])
    assert "confirmation_token" not in shown and shown["status"] == "PENDING_CONFIRMATION"
    with pytest.raises(AccessDenied):
        service.get_org_change(bls, proposal_id=p["proposal_id"])


def test_selection_cannot_smuggle_scope_or_pay(propose, hrbp):
    for sel in ({"sub_agency": "CM56"}, {"annual_pay": "100000"}, {"agency": "DL"}):
        with pytest.raises(ValueError):
            propose(hrbp, selection=sel)


# ---------------------------------------------------------------------- small-cell disclosure
def test_no_count_under_threshold_in_a_staged_proposal(propose, hrbp):
    # No selection moves all of Census, which includes position groups under 5.
    out = propose(hrbp, target_org="Census Field Ops West", selection=None)
    assert out["status"] == "PENDING_CONFIRMATION"
    assert all(v == 0 or abs(v) >= MIN_CELL for v in _all_counts(out))
    assert any(r["Headcount In Group"] == f"<{MIN_CELL}" or isinstance(r["Headcount In Group"], int)
               for r in out["eib_rows"])


def test_tiny_selection_is_blocked_unstaged_and_hides_counts(service, propose, hrbp, repo):
    period = repo.resolve_period(None)
    tiny = repo._query(
        "select occupational_series_code s from employment where period = ? and sub_agency_code = 'CM63' "
        "group by 1 having sum(cnt) between 1 and ? limit 1",
        [period, MIN_CELL - 1],
    )
    assert tiny, "fixture must contain a Census series under 5"
    out = propose(hrbp, selection={"occupation_series": tiny[0]["s"]})
    assert out["status"] == "BLOCKED" and "confirmation_token" not in out
    assert out["positions_moving"] is None
    assert out["diff"]["source"]["after"] is None and out["diff"]["source"]["change"] is None
    assert all(v == 0 or abs(v) >= MIN_CELL for v in _all_counts(out))
    assert service.staging.counts()["proposals"] == 0


def test_disclosure_guard_fails_closed():
    for bad in (
        {"positions_moving": 3},
        {"diff": {"source": {"change": -2}}},
        {"eib_rows": [{"Headcount In Group": 4}]},
        {"diff": {"top_series_moving": [{"moving": 1}]}},
    ):
        with pytest.raises(DisclosureError):
            assert_no_small_counts(bad)
    assert_no_small_counts({"positions_moving": 0, "eib_rows": [{"Headcount In Group": "<5"}]})


# ---------------------------------------------------------------------- idempotency
def test_same_key_same_request_replays_without_a_second_row(service, propose, hrbp):
    first = propose(hrbp)
    again = propose(hrbp)
    assert again["replayed"] is True
    assert again["proposal_id"] == first["proposal_id"]
    assert again["confirmation_token"] == first["confirmation_token"]
    assert again["payload_sha256"] == first["payload_sha256"]
    assert service.staging.counts()["proposals"] == 1


def test_same_key_different_request_is_refused(service, propose, hrbp, tmp_audit):
    propose(hrbp)
    with pytest.raises(IdempotencyConflict):
        propose(hrbp, effective_date=str(date.today() + timedelta(days=90)))
    assert service.staging.counts()["proposals"] == 1
    assert _audit_lines(tmp_audit)[-1]["denied"].startswith("invalid: idempotency_key")


def test_keys_are_scoped_per_principal(service, propose, hrbp, bls):
    propose(hrbp, key="shared-key-01")
    out = propose(bls, key="shared-key-01", source_sub_agency="DLLS", target_org="BLS Data Office",
                  selection=None)
    assert out["replayed"] is False
    assert service.staging.counts()["proposals"] == 2


@pytest.mark.parametrize("key", [None, "", "short", "x" * 129, "has space1", "semi;colon1", 12345678])
def test_bad_idempotency_key_rejected(propose, hrbp, key):
    with pytest.raises(ValueError):
        propose(hrbp, key=key)


def test_repeat_confirm_never_double_applies(service, propose, hrbp):
    p = propose(hrbp)
    first = service.confirm_org_change(hrbp, proposal_id=p["proposal_id"], confirmation_token=p["confirmation_token"])
    second = service.confirm_org_change(hrbp, proposal_id=p["proposal_id"], confirmation_token=p["confirmation_token"])
    assert second["replayed"] is True and second["change_id"] == first["change_id"]
    assert service.staging.counts()["staged_changes"] == 1
    # After confirmation, a propose replay no longer hands out the token.
    assert "confirmation_token" not in propose(hrbp)


def test_staged_changes_table_enforces_single_apply(service, propose, hrbp):
    p = propose(hrbp)
    service.confirm_org_change(hrbp, proposal_id=p["proposal_id"], confirmation_token=p["confirmation_token"])
    con = sqlite3.connect(service.staging.path)
    with pytest.raises(sqlite3.IntegrityError):
        con.execute(
            "insert into staged_changes (proposal_id, payload_json, payload_sha256, staged_by, staged_utc, "
            "load_status) values (?, '{}', 'x', 'x', 'x', 'x')",
            [p["proposal_id"]],
        )
    con.close()


# ---------------------------------------------------------------------- confirmation mismatch
def test_wrong_token_is_refused_and_stages_nothing(service, propose, hrbp, tmp_audit):
    p = propose(hrbp)
    for token in ("", "not-the-token", p["confirmation_token"][:-1] + "A"):
        if token == p["confirmation_token"]:
            continue
        with pytest.raises(ConfirmationMismatch):
            service.confirm_org_change(hrbp, proposal_id=p["proposal_id"], confirmation_token=token)
    assert service.staging.counts()["staged_changes"] == 0
    assert service.staging.get(p["proposal_id"])["status"] == "PENDING_CONFIRMATION"
    assert _audit_lines(tmp_audit)[-1]["denied"].startswith("access: confirmation token does not match")


def test_token_from_one_proposal_cannot_confirm_another(service, propose, hrbp):
    a = propose(hrbp, key="proposal-a-01")
    b = propose(hrbp, key="proposal-b-01", target_org="Census Field Ops West")
    with pytest.raises(ConfirmationMismatch):
        service.confirm_org_change(hrbp, proposal_id=b["proposal_id"], confirmation_token=a["confirmation_token"])
    assert service.staging.counts()["staged_changes"] == 0


def test_unknown_proposal_rejected(service, hrbp):
    with pytest.raises(ValueError):
        service.confirm_org_change(hrbp, proposal_id="chg_doesnotexist", confirmation_token="x")


# ---------------------------------------------------------------------- audit trail
def test_every_step_is_on_the_hash_chain_and_token_never_logged(service, propose, hrbp, comp, tmp_audit):
    p = propose(hrbp)
    propose(hrbp)  # replay
    with pytest.raises(ConfirmationMismatch):
        service.confirm_org_change(hrbp, proposal_id=p["proposal_id"], confirmation_token="wrong")
    with pytest.raises(AccessDenied):
        service.confirm_org_change(comp, proposal_id=p["proposal_id"], confirmation_token=p["confirmation_token"])
    service.confirm_org_change(hrbp, proposal_id=p["proposal_id"], confirmation_token=p["confirmation_token"])

    assert verify_chain(tmp_audit) == (True, 5)
    lines = _audit_lines(tmp_audit)
    assert [ln["tool"] for ln in lines] == ["propose_org_change"] * 2 + ["confirm_org_change"] * 3
    assert lines[0]["note"].startswith("new: proposal_id=" + p["proposal_id"])
    assert lines[1]["note"].startswith("idempotent replay")
    assert lines[2]["denied"] and lines[3]["denied"]
    assert lines[4]["denied"] is None and "change_id=" in lines[4]["note"]
    assert p["payload_sha256"] in lines[4]["note"]
    assert p["confirmation_token"] not in tmp_audit.read_text()


def test_rewriting_a_proposal_record_breaks_the_chain(service, propose, hrbp, tmp_audit):
    p = propose(hrbp)
    service.confirm_org_change(hrbp, proposal_id=p["proposal_id"], confirmation_token=p["confirmation_token"])
    lines = tmp_audit.read_text().splitlines()
    forged = lines[0].replace(p["payload_sha256"], "0" * 64)
    assert forged != lines[0]
    tmp_audit.write_text(forged + "\n" + lines[1] + "\n")
    assert verify_chain(tmp_audit) == (False, 1)
    tmp_audit.write_text(lines[1] + "\n")  # deleting the proposal record
    assert verify_chain(tmp_audit) == (False, 0)


def test_failed_audit_write_rolls_back_the_staged_row(service, propose, hrbp, monkeypatch):
    p = propose(hrbp)

    def broken(**_):
        raise OSError("disk full")

    monkeypatch.setattr(service.audit, "record", broken)
    with pytest.raises(OSError):
        service.confirm_org_change(hrbp, proposal_id=p["proposal_id"], confirmation_token=p["confirmation_token"])
    assert service.staging.counts()["staged_changes"] == 0
    assert service.staging.get(p["proposal_id"])["status"] == "PENDING_CONFIRMATION"


# ---------------------------------------------------------------------- MCP surface
def test_mcp_exposes_propose_but_never_confirm(service, hrbp, tmp_audit):
    mcp = create_server(service, hrbp)
    tools = {t.name: t for t in asyncio.run(mcp.list_tools())}
    assert "propose_org_change" in tools
    assert not any("confirm" in name for name in tools)
    assert "idempotency_key" in tools["propose_org_change"].inputSchema["required"]
    _, payload = asyncio.run(mcp.call_tool("propose_org_change", {"idempotency_key": "mcp-call-01", **REQUEST}))
    assert payload["status"] == "PENDING_CONFIRMATION"
    assert "people-mcp-confirm confirm" in payload["next_step"]
    assert verify_chain(tmp_audit) == (True, 1)


# ---------------------------------------------------------------------- cross-process
def _race(kind, db, audit, staging, principal_id, proposal_id, token, q):
    from people_mcp.rbac import get_principal
    from people_mcp.repository import WorkforceRepository

    svc = PeopleService(
        repo=WorkforceRepository(db), audit_log=AuditLog(Path(audit)), staging=StagedChangeStore(Path(staging))
    )
    principal = get_principal(principal_id)
    if kind == "propose":
        out = svc.propose_org_change(principal, idempotency_key="race-key-01", **REQUEST)
    else:
        out = svc.confirm_org_change(principal, proposal_id=proposal_id, confirmation_token=token)
    q.put((out["proposal_id"], out["replayed"]))


def _run_race(kind, n, repo, tmp_audit, staging, proposal_id=None, token=None):
    ctx = multiprocessing.get_context("spawn")
    q = ctx.Queue()
    procs = [
        ctx.Process(target=_race, args=(kind, str(repo.db_path), str(tmp_audit), str(staging),
                                        "census_hrbp", proposal_id, token, q))
        for _ in range(n)
    ]
    for p in procs:
        p.start()
    for p in procs:
        p.join(60)
    assert all(p.exitcode == 0 for p in procs)
    return [q.get(timeout=5) for _ in procs]


def test_concurrent_processes_propose_and_confirm_once(repo, tmp_audit, tmp_path):
    staging = tmp_path / "race.sqlite"
    proposed = _run_race("propose", 4, repo, tmp_audit, staging)
    assert len({pid for pid, _ in proposed}) == 1
    assert sorted(r for _, r in proposed) == [False, True, True, True]

    store = StagedChangeStore(staging)
    pid = proposed[0][0]
    token = sqlite3.connect(staging).execute(
        "select confirmation_token from proposals where proposal_id = ?", [pid]
    ).fetchone()[0]
    confirmed = _run_race("confirm", 3, repo, tmp_audit, staging, pid, token)
    assert sorted(r for _, r in confirmed) == [False, True, True]
    assert store.counts() == {"proposals": 1, "staged_changes": 1}
    assert verify_chain(tmp_audit) == (True, 7)
