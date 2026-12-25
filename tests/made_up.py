"""A small made-up set of the source files, so every push can build the database and run all of its checks without OPM's.

    python tests/made_up.py FOLDER

Nobody in it is real. `made_up.json` holds only OPM's code lists and how common each code is; the people, their dates and
their moves are invented here, the same way every time. The outside files (survey, occupations, AI exposure) are stand-ins too.
The folder gets a file called MADE_UP, and a database built from it says so and won't open on a real server.
"""
from __future__ import annotations

import csv
import io
import json
import sys
import zipfile
from pathlib import Path

import duckdb

SHAPE = Path(__file__).with_name("made_up.json")
PEOPLE = 90_000
MONTHS = [f"{y}{m:02d}" for y in (2025, 2026) for m in range(1, 13) if "202508" <= f"{y}{m:02d}" <= "202609"]
LISTS = {
    "org": ("department_code", "department", "agency_code", "agency", "agency_subelement_code", "agency_subelement"),
    "job": ("occupational_series_code", "occupational_series", "occupational_group_code", "occupational_group", "stem_occupation_type", "occupational_category"),
    "grade": ("pay_plan_code", "grade", "supervisory_status_code"),
    "place": ("duty_station_state_abbreviation", "locality_pay_area", "core_based_statistical_area"),
    "age": ("age_bracket",), "degree": ("education_level_bracket",), "member": ("bargaining_unit_status",), "hours": ("work_schedule_code",), "lasting": ("appointment_type_code",), "vet": ("veteran_indicator",),
}
LEFT = {"SC": 26, "SD": 30, "SE": 3, "SH": 6, "SJ": 8, "SA": 12, "SB": 8, "SK": 4, "SL": 3}
CAME = {"AC": 48, "AD": 30, "AE": 1, "AA": 14, "AB": 7}
SAID = {"SC": "QUIT", "SD": "RETIREMENT - VOLUNTARY", "SE": "RETIREMENT - EARLY OUT", "SH": "REDUCTION IN FORCE (RIF)", "SJ": "TERMINATION OR REMOVAL", "SA": "TRANSFER OUT - INDIVIDUAL TRANSFER", "SB": "TRANSFER OUT - MASS TRANSFER",
        "SK": "DEATH", "SL": "OTHER SEPARATION", "AC": "NEW HIRE - COMPETITIVE SERVICE APPOINTMENT", "AD": "NEW HIRE - EXCEPTED SERVICE APPOINTMENT", "AE": "NEW HIRE - SENIOR EXECUTIVE SERVICE (SES) APPOINTMENT",
        "AA": "TRANSFER IN - INDIVIDUAL TRANSFER", "AB": "TRANSFER IN - MASS TRANSFER"}


def learn(raw: Path) -> None:
    """Write made_up.json from a real month: each code list and how many people hold each code, rounded, small ones left out."""
    newest = sorted(raw.glob("employment_*.parquet"))[-1]
    con, out = duckdb.connect(), {}
    for name, columns in LISTS.items():
        rows = con.execute(f"""SELECT {', '.join(columns)}, sum("count"::INT) AS n FROM read_parquet(?) WHERE department_code IN ('DOD','HS','TR','HE','AG','CM','DL','NN')
                               GROUP BY ALL ORDER BY n DESC, {', '.join(columns)}""", [str(newest)]).fetchall()
        keep = {"job": 260, "grade": 260, "place": 90}.get(name, len(rows))
        rows = rows[:keep] + ([r for r in rows[keep:] if r[0] in ("EF", "EI", "ES", "EX", "SL", "ST", "AL")][:12] if name == "grade" else [])
        out[name] = [[*r[:-1], max(5, round(r[-1], -2))] for r in rows if name != "place" or r[0]]
    SHAPE.write_text("{\n" + ",\n".join(f'"{k}": [\n' + ",\n".join(json.dumps(r, ensure_ascii=False) for r in v) + "\n]" for k, v in out.items()) + "\n}\n")


def _deal(con: duckdb.DuckDBPyConnection, name: str, columns: tuple[str, ...], rows: list[list], lowest: float = 0.0) -> None:
    """A list with each row's slice of 0 to 1, as wide as it is common."""
    whole, at = sum(r[-1] for r in rows), 0.0
    con.execute(f"CREATE TABLE {name} ({', '.join(c + ' VARCHAR' for c in columns)}, lo DOUBLE)")
    held = []
    for r in rows:
        held.append([*r[:-1], at])
        at += max(lowest, r[-1] / whole)
    con.executemany(f"INSERT INTO {name} VALUES ({', '.join('?' * (len(columns) + 1))})", [[*h[:-1], h[-1] / at] for h in held])


