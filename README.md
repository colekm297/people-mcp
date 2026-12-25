# The Federal Brief (`people-mcp`)

**Live public app:** [The Federal Brief: ask about the federal workforce](https://federal-brief-322973044211.us-central1.run.app)

A conversational people analytics app over real US federal workforce data, and the access-controlled Python MCP server its agent gets data through (**1.20M active employees** across 7 cabinet departments and NASA, 14 monthly snapshots from August 2025 through September 2026, 1.3M FEVS engagement responses, O\*NET 31.1 occupation profiles, and Anthropic's Economic Index AI task-exposure dataset).

The rule the code is built around: **access decisions happen in server and query code, before any row reaches the language model.** The model never decides who can see compensation, which organizations are in scope, whether a group is too small to show (`n < 5`), or how rates are calculated. A prompt can be talked out of a rule. A bound SQL predicate cannot.

**Roles are simulated.** The public demo has no sign-in. Visitors pick a role in the header and the browser sends it with each request, so the demo shows what the server enforces for a role, not who is allowed to hold it. In a real deployment the role would come from the signed-in user's session.

---

## Live Web App: The Federal Brief

Try it live at **[federal-brief-322973044211.us-central1.run.app](https://federal-brief-322973044211.us-central1.run.app)** (each visitor gets their own chats and pinned dashboard through an anonymous cookie; no sign-in).

### What you can do in the app
- **Multi-turn conversational analysis:** Ask plain-English questions and follow-ups about headcount shifts, Deferred Resignation Program (DRP) departures and annualized payroll impact, hiring vs. separation trends, compensation distributions, leadership/engagement climate, restructuring impact, and AI task automation vs. augmentation.
- **Role-based access control:** Switch the simulated role in the header to see the same question, and every pinned chart, re-run under different permissions:
  - **Enterprise Analyst:** Seven cabinet departments and NASA (1.20M active employees), full pay visibility.
  - **HRBP (U.S. Census Bureau):** Scoped strictly to Census (`CM63`), pay visible; cross-agency requests are refused before query execution.
  - **Manager (NOAA):** Scoped strictly to NOAA (`CM54`), compensation redacted or refused.
- **Charts, CSV export & pinned dashboard:** SVG charts (ranked bars, diverging change bars, multi-line trends, survey-score correlations with 95% ranges, bureau scatters), CSV downloads re-run under the active role, a **How this was calculated** drawer, and a **Dashboard** tab where pinned visuals re-run when you switch roles and show no data if the new role is refused.
- **Prompt Library & Filters:** Searchable 34-prompt library organized by outcome, voice input, conversation history panel, and global time-period / department / function / workforce-cut filters.

### Three-Layer Analytics Architecture

```text
Browser UI (The Federal Brief: vanilla JS, editorial SVG charts, isolated visitor sessions)
  |
  v
web_server.py        Starlette + Uvicorn (cookie visitor isolation, proxy IP rate limits, RBAC pin refresh)
  |
  v
chat.py              Multi-turn tool-calling Gemini analyst (hard $5/mo ledger cap + offline fallback)
  |                  The agent's tool calls go through an in-process MCP session to server.py (16 tools, role bound).
  |                  Charts, CSV, pins and the offline fallback call the same query code directly.
  |
  +--> Layer 1: engine.py + registry.py   Pre-aggregated DuckDB monthly & snapshot cubes (1m/3m/6m/12m/13m/Q4-Q3)
  +--> Layer 2: governed_sql              Read-only SQL restricted STRICTLY to atomic views (zero cube double-agg)
  +--> Layer 3: drivers.py                Bureau factor model judged on held-out bureaus, quartile and bureau comparisons
  |
  +--> governance.py  Deterministic role & org-scope predicates + per-measure n < 5 primary/secondary suppression
  +--> semantic.py    Metric formulas, OPM/FEVS caveats (DRP, redacted DoD/DHS pay), prompt library
  +--> storage.py     SQLite store (visitor-scoped sessions, pins, monthly API spend cap with flock)
  |
  v
data/analytics.duckdb  Read-only warehouse (OPM EHRI Status & Dynamics + FEVS 2022-2024 + O*NET 31.1 + AI Index)
```

Key design choices:
- **Atomic-only custom SQL:** Pre-built analytical tools query fast pre-aggregated DuckDB cubes. When the AI writes custom read-only SQL for an edge-case slice, the SQL allowlist exposes *only* employee-level and event-level atomic views (`v_emp_latest`, `v_emp_start`, `v_emp_active`, `v_accessions`, `v_separations`, `v_fevs_*`, `v_ai_tasks`). Summary cubes are excluded, so custom SQL cannot take a median of medians or an average of rates from them.
- **Custom SQL is rewritten before it runs:** The query's own column names are not trusted. The server parses it, requires employee and event rows to be aggregated, refuses functions that can return one person's value (`MIN`, `MAX`, lists), blanks any aggregate fed by fewer than 5 people, and stops queries after 15 seconds.
- **Single source of truth (`registry.py`):** Dimensions, workforce cuts, and time windows are defined once and flow through cube generation, query execution, factor models, semantic definitions, and UI pickers.
- **Statistics:** A ridge model asks whether 2024 survey scores and workforce traits line up with later exits across 86 bureaus. It is judged only on bureaus it has not seen: 5-fold cross-validation over 40 shuffles with the penalty chosen inside each training fold, the same again without the most extreme bureau, and whole departments held out. It lists factors only when all three beat guessing the average. **For the government as a whole, none of the four outcomes passes in any of the eight time windows** (voluntary quits over the full period: cross-validated R² -0.02, against 0.21 in-sample), so the app says so and shows each score's own correlation with a 95% range and a correction for testing all 19. Quartile comparisons are tested against shuffled bureaus and are never called tipping points. Bureau-level results say nothing about which people quit.
- **Answers are checked against their tables:** Before a model answer is shown, the server compares its figures, rankings and dates with the results of that turn. A figure beside the wrong name, an invented figure or a false "highest" goes back to the model once with the correction, then is repaired or dropped (`answer_checks.py`). If the rewrite is worse than the first draft, the first draft is used. Cause words and factor rankings are removed from answers about the factor model. Other claims without a number are not checked.
- **Every number is counted twice (`people_mcp/proof/`):** The code that checks shares nothing with the code that answers. When the database is built, all 3.7 million cells of the pre-counted tables are recounted from OPM's raw files, the totals are held against the ones OPM publishes itself, and any group that moves too much in a month needs a written reason. One mismatch and the build fails, and the server won't open a database without a passing seal. Then each answer, chart, table, download and pin is counted again before it is shown, and the question is read a second time to see that the agency, dates and measure are the ones asked for. If the two counts differ, no number is shown. This covers headcount, hires and exits, and custom SQL it can take apart. Pay, survey scores, years-of-service averages, skills, AI exposure and the factor models aren't counted twice yet, and those answers say so.
- **Small groups:** Headcounts, event counts, the rates built on them, and pay figures are each checked against the number of people behind them. Under 5 is hidden in prose, charts and CSV. When only one cell in an answer is hidden, another is hidden too, so a total in the same answer cannot be subtracted back. The app does not say which of the hidden cells is small.

What small-group suppression does not do: each answer is checked on its own. Someone who compares several differently filtered answers can still narrow down a small group. Attribute shares such as manager share, the restructuring score, and the bureau scatter and factor models (bureaus of 100+ employees) are not checked for a small numerator. Stopping that needs query tracking or added noise, which this demo does not have. The source data is public and de-identified.

---

## Real Public Data Sources

Built entirely from unauthenticated US government and public research datasets (no employee names or IDs, and no race, sex or disability columns; age bracket and a veteran indicator are included):

- **US OPM Federal Workforce Data (EHRI Status & Dynamics):** 7 cabinet departments (`DOD`, `HS`, `TR`, `HE`, `AG`, `CM`, `DL`) and NASA (`NN`), 14 monthly snapshots from August 2025 through September 2026 (`1,337,093` starting -> `1,197,185` latest active employees), plus 13 months of accessions (`105,912`) and separations (`214,116`, including OPM's `drp_indicator` for the 2025 Deferred Resignation Program).
- **Federal Employee Viewpoint Survey (OPM FEVS 2022–2024):** `468,076` respondents in 2024 (`1,300,717` across 2022–2024) matched to `86` sub-agencies.
- **O\*NET 31.1 + Anthropic Economic Index:** `3,020` occupation-level task profiles separating AI task automation vs. augmentation shares across federal job series.

Data caveats enforced in every relevant answer:
- **Hires minus exits does not equal the headcount change.** From the end of September 2025 to the end of September 2026, headcount fell by 117,361 while recorded hires minus exits was -24,311. Headcount is a count of people in pay status on the last day of a month. Hires and exits are personnel actions, which agencies report separately and often late. Every answer and CSV that shows both also shows the gap.
- People whose last day was September 30, 2025 are still in that month's headcount, so most of the September 2025 buyout wave leaves the count in October.
- OPM's monthly files have holes. June 2026 repeats about 13,300 rows for four Defense components. September 2025 looks about 13,900 short in 16 Defense components. OPM's release notes say about 10,000 Army records are missing from September 2026. The app says so when a comparison opens or closes on one of these months.
- The newest months are incomplete: earlier months gained 11% to 57% of their exits after their own file came out.
- "Involuntary" exits are mostly terminations and expired appointments. Layoffs (reductions in force) are 380 of the 16,051.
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

Optional: add `GEMINI_API_KEY=...` in a local `.env` file (gitignored) to enable multi-turn Gemini tool calling under the local `$5/mo` cap. The app requests `gemini-2.5-flash`, which Google has answered with Gemini 3.5 Flash-Lite since December 1, 2026; the cap uses that model's prices. Without an API key (or if the cap is reached), the app automatically falls back to deterministic local routing over the same governed DuckDB warehouse.

### Deploy to Google Cloud Run

The included `Dockerfile` packages the web server and read-only `data/analytics.duckdb` with visitor isolation (`PEOPLE_ANALYTICS_PUBLIC_MODE=1`), rate limits per network address on chat, charts and CSV, and Secret Manager support. Chats, pins and the audit log sit in the container's temporary files and reset when it restarts; only the monthly spend ledger is kept outside it.

```bash
gcloud run deploy federal-brief --source . --region us-central1 \
  --allow-unauthenticated --memory 1Gi --min-instances 0 --max-instances 1 \
  --set-secrets=GEMINI_API_KEY=federal-brief-gemini-key:latest
```

---

## MCP Server (`people-mcp`)

`people_mcp/server.py` serves two tool sets, each bound to one identity when the server starts. No tool accepts a role or scope argument.

- **Analytics tools (16):** what The Federal Brief's agent calls. The web app connects to them in process. Any MCP client can use them over stdio by setting `PEOPLE_ANALYTICS_ROLE` to `enterprise_analyst`, `census_hrbp` or `noaa_manager`.
- **HR tools (10):** the original server over Commerce and Labor records for Claude Code and Claude Desktop, described below (`people_mcp/server.py`, `service.py`, `rbac.py`, `privacy.py`, `audit.py`, `eib.py`, `staging.py`, `confirm.py`). It uses its own database and is not part of the deployed web app.

### HR Tools Architecture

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

confirm.py       CLI for a person to review and confirm staged proposals (not an MCP tool)
```

### HR Tools & Workday-Style Security Primitives

- **10 tools:** `whoami`, `list_org_units`, `headcount`, `pay_summary`, `attrition`, `occupation_mix`, `tenure_distribution`, `compare_units`, `propose_reorg_eib`, `propose_org_change`. There is deliberately no confirm tool over MCP.
- **Bound principal roles (`config/principals.json`):** `SubAgency_HRBP` (Census, pay visible, reorg drafts), `Agency_Comp_Analyst` (Department of Commerce, pay visible, read-only), `Unit_Manager_NoComp` (NOAA, pay redacted/refused).
- **Confirm-before-write org changes:** Reads run autonomously; org change proposals write a validated `DRAFT` EIB CSV, diff, and one-time confirmation token to SQLite (`PENDING_CONFIRMATION`). No MCP tool can commit: `people-mcp-confirm` does, inside an audited transaction. The token comes back with the proposal, so an agent that also has a shell could run that command itself. Give it no shell if a person must be the one to confirm.

### Connect MCP Server to Claude Code

```bash
make data             # build data/people.duckdb (Commerce & Labor)
claude mcp add people-mcp --env PEOPLE_MCP_CALLER=census_hrbp -- \
  /absolute/path/to/people-mcp/.venv/bin/python -m people_mcp.server

make analytics-data   # build data/analytics.duckdb, then connect the analytics tools as one role
claude mcp add federal-brief --env PEOPLE_ANALYTICS_ROLE=noaa_manager -- \
  /absolute/path/to/people-mcp/.venv/bin/python -m people_mcp.server
```

---

## Verification & Tests

```bash
make test             # full local suite (539 tests; needs both local databases)
make test-fixture     # CI mode: synthetic data, no download (257 tests, any skip fails the run)
make verify           # independently recompute headline OPM figures directly from raw parquets
make proof            # recount every table, plant 104 errors, ask 300 fresh questions, run the tests
```

`python -m people_mcp.proof ship` is how it deploys: everything above, then a version with no readers, 20 fresh questions to it, then readers, then more questions, and straight back to the old version if one is wrong. The image also runs the checks on itself as it is built, so a deploy that skips the command still can't ship a build that fails. `python -m people_mcp.proof nightly URL` asks the live site 20 new questions, without calling the AI, and compares the answers with OPM's files.

`tests/ai_answers.json` holds 62 real turns by the live model, read one by one, with the main numbers checked against OPM's raw files. Ten were wrong or missed the question: three on dates, one that added two kinds of exit together, three that looked for the Army or Navy by bureau name, one that gave everyone's number for full-time staff, one wrong state, and one that never answered. The checks have to stop those ten and leave the other 52 alone. Replaying them costs nothing.

CI (`.github/workflows/ci.yml`) runs `make test-fixture` across Python 3.11 and 3.12 on every push. It covers the MCP server, SQL suppression, answer checks, the factor model's statistics, storage and roles. `tests/test_analytics_platform.py` and `tests/test_hires_exits_headcount.py`, which exercise the web app and prebuilt tools against the real warehouse, run locally only because the database is not in the repository. CI also builds the whole app database from made-up people (`tests/made_up.py`) and runs the double count, the planted errors and 300 fresh questions on it.

### Repository Layout

```text
people_mcp/
  analytics/
    registry.py     single source of truth for dimensions, cuts & time periods
    build_db.py     OPM + FEVS + O*NET + AI Index DuckDB warehouse & cube builder
    engine.py       Layer 1 cube queries + Layer 2 atomic-only governed SQL
    drivers.py      Layer 3 bureau factor model, quartile and bureau comparisons
    governance.py   deterministic RBAC roles & n < 5 primary/secondary suppression
    semantic.py     metric definitions, caveats & 34-prompt library
    answer_checks.py  compares the model's wording with the turn's tables
    chat.py         multi-turn tool-calling Gemini analyst + local fallback
    storage.py      SQLite persistence (visitor-isolated sessions/pins, $5/mo spend cap)
    web_server.py   Starlette/Uvicorn web app & JSON API
    web/            The Federal Brief frontend (HTML, CSS, vanilla JS, SVG charts)
  proof/            the second count: shares no code with analytics/, see its __init__.py
  server.py         MCP server (10 HR tools, 16 analytics tools)
  service.py        audited MCP service boundary
  rbac.py           MCP principal registry & authorization predicates
  privacy.py        small-cell suppression & pay field redaction
  audit.py          SHA-256 hash-chained JSONL audit log
  eib.py            validated DRAFT Workday-style EIB writer
  staging.py        idempotent confirm-before-write proposal store
  confirm.py        confirmation CLI (not an MCP tool)
  load.py           OPM parquet downloader & DuckDB builder
  synthetic.py      deterministic synthetic DuckDB for CI
Dockerfile          Cloud Run production container image
tests/              pytest suites (analytics platform, unit, RBAC, disclosure, adversarial, MCP, staging)
```

License: MIT.
