import time
from typing import Optional, Any
from sqlalchemy.orm import Session

from core.agents.events import ReportEvent, ActionEvent
from core.actions.registry import ActionHandlerRegistry
from core.actions.base import ActionContext
from core.actions.executions import ActionExecutionService
from core.entities.comparison import EntityComparisonResult, evaluate_threshold
from core.entities.intent import MonitoringIntent
from db.models import MonitorSite


class ActionAgent:
    def __init__(self, registry: ActionHandlerRegistry, db: Optional[Session] = None):
        self.registry = registry
        self.db = db

    def run(
        self,
        report: ReportEvent,
        site: MonitorSite,
        change: Optional[Any] = None,
        *,
        owner_token: Optional[str] = None,
    ) -> ActionEvent:
        start = time.time()
        enabled = set(getattr(site, "actions_enabled", None) or [])
        if not enabled:
            enabled.add("email")
        context = ActionContext(site=site, report=report, change=change)
        proposals = [
            p for p in self.registry.propose_all(context) if p.type in enabled
        ]

        actions = []
        approval_requests = []
        for proposal in proposals:
            if proposal.type == "email" and not self._threshold_reached(site, change):
                continue
            if self._requires_approval(site, proposal):
                approval_requests.append({
                    "type": proposal.type,
                    "risk_score": proposal.risk_score,
                    "payload": proposal.payload,
                    "description": proposal.description,
                })
            else:
                handler = self.registry.get(proposal.type)
                if handler is None:
                    raise ValueError(
                        f"No action handler registered for proposal type {proposal.type!r}"
                    )
                if self.db is not None:
                    result = ActionExecutionService.execute(
                        self.db,
                        handler,
                        proposal,
                        run_id=report.run_id,
                        site_id=site.id,
                        change_id=getattr(change, "id", None),
                        owner_token=owner_token,
                    )
                else:
                    result = handler.execute(proposal)
                actions.append({
                    "type": proposal.type,
                    "success": result.success,
                    "message": result.message,
                    "output": result.output,
                })

        latency_ms = (time.time() - start) * 1000
        return ActionEvent(
            run_id=report.run_id,
            site_id=report.site_id,
            actions=actions,
            approval_requests=approval_requests,
            latency_ms=latency_ms,
        )

    @staticmethod
    def _threshold_reached(site: MonitorSite, change: Optional[Any]) -> bool:
        """Evaluate thresholds against the intent's entity metric or content diff."""
        if change is None:
            return False
        reasoning = getattr(change, "agent_reasoning", None) or {}
        raw_intent = reasoning.get("monitoring_intent")
        raw_comp = reasoning.get("entity_comparison")
        if isinstance(raw_intent, dict) and isinstance(raw_comp, dict):
            intent = MonitoringIntent(**raw_intent)
            comp = EntityComparisonResult(**raw_comp)
            return evaluate_threshold(
                intent,
                comp,
                float(getattr(change, "change_score", 0.0) or 0.0),
                float(getattr(site, "threshold", 0.0) or 0.0),
            )

        metric_type = reasoning.get("change_metric", "content")
        if metric_type == "meaningful_change":
            return bool(reasoning.get("metric_value"))
        if metric_type == "entity_percent_unavailable":
            return False
        if metric_type == "entity_percent":
            metric_val = reasoning.get("metric_value")
            if metric_val is None:
                return False
            score = float(metric_val)
            threshold = float(getattr(site, "threshold", 0.0) or 0.0)
            return score > 0.0 if threshold == 0.0 else score >= threshold
        score = float(
            reasoning.get("metric_value")
            if reasoning.get("metric_value") is not None
            else getattr(change, "change_score", 0.0)
            or 0.0
        )
        threshold = float(getattr(site, "threshold", 0.0) or 0.0)
        return score >= threshold

    def _requires_approval(self, site: MonitorSite, proposal) -> bool:
        if site.approval_policy == "always":
            return True
        if site.approval_policy == "high_risk" and proposal.risk_score >= 0.7:
            return True
        return False
