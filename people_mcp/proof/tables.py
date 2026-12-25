"""Layer 1: every cell of every pre-counted table, counted again from the ledger. Not a sample."""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import duckdb

from . import codes, ledger

_IN = lambda values: "(" + ", ".join(f"'{v}'" for v in values) + ")"  # noqa: E731
STAFF, GONE, JOINED = "src = 1", "src = 2", "src = 3"
SENIOR = _IN(("Executive (SES / Senior Level)", "Senior (GS-14 / GS-15)"))

# What each column of the app's tables is supposed to count, said in the ledger's terms.
COLUMNS: dict[str, str] = {
    "headcount": STAFF,
    "executives_hc": f"{STAFF} AND role = 'Senior Executive'",
    "managers_hc": f"{STAFF} AND role IN ('Senior Executive', 'Manager / Supervisor')",
    "team_leads_hc": f"{STAFF} AND role = 'Team Leader'",
    "ics_hc": f"{STAFF} AND role = 'Individual Contributor'",
    "senior_band_hc": f"{STAFF} AND band IN {SENIOR}",
    "stem_hc": f"{STAFF} AND stem NOT IN {_IN(codes.NOT_STEM)}",
    "adv_degree_hc": f"{STAFF} AND degree IN {_IN(codes.ADVANCED)}",
    "retirement_risk_hc": f"{STAFF} AND (age IN {_IN(codes.OLDER)} OR service = '20+ yrs')",
    "permanent_hc": f"{STAFF} AND lasting = 'Permanent'",
    "term_hc": f"{STAFF} AND lasting = 'Term / Non-Permanent'",
    "full_time_hc": f"{STAFF} AND hours = 'Full-Time'",
    "union_eligible_hc": f"{STAFF} AND member IN {_IN(codes.COULD_JOIN)}",
    "union_covered_hc": f"{STAFF} AND member IN {_IN(codes.IN_UNION)}",
    "hires_total": JOINED,
    "hires_competitive": f"{JOINED} AND how = 'competitive'",
    "hires_excepted": f"{JOINED} AND how = 'excepted'",
    "hires_executive": f"{JOINED} AND how = 'executive'",
    "hires_transfer_in": f"{JOINED} AND how = 'transferred'",
    "hires_pathways": f"{JOINED} AND flag",
    "seps_total": GONE,
    "seps_core_vol_quit": f"{GONE} AND NOT flag AND how = 'quit'",
    "seps_drp": f"{GONE} AND flag",
    "seps_drp_quit": f"{GONE} AND flag AND how = 'quit'",
    "seps_drp_retire": f"{GONE} AND flag AND how = 'retired'",
    "seps_core_retirement": f"{GONE} AND NOT flag AND how = 'retired'",
    "seps_involuntary_rif": f"{GONE} AND NOT flag AND how IN ('laid off', 'let go')",
    "seps_transfer_out": f"{GONE} AND NOT flag AND how = 'transferred'",
    "seps_other": f"{GONE} AND NOT flag AND how = 'other'",
    "seps_stem": f"{GONE} AND stem NOT IN {_IN(codes.NOT_STEM)}",
    "seps_senior_band": f"{GONE} AND band IN {SENIOR}",
    # the same counts under the names two other tables give them
    "hc_start": f"{STAFF} AND p = '{ledger.MONTHS[0]}'", "hc_end": f"{STAFF} AND p = '{ledger.MONTHS[-1]}'",
    "hires_13m": JOINED, "seps_13m": GONE, "drp_13m": f"{GONE} AND flag", "core_quits_13m": f"{GONE} AND NOT flag AND how = 'quit'",
}
DIMS = {"period": "p", "department_code": "d", "agency_code": "a", "sub_agency_code": "o", "major_function": "work", "occupational_series_code": "s", "seniority_tier": "band",
        "supervisory_tier": "role", "tenure_band": "service", "stem_occupation_type": "stem", "education_level_bracket": "degree", "age_bracket": "age", "work_schedule_group": "hours",
        "appointment_stability": "lasting", "occupational_category": "category", "duty_state": "state", "locality_pay_area": "place", "bargaining_unit_status": "member"}
