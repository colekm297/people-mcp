"""The checks on the checks. Runs on whatever database is built: OPM's real files on the Mac, made-up ones in CI."""
from __future__ import annotations

import ast
import json
from pathlib import Path

import duckdb
import pytest
from starlette.testclient import TestClient

from people_mcp.analytics import web_server
from people_mcp.analytics.engine import DEFAULT_ANALYTICS_DB
from people_mcp.proof import __main__ as command
from people_mcp.proof import clean, codes, gate, stamp, tables
from people_mcp.proof.count import FIGURES, Counter, Spec, count, window

PROOF = Path(gate.__file__).parent
BUILT = pytest.mark.skipif(not DEFAULT_ANALYTICS_DB.exists(), reason="data/analytics.duckdb not built yet")
# plant.py and __main__.py have to reach into the app: one breaks it on purpose, the other runs it.
COUNTS = sorted(p for p in PROOF.glob("*.py") if p.name not in ("plant.py", "__main__.py"))


@pytest.mark.parametrize("path", COUNTS, ids=lambda p: p.name)
def test_the_second_count_shares_no_code_with_the_app(path: Path) -> None:
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.ImportFrom):
            assert node.level < 2, f"{path.name} imports from the app: {ast.unparse(node)}"
            assert not (node.module or "").startswith("people_mcp"), ast.unparse(node)
        elif isinstance(node, ast.Import):
            assert not any(a.name.startswith("people_mcp") for a in node.names), ast.unparse(node)


@pytest.mark.parametrize("path", [PROOF / "count.py", PROOF / "ledger.py", PROOF / "sql.py", PROOF / "clean.py"], ids=lambda p: p.name)
def test_the_second_count_never_reads_a_pre_counted_table(path: Path) -> None:
    assert "cube_" not in path.read_text()


def test_every_group_the_app_counts_has_a_code_list() -> None:
    assert codes.role_of("EF", "8") == "Individual Contributor" and codes.band_of("EI", "00") != "Executive (SES / Senior Level)"
    assert codes.work_of("99", None) and codes.work_of("77", None) is None  # a code nobody has explained stops the build


@BUILT
def test_a_server_opens_only_the_database_that_was_checked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = TestClient(web_server.create_app(DEFAULT_ANALYTICS_DB, tmp_path / "s.sqlite", tmp_path / "a.jsonl"))
    proof = client.get("/api/health").json()["proof"]
    assert proof["cells"] > 1_000_000 and proof["mismatches"] == 0 and proof["source_files"] == 40
    empty = tmp_path / "unchecked.duckdb"
    duckdb.connect(str(empty)).close()
    with pytest.raises(stamp.Unproven, match="never been checked"):
        web_server.create_app(empty, tmp_path / "s.sqlite", tmp_path / "a.jsonl")
    with duckdb.connect(str(DEFAULT_ANALYTICS_DB), read_only=True) as con:
        invented = stamp.read(con)["made_up"]
    if invented:
        monkeypatch.delenv("PEOPLE_ANALYTICS_MADE_UP")
        with pytest.raises(stamp.Unproven, match="made-up"):
            stamp.verify(DEFAULT_ANALYTICS_DB)


@BUILT
def test_the_free_path_never_calls_the_ai_and_carries_its_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from people_mcp.analytics import chat
    monkeypatch.setenv("GEMINI_API_KEY", "a key that must not be used")
    monkeypatch.setattr(chat.urllib.request, "urlopen", lambda *a, **k: pytest.fail("it called the AI"))
    client = TestClient(web_server.create_app(DEFAULT_ANALYTICS_DB, tmp_path / "s.sqlite", tmp_path / "a.jsonl"))
    got = client.post("/api/chat?ai=off", json={"message": "How many people left NASA?"}).json()
    base, first, last = window("13m")
    left = FIGURES["separations"][0](count(Counter(DEFAULT_ANALYTICS_DB).con(), Spec(by="d", base=base, first=first, last=last, agencies=("NN",)))[0]["NN"])
    assert f"{left:,} people" in got["answer_markdown"]
    assert got["provenance"]["double_check"]["status"] in ("matched", "partly") and got["provenance"]["double_check"]["line"]


