"""The one command.

    python -m people_mcp.proof all              everything: tables, planted errors, fresh questions, the tests
    python -m people_mcp.proof selftest         what a deploy runs on itself, with no source files at hand
    python -m people_mcp.proof live URL         fresh questions put to a running site, answers worked out from OPM's files
    python -m people_mcp.proof ship             all, then a deploy that gets no readers until it passes, and goes back if it fails
    python -m people_mcp.proof nightly URL      live, plus what the site itself refused to show in the last day; tells a person if anything is off

Nothing here calls an AI. Every command ends with a nonzero exit if one thing is wrong.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import random
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import duckdb

from . import clean, gate, ledger, plant, stamp
from .count import Counter

ROOT = Path(__file__).resolve().parents[2]
DB = Path(os.environ.get("PEOPLE_ANALYTICS_DB", ROOT / "data" / "analytics.duckdb"))
RAW = Path(os.environ.get("PEOPLE_ANALYTICS_RAW", ROOT / "data" / "raw"))
ADDED_MS = 150  # the most time the checks may add to an answer, 19 times in 20
SITE = {"project": "regal-net-310304", "region": "us-central1", "service": "federal-brief"}


class Failed(SystemExit):
    def __init__(self, what: str) -> None:
        print(f"\nFAILED. {what}", flush=True)
        super().__init__(1)


def say(*words: Any) -> None:
    print(*words, flush=True)


@contextlib.contextmanager
def _app(db: Path) -> Iterator[tuple[Any, Any, Any]]:
    """The real app on a throwaway state file with the AI off, and the same app with its checks off, to see what it would have said."""
    from ..analytics import chat
    from ..analytics.engine import PeopleAnalyticsEngine
    from ..analytics.storage import AnalyticsStore
    held = os.environ.get("GEMINI_API_KEY")
    with tempfile.TemporaryDirectory() as folder:
        box = Path(folder)
        make = lambda n: chat.ConversationalAnalyst(PeopleAnalyticsEngine(db_path=db, audit_path=box / "audit.jsonl"), AnalyticsStore(db_path=box / f"{n}.sqlite"))  # noqa: E731
        real, bare = make("real"), make("bare")
        bare.gate.finish = lambda _q, response, _w, **_k: response
        os.environ["GEMINI_API_KEY"] = ""
        try:
            yield real, bare, chat
        finally:
            os.environ.pop("GEMINI_API_KEY", None)
            if held is not None:
                os.environ["GEMINI_API_KEY"] = held


def _tell(name: str, results: list[tuple[str, bool, str]]) -> list[str]:
    missed = [f"{n} ({why})" for n, caught, why in results if not caught]
    say(f"  {name}: {len(results) - len(missed)} of {len(results)} caught")
    for m in missed:
        say(f"    MISSED {m}")
    return missed


def _questions(db: Path, n: int, seed: int) -> tuple[list[str], float]:
    """Fresh questions through the running app. Returns what went wrong and the time the checks added, 19 times in 20."""
    touched: list[str] = []
    held, gate.log = gate.log, lambda event, **facts: touched.append(f"{event}: {facts.get('question') or facts.get('title') or facts.get('tool')} ({'; '.join(map(str, facts.get('why') or []))})") if event in ("words", "chart", "file", "broke") else None
    try:
        with _app(db) as (real, bare, _), contextlib.redirect_stderr(io.StringIO()):
            items = clean.make(real.gate.counter, n, seed)
            score = clean.run(lambda q, r: real.answer(message=q, role_id=r), lambda q, r: bare.answer(message=q, role_id=r), items)
    finally:
        gate.log = held
    times = sorted(score.ms)
    slow = times[int(.95 * len(times))] if times else 0.0
    say(f"  fresh questions (seed {seed}): {score.right} of {score.asked} right, {len(score.false_alarms) + len(touched)} false alarms, {slow:.0f} ms added 19 times in 20")
    # A right answer whose words or chart were quietly changed is a false alarm too.
    bad = [f"false alarm: {x}" for x in (*score.false_alarms, *touched)] + [f"wrong: {x}" for x in score.wrong]
    for b in bad[:20]:
        say(f"    {b}")
    if slow > ADDED_MS:
        bad.append(f"the checks add {slow:.0f} ms, over the {ADDED_MS} allowed")
    return bad, slow


def _sealed(db: Path) -> dict[str, Any]:
    if not db.exists():
        raise Failed(f"There is no database at {db}. Run: python -m people_mcp.analytics.build_db --offline")
    try:
        facts = stamp.verify(db)
    except stamp.Unproven as exc:
        raise Failed(str(exc)) from None
    with duckdb.connect(str(db), read_only=True) as con:
        if stamp.read(con)["recipe"] != stamp.recipe():
            raise Failed("The code that builds or checks the database has changed since this one was built. Run: python -m people_mcp.analytics.build_db --offline")
    return facts


def selftest(db: Path = DB, *, n: int = 100, seed: int | None = None, extra: Callable[[Path], list[str]] | None = None) -> None:
    """Everything that needs only the finished database, so it also runs inside the image as it is made."""
    started, seed = time.monotonic(), seed if seed is not None else random.randrange(10**6)
    facts = _sealed(db)
    say(f"Database checked {facts['checked_at']}: {facts['cells']:,} cells counted twice from {facts['source_files']} of OPM's files, 0 mismatches")
    bad = []
    with tempfile.TemporaryDirectory(dir=db.parent if os.access(db.parent, os.W_OK) else None) as folder:
        twin = Path(folder) / "plant.duckdb"
        shutil.copy(db, twin)
        say("Planted errors")
        if extra:
            bad += extra(twin)
        bad += _tell("a database changed after its check", plant.run_seal(twin))
    with _app(db) as (real, _, chat):
        bad += _tell("the running app", plant.run_app(real, chat))
        with duckdb.connect(str(db), read_only=True) as con:
            invented = stamp.read(con)["made_up"]
        sound = [] if invented else plant.run_sound(real, chat)  # these are sentences about the real agencies
    say("Right answers let through")
    blocked = [f"blocked or changed: {q} ({why})" for q, fine, why in sound if not fine]
    if sound:
        say(f"  in the AI's words: {len(sound) - len(blocked)} of {len(sound)}")
    for b in blocked:
        say(f"    {b}")
    bad += blocked
    bad += _questions(db, n, seed)[0]
    if bad:
        raise Failed(f"{len(bad)} thing{'s' if len(bad) > 1 else ''} wrong. Nothing should ship.")
    say(f"All passed in {time.monotonic() - started:.0f} s.")


def everything(db: Path = DB, raw: Path = RAW, *, n: int = 300, seed: int | None = None, tests: bool = True) -> None:
    """Count every table again from OPM's files, plant every error there is, ask fresh questions, run the tests."""
    _sealed(db)
    say("Counting every table again from OPM's files")
    with tempfile.TemporaryDirectory(dir=db.parent) as folder:
        twin = Path(folder) / "again.duckdb"
        shutil.copy(db, twin)
        with duckdb.connect(str(twin)) as con:
            con.execute("SET threads = 3; SET enable_progress_bar = false")
            report = plant.tables.check(con, raw)
    say(f"  {report.cells:,} cells, {len(report.faults)} mismatches, {report.seconds} s")
    if not report.passed:
        raise Failed("\n  ".join(report.faults[:20]))
    say("  Not covered yet: pay, survey scores, years-of-service averages, skills and AI exposure "
        f"({len(report.uncovered)} columns). Answers that rest on them say so.")
    selftest(db, n=n, seed=seed, extra=lambda twin: _tell("the source files", plant.run_files(raw)) + _tell("the tables", plant.run_tables(twin)))
    if tests:
        say("The test suite")
        if subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider"], cwd=ROOT).returncode:
            raise Failed("The test suite failed.")


