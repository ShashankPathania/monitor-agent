from datetime import datetime, timedelta
from unittest.mock import MagicMock
from fastapi.testclient import TestClient
import pytest
from sqlalchemy.orm import sessionmaker

from api.auth.service import create_access_token, hash_password
from api.deps import get_db
from api.main import app
from core.workflow.runner import WorkflowRunner, process_pending_workflow_runs
from core.workflow.schema import WorkflowDefinition as WorkflowSchema
from db.base import Base, create_database_engine
from db.models import (
    MonitorSite,
    MonitoringRun,
    MonitoringRunStatus,
    User,
    WorkflowDefinition,
    WorkflowRun,
    WorkflowRunStatus,
    WorkflowVersion,
)


@pytest.fixture()
def api_db(tmp_path):
    db_file = tmp_path / "test_automation_api.db"
    engine = create_database_engine(f"sqlite:///{db_file}")
    Base.metadata.create_all(bind=engine)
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
        yield session
    finally:
        session.close()
        app.dependency_overrides.clear()
        engine.dispose()


def _create_user_and_headers(session, email: str) -> tuple[User, dict[str, str]]:
    user = User(
        email=email,
        hashed_password=hash_password("StrongPass123!"),
        role="user",
        is_active=True,
    )
    session.add(user)
    session.commit()
    session.refresh(user)
    token = create_access_token({"sub": str(user.id), "email": user.email, "role": user.role})
    return user, {"Authorization": f"Bearer {token}"}


