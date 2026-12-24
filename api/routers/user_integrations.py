"""User-level integration management and Google OAuth 2.0 endpoints."""

from datetime import datetime
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from api.deps import get_current_user, get_db
from config import settings
from core.integrations.credential_resolver import (
    CredentialResolver,
    IntegrationInactiveError,
    IntegrationNotFoundError,
)
from core.integrations.google_oauth import (
    GMAIL_SCOPES,
    GoogleOAuthError,
    build_google_auth_url,
    exchange_google_code,
    fetch_google_userinfo,
    validate_redirect_after,
)
from core.integrations.google_sheets_resources import (
    GoogleResourceError,
    list_spreadsheets,
    list_worksheets,
)
from core.integrations.provider_resources import (
    ProviderResourceError,
    list_provider_resources,
    test_provider_connection,
)
from core.security.outbound import (
    OutboundRequestError,
    _parse_http_url,
)
import ipaddress
from core.integrations.oauth_state import (
    OAuthStateError,
    consume_oauth_state,
    create_oauth_state,
)
from core.security.user_integration_encryption import (
    IntegrationEncryptionError,
    decrypt_integration_credentials,
    encrypt_integration_credentials,
)
from db.models import User, UserIntegration

router = APIRouter(prefix="/api/user-integrations", tags=["user-integrations"])


# ---------------------------------------------------------------------------
# Pydantic Schemas (never expose encrypted_credentials or raw secrets)
# ---------------------------------------------------------------------------

class UserIntegrationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    provider: str
    auth_type: str
    display_name: str
    external_account_id: Optional[str] = None
    status: str
    scopes: Optional[list[str]] = None
    metadata_json: Optional[dict[str, Any]] = None
    token_expires_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime


class ApiKeyIntegrationCreate(BaseModel):
    provider: Literal["n8n", "webhook", "slack", "notion", "github"]
    display_name: str = Field(..., min_length=1, max_length=255)
    endpoint_url: Optional[str] = Field(default=None, max_length=512)
    api_key: Optional[str] = Field(default=None, max_length=1024)
    webhook_secret: Optional[str] = Field(default=None, max_length=1024)
    webhook_auth_type: Optional[Literal["none", "bearer", "basic", "hmac_sha256", "api_key_header"]] = "none"


class OAuthStartRequest(BaseModel):
    redirect_after: Optional[str] = Field(default=None, max_length=512)
    include_drive_discovery: bool = False


class OAuthStartOut(BaseModel):
    auth_url: str


class IntegrationTestOut(BaseModel):
    ok: bool
    provider: str
    display_name: str


class ResourceListOut(BaseModel):
    resource_type: str
    items: list[dict[str, Any]]
    next_page_token: Optional[str] = None


def _get_owned_integration(db: Session, integration_id: int, user_id: int) -> UserIntegration:
    integration = (
        db.query(UserIntegration)
        .filter(
            UserIntegration.id == integration_id,
            UserIntegration.user_id == user_id,
        )
        .first()
    )
    if integration is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Integration not found",
        )
    return integration


# ---------------------------------------------------------------------------
# CRUD & API-Key Endpoints
# ---------------------------------------------------------------------------

