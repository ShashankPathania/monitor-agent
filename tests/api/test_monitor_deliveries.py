from datetime import datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from api.routers.monitor import get_site_history, get_stats, list_changes
from db.base import Base
from db.models import (
    ActionExecution,
    ActionExecutionStatus,
    ApprovalRequest,
    MonitorChange,
    MonitorSite,
    User,
)


@pytest.fixture
def delivery_db():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    db = session_factory()
    try:
        yield db, session_factory
    finally:
        db.close()
        engine.dispose()


def _record_delivery(db, change, action_type, status, run_id, attempt_count=1):
    db.add(
        ActionExecution(
            idempotency_key=f"{run_id}-{action_type}".ljust(64, "x"),
            run_id=run_id,
            site_id=change.site_id,
            change_id=change.id,
            action_type=action_type,
            status=status,
            attempt_count=attempt_count,
            created_at=datetime.utcnow(),
            updated_at=datetime.utcnow(),
        )
    )


def test_history_and_stats_reflect_persisted_multi_action_outcomes_after_restart(
    delivery_db,
):
    db, session_factory = delivery_db
    user = User(email="delivery-history@example.com", hashed_password="test")
    db.add(user)
    db.flush()
    site = MonitorSite(user_id=user.id, instruction="Monitor deliveries", tags=[])
    db.add(site)
    db.flush()

    delivered_and_failed = MonitorChange(site_id=site.id, change_score=3.0)
    failed_email = MonitorChange(site_id=site.id, change_score=2.0)
    pending_approval = MonitorChange(site_id=site.id, change_score=1.0)
    retried_email = MonitorChange(site_id=site.id, change_score=4.0)
    legacy_email = MonitorChange(site_id=site.id, change_score=5.0, alert_sent=True)
    db.add_all(
        [
            delivered_and_failed,
            failed_email,
            pending_approval,
            retried_email,
            legacy_email,
        ]
    )
    db.flush()

    _record_delivery(
        db,
        delivered_and_failed,
        "email",
        ActionExecutionStatus.SUCCEEDED.value,
        "run-email-success",
    )
    _record_delivery(
        db,
        delivered_and_failed,
        "slack",
        ActionExecutionStatus.FAILED.value,
        "run-slack-failed",
    )
    _record_delivery(
        db,
        failed_email,
        "email",
        ActionExecutionStatus.FAILED.value,
        "run-email-failed",
    )
    _record_delivery(
        db,
        retried_email,
        "email",
        ActionExecutionStatus.SUCCEEDED.value,
        "run-email-retried",
        attempt_count=2,
    )
    approval = ApprovalRequest(
        run_id="run-pending-approval",
        site_id=site.id,
        change_id=pending_approval.id,
        action_type="github",
        risk_score=0.8,
        payload={},
        status="pending",
        user_id=user.id,
    )
    db.add(approval)
    db.commit()
    site_id = site.id
    user_id = user.id
    change_ids = {
        "delivered_and_failed": delivered_and_failed.id,
        "failed_email": failed_email.id,
        "pending_approval": pending_approval.id,
        "retried_email": retried_email.id,
        "legacy_email": legacy_email.id,
    }

    db.close()
    restarted_db = session_factory()
    try:
        restarted_user = restarted_db.get(User, user_id)
        api_history = get_site_history(
            site_id=site_id,
            limit=20,
            db=restarted_db,
            user=restarted_user,
        )
        changes = {change.id: change for change in api_history.changes}
        assert changes[change_ids["delivered_and_failed"]].alert_sent is True
        assert {
            (delivery.action_type, delivery.status)
            for delivery in changes[change_ids["delivered_and_failed"]].action_deliveries
        } == {("email", "succeeded"), ("slack", "failed")}
        assert changes[change_ids["failed_email"]].alert_sent is False
        assert changes[change_ids["pending_approval"]].action_deliveries[0].status == "pending_approval"
        assert changes[change_ids["retried_email"]].action_deliveries[0].attempt_count == 2
        assert changes[change_ids["legacy_email"]].action_deliveries[0].legacy is True

        feed = list_changes(limit=20, skip=0, db=restarted_db, user=restarted_user)
        assert any(
            change.id == change_ids["delivered_and_failed"]
            and change.alert_sent
            and len(change.action_deliveries) == 2
            for change in feed
        )

        stats = get_stats(db=restarted_db, user=restarted_user)
        assert stats.alerts_sent_this_week == 3
        assert stats.successful_action_deliveries_this_week == 2
        assert stats.failed_action_deliveries_this_week == 2
        assert stats.pending_action_deliveries == 1
    finally:
        restarted_db.close()
