from datetime import datetime, timedelta
from cryptography.fernet import Fernet
import pytest
from sqlalchemy.orm import sessionmaker

from core.integrations.credential_resolver import (
    CredentialResolver,
    IntegrationInactiveError,
    IntegrationNotFoundError,
)
from core.integrations.oauth_state import (
    OAuthStateError,
    consume_oauth_state,
    create_oauth_state,
)
from core.integrations.token_refresh import (
    RefreshedToken,
    TokenRefreshError,
    refresh_oauth_token,
    register_refresh_adapter,
    unregister_refresh_adapter,
)
from core.security.user_integration_encryption import (
    IntegrationEncryptionError,
    decrypt_integration_credentials,
    encrypt_integration_credentials,
)
from db.base import Base, create_database_engine
from db.models import User, UserIntegration


@pytest.fixture(autouse=True)
def integration_encryption_key(monkeypatch):
    key = Fernet.generate_key().decode("utf-8")
    monkeypatch.setenv("USER_INTEGRATION_ENCRYPTION_KEY", key)
    return key


@pytest.fixture()
def db_session(tmp_path):
    db_file = tmp_path / "test_security.db"
    engine = create_database_engine(f"sqlite:///{db_file}")
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    session = Session()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _create_user(session, email: str) -> User:
    user = User(email=email, hashed_password="hashed-password", role="user", is_active=True)
    session.add(user)
    session.commit()
    session.refresh(user)
    return user


# ---------------------------------------------------------------------------
# Encryption tests
# ---------------------------------------------------------------------------

def test_encryption_round_trip():
    creds = {"access_token": "secret-access", "refresh_token": "secret-refresh"}
    encrypted = encrypt_integration_credentials(creds)
    assert isinstance(encrypted, str)
    assert "secret-access" not in encrypted
    assert "secret-refresh" not in encrypted
    assert decrypt_integration_credentials(encrypted) == creds


def test_different_credentials_produce_distinct_ciphertext():
    e1 = encrypt_integration_credentials({"api_key": "key-1"})
    e2 = encrypt_integration_credentials({"api_key": "key-2"})
    assert e1 != e2
    assert decrypt_integration_credentials(e1) == {"api_key": "key-1"}
    assert decrypt_integration_credentials(e2) == {"api_key": "key-2"}


def test_invalid_ciphertext_handling():
    with pytest.raises(IntegrationEncryptionError):
        decrypt_integration_credentials("not-valid-fernet-ciphertext")
    with pytest.raises(IntegrationEncryptionError):
        decrypt_integration_credentials("")


def test_missing_encryption_key_handling(monkeypatch):
    monkeypatch.delenv("USER_INTEGRATION_ENCRYPTION_KEY", raising=False)
    with pytest.raises(IntegrationEncryptionError):
        encrypt_integration_credentials({"api_key": "secret"})

    monkeypatch.setenv("USER_INTEGRATION_ENCRYPTION_KEY", "not-a-valid-fernet-key")
    with pytest.raises(IntegrationEncryptionError):
        encrypt_integration_credentials({"api_key": "secret"})


# ---------------------------------------------------------------------------
# CredentialResolver tests
# ---------------------------------------------------------------------------

def test_credential_resolver_ownership_and_missing(db_session):
    owner = _create_user(db_session, "owner@example.com")
    other = _create_user(db_session, "other@example.com")

    integration = UserIntegration(
        user_id=owner.id,
        provider="n8n",
        auth_type="api_key",
        display_name="My n8n",
        status="connected",
        encrypted_credentials=encrypt_integration_credentials({"api_key": "n8n-secret"}),
    )
    db_session.add(integration)
    db_session.commit()
    db_session.refresh(integration)

    assert CredentialResolver.resolve_for_user(db_session, integration.id, owner.id) == {
        "api_key": "n8n-secret"
    }

    with pytest.raises(IntegrationNotFoundError):
        CredentialResolver.resolve_for_user(db_session, integration.id, other.id)

    with pytest.raises(IntegrationNotFoundError):
        CredentialResolver.resolve_for_user(db_session, 999999, owner.id)


def test_credential_resolver_rejects_disconnected_integration(db_session):
    owner = _create_user(db_session, "owner2@example.com")
    integration = UserIntegration(
        user_id=owner.id,
        provider="slack",
        auth_type="oauth2",
        display_name="Slack",
        status="revoked",
        encrypted_credentials=encrypt_integration_credentials({"access_token": "xoxb-1"}),
    )
    db_session.add(integration)
    db_session.commit()
    db_session.refresh(integration)

    with pytest.raises(IntegrationInactiveError):
        CredentialResolver.resolve_for_user(db_session, integration.id, owner.id)


