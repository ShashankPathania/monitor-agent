from datetime import datetime, timedelta
from unittest.mock import MagicMock
from fastapi.testclient import TestClient
import pytest
from sqlalchemy.orm import sessionmaker

from api.auth.service import create_access_token, hash_password
from api.deps import get_db
from api.main import app
from core.actions.retry_worker import process_due_action_retries
from core.agents.events import AnalysisEvent
from core.orchestrator import MonitoringOrchestrator
from core.platform_settings import is_global_automation_paused, set_global_automation_paused
from core.workflow.runner import (
    WorkflowRunner,
    process_due_workflow_waits,
    process_pending_workflow_runs,
)
from core.workflow.schema import WorkflowDefinition as WorkflowSchema
from db.base import Base, create_database_engine
from db.migrations import migrate_platform_settings_schema
from db.models import (
    ActionExecution,
    ActionExecutionStatus,
    MonitorChange,
    MonitorSite,
    PlatformSettings,
    User,
    WorkflowDefinition,
    WorkflowRun,
    WorkflowRunStatus,
    WorkflowVersion,
)
from src import scheduler_db


@pytest.fixture()
def platform_db(tmp_path):
    db_file = tmp_path / "test_platform_pause.db"
    db_url = f"sqlite:///{db_file}"
    engine = create_database_engine(db_url)
    Base.metadata.create_all(bind=engine)
    migrate_platform_settings_schema(engine)
    Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    def override_get_db():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    session = Session()
    try:
        yield session, Session, db_url
    finally:
        session.close()
        app.dependency_overrides.clear()
        engine.dispose()


def _create_user(session, email: str, role: str = "user") -> tuple[User, dict[str, str]]:
    user = User(
        email=email,
        hashed_password=hash_password("StrongPass123!"),
        role=role,
        is_active=True,
    )
    session.add(user)
    session.commit()
    session.refresh(user)
    token = create_access_token({"sub": str(user.id), "email": user.email, "role": user.role})
    return user, {"Authorization": f"Bearer {token}"}


def _seed_user_site_wf(session, user: User, label: str):
    site = MonitorSite(
        user_id=user.id,
        instruction=f"{label} monitor",
        url=f"https://{label}.example.com",
        active=True,
        tags=[],
    )
    session.add(site)
    session.commit()
    session.refresh(site)

    wf = WorkflowDefinition(user_id=user.id, site_id=site.id, name=f"{label} WF", enabled=True)
    session.add(wf)
    session.commit()
    session.refresh(wf)

    definition = {
        "name": f"{label} WF",
        "trigger": {"type": "site_change", "site_id": site.id},
        "nodes": [{"id": "t1", "type": "transform", "mappings": {"u": "site.url"}}],
        "edges": [],
    }
    ver = WorkflowVersion(workflow_id=wf.id, version_number=1, definition_json=definition, is_published=True)
    session.add(ver)
    session.commit()
    session.refresh(ver)
    wf.current_version_id = ver.id
    session.commit()
    return site, wf, ver


def test_admin_rbac_and_persistence_across_restarts(platform_db):
    session, _, db_url = platform_db
    client = TestClient(app)
    _, admin_headers = _create_user(session, "admin@example.com", role="admin")
    user_a, user_headers = _create_user(session, "ua@example.com", role="user")
    user_b, _ = _create_user(session, "ub@example.com", role="user")
    _seed_user_site_wf(session, user_a, "ua")
    _seed_user_site_wf(session, user_b, "ub")

    # Unauthenticated and non-admin rejected
    assert client.get("/api/admin/automation/status").status_code == 401
    assert client.get("/api/admin/automation/status", headers=user_headers).status_code == 403
    assert client.post("/api/admin/automation/pause-all", headers=user_headers).status_code == 403
    assert client.post("/api/admin/automation/resume-all", headers=user_headers).status_code == 403

    # Admin sees aggregate counts across all users and unpaused default
    status_resp = client.get("/api/admin/automation/status", headers=admin_headers)
    assert status_resp.status_code == 200
    body = status_resp.json()
    assert body["global_automation_paused"] is False
    assert body["active_monitors_count"] == 2
    assert body["enabled_workflows_count"] == 2
    assert "ua@example.com" not in status_resp.text

    # Admin pauses platform globally
    pause_resp = client.post("/api/admin/automation/pause-all", headers=admin_headers)
    assert pause_resp.status_code == 200
    assert pause_resp.json()["global_automation_paused"] is True

    # Normal user sees read-only platform_global_paused=True in /api/automation/overview
    user_overview = client.get("/api/automation/overview", headers=user_headers)
    assert user_overview.status_code == 200
    assert user_overview.json()["platform_global_paused"] is True
    assert user_overview.json()["automation_paused"] is False

    # Simulate process restart with brand-new SQLAlchemy engine & session
    fresh_engine = create_database_engine(db_url)
    migrate_platform_settings_schema(fresh_engine)
    FreshSession = sessionmaker(bind=fresh_engine)
    with FreshSession() as fresh_db:
        assert is_global_automation_paused(fresh_db) is True
    fresh_engine.dispose()


