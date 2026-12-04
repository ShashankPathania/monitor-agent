from unittest.mock import Mock

import pytest

from core.actions.base import ActionContext, ActionHandler, ActionResult, ProposedAction
from core.actions.executions import ActionExecutionService, action_idempotency_key
from core.actions.registry import ActionHandlerRegistry
from core.agents.action import ActionAgent
from core.agents.events import ReportEvent
from db.models import (
    ActionExecution,
    ActionExecutionStatus,
    MonitorChange,
    MonitorSite,
    MonitoringRun,
    MonitoringRunStatus,
    User,
)


def _action_context(db):
    user = User(email="action-execution@example.com", hashed_password="test")
    db.add(user)
    db.flush()
    site = MonitorSite(user_id=user.id, instruction="Monitor a public page")
    db.add(site)
    db.flush()
    run = MonitoringRun(
        run_id="action-execution-run",
        site_id=site.id,
        status=MonitoringRunStatus.ACTIONS_PENDING.value,
        run_metadata={},
    )
    change = MonitorChange(site_id=site.id, change_score=2.0)
    db.add_all([run, change])
    db.commit()
    return site, run, change


def _proposed(payload=None):
    return ProposedAction(
        type="stub",
        risk_score=0.1,
        payload=payload or {"title": "Changed"},
        description="Deliver test action",
    )


def test_action_execution_persists_safe_success_and_associations(db):
    site, run, change = _action_context(db)
    handler = Mock()
    handler.name = "stub"
    handler.approval_schema_version = 1
    handler.supports_idempotency = False
    handler.execute.side_effect = lambda _: (
        pytest.fail("database transaction remained open during handler call")
        if db.in_transaction()
        else ActionResult(
            success=True,
            type="stub",
            message="delivered",
            output={"external_id": "provider-123", "token": "do-not-store"},
        )
    )

    result = ActionExecutionService.execute(
        db,
        handler,
        _proposed(),
        run_id=run.run_id,
        site_id=site.id,
        change_id=change.id,
    )

    execution = db.query(ActionExecution).one()
    assert result.success is True
    assert execution.status == ActionExecutionStatus.SUCCEEDED.value
    assert execution.run_id == run.run_id
    assert execution.site_id == site.id
    assert execution.change_id == change.id
    assert execution.action_type == "stub"
    assert execution.attempt_count == 1
    assert execution.started_at is not None
    assert execution.completed_at is not None
    assert execution.provider_metadata == {"external_id": "provider-123"}
    assert "token" not in str(execution.provider_metadata)
    assert execution.error_message is None


def test_failed_action_persists_safe_failure_without_provider_content(db):
    site, run, change = _action_context(db)
    handler = Mock(
        execute=Mock(
            return_value=ActionResult(
                success=False,
                type="stub",
                message="failure contained secret-value",
            )
        )
    )
    handler.name = "stub"
    handler.approval_schema_version = 1
    handler.supports_idempotency = False

    result = ActionExecutionService.execute(
        db,
        handler,
        _proposed(),
        run_id=run.run_id,
        site_id=site.id,
        change_id=change.id,
    )

    execution = db.query(ActionExecution).one()
    assert result.success is False
    assert execution.status == ActionExecutionStatus.FAILED.value
    assert execution.error_code == "handler_reported_failure"
    assert execution.error_message == "The handler reported an unsuccessful delivery."
    assert "secret-value" not in str(execution.error_message)


def test_non_idempotent_email_policy_does_not_schedule_retries(db):
    result = ActionExecutionService.execute_callback(
        db,
        action_type="email",
        callback=lambda: ActionResult(
            success=False,
            type="email",
            message="SMTP outcome uncertain",
            retryable=True,
        ),
        run_id="legacy-email-test",
        site_id=None,
        retry_policy="never",
        retry_disabled_reason="smtp_non_idempotent",
    )

    execution = db.query(ActionExecution).one()
    assert not result.retry_scheduled
    assert execution.status == ActionExecutionStatus.FAILED.value
    assert execution.retry_enabled is False
    assert execution.retry_policy == "never"
    assert execution.retry_disabled_reason == "smtp_non_idempotent"


