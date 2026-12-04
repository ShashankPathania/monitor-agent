import uuid
from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker

from core.actions.base import ActionResult
from core.actions.executions import ActionExecutionService
from core.monitoring_runs import (
    LEASE_DURATION,
    MonitoringRunLeaseLost,
    MonitoringRunService,
    MonitoringRunTransitionError,
)
from db.base import Base
from db.models import (
    ActionAttempt,
    ActionAttemptStatus,
    ActionExecution,
    ActionExecutionStatus,
    MonitorSite,
    MonitoringRun,
    MonitoringRunLease,
    MonitoringRunStatus,
    User,
)


def _create_site(db):
    user = User(email=f"{uuid.uuid4().hex}@example.com", hashed_password="test")
    db.add(user)
    db.flush()
    site = MonitorSite(user_id=user.id, instruction="Monitor a public page")
    db.add(site)
    db.commit()
    db.refresh(site)
    return site


def _claim(db, site, owner_token=None):
    return MonitoringRunService.claim_or_create(
        db,
        site.id,
        None,
        str(uuid.uuid4()),
        owner_token or str(uuid.uuid4()),
    )


def test_create_all_adds_run_lease_table_to_existing_schema():
    engine = create_engine("sqlite:///:memory:")
    existing_tables = [
        table for table in Base.metadata.sorted_tables
        if table.name != MonitoringRunLease.__tablename__
    ]
    try:
        Base.metadata.create_all(engine, tables=existing_tables)
        assert MonitoringRunLease.__tablename__ not in inspect(engine).get_table_names()

        Base.metadata.create_all(engine)
        assert MonitoringRunLease.__tablename__ in inspect(engine).get_table_names()
    finally:
        engine.dispose()


def test_run_creation_is_persisted_and_readable_from_a_new_session(db):
    site = _create_site(db)
    claim = _claim(db, site)

    session_factory = sessionmaker(bind=db.get_bind())
    restarted_session = session_factory()
    try:
        persisted = restarted_session.get(MonitoringRun, claim.run.run_id)
        assert persisted is not None
        assert persisted.site_id == site.id
        assert persisted.status == MonitoringRunStatus.PENDING.value
        assert persisted.created_at is not None
        assert persisted.run_metadata["previous_snapshot_id"] is None
    finally:
        restarted_session.close()


def test_run_lifecycle_persists_legal_transitions_and_timestamps(db):
    site = _create_site(db)
    claim = _claim(db, site)
    run_id = claim.run.run_id
    owner = claim.owner_token

    MonitoringRunService.transition(
        db, run_id, owner, MonitoringRunStatus.PENDING.value,
        MonitoringRunStatus.RUNNING.value,
    )
    MonitoringRunService.transition(
        db, run_id, owner, MonitoringRunStatus.RUNNING.value,
        MonitoringRunStatus.CAPTURE_COMPLETED.value,
        metadata_patch={"snapshot_id": 1, "change_detected": True},
    )
    MonitoringRunService.transition(
        db, run_id, owner, MonitoringRunStatus.CAPTURE_COMPLETED.value,
        MonitoringRunStatus.ANALYSIS_COMPLETED.value,
        metadata_patch={"change_id": 1},
    )
    MonitoringRunService.transition(
        db, run_id, owner, MonitoringRunStatus.ANALYSIS_COMPLETED.value,
        MonitoringRunStatus.ACTIONS_PENDING.value,
        metadata_patch={
            "report_data": {
                "title": "Change detected",
                "summary": "A tracked value changed",
                "recommended_actions": [],
            }
        },
    )
    MonitoringRunService.transition(
        db, run_id, owner, MonitoringRunStatus.ACTIONS_PENDING.value,
        MonitoringRunStatus.COMPLETED.value,
    )

    db.expire_all()
    run = db.get(MonitoringRun, run_id)
    assert run.status == MonitoringRunStatus.COMPLETED.value
    assert run.started_at is not None
    assert run.capture_completed_at is not None
    assert run.analysis_completed_at is not None
    assert run.completed_at is not None
    assert run.updated_at >= run.created_at
    assert db.get(MonitoringRunLease, run_id) is None


def test_run_rejects_invalid_transition(db):
    site = _create_site(db)
    claim = _claim(db, site)

    with pytest.raises(MonitoringRunTransitionError):
        MonitoringRunService.transition(
            db,
            claim.run.run_id,
            claim.owner_token,
            MonitoringRunStatus.PENDING.value,
            MonitoringRunStatus.ANALYSIS_COMPLETED.value,
        )

    db.expire_all()
    assert (
        db.get(MonitoringRun, claim.run.run_id).status
        == MonitoringRunStatus.PENDING.value
    )


