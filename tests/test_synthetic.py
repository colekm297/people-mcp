"""The CI fixture is deterministic and carries no real people or pay."""
import hashlib

import duckdb

from people_mcp.synthetic import build


def _digest(path):
    con = duckdb.connect(str(path), read_only=True)
    h = hashlib.sha256()
    for table in ("employment", "separations", "accessions", "orgs"):
        for row in con.execute(f"select * from {table} order by all").fetchall():
            h.update(repr(row).encode())
    con.close()
    return h.hexdigest()


def test_synthetic_fixture_is_deterministic(tmp_path):
    a, b = tmp_path / "a.duckdb", tmp_path / "b.duckdb"
    build(a)
    build(b)
    assert _digest(a) == _digest(b)


def test_synthetic_fixture_is_labeled_synthetic(tmp_path):
    path = tmp_path / "s.duckdb"
    build(path)
    con = duckdb.connect(str(path), read_only=True)
    assert {r[0] for r in con.execute("select distinct filename from sources").fetchall()} == {"synthetic"}
    assert con.execute("select loaded_at_utc from load_info").fetchone()[0] == "synthetic"
