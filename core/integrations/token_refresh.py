"""Provider-aware OAuth token refresh abstraction."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional, Protocol


class TokenRefreshError(Exception):
    """Raised when refreshing an OAuth access token fails."""


@dataclass(frozen=True)
class RefreshedToken:
    access_token: str
    refresh_token: Optional[str] = None
    expires_at: Optional[datetime] = None
    scopes: Optional[list[str]] = None


class TokenRefreshAdapter(Protocol):
    """Interface for provider-specific OAuth token refresh."""

    def refresh(self, credentials: dict[str, Any]) -> RefreshedToken:
        ...


_REFRESH_ADAPTERS: dict[str, TokenRefreshAdapter] = {}


def register_refresh_adapter(provider: str, adapter: TokenRefreshAdapter) -> None:
    """Register a token refresh adapter for a provider."""
    _REFRESH_ADAPTERS[provider] = adapter


def unregister_refresh_adapter(provider: str) -> None:
    """Remove a registered token refresh adapter (primarily for tests)."""
    _REFRESH_ADAPTERS.pop(provider, None)


def refresh_oauth_token(provider: str, credentials: dict[str, Any]) -> RefreshedToken:
    """Refresh an OAuth access token using the registered provider adapter."""
    if not credentials.get("refresh_token"):
        raise TokenRefreshError("Missing refresh token")

    adapter = _REFRESH_ADAPTERS.get(provider)
    if adapter is None:
        raise TokenRefreshError(f"No token refresh adapter registered for provider '{provider}'")

    try:
        return adapter.refresh(credentials)
    except TokenRefreshError:
        raise
    except Exception as exc:
        # Never expose provider responses or credentials in exceptions.
        raise TokenRefreshError(f"Token refresh failed for provider '{provider}'") from exc
