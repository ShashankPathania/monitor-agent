import logging
from typing import Optional

import httpx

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
from core.security.site_encryption import resolve_token
from db.models import UserIntegration

logger = logging.getLogger(__name__)

SLACK_POST_MESSAGE_URL = "https://slack.com/api/chat.postMessage"


class SlackActionHandler(ActionHandler):
    name = "slack"
    risk_score = 0.4

    def __init__(self, client: Optional[httpx.Client] = None) -> None:
        self._client = client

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

    def _format_message(self, payload: dict) -> str:
        text = str(payload.get("text") or payload.get("message") or "")
        change_score = float(payload.get("change_score", 0.0) or 0.0)
        severity = payload.get("severity", "")
        url = payload.get("url", "")
        message = text
        if change_score:
            sev_part = f" (*{severity}*)" if severity else ""
            message += f"\n*Change score:* {change_score:.2f}%{sev_part}"
        if url:
            message += f"\n*Site:* {url}"
        return message

    def _execute_user_integration(
        self, payload: dict, context: Optional[dict]
    ) -> ActionResult:
        ctx = context or {}
        db = ctx.get("db")
        authorized_user_id = ctx.get("authorized_user_id")
        if db is None or authorized_user_id is None:
            return ActionResult(
                success=False,
                type=self.name,
                message="Missing trusted execution context (db or authorized_user_id)",
            )

        integration_id = payload.get("integration_id")
        if not isinstance(integration_id, int) or integration_id <= 0:
            return ActionResult(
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
            return ActionResult(
                success=False, type=self.name, message="Slack integration not found"
            )
        if integration.provider != "slack":
            return ActionResult(
                success=False,
                type=self.name,
                message="Integration provider mismatch for slack",
            )

        try:
            creds = CredentialResolver.resolve_for_user(
                db, integration_id, authorized_user_id
            )
        except (IntegrationNotFoundError, IntegrationInactiveError) as exc:
            return ActionResult(success=False, type=self.name, message=str(exc))

        message = self._format_message(payload)
        if not message.strip():
            return ActionResult(
                success=False, type=self.name, message="Slack message text is required"
            )

        bot_token = creds.get("api_key")
        webhook_url = creds.get("webhook_url")

        if bot_token:
            channel = str(payload.get("channel") or "").strip()
            if not channel:
                return ActionResult(
                    success=False,
                    type=self.name,
                    message="Slack channel is required for bot token connections",
                )
            headers = {
                "Authorization": f"Bearer {bot_token}",
                "Content-Type": "application/json",
            }
            body = {"channel": channel, "text": message}
            try:
                if self._client is not None:
                    resp = self._client.post(
                        SLACK_POST_MESSAGE_URL, headers=headers, json=body
                    )
                else:
                    with httpx.Client(timeout=10.0) as client:
                        resp = client.post(
                            SLACK_POST_MESSAGE_URL, headers=headers, json=body
                        )
            except httpx.TimeoutException:
                return ActionResult(
                    success=False,
                    type=self.name,
                    message="Slack API request timed out",
                    retryable=True,
                    outcome_unknown=True,
                    error_category="timeout",
                    error_code="timeout",
                )
            except httpx.HTTPError:
                return ActionResult(
                    success=False,
                    type=self.name,
                    message="Slack API request failed",
                    retryable=True,
                    outcome_unknown=True,
                    error_category="network_error",
                    error_code="network_error",
                )

            if resp.status_code >= 400:
                retryable, outcome_unknown, category = classify_http_status(
                    resp.status_code
                )
                return ActionResult(
                    success=False,
                    type=self.name,
                    message=f"Slack returned HTTP {resp.status_code}",
                    retryable=retryable,
                    outcome_unknown=outcome_unknown,
                    error_category=category,
                    error_code=f"http_{resp.status_code}",
                    retry_after_seconds=retry_after_seconds(
                        resp.headers.get("Retry-After")
                    ),
                )
            data = resp.json() if resp.content else {}
            if not data.get("ok"):
                return ActionResult(
                    success=False,
                    type=self.name,
                    message=f"Slack error: {data.get('error', 'unknown_error')}",
                    error_category="provider_rejected",
                    error_code=str(data.get("error", "slack_error")),
                )
            return ActionResult(
                success=True,
                type=self.name,
                message="Slack message posted",
                output={"channel": data.get("channel", channel), "ts": data.get("ts")},
            )

        if webhook_url:
            try:
                response = safe_request(
                    "POST", webhook_url, json={"text": message}, timeout=(3, 10)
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

        return ActionResult(
            success=False,
            type=self.name,
            message="Slack integration has no token or webhook configured",
        )

    def execute(
        self, proposed: ProposedAction, context: Optional[dict] = None
    ) -> ActionResult:
        payload = proposed.payload or {}
        if payload.get("integration_id") is not None:
            return self._execute_user_integration(payload, context)

        try:
            webhook = resolve_token(payload.get("site_id"), payload.get("webhook", ""))
            message = self._format_message(payload)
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
            logger.warning("Slack notification failed")
            return ActionResult(
                success=False,
                type=self.name,
                message="Slack notification failed",
                outcome_unknown=True,
                error_category="handler_exception",
                error_code="handler_exception",
            )
