from datetime import datetime

from core.actions.base import ActionHandler, ActionContext, ProposedAction, ActionResult
from src.modules.gmail_notifier import GmailNotifier, ChangeNotification


class EmailActionHandler(ActionHandler):
    name = "email"
    risk_score = 0.1

    def propose(self, context: ActionContext) -> list[ProposedAction]:
        if self.name not in (getattr(context.site, "actions_enabled", None) or []):
            return []
        return [
            ProposedAction(
                type=self.name,
                risk_score=self.risk_score,
                payload={
                    "subject": context.report.title,
                    "body": context.report.summary,
                    "url": getattr(context.site, "url", None) or "",
                    "instruction": getattr(context.site, "instruction", None) or "",
                    "threshold": float(getattr(context.site, "threshold", 1.0) or 1.0),
                    "change_score": self._change_score(context),
                    "change_metric": self._change_metric(context),
                    "added_lines": self._int_field(context, "added_lines"),
                    "removed_lines": self._int_field(context, "removed_lines"),
                    "modified_lines": self._int_field(context, "modified_lines"),
                    "recipient_email": getattr(getattr(context.site, "user", None), "email", ""),
                },
                description="Send email alert",
            )
        ]

    @staticmethod
    def _change_score(context: ActionContext) -> float:
        if context.change is None:
            return 0.0
        return float(getattr(context.change, "change_score", 0.0) or 0.0)

    @staticmethod
    def _change_metric(context: ActionContext) -> dict:
        reasoning = getattr(context.change, "agent_reasoning", None) or {}
        return {
            "type": reasoning.get("change_metric", "content"),
            "value": reasoning.get("metric_value"),
            "label": reasoning.get("metric_label", "Content change"),
        }

    @staticmethod
    def _int_field(context: ActionContext, name: str) -> int:
        if context.change is None:
            return 0
        return int(getattr(context.change, name, 0) or 0)

    def execute(self, proposed: ProposedAction) -> ActionResult:
        payload = proposed.payload
        try:
            notification = ChangeNotification(
                url=payload.get("url", ""),
                instruction=payload.get("instruction") or payload.get("subject") or "Monitor Agent alert",
                change_score=float(payload.get("change_score", 0.0)),
                threshold=float(payload.get("threshold", 1.0)),
                added_lines=int(payload.get("added_lines", 0)),
                removed_lines=int(payload.get("removed_lines", 0)),
                modified_lines=int(payload.get("modified_lines", 0)),
                diff_summary=payload.get("body") or "",
                timestamp=datetime.now().strftime("%d/%m/%Y %H:%M:%S"),
                elements_watched=payload.get("elements_watched", ["monitored content"]),
                metric_type=(payload.get("change_metric") or {}).get("type", "content"),
                metric_value=(payload.get("change_metric") or {}).get("value"),
                metric_label=(payload.get("change_metric") or {}).get("label", "Content change"),
            )
            notifier = GmailNotifier(recipient_email=payload.get("recipient_email") or None)
            ok = notifier.send_notification(notification)
            return ActionResult(
                success=ok,
                type=self.name,
                message="Email sent" if ok else "Email failed",
                outcome_unknown=(
                    not ok
                    and getattr(notifier, "last_outcome_unknown", False) is True
                ),
                error_category=(
                    "transport_unknown"
                    if getattr(notifier, "last_outcome_unknown", False) is True
                    else "provider_rejected"
                ) if not ok else None,
                error_code="email_delivery_failed" if not ok else None,
            )
        except Exception:
            return ActionResult(
                success=False,
                type=self.name,
                message="Email send failed",
                outcome_unknown=True,
                error_category="handler_exception",
                error_code="handler_exception",
            )
