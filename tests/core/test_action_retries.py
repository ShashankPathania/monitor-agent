from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine, text

from core.agents.events import ReportEvent
from core.actions.base import ActionContext, ActionHandler, ActionResult, ProposedAction
from core.actions.executions import ActionExecutionService
from core.actions.registry import ActionHandlerRegistry
from core.actions.retry_policy import (
    MAX_RETRY_SECONDS,
    calculate_retry_delay,
    retry_after_seconds,
)
from core.actions.retry_worker import process_due_action_retries
from core.actions.handlers.webhook import WebhookActionHandler
from core.approvals.notifier import ApprovalNotifier
from core.approvals.service import ApprovalService
from db.base import Base, create_database_engine
from db.migrations import (
    create_action_execution_indexes,
    migrate_action_execution_schema,
    migrate_approval_proposal_schema,
)
from db.models import (
    ActionAttempt,
    ActionAttemptStatus,
    ActionExecution,
    ActionExecutionStatus,
    ApprovalRequest,
    MonitorChange,
    MonitorSite,
    MonitoringRun,
    MonitoringRunStatus,
    User,
)


class RetryStubHandler(ActionHandler):
    name = "retry_stub"
    risk_score = 0.1

    def __init__(self, always_retry=False):
        self.calls = 0
        self.always_retry = always_retry
        self.propose_calls = 0
        self.executed_payloads = []

    def propose(self, context: ActionContext):
        self.propose_calls += 1
        return [
            ProposedAction(
                type=self.name,
                risk_score=self.risk_score,
                payload={"summary": context.report.summary},
                description="Retry-safe test action",
            )
        ]

    def execute(self, proposed: ProposedAction) -> ActionResult:
        self.calls += 1
        self.executed_payloads.append(dict(proposed.payload))
        if self.calls == 1 or self.always_retry:
            return ActionResult(
                success=False,
                type=self.name,
                message="Rate limited",
                retryable=True,
                error_category="rate_limited",
                error_code="http_429",
                retry_after_seconds=0,
            )
        return ActionResult(success=True, type=self.name, message="Delivered")


def _retry_context(db, actions_enabled=None):
    user = User(email="retry@example.com", hashed_password="test")
    db.add(user)
    db.flush()
    site = MonitorSite(
        user_id=user.id,
        instruction="Monitor a public page",
        actions_enabled=actions_enabled or ["retry_stub"],
    )
    db.add(site)
    db.flush()
    run = MonitoringRun(
        run_id="retry-run",
        site_id=site.id,
        status=MonitoringRunStatus.ACTIONS_PENDING.value,
        run_metadata={
            "report_data": {
                "title": "Changed",
                "summary": "Public summary",
                "recommended_actions": [],
            }
        },
    )
    change = MonitorChange(site_id=site.id, change_score=2.0)
    db.add_all([run, change])
    db.commit()
    return site, run, change


def _schedule_retry(db, site, run, change, handler):
    result = ActionExecutionService.execute(
        db,
        handler,
        handler.propose(
            ActionContext(
                site=site,
                report=ReportEvent(
                    run_id=run.run_id,
                    site_id=site.id,
                    title="Changed",
                    summary="Public summary",
                    recommended_actions=[],
                ),
                change=change,
            )
        )[0],
        run_id=run.run_id,
        site_id=site.id,
        change_id=change.id,
    )
    execution = db.query(ActionExecution).one()
    execution.next_attempt_at = datetime.utcnow() - timedelta(seconds=1)
    db.commit()
    return result, execution


def test_retry_delay_is_bounded_and_retry_after_is_parsed():
    assert calculate_retry_delay(1, uniform=lambda lower, upper: upper) == 30
    assert calculate_retry_delay(10, uniform=lambda lower, upper: upper) == MAX_RETRY_SECONDS
    assert calculate_retry_delay(
        1, retry_after=MAX_RETRY_SECONDS + 100, uniform=lambda lower, upper: lower
    ) == MAX_RETRY_SECONDS
    assert retry_after_seconds("15") == 15
    assert retry_after_seconds("not-a-date") is None


