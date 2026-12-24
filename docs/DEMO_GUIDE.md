# Monitor Agent — Demonstration Guide

## 1. Prerequisites
- Python 3.11+ with `venv` (`pip install -r requirements.txt -r requirements-api.txt`)
- Node.js 20+ in `frontend/` (`npm install`)
- `config/.env` copied from `config/.env.example` (set `SECRET_KEY` and `MCP_API_KEY` for local API/MCP)

## 2. Quick Offline End-to-End Demo
Run the isolated demonstration script (uses a temporary SQLite DB, mocked `LLMRouter`, and simulated Slack handler; never modifies `monitor.db`):

```powershell
.\venv\Scripts\python.exe scripts/demo_e2e.py
```

Expected output:
- `[1] WorkflowRun created: ... (status=pending)`
- `[2] WorkflowRun paused for approval: status=waiting`
- `[3] WorkflowRun after approval: status=completed, slack_sent=1`
- `DEMO_E2E_SUCCESS`

## 3. Starting the Full Stack Locally
1. **Backend API:**
   ```powershell
   .\venv\Scripts\python.exe -m uvicorn api.main:app --host 127.0.0.1 --port 8000 --reload
   ```
2. **Frontend Dashboard:**
   ```powershell
   cd frontend
   npm run dev
   ```
3. Open `http://localhost:3000`, sign up, and explore:
   - **Sites** (`/sites`) — add a monitored URL
   - **Integrations** (`/integrations`) — enable/configure per-site handlers
   - **Workflows** (`/workflows`) — build, save draft, publish, and run workflows
   - **Approvals** (`/approvals`) — approve or reject pending actions
   - **Run Inspector** (`/workflows/runs/[runId]`) — inspect per-node execution and outputs

## 4. Mocked vs. Real Integrations
- `scripts/demo_e2e.py` uses a **simulated** Slack handler and **mocked** `LLMRouter`.
- Live `email`, `slack`, `notion`, `github`, `n8n`, and `webhook` deliveries require real credentials configured in `config/.env` or `/integrations`.
