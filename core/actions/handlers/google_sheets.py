"""Google Sheets action handler using user-level OAuth credentials."""

import re
from typing import Any, Optional
from urllib.parse import quote
import httpx

from core.actions.base import ActionHandler, ActionResult, ProposedAction
from core.integrations.credential_resolver import (
    CredentialResolver,
    IntegrationInactiveError,
    IntegrationNotFoundError,
)
from core.integrations.token_refresh import TokenRefreshError
from db.models import UserIntegration


GOOGLE_SHEETS_API_BASE = "https://sheets.googleapis.com/v4/spreadsheets"
SUPPORTED_OPERATIONS = ("append_rows", "update_range", "create_header")
_SIMPLE_SHEET_NAME_RE = re.compile(r"^[A-Za-z0-9_]+$")


def _format_sheet_a1_ref(worksheet_name: str, cell_range: str) -> str:
    """Format a Google Sheets A1 range, quoting worksheet names when needed."""
    name = worksheet_name.strip()
    if len(name) >= 2 and name.startswith("'") and name.endswith("'"):
        name = name[1:-1].replace("''", "'")
    if _SIMPLE_SHEET_NAME_RE.match(name):
        return f"{name}!{cell_range}"
    escaped = name.replace("'", "''")
    return f"'{escaped}'!{cell_range}"


def _normalize_values(values: Any, operation: str) -> list[list[Any]]:
    """Normalize 1D or 2D row values into Google Sheets API 2D ValueRange format."""
    if not isinstance(values, list) or len(values) == 0:
        raise ValueError(f"values must be a non-empty list for {operation}")

    if any(isinstance(item, list) for item in values):
        if not all(isinstance(row, list) and len(row) > 0 for row in values):
            raise ValueError(
                f"Each row in values must be a non-empty list for {operation}"
            )
        for row in values:
            if any(isinstance(cell, (list, dict)) for cell in row):
                raise ValueError(
                    f"Cell values must be scalar primitives for {operation}"
                )
        return [list(row) for row in values]

    if any(isinstance(item, dict) for item in values):
        raise ValueError(f"Row cells must be scalar primitives for {operation}")

    return [list(values)]


class GoogleSheetsActionHandler(ActionHandler):
    name = "google_sheets"
    risk_score = 0.3

    def __init__(self, client: Optional[httpx.Client] = None) -> None:
        self._client = client

    def propose(self, context: dict) -> list[ProposedAction]:
        return []

    def _fail(self, message: str) -> ActionResult:
        return ActionResult(type=self.name, success=False, message=message)

    def execute(self, action: ProposedAction, context: Optional[dict] = None) -> ActionResult:
        context = context or {}
        payload = action.payload or {}
        db = context.get("db")
        authorized_user_id = context.get("authorized_user_id")

        if db is None or authorized_user_id is None:
            return self._fail(
                "Missing trusted execution context (db or authorized_user_id)"
            )

        integration_id = payload.get("integration_id")
        operation = payload.get("operation", "append_rows")
        spreadsheet_id = (payload.get("spreadsheet_id") or "").strip()
        worksheet_name = (payload.get("worksheet_name") or "").strip()

        if not isinstance(integration_id, int) or integration_id <= 0:
            return self._fail("Valid integration_id is required")
        if operation not in SUPPORTED_OPERATIONS:
            return self._fail(f"Unsupported Google Sheets operation: {operation}")
        if not spreadsheet_id:
            return self._fail("spreadsheet_id is required")
        if not worksheet_name:
            return self._fail("worksheet_name is required")

        # Verify ownership and provider before resolving credentials.
        integration = (
            db.query(UserIntegration)
            .filter(
                UserIntegration.id == integration_id,
                UserIntegration.user_id == authorized_user_id,
            )
            .first()
        )
        if integration is None:
            return self._fail("Google Sheets integration not found for workflow owner")
        if integration.provider != "google_sheets":
            return self._fail(
                f"Integration {integration_id} is not a google_sheets connection"
            )

        try:
            creds = CredentialResolver.resolve_for_user(
                db, integration_id, authorized_user_id
            )
        except (IntegrationNotFoundError, IntegrationInactiveError, TokenRefreshError) as exc:
            return self._fail(str(exc))

        access_token = creds.get("access_token")
        if not access_token:
            return self._fail("Missing Google access token")

        try:
            normalized_rows = _normalize_values(payload.get("values"), operation)
        except ValueError as exc:
            return self._fail(str(exc))

        encoded_sheet_id = quote(spreadsheet_id, safe="")

        if operation == "append_rows":
            a1_ref = _format_sheet_a1_ref(worksheet_name, "A1")
            encoded_range = quote(a1_ref, safe="!'")
            url = f"{GOOGLE_SHEETS_API_BASE}/{encoded_sheet_id}/values/{encoded_range}:append"
            method = "POST"
            body = {"values": normalized_rows}
        elif operation == "update_range":
            cell_range = (payload.get("range") or "").strip()
            if not cell_range:
                return self._fail("range is required for update_range")
            if "!" in cell_range:
                sheet_part, range_part = cell_range.rsplit("!", 1)
                a1_ref = _format_sheet_a1_ref(sheet_part or worksheet_name, range_part.strip())
            else:
                a1_ref = _format_sheet_a1_ref(worksheet_name, cell_range)
            encoded_range = quote(a1_ref, safe="!'")
            url = f"{GOOGLE_SHEETS_API_BASE}/{encoded_sheet_id}/values/{encoded_range}"
            method = "PUT"
            body = {"values": normalized_rows}
        else:  # create_header
            a1_ref = _format_sheet_a1_ref(worksheet_name, "A1")
            encoded_range = quote(a1_ref, safe="!'")
            url = f"{GOOGLE_SHEETS_API_BASE}/{encoded_sheet_id}/values/{encoded_range}"
            method = "PUT"
            body = {"values": [normalized_rows[0]]}

        headers = {"Authorization": f"Bearer {access_token}"}
        params = {"valueInputOption": "USER_ENTERED"}

        try:
            if self._client is not None:
                resp = self._client.request(
                    method, url, params=params, json=body, headers=headers
                )
            else:
                with httpx.Client(timeout=15.0) as client:
                    resp = client.request(
                        method, url, params=params, json=body, headers=headers
                    )
        except httpx.HTTPError:
            return self._fail("Failed to contact Google Sheets API")

        if resp.status_code not in (200, 201):
            return self._fail(f"Google Sheets API returned HTTP {resp.status_code}")

        data = resp.json() if resp.content else {}
        updates = data.get("updates") if isinstance(data.get("updates"), dict) else data
        return ActionResult(
            type=self.name,
            success=True,
            message=f"Google Sheets {operation} succeeded",
            output={
                "operation": operation,
                "spreadsheet_id": spreadsheet_id,
                "worksheet_name": worksheet_name,
                "updated_range": updates.get("updatedRange"),
                "updated_rows": updates.get("updatedRows"),
                "updated_cells": updates.get("updatedCells"),
            },
        )