def test_due_retry_is_persisted_and_reconstructed_without_secret_payload(db, monkeypatch):
    site, run, change = _retry_context(db)
    handler = RetryStubHandler()
    registry = ActionHandlerRegistry()
    registry.register(handler)
    _, execution = _schedule_retry(db, site, run, change, handler)
    monkeypatch.setattr(
        "core.actions.retry_worker.build_default_registry", lambda: registry
    )

    assert execution.status == ActionExecutionStatus.RETRY_SCHEDULED.value
    assert execution.retry_context == {
        "source": "monitoring_run",
        "run_id": run.run_id,
        "change_id": change.id,
        "site_id": site.id,
        "action_type": handler.name,
    }
    assert handler.calls == 1
    assert process_due_action_retries(db) == 1

    db.refresh(execution)
    attempts = (
        db.query(ActionAttempt)
        .filter(ActionAttempt.action_execution_id == execution.id)
        .order_by(ActionAttempt.attempt_number)
        .all()
    )
    assert execution.status == ActionExecutionStatus.SUCCEEDED.value
    assert execution.attempt_count == 2
    assert [attempt.status for attempt in attempts] == [
        ActionAttemptStatus.FAILED.value,
        ActionAttemptStatus.SUCCEEDED.value,
    ]
    assert handler.calls == 2
    assert "secret" not in str(execution.retry_context)


def test_mcp_action_without_change_id_retries_from_signed_snapshot(db, monkeypatch):
    site, run, _ = _retry_context(db)
    handler = RetryStubHandler()
    registry = ActionHandlerRegistry()
    registry.register(handler)
    proposal = ProposedAction(
        type=handler.name,
        risk_score=handler.risk_score,
        payload={"destination": "https://original.example.test"},
        description="Original approved MCP operation",
    )
    run_id = "mcp-direct-retry"
    first = ActionExecutionService.execute(
        db,
        handler,
        proposal,
        run_id=run_id,
        site_id=site.id,
        retry_source="mcp",
        authorized_user_id=site.user_id,
    )
    execution = db.query(ActionExecution).one()
    execution.next_attempt_at = datetime.utcnow() - timedelta(seconds=1)
    db.commit()
    handler.propose = lambda context: pytest.fail(
        "retry must not regenerate an MCP proposal"
    )
    monkeypatch.setattr(
        "core.actions.retry_worker.build_default_registry", lambda: registry
    )

    assert first.retry_scheduled
    assert execution.change_id is None
    assert execution.retry_context["source"] == "mcp"
    assert execution.proposal_snapshot is not None
    assert execution.proposal_signature
    assert process_due_action_retries(db) == 1

    db.refresh(execution)
    assert execution.status == ActionExecutionStatus.SUCCEEDED.value
    assert handler.calls == 2
    assert handler.executed_payloads == [
        {"destination": "https://original.example.test"},
        {"destination": "https://original.example.test"},
    ]


def test_mcp_retry_stops_if_action_is_disabled(db, monkeypatch):
    site, _, _ = _retry_context(db)
    handler = RetryStubHandler()
    registry = ActionHandlerRegistry()
    registry.register(handler)
    proposal = ProposedAction(
        type=handler.name,
        risk_score=handler.risk_score,
        payload={"summary": "Original request"},
        description="Direct MCP operation",
    )
    result = ActionExecutionService.execute(
        db,
        handler,
        proposal,
        run_id="mcp-disabled-retry",
        site_id=site.id,
        retry_source="mcp",
        authorized_user_id=site.user_id,
    )
    execution = db.query(ActionExecution).one()
    execution.next_attempt_at = datetime.utcnow() - timedelta(seconds=1)
    site.actions_enabled = []
    db.commit()
    monkeypatch.setattr(
        "core.actions.retry_worker.build_default_registry", lambda: registry
    )

    assert result.retry_scheduled
    assert process_due_action_retries(db) == 1
    db.refresh(execution)
    assert execution.status == ActionExecutionStatus.FAILED.value
    assert handler.calls == 1


def test_mcp_retry_rejects_modified_persisted_proposal(db, monkeypatch):
    site, _, _ = _retry_context(db)
    handler = RetryStubHandler()
    registry = ActionHandlerRegistry()
    registry.register(handler)
    proposal = ProposedAction(
        type=handler.name,
        risk_score=handler.risk_score,
        payload={"destination": "https://original.example.test"},
        description="Direct MCP operation",
    )
    ActionExecutionService.execute(
        db,
        handler,
        proposal,
        run_id="mcp-tampered-retry",
        site_id=site.id,
        retry_source="mcp",
        authorized_user_id=site.user_id,
    )
    execution = db.query(ActionExecution).one()
    execution.next_attempt_at = datetime.utcnow() - timedelta(seconds=1)
    tampered_snapshot = dict(execution.proposal_snapshot)
    tampered_snapshot["payload"] = {"destination": "https://changed.example.test"}
    execution.proposal_snapshot = tampered_snapshot
    db.commit()
    monkeypatch.setattr(
        "core.actions.retry_worker.build_default_registry", lambda: registry
    )

    assert process_due_action_retries(db) == 1
    db.refresh(execution)
    assert execution.status == ActionExecutionStatus.FAILED.value
    assert execution.error_code == "retry_snapshot_invalid"
    assert handler.calls == 1


