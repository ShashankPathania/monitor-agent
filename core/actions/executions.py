"""Durable, idempotent execution records for external action handlers."""

import hashlib
import logging
import uuid
from datetime import datetime, timedelta
from typing import Callable, Optional

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.actions.base import ActionHandler, ActionResult, ProposedAction
from core.actions.retry_policy import (
    ACTION_CLAIM_SECONDS,
    MAX_ACTION_ATTEMPTS,
    calculate_retry_delay,
)
from db.models import (
    ActionAttempt,
    ActionAttemptStatus,
    ActionExecution,
    ActionExecutionStatus,
    ApprovalRequest,
    MonitorChange,
    MonitoringRunLease,
)

logger = logging.getLogger(__name__)


class ActionExecutionInProgress(RuntimeError):
    pass


def action_idempotency_key(
    run_id: str,
    site_id: Optional[int],
    change_id: Optional[int],
    action_type: str,
) -> str:
    identity = "\0".join(
        (run_id, str(site_id or ""), str(change_id or ""), action_type)
    )
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


class ActionExecutionService:
    @classmethod
    def execute(
        cls,
        db: Session,
        handler: ActionHandler,
        proposed: ProposedAction,
        *,
        run_id: str,
        site_id: Optional[int],
        change_id: Optional[int] = None,
        owner_token: Optional[str] = None,
        approval_request_id: Optional[int] = None,
        retry_source: str = "monitoring_run",
        authorized_user_id: Optional[int] = None,
    ) -> ActionResult:
        proposed.idempotency_key = action_idempotency_key(
            run_id, site_id, change_id, proposed.type
        )
        retry_context = None
        retry_policy = "never"
        retry_disabled_reason = "no_durable_retry_context"
        if approval_request_id is not None and site_id is not None:
            retry_context = {
                "source": "approved_action",
                "run_id": run_id,
                "change_id": change_id,
                "site_id": site_id,
                "action_type": proposed.type,
                "approval_request_id": approval_request_id,
            }
        elif retry_source == "monitoring_run" and change_id is not None:
            retry_context = {
                "source": "monitoring_run",
                "run_id": run_id,
                "change_id": change_id,
                "site_id": site_id,
                "action_type": proposed.type,
            }
        elif retry_source == "mcp" and authorized_user_id is not None:
            retry_context = {
                "source": "mcp",
                "run_id": run_id,
                "site_id": site_id,
                "action_type": proposed.type,
                "owner_user_id": authorized_user_id,
            }
        elif retry_source == "mcp":
            retry_disabled_reason = "mcp_identity_unavailable"
        if retry_context is not None:
            retry_policy = (
                "provider_idempotent"
                if handler.supports_idempotency is True
                else "safe_failure_only"
            )
            retry_disabled_reason = None
        import inspect
        params = inspect.signature(handler.execute).parameters
        if "context" in params:
            cb = lambda: handler.execute(proposed, {"db": db, "authorized_user_id": authorized_user_id})
        else:
            cb = lambda: handler.execute(proposed)

        return cls.execute_callback(
            db,
            action_type=proposed.type,
            callback=cb,
            run_id=run_id,
            site_id=site_id,
            change_id=change_id,
            owner_token=owner_token,
            retry_context=retry_context,
            retry_policy=retry_policy,
            retry_disabled_reason=retry_disabled_reason,
            retry_proposal=proposed if retry_context is not None else None,
            retry_handler=handler if retry_context is not None else None,
            supports_idempotency=handler.supports_idempotency is True,
            approval_request_id=approval_request_id,
        )

    @classmethod
    def execute_callback(
        cls,
        db: Session,
        *,
        action_type: str,
        callback: Callable[[], ActionResult],
        run_id: str,
        site_id: Optional[int],
        change_id: Optional[int] = None,
        owner_token: Optional[str] = None,
        retry_context: Optional[dict] = None,
        retry_policy: str = "never",
        retry_disabled_reason: Optional[str] = None,
        retry_proposal: Optional[ProposedAction] = None,
        retry_handler: Optional[ActionHandler] = None,
        supports_idempotency: bool = False,
        approval_request_id: Optional[int] = None,
    ) -> ActionResult:
        if retry_policy not in {"never", "safe_failure_only", "provider_idempotent"}:
            raise ValueError("Unsupported action retry policy")
        if retry_context is None:
            retry_policy = "never"
            retry_disabled_reason = retry_disabled_reason or "no_durable_retry_context"
        elif retry_policy == "never":
            retry_context = None
            retry_disabled_reason = retry_disabled_reason or "retry_policy_disabled"
        if retry_policy != "never" and (
            retry_proposal is None or retry_handler is None
        ):
            raise ValueError("Retry-enabled actions require a persisted proposal")

        key = action_idempotency_key(run_id, site_id, change_id, action_type)
        execution = (
            db.query(ActionExecution)
            .filter(ActionExecution.idempotency_key == key)
            .first()
        )
        if execution is None:
            execution = ActionExecution(
                idempotency_key=key,
                run_id=run_id,
                site_id=site_id,
                change_id=change_id,
                action_type=action_type,
                status=ActionExecutionStatus.PENDING.value,
                retry_context=retry_context,
                retry_enabled=retry_policy != "never",
                retry_policy=retry_policy,
                retry_disabled_reason=retry_disabled_reason,
                provider_idempotency_supported=supports_idempotency,
                approval_request_id=approval_request_id,
                max_attempts=MAX_ACTION_ATTEMPTS,
            )
            db.add(execution)
            if retry_proposal is not None and retry_handler is not None:
                from core.approvals.proposal_snapshot import (
                    attach_execution_proposal_snapshot,
                )

                attach_execution_proposal_snapshot(
                    db, execution, retry_proposal, retry_handler
                )
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                execution = (
                    db.query(ActionExecution)
                    .filter(ActionExecution.idempotency_key == key)
                    .first()
                )
                if execution is None:
                    raise
        else:
            db.commit()

        claimed, attempt_number, claim_token = cls._claim_initial(
            db, execution, owner_token
        )
        if not claimed:
            existing = (
                db.query(ActionExecution)
                .filter(ActionExecution.idempotency_key == key)
                .first()
            )
            status = existing.status if existing else None
            db.commit()
            if status == ActionExecutionStatus.EXECUTING.value:
                raise ActionExecutionInProgress(
                    "This logical action is already executing"
                )
            return cls._previous_result(action_type, status, existing)

        try:
            result = callback()
            if not isinstance(result, ActionResult):
                raise TypeError("Action handler returned an invalid result")
        except Exception as exc:
            cls._complete(
                db,
                key,
                attempt_number,
                claim_token,
                ActionResult(
                    success=False,
                    type=action_type,
                    message="Action handler failed",
                    outcome_unknown=True,
                    error_category="handler_exception",
                    error_code="handler_exception",
                ),
                supports_idempotency=supports_idempotency,
                safe_error_type=type(exc).__name__[:64],
            )
            raise

        try:
            cls._complete(
                db,
                key,
                attempt_number,
                claim_token,
                result,
                supports_idempotency=supports_idempotency,
            )
        except Exception:
            db.rollback()
            logger.exception("Could not persist outcome for action key %s", key)
            raise
        return result

    @classmethod
    def _claim_initial(
        cls,
        db: Session,
        execution: ActionExecution,
        owner_token: Optional[str],
    ) -> tuple[bool, int, str]:
        now = datetime.utcnow()
        claim_token = str(uuid.uuid4())
        attempt_number = execution.attempt_count + 1
        start = update(ActionExecution).where(
            ActionExecution.id == execution.id,
            ActionExecution.status == ActionExecutionStatus.PENDING.value,
        )
        if owner_token is not None:
            valid_lease = select(MonitoringRunLease.run_id).where(
                MonitoringRunLease.run_id == execution.run_id,
                MonitoringRunLease.owner_token == owner_token,
                MonitoringRunLease.expires_at > now,
            )
            start = start.where(ActionExecution.run_id.in_(valid_lease))
        claimed = db.execute(
            start.values(
                status=ActionExecutionStatus.EXECUTING.value,
                attempt_count=ActionExecution.attempt_count + 1,
                started_at=now,
                updated_at=now,
                claim_token=claim_token,
                claim_expires_at=now + timedelta(seconds=ACTION_CLAIM_SECONDS),
            )
        )
        if claimed.rowcount == 1:
            db.add(
                ActionAttempt(
                    action_execution_id=execution.id,
                    attempt_number=attempt_number,
                    status=ActionAttemptStatus.EXECUTING.value,
                    started_at=now,
                )
            )
        db.commit()
        return claimed.rowcount == 1, attempt_number, claim_token

    @classmethod
    def claim_due(
        cls, db: Session, execution_id: int
    ) -> Optional[tuple[ActionExecution, int, str]]:
        now = datetime.utcnow()
        claim_token = str(uuid.uuid4())
        execution = db.get(ActionExecution, execution_id)
        if execution is None:
            return None
        attempt_number = execution.attempt_count + 1
        claimed = db.execute(
            update(ActionExecution)
            .where(
                ActionExecution.id == execution_id,
                ActionExecution.status == ActionExecutionStatus.RETRY_SCHEDULED.value,
                ActionExecution.next_attempt_at <= now,
                ActionExecution.retry_enabled.is_(True),
                ActionExecution.retry_policy.in_(
                    ("safe_failure_only", "provider_idempotent")
                ),
                ActionExecution.attempt_count < ActionExecution.max_attempts,
            )
            .values(
                status=ActionExecutionStatus.EXECUTING.value,
                attempt_count=ActionExecution.attempt_count + 1,
                started_at=now,
                updated_at=now,
                claim_token=claim_token,
                claim_expires_at=now + timedelta(seconds=ACTION_CLAIM_SECONDS),
                next_attempt_at=None,
            )
        )
        if claimed.rowcount != 1:
            db.rollback()
            return None
        db.add(
            ActionAttempt(
                action_execution_id=execution_id,
                attempt_number=attempt_number,
                status=ActionAttemptStatus.EXECUTING.value,
                started_at=now,
            )
        )
        db.commit()
        execution = db.get(ActionExecution, execution_id)
        return execution, attempt_number, claim_token

    @classmethod
    def reconcile_expired_claims(cls, db: Session) -> int:
        now = datetime.utcnow()
        expired = (
            db.query(ActionExecution)
            .filter(
                ActionExecution.status == ActionExecutionStatus.EXECUTING.value,
                ActionExecution.claim_expires_at.is_not(None),
                ActionExecution.claim_expires_at <= now,
            )
            .all()
        )
        candidates = [
            (
                execution.id,
                execution.claim_token,
                execution.attempt_count,
                execution.retry_enabled,
                execution.retry_policy,
                execution.provider_idempotency_supported,
                execution.max_attempts,
                execution.approval_request_id,
            )
            for execution in expired
        ]
        if not candidates:
            return 0
        db.commit()

        reconciled = 0
        for (
            exec_id,
            claim_token,
            attempt_count,
            retry_enabled,
            retry_policy,
            provider_idempotency_supported,
            max_attempts,
            approval_request_id,
        ) in candidates:
            can_retry = (
                retry_enabled
                and retry_policy == "provider_idempotent"
                and provider_idempotency_supported
                and attempt_count < max_attempts
            )
            status = (
                ActionExecutionStatus.RETRY_SCHEDULED.value
                if can_retry
                else (
                    ActionExecutionStatus.DEAD_LETTER.value
                    if provider_idempotency_supported and attempt_count >= max_attempts
                    else ActionExecutionStatus.OUTCOME_UNKNOWN.value
                )
            )
            claim_token_filter = (
                ActionExecution.claim_token == claim_token
                if claim_token is not None
                else ActionExecution.claim_token.is_(None)
            )
            changed = db.execute(
                update(ActionExecution)
                .where(
                    ActionExecution.id == exec_id,
                    ActionExecution.status == ActionExecutionStatus.EXECUTING.value,
                    claim_token_filter,
                    ActionExecution.attempt_count == attempt_count,
                    ActionExecution.claim_expires_at.is_not(None),
                    ActionExecution.claim_expires_at <= now,
                )
                .values(
                    status=status,
                    updated_at=now,
                    completed_at=(
                        None
                        if status == ActionExecutionStatus.RETRY_SCHEDULED.value
                        else now
                    ),
                    error_code="worker_interrupted",
                    last_error_category="worker_interrupted",
                    error_message=(
                        "Worker stopped during delivery; provider outcome is unknown."
                    ),
                    next_attempt_at=(
                        now
                        if status == ActionExecutionStatus.RETRY_SCHEDULED.value
                        else None
                    ),
                    claim_token=None,
                    claim_expires_at=None,
                )
            )
            if changed.rowcount != 1:
                db.rollback()
                continue

            db.execute(
                update(ActionAttempt)
                .where(
                    ActionAttempt.action_execution_id == exec_id,
                    ActionAttempt.attempt_number == attempt_count,
                    ActionAttempt.status == ActionAttemptStatus.EXECUTING.value,
                )
                .values(
                    status=ActionAttemptStatus.OUTCOME_UNKNOWN.value,
                    completed_at=now,
                    error_category="worker_interrupted",
                    error_code="worker_interrupted",
                    error_message=(
                        "Worker stopped during delivery; provider outcome is unknown."
                    ),
                )
            )
            if (
                status != ActionExecutionStatus.RETRY_SCHEDULED.value
                and approval_request_id is not None
            ):
                db.execute(
                    update(ApprovalRequest)
                    .where(
                        ApprovalRequest.id == approval_request_id,
                        ApprovalRequest.status == "resolving",
                    )
                    .values(
                        status="failed",
                        resolved_at=now,
                        error_message=(
                            "Action outcome unknown; manual review is required."
                        ),
                    )
                )
            db.commit()
            reconciled += 1
        return reconciled

    @classmethod
    def _complete(
        cls,
        db: Session,
        key: str,
        attempt_number: int,
        claim_token: str,
        result: ActionResult,
        *,
        supports_idempotency: bool,
        safe_error_type: Optional[str] = None,
    ) -> None:
        now = datetime.utcnow()
        execution = (
            db.query(ActionExecution)
            .filter(
                ActionExecution.idempotency_key == key,
                ActionExecution.status == ActionExecutionStatus.EXECUTING.value,
                ActionExecution.claim_token == claim_token,
            )
            .first()
        )
        if execution is None:
            db.rollback()
            raise RuntimeError("Action execution claim expired before completion")

        retryable = (
            bool(result.retryable)
            and execution.retry_policy in {"safe_failure_only", "provider_idempotent"}
        ) or (
            result.outcome_unknown
            and supports_idempotency
            and execution.retry_policy == "provider_idempotent"
        )
        if result.success:
            status = ActionExecutionStatus.SUCCEEDED.value
            attempt_status = ActionAttemptStatus.SUCCEEDED.value
            error_code = None
            error_category = None
            error_message = None
            next_attempt_at = None
        elif result.outcome_unknown and not supports_idempotency:
            status = ActionExecutionStatus.OUTCOME_UNKNOWN.value
            attempt_status = ActionAttemptStatus.OUTCOME_UNKNOWN.value
            error_code = result.error_code or "provider_outcome_unknown"
            error_category = result.error_category or "provider_outcome_unknown"
            error_message = (
                safe_error_type
                if safe_error_type
                else "The provider response did not establish the outcome."
            )
            next_attempt_at = None
        elif retryable and execution.retry_enabled:
            error_code = result.error_code or "retryable_failure"
            error_category = result.error_category or "retryable"
            if execution.attempt_count >= execution.max_attempts:
                status = ActionExecutionStatus.DEAD_LETTER.value
                attempt_status = ActionAttemptStatus.FAILED.value
                error_message = "The action exhausted its configured retry attempts."
                next_attempt_at = None
            else:
                status = ActionExecutionStatus.RETRY_SCHEDULED.value
                attempt_status = ActionAttemptStatus.FAILED.value
                delay = calculate_retry_delay(
                    attempt_number, result.retry_after_seconds
                )
                next_attempt_at = now + timedelta(seconds=delay)
                error_message = "A retry was scheduled after a retryable failure."
        else:
            status = ActionExecutionStatus.FAILED.value
            attempt_status = ActionAttemptStatus.FAILED.value
            error_code = result.error_code or (
                "handler_exception" if safe_error_type else "handler_reported_failure"
            )
            error_category = result.error_category or "permanent_failure"
            error_message = (
                f"Action handler raised {safe_error_type}."
                if safe_error_type
                else "The handler reported an unsuccessful delivery."
            )
            next_attempt_at = None

        attempt = (
            db.query(ActionAttempt)
            .filter(
                ActionAttempt.action_execution_id == execution.id,
                ActionAttempt.attempt_number == attempt_number,
                ActionAttempt.status == ActionAttemptStatus.EXECUTING.value,
            )
            .first()
        )
        if attempt is None:
            db.rollback()
            raise RuntimeError("Action attempt record is missing")
        attempt.status = attempt_status
        attempt.completed_at = now
        attempt.error_category = error_category
        attempt.error_code = error_code
        attempt.error_message = error_message
        attempt.provider_metadata = cls._safe_provider_metadata(result.output)
        if result.success and execution.action_type == "email" and execution.change_id:
            change = db.get(MonitorChange, execution.change_id)
            if change is not None:
                change.alert_sent = True
        completed_at = (
            now
            if status
            in {
                ActionExecutionStatus.SUCCEEDED.value,
                ActionExecutionStatus.FAILED.value,
                ActionExecutionStatus.OUTCOME_UNKNOWN.value,
                ActionExecutionStatus.DEAD_LETTER.value,
            }
            else None
        )
        finished = db.execute(
            update(ActionExecution)
            .where(
                ActionExecution.id == execution.id,
                ActionExecution.status == ActionExecutionStatus.EXECUTING.value,
                ActionExecution.claim_token == claim_token,
            )
            .values(
                status=status,
                updated_at=now,
                completed_at=completed_at,
                error_code=error_code,
                last_error_category=error_category,
                error_message=error_message,
                provider_metadata=attempt.provider_metadata,
                next_attempt_at=next_attempt_at,
                claim_token=None,
                claim_expires_at=None,
            )
        )
        if finished.rowcount != 1:
            db.rollback()
            raise RuntimeError("Action execution claim expired before completion")
        db.commit()
        result.execution_status = status
        result.retry_scheduled = status == ActionExecutionStatus.RETRY_SCHEDULED.value

        if execution.approval_request_id and status != ActionExecutionStatus.RETRY_SCHEDULED.value:
            request = db.get(ApprovalRequest, execution.approval_request_id)
            if request and request.status == "resolving":
                request.status = "approved" if result.success else "failed"
                request.resolved_at = now
                if result.success:
                    request.output = cls._safe_provider_metadata(result.output)
                else:
                    request.error_message = error_message
                db.commit()

    @staticmethod
    def _safe_provider_metadata(output: Optional[dict]) -> Optional[dict]:
        if not isinstance(output, dict):
            return None
        safe = {}
        for field in ("external_id", "request_id", "resource_id", "status_code"):
            value = output.get(field)
            if isinstance(value, (str, int, float, bool)):
                safe[field] = str(value)[:128] if field != "status_code" else value
        return safe or None

    @staticmethod
    def _previous_result(
        action_type: str,
        status: Optional[str],
        execution: Optional[ActionExecution],
    ) -> ActionResult:
        if status == ActionExecutionStatus.SUCCEEDED.value:
            return ActionResult(
                success=True,
                type=action_type,
                message="Action was already delivered",
                output=execution.provider_metadata if execution else None,
                execution_status=status,
            )
        if status == ActionExecutionStatus.RETRY_SCHEDULED.value:
            return ActionResult(
                success=False,
                type=action_type,
                message="Action retry is scheduled",
                retry_scheduled=True,
                execution_status=status,
            )
        if status == ActionExecutionStatus.OUTCOME_UNKNOWN.value:
            return ActionResult(
                success=False,
                type=action_type,
                message="Action outcome is unknown; manual review is required",
                outcome_unknown=True,
                execution_status=status,
            )
        if status == ActionExecutionStatus.CANCELLED.value:
            return ActionResult(
                success=False,
                type=action_type,
                message="Action was cancelled before delivery",
                execution_status=status,
            )
        if status == ActionExecutionStatus.PENDING.value:
            return ActionResult(
                success=False,
                type=action_type,
                message="Action was not started; no duplicate was sent",
                execution_status=status,
            )
        return ActionResult(
            success=False,
            type=action_type,
            message="Action was previously recorded as failed and was not retried",
            execution_status=status,
        )
