PY ?= .venv/bin/python

.PHONY: setup data analytics-data web test verify proof serve fixture test-fixture

setup:
	uv venv --python 3.12 .venv
	uv pip install --python $(PY) -e ".[dev,analytics]"

data:
	$(PY) -m people_mcp.load

analytics-data:
	$(PY) -m people_mcp.analytics.build_db

web:
	$(PY) -m people_mcp.analytics.web_server --port 8814

test:
	$(PY) -m pytest -q

# Synthetic CI fixture (deterministic, no real data). Any skipped test fails the run.
fixture:
	$(PY) -m people_mcp.synthetic --out data/synthetic.duckdb

test-fixture: fixture
	PEOPLE_MCP_DB=data/synthetic.duckdb PEOPLE_MCP_REQUIRE_DB=1 $(PY) -m pytest -q -rs --ignore=tests/test_analytics_platform.py --ignore=tests/test_hires_exits_headcount.py --ignore=tests/test_proof.py

verify:
	$(PY) tools/verify_numbers.py

proof:
	$(PY) -m people_mcp.proof all

serve:
	PEOPLE_MCP_CALLER=$${PEOPLE_MCP_CALLER:-commerce_comp} $(PY) -m people_mcp.server
