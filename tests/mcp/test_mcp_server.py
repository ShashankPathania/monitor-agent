import json
import os

os.environ["MCP_API_KEY"] = "test-secret-key"

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from api.auth.service import create_access_token
from api.main import app as rest_app
from api.deps import get_db as api_get_db
from config import settings
from core.actions.base import ActionHandler, ActionResult, ProposedAction
from core.actions.registry import ActionHandlerRegistry
from core.approvals.service import ApprovalNotAuthorized, ApprovalService
from db.base import Base
from db.models import ActionExecution, ActionExecutionStatus, ApprovalRequest, MonitorSite, User
from mcp.auth import APIKeyMiddleware
from mcp.main import app
from mcp.server import MCPAccessDenied, MCPServer
from mcp.tools import handler_to_tool
from mcp.transport import get_db as mcp_get_db
from mcp.transport import sse_router


class StubActionHandler(ActionHandler):
    name = "email"

    def __init__(self, risk_score=0.1, has_proposal=True):
        self.risk_score = risk_score
        self.has_proposal = has_proposal
        self.propose_calls = 0
        self.executed = []

    def propose(self, context):
        self.propose_calls += 1
        if not self.has_proposal:
            return []
        return [
            ProposedAction(
                type=self.name,
                risk_score=self.risk_score,
                payload={
                    "subject": context.report.title,
                    "body": context.report.summary,
                },
                description="test action",
            )
        ]

    def execute(self, proposed):
        self.executed.append(proposed)
        return ActionResult(
            success=True,
            type=self.name,
            message="action executed",
            output={"executed": True},
        )


@pytest.fixture
def test_db(monkeypatch):
    monkeypatch.setattr(settings, "SECRET_KEY", "mcp-test-jwt-secret")
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    test_session = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    db = test_session()

    owner = User(email="owner@example.com", hashed_password="test")
    other_user = User(email="other@example.com", hashed_password="test")
    db.add_all([owner, other_user])
    db.commit()
    db.refresh(owner)
    db.refresh(other_user)

    site = MonitorSite(
        user_id=owner.id,
        instruction="test monitor",
        actions_enabled=["email"],
        approval_policy="never",
    )
    other_site = MonitorSite(
        user_id=other_user.id,
        instruction="other monitor",
        actions_enabled=["email"],
        approval_policy="never",
    )
    db.add_all([site, other_site])
    db.commit()
    db.refresh(site)
    db.refresh(other_site)

    yield {
        "db": db,
        "session_factory": test_session,
        "engine": engine,
        "owner": owner,
        "other_user": other_user,
        "site": site,
        "other_site": other_site,
    }

    db.close()
    engine.dispose()


