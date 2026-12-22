"""Governed SQL cannot reveal one person or a group under five, however the query names its columns.

Runs on a small synthetic table, so CI covers it without the OPM warehouse.
"""
from __future__ import annotations

import duckdb
import pytest

from people_mcp.analytics import governance
from people_mcp.analytics.governance import AnalyticsAccessDenied, execute_controlled_sql, get_role

ENTERPRISE = get_role("enterprise_analyst")
SECRET_PAY = 253100  # the only person in series 0001


@pytest.fixture()
def con():
    db = duckdb.connect()
    db.execute("""
        CREATE TABLE employment_latest (
            department_code VARCHAR, sub_agency_code VARCHAR, sub_agency VARCHAR, series VARCHAR, duty_state VARCHAR,
            annual_pay INTEGER, service_years DOUBLE, cnt INTEGER)
    """)
    people = [("CM", "CM63", "CENSUS", "0001", "DC", SECRET_PAY, 40.5, 1)]
    people += [("CM", "CM63", "CENSUS", "0003", "MD", 60000 + i, 5.0, 1) for i in range(3)]
    people += [("CM", "CM63", "CENSUS", "0009", "MD", 70000 + i, 9.0, 1) for i in range(9)]
    people += [("CM", "CM54", "NOAA", "0020", "CO", 80000 + i, 12.0, 1) for i in range(20)]
    people += [("CM", "CM54", "NOAA", "0030", "CO", 95000 if i == 0 else None, 12.0, 1) for i in range(30)]
    db.executemany("INSERT INTO employment_latest VALUES (?,?,?,?,?,?,?,?)", people)
    db.execute("CREATE TABLE occupation_enrichment AS SELECT DISTINCT series, 0.5 AS exposure FROM employment_latest")
    db.execute("CREATE TABLE occupation_ai_tasks AS SELECT series, t AS task FROM occupation_enrichment, range(10) r(t)")
    yield db
    db.close()


def run(con, tmp_path, sql, role=ENTERPRISE):
    return execute_controlled_sql(con, role, sql, audit_path=tmp_path / "audit.jsonl")


@pytest.mark.parametrize("sql", [
    # a constant, a window or a whole-table count posing as the group size
    "SELECT series, annual_pay, (SELECT SUM(cnt) FROM v_emp_active)::BIGINT AS headcount FROM v_emp_active",
    "SELECT series, annual_pay, SUM(cnt) OVER ()::BIGINT AS headcount FROM v_emp_active",
    "SELECT *, 100::BIGINT AS headcount, (SELECT SUM(cnt) FROM v_emp_active) AS n FROM v_emp_active",
    "SELECT COLUMNS('annual.*'), SUM(cnt)::BIGINT AS headcount FROM v_emp_active GROUP BY ALL",
    # aggregates that return one person's value
    "SELECT sub_agency, SUM(cnt)::BIGINT AS headcount, MAX(annual_pay) AS top FROM v_emp_active GROUP BY 1",
    "SELECT sub_agency, SUM(cnt)::BIGINT AS headcount, STRING_AGG(annual_pay::VARCHAR, '|') AS p FROM v_emp_active GROUP BY 1",
    "SELECT sub_agency, SUM(cnt)::BIGINT AS headcount, QUANTILE_CONT(annual_pay, 1.0) AS p FROM v_emp_active GROUP BY 1",
    # arithmetic that singles one person out inside a large group
    "SELECT sub_agency, SUM(cnt)::BIGINT AS headcount, SUM(annual_pay * (service_years > 40)::INT) AS p FROM v_emp_active GROUP BY 1",
    "SELECT sub_agency, SUM(cnt)::BIGINT AS headcount, WEIGHTED_AVG(annual_pay, CASE WHEN service_years > 40 THEN 1 ELSE 0 END) AS p FROM v_emp_active GROUP BY 1",
    # the whole row as one text label
    "SELECT e::VARCHAR AS who, SUM(cnt)::BIGINT AS headcount FROM v_emp_active e GROUP BY 1",
    "SELECT (SELECT e::VARCHAR FROM v_ai_tasks LIMIT 1) AS who, SUM(cnt)::BIGINT AS headcount FROM v_emp_active e GROUP BY ALL",
    "SELECT __row, SUM(cnt)::BIGINT AS headcount FROM v_emp_active GROUP BY 1",
    # row existence as an answer
    "SELECT series FROM v_emp_active WHERE annual_pay > 200000",
    "SELECT DISTINCT sub_agency FROM v_emp_active WHERE annual_pay > 200000",
    # one person repeated by a join
    "SELECT a.series, SUM(a.cnt)::BIGINT AS headcount FROM v_emp_active a JOIN v_emp_active b ON true GROUP BY 1",
    # an error message quoting the cell
    "SELECT SUM(cnt)::BIGINT AS headcount FROM v_emp_active WHERE (annual_pay::VARCHAR || 'x')::INT > 0",
])
def test_query_shapes_that_expose_one_person_are_refused(con, tmp_path, sql):
    with pytest.raises((ValueError, AnalyticsAccessDenied)) as refused:
        run(con, tmp_path, sql)
    assert str(SECRET_PAY) not in str(refused.value)


