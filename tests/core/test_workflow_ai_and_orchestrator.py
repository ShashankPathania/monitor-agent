"""Tests for AIOperationNode and MonitoringOrchestrator workflow integration."""

from unittest.mock import MagicMock
import uuid

import pytest
from sqlalchemy.orm import sessionmaker

from core.agents.events import AnalysisEvent, ReportEvent, ScoutEvent
from core.llm.router import LLMError
from core.orchestrator import MonitoringOrchestrator
from core.workflow.runner import WorkflowExecutionError, WorkflowRunner
from core.workflow.schema import WorkflowDefinition
from db.base import Base, create_database_engine
from db.models import (
    MonitorChange,
    MonitorSite,
    MonitorSnapshot,
    User,
    WorkflowDefinition as WorkflowDefinitionModel,
    WorkflowNodeRun,
    WorkflowNodeRunStatus,
    WorkflowRun,
    WorkflowRunStatus,
    WorkflowVersion,
)


@pytest.fixture()
def ai_db(tmp_path):
    engine = create_database_engine(f"sqlite:///{tmp_path / 'wf_ai.sqlite'}")
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    session = Session()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _make_run(db, user_id: int, site_id: int | None, wf_dict: dict) -> tuple[WorkflowDefinition, WorkflowRun]:
    wf_def = WorkflowDefinition.model_validate(wf_dict)
    wf_row = WorkflowDefinitionModel(user_id=user_id, site_id=site_id, name=wf_def.name)
    db.add(wf_row)
    db.commit()
    ver = WorkflowVersion(workflow_id=wf_row.id, version_number=1, definition_json=wf_dict, is_published=True)
    db.add(ver)
    db.commit()
    run = WorkflowRun(
        run_id=f"wfr-{uuid.uuid4()}",
        workflow_id=wf_row.id,
        workflow_version_id=ver.id,
        user_id=user_id,
        trigger_type="manual",
        status=WorkflowRunStatus.PENDING.value,
    )
    db.add(run)
    db.commit()
    return wf_def, run


def test_ai_operation_classify_summarize_extract_and_errors(ai_db):
    user = User(email=f"ai-{uuid.uuid4()}@example.com", hashed_password="x")
    ai_db.add(user)
    ai_db.commit()

    # 1. Classify + Summarize + Extract
    wf_dict = {
        "schema_version": "1.0",
        "name": "AI Pipeline",
        "trigger": {"type": "manual"},
        "nodes": [
            {"id": "cls", "type": "ai_operation", "operation": "classify", "prompt_template": "Classify: {{text}}"},
            {"id": "sum", "type": "ai_operation", "operation": "summarize", "prompt_template": "Summarize: {{text}}"},
            {
                "id": "ext",
                "type": "ai_operation",
                "operation": "extract",
                "prompt_template": "Extract: {{text}}",
                "output_schema": {"required": ["product", "price"]},
            },
        ],
        "edges": [{"from": "cls", "to": "sum"}, {"from": "sum", "to": "ext"}],
    }
    wf_def, run = _make_run(ai_db, user.id, None, wf_dict)

    mock_router = MagicMock()
    mock_router.chat_text.side_effect = [
        '{"category": "pricing"}',
        "Prices increased by 10%.",
        '{"product": "Pro", "price": 29}',
    ]
    res = WorkflowRunner(ai_db, wf_def, run, llm_router=mock_router).run({"text": "Pro is $29"})
    assert res.status == WorkflowRunStatus.COMPLETED.value
    assert res.context_json["nodes"]["cls"] == {"category": "pricing"}
    assert res.context_json["nodes"]["sum"] == {"summary": "Prices increased by 10%."}
    assert res.context_json["nodes"]["ext"] == {"product": "Pro", "price": 29}

    # 2. Invalid JSON / missing required field / LLMError / TimeoutError
    for bad_effect, match in [
        ("not-json", "invalid JSON"),
        ('{"product": "Pro"}', "missing required fields"),
        (LLMError("provider down"), "AI operation failed"),
        (TimeoutError("timed out"), "AI operation failed"),
    ]:
        bad_def, bad_run = _make_run(
            ai_db,
            user.id,
            None,
            {
                "schema_version": "1.0",
                "name": "Bad AI",
                "trigger": {"type": "manual"},
                "nodes": [
                    {
                        "id": "ext",
                        "type": "ai_operation",
                        "operation": "extract",
                        "prompt_template": "Extract",
                        "output_schema": {"required": ["product", "price"]},
                    }
                ],
                "edges": [],
            },
        )
        r = MagicMock()
        r.chat_text.side_effect = [bad_effect] if isinstance(bad_effect, str) else bad_effect
        with pytest.raises(WorkflowExecutionError, match=match):
            WorkflowRunner(ai_db, bad_def, bad_run, llm_router=r).run()
        ai_db.refresh(bad_run)
        assert bad_run.status == WorkflowRunStatus.FAILED.value


