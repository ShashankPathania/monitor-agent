# Scheduling & Background Workers Architecture — Monitor Agent

Monitor Agent splits scheduled website checks and background workflow/retry workers across **two dedicated runtime processes** coordinated via the shared database (`DATABASE_URL`, SQLite by default or PostgreSQL in production).

---

## 1. Active Scheduler & Worker Processes

| Process | Entrypoint | Responsibility | Default Worker Ownership |
|---|---|---|---|
| **API Server** | `python -m uvicorn api.main:app --host 0.0.0.0 --port 8000` | HTTP/SSE API + embedded `BackgroundScheduler` (15s interval) | Owns **`action_retries`**, **`workflow_waits`**, **`workflow_pending`**, and **`embedded_workers_lease_renew`** when `ENABLE_EMBEDDED_WORKERS=true` (default). Guarded by the DB-backed `scheduler_leases` (`embedded_workers`) leader lease. |
| **DB Monitoring Scheduler** | `python src/scheduler_db.py` | Cron and interval monitoring checks for active `MonitorSite` rows | Owns **`site_<id>`** jobs, **`reload_jobs`** (30s stale-job pruning & reload), and **`check_all_sites`** (10m fallback poll). Does **not** register `action_retries` unless `ENABLE_STANDALONE_ACTION_RETRIES=true`. |
| **Legacy YAML Scheduler** *(deprecated)* | `python src/scheduler.py` | Legacy `config/sites.yaml` + `main.MonitorAgent` runner | **Disabled by default** (`ALLOW_LEGACY_YAML_SCHEDULER=false`). Raises `RuntimeError` unless explicitly opted in. |

---

## 2. Environment Flags Controlling Scheduler Startup

| Variable | Default | Where Checked | Effect |
|---|---|---|---|
| `ENABLE_EMBEDDED_WORKERS` | `"true"` | [`api/main.py`](../api/main.py) | Enables embedded `action_retries`, `workflow_waits`, and `workflow_pending` polling inside FastAPI lifespan (protected by `embedded_workers` DB lease). Set `"false"` on scaled HTTP-only API workers. |
| `ENABLE_STANDALONE_ACTION_RETRIES` | `"false"` | [`src/scheduler_db.py`](../src/scheduler_db.py) | Enables `action_retries` inside `scheduler_db.py` **only** when running standalone without an active API embedded worker. Keep `"false"` whenever any API instance runs with `ENABLE_EMBEDDED_WORKERS=true`. |
| `ALLOW_LEGACY_YAML_SCHEDULER` | `"false"` | [`src/scheduler.py`](../src/scheduler.py) | Must be `"true"` to launch the legacy YAML scheduler. Never enable alongside `src/scheduler_db.py`. |
| `DATABASE_URL` | `sqlite:///./monitor.db` | [`db/base.py`](../db/base.py) | Database connection shared by API, scheduler, and pause/lease tables (`platform_settings`, `scheduler_leases`, `monitoring_run_leases`). |

---

## 3. Safe Startup Configurations

### A. Local Development (Single-Worker API + Dedicated DB Scheduler)

Terminal 1 — API & embedded workflow/retry workers:
```powershell
python -m uvicorn api.main:app --host 127.0.0.1 --port 8000 --reload
```

Terminal 2 — DB monitoring scheduler (for scheduled site checks):
```powershell
python src/scheduler_db.py
```

*(Note: Manual `POST /api/monitor/sites` baseline runs and `POST /api/monitor/sites/{id}/trigger` work with only Terminal 1 running, as do manual workflows, retries, and wait-node resumptions.)*

### B. Multi-Worker / Scaled API Deployment (Production)

Do **not** run multiple embedded worker loops across scaled API workers (`--workers > 1`):
1. Run **one** single-worker API leader (or dedicated single-worker API container) with `ENABLE_EMBEDDED_WORKERS=true`.
2. Run scaled HTTP API workers/replicas with **`ENABLE_EMBEDDED_WORKERS=false`**:
   ```bash
   ENABLE_EMBEDDED_WORKERS=false python -m uvicorn api.main:app --host 0.0.0.0 --port 8000 --workers 4
   ```
3. Run **one** `python src/scheduler_db.py` instance with `ENABLE_STANDALONE_ACTION_RETRIES=false`.
4. Use PostgreSQL (`DATABASE_URL=postgresql://...`) rather than SQLite when running multiple containers/processes in production.

In Docker Compose ([`docker-compose.yml`](../docker-compose.yml)):
- Default single-worker stack: `docker compose up -d` starts `api` (`ENABLE_EMBEDDED_WORKERS=true`), `scheduler` (`python src/scheduler_db.py`, `ENABLE_STANDALONE_ACTION_RETRIES=false`), `mcp`, and `frontend`.
- Multi-worker HTTP profile: `docker compose --profile multiworker up -d` additionally starts `api-scaled` (`--workers 4`, `ENABLE_EMBEDDED_WORKERS=false`).

Even if `--workers N` is started accidentally with `ENABLE_EMBEDDED_WORKERS=true`, [`api/main.py`](../api/main.py) acquires the `scheduler_leases` row (`lease_name="embedded_workers"`) in [`core/scheduler_lease.py`](../core/scheduler_lease.py) so at most one process starts the embedded `BackgroundScheduler` while other workers log a warning and skip scheduler startup.

---

## 4. Combinations That Must NOT Be Started Simultaneously

- **Do NOT** run `src/scheduler.py` (`ALLOW_LEGACY_YAML_SCHEDULER=true`) alongside `src/scheduler_db.py` — both schedule site checks and will trigger duplicate scrapes/notifications.
- **Do NOT** run multiple replicas of `src/scheduler_db.py` — each process maintains an in-memory `BlockingScheduler` for `MonitorSite` cron ticks.
- **Do NOT** enable `ENABLE_STANDALONE_ACTION_RETRIES=true` on `src/scheduler_db.py` while an API process runs with `ENABLE_EMBEDDED_WORKERS=true` — it causes redundant retry polling against `action_executions`.
- **Do NOT** run multiple Uvicorn workers (`--workers > 1`) on SQLite under heavy concurrent writes; disable embedded workers (`ENABLE_EMBEDDED_WORKERS=false`) on scaled HTTP workers and use PostgreSQL for multi-instance production scaling.

---

## 5. Pause & Lifecycle Semantics Across Processes

- **Platform-Wide Kill Switch (`PlatformSettings.global_automation_paused`)**: Controlled only by admins (`/api/admin/automation/{pause-all,resume-all}` or `/admin/automations` UI). Stored in the database and read on every worker tick/node boundary across `api`, `scheduler_db`, and `MonitoringOrchestrator`. Does not modify individual `MonitorSite.active` or `WorkflowDefinition.enabled` flags.
- **User-Level Global Pause (`User.automation_paused`)**: Scoped per user account (`/api/automation/{pause-all,resume-all}` or `/automations` UI).
- **Manual Runs**: `POST /api/workflows/{id}/run`, `POST /api/monitor/sites`, and `POST /api/monitor/sites/{id}/trigger` remain executable during automatic pause so operators can test workflows/sites manually (automatic `site_change` triggers from manual scrapes still respect pause controls).
