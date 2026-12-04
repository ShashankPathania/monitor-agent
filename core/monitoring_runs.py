import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import delete, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from db.models import (
    ActionAttempt,
    ActionAttemptStatus,
    ActionExecution,
    ActionExecutionStatus,
    MonitoringRun,
    MonitoringRunLease,
    MonitoringRunStatus,
)

LEASE_DURATION = timedelta(hours=1)
ACTIVE_STATUSES = {
    MonitoringRunStatus.PENDING.value,
    MonitoringRunStatus.RUNNING.value,
    MonitoringRunStatus.CAPTURE_COMPLETED.value,
    MonitoringRunStatus.ANALYSIS_COMPLETED.value,
    MonitoringRunStatus.ACTIONS_PENDING.value,
}
ALLOWED_TRANSITIONS = {
    MonitoringRunStatus.PENDING.value: {MonitoringRunStatus.RUNNING.value},
    MonitoringRunStatus.RUNNING.value: {MonitoringRunStatus.CAPTURE_COMPLETED.value},
    MonitoringRunStatus.CAPTURE_COMPLETED.value: {
        MonitoringRunStatus.ANALYSIS_COMPLETED.value,
        MonitoringRunStatus.COMPLETED.value,
    },
    MonitoringRunStatus.ANALYSIS_COMPLETED.value: {
        MonitoringRunStatus.ACTIONS_PENDING.value,
        MonitoringRunStatus.COMPLETED.value,
    },
    MonitoringRunStatus.ACTIONS_PENDING.value: {MonitoringRunStatus.COMPLETED.value},
}
_SAFE_FAILURE_DETAIL = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")


class MonitoringRunTransitionError(ValueError):
    pass


class MonitoringRunLeaseLost(MonitoringRunTransitionError):
    pass


@dataclass
class MonitoringRunClaim:
    run: MonitoringRun
    owner_token: Optional[str]
    acquired: bool
    message: Optional[str] = None