# ---------- a running site ----------

def _get(url: str, body: dict[str, Any] | None = None, tries: int = 4) -> dict[str, Any]:
    for turn in range(tries):
        request = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=90) as reply:
                return json.loads(reply.read())
        except urllib.error.HTTPError as exc:
            if exc.code != 429 and exc.code < 500 or turn == tries - 1:
                raise
            wait = int(exc.headers.get("Retry-After") or 5) + 1
            if wait > 90:  # the hourly limit: 30 of these questions from one address
                raise RuntimeError(f"the site takes 30 of these an hour from one address, and won't take another for {wait // 60} minutes") from None
            time.sleep(wait)
        except (urllib.error.URLError, TimeoutError):
            if turn == tries - 1:
                raise
            time.sleep(5)
    raise RuntimeError("unreachable")


@contextlib.contextmanager
def _fresh_ledger(raw: Path) -> Iterator[Counter]:
    """The answers' own source, read from OPM's files now, so nothing the site was built with is trusted."""
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "ledger.duckdb"
        with duckdb.connect(str(path)) as con:
            con.execute("SET threads = 3; SET enable_progress_bar = false")
            ledger.build(con, raw)
        yield Counter(path)


def live(url: str, raw: Path = RAW, *, n: int = 20, seed: int | None = None, match: Path | None = None) -> list[str]:
    """Fresh questions to a running site, on the path that never calls the AI. Returns what went wrong."""
    url, seed = url.rstrip("/"), seed if seed is not None else random.randrange(10**6)
    bad = []
    try:
        health = _get(f"{url}/api/health")
    except (OSError, ValueError) as exc:
        try:
            urllib.request.urlopen("https://www.google.com/generate_204", timeout=10).close()
            what = "down"
        except OSError:
            what = "offline, so nothing was checked"  # this computer's connection, not the site
        say(f"{what}: {url} ({type(exc).__name__}: {exc})")
        return [f"{what}: {url} didn't answer ({type(exc).__name__}: {exc})"]
    proof = health.get("proof") or {}
    if not proof.get("checked_at"):
        bad.append("the site doesn't say its database was checked")
    if match:
        with duckdb.connect(str(match), read_only=True) as con:
            mine = stamp.read(con)
        if proof.get("fingerprint") != mine["fingerprint"]:
            bad.append("the site is not running the database that was checked here")
    with _fresh_ledger(raw) as counter:
        items = clean.make(counter, n, seed)
    right = 0
    for i, item in enumerate(items):
        if i:
            time.sleep(8)  # the site takes eight questions a minute from one address
        try:
            got = _get(f"{url}/api/chat?ai=off", {"message": item.question, "role_id": item.role})
        except Exception as exc:
            bad.append(f"no answer: {item.question} ({type(exc).__name__}: {exc})")
            if "an hour" in str(exc):
                break  # nothing after this one would get an answer either
            continue
        text, check = str(got.get("answer_markdown") or ""), (got.get("provenance") or {}).get("double_check") or {}
        if (got.get("provenance") or {}).get("api_rounds"):
            bad.append(f"it called the AI, which costs money: {item.question}")
        if clean.holds(item, text, got.get("visuals")) and check.get("status") in ("matched", "partly"):
            right += 1
        else:
            kind = "refused" if check.get("status") == "failed" else "wrong number"
            bad.append(f"{kind}: {item.question} (OPM's files say {item.want}, check {check.get('status')}) -> {text[:160]}")
    say(f"{url}: {right} of {len(items)} fresh questions right (seed {seed})")
    for b in bad:
        say(f"  {b}")
    return bad


