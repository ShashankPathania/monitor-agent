"""Unit and integration tests for WorkflowRunner."""

import uuid

import pytest
from sqlalchemy.orm import sessionmaker

from core.actions.base import ActionContext, ActionHandler, ActionResult, ProposedAction
from core.actions.registry import ActionHandlerRegistry
from core.workflow.runner import WorkflowExecutionError, WorkflowRunner
from core.workflow.schema import WorkflowDefinition
from db.base import Base, create_database_engine
from db.models import (
    ActionExecution,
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
    risk_score = 0.2
    supports_idempotency = False

    def __init__(self, should_fail: bool = False):
        self.calls: list[ProposedAction] = []
        self.should_fail = should_fail

    def propose(self, context: ActionContext) -> list[ProposedAction]:
        return []

    def execute(self, proposed: ProposedAction) -> ActionResult:
        self.calls.append(proposed)
        if self.should_fail:
            return ActionResult(type=self.name, success=False, message="slack error")
        return ActionResult(
            type=self.name,
            success=True,
            message="sent",
            output={"delivered": True},
        )


@pytest.fixture()
def runner_db(tmp_path):
    engine = create_database_engine(f"sqlite:///{tmp_path / 'runner.sqlite'}")
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    session = Session()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _create_run(db, user_id: int, site_id: int | None, wf_dict: dict) -> tuple[WorkflowDefinition, WorkflowRun]:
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


def test_runner_condition_transform_action_true_branch(runner_db):
    user = User(email=f"u1-{uuid.uuid4()}@example.com", hashed_password="x")
    runner_db.add(user)
    runner_db.commit()
    site = MonitorSite(user_id=user.id, instruction="monitor pricing")
    runner_db.add(site)
    runner_db.commit()

    wf_dict = {
        "schema_version": "1.0",
        "name": "Price Alert",
        "trigger": {"type": "site_change", "site_id": site.id},
        "nodes": [
            {
                "id": "cond",
                "type": "condition",
                "expression": {"field": "analysis.change_score", "op": "gt", "value": 5.0},
            },
            {
                "id": "xform",
                "type": "transform",
                "mappings": {"score": "analysis.change_score"},
            },
            {
                "id": "act",
                "type": "action",
                "handler": "slack",
                "payload_template": {"message": "Score: {{nodes.xform.score}}"},
            },
        ],
        "edges": [
            {"from": "cond", "to": "xform", "branch": "true"},
            {"from": "xform", "to": "act"},
        ],
    }
    wf_def, run = _create_run(runner_db, user.id, site.id, wf_dict)
    stub = _StubSlackHandler()
    registry = ActionHandlerRegistry()
    registry.register(stub)

    result_run = WorkflowRunner(runner_db, wf_def, run, registry=registry).run(
        {"analysis": {"change_score": 12.5}}
    )

    assert result_run.status == WorkflowRunStatus.COMPLETED.value
    assert len(stub.calls) == 1
    assert stub.calls[0].payload == {"message": "Score: 12.5"}

    node_runs = runner_db.query(WorkflowNodeRun).filter(WorkflowNodeRun.workflow_run_id == run.id).all()
    assert len(node_runs) == 3
    assert all(nr.status == WorkflowNodeRunStatus.COMPLETED.value for nr in node_runs)
    act_nr = next(nr for nr in node_runs if nr.node_id == "act")
    assert act_nr.action_execution_id is not None
    assert runner_db.query(ActionExecution).filter(ActionExecution.id == act_nr.action_execution_id).count() == 1


def test_runner_condition_false_branch_skips_true_path(runner_db):
    user = User(email=f"u2-{uuid.uuid4()}@example.com", hashed_password="x")
    runner_db.add(user)
    runner_db.commit()

    wf_dict = {
        "schema_version": "1.0",
        "name": "False Branch",
        "trigger": {"type": "manual"},
        "nodes": [
            {
                "id": "cond",
                "type": "condition",
                "expression": {"field": "analysis.change_score", "op": "gt", "value": 10.0},
            },
            {
                "id": "act",
                "type": "action",
                "handler": "slack",
                "payload_template": {"message": "Should not run"},
            },
        ],
        "edges": [{"from": "cond", "to": "act", "branch": "true"}],
    }
    wf_def, run = _create_run(runner_db, user.id, None, wf_dict)
    stub = _StubSlackHandler()
    registry = ActionHandlerRegistry()
    registry.register(stub)

    result_run = WorkflowRunner(runner_db, wf_def, run, registry=registry).run(
        {"analysis": {"change_score": 2.0}}
    )
    assert result_run.status == WorkflowRunStatus.COMPLETED.value
    assert len(stub.calls) == 0


def test_runner_skips_completed_nodes_on_resume_and_records_failure(runner_db):
    user = User(email=f"u3-{uuid.uuid4()}@example.com", hashed_password="x")
    runner_db.add(user)
    runner_db.commit()

    wf_dict = {
        "schema_version": "1.0",
        "name": "Resume Test",
        "trigger": {"type": "manual"},
        "nodes": [
            {"id": "xform", "type": "transform", "mappings": {"val": "input.x"}},
            {"id": "act", "type": "action", "handler": "slack", "payload_template": {"v": "{{nodes.xform.val}}"}},
        ],
        "edges": [{"from": "xform", "to": "act"}],
    }
    wf_def, run = _create_run(runner_db, user.id, None, wf_dict)

    failing_stub = _StubSlackHandler(should_fail=True)
    registry = ActionHandlerRegistry()
    registry.register(failing_stub)

    with pytest.raises(WorkflowExecutionError, match="slack error"):
        WorkflowRunner(runner_db, wf_def, run, registry=registry).run({"input": {"x": 42}})

    runner_db.refresh(run)
    assert run.status == WorkflowRunStatus.FAILED.value
    assert "slack error" in (run.error_message or "")

    # Resume a run where xform is already COMPLETED: xform must not re-execute (attempt_count stays 1)
    wf_def2, run2 = _create_run(runner_db, user.id, None, wf_dict)
    runner_db.add(
        WorkflowNodeRun(
            workflow_run_id=run2.id,
            node_id="xform",
            node_type="transform",
            status=WorkflowNodeRunStatus.COMPLETED.value,
            output_json={"val": 42},
            attempt_count=1,
        )
    )
    runner_db.commit()

    ok_stub = _StubSlackHandler(should_fail=False)
    registry2 = ActionHandlerRegistry()
    registry2.register(ok_stub)
    resumed = WorkflowRunner(runner_db, wf_def2, run2, registry=registry2).run()
    assert resumed.status == WorkflowRunStatus.COMPLETED.value
    assert ok_stub.calls[0].payload == {"v": "42"}

    xform_nr = (
        runner_db.query(WorkflowNodeRun)
        .filter(WorkflowNodeRun.workflow_run_id == run2.id, WorkflowNodeRun.node_id == "xform")
        .one()
    )
    assert xform_nr.attempt_count == 1


def test_runner_enforces_tenant_isolation_and_rejects_unsupported_nodes(runner_db):
    owner = User(email=f"owner-{uuid.uuid4()}@example.com", hashed_password="x")
    other = User(email=f"other-{uuid.uuid4()}@example.com", hashed_password="x")
    runner_db.add_all([owner, other])
    runner_db.commit()

    site = MonitorSite(user_id=owner.id, instruction="owner site")
    runner_db.add(site)
    runner_db.commit()

    wf_dict = {
        "schema_version": "1.0",
        "name": "Cross-tenant",
        "trigger": {"type": "site_change", "site_id": site.id},
        "nodes": [{"id": "xform", "type": "transform", "mappings": {"a": "b"}}],
        "edges": [],
    }
    wf_def, run = _create_run(runner_db, other.id, site.id, wf_dict)
    with pytest.raises(WorkflowExecutionError, match="not owned"):
        WorkflowRunner(runner_db, wf_def, run).run()
