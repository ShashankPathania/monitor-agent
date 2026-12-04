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
    connect_args = (
        {"check_same_thread": False} if database_url.startswith("sqlite") else {}
    )
    database_engine = create_engine(
        database_url, connect_args=connect_args, echo=False
    )
    if database_engine.dialect.name == "sqlite":
        event.listen(database_engine, "connect", _enable_sqlite_foreign_keys)
    return database_engine


def _enable_sqlite_foreign_keys(dbapi_connection, _) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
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
    )

    migrate_action_execution_schema(engine)
    migrate_approval_proposal_schema(engine)
    Base.metadata.create_all(bind=engine)
    create_action_execution_indexes(engine)