def test_platform_pause_blocks_multi_user_monitors_workflows_retries_ai_and_preserves_manual(
    platform_db, monkeypatch
):
    session, SessionFactory, _ = platform_db
    client = TestClient(app)
    _, admin_headers = _create_user(session, "admin2@example.com", role="admin")
    ua, _ = _create_user(session, "a@example.com")
    ub, _ = _create_user(session, "b@example.com")

    site_a, wf_a, ver_a = _seed_user_site_wf(session, ua, "a")
    site_b, wf_b, ver_b = _seed_user_site_wf(session, ub, "b")

    # Queue automatic pending & waiting runs + retry_scheduled action + manual run
    pend_a = WorkflowRun(
        workflow_id=wf_a.id, workflow_version_id=ver_a.id, user_id=ua.id,
        run_id="auto-pend-a", trigger_type="site_change", status=WorkflowRunStatus.PENDING.value,
        context_json={"site": {"url": "https://a.example.com"}},
    )
    resume_at_b = datetime.utcnow() - timedelta(seconds=10)
    wait_b = WorkflowRun(
        workflow_id=wf_b.id, workflow_version_id=ver_b.id, user_id=ub.id,
        run_id="auto-wait-b", trigger_type="site_change", status=WorkflowRunStatus.WAITING.value,
        resume_at=resume_at_b, context_json={"site": {"url": "https://b.example.com"}},
    )
    manual_a = WorkflowRun(
        workflow_id=wf_a.id, workflow_version_id=ver_a.id, user_id=ua.id,
        run_id="manual-a", trigger_type="manual", status=WorkflowRunStatus.PENDING.value,
        context_json={"site": {"url": "https://a.example.com"}},
    )
    retry_exec = ActionExecution(
        run_id="retry-mon-1",
        site_id=site_a.id,
        action_type="slack",
        idempotency_key="idem-global-retry-1",
        status=ActionExecutionStatus.RETRY_SCHEDULED.value,
        retry_enabled=True,
        retry_policy="safe_failure_only",
        next_attempt_at=datetime.utcnow() - timedelta(seconds=10),
        attempt_count=1,
        max_attempts=5,
        proposal_snapshot={"type": "slack", "payload": {}},
    )
    session.add_all([pend_a, wait_b, manual_a, retry_exec])
    session.commit()

    # Admin enables platform-wide pause
    assert client.post("/api/admin/automation/pause-all", headers=admin_headers).status_code == 200

    # 1. Independent scheduler process DB session skips scheduled checks for both users
    mock_mon_run = MagicMock()
    monkeypatch.setattr(scheduler_db, "run_monitor_for_site", mock_mon_run)
    with SessionFactory() as sched_session:
        scheduler_db.check_site(site_a.id, db=sched_session)
        scheduler_db.check_site(site_b.id, db=sched_session)
    mock_mon_run.assert_not_called()

    # 2. Automatic site-change workflow dispatch blocked for both users
    change = MonitorChange(site_id=site_a.id, change_score=5.0)
    session.add(change)
    session.commit()
    analysis = AnalysisEvent(
        run_id="mon-x", site_id=site_a.id, has_change=True,
        change_type="content_update", severity="low", change_score=5.0,
    )
    orch = MonitoringOrchestrator(session, llm_router=MagicMock())
    orch._trigger_workflows(site_a, "mon-x", change, analysis)
    assert session.query(WorkflowRun).filter(WorkflowRun.monitoring_run_id == "mon-x").count() == 0

    # 3. Pending & waiting automatic runs deferred; manual run succeeds
    assert process_pending_workflow_runs(session) == 1  # manual_a only
    assert process_due_workflow_waits(session, now=datetime.utcnow()) == 0
    session.refresh(pend_a)
    session.refresh(wait_b)
    session.refresh(manual_a)
    assert pend_a.status == WorkflowRunStatus.PENDING.value
    assert wait_b.status == WorkflowRunStatus.WAITING.value
    assert wait_b.resume_at == resume_at_b
    assert manual_a.status == WorkflowRunStatus.COMPLETED.value

    # 4. Automatic action retries deferred
    assert process_due_action_retries(session) == 0
    session.refresh(retry_exec)
    assert retry_exec.status == ActionExecutionStatus.RETRY_SCHEDULED.value

    # 5. Mid-run AI node prevented when platform global pause is active
    ai_json = {
        "name": "AI Stop",
        "trigger": {"type": "site_change", "site_id": site_a.id},
        "nodes": [{"id": "ai1", "type": "ai_operation", "operation": "summarize", "prompt_template": "Hi"}],
        "edges": [],
    }
    ai_run = WorkflowRun(
        workflow_id=wf_a.id, workflow_version_id=ver_a.id, user_id=ua.id,
        run_id="auto-ai-pause", trigger_type="site_change", status=WorkflowRunStatus.RUNNING.value,
    )
    session.add(ai_run)
    session.commit()
    mock_llm = MagicMock()
    res_ai = WorkflowRunner(
        session, WorkflowSchema.model_validate(ai_json), ai_run, llm_router=mock_llm
    ).run(already_claimed=True)
    assert res_ai.status == WorkflowRunStatus.WAITING.value
    mock_llm.chat_text.assert_not_called()

    # 6. User-level pause remains independently functional after platform resume
    ua.automation_paused = True
    session.commit()
    assert client.post("/api/admin/automation/resume-all", headers=admin_headers).status_code == 200

    # User B (not paused) resumes immediately; User A (user-paused) stays deferred
    assert process_due_workflow_waits(session, now=datetime.utcnow()) == 1  # wait_b only
    assert process_pending_workflow_runs(session) == 0  # pend_a belongs to user-paused ua
    session.refresh(wait_b)
    session.refresh(pend_a)
    assert wait_b.status == WorkflowRunStatus.COMPLETED.value
    assert pend_a.status == WorkflowRunStatus.PENDING.value

    # Resuming ua allows pend_a & site_a to proceed
    ua.automation_paused = False
    session.commit()
    assert process_pending_workflow_runs(session) == 1
    session.refresh(pend_a)
    assert pend_a.status == WorkflowRunStatus.COMPLETED.value
    with SessionFactory() as sched_session:
        scheduler_db.check_site(site_a.id, db=sched_session)
    mock_mon_run.assert_called_once()


