"""Persistence tests for WorkflowDefinition, WorkflowVersion, WorkflowRun, and WorkflowNodeRun."""

import uuid

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from db.base import Base, create_database_engine
from db.migrations import migrate_workflow_schema
from db.models import (
    User,
    WorkflowDefinition,
    WorkflowNodeRun,
    WorkflowNodeRunStatus,
    WorkflowRun,
    WorkflowRunStatus,
    WorkflowVersion,
)


@pytest.fixture()
def workflow_db(tmp_path):
    engine = create_database_engine(f"sqlite:///{tmp_path / 'workflow.sqlite'}")
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    session = Session()
    try:
        yield session, engine
    finally:
        session.close()
        engine.dispose()


def test_workflow_definition_and_immutable_versions(workflow_db):
    db, _ = workflow_db
    user = User(email=f"wf-{uuid.uuid4()}@example.com", hashed_password="x")
    db.add(user)
    db.commit()

    wf = WorkflowDefinition(user_id=user.id, name="Price Alert", description="Tracks prices")
    db.add(wf)
    db.commit()
    db.refresh(wf)

    v1 = WorkflowVersion(
        workflow_id=wf.id,
        version_number=1,
        definition_json={"schema_version": "1.0", "name": "Price Alert", "nodes": []},
        is_published=True,
    )
    v2 = WorkflowVersion(
        workflow_id=wf.id,
        version_number=2,
        definition_json={"schema_version": "1.0", "name": "Price Alert v2", "nodes": []},
        is_published=False,
    )
    db.add_all([v1, v2])
    db.commit()

    wf.current_version_id = v1.id
    db.commit()
    db.refresh(wf)
    assert wf.current_version_id == v1.id

    # Duplicate version_number for same workflow must fail
    dup = WorkflowVersion(
        workflow_id=wf.id,
        version_number=1,
        definition_json={"schema_version": "1.0"},
    )
    db.add(dup)
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_workflow_run_node_run_constraints_and_cascade(workflow_db):
    db, _ = workflow_db
    user = User(email=f"run-{uuid.uuid4()}@example.com", hashed_password="x")
    db.add(user)
    db.commit()

    wf = WorkflowDefinition(user_id=user.id, name="Run Test")
    db.add(wf)
    db.commit()

    ver = WorkflowVersion(workflow_id=wf.id, version_number=1, definition_json={"nodes": []})
    db.add(ver)
    db.commit()

    run = WorkflowRun(
        run_id=f"wfr-{uuid.uuid4()}",
        workflow_id=wf.id,
        workflow_version_id=ver.id,
        user_id=user.id,
        trigger_type="manual",
        status=WorkflowRunStatus.RUNNING.value,
        context_json={"site_id": 1},
    )
    db.add(run)
    db.commit()

    node1 = WorkflowNodeRun(
        workflow_run_id=run.id,
        node_id="check_price",
        node_type="condition",
        status=WorkflowNodeRunStatus.COMPLETED.value,
        output_json={"matched": True},
        attempt_count=1,
    )
    db.add(node1)
    db.commit()

    # Duplicate (workflow_run_id, node_id) must fail
    dup_node = WorkflowNodeRun(
        workflow_run_id=run.id,
        node_id="check_price",
        node_type="condition",
    )
    db.add(dup_node)
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()

    # Deleting WorkflowRun cascades to WorkflowNodeRun
    db.delete(run)
    db.commit()
    assert db.query(WorkflowNodeRun).filter(WorkflowNodeRun.workflow_run_id == run.id).count() == 0


def test_migrate_workflow_schema_is_idempotent(workflow_db):
    _, engine = workflow_db
    migrate_workflow_schema(engine)
    migrate_workflow_schema(engine)


def test_workflow_run_monitoring_event_partial_unique_index(workflow_db):
    db, _ = workflow_db
    user = User(email=f"dedup-{uuid.uuid4()}@example.com", hashed_password="x")
    db.add(user)
    db.commit()

    wf = WorkflowDefinition(user_id=user.id, name="Dedup WF")
    db.add(wf)
    db.commit()

    ver = WorkflowVersion(workflow_id=wf.id, version_number=1, definition_json={"nodes": []})
    db.add(ver)
    db.commit()

    # Multiple manual runs with monitoring_run_id=None are allowed
    r1 = WorkflowRun(
        run_id=f"wfr-{uuid.uuid4()}",
        workflow_id=wf.id,
        workflow_version_id=ver.id,
        user_id=user.id,
        monitoring_run_id=None,
        trigger_type="manual",
    )
    r2 = WorkflowRun(
        run_id=f"wfr-{uuid.uuid4()}",
        workflow_id=wf.id,
        workflow_version_id=ver.id,
        user_id=user.id,
        monitoring_run_id=None,
        trigger_type="manual",
    )
    db.add_all([r1, r2])
    db.commit()

    # Duplicate (workflow_id, monitoring_run_id) when non-null must fail with IntegrityError
    m1 = WorkflowRun(
        run_id=f"wfr-{uuid.uuid4()}",
        workflow_id=wf.id,
        workflow_version_id=ver.id,
        user_id=user.id,
        monitoring_run_id="mon-evt-1",
        trigger_type="site_change",
    )
    m2 = WorkflowRun(
        run_id=f"wfr-{uuid.uuid4()}",
        workflow_id=wf.id,
        workflow_version_id=ver.id,
        user_id=user.id,
        monitoring_run_id="mon-evt-1",
        trigger_type="site_change",
    )
    db.add(m1)
    db.commit()
    db.add(m2)
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()