def test_mcp_retry_stops_after_site_owner_changes(db, monkeypatch):
    site, _, _ = _retry_context(db)
    original_owner_id = site.user_id
    new_owner = User(email="new-retry-owner@example.com", hashed_password="test")
    db.add(new_owner)
    db.flush()
    handler = RetryStubHandler()
    registry = ActionHandlerRegistry()
    registry.register(handler)
    ActionExecutionService.execute(
        db,
        handler,
        ProposedAction(
            type=handler.name,
            risk_score=handler.risk_score,
            payload={"summary": "Original request"},
            description="Direct MCP operation",
        ),
        run_id="mcp-owner-change-retry",
        site_id=site.id,
        retry_source="mcp",
        authorized_user_id=original_owner_id,
    )
    execution = db.query(ActionExecution).one()
    execution.next_attempt_at = datetime.utcnow() - timedelta(seconds=1)
    site.user_id = new_owner.id
    db.commit()
    monkeypatch.setattr(
        "core.actions.retry_worker.build_default_registry", lambda: registry
    )

    assert process_due_action_retries(db) == 1
    db.refresh(execution)
    assert execution.status == ActionExecutionStatus.FAILED.value
    assert execution.error_code == "action_owner_changed"
    assert handler.calls == 1


def test_approved_mcp_action_retries_without_change_or_monitoring_run(db, monkeypatch):
    site, _, _ = _retry_context(db)
    handler = RetryStubHandler()
    registry = ActionHandlerRegistry()
    registry.register(handler)
    owner = db.get(User, site.user_id)
    proposal = ProposedAction(
        type=handler.name,
        risk_score=handler.risk_score,
        payload={"destination": "https://approved.example.test"},
        description="Approved direct operation",
    )
    approval = ApprovalService(db, registry).create_pending(
        owner, site, "mcp-approved-retry", proposal
    )
    first = ApprovalService(db, registry).approve(approval, owner)
    execution = db.query(ActionExecution).one()
    execution.next_attempt_at = datetime.utcnow() - timedelta(seconds=1)
    db.commit()
    handler.propose = lambda context: pytest.fail(
        "approved retry must use the persisted approval snapshot"
    )
    monkeypatch.setattr(
        "core.actions.retry_worker.build_default_registry", lambda: registry
    )

    assert first.retry_scheduled
    assert execution.change_id is None
    assert execution.retry_context["source"] == "approved_action"
    assert process_due_action_retries(db) == 1
    db.refresh(execution)
    db.refresh(approval)
    assert execution.status == ActionExecutionStatus.SUCCEEDED.value
    assert approval.status == "approved"
    assert handler.calls == 2
    assert handler.executed_payloads == [
        {"destination": "https://approved.example.test"},
        {"destination": "https://approved.example.test"},
    ]


