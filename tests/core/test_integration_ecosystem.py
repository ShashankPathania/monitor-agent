"""Comprehensive tests for user-level integrations, action handlers, and Competitor Price Intelligence."""

import base64
from datetime import datetime, timedelta
import json
from unittest.mock import MagicMock, patch
import uuid

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy.orm import sessionmaker

from api.auth.service import create_access_token, hash_password
from api.deps import get_db
from api.main import app
from config import settings
from core.actions.base import ProposedAction
from core.actions.executions import ActionExecutionService
from core.actions.handlers.email import EmailActionHandler
from core.actions.handlers.github import GitHubActionHandler
from core.actions.handlers.google_sheets import GoogleSheetsActionHandler
from core.actions.handlers.n8n import N8NActionHandler
from core.actions.handlers.notion import NotionActionHandler
from core.actions.handlers.slack import SlackActionHandler
from core.actions.handlers.webhook import WebhookActionHandler
from core.actions.registry import ActionHandlerRegistry
from core.integrations.google_oauth import GoogleTokenRefreshAdapter
from core.integrations.token_refresh import register_refresh_adapter
from core.security.user_integration_encryption import (
    decrypt_integration_credentials,
    encrypt_integration_credentials,
)
from core.workflow.runner import WorkflowExecutionError, WorkflowRunner
from core.workflow.schema import WorkflowDefinition as WorkflowSchema
from core.workflow.templates import (
    COMPETITOR_PRICE_INTELLIGENCE_TEMPLATE_ID,
    build_competitor_price_intelligence_definition,
)
from core.workflow.validator import validate_workflow
from db.base import Base, create_database_engine
from db.models import (
    MonitorSite,
    OAuthState,
    User,
    UserIntegration,
    WorkflowDefinition,
    WorkflowNodeRun,
    WorkflowRun,
    WorkflowRunStatus,
    WorkflowVersion,
)


@pytest.fixture(autouse=True)
def _eco_env(monkeypatch):
    monkeypatch.setenv("USER_INTEGRATION_ENCRYPTION_KEY", Fernet.generate_key().decode("utf-8"))
    monkeypatch.setattr(settings, "GOOGLE_OAUTH_CLIENT_ID", "test-google-cid")
    monkeypatch.setattr(settings, "GOOGLE_OAUTH_CLIENT_SECRET", "test-google-csec")
    monkeypatch.setattr(
        settings,
        "GMAIL_OAUTH_REDIRECT_URI",
        "http://localhost:8000/api/user-integrations/gmail/oauth/callback",
    )
    monkeypatch.setattr(settings, "FRONTEND_APP_URL", "http://localhost:3000")


@pytest.fixture()
def eco_db(tmp_path):
    engine = create_database_engine(f"sqlite:///{tmp_path / 'eco.db'}")
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    def _override():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override
    session = Session()
    try:
        yield session, TestClient(app)
    finally:
        session.close()
        app.dependency_overrides.clear()
        engine.dispose()


def _make_user(session, email: str) -> tuple[User, dict[str, str]]:
    user = User(
        email=email,
        hashed_password=hash_password("StrongPass123!"),
        role="user",
        is_active=True,
    )
    session.add(user)
    session.commit()
    session.refresh(user)
    token = create_access_token({"sub": str(user.id), "email": user.email, "role": "user"})
    return user, {"Authorization": f"Bearer {token}"}