ORG = ("department_code", "agency_code", "sub_agency_code")
PERSON = ("major_function", "occupational_series_code", "seniority_tier", "supervisory_tier", "tenure_band", "stem_occupation_type", "education_level_bracket", "age_bracket",
          "work_schedule_group", "appointment_stability", "occupational_category", "duty_state", "locality_pay_area")
# Columns that rest on pay, the survey or the skills data. The second count doesn't cover them yet, and the stamp says so.
LATER = ("pay", "tenure_sum", "tenure_n", "avg_tenure", "job_zone", "ai_", "auto_share", "aug_share", "high_ai", "avg_ai", "avg_auto", "avg_aug", "match_precision", "soc_code", "essential", "software", "automation", "augmentation")


@dataclass
class Report:
    cells: int = 0
    tables: dict[str, int] = field(default_factory=dict)
    faults: list[str] = field(default_factory=list)
    uncovered: list[str] = field(default_factory=list)
    seconds: float = 0.0
    files: list[dict[str, Any]] = field(default_factory=list)
    made_up: bool = False

    @property
    def passed(self) -> bool:
        return not self.faults and self.cells > 0


def shown(n: Any) -> str:
    """A count as it may appear in a log. Small groups stay hidden here too."""
    return "nothing" if n is None else f"under {codes.HIDE_UNDER}" if isinstance(n, int) and 0 < n < codes.HIDE_UNDER else f"{n:,}" if isinstance(n, (int, float)) else str(n)


def _everyone(columns: list[str]) -> str:
    """The three ledgers as one list of people. src says which one each came from."""
    keep = ", ".join(dict.fromkeys(["p", "d", "a", "o", "work", "s", "band", "role", "service", "stem", "degree", "age", "hours", "lasting", "category", "state", "place", *columns]))
    return (f"(SELECT 1 AS src, {keep}, member, NULL AS how, false AS flag, n FROM proof.staff UNION ALL SELECT 2, {keep}, NULL, how, deferred, n FROM proof.gone "
            f"UNION ALL SELECT 3, {keep}, NULL, how, pathways, n FROM proof.joined)")


def _compare(con: duckdb.DuckDBPyConnection, report: Report, table: str, keys: dict[str, str], only: str = "", measures: dict[str, str] | None = None, name: str = "", theirs: str = "") -> None:
    """Every cell of one table. `keys` maps each of its key columns to the ledger's expression for it."""
    held = [r[0] for r in con.execute(f"DESCRIBE {theirs or table}").fetchall()]
    wanted = measures or {c: COLUMNS[c] for c in held if c in COLUMNS}
    name = name or table
    mine = (f"SELECT {', '.join(f'{expr} AS {k}' for k, expr in keys.items())}, " + ", ".join(f"coalesce(sum(n) FILTER ({w}), 0)::BIGINT AS {c}" for c, w in wanted.items())
            + f" FROM {_everyone([])} WHERE {only or 'true'} GROUP BY ALL")
    on = " AND ".join(f"t.{k} IS NOT DISTINCT FROM m.{k}" for k in keys)
    con.execute(f"CREATE OR REPLACE TEMP TABLE mine AS {mine}")
    con.execute(f"CREATE OR REPLACE TEMP TABLE theirs AS SELECT {', '.join(keys)}, {', '.join(wanted)} FROM {theirs or table}")
    rows, distinct = con.execute(f"SELECT (SELECT count(*) FROM theirs), (SELECT count(*) FROM (SELECT DISTINCT {', '.join(keys)} FROM theirs))").fetchone()
    if rows != distinct:
        report.faults.append(f"{name}: {rows - distinct:,} rows are there twice")
    wrong = " OR ".join(f"coalesce(t.{c}, 0) <> coalesce(m.{c}, 0)" for c in wanted)
    bad = con.execute(f"SELECT {', '.join(f'coalesce(t.{k}, m.{k})' for k in keys)}, {', '.join(f't.{c}, m.{c}' for c in wanted)} FROM theirs t FULL JOIN mine m ON {on} WHERE {wrong} LIMIT 4000").fetchall()
    names, k = list(wanted), len(keys)
    per: dict[str, list[str]] = {}
    for r in bad:
        for i, c in enumerate(names):
            a, b = r[k + 2 * i] or 0, r[k + 2 * i + 1] or 0
            if a != b:
                per.setdefault(c, []).append(f"{' / '.join(str(x) for x in r[:k])}: table {shown(a)}, files {shown(b)}")
    for c, hits in per.items():
        report.faults.append(f"{name}.{c}: {len(hits)}{'+' if len(bad) == 4000 else ''} cells wrong, such as {hits[0]}")
    report.cells += rows * len(wanted)
    report.tables[name] = rows * len(wanted)
    if not theirs:
        report.uncovered += [f"{table}.{c}" for c in held if c not in wanted and c not in keys and c not in ("department", "agency", "sub_agency", "occupational_series") and any(w in c for w in LATER)]


