"""Regression tests for safe MonitorSite soft-delete/archiving with FK preservation."""

from datetime import datetime
from unittest.mock import MagicMock, patch
import uuid

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from api.auth.service import create_access_token, hash_password
from api.deps import get_db
from api.main import app
from core.agents.events import AnalysisEvent
from core.orchestrator import MonitoringOrchestrator
from core.workflow.runner import process_pending_workflow_runs
from db.base import Base, create_database_engine
from db.migrations import migrate_monitor_site_archive_schema
from db.models import (
    ActionExecution,
    ActionExecutionStatus,
    ApprovalRequest,
    AuditLog,
    MonitorChange,
    MonitorSite,
    MonitorSnapshot,
    MonitoringRun,
    MonitoringRunStatus,
    NotificationLog,
    User,
    WorkflowDefinition,
    WorkflowRun,
    WorkflowRunStatus,
    WorkflowVersion,
)
from src import scheduler_db


@pytest.fixture()
def site_db(tmp_path):
    db_file = tmp_path / "test_site_soft_delete.db"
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


def _create_user(session, email: str) -> tuple[User, dict[str, str]]:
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


def test_site_crud_pause_trigger_history_and_soft_delete_preserves_fks(site_db, monkeypatch):
    client = TestClient(app)
    SessionFactory = sessionmaker(autocommit=False, autoflush=False, bind=site_db.get_bind())
    monkeypatch.setattr("db.base.SessionLocal", SessionFactory)
    owner, owner_headers = _create_user(site_db, "owner@example.com")
    _, other_headers = _create_user(site_db, "other@example.com")

    # 1. Create site (mocking initial scrape)
    with patch(
        "api.routers.monitor.run_monitor_for_site",
        return_value={"success": True, "change_detected": False, "change_score": 0.0, "alert_sent": False, "run_id": "init-r1"},
    ):
        create_resp = client.post(
            "/api/monitor/sites",
            headers=owner_headers,
            json={
                "instruction": "Monitor price on http://localhost:9000/monitor-test.html",
                "threshold": 1.0,
                "schedule_cron": "0 */6 * * *",
            },
        )
    assert create_resp.status_code == 201
    site_id = create_resp.json()["id"]

    # 2. Edit, pause, resume, and manual trigger
    assert client.put(
        f"/api/monitor/sites/{site_id}",
        headers=owner_headers,
        json={"threshold": 2.5, "active": False},
    ).json()["active"] is False
    assert client.put(
        f"/api/monitor/sites/{site_id}",
        headers=owner_headers,
        json={"active": True},
    ).json()["active"] is True

    with patch(
        "api.routers.monitor.run_monitor_for_site",
        return_value={"success": True, "change_detected": False, "change_score": 0.0, "alert_sent": False, "run_id": "trig-r1"},
    ) as mock_trig:
        trig_resp = client.post(f"/api/monitor/sites/{site_id}/trigger", headers=owner_headers)
    assert trig_resp.status_code == 200
    assert trig_resp.json()["status"] == "triggered"
    assert mock_trig.call_count == 1

    # 3. Populate ALL FK-referencing historical records for this site
    site = site_db.query(MonitorSite).filter(MonitorSite.id == site_id).one()
    snap1 = MonitorSnapshot(
        site_id=site.id,
        content_markdown="Price: $100",
        content_hash="a" * 32,
        content_length=11,
        status="success",
    )
    snap2 = MonitorSnapshot(
        site_id=site.id,
        content_markdown="Price: $200",
        content_hash="b" * 32,
        content_length=11,
        status="success",
    )
    site_db.add_all([snap1, snap2])
    site_db.flush()

    change = MonitorChange(
        site_id=site.id,
        change_score=50.0,
        old_snapshot_id=snap1.id,
        new_snapshot_id=snap2.id,
        diff_summary="Price changed",
    )
    mon_run = MonitoringRun(
        run_id="mon-run-fk-1",
        site_id=site.id,
        status=MonitoringRunStatus.COMPLETED.value,
        run_metadata={},
    )
    site_db.add_all([change, mon_run])
    site_db.flush()

    audit = AuditLog(
        run_id="mon-run-fk-1",
        site_id=site.id,
        change_id=change.id,
        actor="scout",
        action="scrape",
        reasoning="ok",
    )
    notif = NotificationLog(
        user_id=owner.id,
        site_id=site.id,
        change_id=change.id,
        event_type="change_alert",
        channel="email",
    )
    approval = ApprovalRequest(
        run_id="mon-run-fk-1",
        site_id=site.id,
        change_id=change.id,
        action_type="slack",
        risk_score=0.5,
        payload={},
        status="approved",
        user_id=owner.id,
    )
    action_exec = ActionExecution(
        idempotency_key="f" * 64,
        run_id="mon-run-fk-1",
        site_id=site.id,
        change_id=change.id,
        action_type="email",
        status=ActionExecutionStatus.SUCCEEDED.value,
    )
    wf = WorkflowDefinition(user_id=owner.id, site_id=site.id, name="Site Flow", enabled=True)
    site_db.add_all([audit, notif, approval, action_exec, wf])
    site_db.flush()

    ver = WorkflowVersion(
        workflow_id=wf.id,
        version_number=1,
        is_published=True,
        definition_json={
            "schema_version": "1.0",
            "name": "Site Flow",
            "trigger": {"type": "site_change", "site_id": site.id},
            "nodes": [{"id": "t1", "type": "transform", "mappings": {"x": "site.url"}}],
            "edges": [],
        },
    )
    site_db.add(ver)
    site_db.flush()
    wf.current_version_id = ver.id
    wf_run_done = WorkflowRun(
        run_id="wfr-hist-done",
        workflow_id=wf.id,
        workflow_version_id=ver.id,
        user_id=owner.id,
        monitoring_run_id="mon-run-fk-1",
        trigger_type="site_change",
        status=WorkflowRunStatus.COMPLETED.value,
    )
    wf_run_pending = WorkflowRun(
        run_id="wfr-queued-pending",
        workflow_id=wf.id,
        workflow_version_id=ver.id,
        user_id=owner.id,
        monitoring_run_id="mon-run-fk-2",
        trigger_type="site_change",
        status=WorkflowRunStatus.PENDING.value,
    )
    site_db.add_all([wf_run_done, wf_run_pending])
    site_db.commit()

    # History endpoint succeeds before deletion
    hist_before = client.get(f"/api/monitor/sites/{site.id}/history", headers=owner_headers)
    assert hist_before.status_code == 200
    assert len(hist_before.json()["snapshots"]) == 2
    assert len(hist_before.json()["changes"]) == 1

    # Cross-user DELETE rejected with 404
    assert client.delete(f"/api/monitor/sites/{site.id}", headers=other_headers).status_code == 404

    # 4. Owner DELETE succeeds (no SQLite FK 500) and is idempotent on repeat
    del_resp = client.delete(f"/api/monitor/sites/{site.id}", headers=owner_headers)
    assert del_resp.status_code == 204
    del_again = client.delete(f"/api/monitor/sites/{site.id}", headers=owner_headers)
    assert del_again.status_code == 204

    site_db.expire_all()
    site_db.refresh(site)
    assert site.active is False
    assert site.archived_at is not None

    # 5. Excluded from active site listings, stats, overview, edit, trigger, and workflow linking
    assert client.get("/api/monitor/sites", headers=owner_headers).json() == []
    stats = client.get("/api/monitor/stats", headers=owner_headers).json()
    assert stats["total_sites"] == 0
    assert stats["active_sites"] == 0
    overview = client.get("/api/automation/overview", headers=owner_headers).json()
    assert overview["monitors"] == []
    assert len(overview["monitoring_runs"]) == 1
    assert client.put(f"/api/monitor/sites/{site.id}", headers=owner_headers, json={"active": True}).status_code == 404
    assert client.post(f"/api/monitor/sites/{site.id}/trigger", headers=owner_headers).status_code == 404
    assert client.put(f"/api/integrations/sites/{site.id}", headers=owner_headers, json={"actions_enabled": ["email"]}).status_code == 404
    assert client.post("/api/workflows", headers=owner_headers, json={"name": "New", "site_id": site.id}).status_code == 404

    # 6. Historical records preserved in DB and readable
    assert site_db.query(MonitorSnapshot).filter(MonitorSnapshot.site_id == site.id).count() == 2
    assert site_db.query(MonitorChange).filter(MonitorChange.site_id == site.id).count() == 1
    assert site_db.query(AuditLog).filter(AuditLog.site_id == site.id).count() == 1
    assert site_db.query(NotificationLog).filter(NotificationLog.site_id == site.id).count() == 1
    assert site_db.query(ApprovalRequest).filter(ApprovalRequest.site_id == site.id).count() == 1
    assert site_db.query(ActionExecution).filter(ActionExecution.site_id == site.id).count() == 1
    assert site_db.query(MonitoringRun).filter(MonitoringRun.site_id == site.id).count() == 1
    assert site_db.query(WorkflowRun).filter(WorkflowRun.id == wf_run_done.id).one().status == WorkflowRunStatus.COMPLETED.value
    assert len(client.get(f"/api/monitor/sites/{site.id}/history", headers=owner_headers).json()["snapshots"]) == 2

    # 7. Scheduler removes stale job and refuses to run archived site
    sched = BackgroundScheduler(timezone="UTC")
    sched.add_job(lambda: None, "interval", seconds=60, id=f"site_{site.id}")
    scheduler_db.load_jobs(sched, db=site_db)
    assert f"site_{site.id}" not in {j.id for j in sched.get_jobs()}

    mock_mon = MagicMock()
    with patch.object(scheduler_db, "run_monitor_for_site", mock_mon):
        scheduler_db.check_site(site.id, db=site_db)
    mock_mon.assert_not_called()

    # 8. Future automatic site_change triggers and pending runs are prevented/cancelled
    orch = MonitoringOrchestrator(site_db, llm_router=MagicMock())
    analysis = AnalysisEvent(
        run_id="mon-run-future",
        site_id=site.id,
        has_change=True,
        change_type="content_update",
        severity="low",
        change_score=10.0,
        semantic_diff_summary="changed",
    )
    orch._trigger_workflows(site, "mon-run-future", change, analysis)
    assert (
        site_db.query(WorkflowRun)
        .filter(WorkflowRun.monitoring_run_id == "mon-run-future")
        .count()
        == 0
    )

    assert process_pending_workflow_runs(site_db) == 0
    site_db.refresh(wf_run_pending)
    assert wf_run_pending.status == WorkflowRunStatus.CANCELLED.value


def test_monitor_site_archive_migration_adds_column_preserving_existing_rows():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE users (id INTEGER PRIMARY KEY, email VARCHAR(255), hashed_password VARCHAR(255))"
        )
        conn.exec_driver_sql("INSERT INTO users (id, email, hashed_password) VALUES (1, 'a@b.com', 'x')")
        conn.exec_driver_sql(
            "CREATE TABLE monitor_sites ("
            "id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, instruction TEXT NOT NULL, "
            "active BOOLEAN DEFAULT 1)"
        )
        conn.exec_driver_sql(
            "INSERT INTO monitor_sites (id, user_id, instruction, active) VALUES (4, 1, 'keep me', 1)"
        )

    migrate_monitor_site_archive_schema(engine)
    migrate_monitor_site_archive_schema(engine)  # idempotent

    columns = {c["name"] for c in inspect(engine).get_columns("monitor_sites")}
    assert "archived_at" in columns

    with engine.connect() as conn:
        row = conn.execute(text("SELECT id, instruction, active, archived_at FROM monitor_sites WHERE id = 4")).one()
    assert row == (4, "keep me", 1, None)
    engine.dispose()