def test_gmail_oauth_flow_state_replay_and_token_refresh(eco_db, monkeypatch):
    session, client = eco_db
    user, headers = _make_user(session, "gmail-owner@example.com")
    other, other_headers = _make_user(session, "gmail-other@example.com")

    start = client.post("/api/user-integrations/gmail/oauth/start", headers=headers)
    assert start.status_code == 200
    assert "gmail.send" in start.json()["auth_url"]

    state_row = (
        session.query(OAuthState)
        .filter(OAuthState.user_id == user.id, OAuthState.provider == "gmail")
        .one()
    )

    monkeypatch.setattr(
        "api.routers.user_integrations.exchange_google_code",
        lambda code, **kw: {
            "access_token": "gmail-access-1",
            "refresh_token": "gmail-refresh-1",
            "expires_at": datetime.utcnow() - timedelta(minutes=5),  # expired immediately to test refresh
            "scopes": ["openid", "https://www.googleapis.com/auth/gmail.send"],
        },
    )
    monkeypatch.setattr(
        "api.routers.user_integrations.fetch_google_userinfo",
        lambda tok: {"sub": "gmail-sub-1", "email": "sender@example.com"},
    )

    cb = client.get(
        f"/api/user-integrations/gmail/oauth/callback?code=authcode&state={state_row.state_token}",
        follow_redirects=False,
    )
    assert cb.status_code == 302
    assert "/integrations?connected=gmail" in cb.headers["location"]

    # State replay must be rejected
    replay = client.get(
        f"/api/user-integrations/gmail/oauth/callback?code=authcode&state={state_row.state_token}",
        follow_redirects=False,
    )
    assert replay.status_code == 400

    # List does not expose secrets, and other user cannot access it
    listed = client.get("/api/user-integrations", headers=headers).json()
    assert len(listed) == 1
    assert "gmail-access-1" not in json.dumps(listed)
    integ_id = listed[0]["id"]
    assert client.get(f"/api/user-integrations/{integ_id}", headers=other_headers).status_code == 404

    # Refresh expired Gmail token automatically on EmailActionHandler.execute()
    def refresh_transport(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"access_token": "gmail-fresh-99", "expires_in": 3600})

    register_refresh_adapter(
        "gmail",
        GoogleTokenRefreshAdapter(client=httpx.Client(transport=httpx.MockTransport(refresh_transport))),
    )
    sent_requests = []

    def gmail_send_transport(req: httpx.Request) -> httpx.Response:
        sent_requests.append((req.headers["Authorization"], json.loads(req.content.decode())))
        return httpx.Response(200, json={"id": "msg-123", "threadId": "thr-1"})

    handler = EmailActionHandler(client=httpx.Client(transport=httpx.MockTransport(gmail_send_transport)))
    res = handler.execute(
        ProposedAction(
            type="email",
            description="Send alert",
            risk_score=0.1,
            payload={
                "integration_id": integ_id,
                "to": "alice@example.com",
                "cc": "bob@example.com",
                "bcc": "audit@example.com",
                "subject": "Price Alert",
                "body": "Pro dropped to $79",
            },
        ),
        {"db": session, "authorized_user_id": user.id},
    )
    assert res.success is True
    assert res.output["message_id"] == "msg-123"
    assert sent_requests[0][0] == "Bearer gmail-fresh-99"
    raw_mime = base64.urlsafe_b64decode(sent_requests[0][1]["raw"].encode("ascii")).decode("utf-8")
    assert "To: alice@example.com" in raw_mime
    assert "Cc: bob@example.com" in raw_mime
    assert "Subject: Price Alert" in raw_mime

    # Cross-user execution is rejected
    cross = handler.execute(
        ProposedAction(
            type="email",
            description="Cross",
            risk_score=0.1,
            payload={"integration_id": integ_id, "to": "x@example.com", "subject": "Hi", "body": "Yo"},
        ),
        {"db": session, "authorized_user_id": other.id},
    )
    assert cross.success is False

    # Disconnecting blocks future execution
    assert client.delete(f"/api/user-integrations/{integ_id}", headers=headers).status_code == 204
    after_del = handler.execute(
        ProposedAction(
            type="email",
            description="After delete",
            risk_score=0.1,
            payload={"integration_id": integ_id, "to": "x@example.com", "subject": "Hi", "body": "Yo"},
        ),
        {"db": session, "authorized_user_id": user.id},
    )
    assert after_del.success is False