def test_failure_details_survive_session_restart_and_are_retryable(db):
    site = _create_site(db)
    claim = _claim(db, site)
    run_id = claim.run.run_id
    owner = claim.owner_token
    MonitoringRunService.transition(
        db, run_id, owner, MonitoringRunStatus.PENDING.value,
        MonitoringRunStatus.RUNNING.value,
    )
    MonitoringRunService.fail(
        db, run_id, owner, "capture", "CaptureError", retryable=True
    )

    session_factory = sessionmaker(bind=db.get_bind())
    restarted_session = session_factory()
    try:
        persisted = restarted_session.get(MonitoringRun, run_id)
        assert persisted.status == MonitoringRunStatus.FAILED.value
        assert persisted.failure_details == {
            "stage": "capture",
            "error_type": "CaptureError",
            "retryable": True,
            "resume_status": MonitoringRunStatus.RUNNING.value,
        }
        assert persisted.completed_at is not None
    finally:
        restarted_session.close()


def test_retry_reuses_failed_run_and_resumes_from_last_safe_stage(db):
    site = _create_site(db)
    claim = _claim(db, site)
    run_id = claim.run.run_id
    owner = claim.owner_token
    MonitoringRunService.transition(
        db, run_id, owner, MonitoringRunStatus.PENDING.value,
        MonitoringRunStatus.RUNNING.value,
    )
    MonitoringRunService.transition(
        db, run_id, owner, MonitoringRunStatus.RUNNING.value,
        MonitoringRunStatus.CAPTURE_COMPLETED.value,
        metadata_patch={"snapshot_id": 42, "change_detected": True},
    )
    MonitoringRunService.fail(
        db, run_id, owner, "analysis", "AnalysisError", retryable=True
    )

    resumed = _claim(db, site)

    assert resumed.acquired is True
    assert resumed.run.run_id == run_id
    assert resumed.run.status == MonitoringRunStatus.CAPTURE_COMPLETED.value
    assert resumed.run.completed_at is None
    assert resumed.run.run_metadata["attempt_count"] == 2
    assert resumed.run.run_metadata["snapshot_id"] == 42


def test_stale_worker_cannot_update_after_another_worker_reclaims_lease(db):
    site = _create_site(db)
    first = _claim(db, site)
    run_id = first.run.run_id
    MonitoringRunService.transition(
        db, run_id, first.owner_token, MonitoringRunStatus.PENDING.value,
        MonitoringRunStatus.RUNNING.value,
    )
    db.query(MonitoringRunLease).filter(
        MonitoringRunLease.run_id == run_id
    ).update(
        {MonitoringRunLease.expires_at: datetime.utcnow() - LEASE_DURATION}
    )
    db.commit()

    second_session = sessionmaker(bind=db.get_bind())()
    try:
        second = MonitoringRunService.claim_or_create(
            second_session,
            site.id,
            None,
            str(uuid.uuid4()),
            str(uuid.uuid4()),
        )
        assert second.acquired is True
        assert second.run.run_id == run_id

        with pytest.raises(MonitoringRunLeaseLost):
            MonitoringRunService.transition(
                db,
                run_id,
                first.owner_token,
                MonitoringRunStatus.RUNNING.value,
                MonitoringRunStatus.CAPTURE_COMPLETED.value,
            )
    finally:
        second_session.close()


