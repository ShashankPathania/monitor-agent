from datetime import datetime, timedelta
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy.orm import sessionmaker

from api.auth.service import create_access_token, hash_password
from api.deps import get_db
from api.main import app
from config import settings
from core.actions.handlers.google_sheets import GoogleSheetsActionHandler
from core.actions.registry import ActionHandlerRegistry
from core.integrations.google_oauth import GoogleTokenRefreshAdapter
from core.integrations.token_refresh import register_refresh_adapter
from core.security.user_integration_encryption import decrypt_integration_credentials
from core.workflow.runner import WorkflowExecutionError, WorkflowRunner
from core.workflow.schema import WorkflowDefinition as WorkflowSchema
from db.base import Base, create_database_engine
from db.models import (
    ActionExecution,
    ActionExecutionStatus,
    OAuthState,
    User,
    UserIntegration,
    WorkflowDefinition,
    WorkflowRun,
    WorkflowRunStatus,
    WorkflowVersion,
)


@pytest.fixture(autouse=True)
def e2e_env(monkeypatch):
    monkeypatch.setenv("USER_INTEGRATION_ENCRYPTION_KEY", Fernet.generate_key().decode("utf-8"))
    monkeypatch.setattr(settings, "GOOGLE_OAUTH_CLIENT_ID", "test-google-client-id")
    monkeypatch.setattr(settings, "GOOGLE_OAUTH_CLIENT_SECRET", "test-google-client-secret")
    monkeypatch.setattr(
        settings,
        "GOOGLE_OAUTH_REDIRECT_URI",
        "http://localhost:8000/api/user-integrations/google_sheets/oauth/callback",
    )
    monkeypatch.setattr(settings, "FRONTEND_APP_URL", "http://localhost:3000")


@pytest.fixture()
def e2e_db(tmp_path):
    db_file = tmp_path / "test_gs_e2e.db"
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


def _create_auth_user(session, email: str) -> tuple[User, dict[str, str]]:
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


def _connect_google_via_oauth(
    client: TestClient,
    session,
    user: User,
    headers: dict[str, str],
    monkeypatch,
    *,
    sub: str,
    access_token: str,
    refresh_token: str = "rt-initial",
) -> UserIntegration:
    start = client.post("/api/user-integrations/google_sheets/oauth/start", headers=headers)
    assert start.status_code == 200
    state_row = (
        session.query(OAuthState)
        .filter(OAuthState.user_id == user.id, OAuthState.consumed_at.is_(None))
        .first()
    )
    monkeypatch.setattr(
        "api.routers.user_integrations.exchange_google_code",
        lambda code: {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "expires_at": datetime.utcnow() + timedelta(hours=1),
            "scopes": ["openid", "https://www.googleapis.com/auth/spreadsheets"],
        },
    )
    monkeypatch.setattr(
        "api.routers.user_integrations.fetch_google_userinfo",
        lambda tok: {"sub": sub, "email": user.email},
    )
    cb = client.get(
        f"/api/user-integrations/google_sheets/oauth/callback?code=c-{sub}&state={state_row.state_token}"
    )
    assert cb.status_code == 302
    integration = (
        session.query(UserIntegration)
        .filter(
            UserIntegration.user_id == user.id,
            UserIntegration.external_account_id == sub,
        )
        .first()
    )
    assert integration is not None
    assert access_token not in integration.encrypted_credentials
    return integration


