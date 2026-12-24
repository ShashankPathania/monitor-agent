"""Tests for Website Change Intelligence Pipeline, Pydantic AI validation, and variable catalog."""

from datetime import datetime, timedelta
import json
from unittest.mock import MagicMock
import uuid

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy.orm import sessionmaker

from api.auth.service import create_access_token, hash_password
from api.deps import get_db
from api.main import app
from core.actions.handlers.google_sheets import GoogleSheetsActionHandler
from core.actions.registry import ActionHandlerRegistry
from core.agents.events import AnalysisEvent
from core.orchestrator import MonitoringOrchestrator
from core.security.user_integration_encryption import encrypt_integration_credentials
from core.workflow.runner import (
    WorkflowExecutionError,
    WorkflowRunner,
    process_pending_workflow_runs,
)
from core.workflow.schema import WorkflowDefinition as WorkflowSchema
from core.workflow.templates import (
    WEBSITE_CHANGE_INTELLIGENCE_TEMPLATE_ID,
    build_website_change_intelligence_definition,
)
from core.workflow.validator import validate_workflow
from core.workflow.variables import build_variable_catalog, validate_template_strings
from db.base import Base, create_database_engine
from db.models import (
    MonitorChange,
    MonitorSite,
    User,
    UserIntegration,
    WorkflowDefinition,
    WorkflowNodeRun,
    WorkflowNodeRunStatus,
    WorkflowRun,
    WorkflowRunStatus,
    WorkflowVersion,
)


@pytest.fixture(autouse=True)
def _env_key(monkeypatch):
    monkeypatch.setenv(
        "USER_INTEGRATION_ENCRYPTION_KEY", Fernet.generate_key().decode("utf-8")
    )


@pytest.fixture()
def intel_db(tmp_path):
    engine = create_database_engine(f"sqlite:///{tmp_path / 'intel_wf.db'}")
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    def _override_get_db():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db
    session = Session()
    try:
        yield session, TestClient(app)
    finally:
        session.close()
        app.dependency_overrides.clear()
        engine.dispose()


def _seed(session):
    user = User(
        email=f"intel-{uuid.uuid4()}@example.com",
        hashed_password=hash_password("StrongPass123!"),
        role="user",
        is_active=True,
    )
    session.add(user)
    session.commit()
    session.refresh(user)

    site = MonitorSite(
        user_id=user.id,
        instruction="Monitor Pro tier pricing updates",
        url="https://example.com/pricing",
        active=True,
        threshold=0.0,
    )
    session.add(site)
    session.commit()
    session.refresh(site)

    integ = UserIntegration(
        user_id=user.id,
        provider="google_sheets",
        auth_type="oauth2",
        display_name=user.email,
        external_account_id=f"sub-{user.id}",
        status="connected",
        token_expires_at=datetime.utcnow() + timedelta(hours=1),
        encrypted_credentials=encrypt_integration_credentials(
            {"access_token": "gs-token-1", "refresh_token": "gs-rt-1"}
        ),
    )
    session.add(integ)
    session.commit()
    session.refresh(integ)

    token = create_access_token({"sub": str(user.id), "email": user.email, "role": "user"})
    return user, site, integ, {"Authorization": f"Bearer {token}"}


def test_demo_template_validation_and_templates_api(intel_db):
    session, client = intel_db
    _, site, _, headers = _seed(session)

    definition = build_website_change_intelligence_definition(site_id=site.id)
    parsed = WorkflowSchema.model_validate(definition)
    validate_workflow(parsed)

    assert [n.id for n in parsed.nodes] == [
        "ai_analysis",
        "severity_router",
        "escalate_significant_change",
        "minor_change_note",
        "log_to_sheets",
    ]
    # Template must never hardcode spreadsheet IDs or credentials
    for node in parsed.nodes:
        if node.type == "action":
            assert node.payload_template.get("spreadsheet_id", "") == ""
            assert "integration_id" not in node.payload_template

    resp = client.get("/api/workflows/templates", headers=headers)
    assert resp.status_code == 200
    templates = resp.json()
    assert len(templates) == 2
    assert templates[0]["id"] == WEBSITE_CHANGE_INTELLIGENCE_TEMPLATE_ID
    assert templates[0]["name"] == "Website Change Intelligence Pipeline"


