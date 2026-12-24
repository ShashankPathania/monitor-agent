import logging
import re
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

_GITHUB_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
SUPPORTED_OPERATIONS = ("create_issue", "add_comment")


class GitHubActionHandler(ActionHandler):
    name = "github"
    risk_score = 0.5

    def __init__(self, client: Optional[httpx.Client] = None) -> None:
        self._client = client

    def _repo(self, context: ActionContext) -> str:
        cfg = (getattr(context.site, "integration_config", None) or {}).get("github", {})
        return cfg.get("repo", "") or ""

    def propose(self, context: ActionContext) -> list[ProposedAction]:
        if self.name not in (getattr(context.site, "actions_enabled", None) or []):
            return []
        if not getattr(context.site, "github_token", None):
            return []
        repo = self._repo(context)
        if not repo:
            return []
        return [
            ProposedAction(
                type=self.name,
                risk_score=self.risk_score,
                payload={
                    "token": context.site.github_token,
                    "site_id": getattr(context.site, "id", None),
                    "repo": repo,
                    "title": context.report.title,
                    "body": context.report.summary,
                },
                description="Create GitHub issue",
            )
        ]

    def _resolve_github_token(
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
                    success=False, type=self.name, message="GitHub integration not found"
                )
            if integration.provider != "github":
                return None, ActionResult(
                    success=False,
                    type=self.name,
                    message="Integration provider mismatch for github",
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
                    success=False, type=self.name, message="GitHub integration token missing"
                )
            return token, None

        token = resolve_token(payload.get("site_id"), payload.get("token", ""))
        if not token:
            return None, ActionResult(
                success=False, type=self.name, message="GitHub token not configured"
            )
        return token, None

    def execute(
        self, proposed: ProposedAction, context: Optional[dict] = None
    ) -> ActionResult:
        try:
            payload = proposed.payload or {}
            operation = str(payload.get("operation") or "create_issue").strip()
            if operation not in SUPPORTED_OPERATIONS:
                return ActionResult(
                    success=False,
                    type=self.name,
                    message=f"Unsupported GitHub operation: {operation}",
                )

            repo = str(payload.get("repo") or "").strip()
            if not repo or not _GITHUB_REPO_RE.match(repo):
                return ActionResult(
                    success=False,
                    type=self.name,
                    message="GitHub repo not configured (expected 'owner/repo')",
                )

            token, err = self._resolve_github_token(payload, context)
            if err is not None:
                return err

            headers = {
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "Content-Type": "application/json",
            }

            if operation == "add_comment":
                raw_issue = str(payload.get("issue_number") or "").strip()
                if not raw_issue.isdigit() or int(raw_issue) <= 0:
                    return ActionResult(
                        success=False,
                        type=self.name,
                        message="Valid issue_number is required for add_comment",
                    )
                comment_body = str(payload.get("body") or "").strip()
                if not comment_body:
                    return ActionResult(
                        success=False,
                        type=self.name,
                        message="Comment body is required for add_comment",
                    )
                url = f"https://api.github.com/repos/{repo}/issues/{int(raw_issue)}/comments"
                body: dict[str, Any] = {"body": comment_body}
            else:
                url = f"https://api.github.com/repos/{repo}/issues"
                body = {
                    "title": str(payload.get("title") or "Monitor Agent alert"),
                    "body": str(payload.get("body") or ""),
                }
                labels = payload.get("labels")
                if isinstance(labels, list):
                    clean_labels = [str(lb).strip() for lb in labels if str(lb).strip()]
                    if clean_labels:
                        body["labels"] = clean_labels

            if self._client is not None:
                response = self._client.post(url, headers=headers, json=body)
            else:
                response = safe_request(
                    "POST", url, headers=headers, json=body, timeout=(3, 10)
                )

            if response.status_code >= 400:
                retryable, outcome_unknown, category = classify_http_status(
                    response.status_code
                )
                return ActionResult(
                    success=False,
                    type=self.name,
                    message=f"GitHub returned HTTP {response.status_code}",
                    retryable=retryable,
                    outcome_unknown=outcome_unknown,
                    error_category=category,
                    error_code=f"http_{response.status_code}",
                    retry_after_seconds=retry_after_seconds(
                        response.headers.get("Retry-After")
                    ),
                )
            data = response.json() if response.content else {}
            external_id = str(
                data.get("id" if operation == "add_comment" else "number", "")
            )
            return ActionResult(
                success=True,
                type=self.name,
                message=(
                    "GitHub comment added"
                    if operation == "add_comment"
                    else "GitHub issue created"
                ),
                output={
                    "external_id": external_id,
                    "html_url": data.get("html_url"),
                },
            )
        except OutboundRequestError as exc:
            logger.warning("GitHub destination rejected (%s)", exc.code)
            retryable, outcome_unknown, category = classify_outbound_error(exc.code)
            return ActionResult(
                success=False,
                type=self.name,
                message=f"GitHub request rejected ({exc.code})",
                retryable=retryable,
                outcome_unknown=outcome_unknown,
                error_category=category,
                error_code=exc.code,
            )
        except Exception:
            logger.warning("GitHub operation failed")
            return ActionResult(
                success=False,
                type=self.name,
                message="GitHub operation failed",
                outcome_unknown=True,
                error_category="handler_exception",
                error_code="handler_exception",
            )
