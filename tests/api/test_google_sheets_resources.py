from datetime import datetime, timedelta
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy.orm import sessionmaker

from api.auth.service import create_access_token, hash_password
from api.deps import get_db
from api.main import app
from core.integrations.google_sheets_resources import (
    GoogleResourceError,
    list_spreadsheets,
    list_worksheets,
)
from core.integrations.token_refresh import (
    RefreshedToken,
    register_refresh_adapter,
    unregister_refresh_adapter,
)
from core.security.user_integration_encryption import encrypt_integration_credentials
from db.base import Base, create_database_engine
from db.models import User, UserIntegration


@pytest.fixture(autouse=True)
def encryption_env(monkeypatch):
    monkeypatch.setenv("USER_INTEGRATION_ENCRYPTION_KEY", Fernet.generate_key().decode("utf-8"))


@pytest.fixture()
def api_db(tmp_path):
    db_file = tmp_path / "test_gs_resources.db"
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


def _make_user_with_google(session, email="gs@example.com", expires_delta=timedelta(hours=1)):
    user = User(
        email=email,
        hashed_password=hash_password("StrongPass123!"),
        role="user",
        is_active=True,
    )
    session.add(user)
    session.commit()
    session.refresh(user)

    integration = UserIntegration(
        user_id=user.id,
        provider="google_sheets",
        auth_type="oauth2",
        display_name=email,
        external_account_id=f"sub-{user.id}",
        status="connected",
        encrypted_credentials=encrypt_integration_credentials(
            {"access_token": "secret-access-token", "refresh_token": "secret-refresh-token"}
        ),
        token_expires_at=datetime.utcnow() + expires_delta,
        scopes=[
            "openid",
            "https://www.googleapis.com/auth/userinfo.email",
            "https://www.googleapis.com/auth/spreadsheets",
            "https://www.googleapis.com/auth/drive.metadata.readonly",
        ],
    )
    session.add(integration)
    session.commit()
    session.refresh(integration)

    token = create_access_token({"sub": str(user.id), "email": user.email, "role": user.role})
    return user, integration, {"Authorization": f"Bearer {token}"}


def test_list_spreadsheets_pagination_filtering_and_empty():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer tok-1"
        q = request.url.params.get("q", "")
        page_token = request.url.params.get("pageToken")
        if "Empty" in q:
            return httpx.Response(200, json={"files": []})
        if page_token == "page-2":
            return httpx.Response(
                200,
                json={
                    "files": [
                        {
                            "id": "sheet-2",
                            "name": "Budget 2026",
                            "mimeType": "application/vnd.google-apps.spreadsheet",
                            "modifiedTime": "2026-12-02T10:00:00Z",
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "nextPageToken": "page-2",
                "files": [
                    {
                        "id": "sheet-1",
                        "name": "Pricing Tracker",
                        "mimeType": "application/vnd.google-apps.spreadsheet",
                        "modifiedTime": "2026-12-01T10:00:00Z",
                    }
                ],
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    p1 = list_spreadsheets("tok-1", query="Budget", client=client)
    assert len(p1["items"]) == 1
    assert p1["items"][0]["id"] == "sheet-1"
    assert p1["next_page_token"] == "page-2"

    p2 = list_spreadsheets("tok-1", page_token="page-2", client=client)
    assert len(p2["items"]) == 1
    assert p2["items"][0]["name"] == "Budget 2026"
    assert p2["next_page_token"] is None

    empty = list_spreadsheets("tok-1", query="Empty", client=client)
    assert empty == {"items": [], "next_page_token": None}


def test_list_worksheets_metadata():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "spreadsheetId": "sheet-1",
                "sheets": [
                    {
                        "properties": {
                            "sheetId": 0,
                            "title": "Prices",
                            "index": 0,
                            "gridProperties": {"rowCount": 1000, "columnCount": 26},
                        }
                    },
                    {
                        "properties": {
                            "sheetId": 123,
                            "title": "Archive",
                            "index": 1,
                            "gridProperties": {"rowCount": 500, "columnCount": 10},
                        }
                    },
                ],
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    res = list_worksheets("tok-1", "sheet-1", client=client)
    assert len(res["items"]) == 2
    assert res["items"][0] == {
        "sheet_id": 0,
        "title": "Prices",
        "index": 0,
        "row_count": 1000,
        "column_count": 26,
    }


@pytest.mark.parametrize("status_code", [401, 403, 404, 429])
def test_google_api_error_mapping_no_secret_leak(status_code):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, json={"error": "raw_secret_provider_detail"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(GoogleResourceError) as exc_info:
        list_spreadsheets("tok-secret-123", client=client)
    assert exc_info.value.status_code == status_code
    assert "raw_secret_provider_detail" not in exc_info.value.detail
    assert "tok-secret-123" not in exc_info.value.detail


def test_resources_endpoint_validation_cross_user_and_refresh(api_db, monkeypatch):
    client = TestClient(app)
    _, integ1, h1 = _make_user_with_google(api_db, "u1@example.com", expires_delta=timedelta(seconds=30))
    _, _, h2 = _make_user_with_google(api_db, "u2@example.com")

    # Cross-user access rejected
    cross = client.get(
        f"/api/user-integrations/{integ1.id}/resources?resource_type=spreadsheets",
        headers=h2,
    )
    assert cross.status_code == 404

    # Unsupported resource_type
    bad_type = client.get(
        f"/api/user-integrations/{integ1.id}/resources?resource_type=folders",
        headers=h1,
    )
    assert bad_type.status_code == 400

    # Missing parent_id for worksheets
    missing_parent = client.get(
        f"/api/user-integrations/{integ1.id}/resources?resource_type=worksheets",
        headers=h1,
    )
    assert missing_parent.status_code == 400

    # Near-expiry token triggers refresh before calling list_spreadsheets
    class DummyAdapter:
        def refresh(self, credentials):
            return RefreshedToken(
                access_token="refreshed-access-token",
                expires_at=datetime.utcnow() + timedelta(hours=1),
            )

    register_refresh_adapter("google_sheets", DummyAdapter())
    try:
        monkeypatch.setattr(
            "api.routers.user_integrations.list_spreadsheets",
            lambda token, **kwargs: {
                "items": [{"id": "s1", "name": "Sheet 1", "mime_type": "application/vnd.google-apps.spreadsheet", "modified_time": None}],
                "next_page_token": None,
            } if token == "refreshed-access-token" else {"items": [], "next_page_token": None},
        )
        ok_resp = client.get(
            f"/api/user-integrations/{integ1.id}/resources?resource_type=spreadsheets",
            headers=h1,
        )
        assert ok_resp.status_code == 200
        body = ok_resp.json()
        assert body["items"][0]["id"] == "s1"
        assert "refreshed-access-token" not in ok_resp.text
        assert "secret-refresh-token" not in ok_resp.text
    finally:
        from core.integrations.google_oauth import GoogleTokenRefreshAdapter
        register_refresh_adapter("google_sheets", GoogleTokenRefreshAdapter())
