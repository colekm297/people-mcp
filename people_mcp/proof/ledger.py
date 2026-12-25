"""One row per small group of alike people, for every month, straight from OPM's raw files.

This is the second count's own source. It lives in the same database file as the app's tables, in a schema of its own that
the app's queries can't reach, and it is built here and nowhere else.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import duckdb

from . import codes

NAME = re.compile(r"^(employment|separations|accessions)_(\d{6})_(\d+)\.parquet$")
KINDS = ("employment", "separations", "accessions")
MONTHS = tuple(f"{y}{m:02d}" for y in (2025, 2026) for m in range(1, 13) if "202508" <= f"{y}{m:02d}" <= "202609")


class Bad(Exception):
    """Something about the source files themselves is wrong, so nothing built from them can be trusted."""


def files(raw: Path) -> dict[str, dict[str, Path]]:
    """The newest version of each month's file."""
    found: dict[str, dict[str, tuple[int, Path]]] = {k: {} for k in KINDS}
    for path in sorted(raw.glob("*.parquet")):
        if m := NAME.match(path.name):
            kind, month, version = m[1], m[2], int(m[3])
            if version >= found[kind].get(month, (0, path))[0]:
                found[kind][month] = (version, path)
    return {k: {m: p for m, (_, p) in sorted(v.items()) if m in (MONTHS if k == "employment" else MONTHS[1:])} for k, v in found.items()}


def made_up(raw: Path) -> bool:
    """Whether these are the invented files the tests use (`tests/made_up.py`), which OPM's own totals say nothing about."""
    return (raw / "MADE_UP").exists()


def seen_before(raw: Path) -> dict[str, Any]:
    """Each file as it was when first read. A made-up set has no past, so it is compared with itself."""
    if not made_up(raw):
        return json.loads(Path(__file__).with_name("files.json").read_text())
    with duckdb.connect() as con:
        return {f["file"]: f for f in intake(con, raw)}


def sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(1 << 22):
            h.update(block)
    return h.hexdigest()