def test_slack_approval_notification_retries_only_with_pending_approval(
    db, monkeypatch
):
    site, run, change = _retry_context(db)
    site.slack_webhook = "https://hooks.example.test/original"
    db.commit()
    approval = ApprovalRequest(
        run_id=run.run_id,
        site_id=site.id,
        change_id=change.id,
        action_type="retry_stub",
        risk_score=0.1,
        payload={},
        status="pending",
        user_id=site.user_id,
    )
    db.add(approval)
    db.commit()
    notifier = ApprovalNotifier(db=db)
    calls = []

    def fake_execute(proposed):
        calls.append(dict(proposed.payload))
        if len(calls) == 1:
            return ActionResult(
                success=False,
                type="slack",
                message="Rate limited",
                retryable=True,
                error_category="rate_limited",
                error_code="http_429",
                retry_after_seconds=0,
            )
        return ActionResult(success=True, type="slack", message="Delivered")

    monkeypatch.setattr(notifier.slack_handler, "execute", fake_execute)
    registry = ActionHandlerRegistry()
    registry.register(notifier.slack_handler)
    monkeypatch.setattr(
        "core.actions.retry_worker.build_default_registry", lambda: registry
    )
    monkeypatch.setattr(
        "core.approvals.notifier.settings.GMAIL_RECIPIENT_EMAIL", ""
    )

    notifier.notify_pending(
        site,
        [{"type": "retry_stub", "risk_score": 0.1}],
        run_id=run.run_id,
        change_id=change.id,
        approval_ids=[approval.id],
    )
    execution = db.query(ActionExecution).one()
    execution.next_attempt_at = datetime.utcnow() - timedelta(seconds=1)
    db.commit()

    assert execution.retry_policy == "safe_failure_only"
    assert "hooks.example.test/original" not in str(execution.proposal_snapshot)
    assert process_due_action_retries(db) == 1
    db.refresh(execution)
    assert execution.status == ActionExecutionStatus.SUCCEEDED.value
    assert len(calls) == 2


def test_due_retry_has_single_atomic_worker_claim(db):
    site, run, change = _retry_context(db)
    handler = RetryStubHandler()
    _, execution = _schedule_retry(db, site, run, change, handler)

    first = ActionExecutionService.claim_due(db, execution.id)
    second = ActionExecutionService.claim_due(db, execution.id)

    assert first is not None
    assert second is None
    assert db.query(ActionAttempt).count() == 2


def test_retry_exhaustion_enters_dead_letter(db, monkeypatch):
    site, run, change = _retry_context(db)
    handler = RetryStubHandler(always_retry=True)
    registry = ActionHandlerRegistry()
    registry.register(handler)
    _, execution = _schedule_retry(db, site, run, change, handler)
    execution.max_attempts = 2
    db.commit()
    monkeypatch.setattr(
        "core.actions.retry_worker.build_default_registry", lambda: registry
    )

    assert process_due_action_retries(db) == 1
    db.refresh(execution)
    assert execution.status == ActionExecutionStatus.DEAD_LETTER.value
    assert execution.attempt_count == 2
    assert execution.completed_at is not None


def test_interrupted_non_idempotent_claim_requires_manual_review(db):
    site, run, change = _retry_context(db)
    handler = RetryStubHandler()
    _, execution = _schedule_retry(db, site, run, change, handler)
    claim = ActionExecutionService.claim_due(db, execution.id)
    assert claim is not None
    execution, _, _ = claim
    execution.claim_expires_at = datetime.utcnow() - timedelta(seconds=1)
    db.commit()

    assert ActionExecutionService.reconcile_expired_claims(db) == 1
    db.refresh(execution)
    attempt = db.query(ActionAttempt).order_by(ActionAttempt.id.desc()).first()
    assert execution.status == ActionExecutionStatus.OUTCOME_UNKNOWN.value
    assert attempt.status == ActionAttemptStatus.OUTCOME_UNKNOWN.value