def cells(con: duckdb.DuckDBPyConnection, report: Report) -> None:
    key = lambda *extra: {c: DIMS[c] for c in ("period", *ORG, *extra)}  # noqa: E731
    _compare(con, report, "cube_monthly_org", key())
    _compare(con, report, "cube_monthly_org_function", key("major_function"))
    held = [r[0] for r in con.execute("SELECT DISTINCT cut_type FROM cube_monthly_cuts ORDER BY 1").fetchall()]
    for cut in held:
        if cut not in DIMS:
            report.uncovered.append(f"cube_monthly_cuts, {cut}")
            continue
        _compare(con, report, "cube_monthly_cuts", {**key(), "cut_value": f"coalesce({DIMS[cut]}, 'Unspecified')"}, name=f"cube_monthly_cuts, {cut}",
                 theirs=f"(SELECT * FROM cube_monthly_cuts WHERE cut_type = '{cut}')")
    dims = [r[0] for r in con.execute("DESCRIBE cube_snapshot_cuts").fetchall() if r[0] in DIMS]
    ends = _IN((ledger.MONTHS[0], ledger.MONTHS[-1]))
    _compare(con, report, "cube_snapshot_cuts", {c: DIMS[c] for c in dims}, only=f"{STAFF} AND p IN {ends}")
    org = {c: DIMS[c] for c in ORG}
    _compare(con, report, "cube_geo_locality", {**org, "duty_state": "state", "locality_pay_area": "place"}, only=f"NOT ({STAFF}) OR p = '{ledger.MONTHS[-1]}'")
    _compare(con, report, "cube_subfunction_skills", {**org, "major_function": "work", "occupational_series_code": "s"}, only=f"NOT ({STAFF}) OR p IN {ends}")
    # The person-level tables the AI's own SQL reads, compared on every trait at once.
    person = {c: DIMS[c] for c in (*ORG, *PERSON)}
    for table, only in (("employment_latest", f"{STAFF} AND p = '{ledger.MONTHS[-1]}'"), ("employment_start", f"{STAFF} AND p = '{ledger.MONTHS[0]}'")):
        keys = {"period": "p", **person, "bargaining_unit_status": "member", "retirement_risk": f"(age IN {_IN(codes.OLDER)} OR service = '20+ yrs')"}
        _compare(con, report, table, keys, only=only, measures={"n": "true"}, theirs=f"(SELECT {', '.join(keys)}, sum(cnt) AS n FROM {table} GROUP BY ALL)", name=table)
    left = {"separation_bucket": "CASE WHEN flag THEN 'Deferred Resignation (DRP)' WHEN how = 'quit' THEN 'Core Voluntary Quit' WHEN how = 'retired' THEN 'Core Retirement' WHEN how IN ('laid off', 'let go') THEN 'Involuntary / RIF' WHEN how = 'transferred' THEN 'Transfer Out' ELSE 'Other Separation' END",
            "laid_off": "how = 'laid off'"}
    _compare(con, report, "separations", {"period": "p", **person, **left}, only=GONE, measures={"n": "true"}, name="separations",
             theirs=f"(SELECT period, {', '.join(person)}, separation_bucket, separation_category_code = 'SH' AS laid_off, sum(cnt) AS n FROM separations GROUP BY ALL)")
    came = {"accession_bucket": "CASE how WHEN 'competitive' THEN 'Competitive New Hire' WHEN 'excepted' THEN 'Excepted New Hire' WHEN 'executive' THEN 'Senior Executive Hire' WHEN 'transferred' THEN 'Transfer In' END", "pathways": "flag"}
    _compare(con, report, "accessions", {"period": "p", **person, **came}, only=JOINED, measures={"n": "true"}, name="accessions",
             theirs=f"(SELECT period, {', '.join(person)}, accession_bucket, pathways_group IS NOT NULL AS pathways, sum(cnt) AS n FROM accessions GROUP BY ALL)")