@pytest.mark.parametrize("measure", [
    "SUM(cnt)::BIGINT AS grade",                          # an alias the old check skipped
    "SUM(cnt)::VARCHAR AS n, 100::BIGINT AS headcount",   # a constant beside the real count
    "(SUM(cnt) + 1000)::BIGINT AS headcount",             # an offset above the threshold
    "SUM(cnt)::DOUBLE AS x, 7::BIGINT AS headcount",
])
def test_small_groups_are_blank_whatever_the_count_is_called(con, tmp_path, measure):
    result = run(con, tmp_path, f"SELECT series, {measure}, AVG(annual_pay) AS pay FROM v_emp_active GROUP BY 1 ORDER BY 1")
    small = [r for r in result["rows"] if r["series"] in ("0001", "0003")]
    assert len(small) == 2 and all(r["suppressed"] for r in small)
    for row in small:
        assert not {k: v for k, v in row.items() if k not in ("series", "suppressed") and v is not None and str(v) != "100"}
    # A lone small group takes the next smallest with it, also when the count is returned as text.
    pair = run(con, tmp_path, f"SELECT series, {measure} FROM v_emp_active WHERE series IN ('0001', '0009', '0020') GROUP BY 1 ORDER BY 1")
    assert [bool(r.get("suppressed")) for r in pair["rows"]] == [True, True, False]
    assert not [v for r in pair["rows"][:2] for k, v in r.items() if k not in ("series", "suppressed") and v is not None and str(v) != "100"]
    assert not any(key.startswith("__") for row in result["rows"] for key in row)


def test_one_reported_salary_in_a_large_group_is_blank(con, tmp_path):
    rows = run(con, tmp_path, """
        SELECT series, SUM(cnt)::BIGINT AS headcount, AVG(annual_pay) AS pay
        FROM v_emp_active WHERE sub_agency_code = 'CM54' GROUP BY 1 ORDER BY 1
    """)["rows"]
    assert 95000 not in [r["pay"] for r in rows]


@pytest.mark.parametrize("measure", [
    "AVG(annual_pay) FILTER (WHERE service_years > 40)",
    "AVG(CASE WHEN service_years > 40 THEN annual_pay END)",
    "SUM(CASE WHEN service_years > 40 THEN annual_pay * cnt ELSE 0 END)",
])
def test_condition_inside_a_large_group_cannot_isolate_one_person(con, tmp_path, measure):
    row, = run(con, tmp_path, f"""
        SELECT sub_agency, SUM(cnt)::BIGINT AS headcount, {measure} AS pay
        FROM v_emp_active WHERE sub_agency_code = 'CM63' GROUP BY 1
    """)["rows"]
    assert row["pay"] is None and row["suppressed"]


def test_having_cannot_pick_out_small_groups(con, tmp_path):
    for condition in ("SUM(cnt) = 1", "SUM(cnt) < 5", "COUNT(*) BETWEEN 1 AND 4"):
        sql = f"SELECT series, SUM(cnt)::BIGINT AS headcount FROM v_emp_active GROUP BY 1 HAVING {condition}"
        assert run(con, tmp_path, sql)["rows"] == []


@pytest.mark.parametrize("threshold", [100000, 253099, 253100, 400000])
def test_pay_threshold_gives_the_same_answer_whether_nobody_or_one_person_matches(con, tmp_path, threshold):
    grouped = f"SELECT series, SUM(cnt)::BIGINT AS headcount FROM v_emp_active WHERE annual_pay > {threshold} GROUP BY 1"
    assert run(con, tmp_path, grouped)["rows"] == []
    nested = f"""SELECT series, SUM(cnt)::BIGINT AS headcount FROM v_emp_active e
                 WHERE EXISTS (SELECT 1 FROM v_ai_tasks t WHERE e.annual_pay > {threshold}) GROUP BY 1"""
    assert run(con, tmp_path, nested)["rows"] == []
    filtered = f"""SELECT sub_agency, SUM(cnt)::BIGINT AS headcount,
                          COUNT(*) FILTER (WHERE annual_pay > {threshold})::DOUBLE AS above
                   FROM v_emp_active WHERE sub_agency_code = 'CM63' GROUP BY 1"""
    assert run(con, tmp_path, filtered)["rows"] == [
        {"sub_agency": "CENSUS", "headcount": None, "above": None, "suppressed": True}]


def test_a_small_group_described_by_many_columns_is_not_listed(con, tmp_path):
    con.execute("ALTER TABLE employment_latest ADD COLUMN grade VARCHAR DEFAULT '15'")
    con.execute("ALTER TABLE employment_latest ADD COLUMN age_bracket VARCHAR DEFAULT '60-64'")
    rows = run(con, tmp_path, """SELECT series, duty_state, grade, age_bracket, SUM(cnt)::BIGINT AS headcount
                                 FROM v_emp_active GROUP BY ALL ORDER BY 1""")["rows"]
    assert [r["series"] for r in rows] == ["0009", "0020", "0030"]