@router.get("", response_model=list[UserIntegrationOut])
def list_user_integrations(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return (
        db.query(UserIntegration)
        .filter(UserIntegration.user_id == current_user.id)
        .order_by(UserIntegration.created_at.desc())
        .all()
    )


@router.get("/{integration_id}", response_model=UserIntegrationOut)
def get_user_integration(
    integration_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return _get_owned_integration(db, integration_id, current_user.id)


@router.delete("/{integration_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_user_integration(
    integration_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    integration = _get_owned_integration(db, integration_id, current_user.id)
    db.delete(integration)
    db.commit()
    return None


def _validate_endpoint_url_syntax(url: str) -> None:
    """Validate URL scheme and reject literal loopback/private/metadata hosts without requiring live DNS."""
    try:
        _, hostname, _, _ = _parse_http_url(url)
    except OutboundRequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Endpoint URL rejected ({exc.code})",
        ) from exc
    host = hostname.strip().lower().rstrip(".")
    if (
        host == "localhost"
        or host.endswith(".localhost")
        or host.endswith(".local")
        or host.endswith(".internal")
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Endpoint URL rejected (prohibited_destination)",
        )
    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        return
    if (
        not ip_obj.is_global
        or ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Endpoint URL rejected (prohibited_destination)",
        )


@router.post("/api-key", response_model=UserIntegrationOut, status_code=status.HTTP_201_CREATED)
def create_api_key_integration(
    payload: ApiKeyIntegrationCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    endpoint_url = (payload.endpoint_url or "").strip()
    api_key = (payload.api_key or "").strip()
    webhook_secret = (payload.webhook_secret or "").strip()

    if payload.provider in ("n8n", "webhook"):
        if not endpoint_url:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"endpoint_url is required for {payload.provider}",
            )
        _validate_endpoint_url_syntax(endpoint_url)
    elif payload.provider in ("notion", "github"):
        if not api_key:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"API token is required for {payload.provider}",
            )
    elif payload.provider == "slack":
        if not api_key and not endpoint_url:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Either a Slack Bot Token or Webhook URL is required",
            )
        if endpoint_url:
            _validate_endpoint_url_syntax(endpoint_url)

    credentials: dict[str, Any] = {}
    if api_key:
        credentials["api_key"] = api_key
    if webhook_secret:
        credentials["webhook_secret"] = webhook_secret
    if payload.provider == "slack" and endpoint_url:
        credentials["webhook_url"] = endpoint_url

    try:
        encrypted = encrypt_integration_credentials(credentials)
    except IntegrationEncryptionError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Integration encryption is not configured",
        ) from exc

    if payload.provider == "n8n":
        auth_type = "api_key"
        metadata: dict[str, Any] = {"endpoint_url": endpoint_url}
    elif payload.provider == "webhook":
        auth_type = "webhook_auth"
        metadata = {
            "endpoint_url": endpoint_url,
            "webhook_auth_type": payload.webhook_auth_type or "none",
        }
    elif payload.provider == "slack":
        auth_type = "bot_token" if api_key else "webhook"
        metadata = {"mode": "bot_token" if api_key else "webhook"}
    else:
        auth_type = "bearer_token"
        metadata = {}

    integration = UserIntegration(
        user_id=current_user.id,
        provider=payload.provider,
        auth_type=auth_type,
        display_name=payload.display_name,
        external_account_id=None,
        status="connected",
        encrypted_credentials=encrypted,
        metadata_json=metadata,
    )
    db.add(integration)
    db.commit()
    db.refresh(integration)
    return integration


