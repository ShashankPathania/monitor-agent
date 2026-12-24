from datetime import datetime, timedelta
import pytest
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from db.base import Base, create_database_engine
from db.migrations import migrate_user_integration_schema
from db.models import OAuthState, User, UserIntegration


@pytest.fixture()
def db_session(tmp_path):
    db_file = tmp_path / "test_user_integrations.db"
    engine = create_database_engine(f"sqlite:///{db_file}")
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    session = Session()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _create_user(session, email="user@example.com") -> User:
    user = User(email=email, hashed_password="hashed-password", role="user", is_active=True)
    session.add(user)
    session.commit()
    session.refresh(user)
    return user


def test_create_user_integration(db_session):
    user = _create_user(db_session)
    integration = UserIntegration(
        user_id=user.id,
        provider="google_sheets",
        auth_type="oauth2",
        display_name="user@example.com",
        external_account_id="google-sub-123",
        status="connected",
        encrypted_credentials="fernet-encrypted-blob",
        token_expires_at=datetime.utcnow() + timedelta(hours=1),
        scopes=["https://www.googleapis.com/auth/spreadsheets"],
        metadata_json={"email": "user@example.com"},
    )
    db_session.add(integration)
    db_session.commit()
    db_session.refresh(integration)

    assert integration.id is not None
    assert integration.user_id == user.id
    assert integration.user.email == "user@example.com"
    assert integration.provider == "google_sheets"
    assert integration.status == "connected"
    assert integration.created_at is not None
    assert integration.updated_at is not None


def test_create_oauth_state(db_session):
    user = _create_user(db_session)
    state = OAuthState(
        state_token="random-csrf-token-123",
        user_id=user.id,
        provider="slack",
        redirect_after="/integrations?connected=slack",
        expires_at=datetime.utcnow() + timedelta(minutes=10),
    )
    db_session.add(state)
    db_session.commit()
    db_session.refresh(state)

    assert state.id is not None
    assert state.user_id == user.id
    assert state.user.id == user.id
    assert state.consumed_at is None


def test_oauth_state_token_unique(db_session):
    user = _create_user(db_session)
    s1 = OAuthState(
        state_token="dup-token",
        user_id=user.id,
        provider="slack",
        expires_at=datetime.utcnow() + timedelta(minutes=10),
    )
    s2 = OAuthState(
        state_token="dup-token",
        user_id=user.id,
        provider="github",
        expires_at=datetime.utcnow() + timedelta(minutes=10),
    )
    db_session.add(s1)
    db_session.commit()
    db_session.add(s2)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_multiple_connections_and_nullable_external_account_id(db_session):
    user = _create_user(db_session)

    # Multiple webhooks with external_account_id=None
    w1 = UserIntegration(
        user_id=user.id,
        provider="webhook",
        auth_type="webhook_auth",
        display_name="Webhook 1",
        external_account_id=None,
        encrypted_credentials="enc1",
    )
    w2 = UserIntegration(
        user_id=user.id,
        provider="webhook",
        auth_type="webhook_auth",
        display_name="Webhook 2",
        external_account_id=None,
        encrypted_credentials="enc2",
    )
    # Multiple Google accounts with distinct external_account_id
    g1 = UserIntegration(
        user_id=user.id,
        provider="google_sheets",
        auth_type="oauth2",
        display_name="Personal Google",
        external_account_id="sub-1",
        encrypted_credentials="enc-g1",
    )
    g2 = UserIntegration(
        user_id=user.id,
        provider="google_sheets",
        auth_type="oauth2",
        display_name="Work Google",
        external_account_id="sub-2",
        encrypted_credentials="enc-g2",
    )
    db_session.add_all([w1, w2, g1, g2])
    db_session.commit()

    # Duplicate (user_id, provider, external_account_id) when non-null must fail
    g_dup = UserIntegration(
        user_id=user.id,
        provider="google_sheets",
        auth_type="oauth2",
        display_name="Duplicate Personal Google",
        external_account_id="sub-1",
        encrypted_credentials="enc-g-dup",
    )
    db_session.add(g_dup)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_cascade_delete_on_user(db_session):
    user = _create_user(db_session)
    integration = UserIntegration(
        user_id=user.id,
        provider="github",
        auth_type="oauth2",
        display_name="octocat",
        external_account_id="gh-1",
        encrypted_credentials="enc",
    )
    state = OAuthState(
        state_token="state-cascade-1",
        user_id=user.id,
        provider="github",
        expires_at=datetime.utcnow() + timedelta(minutes=10),
    )
    db_session.add_all([integration, state])
    db_session.commit()

    db_session.delete(user)
    db_session.commit()

    assert db_session.query(UserIntegration).count() == 0
    assert db_session.query(OAuthState).count() == 0


def test_migrate_user_integration_schema_on_existing_and_fresh_db(tmp_path):
    db_file = tmp_path / "existing.db"
    engine = create_database_engine(f"sqlite:///{db_file}")
    # Simulate an existing DB that only has the users table
    User.__table__.create(bind=engine, checkfirst=True)
    assert "user_integrations" not in inspect(engine).get_table_names()
    assert "oauth_states" not in inspect(engine).get_table_names()

    migrate_user_integration_schema(engine)
    tables = inspect(engine).get_table_names()
    assert "user_integrations" in tables
    assert "oauth_states" in tables

    # Idempotent re-run
    migrate_user_integration_schema(engine)
    engine.dispose()
