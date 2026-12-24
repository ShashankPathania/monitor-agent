from datetime import datetime, timedelta
import json
from unittest.mock import MagicMock
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy.orm import sessionmaker

from api.auth.service import create_access_token, hash_password
from api.deps import get_db
from api.main import app
from core.actions.base import ProposedAction
from core.actions.handlers.google_sheets import GoogleSheetsActionHandler
from core.actions.registry import ActionHandlerRegistry
from core.agents.events import AnalysisEvent
from core.orchestrator import MonitoringOrchestrator
from core.security.user_integration_encryption import encrypt_integration_credentials
from core.workflow.runner import WorkflowExecutionError, WorkflowRunner
from core.workflow.schema import WorkflowDefinition as WorkflowSchema
from db.base import Base, create_database_engine
from db.models import (
    ActionExecution,
    ActionExecutionStatus,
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
def encryption_env(monkeypatch):
    monkeypatch.setenv("USER_INTEGRATION_ENCRYPTION_KEY", Fernet.generate_key().decode("utf-8"))


@pytest.fixture()
def db_and_client(tmp_path):
    db_file = tmp_path / "test_gs_fixes.db"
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
        yield session, TestClient(app)
    finally:
        session.close()
        app.dependency_overrides.clear()
        engine.dispose()


def _seed_user_site_integ(session, email="fixes@example.com"):
    user = User(
        email=email,
        hashed_password=hash_password("StrongPass123!"),
        role="user",
        is_active=True,
    )
    session.add(user)
    session.commit()
    session.refresh(user)

    site = MonitorSite(
        user_id=user.id,
        instruction="Watch pricing",
        url="https://pricing.example.com",
        active=True,
        tags=[],
    )
    session.add(site)
    session.commit()
    session.refresh(site)

    integ = UserIntegration(
        user_id=user.id,
        provider="google_sheets",
        auth_type="oauth2",
        display_name=email,
        external_account_id=f"sub-{user.id}",
        status="connected",
        encrypted_credentials=encrypt_integration_credentials(
            {"access_token": "tok-secret-1", "refresh_token": "rt-secret-1"}
        ),
        token_expires_at=datetime.utcnow() + timedelta(hours=1),
    )
    session.add(integ)
    session.commit()
    session.refresh(integ)

    token = create_access_token({"sub": str(user.id), "email": user.email, "role": user.role})
    return user, site, integ, {"Authorization": f"Bearer {token}"}


def test_value_normalization_and_validation(db_and_client):
    session, _ = db_and_client
    user, _, integ, _ = _seed_user_site_integ(session, "norm@example.com")
    seen_bodies = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen_bodies.append((req.method, str(req.url), json.loads(req.content.decode())))
        return httpx.Response(200, json={"updates": {"updatedRows": 1}})

    gs = GoogleSheetsActionHandler(client=httpx.Client(transport=httpx.MockTransport(handler)))
    ctx = {"db": session, "authorized_user_id": user.id}

    # 1D and 2D append_rows
    for values in (["A", "B"], [["A", "B"]]):
        res = gs.execute(
            ProposedAction(
                type="google_sheets",
                description="append",
                risk_score=0.3,
                payload={
                    "integration_id": integ.id,
                    "operation": "append_rows",
                    "spreadsheet_id": "s1",
                    "worksheet_name": "Demo1",
                    "values": values,
                },
            ),
            ctx,
        )
        assert res.success is True

    # 1D and 2D update_range
    for values in (["X", "Y"], [["X", "Y"]]):
        res = gs.execute(
            ProposedAction(
                type="google_sheets",
                description="update",
                risk_score=0.3,
                payload={
                    "integration_id": integ.id,
                    "operation": "update_range",
                    "spreadsheet_id": "s1",
                    "worksheet_name": "Demo1",
                    "range": "A2:B2",
                    "values": values,
                },
            ),
            ctx,
        )
        assert res.success is True

    # create_header 1D and 2D
    for values in (["Col1", "Col2"], [["Col1", "Col2"]]):
        res = gs.execute(
            ProposedAction(
                type="google_sheets",
                description="header",
                risk_score=0.3,
                payload={
                    "integration_id": integ.id,
                    "operation": "create_header",
                    "spreadsheet_id": "s1",
                    "worksheet_name": "Demo1",
                    "values": values,
                },
            ),
            ctx,
        )
        assert res.success is True

    assert len(seen_bodies) == 6
    assert seen_bodies[0][2] == {"values": [["A", "B"]]}
    assert seen_bodies[1][2] == {"values": [["A", "B"]]}
    assert seen_bodies[2][2] == {"values": [["X", "Y"]]}
    assert seen_bodies[3][2] == {"values": [["X", "Y"]]}
    assert seen_bodies[4][2] == {"values": [["Col1", "Col2"]]}
    assert seen_bodies[5][2] == {"values": [["Col1", "Col2"]]}

    # Malformed payloads fail cleanly without HTTP requests
    for bad in ([], [[]], [{"nested": 1}], "not-a-list"):
        res = gs.execute(
            ProposedAction(
                type="google_sheets",
                description="bad",
                risk_score=0.3,
                payload={
                    "integration_id": integ.id,
                    "operation": "append_rows",
                    "spreadsheet_id": "s1",
                    "worksheet_name": "Demo1",
                    "values": bad,
                },
            ),
            ctx,
        )
        assert res.success is False
    assert len(seen_bodies) == 6


@pytest.mark.parametrize(
    ("worksheet_name", "expected_fragment"),
    [
        ("Demo1", "/values/Demo1!A1:append"),
        ("Sales Data", "/values/'Sales%20Data'!A1:append"),
        ("Q4's Report", "/values/'Q4''s%20Report'!A1:append"),
        ("Data#1 & 2", "/values/'Data%231%20%26%202'!A1:append"),
    ],
)
def test_worksheet_name_quoting_and_url_encoding(db_and_client, worksheet_name, expected_fragment):
    session, _ = db_and_client
    user, _, integ, _ = _seed_user_site_integ(session, "ws@example.com")
    urls = []

    def handler(req: httpx.Request) -> httpx.Response:
        urls.append(str(req.url))
        return httpx.Response(200, json={"updates": {"updatedRows": 1}})

    gs = GoogleSheetsActionHandler(client=httpx.Client(transport=httpx.MockTransport(handler)))
    res = gs.execute(
        ProposedAction(
            type="google_sheets",
            description="ws",
            risk_score=0.3,
            payload={
                "integration_id": integ.id,
                "operation": "append_rows",
                "spreadsheet_id": "sheet-1",
                "worksheet_name": worksheet_name,
                "values": ["v1", "v2"],
            },
        ),
        {"db": session, "authorized_user_id": user.id},
    )
    assert res.success is True
    assert expected_fragment in urls[0]


def test_site_change_context_canonical_and_legacy_aliases_resolve(db_and_client):
    session, _ = db_and_client
    user, site, integ, _ = _seed_user_site_integ(session, "ctx@example.com")

    wf = WorkflowDefinition(user_id=user.id, site_id=site.id, name="Ctx WF", enabled=True)
    session.add(wf)
    session.commit()
    definition = {
        "name": "Ctx WF",
        "trigger": {"type": "site_change", "site_id": site.id},
        "nodes": [
            {
                "id": "gs_1",
                "type": "action",
                "handler": "google_sheets",
                "payload_template": {
                    "integration_id": integ.id,
                    "operation": "append_rows",
                    "spreadsheet_id": "sheet-ctx",
                    "worksheet_name": "Demo1",
                    "values": [
                        [
                            "{{site.url}}",
                            "{{analysis.summary}}",
                            "{{analysis.change_type}}",
                            "{{analysis.severity}}",
                            "{{analysis.change_score}}",
                            "{{detected_at}}",
                            "{{run_id}}",
                            "{{site_url}}",
                            "{{change_summary}}",
                        ]
                    ],
                },
            }
        ],
        "edges": [],
    }
    ver = WorkflowVersion(workflow_id=wf.id, version_number=1, definition_json=definition, is_published=True)
    session.add(ver)
    session.commit()
    wf.current_version_id = ver.id
    session.commit()

    change = MonitorChange(site_id=site.id, change_score=15.0)
    session.add(change)
    session.commit()
    session.refresh(change)

    analysis = AnalysisEvent(
        run_id="mon-ctx-1",
        site_id=site.id,
        has_change=True,
        change_type="price_change",
        severity="high",
        change_score=15.0,
        semantic_diff_summary="Plan dropped from $29 to $19",
    )
    orch = MonitoringOrchestrator(session, llm_router=MagicMock())
    orch._trigger_workflows(site, "mon-ctx-1", change, analysis)

    wf_run = session.query(WorkflowRun).filter(WorkflowRun.workflow_id == wf.id).one()
    sent_payloads = []

    def handler(req: httpx.Request) -> httpx.Response:
        sent_payloads.append(json.loads(req.content.decode()))
        return httpx.Response(200, json={"updates": {"updatedRows": 1}})

    reg = ActionHandlerRegistry()
    reg.register(GoogleSheetsActionHandler(client=httpx.Client(transport=httpx.MockTransport(handler))))
    completed = WorkflowRunner(session, WorkflowSchema.model_validate(definition), wf_run, registry=reg).run()
    assert completed.status == WorkflowRunStatus.COMPLETED.value

    row = sent_payloads[0]["values"][0]
    assert row[0] == "https://pricing.example.com"
    assert row[1] == "Plan dropped from $29 to $19"
    assert row[2] == "price_change"
    assert row[3] == "high"
    assert row[4] == "15.0"
    assert row[5] != ""  # detected_at ISO string
    assert row[6] == wf_run.run_id
    assert row[7] == "https://pricing.example.com"  # legacy {{site_url}} alias
    assert row[8] == "Plan dropped from $29 to $19"  # legacy {{change_summary}} alias


def test_manual_run_hydration_literal_empty_string_and_unresolved_variable_rejection(db_and_client):
    session, client = db_and_client
    user, site, integ, headers = _seed_user_site_integ(session, "manual@example.com")

    sent_payloads = []

    def handler(req: httpx.Request) -> httpx.Response:
        sent_payloads.append(json.loads(req.content.decode()))
        return httpx.Response(200, json={"updates": {"updatedRows": 1}})

    reg = ActionHandlerRegistry()
    reg.register(GoogleSheetsActionHandler(client=httpx.Client(transport=httpx.MockTransport(handler))))

    # 1. Manual workflow with associated site + literal empty string cell + custom context
    wf = WorkflowDefinition(user_id=user.id, site_id=site.id, name="Manual Site WF", enabled=True)
    session.add(wf)
    session.commit()
    def_ok = {
        "name": "Manual Site WF",
        "trigger": {"type": "manual", "site_id": site.id},
        "nodes": [
            {
                "id": "gs_1",
                "type": "action",
                "handler": "google_sheets",
                "payload_template": {
                    "integration_id": integ.id,
                    "operation": "append_rows",
                    "spreadsheet_id": "sheet-m1",
                    "worksheet_name": "Demo1",
                    "values": [["{{site.url}}", "{{run_id}}", "", "{{note}}"]],
                },
            }
        ],
        "edges": [],
    }
    ver = WorkflowVersion(workflow_id=wf.id, version_number=1, definition_json=def_ok, is_published=True)
    session.add(ver)
    session.commit()
    wf.current_version_id = ver.id
    session.commit()

    run_resp = client.post(
        f"/api/workflows/{wf.id}/run",
        headers=headers,
        json={
            "initial_context": {
                "note": "",  # intentional literal empty string in context
                "run_id": "spoofed-run-id",  # must be overwritten by trusted run_id
                "user_id": 9999,
            },
            "idempotency_key": "man-ok-1",
        },
    )
    assert run_resp.status_code == 200
    run_id = run_resp.json()["run_id"]
    wf_run = session.query(WorkflowRun).filter(WorkflowRun.run_id == run_id).one()
    assert wf_run.context_json["site"]["url"] == "https://pricing.example.com"
    assert wf_run.context_json["run_id"] == run_id
    assert "user_id" not in wf_run.context_json
    assert "analysis" not in wf_run.context_json  # never fabricated on manual run

    completed = WorkflowRunner(session, WorkflowSchema.model_validate(def_ok), wf_run, registry=reg).run()
    assert completed.status == WorkflowRunStatus.COMPLETED.value
    assert sent_payloads[0] == {
        "values": [["https://pricing.example.com", run_id, "", ""]]
    }

    # 2. Manual workflow WITHOUT associated site + unresolved template variable fails BEFORE writing blank rows
    wf_no_site = WorkflowDefinition(user_id=user.id, site_id=None, name="Manual No Site", enabled=True)
    session.add(wf_no_site)
    session.commit()
    def_bad = {
        "name": "Manual No Site",
        "trigger": {"type": "manual"},
        "nodes": [
            {
                "id": "gs_bad",
                "type": "action",
                "handler": "google_sheets",
                "payload_template": {
                    "integration_id": integ.id,
                    "operation": "append_rows",
                    "spreadsheet_id": "sheet-m2",
                    "worksheet_name": "Demo1",
                    "values": [["{{run_id}}", "{{analysis.summary}}"]],
                },
            }
        ],
        "edges": [],
    }
    ver_bad = WorkflowVersion(workflow_id=wf_no_site.id, version_number=1, definition_json=def_bad, is_published=True)
    session.add(ver_bad)
    session.commit()
    wf_no_site.current_version_id = ver_bad.id
    session.commit()

    bad_resp = client.post(f"/api/workflows/{wf_no_site.id}/run", headers=headers, json={})
    assert bad_resp.status_code == 200
    bad_run = session.query(WorkflowRun).filter(WorkflowRun.run_id == bad_resp.json()["run_id"]).one()
    assert bad_run.context_json["run_id"] == bad_run.run_id

    count_before = len(sent_payloads)
    with pytest.raises(WorkflowExecutionError, match="Unresolved template variable 'analysis.summary' in node 'gs_bad'"):
        WorkflowRunner(session, WorkflowSchema.model_validate(def_bad), bad_run, registry=reg).run()

    # Zero blank rows written to Google Sheets
    assert len(sent_payloads) == count_before
    session.refresh(bad_run)
    assert bad_run.status == WorkflowRunStatus.FAILED.value
    assert "analysis.summary" in (bad_run.error_message or "")
    nr = session.query(WorkflowNodeRun).filter(WorkflowNodeRun.workflow_run_id == bad_run.id).one()
    assert nr.status == WorkflowNodeRunStatus.FAILED.value