def test_orchestrator_triggers_eligible_workflows_and_isolates_failures(ai_db):
    user = User(email=f"orch-{uuid.uuid4()}@example.com", hashed_password="x")
    other = User(email=f"other-{uuid.uuid4()}@example.com", hashed_password="x")
    ai_db.add_all([user, other])
    ai_db.commit()

    site = MonitorSite(user_id=user.id, instruction="monitor https://example.com", url="https://example.com")
    ai_db.add(site)
    ai_db.commit()

    # Eligible published workflow
    wf1 = WorkflowDefinitionModel(user_id=user.id, site_id=site.id, name="Enabled", enabled=True)
    # Disabled workflow
    wf2 = WorkflowDefinitionModel(user_id=user.id, site_id=site.id, name="Disabled", enabled=False)
    # Unpublished version workflow
    wf3 = WorkflowDefinitionModel(user_id=user.id, site_id=site.id, name="Unpublished", enabled=True)
    # Other tenant workflow
    wf4 = WorkflowDefinitionModel(user_id=other.id, site_id=site.id, name="OtherTenant", enabled=True)
    ai_db.add_all([wf1, wf2, wf3, wf4])
    ai_db.commit()

    valid_def = {
        "schema_version": "1.0",
        "name": "Enabled",
        "trigger": {"type": "site_change", "site_id": site.id},
        "nodes": [{"id": "x", "type": "transform", "mappings": {"score": "analysis.change_score"}}],
        "edges": [],
    }
    v1 = WorkflowVersion(workflow_id=wf1.id, version_number=1, definition_json=valid_def, is_published=True)
    v2 = WorkflowVersion(workflow_id=wf2.id, version_number=1, definition_json=valid_def, is_published=True)
    v3 = WorkflowVersion(workflow_id=wf3.id, version_number=1, definition_json=valid_def, is_published=False)
    v4 = WorkflowVersion(workflow_id=wf4.id, version_number=1, definition_json=valid_def, is_published=True)
    ai_db.add_all([v1, v2, v3, v4])
    ai_db.commit()

    wf1.current_version_id = v1.id
    wf2.current_version_id = v2.id
    wf3.current_version_id = v3.id
    wf4.current_version_id = v4.id
    ai_db.commit()

    change = MonitorChange(
        site_id=site.id,
        change_score=12.0,
        diff_summary="changed",
        change_type="price_rise",
        severity="high",
    )
    ai_db.add(change)
    ai_db.commit()

    analysis = AnalysisEvent(
        run_id="mon-run-1",
        site_id=site.id,
        has_change=True,
        change_type="price_rise",
        severity="high",
        change_score=12.0,
        semantic_diff_summary="Price rose",
    )

    orch = MonitoringOrchestrator(ai_db)
    orch._trigger_workflows(site, "mon-run-1", change, analysis)
    # Calling again with same monitoring run_id must not create duplicate WorkflowRun
    orch._trigger_workflows(site, "mon-run-1", change, analysis)

    runs = ai_db.query(WorkflowRun).all()
    assert len(runs) == 1
    assert runs[0].workflow_id == wf1.id
    assert runs[0].status == WorkflowRunStatus.PENDING.value

    from core.workflow.runner import process_pending_workflow_runs

    assert process_pending_workflow_runs(ai_db) == 1
    ai_db.refresh(runs[0])
    assert runs[0].status == WorkflowRunStatus.COMPLETED.value
    assert runs[0].context_json["nodes"]["x"]["score"] == 12.0
