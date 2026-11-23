PY ?= .venv/bin/python

.PHONY: setup data test verify serve

setup:
	uv venv --python 3.12 .venv
	uv pip install --python $(PY) -e ".[dev]"

data:
	$(PY) -m people_mcp.load

test:
	$(PY) -m pytest -q

verify:
	$(PY) tools/verify_numbers.py

serve:
	PEOPLE_MCP_CALLER=$${PEOPLE_MCP_CALLER:-commerce_comp} $(PY) -m people_mcp.server
