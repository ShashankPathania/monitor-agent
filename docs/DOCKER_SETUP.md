# Docker & Docker Compose Setup Guide

## Architecture & Services

| Service | Port | Purpose |
| --- | --- | --- |
| `backend` | `8000` | FastAPI API (`--workers 1`) + embedded APScheduler (`action_retries`, `workflow_waits`, `workflow_pending`, `embedded_workers_lease_renew`) |
| `monitoring-scheduler` | — | Runs `python src/scheduler_db.py` (DB-backed site monitoring scheduler; `ALLOW_LEGACY_YAML_SCHEDULER=false`) |
| `frontend` | `3000` | Next.js standalone production server (`NEXT_PUBLIC_API_URL=http://localhost:8000` for browser requests) |
| `mcp` *(optional profile `mcp`)* | `8001` | MCP server (`mcp.main:app`) |
| `test-site` *(optional profile `devtest`)* | `9000` | Serves `./monitor-test.html` on port `9000` |

All services share the dedicated `monitor_net` bridge network, and `backend` + `monitoring-scheduler` share the persistent `db_data` Docker volume mounted at `/data` (`sqlite:////data/monitor.db` with SQLite WAL mode and 5s busy timeout).

---

## Common Commands

Start the full stack:
```powershell
docker compose up --build -d
```

Check container status and health:
```powershell
docker compose ps
```

Follow logs:
```powershell
docker compose logs -f
docker compose logs -f backend
docker compose logs -f monitoring-scheduler
docker compose logs -f frontend
```

Rebuild and restart a single service:
```powershell
docker compose up --build -d backend
```

Inspect backend health directly:
```powershell
Invoke-RestMethod http://localhost:8000/health
```

Stop the stack **while preserving `db_data` database persistence**:
```powershell
docker compose down
```
*(Never use `docker compose down -v` for normal shutdowns, as `-v` deletes named volumes.)*

---

## Google OAuth & Browser Configuration

- Browser requests use `NEXT_PUBLIC_API_URL=http://localhost:8000` (baked at frontend build time).
- Keep `FRONTEND_APP_URL=http://localhost:3000`.
- Register both Google OAuth callback URIs in Google Cloud Console:
  - `http://localhost:8000/api/user-integrations/google_sheets/oauth/callback`
  - `http://localhost:8000/api/user-integrations/gmail/oauth/callback`
- Ensure `config/.env` contains `USER_INTEGRATION_ENCRYPTION_KEY`, `GOOGLE_OAUTH_CLIENT_ID`, and `GOOGLE_OAUTH_CLIENT_SECRET` (secrets are loaded at runtime via `env_file` and never baked into images).

---

## Local Test Website (`monitor-test.html`) & SSRF Protection

- `LocalDevScraper` (`src/modules/local_scraper.py`) strictly permits **only loopback destinations** (`localhost` / `127.0.0.1` / `::1`) plus the narrowly scoped Docker development exception `http://test-site:9000` when `ENV=development` and `ALLOW_LOCAL_DEV_MONITORING=true` are set and `http://test-site:9000` is in `LOCAL_DEV_MONITOR_ORIGINS`.
- Arbitrary private IPs (`10.x`, `172.16.x`, `192.168.x`), cloud metadata (`169.254.169.254`), other ports on `test-site`, and other Docker service hostnames remain blocked by SSRF protections, and redirects remain disabled.
- Start the stack with the optional test site enabled:
  ```powershell
  docker compose --profile devtest up --build -d
  ```
- When monitoring from inside Docker Compose, use the Docker-internal test website URL:
  ```text
  http://test-site:9000/monitor-test.html
  ```
- From your host browser, you can still view the same test page at `http://localhost:9000/monitor-test.html`.

### Deterministic Demo Product (`demo-product.html`)

- A structured `schema.org` `Product` / `Offer` demo page (`DemoTech Wireless Headphones`, SKU `DT-WH-001`, initial price `199.99 USD`, `InStock`) is served on the same `devtest` `test-site` container:
  - **Host browser URL:** `http://localhost:9000/demo-product.html`
  - **Docker scheduler / backend monitor URL:** `http://test-site:9000/demo-product.html`
- Change or restore the demo product state deterministically (visible immediately to both browser and Docker `monitoring-scheduler`):
  ```powershell
  # Drop price to $189.99 USD (-5.00%)
  .\venv\Scripts\python.exe scripts/demo_product.py drop

  # Drop price to $189.99 USD and set availability to OutOfStock
  .\venv\Scripts\python.exe scripts/demo_product.py out-of-stock

  # Restore initial state ($199.99 USD, InStock)
  .\venv\Scripts\python.exe scripts/demo_product.py reset

  # Inspect current state
  .\venv\Scripts\python.exe scripts/demo_product.py status
  ```
