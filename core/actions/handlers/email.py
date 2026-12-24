import base64
from datetime import datetime
from email.message import EmailMessage
from typing import Optional

import httpx

from core.actions.base import ActionContext, ActionHandler, ActionResult, ProposedAction
from core.actions.retry_policy import classify_http_status, retry_after_seconds
from core.integrations.credential_resolver import (
    CredentialResolver,
    IntegrationInactiveError,
    IntegrationNotFoundError,
)
from core.integrations.token_refresh import TokenRefreshError
from db.models import UserIntegration
from src.modules.gmail_notifier import ChangeNotification, GmailNotifier

GMAIL_SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"


def _normalize_recipients(value: object) -> str:
    if isinstance(value, list):
        return ", ".join(str(v).strip() for v in value if str(v).strip())
    if value is None:
        return ""
    return str(value).strip()


class EmailActionHandler(ActionHandler):
    name = "email"
    risk_score = 0.1

    def __init__(self, client: Optional[httpx.Client] = None) -> None:
        self._client = client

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

    def _execute_gmail_oauth(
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
                success=False,
                type=self.name,
                message="Valid integration_id is required for Gmail",
            )

        to_addr = _normalize_recipients(
            payload.get("to") or payload.get("recipient") or payload.get("recipient_email")
        )
        cc_addr = _normalize_recipients(payload.get("cc"))
        bcc_addr = _normalize_recipients(payload.get("bcc"))
        subject = str(payload.get("subject") or "").strip()
        body = str(payload.get("body") or "")

        if not to_addr:
            return ActionResult(
                success=False, type=self.name, message="Email recipient ('to') is required"
            )
        if not subject:
            return ActionResult(
                success=False, type=self.name, message="Email subject is required"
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
                success=False, type=self.name, message="Gmail integration not found"
            )
        if integration.provider not in ("gmail", "email"):
            return ActionResult(
                success=False,
                type=self.name,
                message="Integration provider mismatch for email",
            )

        try:
            creds = CredentialResolver.resolve_for_user(
                db, integration_id, authorized_user_id
            )
        except (IntegrationNotFoundError, IntegrationInactiveError) as exc:
            return ActionResult(success=False, type=self.name, message=str(exc))
        except TokenRefreshError as exc:
            return ActionResult(
                success=False,
                type=self.name,
                message=f"Gmail credential refresh failed: {exc}",
                error_category="auth_failed",
                error_code="token_refresh_failed",
            )

        msg = EmailMessage()
        msg["To"] = to_addr
        if cc_addr:
            msg["Cc"] = cc_addr
        if bcc_addr:
            msg["Bcc"] = bcc_addr
        msg["Subject"] = subject
        msg.set_content(body)

        raw_message = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
        headers = {
            "Authorization": f"Bearer {creds['access_token']}",
            "Content-Type": "application/json",
        }
        try:
            if self._client is not None:
                resp = self._client.post(
                    GMAIL_SEND_URL, headers=headers, json={"raw": raw_message}
                )
            else:
                with httpx.Client(timeout=15.0) as client:
                    resp = client.post(
                        GMAIL_SEND_URL, headers=headers, json={"raw": raw_message}
                    )
        except httpx.TimeoutException:
            return ActionResult(
                success=False,
                type=self.name,
                message="Gmail API request timed out",
                retryable=True,
                outcome_unknown=True,
                error_category="timeout",
                error_code="timeout",
            )
        except httpx.HTTPError:
            return ActionResult(
                success=False,
                type=self.name,
                message="Gmail API request failed",
                retryable=True,
                outcome_unknown=True,
                error_category="network_error",
                error_code="network_error",
            )

        if resp.status_code >= 400:
            retryable, outcome_unknown, category = classify_http_status(resp.status_code)
            return ActionResult(
                success=False,
                type=self.name,
                message=f"Gmail returned HTTP {resp.status_code}",
                retryable=retryable,
                outcome_unknown=outcome_unknown,
                error_category=category,
                error_code=f"http_{resp.status_code}",
                retry_after_seconds=retry_after_seconds(resp.headers.get("Retry-After")),
            )

        data = resp.json() if resp.content else {}
        return ActionResult(
            success=True,
            type=self.name,
            message=f"Email sent to {to_addr}",
            output={
                "message_id": data.get("id"),
                "thread_id": data.get("threadId"),
                "to": to_addr,
            },
        )

    def execute(
        self, proposed: ProposedAction, context: Optional[dict] = None
    ) -> ActionResult:
        payload = proposed.payload or {}
        if payload.get("integration_id") is not None:
            return self._execute_gmail_oauth(payload, context)

        try:
            notification = ChangeNotification(
                url=payload.get("url", ""),
                instruction=payload.get("instruction")
                or payload.get("subject")
                or "Monitor Agent alert",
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
                metric_label=(payload.get("change_metric") or {}).get(
                    "label", "Content change"
                ),
            )
            notifier = GmailNotifier(
                recipient_email=payload.get("recipient_email") or None
            )
            ok = notifier.send_notification(notification)
            return ActionResult(
                success=ok,
                type=self.name,
                message="Email sent" if ok else "Email failed",
                outcome_unknown=(
                    not ok and getattr(notifier, "last_outcome_unknown", False) is True
                ),
                error_category=(
                    (
                        "transport_unknown"
                        if getattr(notifier, "last_outcome_unknown", False) is True
                        else "provider_rejected"
                    )
                    if not ok
                    else None
                ),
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
