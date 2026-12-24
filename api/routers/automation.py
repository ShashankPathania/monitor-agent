"""User-scoped background automation lifecycle overview and global pause/resume endpoints."""

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from api.deps import get_current_user, get_db
from core.platform_settings import is_global_automation_paused
from core.workflow.runner import sanitize_error_message
from db.models import (
    MonitorSite,
    MonitoringRun,
    User,
    WorkflowDefinition,
    WorkflowRun,
    WorkflowVersion,
)

router = APIRouter(prefix="/api/automation", tags=["automation"])


class GlobalPauseOut(BaseModel):
    automation_paused: bool


class AutomationMonitorOut(BaseModel):
    id: int
    name: str
    url: Optional[str] = None
    active: bool
    schedule_cron: str
    last_checked_at: Optional[datetime] = None


class AutomationWorkflowOut(BaseModel):
    id: int
    name: str
    enabled: bool
    site_id: Optional[int] = None
    trigger_type: str
    schedule_cron: Optional[str] = None


class AutomationWorkflowRunOut(BaseModel):
    id: int
    run_id: str
    workflow_id: int
    workflow_name: Optional[str] = None
    status: str
    trigger_type: str
    created_at: datetime
    updated_at: datetime
    resume_at: Optional[datetime] = None
    error_message: Optional[str] = None


class AutomationMonitoringRunOut(BaseModel):
    run_id: str
    site_id: int
    site_name: str
    status: str
    created_at: datetime
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    updated_at: datetime


class AutomationOverviewOut(BaseModel):
    automation_paused: bool
    platform_global_paused: bool = False
    monitors: list[AutomationMonitorOut]
    workflows: list[AutomationWorkflowOut]
    workflow_runs: list[AutomationWorkflowRunOut]
    monitoring_runs: list[AutomationMonitoringRunOut]


@router.get("/overview", response_model=AutomationOverviewOut)
def get_automation_overview(
    runs_limit: int = Query(default=25, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    all_user_sites = (
        db.query(MonitorSite)
        .filter(MonitorSite.user_id == current_user.id)
        .order_by(MonitorSite.id.desc())
        .all()
    )
    sites = [s for s in all_user_sites if s.archived_at is None]
    site_name_by_id = {
        s.id: (s.url or s.instruction[:80]) for s in all_user_sites
    }

    workflows = (
        db.query(WorkflowDefinition)
        .filter(WorkflowDefinition.user_id == current_user.id)
        .order_by(WorkflowDefinition.id.desc())
        .all()
    )
    version_ids = [w.current_version_id for w in workflows if w.current_version_id is not None]
    versions_by_id: dict[int, WorkflowVersion] = {}
    if version_ids:
        versions_by_id = {
            v.id: v
            for v in db.query(WorkflowVersion)
            .filter(WorkflowVersion.id.in_(version_ids))
            .all()
        }
    wf_name_by_id = {w.id: w.name for w in workflows}

    wf_items: list[AutomationWorkflowOut] = []
    for w in workflows:
        ver = versions_by_id.get(w.current_version_id) if w.current_version_id else None
        trigger = ((ver.definition_json or {}).get("trigger") or {}) if ver else {}
        wf_items.append(
            AutomationWorkflowOut(
                id=w.id,
                name=w.name,
                enabled=w.enabled,
                site_id=w.site_id,
                trigger_type=str(trigger.get("type") or "manual"),
                schedule_cron=trigger.get("schedule_cron"),
            )
        )

    wf_runs = (
        db.query(WorkflowRun)
        .filter(WorkflowRun.user_id == current_user.id)
        .order_by(WorkflowRun.created_at.desc())
        .limit(runs_limit)
        .all()
    )

    mon_runs = (
        db.query(MonitoringRun)
        .join(MonitorSite, MonitoringRun.site_id == MonitorSite.id)
        .filter(MonitorSite.user_id == current_user.id)
        .order_by(MonitoringRun.created_at.desc())
        .limit(runs_limit)
        .all()
    )

    return AutomationOverviewOut(
        automation_paused=bool(current_user.automation_paused),
        platform_global_paused=is_global_automation_paused(db),
        monitors=[
            AutomationMonitorOut(
                id=s.id,
                name=site_name_by_id[s.id],
                url=s.url,
                active=s.active,
                schedule_cron=s.schedule_cron,
                last_checked_at=s.last_checked_at,
            )
            for s in sites
        ],
        workflows=wf_items,
        workflow_runs=[
            AutomationWorkflowRunOut(
                id=r.id,
                run_id=r.run_id,
                workflow_id=r.workflow_id,
                workflow_name=wf_name_by_id.get(r.workflow_id),
                status=r.status,
                trigger_type=r.trigger_type,
                created_at=r.created_at,
                updated_at=r.updated_at,
                resume_at=r.resume_at,
                error_message=sanitize_error_message(r.error_message),
            )
            for r in wf_runs
        ],
        monitoring_runs=[
            AutomationMonitoringRunOut(
                run_id=mr.run_id,
                site_id=mr.site_id,
                site_name=site_name_by_id.get(mr.site_id, f"Site {mr.site_id}"),
                status=mr.status,
                created_at=mr.created_at,
                started_at=mr.started_at,
                completed_at=mr.completed_at,
                updated_at=mr.updated_at,
            )
            for mr in mon_runs
        ],
    )


@router.post("/pause-all", response_model=GlobalPauseOut)
def pause_all_automations(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    current_user.automation_paused = True
    db.commit()
    db.refresh(current_user)
    return GlobalPauseOut(automation_paused=bool(current_user.automation_paused))


@router.post("/resume-all", response_model=GlobalPauseOut)
def resume_all_automations(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    current_user.automation_paused = False
    db.commit()
    db.refresh(current_user)
    return GlobalPauseOut(automation_paused=bool(current_user.automation_paused))
