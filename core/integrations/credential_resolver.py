"""Ownership-enforced credential resolution for user-level integrations."""

from datetime import datetime, timedelta
from typing import Any, Optional

from sqlalchemy.orm import Session

from core.integrations.token_refresh import TokenRefreshError, refresh_oauth_token
import core.integrations.google_oauth  # noqa: F401 — ensure Google refresh adapter is registered
from core.security.user_integration_encryption import (
    decrypt_integration_credentials,
    encrypt_integration_credentials,
)
from db.models import UserIntegration


class IntegrationNotFoundError(Exception):
    """Raised when an integration does not exist or does not belong to the user."""


class IntegrationInactiveError(Exception):
    """Raised when an integration is not in a connected state."""


class CredentialResolver:
    """Resolves decrypted integration credentials with strict ownership checks."""

    @staticmethod
    def resolve_for_user(
        db: Session,
        integration_id: int,
        user_id: int,
        *,
        refresh_window_seconds: int = 300,
        now: Optional[datetime] = None,
    ) -> dict[str, Any]:
        """Retrieve, verify, optionally refresh, and decrypt credentials for a user."""
        integration = (
            db.query(UserIntegration)
            .filter(
                UserIntegration.id == integration_id,
                UserIntegration.user_id == user_id,
            )
            .first()
        )
        if integration is None:
            raise IntegrationNotFoundError(
                f"Integration {integration_id} not found for user {user_id}"
            )

        if integration.status != "connected":
            raise IntegrationInactiveError(
                f"Integration {integration_id} is not connected (status={integration.status})"
            )

        credentials = decrypt_integration_credentials(integration.encrypted_credentials)

        current_time = now or datetime.utcnow()
        needs_refresh = (
            integration.auth_type == "oauth2"
            and integration.token_expires_at is not None
            and integration.token_expires_at <= current_time + timedelta(seconds=refresh_window_seconds)
        )

        if not needs_refresh:
            return credentials

        provider = integration.provider
        # Release any read transaction before calling external refresh adapters.
        db.rollback()

        try:
            refreshed = refresh_oauth_token(provider, credentials)
        except TokenRefreshError:
            integration = (
                db.query(UserIntegration)
                .filter(
                    UserIntegration.id == integration_id,
                    UserIntegration.user_id == user_id,
                )
                .first()
            )
            if integration is not None:
                integration.status = "expired"
                db.commit()
            raise

        updated_credentials = dict(credentials)
        updated_credentials["access_token"] = refreshed.access_token
        if refreshed.refresh_token is not None:
            updated_credentials["refresh_token"] = refreshed.refresh_token

        integration = (
            db.query(UserIntegration)
            .filter(
                UserIntegration.id == integration_id,
                UserIntegration.user_id == user_id,
            )
            .first()
        )
        if integration is None:
            raise IntegrationNotFoundError(
                f"Integration {integration_id} not found for user {user_id}"
            )

        integration.encrypted_credentials = encrypt_integration_credentials(updated_credentials)
        integration.token_expires_at = refreshed.expires_at
        if refreshed.scopes is not None:
            integration.scopes = refreshed.scopes
        db.commit()

        return updated_credentials
