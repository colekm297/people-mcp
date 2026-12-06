# People MCP

An access-controlled MCP server over real US federal workforce data. Connect it to Claude Code or Claude Desktop to answer workforce questions (headcount, attrition, pay distributions, occupation mix, tenure, unit comparisons, and draft reorg proposals) while enforcing every access rule in deterministic server code. Reads run on their own. The one write path, an org change, is proposed by the agent and committed only after a person confirms it.

The core principle is where access control lives: in the server and query layer, before any row ever reaches the language model. The model never decides who can see pay, which org units are in scope, or whether a group is too small to report. A prompt can be talked out of a rule. A bound SQL `WHERE` clause cannot.

## Architecture

```text
Claude Code / Claude Desktop (MCP stdio)
  |
  v
server.py        FastMCP transport adapter (binds 1 Principal at startup; no role/scope tool args)
  |
  v
service.py       PeopleService (single audited application boundary for every tool + denials)
  |                |
  |                +--> audit.py        append-only SHA-256 hash-chained JSONL log
  |                +--> staging.py      proposals + staged_changes (SQLite), confirm-before-write
  |
  +--> rbac.py          deterministic role & org-scope predicates (Workday-style concepts)
  +--> privacy.py       primary + secondary small-cell suppression (n < 5) & field redaction
  +--> repository.py    read-only DuckDB queries (whitelisted SQL constants + bound params)
  +--> eib.py           validated DRAFT Workday-style EIB proposal + diff (never auto-loads)
  |
  v
data/people.duckdb      real OPM Federal Workforce Data (Commerce & Labor, loaded by load.py), opened read-only

confirm.py       human-only CLI that reviews and confirms staged proposals (not an MCP tool)
```

## What it does

- **10 MCP tools** (FastMCP, Python `mcp` SDK v1): `whoami`, `list_org_units`, `headcount`, `pay_summary`, `attrition`, `occupation_mix`, `tenure_distribution`, `compare_units`, `propose_reorg_eib`, `propose_org_change`. There is deliberately no confirm tool.
- **Roles modeled on Workday security concepts** (modeled on those primitives; nothing here connects to a Workday tenant):

| Role | Scope | Pay | Reorg drafts |
|---|---|---|---|
| `SubAgency_HRBP` | one sub-agency (e.g., U.S. Census Bureau) | visible | yes |
| `Agency_Comp_Analyst` | one agency, all sub-agencies (Department of Commerce) | visible | no |
| `Unit_Manager_NoComp` | one sub-agency (NOAA) | redacted or refused | no |

- **How each Workday-style primitive maps to code:**

| Concept | Implementation |
|---|---|
| Constrained security group on an organization | `rbac.py` + `repository.py`; caller scope is always the first bound parameter in every SQL `WHERE` clause |
| Domain / field-level security for compensation | Pay-only tools raise `AccessDenied`; mixed tools omit pay from SQL and return `"REDACTED"` |
| Reporting thresholds / disclosure control | `privacy.py` hides counts under 5 (`None`) plus secondary suppression so a single hidden cell cannot be recovered by subtraction |
| Business process with human approval | `eib.py` writes a `DRAFT` CSV, `validation_report.json`, and `diff.json` for HRIS admin review and never loads anything |
| Tamper-evident audit trail | `audit.py` writes append-only JSONL where each record carries the SHA-256 hash of the prior line |
| Initiate, then approve | `propose_org_change` stages a proposal; only `people-mcp-confirm`, run by a person, commits it to `staged_changes` |

## Real public data (OPM)

US Office of Personnel Management, Federal Workforce Data (successor to FedScope), fetched from the public unauthenticated API at https://data.opm.gov/get-data/api-access.

- **Employment (EHRI Status):** 14 month-end snapshots, Aug 2025 through Sep 2026 (28,896,320 national rows; 746,982 kept for Commerce and Labor).
- **Separations (EHRI Dynamics):** 13 monthly files, Sep 2025 through Sep 2026 (349,796 national rows; 10,331 kept).
- **Accessions (EHRI Dynamics):** same 13 months (190,015 national rows; 6,366 kept).
- Exact source file names, versions, publish dates, and URLs are recorded in the DuckDB `sources` table.

