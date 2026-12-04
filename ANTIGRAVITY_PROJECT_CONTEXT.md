# ANTIGRAVITY PROJECT CONTEXT â€” MONITOR AGENT

> **Generated:** 2026-12-04
> **Repository Root:** `e:\NEW DOWNLOADS\website-monitoring-agent\website-monitoring-agent`
> **Primary Source of Truth:** Existing repository source code, configuration, tests, and `MONITOR_AGENT_FINAL_SIGNOFF.md`.

---

## 1. Project Overview

**Monitor Agent** is an AI-powered website change monitoring and event-driven workflow automation platform.

- **Original purpose:** Monitor websites from natural-language instructions, detect meaningful changes, analyze them using AI, and notify users via configured integrations (originally Gmail and Google Sheets, later expanded to Slack, Notion, GitHub, n8n, and generic webhooks).
- **Current state:** A database-backed FastAPI application (`api/`) with an agentic core (`core/`), SQLAlchemy persistence (`db/`), legacy CLI/scraping/scheduling modules (`src/`), a separate FastAPI-based MCP server (`mcp/`), and a Next.js 16 dashboard (`frontend/`).
- **Intended direction:** Evolve into a durable, visual, event-driven workflow automation platform (typed workflow graph, natural-language workflow builder, persistent execution/wait/resume, human-in-the-loop approvals, and execution debugger).

---

## 2. Repository Structure

```text
website-monitoring-agent/
â”œâ”€â”€ .dockerignore                  # Backend Docker build exclusions (SEC-01)
â”œâ”€â”€ .gitignore
â”œâ”€â”€ .github/workflows/ci.yml       # CI workflow
â”œâ”€â”€ Dockerfile                     # Backend image definition
â”œâ”€â”€ docker-compose.yml             # Services: api, scheduler, mcp, frontend
â”œâ”€â”€ main.py                        # Legacy CLI entry point
â”œâ”€â”€ monitor.db                     # Local SQLite database (~1.03 GB; excluded from Docker)
â”œâ”€â”€ MONITOR_AGENT_FINAL_SIGNOFF.md # Latest security & reliability sign-off report (PARTIAL)
â”œâ”€â”€ README.md                      # Project documentation
â”œâ”€â”€ requirements.txt               # Core/legacy Python dependencies
â”œâ”€â”€ requirements-api.txt           # FastAPI, SQLAlchemy, Alembic, Playwright, etc.
â”œâ”€â”€ api/                           # FastAPI REST API
â”‚   â”œâ”€â”€ main.py                    # App entry point, lifespan (init_db + APScheduler retry worker)
â”‚   â”œâ”€â”€ deps.py                    # Auth & DB dependencies
â”‚   â”œâ”€â”€ auth/                      # JWT auth (router.py, service.py)
â”‚   â””â”€â”€ routers/                   # monitor.py, integrations.py, approvals.py, admin.py
â”œâ”€â”€ config/
â”‚   â”œâ”€â”€ settings.py                # Env-driven configuration (Groq, Ollama, Firecrawl, Browser, Security)
â”‚   â”œâ”€â”€ sites.yaml                 # Legacy YAML site configuration
â”‚   â”œâ”€â”€ .env                       # Local environment secrets (not read)
â”‚   â””â”€â”€ .env.example               # Documented environment template
â”œâ”€â”€ core/                          # Core monitoring, agentic, security, and action logic
â”‚   â”œâ”€â”€ orchestrator.py            # Resumable monitoring orchestration
â”‚   â”œâ”€â”€ monitor_service.py         # Monitoring service layer
â”‚   â”œâ”€â”€ monitoring_runs.py         # MonitoringRun lifecycle & leases
â”‚   â”œâ”€â”€ actions/                   # Durable action execution, retries, registry, handlers
â”‚   â”‚   â”œâ”€â”€ handlers/              # email, github, n8n, notion, slack, webhook
â”‚   â”‚   â”œâ”€â”€ base.py, executions.py, registry.py, retry_policy.py, retry_worker.py
â”‚   â”œâ”€â”€ agents/                    # scout.py, analyst.py, reporter.py, action.py, events.py
â”‚   â”œâ”€â”€ approvals/                 # service.py, notifier.py, proposal_snapshot.py
â”‚   â”œâ”€â”€ entities/                  # extractor.py, correlator.py, models.py
â”‚   â”œâ”€â”€ llm/                       # router.py, config.py, cost_tracker.py
â”‚   â”œâ”€â”€ security/                  # outbound.py (SSRF), encryption.py, site_encryption.py
â”‚   â”œâ”€â”€ visual/                    # screenshot.py, diff.py, storage.py, models.py
â”‚   â””â”€â”€ workflow/                  # engine.py (basic rule evaluator)
â”œâ”€â”€ db/
â”‚   â”œâ”€â”€ base.py                    # Engine, SessionLocal, SQLite FK pragma, init_db()
â”‚   â”œâ”€â”€ models.py                  # SQLAlchemy ORM models
â”‚   â””â”€â”€ migrations.py              # Additive startup schema migrations & index creation
â”œâ”€â”€ docs/
â”‚   â”œâ”€â”€ GOOGLE_SETUP.md, SCHEDULING.md, TECHNICAL_DOC.md
â”‚   â””â”€â”€ superpowers/{plans,specs}/ # Phase 0-5 design specs and implementation plans
â”œâ”€â”€ frontend/                      # Next.js 16 + React 19 + Tailwind v4 + shadcn dashboard
â”‚   â”œâ”€â”€ app/(auth)/                # login, signup
â”‚   â”œâ”€â”€ app/(dashboard)/           # overview, sites, sites/[id], activity, admin
â”‚   â”œâ”€â”€ components/ui/             # shadcn/base-ui components
â”‚   â”œâ”€â”€ lib/                       # api.ts, types.ts, utils.ts
â”‚   â”œâ”€â”€ Dockerfile, .dockerignore, package.json
â”œâ”€â”€ mcp/                           # Separate FastAPI MCP server (port 8001)
â”‚   â”œâ”€â”€ main.py, auth.py, server.py, tools.py, transport.py
â”œâ”€â”€ src/                           # Legacy/shared scraping, comparison, scheduling, notifications
â”‚   â”œâ”€â”€ scheduler.py, scheduler_db.py
â”‚   â”œâ”€â”€ modules/                   # firecrawl_scraper.py, content_comparator.py, ai_agent.py, etc.
â”‚   â””â”€â”€ utils/                     # logger.py, validators.py
â””â”€â”€ tests/                         # Unit, core, API, MCP, and DB tests
```