def test_ai_output_pydantic_validation_rejects_invalid_and_unstructured_outputs(intel_db):
    session, _ = intel_db
    user, site, integ, _ = _seed(session)
    definition = build_website_change_intelligence_definition(
        site_id=site.id,
        integration_id=integ.id,
        spreadsheet_id="sheet-1",
        spreadsheet_name="Intel Sheet",
        worksheet_name="Changes",
    )
    wf_def = WorkflowSchema.model_validate(definition)

    for bad_ai_json in [
        "Just some free-form prose instead of JSON",
        json.dumps(
            {
                "summary": "Missing severity",
                "category": "pricing",
                "business_impact": "Medium",
                "recommended_action": "Watch",
            }
        ),
        json.dumps(
            {
                "summary": "Bad severity enum",
                "category": "pricing",
                "severity": "catastrophic",
                "business_impact": "High",
                "recommended_action": "Act now",
            }
        ),
        json.dumps(
            {
                "summary": "   ",
                "category": "pricing",
                "severity": "high",
                "business_impact": "High",
                "recommended_action": "Act now",
            }
        ),
        json.dumps(
            {
                "summary": "Unexpected extra field",
                "category": "pricing",
                "severity": "high",
                "business_impact": "High",
                "recommended_action": "Act now",
                "extra_unvalidated": "forbidden",
            }
        ),
    ]:
        wf_row = WorkflowDefinition(user_id=user.id, site_id=site.id, name="Bad AI Test", enabled=True)
        session.add(wf_row)
        session.commit()
        ver = WorkflowVersion(workflow_id=wf_row.id, version_number=1, definition_json=definition, is_published=True)
        session.add(ver)
        session.commit()
        run = WorkflowRun(
            run_id=f"wfr-{uuid.uuid4()}",
            workflow_id=wf_row.id,
            workflow_version_id=ver.id,
            user_id=user.id,
            trigger_type="manual",
            status=WorkflowRunStatus.PENDING.value,
        )
        session.add(run)
        session.commit()

        mock_router = MagicMock()
        mock_router.chat_text.return_value = bad_ai_json

        with pytest.raises(WorkflowExecutionError, match="AI operation"):
            WorkflowRunner(session, wf_def, run, llm_router=mock_router).run(
                {
                    "analysis": {
                        "change_type": "price_drop",
                        "severity": "high",
                        "change_score": 12.0,
                        "summary": "Price dropped",
                    },
                    "detected_at": "2026-12-05T09:00:00",
                }
            )
        session.refresh(run)
        assert run.status == WorkflowRunStatus.FAILED.value
        ai_nr = (
            session.query(WorkflowNodeRun)
            .filter(WorkflowNodeRun.workflow_run_id == run.id, WorkflowNodeRun.node_id == "ai_analysis")
            .one()
        )
        assert ai_nr.status == WorkflowNodeRunStatus.FAILED.value