def test_google_sheets_full_e2e_flow_and_idempotency(e2e_db, monkeypatch):
    client = TestClient(app, follow_redirects=False)
    user, headers = _create_auth_user(e2e_db, "e2e_owner@example.com")
    integration = _connect_google_via_oauth(
        client,
        e2e_db,
        user,
        headers,
        monkeypatch,
        sub="sub-e2e-1",
        access_token="access-e2e-secret",
    )

    # Create workflow + version + publish via real API
    wf_resp = client.post(
        "/api/workflows",
        headers=headers,
        json={"name": "E2E Sheets Workflow", "enabled": True},
    )
    assert wf_resp.status_code == 201
    wf_id = wf_resp.json()["id"]

    definition = {
        "name": "E2E Sheets Workflow",
        "trigger": {"type": "manual"},
        "nodes": [
            {
                "id": "sheets_step",
                "type": "action",
                "handler": "google_sheets",
                "payload_template": {
                    "integration_id": integration.id,
                    "operation": "append_rows",
                    "spreadsheet_id": "sheet-e2e-123",
                    "worksheet_name": "Changes",
                    "values": [["{{site_url}}", "{{change_summary}}"]],
                },
            }
        ],
        "edges": [],
    }
    ver_resp = client.post(
        f"/api/workflows/{wf_id}/versions",
        headers=headers,
        json={"definition": definition},
    )
    assert ver_resp.status_code == 201
    ver_id = ver_resp.json()["id"]

    pub_resp = client.post(
        f"/api/workflows/{wf_id}/versions/{ver_id}/publish",
        headers=headers,
    )
    assert pub_resp.status_code == 200
    assert pub_resp.json()["is_published"] is True

    # Trigger manual run with idempotency_key
    run_resp1 = client.post(
        f"/api/workflows/{wf_id}/run",
        headers=headers,
        json={
            "initial_context": {
                "site_url": "https://pricing.example.com",
                "change_summary": "Pro tier $29 -> $24",
            },
            "idempotency_key": "e2e-key-1",
        },
    )
    assert run_resp1.status_code == 200
    run_id = run_resp1.json()["run_id"]

    # Duplicate trigger returns existing run
    run_resp2 = client.post(
        f"/api/workflows/{wf_id}/run",
        headers=headers,
        json={
            "initial_context": {"site_url": "https://pricing.example.com"},
            "idempotency_key": "e2e-key-1",
        },
    )
    assert run_resp2.status_code == 200
    assert run_resp2.json()["run_id"] == run_id

    # Execute WorkflowRunner with mocked Google Sheets HTTP API
    captured_requests = []

    def sheets_handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        return httpx.Response(
            200,
            json={"updates": {"updatedRange": "Changes!A2:B2", "updatedRows": 1, "updatedCells": 2}},
        )

    registry = ActionHandlerRegistry()
    registry.register(
        GoogleSheetsActionHandler(client=httpx.Client(transport=httpx.MockTransport(sheets_handler)))
    )

    wf_def_orm = e2e_db.query(WorkflowDefinition).filter(WorkflowDefinition.id == wf_id).first()
    wf_ver_orm = e2e_db.query(WorkflowVersion).filter(WorkflowVersion.id == ver_id).first()
    wf_run_orm = e2e_db.query(WorkflowRun).filter(WorkflowRun.run_id == run_id).first()

    parsed = WorkflowSchema.model_validate(wf_ver_orm.definition_json)
    WorkflowRunner(e2e_db, parsed, wf_run_orm, registry=registry).run()

    assert len(captured_requests) == 1
    req = captured_requests[0]
    assert "sheet-e2e-123" in str(req.url)
    assert "Changes!A1:append" in str(req.url)
    assert req.headers["Authorization"] == "Bearer access-e2e-secret"
    assert b"Pro tier $29 -> $24" in req.content

    # Inspect run via API
    inspect_resp = client.get(f"/api/workflows/runs/{run_id}", headers=headers)
    assert inspect_resp.status_code == 200
    body = inspect_resp.json()
    assert body["status"] == "completed"
    assert "access-e2e-secret" not in inspect_resp.text
    assert "rt-initial" not in inspect_resp.text