---

## 3. Documentation Inventory

| Document | Purpose / Summary | Status / Notes |
|---|---|---|
| `MONITOR_AGENT_FINAL_SIGNOFF.md` | Verification matrix for SEC-01..05, REL-01..05, and 6 corrective tasks; lists 136-test focused run and 4 partial items | **Current** â€” primary audit reference |
| `README.md` | Setup, Docker Compose, security boundaries, and architecture overview | **Mostly current**; claims full test suite is hermetic (sign-off notes 2 legacy tests can make live calls) |
| `docs/TECHNICAL_DOC.md`, `docs/SCHEDULING.md`, `docs/GOOGLE_SETUP.md` | Legacy/setup technical guides | **Partially outdated** relative to v2 FastAPI + durable run/action architecture |
| `docs/superpowers/specs/*` & `docs/superpowers/plans/*` | Design specs & plans for Phases 0â€“5 (Agentic Core, Visual Diff, MCP Server, Approval Workflow) | **Historical design docs**; implementation has evolved beyond them |

---

## 4. Actual Technology Stack

- **Actually used (Backend):** Python, FastAPI, Uvicorn, SQLAlchemy 2.0, Pydantic, APScheduler, `python-jose`, `passlib`/`bcrypt`, `cryptography`, `requests`, `beautifulsoup4`, `lxml`, `firecrawl-py`, `playwright`, `Pillow`, `groq`, `openai`, `python-dotenv`, `pyyaml`.
- **Actually used (Frontend):** Next.js `16.2.2`, React `19.2.4`, TypeScript 5, Tailwind CSS v4, `recharts`, `lucide-react`, `shadcn` / `@base-ui/react`.
- **Installed / partially used:** `alembic>=1.13.0` is in `requirements-api.txt`, while runtime schema initialization in `db/base.py` uses `Base.metadata.create_all()` + additive helpers in `db/migrations.py`. `crewai==0.1.32` is in `requirements.txt` (legacy `src/modules/ai_agent.py`).
- **Database:** SQLite by default (`monitor.db`), with `DATABASE_URL` support for PostgreSQL (PostgreSQL DDL compiles, but runtime behavior against a PostgreSQL server is unverified).

