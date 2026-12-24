"""FastAPI application entry point for Monitor Agent."""

import logging
import os
import threading
import uuid
from contextlib import asynccontextmanager
from fastapi import FastAPI
from apscheduler.schedulers.background import BackgroundScheduler

logger = logging.getLogger(__name__)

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
from api.routers.user_integrations import router as user_integrations_router
from api.routers.approvals import router as approvals_router
from api.routers.admin import router as admin_router
from api.routers.workflows import router as workflows_router
from api.routers.automation import router as automation_router
from core.actions.retry_worker import process_due_action_retries
from core.scheduler_lease import (
    EMBEDDED_WORKERS_LEASE_NAME,
    acquire_scheduler_lease,
    release_scheduler_lease,
    renew_scheduler_lease,
)
from core.workflow.runner import (
    process_due_workflow_waits,
    process_pending_workflow_runs,
)


EMBEDDED_LEASE_RETRY_SECONDS = 15.0


def _build_embedded_scheduler(lease_owner: str) -> BackgroundScheduler:
    sched = BackgroundScheduler(timezone="UTC")
    sched.add_job(
        process_due_action_retries,
        "interval",
        seconds=15,
        id="action_retries",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    sched.add_job(
        process_due_workflow_waits,
        "interval",
        seconds=15,
        id="workflow_waits",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    sched.add_job(
        process_pending_workflow_runs,
        "interval",
        seconds=15,
        id="workflow_pending",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    sched.add_job(
        renew_scheduler_lease,
        "interval",
        seconds=20,
        args=[EMBEDDED_WORKERS_LEASE_NAME, lease_owner],
        id="embedded_workers_lease_renew",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    return sched


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup: create tables if they don't exist
    init_db()
    enable_workers = os.getenv("ENABLE_EMBEDDED_WORKERS", "true").lower() == "true"
    app.state.retry_scheduler = None
    app.state.scheduler_lease_owner = None
    standby_stop = threading.Event()
    standby_thread: threading.Thread | None = None

    if enable_workers:
        candidate_owner = str(uuid.uuid4())
        if acquire_scheduler_lease(EMBEDDED_WORKERS_LEASE_NAME, candidate_owner):
            retry_scheduler = _build_embedded_scheduler(candidate_owner)
            retry_scheduler.start()
            app.state.retry_scheduler = retry_scheduler
            app.state.scheduler_lease_owner = candidate_owner
        else:
            logger.warning(
                "Embedded worker lease '%s' is currently held by another process; "
                "entering standby and retrying lease acquisition every %.0fs.",
                EMBEDDED_WORKERS_LEASE_NAME,
                EMBEDDED_LEASE_RETRY_SECONDS,
            )

            def _standby_acquire_loop() -> None:
                while not standby_stop.wait(EMBEDDED_LEASE_RETRY_SECONDS):
                    try:
                        acquired = acquire_scheduler_lease(
                            EMBEDDED_WORKERS_LEASE_NAME, candidate_owner
                        )
                    except Exception:
                        logger.exception(
                            "Failed while polling for embedded worker lease '%s'",
                            EMBEDDED_WORKERS_LEASE_NAME,
                        )
                        continue
                    if acquired:
                        if standby_stop.is_set():
                            release_scheduler_lease(
                                EMBEDDED_WORKERS_LEASE_NAME, candidate_owner
                            )
                            return
                        sched = _build_embedded_scheduler(candidate_owner)
                        sched.start()
                        app.state.retry_scheduler = sched
                        app.state.scheduler_lease_owner = candidate_owner
                        logger.info(
                            "Acquired embedded worker lease '%s' after standby; started BackgroundScheduler.",
                            EMBEDDED_WORKERS_LEASE_NAME,
                        )
                        return

            standby_thread = threading.Thread(
                target=_standby_acquire_loop,
                name="embedded-worker-lease-standby",
                daemon=True,
            )
            standby_thread.start()
    try:
        yield
    finally:
        standby_stop.set()
        if standby_thread is not None:
            standby_thread.join(timeout=2.0)
        active_scheduler = getattr(app.state, "retry_scheduler", None)
        active_owner = getattr(app.state, "scheduler_lease_owner", None)
        if active_scheduler is not None and getattr(active_scheduler, "running", False):
            active_scheduler.shutdown(wait=False)
        if active_owner is not None:
            release_scheduler_lease(EMBEDDED_WORKERS_LEASE_NAME, active_owner)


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
app.include_router(user_integrations_router)
app.include_router(approvals_router)
app.include_router(admin_router)
app.include_router(workflows_router)
app.include_router(automation_router)


@app.get("/health")
def health():
    return {"status": "ok", "service": "monitor-agent"}