def test_token_integrations_ssrf_isolation_resources_and_handlers(eco_db, monkeypatch):
    session, client = eco_db
    user, headers = _make_user(session, "tokens@example.com")
    _, other_headers = _make_user(session, "tokens-other@example.com")

    # 1. SSRF protections reject localhost/private webhook & n8n URLs on creation
    for bad_url in ("http://127.0.0.1:9000/hook", "http://169.254.169.254/latest/meta-data"):
        bad_resp = client.post(
            "/api/user-integrations/api-key",
            json={
                "provider": "webhook",
                "display_name": "Bad Hook",
                "endpoint_url": bad_url,
            },
            headers=headers,
        )
        assert bad_resp.status_code == 422

    # 2. Create Slack, Notion, GitHub, n8n, Webhook connections (secrets stored encrypted, never returned)
    with patch("core.security.outbound.socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 443))]):
        slack_integ = client.post(
            "/api/user-integrations/api-key",
            json={"provider": "slack", "display_name": "Team Slack", "api_key": "xoxb-secret-1"},
            headers=headers,
        ).json()
        notion_integ = client.post(
            "/api/user-integrations/api-key",
            json={"provider": "notion", "display_name": "Ops Notion", "api_key": "ntn_secret_1"},
            headers=headers,
        ).json()
        github_integ = client.post(
            "/api/user-integrations/api-key",
            json={"provider": "github", "display_name": "Dev GitHub", "api_key": "ghp_secret_1"},
            headers=headers,
        ).json()
        n8n_integ = client.post(
            "/api/user-integrations/api-key",
            json={
                "provider": "n8n",
                "display_name": "Prod n8n",
                "endpoint_url": "https://n8n.example.com/webhook/abc",
                "api_key": "n8n-secret-1",
            },
            headers=headers,
        ).json()
        webhook_integ = client.post(
            "/api/user-integrations/api-key",
            json={
                "provider": "webhook",
                "display_name": "Custom Hook",
                "endpoint_url": "https://hooks.example.com/events",
                "webhook_auth_type": "bearer",
                "webhook_secret": "wh-bearer-1",
            },
            headers=headers,
        ).json()

    all_json = json.dumps([slack_integ, notion_integ, github_integ, n8n_integ, webhook_integ])
    for secret in ("xoxb-secret-1", "ntn_secret_1", "ghp_secret_1", "n8n-secret-1", "wh-bearer-1"):
        assert secret not in all_json

    # Cross-tenant isolation on test & resources
    assert (
        client.get(
            f"/api/user-integrations/{slack_integ['id']}/resources?resource_type=channels",
            headers=other_headers,
        ).status_code
        == 404
    )

    # 3. Resource discovery for Slack / Notion / GitHub (mocked provider responses)
    monkeypatch.setattr(
        "api.routers.user_integrations.list_provider_resources",
        lambda prov, creds, **kw: {
            "items": [{"id": "res-1", "name": f"{prov}-{kw['resource_type']}"}],
            "next_page_token": None,
        },
    )
    assert client.get(
        f"/api/user-integrations/{slack_integ['id']}/resources?resource_type=channels",
        headers=headers,
    ).json()["items"][0]["name"] == "slack-channels"
    assert client.get(
        f"/api/user-integrations/{notion_integ['id']}/resources?resource_type=databases",
        headers=headers,
    ).json()["items"][0]["name"] == "notion-databases"
    assert client.get(
        f"/api/user-integrations/{github_integ['id']}/resources?resource_type=repositories",
        headers=headers,
    ).json()["items"][0]["name"] == "github-repositories"

    ctx = {"db": session, "authorized_user_id": user.id}

    # 4. Slack Bot Token handler (including ok=false rejection)
    slack_ok = SlackActionHandler(
        client=httpx.Client(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(200, json={"ok": True, "channel": "C123", "ts": "1.2"})
            )
        )
    ).execute(
        ProposedAction(
            type="slack",
            description="Slack msg",
            risk_score=0.4,
            payload={"integration_id": slack_integ["id"], "channel": "C123", "text": "Hello"},
        ),
        ctx,
    )
    assert slack_ok.success is True
    slack_err = SlackActionHandler(
        client=httpx.Client(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(200, json={"ok": False, "error": "channel_not_found"})
            )
        )
    ).execute(
        ProposedAction(
            type="slack",
            description="Slack err",
            risk_score=0.4,
            payload={"integration_id": slack_integ["id"], "channel": "C999", "text": "Hello"},
        ),
        ctx,
    )
    assert slack_err.success is False
    assert "channel_not_found" in slack_err.message

    # 5. Notion create_page and update_page
    notion_calls = []

    def notion_transport(req: httpx.Request) -> httpx.Response:
        notion_calls.append((req.method, str(req.url), json.loads(req.content.decode())))
        return httpx.Response(200, json={"id": "page-1", "url": "https://notion.so/page-1"})

    notion_handler = NotionActionHandler(
        client=httpx.Client(transport=httpx.MockTransport(notion_transport))
    )
    assert notion_handler.execute(
        ProposedAction(
            type="notion",
            description="Create",
            risk_score=0.3,
            payload={
                "integration_id": notion_integ["id"],
                "operation": "create_page",
                "database_id": "db-1",
                "title": "Price Alert",
                "properties": {"Severity": "high"},
            },
        ),
        ctx,
    ).success is True
    assert notion_handler.execute(
        ProposedAction(
            type="notion",
            description="Update",
            risk_score=0.3,
            payload={
                "integration_id": notion_integ["id"],
                "operation": "update_page",
                "page_id": "page-1",
                "properties": {"Severity": "resolved"},
            },
        ),
        ctx,
    ).success is True
    assert notion_calls[0][0] == "POST"
    assert notion_calls[1][0] == "PATCH"

    # 6. GitHub create_issue and add_comment
    gh_calls = []

    def gh_transport(req: httpx.Request) -> httpx.Response:
        gh_calls.append((req.method, str(req.url), json.loads(req.content.decode())))
        return httpx.Response(201, json={"number": 7, "id": 999, "html_url": "https://github.com/o/r/issues/7"})

    gh_handler = GitHubActionHandler(
        client=httpx.Client(transport=httpx.MockTransport(gh_transport))
    )
    assert gh_handler.execute(
        ProposedAction(
            type="github",
            description="Issue",
            risk_score=0.5,
            payload={
                "integration_id": github_integ["id"],
                "operation": "create_issue",
                "repo": "octocat/hello-world",
                "title": "Price change",
                "body": "Body",
                "labels": ["alert"],
            },
        ),
        ctx,
    ).success is True
    assert gh_handler.execute(
        ProposedAction(
            type="github",
            description="Comment",
            risk_score=0.5,
            payload={
                "integration_id": github_integ["id"],
                "operation": "add_comment",
                "repo": "octocat/hello-world",
                "issue_number": 7,
                "body": "Follow-up",
            },
        ),
        ctx,
    ).success is True
    assert gh_calls[0][1].endswith("/repos/octocat/hello-world/issues")
    assert gh_calls[1][1].endswith("/repos/octocat/hello-world/issues/7/comments")

    # 7. n8n and Webhook via safe_request (SSRF-enforced + idempotency deduplication)
    mock_resp = MagicMock(status_code=200, text="ok", headers={})
    with patch("core.actions.handlers.n8n.safe_request", return_value=mock_resp) as mock_n8n_req:
        n8n_res = ActionExecutionService.execute(
            session,
            N8NActionHandler(),
            ProposedAction(
                type="n8n",
                description="Trigger n8n",
                risk_score=0.3,
                payload={"integration_id": n8n_integ["id"], "body": {"price": 79}},
            ),
            run_id="run-idem-1",
            site_id=None,
            authorized_user_id=user.id,
        )
        assert n8n_res.success is True
        # Duplicate execution for same idempotency key does NOT re-send HTTP request
        n8n_dup = ActionExecutionService.execute(
            session,
            N8NActionHandler(),
            ProposedAction(
                type="n8n",
                description="Trigger n8n",
                risk_score=0.3,
                payload={"integration_id": n8n_integ["id"], "body": {"price": 79}},
            ),
            run_id="run-idem-1",
            site_id=None,
            authorized_user_id=user.id,
        )
        assert n8n_dup.success is True
        assert mock_n8n_req.call_count == 1
        assert mock_n8n_req.call_args.kwargs["headers"]["X-N8N-API-KEY"] == "n8n-secret-1"
        assert "Idempotency-Key" in mock_n8n_req.call_args.kwargs["headers"]

    with patch("core.actions.handlers.webhook.safe_request", return_value=mock_resp) as mock_wh_req:
        wh_res = WebhookActionHandler().execute(
            ProposedAction(
                type="webhook",
                description="Webhook PATCH",
                risk_score=0.2,
                payload={
                    "integration_id": webhook_integ["id"],
                    "method": "PATCH",
                    "headers": {"X-Trace": "t1"},
                    "query_params": {"env": "prod"},
                    "body": {"hello": "world"},
                },
            ),
            ctx,
        )
        assert wh_res.success is True
        assert mock_wh_req.call_args.args[0] == "PATCH"
        assert mock_wh_req.call_args.kwargs["headers"]["Authorization"] == "Bearer wh-bearer-1"
        assert mock_wh_req.call_args.kwargs["params"] == {"env": "prod"}