def test_approved_retry_uses_the_original_signed_proposal(db, monkeypatch):
    import hashlib
    import hmac
    import json
    from config import settings
    from core.actions.registry import ActionHandlerRegistry

    monkeypatch.setattr(settings, "SECRET_KEY", "approved-retry-test-signing-key")
    site, run, change = _retry_context(db, actions_enabled=["webhook"])
    original_url = "https://hooks.example.test/original"
    original_secret = "original-signing-secret"
    site.integration_config = {
        "webhook": {"url": original_url, "secret": original_secret}
    }
    db.commit()
    handler = WebhookActionHandler()
    registry = ActionHandlerRegistry()
    registry.register(handler)
    owner = db.get(User, site.user_id)
    report = ReportEvent(
        run_id=run.run_id,
        site_id=site.id,
        title="Changed",
        summary="Public summary",
        recommended_actions=[],
    )
    proposed = handler.propose(
        ActionContext(site=site, report=report, change=change)
    )[0]
    approval = ApprovalService(db, registry).create_pending(
        owner,
        site,
        run.run_id,
        proposed,
        change_id=change.id,
    )
    assert original_url not in json.dumps(approval.proposal_snapshot)
    assert original_secret not in json.dumps(approval.proposal_snapshot)
    assert original_url not in json.dumps(approval.payload)
    assert original_secret not in json.dumps(approval.payload)

    requests_seen = []

    def fake_request(method, url, **kwargs):
        requests_seen.append((method, url, kwargs))
        if len(requests_seen) == 1:
            return type("Response", (), {"status_code": 429, "headers": {"Retry-After": "0"}})()
        return type("Response", (), {"status_code": 200, "headers": {}})()

    monkeypatch.setattr(
        "core.actions.handlers.webhook.safe_request", fake_request
    )
    result = ApprovalService(db, registry).approve(approval, owner)
    assert not result.success
    assert result.retry_scheduled

    execution = db.query(ActionExecution).one()
    execution.next_attempt_at = datetime.utcnow() - timedelta(seconds=1)
    site.integration_config = {
        "webhook": {
            "url": "https://hooks.example.test/changed",
            "secret": "changed-signing-secret",
        }
    }
    db.commit()
    monkeypatch.setattr(
        "core.actions.retry_worker.build_default_registry", lambda: registry
    )

    assert process_due_action_retries(db) == 1
    db.refresh(execution)
    db.refresh(approval)
    assert execution.status == ActionExecutionStatus.SUCCEEDED.value
    assert approval.status == "approved"
    assert [request[1] for request in requests_seen] == [original_url, original_url]
    first_body = requests_seen[0][2]["data"]
    expected_signature = hmac.new(
        original_secret.encode("utf-8"), first_body.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    assert requests_seen[0][2]["headers"]["X-Signature"] == (
        f"sha256={expected_signature}"
    )
    assert requests_seen[1][2]["headers"]["X-Signature"] == (
        f"sha256={expected_signature}"
    )


@pytest.mark.parametrize("failure_mode", ["tampered", "malformed", "outdated"])
def test_invalid_approval_snapshot_fails_without_dispatch(
    db, monkeypatch, failure_mode
):
    from config import settings
    from core.actions.registry import ActionHandlerRegistry

    monkeypatch.setattr(settings, "SECRET_KEY", "tampered-approval-test-key")
    site, run, change = _retry_context(db, actions_enabled=["webhook"])
    site.integration_config = {
        "webhook": {"url": "https://hooks.example.test/original", "secret": ""}
    }
    db.commit()
    handler = WebhookActionHandler()
    registry = ActionHandlerRegistry()
    registry.register(handler)
    owner = db.get(User, site.user_id)
    report = ReportEvent(
        run_id=run.run_id,
        site_id=site.id,
        title="Changed",
        summary="Public summary",
        recommended_actions=[],
    )
    proposal = handler.propose(
        ActionContext(site=site, report=report, change=change)
    )[0]
    approval = ApprovalService(db, registry).create_pending(
        owner, site, run.run_id, proposal, change_id=change.id
    )
    if failure_mode == "tampered":
        tampered_snapshot = dict(approval.proposal_snapshot)
        tampered_snapshot["payload"] = dict(
            tampered_snapshot["payload"], title="Unapproved replacement"
        )
        approval.proposal_snapshot = tampered_snapshot
    elif failure_mode == "malformed":
        approval.proposal_snapshot = {"version": 999}
    else:
        handler.approval_schema_version += 1
    db.commit()
    calls = []
    monkeypatch.setattr(
        handler,
        "execute",
        lambda action: ActionResult(
            success=True, type="webhook", message="Unexpected dispatch"
        ),
    )

    result = ApprovalService(db, registry).approve(approval, owner)

    assert not result.success
    assert approval.status == "failed"
    assert approval.error_message == (
        "The approved proposal is invalid or outdated; a new approval is required."
    )
    assert calls == []
    assert db.query(ActionExecution).count() == 0


def test_existing_sqlite_action_table_is_upgraded_without_losing_records():
    engine = create_database_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE action_executions ("
                "id INTEGER PRIMARY KEY, "
                "idempotency_key VARCHAR(64) NOT NULL UNIQUE, "
                "run_id VARCHAR(100) NOT NULL, site_id INTEGER, change_id INTEGER, "
                "action_type VARCHAR(100) NOT NULL, "
                "status VARCHAR(24) NOT NULL CHECK (status IN "
                "('pending', 'executing', 'succeeded', 'failed', "
                "'retry_scheduled', 'outcome_unknown', 'cancelled')), "
                "attempt_count INTEGER NOT NULL, created_at DATETIME NOT NULL, "
                "updated_at DATETIME NOT NULL, started_at DATETIME, "
                "completed_at DATETIME, error_code VARCHAR(64), "
                "error_message VARCHAR(255), provider_metadata JSON)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO action_executions "
                "(id, idempotency_key, run_id, action_type, status, attempt_count, "
                "created_at, updated_at) VALUES "
                "(1, 'legacy-key', 'legacy-run', 'email', 'failed', 1, "
                "'2025-01-01', '2025-01-01')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO action_executions "
                "(id, idempotency_key, run_id, action_type, status, attempt_count, "
                "created_at, updated_at) VALUES "
                "(2, 'legacy-retry-key', 'legacy-run', 'email', 'retry_scheduled', 1, "
                "'2025-01-01', '2025-01-01')"
            )
        )
        connection.execute(
            text(
                "CREATE TABLE action_attempts ("
                "id INTEGER PRIMARY KEY, action_execution_id INTEGER NOT NULL, "
                "FOREIGN KEY(action_execution_id) REFERENCES "
                "action_executions(id) ON DELETE CASCADE)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO action_attempts (id, action_execution_id) "
                "VALUES (1, 1)"
            )
        )

    migrate_action_execution_schema(engine)
    Base.metadata.create_all(bind=engine)
    create_action_execution_indexes(engine)
    with engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT id, idempotency_key, status, max_attempts, retry_enabled "
                "FROM action_executions WHERE id = 1"
            )
        ).one()
        legacy_retry = connection.execute(
            text(
                "SELECT status, retry_policy, retry_disabled_reason, next_attempt_at "
                "FROM action_executions WHERE id = 2"
            )
        ).one()
        table_sql = connection.execute(
            text(
                "SELECT sql FROM sqlite_master WHERE type = 'table' "
                "AND name = 'action_executions'"
            )
        ).scalar_one()
        foreign_key_violations = connection.exec_driver_sql(
            "PRAGMA foreign_key_check"
        ).all()

    assert row == (1, "legacy-key", "failed", 5, 0)
    assert legacy_retry == (
        "dead_letter",
        "never",
        "legacy_retry_snapshot_missing",
        None,
    )
    assert "retry_scheduled" in table_sql
    assert "dead_letter" in table_sql
    assert foreign_key_violations == []

    with engine.begin() as connection:
        connection.execute(
            text("DELETE FROM action_executions WHERE id = 1")
        )
        remaining_attempts = connection.execute(
            text("SELECT COUNT(*) FROM action_attempts")
        ).scalar_one()
    assert remaining_attempts == 0
    engine.dispose()


