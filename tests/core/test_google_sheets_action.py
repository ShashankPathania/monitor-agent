from datetime import datetime, timedelta
from cryptography.fernet import Fernet
import httpx
import pytest
from sqlalchemy.orm import sessionmaker

from core.actions.base import ProposedAction
from core.actions.handlers.google_sheets import GoogleSheetsActionHandler
from core.actions.registry import ActionHandlerRegistry
from core.security.user_integration_encryption import encrypt_integration_credentials
from core.workflow.runner import WorkflowRunner
from core.workflow.schema import WorkflowDefinition as WorkflowDefinitionSchema
from db.base import Base, create_database_engine
from db.models import (
    ActionExecution,
    ActionExecutionStatus,
    User,
    UserIntegration,
    WorkflowDefinition,
    WorkflowRun,
    WorkflowRunStatus,
    WorkflowVersion,
)


@pytest.fixture(autouse=True)
def encryption_env(monkeypatch):
    monkeypatch.setenv("USER_INTEGRATION_ENCRYPTION_KEY", Fernet.generate_key().decode("utf-8"))


@pytest.fixture()
def db_session(tmp_path):
    db_file = tmp_path / "test_gs_action.db"
    engine = create_database_engine(f"sqlite:///{db_file}")
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    session = Session()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _create_user_and_integration(
    session,
    email: str,
    *,
    provider: str = "google_sheets",
    status: str = "connected",
):
    user = User(email=email, hashed_password="hashed-password", role="user", is_active=True)
    session.add(user)
    session.commit()
    session.refresh(user)

    integration = UserIntegration(
        user_id=user.id,
        provider=provider,
        auth_type="oauth2",
        display_name=email,
        external_account_id=f"sub-{user.id}",
        status=status,
        encrypted_credentials=encrypt_integration_credentials(
            {"access_token": "secret-access-token-xyz", "refresh_token": "secret-rt-xyz"}
        ),
        token_expires_at=datetime.utcnow() + timedelta(hours=1),
    )
    session.add(integration)
    session.commit()
    session.refresh(integration)
    return user, integration


def test_google_sheets_operations_success(db_session):
    user, integration = _create_user_and_integration(db_session, "owner@example.com")
    requests_seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests_seen.append((request.method, str(request.url)))
        assert request.headers["Authorization"] == "Bearer secret-access-token-xyz"
        return httpx.Response(
            200,
            json={
                "updates": {
                    "updatedRange": "Prices!A1:B2",
                    "updatedRows": 1,
                    "updatedCells": 2,
                }
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    action_handler = GoogleSheetsActionHandler(client=client)
    ctx = {"db": db_session, "authorized_user_id": user.id}

    # append_rows
    res1 = action_handler.execute(
        ProposedAction(
            type="google_sheets",
            description="Append",
            risk_score=0.3,
            payload={
                "integration_id": integration.id,
                "operation": "append_rows",
                "spreadsheet_id": "sheet-1",
                "worksheet_name": "Prices",
                "values": [["https://example.com", "$19.99"]],
            },
        ),
        ctx,
    )
    assert res1.success is True
    assert res1.output["updated_rows"] == 1
    assert "secret-access-token-xyz" not in str(res1.output)

    # update_range
    res2 = action_handler.execute(
        ProposedAction(
            type="google_sheets",
            description="Update",
            risk_score=0.3,
            payload={
                "integration_id": integration.id,
                "operation": "update_range",
                "spreadsheet_id": "sheet-1",
                "worksheet_name": "Prices",
                "range": "A2:B2",
                "values": [["https://example.com", "$14.99"]],
            },
        ),
        ctx,
    )
    assert res2.success is True

    # create_header
    res3 = action_handler.execute(
        ProposedAction(
            type="google_sheets",
            description="Header",
            risk_score=0.3,
            payload={
                "integration_id": integration.id,
                "operation": "create_header",
                "spreadsheet_id": "sheet-1",
                "worksheet_name": "Prices",
                "values": ["URL", "Price"],
            },
        ),
        ctx,
    )
    assert res3.success is True
    assert len(requests_seen) == 3


def test_google_sheets_validation_and_api_errors(db_session):
    user, integration = _create_user_and_integration(db_session, "val@example.com")

    def fail_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"error": "secret_provider_msg"})

    action_handler = GoogleSheetsActionHandler(
        client=httpx.Client(transport=httpx.MockTransport(fail_handler))
    )
    ctx = {"db": db_session, "authorized_user_id": user.id}

    # Empty rows
    empty = action_handler.execute(
        ProposedAction(
            type="google_sheets",
            description="Empty",
            risk_score=0.3,
            payload={
                "integration_id": integration.id,
                "operation": "append_rows",
                "spreadsheet_id": "sheet-1",
                "worksheet_name": "Prices",
                "values": [],
            },
        ),
        ctx,
    )
    assert empty.success is False

    # Missing range for update_range
    no_range = action_handler.execute(
        ProposedAction(
            type="google_sheets",
            description="No range",
            risk_score=0.3,
            payload={
                "integration_id": integration.id,
                "operation": "update_range",
                "spreadsheet_id": "sheet-1",
                "worksheet_name": "Prices",
                "values": [["a"]],
            },
        ),
        ctx,
    )
    assert no_range.success is False

    # Google API 403
    api_err = action_handler.execute(
        ProposedAction(
            type="google_sheets",
            description="API err",
            risk_score=0.3,
            payload={
                "integration_id": integration.id,
                "operation": "append_rows",
                "spreadsheet_id": "sheet-1",
                "worksheet_name": "Prices",
                "values": [["a"]],
            },
        ),
        ctx,
    )
    assert api_err.success is False
    assert "403" in api_err.message
    assert "secret_provider_msg" not in api_err.message
    assert "secret-access-token-xyz" not in api_err.message