def copied(con: duckdb.DuckDBPyConnection, report: Report) -> None:
    """The columns the app copies as they are, in the person-level tables custom SQL reads. Every value of every person, by bureau and month."""
    for table, kind in (("employment_latest", "employment"), ("employment_start", "employment"), ("separations", "separations"), ("accessions", "accessions")):
        names = [*ledger.COPIED[kind], "together"]
        only = f"WHERE p = '{ledger.MONTHS[-1 if table == 'employment_latest' else 0]}'" if kind == "employment" else ""
        rows = con.execute(f"""SELECT coalesce(t.p, m.p), coalesce(t.o, m.o), {', '.join(f't.{n} IS DISTINCT FROM m.{n}' for n in names)}
            FROM (SELECT period AS p, sub_agency_code AS o, {ledger.tallies({n: n for n in ledger.COPIED[kind]}, 'cnt')} FROM {table} GROUP BY 1, 2) t FULL JOIN (SELECT * FROM proof.copied_{kind} {only}) m ON t.p = m.p AND t.o = m.o""").fetchall()
        for i, name in enumerate(names):
            off = [r for r in rows if r[2 + i]]
            if off and (name != "together" or not any(r[2 + j] for r in rows for j in range(len(names) - 1))):
                report.faults.append(f"{table}.{name}: not what OPM's file says, for {len(off)} bureaus and months, such as {off[0][1]} in {off[0][0]}")
        report.cells += len(rows) * len(names)
        report.tables[f"{table}, copied columns"] = len(rows) * len(names)


