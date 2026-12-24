import logging
from typing import Any, Optional

from core.actions.base import ActionContext, ActionHandler, ActionResult, ProposedAction
from core.actions.retry_policy import (
    classify_http_status,
    classify_outbound_error,
    retry_after_seconds,
)
from core.integrations.credential_resolver import (
    CredentialResolver,
    IntegrationInactiveError,
    IntegrationNotFoundError,
)
from core.security.outbound import OutboundRequestError, safe_request
from db.models import UserIntegration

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

    def _resolve_user_n8n(
        self, payload: dict[str, Any], context: Optional[dict]
    ) -> tuple[str, dict[str, str], Optional[ActionResult]]:
        integration_id = payload.get("integration_id")
        if integration_id is None:
            url = str(payload.get("url") or "").strip()
            if not url:
                return "", {}, ActionResult(
                    success=False,
                    type=self.name,
                    message="n8n webhook url not configured",
                )
            return url, {}, None

        ctx = context or {}
        db = ctx.get("db")
        authorized_user_id = ctx.get("authorized_user_id")
        if db is None or authorized_user_id is None:
            return "", {}, ActionResult(
                success=False,
                type=self.name,
                message="Missing trusted execution context (db or authorized_user_id)",
            )
        if not isinstance(integration_id, int) or integration_id <= 0:
            return "", {}, ActionResult(
                success=False, type=self.name, message="Valid integration_id is required"
            )

        integration = (
            db.query(UserIntegration)
            .filter(
                UserIntegration.id == integration_id,
                UserIntegration.user_id == authorized_user_id,
            )
            .first()
        )
        if integration is None:
            return "", {}, ActionResult(
                success=False, type=self.name, message="n8n integration not found"
            )
        if integration.provider != "n8n":
            return "", {}, ActionResult(
                success=False,
                type=self.name,
                message="Integration provider mismatch for n8n",
            )

        try:
            creds = CredentialResolver.resolve_for_user(
                db, integration_id, authorized_user_id
            )
        except (IntegrationNotFoundError, IntegrationInactiveError) as exc:
            return "", {}, ActionResult(success=False, type=self.name, message=str(exc))

        meta = integration.metadata_json or {}
        url = str(payload.get("url") or meta.get("endpoint_url") or "").strip()
        if not url:
            return "", {}, ActionResult(
                success=False,
                type=self.name,
                message="n8n webhook url not configured on integration",
            )
        headers: dict[str, str] = {}
        api_key = str(creds.get("api_key") or "").strip()
        if api_key:
            headers["X-N8N-API-KEY"] = api_key
        return url, headers, None

    def execute(
        self, proposed: ProposedAction, context: Optional[dict] = None
    ) -> ActionResult:
        try:
            payload = proposed.payload or {}
            url, headers, err = self._resolve_user_n8n(payload, context)
            if err is not None:
                return err

            custom_body = payload.get("body")
            if isinstance(custom_body, dict):
                body = custom_body
            else:
                body = {
                    "event": payload.get("event", "monitor_change"),
                    "site_id": payload.get("site_id"),
                    "title": payload.get("title"),
                    "summary": payload.get("summary"),
                    "change_score": float(payload.get("change_score", 0.0) or 0.0),
                    "severity": payload.get("severity", "low"),
                }

            if proposed.idempotency_key:
                headers["Idempotency-Key"] = proposed.idempotency_key

            response = safe_request(
                "POST", url, headers=headers or None, json=body, timeout=(3, 10)
            )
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
                output={"status_code": response.status_code},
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
