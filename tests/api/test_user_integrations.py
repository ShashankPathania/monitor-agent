from datetime import datetime, timedelta
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import pytest

from api.auth.service import create_access_token, hash_password
from api.deps import get_db
from api.main import app
from config import settings
from core.security.user_integration_encryption import decrypt_integration_credentials
from db.base import Base, create_database_engine
from db.models import OAuthState, User, UserIntegration
from sqlalchemy.orm import sessionmaker


@pytest.fixture(autouse=True)
def integration_env(monkeypatch):
    key = Fernet.generate_key().decode("utf-8")
    monkeypatch.setenv("USER_INTEGRATION_ENCRYPTION_KEY", key)
    monkeypatch.setattr(settings, "GOOGLE_OAUTH_CLIENT_ID", "test-google-client-id")
    monkeypatch.setattr(settings, "GOOGLE_OAUTH_CLIENT_SECRET", "test-google-client-secret")
    monkeypatch.setattr(
        settings,
        "GOOGLE_OAUTH_REDIRECT_URI",
        "http://localhost:8000/api/user-integrations/google_sheets/oauth/callback",
    )
    monkeypatch.setattr(settings, "FRONTEND_APP_URL", "http://localhost:3000")


@pytest.fixture()
def api_db(tmp_path):
    db_file = tmp_path / "test_user_integrations_api.db"
    engine = create_database_engine(f"sqlite:///{db_file}")
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    def override_get_db():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    session = Session()
    try:
        yield session
    finally:
        session.close()
        app.dependency_overrides.clear()
        engine.dispose()


def _make_user(session, email: str) -> tuple[User, dict[str, str]]:
    user = User(
        email=email,
        hashed_password=hash_password("StrongPass123!"),
        role="user",
        is_active=True,
    )
    session.add(user)
    session.commit()
    session.refresh(user)
    token = create_access_token({"sub": str(user.id), "email": user.email, "role": user.role})
    return user, {"Authorization": f"Bearer {token}"}