@pytest.mark.parametrize("severity,expect_significant", [("high", True), ("low", False)])
def test_competitor_price_intelligence_demo_excludes_slack_and_runs_both_branches(
    eco_db, severity, expect_significant
):
    session, client = eco_db
    user, headers = _make_user(session, f"cpi-{severity}@example.com")
    site = MonitorSite(
        user_id=user.id,
        instruction="Track competitor Pro plan pricing",
        url="https://competitor.example.com/pricing",
        active=True,
    )
    session.add(site)
    session.commit()
    session.refresh(site)

    sheets_integ = UserIntegration(
        user_id=user.id,
        provider="google_sheets",
        auth_type="oauth2",
        display_name=user.email,
        external_account_id=f"gs-{user.id}",
        status="connected",
        token_expires_at=datetime.utcnow() + timedelta(hours=1),
        encrypted_credentials=encrypt_integration_credentials({"access_token": "gs-tok"}),
    )
    gmail_integ = UserIntegration(
        user_id=user.id,
        provider="gmail",
        auth_type="oauth2",
        display_name=user.email,
        external_account_id=f"gm-{user.id}",
        status="connected",
        token_expires_at=datetime.utcnow() + timedelta(hours=1),
        encrypted_credentials=encrypt_integration_credentials({"access_token": "gm-tok"}),
    )
    session.add_all([sheets_integ, gmail_integ])
    session.commit()
    session.refresh(sheets_integ)
    session.refresh(gmail_integ)

    definition = build_competitor_price_intelligence_definition(
        site_id=site.id,
        sheets_integration_id=sheets_integ.id,
        spreadsheet_id="cpi-sheet-1",
        spreadsheet_name="Competitor Pricing",
        worksheet_name="Log",
        gmail_integration_id=gmail_integ.id,
        recipient_email="pricing-team@example.com",
    )
    parsed = WorkflowSchema.model_validate(definition)
    validate_workflow(parsed)

    # Slack must remain completely excluded from this demo
    assert all(getattr(n, "handler", None) != "slack" for n in parsed.nodes)

    # Also verify templates API lists Competitor Price Intelligence
    tpl_ids = [t["id"] for t in client.get("/api/workflows/templates", headers=headers).json()]
    assert COMPETITOR_PRICE_INTELLIGENCE_TEMPLATE_ID in tpl_ids

    wf_row = WorkflowDefinition(user_id=user.id, site_id=site.id, name="CPI Demo", enabled=True)
    session.add(wf_row)
    session.commit()
    ver = WorkflowVersion(workflow_id=wf_row.id, version_number=1, definition_json=definition, is_published=True)
    session.add(ver)
    session.commit()
    wf_row.current_version_id = ver.id
    session.commit()

    run = WorkflowRun(
        run_id=f"wfr-{uuid.uuid4()}",
        workflow_id=wf_row.id,
        workflow_version_id=ver.id,
        user_id=user.id,
        trigger_type="site_change",
        status=WorkflowRunStatus.PENDING.value,
        context_json={
            "site": {"id": site.id, "url": site.url, "instruction": site.instruction},
            "analysis": {
                "change_type": "price_drop" if expect_significant else "content_update",
                "severity": severity,
                "change_score": 20.0 if expect_significant else 1.5,
                "has_change": True,
                "summary": "Pro dropped $99 -> $79" if expect_significant else "Minor copy tweak",
            },
            "detected_at": "2026-12-05T09:50:00",
        },
    )
    session.add(run)
    session.commit()

    gmail_calls = []
    sheets_rows = []

    reg = ActionHandlerRegistry()
    reg.register(
        EmailActionHandler(
            client=httpx.Client(
                transport=httpx.MockTransport(
                    lambda req: (gmail_calls.append(req.content), httpx.Response(200, json={"id": "m1"}))[1]
                )
            )
        )
    )
    reg.register(
        GoogleSheetsActionHandler(
            client=httpx.Client(
                transport=httpx.MockTransport(
                    lambda req: (
                        sheets_rows.extend(json.loads(req.content.decode())["values"]),
                        httpx.Response(200, json={"updates": {"updatedRows": 1}}),
                    )[1]
                )
            )
        )
    )

    mock_router = MagicMock()
    mock_router.chat_text.return_value = json.dumps(
        {
            "summary": "Competitor cut Pro tier by 20%" if expect_significant else "Minor wording update",
            "category": "pricing" if expect_significant else "content",
            "severity": severity,
            "business_impact": "High margin pressure" if expect_significant else "Minimal impact",
            "recommended_action": "Match discount" if expect_significant else "No action needed",
        }
    )

    completed = WorkflowRunner(session, parsed, run, registry=reg, llm_router=mock_router).run()
    assert completed.status == WorkflowRunStatus.COMPLETED.value

    executed_nodes = {
        nr.node_id
        for nr in session.query(WorkflowNodeRun)
        .filter(WorkflowNodeRun.workflow_run_id == run.id)
        .all()
    }
    assert "final_audit_log" in executed_nodes

    if expect_significant:
        assert {"ai_analyst", "transform_normalize", "price_impact_decision", "gmail_alert", "sheets_escalation", "final_audit_log"} <= executed_nodes
        assert "sheets_normal" not in executed_nodes
        assert len(gmail_calls) == 1
        assert len(sheets_rows) == 1
        assert sheets_rows[0][0] == "[SIGNIFICANT PRICE ALERT]"
    else:
        assert {"ai_analyst", "transform_normalize", "price_impact_decision", "sheets_normal", "final_audit_log"} <= executed_nodes
        assert "gmail_alert" not in executed_nodes
        assert "sheets_escalation" not in executed_nodes
        assert len(gmail_calls) == 0
        assert len(sheets_rows) == 1
        assert sheets_rows[0][0] == site.url