def intake(con: duckdb.DuckDBPyConnection, raw: Path, seen: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Look at each file before counting it: is every month there once, is it the month it says, has it changed since last time?"""
    out, chosen, trouble = [], files(raw), []
    for kind, months in chosen.items():
        missing = [m for m in (MONTHS if kind == "employment" else MONTHS[1:]) if m not in months]
        if missing:
            trouble.append(f"{kind}: no file for {', '.join(missing)}")
        when = "snapshot_yyyymm" if kind == "employment" else "personnel_action_effective_date_yyyymm"
        for month, path in months.items():
            rows, people, first, last, own = con.execute(
                f'SELECT count(*), sum("count"::INT), min({when}), max({when}), sum("count"::INT) FILTER ({when} = ?) FROM read_parquet(?)', [month, str(path)]).fetchone()
            if kind == "employment" and (first, last) != (month, month):
                trouble.append(f"{path.name} holds {first} to {last}, not {month}")
            if kind != "employment" and last > month:
                trouble.append(f"{path.name} holds records dated {last}, after the month it is for")
            if kind != "employment" and (own or 0) < 0.3 * people:
                trouble.append(f"{path.name} is mostly about other months")
            out.append({"kind": kind, "month": month, "file": path.name, "sha256": sha(path), "rows": rows, "people": people})
    twice: dict[str, str] = {}
    for f in out:
        if f["sha256"] in twice:
            trouble.append(f"{f['file']} is the same file as {twice[f['sha256']]}")
        twice[f["sha256"]] = f["file"]
        if (old := (seen or {}).get(f["file"])) and old["sha256"] != f["sha256"]:
            trouble.append(f"{f['file']} has changed since it was first read ({old['people']:,} people then, {f['people']:,} now)")
    if trouble:
        raise Bad("; ".join(trouble))
    return out


def _lookup(con: duckdb.DuckDBPyConnection, name: str, source: str, columns: tuple[str, ...], answer: Callable[..., str | None]) -> None:
    """Work out each distinct set of codes once, in Python, and join on the result."""
    rows = con.execute(f"SELECT DISTINCT {', '.join(columns)} FROM {source}").fetchall()
    done = [(*r, answer(*r)) for r in rows]
    unknown = [r[:-1] for r in done if r[-1] is None]
    if unknown:
        raise Bad(f"codes nobody has explained yet, in {name}: {unknown[:6]}")
    con.execute(f"CREATE OR REPLACE TEMP TABLE {name} ({', '.join(f'k{i} VARCHAR' for i in range(len(columns)))}, v VARCHAR)")
    con.executemany(f"INSERT INTO {name} VALUES ({', '.join('?' * (len(columns) + 1))})", done)


_SHARED = """department_code AS d, agency_code AS a, agency_subelement_code AS o, trim(occupational_group_code) AS g, lpad(trim(occupational_series_code), 4, '0') AS s,
    pay_plan_code AS plan, grade, supervisory_status_code AS status, stem_occupation_type AS stem, education_level_bracket AS degree, age_bracket AS age,
    trim(work_schedule_code) AS hrs, trim(appointment_type_code) AS appt, occupational_category AS category, duty_station_state_abbreviation AS state, locality_pay_area AS place,
    service_computation_date_leave AS began, "count"::INT AS n"""
_JOINS = """LEFT JOIN w_work ON w_work.k0 IS NOT DISTINCT FROM g AND w_work.k1 IS NOT DISTINCT FROM s
    LEFT JOIN w_band ON w_band.k0 IS NOT DISTINCT FROM plan AND w_band.k1 IS NOT DISTINCT FROM grade
    LEFT JOIN w_role ON w_role.k0 IS NOT DISTINCT FROM plan AND w_role.k1 IS NOT DISTINCT FROM status
    LEFT JOIN w_hours ON w_hours.k0 IS NOT DISTINCT FROM hrs LEFT JOIN w_lasting ON w_lasting.k0 IS NOT DISTINCT FROM appt"""


def _days(month: str) -> str:
    """Days between the leave date and the last day of the month."""
    return f"date_diff('day', try_cast(began AS DATE), (strptime({month} || '01', '%Y%m%d') + INTERVAL 1 MONTH - INTERVAL 1 DAY)::DATE)"


def build(con: duckdb.DuckDBPyConnection, raw: Path, agencies: Iterable[str] = codes.AGENCIES) -> list[dict[str, Any]]:
    """Read the raw files into proof.staff, proof.gone and proof.joined. Returns what was read."""
    listing = intake(con, raw, seen_before(raw))
    chosen, where = files(raw), "department_code IN (" + ", ".join(f"'{a}'" for a in agencies) + ")"
    con.execute("DROP SCHEMA IF EXISTS proof CASCADE; CREATE SCHEMA proof")
    parts = {k: [str(p) for p in chosen[k].values()] for k in KINDS}
    con.execute(f"CREATE OR REPLACE TEMP VIEW r_staff AS SELECT snapshot_yyyymm AS p, {_SHARED}, bargaining_unit_status AS member FROM read_parquet({parts['employment']}, union_by_name=true) WHERE {where}")
    con.execute(f"CREATE OR REPLACE TEMP VIEW r_gone AS SELECT personnel_action_effective_date_yyyymm AS p, {_SHARED}, separation_category_code AS how, drp_indicator = 'Y' AS deferred FROM read_parquet({parts['separations']}, union_by_name=true) WHERE {where}")
    con.execute(f"CREATE OR REPLACE TEMP VIEW r_joined AS SELECT personnel_action_effective_date_yyyymm AS p, {_SHARED}, accession_category_code AS how, pathways_group IS NOT NULL AS pathways, pathways_group AS program FROM read_parquet({parts['accessions']}, union_by_name=true) WHERE {where}")
    con.execute("CREATE OR REPLACE TEMP TABLE r_codes AS SELECT DISTINCT g, s, plan, grade, status, hrs, appt FROM (SELECT g, s, plan, grade, status, hrs, appt FROM r_staff UNION ALL SELECT g, s, plan, grade, status, hrs, appt FROM r_gone UNION ALL SELECT g, s, plan, grade, status, hrs, appt FROM r_joined)")
    _lookup(con, "w_work", "r_codes", ("g", "s"), codes.work_of)
    _lookup(con, "w_band", "r_codes", ("plan", "grade"), codes.band_of)
    _lookup(con, "w_role", "r_codes", ("plan", "status"), codes.role_of)
    _lookup(con, "w_hours", "r_codes", ("hrs",), codes.hours_of)
    _lookup(con, "w_lasting", "r_codes", ("appt",), codes.lasting_of)
    _lookup(con, "w_how", "r_gone", ("how",), lambda c: codes.LEFT.get(c or ""))
    _lookup(con, "w_in", "r_joined", ("how",), lambda c: codes.JOINED.get(c or ""))
    kept = f"d, a, o, w_work.v AS work, s, w_band.v AS band, w_role.v AS role, {codes.service_sql(_days('p'))} AS service, stem, degree, age, w_hours.v AS hours, w_lasting.v AS lasting, category, state, place"
    con.execute(f"CREATE TABLE proof.staff AS SELECT p, {kept}, member, sum(n)::INT AS n FROM r_staff {_JOINS} GROUP BY ALL ORDER BY p, d, o")
    window = f"p BETWEEN '{MONTHS[1]}' AND '{MONTHS[-1]}'"
    con.execute(f"CREATE TABLE proof.gone AS SELECT p, {kept}, w_how.v AS how, r_gone.how AS code, deferred, sum(n)::INT AS n FROM r_gone {_JOINS} LEFT JOIN w_how ON w_how.k0 = r_gone.how WHERE {window} GROUP BY ALL ORDER BY p, d, o")
    con.execute(f"CREATE TABLE proof.joined AS SELECT p, {kept}, w_in.v AS how, r_joined.how AS code, pathways, program, sum(n)::INT AS n FROM r_joined {_JOINS} LEFT JOIN w_in ON w_in.k0 = r_joined.how WHERE {window} GROUP BY ALL ORDER BY p, d, o")
    con.execute(f"""CREATE TABLE proof.names AS SELECT o, any_value(d) AS d, any_value(a) AS a, arg_max(on_, p) AS o_name, arg_max(dn, p) AS d_name, arg_max(an, p) AS a_name FROM (
        SELECT DISTINCT snapshot_yyyymm AS p, agency_subelement_code AS o, department_code AS d, agency_code AS a, agency_subelement AS on_, department AS dn, agency AS an FROM read_parquet({parts['employment']}, union_by_name=true) WHERE {where}
        UNION ALL SELECT DISTINCT personnel_action_effective_date_yyyymm, agency_subelement_code, department_code, agency_code, agency_subelement, department, agency FROM read_parquet({parts['separations'] + parts['accessions']}, union_by_name=true) WHERE {where}) GROUP BY o""")
    con.execute(f"""CREATE TABLE proof.labels AS SELECT DISTINCT kind, code, name FROM (
        SELECT unnest(['d', 'a', 'o']) AS kind, unnest([department_code, agency_code, agency_subelement_code]) AS code, unnest([department, agency, agency_subelement]) AS name
        FROM (SELECT DISTINCT department_code, agency_code, agency_subelement_code, department, agency, agency_subelement FROM read_parquet({parts['employment'] + parts['separations'] + parts['accessions']}, union_by_name=true) WHERE {where}))""")
    con.execute(f"CREATE TABLE proof.jobs AS SELECT DISTINCT lpad(trim(occupational_series_code), 4, '0') AS s, occupational_series AS name FROM read_parquet({parts['employment'] + parts['separations'] + parts['accessions']}, union_by_name=true)")
    from .count import shorten
    shorten(con)
    _asis(con, where, parts)
    _whole(con, where, parts)
    for column, known in codes.KNOWN.items():
        for table in ("staff",) if column == "member" else ("staff", "gone", "joined"):
            odd = [r[0] for r in con.execute(f"SELECT DISTINCT {column} FROM proof.{table}").fetchall() if r[0] is not None and r[0] not in known]
            if odd:
                raise Bad(f"codes nobody has explained yet, in {column}: {odd[:6]}")
    return listing


# Columns the app copies straight across, by its name for them. Only custom SQL reads some of these, so no table total would show a change.
_COPIED = {
    "occupational_series": "occupational_series", "occupational_category": "occupational_category", "stem_occupation_type": "stem_occupation_type", "education_level_bracket": "education_level_bracket", "pay_plan_code": "pay_plan_code",
    "grade": "grade", "age_bracket": "age_bracket", "duty_state": "duty_station_state_abbreviation", "locality_pay_area": "locality_pay_area", "annual_pay": "try_cast(annualized_adjusted_basic_pay AS INTEGER)",
}
COPIED = {
    "employment": {**_COPIED, "metro_area": "core_based_statistical_area", "veteran_indicator": "veteran_indicator", "bargaining_unit_status": "bargaining_unit_status"},
    "separations": {**_COPIED, "separation_category_code": "separation_category_code", "separation_category": "separation_category", "drp_indicator": "drp_indicator"},
    "accessions": {**_COPIED, "accession_category_code": "accession_category_code", "accession_category": "accession_category", "pathways_group": "pathways_group"},
}


def tallies(columns: dict[str, str], count: str) -> str:
    """One number per column that changes if any person's value does, and one for each person's values taken together."""
    return ", ".join(f"sum(hash({expr})::HUGEINT * {count}) AS {name}" for name, expr in columns.items()) + f", sum(hash({', '.join(columns.values())})::HUGEINT * {count}) AS together"


def _asis(con: duckdb.DuckDBPyConnection, where: str, parts: dict[str, list[str]]) -> None:
    for kind, columns in COPIED.items():
        when = "snapshot_yyyymm" if kind == "employment" else "personnel_action_effective_date_yyyymm"
        months = f"IN ('{MONTHS[0]}', '{MONTHS[-1]}')" if kind == "employment" else f"BETWEEN '{MONTHS[1]}' AND '{MONTHS[-1]}'"
        con.execute(f"CREATE TABLE proof.copied_{kind} AS SELECT {when} AS p, agency_subelement_code AS o, {tallies(columns, chr(34) + 'count' + chr(34) + '::INT')} FROM read_parquet({parts[kind]}, union_by_name=true) WHERE {where} AND {when} {months} GROUP BY 1, 2")


def _whole(con: duckdb.DuckDBPyConnection, where: str, parts: dict[str, list[str]]) -> None:
    """The ledger holds everyone the files hold: nobody lost in a join, nobody counted twice."""
    for table, kind, when in (("staff", "employment", "snapshot_yyyymm"), ("gone", "separations", "personnel_action_effective_date_yyyymm"), ("joined", "accessions", "personnel_action_effective_date_yyyymm")):
        first = MONTHS[0] if kind == "employment" else MONTHS[1]
        a = con.execute(f'SELECT {when}, sum("count"::INT) FROM read_parquet({parts[kind]}, union_by_name=true) WHERE {where} AND {when} BETWEEN \'{first}\' AND \'{MONTHS[-1]}\' GROUP BY 1 ORDER BY 1').fetchall()
        b = con.execute(f"SELECT p, sum(n) FROM proof.{table} GROUP BY 1 ORDER BY 1").fetchall()
        if a != b:
            raise Bad(f"proof.{table} does not hold the same people as the {kind} files")
        empty = con.execute(f"SELECT count(*) FROM proof.{table} WHERE work IS NULL OR band IS NULL OR role IS NULL OR hours IS NULL OR lasting IS NULL").fetchone()[0]
        if empty:
            raise Bad(f"{empty} rows of proof.{table} have no group")