@router.post("/{integration_id}/test", response_model=IntegrationTestOut)
def test_user_integration(
    integration_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    integration = _get_owned_integration(db, integration_id, current_user.id)

    try:
        creds = CredentialResolver.resolve_for_user(db, integration.id, current_user.id)
    except (IntegrationNotFoundError, IntegrationInactiveError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    if integration.provider in ("google_sheets", "gmail"):
        try:
            userinfo = fetch_google_userinfo(creds["access_token"])
        except GoogleOAuthError as exc:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
        return IntegrationTestOut(
            ok=True,
            provider=integration.provider,
            display_name=userinfo.get("email", integration.display_name),
        )

    try:
        resolved_name = test_provider_connection(
            integration.provider,
            creds,
            integration.metadata_json,
            display_name=integration.display_name,
        )
    except ProviderResourceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    return IntegrationTestOut(
        ok=True,
        provider=integration.provider,
        display_name=resolved_name,
    )


@router.get("/{integration_id}/resources", response_model=ResourceListOut)
def list_integration_resources(
    integration_id: int,
    resource_type: str = Query(..., min_length=1),
    parent_id: Optional[str] = Query(default=None),
    query: Optional[str] = Query(default=None),
    page_token: Optional[str] = Query(default=None),
    page_size: int = Query(default=50, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    integration = _get_owned_integration(db, integration_id, current_user.id)

    if integration.provider == "google_sheets":
        if resource_type not in ("spreadsheets", "worksheets"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unsupported resource_type '{resource_type}'",
            )
        if resource_type == "worksheets" and (not parent_id or not parent_id.strip()):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="parent_id is required for worksheet discovery",
            )

    try:
        creds = CredentialResolver.resolve_for_user(db, integration.id, current_user.id)
    except (IntegrationNotFoundError, IntegrationInactiveError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    if integration.provider == "google_sheets":
        try:
            if resource_type == "spreadsheets":
                result = list_spreadsheets(
                    creds["access_token"],
                    query=query,
                    page_token=page_token,
                    page_size=page_size,
                )
            else:
                result = list_worksheets(creds["access_token"], parent_id or "")
        except GoogleResourceError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

        return ResourceListOut(
            resource_type=resource_type,
            items=result["items"],
            next_page_token=result.get("next_page_token"),
        )

    try:
        result = list_provider_resources(
            integration.provider,
            creds,
            resource_type=resource_type,
            parent_id=parent_id,
            query=query,
            page_size=page_size,
        )
    except ProviderResourceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    return ResourceListOut(
        resource_type=resource_type,
        items=result["items"],
        next_page_token=result.get("next_page_token"),
    )


# ---------------------------------------------------------------------------
# Google OAuth 2.0 Endpoints
# ---------------------------------------------------------------------------

@router.post("/google_sheets/oauth/start", response_model=OAuthStartOut)
def start_google_sheets_oauth(
    payload: Optional[OAuthStartRequest] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        redirect_after = validate_redirect_after(
            payload.redirect_after if payload else None
        )
        state = create_oauth_state(
            db,
            user_id=current_user.id,
            provider="google_sheets",
            redirect_after=redirect_after,
        )
        auth_url = build_google_auth_url(
            state.state_token,
            include_drive_discovery=payload.include_drive_discovery if payload else False,
        )
    except GoogleOAuthError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return OAuthStartOut(auth_url=auth_url)


@router.get("/google_sheets/oauth/callback")
def google_sheets_oauth_callback(
    code: str = Query(..., min_length=1),
    state: str = Query(..., min_length=1),
    db: Session = Depends(get_db),
):
    try:
        oauth_state = consume_oauth_state(
            db,
            state_token=state,
            expected_provider="google_sheets",
        )
    except OAuthStateError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    try:
        token_data = exchange_google_code(code)
        userinfo = fetch_google_userinfo(token_data["access_token"])
    except GoogleOAuthError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    existing = (
        db.query(UserIntegration)
        .filter(
            UserIntegration.user_id == oauth_state.user_id,
            UserIntegration.provider == "google_sheets",
            UserIntegration.external_account_id == userinfo["sub"],
        )
        .first()
    )

    new_credentials: dict[str, Any] = {"access_token": token_data["access_token"]}
    if token_data.get("refresh_token"):
        new_credentials["refresh_token"] = token_data["refresh_token"]
    elif existing is not None:
        try:
            old_creds = decrypt_integration_credentials(existing.encrypted_credentials)
            if old_creds.get("refresh_token"):
                new_credentials["refresh_token"] = old_creds["refresh_token"]
        except IntegrationEncryptionError:
            pass

    try:
        encrypted = encrypt_integration_credentials(new_credentials)
    except IntegrationEncryptionError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Integration encryption is not configured",
        ) from exc

    if existing is not None:
        existing.display_name = userinfo["email"]
        existing.status = "connected"
        existing.encrypted_credentials = encrypted
        existing.token_expires_at = token_data.get("expires_at")
        existing.scopes = token_data.get("scopes")
        existing.metadata_json = {"email": userinfo["email"]}
    else:
        integration = UserIntegration(
            user_id=oauth_state.user_id,
            provider="google_sheets",
            auth_type="oauth2",
            display_name=userinfo["email"],
            external_account_id=userinfo["sub"],
            status="connected",
            encrypted_credentials=encrypted,
            token_expires_at=token_data.get("expires_at"),
            scopes=token_data.get("scopes"),
            metadata_json={"email": userinfo["email"]},
        )
        db.add(integration)

    db.commit()

    target = oauth_state.redirect_after or "/integrations?connected=google_sheets"
    if target.startswith("/"):
        target = f"{settings.FRONTEND_APP_URL.rstrip('/')}{target}"
    return RedirectResponse(url=target, status_code=status.HTTP_302_FOUND)


# ---------------------------------------------------------------------------
# Gmail OAuth 2.0 Endpoints
# ---------------------------------------------------------------------------

@router.post("/gmail/oauth/start", response_model=OAuthStartOut)
def start_gmail_oauth(
    payload: Optional[OAuthStartRequest] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        redirect_after = validate_redirect_after(
            payload.redirect_after if payload else None,
            default_target="/integrations?connected=gmail",
        )
        state = create_oauth_state(
            db,
            user_id=current_user.id,
            provider="gmail",
            redirect_after=redirect_after,
        )
        auth_url = build_google_auth_url(
            state.state_token,
            scopes=GMAIL_SCOPES,
            redirect_uri=settings.GMAIL_OAUTH_REDIRECT_URI,
        )
    except GoogleOAuthError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return OAuthStartOut(auth_url=auth_url)


@router.get("/gmail/oauth/callback")
def gmail_oauth_callback(
    code: str = Query(..., min_length=1),
    state: str = Query(..., min_length=1),
    db: Session = Depends(get_db),
):
    try:
        oauth_state = consume_oauth_state(
            db,
            state_token=state,
            expected_provider="gmail",
        )
    except OAuthStateError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    try:
        token_data = exchange_google_code(
            code,
            redirect_uri=settings.GMAIL_OAUTH_REDIRECT_URI,
            default_scopes=GMAIL_SCOPES,
        )
        userinfo = fetch_google_userinfo(token_data["access_token"])
    except GoogleOAuthError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    existing = (
        db.query(UserIntegration)
        .filter(
            UserIntegration.user_id == oauth_state.user_id,
            UserIntegration.provider == "gmail",
            UserIntegration.external_account_id == userinfo["sub"],
        )
        .first()
    )

    new_credentials: dict[str, Any] = {"access_token": token_data["access_token"]}
    if token_data.get("refresh_token"):
        new_credentials["refresh_token"] = token_data["refresh_token"]
    elif existing is not None:
        try:
            old_creds = decrypt_integration_credentials(existing.encrypted_credentials)
            if old_creds.get("refresh_token"):
                new_credentials["refresh_token"] = old_creds["refresh_token"]
        except IntegrationEncryptionError:
            pass

    try:
        encrypted = encrypt_integration_credentials(new_credentials)
    except IntegrationEncryptionError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Integration encryption is not configured",
        ) from exc

    if existing is not None:
        existing.display_name = userinfo["email"]
        existing.status = "connected"
        existing.encrypted_credentials = encrypted
        existing.token_expires_at = token_data.get("expires_at")
        existing.scopes = token_data.get("scopes")
        existing.metadata_json = {"email": userinfo["email"]}
    else:
        integration = UserIntegration(
            user_id=oauth_state.user_id,
            provider="gmail",
            auth_type="oauth2",
            display_name=userinfo["email"],
            external_account_id=userinfo["sub"],
            status="connected",
            encrypted_credentials=encrypted,
            token_expires_at=token_data.get("expires_at"),
            scopes=token_data.get("scopes"),
            metadata_json={"email": userinfo["email"]},
        )
        db.add(integration)

    db.commit()

    target = oauth_state.redirect_after or "/integrations?connected=gmail"
    if target.startswith("/"):
        target = f"{settings.FRONTEND_APP_URL.rstrip('/')}{target}"
    return RedirectResponse(url=target, status_code=status.HTTP_302_FOUND)
