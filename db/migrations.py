"""Small additive schema upgrades for databases without a migration framework."""

from uuid import uuid4

from sqlalchemy import inspect
from sqlalchemy.schema import CreateTable
from sqlalchemy.engine import Engine


def migrate_action_execution_schema(engine: Engine) -> None:
    from db.models import ActionExecution

    inspector = inspect(engine)
    if "action_executions" not in inspector.get_table_names():
        return

    if engine.dialect.name == "sqlite":
        _migrate_sqlite_action_executions(engine, ActionExecution)
    elif engine.dialect.name == "postgresql":
        _migrate_postgres_action_executions(engine)
    else:
        raise RuntimeError(
            "Action execution schema migration is supported only for SQLite and PostgreSQL"
        )
    _reconcile_action_retries_without_snapshots(engine)


def migrate_approval_proposal_schema(engine: Engine) -> None:
    inspector = inspect(engine)
    if "approval_requests" not in inspector.get_table_names():
        return

    if engine.dialect.name == "sqlite":
        columns = {
            column["name"]
            for column in inspect(engine).get_columns("approval_requests")
        }
        statements = []
        if "proposal_snapshot" not in columns:
            statements.append(
                "ALTER TABLE approval_requests ADD COLUMN proposal_snapshot JSON"
            )
        if "proposal_signature" not in columns:
            statements.append(
                "ALTER TABLE approval_requests ADD COLUMN proposal_signature VARCHAR(64)"
            )
    elif engine.dialect.name == "postgresql":
        statements = [
            "ALTER TABLE approval_requests ADD COLUMN IF NOT EXISTS proposal_snapshot JSON",
            "ALTER TABLE approval_requests ADD COLUMN IF NOT EXISTS proposal_signature VARCHAR(64)",
        ]
    else:
        raise RuntimeError(
            "Approval proposal migration is supported only for SQLite and PostgreSQL"
        )

    if statements:
        with engine.begin() as connection:
            for statement in statements:
                connection.exec_driver_sql(statement)


def migrate_monitor_site_archive_schema(engine: Engine) -> None:
    """Safely add MonitorSite.archived_at without altering or deleting existing sites."""
    inspector = inspect(engine)
    if "monitor_sites" not in inspector.get_table_names():
        return

    if engine.dialect.name == "sqlite":
        columns = {
            column["name"]
            for column in inspector.get_columns("monitor_sites")
        }
        statements = []
        if "archived_at" not in columns:
            statements.append(
                "ALTER TABLE monitor_sites ADD COLUMN archived_at DATETIME"
            )
    elif engine.dialect.name == "postgresql":
        statements = [
            "ALTER TABLE monitor_sites ADD COLUMN IF NOT EXISTS archived_at TIMESTAMP",
        ]
    else:
        raise RuntimeError(
            "Monitor site archive migration is supported only for SQLite and PostgreSQL"
        )

    statements.append(
        "CREATE INDEX IF NOT EXISTS ix_monitor_sites_archived_at ON monitor_sites (archived_at)"
    )
    with engine.begin() as connection:
        for statement in statements:
            connection.exec_driver_sql(statement)


def create_action_execution_indexes(engine: Engine) -> None:
    from db.models import ActionExecution

    with engine.begin() as connection:
        for index in ActionExecution.__table__.indexes:
            index.create(bind=connection, checkfirst=True)


def migrate_workflow_schema(engine: Engine) -> None:
    """Create workflow tables and indexes safely if they do not exist."""
    from db.models import (
        WorkflowDefinition,
        WorkflowNodeRun,
        WorkflowRun,
        WorkflowVersion,
    )

    if engine.dialect.name not in ("sqlite", "postgresql"):
        raise RuntimeError(
            "Workflow schema migration is supported only for SQLite and PostgreSQL"
        )

    tables = [
        WorkflowDefinition.__table__,
        WorkflowVersion.__table__,
        WorkflowRun.__table__,
        WorkflowNodeRun.__table__,
    ]
    with engine.begin() as connection:
        for table in tables:
            table.create(bind=connection, checkfirst=True)
        for table in tables:
            for index in table.indexes:
                index.create(bind=connection, checkfirst=True)


def migrate_user_automation_pause_schema(engine: Engine) -> None:
    """Safely add User.automation_paused to existing databases defaulting to False."""
    inspector = inspect(engine)
    if "users" not in inspector.get_table_names():
        return

    if engine.dialect.name == "sqlite":
        columns = {
            column["name"]
            for column in inspector.get_columns("users")
        }
        statements = []
        if "automation_paused" not in columns:
            statements.append(
                "ALTER TABLE users ADD COLUMN automation_paused BOOLEAN NOT NULL DEFAULT 0"
            )
    elif engine.dialect.name == "postgresql":
        statements = [
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS automation_paused BOOLEAN NOT NULL DEFAULT FALSE",
        ]
    else:
        raise RuntimeError(
            "User automation pause migration is supported only for SQLite and PostgreSQL"
        )

    if statements:
        with engine.begin() as connection:
            for statement in statements:
                connection.exec_driver_sql(statement)


