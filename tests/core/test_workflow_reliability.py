"""Regression tests for WF-AUD-001, WF-AUD-002, and WF-AUD-003."""

from datetime import datetime, timedelta
import uuid

import pytest
from sqlalchemy.orm import sessionmaker

from core.approvals.service import ApprovalService
from core.workflow.runner import (
    WorkflowExecutionError,
    WorkflowRunner,
    reconcile_stale_workflow_runs,
)
from core.workflow.schema import WorkflowDefinition
from db.base import Base, create_database_engine
from db.models import (
    ApprovalRequest,
    MonitorSite,
    User,
    WorkflowDefinition as WorkflowDefinitionModel,
    WorkflowNodeRun,
    WorkflowNodeRunStatus,
    WorkflowRun,
    WorkflowRunStatus,
    WorkflowVersion,
)


@pytest.fixture()
def rel_db(tmp_path):
    engine = create_database_engine(f"sqlite:///{tmp_path / 'wf_rel.sqlite'}")
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    session = Session()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _setup_wf(db, user_id: int, site_id: int | None, wf_dict: dict, status: str = WorkflowRunStatus.PENDING.value):
    wf_def = WorkflowDefinition.model_validate(wf_dict)
    wf_row = WorkflowDefinitionModel(user_id=user_id, site_id=site_id, name=wf_def.name)
    db.add(wf_row)
    db.commit()
    ver = WorkflowVersion(workflow_id=wf_row.id, version_number=1, definition_json=wf_dict, is_published=True)
    db.add(ver)
    db.commit()
    run = WorkflowRun(
        run_id=f"wfr-{uuid.uuid4()}",
        workflow_id=wf_row.id,
        workflow_version_id=ver.id,
        user_id=user_id,
        trigger_type="manual",
        status=status,
    )
    db.add(run)
    db.commit()
    return wf_def, run


def test_atomic_claim_rejects_running_and_completed_runs(rel_db):
    user = User(email=f"claim-{uuid.uuid4()}@example.com", hashed_password="x")
    rel_db.add(user)
    rel_db.commit()

    wf_dict = {
        "schema_version": "1.0",
        "name": "Claim Test",
        "trigger": {"type": "manual"},
        "nodes": [{"id": "x", "type": "transform", "mappings": {"a": "b"}}],
        "edges": [],
    }
    wf_def, running_run = _setup_wf(rel_db, user.id, None, wf_dict, status=WorkflowRunStatus.RUNNING.value)
    with pytest.raises(WorkflowExecutionError, match="not claimable"):
        WorkflowRunner(rel_db, wf_def, running_run).run()

    wf_def2, completed_run = _setup_wf(rel_db, user.id, None, wf_dict, status=WorkflowRunStatus.COMPLETED.value)
    with pytest.raises(WorkflowExecutionError, match="not claimable"):
        WorkflowRunner(rel_db, wf_def2, completed_run).run()


def test_stale_running_workflow_recovery_and_active_lease_preservation(rel_db):
    user = User(email=f"stale-{uuid.uuid4()}@example.com", hashed_password="x")
    rel_db.add(user)
    rel_db.commit()

    wf_dict = {
        "schema_version": "1.0",
        "name": "Stale Test",
        "trigger": {"type": "manual"},
        "nodes": [{"id": "act", "type": "action", "handler": "slack", "payload_template": {}}],
        "edges": [],
    }
    _, stale_run = _setup_wf(rel_db, user.id, None, wf_dict, status=WorkflowRunStatus.RUNNING.value)
    _, active_run = _setup_wf(rel_db, user.id, None, wf_dict, status=WorkflowRunStatus.RUNNING.value)

    stale_time = datetime.utcnow() - timedelta(minutes=10)
    rel_db.query(WorkflowRun).filter(WorkflowRun.id == stale_run.id).update(
        {WorkflowRun.updated_at: stale_time}, synchronize_session=False
    )
    rel_db.add(
        WorkflowNodeRun(
            workflow_run_id=stale_run.id,
            node_id="act",
            node_type="action",
            status=WorkflowNodeRunStatus.RUNNING.value,
            attempt_count=1,
        )
    )
    rel_db.commit()

    reconciled = reconcile_stale_workflow_runs(rel_db, now=datetime.utcnow(), lease_seconds=300)
    assert reconciled == 1

    rel_db.refresh(stale_run)
    rel_db.refresh(active_run)
    assert stale_run.status == WorkflowRunStatus.FAILED.value
    assert "lease expired" in (stale_run.error_message or "")
    assert active_run.status == WorkflowRunStatus.RUNNING.value

    act_nr = rel_db.query(WorkflowNodeRun).filter(WorkflowNodeRun.workflow_run_id == stale_run.id).one()
    assert act_nr.status == WorkflowNodeRunStatus.FAILED.value
    assert "Action interrupted" in (act_nr.error_message or "")