def test_dispatch_marker_prevents_automatic_action_replay(db, monkeypatch):
    from core.actions.registry import ActionHandlerRegistry
    from core.actions.retry_worker import process_due_action_retries

    site = _create_site(db)
    claim = _claim(db, site)
    run_id = claim.run.run_id
    owner = claim.owner_token
    MonitoringRunService.transition(
        db, run_id, owner, MonitoringRunStatus.PENDING.value,
        MonitoringRunStatus.RUNNING.value,
    )
    MonitoringRunService.transition(
        db, run_id, owner, MonitoringRunStatus.RUNNING.value,
        MonitoringRunStatus.CAPTURE_COMPLETED.value,
        metadata_patch={"snapshot_id": 42, "change_detected": True},
    )
    MonitoringRunService.transition(
        db, run_id, owner, MonitoringRunStatus.CAPTURE_COMPLETED.value,
        MonitoringRunStatus.ANALYSIS_COMPLETED.value,
        metadata_patch={"change_id": 43},
    )
    MonitoringRunService.transition(
        db, run_id, owner, MonitoringRunStatus.ANALYSIS_COMPLETED.value,
        MonitoringRunStatus.ACTIONS_PENDING.value,
        metadata_patch={
            "report_data": {
                "title": "Change detected",
                "summary": "A tracked value changed",
                "recommended_actions": [],
            }
        },
    )
    active_execution = ActionExecution(
        idempotency_key="a" * 64,
        run_id=run_id,
        site_id=site.id,
        action_type="executing",
        status=ActionExecutionStatus.EXECUTING.value,
        attempt_count=1,
        claim_token="active-action-claim",
        claim_expires_at=datetime.utcnow() + timedelta(minutes=5),
    )
    db.add_all(
        [
            active_execution,
            ActionExecution(
                idempotency_key="b" * 64,
                run_id=run_id,
                site_id=site.id,
                action_type="pending",
                status=ActionExecutionStatus.PENDING.value,
            ),
        ]
    )
    db.flush()
    db.add(
        ActionAttempt(
            action_execution_id=active_execution.id,
            attempt_number=1,
            status=ActionAttemptStatus.EXECUTING.value,
            started_at=datetime.utcnow(),
        )
    )
    db.commit()
    MonitoringRunService.mark_action_dispatch_started(db, run_id, owner)
    db.query(MonitoringRunLease).filter(
        MonitoringRunLease.run_id == run_id
    ).update(
        {MonitoringRunLease.expires_at: datetime.utcnow() - LEASE_DURATION}
    )
    db.commit()

    resumed = _claim(db, site)

    assert resumed.acquired is False
    assert resumed.run.status == MonitoringRunStatus.FAILED.value
    assert resumed.run.failure_details["retryable"] is False
    assert resumed.run.failure_details["error_type"] == "DispatchOutcomeUnknown"
    records = {
        record.action_type: record.status
        for record in db.query(ActionExecution).filter(
            ActionExecution.run_id == run_id
        )
    }
    assert records == {
        "executing": ActionExecutionStatus.OUTCOME_UNKNOWN.value,
        "pending": ActionExecutionStatus.CANCELLED.value,
    }
    db.refresh(active_execution)
    attempt = db.query(ActionAttempt).filter_by(
        action_execution_id=active_execution.id
    ).one()
    assert attempt.status == ActionAttemptStatus.OUTCOME_UNKNOWN.value
    assert attempt.completed_at is not None
    assert attempt.error_code == "process_interrupted"
    assert active_execution.claim_token is None
    assert active_execution.claim_expires_at is None
    assert active_execution.error_code == "process_interrupted"

    with pytest.raises(RuntimeError, match="claim expired before completion"):
        ActionExecutionService._complete(
            db,
            active_execution.idempotency_key,
            1,
            "active-action-claim",
            ActionResult(success=True, type="executing", message="Delivered"),
            supports_idempotency=True,
        )
    db.refresh(active_execution)
    db.refresh(attempt)
    assert active_execution.status == ActionExecutionStatus.OUTCOME_UNKNOWN.value
    assert attempt.status == ActionAttemptStatus.OUTCOME_UNKNOWN.value
    monkeypatch.setattr(
        "core.actions.retry_worker.build_default_registry",
        lambda: ActionHandlerRegistry(),
    )
    assert process_due_action_retries(db) == 0


@pytest.mark.parametrize("settlement_kind", ["fail", "permanent_recovery"])
def test_run_settlement_rolls_back_if_attempt_reconciliation_fails(
    db, monkeypatch, settlement_kind
):
    site = _create_site(db)
    claim = _claim(db, site)
    run_id = claim.run.run_id
    execution = ActionExecution(
        idempotency_key="c" * 64,
        run_id=run_id,
        site_id=site.id,
        action_type="webhook",
        status=ActionExecutionStatus.EXECUTING.value,
        attempt_count=1,
        claim_token="rollback-claim",
        claim_expires_at=datetime.utcnow() + timedelta(minutes=5),
    )
    db.add(execution)
    db.flush()
    attempt = ActionAttempt(
        action_execution_id=execution.id,
        attempt_number=1,
        status=ActionAttemptStatus.EXECUTING.value,
        started_at=datetime.utcnow(),
    )
    db.add(attempt)
    db.commit()

    original_execute = db.execute

    def fail_attempt_update(statement, *args, **kwargs):
        if getattr(getattr(statement, "table", None), "name", None) == "action_attempts":
            raise RuntimeError("injected attempt settlement failure")
        return original_execute(statement, *args, **kwargs)

    def settle():
        if settlement_kind == "fail":
            MonitoringRunService.fail(
                db,
                run_id,
                claim.owner_token,
                "actions",
                "DispatchError",
                retryable=False,
            )
        else:
            MonitoringRunService._persist_permanent_failure(
                db, db.get(MonitoringRun, run_id), "actions", "DispatchError"
            )

    monkeypatch.setattr(db, "execute", fail_attempt_update)
    with pytest.raises(RuntimeError, match="injected attempt settlement failure"):
        settle()

    monkeypatch.setattr(db, "execute", original_execute)
    db.expire_all()
    assert db.get(MonitoringRun, run_id).status == MonitoringRunStatus.PENDING.value
    assert db.get(MonitoringRunLease, run_id) is not None
    assert db.get(ActionExecution, execution.id).status == (
        ActionExecutionStatus.EXECUTING.value
    )
    assert db.get(ActionAttempt, attempt.id).status == ActionAttemptStatus.EXECUTING.value

    settle()
    db.expire_all()
    assert db.get(MonitoringRun, run_id).status == MonitoringRunStatus.FAILED.value
    assert db.get(ActionExecution, execution.id).status == (
        ActionExecutionStatus.OUTCOME_UNKNOWN.value
    )
    assert db.get(ActionAttempt, attempt.id).status == (
        ActionAttemptStatus.OUTCOME_UNKNOWN.value
    )
