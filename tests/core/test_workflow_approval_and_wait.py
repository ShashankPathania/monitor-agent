"""Tests for ApprovalNode and WaitNode workflow execution, pause, and resume."""

from datetime import datetime, timedelta
import uuid

import pytest
from sqlalchemy.orm import sessionmaker

from core.actions.base import ActionContext, ActionHandler, ActionResult, ProposedAction
from core.actions.registry import ActionHandlerRegistry
from core.approvals.service import ApprovalConflict, ApprovalNotAuthorized, ApprovalService
from core.workflow.runner import (
    WorkflowRunner,
    process_due_workflow_waits,
    resume_workflow_from_approval,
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


class _StubSlackHandler(ActionHandler):
    name = "slack"
    risk_score = 0.8
    supports_idempotency = False

    def __init__(self):
        self.calls: list[ProposedAction] = []

    def propose(self, context: ActionContext) -> list[ProposedAction]:
        return []

    def execute(self, proposed: ProposedAction) -> ActionResult:
        self.calls.append(proposed)
        return ActionResult(
            type=self.name,
            success=True,
            message="sent",
            output={"delivered": True},
        )


@pytest.fixture()
def wf_db(tmp_path):
    engine = create_database_engine(f"sqlite:///{tmp_path / 'wf_aw.sqlite'}")
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    session = Session()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _setup_run(db, user_id: int, site_id: int | None, wf_dict: dict) -> tuple[WorkflowDefinition, WorkflowRun]:
    wf_def = WorkflowDefinition.model_validate(wf_dict)
    wf_row = WorkflowDefinitionModel(user_id=user_id, site_id=site_id, name=wf_def.name)
    db.add(wf_row)
    db.commit()

    ver = WorkflowVersion(workflow_id=wf_row.id, version_number=1, definition_json=wf_dict)
    db.add(ver)
    db.commit()

    run = WorkflowRun(
        run_id=f"wfr-{uuid.uuid4()}",
        workflow_id=wf_row.id,
        workflow_version_id=ver.id,
        user_id=user_id,
        trigger_type="manual",
        status=WorkflowRunStatus.PENDING.value,
    )
    db.add(run)
    db.commit()
    return wf_def, run


def test_approval_node_pauses_and_resumes_on_approve_without_double_execution(wf_db):
    user = User(email=f"app-{uuid.uuid4()}@example.com", hashed_password="x")
    other = User(email=f"other-{uuid.uuid4()}@example.com", hashed_password="x")
    wf_db.add_all([user, other])
    wf_db.commit()

    site = MonitorSite(user_id=user.id, instruction="test", actions_enabled=["slack"])
    wf_db.add(site)
    wf_db.commit()

    wf_dict = {
        "schema_version": "1.0",
        "name": "Approval Flow",
        "trigger": {"type": "site_change", "site_id": site.id},
        "nodes": [
            {"id": "xform", "type": "transform", "mappings": {"msg": "input.msg"}},
            {"id": "app", "type": "approval", "policy": "high_risk", "action_node_id": "act"},
            {"id": "act", "type": "action", "handler": "slack", "payload_template": {"text": "{{nodes.xform.msg}}"}},
        ],
        "edges": [
            {"from": "xform", "to": "app"},
            {"from": "app", "to": "act", "branch": "approved"},
        ],
    }
    wf_def, run = _setup_run(wf_db, user.id, site.id, wf_dict)
    stub = _StubSlackHandler()
    registry = ActionHandlerRegistry()
    registry.register(stub)

    paused_run = WorkflowRunner(wf_db, wf_def, run, registry=registry).run({"input": {"msg": "hello"}})
    assert paused_run.status == WorkflowRunStatus.WAITING.value
    assert len(stub.calls) == 0

    app_nr = wf_db.query(WorkflowNodeRun).filter(WorkflowNodeRun.workflow_run_id == run.id, WorkflowNodeRun.node_id == "app").one()
    assert app_nr.status == WorkflowNodeRunStatus.WAITING.value
    assert app_nr.approval_request_id is not None

    req = wf_db.query(ApprovalRequest).filter(ApprovalRequest.id == app_nr.approval_request_id).one()

    # Unauthorized user cannot approve
    svc = ApprovalService(wf_db, registry=registry)
    with pytest.raises(ApprovalNotAuthorized):
        svc.approve(req, other)

    # Authorized user approves -> executes action once and completes workflow
    svc.approve(req, user)
    wf_db.refresh(run)
    assert run.status == WorkflowRunStatus.COMPLETED.value
    assert len(stub.calls) == 1
    assert stub.calls[0].payload == {"text": "hello"}

    # Repeated callback is idempotent
    resume_workflow_from_approval(wf_db, req.id, registry=registry)
    assert len(stub.calls) == 1

    # Completed xform node was not re-executed
    xform_nr = wf_db.query(WorkflowNodeRun).filter(WorkflowNodeRun.workflow_run_id == run.id, WorkflowNodeRun.node_id == "xform").one()
    assert xform_nr.attempt_count == 1


def test_approval_node_handles_rejection(wf_db):
    user = User(email=f"rej-{uuid.uuid4()}@example.com", hashed_password="x")
    wf_db.add(user)
    wf_db.commit()
    site = MonitorSite(user_id=user.id, instruction="test", actions_enabled=["slack"])
    wf_db.add(site)
    wf_db.commit()

    wf_dict = {
        "schema_version": "1.0",
        "name": "Reject Flow",
        "trigger": {"type": "site_change", "site_id": site.id},
        "nodes": [
            {"id": "app", "type": "approval", "policy": "always", "action_node_id": "act"},
            {"id": "act", "type": "action", "handler": "slack", "payload_template": {"text": "hi"}},
        ],
        "edges": [{"from": "app", "to": "act", "branch": "approved"}],
    }
    wf_def, run = _setup_run(wf_db, user.id, site.id, wf_dict)
    stub = _StubSlackHandler()
    registry = ActionHandlerRegistry()
    registry.register(stub)

    WorkflowRunner(wf_db, wf_def, run, registry=registry).run()
    app_nr = wf_db.query(WorkflowNodeRun).filter(WorkflowNodeRun.workflow_run_id == run.id, WorkflowNodeRun.node_id == "app").one()
    req = wf_db.query(ApprovalRequest).filter(ApprovalRequest.id == app_nr.approval_request_id).one()

    ApprovalService(wf_db, registry=registry).reject(req, user)
    wf_db.refresh(run)
    assert run.status == WorkflowRunStatus.FAILED.value
    assert "rejected" in (run.error_message or "")
    assert len(stub.calls) == 0


def test_wait_node_pauses_resumes_and_handles_cancellation_and_concurrency(wf_db):
    user = User(email=f"wait-{uuid.uuid4()}@example.com", hashed_password="x")
    wf_db.add(user)
    wf_db.commit()

    wf_dict = {
        "schema_version": "1.0",
        "name": "Wait Flow",
        "trigger": {"type": "manual"},
        "nodes": [
            {"id": "w1", "type": "wait", "delay_seconds": 60},
            {"id": "xform", "type": "transform", "mappings": {"done": "input.ok"}},
        ],
        "edges": [{"from": "w1", "to": "xform"}],
    }
    wf_def1, run1 = _setup_run(wf_db, user.id, None, wf_dict)
    wf_def2, run2 = _setup_run(wf_db, user.id, None, wf_dict)

    WorkflowRunner(wf_db, wf_def1, run1).run({"input": {"ok": True}})
    WorkflowRunner(wf_db, wf_def2, run2).run({"input": {"ok": True}})

    assert run1.status == WorkflowRunStatus.WAITING.value
    assert run1.resume_at is not None

    # Cancel run2 before resume_at
    run2.status = WorkflowRunStatus.CANCELLED.value
    wf_db.commit()

    # Not due yet
    assert process_due_workflow_waits(wf_db, now=datetime.utcnow()) == 0

    # Due in the future: run1 resumes, cancelled run2 does not
    future = datetime.utcnow() + timedelta(seconds=120)
    assert process_due_workflow_waits(wf_db, now=future) == 1

    wf_db.refresh(run1)
    wf_db.refresh(run2)
    assert run1.status == WorkflowRunStatus.COMPLETED.value
    assert run2.status == WorkflowRunStatus.CANCELLED.value

    # Second worker call finds nothing to claim
    assert process_due_workflow_waits(wf_db, now=future) == 0


def _create_waiting_approval_flow(db):
    user = User(email=f"wfapp-{uuid.uuid4()}@example.com", hashed_password="x")
    db.add(user)
    db.commit()
    site = MonitorSite(user_id=user.id, instruction="test", actions_enabled=["slack"])
    db.add(site)
    db.commit()

    wf_dict = {
        "schema_version": "1.0",
        "name": "Approval Lifecycle Flow",
        "trigger": {"type": "site_change", "site_id": site.id},
        "nodes": [
            {"id": "app", "type": "approval", "policy": "always", "action_node_id": "act"},
            {"id": "act", "type": "action", "handler": "slack", "payload_template": {"text": "hi"}},
        ],
        "edges": [{"from": "app", "to": "act", "branch": "approved"}],
    }
    wf_def, run = _setup_run(db, user.id, site.id, wf_dict)
    stub = _StubSlackHandler()
    registry = ActionHandlerRegistry()
    registry.register(stub)
    WorkflowRunner(db, wf_def, run, registry=registry).run()
    app_nr = (
        db.query(WorkflowNodeRun)
        .filter(WorkflowNodeRun.workflow_run_id == run.id, WorkflowNodeRun.node_id == "app")
        .one()
    )
    req = db.query(ApprovalRequest).filter(ApprovalRequest.id == app_nr.approval_request_id).one()
    wf_row = db.query(WorkflowDefinitionModel).filter(WorkflowDefinitionModel.id == run.workflow_id).one()
    return user, wf_row, run, app_nr, req, stub, registry


def test_cancelled_parent_run_blocks_approval_action_execution(wf_db):
    user, _, run, _, req, stub, registry = _create_waiting_approval_flow(wf_db)
    run.status = WorkflowRunStatus.CANCELLED.value
    wf_db.commit()

    svc = ApprovalService(wf_db, registry=registry)
    with pytest.raises(ApprovalConflict, match="cancelled"):
        svc.approve(req, user)

    assert len(stub.calls) == 0


def test_disabled_workflow_blocks_approval_action_execution(wf_db):
    user, wf_row, _, _, req, stub, registry = _create_waiting_approval_flow(wf_db)
    wf_row.enabled = False
    wf_db.commit()

    svc = ApprovalService(wf_db, registry=registry)
    with pytest.raises(ApprovalConflict, match="disabled"):
        svc.approve(req, user)

    assert len(stub.calls) == 0


def test_missing_parent_run_blocks_approval_action_execution(wf_db):
    user, _, run, _, req, stub, registry = _create_waiting_approval_flow(wf_db)
    wf_db.delete(run)
    wf_db.commit()

    svc = ApprovalService(wf_db, registry=registry)
    with pytest.raises(ApprovalConflict, match="parent workflow run not found"):
        svc.approve(req, user)

    assert len(stub.calls) == 0


def test_concurrent_approval_requests_execute_action_only_once(tmp_path):
    engine = create_database_engine(f"sqlite:///{tmp_path / 'concurrent_app.sqlite'}")
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    seed_db = Session()
    try:
        user, _, run, _, req, stub, registry = _create_waiting_approval_flow(seed_db)
        user_id, req_id, run_id = user.id, req.id, run.id
    finally:
        seed_db.close()

    import concurrent.futures

    def _approve_once():
        sess = Session()
        try:
            actor = sess.query(User).filter(User.id == user_id).one()
            r = sess.query(ApprovalRequest).filter(ApprovalRequest.id == req_id).one()
            ApprovalService(sess, registry=registry).approve(r, actor)
            return "approved"
        except ApprovalConflict:
            return "conflict"
        finally:
            sess.close()

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_approve_once)
        f2 = pool.submit(_approve_once)
        outcomes = sorted([f1.result(), f2.result()])

    assert outcomes == ["approved", "conflict"]
    assert len(stub.calls) == 1

    check_db = Session()
    try:
        reloaded_run = check_db.query(WorkflowRun).filter(WorkflowRun.id == run_id).one()
        assert reloaded_run.status == WorkflowRunStatus.COMPLETED.value
    finally:
        check_db.close()
        engine.dispose()