def test_expired_token_refresh_failure_disconnected_deleted_and_api_errors(e2e_db):
    user, _ = _create_auth_user(e2e_db, "refresh_owner@example.com")
    from core.security.user_integration_encryption import encrypt_integration_credentials

    # 1. Expired access token with successful GoogleTokenRefreshAdapter
    integ = UserIntegration(
        user_id=user.id,
        provider="google_sheets",
        auth_type="oauth2",
        display_name=user.email,
        external_account_id="sub-refresh-1",
        status="connected",
        token_expires_at=datetime.utcnow() - timedelta(minutes=10),
        encrypted_credentials=encrypt_integration_credentials(
            {"access_token": "stale-access", "refresh_token": "valid-rt"}
        ),
    )
    e2e_db.add(integ)
    e2e_db.commit()
    e2e_db.refresh(integ)

    def refresh_transport(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"access_token": "fresh-access-999", "expires_in": 3600},
        )

    register_refresh_adapter(
        "google_sheets",
        GoogleTokenRefreshAdapter(client=httpx.Client(transport=httpx.MockTransport(refresh_transport))),
    )

    try:
        seen_auth = []

        def ok_sheets(request: httpx.Request) -> httpx.Response:
            seen_auth.append(request.headers["Authorization"])
            return httpx.Response(200, json={"updates": {"updatedRows": 1}})

        wf_json = {
            "name": "Refresh WF",
            "trigger": {"type": "manual"},
            "nodes": [
                {
                    "id": "gs",
                    "type": "action",
                    "handler": "google_sheets",
                    "payload_template": {
                        "integration_id": integ.id,
                        "operation": "append_rows",
                        "spreadsheet_id": "s1",
                        "worksheet_name": "Tab1",
                        "values": [["hello"]],
                    },
                }
            ],
            "edges": [],
        }
        wf_def = WorkflowDefinition(user_id=user.id, name="Refresh WF")
        e2e_db.add(wf_def)
        e2e_db.commit()
        wf_ver = WorkflowVersion(workflow_id=wf_def.id, version_number=1, definition_json=wf_json, is_published=True)
        e2e_db.add(wf_ver)
        e2e_db.commit()
        wf_run = WorkflowRun(
            workflow_id=wf_def.id,
            workflow_version_id=wf_ver.id,
            user_id=user.id,
            run_id="run-refresh-ok",
            trigger_type="manual",
            status=WorkflowRunStatus.PENDING.value,
        )
        e2e_db.add(wf_run)
        e2e_db.commit()

        reg = ActionHandlerRegistry()
        reg.register(GoogleSheetsActionHandler(client=httpx.Client(transport=httpx.MockTransport(ok_sheets))))
        WorkflowRunner(e2e_db, WorkflowSchema.model_validate(wf_json), wf_run, registry=reg).run()

        assert seen_auth == ["Bearer fresh-access-999"]
        e2e_db.refresh(integ)
        assert decrypt_integration_credentials(integ.encrypted_credentials)["access_token"] == "fresh-access-999"

        # 2. API permission / invalid worksheet error (403/400) -> run fails safely
        def err_sheets(request: httpx.Request) -> httpx.Response:
            return httpx.Response(403, json={"error": "secret_msg"})

        wf_run_err = WorkflowRun(
            workflow_id=wf_def.id,
            workflow_version_id=wf_ver.id,
            user_id=user.id,
            run_id="run-api-403",
            trigger_type="manual",
            status=WorkflowRunStatus.PENDING.value,
        )
        e2e_db.add(wf_run_err)
        e2e_db.commit()
        reg_err = ActionHandlerRegistry()
        reg_err.register(GoogleSheetsActionHandler(client=httpx.Client(transport=httpx.MockTransport(err_sheets))))
        with pytest.raises(WorkflowExecutionError):
            WorkflowRunner(e2e_db, WorkflowSchema.model_validate(wf_json), wf_run_err, registry=reg_err).run()
        e2e_db.refresh(wf_run_err)
        assert wf_run_err.status == WorkflowRunStatus.FAILED.value
        assert "fresh-access-999" not in (wf_run_err.error_message or "")

        # 3. Refresh failure marks integration expired and fails run
        integ.token_expires_at = datetime.utcnow() - timedelta(minutes=10)
        e2e_db.commit()

        def fail_refresh(request: httpx.Request) -> httpx.Response:
            return httpx.Response(400, json={"error": "invalid_grant"})

        register_refresh_adapter(
            "google_sheets",
            GoogleTokenRefreshAdapter(client=httpx.Client(transport=httpx.MockTransport(fail_refresh))),
        )
        wf_run_rf = WorkflowRun(
            workflow_id=wf_def.id,
            workflow_version_id=wf_ver.id,
            user_id=user.id,
            run_id="run-refresh-fail",
            trigger_type="manual",
            status=WorkflowRunStatus.PENDING.value,
        )
        e2e_db.add(wf_run_rf)
        e2e_db.commit()
        with pytest.raises(WorkflowExecutionError):
            WorkflowRunner(e2e_db, WorkflowSchema.model_validate(wf_json), wf_run_rf, registry=reg).run()
        e2e_db.refresh(wf_run_rf)
        assert wf_run_rf.status == WorkflowRunStatus.FAILED.value
        e2e_db.refresh(integ)
        assert integ.status == "expired"

        # 4. Deleted integration fails safely
        e2e_db.delete(integ)
        e2e_db.commit()
        wf_run_del = WorkflowRun(
            workflow_id=wf_def.id,
            workflow_version_id=wf_ver.id,
            user_id=user.id,
            run_id="run-deleted",
            trigger_type="manual",
            status=WorkflowRunStatus.PENDING.value,
        )
        e2e_db.add(wf_run_del)
        e2e_db.commit()
        with pytest.raises(WorkflowExecutionError):
            WorkflowRunner(e2e_db, WorkflowSchema.model_validate(wf_json), wf_run_del, registry=reg).run()
        e2e_db.refresh(wf_run_del)
        assert wf_run_del.status == WorkflowRunStatus.FAILED.value
    finally:
        register_refresh_adapter("google_sheets", GoogleTokenRefreshAdapter())


