import logging

from core.actions.base import ActionHandler, ActionContext, ProposedAction, ActionResult
from core.actions.retry_policy import (
    classify_http_status,
    classify_outbound_error,
    retry_after_seconds,
)
from core.security.outbound import OutboundRequestError, safe_request

logger = logging.getLogger(__name__)


class N8NActionHandler(ActionHandler):
    name = "n8n"
    risk_score = 0.3

    def _webhook_url(self) -> str:
        from config import settings
        return settings.N8N_WEBHOOK_URL or ""

    def propose(self, context: ActionContext) -> list[ProposedAction]:
        if self.name not in (getattr(context.site, "actions_enabled", None) or []):
            return []
        webhook_url = self._webhook_url()
        if not webhook_url:
            return []
        return [
            ProposedAction(
                type=self.name,
                risk_score=self.risk_score,
                payload={
                    "url": webhook_url,
                    "site_id": getattr(context.site, "id", None),
                    "title": context.report.title,
                    "summary": context.report.summary,
                    "change_score": self._change_score(context),
                    "severity": self._severity(context),
                },
                description="Send change payload to n8n",
            )
        ]

    @staticmethod
    def _change_score(context: ActionContext) -> float:
        if context.change is None:
            return 0.0
        return float(getattr(context.change, "change_score", 0.0) or 0.0)

    @staticmethod
    def _severity(context: ActionContext) -> str:
        if context.change is None:
            return "low"
        return getattr(context.change, "severity", "low") or "low"

    def execute(self, proposed: ProposedAction) -> ActionResult:
        try:
            payload = proposed.payload
            body = {
                "event": "monitor_change",
                "site_id": payload.get("site_id"),
                "title": payload.get("title"),
                "summary": payload.get("summary"),
                "change_score": float(payload.get("change_score", 0.0) or 0.0),
                "severity": payload.get("severity", "low"),
            }
            url = payload.get("url", "")
            if not url:
                return ActionResult(
                    success=False,
                    type=self.name,
                    message="n8n webhook url not configured",
                )
            response = safe_request("POST", url, json=body, timeout=(3, 10))
            if response.status_code >= 400:
                retryable, outcome_unknown, category = classify_http_status(
                    response.status_code
                )
                return ActionResult(
                    success=False,
                    type=self.name,
                    message=f"n8n returned HTTP {response.status_code}",
                    retryable=retryable,
                    outcome_unknown=outcome_unknown,
                    error_category=category,
                    error_code=f"http_{response.status_code}",
                    retry_after_seconds=retry_after_seconds(
                        response.headers.get("Retry-After")
                    ),
                )
            return ActionResult(
                success=True,
                type=self.name,
                message="n8n webhook called",
            )
        except OutboundRequestError as exc:
            logger.warning("n8n destination rejected (%s)", exc.code)
            retryable, outcome_unknown, category = classify_outbound_error(exc.code)
            return ActionResult(
                success=False,
                type=self.name,
                message=f"n8n request rejected ({exc.code})",
                retryable=retryable,
                outcome_unknown=outcome_unknown,
                error_category=category,
                error_code=exc.code,
            )
        except Exception:
            logger.warning("n8n webhook call failed")
            return ActionResult(
                success=False,
                type=self.name,
                message="n8n webhook call failed",
                outcome_unknown=True,
                error_category="handler_exception",
                error_code="handler_exception",
            )
