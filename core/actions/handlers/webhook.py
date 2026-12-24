import base64
import hashlib
import hmac
import json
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
from core.security.site_encryption import resolve_token
from db.models import UserIntegration

logger = logging.getLogger(__name__)

SUPPORTED_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})
MAX_RESPONSE_PREVIEW_CHARS = 4096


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

    def _resolve_webhook_target(
        self, payload: dict[str, Any], context: Optional[dict]
    ) -> tuple[str, str, str, Optional[ActionResult]]:
        integration_id = payload.get("integration_id")
        if integration_id is None:
            url = str(payload.get("url") or "").strip()
            if not url:
                return "", "hmac_sha256", "", ActionResult(
                    success=False,
                    type=self.name,
                    message="webhook url not configured",
                )
            secret = resolve_token(payload.get("site_id"), payload.get("secret", ""))
            auth_type = str(payload.get("auth_type") or "hmac_sha256")
            return url, auth_type, secret, None

        ctx = context or {}
        db = ctx.get("db")
        authorized_user_id = ctx.get("authorized_user_id")
        if db is None or authorized_user_id is None:
            return "", "none", "", ActionResult(
                success=False,
                type=self.name,
                message="Missing trusted execution context (db or authorized_user_id)",
            )
        if not isinstance(integration_id, int) or integration_id <= 0:
            return "", "none", "", ActionResult(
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
            return "", "none", "", ActionResult(
                success=False, type=self.name, message="Webhook integration not found"
            )
        if integration.provider != "webhook":
            return "", "none", "", ActionResult(
                success=False,
                type=self.name,
                message="Integration provider mismatch for webhook",
            )

        try:
            creds = CredentialResolver.resolve_for_user(
                db, integration_id, authorized_user_id
            )
        except (IntegrationNotFoundError, IntegrationInactiveError) as exc:
            return "", "none", "", ActionResult(
                success=False, type=self.name, message=str(exc)
            )

        meta = integration.metadata_json or {}
        url = str(payload.get("url") or meta.get("endpoint_url") or "").strip()
        if not url:
            return "", "none", "", ActionResult(
                success=False,
                type=self.name,
                message="Webhook endpoint URL not configured on integration",
            )
        auth_type = str(meta.get("webhook_auth_type") or "none")
        secret = str(creds.get("webhook_secret") or creds.get("api_key") or "")
        return url, auth_type, secret, None

    def execute(
        self, proposed: ProposedAction, context: Optional[dict] = None
    ) -> ActionResult:
        try:
            payload = proposed.payload or {}
            method = str(payload.get("method") or "POST").strip().upper()
            if method not in SUPPORTED_METHODS:
                return ActionResult(
                    success=False,
                    type=self.name,
                    message=f"Unsupported HTTP method: {method}",
                )

            url, auth_type, secret, err = self._resolve_webhook_target(payload, context)
            if err is not None:
                return err

            headers: dict[str, str] = {}
            raw_headers = payload.get("headers")
            if isinstance(raw_headers, dict):
                for k, v in raw_headers.items():
                    ks = str(k).strip()
                    if ks:
                        headers[ks] = str(v)

            query_params: Optional[dict[str, str]] = None
            raw_params = payload.get("query_params")
            if isinstance(raw_params, dict) and raw_params:
                query_params = {
                    str(k).strip(): str(v)
                    for k, v in raw_params.items()
                    if str(k).strip()
                }

            data: Optional[str] = None
            if method != "GET":
                custom_body = payload.get("body")
                if custom_body is not None:
                    data = (
                        custom_body
                        if isinstance(custom_body, str)
                        else json.dumps(custom_body, default=str)
                    )
                else:
                    default_body = {
                        "event": "monitor_change",
                        "site_id": payload.get("site_id"),
                        "title": payload.get("title"),
                        "summary": payload.get("summary"),
                    }
                    data = json.dumps(default_body, default=str)
                headers.setdefault("Content-Type", "application/json")
                if proposed.idempotency_key:
                    headers.setdefault("Idempotency-Key", proposed.idempotency_key)

            if secret:
                if auth_type == "bearer":
                    headers["Authorization"] = f"Bearer {secret}"
                elif auth_type == "basic":
                    token_b64 = base64.b64encode(secret.encode("utf-8")).decode("ascii")
                    headers["Authorization"] = f"Basic {token_b64}"
                elif auth_type == "api_key_header":
                    headers["X-API-Key"] = secret
                elif auth_type == "hmac_sha256":
                    signing_bytes = (data or "").encode("utf-8")
                    signature = hmac.new(
                        secret.encode("utf-8"), signing_bytes, hashlib.sha256
                    ).hexdigest()
                    headers["X-Signature"] = f"sha256={signature}"

            req_kwargs: dict[str, Any] = {
                "headers": headers,
                "timeout": (3, 10),
            }
            if data is not None:
                req_kwargs["data"] = data
            if query_params is not None:
                req_kwargs["params"] = query_params

            response = safe_request(method, url, **req_kwargs)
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

            preview = (getattr(response, "text", None) or "")[:MAX_RESPONSE_PREVIEW_CHARS]
            return ActionResult(
                success=True,
                type=self.name,
                message="Webhook delivered",
                output={
                    "status_code": response.status_code,
                    "response_preview": preview,
                },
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
