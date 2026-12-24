"""REST API router for workflow definitions, versions, manual runs, and inspection."""

from datetime import datetime
from typing import Any, Optional
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from api.deps import get_current_user, get_db
from core.workflow.runner import sanitize_error_message
from core.workflow.schema import WorkflowDefinition as WorkflowSchema
from core.workflow.templates import list_workflow_templates
from core.workflow.validator import WorkflowValidationError, validate_workflow
from core.workflow.variables import build_variable_catalog, validate_template_strings
from db.models import (
    ApprovalRequest,
    MonitorSite,
    User,
    UserIntegration,
    WorkflowDefinition,
    WorkflowNodeRun,
    WorkflowRun,
    WorkflowRunStatus,
    WorkflowVersion,
)

router = APIRouter(prefix="/api/workflows", tags=["workflows"])

_SENSITIVE_KEYS = frozenset({"token", "secret", "password", "api_key", "webhook_url"})


def _redact(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {
            k: ("***" if k.lower() in _SENSITIVE_KEYS else _redact(v))
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [_redact(item) for item in obj]
    return obj


class WorkflowCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=255)
    description: Optional[str] = None
    site_id: Optional[int] = Field(default=None, gt=0)
    enabled: bool = True
    definition: Optional[dict[str, Any]] = None


class WorkflowUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Optional[str] = Field(default=None, min_length=1, max_length=255)
    description: Optional[str] = None
    site_id: Optional[int] = Field(default=None, gt=0)
    enabled: Optional[bool] = None


class VersionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    definition: dict[str, Any]


class RunTriggerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    initial_context: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: Optional[str] = Field(default=None, min_length=1, max_length=48)


class RunCancelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: Optional[str] = Field(default=None, max_length=255)


class VariablesCatalogRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    definition: Optional[dict[str, Any]] = None
    target_node_id: Optional[str] = None
    site_id: Optional[int] = Field(default=None, gt=0)
    expressions: Optional[list[str]] = None


def _get_workflow_or_404(workflow_id: int, user_id: int, db: Session) -> WorkflowDefinition:
    wf = (
        db.query(WorkflowDefinition)
        .filter(
            WorkflowDefinition.id == workflow_id,
            WorkflowDefinition.user_id == user_id,
        )
        .first()
    )
    if wf is None:
        raise HTTPException(status_code=404, detail="Workflow not found")
    return wf


def _validate_workflow_integrations(
    definition_json: dict[str, Any], user_id: int, db: Session
) -> None:
    """Verify any integration_id referenced by ActionNodes belongs to current_user."""
    nodes = definition_json.get("nodes") if isinstance(definition_json, dict) else None
    if not isinstance(nodes, list):
        return
    for node in nodes:
        if not isinstance(node, dict) or node.get("type") != "action":
            continue
        payload = node.get("payload_template")
        if not isinstance(payload, dict):
            continue
        integration_id = payload.get("integration_id")
        if integration_id is None:
            continue
        if not isinstance(integration_id, int) or integration_id <= 0:
            raise HTTPException(
                status_code=422,
                detail="ActionNode integration_id must be a positive integer",
            )
        integration = (
            db.query(UserIntegration)
            .filter(
                UserIntegration.id == integration_id,
                UserIntegration.user_id == user_id,
            )
            .first()
        )
        if integration is None:
            raise HTTPException(
                status_code=404,
                detail="Referenced user integration not found",
            )
        handler = node.get("handler")
        allowed_providers = (
            ("gmail", "email") if handler == "email" else (handler,)
        )
        if handler and integration.provider not in allowed_providers:
            raise HTTPException(
                status_code=422,
                detail=f"Integration provider mismatch for handler '{handler}'",
            )


def _workflow_out(wf: WorkflowDefinition) -> dict[str, Any]:
    return {
        "id": wf.id,
        "user_id": wf.user_id,
        "site_id": wf.site_id,
        "name": wf.name,
        "description": wf.description,
        "enabled": wf.enabled,
        "current_version_id": wf.current_version_id,
        "created_at": wf.created_at.isoformat() if wf.created_at else None,
        "updated_at": wf.updated_at.isoformat() if wf.updated_at else None,
    }


def _version_out(ver: WorkflowVersion) -> dict[str, Any]:
    return {
        "id": ver.id,
        "workflow_id": ver.workflow_id,
        "version_number": ver.version_number,
        "definition_json": ver.definition_json,
        "is_published": ver.is_published,
        "created_at": ver.created_at.isoformat() if ver.created_at else None,
    }


def _run_out(run: WorkflowRun, node_runs: Optional[list[WorkflowNodeRun]] = None) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": run.id,
        "run_id": run.run_id,
        "workflow_id": run.workflow_id,
        "workflow_version_id": run.workflow_version_id,
        "trigger_type": run.trigger_type,
        "status": run.status,
        "current_node_id": run.current_node_id,
        "error_message": sanitize_error_message(run.error_message),
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "completed_at": run.completed_at.isoformat() if run.completed_at else None,
        "created_at": run.created_at.isoformat() if run.created_at else None,
    }
    if node_runs is not None:
        data["nodes"] = [
            {
                "node_id": nr.node_id,
                "node_type": nr.node_type,
                "status": nr.status,
                "attempt_count": nr.attempt_count,
                "output_json": _redact(nr.output_json),
                "error_message": sanitize_error_message(nr.error_message),
                "started_at": nr.started_at.isoformat() if nr.started_at else None,
                "completed_at": nr.completed_at.isoformat() if nr.completed_at else None,
            }
            for nr in node_runs
        ]
    return data


