"""
Database engine and session factory.
Uses SQLite by default; set DATABASE_URL env var to switch to PostgreSQL.
"""

import os
from pathlib import Path
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker, DeclarativeBase

BASE_DIR = Path(__file__).resolve().parent.parent
DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{BASE_DIR}/monitor.db")


def create_database_engine(database_url: str) -> Engine:
    is_sqlite = database_url.startswith("sqlite")
    connect_args = {"check_same_thread": False, "timeout": 30} if is_sqlite else {}
    database_engine = create_engine(
        database_url, connect_args=connect_args, echo=False
    )
    if database_engine.dialect.name == "sqlite":
        is_memory = database_url in ("sqlite://", "sqlite:///:memory:") or ":memory:" in database_url
        event.listen(
            database_engine,
            "connect",
            lambda conn, rec: _configure_sqlite_connection(conn, rec, enable_wal=not is_memory),
        )
    return database_engine


def _configure_sqlite_connection(dbapi_connection, _, *, enable_wal: bool = True) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA busy_timeout=5000")
    if enable_wal:
        cursor.execute("PRAGMA journal_mode=WAL")
    cursor.close()


engine = create_database_engine(DATABASE_URL)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


class Base(DeclarativeBase):
    pass


def init_db():
    """Create all tables. Called at app startup."""
    from db import models  # noqa: F401 — import to register models
    from db.migrations import (
        create_action_execution_indexes,
        migrate_approval_proposal_schema,
        migrate_action_execution_schema,
        migrate_monitor_site_archive_schema,
        migrate_platform_settings_schema,
        migrate_user_automation_pause_schema,
        migrate_user_integration_schema,
        migrate_workflow_schema,
    )

    migrate_action_execution_schema(engine)
    migrate_approval_proposal_schema(engine)
    migrate_user_automation_pause_schema(engine)
    migrate_monitor_site_archive_schema(engine)
    Base.metadata.create_all(bind=engine)
    create_action_execution_indexes(engine)
    migrate_workflow_schema(engine)
    migrate_user_integration_schema(engine)
    migrate_platform_settings_schema(engine)