def test_google_sheets_security_ownership_and_status(db_session):
    owner, owner_integ = _create_user_and_integration(db_session, "owner2@example.com")
    other, slack_integ = _create_user_and_integration(
        db_session, "other2@example.com", provider="slack"
    )
    _, revoked_integ = _create_user_and_integration(
        db_session, "revoked@example.com", status="revoked"
    )

    action_handler = GoogleSheetsActionHandler()

    # Cross-user integration_id rejected
    cross = action_handler.execute(
        ProposedAction(
            type="google_sheets",
            description="Cross",
            risk_score=0.3,
            payload={
                "integration_id": owner_integ.id,
                "operation": "append_rows",
                "spreadsheet_id": "s1",
                "worksheet_name": "Sheet1",
                "values": [["x"]],
            },
        ),
        {"db": db_session, "authorized_user_id": other.id},
    )
    assert cross.success is False

    # Wrong provider rejected
    wrong_prov = action_handler.execute(
        ProposedAction(
            type="google_sheets",
            description="Wrong prov",
            risk_score=0.3,
            payload={
                "integration_id": slack_integ.id,
                "operation": "append_rows",
                "spreadsheet_id": "s1",
                "worksheet_name": "Sheet1",
                "values": [["x"]],
            },
        ),
        {"db": db_session, "authorized_user_id": other.id},
    )
    assert wrong_prov.success is False

    # Revoked integration rejected
    revoked = action_handler.execute(
        ProposedAction(
            type="google_sheets",
            description="Revoked",
            risk_score=0.3,
            payload={
                "integration_id": revoked_integ.id,
                "operation": "append_rows",
                "spreadsheet_id": "s1",
                "worksheet_name": "Sheet1",
                "values": [["x"]],
            },
        ),
        {"db": db_session, "authorized_user_id": revoked_integ.user_id},
    )
    assert revoked.success is False


def test_workflow_runner_executes_google_sheets_action(db_session):
    user, integration = _create_user_and_integration(db_session, "wf@example.com")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"updates": {"updatedRange": "Sheet1!A1:B1", "updatedRows": 1, "updatedCells": 2}},
        )

    registry = ActionHandlerRegistry()
    registry.register(
        GoogleSheetsActionHandler(client=httpx.Client(transport=httpx.MockTransport(handler)))
    )

    wf_json = {
        "name": "GS Workflow",
        "trigger": {"type": "manual"},
        "nodes": [
            {
                "id": "gs_1",
                "type": "action",
                "handler": "google_sheets",
                "payload_template": {
                    "integration_id": integration.id,
                    "operation": "append_rows",
                    "spreadsheet_id": "sheet-wf-1",
                    "worksheet_name": "Sheet1",
                    "values": [["{{site_url}}", "{{change_summary}}"]],
                },
            }
        ],
        "edges": [],
    }
    # Validate schema
    parsed_def = WorkflowDefinitionSchema.model_validate(wf_json)

    wf_def = WorkflowDefinition(user_id=user.id, name="GS Workflow")
    db_session.add(wf_def)
    db_session.commit()
    db_session.refresh(wf_def)

    wf_ver = WorkflowVersion(
        workflow_id=wf_def.id,
        version_number=1,
        definition_json=wf_json,
        is_published=True,
    )
    db_session.add(wf_ver)
    db_session.commit()
    db_session.refresh(wf_ver)

    wf_run = WorkflowRun(
        workflow_id=wf_def.id,
        workflow_version_id=wf_ver.id,
        user_id=user.id,
        run_id="wf-run-gs-1",
        trigger_type="manual",
        status=WorkflowRunStatus.PENDING.value,
        context_json={"site_url": "https://example.com", "change_summary": "Price dropped"},
    )
    db_session.add(wf_run)
    db_session.commit()
    db_session.refresh(wf_run)

    runner = WorkflowRunner(db_session, parsed_def, wf_run, registry=registry)
    completed_run = runner.run()
    assert completed_run.status == WorkflowRunStatus.COMPLETED.value

    execution = (
        db_session.query(ActionExecution)
        .filter(ActionExecution.action_type == "google_sheets")
        .first()
    )
    assert execution is not None
    assert execution.status == ActionExecutionStatus.SUCCEEDED.value