Why two departments (`CM` Commerce and `DL` Labor): loading two full federal departments keeps the local DuckDB around ~50 MB while ensuring cross-agency denials are tested against real loaded rows.

Data caveats:
- OPM microdata is de-identified: there are no employee IDs, names, or manager reporting trees. Nothing here invents synthetic IDs. Security operates on real agency and sub-agency org units, and EIB drafts leave `Worker` and `Position` for the HRIS admin to resolve.
- OPM itself redacts sensitive pay records; those are excluded from pay quantiles and counted explicitly.
- Attrition is counted by action effective month; late-processed actions effective before Sep 2025 are dropped and logged in `dynamics_dropped`.
- September and December 2025 include deferred resignation separations flagged by OPM's `drp_indicator` (1,145 of Commerce's 1,588 September 2025 separations).

## Quickstart

```bash
make setup      # create .venv (Python 3.12) and install editable package + pytest
make data       # download OPM parquet files (~830 MB, cached in data/raw/) and build data/people.duckdb
make test       # run unit, adversarial, EIB, staged-write, and live FastMCP server tests
make verify     # independently recompute headline figures straight from raw OPM parquets
```

No time for the 830 MB download? `make fixture && make test-fixture` builds a deterministic synthetic database (`people_mcp/synthetic.py`, about 2 MB, generated in under a second, never committed) and runs the same full suite against it. CI does exactly this on every push (`.github/workflows/ci.yml`, Python 3.11 and 3.12). In that mode a missing database or any skipped test fails the run, so a green check means every test executed.

### Connect to Claude Code

```bash
claude mcp add people-mcp --env PEOPLE_MCP_CALLER=census_hrbp -- \
  /absolute/path/to/people-mcp/.venv/bin/python -m people_mcp.server
```

### Connect to Claude Desktop (`claude_desktop_config.json`)

Register one entry per caller to see the exact same question return three policy-scoped answers:

```json
{
  "mcpServers": {
    "people-hrbp": {
      "command": "/absolute/path/to/people-mcp/.venv/bin/python",
      "args": ["-m", "people_mcp.server"],
      "cwd": "/absolute/path/to/people-mcp",
      "env": { "PEOPLE_MCP_CALLER": "census_hrbp" }
    },
    "people-comp": {
      "command": "/absolute/path/to/people-mcp/.venv/bin/python",
      "args": ["-m", "people_mcp.server"],
      "cwd": "/absolute/path/to/people-mcp",
      "env": { "PEOPLE_MCP_CALLER": "commerce_comp" }
    },
    "people-manager": {
      "command": "/absolute/path/to/people-mcp/.venv/bin/python",
      "args": ["-m", "people_mcp.server"],
      "cwd": "/absolute/path/to/people-mcp",
      "env": { "PEOPLE_MCP_CALLER": "noaa_manager" }
    }
  }
}
```

In local runs, `PEOPLE_MCP_CALLER` selects a principal from `config/principals.json` once at server startup. In production, that identity comes from an authenticated OAuth/SSO session mapped to HRIS security groups. No tool accepts a caller, role, or scope argument.

## Example tool outputs (real OPM data, Sep 2026)

As `commerce_comp` (`Agency_Comp_Analyst`, Department of Commerce), `compare_units(units=["CM56","CM63","CM54","CM57"])`:

| Sub-agency | Headcount | Median service | Median pay | Window separation rate (13m) |
|---|---:|---:|---:|---:|
| Patent and Trademark Office | 13,516 | 15.5 yrs | $171,378 | 12.0% |
| U.S. Census Bureau | 10,907 | 7.2 yrs | $50,241 | 27.5% |
| NOAA | 9,872 | 16.3 yrs | $130,786 | 11.1% |
| NIST | 3,177 | 15.7 yrs | $160,984 | 14.0% |