def sums(con: duckdb.DuckDBPyConnection, report: Report) -> None:
    """The app's tables against themselves: parts that have to add up, months that have to be there, names that have to fit."""
    say = report.faults.append
    parts = "seps_core_vol_quit + seps_drp + seps_core_retirement + seps_involuntary_rif + seps_transfer_out"
    for table, rest in (("cube_monthly_org", parts + " + seps_other"),):
        if n := con.execute(f"SELECT count(*) FROM {table} WHERE seps_total <> {rest}").fetchone()[0]:
            say(f"{table}: exit types don't add up to exits in {n} rows")
        if n := con.execute(f"SELECT count(*) FROM {table} WHERE hires_total <> hires_competitive + hires_excepted + hires_executive + hires_transfer_in").fetchone()[0]:
            say(f"{table}: kinds of hire don't add up to hires in {n} rows")
        if n := con.execute(f"SELECT count(*) FROM {table} WHERE headcount <> managers_hc + team_leads_hc + ics_hc").fetchone()[0]:
            say(f"{table}: managers, leads and staff don't add up to headcount in {n} rows")
        if n := con.execute(f"SELECT count(*) FROM {table} WHERE managers_hc > 0 AND span_of_control IS DISTINCT FROM round(ics_hc::DOUBLE / managers_hc, 2)").fetchone()[0]:
            say(f"{table}: staff per manager is wrong in {n} rows")
    whole = "SELECT period, sub_agency_code, sum(headcount), sum(hires_total), sum(seps_total) FROM {} GROUP BY 1, 2 HAVING sum(headcount) + sum(hires_total) + sum(seps_total) > 0"
    cuts = [r[0] for r in con.execute("SELECT DISTINCT cut_type FROM cube_monthly_cuts").fetchall()]
    for other in ("cube_monthly_org_function", *(f"(SELECT * FROM cube_monthly_cuts WHERE cut_type = '{c}')" for c in cuts)):
        if n := con.execute(f"SELECT count(*) FROM ((({whole.format('cube_monthly_org')}) EXCEPT ({whole.format(other)})) UNION ALL (({whole.format(other)}) EXCEPT ({whole.format('cube_monthly_org')})))").fetchone()[0]:
            say(f"{other}: doesn't add up to its bureau in {n} places")
    for table, months in (("cube_monthly_org", ledger.MONTHS), ("cube_monthly_org_function", ledger.MONTHS), ("cube_monthly_cuts", ledger.MONTHS), ("separations", ledger.MONTHS[1:]), ("accessions", ledger.MONTHS[1:]),
                          ("employment_latest", ledger.MONTHS[-1:]), ("employment_start", ledger.MONTHS[:1])):
        got = tuple(r[0] for r in con.execute(f"SELECT DISTINCT period FROM {table} ORDER BY 1").fetchall())
        if got != tuple(months):
            say(f"{table}: has months {got[0] if got else 'none'} to {got[-1] if got else 'none'} ({len(got)}), not the {len(months)} it should")
    for table in ("cube_monthly_org", "cube_monthly_org_function", "cube_geo_locality", "cube_subfunction_skills", "orgs", "employment_latest", "employment_start", "separations", "accessions"):
        for kind, code, name in (("d", "department_code", "department"), ("a", "agency_code", "agency"), ("o", "sub_agency_code", "sub_agency")):
            odd = con.execute(f"SELECT {code}, {name} FROM (SELECT DISTINCT {code}, {name} FROM {table}) t LEFT JOIN proof.labels l ON l.kind = '{kind}' AND l.code = t.{code} AND l.name = t.{name} WHERE l.code IS NULL LIMIT 3").fetchall()
            if odd:
                say(f"{table}: {odd[0][0]} is called {odd[0][1]!r}, which OPM never calls it")
    # The app looks names up here. A bureau that isn't listed can't be found, and a question about it gets everyone's number.
    # The few that closed during the year aren't listed. The check on each question knows them by name.
    lost = con.execute("SELECT count(*), min(o_name) FROM proof.names n LEFT JOIN orgs t ON t.sub_agency_code = n.o AND t.department_code = n.d AND t.agency_code = n.a "
                       f"WHERE t.sub_agency_code IS NULL AND n.o IN (SELECT o FROM proof.staff WHERE p = '{ledger.MONTHS[-1]}')").fetchone()
    extra = con.execute("SELECT count(*) FROM orgs t LEFT JOIN proof.names n ON t.sub_agency_code = n.o WHERE n.o IS NULL").fetchone()[0]
    if lost[0] or extra:
        say(f"orgs: {lost[0]} bureaus are missing from the directory, such as {lost[1]}, and {extra} are in it that OPM doesn't have")
    have = {r[0] for r in con.execute("SELECT DISTINCT department_code FROM cube_monthly_org").fetchall()}
    if have != set(codes.AGENCIES):
        say(f"agencies: the tables hold {sorted(have)}, not {sorted(codes.AGENCIES)}")
    info = dict(zip([d[0] for d in con.execute("SELECT * FROM analytics_build_info").description], con.execute("SELECT * FROM analytics_build_info").fetchone()))
    truth = dict(zip(("employees_start", "employees_latest", "accessions_13m", "separations_13m"), con.execute(
        f"SELECT (SELECT sum(n) FROM proof.staff WHERE p = '{ledger.MONTHS[0]}'), (SELECT sum(n) FROM proof.staff WHERE p = '{ledger.MONTHS[-1]}'), (SELECT sum(n) FROM proof.joined), (SELECT sum(n) FROM proof.gone)").fetchone()))
    for k, v in truth.items():
        if info.get(k) != v:
            say(f"analytics_build_info.{k}: says {shown(info.get(k))}, files say {shown(v)}")