# ---------- deploying ----------

def _cloud(*words: str) -> str:
    done = subprocess.run(["gcloud", *words, "--project", SITE["project"]], capture_output=True, text=True, cwd=ROOT)
    if done.returncode:
        raise Failed(f"gcloud {shlex.join(words[:4])} did not work:\n{done.stderr[-3000:]}")
    return done.stdout.strip()


def ship(db: Path = DB, raw: Path = RAW, *, tested: bool = False) -> None:
    """No readers until it passes on its own address, straight back if it fails on the real one."""
    changed = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], capture_output=True, text=True, cwd=ROOT).stdout.strip()
    if changed:
        raise Failed(f"Commit first, so what ships can be found again:\n{changed}")
    if db.resolve() != (ROOT / "data" / "analytics.duckdb").resolve():
        raise Failed("The database that ships is data/analytics.duckdb.")
    everything(db, raw, tests=not tested)
    run = ["run", "services"]
    where = ["--region", SITE["region"]]
    before = json.loads(_cloud(*run, "describe", SITE["service"], *where, "--format", "json"))["status"]
    old = next(t["revisionName"] for t in before["traffic"] if t.get("percent") == 100)
    say(f"\nDeploying with no readers. {old} stays up.")
    _cloud("run", "deploy", SITE["service"], "--source", ".", *where, "--no-traffic", "--tag", "check", "--quiet")
    after = json.loads(_cloud(*run, "describe", SITE["service"], *where, "--format", "json"))["status"]
    new = next(t for t in after["traffic"] if t.get("tag") == "check")
    if new["revisionName"] == old:
        raise Failed("The deploy didn't make a new version.")
    if live(new["url"], raw, match=db):
        raise Failed(f"{new['revisionName']} got no readers. {old} is still the one people see.")
    _cloud(*run, "update-traffic", SITE["service"], *where, "--to-revisions", f"{new['revisionName']}=100", "--quiet")
    if live(after["url"], raw, n=8, match=db):
        _cloud(*run, "update-traffic", SITE["service"], *where, "--to-revisions", f"{old}=100", "--quiet")
        raise Failed(f"It failed on the real address, so {old} is back.")
    say(f"\nLive: {new['revisionName']} at {after['url']}. To undo: gcloud run services update-traffic {SITE['service']} --region {SITE['region']} --project {SITE['project']} --to-revisions {old}=100")