def test_workers_return_early_without_batch_loading_when_paused(platform_db, monkeypatch):
    session, _, _ = platform_db
    ua, _ = _create_user(session, "early@example.com")
    site_a, wf_a, ver_a = _seed_user_site_wf(session, ua, "early")

    pend = WorkflowRun(
        workflow_id=wf_a.id, workflow_version_id=ver_a.id, user_id=ua.id,
        run_id="early-pend", trigger_type="site_change", status=WorkflowRunStatus.PENDING.value,
        context_json={"site": {"url": "https://early.example.com"}},
    )
    wait = WorkflowRun(
        workflow_id=wf_a.id, workflow_version_id=ver_a.id, user_id=ua.id,
        run_id="early-wait", trigger_type="site_change", status=WorkflowRunStatus.WAITING.value,
        resume_at=datetime.utcnow() - timedelta(seconds=10),
        context_json={"site": {"url": "https://early.example.com"}},
    )
    retry_exec = ActionExecution(
        run_id="early-retry-1",
        site_id=site_a.id,
        action_type="slack",
        idempotency_key="idem-early-retry-1",
        status=ActionExecutionStatus.RETRY_SCHEDULED.value,
        retry_enabled=True,
        retry_policy="safe_failure_only",
        next_attempt_at=datetime.utcnow() - timedelta(seconds=10),
        attempt_count=1,
        max_attempts=5,
        proposal_snapshot={"type": "slack", "payload": {}},
    )
    session.add_all([pend, wait, retry_exec])
    session.commit()

    set_global_automation_paused(session, True)

    spy_reconcile_claims = MagicMock()
    spy_claim_due = MagicMock()
    spy_reconcile_wf = MagicMock()
    spy_eval_lifecycle = MagicMock()
    monkeypatch.setattr("core.actions.retry_worker.ActionExecutionService.reconcile_expired_claims", spy_reconcile_claims)
    monkeypatch.setattr("core.actions.retry_worker.ActionExecutionService.claim_due", spy_claim_due)
    monkeypatch.setattr("core.workflow.runner.reconcile_stale_workflow_runs", spy_reconcile_wf)
    monkeypatch.setattr("core.workflow.runner._evaluate_run_lifecycle", spy_eval_lifecycle)

    # All three periodic workers return early without batch reconciliation or loading automatic runs
    assert process_due_action_retries(session) == 0
    assert process_due_workflow_waits(session, now=datetime.utcnow()) == 0
    assert process_pending_workflow_runs(session) == 0

    spy_reconcile_claims.assert_not_called()
    spy_claim_due.assert_not_called()
    spy_reconcile_wf.assert_not_called()
    spy_eval_lifecycle.assert_not_called()

    # Manual execution still proceeds while paused; automatic runs wait until resumed
    manual = WorkflowRun(
        workflow_id=wf_a.id, workflow_version_id=ver_a.id, user_id=ua.id,
        run_id="early-manual", trigger_type="manual", status=WorkflowRunStatus.PENDING.value,
        context_json={"site": {"url": "https://early.example.com"}},
    )
    session.add(manual)
    session.commit()

    # Restore real _evaluate_run_lifecycle so manual run can execute
    monkeypatch.undo()
    assert process_pending_workflow_runs(session) == 1
    session.refresh(manual)
    assert manual.status == WorkflowRunStatus.COMPLETED.value

    # Removing pause restores automatic workers without restarting scheduler
    set_global_automation_paused(session, False)
    assert process_due_workflow_waits(session, now=datetime.utcnow()) == 1
    assert process_pending_workflow_runs(session) == 1
    session.refresh(wait)
    session.refresh(pend)
    assert wait.status == WorkflowRunStatus.COMPLETED.value
    assert pend.status == WorkflowRunStatus.COMPLETED.value