@pytest.mark.parametrize("severity_value,expect_escalation", [("high", True), ("low", False)])
def test_site_change_e2e_intelligence_pipeline_branches_and_no_duplicates(
    intel_db, severity_value, expect_escalation
):
    session, _ = intel_db
    user, site, integ, _ = _seed(session)
    definition = build_website_change_intelligence_definition(
        site_id=site.id,
        integration_id=integ.id,
        spreadsheet_id="sheet-intel-e2e",
        spreadsheet_name="Intel Sheet",
        worksheet_name="IntelTab",
    )

    wf_row = WorkflowDefinition(
        user_id=user.id,
        site_id=site.id,
        name="Website Change Intelligence Pipeline",
        enabled=True,
    )
    session.add(wf_row)
    session.commit()
    ver = WorkflowVersion(
        workflow_id=wf_row.id,
        version_number=1,
        definition_json=definition,
        is_published=True,
    )
    session.add(ver)
    session.commit()
    wf_row.current_version_id = ver.id
    session.commit()

    change = MonitorChange(
        site_id=site.id,
        change_score=24.0 if expect_escalation else 2.0,
        diff_summary="Plan price changed",
        change_type="price_drop" if expect_escalation else "content_update",
        severity=severity_value,
    )
    session.add(change)
    session.commit()
    session.refresh(change)

    analysis = AnalysisEvent(
        run_id="mon-intel-1",
        site_id=site.id,
        has_change=True,
        change_type=change.change_type,
        severity=severity_value,
        change_score=change.change_score,
        semantic_diff_summary="Pro plan updated from $99 to $79" if expect_escalation else "Footer copy updated",
    )

    orch = MonitoringOrchestrator(session, llm_router=MagicMock())
    orch._trigger_workflows(site, "mon-intel-1", change, analysis)
    # Single change with same monitoring run_id must not create duplicate WorkflowRun
    orch._trigger_workflows(site, "mon-intel-1", change, analysis)

    runs = session.query(WorkflowRun).filter(WorkflowRun.workflow_id == wf_row.id).all()
    assert len(runs) == 1
    wf_run = runs[0]
    assert wf_run.trigger_type == "site_change"
    assert wf_run.context_json["site"]["url"] == "https://example.com/pricing"
    assert wf_run.context_json["change"]["id"] == change.id

    sent_rows: list[list[str]] = []

    def sheets_transport(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        sent_rows.extend(body["values"])
        return httpx.Response(200, json={"updates": {"updatedRows": len(body["values"])}})

    registry = ActionHandlerRegistry()
    registry.register(
        GoogleSheetsActionHandler(client=httpx.Client(transport=httpx.MockTransport(sheets_transport)))
    )

    ai_payload = {
        "summary": "Pro pricing reduced by 20%" if expect_escalation else "Minor footer text tweak",
        "category": "pricing" if expect_escalation else "content",
        "severity": severity_value,
        "business_impact": "Direct competitive pricing impact" if expect_escalation else "Negligible impact",
        "recommended_action": "Alert pricing committee immediately" if expect_escalation else "Archive for weekly digest",
    }
    mock_router = MagicMock()
    mock_router.chat_text.return_value = json.dumps(ai_payload)

    wf_schema = WorkflowSchema.model_validate(definition)
    completed = WorkflowRunner(
        session, wf_schema, wf_run, registry=registry, llm_router=mock_router
    ).run()
    assert completed.status == WorkflowRunStatus.COMPLETED.value
    assert completed.context_json["nodes"]["ai_analysis"] == ai_payload

    node_runs = {
        nr.node_id: nr
        for nr in session.query(WorkflowNodeRun)
        .filter(WorkflowNodeRun.workflow_run_id == wf_run.id)
        .all()
    }
    assert node_runs["severity_router"].output_json["matched"] is expect_escalation
    assert node_runs["severity_router"].output_json["_branch"] == ("true" if expect_escalation else "false")

    if expect_escalation:
        assert "escalate_significant_change" in node_runs
        assert "minor_change_note" not in node_runs
        assert len(sent_rows) == 2
        assert sent_rows[0][0] == "[SIGNIFICANT ALERT]"
        assert sent_rows[0][1] == "https://example.com/pricing"
        structured_row = sent_rows[1]
    else:
        assert "minor_change_note" in node_runs
        assert "escalate_significant_change" not in node_runs
        assert node_runs["minor_change_note"].output_json["severity"] == "low"
        assert len(sent_rows) == 1
        structured_row = sent_rows[0]

    assert structured_row[0] == "https://example.com/pricing"
    assert structured_row[1] == ai_payload["summary"]
    assert structured_row[2] == ai_payload["category"]
    assert structured_row[3] == ai_payload["severity"]
    assert structured_row[4] == ai_payload["business_impact"]
    assert structured_row[5] == ai_payload["recommended_action"]
    assert structured_row[6] == completed.context_json["workflow"]["started_at"]


def test_variable_catalog_nested_paths_and_unresolved_errors(intel_db):
    session, client = intel_db
    user, site, integ, headers = _seed(session)
    definition = build_website_change_intelligence_definition(
        site_id=site.id,
        integration_id=integ.id,
        spreadsheet_id="sheet-1",
        spreadsheet_name="Sheet 1",
        worksheet_name="Tab1",
    )

    create_resp = client.post(
        "/api/workflows",
        json={
            "name": "Catalog Test WF",
            "site_id": site.id,
            "definition": definition,
        },
        headers=headers,
    )
    assert create_resp.status_code == 201
    wf_id = create_resp.json()["id"]

    # Request variables specifically for log_to_sheets node (must include upstream ai_analysis + trigger fields)
    var_resp = client.post(
        f"/api/workflows/{wf_id}/variables",
        json={
            "definition": definition,
            "target_node_id": "log_to_sheets",
            "expressions": [
                "{{site.url}}",
                "{{nodes.ai_analysis.business_impact}}",
                "{{site_url}}",
                "{{site.nonexistent_field}}",
                "{{nodes.unknown_node.summary}}",
                "{{unclosed_expr",
            ],
        },
        headers=headers,
    )
    assert var_resp.status_code == 200
    data = var_resp.json()

    paths = {v["path"]: v for v in data["variables"]}
    assert paths["site.url"]["label"] == "Site → URL"
    assert paths["analysis.summary"]["label"] == "Analysis → Summary"
    assert paths["nodes.ai_analysis.summary"]["label"] == "Ai Analysis → Summary"
    assert paths["nodes.ai_analysis.severity"]["label"] == "Ai Analysis → Severity"
    assert paths["nodes.ai_analysis.business_impact"]["label"] == "Ai Analysis → Business Impact"
    assert "nodes.log_to_sheets.success" not in paths  # self not included

    # Invalid/missing variables must produce understandable errors, never silent acceptance
    err_msgs = [e["message"] for e in data["validation_errors"]]
    assert len(err_msgs) == 3
    assert any("site.nonexistent_field" in m for m in err_msgs)
    assert any("nodes.unknown_node.summary" in m for m in err_msgs)
    assert any("Unclosed" in m for m in err_msgs)

    # Confirm catalog helper rejects unresolved variable directly too
    direct_catalog = build_variable_catalog(
        WorkflowSchema.model_validate(definition), target_node_id="ai_analysis"
    )
    # ai_analysis has no upstream nodes yet, so referencing downstream log_to_sheets must fail validation
    downstream_errs = validate_template_strings(
        ["{{nodes.log_to_sheets.message}}"], direct_catalog
    )
    assert len(downstream_errs) == 1

    # Unsaved / draft workflow variable catalog works without a persisted workflow_id
    draft_resp = client.post(
        "/api/workflows/draft/variables",
        json={
            "definition": definition,
            "target_node_id": "log_to_sheets",
            "site_id": site.id,
            "expressions": ["{{site.url}}", "{{nodes.ai_analysis.summary}}", "{{bad.var}}"],
        },
        headers=headers,
    )
    assert draft_resp.status_code == 200
    draft_data = draft_resp.json()
    draft_paths = {v["path"] for v in draft_data["variables"]}
    assert "site.url" in draft_paths
    assert "analysis.summary" in draft_paths
    assert "nodes.ai_analysis.summary" in draft_paths
    assert draft_data["sample_context"]["site"]["url"] == "https://example.com/pricing"
    assert len(draft_data["validation_errors"]) == 1
    assert "bad.var" in draft_data["validation_errors"][0]["message"]


def test_unresolved_variable_and_failed_action_never_report_success(intel_db):
    session, _ = intel_db
    user, site, integ, _ = _seed(session)

    # 1. Missing variable in Google Sheets node fails run cleanly BEFORE hitting HTTP
    bad_var_def = {
        "schema_version": "1.0",
        "name": "Missing Var WF",
        "trigger": {"type": "manual", "site_id": site.id},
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
                    "values": [["{{site.url}}", "{{missing.var}}"]],
                },
            }
        ],
        "edges": [],
    }
    wf_row = WorkflowDefinition(user_id=user.id, site_id=site.id, name="Missing Var WF", enabled=True)
    session.add(wf_row)
    session.commit()
    ver = WorkflowVersion(workflow_id=wf_row.id, version_number=1, definition_json=bad_var_def, is_published=True)
    session.add(ver)
    session.commit()
    wf_row.current_version_id = ver.id
    session.commit()
    run = WorkflowRun(
        run_id=f"wfr-{uuid.uuid4()}",
        workflow_id=wf_row.id,
        workflow_version_id=ver.id,
        user_id=user.id,
        trigger_type="manual",
        status=WorkflowRunStatus.PENDING.value,
    )
    session.add(run)
    session.commit()

    called = []
    reg = ActionHandlerRegistry()
    reg.register(
        GoogleSheetsActionHandler(
            client=httpx.Client(
                transport=httpx.MockTransport(
                    lambda req: (called.append(1), httpx.Response(200, json={}))[1]
                )
            )
        )
    )
    with pytest.raises(WorkflowExecutionError, match="Unresolved template variable 'missing.var'"):
        WorkflowRunner(session, WorkflowSchema.model_validate(bad_var_def), run, registry=reg).run()
    assert called == []
    session.refresh(run)
    assert run.status == WorkflowRunStatus.FAILED.value

    # 2. Failed Google Sheets API response marks both node and workflow run as failed
    fail_http_def = {
        "schema_version": "1.0",
        "name": "Failed Sheets HTTP",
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
                    "values": [["{{workflow.started_at}}"]],
                },
            }
        ],
        "edges": [],
    }
    wf_row2 = WorkflowDefinition(user_id=user.id, site_id=site.id, name="Failed Sheets HTTP", enabled=True)
    session.add(wf_row2)
    session.commit()
    ver2 = WorkflowVersion(workflow_id=wf_row2.id, version_number=1, definition_json=fail_http_def, is_published=True)
    session.add(ver2)
    session.commit()
    run2 = WorkflowRun(
        run_id=f"wfr-{uuid.uuid4()}",
        workflow_id=wf_row2.id,
        workflow_version_id=ver2.id,
        user_id=user.id,
        trigger_type="manual",
        status=WorkflowRunStatus.PENDING.value,
    )
    session.add(run2)
    session.commit()

    reg2 = ActionHandlerRegistry()
    reg2.register(
        GoogleSheetsActionHandler(
            client=httpx.Client(
                transport=httpx.MockTransport(
                    lambda req: httpx.Response(404, json={"error": {"message": "Spreadsheet not found"}})
                )
            )
        )
    )
    with pytest.raises(WorkflowExecutionError, match="Action 'google_sheets' failed"):
        WorkflowRunner(session, WorkflowSchema.model_validate(fail_http_def), run2, registry=reg2).run()
    session.refresh(run2)
    assert run2.status == WorkflowRunStatus.FAILED.value
    nr2 = session.query(WorkflowNodeRun).filter(WorkflowNodeRun.workflow_run_id == run2.id).one()
    assert nr2.status == WorkflowNodeRunStatus.FAILED.value