@pytest.mark.parametrize("success", [True, False])
def test_email_outcome_updates_legacy_alert_summary(db, success):
    site, run, change = _action_context(db)
    handler = Mock(
        execute=Mock(
            return_value=ActionResult(
                success=success,
                type="email",
                message="sent" if success else "failed",
            )
        )
    )
    handler.name = "email"
    handler.approval_schema_version = 1
    handler.supports_idempotency = False
    proposed = ProposedAction(
        type="email",
        risk_score=0.1,
        payload={},
        description="Send email",
    )

    ActionExecutionService.execute(
        db,
        handler,
        proposed,
        run_id=run.run_id,
        site_id=site.id,
        change_id=change.id,
    )

    db.refresh(change)
    assert change.alert_sent is success


def test_unknown_action_outcome_is_persisted_and_not_replayed(db):
    site, run, change = _action_context(db)
    handler = Mock(
        execute=Mock(
            return_value=ActionResult(
                success=False,
                type="stub",
                message="provider timed out",
                outcome_unknown=True,
            )
        )
    )
    handler.name = "stub"
    handler.approval_schema_version = 1
    handler.supports_idempotency = False
    key = action_idempotency_key(run.run_id, site.id, change.id, "stub")

    first = ActionExecutionService.execute(
        db,
        handler,
        _proposed(),
        run_id=run.run_id,
        site_id=site.id,
        change_id=change.id,
    )
    second = ActionExecutionService.execute(
        db,
        handler,
        _proposed({"title": "Changed"}),
        run_id=run.run_id,
        site_id=site.id,
        change_id=change.id,
    )

    execution = db.query(ActionExecution).one()
    assert first.outcome_unknown is True
    assert second.outcome_unknown is True
    assert execution.idempotency_key == key
    assert execution.status == ActionExecutionStatus.OUTCOME_UNKNOWN.value
    assert execution.error_code == "provider_outcome_unknown"
    handler.execute.assert_called_once()


def test_handler_exception_is_recorded_as_unknown_without_leaking_message(db):
    site, run, change = _action_context(db)
    handler = Mock(execute=Mock(side_effect=RuntimeError("secret response body")))
    handler.name = "stub"
    handler.approval_schema_version = 1
    handler.supports_idempotency = False

    with pytest.raises(RuntimeError, match="secret response body"):
        ActionExecutionService.execute(
            db,
            handler,
            _proposed(),
            run_id=run.run_id,
            site_id=site.id,
            change_id=change.id,
        )

    execution = db.query(ActionExecution).one()
    assert execution.status == ActionExecutionStatus.OUTCOME_UNKNOWN.value
    assert execution.error_code == "handler_exception"
    assert execution.error_message == "RuntimeError"
    assert "secret response body" not in str(execution.error_message)


def test_action_agent_uses_durable_executor_for_monitor_actions(db):
    site, run, change = _action_context(db)
    site.actions_enabled = ["stub"]
    site.approval_policy = "auto"
    db.commit()

    class Handler(ActionHandler):
        name = "stub"
        risk_score = 0.1

        def propose(self, context: ActionContext):
            return [_proposed()]

        def execute(self, proposed: ProposedAction) -> ActionResult:
            assert not db.in_transaction()
            return ActionResult(success=True, type=self.name, message="delivered")

    registry = ActionHandlerRegistry()
    registry.register(Handler())
    report = ReportEvent(
        run_id=run.run_id,
        site_id=site.id,
        title="Change",
        summary="Updated",
    )

    event = ActionAgent(registry, db=db).run(report, site, change)

    execution = db.query(ActionExecution).one()
    assert event.actions[0]["success"] is True
    assert execution.run_id == run.run_id
    assert execution.change_id == change.id
    assert execution.status == ActionExecutionStatus.SUCCEEDED.value