def _seed_user_assets(session, user: User, prefix: str):
    site = MonitorSite(
        user_id=user.id,
        instruction=f"{prefix} monitor",
        url=f"https://{prefix}.example.com",
        active=True,
        tags=[],
        schedule_cron="0 */6 * * *",
    )
    session.add(site)
    session.commit()
    session.refresh(site)

    mon_run = MonitoringRun(
        run_id=f"{prefix}-mon-1",
        site_id=site.id,
        status=MonitoringRunStatus.COMPLETED.value,
    )
    session.add(mon_run)

    wf = WorkflowDefinition(user_id=user.id, site_id=site.id, name=f"{prefix} WF", enabled=True)
    session.add(wf)
    session.commit()
    session.refresh(wf)

    definition = {
        "name": f"{prefix} WF",
        "trigger": {"type": "site_change", "site_id": site.id, "schedule_cron": None},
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


def test_overview_cross_user_isolation_and_global_pause_resume(api_db):
    client = TestClient(app)
    u1, h1 = _create_user_and_headers(api_db, "alice@example.com")
    u2, h2 = _create_user_and_headers(api_db, "bob@example.com")

    site1, wf1, ver1 = _seed_user_assets(api_db, u1, "alice")
    site2, wf2, ver2 = _seed_user_assets(api_db, u2, "bob")

    r1 = WorkflowRun(
        workflow_id=wf1.id,
        workflow_version_id=ver1.id,
        user_id=u1.id,
        run_id="alice-run-1",
        trigger_type="site_change",
        status=WorkflowRunStatus.PENDING.value,
    )
    resume_time = datetime.utcnow() + timedelta(minutes=5)
    r1_wait = WorkflowRun(
        workflow_id=wf1.id,
        workflow_version_id=ver1.id,
        user_id=u1.id,
        run_id="alice-run-wait",
        trigger_type="site_change",
        status=WorkflowRunStatus.WAITING.value,
        resume_at=resume_time,
    )
    r2 = WorkflowRun(
        workflow_id=wf2.id,
        workflow_version_id=ver2.id,
        user_id=u2.id,
        run_id="bob-run-1",
        trigger_type="manual",
        status=WorkflowRunStatus.PENDING.value,
    )
    api_db.add_all([r1, r1_wait, r2])
    api_db.commit()

    ov1 = client.get("/api/automation/overview", headers=h1)
    assert ov1.status_code == 200
    data1 = ov1.json()
    assert data1["automation_paused"] is False
    assert data1["platform_global_paused"] is False
    assert [m["id"] for m in data1["monitors"]] == [site1.id]
    assert [w["id"] for w in data1["workflows"]] == [wf1.id]
    assert data1["workflows"][0]["trigger_type"] == "site_change"
    assert {wr["run_id"] for wr in data1["workflow_runs"]} == {"alice-run-1", "alice-run-wait"}
    assert [mr["run_id"] for mr in data1["monitoring_runs"]] == ["alice-mon-1"]

    # Pause all for u1
    pause_resp = client.post("/api/automation/pause-all", headers=h1)
    assert pause_resp.status_code == 200
    assert pause_resp.json() == {"automation_paused": True}

    api_db.refresh(u1)
    api_db.refresh(site1)
    api_db.refresh(wf1)
    api_db.refresh(r1)
    api_db.refresh(r1_wait)
    assert u1.automation_paused is True
    assert site1.active is True
    assert wf1.enabled is True
    assert r1.status == WorkflowRunStatus.PENDING.value
    assert r1_wait.status == WorkflowRunStatus.WAITING.value
    assert r1_wait.resume_at == resume_time

    # Manual execution still allowed while globally paused
    man_resp = client.post(
        f"/api/workflows/{wf1.id}/run",
        headers=h1,
        json={"initial_context": {"site": {"url": "https://alice.example.com"}}},
    )
    assert man_resp.status_code == 200
    processed = process_pending_workflow_runs(api_db)
    # Bob's pending run + Alice's manual run execute; Alice's automatic pending run stays deferred
    assert processed == 2
    api_db.refresh(r1)
    assert r1.status == WorkflowRunStatus.PENDING.value

    # Resume all for u1
    resume_resp = client.post("/api/automation/resume-all", headers=h1)
    assert resume_resp.status_code == 200
    assert resume_resp.json() == {"automation_paused": False}
    assert process_pending_workflow_runs(api_db) == 1
    api_db.refresh(r1)
    assert r1.status == WorkflowRunStatus.COMPLETED.value


def test_individual_monitor_and_workflow_pause_resume_and_ownership(api_db):
    client = TestClient(app)
    u1, h1 = _create_user_and_headers(api_db, "m1@example.com")
    _, h2 = _create_user_and_headers(api_db, "m2@example.com")
    site1, wf1, _ = _seed_user_assets(api_db, u1, "m1")

    # Monitor pause/resume via existing PUT endpoint
    assert client.put(f"/api/monitor/sites/{site1.id}", headers=h1, json={"active": False}).json()["active"] is False
    assert client.put(f"/api/monitor/sites/{site1.id}", headers=h1, json={"active": True}).json()["active"] is True
    assert client.put(f"/api/monitor/sites/{site1.id}", headers=h2, json={"active": False}).status_code == 404

    # Workflow pause/resume via existing PUT endpoint
    assert client.put(f"/api/workflows/{wf1.id}", headers=h1, json={"enabled": False}).json()["enabled"] is False
    assert client.put(f"/api/workflows/{wf1.id}", headers=h1, json={"enabled": True}).json()["enabled"] is True
    assert client.put(f"/api/workflows/{wf1.id}", headers=h2, json={"enabled": False}).status_code == 404


def test_workflow_run_cancellation_states_and_cooperative_stop(api_db):
    client = TestClient(app)
    u1, h1 = _create_user_and_headers(api_db, "c1@example.com")
    _, h2 = _create_user_and_headers(api_db, "c2@example.com")
    site1, wf1, ver1 = _seed_user_assets(api_db, u1, "c1")

    pending = WorkflowRun(
        workflow_id=wf1.id, workflow_version_id=ver1.id, user_id=u1.id,
        run_id="run-pend", trigger_type="manual", status=WorkflowRunStatus.PENDING.value,
    )
    waiting = WorkflowRun(
        workflow_id=wf1.id, workflow_version_id=ver1.id, user_id=u1.id,
        run_id="run-wait", trigger_type="manual", status=WorkflowRunStatus.WAITING.value,
        resume_at=datetime.utcnow() + timedelta(minutes=10),
    )
    running = WorkflowRun(
        workflow_id=wf1.id, workflow_version_id=ver1.id, user_id=u1.id,
        run_id="run-running", trigger_type="manual", status=WorkflowRunStatus.RUNNING.value,
    )
    completed = WorkflowRun(
        workflow_id=wf1.id, workflow_version_id=ver1.id, user_id=u1.id,
        run_id="run-done", trigger_type="manual", status=WorkflowRunStatus.COMPLETED.value,
    )
    failed = WorkflowRun(
        workflow_id=wf1.id, workflow_version_id=ver1.id, user_id=u1.id,
        run_id="run-fail", trigger_type="manual", status=WorkflowRunStatus.FAILED.value,
    )
    api_db.add_all([pending, waiting, running, completed, failed])
    api_db.commit()

    # Cross-user cancel rejected
    assert client.post("/api/workflows/runs/run-pend/cancel", headers=h2).status_code == 404

    # Pending & waiting cancellation + reason
    res_p = client.post("/api/workflows/runs/run-pend/cancel", headers=h1, json={"reason": "Stop test"})
    assert res_p.status_code == 200
    assert res_p.json()["status"] == "cancelled"
    assert "Stop test" in res_p.json()["error_message"]

    # Idempotent repeat cancel
    res_p_again = client.post("/api/workflows/runs/run-pend/cancel", headers=h1)
    assert res_p_again.status_code == 200
    assert res_p_again.json()["status"] == "cancelled"

    res_w = client.post("/api/workflows/runs/run-wait/cancel", headers=h1)
    assert res_w.status_code == 200
    assert res_w.json()["status"] == "cancelled"
    api_db.refresh(waiting)
    assert waiting.resume_at is None

    # Running run cooperative cancellation stops WorkflowRunner before executing nodes
    res_r = client.post("/api/workflows/runs/run-running/cancel", headers=h1)
    assert res_r.status_code == 200
    assert res_r.json()["status"] == "cancelled"

    mock_llm = MagicMock()
    api_db.refresh(running)
    final_running = WorkflowRunner(
        api_db,
        WorkflowSchema.model_validate(ver1.definition_json),
        running,
        llm_router=mock_llm,
    ).run(already_claimed=True)
    assert final_running.status == WorkflowRunStatus.CANCELLED.value
    mock_llm.chat_text.assert_not_called()

    # Terminal runs reject cancellation with 409
    assert client.post("/api/workflows/runs/run-done/cancel", headers=h1).status_code == 409
    assert client.post("/api/workflows/runs/run-fail/cancel", headers=h1).status_code == 409


def test_cancel_workflow_run_racing_with_completion_never_overwrites_completed(api_db):
    from sqlalchemy import update as sql_update
    from db.models import ApprovalRequest, WorkflowNodeRun, WorkflowNodeRunStatus

    client = TestClient(app)
    u1, h1 = _create_user_and_headers(api_db, "race1@example.com")
    site1, wf1, ver1 = _seed_user_assets(api_db, u1, "race1")

    running = WorkflowRun(
        workflow_id=wf1.id,
        workflow_version_id=ver1.id,
        user_id=u1.id,
        run_id="run-race-complete",
        trigger_type="manual",
        status=WorkflowRunStatus.RUNNING.value,
    )
    api_db.add(running)
    api_db.commit()

    # Simulate the workflow completing in a separate writer right before cancel_workflow_run's conditional UPDATE
    original_override = app.dependency_overrides[get_db]
    SessionFactory = sessionmaker(autocommit=False, autoflush=False, bind=api_db.get_bind())
    triggered = False

    def racing_get_db():
        req_db = SessionFactory()
        original_execute = req_db.execute

        def racing_execute(stmt, *args, **kwargs):
            nonlocal triggered
            if not triggered and "UPDATE workflow_runs" in str(stmt):
                triggered = True
                racer = SessionFactory()
                try:
                    racer.execute(
                        sql_update(WorkflowRun)
                        .where(WorkflowRun.id == running.id)
                        .values(
                            status=WorkflowRunStatus.COMPLETED.value,
                            completed_at=datetime.utcnow(),
                        )
                    )
                    racer.commit()
                finally:
                    racer.close()
            return original_execute(stmt, *args, **kwargs)

        req_db.execute = racing_execute
        try:
            yield req_db
        finally:
            req_db.close()

    app.dependency_overrides[get_db] = racing_get_db
    try:
        resp = client.post("/api/workflows/runs/run-race-complete/cancel", headers=h1)
    finally:
        app.dependency_overrides[get_db] = original_override

    assert triggered is True
    assert resp.status_code == 409
    api_db.refresh(running)
    assert running.status == WorkflowRunStatus.COMPLETED.value

    # Flip side: WorkflowRunner completing never overwrites a concurrent CANCELLED status
    run2 = WorkflowRun(
        workflow_id=wf1.id,
        workflow_version_id=ver1.id,
        user_id=u1.id,
        run_id="run-race-cancel-wins",
        trigger_type="manual",
        status=WorkflowRunStatus.PENDING.value,
    )
    api_db.add(run2)
    api_db.commit()

    # Empty-node workflow or condition-only? Use a transform workflow without LLM
    ver_simple = WorkflowVersion(
        workflow_id=wf1.id,
        version_number=2,
        is_published=True,
        definition_json={
            "schema_version": "1.0",
            "name": "Simple Xform",
            "trigger": {"type": "manual"},
            "nodes": [
                {"id": "xform", "type": "transform", "mappings": {"v": "site.url"}},
            ],
            "edges": [],
        },
    )
    api_db.add(ver_simple)
    api_db.commit()
    run2.workflow_version_id = ver_simple.id
    api_db.commit()

    orig_runner_exec = api_db.execute
    runner_triggered = False

    def cancel_before_complete(stmt, *args, **kwargs):
        nonlocal runner_triggered
        if not runner_triggered and "UPDATE workflow_runs" in str(stmt) and "completed" in str(stmt.compile().params.values()):
            runner_triggered = True
            racer = SessionFactory()
            try:
                racer.execute(
                    sql_update(WorkflowRun)
                    .where(WorkflowRun.id == run2.id)
                    .values(
                        status=WorkflowRunStatus.CANCELLED.value,
                        completed_at=datetime.utcnow(),
                        error_message="Cancelled mid-finish",
                    )
                )
                racer.commit()
            finally:
                racer.close()
        return orig_runner_exec(stmt, *args, **kwargs)

    api_db.execute = cancel_before_complete
    try:
        res_run2 = WorkflowRunner(
            api_db,
            WorkflowSchema.model_validate(ver_simple.definition_json),
            run2,
        ).run({"site": {"url": "https://example.com"}})
    finally:
        api_db.execute = orig_runner_exec

    assert runner_triggered is True
    assert res_run2.status == WorkflowRunStatus.CANCELLED.value

    # Cancelling a waiting run also invalidates any pending linked ApprovalRequest
    waiting_run = WorkflowRun(
        workflow_id=wf1.id,
        workflow_version_id=ver1.id,
        user_id=u1.id,
        run_id="run-wait-approval",
        trigger_type="manual",
        status=WorkflowRunStatus.WAITING.value,
    )
    api_db.add(waiting_run)
    api_db.commit()
    app_req = ApprovalRequest(
        run_id=f"{waiting_run.run_id}:app",
        site_id=site1.id,
        action_type="slack",
        risk_score=0.5,
        payload={},
        status="pending",
        user_id=u1.id,
    )
    api_db.add(app_req)
    api_db.commit()
    node_run = WorkflowNodeRun(
        workflow_run_id=waiting_run.id,
        node_id="app",
        node_type="approval",
        status=WorkflowNodeRunStatus.WAITING.value,
        approval_request_id=app_req.id,
    )
    api_db.add(node_run)
    api_db.commit()

    cancel_resp = client.post("/api/workflows/runs/run-wait-approval/cancel", headers=h1)
    assert cancel_resp.status_code == 200
    api_db.refresh(app_req)
    assert app_req.status == "cancelled"
