import hashlib
import logging
import uuid
from datetime import datetime
from typing import Optional, Any
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

from core.agents.events import ScoutEvent, AnalysisEvent, ReportEvent, ActionEvent
from core.agents.scout import ScoutAgent
from core.agents.analyst import AnalystAgent
from core.agents.reporter import ReporterAgent
from core.agents.action import ActionAgent
from core.actions.base import ProposedAction
from core.actions.registry import build_default_registry
from core.approvals.notifier import ApprovalNotifier
from core.approvals.proposal_snapshot import attach_proposal_snapshot
from core.llm.router import LLMRouter
from core.visual.diff import VisualDiffEngine
from core.visual.screenshot import ScreenshotProvider
from core.visual.storage import FileSystemScreenshotStorage, ScreenshotStorage
from core.monitoring_runs import (
    MonitoringRunService,
    MonitoringRunTransitionError,
)
from core.platform_settings import is_global_automation_paused
from db.models import (
    MonitorSite,
    MonitorSnapshot,
    MonitorChange,
    AuditLog,
    ApprovalRequest,
    MonitoringRunStatus,
    User,
)
from config.settings import load_llm_router_config
from src.modules import parse_instruction, scrape_url


class MonitoringOrchestrator:
    def __init__(
        self,
        db: Session,
        llm_router: Optional[LLMRouter] = None,
        screenshot_provider: Optional[ScreenshotProvider] = None,
        screenshot_storage: Optional[ScreenshotStorage] = None,
        visual_diff_engine: Optional[VisualDiffEngine] = None,
    ):
        self.db = db
        self.llm_router = llm_router or LLMRouter(load_llm_router_config())
        self.screenshot_provider = screenshot_provider
        self.screenshot_storage = screenshot_storage or FileSystemScreenshotStorage(".")
        self.visual_diff_engine = visual_diff_engine or VisualDiffEngine()
        self.scout = ScoutAgent(
            llm_router=self.llm_router,
            db=db,
            parse_instruction=parse_instruction,
            scrape_url=scrape_url,
            screenshot_provider=self.screenshot_provider,
        )
        self.analyst = AnalystAgent(
            llm_router=self.llm_router,
            visual_diff_engine=self.visual_diff_engine,
            screenshot_storage=self.screenshot_storage,
        )
        self.reporter = ReporterAgent(llm_router=self.llm_router)
        self.action_registry = build_default_registry()
        self.action_agent = ActionAgent(self.action_registry, db=db)
        self.approval_notifier = ApprovalNotifier(db=db)

    def run(self, site: MonitorSite) -> dict:
        proposed_run_id = str(uuid.uuid4())
        owner_token = str(uuid.uuid4())
        try:
            previous_snapshot = self._latest_snapshot(site.id)
            claim = MonitoringRunService.claim_or_create(
                self.db,
                site.id,
                previous_snapshot.id if previous_snapshot else None,
                proposed_run_id,
                owner_token,
            )
        except Exception as exc:
            self.db.rollback()
            return self._result(
                proposed_run_id,
                MonitoringRunStatus.FAILED.value,
                error=str(exc),
            )

        run = claim.run
        run_id = run.run_id
        current_status = run.status
        result = {
            "success": False,
            "change_detected": False,
            "change_score": 0.0,
            "alert_sent": False,
            "error": None,
            "run_id": run_id,
            "run_status": current_status,
        }
        if not claim.acquired:
            result["error"] = claim.message or "Monitoring run could not be claimed"
            return result

        metadata = dict(run.run_metadata or {})
        failure_stage = "recovery"
        action_dispatch_attempted = False
        try:
            if current_status == MonitoringRunStatus.PENDING.value:
                MonitoringRunService.transition(
                    self.db,
                    run_id,
                    owner_token,
                    current_status,
                    MonitoringRunStatus.RUNNING.value,
                )
                current_status = MonitoringRunStatus.RUNNING.value
                result["run_status"] = current_status

            failure_stage = "capture"
            if current_status == MonitoringRunStatus.RUNNING.value:
                new_snapshot = self._snapshot_for_run(run_id, site.id, metadata)
                if metadata.get("snapshot_id") and new_snapshot is None:
                    raise MonitoringRunTransitionError(
                        "Persisted snapshot reference is invalid"
                    )
                if new_snapshot is None:
                    previous = self._previous_snapshot(run, metadata, None)
                    MonitoringRunService.renew(self.db, run_id, owner_token)
                    scout_event = self.scout.run(site, previous)
                    scout_event.run_id = run_id
                    self._log(run_id, site, "scout", "scrape", scout_event)
                    if scout_event.error:
                        self._save_failed_snapshot(site, run_id, scout_event.error)
                        MonitoringRunService.fail(
                            self.db,
                            run_id,
                            owner_token,
                            "capture",
                            "CaptureError",
                            retryable=True,
                        )
                        result["run_status"] = MonitoringRunStatus.FAILED.value
                        result["error"] = scout_event.error
                        return result

                    new_snapshot = self._save_snapshot(site, run_id, scout_event)
                    change_detected = bool(previous and scout_event.has_change)
                    capture_metadata = {
                        "snapshot_id": new_snapshot.id,
                        "previous_snapshot_id": previous.id if previous else None,
                        "change_detected": change_detected,
                    }
                else:
                    previous = self._previous_snapshot(run, metadata, new_snapshot)
                    change_detected = bool(
                        previous
                        and previous.content_hash != new_snapshot.content_hash
                    )
                    capture_metadata = {
                        "snapshot_id": new_snapshot.id,
                        "previous_snapshot_id": previous.id if previous else None,
                        "change_detected": change_detected,
                    }

                MonitoringRunService.transition(
                    self.db,
                    run_id,
                    owner_token,
                    current_status,
                    MonitoringRunStatus.CAPTURE_COMPLETED.value,
                    metadata_patch=capture_metadata,
                )
                metadata.update(capture_metadata)
                current_status = MonitoringRunStatus.CAPTURE_COMPLETED.value
                result["run_status"] = current_status

            failure_stage = "recovery"
            if current_status == MonitoringRunStatus.CAPTURE_COMPLETED.value:
                new_snapshot = self._snapshot_for_run(run_id, site.id, metadata)
                if new_snapshot is None:
                    raise MonitoringRunTransitionError(
                        "Completed capture is missing its persisted snapshot"
                    )
                previous = self._previous_snapshot(run, metadata, new_snapshot)
                if "change_detected" not in metadata:
                    change_detected = bool(
                        previous
                        and previous.content_hash != new_snapshot.content_hash
                    )
                    capture_metadata = {
                        "snapshot_id": new_snapshot.id,
                        "previous_snapshot_id": previous.id if previous else None,
                        "change_detected": change_detected,
                    }
                    MonitoringRunService.transition(
                        self.db,
                        run_id,
                        owner_token,
                        current_status,
                        current_status,
                        metadata_patch=capture_metadata,
                    )
                    metadata.update(capture_metadata)
                if not isinstance(metadata.get("change_detected"), bool):
                    raise MonitoringRunTransitionError(
                        "Persisted capture change flag is invalid"
                    )
                if previous is None or not metadata["change_detected"]:
                    MonitoringRunService.transition(
                        self.db,
                        run_id,
                        owner_token,
                        current_status,
                        MonitoringRunStatus.COMPLETED.value,
                    )
                    result["success"] = True
                    result["run_status"] = MonitoringRunStatus.COMPLETED.value
                    return result

                failure_stage = "analysis"
                MonitoringRunService.renew(self.db, run_id, owner_token)
                scout_event = self._scout_event_from_snapshot(
                    run_id, site.id, new_snapshot
                )
                analysis = self.analyst.run(scout_event, previous, new_snapshot)
                analysis.run_id = run_id
                self._log(run_id, site, "analyst", "classify", analysis)

                triggered_rules = self._evaluate_workflow_rules(site, analysis)
                if triggered_rules:
                    self._log(run_id, site, "workflow", "rules_triggered", analysis)

                change_record = self._save_change(
                    site, run_id, previous, new_snapshot, analysis
                )
                change_metadata = {"change_id": change_record.id}
                MonitoringRunService.transition(
                    self.db,
                    run_id,
                    owner_token,
                    current_status,
                    MonitoringRunStatus.ANALYSIS_COMPLETED.value,
                    metadata_patch=change_metadata,
                )
                metadata.update(change_metadata)
                current_status = MonitoringRunStatus.ANALYSIS_COMPLETED.value
                result["run_status"] = current_status
                result["change_detected"] = analysis.has_change
                result["change_score"] = analysis.change_score

            failure_stage = "recovery"
            if current_status == MonitoringRunStatus.ANALYSIS_COMPLETED.value:
                change_record = self._change_for_run(run_id, site.id, metadata)
                if change_record is None:
                    raise MonitoringRunTransitionError(
                        "Completed analysis is missing its persisted change"
                    )
                result["change_detected"] = True
                result["change_score"] = change_record.change_score

                failure_stage = "reporting"
                analysis = self._analysis_from_change(run_id, site.id, change_record)
                MonitoringRunService.renew(self.db, run_id, owner_token)
                report = self.reporter.run(analysis)
                report.run_id = run_id
                report_data = {
                    "title": report.title,
                    "summary": report.summary,
                    "recommended_actions": report.recommended_actions,
                }
                self._log(run_id, site, "reporter", "summarize", report)
                MonitoringRunService.transition(
                    self.db,
                    run_id,
                    owner_token,
                    current_status,
                    MonitoringRunStatus.ACTIONS_PENDING.value,
                    metadata_patch={"report_data": report_data},
                )
                metadata["report_data"] = report_data
                current_status = MonitoringRunStatus.ACTIONS_PENDING.value
                result["run_status"] = current_status

            failure_stage = "recovery"
            if current_status == MonitoringRunStatus.ACTIONS_PENDING.value:
                report_data = metadata.get("report_data")
                if not self._valid_report_data(report_data):
                    raise MonitoringRunTransitionError(
                        "Pending action state is missing a valid persisted report"
                    )
                if metadata.get("action_dispatch_started_at") is not None:
                    raise MonitoringRunTransitionError(
                        "Action dispatch outcome is unknown; manual review is required"
                    )
                report = ReportEvent(
                    run_id=run_id,
                    site_id=site.id,
                    title=report_data["title"],
                    summary=report_data["summary"],
                    recommended_actions=report_data["recommended_actions"],
                )
                change_record = self._change_for_run(run_id, site.id, metadata)
                if change_record is None:
                    raise MonitoringRunTransitionError(
                        "Pending action state is missing its persisted change"
                    )

            failure_stage = "actions"
            if current_status == MonitoringRunStatus.ACTIONS_PENDING.value:
                MonitoringRunService.renew(self.db, run_id, owner_token)
                MonitoringRunService.mark_action_dispatch_started(
                    self.db, run_id, owner_token
                )
                action_dispatch_attempted = True
                metadata["action_dispatch_started_at"] = datetime.utcnow().isoformat()
                action_event = self.action_agent.run(
                    report,
                    site,
                    change_record,
                    owner_token=owner_token,
                )
                action_event.run_id = run_id
                self._log(run_id, site, "action", "act", action_event)
                approval_ids = self._save_approval_requests(
                    run_id, site, change_record, action_event
                )

                if action_event.actions:
                    result["alert_sent"] = any(
                        action.get("type") == "email" and action.get("success")
                        for action in action_event.actions
                    )

                MonitoringRunService.transition(
                    self.db,
                    run_id,
                    owner_token,
                    current_status,
                    MonitoringRunStatus.COMPLETED.value,
                )
                result["run_status"] = MonitoringRunStatus.COMPLETED.value
                result["success"] = True
                self._notify_pending_approvals(
                    site, action_event, change_record.id, approval_ids
                )
                self._trigger_workflows(site, run_id, change_record, analysis)
                return result

            if current_status == MonitoringRunStatus.COMPLETED.value:
                result["success"] = True
                return result

            raise MonitoringRunTransitionError(
                f"Run cannot resume from status {current_status!r}"
            )

        except Exception as exc:
            self.db.rollback()
            result["error"] = str(exc)
            result["run_status"] = MonitoringRunStatus.FAILED.value
            try:
                MonitoringRunService.fail(
                    self.db,
                    run_id,
                    owner_token,
                    failure_stage,
                    type(exc).__name__,
                    retryable=(
                        not action_dispatch_attempted
                        and not isinstance(exc, MonitoringRunTransitionError)
                    ),
                )
            except Exception:
                self.db.rollback()
                logger.exception("Could not persist failed monitoring run %s", run_id)
            return result

    @staticmethod
    def _result(run_id: str, run_status: str, error: str) -> dict:
        return {
            "success": False,
            "change_detected": False,
            "change_score": 0.0,
            "alert_sent": False,
            "error": error,
            "run_id": run_id,
            "run_status": run_status,
        }

    @staticmethod
    def _valid_report_data(report_data) -> bool:
        return (
            isinstance(report_data, dict)
            and isinstance(report_data.get("title"), str)
            and isinstance(report_data.get("summary"), str)
            and isinstance(report_data.get("recommended_actions"), list)
        )

    def _snapshot_for_run(
        self, run_id: str, site_id: int, metadata: dict
    ) -> Optional[MonitorSnapshot]:
        snapshot_id = metadata.get("snapshot_id")
        snapshot = self.db.get(MonitorSnapshot, snapshot_id) if snapshot_id else None
        if snapshot_id and snapshot is None:
            return None
        if snapshot is None:
            snapshot = (
                self.db.query(MonitorSnapshot)
                .filter(
                    MonitorSnapshot.site_id == site_id,
                    MonitorSnapshot.status == "success",
                    MonitorSnapshot.model_calls["run_id"].as_string() == run_id,
                )
                .first()
            )
        if snapshot and (snapshot.site_id != site_id or snapshot.status != "success"):
            return None
        return snapshot

    def _previous_snapshot(
        self,
        run,
        metadata: dict,
        snapshot: Optional[MonitorSnapshot],
    ) -> Optional[MonitorSnapshot]:
        if "previous_snapshot_id" in metadata:
            previous_id = metadata["previous_snapshot_id"]
            if previous_id is None:
                return None
            previous = self.db.get(MonitorSnapshot, previous_id)
            if (
                previous is None
                or previous.site_id != run.site_id
                or previous.status != "success"
            ):
                raise MonitoringRunTransitionError(
                    "Persisted baseline snapshot is missing or invalid"
                )
            return previous

        cutoff = snapshot.scraped_at if snapshot else run.created_at
        return (
            self.db.query(MonitorSnapshot)
            .filter(
                MonitorSnapshot.site_id == run.site_id,
                MonitorSnapshot.status == "success",
                MonitorSnapshot.scraped_at < cutoff,
            )
            .order_by(MonitorSnapshot.scraped_at.desc())
            .first()
        )

    def _change_for_run(
        self, run_id: str, site_id: int, metadata: dict
    ) -> Optional[MonitorChange]:
        change_id = metadata.get("change_id")
        change = self.db.get(MonitorChange, change_id) if change_id else None
        if change_id and change is None:
            return None
        if change is None:
            change = (
                self.db.query(MonitorChange)
                .filter(
                    MonitorChange.site_id == site_id,
                    MonitorChange.agent_reasoning["run_id"].as_string() == run_id,
                )
                .first()
            )
        if change and change.site_id != site_id:
            return None
        return change

    @staticmethod
    def _scout_event_from_snapshot(
        run_id: str, site_id: int, snapshot: MonitorSnapshot
    ) -> ScoutEvent:
        return ScoutEvent(
            run_id=run_id,
            site_id=site_id,
            has_change=True,
            url="",
            content_markdown=snapshot.content_markdown,
            content_hash=snapshot.content_hash,
            metadata=snapshot.scrape_metadata or {},
        )

    @staticmethod
    def _analysis_from_change(
        run_id: str, site_id: int, change: MonitorChange
    ) -> AnalysisEvent:
        reasoning = change.agent_reasoning or {}
        return AnalysisEvent(
            run_id=run_id,
            site_id=site_id,
            has_change=True,
            change_type=change.change_type,
            severity=change.severity,
            change_score=change.change_score,
            change_metric=reasoning.get("change_metric", "content"),
            metric_value=reasoning.get("metric_value"),
            metric_label=reasoning.get("metric_label", "Content change"),
            added_lines=change.added_lines,
            removed_lines=change.removed_lines,
            modified_lines=change.modified_lines,
            visual_diff_path=change.visual_diff_path,
            vision_description=change.vision_description,
            semantic_diff_summary=change.diff_summary,
            structured_changes=reasoning.get("structured_changes", []),
            entity_price=reasoning.get("entity_price"),
            entity_comparison=reasoning.get("entity_comparison"),
            monitoring_intent=reasoning.get("monitoring_intent"),
        )

    def _evaluate_workflow_rules(self, site: MonitorSite, analysis: AnalysisEvent) -> list[dict]:
        if not site.workflow_rules:
            return []
        from core.workflow.engine import WorkflowEngine
        engine = WorkflowEngine(site.workflow_rules)
        return engine.evaluate(analysis, change_score=analysis.change_score)

    def _latest_snapshot(self, site_id: int) -> Optional[MonitorSnapshot]:
        return (
            self.db.query(MonitorSnapshot)
            .filter(MonitorSnapshot.site_id == site_id, MonitorSnapshot.status == "success")
            .order_by(MonitorSnapshot.scraped_at.desc())
            .first()
        )

    def _save_snapshot(self, site: MonitorSite, run_id: str, event: ScoutEvent) -> MonitorSnapshot:
        content = event.content_markdown or ""
        snap = MonitorSnapshot(
            site_id=site.id,
            content_markdown=content,
            content_hash=event.content_hash or hashlib.md5(content.encode("utf-8")).hexdigest(),
            content_length=len(content),
            status="success",
            extracted_entities=[e.model_dump() for e in event.entities],
            scrape_metadata=event.metadata,
            model_calls={"run_id": run_id},
        )
        self.db.add(snap)
        self.db.flush()
        site.last_checked_at = datetime.utcnow()
        self._persist_screenshot(snap, event)
        return snap

    def _persist_screenshot(self, snap: MonitorSnapshot, event: ScoutEvent):
        if event.screenshot_bytes is None:
            return
        try:
            relative_path = self.screenshot_storage.save_snapshot(snap.site_id, snap.id, event.screenshot_bytes)
            snap.screenshot_path = relative_path
        except Exception:
            logger.warning("Failed to persist screenshot for snapshot %s", snap.id, exc_info=True)

    def _save_failed_snapshot(self, site: MonitorSite, run_id: str, error: str):
        logger.error("Monitoring check failed for site %s (run %s): %s", site.id, run_id, error)
        snap = MonitorSnapshot(
            site_id=site.id,
            content_markdown=None,
            content_hash="",
            content_length=0,
            status="error",
            error_message=error,
            model_calls={"run_id": run_id, "error": error},
        )
        self.db.add(snap)
        site.last_checked_at = datetime.utcnow()

    def _save_change(self, site, run_id, old, new, analysis: AnalysisEvent) -> MonitorChange:
        change = MonitorChange(
            site_id=site.id,
            change_score=analysis.change_score,
            added_lines=analysis.added_lines,
            removed_lines=analysis.removed_lines,
            modified_lines=analysis.modified_lines,
            change_type=analysis.change_type,
            severity=analysis.severity,
            diff_summary=analysis.semantic_diff_summary,
            vision_description=analysis.vision_description,
            old_snapshot_id=old.id if old else None,
            new_snapshot_id=new.id if new else None,
            alert_sent=False,
            agent_reasoning={
                "run_id": run_id,
                "structured_changes": analysis.structured_changes,
                "change_metric": analysis.change_metric,
                "metric_value": analysis.metric_value,
                "metric_label": analysis.metric_label,
                "entity_price": analysis.entity_price,
                "entity_comparison": analysis.entity_comparison,
                "monitoring_intent": analysis.monitoring_intent,
            },
        )
        self.db.add(change)
        self.db.flush()
        self._persist_visual_diff(change, analysis)
        return change

    def _persist_visual_diff(self, change: MonitorChange, analysis: AnalysisEvent):
        if analysis.visual_diff_bytes is None:
            return
        try:
            relative_path = self.screenshot_storage.save_diff(change.site_id, change.id, analysis.visual_diff_bytes)
            change.visual_diff_path = relative_path
        except Exception:
            logger.warning("Failed to persist visual diff for change %s", change.id, exc_info=True)

    def _log(self, run_id: str, site: MonitorSite, actor: str, action: str, event):
        if hasattr(event, "model_dump"):
            reasoning_payload = event.model_dump()
        else:
            reasoning_payload = str(getattr(event, "payload", {}))
        log = AuditLog(
            run_id=run_id,
            site_id=site.id,
            actor=actor,
            action=action,
            reasoning=str(reasoning_payload),
            cost_usd=getattr(event, "cost_usd", 0.0),
            latency_ms=getattr(event, "latency_ms", 0.0),
        )
        self.db.add(log)

    def _save_approval_requests(
        self, run_id: str, site: MonitorSite, change: MonitorChange, event: ActionEvent
    ) -> list[int]:
        approval_ids = []
        for request_data in event.approval_requests:
            action_type = request_data["type"]
            handler = self.action_registry.get(action_type)
            if handler is None:
                raise ValueError("Approval proposal handler is unavailable")
            proposal = ProposedAction(
                type=action_type,
                risk_score=request_data["risk_score"],
                payload=request_data["payload"],
                description=request_data.get("description", ""),
            )
            ar = ApprovalRequest(
                run_id=run_id,
                site_id=site.id,
                change_id=change.id if change else None,
                action_type=action_type,
                risk_score=proposal.risk_score,
                payload={},
                status="pending",
                user_id=site.user_id,
            )
            self.db.add(ar)
            attach_proposal_snapshot(self.db, ar, proposal, handler)
            self.db.flush()
            approval_ids.append(ar.id)
        return approval_ids

    def _trigger_workflows(
        self,
        site: MonitorSite,
        run_id: str,
        change_record: MonitorChange,
        analysis: AnalysisEvent,
    ) -> None:
        if not site.active or site.archived_at is not None:
            return

        if is_global_automation_paused(self.db):
            return

        owner = self.db.query(User).filter(User.id == site.user_id).first()
        if owner is not None and owner.automation_paused:
            return

        from core.workflow.runner import WorkflowRunner
        from core.workflow.schema import WorkflowDefinition as WorkflowSchema
        from db.models import (
            WorkflowDefinition as WorkflowDefinitionModel,
            WorkflowRun,
            WorkflowRunStatus,
            WorkflowVersion,
        )

        workflows = (
            self.db.query(WorkflowDefinitionModel)
            .filter(
                WorkflowDefinitionModel.site_id == site.id,
                WorkflowDefinitionModel.user_id == site.user_id,
                WorkflowDefinitionModel.enabled.is_(True),
                WorkflowDefinitionModel.current_version_id.is_not(None),
            )
            .all()
        )
        for wf in workflows:
            version = (
                self.db.query(WorkflowVersion)
                .filter(
                    WorkflowVersion.id == wf.current_version_id,
                    WorkflowVersion.workflow_id == wf.id,
                    WorkflowVersion.is_published.is_(True),
                )
                .first()
            )
            if version is None:
                continue

            trigger_cfg = (version.definition_json or {}).get("trigger") or {}
            if trigger_cfg.get("type") != "site_change":
                continue
            existing = (
                self.db.query(WorkflowRun)
                .filter(
                    WorkflowRun.workflow_id == wf.id,
                    WorkflowRun.monitoring_run_id == run_id,
                )
                .first()
            )
            if existing is not None:
                continue

            wf_run_id = f"wfr-{uuid.uuid4()}"
            detected_iso = (
                change_record.detected_at.isoformat()
                if change_record.detected_at
                else None
            )
            wf_run = WorkflowRun(
                run_id=wf_run_id,
                workflow_id=wf.id,
                workflow_version_id=version.id,
                user_id=site.user_id,
                monitoring_run_id=run_id,
                trigger_type="site_change",
                trigger_payload={"site_id": site.id, "change_id": change_record.id},
                status=WorkflowRunStatus.PENDING.value,
                context_json={
                    "run_id": wf_run_id,
                    "trigger_type": "site_change",
                    "site": {
                        "id": site.id,
                        "url": site.url or site.instruction,
                        "instruction": site.instruction,
                    },
                    "change": {
                        "id": change_record.id,
                        "detected_at": detected_iso,
                        "change_score": analysis.change_score,
                        "change_type": analysis.change_type,
                        "severity": analysis.severity,
                        "summary": analysis.semantic_diff_summary,
                    },
                    "analysis": {
                        "change_type": analysis.change_type,
                        "severity": analysis.severity,
                        "change_score": analysis.change_score,
                        "has_change": analysis.has_change,
                        "summary": analysis.semantic_diff_summary,
                    },
                    "change_id": change_record.id,
                    "detected_at": detected_iso,
                },
            )
            self.db.add(wf_run)
            try:
                self.db.commit()
            except IntegrityError:
                self.db.rollback()
                continue

    def _notify_pending_approvals(
        self,
        site: MonitorSite,
        event: ActionEvent,
        change_id: Optional[int] = None,
        approval_ids: Optional[list[int]] = None,
    ):
        try:
            self.approval_notifier.notify_pending(
                site,
                event.approval_requests,
                run_id=event.run_id,
                change_id=change_id,
                approval_ids=approval_ids,
            )
        except Exception:
            logger.warning("Approval notification failed for run %s", event.run_id)
