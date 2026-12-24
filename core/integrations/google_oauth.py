"""Google OAuth 2.0 helper functions for user-level Google Sheets connections."""

from datetime import datetime, timedelta
from typing import Any, Optional
from urllib.parse import urlencode, urlparse

import httpx

from config import settings
from core.integrations.token_refresh import (
    RefreshedToken,
    TokenRefreshError,
    register_refresh_adapter,
)


GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"

# Minimum necessary scopes for Google Sheets + OpenID Connect identity.
GOOGLE_SHEETS_SCOPES = [
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/spreadsheets",
]

# Minimum necessary scopes for Gmail send + OpenID Connect identity.
GMAIL_SCOPES = [
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/gmail.send",
]

# Least-privilege Drive scope for listing spreadsheet metadata (incremental auth).
GOOGLE_DRIVE_METADATA_SCOPE = "https://www.googleapis.com/auth/drive.metadata.readonly"


class GoogleOAuthError(Exception):
    """Raised when Google OAuth configuration, exchange, or userinfo fails."""


def validate_redirect_after(
    redirect_after: Optional[str],
    *,
    default_target: str = "/integrations?connected=google_sheets",
) -> str:
    """Validate post-OAuth redirect target to prevent open redirects."""
    if not redirect_after:
        return default_target
    if redirect_after.startswith("/") and not redirect_after.startswith("//"):
        return redirect_after
    parsed = urlparse(redirect_after)
    allowed = urlparse(settings.FRONTEND_APP_URL)
    if (
        parsed.scheme in ("http", "https")
        and parsed.netloc
        and parsed.scheme == allowed.scheme
        and parsed.netloc == allowed.netloc
    ):
        return redirect_after
    raise GoogleOAuthError("Invalid redirect_after URL")


def build_google_auth_url(
    state_token: str,
    *,
    include_drive_discovery: bool = False,
    scopes: Optional[list[str]] = None,
    redirect_uri: Optional[str] = None,
) -> str:
    """Build the Google OAuth 2.0 authorization URL."""
    target_redirect_uri = redirect_uri or settings.GOOGLE_OAUTH_REDIRECT_URI
    if not settings.GOOGLE_OAUTH_CLIENT_ID or not target_redirect_uri:
        raise GoogleOAuthError("Google OAuth client configuration is missing")
    resolved_scopes = list(scopes) if scopes is not None else list(GOOGLE_SHEETS_SCOPES)
    if (
        scopes is None
        and include_drive_discovery
        and GOOGLE_DRIVE_METADATA_SCOPE not in resolved_scopes
    ):
        resolved_scopes.append(GOOGLE_DRIVE_METADATA_SCOPE)
    params = {
        "client_id": settings.GOOGLE_OAUTH_CLIENT_ID,
        "redirect_uri": target_redirect_uri,
        "response_type": "code",
        "scope": " ".join(resolved_scopes),
        "state": state_token,
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
    }
    return f"{GOOGLE_AUTH_URL}?{urlencode(params)}"