---

## 5. Architecture

- **REST API (`api/`):** FastAPI app on port 8000. Lifespan calls `db.base.init_db()` and starts an `APScheduler` `BackgroundScheduler` running `process_due_action_retries` every 15 seconds. Exposes `/auth`, `/api/monitor`, `/api/integrations`, `/api/approvals`, `/api/admin`, and `/health`.
- **Scheduler (`src/scheduler_db.py`):** Separate container/process in `docker-compose.yml` running DB-backed monitoring schedules.
- **MCP Server (`mcp/`):** Separate FastAPI app on port 8001 with `APIKeyMiddleware` (`MCP_API_KEY`) and SSE transport (`/mcp`), resolving REST bearer tokens server-side and enforcing tenant-scoped monitor ownership and approval policies.
- **Core (`core/`):**
  - `orchestrator.py` & `monitoring_runs.py`: Resumable monitoring runs with per-site leases and stage checkpoints.
  - `agents/`: `scout.py`, `analyst.py`, `reporter.py`, `action.py`, `events.py`.
  - `actions/`: `executions.py`, `retry_policy.py`, `retry_worker.py`, `registry.py`, and deterministic handlers (`email`, `slack`, `notion`, `github`, `n8n`, `webhook`).
  - `approvals/`: `service.py`, `notifier.py`, `proposal_snapshot.py` (versioned, signed, encrypted-credential snapshots).
  - `security/outbound.py`: Centralized SSRF protection (DNS resolution checks, IP pinning, redirect revalidation, proxy disabling, response caps).
  - `visual/`: Playwright screenshot capture with resource limits and visual diffing.
  - `workflow/engine.py`: Basic rule evaluator using restricted `eval()` on `AnalysisEvent` context.
- **Frontend (`frontend/`):** Next.js App Router dashboard on port 3000. `frontend/lib/api.ts` implements auth, sites, history, diff, changes, stats, admin, and SSE `streamChanges`.

---

## 6. End-to-End Execution Flows

1. **Monitor creation & baseline:** User authenticates via `/auth/login` â†’ creates site via `/api/monitor/sites` â†’ persisted in `db/models.py` â†’ initial scrape establishes baseline snapshot.
2. **Scheduled / triggered monitoring:** `scheduler_db.py` or `/api/monitor/sites/{id}/trigger` invokes `core/orchestrator.py` â†’ acquires per-site lease via `MonitoringRun` â†’ Scout scrapes (local HTTP with `outbound.py` or Firecrawl) â†’ Analyst/Entity extractor analyzes changes â†’ Reporter summarizes â†’ Action evaluates eligible integrations.
3. **Approval & Action Execution:** If approval is required, `core/approvals/` persists a signed `proposal_snapshot`. On approval (or direct eligibility), `ActionExecution` and `ActionAttempt` rows are committed before calling external handlers.
4. **Retry & Recovery:** `retry_worker.py` (every 15s in API lifespan) atomically claims due `ActionExecution` rows (bounded to 5 attempts, jittered exponential backoff capped at 30m). Uncertain non-idempotent outcomes become `outcome_unknown`.

---

## 7. Database Architecture

- Defined in `db/base.py`, `db/models.py`, and `db/migrations.py`.
- **SQLite foreign keys:** Enabled on every application-created SQLite connection via `PRAGMA foreign_keys=ON` in `db/base.py`.
- **Key models:** Users, Sites, Snapshots, Changes, `MonitoringRun`, `ActionExecution`, `ActionAttempt` (`ON DELETE CASCADE`), Approvals, Integrations.
- **Migrations:** Startup `init_db()` runs `migrate_action_execution_schema`, `migrate_approval_proposal_schema`, `Base.metadata.create_all()`, and `create_action_execution_indexes()`.

---

## 8. Security & Reliability Architecture

- **SSRF (`core/security/outbound.py`):** Validates resolved IPs, pins selected IP, revalidates redirects, disables env proxies, enforces timeouts and response caps. Covers local scraper, webhook, n8n, GitHub, Notion, Slack, and Playwright. **Boundary:** Firecrawl fetches remotely, outside local DNS/egress control.
- **MCP Auth (`mcp/auth.py`, `mcp/transport.py`, `mcp/server.py`):** Requires `MCP_API_KEY` + server-side resolved REST bearer token; enforces tenant ownership and approval policies.
- **Email HTML Escaping (`src/modules/gmail_notifier.py`):** Escapes dynamic text and validates/encodes HTTP(S) URLs.
- **Durable Execution:** `MonitoringRun` leases/checkpoints + `ActionExecution`/`ActionAttempt` atomic claiming + `proposal_snapshot.py` signed snapshots for retry immutability.

