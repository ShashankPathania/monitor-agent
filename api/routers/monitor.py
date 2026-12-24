"""
Monitor API routes.
All endpoints are scoped to the authenticated user (user_id isolation).
"""

import asyncio
import json
import re
from datetime import datetime, timedelta
from typing import Optional, List, Union

from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import and_, exists, func, or_
from sqlalchemy.orm import Session

from api.deps import get_db, get_current_user
from core.entities.intent import resolve_monitoring_intent
from db.models import (
    ActionExecution,
    ActionExecutionStatus,
    ApprovalRequest,
    User,
    MonitorSite,
    MonitorSnapshot,
    MonitorChange,
)
from core.monitor_service import run_monitor_for_site

router = APIRouter(prefix="/api/monitor", tags=["monitor"])

_CRON_PATTERN = re.compile(r"^\S+\s+\S+\s+\S+\s+\S+\s+\S+$")
_INTERVAL_PATTERN = re.compile(
    r"^(?:interval\s*:\s*)?(\d+)\s*(s|sec|secs|second|seconds|m|min|mins|minute|minutes|h|hr|hrs|hour|hours)$",
    re.IGNORECASE,
)
def _validate_schedule(value: str) -> str:
    normalized = value.strip()
    interval = _INTERVAL_PATTERN.fullmatch(normalized)
    if interval and int(interval.group(1)) > 0:
        unit = interval.group(2).lower()
        suffix = (
            "s" if unit in {"s", "sec", "secs", "second", "seconds"}
            else "m" if unit in {"m", "min", "mins", "minute", "minutes"}
            else "h"
        )
        return f"interval:{int(interval.group(1))}{suffix}"
    if _CRON_PATTERN.fullmatch(normalized):
        return normalized
    raise ValueError(
        "Schedule must be five-field cron or a positive interval, "
        "for example 1s, 30 seconds, interval:1s, or interval:2h."
    )

# In-memory SSE subscriber queues  {user_id: [queue, ...]}
_sse_subscribers: dict[int, list[asyncio.Queue]] = {}


def _broadcast(user_id: int, event: dict):
    """Push an SSE event to all open streams for this user."""
    for q in _sse_subscribers.get(user_id, []):
        try:
            q.put_nowait(event)
        except asyncio.QueueFull:
            pass


# ---------------------------------------------------------------------------
# Pydantic schemas
# ---------------------------------------------------------------------------

class SiteCreate(BaseModel):
    instruction: str
    threshold: float = 1.0
    schedule_cron: str = "0 */6 * * *"
    use_case: str = "general"
    tags: list = []
    screenshot_enabled: bool = False

    @field_validator("schedule_cron")
    @classmethod
    def validate_schedule(cls, value: str) -> str:
        return _validate_schedule(value)


class SiteUpdate(BaseModel):
    instruction: Optional[str] = None
    threshold: Optional[float] = None
    schedule_cron: Optional[str] = None
    use_case: Optional[str] = None
    tags: Optional[list] = None
    active: Optional[bool] = None
    screenshot_enabled: Optional[bool] = None

    @field_validator("schedule_cron")
    @classmethod
    def validate_schedule(cls, value: Optional[str]) -> Optional[str]:
        return _validate_schedule(value) if value is not None else None


class SiteOut(BaseModel):
    id: int
    instruction: str
    url: Optional[str]
    threshold: float
    schedule_cron: str
    use_case: str
    tags: list
    active: bool
    screenshot_enabled: bool
    created_at: datetime
    last_checked_at: Optional[datetime]
    last_change_score: Optional[float]
    monitoring_intent: Optional[dict] = None

    class Config:
        from_attributes = True


class SnapshotOut(BaseModel):
    id: int
    scraped_at: datetime
    content_hash: str
    content_length: int
    status: str
    error_message: Optional[str]

    class Config:
        from_attributes = True


