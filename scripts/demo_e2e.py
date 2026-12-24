"""Repeatable, isolated end-to-end demonstration of Monitor Agent.

Runs completely offline using a temporary SQLite database, deterministic
mocked LLMRouter, and a stubbed Slack handler. Never touches monitor.db or
real user data.
"""

from pathlib import Path
import sys
import tempfile
from unittest.mock import MagicMock
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy.orm import sessionmaker

from core.actions.base import ActionContext, ActionHandler, ActionResult, ProposedAction
from core.actions.registry import ActionHandlerRegistry
from core.agents.events import AnalysisEvent
from core.approvals.service import ApprovalService
from core.orchestrator import MonitoringOrchestrator
from core.workflow.runner import process_pending_workflow_runs
from db.base import Base, create_database_engine
from db.models import (
    ApprovalRequest,
    MonitorChange,
    MonitorSite,
    User,
    WorkflowDefinition,
    WorkflowNodeRun,
    WorkflowRun,
    WorkflowVersion,
)


class DemoSlackHandler(ActionHandler):
    name = "slack"
    risk_score = 0.8
    supports_idempotency = False

    def __init__(self):
        self.sent: list[dict] = []

    def propose(self, context: ActionContext) -> list[ProposedAction]:
        return []

    def execute(self, proposed: ProposedAction) -> ActionResult:
        self.sent.append(proposed.payload)
        return ActionResult(
            type=self.name,
            success=True,
            message="Demo Slack notification delivered (simulated)",
            output={"simulated": True, "payload": proposed.payload},
        )


def main() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "demo.sqlite"
        engine = create_database_engine(f"sqlite:///{db_path}")
        Base.metadata.create_all(bind=engine)
        Session = sessionmaker(bind=engine, autocommit=False, autoflush=False)
        db = Session()

        try:
            # 1. Create demo user & monitored site
            user = User(email="demo@monitor-agent.local", hashed_password="demo-only-hash")
            db.add(user)
            db.commit()

            site = MonitorSite(
                user_id=user.id,
                instruction="Monitor competitor pricing at https://demo.example.com/pricing",
                url="https://demo.example.com/pricing",
                actions_enabled=["slack"],
            )
            db.add(site)
            db.commit()

            # 2. Create & publish demonstration workflow
            wf_def = {
                "schema_version": "1.0",
                "name": "Competitor Pricing Alert",
                "trigger": {"type": "site_change", "site_id": site.id},
                "nodes": [
                    {
                        "id": "check_score",
                        "type": "condition",
                        "expression": {"field": "analysis.change_score", "op": "gt", "value": 5.0},
                    },
                    {
                        "id": "classify_change",
                        "type": "ai_operation",
                        "operation": "classify",
                        "prompt_template": "Classify change: {{analysis.summary}}",
                        "output_schema": {"required": ["category", "significance"]},
                    },
                    {
                        "id": "approve_slack",
                        "type": "approval",
                        "policy": "high_risk",
                        "action_node_id": "notify_slack",
                    },
                    {
                        "id": "notify_slack",
                        "type": "action",
                        "handler": "slack",
                        "payload_template": {
                            "message": "Pricing change ({{nodes.classify_change.category}}): {{analysis.summary}}"
                        },
                    },
                ],
                "edges": [
                    {"from": "check_score", "to": "classify_change", "branch": "true"},
                    {"from": "classify_change", "to": "approve_slack"},
                    {"from": "approve_slack", "to": "notify_slack", "branch": "approved"},
                ],
            }
            wf = WorkflowDefinition(user_id=user.id, site_id=site.id, name=wf_def["name"], enabled=True)
            db.add(wf)
            db.commit()
            ver = WorkflowVersion(workflow_id=wf.id, version_number=1, definition_json=wf_def, is_published=True)
            db.add(ver)
            db.commit()
            wf.current_version_id = ver.id
            db.commit()

            # 3. Simulate detected change & trigger workflow
            change = MonitorChange(
                site_id=site.id,
                change_score=15.0,
                diff_summary="Pro plan: $29 -> $39",
                change_type="price_rise",
                severity="high",
            )
            db.add(change)
            db.commit()

            analysis = AnalysisEvent(
                run_id=f"mon-{uuid.uuid4()}",
                site_id=site.id,
                has_change=True,
                change_type="price_rise",
                severity="high",
                change_score=15.0,
                semantic_diff_summary="Pro plan increased from $29 to $39 (+34%)",
            )
            MonitoringOrchestrator(db)._trigger_workflows(site, analysis.run_id, change, analysis)

            wf_run = db.query(WorkflowRun).one()
            print(f"[1] WorkflowRun created: {wf_run.run_id} (status={wf_run.status})")

            # 4. Run background worker (Condition + AI + Approval pause)
            slack_stub = DemoSlackHandler()
            registry = ActionHandlerRegistry()
            registry.register(slack_stub)

            mock_llm = MagicMock()
            mock_llm.chat_text.return_value = '{"category": "price_increase", "significance": "high"}'

            # Inject mock LLMRouter via WorkflowRunner
            from core.workflow.runner import WorkflowRunner
            from core.workflow.schema import WorkflowDefinition as WorkflowSchema

            WorkflowRunner(
                db,
                WorkflowSchema.model_validate(ver.definition_json),
                wf_run,
                registry=registry,
                llm_router=mock_llm,
            ).run()
            db.refresh(wf_run)
            print(f"[2] WorkflowRun paused for approval: status={wf_run.status}")
            assert wf_run.status == "waiting"

            # 5. Approve & resume
            req = db.query(ApprovalRequest).one()
            ApprovalService(db, registry=registry).approve(req, user)
            db.refresh(wf_run)
            print(f"[3] WorkflowRun after approval: status={wf_run.status}, slack_sent={len(slack_stub.sent)}")
            assert wf_run.status == "completed"
            assert len(slack_stub.sent) == 1
            print("DEMO_E2E_SUCCESS")
        finally:
            db.close()
            engine.dispose()


if __name__ == "__main__":
    main()
