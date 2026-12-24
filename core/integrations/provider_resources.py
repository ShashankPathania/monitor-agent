"""Connection verification and resource discovery for Slack, Notion, GitHub, n8n, and Webhooks."""

import re
from typing import Any, Optional

import httpx

from core.security.outbound import OutboundRequestError, validate_public_url

_GITHUB_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


class ProviderResourceError(Exception):
    """Raised when a provider connection test or resource lookup fails."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _extract_notion_title(obj: dict[str, Any]) -> str:
    title_arr = obj.get("title")
    if isinstance(title_arr, list) and title_arr:
        text = "".join(
            t.get("plain_text", "") for t in title_arr if isinstance(t, dict)
        ).strip()
        if text:
            return text
    props = obj.get("properties")
    if isinstance(props, dict):
        for prop in props.values():
            if isinstance(prop, dict) and prop.get("type") == "title":
                items = prop.get("title") or []
                text = "".join(
                    t.get("plain_text", "") for t in items if isinstance(t, dict)
                ).strip()
                if text:
                    return text
    return str(obj.get("id", "Untitled"))


def test_provider_connection(
    provider: str,
    credentials: dict[str, Any],
    metadata: Optional[dict[str, Any]] = None,
    *,
    display_name: str = "",
    client: Optional[httpx.Client] = None,
) -> str:
    """Verify credentials for non-Google-Sheets providers and return display identity."""
    meta = metadata or {}

    if provider in ("n8n", "webhook"):
        endpoint_url = str(meta.get("endpoint_url") or "").strip()
        if not endpoint_url:
            raise ProviderResourceError(400, f"{provider} endpoint URL is missing")
        try:
            validate_public_url(endpoint_url)
        except OutboundRequestError as exc:
            raise ProviderResourceError(
                400, f"{provider} endpoint URL rejected ({exc.code})"
            ) from exc
        return display_name or endpoint_url

    def _get(url: str, headers: dict[str, str]) -> httpx.Response:
        if client is not None:
            return client.get(url, headers=headers)
        with httpx.Client(timeout=10.0) as c:
            return c.get(url, headers=headers)

    def _post(url: str, headers: dict[str, str], json_body: Optional[dict[str, Any]] = None) -> httpx.Response:
        if client is not None:
            return client.post(url, headers=headers, json=json_body)
        with httpx.Client(timeout=10.0) as c:
            return c.post(url, headers=headers, json=json_body)

    if provider == "slack":
        bot_token = credentials.get("api_key")
        webhook_url = credentials.get("webhook_url")
        if webhook_url and not bot_token:
            try:
                validate_public_url(str(webhook_url))
            except OutboundRequestError as exc:
                raise ProviderResourceError(
                    400, f"Slack webhook URL rejected ({exc.code})"
                ) from exc
            return display_name or "Slack Webhook"
        if not bot_token:
            raise ProviderResourceError(400, "Slack bot token or webhook URL is missing")
        try:
            resp = _post(
                "https://slack.com/api/auth.test",
                {"Authorization": f"Bearer {bot_token}"},
            )
        except httpx.HTTPError as exc:
            raise ProviderResourceError(502, "Failed to contact Slack API") from exc
        if resp.status_code != 200:
            raise ProviderResourceError(502, f"Slack API returned HTTP {resp.status_code}")
        data = resp.json()
        if not data.get("ok"):
            raise ProviderResourceError(
                400, f"Slack authorization failed: {data.get('error', 'unknown_error')}"
            )
        team = data.get("team") or ""
        user = data.get("user") or ""
        return f"{team} (@{user})".strip() if team else (display_name or "Slack")

    if provider == "notion":
        token = credentials.get("api_key")
        if not token:
            raise ProviderResourceError(400, "Notion integration token is missing")
        try:
            resp = _get(
                "https://api.notion.com/v1/users/me",
                {
                    "Authorization": f"Bearer {token}",
                    "Notion-Version": "2022-06-28",
                },
            )
        except httpx.HTTPError as exc:
            raise ProviderResourceError(502, "Failed to contact Notion API") from exc
        if resp.status_code in (401, 403):
            raise ProviderResourceError(401, "Notion token is invalid or revoked")
        if resp.status_code != 200:
            raise ProviderResourceError(502, f"Notion API returned HTTP {resp.status_code}")
        data = resp.json()
        return str(data.get("name") or display_name or "Notion")

    if provider == "github":
        token = credentials.get("api_key")
        if not token:
            raise ProviderResourceError(400, "GitHub token is missing")
        try:
            resp = _get(
                "https://api.github.com/user",
                {
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                },
            )
        except httpx.HTTPError as exc:
            raise ProviderResourceError(502, "Failed to contact GitHub API") from exc
        if resp.status_code in (401, 403):
            raise ProviderResourceError(401, "GitHub token is invalid or lacks permissions")
        if resp.status_code != 200:
            raise ProviderResourceError(502, f"GitHub API returned HTTP {resp.status_code}")
        data = resp.json()
        login = data.get("login")
        return f"@{login}" if login else (display_name or "GitHub")

    raise ProviderResourceError(
        501, f"Connection test is not supported for provider '{provider}'"
    )


def list_provider_resources(
    provider: str,
    credentials: dict[str, Any],
    *,
    resource_type: str,
    parent_id: Optional[str] = None,
    query: Optional[str] = None,
    page_size: int = 50,
    client: Optional[httpx.Client] = None,
) -> dict[str, Any]:
    """List selectable resources (channels, databases, pages, repositories, issues)."""

    def _get(url: str, headers: dict[str, str], params: Optional[dict[str, Any]] = None) -> httpx.Response:
        if client is not None:
            return client.get(url, headers=headers, params=params)
        with httpx.Client(timeout=10.0) as c:
            return c.get(url, headers=headers, params=params)

    def _post(url: str, headers: dict[str, str], json_body: dict[str, Any]) -> httpx.Response:
        if client is not None:
            return client.post(url, headers=headers, json=json_body)
        with httpx.Client(timeout=10.0) as c:
            return c.post(url, headers=headers, json=json_body)

    if provider == "slack":
        if resource_type != "channels":
            raise ProviderResourceError(400, f"Unsupported Slack resource_type '{resource_type}'")
        token = credentials.get("api_key")
        if not token:
            raise ProviderResourceError(
                400, "Channel discovery requires a Slack Bot Token (not webhook-only)"
            )
        try:
            resp = _get(
                "https://slack.com/api/conversations.list",
                {"Authorization": f"Bearer {token}"},
                params={
                    "types": "public_channel,private_channel",
                    "exclude_archived": "true",
                    "limit": min(page_size, 100),
                },
            )
        except httpx.HTTPError as exc:
            raise ProviderResourceError(502, "Failed to contact Slack API") from exc
        if resp.status_code != 200:
            raise ProviderResourceError(502, f"Slack API returned HTTP {resp.status_code}")
        data = resp.json()
        if not data.get("ok"):
            raise ProviderResourceError(
                400, f"Slack channel list failed: {data.get('error', 'unknown_error')}"
            )
        channels = data.get("channels") or []
        items = [
            {
                "id": ch["id"],
                "name": f"#{ch['name']}",
                "is_private": bool(ch.get("is_private", False)),
            }
            for ch in channels
            if isinstance(ch, dict) and ch.get("id") and ch.get("name")
        ]
        if query:
            q = query.strip().lower()
            items = [i for i in items if q in i["name"].lower()]
        return {"items": items, "next_page_token": None}

    if provider == "notion":
        if resource_type not in ("databases", "pages"):
            raise ProviderResourceError(400, f"Unsupported Notion resource_type '{resource_type}'")
        token = credentials.get("api_key")
        if not token:
            raise ProviderResourceError(400, "Notion integration token is missing")
        obj_type = "database" if resource_type == "databases" else "page"
        body: dict[str, Any] = {
            "filter": {"property": "object", "value": obj_type},
            "page_size": min(page_size, 100),
        }
        if query and query.strip():
            body["query"] = query.strip()
        try:
            resp = _post(
                "https://api.notion.com/v1/search",
                {
                    "Authorization": f"Bearer {token}",
                    "Notion-Version": "2022-06-28",
                    "Content-Type": "application/json",
                },
                body,
            )
        except httpx.HTTPError as exc:
            raise ProviderResourceError(502, "Failed to contact Notion API") from exc
        if resp.status_code in (401, 403):
            raise ProviderResourceError(401, "Notion token is invalid or revoked")
        if resp.status_code != 200:
            raise ProviderResourceError(502, f"Notion API returned HTTP {resp.status_code}")
        data = resp.json()
        items = [
            {"id": row["id"], "name": _extract_notion_title(row)}
            for row in (data.get("results") or [])
            if isinstance(row, dict) and row.get("id")
        ]
        return {"items": items, "next_page_token": data.get("next_cursor")}

    if provider == "github":
        token = credentials.get("api_key")
        if not token:
            raise ProviderResourceError(400, "GitHub token is missing")
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
        }
        if resource_type == "repositories":
            try:
                resp = _get(
                    "https://api.github.com/user/repos",
                    headers,
                    params={"per_page": min(page_size, 100), "sort": "updated"},
                )
            except httpx.HTTPError as exc:
                raise ProviderResourceError(502, "Failed to contact GitHub API") from exc
            if resp.status_code in (401, 403):
                raise ProviderResourceError(401, "GitHub token is invalid or unauthorized")
            if resp.status_code != 200:
                raise ProviderResourceError(502, f"GitHub API returned HTTP {resp.status_code}")
            items = [
                {
                    "id": repo["full_name"],
                    "name": repo["full_name"],
                    "private": bool(repo.get("private", False)),
                }
                for repo in resp.json()
                if isinstance(repo, dict) and repo.get("full_name")
            ]
            if query:
                q = query.strip().lower()
                items = [i for i in items if q in i["name"].lower()]
            return {"items": items, "next_page_token": None}

        if resource_type == "issues":
            if not parent_id or not _GITHUB_REPO_RE.match(parent_id.strip()):
                raise ProviderResourceError(
                    400, "parent_id must be a valid repository ('owner/repo')"
                )
            repo_name = parent_id.strip()
            try:
                resp = _get(
                    f"https://api.github.com/repos/{repo_name}/issues",
                    headers,
                    params={"state": "open", "per_page": min(page_size, 100)},
                )
            except httpx.HTTPError as exc:
                raise ProviderResourceError(502, "Failed to contact GitHub API") from exc
            if resp.status_code in (401, 403):
                raise ProviderResourceError(401, "GitHub token is invalid or unauthorized")
            if resp.status_code != 200:
                raise ProviderResourceError(502, f"GitHub API returned HTTP {resp.status_code}")
            items = [
                {
                    "id": str(issue["number"]),
                    "name": f"#{issue['number']} {issue.get('title', '')}".strip(),
                    "number": issue["number"],
                }
                for issue in resp.json()
                if isinstance(issue, dict) and "pull_request" not in issue and issue.get("number")
            ]
            return {"items": items, "next_page_token": None}

        raise ProviderResourceError(400, f"Unsupported GitHub resource_type '{resource_type}'")

    raise ProviderResourceError(
        400, f"Resource discovery is not supported for provider '{provider}'"
    )
