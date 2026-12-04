from datetime import datetime
import uuid

import pytest
from sqlalchemy.orm import sessionmaker

from api.routers.admin import _delete_site_records, delete_any_site
from db.base import Base, create_database_engine
from db.models import (
    ActionAttempt,
    ActionAttemptStatus,
    ActionExecution,
    ActionExecutionStatus,
    MonitorSite,
    User,
)


@pytest.fixture
def fk_db():
    engine = create_database_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def test_admin_site_cleanup_deletes_attempts_with_executions_transactionally(fk_db):
    db = fk_db
    user = User(
        email=f"admin-delete-{uuid.uuid4()}@example.com",
        hashed_password="x",
        role="admin",
    )
    db.add(user)
    db.flush()
    site = MonitorSite(user_id=user.id, instruction="test")
    db.add(site)
    db.flush()
    execution = ActionExecution(
        idempotency_key="e" * 64,
        run_id="admin-delete-run",
        site_id=site.id,
        action_type="email",
        status=ActionExecutionStatus.SUCCEEDED.value,
    )
    db.add(execution)
    db.flush()
    attempt = ActionAttempt(
        action_execution_id=execution.id,
        attempt_number=1,
        status=ActionAttemptStatus.SUCCEEDED.value,
        started_at=datetime.utcnow(),
    )
    db.add(attempt)
    db.commit()

    _delete_site_records(db, site.id)
    assert db.query(ActionExecution).count() == 0
    assert db.query(ActionAttempt).count() == 0

    db.rollback()
    assert db.query(ActionExecution).count() == 1
    assert db.query(ActionAttempt).count() == 1

    delete_any_site(site.id, db, user)

    assert db.query(ActionExecution).count() == 0
    assert db.query(ActionAttempt).count() == 0