def exchange_google_code(
    code: str,
    *,
    redirect_uri: Optional[str] = None,
    default_scopes: Optional[list[str]] = None,
) -> dict[str, Any]:
    """Exchange an authorization code for Google OAuth tokens."""
    target_redirect_uri = redirect_uri or settings.GOOGLE_OAUTH_REDIRECT_URI
    if (
        not settings.GOOGLE_OAUTH_CLIENT_ID
        or not settings.GOOGLE_OAUTH_CLIENT_SECRET
        or not target_redirect_uri
    ):
        raise GoogleOAuthError("Google OAuth client configuration is missing")

    try:
        with httpx.Client(timeout=15.0) as client:
            resp = client.post(
                GOOGLE_TOKEN_URL,
                data={
                    "code": code,
                    "client_id": settings.GOOGLE_OAUTH_CLIENT_ID,
                    "client_secret": settings.GOOGLE_OAUTH_CLIENT_SECRET,
                    "redirect_uri": target_redirect_uri,
                    "grant_type": "authorization_code",
                },
            )
    except httpx.HTTPError as exc:
        raise GoogleOAuthError("Failed to contact Google token endpoint") from exc

    if resp.status_code != 200:
        raise GoogleOAuthError("Google token exchange failed")

    data = resp.json()
    if not data.get("access_token"):
        raise GoogleOAuthError("Google token response missing access_token")

    expires_in = data.get("expires_in")
    expires_at: Optional[datetime] = None
    if isinstance(expires_in, (int, float)) and expires_in > 0:
        expires_at = datetime.utcnow() + timedelta(seconds=int(expires_in))

    fallback_scopes = default_scopes if default_scopes is not None else GOOGLE_SHEETS_SCOPES
    scope_str = data.get("scope", "")
    scopes = scope_str.split() if isinstance(scope_str, str) and scope_str else fallback_scopes

    return {
        "access_token": data["access_token"],
        "refresh_token": data.get("refresh_token"),
        "expires_at": expires_at,
        "scopes": scopes,
    }


def fetch_google_userinfo(access_token: str) -> dict[str, str]:
    """Fetch the authenticated Google user's sub and email."""
    try:
        with httpx.Client(timeout=15.0) as client:
            resp = client.get(
                GOOGLE_USERINFO_URL,
                headers={"Authorization": f"Bearer {access_token}"},
            )
    except httpx.HTTPError as exc:
        raise GoogleOAuthError("Failed to contact Google userinfo endpoint") from exc

    if resp.status_code != 200:
        raise GoogleOAuthError("Failed to fetch Google user identity")

    data = resp.json()
    sub = data.get("sub")
    email = data.get("email")
    if not sub:
        raise GoogleOAuthError("Google userinfo response missing subject identifier")
    return {"sub": str(sub), "email": str(email or sub)}


class GoogleTokenRefreshAdapter:
    """Refreshes expired Google OAuth 2.0 access tokens."""

    def __init__(self, client: Optional[httpx.Client] = None) -> None:
        self._client = client

    def refresh(self, credentials: dict[str, Any]) -> RefreshedToken:
        refresh_token = credentials.get("refresh_token")
        if not refresh_token:
            raise TokenRefreshError("Missing refresh token")
        if not settings.GOOGLE_OAUTH_CLIENT_ID or not settings.GOOGLE_OAUTH_CLIENT_SECRET:
            raise TokenRefreshError("Google OAuth client configuration is missing")

        payload = {
            "client_id": settings.GOOGLE_OAUTH_CLIENT_ID,
            "client_secret": settings.GOOGLE_OAUTH_CLIENT_SECRET,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }
        try:
            if self._client is not None:
                resp = self._client.post(GOOGLE_TOKEN_URL, data=payload)
            else:
                with httpx.Client(timeout=15.0) as client:
                    resp = client.post(GOOGLE_TOKEN_URL, data=payload)
        except httpx.HTTPError as exc:
            raise TokenRefreshError("Failed to contact Google token endpoint") from exc

        if resp.status_code != 200:
            raise TokenRefreshError("Google token refresh failed")

        data = resp.json()
        access_token = data.get("access_token")
        if not access_token:
            raise TokenRefreshError("Google token refresh response missing access_token")

        expires_in = data.get("expires_in")
        expires_at: Optional[datetime] = None
        if isinstance(expires_in, (int, float)) and expires_in > 0:
            expires_at = datetime.utcnow() + timedelta(seconds=int(expires_in))

        scope_str = data.get("scope", "")
        scopes = scope_str.split() if isinstance(scope_str, str) and scope_str else None

        return RefreshedToken(
            access_token=access_token,
            refresh_token=data.get("refresh_token"),
            expires_at=expires_at,
            scopes=scopes,
        )


register_refresh_adapter("google_sheets", GoogleTokenRefreshAdapter())
register_refresh_adapter("gmail", GoogleTokenRefreshAdapter())