@BUILT
def test_a_failed_check_shows_no_number(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from people_mcp.analytics import engine
    real = engine.PeopleAnalyticsEngine.query_workforce_summary

    def one_off(self, *a, **k):
        result = real(self, *a, **k)
        for row in result["rows"]:
            row["separations"] = (row["separations"] or 0) + 1
        return result
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setattr(engine.PeopleAnalyticsEngine, "query_workforce_summary", one_off)
    client = TestClient(web_server.create_app(DEFAULT_ANALYTICS_DB, tmp_path / "s.sqlite", tmp_path / "a.jsonl"))
    got = client.post("/api/chat", json={"message": "How many people left NASA?"}).json()
    assert got["answer_markdown"] == gate.SORRY["count"] and not got["visuals"]
    said = [json.loads(x) for x in capsys.readouterr().err.splitlines() if x.startswith('{"proof"')]
    assert said and said[-1]["question"] == "How many people left NASA?" and said[-1]["why"] and said[-1]["spec"]


@BUILT
def test_small_groups_stay_hidden_in_the_checks_own_words() -> None:
    assert tables.shown(3) == "under 5" and tables.shown(0) == "0" and tables.shown(1200) == "1,200"


@BUILT
def test_every_planted_error_is_caught_and_every_right_answer_let_through() -> None:
    """The same thing a deploy runs on itself."""
    command.selftest(DEFAULT_ANALYTICS_DB, n=60)


@BUILT
def test_real_ai_answers_go_through_unless_they_were_wrong(tmp_path: Path) -> None:
    """Real turns by the live model, recorded on December 24, 2026. The ones listed at the end were wrong, checked against OPM's raw files, and have to be stopped. The rest have to go through."""
    from people_mcp.proof.count import LAST
    with duckdb.connect(str(DEFAULT_ANALYTICS_DB), read_only=True) as con:
        if stamp.read(con)["made_up"] or LAST != "202609":
            return  # the answers quote OPM's own numbers up to September 2026
    from people_mcp.analytics import chat
    from people_mcp.analytics.engine import PeopleAnalyticsEngine
    from people_mcp.analytics.storage import AnalyticsStore
    from tools import proof_probe
    app = chat.ConversationalAnalyst(PeopleAnalyticsEngine(audit_path=tmp_path / "a"), AnalyticsStore(db_path=tmp_path / "s"))
    held, gate.log = gate.log, lambda event, **facts: proof_probe.heard.append((event, facts))
    try:
        touched = {}
        for turn in json.loads(Path(__file__).with_name("ai_answers.json").read_text()):
            _, events = proof_probe.replay(app, turn)
            if events:
                touched[turn["question"]] = [f.get("why") for _, f in events]
    finally:
        gate.log = held
    assert set(touched) == {"Compare exits at NOAA and NIST in fiscal year 2026", "What happened at the Census Bureau this year?", "How many people were hired and how many left in fiscal year 2026?",
                            "How many people retired from Treasury, including deferred resignations?",  # added everyone who took deferred resignation
                            "How many full-time employees does the Secret Service have?",  # everyone's number
                            "Show headcount by state for Homeland Security",  # 107 for Virginia, which has 7,769
                            "How many supervisors does the Census Bureau have?",  # the app fell back to an answer that never said
                            "How many blue-collar workers does the Navy have?", "Did the Army or the Navy lose more people?", "How has the Army's civilian headcount changed?"}, touched  # found them by bureau name


def test_fresh_questions_are_fresh() -> None:
    if DEFAULT_ANALYTICS_DB.exists():
        counter = Counter(DEFAULT_ANALYTICS_DB)
        assert [i.question for i in clean.make(counter, 20, 1)] != [i.question for i in clean.make(counter, 20, 2)]
