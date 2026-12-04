import logging

from core.actions.base import ActionHandler, ActionContext, ProposedAction, ActionResult
from core.actions.retry_policy import (
    classify_http_status,
    classify_outbound_error,
    retry_after_seconds,
)
from core.security.outbound import OutboundRequestError, safe_request
from core.security.site_encryption import resolve_token

logger = logging.getLogger(__name__)


class SlackActionHandler(ActionHandler):
    name = "slack"
    risk_score = 0.4

    def propose(self, context: ActionContext) -> list[ProposedAction]:
        if self.name not in (getattr(context.site, "actions_enabled", None) or []):
            return []
        webhook = getattr(context.site, "slack_webhook", None)
        if not webhook:
            return []
        return [
            ProposedAction(
                type=self.name,
                risk_score=self.risk_score,
                payload={
                    "webhook": webhook,
                    "text": context.report.summary or context.report.title,
                    "url": getattr(context.site, "url", None) or "",
                    "change_score": self._change_score(context),
                    "severity": self._severity(context),
                    "site_id": getattr(context.site, "id", None),
                },
                description="Post to Slack",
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
        payload = proposed.payload
        try:
            webhook = resolve_token(payload.get("site_id"), payload.get("webhook", ""))
            text = payload.get("text", "")
            change_score = float(payload.get("change_score", 0.0) or 0.0)
            severity = payload.get("severity", "low")
            url = payload.get("url", "")
            message = text
            if change_score:
                message += f"\n*Change score:* {change_score:.2f}% (*{severity}*)"
            if url:
                message += f"\n*Site:* {url}"
            response = safe_request(
                "POST",
                webhook,
                json={"text": message},
                timeout=(3, 10),
            )
            if response.status_code >= 400:
                retryable, outcome_unknown, category = classify_http_status(
                    response.status_code
                )
                return ActionResult(
                    success=False,
                    type=self.name,
                    message=f"Slack returned HTTP {response.status_code}",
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
                message="Slack message posted",
            )
        except OutboundRequestError as exc:
            logger.warning("Slack destination rejected (%s)", exc.code)
            retryable, outcome_unknown, category = classify_outbound_error(exc.code)
            return ActionResult(
                success=False,
                type=self.name,
                message=f"Slack request rejected ({exc.code})",
                retryable=retryable,
                outcome_unknown=outcome_unknown,
                error_category=category,
                error_code=exc.code,
            )
        except Exception:
            logger.warning("Slack post failed")
            return ActionResult(
                success=False,
                type=self.name,
                message="Slack post failed",
                outcome_unknown=True,
                error_category="handler_exception",
                error_code="handler_exception",
            )