def migrate_monitor_site_archive_schema(engine: Engine) -> None:
    """Safely add MonitorSite.archived_at without altering or deleting existing sites."""
    inspector = inspect(engine)
    if "monitor_sites" not in inspector.get_table_names():
        return

    if engine.dialect.name == "sqlite":
        columns = {
            column["name"]
            for column in inspector.get_columns("monitor_sites")
        }
        statements = []
        if "archived_at" not in columns:
            statements.append(
                "ALTER TABLE monitor_sites ADD COLUMN archived_at DATETIME"
            )
    elif engine.dialect.name == "postgresql":
        statements = [
            "ALTER TABLE monitor_sites ADD COLUMN IF NOT EXISTS archived_at TIMESTAMP",
        ]
    else:
        raise RuntimeError(
            "Monitor site archive migration is supported only for SQLite and PostgreSQL"
        )

    statements.append(
        "CREATE INDEX IF NOT EXISTS ix_monitor_sites_archived_at ON monitor_sites (archived_at)"
    )
    with engine.begin() as connection:
        for statement in statements:
            connection.exec_driver_sql(statement)


def migrate_platform_settings_schema(engine: Engine) -> None:
    """Create platform_settings table and ensure default row id=1 exists unpaused."""
    from db.models import PlatformSettings

    if engine.dialect.name not in ("sqlite", "postgresql"):
        raise RuntimeError(
            "Platform settings schema migration is supported only for SQLite and PostgreSQL"
        )

    with engine.begin() as connection:
        PlatformSettings.__table__.create(bind=connection, checkfirst=True)
        if engine.dialect.name == "sqlite":
            connection.exec_driver_sql(
                "INSERT OR IGNORE INTO platform_settings (id, global_automation_paused, updated_at) "
                "VALUES (1, 0, CURRENT_TIMESTAMP)"
            )
        else:
            connection.exec_driver_sql(
                "INSERT INTO platform_settings (id, global_automation_paused, updated_at) "
                "VALUES (1, FALSE, CURRENT_TIMESTAMP) ON CONFLICT (id) DO NOTHING"
            )


def migrate_user_integration_schema(engine: Engine) -> None:
    """Create user integration and OAuth state tables and indexes safely if they do not exist."""
    from db.models import OAuthState, UserIntegration

    if engine.dialect.name not in ("sqlite", "postgresql"):
        raise RuntimeError(
            "User integration schema migration is supported only for SQLite and PostgreSQL"
        )

    tables = [
        UserIntegration.__table__,
        OAuthState.__table__,
    ]
    with engine.begin() as connection:
        for table in tables:
            table.create(bind=connection, checkfirst=True)
        for table in tables:
            for index in table.indexes:
                index.create(bind=connection, checkfirst=True)


def _migrate_sqlite_action_executions(engine: Engine, model) -> None:
    connection = engine.raw_connection()
    cursor = connection.cursor()
    temp_table = "action_executions_pre_retry_" + uuid4().hex
    try:
        cursor.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' "
            "AND name = 'action_executions'"
        )
        definition = cursor.fetchone()[0] or ""
        old_columns = {
            row[1]
            for row in cursor.execute("PRAGMA table_info(action_executions)").fetchall()
        }
        required_columns = {
            "last_error_category",
            "next_attempt_at",
            "claim_token",
            "claim_expires_at",
            "max_attempts",
            "retry_enabled",
            "provider_idempotency_supported",
            "retry_context",
            "retry_policy",
            "retry_disabled_reason",
            "proposal_snapshot",
            "proposal_signature",
            "approval_request_id",
        }
        if (
            "retry_scheduled" in definition
            and "dead_letter" in definition
            and required_columns.issubset(old_columns)
        ):
            return

        cursor.execute("PRAGMA foreign_keys = OFF")
        cursor.execute("PRAGMA legacy_alter_table = ON")
        connection.commit()

        cursor.execute(
            f"ALTER TABLE action_executions RENAME TO {temp_table}"
        )
        cursor.execute(str(CreateTable(model.__table__).compile(dialect=engine.dialect)))

        table = model.__table__
        target_columns = []
        select_values = []
        quote = engine.dialect.identifier_preparer.quote
        defaults = {
            "max_attempts": "5",
            "retry_enabled": "0",
            "provider_idempotency_supported": "0",
            "retry_policy": "'never'",
        }
        for column in table.columns:
            target_columns.append(quote(column.name))
            if column.name in old_columns:
                select_values.append(quote(column.name))
            elif column.name == "retry_disabled_reason":
                if {"retry_context", "retry_enabled"}.issubset(old_columns):
                    select_values.append(
                        "CASE WHEN retry_context IS NULL OR retry_enabled = 0 "
                        "THEN 'legacy_no_replay_context' ELSE NULL END"
                    )
                else:
                    select_values.append("'legacy_no_replay_context'")
            else:
                select_values.append(defaults.get(column.name, "NULL"))
        cursor.execute(
            "INSERT INTO action_executions ("
            + ", ".join(target_columns)
            + ") SELECT "
            + ", ".join(select_values)
            + f" FROM {temp_table}"
        )
        cursor.execute(f"DROP TABLE {temp_table}")
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        try:
            cursor.execute("PRAGMA legacy_alter_table = OFF")
            cursor.execute("PRAGMA foreign_keys = ON")
            connection.commit()
        finally:
            cursor.close()
            connection.close()


