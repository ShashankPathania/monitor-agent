import hashlib
import hmac
import json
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


class WebhookActionHandler(ActionHandler):
    name = "webhook"
    risk_score = 0.2

    def _config(self, context: ActionContext) -> dict:
        return (getattr(context.site, "integration_config", None) or {}).get("webhook", {})

    def propose(self, context: ActionContext) -> list[ProposedAction]:
        if self.name not in (getattr(context.site, "actions_enabled", None) or []):
            return []
        cfg = self._config(context)
        url = cfg.get("url", "")
        if not url:
            return []
        return [
            ProposedAction(
                type=self.name,
                risk_score=self.risk_score,
                payload={
                    "url": url,
                    "secret": cfg.get("secret", "") or "",
                    "site_id": getattr(context.site, "id", None),
                    "title": context.report.title,
                    "summary": context.report.summary,
                },
                description="POST to webhook",
            )
        ]

    def execute(self, proposed: ProposedAction) -> ActionResult:
        try:
            payload = proposed.payload
            url = payload.get("url", "")
            if not url:
                return ActionResult(
                    success=False,
                    type=self.name,
                    message="webhook url not configured",
                )
            body = {
                "event": "monitor_change",
                "site_id": payload.get("site_id"),
                "title": payload.get("title"),
                "summary": payload.get("summary"),
            }
            data = json.dumps(body, default=str)
            headers = {"Content-Type": "application/json"}
            secret = resolve_token(payload.get("site_id"), payload.get("secret", ""))
            if secret:
                signature = hmac.new(
                    secret.encode("utf-8"), data.encode("utf-8"), hashlib.sha256
                ).hexdigest()
                headers["X-Signature"] = f"sha256={signature}"
            response = safe_request("POST", url, data=data, headers=headers, timeout=(3, 10))
            if response.status_code >= 400:
                retryable, outcome_unknown, category = classify_http_status(
                    response.status_code
                )
                return ActionResult(
                    success=False,
                    type=self.name,
                    message=f"Webhook returned HTTP {response.status_code}",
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
                message="Webhook delivered",
            )
        except OutboundRequestError as exc:
            logger.warning("Webhook destination rejected (%s)", exc.code)
            retryable, outcome_unknown, category = classify_outbound_error(exc.code)
            return ActionResult(
                success=False,
                type=self.name,
                message=f"Webhook delivery rejected ({exc.code})",
                retryable=retryable,
                outcome_unknown=outcome_unknown,
                error_category=category,
                error_code=exc.code,
            )
        except Exception:
            logger.warning("Webhook delivery failed")
            return ActionResult(
                success=False,
                type=self.name,
                message="Webhook delivery failed",
                outcome_unknown=True,
                error_category="handler_exception",
                error_code="handler_exception",
            )