def test_existing_approval_table_adds_proposal_snapshot_columns():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE approval_requests ("
                "id INTEGER PRIMARY KEY, run_id VARCHAR(100), status VARCHAR(24))"
            )
        )
        connection.execute(
            text(
                "INSERT INTO approval_requests (id, run_id, status) "
                "VALUES (1, 'legacy-run', 'pending')"
            )
        )

    migrate_approval_proposal_schema(engine)
    with engine.connect() as connection:
        columns = {
            row[1]
            for row in connection.execute(
                text("PRAGMA table_info(approval_requests)")
            ).all()
        }
        legacy_record = connection.execute(
            text("SELECT id, run_id, status FROM approval_requests WHERE id = 1")
        ).one()

    assert {"proposal_snapshot", "proposal_signature"}.issubset(columns)
    assert legacy_record == (1, "legacy-run", "pending")
    engine.dispose()


def test_retry_worker_stops_mid_batch_on_global_pause_and_defers_remaining(db, monkeypatch):
    from datetime import datetime, timedelta
    from core.platform_settings import set_global_automation_paused
    from db.models import User, MonitorSite, MonitorChange, MonitoringRun, MonitoringRunStatus

    user = User(email="batch-pause@example.com", hashed_password="x")
    db.add(user)
    db.commit()
    site = MonitorSite(user_id=user.id, instruction="monitor", actions_enabled=["retry_stub"])
    db.add(site)
    db.commit()
    run1 = MonitoringRun(run_id="r-batch-1", site_id=site.id, status=MonitoringRunStatus.ACTIONS_PENDING.value, run_metadata={})
    run2 = MonitoringRun(run_id="r-batch-2", site_id=site.id, status=MonitoringRunStatus.ACTIONS_PENDING.value, run_metadata={})
    change1 = MonitorChange(site_id=site.id, change_score=1.0, diff_summary="c1")
    change2 = MonitorChange(site_id=site.id, change_score=1.0, diff_summary="c2")
    db.add_all([run1, run2, change1, change2])
    db.commit()

    def _seed_retry(run_id: str, change_id: int, offset_sec: int):
        res = ActionExecutionService.execute(
            db,
            RetryStubHandler(always_retry=True),
            ProposedAction(type="retry_stub", risk_score=0.1, payload={"summary": "hook"}, description="hook"),
            run_id=run_id,
            site_id=site.id,
            change_id=change_id,
        )
        assert res.retry_scheduled is True
        ex = db.query(ActionExecution).filter(ActionExecution.run_id == run_id).one()
        ex.next_attempt_at = datetime.utcnow() - timedelta(seconds=offset_sec)
        db.commit()
        return ex

    ex1 = _seed_retry("r-batch-1", change1.id, 60)
    ex2 = _seed_retry("r-batch-2", change2.id, 30)

    calls: list[str] = []

    class RecordingHandler(ActionHandler):
        name = "retry_stub"
        risk_score = 0.1
        supports_idempotency = False

        def propose(self, context):
            return []

        def execute(self, proposed):
            calls.append(proposed.idempotency_key)
            # Activate platform global pause immediately after the first batch item runs
            set_global_automation_paused(db, True)
            return ActionResult(success=True, type="retry_stub", message="ok")

    registry = ActionHandlerRegistry()
    registry.register(RecordingHandler())
    monkeypatch.setattr("core.actions.retry_worker.build_default_registry", lambda: registry)

    processed = process_due_action_retries(db)
    assert processed == 1
    assert len(calls) == 1

    db.refresh(ex1)
    db.refresh(ex2)
    assert ex1.status == ActionExecutionStatus.SUCCEEDED.value
    assert ex2.status == ActionExecutionStatus.RETRY_SCHEDULED.value
    assert ex2.attempt_count == 1

    # Resume -> deferred retry executes and succeeds
    set_global_automation_paused(db, False)
    processed_after_resume = process_due_action_retries(db)
    assert processed_after_resume == 1
    db.refresh(ex2)
    assert ex2.status == ActionExecutionStatus.SUCCEEDED.value