As `noaa_manager` (`Unit_Manager_NoComp`, NOAA):

```text
> pay_summary()
AccessDenied: role Unit_Manager_NoComp cannot view compensation

> headcount(group_by=["occupation_group"], include_pay=true)
{"occupational_group": "PHYSICAL SCIENCES GROUP",   "headcount": 3776, "median_annual_pay": "REDACTED"}
{"occupational_group": "BIOLOGICAL SCIENCES GROUP", "headcount": 1435, "median_annual_pay": "REDACTED"}
"redacted_fields": ["median_annual_pay"]
```

As `census_hrbp` (`SubAgency_HRBP`, U.S. Census Bureau):

```text
> headcount(filters={"sub_agency": "CM56"})
AccessDenied: sub_agency ['CM56'] is outside caller scope sub_agency_code=CM63

> headcount(filters={"occupation_series": "1530' OR '1'='1"})
{"rows": [{"headcount": null}]}   # bound parameter; matches nothing

> propose_reorg_eib(source_sub_agency="CM63", target_org="Census Data Science Office",
                    effective_date="2027-01-01", selection={"occupation_series": "1530"})
status READY_FOR_HRIS_REVIEW, loaded false, 1,276 positions in 16 draft rows
WARN  'Census Data Science Office' is not an existing sub-agency; HRIS must create the organization before any load
WARN  555 supervisory positions move; HRIS must assign managers in the new structure
INFO  source data has no worker or position IDs; Worker and Position are left for HRIS to resolve
```

Every call above (including `whoami` and all refusals) is recorded in `audit/audit.jsonl`.

## Draft EIB output

`propose_reorg_eib` writes three local files under `out/eib/<proposal_id>/`:

- `change_organization_assignments_DRAFT.csv`: Workday-style template columns from public documentation, with `DRAFT - NOT LOADED` on every row. Position groups under 5 people are folded into a single remainder row.
- `validation_report.json`: structured `PASS`, `WARN`, `FAIL`, and `INFO` checks. Any `FAIL` blocks CSV generation.
- `diff.json`: source and target before/after headcounts (showing `"OUTSIDE CALLER SCOPE"` if the target org is outside the caller's scope).

## Confirm-before-write org changes

The question this answers: when should an agent act on its own, and when should it ask first? Here the line is drawn in code. Reads act on their own. A write is a proposal until a person confirms it.

```text
agent (MCP)                          person (CLI, own identity)
  |                                    |
  | propose_org_change(idempotency_key, source, target, date, selection)
  v                                    |
RBAC + scope check (same as reads)     |
EIB validation + small-cell suppression|
  |                                    |
  +--> proposals: PENDING_CONFIRMATION, payload_sha256, one-time token
  +--> audit.jsonl: "new: proposal_id=... payload_sha256=..."
  |                                    |
  | returns summary + next_step        |
  +----------------------------------->| people-mcp-confirm show <proposal_id>
                                       | people-mcp-confirm confirm <proposal_id> <token>
                                       v
                          RBAC + scope check for the confirmer, then token check
                          staged_changes: one row, load_status "STAGED - NOT LOADED"
                          audit.jsonl: "new: ... change_id=..." (written before COMMIT)
```

- **Never touches the base data.** The OPM DuckDB is opened `read_only=True` everywhere. Proposals and staged changes live in a separate SQLite file (`PEOPLE_MCP_STAGING`, default `out/staged_changes.sqlite`). Nothing is loaded into any HR system.
- **Idempotent.** `idempotency_key` is required and scoped to the caller. A retry with the same key and the same request returns the stored proposal (`replayed: true`) and creates nothing. The same key with a different request is refused and audited. A repeat confirmation returns the original `change_id` and writes nothing. `staged_changes.proposal_id` is `UNIQUE`, and both steps run in `BEGIN IMMEDIATE` transactions, so this holds across processes (tested with 4 concurrent proposers and 3 concurrent confirmers).
- **The agent cannot confirm.** No MCP tool commits a change, and `tests/test_server.py` and `tests/test_staged_writes.py` fail if one is ever registered. Confirmation checks the confirmer's role and scope first, then compares the token in constant time, so an out-of-scope caller learns nothing about the token.
- **Disclosure control on everything returned.** Counts come from the same suppressed EIB path as `propose_reorg_eib`. A selection under 5 people is `BLOCKED`, gets no token and stages nothing. Before any payload is stored, `assert_no_small_counts` fails closed if a count from 1 to 4 appears anywhere in it.
- **Audited before commit.** Proposal, replay, refusal and confirmation each write one line to the hash-chained log under the cross-process lock. The success line is written inside the SQLite transaction before `COMMIT`; if the audit write fails, the staged row rolls back. The confirmation token is never logged.

## Security review and trade-offs

A first-principles review on 2026-12-02 found three small-cell leaks and one audit race. All four were fixed in `c87cf00`. Each has a regression test in `tests/test_disclosure.py`, and all four tests fail when run against the previous commit (`2b720da`), checked again on 2026-12-06.

| Finding | How it leaked | Fix |
|---|---|---|
| `pay_summary` redaction count | `n_pay_redacted_by_opm` stayed visible on a suppressed row, so `n_with_pay` could be recovered from headcount. A value of 1 to 4 was also shown on its own. | Blank it with its suppressed row, and suppress it when it is 1 to 4. |
| Blocked reorg diff | A `BLOCKED` move under 5 people still returned source and target `after`, so `before - after` gave the hidden count. | A hidden move also hides `after` and `change`. |
| Supervisor warning | The validation message printed the supervisory count even when it, or the non-supervisory remainder, was under 5. | Print the number only when both are 5 or more; otherwise "some". |
| Audit chain race | The three-server Claude Desktop setup in this README shares one audit file. Concurrent appends read the same tail hash, and the chain broke at line 3. | `fcntl.flock` around read-tail-and-append, on top of the thread lock. |

Measured footprint: the full OPM database is 52,441,088 bytes on disk. One process that opens it and runs `headcount`, `pay_summary`, `attrition`, `occupation_mix`, `tenure_distribution` and `compare_units` once each as `commerce_comp` peaked at 92 to 96 MiB resident across 3 runs (macOS `/usr/bin/time -l`, Apple M4 Max, Python 3.12.16, DuckDB 2.0.1, 2026-12-06). Importing the package alone peaked at 29 MiB.

Trade-offs, stated plainly:

- **SQLite for staging, not DuckDB.** DuckDB allows one writing process per file, and the README runs three servers. SQLite gives cross-process transactions and `UNIQUE` constraints with no extra service.
- **The token is stored in the staging table.** It proves that a separate confirm step happened for this exact payload; it is not an authentication credential. Identity comes from the bound principal, as with every other call. Storing it lets a retried proposal return the same token.
- **Local confirmation is a separate process, not a separate person.** An agent with shell access on the same machine could run `people-mcp-confirm`. In production, confirmation belongs to the approver's authenticated session (for example a Workday business process approval step), and the proposer and approver can be required to differ.
- **The newest audit line is not anchored.** A hash chain detects edits, inserts and deletes before the last line. Production would publish the head hash to an external store on a schedule.
- **Differencing across overlapping queries** can still narrow small groups (see Known limits).

## Adding a new scoped tool

The server is meant to be extended by other teams without re-deciding access rules. A workforce-planning team that wants an age mix for retirement horizon adds four pieces, and every rule comes for free:

```python
# 1. repository.py: scope is the first bound parameter, suppression before return
def age_mix(self, principal, *, filters=None, as_of=None):
    period = self.resolve_period(as_of)
    where, params = self._build_where(principal, filters)
    rows = self._query(
        "select age_bracket, sum(cnt)::integer as headcount from employment "
        f"where period = ? and {where} group by 1 order by 1",
        [period, *params],
    )
    n_sup = suppress_small_cells(rows, "headcount")
    return {"as_of": period, "rows": rows, "suppressed_cells": n_sup,
            "redacted_fields": [], "notes": [SUPPRESSED_NOTE]}

# 2. service.py: one audited boundary, denials logged automatically
def age_mix(self, principal, *, filters=None, as_of=None):
    args = _non_default_args(filters=filters, as_of=as_of)
    return self._run_audited("age_mix", principal, args,
                             lambda: self.repo.age_mix(principal, filters=filters, as_of=as_of))

# 3. server.py: no caller, role, or scope argument, ever
@mcp.tool()
def age_mix(filters: Filters = None, as_of: AsOf = None) -> dict[str, Any]:
    """Headcount by age bracket."""
    return service.age_mix(principal, filters=filters, as_of=as_of)
```

4. Tests: add the name to `EXPECTED_TOOLS` in `tests/test_server.py` (which also checks it exposes no scope arguments), then assert an out-of-scope filter raises `AccessDenied`, no visible count is under 5, and the call writes one audit line. Run `make test-fixture`; CI runs the same suite.

What the team never writes: SQL that names the caller's org, its own threshold logic, or its own audit code. A write tool follows the same shape with `_run_audited_write` and `StagedChangeStore`, so it inherits idempotency and confirmation as well.

## Tests

`make test` runs the full suite across:
- **RBAC:** allowed, denied, and redacted behavior for every role.
- **Disclosure control:** primary + secondary small-cell suppression and remainder protection.
- **Adversarial inputs:** SQL injection in filter values, group-by dimensions, and filter keys; cross-agency and mixed-scope filters; manager pay probing; oversized/malformed values; audit hash-chain tamper and corruption detection.
- **EIB validation:** date/reason/scope/size checks, no pay columns, never-load guarantee.
- **MCP transport (`test_server.py`):** real `FastMCP` tool registration, schema check ensuring zero caller/scope arguments exist on any tool, `whoami` auditing, and live `call_tool` enforcement.
- **Disclosure regressions (`test_disclosure.py`):** the four findings in the security review above.
- **Staged writes (`test_staged_writes.py`):** RBAC and scope on propose, show and confirm; small-cell suppression and the fail-closed guard; idempotent replay, key conflict and per-caller keys; wrong or swapped tokens; single apply under repeat and concurrent confirmation; audit chain integrity, tamper detection and rollback when the audit write fails; no confirm tool over MCP.
- **Synthetic fixture (`test_synthetic.py`):** the CI database is row-for-row reproducible from its seed and labeled synthetic.

## Known limits

- Repeated differencing across overlapping queries (e.g., total minus one narrow filter) can still narrow small groups; production deployments add query budgeting or differential noise.
- Pay grades remain visible to managers and federal GS pay tables are public; compensation redaction here demonstrates the field-level enforcement mechanism rather than a hidden secret.
- Principals are statically configured in `config/principals.json` for local use rather than bound to a live OAuth/OIDC provider.

## Repository layout

```text
people_mcp/
  config.py      env-resolved Settings
  domain.py      roles, Principal, AccessDenied, whitelisted SQL dimension specs
  privacy.py     small-cell primary/secondary suppression & field redaction
  rbac.py        principal registry & authorization predicates
  audit.py       append-only SHA-256 hash-chained JSONL audit log
  repository.py  scoped read-only DuckDB queries
  eib.py         reorg validation, headcount diff, and DRAFT EIB writer
  staging.py     confirm-before-write store (proposals, staged_changes, idempotency)
  service.py     audited application service boundary
  server.py      FastMCP transport adapter (CLI entrypoint)
  confirm.py     human confirmation CLI (people-mcp-confirm)
  load.py        OPM public parquet downloader & atomic DuckDB builder
  synthetic.py   deterministic synthetic DuckDB for CI (no real data)
config/          demo principals
tests/           pytest suite (RBAC, suppression, adversarial, EIB, staged writes, FastMCP server)
tools/           verify_numbers.py (raw parquet cross-check)
.github/         CI: full suite on the synthetic fixture
```

License: MIT.