def people(folder: Path) -> None:
    con = duckdb.connect()
    con.execute("SET enable_progress_bar = false")
    shape = json.loads(SHAPE.read_text())
    for name, columns in LISTS.items():
        _deal(con, name, columns, shape[name], .0004 if name == "org" else 0)
    _deal(con, "gone", ("separation_category_code",), [[k, n] for k, n in LEFT.items()])
    _deal(con, "came", ("accession_category_code",), [[k, n] for k, n in CAME.items()])
    luck = lambda what: f"(hash(id, '{what}') % 1000003) / 1000003.0"  # noqa: E731
    lists = [*LISTS, "gone", "came"]
    con.execute(f"""CREATE TABLE people AS SELECT id, {', '.join(f"{luck(n)} AS u_{n}" for n in lists)}, {luck('deferred')} AS u_deferred, {luck('pathways')} AS u_pathways,
        CASE WHEN {luck('new')} < .11 THEN 1 + (hash(id, 'when in') % 13)::INT ELSE 0 END AS came_in,
        CASE WHEN {luck('leaves')} < .17 THEN 1 + (hash(id, 'when out') % 13)::INT ELSE 99 END AS went,
        (50000 + 1000 * (hash(id, 'pay') % 140))::INT::VARCHAR AS pay, (hash(id, 'began') % 12400)::INT AS days FROM range({PEOPLE}) t(id)""")
    con.execute("UPDATE people SET went = 99 WHERE went <= came_in")
    joins = " ".join(f"ASOF JOIN {n} ON p.u_{n} >= {n}.lo" for n in lists)
    con.execute(f"""CREATE TABLE everyone AS SELECT p.*, {', '.join(f'{n}.* EXCLUDE (lo)' for n in lists)},
        strftime(CASE WHEN came_in > 0 THEN DATE '2025-08-03' + INTERVAL (came_in) MONTH ELSE DATE '2025-07-30' - INTERVAL (days) DAY END, '%Y-%m-%d') AS service_computation_date_leave FROM people p {joins}""")
    said = lambda c: f"CASE {c} " + " ".join(f"WHEN '{k}' THEN '{v}'" for k, v in SAID.items()) + " END"  # noqa: E731
    held = ", ".join(c for columns in LISTS.values() for c in columns)
    # Defense's exits and hires come without a place or a pay figure, as in the real files.
    hidden = "REPLACE (CASE WHEN department_code = 'DOD' THEN 'REDACTED' ELSE duty_station_state_abbreviation END AS duty_station_state_abbreviation, CASE WHEN department_code = 'DOD' THEN 'REDACTED' ELSE locality_pay_area END AS locality_pay_area)"
    for i, month in enumerate(MONTHS):
        shared = f"{held}, service_computation_date_leave, CASE WHEN department_code = 'DOD' THEN 'REDACTED' ELSE pay END AS annualized_adjusted_basic_pay, '1' AS \"count\""
        con.execute(f"COPY (SELECT {shared}, '{month}' AS snapshot_yyyymm FROM everyone WHERE came_in <= {i} AND went > {i}) TO '{folder / f'employment_{month}_1.parquet'}'")
        if i:
            con.execute(f"""COPY (SELECT * {hidden} FROM (SELECT {shared}, '{month}' AS personnel_action_effective_date_yyyymm, separation_category_code, {said('separation_category_code')} AS separation_category,
                CASE WHEN separation_category_code IN ('SC', 'SD', 'SE') AND u_deferred < .5 THEN 'Y' ELSE 'N' END AS drp_indicator FROM everyone WHERE went = {i})) TO '{folder / f'separations_{month}_1.parquet'}'""")
            con.execute(f"""COPY (SELECT * {hidden} FROM (SELECT {shared}, '{month}' AS personnel_action_effective_date_yyyymm, accession_category_code, {said('accession_category_code')} AS accession_category,
                CASE WHEN u_pathways < .03 THEN 'INTERN' WHEN u_pathways < .06 THEN 'STUDENT TRAINEE' END AS pathways_group FROM everyone WHERE came_in = {i})) TO '{folder / f'accessions_{month}_1.parquet'}'""")