def test_list_get_delete_and_cross_user_isolation(api_db):
    client = TestClient(app)
    u1, h1 = _make_user(api_db, "u1@example.com")
    u2, h2 = _make_user(api_db, "u2@example.com")

    # Create n8n integration for u1
    resp = client.post(
        "/api/user-integrations/api-key",
        headers=h1,
        json={
            "provider": "n8n",
            "display_name": "My n8n",
            "endpoint_url": "https://n8n.example.com",
            "api_key": "super-secret-n8n-key",
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["provider"] == "n8n"
    assert body["display_name"] == "My n8n"
    assert "encrypted_credentials" not in body
    assert "super-secret-n8n-key" not in resp.text
    integration_id = body["id"]

    # Verify DB stored encrypted credentials
    row = api_db.query(UserIntegration).filter(UserIntegration.id == integration_id).first()
    assert row is not None
    assert "super-secret-n8n-key" not in row.encrypted_credentials
    assert decrypt_integration_credentials(row.encrypted_credentials) == {
        "api_key": "super-secret-n8n-key"
    }

    # u1 lists and gets it
    list_resp = client.get("/api/user-integrations", headers=h1)
    assert list_resp.status_code == 200
    assert len(list_resp.json()) == 1

    get_resp = client.get(f"/api/user-integrations/{integration_id}", headers=h1)
    assert get_resp.status_code == 200

    # u2 cannot list, get, or delete u1's integration
    assert client.get("/api/user-integrations", headers=h2).json() == []
    assert client.get(f"/api/user-integrations/{integration_id}", headers=h2).status_code == 404
    assert client.delete(f"/api/user-integrations/{integration_id}", headers=h2).status_code == 404

    # u1 can delete it
    assert client.delete(f"/api/user-integrations/{integration_id}", headers=h1).status_code == 204
    assert client.get(f"/api/user-integrations/{integration_id}", headers=h1).status_code == 404


def test_google_oauth_start_and_callback_success_and_duplicate_handling(api_db, monkeypatch):
    client = TestClient(app, follow_redirects=False)
    u1, h1 = _make_user(api_db, "google_user@example.com")

    # 1. Start OAuth
    start_resp = client.post(
        "/api/user-integrations/google_sheets/oauth/start",
        headers=h1,
        json={"redirect_after": "/integrations?connected=google_sheets"},
    )
    assert start_resp.status_code == 200
    auth_url = start_resp.json()["auth_url"]
    assert "accounts.google.com/o/oauth2/v2/auth" in auth_url
    assert "test-google-client-id" in auth_url

    state_row = api_db.query(OAuthState).filter(OAuthState.user_id == u1.id).first()
    assert state_row is not None
    assert state_row.consumed_at is None

    # Mock Google token exchange and userinfo
    monkeypatch.setattr(
        "api.routers.user_integrations.exchange_google_code",
        lambda code: {
            "access_token": "goog-access-1",
            "refresh_token": "goog-refresh-1",
            "expires_at": datetime.utcnow() + timedelta(hours=1),
            "scopes": ["openid", "https://www.googleapis.com/auth/spreadsheets"],
        },
    )
    monkeypatch.setattr(
        "api.routers.user_integrations.fetch_google_userinfo",
        lambda access_token: {"sub": "google-sub-999", "email": "google_user@example.com"},
    )

    cb_resp = client.get(
        f"/api/user-integrations/google_sheets/oauth/callback?code=auth-code-1&state={state_row.state_token}"
    )
    assert cb_resp.status_code == 302
    assert cb_resp.headers["location"] == "http://localhost:3000/integrations?connected=google_sheets"

    # State cannot be reused
    reuse_resp = client.get(
        f"/api/user-integrations/google_sheets/oauth/callback?code=auth-code-1&state={state_row.state_token}"
    )
    assert reuse_resp.status_code == 400

    # Duplicate Google account reconnect without refresh_token preserves existing refresh_token
    start_resp2 = client.post(
        "/api/user-integrations/google_sheets/oauth/start",
        headers=h1,
    )
    assert start_resp2.status_code == 200
    state_row2 = (
        api_db.query(OAuthState)
        .filter(OAuthState.user_id == u1.id, OAuthState.consumed_at.is_(None))
        .first()
    )
    monkeypatch.setattr(
        "api.routers.user_integrations.exchange_google_code",
        lambda code: {
            "access_token": "goog-access-2",
            "refresh_token": None,
            "expires_at": datetime.utcnow() + timedelta(hours=1),
            "scopes": ["openid", "https://www.googleapis.com/auth/spreadsheets"],
        },
    )
    cb_resp2 = client.get(
        f"/api/user-integrations/google_sheets/oauth/callback?code=auth-code-2&state={state_row2.state_token}"
    )
    assert cb_resp2.status_code == 302

    integrations = api_db.query(UserIntegration).filter(UserIntegration.user_id == u1.id).all()
    assert len(integrations) == 1
    creds = decrypt_integration_credentials(integrations[0].encrypted_credentials)
    assert creds["access_token"] == "goog-access-2"
    assert creds["refresh_token"] == "goog-refresh-1"


def test_google_oauth_open_redirect_and_exchange_failure(api_db, monkeypatch):
    client = TestClient(app)
    u1, h1 = _make_user(api_db, "sec@example.com")

    # Open redirect rejected
    bad_start = client.post(
        "/api/user-integrations/google_sheets/oauth/start",
        headers=h1,
        json={"redirect_after": "https://evil.example.com/phish"},
    )
    assert bad_start.status_code == 400

    # Invalid state rejected
    bad_cb = client.get(
        "/api/user-integrations/google_sheets/oauth/callback?code=c&state=nonexistent"
    )
    assert bad_cb.status_code == 400

    # Token exchange failure returns 502 without leaking secrets
    client.post("/api/user-integrations/google_sheets/oauth/start", headers=h1)
    state_row = api_db.query(OAuthState).filter(OAuthState.user_id == u1.id).first()

    from core.integrations.google_oauth import GoogleOAuthError

    def fail_exchange(code):
        raise GoogleOAuthError("Google token exchange failed")

    monkeypatch.setattr("api.routers.user_integrations.exchange_google_code", fail_exchange)
    fail_resp = client.get(
        f"/api/user-integrations/google_sheets/oauth/callback?code=bad&state={state_row.state_token}"
    )
    assert fail_resp.status_code == 502
