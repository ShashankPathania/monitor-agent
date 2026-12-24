import logging
from typing import Any, Optional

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

NOTION_API_URL = "https://api.notion.com/v1/pages"
SUPPORTED_OPERATIONS = ("create_page", "update_page")


def _normalize_notion_properties(
    raw_properties: Any, title: Optional[str] = None
) -> dict[str, Any]:
    props: dict[str, Any] = {}
    if isinstance(raw_properties, dict):
        for key, val in raw_properties.items():
            k = str(key).strip()
            if not k:
                continue
            if isinstance(val, dict):
                props[k] = val
            elif isinstance(val, (int, float)) and not isinstance(val, bool):
                props[k] = {"number": val}
            elif isinstance(val, bool):
                props[k] = {"checkbox": val}
            else:
                props[k] = {
                    "rich_text": [{"text": {"content": str(val or "")[:2000]}}]
                }
    if title is not None and "title" not in props and "Name" not in props:
        props["title"] = {"title": [{"text": {"content": str(title)[:2000]}}]}
    return props


class NotionActionHandler(ActionHandler):
    name = "notion"
    risk_score = 0.3

    def __init__(self, client: Optional[httpx.Client] = None) -> None:
        self._client = client

    def _database_id(self, context: ActionContext) -> str:
        cfg = (getattr(context.site, "integration_config", None) or {}).get("notion", {})
        return cfg.get("database_id", "") or ""

    def propose(self, context: ActionContext) -> list[ProposedAction]:
        if self.name not in (getattr(context.site, "actions_enabled", None) or []):
            return []
        if not getattr(context.site, "notion_token", None):
            return []
        database_id = self._database_id(context)
        if not database_id:
            return []
        return [
            ProposedAction(
                type=self.name,
                risk_score=self.risk_score,
                payload={
                    "token": context.site.notion_token,
                    "site_id": getattr(context.site, "id", None),
                    "database_id": database_id,
                    "title": context.report.title,
                },
                description="Create Notion page",
            )
        ]

    def _resolve_notion_token(
        self, payload: dict[str, Any], context: Optional[dict]
    ) -> tuple[Optional[str], Optional[ActionResult]]:
        integration_id = payload.get("integration_id")
        if integration_id is not None:
            ctx = context or {}
            db = ctx.get("db")
            authorized_user_id = ctx.get("authorized_user_id")
            if db is None or authorized_user_id is None:
                return None, ActionResult(
                    success=False,
                    type=self.name,
                    message="Missing trusted execution context (db or authorized_user_id)",
                )
            if not isinstance(integration_id, int) or integration_id <= 0:
                return None, ActionResult(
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
                return None, ActionResult(
                    success=False, type=self.name, message="Notion integration not found"
                )
            if integration.provider != "notion":
                return None, ActionResult(
                    success=False,
                    type=self.name,
                    message="Integration provider mismatch for notion",
                )
            try:
                creds = CredentialResolver.resolve_for_user(
                    db, integration_id, authorized_user_id
                )
            except (IntegrationNotFoundError, IntegrationInactiveError) as exc:
                return None, ActionResult(success=False, type=self.name, message=str(exc))
            token = str(creds.get("api_key") or "").strip()
            if not token:
                return None, ActionResult(
                    success=False, type=self.name, message="Notion integration token missing"
                )
            return token, None

        token = resolve_token(payload.get("site_id"), payload.get("token", ""))
        if not token:
            return None, ActionResult(
                success=False, type=self.name, message="Notion token not configured"
            )
        return token, None

    def execute(
        self, proposed: ProposedAction, context: Optional[dict] = None
    ) -> ActionResult:
        try:
            payload = proposed.payload or {}
            operation = str(payload.get("operation") or "create_page").strip()
            if operation not in SUPPORTED_OPERATIONS:
                return ActionResult(
                    success=False,
                    type=self.name,
                    message=f"Unsupported Notion operation: {operation}",
                )

            token, err = self._resolve_notion_token(payload, context)
            if err is not None:
                return err

            headers = {
                "Authorization": f"Bearer {token}",
                "Notion-Version": "2022-06-28",
                "Content-Type": "application/json",
            }

            if operation == "update_page":
                page_id = str(payload.get("page_id") or "").strip()
                if not page_id:
                    return ActionResult(
                        success=False,
                        type=self.name,
                        message="page_id is required for update_page",
                    )
                title_val = payload.get("title")
                props = _normalize_notion_properties(
                    payload.get("properties"),
                    title=str(title_val) if title_val else None,
                )
                body: dict[str, Any] = {"properties": props}
                if "archived" in payload:
                    body["archived"] = bool(payload["archived"])
                url = f"{NOTION_API_URL}/{page_id}"
                method = "PATCH"
            else:
                database_id = str(payload.get("database_id") or "").strip()
                parent_page_id = str(payload.get("parent_page_id") or "").strip()
                if not database_id and not parent_page_id:
                    return ActionResult(
                        success=False,
                        type=self.name,
                        message="database_id or parent_page_id is required",
                    )
                parent = (
                    {"database_id": database_id}
                    if database_id
                    else {"page_id": parent_page_id}
                )
                title_val = payload.get("title", "Monitor Agent alert")
                props = _normalize_notion_properties(
                    payload.get("properties"), title=str(title_val)
                )
                body = {"parent": parent, "properties": props}
                content_text = str(payload.get("content") or "").strip()
                if content_text:
                    body["children"] = [
                        {
                            "object": "block",
                            "type": "paragraph",
                            "paragraph": {
                                "rich_text": [
                                    {"type": "text", "text": {"content": content_text[:2000]}}
                                ]
                            },
                        }
                    ]
                url = NOTION_API_URL
                method = "POST"

            if self._client is not None:
                response = self._client.request(method, url, headers=headers, json=body)
            else:
                response = safe_request(
                    method, url, headers=headers, json=body, timeout=(3, 10)
                )

            if response.status_code >= 400:
                retryable, outcome_unknown, category = classify_http_status(
                    response.status_code
                )
                return ActionResult(
                    success=False,
                    type=self.name,
                    message=f"Notion returned HTTP {response.status_code}",
                    retryable=retryable,
                    outcome_unknown=outcome_unknown,
                    error_category=category,
                    error_code=f"http_{response.status_code}",
                    retry_after_seconds=retry_after_seconds(
                        response.headers.get("Retry-After")
                    ),
                )
            data = response.json() if response.content else {}
            external_id = data.get("id")
            return ActionResult(
                success=True,
                type=self.name,
                message=(
                    "Notion page updated"
                    if operation == "update_page"
                    else "Notion page created"
                ),
                output={"external_id": external_id, "url": data.get("url")},
            )
        except OutboundRequestError as exc:
            logger.warning("Notion destination rejected (%s)", exc.code)
            retryable, outcome_unknown, category = classify_outbound_error(exc.code)
            return ActionResult(
                success=False,
                type=self.name,
                message=f"Notion request rejected ({exc.code})",
                retryable=retryable,
                outcome_unknown=outcome_unknown,
                error_category=category,
                error_code=exc.code,
            )
        except Exception:
            logger.warning("Notion page operation failed")
            return ActionResult(
                success=False,
                type=self.name,
                message="Notion page operation failed",
                outcome_unknown=True,
                error_category="handler_exception",
                error_code="handler_exception",
            )
