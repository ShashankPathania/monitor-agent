"""Google Drive & Google Sheets resource discovery service."""

from typing import Any, Optional
import httpx


GOOGLE_DRIVE_FILES_URL = "https://www.googleapis.com/drive/v3/files"
GOOGLE_SHEETS_API_BASE = "https://sheets.googleapis.com/v4/spreadsheets"
SPREADSHEET_MIME_TYPE = "application/vnd.google-apps.spreadsheet"


class GoogleResourceError(Exception):
    """Sanitized error raised during Google resource discovery."""

    def __init__(self, detail: str, status_code: int = 502) -> None:
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code


def _handle_google_response_error(resp: httpx.Response, resource_label: str) -> None:
    if resp.status_code == 401:
        raise GoogleResourceError(
            "Google authorization expired or invalid; please reconnect",
            status_code=401,
        )
    if resp.status_code == 403:
        raise GoogleResourceError(
            f"Google account lacks permission to access {resource_label}",
            status_code=403,
        )
    if resp.status_code == 404:
        raise GoogleResourceError(
            f"Requested {resource_label} was not found",
            status_code=404,
        )
    if resp.status_code == 429:
        raise GoogleResourceError(
            "Google API rate limit exceeded; please retry later",
            status_code=429,
        )
    raise GoogleResourceError(
        f"Google API error while fetching {resource_label}",
        status_code=502,
    )


def list_spreadsheets(
    access_token: str,
    *,
    query: Optional[str] = None,
    page_token: Optional[str] = None,
    page_size: int = 50,
    client: Optional[httpx.Client] = None,
) -> dict[str, Any]:
    """List Google Sheets files accessible to the connected Google account."""
    q_parts = [f"mimeType='{SPREADSHEET_MIME_TYPE}'", "trashed=false"]
    if query and query.strip():
        escaped = query.strip().replace("\\", "\\\\").replace("'", "\\'")
        q_parts.append(f"name contains '{escaped}'")

    params: dict[str, Any] = {
        "q": " and ".join(q_parts),
        "fields": "nextPageToken,files(id,name,mimeType,modifiedTime)",
        "pageSize": min(max(page_size, 1), 100),
    }
    if page_token:
        params["pageToken"] = page_token

    headers = {"Authorization": f"Bearer {access_token}"}

    try:
        if client is not None:
            resp = client.get(GOOGLE_DRIVE_FILES_URL, params=params, headers=headers)
        else:
            with httpx.Client(timeout=15.0) as owned_client:
                resp = owned_client.get(GOOGLE_DRIVE_FILES_URL, params=params, headers=headers)
    except httpx.HTTPError as exc:
        raise GoogleResourceError(
            "Failed to contact Google Drive API", status_code=502
        ) from exc

    if resp.status_code != 200:
        _handle_google_response_error(resp, "spreadsheets")

    data = resp.json()
    items = [
        {
            "id": f.get("id"),
            "name": f.get("name"),
            "mime_type": f.get("mimeType"),
            "modified_time": f.get("modifiedTime"),
        }
        for f in data.get("files", [])
        if f.get("id")
    ]
    return {
        "items": items,
        "next_page_token": data.get("nextPageToken"),
    }


def list_worksheets(
    access_token: str,
    spreadsheet_id: str,
    *,
    client: Optional[httpx.Client] = None,
) -> dict[str, Any]:
    """List worksheets/tabs for a specific Google Spreadsheet."""
    if not spreadsheet_id or not spreadsheet_id.strip():
        raise GoogleResourceError("spreadsheet_id is required", status_code=400)

    url = f"{GOOGLE_SHEETS_API_BASE}/{spreadsheet_id.strip()}"
    params = {
        "fields": "spreadsheetId,properties.title,sheets(properties(sheetId,title,index,gridProperties(rowCount,columnCount)))"
    }
    headers = {"Authorization": f"Bearer {access_token}"}

    try:
        if client is not None:
            resp = client.get(url, params=params, headers=headers)
        else:
            with httpx.Client(timeout=15.0) as owned_client:
                resp = owned_client.get(url, params=params, headers=headers)
    except httpx.HTTPError as exc:
        raise GoogleResourceError(
            "Failed to contact Google Sheets API", status_code=502
        ) from exc

    if resp.status_code != 200:
        _handle_google_response_error(resp, "worksheets")

    data = resp.json()
    items = []
    for sheet in data.get("sheets", []):
        props = sheet.get("properties") or {}
        grid = props.get("gridProperties") or {}
        items.append(
            {
                "sheet_id": props.get("sheetId"),
                "title": props.get("title"),
                "index": props.get("index"),
                "row_count": grid.get("rowCount"),
                "column_count": grid.get("columnCount"),
            }
        )
    return {
        "items": items,
        "next_page_token": None,
    }
