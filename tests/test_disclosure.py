"""Regression tests for small-cell leaks found 2026-12-02 and the multi-process audit race."""
import multiprocessing
from datetime import date, timedelta
from pathlib import Path

from people_mcp import eib
from people_mcp.audit import AuditLog, verify_chain
from people_mcp.domain import MIN_CELL

FUTURE = str(date.today() + timedelta(days=60))


def test_blocked_move_hides_after_counts(service, hrbp, repo):
    period = repo.resolve_period(None)
    small = repo._query(
        "select occupational_series_code s from employment where period = ? and sub_agency_code = 'CM63' "
        "group by 1 having count(*) between 1 and ? limit 1",
        [period, MIN_CELL - 1],
    )
    out = service.propose_reorg_eib(
        hrbp, source_sub_agency="CM63", target_org="New Office",
        effective_date=FUTURE, selection={"occupation_series": small[0]["s"]},
    )
    assert out["proposal"]["status"] == "BLOCKED"
    src, tgt = out["diff"]["source"], out["diff"]["target"]
    assert src["after"] is None and src["change"] is None
    assert tgt["after"] is None and tgt["change"] is None


def test_supervisor_warning_never_prints_a_small_count():
    for moving, sups in [(62, 3), (7, 5), (12, 9), (4, 2)]:
        checks = eib._validate_selection_counts(moving, 1, sups, "202609")
        detail = next(c["detail"] for c in checks if c["check"] == "supervisory_positions")
        assert detail.startswith("some ")
    checks = eib._validate_selection_counts(40, 1, 10, "202609")
    assert any(c["detail"].startswith("10 ") for c in checks)


def test_pay_summary_hides_redacted_count_on_suppressed_and_small_rows(call, comp):
    out = call("pay_summary", comp, group_by=["occupation_series"])
    for row in out["rows"]:
        if row.get("suppressed"):
            assert row["n_pay_redacted_by_opm"] is None
        n = row.get("n_pay_redacted_by_opm")
        assert n is None or n == 0 or n >= MIN_CELL


def _write_many(path: str, who: int, n: int) -> None:
    log = AuditLog(Path(path))
    for i in range(n):
        log.record(caller={"id": who}, tool="headcount", args={"i": i})


def test_audit_chain_survives_three_server_processes(tmp_path):
    path = tmp_path / "audit.jsonl"
    procs = [multiprocessing.Process(target=_write_many, args=(str(path), i, 30)) for i in range(3)]
    for p in procs:
        p.start()
    for p in procs:
        p.join()
    assert verify_chain(path) == (True, 90)
