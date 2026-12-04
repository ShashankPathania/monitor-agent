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


NOTION_API_URL = "https://api.notion.com/v1/pages"


class NotionActionHandler(ActionHandler):
    name = "notion"
    risk_score = 0.3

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

    def execute(self, proposed: ProposedAction) -> ActionResult:
        try:
            payload = proposed.payload
            token = resolve_token(payload.get("site_id"), payload.get("token", ""))
            headers = {
                "Authorization": f"Bearer {token}",
                "Notion-Version": "2022-06-28",
                "Content-Type": "application/json",
            }
            body = {
                "parent": {"database_id": payload.get("database_id", "")},
                "properties": {
                    "title": {
                        "title": [
                            {"text": {"content": payload.get("title", "Monitor Agent alert")}}
                        ]
                    }
                },
            }
            response = safe_request(
                "POST", NOTION_API_URL, headers=headers, json=body, timeout=(3, 10)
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
            external_id = response.json().get("id")
            return ActionResult(
                success=True,
                type=self.name,
                message="Notion page created",
                output={"external_id": external_id},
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
            logger.warning("Notion page creation failed")
            return ActionResult(
                success=False,
                type=self.name,
                message="Notion page creation failed",
                outcome_unknown=True,
                error_category="handler_exception",
                error_code="handler_exception",
            )