@router.post("", status_code=201)
def create_workflow(
    body: WorkflowCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if body.site_id is not None:
        site = (
            db.query(MonitorSite)
            .filter(
                MonitorSite.id == body.site_id,
                MonitorSite.user_id == current_user.id,
                MonitorSite.archived_at.is_(None),
            )
            .first()
        )
        if site is None:
            raise HTTPException(status_code=404, detail="Site not found")

    if body.definition is not None:
        _validate_workflow_integrations(body.definition, current_user.id, db)

    wf = WorkflowDefinition(
        user_id=current_user.id,
        site_id=body.site_id,
        name=body.name,
        description=body.description,
        enabled=body.enabled,
    )
    db.add(wf)
    db.commit()
    db.refresh(wf)

    if body.definition is not None:
        ver = WorkflowVersion(
            workflow_id=wf.id,
            version_number=1,
            definition_json=body.definition,
            is_published=False,
        )
        db.add(ver)
        db.commit()
    return _workflow_out(wf)


@router.get("")
def list_workflows(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    rows = (
        db.query(WorkflowDefinition)
        .filter(WorkflowDefinition.user_id == current_user.id)
        .order_by(WorkflowDefinition.id.desc())
        .all()
    )
    return [_workflow_out(r) for r in rows]


def _build_catalog_for_request(
    *,
    raw_def: Optional[dict[str, Any]],
    target_node_id: Optional[str],
    fallback_site_id: Optional[int],
    workflow_id: Optional[int],
    expressions: Optional[list[str]],
    user_id: int,
    db: Session,
) -> dict[str, Any]:
    parsed_def: Optional[WorkflowSchema] = None
    if isinstance(raw_def, dict):
        try:
            parsed_def = WorkflowSchema.model_validate(raw_def)
        except ValidationError:
            parsed_def = None

    effective_site_id = (
        parsed_def.trigger.site_id
        if parsed_def and parsed_def.trigger.site_id is not None
        else fallback_site_id
    )
    site_url: Optional[str] = None
    site_instruction: Optional[str] = None
    if effective_site_id is not None:
        site = (
            db.query(MonitorSite)
            .filter(
                MonitorSite.id == effective_site_id,
                MonitorSite.user_id == user_id,
            )
            .first()
        )
        if site is not None:
            site_url = site.url or site.instruction
            site_instruction = site.instruction

    catalog = build_variable_catalog(
        parsed_def,
        target_node_id=target_node_id,
        site_id=effective_site_id,
        site_url=site_url,
        site_instruction=site_instruction,
        workflow_id=workflow_id,
    )
    if expressions is not None:
        catalog["validation_errors"] = validate_template_strings(expressions, catalog)
    return catalog


@router.get("/templates")
def get_workflow_templates(
    current_user: User = Depends(get_current_user),
):
    return list_workflow_templates()


@router.post("/draft/variables")
def get_draft_workflow_variables(
    body: Optional[VariablesCatalogRequest] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return _build_catalog_for_request(
        raw_def=body.definition if body else None,
        target_node_id=body.target_node_id if body else None,
        fallback_site_id=body.site_id if body else None,
        workflow_id=None,
        expressions=body.expressions if body else None,
        user_id=current_user.id,
        db=db,
    )


@router.post("/{workflow_id}/variables")
def get_workflow_variables(
    workflow_id: int,
    body: Optional[VariablesCatalogRequest] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    wf = _get_workflow_or_404(workflow_id, current_user.id, db)
    raw_def = body.definition if body and body.definition is not None else None
    if raw_def is None:
        latest_ver = (
            db.query(WorkflowVersion)
            .filter(WorkflowVersion.workflow_id == wf.id)
            .order_by(WorkflowVersion.version_number.desc())
            .first()
        )
        raw_def = latest_ver.definition_json if latest_ver else None

    catalog = _build_catalog_for_request(
        raw_def=raw_def,
        target_node_id=body.target_node_id if body else None,
        fallback_site_id=(body.site_id if body and body.site_id is not None else wf.site_id),
        workflow_id=wf.id,
        expressions=body.expressions if body else None,
        user_id=current_user.id,
        db=db,
    )

    latest_run = (
        db.query(WorkflowRun)
        .filter(
            WorkflowRun.workflow_id == wf.id,
            WorkflowRun.user_id == current_user.id,
        )
        .order_by(WorkflowRun.id.desc())
        .first()
    )
    if latest_run and isinstance(latest_run.context_json, dict):
        catalog["latest_run_context"] = _redact(latest_run.context_json)
        catalog["latest_run_id"] = latest_run.run_id
    return catalog


@router.get("/runs/{run_id}")
def get_workflow_run(
    run_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    run = (
        db.query(WorkflowRun)
        .filter(WorkflowRun.run_id == run_id, WorkflowRun.user_id == current_user.id)
        .first()
    )
    if run is None:
        raise HTTPException(status_code=404, detail="Workflow run not found")
    node_runs = (
        db.query(WorkflowNodeRun)
        .filter(WorkflowNodeRun.workflow_run_id == run.id)
        .order_by(WorkflowNodeRun.id.asc())
        .all()
    )
    return _run_out(run, node_runs=node_runs)


@router.post("/runs/{run_id}/cancel")
def cancel_workflow_run(
    run_id: str,
    body: Optional[RunCancelRequest] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    run = (
        db.query(WorkflowRun)
        .filter(WorkflowRun.run_id == run_id, WorkflowRun.user_id == current_user.id)
        .first()
    )
    if run is None:
        raise HTTPException(status_code=404, detail="Workflow run not found")

    if run.status in (
        WorkflowRunStatus.COMPLETED.value,
        WorkflowRunStatus.FAILED.value,
    ):
        raise HTTPException(
            status_code=409,
            detail=f"Cannot cancel workflow run in terminal status '{run.status}'",
        )

    if run.status == WorkflowRunStatus.CANCELLED.value:
        return _run_out(run)

    reason_text = (
        sanitize_error_message(f"Cancelled by user: {body.reason.strip()}")
        if body and body.reason and body.reason.strip()
        else "Cancelled by user"
    )
    now = datetime.utcnow()
    _cancellable_statuses = (
        WorkflowRunStatus.PENDING.value,
        WorkflowRunStatus.WAITING.value,
        WorkflowRunStatus.RUNNING.value,
    )
    updated = db.execute(
        update(WorkflowRun)
        .where(
            WorkflowRun.id == run.id,
            WorkflowRun.user_id == current_user.id,
            WorkflowRun.status.in_(_cancellable_statuses),
        )
        .values(
            status=WorkflowRunStatus.CANCELLED.value,
            resume_at=None,
            completed_at=now,
            updated_at=now,
            error_message=reason_text,
        )
    )
    if updated.rowcount != 1:
        db.rollback()
        db.expire_all()
        latest = (
            db.query(WorkflowRun)
            .filter(WorkflowRun.id == run.id, WorkflowRun.user_id == current_user.id)
            .first()
        )
        if latest is None:
            raise HTTPException(status_code=404, detail="Workflow run not found")
        if latest.status == WorkflowRunStatus.CANCELLED.value:
            return _run_out(latest)
        raise HTTPException(
            status_code=409,
            detail=f"Cannot cancel workflow run in terminal status '{latest.status}'",
        )

    approval_ids = select(WorkflowNodeRun.approval_request_id).where(
        WorkflowNodeRun.workflow_run_id == run.id,
        WorkflowNodeRun.approval_request_id.is_not(None),
    )
    db.execute(
        update(ApprovalRequest)
        .where(
            ApprovalRequest.id.in_(approval_ids),
            ApprovalRequest.status == "pending",
        )
        .values(
            status="cancelled",
            resolved_at=now,
            error_message=reason_text,
        )
    )
    db.commit()
    db.expire_all()
    run = db.query(WorkflowRun).filter(WorkflowRun.id == run.id).first()
    return _run_out(run)


@router.get("/{workflow_id}")
def get_workflow(
    workflow_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return _workflow_out(_get_workflow_or_404(workflow_id, current_user.id, db))


@router.put("/{workflow_id}")
def update_workflow(
    workflow_id: int,
    body: WorkflowUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    wf = _get_workflow_or_404(workflow_id, current_user.id, db)
    if body.site_id is not None:
        site = (
            db.query(MonitorSite)
            .filter(
                MonitorSite.id == body.site_id,
                MonitorSite.user_id == current_user.id,
                MonitorSite.archived_at.is_(None),
            )
            .first()
        )
        if site is None:
            raise HTTPException(status_code=404, detail="Site not found")
    for field, value in body.model_dump(exclude_none=True).items():
        setattr(wf, field, value)
    db.commit()
    db.refresh(wf)
    return _workflow_out(wf)


@router.delete("/{workflow_id}", status_code=204)
def delete_workflow(
    workflow_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    wf = _get_workflow_or_404(workflow_id, current_user.id, db)
    db.delete(wf)
    db.commit()


@router.post("/{workflow_id}/versions", status_code=201)
def create_version(
    workflow_id: int,
    body: VersionCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    wf = _get_workflow_or_404(workflow_id, current_user.id, db)
    _validate_workflow_integrations(body.definition, current_user.id, db)
    latest = (
        db.query(WorkflowVersion)
        .filter(WorkflowVersion.workflow_id == wf.id)
        .order_by(WorkflowVersion.version_number.desc())
        .first()
    )
    next_num = (latest.version_number + 1) if latest else 1
    ver = WorkflowVersion(
        workflow_id=wf.id,
        version_number=next_num,
        definition_json=body.definition,
        is_published=False,
    )
    db.add(ver)
    db.commit()
    db.refresh(ver)
    return _version_out(ver)


@router.get("/{workflow_id}/versions")
def list_versions(
    workflow_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    wf = _get_workflow_or_404(workflow_id, current_user.id, db)
    rows = (
        db.query(WorkflowVersion)
        .filter(WorkflowVersion.workflow_id == wf.id)
        .order_by(WorkflowVersion.version_number.desc())
        .all()
    )
    return [_version_out(r) for r in rows]


@router.get("/{workflow_id}/versions/{version_id}")
def get_version(
    workflow_id: int,
    version_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    wf = _get_workflow_or_404(workflow_id, current_user.id, db)
    ver = (
        db.query(WorkflowVersion)
        .filter(WorkflowVersion.id == version_id, WorkflowVersion.workflow_id == wf.id)
        .first()
    )
    if ver is None:
        raise HTTPException(status_code=404, detail="Workflow version not found")
    return _version_out(ver)


@router.post("/{workflow_id}/versions/{version_id}/publish")
def publish_version(
    workflow_id: int,
    version_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    wf = _get_workflow_or_404(workflow_id, current_user.id, db)
    ver = (
        db.query(WorkflowVersion)
        .filter(WorkflowVersion.id == version_id, WorkflowVersion.workflow_id == wf.id)
        .first()
    )
    if ver is None:
        raise HTTPException(status_code=404, detail="Workflow version not found")
    try:
        parsed = WorkflowSchema.model_validate(ver.definition_json)
        validate_workflow(parsed)
    except (ValidationError, WorkflowValidationError) as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    _validate_workflow_integrations(ver.definition_json, current_user.id, db)

    ver.is_published = True
    wf.current_version_id = ver.id
    db.commit()
    db.refresh(ver)
    return _version_out(ver)


@router.post("/{workflow_id}/run")
def run_workflow(
    workflow_id: int,
    body: RunTriggerRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    wf = _get_workflow_or_404(workflow_id, current_user.id, db)
    if not wf.enabled:
        raise HTTPException(status_code=409, detail="Workflow is disabled")
    if wf.current_version_id is None:
        raise HTTPException(status_code=409, detail="Workflow has no published version")

    ver = (
        db.query(WorkflowVersion)
        .filter(
            WorkflowVersion.id == wf.current_version_id,
            WorkflowVersion.workflow_id == wf.id,
            WorkflowVersion.is_published.is_(True),
        )
        .first()
    )
    if ver is None:
        raise HTTPException(status_code=409, detail="Published workflow version not found")

    run_id = (
        f"wfr-{wf.id}-{body.idempotency_key}"
        if body.idempotency_key
        else f"wfr-{uuid.uuid4()}"
    )
    if body.idempotency_key:
        existing = (
            db.query(WorkflowRun)
            .filter(WorkflowRun.run_id == run_id, WorkflowRun.user_id == current_user.id)
            .first()
        )
        if existing is not None:
            return _run_out(existing)

    _PROTECTED_CONTEXT_KEYS = frozenset(
        {
            "authorized_user_id",
            "user_id",
            "run_id",
            "trigger_type",
            "credentials",
            "encrypted_credentials",
        }
    )
    initial_ctx: dict[str, Any] = {
        k: v
        for k, v in (body.initial_context or {}).items()
        if k not in _PROTECTED_CONTEXT_KEYS
    }
    trigger_cfg = (ver.definition_json or {}).get("trigger") or {}
    associated_site_id = wf.site_id or trigger_cfg.get("site_id")
    if associated_site_id is not None:
        site = (
            db.query(MonitorSite)
            .filter(
                MonitorSite.id == associated_site_id,
                MonitorSite.user_id == current_user.id,
            )
            .first()
        )
        if site is None:
            raise HTTPException(status_code=404, detail="Associated site not found")
        existing_site = initial_ctx.get("site")
        site_ctx = dict(existing_site) if isinstance(existing_site, dict) else {}
        site_ctx["id"] = site.id
        site_ctx["url"] = site.url or site.instruction
        site_ctx["instruction"] = site.instruction
        initial_ctx["site"] = site_ctx

    initial_ctx["run_id"] = run_id
    initial_ctx["trigger_type"] = "manual"

    wf_run = WorkflowRun(
        run_id=run_id,
        workflow_id=wf.id,
        workflow_version_id=ver.id,
        user_id=current_user.id,
        trigger_type="manual",
        status=WorkflowRunStatus.PENDING.value,
        context_json=initial_ctx,
    )
    db.add(wf_run)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if body.idempotency_key:
            existing = (
                db.query(WorkflowRun)
                .filter(
                    WorkflowRun.run_id == run_id,
                    WorkflowRun.user_id == current_user.id,
                )
                .first()
            )
            if existing is not None:
                return _run_out(existing)
        raise HTTPException(status_code=409, detail="Duplicate workflow run")
    db.refresh(wf_run)
    return _run_out(wf_run)


@router.get("/{workflow_id}/runs")
def list_workflow_runs(
    workflow_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    wf = _get_workflow_or_404(workflow_id, current_user.id, db)
    runs = (
        db.query(WorkflowRun)
        .filter(WorkflowRun.workflow_id == wf.id, WorkflowRun.user_id == current_user.id)
        .order_by(WorkflowRun.id.desc())
        .all()
    )
    return [_run_out(r) for r in runs]
