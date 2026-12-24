from datetime import datetime, timedelta
from unittest.mock import MagicMock
import pytest
from sqlalchemy.orm import sessionmaker

from core.agents.events import AnalysisEvent
from core.orchestrator import MonitoringOrchestrator
from core.workflow.runner import (
    WorkflowRunner,
    process_due_workflow_waits,
    process_pending_workflow_runs,
)
from core.workflow.schema import WorkflowDefinition as WorkflowSchema
from db.base import Base, create_database_engine
from db.models import (
    MonitorChange,
    MonitorSite,
    User,
    WorkflowDefinition,
    WorkflowNodeRun,
    WorkflowRun,
    WorkflowRunStatus,
    WorkflowVersion,
)


@pytest.fixture()
def db_session(tmp_path):
    db_file = tmp_path / "test_lifecycle_guards.db"
    engine = create_database_engine(f"sqlite:///{db_file}")
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    session = Session()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _seed_user_and_site(session, *, active: bool = True):
    user = User(
        email="owner@example.com",
        hashed_password="pw",
        role="user",
        is_active=True,
    )
    session.add(user)
    session.commit()
    session.refresh(user)

    site = MonitorSite(
        user_id=user.id,
        instruction="Check pricing",
        url="https://example.com",
        active=active,
    )
    session.add(site)
    session.commit()
    session.refresh(site)
    return user, site


def _create_workflow(
    session,
    user: User,
    site: MonitorSite,
    *,
    name: str,
    trigger_type: str,
    enabled: bool = True,
    nodes: list | None = None,
    edges: list | None = None,
):
    wf = WorkflowDefinition(
        user_id=user.id,
        site_id=site.id,
        name=name,
        enabled=enabled,
    )
    session.add(wf)
    session.commit()
    session.refresh(wf)

    definition = {
        "name": name,
        "trigger": {"type": trigger_type, "site_id": site.id},
        "nodes": nodes
        or [
            {
                "id": "t1",
                "type": "transform",
                "mappings": {"url": "site.url"},
            }
        ],
        "edges": edges or [],
    }
    ver = WorkflowVersion(
        workflow_id=wf.id,
        version_number=1,
        definition_json=definition,
        is_published=True,
    )
    session.add(ver)
    session.commit()
    session.refresh(ver)
    wf.current_version_id = ver.id
    session.commit()
    return wf, ver


def test_trigger_workflows_ignores_manual_schedule_and_inactive_site(db_session):
    user, active_site = _seed_user_and_site(db_session, active=True)
    _, inactive_site = _seed_user_and_site(db_session, active=False) if False else (user, MonitorSite(user_id=user.id, instruction="Paused", url="https://paused.example.com", active=False))
    db_session.add(inactive_site)
    db_session.commit()
    db_session.refresh(inactive_site)

    wf_site_change, _ = _create_workflow(
        db_session, user, active_site, name="Auto", trigger_type="site_change"
    )
    wf_manual, _ = _create_workflow(
        db_session, user, active_site, name="Manual", trigger_type="manual"
    )
    wf_schedule, _ = _create_workflow(
        db_session, user, active_site, name="Sched", trigger_type="schedule"
    )
    wf_on_inactive, _ = _create_workflow(
        db_session, user, inactive_site, name="InactiveSiteWF", trigger_type="site_change"
    )

    change = MonitorChange(site_id=active_site.id, change_score=10.0)
    db_session.add(change)
    db_session.commit()
    db_session.refresh(change)

    analysis = AnalysisEvent(
        run_id="mon-run-1",
        site_id=active_site.id,
        has_change=True,
        change_type="price_change",
        severity="medium",
        change_score=10.0,
        semantic_diff_summary="Price updated",
    )

    orch = MonitoringOrchestrator(db_session, llm_router=MagicMock())
    orch._trigger_workflows(active_site, "mon-run-1", change, analysis)
    orch._trigger_workflows(inactive_site, "mon-run-2", change, analysis)

    runs = db_session.query(WorkflowRun).all()
    assert len(runs) == 1
    assert runs[0].workflow_id == wf_site_change.id
    assert runs[0].workflow_id not in (wf_manual.id, wf_schedule.id, wf_on_inactive.id)


def test_disabled_workflow_pending_run_cancelled_and_not_started(db_session):
    user, site = _seed_user_and_site(db_session)
    wf, ver = _create_workflow(
        db_session, user, site, name="DisabledPending", trigger_type="site_change", enabled=False
    )

    run = WorkflowRun(
        workflow_id=wf.id,
        workflow_version_id=ver.id,
        user_id=user.id,
        run_id="wfr-disabled-pending",
        trigger_type="site_change",
        status=WorkflowRunStatus.PENDING.value,
    )
    db_session.add(run)
    db_session.commit()

    processed = process_pending_workflow_runs(db_session)
    assert processed == 0

    db_session.refresh(run)
    assert run.status == WorkflowRunStatus.CANCELLED.value
    assert "disabled" in (run.error_message or "").lower()


def test_disabled_workflow_waiting_run_cancelled_and_not_resumed(db_session):
    user, site = _seed_user_and_site(db_session)
    wf, ver = _create_workflow(
        db_session, user, site, name="DisabledWait", trigger_type="site_change", enabled=False
    )

    run = WorkflowRun(
        workflow_id=wf.id,
        workflow_version_id=ver.id,
        user_id=user.id,
        run_id="wfr-disabled-wait",
        trigger_type="site_change",
        status=WorkflowRunStatus.WAITING.value,
        resume_at=datetime.utcnow() - timedelta(seconds=10),
    )
    db_session.add(run)
    db_session.commit()

    processed = process_due_workflow_waits(db_session, now=datetime.utcnow())
    assert processed == 0

    db_session.refresh(run)
    assert run.status == WorkflowRunStatus.CANCELLED.value
    assert run.resume_at is None


def test_cancelled_run_stops_before_subsequent_ai_node_llm_call(db_session):
    user, site = _seed_user_and_site(db_session)
    wf, ver = _create_workflow(
        db_session,
        user,
        site,
        name="CancelMidRun",
        trigger_type="manual",
        nodes=[
            {"id": "step1", "type": "transform", "mappings": {"x": "input"}},
            {
                "id": "ai_step",
                "type": "ai_operation",
                "operation": "summarize",
                "prompt_template": "Summarize {{input}}",
            },
        ],
        edges=[{"source": "step1", "target": "ai_step"}],
    )

    run = WorkflowRun(
        workflow_id=wf.id,
        workflow_version_id=ver.id,
        user_id=user.id,
        run_id="wfr-cancel-mid",
        trigger_type="manual",
        status=WorkflowRunStatus.PENDING.value,
        context_json={"input": "hello"},
    )
    db_session.add(run)
    db_session.commit()
    db_session.refresh(run)

    # Mark run cancelled after step1? Better: cancel directly on DB right before ai_step via pre-completed step1
    # First cancel the run in DB and test WorkflowRunner stops before calling LLM
    run.status = WorkflowRunStatus.CANCELLED.value
    db_session.commit()

    mock_llm = MagicMock()
    runner = WorkflowRunner(
        db_session,
        WorkflowSchema.model_validate(ver.definition_json),
        run,
        llm_router=mock_llm,
    )
    result_run = runner.run(already_claimed=True)
    assert result_run.status == WorkflowRunStatus.CANCELLED.value
    mock_llm.chat_text.assert_not_called()
    assert db_session.query(WorkflowNodeRun).filter(WorkflowNodeRun.workflow_run_id == run.id).count() == 0