def test_credential_resolver_valid_token_does_not_refresh(db_session):
    owner = _create_user(db_session, "owner3@example.com")
    calls = []

    class DummyAdapter:
        def refresh(self, credentials):
            calls.append(credentials)
            return RefreshedToken(access_token="new-token")

    register_refresh_adapter("mock_provider", DummyAdapter())
    try:
        integration = UserIntegration(
            user_id=owner.id,
            provider="mock_provider",
            auth_type="oauth2",
            display_name="Mock",
            status="connected",
            token_expires_at=datetime.utcnow() + timedelta(hours=2),
            encrypted_credentials=encrypt_integration_credentials(
                {"access_token": "valid-token", "refresh_token": "rt-1"}
            ),
        )
        db_session.add(integration)
        db_session.commit()
        db_session.refresh(integration)

        creds = CredentialResolver.resolve_for_user(db_session, integration.id, owner.id)
        assert creds["access_token"] == "valid-token"
        assert calls == []
    finally:
        unregister_refresh_adapter("mock_provider")


def test_credential_resolver_refreshes_near_expiry_and_persists(db_session):
    owner = _create_user(db_session, "owner4@example.com")
    new_expiry = datetime.utcnow() + timedelta(hours=1)

    class DummyAdapter:
        def refresh(self, credentials):
            return RefreshedToken(
                access_token="refreshed-access",
                refresh_token="refreshed-rt",
                expires_at=new_expiry,
            )

    register_refresh_adapter("mock_provider", DummyAdapter())
    try:
        integration = UserIntegration(
            user_id=owner.id,
            provider="mock_provider",
            auth_type="oauth2",
            display_name="Mock",
            status="connected",
            token_expires_at=datetime.utcnow() + timedelta(seconds=60),
            encrypted_credentials=encrypt_integration_credentials(
                {"access_token": "old-access", "refresh_token": "old-rt"}
            ),
        )
        db_session.add(integration)
        db_session.commit()
        db_session.refresh(integration)

        creds = CredentialResolver.resolve_for_user(db_session, integration.id, owner.id)
        assert creds["access_token"] == "refreshed-access"
        assert creds["refresh_token"] == "refreshed-rt"

        db_session.refresh(integration)
        assert decrypt_integration_credentials(integration.encrypted_credentials) == {
            "access_token": "refreshed-access",
            "refresh_token": "refreshed-rt",
        }
    finally:
        unregister_refresh_adapter("mock_provider")


def test_credential_resolver_refresh_failure_marks_expired(db_session):
    owner = _create_user(db_session, "owner5@example.com")

    class FailingAdapter:
        def refresh(self, credentials):
            raise RuntimeError("provider secret error: invalid_grant raw_payload_123")

    register_refresh_adapter("mock_provider", FailingAdapter())
    try:
        integration = UserIntegration(
            user_id=owner.id,
            provider="mock_provider",
            auth_type="oauth2",
            display_name="Mock",
            status="connected",
            token_expires_at=datetime.utcnow() - timedelta(minutes=5),
            encrypted_credentials=encrypt_integration_credentials(
                {"access_token": "old-access", "refresh_token": "old-rt"}
            ),
        )
        db_session.add(integration)
        db_session.commit()
        db_session.refresh(integration)

        with pytest.raises(TokenRefreshError) as exc_info:
            CredentialResolver.resolve_for_user(db_session, integration.id, owner.id)
        assert "raw_payload_123" not in str(exc_info.value)

        db_session.refresh(integration)
        assert integration.status == "expired"
    finally:
        unregister_refresh_adapter("mock_provider")


# ---------------------------------------------------------------------------
# OAuthState tests
# ---------------------------------------------------------------------------

def test_oauth_state_create_and_atomic_single_use(db_session):
    user = _create_user(db_session, "oauth@example.com")
    state = create_oauth_state(db_session, user_id=user.id, provider="slack")
    assert state.state_token

    consumed = consume_oauth_state(
        db_session,
        state_token=state.state_token,
        expected_provider="slack",
        expected_user_id=user.id,
    )
    assert consumed.consumed_at is not None

    # Second consumption must fail
    with pytest.raises(OAuthStateError):
        consume_oauth_state(
            db_session,
            state_token=state.state_token,
            expected_provider="slack",
            expected_user_id=user.id,
        )


def test_oauth_state_rejections(db_session):
    user = _create_user(db_session, "oauth2@example.com")
    other = _create_user(db_session, "oauth3@example.com")

    # Provider mismatch
    s1 = create_oauth_state(db_session, user_id=user.id, provider="slack")
    with pytest.raises(OAuthStateError):
        consume_oauth_state(db_session, s1.state_token, expected_provider="github")

    # Cross-user misuse
    with pytest.raises(OAuthStateError):
        consume_oauth_state(
            db_session, s1.state_token, expected_provider="slack", expected_user_id=other.id
        )

    # Expired state
    now = datetime.utcnow()
    s2 = create_oauth_state(db_session, user_id=user.id, provider="slack", ttl_seconds=60, now=now)
    with pytest.raises(OAuthStateError):
        consume_oauth_state(
            db_session,
            s2.state_token,
            expected_provider="slack",
            now=now + timedelta(seconds=120),
        )


# ---------------------------------------------------------------------------
# Token refresh abstraction tests
# ---------------------------------------------------------------------------

def test_token_refresh_missing_refresh_token():
    with pytest.raises(TokenRefreshError, match="Missing refresh token"):
        refresh_oauth_token("mock_provider", {"access_token": "abc"})
