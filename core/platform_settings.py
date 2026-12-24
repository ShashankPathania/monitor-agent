"""Persistent platform-wide settings helpers (shared across all processes)."""

from datetime import datetime
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from db.models import PlatformSettings


def get_or_create_platform_settings(db: Session) -> PlatformSettings:
    """Retrieve the singleton PlatformSettings row (id=1), creating it if absent."""
    row = db.query(PlatformSettings).filter(PlatformSettings.id == 1).first()
    if row is not None:
        return row

    row = PlatformSettings(id=1, global_automation_paused=False)
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        row = db.query(PlatformSettings).filter(PlatformSettings.id == 1).first()
        if row is not None:
            return row
        raise
    db.refresh(row)
    return row


def is_global_automation_paused(db: Session) -> bool:
    """Read persistent platform-wide pause status directly from the database."""
    val = (
        db.query(PlatformSettings.global_automation_paused)
        .filter(PlatformSettings.id == 1)
        .scalar()
    )
    return bool(val) if val is not None else False


def set_global_automation_paused(db: Session, paused: bool) -> PlatformSettings:
    """Persistently update the platform-wide global automation pause switch."""
    row = get_or_create_platform_settings(db)
    row.global_automation_paused = bool(paused)
    row.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(row)
    return row
