"""Restart-safe worker for due durable action retries."""

import logging
from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session

from core.actions.base import ActionResult
from core.actions.executions import ActionExecutionService
from core.actions.registry import build_default_registry
from core.approvals.proposal_snapshot import (
    ProposalSnapshotError,
    load_approved_proposal,
    load_execution_proposal,
)
from db.base import SessionLocal
from db.models import (
    ActionExecution,
    ActionExecutionStatus,
    ApprovalRequest,
    MonitorChange,
    MonitorSite,
    MonitoringRun,
)
from core.security.site_encryption import resolve_token

logger = logging.getLogger(__name__)


def process_due_action_retries(
    db: Optional[Session] = None, *, limit: int = 50
) -> int:
    owns_session = db is None
    session = db or SessionLocal()
    processed = 0
    try:
        ActionExecutionService.reconcile_expired_claims(session)
        now = datetime.utcnow()
        execution_ids = [
            row.id
            for row in (
                session.query(ActionExecution.id)
                .filter(
                    ActionExecution.status
                    == ActionExecutionStatus.RETRY_SCHEDULED.value,
                    ActionExecution.retry_enabled.is_(True),
                    ActionExecution.retry_policy.in_(
                        ("safe_failure_only", "provider_idempotent")
                    ),
                    ActionExecution.next_attempt_at <= now,
                )
                .order_by(ActionExecution.next_attempt_at.asc())
                .limit(limit)
                .all()
            )
        ]
        session.commit()
        registry = build_default_registry()
        for execution_id in execution_ids:
            claimed = ActionExecutionService.claim_due(session, execution_id)
            if claimed is None:
                continue
            execution, attempt_number, claim_token = claimed
            try:
                result, supports_idempotency = _execute_retry(
                    session, registry, execution
                )
            except Exception as exc:
                result = ActionResult(
                    success=False,
                    type=execution.action_type,
                    message="Retry could not be completed",
                    outcome_unknown=True,
                    error_category="worker_exception",
                    error_code="worker_exception",
                )
                supports_idempotency = False
                logger.warning(
                    "Action retry %s stopped with %s",
                    execution.id,
                    type(exc).__name__,
                )
            ActionExecutionService._complete(
                session,
                execution.idempotency_key,
                attempt_number,
                claim_token,
                result,
                supports_idempotency=supports_idempotency,
            )
            processed += 1
        return processed
    finally:
        if owns_session:
            session.close()


