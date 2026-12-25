"""Poke at the self-checks by hand. Only `record` calls the AI.

    python tools/proof_probe.py ask "How many people left NASA?" [...]     each answer, its check, and why it was changed
    python tools/proof_probe.py quiet 1500 7                               1,500 fresh questions and the prompt library; prints every answer the checks touched
    python tools/proof_probe.py replay tests/ai_answers.json               real AI turns, recorded once, put through the whole app again for free
    PROBE_KEY=... python tools/proof_probe.py record questions.txt out.json     records them. This one calls the AI and costs about 2 cents a question
    python tools/proof_probe.py requests 500 3                             500 random requests straight to the engine; prints every one the second count disputes
"""
from __future__ import annotations

import collections
import copy
import json
import os
import pathlib
import random
import sys
import tempfile
import time

os.environ["GEMINI_API_KEY"] = ""
from people_mcp.analytics import chat  # noqa: E402
from people_mcp.analytics.engine import PeopleAnalyticsEngine  # noqa: E402
from people_mcp.analytics.governance import get_role  # noqa: E402
from people_mcp.analytics.semantic import get_catalog_payload  # noqa: E402
from people_mcp.analytics.storage import AnalyticsStore  # noqa: E402
from people_mcp.proof import clean, gate  # noqa: E402

ROLES = ("enterprise_analyst", "census_hrbp", "noaa_manager")
heard: list[tuple[str, dict]] = []


def library() -> list[str]:
    found: list[str] = []

    def walk(node: object) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                if k in ("prompt", "question", "text") and isinstance(v, str) and len(v) > 20:
                    found.append(v)
                walk(v)
        elif isinstance(node, list):
            for v in node:
                if isinstance(v, str) and v.endswith(("?", ".")) and 20 < len(v) < 260:
                    found.append(v)
                walk(v)
    payload = get_catalog_payload()
    walk({k: v for k, v in payload.items() if "prompt" in k or "question" in k or "librar" in k or "playbook" in k})
    return list(dict.fromkeys(found))


def replay(app: chat.ConversationalAnalyst, turn: dict) -> tuple[dict, list]:
    """One recorded turn through the app as it is now, checks and all."""
    left = copy.deepcopy(turn["said"])

    def again(self, payload, t):
        t.rounds += 1
        if not left:
            raise ValueError("nothing more was recorded")
        return left.pop(0)
    cls, heard[:] = chat.ConversationalAnalyst, []
    kept = cls._generate, cls.llm_mode
    cls._generate, cls.llm_mode = again, lambda self: "gemini"
    try:
        return app.answer(message=turn["question"], role_id=ROLES[0]), list(heard)
    finally:
        cls._generate, cls.llm_mode = kept


def main() -> None:
    box = pathlib.Path(tempfile.mkdtemp())
    engine = PeopleAnalyticsEngine(audit_path=box / "a")
    app = chat.ConversationalAnalyst(engine, AnalyticsStore(db_path=box / "s"))
    gate.log = lambda event, **facts: heard.append((event, facts))
    what, rest = sys.argv[1], sys.argv[2:]
    if what == "ask":
        for q in rest:
            role, _, text = q.rpartition("|")
            got = app.answer(message=text, role_id=role or ROLES[0])
            check = got["provenance"].get("double_check") or {}
            print(f"# {text}\n   {check.get('status')} {check.get('line')}\n   {got['answer_markdown'][:460]!r}")
            for event, facts in heard:
                print("   ", event, facts.get("why"), (facts.get("said") or [""])[0][:200])
            heard.clear()
    elif what == "record":
        os.environ["GEMINI_API_KEY"] = os.environ.pop("PROBE_KEY")
        held, turns = chat.ConversationalAnalyst._generate, []

        def keep(self, payload, turn):
            reply = held(self, payload, turn)
            made = copy.deepcopy(reply)
            for part in made.get("parts", []):
                part.pop("thoughtSignature", None)
            turns[-1]["said"].append(made)
            return reply
        chat.ConversationalAnalyst._generate = keep
        spent = 0.0
        for q in pathlib.Path(rest[0]).read_text().splitlines():
            if q.strip():
                turns.append({"question": q.strip(), "said": []})
                got = app.answer(message=q.strip(), role_id=ROLES[0])
                spent += got["provenance"]["cost_usd"]
                print(f"{len(turns)} ${spent:.2f} {q} {len(turns[-1]['said'])} {got['provenance'].get('fallback_note')}", flush=True)
                time.sleep(1)
        pathlib.Path(rest[1]).write_text(json.dumps([t for t in turns if t["said"]], ensure_ascii=False, indent=0))
    elif what == "replay":
        for turn in json.loads(pathlib.Path(rest[0]).read_text()):
            got, events = replay(app, turn)
            check = got["provenance"].get("double_check") or {}
            raw = next((p["text"] for m in reversed(turn["said"]) for p in m.get("parts", []) if p.get("text")), "")
            if events or "-v" in rest:
                print(f"\n# {turn['question']}  [{check.get('status')}]\n  AI: {raw[:700]!r}\n  shown: {got['answer_markdown'][:300]!r}")
                for event, facts in events:
                    print("   ", event, "|", facts.get("why"), "|", (facts.get("said") or [""])[0][:300])
    elif what == "quiet":
        n, seed = int(rest[0]), int(rest[1])
        items = [(q, r) for q in library() for r in ROLES] + [(i.question, i.role) for i in clean.make(app.gate.counter, n, seed)]
        seen = collections.Counter()
        for q, role in items:
            heard.clear()
            got = app.answer(message=q, role_id=role)
            seen[(got["provenance"].get("double_check") or {}).get("status")] += 1
            for event, facts in heard:
                print(f"{event} | {role} | {q[:100]} | {facts.get('why')} | {(facts.get('said') or [''])[0][:260]}")
        print(len(items), "asked", dict(seen))
    else:
        n, r, role = int(rest[0]), random.Random(int(rest[1])), get_role(ROLES[0])
        sorts = ["headcount", "net_change", "net_change_pct", "hires", "separations", "drp_exits", "core_vol_quits", "core_retirements", "reductions_in_force", "drp_takeup_pct", "core_vol_attrition_pct", "total_sep_rate_pct", "hiring_rate_pct", "backfill_ratio"]
        depts, odd = ["DOD", "HS", "TR", "HE", "AG", "CM", "DL", "NN"], 0
        for _ in range(n):
            by = r.choice(["department", "sub_agency", "sub_agency", "major_function", "state", "series"])
            args = {"group_by": by, "window": "13m" if by in ("state", "series") else r.choice(["13m", "12m", "3m", "6m", "2026ytd", "202601-202604", "1m"]), "sort_by": r.choice(sorts[:7] + sorts[9:] if by in ("state", "series") else sorts), "limit": r.choice([3, 8, 15, 40]),
                    "department_codes": r.sample(depts, r.randint(1, 3)) if r.random() < .5 else None, "sort_order": r.choice([None, None, "asc", "desc"]), "positive_only": r.random() < .1}
            try:
                app.engine.query_workforce_summary(role, **args)
            except gate.CheckFailed as exc:
                odd += 1
                print(args, exc.why[:3])
            except ValueError:
                pass
        print(n, "requests,", odd, "disputed")


if __name__ == "__main__":
    main()
