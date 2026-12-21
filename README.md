# The Federal Brief (`people-mcp`)

**Live public app:** [The Federal Brief — Ask about the Federal Workforce](https://federal-brief-322973044211.us-central1.run.app)

A governed conversational people analytics platform — and underlying access-controlled MCP server — over real US federal workforce data (**1.18M active employees** across 7 cabinet departments, 14 monthly snapshots from August 2025 through September 2026, 1.3M FEVS engagement responses, O\*NET 31.1 occupation profiles, and Anthropic's Economic Index AI task-exposure dataset).

The core engineering principle is where governance lives: **in deterministic server and query code, before any row ever reaches the language model.** The LLM never decides who can see compensation, which organizations are in scope, whether a group is too small to disclose (`n < 5`), or how aggregate rates are calculated. A prompt can be talked out of a rule. Bound SQL predicates, atomic-only fallback views, and post-query disclosure gates cannot.

---

## Live Web App: The Federal Brief

Try it live at **[federal-brief-322973044211.us-central1.run.app](https://federal-brief-322973044211.us-central1.run.app)** (each visitor gets an isolated private session and pinned dashboard; no sign-in required).

### What you can do in the app
- **Multi-turn conversational analysis:** Ask plain-English questions and follow-ups about headcount shifts, Deferred Resignation Program (DRP) departures and annualized payroll impact, hiring vs. separation trends, compensation distributions, leadership/engagement climate, restructuring impact, and AI task automation vs. augmentation.
- **Role-based access control live in the UI:** Switch roles in the header at any time to see the exact same question — and every pinned chart on your dashboard — re-verified under different permissions:
  - **Enterprise Analyst:** All 7 departments (1.18M active employees), full pay visibility.
  - **HRBP (U.S. Census Bureau):** Scoped strictly to Census (`CM63`), pay visible; cross-agency requests are refused before query execution.
  - **Manager (NOAA):** Scoped strictly to NOAA (`CM54`), compensation redacted or refused deterministically.
- **Interactive charts, CSV export & pinned dashboard:** Automatic editorial SVG charts (ranked bars, diverging change bars, multi-line trends, driver attribution with confidence intervals, bureau scatters), RFC-4180 CSV downloads re-checked under the active role, an inspectable **How this was calculated** provenance drawer, and a **Dashboard** tab where pinned visuals re-execute live when you switch roles (failing closed on denial).
- **Prompt Library & Filters:** Searchable 34-prompt library organized by outcome, voice input, conversation history panel, and global time-period / department / function / workforce-cut filters.

### Three-Layer Governed Analytics Architecture

```text
Browser UI (The Federal Brief: vanilla JS, editorial SVG charts, isolated visitor sessions)
  |
  v
web_server.py        Starlette + Uvicorn (cookie visitor isolation, proxy IP rate limits, RBAC pin refresh)
  |
  v
chat.py              Multi-turn tool-calling Gemini 2.5 Flash analyst (hard $5/mo ledger cap + offline fallback)
  |
  +--> Layer 1: engine.py + registry.py   Pre-aggregated DuckDB monthly & snapshot cubes (1m/3m/6m/12m/13m/Q4-Q3)
  +--> Layer 2: governed_sql              Read-only SQL restricted STRICTLY to atomic views (zero cube double-agg)
  +--> Layer 3: drivers.py                Quarterly hierarchical ridge driver models + LOO bureau diagnostics
  |
  +--> governance.py  Deterministic role & org-scope predicates + per-measure n < 5 primary/secondary suppression
  +--> semantic.py    Metric formulas, OPM/FEVS caveats (DRP, redacted DoD/DHS pay), prompt library
  +--> storage.py     SQLite store (visitor-scoped sessions, pins, monthly API spend cap with flock)
  |
  v
data/analytics.duckdb  Read-only warehouse (OPM EHRI Status & Dynamics + FEVS 2022-2024 + O*NET 31.1 + AI Index)
```

Key design choices:
- **Atomic-only custom SQL:** Pre-built analytical tools query fast pre-aggregated DuckDB cubes. When the AI writes custom read-only SQL for an edge-case slice, the SQL allowlist exposes *only* employee-level and event-level atomic views (`v_emp_latest`, `v_emp_start`, `v_emp_active`, `v_accessions`, `v_separations`, `v_fevs_*`, `v_ai_tasks`). Summary cubes are excluded so median-of-medians and unweighted rate-of-rates bugs are structurally impossible.
- **Single source of truth (`registry.py`):** Dimensions, workforce cuts, and time windows are defined once and flow through cube generation, query execution, driver models, semantic definitions, and UI pickers.
- **Honest statistical & disclosure guardrails:** Driver models report both in-sample and cross-validated R² and avoid causal claims from observational data. Every pay and headcount cell is checked against its own non-null record count (`n < 5` primary + secondary suppression) before leaving the server for prose, charts, or CSV exports.

---

## Real Public Data Sources

Built entirely from unauthenticated US government and public research datasets (zero synthetic employee IDs, zero sensitive demographic columns such as race, sex, or disability):

- **US OPM Federal Workforce Data (EHRI Status & Dynamics):** 7 cabinet departments (`DOD`, `HS`, `TR`, `HE`, `AG`, `CM`, `DL`), 14 monthly snapshots from August 2025 through September 2026 (`1,319,480` starting -> `1,180,033` latest active employees), plus 13 months of accessions (`101,333`) and separations (`209,927`, including OPM's `drp_indicator` for the 2025 Deferred Resignation Program).
- **Federal Employee Viewpoint Survey (OPM FEVS 2022–2024):** `468,076` respondents in 2024 (`1,300,717` across 2022–2024) matched to `86` sub-agencies.
- **O\*NET 31.1 + Anthropic Economic Index:** `3,020` occupation-level task profiles separating AI task automation vs. augmentation shares across federal job series.

Data caveats enforced in every relevant answer:
- OPM redacts pay records for sensitive Defense and Homeland Security positions; pay metrics state their exact reported denominators and never present annualized payroll of departing employees as realized budgetary savings.
- OPM microdata is de-identified (no employee names, IDs, or reporting trees); security operates on real department and sub-agency org units.

---

## Running Locally & Deploying

### Run the Web App locally

```bash
make setup            # create .venv (Python 3.12) and install editable package + dev + analytics deps
make analytics-data   # download public OPM/FEVS/O*NET/AI sources and build data/analytics.duckdb
make web              # start The Federal Brief on http://127.0.0.1:8814
```

Optional: add `GEMINI_API_KEY=...` in a local `.env` file (gitignored) to enable live multi-turn Gemini 2.5 Flash tool calling under the local `$5/mo` cap. Without an API key (or if the cap is reached), the app automatically falls back to deterministic local routing over the same governed DuckDB warehouse.

### Deploy to Google Cloud Run

The included `Dockerfile` packages the web server and read-only `data/analytics.duckdb` with public visitor isolation (`PEOPLE_ANALYTICS_PUBLIC_MODE=1`), proxy IP rate limiting, and Secret Manager support:

```bash
gcloud run deploy federal-brief --source . --region us-central1 \
  --allow-unauthenticated --memory 1Gi --min-instances 0 --max-instances 2 \
  --set-secrets=GEMINI_API_KEY=federal-brief-gemini-key:latest
```

---

## Governed FastMCP Server (`people-mcp`)

Alongside the web application, this repository includes the original **read-only, access-controlled FastMCP server** for Claude Code and Claude Desktop (`people_mcp/server.py`, `service.py`, `rbac.py`, `privacy.py`, `audit.py`, `eib.py`, `staging.py`, `confirm.py`).

### MCP Architecture

```text
Claude Code / Claude Desktop (MCP stdio)
  |
  v
server.py        FastMCP transport adapter (binds 1 Principal at startup; no role/scope tool args)
  |
  v
service.py       PeopleService (single audited application boundary for every tool + denials)
  |                +--> audit.py        append-only SHA-256 hash-chained JSONL log (cross-process flock)
  |                +--> staging.py      proposals + staged_changes (SQLite), confirm-before-write
  +--> rbac.py          deterministic role & org-scope predicates (Workday-style concepts)
  +--> privacy.py       primary + secondary small-cell suppression (n < 5) & field redaction
  +--> repository.py    read-only DuckDB queries (whitelisted SQL constants + bound params)
  +--> eib.py           validated DRAFT Workday-style EIB proposal + diff (never auto-loads)
  |
  v
data/people.duckdb      real OPM Federal Workforce Data (Commerce & Labor, loaded by load.py), opened read-only

confirm.py       human-only CLI that reviews and confirms staged proposals (not an MCP tool)
```

### MCP Tools & Workday-Style Security Primitives

- **10 MCP tools:** `whoami`, `list_org_units`, `headcount`, `pay_summary`, `attrition`, `occupation_mix`, `tenure_distribution`, `compare_units`, `propose_reorg_eib`, `propose_org_change`. There is deliberately no confirm tool over MCP.
- **Bound principal roles (`config/principals.json`):** `SubAgency_HRBP` (Census, pay visible, reorg drafts), `Agency_Comp_Analyst` (Department of Commerce, pay visible, read-only), `Unit_Manager_NoComp` (NOAA, pay redacted/refused).
- **Confirm-before-write org changes:** Reads run autonomously; org change proposals write a validated `DRAFT` EIB CSV, diff, and one-time confirmation token to SQLite (`PENDING_CONFIRMATION`). Only a human running `people-mcp-confirm` commits to `staged_changes` inside an audited transaction.

### Connect MCP Server to Claude Code

```bash
make data             # build data/people.duckdb (Commerce & Labor)
claude mcp add people-mcp --env PEOPLE_MCP_CALLER=census_hrbp -- \
  /absolute/path/to/people-mcp/.venv/bin/python -m people_mcp.server
```

---

## Verification & Tests

```bash
make test             # full local suite (199 tests across analytics engine, live RBAC, visitor isolation, MCP, EIB, staging)
make test-fixture     # CI mode: deterministic synthetic DB + analytics unit tests (110 tests, zero skips allowed)
make verify           # independently recompute headline OPM figures directly from raw parquets
```

CI (`.github/workflows/ci.yml`) runs `make test-fixture` across Python 3.11 and 3.12 on every push, failing the build if any test is skipped.

### Repository Layout

```text
people_mcp/
  analytics/
    registry.py     single source of truth for dimensions, cuts & time periods
    build_db.py     OPM + FEVS + O*NET + AI Index DuckDB warehouse & cube builder
    engine.py       Layer 1 cube queries + Layer 2 atomic-only governed SQL
    drivers.py      Layer 3 quarterly hierarchical ridge models & LOO diagnostics
    governance.py   deterministic RBAC roles & n < 5 primary/secondary suppression
    semantic.py     metric definitions, caveats & 34-prompt library
    chat.py         multi-turn tool-calling Gemini 2.5 Flash analyst + local fallback
    storage.py      SQLite persistence (visitor-isolated sessions/pins, $5/mo spend cap)
    web_server.py   Starlette/Uvicorn web app & JSON API
    web/            The Federal Brief editorial frontend (HTML, CSS, vanilla JS, SVG charts)
  server.py         FastMCP stdio server (10 scoped tools)
  service.py        audited MCP service boundary
  rbac.py           MCP principal registry & authorization predicates
  privacy.py        small-cell suppression & pay field redaction
  audit.py          SHA-256 hash-chained JSONL audit log
  eib.py            validated DRAFT Workday-style EIB writer
  staging.py        idempotent confirm-before-write proposal store
  confirm.py        human-only confirmation CLI
  load.py           OPM parquet downloader & DuckDB builder
  synthetic.py      deterministic synthetic DuckDB for CI
Dockerfile          Cloud Run production container image
tests/              pytest suites (analytics platform, unit, RBAC, disclosure, adversarial, MCP, staging)
```

License: MIT.