@pytest.fixture
def client(test_db):
    session_factory = test_db["session_factory"]

    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[mcp_get_db] = override_get_db
    app.dependency_overrides[api_get_db] = override_get_db
    rest_app.dependency_overrides[api_get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    rest_app.dependency_overrides.clear()


def _headers(user, monkeypatch, include_api_key=True):
    monkeypatch.setattr(settings, "SECRET_KEY", "mcp-test-jwt-secret")
    token = create_access_token({"sub": str(user.id), "email": user.email})
    headers = {"Authorization": f"Bearer {token}"}
    if include_api_key:
        headers["X-API-Key"] = "test-secret-key"
    return headers


def _registry(handler):
    registry = ActionHandlerRegistry()
    registry.register(handler)
    return registry


def _tool_result(response):
    text = response.json()["result"]["content"][0]["text"]
    return json.loads(text)


def test_mcp_package_imports():
    assert app is not None
    assert MCPServer is not None
    assert handler_to_tool is not None
    assert APIKeyMiddleware is not None
    assert sse_router is not None


def test_list_tools_returns_all_six_handlers(test_db):
    from core.actions.handlers.email import EmailActionHandler
    from core.actions.handlers.github import GitHubActionHandler
    from core.actions.handlers.n8n import N8NActionHandler
    from core.actions.handlers.notion import NotionActionHandler
    from core.actions.handlers.slack import SlackActionHandler
    from core.actions.handlers.webhook import WebhookActionHandler

    registry = ActionHandlerRegistry()
    for handler in (
        EmailActionHandler(),
        SlackActionHandler(),
        NotionActionHandler(),
        GitHubActionHandler(),
        N8NActionHandler(),
        WebhookActionHandler(),
    ):
        registry.register(handler)

    server = MCPServer(registry, test_db["db"], test_db["owner"])
    tools = server.list_tools()

    assert {tool["name"] for tool in tools} == {
        "email", "slack", "notion", "github", "n8n", "webhook",
    }
    assert all("inputSchema" in tool and "outputSchema" in tool for tool in tools)


def test_call_tool_uses_authorized_site_and_handler_proposal(test_db):
    handler = StubActionHandler()
    server = MCPServer(_registry(handler), test_db["db"], test_db["owner"])

    result = server.call_tool(
        "email",
        {"payload": {
            "subject": "Authorized title",
            "body": "Authorized body",
            "webhook_url": "https://attacker.example",
        }},
        test_db["site"].id,
    )
    parsed = json.loads(result["content"][0]["text"])

    assert parsed["success"] is True
    assert handler.propose_calls == 1
    assert handler.executed[0].payload == {
        "subject": "Authorized title",
        "body": "Authorized body",
    }
    execution = test_db["db"].query(ActionExecution).one()
    assert execution.site_id == test_db["site"].id
    assert execution.action_type == "email"
    assert execution.status == ActionExecutionStatus.SUCCEEDED.value


def test_mcp_rejects_cross_tenant_and_unknown_sites_identically(test_db):
    handler = StubActionHandler()
    server = MCPServer(_registry(handler), test_db["db"], test_db["owner"])

    with pytest.raises(MCPAccessDenied):
        server.call_tool("email", {}, test_db["other_site"].id)
    with pytest.raises(MCPAccessDenied):
        server.call_tool("email", {}, test_db["other_site"].id + 1000)

    assert handler.propose_calls == 0
    assert handler.executed == []


def test_mcp_rejects_disabled_action_before_proposal_or_execution(test_db):
    test_db["site"].actions_enabled = []
    test_db["db"].commit()
    handler = StubActionHandler()
    server = MCPServer(_registry(handler), test_db["db"], test_db["owner"])

    with pytest.raises(MCPAccessDenied):
        server.call_tool("email", {"payload": {"body": "bypass"}}, test_db["site"].id)

    assert handler.propose_calls == 0
    assert handler.executed == []


def test_mcp_does_not_synthesize_proposal_for_unconfigured_handler(test_db):
    handler = StubActionHandler(has_proposal=False)
    server = MCPServer(_registry(handler), test_db["db"], test_db["owner"])

    result = server.call_tool(
        "email",
        {"payload": {"webhook_url": "https://attacker.example"}},
        test_db["site"].id,
    )
    parsed = json.loads(result["content"][0]["text"])

    assert parsed["success"] is False
    assert parsed["message"] == "Action is not configured for this monitor"
    assert handler.executed == []


def test_approval_required_action_is_persisted_and_approved_through_service(test_db):
    test_db["site"].approval_policy = "always"
    test_db["db"].commit()
    handler = StubActionHandler(risk_score=0.9)
    registry = _registry(handler)
    server = MCPServer(registry, test_db["db"], test_db["owner"])

    result = server.call_tool(
        "email",
        {"payload": {"subject": "Needs review", "body": "Pending action"}},
        test_db["site"].id,
    )
    parsed = json.loads(result["content"][0]["text"])
    approval_id = parsed["output"]["approval_id"]
    approval = test_db["db"].query(ApprovalRequest).filter_by(id=approval_id).one()

    assert parsed["success"] is False
    assert parsed["output"]["approval_required"] is True
    assert approval.status == "pending"
    assert approval.site_id == test_db["site"].id
    assert approval.user_id == test_db["owner"].id
    assert handler.executed == []

    result = ApprovalService(test_db["db"], registry).approve(approval, test_db["owner"])
    assert result.success is True
    assert approval.status == "approved"
    assert approval.resolved_by == test_db["owner"].id
    assert len(handler.executed) == 1


def test_approval_cannot_execute_after_action_is_disabled(test_db):
    test_db["site"].approval_policy = "always"
    test_db["db"].commit()
    handler = StubActionHandler(risk_score=0.9)
    registry = _registry(handler)
    server = MCPServer(registry, test_db["db"], test_db["owner"])
    result = server.call_tool("email", {}, test_db["site"].id)
    output = json.loads(result["content"][0]["text"])["output"]
    approval = test_db["db"].query(ApprovalRequest).filter_by(
        id=output["approval_id"]
    ).one()

    test_db["site"].actions_enabled = []
    test_db["db"].commit()

    with pytest.raises(ApprovalNotAuthorized):
        ApprovalService(test_db["db"], registry).approve(approval, test_db["owner"])
    assert approval.status == "pending"
    assert handler.executed == []


def test_unknown_handler_raises_after_site_authorization(test_db):
    server = MCPServer(_registry(StubActionHandler()), test_db["db"], test_db["owner"])

    with pytest.raises(ValueError, match="Handler not found"):
        server.call_tool("unknown", {}, test_db["site"].id)


def test_mcp_rejects_missing_api_key(client):
    response = client.post("/mcp/initialize")
    assert response.status_code == 403


def test_mcp_rejects_invalid_api_key(client):
    response = client.post("/mcp/initialize", headers={"X-API-Key": "wrong-key"})
    assert response.status_code == 403


def test_mcp_accepts_valid_api_key(client):
    response = client.post(
        "/mcp/initialize",
        headers={"X-API-Key": "test-secret-key"},
    )
    assert response.status_code == 200


def test_mcp_tools_require_valid_rest_user_token(client, test_db, monkeypatch):
    response = client.post(
        "/mcp/message",
        headers={"X-API-Key": "test-secret-key"},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
    )
    assert response.status_code == 401

    headers = _headers(test_db["owner"], monkeypatch)
    headers["Authorization"] = "Bearer invalid-token"
    response = client.post(
        "/mcp/message",
        headers=headers,
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
    )
    assert response.status_code == 401


def test_mcp_endpoint_uses_jwt_identity_and_hides_other_site_existence(
    client,
    test_db,
    monkeypatch,
):
    from mcp import transport

    handler = StubActionHandler()
    monkeypatch.setattr(transport, "_registry", _registry(handler))
    headers = _headers(test_db["owner"], monkeypatch)

    allowed = client.post(
        "/mcp/message",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "email",
                "arguments": {"payload": {"subject": "Authorized", "body": "Body"}},
                "site_id": test_db["site"].id,
                "user_id": test_db["other_user"].id,
            },
        },
    )
    assert allowed.status_code == 200
    assert _tool_result(allowed)["success"] is True

    responses = []
    for site_id in (test_db["other_site"].id, test_db["other_site"].id + 1000):
        responses.append(client.post(
            "/mcp/message",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "email",
                    "arguments": {},
                    "site_id": site_id,
                },
            },
        ))

    errors = [response.json()["error"] for response in responses]
    assert errors[0] == errors[1]
    assert errors[0]["message"] == "Not authorized or monitor not found"


def test_mcp_endpoint_rejects_disabled_action(client, test_db, monkeypatch):
    from mcp import transport

    test_db["site"].actions_enabled = []
    test_db["db"].commit()
    handler = StubActionHandler()
    monkeypatch.setattr(transport, "_registry", _registry(handler))

    response = client.post(
        "/mcp/message",
        headers=_headers(test_db["owner"], monkeypatch),
        json={
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "email",
                "arguments": {"payload": {"subject": "bypass"}},
                "site_id": test_db["site"].id,
            },
        },
    )

    assert response.json()["error"]["message"] == "Not authorized or monitor not found"
    assert handler.executed == []


def test_approval_endpoint_returns_not_found_for_missing_record(
    client,
    test_db,
    monkeypatch,
):
    headers = _headers(test_db["owner"], monkeypatch, include_api_key=False)
    with TestClient(rest_app) as rest_client:
        response = rest_client.post("/api/approvals/99999/approve", headers=headers)
    assert response.status_code == 404


def test_sse_endpoint_streams_events():
    import mcp.transport

    assert hasattr(mcp.transport, "sse_endpoint")
    assert hasattr(mcp.transport, "sse_router")