class ActionDeliveryOut(BaseModel):
    action_type: str
    status: str
    attempt_count: int = 0
    next_attempt_at: Optional[datetime] = None
    error_category: Optional[str] = None
    error_code: Optional[str] = None
    approval_request_id: Optional[int] = None
    legacy: bool = False


class ChangeOut(BaseModel):
    id: int
    detected_at: datetime
    change_score: float
    added_lines: int
    removed_lines: int
    modified_lines: int
    diff_summary: Optional[str]
    alert_sent: bool
    old_snapshot_id: Optional[int]
    new_snapshot_id: Optional[int]
    change_metric: str = "content"
    metric_value: Optional[float] = None
    metric_label: str = "Content change"
    entity_price: Optional[dict] = None
    entity_comparison: Optional[dict] = None
    monitoring_intent: Optional[dict] = None
    action_deliveries: List[ActionDeliveryOut] = Field(default_factory=list)

    class Config:
        from_attributes = True


class SiteHistoryOut(BaseModel):
    site: SiteOut
    snapshots: List[SnapshotOut]
    changes: List[ChangeOut]


class StatsOut(BaseModel):
    total_sites: int
    active_sites: int
    changes_this_week: int
    alerts_sent_this_week: int
    successful_action_deliveries_this_week: int = 0
    failed_action_deliveries_this_week: int = 0
    pending_action_deliveries: int = 0
    avg_change_score: float
    use_case_breakdown: dict


class DiffOut(BaseModel):
    old_content: Optional[str]
    new_content: Optional[str]
    change_id: int
    change_score: float
    diff_summary: Optional[str]
    structured_changes: List[dict] = Field(default_factory=list)
    change_metric: str = "content"
    metric_value: Optional[float] = None
    metric_label: str = "Content change"
    entity_price: Optional[dict] = None
    entity_comparison: Optional[dict] = None
    monitoring_intent: Optional[dict] = None


# ---------------------------------------------------------------------------
# Sites CRUD
# ---------------------------------------------------------------------------