def _migrate_postgres_action_executions(engine: Engine) -> None:
    statements = (
        "ALTER TABLE action_executions ADD COLUMN IF NOT EXISTS last_error_category VARCHAR(64)",
        "ALTER TABLE action_executions ADD COLUMN IF NOT EXISTS next_attempt_at TIMESTAMP",
        "ALTER TABLE action_executions ADD COLUMN IF NOT EXISTS claim_token VARCHAR(36)",
        "ALTER TABLE action_executions ADD COLUMN IF NOT EXISTS claim_expires_at TIMESTAMP",
        "ALTER TABLE action_executions ADD COLUMN IF NOT EXISTS max_attempts INTEGER NOT NULL DEFAULT 5",
        "ALTER TABLE action_executions ADD COLUMN IF NOT EXISTS retry_enabled BOOLEAN NOT NULL DEFAULT FALSE",
        "ALTER TABLE action_executions ADD COLUMN IF NOT EXISTS provider_idempotency_supported BOOLEAN NOT NULL DEFAULT FALSE",
        "ALTER TABLE action_executions ADD COLUMN IF NOT EXISTS retry_context JSON",
        "ALTER TABLE action_executions ADD COLUMN IF NOT EXISTS retry_policy VARCHAR(32) NOT NULL DEFAULT 'never'",
        "ALTER TABLE action_executions ADD COLUMN IF NOT EXISTS retry_disabled_reason VARCHAR(96)",
        "ALTER TABLE action_executions ADD COLUMN IF NOT EXISTS proposal_snapshot JSON",
        "ALTER TABLE action_executions ADD COLUMN IF NOT EXISTS proposal_signature VARCHAR(64)",
        "ALTER TABLE action_executions ADD COLUMN IF NOT EXISTS approval_request_id INTEGER REFERENCES approval_requests(id) ON DELETE SET NULL",
        "ALTER TABLE action_executions DROP CONSTRAINT IF EXISTS ck_action_executions_status",
        "ALTER TABLE action_executions ADD CONSTRAINT ck_action_executions_status "
        "CHECK (status IN ('pending', 'executing', 'succeeded', 'failed', "
        "'retry_scheduled', 'outcome_unknown', 'cancelled', 'dead_letter'))",
    )
    with engine.begin() as connection:
        for statement in statements:
            connection.exec_driver_sql(statement)


def _reconcile_action_retries_without_snapshots(engine: Engine) -> None:
    inspector = inspect(engine)
    table_names = inspector.get_table_names()
    if "action_executions" not in table_names:
        return
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "UPDATE action_executions SET "
            "retry_enabled = FALSE, "
            "retry_disabled_reason = COALESCE("
            "retry_disabled_reason, 'legacy_retry_policy_disabled'"
            ") WHERE retry_policy = 'never' AND retry_enabled = TRUE"
        )
        connection.exec_driver_sql(
            "UPDATE action_executions SET "
            "status = 'dead_letter', "
            "completed_at = COALESCE(completed_at, CURRENT_TIMESTAMP), "
            "updated_at = CURRENT_TIMESTAMP, "
            "next_attempt_at = NULL, claim_token = NULL, claim_expires_at = NULL, "
            "retry_enabled = FALSE, retry_policy = 'never', "
            "retry_disabled_reason = 'legacy_retry_snapshot_missing', "
            "error_code = 'legacy_retry_snapshot_missing', "
            "last_error_category = 'legacy_retry_snapshot_missing', "
            "error_message = 'Legacy retry has no protected action snapshot; manual review required.' "
            "WHERE status = 'retry_scheduled' AND proposal_snapshot IS NULL"
        )