def test_retry_worker_skips_user_paused_retries_without_cancelling_and_runs_other_users(db, monkeypatch):
    from datetime import datetime, timedelta
    from db.models import User, MonitorSite, MonitorChange, MonitoringRun, MonitoringRunStatus

    paused_user = User(email="paused-owner@example.com", hashed_password="x", automation_paused=True)
    active_user = User(email="active-owner@example.com", hashed_password="x", automation_paused=False)
    db.add_all([paused_user, active_user])
    db.commit()

    site_paused = MonitorSite(user_id=paused_user.id, instruction="p", actions_enabled=["retry_stub"])
    site_active = MonitorSite(user_id=active_user.id, instruction="a", actions_enabled=["retry_stub"])
    db.add_all([site_paused, site_active])
    db.commit()

    run_p = MonitoringRun(run_id="rp", site_id=site_paused.id, status=MonitoringRunStatus.ACTIONS_PENDING.value, run_metadata={})
    run_a = MonitoringRun(run_id="ra", site_id=site_active.id, status=MonitoringRunStatus.ACTIONS_PENDING.value, run_metadata={})
    ch_p = MonitorChange(site_id=site_paused.id, change_score=1.0, diff_summary="cp")
    ch_a = MonitorChange(site_id=site_active.id, change_score=1.0, diff_summary="ca")
    db.add_all([run_p, run_a, ch_p, ch_a])
    db.commit()

    def _seed(run_id: str, site_id: int, change_id: int):
        ActionExecutionService.execute(
            db,
            RetryStubHandler(always_retry=True),
            ProposedAction(type="retry_stub", risk_score=0.1, payload={"summary": "hook"}, description="hook"),
            run_id=run_id,
            site_id=site_id,
            change_id=change_id,
        )
        ex = db.query(ActionExecution).filter(ActionExecution.run_id == run_id).one()
        ex.next_attempt_at = datetime.utcnow() - timedelta(seconds=30)
        db.commit()
        return ex

    ex_paused = _seed("rp", site_paused.id, ch_p.id)
    ex_active = _seed("ra", site_active.id, ch_a.id)

    executed_keys: list[str] = []

    class RecordingHandler(ActionHandler):
        name = "retry_stub"
        risk_score = 0.1
        supports_idempotency = False

        def propose(self, context):
            return []

        def execute(self, proposed):
            executed_keys.append(proposed.idempotency_key)
            return ActionResult(success=True, type="retry_stub", message="ok")

    registry = ActionHandlerRegistry()
    registry.register(RecordingHandler())
    monkeypatch.setattr("core.actions.retry_worker.build_default_registry", lambda: registry)

    processed = process_due_action_retries(db)
    assert processed == 1
    assert executed_keys == [ex_active.idempotency_key]

    db.refresh(ex_paused)
    db.refresh(ex_active)
    assert ex_paused.status == ActionExecutionStatus.RETRY_SCHEDULED.value
    assert ex_paused.attempt_count == 1
    assert ex_active.status == ActionExecutionStatus.SUCCEEDED.value

    # Unpause user -> deferred retry runs cleanly
    paused_user.automation_paused = False
    db.commit()
    assert process_due_action_retries(db) == 1
    db.refresh(ex_paused)
    assert ex_paused.status == ActionExecutionStatus.SUCCEEDED.value