@router.get("/sites", response_model=List[SiteOut])
def list_sites(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return (
        db.query(MonitorSite)
        .filter(MonitorSite.user_id == user.id, MonitorSite.archived_at.is_(None))
        .order_by(MonitorSite.created_at.desc())
        .all()
    )


@router.post("/sites", response_model=SiteOut, status_code=201)
def create_site(body: SiteCreate, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    inferred_intent = resolve_monitoring_intent(body.instruction)
    effective_threshold = body.threshold
    if inferred_intent.threshold is not None and (
        body.threshold is None or body.threshold <= 0 or "threshold" not in body.model_fields_set
    ):
        effective_threshold = inferred_intent.threshold

    effective_use_case = body.use_case
    if body.use_case == "general":
        if inferred_intent.entity_type == "product":
            effective_use_case = (
                "ecommerce_stock"
                if inferred_intent.metric_name == "availability"
                else "ecommerce_pricing"
            )

    site = MonitorSite(
        user_id=user.id,
        instruction=body.instruction,
        threshold=effective_threshold,
        schedule_cron=body.schedule_cron,
        use_case=effective_use_case,
        tags=body.tags,
        screenshot_enabled=body.screenshot_enabled,
        actions_enabled=["email"],
    )
    db.add(site)
    db.commit()
    db.refresh(site)
    # Establish the baseline immediately. The scheduler will then compare its
    # first scheduled run against this creation-time snapshot.
    initial_result = run_monitor_for_site(site, db)
    if not initial_result.get("success"):
        # Keep the monitor available for retry; the failed snapshot and error
        # are persisted by the orchestrator and visible in its history.
        import logging
        logging.getLogger(__name__).warning(
            "Initial snapshot failed for site %s: %s",
            site.id,
            initial_result.get("error"),
        )
    db.refresh(site)
    return site


@router.put("/sites/{site_id}", response_model=SiteOut)
def update_site(
    site_id: int,
    body: SiteUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    site = _get_site_or_404(site_id, user.id, db)
    for field, value in body.model_dump(exclude_none=True).items():
        setattr(site, field, value)
    db.commit()
    db.refresh(site)
    return site


@router.delete("/sites/{site_id}", status_code=204)
def delete_site(site_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    site = _get_site_or_404(site_id, user.id, db, include_archived=True)
    if site.archived_at is None or site.active:
        site.active = False
        if site.archived_at is None:
            site.archived_at = datetime.utcnow()
        db.commit()


# ---------------------------------------------------------------------------
# Site history + diff viewer
# ---------------------------------------------------------------------------

@router.get("/sites/{site_id}/history", response_model=SiteHistoryOut)
def get_site_history(
    site_id: int,
    limit: int = 20,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    site = _get_site_or_404(site_id, user.id, db, include_archived=True)
    snapshots = (
        db.query(MonitorSnapshot)
        .filter(MonitorSnapshot.site_id == site_id)
        .order_by(MonitorSnapshot.scraped_at.desc())
        .limit(limit)
        .all()
    )
    changes = (
        db.query(MonitorChange)
        .filter(MonitorChange.site_id == site_id)
        .order_by(MonitorChange.detected_at.desc())
        .limit(limit)
        .all()
    )
    site_out = SiteOut.model_validate(site).model_copy(
        update={
            "monitoring_intent": resolve_monitoring_intent(
                site.instruction,
                site.url or "",
                threshold=site.threshold,
            ).model_dump()
        }
    )
    return SiteHistoryOut(
        site=site_out,
        snapshots=snapshots,
        changes=_changes_out(db, changes),
    )


@router.get("/changes/{change_id}/diff", response_model=DiffOut)
def get_diff(
    change_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    change = db.query(MonitorChange).filter(MonitorChange.id == change_id).first()
    if not change:
        raise HTTPException(status_code=404, detail="Change not found")
    # Ownership check via site
    site = db.query(MonitorSite).filter(MonitorSite.id == change.site_id, MonitorSite.user_id == user.id).first()
    if not site:
        raise HTTPException(status_code=403, detail="Not authorized")

    old_content = change.old_snapshot.content_markdown if change.old_snapshot else None
    new_content = change.new_snapshot.content_markdown if change.new_snapshot else None

    return DiffOut(
        old_content=old_content,
        new_content=new_content,
        change_id=change.id,
        change_score=change.change_score,
        diff_summary=change.diff_summary,
        structured_changes=(change.agent_reasoning or {}).get("structured_changes", []),
        change_metric=change.change_metric,
        metric_value=change.metric_value,
        metric_label=change.metric_label,
        entity_price=(change.agent_reasoning or {}).get("entity_price"),
        entity_comparison=(change.agent_reasoning or {}).get("entity_comparison"),
        monitoring_intent=(change.agent_reasoning or {}).get("monitoring_intent"),
    )


# ---------------------------------------------------------------------------
# Screenshot & Visual Diff endpoints
# ---------------------------------------------------------------------------

@router.get("/sites/{site_id}/screenshots/{snapshot_id}")
def get_screenshot(
    site_id: int,
    snapshot_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Return the raw screenshot PNG for a snapshot."""
    site = _get_site_or_404(site_id, user.id, db)
    snapshot = db.query(MonitorSnapshot).filter(
        MonitorSnapshot.id == snapshot_id,
        MonitorSnapshot.site_id == site_id,
    ).first()
    if not snapshot or not snapshot.screenshot_path:
        raise HTTPException(status_code=404, detail="Screenshot not found")

    from core.visual.storage import FileSystemScreenshotStorage
    storage = FileSystemScreenshotStorage(".")
    data = storage.load(snapshot.screenshot_path)
    if data is None:
        raise HTTPException(status_code=404, detail="Screenshot file missing")
    return StreamingResponse(iter([data]), media_type="image/png")


@router.get("/changes/{change_id}/visual-diff")
def get_visual_diff(
    change_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Return the visual diff overlay PNG for a change."""
    change = db.query(MonitorChange).filter(MonitorChange.id == change_id).first()
    if not change:
        raise HTTPException(status_code=404, detail="Change not found")
    # Ownership check via site
    site = db.query(MonitorSite).filter(
        MonitorSite.id == change.site_id,
        MonitorSite.user_id == user.id,
    ).first()
    if not site:
        raise HTTPException(status_code=403, detail="Not authorized")

    if not change.visual_diff_path:
        raise HTTPException(status_code=404, detail="Visual diff not found")

    from core.visual.storage import FileSystemScreenshotStorage
    storage = FileSystemScreenshotStorage(".")
    data = storage.load(change.visual_diff_path)
    if data is None:
        raise HTTPException(status_code=404, detail="Visual diff file missing")
    return StreamingResponse(iter([data]), media_type="image/png")


# ---------------------------------------------------------------------------
# Recent changes feed + stats
# ---------------------------------------------------------------------------

@router.get("/changes", response_model=List[ChangeOut])
def list_changes(
    limit: int = 50,
    skip: int = 0,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    site_ids = [s.id for s in db.query(MonitorSite.id).filter(MonitorSite.user_id == user.id)]
    changes = (
        db.query(MonitorChange)
        .filter(MonitorChange.site_id.in_(site_ids))
        .order_by(MonitorChange.detected_at.desc())
        .offset(skip)
        .limit(limit)
        .all()
    )
    return _changes_out(db, changes)


@router.get("/stats", response_model=StatsOut)
def get_stats(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    week_ago = datetime.utcnow() - timedelta(days=7)
    sites = (
        db.query(MonitorSite)
        .filter(MonitorSite.user_id == user.id, MonitorSite.archived_at.is_(None))
        .all()
    )
    site_ids = [
        s.id
        for s in db.query(MonitorSite.id).filter(MonitorSite.user_id == user.id).all()
    ]

    changes_this_week = db.query(MonitorChange).filter(
        MonitorChange.site_id.in_(site_ids),
        MonitorChange.detected_at >= week_ago,
    ).count()

    email_delivery = exists().where(
        and_(
            ActionExecution.change_id == MonitorChange.id,
            ActionExecution.action_type == "email",
            ActionExecution.status == ActionExecutionStatus.SUCCEEDED.value,
        )
    )
    any_delivery = exists().where(ActionExecution.change_id == MonitorChange.id)
    alerts_this_week = db.query(MonitorChange.id).filter(
        MonitorChange.site_id.in_(site_ids),
        MonitorChange.detected_at >= week_ago,
        or_(
            email_delivery,
            and_(MonitorChange.alert_sent.is_(True), ~any_delivery),
        ),
    ).count()

    deliveries_this_week = (
        db.query(ActionExecution)
        .join(MonitorChange, ActionExecution.change_id == MonitorChange.id)
        .filter(
            MonitorChange.site_id.in_(site_ids),
            MonitorChange.detected_at >= week_ago,
            ActionExecution.status == ActionExecutionStatus.SUCCEEDED.value,
        )
        .count()
    )
    failed_deliveries_this_week = (
        db.query(ActionExecution)
        .join(MonitorChange, ActionExecution.change_id == MonitorChange.id)
        .filter(
            MonitorChange.site_id.in_(site_ids),
            MonitorChange.detected_at >= week_ago,
            ActionExecution.status.in_(
                [
                    ActionExecutionStatus.FAILED.value,
                    ActionExecutionStatus.OUTCOME_UNKNOWN.value,
                    ActionExecutionStatus.DEAD_LETTER.value,
                ]
            ),
        )
        .count()
    )
    pending_deliveries = (
        db.query(ActionExecution)
        .join(MonitorChange, ActionExecution.change_id == MonitorChange.id)
        .filter(
            MonitorChange.site_id.in_(site_ids),
            MonitorChange.detected_at >= week_ago,
            ActionExecution.status.in_(
                [
                    ActionExecutionStatus.PENDING.value,
                    ActionExecutionStatus.EXECUTING.value,
                    ActionExecutionStatus.RETRY_SCHEDULED.value,
                ]
            ),
        )
        .count()
    )
    has_delivery = exists().where(
        ActionExecution.approval_request_id == ApprovalRequest.id
    )
    pending_approvals = (
        db.query(ApprovalRequest)
        .join(MonitorChange, ApprovalRequest.change_id == MonitorChange.id)
        .filter(
            MonitorChange.site_id.in_(site_ids),
            MonitorChange.detected_at >= week_ago,
            ApprovalRequest.status.in_(["pending", "resolving"]),
            ~has_delivery,
        )
        .count()
    )

    avg_score_row = db.query(func.avg(MonitorChange.change_score)).filter(
        MonitorChange.site_id.in_(site_ids),
        MonitorChange.detected_at >= week_ago,
    ).scalar()

    use_case_breakdown = {}
    for site in sites:
        use_case_breakdown[site.use_case] = use_case_breakdown.get(site.use_case, 0) + 1

    return StatsOut(
        total_sites=len(sites),
        active_sites=sum(1 for s in sites if s.active),
        changes_this_week=changes_this_week,
        alerts_sent_this_week=alerts_this_week,
        successful_action_deliveries_this_week=deliveries_this_week,
        failed_action_deliveries_this_week=failed_deliveries_this_week,
        pending_action_deliveries=pending_deliveries + pending_approvals,
        avg_change_score=round(avg_score_row or 0.0, 2),
        use_case_breakdown=use_case_breakdown,
    )


def _changes_out(db: Session, changes: list[MonitorChange]) -> list[ChangeOut]:
    if not changes:
        return []
    change_ids = [change.id for change in changes]
    executions = (
        db.query(ActionExecution)
        .filter(ActionExecution.change_id.in_(change_ids))
        .order_by(ActionExecution.created_at.asc())
        .all()
    )
    approvals = (
        db.query(ApprovalRequest)
        .filter(ApprovalRequest.change_id.in_(change_ids))
        .order_by(ApprovalRequest.created_at.asc())
        .all()
    )
    by_change: dict[int, list[ActionExecution]] = {}
    for execution in executions:
        by_change.setdefault(execution.change_id, []).append(execution)
    approvals_by_change: dict[int, list[ApprovalRequest]] = {}
    for approval in approvals:
        approvals_by_change.setdefault(approval.change_id, []).append(approval)

    output = []
    for change in changes:
        action_records = by_change.get(change.id, [])
        deliveries = [
            ActionDeliveryOut(
                action_type=execution.action_type,
                status=execution.status,
                attempt_count=execution.attempt_count,
                next_attempt_at=execution.next_attempt_at,
                error_category=execution.last_error_category,
                error_code=execution.error_code,
                approval_request_id=execution.approval_request_id,
            )
            for execution in action_records
        ]
        linked_approvals = {
            execution.approval_request_id
            for execution in action_records
            if execution.approval_request_id is not None
        }
        recorded_action_types = {execution.action_type for execution in action_records}
        for approval in approvals_by_change.get(change.id, []):
            if approval.id in linked_approvals or approval.action_type in recorded_action_types:
                continue
            status = {
                "pending": "pending_approval",
                "resolving": "executing",
                "approved": ActionExecutionStatus.SUCCEEDED.value,
            }.get(approval.status, approval.status)
            deliveries.append(
                ActionDeliveryOut(
                    action_type=approval.action_type,
                    status=status,
                    approval_request_id=approval.id,
                )
            )

        legacy_email_success = (
            not action_records
            and bool(change.alert_sent)
        )
        if legacy_email_success:
            deliveries.append(
                ActionDeliveryOut(
                    action_type="email",
                    status=ActionExecutionStatus.SUCCEEDED.value,
                    legacy=True,
                )
            )
        email_sent = legacy_email_success or any(
            delivery.action_type == "email"
            and delivery.status == ActionExecutionStatus.SUCCEEDED.value
            for delivery in deliveries
        )
        serialized = ChangeOut.model_validate(change)
        output.append(
            serialized.model_copy(
                update={
                    "alert_sent": email_sent,
                    "action_deliveries": deliveries,
                    "entity_price": (change.agent_reasoning or {}).get("entity_price"),
                    "entity_comparison": (change.agent_reasoning or {}).get("entity_comparison"),
                    "monitoring_intent": (change.agent_reasoning or {}).get("monitoring_intent"),
                }
            )
        )
    return output


# ---------------------------------------------------------------------------
# Manual trigger
# ---------------------------------------------------------------------------

@router.post("/sites/{site_id}/trigger")
def trigger_check(
    site_id: int,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    site = _get_site_or_404(site_id, user.id, db)

    def _run():
        # Need a new DB session in the background task
        from db.base import SessionLocal as SL
        bg_db = SL()
        try:
            bg_site = (
                bg_db.query(MonitorSite)
                .filter(MonitorSite.id == site_id, MonitorSite.archived_at.is_(None))
                .first()
            )
            if bg_site is None:
                return
            result = run_monitor_for_site(bg_site, bg_db)
            if result.get("change_detected"):
                _broadcast(user.id, {
                    "type": "change_detected",
                    "site_id": site_id,
                    "change_score": result["change_score"],
                    "alert_sent": result["alert_sent"],
                    "run_id": result.get("run_id"),
                    "timestamp": datetime.utcnow().isoformat(),
                })
        finally:
            bg_db.close()

    background_tasks.add_task(_run)
    return {"status": "triggered", "site_id": site_id}


# ---------------------------------------------------------------------------
# SSE real-time stream
# ---------------------------------------------------------------------------

@router.get("/stream")
async def sse_stream(token: Optional[str] = None):
    """
    SSE endpoint — accepts token as a query param since EventSource can't set headers.
    Connect with: new EventSource(`/api/monitor/stream?token=${jwt}`)
    """
    from db.base import SessionLocal as SL
    from api.auth.service import decode_token as _decode
    if not token:
        raise HTTPException(status_code=401, detail="Token required")
    payload = _decode(token)
    if not payload:
        raise HTTPException(status_code=401, detail="Invalid token")
    db = SL()
    user = db.query(User).filter(User.id == int(payload["sub"])).first()
    db.close()
    if not user:
        raise HTTPException(status_code=401, detail="User not found")
    queue: asyncio.Queue = asyncio.Queue(maxsize=50)
    uid = user.id
    _sse_subscribers.setdefault(uid, []).append(queue)

    async def event_generator():
        try:
            # Send a heartbeat immediately so the connection is confirmed
            yield "data: {\"type\": \"connected\"}\n\n"
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=25)
                    yield f"data: {json.dumps(event)}\n\n"
                except asyncio.TimeoutError:
                    yield ": heartbeat\n\n"  # keep-alive comment
        finally:
            _sse_subscribers[uid].remove(queue)

    return StreamingResponse(event_generator(), media_type="text/event-stream")


# ---------------------------------------------------------------------------
# Screenshot & Visual Diff endpoints
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _get_site_or_404(
    site_id: int,
    user_id: int,
    db: Session,
    *,
    include_archived: bool = False,
) -> MonitorSite:
    query = db.query(MonitorSite).filter(
        MonitorSite.id == site_id,
        MonitorSite.user_id == user_id,
    )
    if not include_archived:
        query = query.filter(MonitorSite.archived_at.is_(None))
    site = query.first()
    if not site:
        raise HTTPException(status_code=404, detail="Site not found")
    return site