def test_share_of_total_window_over_groups_still_works(con, tmp_path):
    rows = run(con, tmp_path, """
        SELECT sub_agency_code, MAX(sub_agency) AS sub_agency, SUM(cnt)::BIGINT AS headcount,
               ROUND(100.0 * SUM(cnt) / SUM(SUM(cnt)) OVER (), 1) AS share_pct
        FROM v_emp_active GROUP BY 1 ORDER BY 3 DESC
    """)["rows"]
    assert [tuple(r.values()) for r in rows] == [("CM54", "NOAA", 50, 79.4), ("CM63", "CENSUS", 13, 20.6)]


def test_join_to_a_lookup_counts_people_not_joined_rows(con, tmp_path):
    rows = run(con, tmp_path, """
        SELECT e.series, COUNT(*)::BIGINT AS task_rows FROM v_emp_active e JOIN v_ai_tasks t USING (series)
        GROUP BY 1 ORDER BY 1
    """)["rows"]
    assert [(r["series"], r["task_rows"]) for r in rows] == [("0001", None), ("0003", None), ("0009", 90), ("0020", 200), ("0030", 300)]


def test_inner_step_blanks_small_groups_and_says_so(con, tmp_path):
    result = run(con, tmp_path, """
        WITH a AS (SELECT series, SUM(cnt) AS n, AVG(annual_pay) AS pay FROM v_emp_active GROUP BY 1)
        SELECT series, n::BIGINT AS headcount, MAX(pay) AS pay FROM a GROUP BY 1, 2 ORDER BY 1
    """)
    assert [(r["series"], r["headcount"]) for r in result["rows"]] == [
        ("0001", None), ("0003", None), ("0009", 9), ("0020", 20), ("0030", 30)]
    # With one small group and the total in the same answer, a second group is hidden too.
    with_total = run(con, tmp_path, """
        WITH a AS (SELECT series, SUM(cnt) AS n FROM v_emp_active WHERE series <> '0003' GROUP BY 1),
             t AS (SELECT SUM(cnt) AS total FROM v_emp_active WHERE series <> '0003')
        SELECT series, n::BIGINT AS headcount, total::BIGINT AS total FROM a CROSS JOIN t ORDER BY 1
    """)["rows"]
    assert [r["headcount"] for r in with_total] == [None, None, 20, 30]
    assert SECRET_PAY not in [r["pay"] for r in result["rows"]] and 95000 not in [r["pay"] for r in result["rows"]]
    assert "slightly low" in result["note"]


def test_schema_listing_is_refused(con, tmp_path):
    with pytest.raises(AnalyticsAccessDenied):
        run(con, tmp_path, "SELECT name FROM (SELECT 1 AS k FROM v_ai_tasks LIMIT 1) t, (SHOW ALL TABLES)")


def test_ordinary_group_queries_still_answer_exactly(con, tmp_path):
    result = run(con, tmp_path, """
        SELECT sub_agency, SUM(cnt)::BIGINT AS headcount, MEDIAN(annual_pay) AS median_pay,
               ROUND(SUM(annual_pay * cnt) / NULLIF(SUM(CASE WHEN annual_pay IS NOT NULL THEN cnt ELSE 0 END), 0), 1) AS avg_pay,
               ROUND(100.0 * SUM(cnt) FILTER (WHERE duty_state = 'MD') / SUM(cnt), 1) AS md_pct
        FROM v_emp_active GROUP BY 1 ORDER BY 2 DESC
    """)
    raw = con.execute("""
        SELECT sub_agency, SUM(cnt), MEDIAN(annual_pay), ROUND(AVG(annual_pay), 1),
               ROUND(100.0 * SUM(cnt) FILTER (WHERE duty_state = 'MD') / SUM(cnt), 1)
        FROM employment_latest GROUP BY 1 ORDER BY 2 DESC
    """).fetchall()
    assert [tuple(r.values()) for r in result["rows"]] == raw
    assert result["columns"] == ["sub_agency", "headcount", "median_pay", "avg_pay", "md_pct"]
    assert result["cells_suppressed"] == 0


def test_scoped_role_only_counts_its_own_people(con, tmp_path):
    rows = run(con, tmp_path, "SELECT SUM(cnt)::BIGINT AS headcount FROM v_emp_active", get_role("noaa_manager"))["rows"]
    assert rows == [{"headcount": 50}]


def test_runaway_query_is_stopped(con, tmp_path, monkeypatch):
    monkeypatch.setattr(governance, "SQL_TIMEOUT_SECONDS", 0.5)
    con.execute("CREATE OR REPLACE TABLE occupation_ai_tasks AS SELECT 'x' AS series, t AS task FROM range(100000) r(t)")
    with pytest.raises(ValueError, match="longer than"):
        run(con, tmp_path, "SELECT COUNT(*) AS n FROM v_ai_tasks a JOIN v_ai_tasks b ON a.task < b.task JOIN v_ai_tasks c ON b.task < c.task")