def _execute_retry(
    db: Session, registry, execution: ActionExecution
) -> tuple[ActionResult, bool]:
    context = execution.retry_context or {}
    source = context.get("source")
    if (
        context.get("run_id") != execution.run_id
        or context.get("site_id") != execution.site_id
        or context.get("action_type") != execution.action_type
        or execution.site_id is None
        or source not in {"monitoring_run", "mcp", "approved_action", "approval_notification"}
    ):
        return _failure(execution, "retry_context_invalid")

    site = db.get(MonitorSite, execution.site_id)
    handler_name = (
        "slack"
        if source == "approval_notification"
        and execution.action_type == "approval_notification_slack"
        else execution.action_type
    )
    handler = registry.get(handler_name)
    if site is None or handler is None:
        return _failure(execution, "retry_dependencies_missing")
    if not site.active:
        return _failure(execution, "site_inactive")

    if not isinstance(site.actions_enabled, list):
        return _failure(execution, "action_no_longer_enabled")

    if source in {"monitoring_run", "mcp", "approved_action"}:
        enabled_action_type = handler.name
        if enabled_action_type not in site.actions_enabled:
            return _failure(execution, "action_no_longer_enabled")

    run = None
    change = None
    if source == "monitoring_run":
        if execution.change_id is None:
            return _failure(execution, "retry_context_invalid")
        run = db.get(MonitoringRun, execution.run_id)
        change = db.get(MonitorChange, execution.change_id)
        if (
            run is None
            or change is None
            or run.site_id != site.id
            or change.site_id != site.id
        ):
            return _failure(execution, "retry_dependencies_missing")
    elif source == "mcp":
        owner_user_id = context.get("owner_user_id")
        if (
            execution.change_id is not None
            or execution.approval_request_id is not None
            or isinstance(owner_user_id, bool)
            or not isinstance(owner_user_id, int)
        ):
            return _failure(execution, "retry_context_invalid")
        if owner_user_id != site.user_id:
            return _failure(execution, "action_owner_changed")
    elif source == "approval_notification":
        if execution.action_type != "approval_notification_slack":
            return _failure(execution, "retry_context_invalid")

    proposed = None
    if source == "approved_action":
        approval_id = context.get("approval_request_id")
        if (
            not isinstance(approval_id, int)
            or approval_id != execution.approval_request_id
        ):
            return _failure(execution, "retry_context_invalid")
        approval = db.get(ApprovalRequest, approval_id)
        if (
            approval is None
            or approval.status != "resolving"
            or approval.site_id != site.id
            or approval.user_id != site.user_id
            or approval.run_id != execution.run_id
            or approval.change_id != execution.change_id
            or approval.action_type != handler.name
        ):
            return _failure(execution, "approval_request_invalid")
        if execution.change_id is not None:
            run = db.get(MonitoringRun, execution.run_id)
            change = db.get(MonitorChange, execution.change_id)
            if (
                run is None
                or change is None
                or run.site_id != site.id
                or change.site_id != site.id
            ):
                return _failure(execution, "retry_dependencies_missing")
        try:
            approved = load_approved_proposal(approval, handler)
            persisted = load_execution_proposal(execution, handler)
        except ProposalSnapshotError:
            return _failure(execution, "approval_snapshot_invalid")
        if (
            approved.type != persisted.type
            or approved.risk_score != persisted.risk_score
            or approved.payload != persisted.payload
            or approved.description != persisted.description
        ):
            return _failure(execution, "approval_snapshot_mismatch")
        proposed = approved

    elif source in {"monitoring_run", "mcp"}:
        try:
            proposed = load_execution_proposal(execution, handler)
        except ProposalSnapshotError:
            return _failure(execution, "retry_snapshot_invalid")

    elif source == "approval_notification":
        approval_ids = context.get("approval_ids")
        if (
            not isinstance(approval_ids, list)
            or not approval_ids
            or any(not isinstance(approval_id, int) for approval_id in approval_ids)
        ):
            return _failure(execution, "retry_context_invalid")
        approvals = (
            db.query(ApprovalRequest)
            .filter(
                ApprovalRequest.id.in_(approval_ids),
                ApprovalRequest.site_id == site.id,
                ApprovalRequest.user_id == site.user_id,
                ApprovalRequest.status.in_(("pending", "resolving")),
            )
            .all()
        )
        if len(approvals) != len(set(approval_ids)):
            return _failure(execution, "approval_requests_no_longer_pending")
        try:
            proposed = load_execution_proposal(execution, handler)
        except ProposalSnapshotError:
            return _failure(execution, "retry_snapshot_invalid")
        try:
            current_webhook = resolve_token(
                site.id, getattr(site, "slack_webhook", None) or ""
            )
        except Exception:
            return _failure(execution, "notification_destination_unavailable")
        if current_webhook != proposed.payload.get("webhook"):
            return _failure(execution, "notification_destination_changed")

    if proposed is None:
        return _failure(execution, "action_no_longer_enabled")

    proposed.idempotency_key = execution.idempotency_key
    db.commit()
    result = handler.execute(proposed)
    if not isinstance(result, ActionResult):
        raise TypeError("Action handler returned an invalid result")
    return result, bool(handler.supports_idempotency)


def _failure(execution: ActionExecution, code: str) -> tuple[ActionResult, bool]:
    return (
        ActionResult(
            success=False,
            type=execution.action_type,
            message="Retry could not be safely reconstructed",
            error_category="retry_reconstruction_failed",
            error_code=code,
        ),
        False,
    )
