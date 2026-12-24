"""Atomic OAuth state generation, validation, and single-use consumption."""

from datetime import datetime, timedelta
import secrets
from typing import Optional

from sqlalchemy import update
from sqlalchemy.orm import Session

from db.models import OAuthState


class OAuthStateError(Exception):
    """Raised when OAuth state validation or consumption fails."""


def create_oauth_state(
    db: Session,
    user_id: int,
    provider: str,
    redirect_after: Optional[str] = None,
    ttl_seconds: int = 600,
    now: Optional[datetime] = None,
) -> OAuthState:
    """Create and persist a cryptographically random, short-lived OAuthState."""
    current_time = now or datetime.utcnow()
    state = OAuthState(
        state_token=secrets.token_urlsafe(32),
        user_id=user_id,
        provider=provider,
        redirect_after=redirect_after,
        expires_at=current_time + timedelta(seconds=ttl_seconds),
    )
    db.add(state)
    db.commit()
    db.refresh(state)
    return state


def consume_oauth_state(
    db: Session,
    state_token: str,
    expected_provider: str,
    expected_user_id: Optional[int] = None,
    now: Optional[datetime] = None,
) -> OAuthState:
    """Atomically validate and consume an OAuthState record exactly once."""
    if not state_token:
        raise OAuthStateError("Missing OAuth state token")

    current_time = now or datetime.utcnow()
    conditions = [
        OAuthState.state_token == state_token,
        OAuthState.provider == expected_provider,
        OAuthState.consumed_at.is_(None),
        OAuthState.expires_at > current_time,
    ]
    if expected_user_id is not None:
        conditions.append(OAuthState.user_id == expected_user_id)

    stmt = update(OAuthState).where(*conditions).values(consumed_at=current_time)
    result = db.execute(stmt)
    db.commit()

    if result.rowcount != 1:
        raise OAuthStateError(
            "Invalid, expired, mismatched, or already-consumed OAuth state"
        )

    state = db.query(OAuthState).filter(OAuthState.state_token == state_token).first()
    if state is None:
        raise OAuthStateError("OAuth state not found after consumption")
    return state