def others(folder: Path) -> None:
    """The survey, the occupation lists and the AI files: the right columns with invented values."""
    from people_mcp.analytics.taxonomy import DEPARTMENT_TO_FEVS_AGENCIES, OPM_SUBAGENCY_TO_FEVS_LEVEL1
    folder.mkdir(exist_ok=True)
    con = duckdb.connect()
    offices = [(level[:2], level) for level in sorted(set(OPM_SUBAGENCY_TO_FEVS_LEVEL1.values()))] + [(a, f"{a}ZZ") for group in DEPARTMENT_TO_FEVS_AGENCIES.values() for a in group]
    con.execute("CREATE TABLE offices (agency VARCHAR, level1 VARCHAR)")
    con.executemany("INSERT INTO offices VALUES (?, ?)", offices)
    pick = lambda what, letters: f"substr('{letters}', 1 + (hash(level1, i, y, '{what}') % {len(letters)})::INT, 1)"  # noqa: E731
    for y, name in ((2022, "2022_OPM_FEVS_PRDF_revised.csv"), (2023, "2023_OPM_FEVS_PRDF_Redacted.csv"), (2024, "2024_OPM_FEVS_PRDF_rv20261007.csv")):
        con.execute(f"""COPY (SELECT agency, level1, 1 + (hash(level1, i, y) % 30) / 10.0 AS POSTWT, {pick('sup', 'AAAAB')} AS DSUPER, {pick('ten', 'ABC')} AS DFEDTEN, {pick('age', 'AB')} AS DAGEGRP, {pick('go', 'AAABCD')} AS DLEAVING,
            {', '.join(f"{pick(f'q{q}', '1234455')} AS Q{q}" for q in range(1, 91))} FROM offices, range(40) r(i), (SELECT {y} AS y)) TO '{folder / name}' (HEADER)""")
    socs = [(f"{major}-{1000 + 11 * i}", major) for major in (11, 13, 15, 17, 19, 23, 29, 33, 43, 47, 49, 53) for i in range(1, 5)]
    series = [r[0] for r in json.loads(SHAPE.read_text())["job"]]
    (folder / "eeoc_crosswalk.html").write_text("<table><tr><th>Series</th><th>Title</th><th></th><th></th><th>SOC</th></tr>" + "".join(
        f"<tr><td>{s}</td><td>Job {s}</td><td></td><td></td><td>{socs[int(s) % len(socs)][0]}</td></tr>" for s in series) + "</table>")
    tasks = [(soc, f"Made-up task {n} for {soc}") for soc, _ in socs for n in range(1, 4)]

    def table(head: list[str], rows: list[tuple]) -> str:
        text = io.StringIO()
        csv.writer(text).writerows([head, *rows])
        return text.getvalue()

    (folder / "aei_job_exposure_2026_12.csv").write_text(table(["occ_code", "observed_exposure"], [(soc, round((i % 11) / 14, 3)) for i, (soc, _) in enumerate(socs)]))
    (folder / "aei_task_penetration_2026_12.csv").write_text(table(["task", "penetration"], [(t, round((i % 9) / 20, 3)) for i, (_, t) in enumerate(tasks)]))
    (folder / "aei_auto_aug_by_task.csv").write_text(table(["task_name", "directive", "feedback_loop", "task_iteration", "validation", "learning"], [(t, .1 * (i % 5), .1, .2, .1, .1 * (i % 3)) for i, (_, t) in enumerate(tasks)]))
    with zipfile.ZipFile(folder / "onet_31_1_csv.zip", "w") as z:
        z.writestr("db_31_1_csv/job_zones.csv", table(["O*NET-SOC Code", "Job Zone"], [(f"{soc}.00", 1 + i % 5) for i, (soc, _) in enumerate(socs)]))
        z.writestr("db_31_1_csv/essential_skills.csv", table(["O*NET-SOC Code", "Element Name", "Scale ID", "Data Value", "Recommend Suppress"], [(f"{soc}.00", s, "IM", 2 + (i + n) % 4, "N") for i, (soc, _) in enumerate(socs) for n, s in enumerate(("Speaking", "Writing", "Mathematics"))]))
        z.writestr("db_31_1_csv/software_skills.csv", table(["O*NET-SOC Code", "Workplace Example", "Hot Technology", "In Demand"], [(f"{soc}.00", s, "Y", "N") for soc, _ in socs for s in ("Spreadsheets", "Email")]))
        z.writestr("db_31_1_csv/task_statements.csv", table(["O*NET-SOC Code", "Task"], [(f"{soc}.00", t) for soc, t in tasks]))


def main() -> None:
    folder = Path(sys.argv[1])
    folder.mkdir(parents=True, exist_ok=True)
    people(folder)
    others(folder / "external")
    (folder / "MADE_UP").write_text("Nobody in these files is real.\n")
    print(f"{PEOPLE:,} made-up people, {len(MONTHS)} months, in {folder}")


if __name__ == "__main__":
    main()