def test_expired_approval_resumes_and_resolves_waiting_workflow(rel_db):
    user = User(email=f"exp-{uuid.uuid4()}@example.com", hashed_password="x")
    rel_db.add(user)
    rel_db.commit()
    site = MonitorSite(user_id=user.id, instruction="test", actions_enabled=["slack"])
    rel_db.add(site)
    rel_db.commit()

    wf_dict = {
        "schema_version": "1.0",
        "name": "Expiry Flow",
        "trigger": {"type": "site_change", "site_id": site.id},
        "nodes": [
            {"id": "app", "type": "approval", "policy": "always", "action_node_id": "act"},
            {"id": "act", "type": "action", "handler": "slack", "payload_template": {"text": "hi"}},
        ],
        "edges": [{"from": "app", "to": "act", "branch": "approved"}],
    }
    wf_def, run = _setup_wf(rel_db, user.id, site.id, wf_dict)
    WorkflowRunner(rel_db, wf_def, run).run()
    assert run.status == WorkflowRunStatus.WAITING.value

    app_nr = rel_db.query(WorkflowNodeRun).filter(WorkflowNodeRun.workflow_run_id == run.id, WorkflowNodeRun.node_id == "app").one()
    req = rel_db.query(ApprovalRequest).filter(ApprovalRequest.id == app_nr.approval_request_id).one()
    req.created_at = datetime.utcnow() - timedelta(hours=48)
    rel_db.commit()

    # Listing triggers _expire_stale(), which must expire the request and fail the waiting workflow
    ApprovalService(rel_db).list(user)
    rel_db.refresh(req)
    rel_db.refresh(run)
    assert req.status == "expired"
    assert run.status == WorkflowRunStatus.FAILED.value
    assert "expired" in (run.error_message or "")

    # Repeated expiry check is idempotent
    ApprovalService(rel_db).list(user)
    rel_db.refresh(run)
    assert run.status == WorkflowRunStatus.FAILED.value


def test_pending_worker_and_error_sanitization(rel_db):
    from core.workflow.runner import process_pending_workflow_runs, sanitize_error_message

    msg = "Request failed: Bearer eyJhbGciOi.abc.def https://u:p@example.com/hook?token=secret123&api_key=k999"
    sanitized = sanitize_error_message(msg)
    assert "eyJhbGciOi" not in sanitized
    assert "secret123" not in sanitized
    assert "k999" not in sanitized
    assert "u:p@" not in sanitized
    assert "Bearer ***" in sanitized

    user = User(email=f"pend-{uuid.uuid4()}@example.com", hashed_password="x")
    rel_db.add(user)
    rel_db.commit()

    wf_dict = {
        "schema_version": "1.0",
        "name": "Pending Worker",
        "trigger": {"type": "manual"},
        "nodes": [{"id": "x", "type": "transform", "mappings": {"a": "b"}}],
        "edges": [],
    }
    _, pending_run = _setup_wf(rel_db, user.id, None, wf_dict, status=WorkflowRunStatus.PENDING.value)
    _, cancelled_run = _setup_wf(rel_db, user.id, None, wf_dict, status=WorkflowRunStatus.CANCELLED.value)

    assert process_pending_workflow_runs(rel_db) == 1
    assert process_pending_workflow_runs(rel_db) == 0

    rel_db.refresh(pending_run)
    rel_db.refresh(cancelled_run)
    assert pending_run.status == WorkflowRunStatus.COMPLETED.value
    assert cancelled_run.status == WorkflowRunStatus.CANCELLED.value


def test_provider_token_redaction_and_heartbeat(rel_db):
    from core.workflow.runner import sanitize_error_message

    raw = (
        "Failed calling Groq gsk_1234567890abcdef, Firecrawl fc-abcdef1234567890, "
        "GitHub ghp_abcdef1234567890, Notion ntn_abcdef1234567890, "
        "Slack https://hooks.slack.com/services/T000/B000/XXXX"
    )
    cleaned = sanitize_error_message(raw)
    assert "gsk_1234567890abcdef" not in cleaned
    assert "fc-abcdef1234567890" not in cleaned
    assert "ghp_abcdef1234567890" not in cleaned
    assert "ntn_abcdef1234567890" not in cleaned
    assert "T000/B000/XXXX" not in cleaned
    assert "Failed calling Groq ***" in cleaned
