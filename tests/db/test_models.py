import uuid

import pytest
from sqlalchemy import create_engine, delete
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateTable

from db.base import Base, create_database_engine
from db.models import (
    ActionAttempt,
    ActionAttemptStatus,
    ActionExecution,
    ActionExecutionStatus,
    ApprovalRequest,
    AuditLog,
    MonitorChange,
    MonitorSite,
    User,
)


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite:///:memory:", connect_args={"check_same_thread": False}
    )
    TestingSessionLocal = sessionmaker(
        autocommit=False, autoflush=False, bind=engine
    )
    Base.metadata.create_all(bind=engine)
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def test_audit_log_creation(db):
    user = User(email=f"audit-{uuid.uuid4()}@example.com", hashed_password="x")
    db.add(user)
    db.commit()

    site = MonitorSite(user_id=user.id, instruction="test")
    db.add(site)
    db.commit()
    db.refresh(site)

    change = MonitorChange(site_id=site.id)
    db.add(change)
    db.commit()
    db.refresh(change)

    log = AuditLog(
        run_id="run-1",
        site_id=site.id,
        change_id=change.id,
        actor="scout",
        action="scrape",
        reasoning="no previous snapshot",
        cost_usd=0.001,
        latency_ms=120.0,
    )
    db.add(log)
    db.commit()
    db.refresh(log)

    assert log.id > 0
    assert log.site_id == site.id
    assert log.change_id == change.id


def test_approval_request_creation(db):
    user = User(
        email=f"approval-{uuid.uuid4()}@example.com", hashed_password="x"
    )
    db.add(user)
    db.commit()

    req = ApprovalRequest(
        run_id="run-1",
        change_id=None,
        action_type="slack_post",
        risk_score=0.5,
        payload={"channel": "#deals"},
        status="pending",
        user_id=user.id,
    )
    db.add(req)
    db.commit()
    db.refresh(req)

    assert req.id > 0
    assert req.user_id == user.id
    assert req.change_id is None


def test_approval_request_resolution_columns_default(db):
    user = User(email=f"approval-{uuid.uuid4()}@example.com", hashed_password="x")
    db.add(user)
    db.commit()

    ar = ApprovalRequest(
        run_id="r1",
        action_type="slack",
        risk_score=0.4,
        payload={"text": "hi"},
        status="pending",
        user_id=user.id,
    )
    db.add(ar)
    db.commit()
    db.refresh(ar)

    assert ar.resolved_by is None
    assert ar.output is None
    assert ar.error_message is None
    assert ar.status == "pending"


def test_site_has_monitor_mode(db):
    user = User(email=f"site-{uuid.uuid4()}@example.com", hashed_password="x")
    db.add(user)
    db.commit()

    site = MonitorSite(
        user_id=user.id,
        instruction="test",
        monitor_mode="competitive",
        approval_policy="high_risk",
    )
    db.add(site)
    db.commit()
    db.refresh(site)

    assert site.monitor_mode == "competitive"
    assert site.user_id == user.id


def test_site_actions_config_defaults(db):
    user = User(email=f"actions-{uuid.uuid4()}@example.com", hashed_password="x")
    db.add(user)
    db.commit()

    site = MonitorSite(user_id=user.id, instruction="test")
    db.add(site)
    db.commit()
    db.refresh(site)

    assert site.actions_enabled == []
    assert site.integration_config == {}


def test_sqlite_foreign_keys_are_enabled_on_each_connection_and_cascade_attempts(
    tmp_path,
):
    database_path = tmp_path / "foreign-keys.sqlite"
    engine = create_database_engine(f"sqlite:///{database_path}")
    try:
        with engine.connect() as first, engine.connect() as second:
            assert first.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
            assert second.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
            assert (
                first.connection.driver_connection
                is not second.connection.driver_connection
            )

        Base.metadata.create_all(bind=engine)
        session = sessionmaker(bind=engine)()
        try:
            user = User(email=f"fk-{uuid.uuid4()}@example.com", hashed_password="x")
            session.add(user)
            session.flush()
            site = MonitorSite(user_id=user.id, instruction="test")
            session.add(site)
            session.flush()
            execution = ActionExecution(
                idempotency_key="d" * 64,
                run_id="fk-run",
                site_id=site.id,
                action_type="email",
                status=ActionExecutionStatus.SUCCEEDED.value,
            )
            session.add(execution)
            session.flush()
            session.add(
                ActionAttempt(
                    action_execution_id=execution.id,
                    attempt_number=1,
                    status=ActionAttemptStatus.SUCCEEDED.value,
                    started_at=execution.created_at,
                )
            )
            session.commit()

            session.execute(
                delete(ActionExecution).where(ActionExecution.id == execution.id)
            )
            session.commit()

            assert session.query(ActionExecution).count() == 0
            assert session.query(ActionAttempt).count() == 0
        finally:
            session.close()
    finally:
        engine.dispose()


def test_action_attempt_fk_cascade_is_compiled_for_postgresql():
    attempt_fk = next(
        foreign_key
        for foreign_key in ActionAttempt.__table__.foreign_keys
        if foreign_key.target_fullname == "action_executions.id"
    )

    assert attempt_fk.ondelete == "CASCADE"
    assert "ON DELETE CASCADE" in str(
        CreateTable(ActionAttempt.__table__).compile(dialect=postgresql.dialect())
    )