---

## 9. Testing Architecture

- **Safe focused suite** (verified in `MONITOR_AGENT_FINAL_SIGNOFF.md` at **136 passed**): covers `test_action_retries.py`, `test_action_executions.py`, `test_monitoring_runs.py`, `test_outbound.py`, `test_screenshot.py`, `test_orchestrator.py`, `test_admin.py`, `test_monitor_deliveries.py`, `test_mcp_server.py`, `test_mcp_tools.py`, `test_models.py`, `test_local_scraper.py`, `test_email_localization.py`.
- **Legacy non-hermetic tests:** `tests/test_gmail_notifier.py` and `tests/test_sheets_manager.py` can make live external calls when local credentials exist; excluded from the safe focused run.

---

## 10. Git & Implementation History

- **Git state:** `git status` reports `fatal: not a git repository (or any of the parent directories): .git`. There is no `.git` directory in this workspace; version history is not available locally.

---

## 11. Original Audit Findings & Remediation Scorecard

Per `MONITOR_AGENT_FINAL_SIGNOFF.md` and source inspection:
- **PASS (12/16):** `SEC-01` (Backend Docker context), `SEC-02` (MCP Compose secret), `SEC-03` (Email HTML rendering), `SEC-05` (Tenant-scoped MCP auth), `REL-01` (MonitoringRun state), `REL-02` (Resumable orchestration), `REL-03` (Durable action delivery), `REL-04` (Retries & idempotency), `REL-05` (Delivery reconciliation), `REL-03A` (Reconcile attempts on run failure), `REL-04A` (Preserve approved proposal payloads), `REL-04B` (Non-monitoring action retry behavior).
- **PARTIAL (4/16):**
  1. `SEC-01A` â€” `frontend/.dockerignore` still lacks `*.db`, `*.sqlite*`, `*-journal`/`-wal`/`-shm`, `venv`/`.venv`, and `__pycache__` exclusions.
  2. `SEC-04` â€” Firecrawl remote fetch is outside local SSRF/egress control.
  3. `SEC-04A` â€” Playwright checks unknown-length responses and screenshot bytes *after* completion/capture, so pre-download memory/disk exhaustion is not ruled out.
  4. `REL-03B` â€” PostgreSQL runtime FK/cascade behavior is unverified against a live PostgreSQL server.

---

## 12. Remaining Technical Debt & Unverified Assumptions

1. **Frontend gaps (`GAP-017`):** `frontend/lib/api.ts` has no endpoints for `/api/approvals` or `/api/integrations`; the dashboard does not yet expose approval management or integration configuration.
2. **Workflow engine (`core/workflow/engine.py`):** Currently a 30-line `eval()`-based rule matcher, not a typed/validated graph engine.
3. **Docker image builds:** `docker compose config --quiet` passed previously, but actual image builds and container runtime tests were not run.
4. **No Git repository:** `.git` is absent in this workspace.
5. **Legacy test hermeticity:** `test_gmail_notifier.py` and `test_sheets_manager.py` are not hermetic.

---

## 13. Next Development Roadmap (Workflow Automation Engine)

1. **Close immediate high/medium gaps (if targeting production):** Add DB/venv/cache exclusions to `frontend/.dockerignore`, gate/mock legacy Gmail/Sheets tests, and initialize Git if version control is needed.
2. **Frontend parity:** Expose `/api/approvals` and `/api/integrations` in `frontend/lib/api.ts` and dashboard UI.
3. **Typed Workflow Graph Schema & Validator:** Replace `core/workflow/engine.py` `eval()` with a Pydantic-validated DAG/graph model (Triggers, Conditions, Data/AI ops, Actions, Control Flow).
4. **Durable Workflow Execution:** Extend `MonitoringRun` / `ActionExecution` patterns to support multi-step node state, wait/resume, and human-in-the-loop approval nodes.
5. **Natural-Language Workflow Builder & Execution Debugger:** LLM generates validated typed workflow definitions; UI visualizes node states, inputs/outputs, and retries.
