from datetime import datetime, timedelta
from unittest.mock import MagicMock
import pytest
from sqlalchemy import inspect, text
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
from db.migrations import migrate_user_automation_pause_schema
from db.models import (
    MonitorChange,
    MonitorSite,
    User,
    WorkflowDefinition,
    WorkflowRun,
    WorkflowRunStatus,
    WorkflowVersion,
)
from src import scheduler_db


@pytest.fixture()
def db_session(tmp_path):
    db_file = tmp_path / "test_global_pause.db"
    engine = create_database_engine(f"sqlite:///{db_file}")
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    session = Session()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def test_new_user_defaults_to_unpaused(db_session):
    user = User(email="new@example.com", hashed_password="pw", role="user", is_active=True)
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    assert user.automation_paused is False


def test_sqlite_migration_adds_automation_paused_and_is_idempotent(tmp_path):
    db_file = tmp_path / "legacy_users.db"
    engine = create_database_engine(f"sqlite:///{db_file}")
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE users (
                    id INTEGER PRIMARY KEY,
                    email VARCHAR(255) NOT NULL UNIQUE,
                    hashed_password VARCHAR(255) NOT NULL,
                    role VARCHAR(50),
                    is_active BOOLEAN,
                    created_at DATETIME
                )
                """
            )
        )
        conn.execute(
            text(
                "INSERT INTO users (id, email, hashed_password, role, is_active) "
                "VALUES (1, 'old@example.com', 'pw', 'user', 1)"
            )
        )

    assert "automation_paused" not in {
        c["name"] for c in inspect(engine).get_columns("users")
    }

    migrate_user_automation_pause_schema(engine)
    assert "automation_paused" in {
        c["name"] for c in inspect(engine).get_columns("users")
    }
    with engine.connect() as conn:
        val = conn.execute(
            text("SELECT automation_paused FROM users WHERE id = 1")
        ).scalar()
        assert bool(val) is False

    # Idempotent re-run
    migrate_user_automation_pause_schema(engine)
    engine.dispose()


def test_postgres_migration_sql_generated_safely():
    executed = []

    class FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def exec_driver_sql(self, stmt):
            executed.append(stmt)

    class FakeDialect:
        name = "postgresql"

    class FakeEngine:
        dialect = FakeDialect()

        def begin(self):
            return FakeConn()

    class FakeInspector:
        def get_table_names(self):
            return ["users"]

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("db.migrations.inspect", lambda engine: FakeInspector())
        migrate_user_automation_pause_schema(FakeEngine())

    assert executed == [
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS automation_paused BOOLEAN NOT NULL DEFAULT FALSE"
    ]


def test_global_pause_behavior_across_monitors_workflows_and_resume(
    db_session, monkeypatch
):
    user = User(
        email="pause@example.com",
        hashed_password="pw",
        role="user",
        is_active=True,
        automation_paused=True,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)

    site = MonitorSite(
        user_id=user.id,
        instruction="Watch site",
        url="https://example.com",
        active=True,
    )
    db_session.add(site)
    db_session.commit()
    db_session.refresh(site)

    wf = WorkflowDefinition(
        user_id=user.id, site_id=site.id, name="AutoWF", enabled=True
    )
    db_session.add(wf)
    db_session.commit()
    db_session.refresh(wf)

    definition = {
        "name": "AutoWF",
        "trigger": {"type": "site_change", "site_id": site.id},
        "nodes": [{"id": "t1", "type": "transform", "mappings": {"x": "site.url"}}],
        "edges": [],
    }
    ver = WorkflowVersion(
        workflow_id=wf.id, version_number=1, definition_json=definition, is_published=True
    )
    db_session.add(ver)
    db_session.commit()
    db_session.refresh(ver)
    wf.current_version_id = ver.id
    db_session.commit()

    # 1. Global pause skips scheduled check_site without changing site.active
    mock_run_site = MagicMock()
    monkeypatch.setattr(scheduler_db, "run_monitor_for_site", mock_run_site)
    scheduler_db.check_site(site.id, db=db_session)
    mock_run_site.assert_not_called()
    assert site.active is True
    assert wf.enabled is True

    # 2. Global pause blocks automatic _trigger_workflows dispatch
    change = MonitorChange(site_id=site.id, change_score=5.0)
    db_session.add(change)
    db_session.commit()
    db_session.refresh(change)
    analysis = AnalysisEvent(
        run_id="mon-1",
        site_id=site.id,
        has_change=True,
        change_type="content_update",
        severity="low",
        change_score=5.0,
    )
    orch = MonitoringOrchestrator(db_session, llm_router=MagicMock())
    orch._trigger_workflows(site, "mon-1", change, analysis)
    assert db_session.query(WorkflowRun).count() == 0

    # 3. Queued automatic pending run & waiting run are deferred without deletion/cancellation
    pending_run = WorkflowRun(
        workflow_id=wf.id,
        workflow_version_id=ver.id,
        user_id=user.id,
        run_id="wfr-auto-pending",
        trigger_type="site_change",
        status=WorkflowRunStatus.PENDING.value,
        context_json={"site": {"url": "https://example.com"}},
    )
    original_resume_at = datetime.utcnow() - timedelta(seconds=30)
    waiting_run = WorkflowRun(
        workflow_id=wf.id,
        workflow_version_id=ver.id,
        user_id=user.id,
        run_id="wfr-auto-waiting",
        trigger_type="site_change",
        status=WorkflowRunStatus.WAITING.value,
        resume_at=original_resume_at,
        context_json={"site": {"url": "https://example.com"}},
    )
    manual_run = WorkflowRun(
        workflow_id=wf.id,
        workflow_version_id=ver.id,
        user_id=user.id,
        run_id="wfr-manual-ok",
        trigger_type="manual",
        status=WorkflowRunStatus.PENDING.value,
        context_json={"site": {"url": "https://example.com"}},
    )
    db_session.add_all([pending_run, waiting_run, manual_run])
    db_session.commit()

    # Manual runs remain executable while globally paused; automatic pending/waiting stay deferred
    processed_pending = process_pending_workflow_runs(db_session)
    processed_waits = process_due_workflow_waits(db_session, now=datetime.utcnow())
    assert processed_pending == 1  # manual_run only
    assert processed_waits == 0

    db_session.refresh(pending_run)
    db_session.refresh(waiting_run)
    db_session.refresh(manual_run)
    assert pending_run.status == WorkflowRunStatus.PENDING.value
    assert waiting_run.status == WorkflowRunStatus.WAITING.value
    assert waiting_run.resume_at == original_resume_at
    assert manual_run.status == WorkflowRunStatus.COMPLETED.value

    # 4. Resuming user restores automatic execution
    user.automation_paused = False
    db_session.commit()

    assert process_pending_workflow_runs(db_session) == 1
    assert process_due_workflow_waits(db_session, now=datetime.utcnow()) == 1
    db_session.refresh(pending_run)
    db_session.refresh(waiting_run)
    assert pending_run.status == WorkflowRunStatus.COMPLETED.value
    assert waiting_run.status == WorkflowRunStatus.COMPLETED.value

    scheduler_db.check_site(site.id, db=db_session)
    mock_run_site.assert_called_once()
