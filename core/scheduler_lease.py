"""Database-backed leader lease for embedded background worker ownership."""

from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import delete, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from db.base import SessionLocal
from db.models import SchedulerLease

EMBEDDED_WORKERS_LEASE_NAME = "embedded_workers"
DEFAULT_LEASE_SECONDS = 60


def acquire_scheduler_lease(
    lease_name: str,
    owner_token: str,
    *,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
    now: Optional[datetime] = None,
    db: Optional[Session] = None,
) -> bool:
    """Atomically acquire or take over an expired scheduler lease."""
    owns_session = db is None
    session = db or SessionLocal()
    current_time = now or datetime.utcnow()
    expires_at = current_time + timedelta(seconds=lease_seconds)
    try:
        updated = session.execute(
            update(SchedulerLease)
            .where(
                SchedulerLease.lease_name == lease_name,
                (SchedulerLease.expires_at <= current_time)
                | (SchedulerLease.owner_token == owner_token),
            )
            .values(
                owner_token=owner_token,
                expires_at=expires_at,
                updated_at=current_time,
            )
        )
        if updated.rowcount == 1:
            session.commit()
            return True

        existing = (
            session.query(SchedulerLease)
            .filter(SchedulerLease.lease_name == lease_name)
            .first()
        )
        if existing is not None:
            session.commit()
            return False

        session.add(
            SchedulerLease(
                lease_name=lease_name,
                owner_token=owner_token,
                expires_at=expires_at,
                updated_at=current_time,
            )
        )
        try:
            session.commit()
            return True
        except IntegrityError:
            session.rollback()
            return False
    finally:
        if owns_session:
            session.close()


def renew_scheduler_lease(
    lease_name: str,
    owner_token: str,
    *,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
    now: Optional[datetime] = None,
    db: Optional[Session] = None,
) -> bool:
    """Extend an active scheduler lease if still owned by owner_token."""
    owns_session = db is None
    session = db or SessionLocal()
    current_time = now or datetime.utcnow()
    expires_at = current_time + timedelta(seconds=lease_seconds)
    try:
        updated = session.execute(
            update(SchedulerLease)
            .where(
                SchedulerLease.lease_name == lease_name,
                SchedulerLease.owner_token == owner_token,
            )
            .values(expires_at=expires_at, updated_at=current_time)
        )
        session.commit()
        return updated.rowcount == 1
    finally:
        if owns_session:
            session.close()


def release_scheduler_lease(
    lease_name: str,
    owner_token: str,
    *,
    db: Optional[Session] = None,
) -> bool:
    """Release a scheduler lease only if still owned by owner_token."""
    owns_session = db is None
    session = db or SessionLocal()
    try:
        deleted = session.execute(
            delete(SchedulerLease).where(
                SchedulerLease.lease_name == lease_name,
                SchedulerLease.owner_token == owner_token,
            )
        )
        session.commit()
        return deleted.rowcount == 1
    finally:
        if owns_session:
            session.close()
