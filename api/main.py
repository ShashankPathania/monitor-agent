"""FastAPI application entry point for Monitor Agent."""

import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI
from apscheduler.schedulers.background import BackgroundScheduler

# Configure root logger so all modules (monitor_service, etc.) output to stdout
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
from fastapi.middleware.cors import CORSMiddleware

from db.base import init_db
from api.auth.router import router as auth_router
from api.routers.monitor import router as monitor_router
from api.routers.integrations import router as integrations_router
from api.routers.approvals import router as approvals_router
from api.routers.admin import router as admin_router
from core.actions.retry_worker import process_due_action_retries


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup: create tables if they don't exist
    init_db()
    retry_scheduler = BackgroundScheduler(timezone="UTC")
    retry_scheduler.add_job(
        process_due_action_retries,
        "interval",
        seconds=15,
        id="action_retries",
        max_instances=1,
        coalesce=True,
    )
    retry_scheduler.start()
    app.state.retry_scheduler = retry_scheduler
    try:
        yield
    finally:
        retry_scheduler.shutdown(wait=False)


app = FastAPI(
    title="Monitor Agent API",
    description="Enterprise website change monitoring with AI-powered alerts",
    version="2.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth_router)
app.include_router(monitor_router)
app.include_router(integrations_router)
app.include_router(approvals_router)
app.include_router(admin_router)


@app.get("/health")
def health():
    return {"status": "ok", "service": "monitor-agent"}
