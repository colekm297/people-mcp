"""The seal on a database that passed, and the check a server makes before it will open one."""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import duckdb

from .tables import Report, check

STAMP = {"passed": "BOOLEAN", "checked_at": "VARCHAR", "cells": "BIGINT", "faults": "VARCHAR", "seconds": "DOUBLE", "uncovered": "VARCHAR", "files": "VARCHAR", "recipe": "VARCHAR", "fingerprint": "VARCHAR", "made_up": "BOOLEAN"}
BUILDERS = ("analytics/build_db.py", "analytics/taxonomy.py", "analytics/registry.py", "load.py", "domain.py", "proof/ledger.py", "proof/count.py", "proof/codes.py", "proof/tables.py", "proof/published.json", "proof/reasons.json")


class Unproven(RuntimeError):
    """The database has no passing check for exactly what is in it."""


def recipe() -> str:
    """The code a database is built and checked with. Change it and the old seal no longer counts for a new build."""
    root, h = Path(__file__).resolve().parents[1], hashlib.sha256()
    for name in BUILDERS:
        h.update((root / name).read_bytes())
    return h.hexdigest()[:16]


def fingerprint(con: duckdb.DuckDBPyConnection) -> str:
    """One number for everything in the app's own tables and the ledger. A single changed cell changes it."""
    h = hashlib.sha256()
    for schema, name in con.execute("SELECT table_schema, table_name FROM information_schema.tables WHERE table_type = 'BASE TABLE' AND table_schema IN ('main', 'proof') AND NOT (table_schema = 'proof' AND table_name IN ('stamp', 'staff')) ORDER BY 1, 2").fetchall():
        h.update(f"{schema}.{name}:{con.execute(f'SELECT count(*), coalesce(sum(hash(t)::HUGEINT), 0) FROM {schema}.{name} t').fetchone()}".encode())
    h.update(str(con.execute("SELECT p, count(*), sum(n) FROM proof.staff GROUP BY 1 ORDER BY 1").fetchall()).encode())
    return h.hexdigest()[:32]


def seal(con: duckdb.DuckDBPyConnection, report: Report) -> None:
    con.execute("CREATE SCHEMA IF NOT EXISTS proof")
    con.execute(f"CREATE OR REPLACE TABLE proof.stamp ({', '.join(f'{k} {v}' for k, v in STAMP.items())})")
    con.execute(f"INSERT INTO proof.stamp VALUES ({', '.join('?' * len(STAMP))})", [
        report.passed, datetime.now(timezone.utc).isoformat(timespec="seconds"), report.cells, json.dumps(report.faults), report.seconds, json.dumps(report.uncovered), json.dumps(report.files), recipe(),
        fingerprint(con) if report.passed else "", report.made_up])


def prove(db: Path, raw: Path) -> Report:
    """Layer 1 on a finished database, and the seal, passing or not. The file is rewritten so the check's own scratch space isn't kept."""
    with duckdb.connect(str(db)) as con:
        report = check(con, raw)
        seal(con, report)
    small = db.with_suffix(".compact.duckdb")
    small.unlink(missing_ok=True)
    with duckdb.connect() as con:
        con.execute(f"ATTACH '{db}' AS full_db (READ_ONLY); ATTACH '{small}' AS small_db; COPY FROM DATABASE full_db TO small_db")
    small.replace(db)
    if report.passed:
        verify(db)
    return report


def read(con: duckdb.DuckDBPyConnection) -> dict[str, Any]:
    try:
        cur = con.execute("SELECT * FROM proof.stamp")
        return dict(zip([d[0] for d in cur.description], cur.fetchone()))
    except duckdb.Error:
        return {}


def verify(db: Path) -> dict[str, Any]:
    """The seal, or Unproven. A changed cell, a stale table or a missing check all end here, before anyone is served."""
    with duckdb.connect(str(db), read_only=True) as con:
        s = read(con)
        if not s:
            raise Unproven(f"{db.name} has never been checked. Run: python -m people_mcp.analytics.build_db --offline")
        if set(STAMP) - set(s):
            raise Unproven(f"{db.name} was checked by an older version of these checks. Run: python -m people_mcp.analytics.build_db --offline")
        if not s["passed"]:
            faults = json.loads(s["faults"])
            raise Unproven(f"{db.name} failed its check: {faults[0] if faults else 'no cells were counted'}")
        if s["made_up"] and os.environ.get("PEOPLE_ANALYTICS_MADE_UP") != "1":
            raise Unproven(f"{db.name} is built from made-up people. It is for the tests, and no reader should see it.")
        if fingerprint(con) != s["fingerprint"]:
            raise Unproven(f"{db.name} is not the database that was checked. Something in it changed afterwards.")
    return {"checked_at": s["checked_at"], "cells": s["cells"], "mismatches": 0, "source_files": len(json.loads(s["files"])), "not_covered": len(json.loads(s["uncovered"])), "fingerprint": s["fingerprint"]}
