PY ?= .venv/bin/python

.PHONY: setup data test verify serve fixture test-fixture

setup:
	uv venv --python 3.12 .venv
	uv pip install --python $(PY) -e ".[dev]"

data:
	$(PY) -m people_mcp.load

test:
	$(PY) -m pytest -q

# Synthetic CI fixture (deterministic, no real data). Any skipped test fails the run.
fixture:
	$(PY) -m people_mcp.synthetic --out data/synthetic.duckdb

test-fixture: fixture
	PEOPLE_MCP_DB=data/synthetic.duckdb PEOPLE_MCP_REQUIRE_DB=1 $(PY) -m pytest -q -rs

verify:
	$(PY) tools/verify_numbers.py

serve:
	PEOPLE_MCP_CALLER=$${PEOPLE_MCP_CALLER:-commerce_comp} $(PY) -m people_mcp.server