def _refused() -> list[str]:
    """The answers a reader didn't get in the last day because they failed the site's own checks, from the log of the version people see."""
    now = json.loads(_cloud("run", "services", "describe", SITE["service"], "--region", SITE["region"], "--format", "json"))["status"]
    seen = next(t["revisionName"] for t in now["traffic"] if t.get("percent") == 100)
    lines = json.loads(_cloud("logging", "read", f'resource.type="cloud_run_revision" AND resource.labels.revision_name="{seen}" AND jsonPayload.proof:*', "--freshness", "1d", "--limit", "200", "--format", "json") or "[]")
    # "spec" is only on the last word: an answer that was put right on the way isn't news.
    kept = [x["jsonPayload"] for x in lines if x["jsonPayload"].get("proof") == "broke" or "spec" in x["jsonPayload"]]
    return list(dict.fromkeys(f"{x['proof']}: {x.get('question') or x.get('title') or x.get('tool') or ''} ({'; '.join(map(str, (x.get('why') or [])[:2]))})" for x in kept))


def _send(to: str, words: str) -> None:
    if to:
        subprocess.run([*shlex.split(to), f"[Federal Brief nightly check] {words}"], check=False)


def nightly(url: str, raw: Path, tell: str, alarm: str = "") -> None:
    """`tell` hears about anything off. `alarm` hears only that the site is down or showed a wrong number."""
    try:
        bad = live(url, raw)
        stopped = _refused()
    except (Exception, SystemExit) as exc:
        bad, stopped = [f"the nightly check itself broke: {type(exc).__name__}: {str(exc)[:200]}"], []
    say(f"The site stopped {len(stopped)} answers of its own in the last day")
    for x in stopped:
        say(f"  {x}")
    urgent = [b for b in bad if b.startswith(("down:", "wrong number:"))]
    if urgent:
        _send(alarm, f"The live app {'is down' if urgent[0].startswith('down:') else 'showed a wrong number'}. {urgent[0][:400]}")
    if bad or stopped:
        parts = [f"{len(bad)} of tonight's questions went wrong, such as: {bad[0][:300]}"] if bad else []
        parts += [f"the site refused {len(stopped)} answers in the last day, such as: {stopped[0][:300]}"] if stopped else []
        _send(tell, ". Also, ".join(parts))
    if bad:
        raise SystemExit(1)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m people_mcp.proof", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=("all", "selftest", "live", "ship", "nightly"))
    ap.add_argument("url", nargs="?")
    ap.add_argument("--db", type=Path, default=DB)
    ap.add_argument("--raw", type=Path, default=RAW)
    ap.add_argument("--n", type=int)
    ap.add_argument("--seed", type=int)
    ap.add_argument("--no-tests", action="store_true", help="leave the test suite out, when it has just run")
    ap.add_argument("--match", type=Path, help="live: the site has to be running exactly this database")
    ap.add_argument("--tell", default="", help="nightly: a command that takes a message for a person")
    ap.add_argument("--alarm", default="", help="nightly: the same, but only for a site that is down or a wrong number")
    a = ap.parse_args(argv)
    if a.what in ("live", "nightly") and not a.url:
        ap.error("which site?")
    if a.what == "selftest":
        selftest(a.db, n=a.n or 100, seed=a.seed)
    elif a.what == "all":
        everything(a.db, a.raw, n=a.n or 300, seed=a.seed, tests=not a.no_tests)
    elif a.what == "live":
        return 1 if live(a.url, a.raw, n=a.n or 20, seed=a.seed, match=a.match) else 0
    elif a.what == "ship":
        ship(a.db, a.raw, tested=a.no_tests)
    else:
        nightly(a.url, a.raw, a.tell, a.alarm)
    return 0


if __name__ == "__main__":
    sys.exit(main())
