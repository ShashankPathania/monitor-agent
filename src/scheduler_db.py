#!/usr/bin/env python3
"""
DB-backed scheduler for Monitor Agent.
Reads active sites from the database (not sites.yaml) and schedules
them using their schedule_cron field.

Run standalone:
    python src/scheduler_db.py

Or alongside the API server (the API uses FastAPI background tasks for
manual triggers; this process handles the scheduled runs).
"""

import os
import sys
import logging
from pathlib import Path
from datetime import datetime
from typing import Optional

project_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(project_root))

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy.orm import Session

from db.base import SessionLocal, init_db
from db.models import MonitorSite, User
from core.monitor_service import run_monitor_for_site
from core.platform_settings import is_global_automation_paused
from core.actions.retry_worker import process_due_action_retries

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("SchedulerDB")


def check_site(site_id: int, db: Optional[Session] = None):
    """
    Job function called by APScheduler.
    Opens its own DB session when not provided, runs the monitor cycle, closes session.
    """
    owns_session = db is None
    session = db or SessionLocal()
    try:
        if is_global_automation_paused(session):
            logger.info(f"[site {site_id}] Platform global automation pause active — skipping scheduled check.")
            return
        site = (
            session.query(MonitorSite)
            .filter(
                MonitorSite.id == site_id,
                MonitorSite.active == True,
                MonitorSite.archived_at.is_(None),
            )
            .first()
        )
        if not site:
            logger.warning(f"Site {site_id} not found or inactive — skipping.")
            return
        owner = session.query(User).filter(User.id == site.user_id).first()
        if owner is not None and owner.automation_paused:
            logger.info(f"[site {site_id}] Global automation pause active for user {site.user_id} — skipping scheduled check.")
            return
        logger.info(f"[site {site_id}] Running scheduled check: {site.instruction[:60]}")
        result = run_monitor_for_site(site, session)
        if result.get("success"):
            logger.info(
                f"[site {site_id}] Orchestrated run {result.get('run_id')} | change_detected={result['change_detected']} | alert_sent={result['alert_sent']}"
            )
        else:
            logger.error(f"[site {site_id}] Check failed: {result['error']}")
    finally:
        if owns_session:
            session.close()


def check_all_sites():
    """
    Fallback job that checks all active sites whose last_checked_at is stale.
    Useful if a site's cron is not yet registered (e.g. added via API after scheduler start).
    Runs every 10 minutes.
    """
    db = SessionLocal()
    try:
        if is_global_automation_paused(db):
            logger.info("Platform global automation pause active — skipping polling check.")
            return
        sites = (
            db.query(MonitorSite)
            .filter(MonitorSite.active == True, MonitorSite.archived_at.is_(None))
            .all()
        )
        logger.info(f"Polling check: {len(sites)} active sites.")
        for site in sites:
            owner = db.query(User).filter(User.id == site.user_id).first()
            if owner is not None and owner.automation_paused:
                continue
            run_monitor_for_site(site, db)
    finally:
        db.close()


def load_jobs(scheduler: BlockingScheduler, db: Optional[Session] = None):
    """Sync APScheduler site_* jobs with active MonitorSite rows, pruning stale jobs."""
    owns_session = db is None
    session = db or SessionLocal()
    try:
        sites = (
            session.query(MonitorSite)
            .filter(MonitorSite.active == True, MonitorSite.archived_at.is_(None))
            .all()
        )
        active_job_ids = {f"site_{site.id}" for site in sites}

        # Prune stale site_* jobs whose MonitorSite was deactivated or deleted.
        for job in list(scheduler.get_jobs()):
            job_id = getattr(job, "id", "") or ""
            if job_id.startswith("site_") and job_id not in active_job_ids:
                try:
                    scheduler.remove_job(job_id)
                    logger.info(f"Removed stale job '{job_id}'")
                except Exception as exc:
                    logger.warning(f"Failed to remove stale job '{job_id}': {exc}")

        for site in sites:
            cron = site.schedule_cron or "0 */6 * * *"
            job_id = f"site_{site.id}"
            try:
                scheduler.remove_job(job_id)
            except Exception:
                pass
            try:
                if cron.lower().startswith("interval:"):
                    amount, unit = cron.split(":", 1)[1][:-1], cron[-1].lower()
                    value = int(amount)
                    interval_kwargs = {"seconds": value} if unit == "s" else (
                        {"minutes": value} if unit == "m" else {"hours": value}
                    )
                    trigger = IntervalTrigger(**interval_kwargs)
                else:
                    parts = cron.split()
                    if len(parts) != 5:
                        raise ValueError("cron schedules must contain five fields")
                    trigger = CronTrigger(
                        minute=parts[0],
                        hour=parts[1],
                        day=parts[2],
                        month=parts[3],
                        day_of_week=parts[4],
                    )
                scheduler.add_job(
                    check_site,
                    trigger=trigger,
                    args=[site.id],
                    id=job_id,
                    name=site.instruction[:60],
                    replace_existing=True,
                )
                logger.info(f"Scheduled site {site.id} with cron '{cron}': {site.instruction[:60]}")
            except Exception as e:
                logger.error(f"Failed to schedule site {site.id}: {e}")
    finally:
        if owns_session:
            session.close()


def build_scheduler(
    *,
    scheduler: Optional[BlockingScheduler] = None,
    enable_action_retries: Optional[bool] = None,
    db: Optional[Session] = None,
) -> BlockingScheduler:
    """Create and configure the DB monitoring scheduler.

    Action retries are owned by the FastAPI lifespan worker (api/main.py) by
    default. Pass enable_action_retries=True or set
    ENABLE_STANDALONE_ACTION_RETRIES=true only when running standalone without API.
    """
    sched = scheduler or BlockingScheduler(timezone="UTC")
    load_jobs(sched, db=db)

    sched.add_job(
        load_jobs,
        "interval",
        seconds=30,
        args=[sched],
        id="reload_jobs",
        name="Reload site jobs",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )

    if enable_action_retries is None:
        enable_action_retries = (
            os.getenv("ENABLE_STANDALONE_ACTION_RETRIES", "false").lower() == "true"
        )
    if enable_action_retries:
        sched.add_job(
            process_due_action_retries,
            "interval",
            seconds=15,
            id="action_retries",
            name="Process due action retries",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
    return sched


def main():
    logger.info("=" * 60)
    logger.info("Monitor Agent DB Scheduler starting")
    logger.info("=" * 60)

    init_db()
    scheduler = build_scheduler()

    logger.info("\nScheduler running... Press Ctrl+C to stop.")
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        logger.info("Scheduler stopped.")
    finally:
        try:
            if getattr(scheduler, "running", False):
                scheduler.shutdown(wait=False)
        except Exception:
            pass


if __name__ == "__main__":
    main()