def test_reconcile_expired_claims_atomic_under_concurrency_and_protects_newer_claim(tmp_path):
    import concurrent.futures
    from sqlalchemy.orm import sessionmaker

    engine = create_database_engine(f"sqlite:///{tmp_path / 'reconcile_conc.sqlite'}")
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autocommit=False, autoflush=False)

    seed = Session()
    try:
        user = User(email="conc-reconcile@example.com", hashed_password="x")
        seed.add(user)
        seed.commit()
        site = MonitorSite(user_id=user.id, instruction="c", actions_enabled=["retry_stub"])
        seed.add(site)
        seed.commit()
        run = MonitoringRun(run_id="conc-run", site_id=site.id, status=MonitoringRunStatus.ACTIONS_PENDING.value, run_metadata={})
        change = MonitorChange(site_id=site.id, change_score=1.0, diff_summary="c")
        seed.add_all([run, change])
        seed.commit()

        ActionExecutionService.execute(
            seed,
            RetryStubHandler(always_retry=True),
            ProposedAction(type="retry_stub", risk_score=0.1, payload={"summary": "s"}, description="d"),
            run_id="conc-run",
            site_id=site.id,
            change_id=change.id,
        )
        ex = seed.query(ActionExecution).filter(ActionExecution.run_id == "conc-run").one()
        ex.next_attempt_at = datetime.utcnow() - timedelta(seconds=60)
        seed.commit()
        claim = ActionExecutionService.claim_due(seed, ex.id)
        assert claim is not None
        claimed_exec, _, _ = claim
        claimed_exec.claim_expires_at = datetime.utcnow() - timedelta(seconds=5)
        seed.commit()
        exec_id = claimed_exec.id
    finally:
        seed.close()

    def _reconcile_worker():
        sess = Session()
        try:
            return ActionExecutionService.reconcile_expired_claims(sess)
        finally:
            sess.close()

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_reconcile_worker)
        f2 = pool.submit(_reconcile_worker)
        counts = sorted([f1.result(), f2.result()])

    # Exactly one worker reconciles the expired claim
    assert counts == [0, 1]

    # Verify newer active claim cannot be overwritten
    check = Session()
    try:
        reloaded = check.query(ActionExecution).filter(ActionExecution.id == exec_id).one()
        assert reloaded.status == ActionExecutionStatus.OUTCOME_UNKNOWN.value
        assert reloaded.claim_token is None

        # Simulate another execution holding a newer valid claim
        newer = ActionExecution(
            idempotency_key="newer-claim-key",
            run_id="conc-run-2",
            site_id=reloaded.site_id,
            action_type="retry_stub",
            status=ActionExecutionStatus.EXECUTING.value,
            attempt_count=2,
            max_attempts=5,
            retry_enabled=True,
            retry_policy="provider_idempotent",
            provider_idempotency_supported=True,
            claim_token="newer-token",
            claim_expires_at=datetime.utcnow() + timedelta(minutes=5),
        )
        check.add(newer)
        check.commit()
        assert ActionExecutionService.reconcile_expired_claims(check) == 0
        check.refresh(newer)
        assert newer.status == ActionExecutionStatus.EXECUTING.value
        assert newer.claim_token == "newer-token"
    finally:
        check.close()
        engine.dispose()
