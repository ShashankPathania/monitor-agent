# Monitor Agent — Enterprise Edition

AI-powered website change monitoring with a real-time dashboard, structured diffing, visual diff, a Model Context Protocol (MCP) server, and a human-in-the-loop approval workflow.

[![Python 3.9+](https://img.shields.io/badge/python-3.9+-blue.svg)](https://www.python.org/downloads/)
[![Next.js 16](https://img.shields.io/badge/Next.js-16-black.svg)](https://nextjs.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115-green.svg)](https://fastapi.tiangolo.com/)
[![License](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

---

## What it does

Monitor Agent watches any website for changes and tells you exactly what changed, when, and by how much — without you lifting a finger.

Give it a plain-English instruction:

> *"Monitor competitor pricing on H&M"*
> *"Track regulatory updates on EUR-Lex"*
> *"Watch for new press releases on BBC News"*

It will:
1. **Parse the instruction** with a Groq LLM to identify the target and elements to watch
2. **Discover and validate the page** through Firecrawl Search; the LLM selects only from real returned URLs when no direct URL was supplied
3. **Scrape the page** with Firecrawl (handles JavaScript-heavy sites)
4. **Store the full content** in a local database
5. **Diff against the previous version** — line-by-line semantic diff plus an optional **visual screenshot diff**
6. **Alert you** by email or through integrations (Slack, Notion, GitHub, n8n, webhook) when the change score exceeds your threshold
7. **Ask for approval** before running risky actions, with a configurable per-site approval policy
8. **Show everything** in a live dashboard with a side-by-side diff viewer

---

## Key features

- **Natural-language setup** — describe *what* to watch; Firecrawl Search finds real candidate pages and the LLM chooses among them. No marketplace-specific URL templates are required.
- **Structured diffing** — line-by-line `difflib` comparison with a change score, added/removed/modified line counts, and severity classification.
- **Visual diff** — Playwright screenshots of each version with pixel-level difference detection (`core/visual/`).
- **Multi-agent pipeline** — Scout (scrape) → Analyst (classify) → Reporter (summarize) → Action (act) with an orchestrator and cost tracking (`core/agents/`, `core/orchestrator.py`).
- **Action handlers** — email, Slack, Notion, GitHub, n8n, and generic webhook, with encrypted per-site credentials.
- **Approval workflow** — human-in-the-loop approval for high-risk actions. Per-site policy: `never`, `high_risk` (default), or `always`, with an expiry TTL and pending-request notifications.
- **Workflow rules** — declarative rules (`core/workflow/engine.py`) that trigger on change signals.
- **MCP server** — exposes all six tools to external AI agents (Claude Desktop, Cursor, VS Code) over HTTP+SSE, with API-key and REST user-token authentication, owner-scoped calls, enabled-action checks, and persisted approvals.
- **Real-time dashboard** — Next.js 16 UI with a live feed (SSE), KPI overview, site CRUD, and a side-by-side diff viewer.
- **Scheduling** — APScheduler reading cron expressions from the database (reloads every 10 min).

---

## System architecture

```
┌──────────────────────────────────────────────────────────────────┐
│                        Browser / Client                          │
│                  Next.js 16 Dashboard (port 3000)                │
│  /overview  /sites  /sites/[id]  /activity  /login              │
└───────────┬──────────────────────────────────────┬───────────────┘
            │ REST + SSE                           │ MCP over HTTP+SSE
┌───────────▼──────────────────────────────────────▼───────────────┐
│                     FastAPI Backend (port 8000)                   │
│  /auth/*  /api/monitor/*  /api/integrations/*  /api/approvals/*  │
│  SSE stream                                  mcp (port 8001)     │
└──────┬───────────────┬───────────────────┬────────────────────────┘
       │               │                   │
┌──────▼──────┐ ┌──────▼───────┐ ┌─────────▼──────────────────────┐
│  SQLite DB  │ │ Orchestrator │ │           Action layer          │
│  (or PG)    │ │ core/orchestra│ │  registry → handlers:          │
│             │ │  tor.py       │ │  email, slack, notion, github, │
│  users      │ │               │ │  n8n, webhook                  │
│  sites      │ │ Scout →       │ │  └─ approvals (human-in-loop)  │
│  snapshots  │ │ Analyst →     │ │  └─ per-site token encryption  │
│  changes    │ │ Reporter →    │ └────────────────────────────────┘
│  approvals  │ │ Action        │
│  runs       │ │ Run lifecycle │
└─────────────┘ └───────────────┘
       ▲
┌──────┴──────────────────────────────────────────────────────────┐
│              APScheduler (src/scheduler_db.py)                   │
│  Reads cron schedule from DB, runs each site on its schedule     │
└──────────────────────────────────────────────────────────────────┘
```

### Project structure

```
monitor_agent/
├── api/                        # FastAPI application layer
│   ├── main.py                 # App entry point, CORS, lifespan
│   ├── deps.py                 # Dependency injection (DB session, auth)
│   ├── auth/                   # JWT auth (register/login)
│   └── routers/                # monitor, integrations, approvals
├── core/
│   ├── orchestrator.py         # Full monitoring cycle (Scout→Analyst→Reporter→Action)
│   ├── monitor_service.py      # Thin wrapper used by scheduler/API
│   ├── agents/                 # Scout, Analyst, Reporter, Action agents + events
│   ├── actions/                # Action registry + handlers (email, slack, notion,
│   │                           #   github, n8n, webhook)
│   ├── approvals/              # Human-in-the-loop approval service + notifier
│   ├── visual/                 # Screenshot provider, pixel diff, storage
│   ├── workflow/               # Declarative workflow rules engine
│   ├── entities/               # Entity extraction + correlation
│   ├── llm/                    # LLM router + cost tracker
│   └── security/               # Token encryption (master + per-site keys)
├── mcp/                        # Model Context Protocol server (port 8001)
├── db/                         # SQLAlchemy models + session
├── src/                        # Original modules
│   ├── modules/                # ai_agent (Groq), firecrawl_scraper,
│   │                           #   content_comparator, gmail_notifier
│   ├── scheduler.py            # Legacy YAML-based scheduler
│   └── scheduler_db.py         # DB-backed scheduler (cron from DB)
├── frontend/                   # Next.js 16 dashboard (vendored)
├── config/
│   ├── settings.py             # Environment variable loader
│   ├── sites.yaml              # Legacy: static site list (reference only)
│   └── .env                    # API keys (create from .env.example)
├── tests/                      # 250+ tests across all layers
├── requirements.txt            # Core dependencies
├── requirements-api.txt        # FastAPI + SQLAlchemy + JWT + encryption
├── docker-compose.yml          # Full-stack one-command setup
└── Dockerfile                  # API container
```

---

## Quickstart

### Option A — Docker (recommended, zero setup)

```bash
# 1. Copy and fill in your API keys
cp config/.env.example config/.env
# Edit config/.env with: GROQ_API_KEY, FIRECRAWL_API_KEY, GMAIL_*.
# The MCP service also requires a strong MCP_API_KEY. Generate one with:
python -c "import secrets; print(secrets.token_urlsafe(32))"
# Store the generated value in config/.env as MCP_API_KEY=<generated-value>.

# 2. Start everything
docker compose up

# Dashboard  → http://localhost:3000
# API        → http://localhost:8000
# API docs   → http://localhost:8000/docs
# MCP        → http://localhost:8001
```

Compose loads MCP_API_KEY from the same config/.env file as the API and scheduler.
All four services start with their declared dependencies.
Every MCP tool call also requires the caller's REST bearer token so the server can
resolve the user identity and enforce monitor ownership.

### Option B — Local development (Windows)

#### 1. Python backend

```powershell
# From the repository root. This creates an environment inside this project only.
py -3.11 -m venv venv
.\venv\Scripts\Activate.ps1

# Install all dependencies
python -m pip install -r requirements.txt -r requirements-api.txt

# Configure environment
Copy-Item config\.env.example config\.env
# Edit config\.env — minimum for monitoring: GROQ_API_KEY and FIRECRAWL_API_KEY.
# SECRET_KEY must also be set before registering a user.

# Start the single-worker API server (creates monitor.db and owns embedded workflow/retry workers)
python -m uvicorn api.main:app --host 127.0.0.1 --port 8000 --reload
```

> **Multi-worker / scaled API deployments:** Run additional HTTP workers/instances with
> `ENABLE_EMBEDDED_WORKERS=false` (`uvicorn api.main:app --workers 4`) alongside **one**
> single-worker API leader (`ENABLE_EMBEDDED_WORKERS=true`). A database-backed
> `scheduler_leases` row (`embedded_workers`) also guards against duplicate embedded schedulers.

#### 2. Next.js frontend

```bash
cd frontend
npm install
npm run dev       # http://localhost:3000
```

#### 3. Scheduler (optional — runs monitoring on cron schedules)

```bash
# In a separate terminal, with venv active:
python src/scheduler_db.py
```

#### 4. MCP server (optional — expose tools to external AI agents)

```bash
# Load the same config/.env used by Docker Compose.
python -m dotenv -f config/.env run -- python -m mcp.main
```

---

## Environment variables

Create `config/.env` from `.env.example` and fill in:

```env
# ── Required ────────────────────────────────────────────────────────
GROQ_API_KEY=gsk_...                      # https://console.groq.com
FIRECRAWL_API_KEY=fc-...                  # https://firecrawl.dev
GMAIL_SENDER_EMAIL=you@gmail.com
GMAIL_RECIPIENT_EMAIL=alerts@yourco.com
GMAIL_APP_PASSWORD=xxxx xxxx xxxx xxxx   # Gmail → Security → App Passwords

# ── Security ────────────────────────────────────────────────────────
SECRET_KEY=change-me-in-production        # JWT signing + token encryption

# ── Optional ────────────────────────────────────────────────────────
DATABASE_URL=sqlite:///./monitor.db       # Switch to postgresql://... for prod
ENV=development
LOG_LEVEL=INFO
DEFAULT_CHANGE_THRESHOLD=1.0
GROQ_MODEL=openai/gpt-oss-20b
# Required when running MCP; generate a strong value as shown in Quickstart.
MCP_API_KEY=
APPROVAL_TTL_HOURS=24                     # Approval requests expire after N hours
N8N_WEBHOOK_URL=                         # Optional; must be a publicly routable HTTP(S) URL

# ── Legacy (only needed if using Google Sheets logging) ─────────────
GOOGLE_CREDENTIALS_FILE=credentials.json
GOOGLE_SHEET_ID=your_sheet_id
```

> **Note:** `SECRET_KEY` is used both for JWT signing **and** for encrypting per-site
> integration tokens at rest. It must be set and non-empty — the app fails fast if
> it is missing. Use a strong, unique value in production.

### Outbound URL restrictions

User-configured monitored URLs and webhook/n8n destinations must use HTTP(S) and resolve
only to public IP addresses. Loopback, private, link-local, multicast, reserved, and
mixed public/private DNS answers are rejected. Redirects are checked again before each
request, and direct HTTP integrations use DNS-pinned connections with timeouts and a
5 MiB response limit. Local/private n8n webhooks are therefore not supported; configure
a publicly routable HTTPS endpoint instead.

Screenshot capture pins the monitored hostname, blocks requests to other origins, and
disables WebSockets. It also bounds navigation time, browser request count, response
bytes, DOM text and node count, screenshot pixels, and screenshot output size. Pages
that depend on third-party CDN assets may render without those assets, and
WebSocket-dependent pages will not work as designed. Browser limits are configured
with the `BROWSER_*` variables in `config/.env`; limits default to 100 requests, 5 MiB
per resource/document, 20 MiB total response bytes, 5 Mi DOM text characters, 100,000
DOM nodes, 4 million screenshot pixels, and an 8 MiB PNG.
Only document, stylesheet, script, image, fetch, and XHR requests are permitted;
other browser resource types, including fonts and audio/video, are blocked.

Playwright exposes response headers before download completion, but its route
interception API does not provide a streaming byte cap for response bodies. Responses
with an oversized `Content-Length` are stopped at headers; unknown or inaccurate lengths
are checked after the response completes, so a single body may already have transferred
before its limit is detected. Request-count, navigation-time, DOM, and screenshot limits
bound further work and captured output.

Firecrawl performs the actual monitored-page fetch on its own remote infrastructure.
Monitor Agent checks the URL and its DNS answers before submitting it, but cannot pin
or revalidate the provider's later DNS lookups or redirects, or control its network
egress. Apply separate egress restrictions at the Firecrawl provider and do not submit
private URLs.
The Firecrawl API response is streamed locally and capped at 8 MiB before JSON parsing;
scraped markdown plus HTML is limited to 5 MiB and metadata to 128 KiB. The provider
page timeout defaults to 30 seconds, and local API connect/read timeouts default to 40
seconds per request attempt. These limits cap data returned to Monitor Agent, not the
remote provider's fetching, processing, or resource consumption. Adjust `FIRECRAWL_*`
values in `config/.env` to change them. Firecrawl search results and multi-URL batches
are also bounded by the configured result and batch limits.

Entity extraction sends at most 4,000 content characters and 2,000 context characters
to the configured LLM; adjust `ENTITY_EXTRACTION_*` values in `config/.env`.

The configured LLM provider endpoints (including `OLLAMA_BASE_URL` and custom
`LLM_ROUTER_CONFIG` base URLs) and fixed third-party SDK endpoints are administrator-
controlled and do not use the pinned HTTP transport. Do not configure them to point to
untrusted or sensitive internal services.

---

## Using the dashboard

### 1. Create an account

Open `http://localhost:3000/login` → click **Sign up** → enter email + password.

### 2. Add a site

Go to **Sites** → **Add site** → describe what to monitor in plain English:

| Instruction example | Use case |
|---|---|
| `Monitor prices on hm.com men's section` | E-commerce pricing |
| `Watch for out-of-stock alerts on adidas.com` | E-commerce stock |
| `Track new directives on eur-lex.europa.eu` | Regulatory / compliance |
| `Monitor press releases on bbc.co.uk/news` | Press / media intelligence |
| `Watch competitor product launches on dyson.com` | Competitor intelligence |

Set an **alert threshold** (% change required to send an alert) and a **use case** tag.

### 3. Run a check

Click the **Play** button on any site card for an immediate check, or wait for the scheduler to run automatically based on the cron schedule.

### 4. View diffs

Click a site → **Change History** → select any detected change → see a side-by-side diff of exactly what changed between the two versions.

### 5. Live feed

The **Overview** page shows a real-time activity feed via Server-Sent Events — changes appear instantly without refreshing.

---

## Integrations

Configure per-site action credentials under **Integrations** in the dashboard (or via `PUT /api/integrations/sites/{id}`).

| Handler | Credential | What it does |
|---|---|---|
| Email | Gmail sender/recipient | HTML change alerts (default) |
| Slack | Webhook URL | Post change summaries to a channel |
| Notion | Integration token | Create a page per change |
| GitHub | Personal access token | Open an issue per change |
| n8n | Webhook URL | Trigger an n8n workflow |
| Webhook | URL + optional secret | POST a signed payload to any endpoint |

Credentials are **encrypted at rest** with a per-site key derived from `SECRET_KEY` (HMAC-SHA256), so one site's ciphertext cannot expose another's. The API only ever returns masked values.

Each site has an `actions_enabled` list (which handlers may fire) and an `integration_config` for handler-specific settings.

---

## Approval workflow

High-risk actions can require a human to approve them before they execute. This prevents automated pipelines from taking destructive or costly actions without review.

### Per-site policy

| Policy | Behavior |
|---|---|
| `never` | All actions run automatically |
| `high_risk` (default) | Actions with `risk_score >= 0.7` require approval |
| `always` | Every action requires approval |

When a run proposes an action that requires approval:

1. An `ApprovalRequest` is created with `status=pending`.
2. A notification (email + Slack, if configured) is sent summarizing the pending requests.
3. An admin (or the site owner) approves or rejects via the dashboard or `POST /api/approvals/{id}/approve`.
4. Pending requests older than `APPROVAL_TTL_HOURS` are lazily marked `expired`.

Approve calls claim the request with an atomic `pending → resolving` transition before executing the handler, so concurrent approvals cannot double-execute an action. Failed executions are recorded as `failed` (not `approved`) with the error surfaced in the API.

---

## MCP Server (Model Context Protocol)

The MCP server exposes all six action handlers (email, Slack, Notion, GitHub, n8n, webhook) to external AI agents (Claude Desktop, Cursor, VS Code) via the Model Context Protocol over HTTP+SSE.

### Start MCP Server

```bash
# For Docker Compose, set MCP_API_KEY in config/.env, then run:
docker compose up mcp

# For direct local startup, load the same config/.env:
python -m dotenv -f config/.env run -- python -m mcp.main
```

The server requires a non-empty MCP_API_KEY and runs on port 8001 with SSE transport
at `/mcp/sse`.
For `tools/list` and `tools/call`, clients must send both `X-API-Key` and
`Authorization: Bearer <access_token>`. Obtain the access token by logging in through
the existing REST `/auth/login` endpoint. The token's authenticated user, not a
caller-supplied user ID, determines monitor access. This project has no separate
tenant entity yet; access is based on `MonitorSite.user_id`. MCP callers can only
operate on their own monitors, and only actions enabled for that monitor can run.
Approval-required calls are saved as pending records and must be approved through the
existing approval workflow before execution.
REST access tokens expire after seven days; refresh the client token through the normal
login flow when it expires. The shared MCP key authenticates the MCP service but does
not identify a user by itself.

### MCP Client Configuration

For **Claude Desktop** (`claude_desktop_config.json`):
```json
{
  "mcpServers": {
    "monitor-agent": {
      "command": "npx",
      "args": [
        "mcp-remote",
        "http://localhost:8001/mcp/sse",
        "--header", "X-API-Key: ${MCP_API_KEY}",
        "--header", "Authorization: Bearer ${MONITOR_ACCESS_TOKEN}"
      ],
      "env": {
        "MCP_API_KEY": "your-mcp-api-key-here",
        "MONITOR_ACCESS_TOKEN": "access-token-from-auth-login"
      }
    }
  }
}
```

### Available Tools

| Tool | Description |
|---|---|
| `email` | Send an email alert |
| `slack` | Post to a Slack webhook |
| `notion` | Create a Notion page |
| `github` | Create a GitHub issue |
| `n8n` | Trigger an n8n webhook |
| `webhook` | POST to a generic webhook |

Tool calls are **site-scoped**, run through the **same approval policy** as the scheduler (high-risk calls require approval), and client-supplied payload fields are **sanitized** against a per-handler allow-list — handler-derived values (e.g. the site's encrypted webhook) always take precedence.

---

## API reference

The full interactive API documentation is available at `http://localhost:8000/docs` (Swagger UI) and `http://localhost:8000/redoc`.

### Authentication

```bash
# Register
curl -X POST http://localhost:8000/auth/register \
  -H "Content-Type: application/json" \
  -d '{"email": "you@co.com", "password": "yourpass"}'

# Login
curl -X POST http://localhost:8000/auth/login \
  -d "username=you@co.com&password=yourpass"

# Use the returned access_token as: Authorization: Bearer <token>
```

### Key endpoints

| Method | Endpoint | Description |
|---|---|---|
| `POST` | `/auth/register` | Create account |
| `POST` | `/auth/login` | Get JWT token |
| `GET` | `/api/monitor/sites` | List all your sites |
| `POST` | `/api/monitor/sites` | Add a new site |
| `PUT` | `/api/monitor/sites/{id}` | Update / pause a site |
| `DELETE` | `/api/monitor/sites/{id}` | Delete a site |
| `POST` | `/api/monitor/sites/{id}/trigger` | Run a check immediately |
| `GET` | `/api/monitor/sites/{id}/history` | Snapshots + change history |
| `GET` | `/api/monitor/changes/{id}/diff` | Full diff content for a change |
| `GET` | `/api/monitor/changes` | All changes (paginated) |
| `GET` | `/api/monitor/stats` | Aggregate KPIs |
| `GET` | `/api/monitor/stream?token=<jwt>` | SSE real-time event stream |
| `GET` | `/api/integrations/sites/{id}` | Get site integrations (masked) |
| `PUT` | `/api/integrations/sites/{id}` | Update site integrations + credentials |
| `GET` | `/api/approvals` | List approval requests (filter by status) |
| `POST` | `/api/approvals/{id}/approve` | Approve + execute an action |
| `POST` | `/api/approvals/{id}/reject` | Reject an action |
| `GET` | `/health` | Health check |

---

## Scheduling

Sites are scheduled using standard cron expressions stored in the database.

Default: `0 */6 * * *` (every 6 hours)

| Schedule | Cron expression |
|---|---|
| Every hour | `0 * * * *` |
| Every 6 hours | `0 */6 * * *` |
| Daily at 9am UTC | `0 9 * * *` |
| Twice daily | `0 9,18 * * *` |
| Weekdays at 8am | `0 8 * * 1-5` |

Update a site's schedule via the API:

```bash
curl -X PUT http://localhost:8000/api/monitor/sites/1 \
  -H "Authorization: Bearer <token>" \
  -H "Content-Type: application/json" \
  -d '{"schedule_cron": "0 9 * * 1-5"}'
```

`src/scheduler_db.py` reloads its DB job list every 30 seconds (plus runs a 10-minute fallback polling pass), so new sites added via the API are picked up automatically.

---

## Business use cases

### E-commerce clients

| Signal | Configuration |
|---|---|
| Competitor raises or lowers prices | `use_case: ecommerce_pricing`, threshold `1.0%` |
| Product goes out of stock | `use_case: ecommerce_stock`, threshold `0.5%` |
| New product launch | `use_case: competitor`, threshold `2.0%` |

**Measurable impact**: Detect a competitor price change 2–6 hours before it appears on price comparison engines. Respond before customers notice.

### Consulting clients

| Signal | Configuration |
|---|---|
| New EU regulation published | `use_case: regulatory`, threshold `0.5%` |
| Press release from tracked company | `use_case: press`, threshold `1.0%` |
| Market report updated | `use_case: competitor`, threshold `2.0%` |

**Measurable impact**: Regulatory alerts with full diff — exactly which paragraphs changed — without manually checking 20 sites per day.

---

## Running tests

```bash
source venv/bin/activate
python -m pytest -q
```

> The suite is hermetic — no live API keys or browsers needed. Set `MCP_API_KEY` if
> you run the MCP tests: `MCP_API_KEY=x pytest -q`.
> CI runs the same command on every push (see `.github/workflows/ci.yml`).

## Monitoring run schema rollout

Monitoring runs, per-site execution leases, and external action outcomes are stored
in the `monitoring_runs`, `monitoring_run_leases`, `action_executions`, and
`action_attempts` tables. Startup creates missing tables and applies the additive
action-execution schema migration for SQLite and PostgreSQL. The migration preserves
existing delivery records and adds retry policy and signed proposal-snapshot fields;
back up the database before deployment, then start the updated API or scheduler and
verify that the tables and retry columns are present. Previously scheduled retries
without a protected proposal are moved to `dead_letter` for manual review rather
than replayed using current configuration. Startup also adds nullable
`proposal_snapshot` and `proposal_signature` columns to `approval_requests`.
Existing pending approvals without a signed snapshot fail closed and must be
proposed again. Keep `SECRET_KEY` stable across restarts so saved approvals remain
verifiable.

Run records are created by `MonitoringOrchestrator`, used by the API and
`src/scheduler_db.py`. The older YAML/Google Sheets path (`src/scheduler.py` and
`main.MonitorAgent`) does not create `MonitoringRun` rows. Its email delivery
attempts are still recorded in `action_executions` using a deterministic legacy
correlation ID.

This repository does not yet have a general schema migration framework.
`create_all()` does not update existing tables, so future table changes still require
a reviewed migration. Do not delete `monitor.db` to resolve schema errors when it
contains user data.

Incomplete runs resume from their last committed stage after the per-site lease
expires. Failures before action dispatch can be retried without repeating completed
capture or analysis stages. If a process fails after action dispatch starts, the
provider outcome may be unknown; the run is held for manual review rather than
automatically repeating an action and risking duplicate delivery.
When a run is settled as failed during handler execution, its action execution and
active attempt are atomically marked `outcome_unknown`, and the execution claim is
cleared so a stale worker cannot overwrite the reconciliation result.

`action_executions` is the source of truth for outbound handler attempts, keyed
idempotently by run, site, optional detected change, and action type. It stores safe
outcome metadata and a signed, versioned proposal snapshot for eligible retries;
credential fields are encrypted, not stored in plaintext. `action_attempts` records
each attempt independently. By default, the API process (`ENABLE_EMBEDDED_WORKERS=true`)
owns the 15-second `action_retries`, `workflow_waits`, and `workflow_pending` workers
under a database-backed `embedded_workers` scheduler lease, while `src/scheduler_db.py`
runs monitoring schedules with standalone retries disabled (`ENABLE_STANDALONE_ACTION_RETRIES=false`).
Atomic database claims prevent workers from delivering the same attempt concurrently.
Retries use exponential backoff with jitter (30-second base,
30-minute cap), honor bounded `Retry-After` values, and stop after five attempts.
A `retry_scheduled` action is retried only when the persisted policy permits it and
the handler establishes a known-safe failure (currently HTTP 429 or a connection
timeout before delivery). Exhausted actions enter `dead_letter`.

SQLite connections created by the application enable foreign-key enforcement.
`ActionAttempt` is execution-dependent: deleting an execution intentionally deletes
its attempts through `ON DELETE CASCADE`, matching PostgreSQL. Admin site/user
deletion explicitly purges attempts as part of the full scoped data deletion.
Enabling enforcement does not remove orphan attempts already present in an existing
database; inspect those separately with SQLite's `PRAGMA foreign_key_check`.

No built-in provider currently advertises provider-side idempotency. Therefore a
timeout or server response with an uncertain outcome, and a worker interruption
during dispatch, becomes `outcome_unknown` for manual reconciliation rather than an
automatic replay. Monitoring actions and direct MCP actions use their persisted
signed proposal snapshots and may retry only known-safe failures; retries re-check
site ownership, active state, enabled actions, and the persisted context. MCP actions
do not require an unrelated monitoring change ID. Approval-gated actions use the
signed approval snapshot and remain resolving while eligible retries are scheduled;
the worker verifies both the approval and execution snapshots and finalizes the
approval only after a terminal outcome. Slack approval-notification retries are
limited to known-safe failures while the referenced approvals remain pending or
resolving and the configured destination is unchanged. Legacy email and approval-email notifications
are recorded but not retried because SMTP cannot establish idempotency or reliably
distinguish pre-send from post-send failures. Credential fields in snapshots are
encrypted with the site's token-encryption key, and altered, malformed, or outdated
snapshots fail closed. `NotificationLog` remains a legacy
notification/event table and is not dual-written by the action path, avoiding
competing delivery histories.

`ActionExecution` is authoritative for delivery status, with one record per logical
action and `action_attempts` retaining its attempt history. The `alert_sent` column
on `MonitorChange` is retained as a legacy email-success summary: successful email
completion updates it, while history responses derive the flag from execution
records and fall back to the stored value only when no delivery record exists.
History also returns each integration's status independently. `alerts_sent_this_week`
counts unique changes with a successful email (plus eligible legacy rows), while
the delivery counters report successful, failed/unknown, and pending actions
separately.

---

## Troubleshooting

| Error | Cause | Fix |
|---|---|---|
| `SMTPAuthenticationError` | Wrong Gmail App Password | Regenerate at Google Account → Security → App Passwords |
| `google.auth.exceptions.DefaultCredentialsError` | Missing credentials.json | Download service account key from Google Cloud Console |
| Site URL shows `null` in dashboard | AI hasn't parsed it yet | Click **Run now** — Groq will resolve the URL on first check |
| Changes detected but diff is empty | Content changed but lines are identical | Dynamic content (ads, timestamps) — increase threshold |
| `bcrypt` warning on startup | passlib/bcrypt version mismatch | Ensure `bcrypt==4.0.1` is installed (pinned in requirements-api.txt) |
| `no such column: monitor_sites.<x>` | DB schema predates a recent version | Back up the database and apply a reviewed schema migration; do not delete user data |

---

## License

MIT — see [LICENSE](LICENSE)
