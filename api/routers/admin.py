"""Local administrator endpoints for cleaning test accounts and schedules."""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from api.deps import get_current_user, get_db
from core.platform_settings import (
    get_or_create_platform_settings,
    set_global_automation_paused,
)
from db.models import (
    ActionExecutionStatus,
    ApprovalRequest,
    ActionAttempt,
    ActionExecution,
    AuditLog,
    MonitorSite,
    NotificationLog,
    User,
    WorkflowDefinition,
    WorkflowRun,
    WorkflowRunStatus,
)

router = APIRouter(prefix="/api/admin", tags=["admin"])


def require_admin(user: User = Depends(get_current_user)) -> User:
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Administrator access required")
    return user


def _delete_site_records(db: Session, site_id: int) -> None:
    """Explicitly purge dependent attempt history as part of monitor deletion."""
    db.query(NotificationLog).filter(NotificationLog.site_id == site_id).delete(
        synchronize_session=False
    )
    execution_ids = select(ActionExecution.id).where(
        ActionExecution.site_id == site_id
    )
    db.execute(
        delete(ActionAttempt).where(
            ActionAttempt.action_execution_id.in_(execution_ids)
        )
    )
    db.query(ActionExecution).filter(
        ActionExecution.site_id == site_id
    ).delete(
        synchronize_session=False
    )
    db.query(ApprovalRequest).filter(ApprovalRequest.site_id == site_id).delete(
        synchronize_session=False
    )
    db.query(AuditLog).filter(AuditLog.site_id == site_id).delete(
        synchronize_session=False
    )


class AdminUserOut(BaseModel):
    id: int
    email: str
    role: str
    is_active: bool
    created_at: datetime
    site_count: int


class AdminSiteOut(BaseModel):
    id: int
    user_id: int
    user_email: str
    instruction: str
    schedule_cron: str
    active: bool
    last_checked_at: datetime | None


@router.get("/users", response_model=list[AdminUserOut])
def list_users(
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
):
    users = db.query(User).order_by(User.created_at.desc()).all()
    return [
        AdminUserOut(
            id=user.id,
            email=user.email,
            role=user.role,
            is_active=user.is_active,
            created_at=user.created_at,
            site_count=db.query(MonitorSite).filter(MonitorSite.user_id == user.id).count(),
        )
        for user in users
    ]


@router.get("/sites", response_model=list[AdminSiteOut])
def list_all_sites(
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
):
    rows = (
        db.query(MonitorSite, User.email)
        .join(User, User.id == MonitorSite.user_id)
        .order_by(MonitorSite.created_at.desc())
        .all()
    )
    return [
        AdminSiteOut(
            id=site.id,
            user_id=site.user_id,
            user_email=email,
            instruction=site.instruction,
            schedule_cron=site.schedule_cron,
            active=site.active,
            last_checked_at=site.last_checked_at,
        )
        for site, email in rows
    ]


@router.delete("/sites/{site_id}", status_code=204)
def delete_any_site(
    site_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
):
    site = db.query(MonitorSite).filter(MonitorSite.id == site_id).first()
    if site is None:
        raise HTTPException(status_code=404, detail="Monitor not found")
    _delete_site_records(db, site.id)
    db.delete(site)
    db.commit()


@router.delete("/users/{user_id}", status_code=204)
def delete_user(
    user_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    if user_id == admin.id:
        raise HTTPException(status_code=400, detail="The current administrator cannot delete itself")
    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")

    # Remove rows whose foreign keys do not have database-level cascades before
    # deleting the user and their monitor-site relationship tree.
    db.query(NotificationLog).filter(NotificationLog.user_id == user_id).delete(synchronize_session=False)
    db.query(ApprovalRequest).filter(ApprovalRequest.user_id == user_id).delete(synchronize_session=False)
    for site in db.query(MonitorSite).filter(MonitorSite.user_id == user_id).all():
        _delete_site_records(db, site.id)
        db.delete(site)
    db.delete(user)
    db.commit()


# ---------------------------------------------------------------------------
# Platform-Wide Global Automation Control (Admin-only)
# ---------------------------------------------------------------------------

class AdminAutomationStatusOut(BaseModel):
    global_automation_paused: bool
    updated_at: datetime
    active_monitors_count: int
    total_monitors_count: int
    enabled_workflows_count: int
    total_workflows_count: int
    pending_workflow_runs_count: int
    waiting_workflow_runs_count: int
    running_workflow_runs_count: int
    retry_scheduled_actions_count: int
    users_paused_count: int


def _build_admin_automation_status(db: Session) -> AdminAutomationStatusOut:
    settings_row = get_or_create_platform_settings(db)
    return AdminAutomationStatusOut(
        global_automation_paused=bool(settings_row.global_automation_paused),
        updated_at=settings_row.updated_at,
        active_monitors_count=db.query(MonitorSite).filter(MonitorSite.active.is_(True), MonitorSite.archived_at.is_(None)).count(),
        total_monitors_count=db.query(MonitorSite).filter(MonitorSite.archived_at.is_(None)).count(),
        enabled_workflows_count=db.query(WorkflowDefinition).filter(WorkflowDefinition.enabled.is_(True)).count(),
        total_workflows_count=db.query(WorkflowDefinition).count(),
        pending_workflow_runs_count=db.query(WorkflowRun).filter(WorkflowRun.status == WorkflowRunStatus.PENDING.value).count(),
        waiting_workflow_runs_count=db.query(WorkflowRun).filter(WorkflowRun.status == WorkflowRunStatus.WAITING.value).count(),
        running_workflow_runs_count=db.query(WorkflowRun).filter(WorkflowRun.status == WorkflowRunStatus.RUNNING.value).count(),
        retry_scheduled_actions_count=db.query(ActionExecution).filter(ActionExecution.status == ActionExecutionStatus.RETRY_SCHEDULED.value).count(),
        users_paused_count=db.query(User).filter(User.automation_paused.is_(True)).count(),
    )


@router.get("/automation/status", response_model=AdminAutomationStatusOut)
def get_admin_automation_status(
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
):
    return _build_admin_automation_status(db)


@router.post("/automation/pause-all", response_model=AdminAutomationStatusOut)
def admin_pause_all_automation(
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
):
    set_global_automation_paused(db, True)
    return _build_admin_automation_status(db)


@router.post("/automation/resume-all", response_model=AdminAutomationStatusOut)
def admin_resume_all_automation(
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
):
    set_global_automation_paused(db, False)
    return _build_admin_automation_status(db)