class MonitoringRunService:
    @classmethod
    def claim_or_create(
        cls,
        db: Session,
        site_id: int,
        previous_snapshot_id: Optional[int],
        proposed_run_id: str,
        owner_token: str,
    ) -> MonitoringRunClaim:
        now = datetime.utcnow()
        try:
            active_runs = (
                db.query(MonitoringRun)
                .filter(
                    MonitoringRun.site_id == site_id,
                    MonitoringRun.status.in_(ACTIVE_STATUSES),
                )
                .order_by(MonitoringRun.created_at.desc())
                .all()
            )
            if len(active_runs) > 1:
                return MonitoringRunClaim(
                    active_runs[0], None, False,
                    "Multiple incomplete runs require manual review",
                )
            if active_runs:
                return cls._claim_active(
                    db, active_runs[0], owner_token, now
                )

            latest = (
                db.query(MonitoringRun)
                .filter(MonitoringRun.site_id == site_id)
                .order_by(MonitoringRun.created_at.desc())
                .first()
            )
            if latest and latest.status == MonitoringRunStatus.FAILED.value:
                resume_status = cls._retry_status(latest)
                if resume_status is None:
                    return MonitoringRunClaim(
                        latest, None, False,
                        "The latest run requires manual review and was not retried",
                    )
                return cls._claim_failed(
                    db, latest, resume_status, owner_token, now
                )

            run = MonitoringRun(
                run_id=proposed_run_id,
                site_id=site_id,
                status=MonitoringRunStatus.PENDING.value,
                run_metadata={
                    "attempt_count": 1,
                    "previous_snapshot_id": previous_snapshot_id,
                },
            )
            db.add(run)
            db.flush()
            db.add(
                MonitoringRunLease(
                    run_id=run.run_id,
                    site_id=site_id,
                    owner_token=owner_token,
                    expires_at=now + LEASE_DURATION,
                )
            )
            db.commit()
            db.refresh(run)
            return MonitoringRunClaim(run, owner_token, True)
        except IntegrityError:
            db.rollback()
            lease = (
                db.query(MonitoringRunLease)
                .filter(MonitoringRunLease.site_id == site_id)
                .first()
            )
            if lease:
                run = db.get(MonitoringRun, lease.run_id)
                if run:
                    return MonitoringRunClaim(
                        run, None, False, "A monitoring run is already in progress"
                    )
            raise
        except Exception:
            db.rollback()
            raise

    @classmethod
    def _claim_active(
        cls,
        db: Session,
        run: MonitoringRun,
        owner_token: str,
        now: datetime,
    ) -> MonitoringRunClaim:
        lease = (
            db.query(MonitoringRunLease)
            .filter(MonitoringRunLease.site_id == run.site_id)
            .first()
        )
        if lease and lease.run_id != run.run_id:
            return MonitoringRunClaim(
                run, None, False, "Run lease does not match; manual review is required"
            )
        if lease and lease.expires_at > now:
            return MonitoringRunClaim(
                run, None, False, "A monitoring run is already in progress"
            )

        if lease is None:
            lease = MonitoringRunLease(
                run_id=run.run_id,
                site_id=run.site_id,
                owner_token=owner_token,
                expires_at=now + LEASE_DURATION,
            )
            db.add(lease)
        else:
            result = db.execute(
                update(MonitoringRunLease)
                .where(
                    MonitoringRunLease.run_id == run.run_id,
                    MonitoringRunLease.owner_token == lease.owner_token,
                    MonitoringRunLease.expires_at <= now,
                )
                .values(
                    owner_token=owner_token,
                    expires_at=now + LEASE_DURATION,
                )
            )
            if result.rowcount != 1:
                db.rollback()
                return MonitoringRunClaim(
                    run, None, False, "A monitoring run is already in progress"
                )

        metadata = run.run_metadata
        if not isinstance(metadata, dict):
            cls._persist_permanent_failure(
                db, run, "recovery", "InvalidPersistedState"
            )
            return MonitoringRunClaim(
                run, None, False, "Run metadata is invalid; manual review is required"
            )
        if run.status == MonitoringRunStatus.ACTIONS_PENDING.value:
            if (
                not metadata.get("report_data")
                or metadata.get("action_dispatch_started_at") is not None
            ):
                cls._persist_permanent_failure(
                    db,
                    run,
                    "actions",
                    "DispatchOutcomeUnknown"
                    if metadata.get("action_dispatch_started_at") is not None
                    else "InvalidPersistedState",
                )
                return MonitoringRunClaim(
                    run, None, False,
                    "Action outcome is unknown or required action state is missing; manual review is required",
                )

        try:
            run.run_metadata = cls._with_attempt(metadata)
        except MonitoringRunTransitionError:
            cls._persist_permanent_failure(
                db, run, "recovery", "InvalidPersistedState"
            )
            return MonitoringRunClaim(
                run, None, False, "Run metadata is invalid; manual review is required"
            )
        run.updated_at = now
        try:
            db.commit()
            db.refresh(run)
        except Exception:
            db.rollback()
            raise
        return MonitoringRunClaim(run, owner_token, True)

    @classmethod
    def _claim_failed(
        cls,
        db: Session,
        run: MonitoringRun,
        resume_status: str,
        owner_token: str,
        now: datetime,
    ) -> MonitoringRunClaim:
        if resume_status not in ACTIVE_STATUSES:
            cls._persist_permanent_failure(db, run, "recovery", "InvalidPersistedState")
            return MonitoringRunClaim(
                run, None, False, "Persisted resume state is invalid; manual review is required"
            )
        if not isinstance(run.run_metadata, dict):
            cls._persist_permanent_failure(db, run, "recovery", "InvalidPersistedState")
            return MonitoringRunClaim(
                run, None, False, "Run metadata is invalid; manual review is required"
            )
        lease = (
            db.query(MonitoringRunLease)
            .filter(MonitoringRunLease.site_id == run.site_id)
            .first()
        )
        if lease and lease.expires_at > now:
            return MonitoringRunClaim(
                run, None, False, "A monitoring run is already in progress"
            )
        if lease:
            result = db.execute(
                update(MonitoringRunLease)
                .where(
                    MonitoringRunLease.site_id == run.site_id,
                    MonitoringRunLease.expires_at <= now,
                )
                .values(
                    run_id=run.run_id,
                    owner_token=owner_token,
                    expires_at=now + LEASE_DURATION,
                )
            )
            if result.rowcount != 1:
                db.rollback()
                return MonitoringRunClaim(
                    run, None, False, "A monitoring run is already in progress"
                )
        else:
            db.add(
                MonitoringRunLease(
                    run_id=run.run_id,
                    site_id=run.site_id,
                    owner_token=owner_token,
                    expires_at=now + LEASE_DURATION,
                )
            )
        run.status = resume_status
        run.failure_details = None
        run.updated_at = now
        run.completed_at = None
        try:
            run.run_metadata = cls._with_attempt(run.run_metadata)
        except MonitoringRunTransitionError:
            db.rollback()
            cls._persist_permanent_failure(
                db, run, "recovery", "InvalidPersistedState"
            )
            return MonitoringRunClaim(
                run, None, False, "Run metadata is invalid; manual review is required"
            )
        try:
            db.commit()
            db.refresh(run)
        except IntegrityError:
            db.rollback()
            lease = (
                db.query(MonitoringRunLease)
                .filter(MonitoringRunLease.site_id == run.site_id)
                .first()
            )
            if lease:
                current = db.get(MonitoringRun, lease.run_id)
                if current:
                    return MonitoringRunClaim(
                        current, None, False, "A monitoring run is already in progress"
                    )
            raise
        except Exception:
            db.rollback()
            raise
        return MonitoringRunClaim(run, owner_token, True)

    @staticmethod
    def _retry_status(run: MonitoringRun) -> Optional[str]:
        details = run.failure_details
        metadata = run.run_metadata
        if not isinstance(details, dict) or not isinstance(metadata, dict):
            return None
        if details.get("retryable") is True:
            resume_status = details.get("resume_status")
            return resume_status if resume_status in ACTIVE_STATUSES else None
        if "retryable" in details:
            return None

        stage = details.get("stage")
        if stage == "capture":
            return (
                MonitoringRunStatus.CAPTURE_COMPLETED.value
                if metadata.get("snapshot_id")
                else MonitoringRunStatus.RUNNING.value
            )
        if stage in {"analysis", "reporting"}:
            if metadata.get("change_id"):
                return MonitoringRunStatus.ANALYSIS_COMPLETED.value
            if metadata.get("snapshot_id"):
                return MonitoringRunStatus.CAPTURE_COMPLETED.value
            return MonitoringRunStatus.RUNNING.value
        if stage == "startup":
            return MonitoringRunStatus.RUNNING.value
        return None

    @staticmethod
    def _with_attempt(metadata: dict) -> dict:
        attempt_count = metadata.get("attempt_count", 0)
        if not isinstance(attempt_count, int) or isinstance(attempt_count, bool):
            raise MonitoringRunTransitionError("Run attempt count is invalid")
        return {**metadata, "attempt_count": attempt_count + 1}

    @staticmethod
    def _persist_permanent_failure(
        db: Session, run: MonitoringRun, stage: str, error_type: str
    ) -> None:
        try:
            run.status = MonitoringRunStatus.FAILED.value
            run.updated_at = datetime.utcnow()
            run.completed_at = run.updated_at
            run.failure_details = {
                "stage": stage,
                "error_type": error_type,
                "retryable": False,
            }
            db.execute(
                delete(MonitoringRunLease).where(
                    MonitoringRunLease.run_id == run.run_id
                )
            )
            MonitoringRunService._settle_action_executions(
                db, run.run_id, run.updated_at
            )
            db.commit()
            db.refresh(run)
        except Exception:
            db.rollback()
            raise

    @staticmethod
    def transition(
        db: Session,
        run_id: str,
        owner_token: str,
        expected_status: str,
        new_status: str,
        *,
        metadata_patch: Optional[dict] = None,
    ) -> None:
        allowed = new_status == expected_status or new_status in ALLOWED_TRANSITIONS.get(
            expected_status, set()
        )
        if not allowed or (new_status == expected_status and not metadata_patch):
            raise MonitoringRunTransitionError(
                f"Transition from {expected_status!r} to {new_status!r} is not allowed"
            )
        now = datetime.utcnow()
        try:
            metadata = (
                db.query(MonitoringRun.run_metadata)
                .filter(MonitoringRun.run_id == run_id)
                .scalar()
            )
            if not isinstance(metadata, dict):
                raise MonitoringRunTransitionError("Run metadata is invalid")

            values = {
                "status": new_status,
                "updated_at": now,
            }
            if metadata_patch:
                values["run_metadata"] = {**metadata, **metadata_patch}
            if new_status == MonitoringRunStatus.RUNNING.value and expected_status == MonitoringRunStatus.PENDING.value:
                values["started_at"] = now
            if new_status == MonitoringRunStatus.CAPTURE_COMPLETED.value:
                values["capture_completed_at"] = now
            if new_status == MonitoringRunStatus.ANALYSIS_COMPLETED.value:
                values["analysis_completed_at"] = now
            terminal = new_status == MonitoringRunStatus.COMPLETED.value
            if terminal:
                values["completed_at"] = now

            lease_owner = select(MonitoringRunLease.run_id).where(
                MonitoringRunLease.run_id == run_id,
                MonitoringRunLease.owner_token == owner_token,
                MonitoringRunLease.expires_at > now,
            )
            result = db.execute(
                update(MonitoringRun)
                .where(
                    MonitoringRun.run_id == run_id,
                    MonitoringRun.status == expected_status,
                    MonitoringRun.run_id.in_(lease_owner),
                )
                .values(**values)
            )
            if result.rowcount != 1:
                raise MonitoringRunLeaseLost(
                    "Monitoring run state or lease changed concurrently"
                )
            if terminal:
                db.execute(
                    delete(MonitoringRunLease).where(
                        MonitoringRunLease.run_id == run_id,
                        MonitoringRunLease.owner_token == owner_token,
                    )
                )
            else:
                lease_result = db.execute(
                    update(MonitoringRunLease)
                    .where(
                        MonitoringRunLease.run_id == run_id,
                        MonitoringRunLease.owner_token == owner_token,
                    )
                    .values(expires_at=now + LEASE_DURATION)
                )
                if lease_result.rowcount != 1:
                    raise MonitoringRunLeaseLost("Monitoring run lease was lost")
            db.commit()
        except Exception:
            db.rollback()
            raise

    @staticmethod
    def renew(db: Session, run_id: str, owner_token: str) -> None:
        now = datetime.utcnow()
        try:
            result = db.execute(
                update(MonitoringRunLease)
                .where(
                    MonitoringRunLease.run_id == run_id,
                    MonitoringRunLease.owner_token == owner_token,
                    MonitoringRunLease.expires_at > now,
                )
                .values(expires_at=now + LEASE_DURATION)
            )
            if result.rowcount != 1:
                raise MonitoringRunLeaseLost("Monitoring run lease was lost")
            db.commit()
        except Exception:
            db.rollback()
            raise

    @staticmethod
    def mark_action_dispatch_started(
        db: Session, run_id: str, owner_token: str
    ) -> None:
        status = (
            db.query(MonitoringRun.status)
            .filter(MonitoringRun.run_id == run_id)
            .scalar()
        )
        metadata = (
            db.query(MonitoringRun.run_metadata)
            .filter(MonitoringRun.run_id == run_id)
            .scalar()
        )
        if status != MonitoringRunStatus.ACTIONS_PENDING.value:
            raise MonitoringRunTransitionError("Run is not ready for action dispatch")
        if not isinstance(metadata, dict):
            raise MonitoringRunTransitionError("Run metadata is invalid")
        if metadata.get("action_dispatch_started_at") is not None:
            raise MonitoringRunTransitionError("Action dispatch was already started")
        MonitoringRunService.transition(
            db,
            run_id,
            owner_token,
            MonitoringRunStatus.ACTIONS_PENDING.value,
            MonitoringRunStatus.ACTIONS_PENDING.value,
            metadata_patch={
                "action_dispatch_started_at": datetime.utcnow().isoformat()
            },
        )

    @staticmethod
    def fail(
        db: Session,
        run_id: str,
        owner_token: str,
        failure_stage: str,
        failure_type: str,
        *,
        retryable: bool,
    ) -> None:
        if (
            not _SAFE_FAILURE_DETAIL.fullmatch(failure_stage)
            or not _SAFE_FAILURE_DETAIL.fullmatch(failure_type)
        ):
            raise ValueError("Failure stage and error type must be safe identifiers")
        now = datetime.utcnow()
        try:
            current_status = (
                db.query(MonitoringRun.status)
                .filter(MonitoringRun.run_id == run_id)
                .scalar()
            )
            if current_status not in ACTIVE_STATUSES:
                raise MonitoringRunTransitionError("Run is not in a recoverable state")
            lease_owner = select(MonitoringRunLease.run_id).where(
                MonitoringRunLease.run_id == run_id,
                MonitoringRunLease.owner_token == owner_token,
                MonitoringRunLease.expires_at > now,
            )
            values = {
                "status": MonitoringRunStatus.FAILED.value,
                "updated_at": now,
                "completed_at": now,
                "failure_details": {
                    "stage": failure_stage,
                    "error_type": failure_type,
                    "retryable": retryable,
                    "resume_status": current_status if retryable else None,
                },
            }
            result = db.execute(
                update(MonitoringRun)
                .where(
                    MonitoringRun.run_id == run_id,
                    MonitoringRun.status == current_status,
                    MonitoringRun.run_id.in_(lease_owner),
                )
                .values(**values)
            )
            if result.rowcount != 1:
                raise MonitoringRunLeaseLost("Monitoring run lease was lost")
            db.execute(
                delete(MonitoringRunLease).where(
                    MonitoringRunLease.run_id == run_id,
                    MonitoringRunLease.owner_token == owner_token,
                )
            )
            if not retryable:
                MonitoringRunService._settle_action_executions(db, run_id, now)
            db.commit()
        except Exception:
            db.rollback()
            raise

    @staticmethod
    def _settle_action_executions(db: Session, run_id: str, now: datetime) -> None:
        executing_ids = list(
            db.scalars(
                select(ActionExecution.id).where(
                    ActionExecution.run_id == run_id,
                    ActionExecution.status == ActionExecutionStatus.EXECUTING.value,
                )
            ).all()
        )
        db.execute(
            update(ActionExecution)
            .where(
                ActionExecution.run_id == run_id,
                ActionExecution.status == ActionExecutionStatus.PENDING.value,
            )
            .values(
                status=ActionExecutionStatus.CANCELLED.value,
                updated_at=now,
                completed_at=now,
                error_code="dispatch_not_started",
                last_error_category="dispatch_not_started",
                error_message="Run ended before this action started.",
                next_attempt_at=None,
                claim_token=None,
                claim_expires_at=None,
            )
        )
        db.execute(
            update(ActionExecution)
            .where(
                ActionExecution.run_id == run_id,
                ActionExecution.status == ActionExecutionStatus.EXECUTING.value,
            )
            .values(
                status=ActionExecutionStatus.OUTCOME_UNKNOWN.value,
                updated_at=now,
                completed_at=now,
                error_code="process_interrupted",
                last_error_category="process_interrupted",
                error_message="The process ended while the handler was executing.",
                next_attempt_at=None,
                claim_token=None,
                claim_expires_at=None,
            )
        )
        if executing_ids:
            db.execute(
                update(ActionAttempt)
                .where(
                    ActionAttempt.action_execution_id.in_(executing_ids),
                    ActionAttempt.status == ActionAttemptStatus.EXECUTING.value,
                )
                .values(
                    status=ActionAttemptStatus.OUTCOME_UNKNOWN.value,
                    completed_at=now,
                    error_category="process_interrupted",
                    error_code="process_interrupted",
                    error_message=(
                        "The process ended while the handler was executing."
                    ),
                )
            )