def test_cross_user_isolation_across_api_and_execution(e2e_db, monkeypatch):
    client = TestClient(app, follow_redirects=False)
    user_a, headers_a = _create_auth_user(e2e_db, "alice@example.com")
    user_b, headers_b = _create_auth_user(e2e_db, "bob@example.com")

    integ_a = _connect_google_via_oauth(
        client, e2e_db, user_a, headers_a, monkeypatch, sub="sub-a", access_token="tok-a"
    )
    integ_b = _connect_google_via_oauth(
        client, e2e_db, user_b, headers_b, monkeypatch, sub="sub-b", access_token="tok-b"
    )

    # User B cannot browse or delete Integration A
    assert (
        client.get(
            f"/api/user-integrations/{integ_a.id}/resources?resource_type=spreadsheets",
            headers=headers_b,
        ).status_code
        == 404
    )
    assert client.delete(f"/api/user-integrations/{integ_a.id}", headers=headers_b).status_code == 404

    # User A cannot configure a workflow referencing Integration B
    wf_a = client.post("/api/workflows", headers=headers_a, json={"name": "Alice WF"}).json()
    cross_ver = client.post(
        f"/api/workflows/{wf_a['id']}/versions",
        headers=headers_a,
        json={
            "definition": {
                "name": "Alice WF",
                "trigger": {"type": "manual"},
                "nodes": [
                    {
                        "id": "gs_1",
                        "type": "action",
                        "handler": "google_sheets",
                        "payload_template": {
                            "integration_id": integ_b.id,
                            "operation": "append_rows",
                            "spreadsheet_id": "s1",
                            "worksheet_name": "Tab1",
                            "values": [["x"]],
                        },
                    }
                ],
                "edges": [],
            }
        },
    )
    assert cross_ver.status_code == 404

    # Even if a tampered definition somehow existed in DB with user_id spoofed in payload_template,
    # execution must use persisted wf_run.user_id and reject Integration B for User A.
    tampered_json = {
        "name": "Tampered",
        "trigger": {"type": "manual"},
        "nodes": [
            {
                "id": "gs_1",
                "type": "action",
                "handler": "google_sheets",
                "payload_template": {
                    "integration_id": integ_b.id,
                    "user_id": user_b.id,  # spoofed user_id in payload must be ignored
                    "operation": "append_rows",
                    "spreadsheet_id": "s1",
                    "worksheet_name": "Tab1",
                    "values": [["x"]],
                },
            }
        ],
        "edges": [],
    }
    wf_def = WorkflowDefinition(user_id=user_a.id, name="Tampered")
    e2e_db.add(wf_def)
    e2e_db.commit()
    wf_ver = WorkflowVersion(workflow_id=wf_def.id, version_number=1, definition_json=tampered_json, is_published=True)
    e2e_db.add(wf_ver)
    e2e_db.commit()
    wf_run = WorkflowRun(
        workflow_id=wf_def.id,
        workflow_version_id=wf_ver.id,
        user_id=user_a.id,
        run_id="run-tampered",
        trigger_type="manual",
        status=WorkflowRunStatus.PENDING.value,
    )
    e2e_db.add(wf_run)
    e2e_db.commit()

    reg = ActionHandlerRegistry()
    reg.register(GoogleSheetsActionHandler())
    with pytest.raises(WorkflowExecutionError):
        WorkflowRunner(e2e_db, WorkflowSchema.model_validate(tampered_json), wf_run, registry=reg).run()
    e2e_db.refresh(wf_run)
    assert wf_run.status == WorkflowRunStatus.FAILED.value
    exec_row = e2e_db.query(ActionExecution).filter(ActionExecution.run_id == "run-tampered:gs_1").first()
    assert exec_row is not None
    assert exec_row.status == ActionExecutionStatus.FAILED.value