LEAPS = ((0.12, 1_500), (0.30, 400))  # a group that moves this much in a month, by this many people, has to have a reason on file
_SPLITS = ("work", "band", "role", "service", "stem", "degree", "age", "hours", "lasting", "category", "member")


def leaps(con: duckdb.DuckDBPyConnection) -> list[dict[str, Any]]:
    """Every group whose headcount moves more in a month than people normally do. A miscoded column shows up here first."""
    out = []
    for split in ("''", *_SPLITS):
        rows = con.execute(f"""WITH m AS (SELECT p, d, {split} AS v, sum(n) AS n FROM proof.staff GROUP BY ALL),
            all_m AS (SELECT p, 'ALL' AS d, v, sum(n) AS n FROM m GROUP BY ALL UNION ALL SELECT * FROM m),
            grid AS (SELECT k.d, k.v, p.p, coalesce(a.n, 0) AS n FROM (SELECT DISTINCT d, v FROM all_m) k CROSS JOIN (SELECT DISTINCT p FROM m) p LEFT JOIN all_m a ON a.d = k.d AND a.v IS NOT DISTINCT FROM k.v AND a.p = p.p),
            s AS (SELECT *, lag(n) OVER (PARTITION BY d, v ORDER BY p) AS was FROM grid)
            SELECT p, d, v, was, n FROM s WHERE {" OR ".join(f"abs(n - was) >= {many} AND abs(n - was) > {share} * greatest(was, 1)" for share, many in LEAPS)} ORDER BY p, d, v""").fetchall()
        out += [{"month": p, "agency": d, "split": "" if split == "''" else split, "group": v, "was": int(was), "now": int(n)} for p, d, v, was, n in rows]
    return out


def jumps(con: duckdb.DuckDBPyConnection, report: Report) -> None:
    reasons = json.loads(Path(__file__).with_name("reasons.json").read_text())
    for j in leaps(con):
        moved = abs(j["now"] - j["was"]) / max(j["was"], 1)
        for r in reasons:
            if moved <= r["up_to"] and r["month"] == j["month"] and j["agency"] in r["agencies"] and (r["split"] == "*" or j["split"] in r["split"]) and (r.get("groups") is None or j["group"] in r["groups"]):
                break
        else:
            report.faults.append(f"{j['split'] or 'headcount'} {j['group'] or ''} at {j['agency']} went from {j['was']:,} to {j['now']:,} in {j['month']}, and nobody has written down why")


def published(con: duckdb.DuckDBPyConnection, report: Report) -> None:
    """The definitions. Two counts can agree and both be wrong, so the totals are held against the ones OPM prints itself."""
    book = json.loads(Path(__file__).with_name("published.json").read_text())
    for table in book["tables"]:
        for code, want in table["counts"].items():
            got = con.execute(f"SELECT coalesce(sum({table['column']}), 0) FROM {table['from']} WHERE department_code = ? AND {table['where']}", [code]).fetchone()[0] if code != "ALL" else \
                con.execute(f"SELECT coalesce(sum({table['column']}), 0) FROM {table['from']} WHERE {table['where']}").fetchone()[0]
            slack = max(table["within"] * want, table.get("within_people", 0))
            if abs(int(got) - want) > slack:
                report.faults.append(f"{table['name']} at {code}: the app has {shown(int(got))}, OPM's own page says {want:,}")
            report.cells += 1


def check(con: duckdb.DuckDBPyConnection, raw: Path) -> Report:
    """All of layer 1 on an open, writable database. Fills in the ledger as it goes."""
    started, report = time.monotonic(), Report(made_up=ledger.made_up(raw))
    try:
        report.files = ledger.build(con, raw)
        for step in (cells, copied, sums, jumps, *(() if report.made_up else (published,))):
            step(con, report)
    except (ledger.Bad, duckdb.Error) as exc:
        report.faults.append(f"{type(exc).__name__}: {str(exc)[:600]}")
    report.seconds = round(time.monotonic() - started, 1)
    return report
