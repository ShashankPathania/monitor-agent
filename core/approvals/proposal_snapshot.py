"""Signed, versioned snapshots for approval-gated actions."""

import hashlib
import hmac
import json
import math
from typing import Any

from core.actions.base import ActionHandler, ProposedAction
from core.security.site_encryption import decrypt_site_token, encrypt_site_token, resolve_token
from db.models import ActionExecution, ApprovalRequest

SNAPSHOT_VERSION = 1
_COMMON_SECRET_FIELDS = {
    "access_token",
    "api_key",
    "authorization",
    "client_secret",
    "password",
    "refresh_token",
    "secret",
    "token",
}
_ACTION_SECRET_FIELDS = {
    "slack": {"webhook"},
    "webhook": {"url"},
    "n8n": {"url"},
}
_SNAPSHOT_KEYS = {
    "version",
    "handler",
    "handler_schema_version",
    "risk_score",
    "description",
    "payload",
    "credentials",
}


class ProposalSnapshotError(ValueError):
    """Raised when an approval proposal cannot be safely verified or loaded."""


def _canonical_json(value: Any) -> str:
    try:
        return json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError):
        raise ProposalSnapshotError("Approval proposal is invalid or outdated") from None


def _is_secret_field(action_type: str, field: str) -> bool:
    normalized = field.lower()
    return (
        normalized in _COMMON_SECRET_FIELDS
        or normalized in _ACTION_SECRET_FIELDS.get(action_type, set())
    )


def _pointer_part(value: str) -> str:
    return value.replace("~", "~0").replace("/", "~1")


def _prepare_payload(
    value: Any,
    action_type: str,
    site_id: int | None,
    *,
    path: str = "",
) -> tuple[Any, Any, dict[str, str]]:
    credentials: dict[str, str] = {}
    if isinstance(value, dict):
        snapshot_value = {}
        display_value = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise ProposalSnapshotError("Approval proposal is invalid or outdated")
            item_path = f"{path}/{_pointer_part(key)}"
            if _is_secret_field(action_type, key):
                if not isinstance(item, str):
                    raise ProposalSnapshotError("Approval proposal is invalid or outdated")
                if site_id is None and item:
                    raise ProposalSnapshotError("Approval credentials require a monitor")
                if item:
                    try:
                        plaintext = resolve_token(site_id, item)
                        credentials[item_path] = encrypt_site_token(site_id, plaintext)
                    except Exception:
                        raise ProposalSnapshotError(
                            "Approval credentials could not be protected"
                        ) from None
                display_value[key] = "[redacted]" if item else ""
                continue

            safe_item, shown_item, nested_credentials = _prepare_payload(
                item, action_type, site_id, path=item_path
            )
            snapshot_value[key] = safe_item
            display_value[key] = shown_item
            credentials.update(nested_credentials)
        return snapshot_value, display_value, credentials

    if isinstance(value, list):
        snapshot_items = []
        display_items = []
        for index, item in enumerate(value):
            item_path = f"{path}/{index}"
            safe_item, shown_item, nested_credentials = _prepare_payload(
                item, action_type, site_id, path=item_path
            )
            snapshot_items.append(safe_item)
            display_items.append(shown_item)
            credentials.update(nested_credentials)
        return snapshot_items, display_items, credentials

    if value is None or isinstance(value, (str, bool, int)):
        return value, value, credentials
    if isinstance(value, float) and math.isfinite(value):
        return value, value, credentials
    raise ProposalSnapshotError("Approval proposal is invalid or outdated")


def _signature_payload(request: ApprovalRequest) -> dict[str, Any]:
    return {
        "approval_id": request.id,
        "site_id": request.site_id,
        "change_id": request.change_id,
        "user_id": request.user_id,
        "run_id": request.run_id,
        "action_type": request.action_type,
        "snapshot": request.proposal_snapshot,
    }


def _sign(request: ApprovalRequest) -> str:
    from config import settings

    key = settings.SECRET_KEY
    if not isinstance(key, str) or not key.strip():
        raise ProposalSnapshotError("Approval signing key is not configured")
    return hmac.new(
        key.encode("utf-8"),
        _canonical_json(_signature_payload(request)).encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _sign_execution(execution: ActionExecution) -> str:
    from config import settings

    key = settings.SECRET_KEY
    if not isinstance(key, str) or not key.strip():
        raise ProposalSnapshotError("Approval signing key is not configured")
    signed = {
        "idempotency_key": execution.idempotency_key,
        "run_id": execution.run_id,
        "site_id": execution.site_id,
        "change_id": execution.change_id,
        "action_type": execution.action_type,
        "retry_context": execution.retry_context,
        "snapshot": execution.proposal_snapshot,
    }
    return hmac.new(
        key.encode("utf-8"),
        _canonical_json(signed).encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _build_snapshot(
    proposal: ProposedAction,
    handler: ActionHandler,
    site_id: int | None,
) -> dict[str, Any]:
    handler_schema_version = getattr(handler, "approval_schema_version", None)
    if (
        not isinstance(proposal.payload, dict)
        or proposal.type != handler.name
        or not isinstance(proposal.description, str)
        or isinstance(proposal.risk_score, bool)
        or not isinstance(proposal.risk_score, (int, float))
        or not math.isfinite(proposal.risk_score)
        or not 0 <= proposal.risk_score <= 1
        or isinstance(handler_schema_version, bool)
        or not isinstance(handler_schema_version, int)
        or handler_schema_version < 1
    ):
        raise ProposalSnapshotError("Approval proposal is invalid or outdated")

    safe_payload, _, credentials = _prepare_payload(
        proposal.payload, proposal.type, site_id
    )
    snapshot = {
        "version": SNAPSHOT_VERSION,
        "handler": handler.name,
        "handler_schema_version": handler_schema_version,
        "risk_score": float(proposal.risk_score),
        "description": proposal.description,
        "payload": safe_payload,
        "credentials": credentials,
    }
    _canonical_json(snapshot)
    return snapshot


def _restore_proposal(
    snapshot: dict[str, Any], action_type: str, handler: ActionHandler, site_id: int | None
) -> ProposedAction:
    try:
        payload = json.loads(_canonical_json(snapshot["payload"]))
        credentials = snapshot["credentials"]
        for path, ciphertext in credentials.items():
            if not isinstance(path, str) or not isinstance(ciphertext, str) or site_id is None:
                raise ProposalSnapshotError("Approval proposal is invalid or outdated")
            parts = path.split("/")[1:]
            if not parts:
                raise ProposalSnapshotError("Approval proposal is invalid or outdated")
            current = payload
            for encoded_part in parts[:-1]:
                part = encoded_part.replace("~1", "/").replace("~0", "~")
                if isinstance(current, list):
                    current = current[int(part)]
                else:
                    current = current[part]
            final_part = parts[-1].replace("~1", "/").replace("~0", "~")
            if not isinstance(current, dict) or final_part in current:
                raise ProposalSnapshotError("Approval proposal is invalid or outdated")
            if not _is_secret_field(action_type, final_part):
                raise ProposalSnapshotError("Approval proposal is invalid or outdated")
            current[final_part] = decrypt_site_token(site_id, ciphertext)
        _canonical_json(payload)
    except ProposalSnapshotError:
        raise
    except Exception:
        raise ProposalSnapshotError("Approval proposal is invalid or outdated") from None

    return ProposedAction(
        type=handler.name,
        risk_score=float(snapshot["risk_score"]),
        payload=payload,
        description=snapshot["description"],
    )


def attach_proposal_snapshot(
    db,
    request: ApprovalRequest,
    proposal: ProposedAction,
    handler: ActionHandler,
) -> None:
    if proposal.type != request.action_type:
        raise ProposalSnapshotError("Approval proposal is invalid or outdated")
    snapshot = _build_snapshot(proposal, handler, request.site_id)
    request.payload = snapshot["payload"]
    request.proposal_snapshot = snapshot
    db.flush()
    request.proposal_signature = _sign(request)


def attach_execution_proposal_snapshot(
    db,
    execution: ActionExecution,
    proposal: ProposedAction,
    handler: ActionHandler,
) -> None:
    snapshot = _build_snapshot(proposal, handler, execution.site_id)
    execution.proposal_snapshot = snapshot
    db.flush()
    execution.proposal_signature = _sign_execution(execution)


def load_execution_proposal(
    execution: ActionExecution, handler: ActionHandler
) -> ProposedAction:
    snapshot = execution.proposal_snapshot
    signature = execution.proposal_signature
    if (
        not isinstance(snapshot, dict)
        or set(snapshot) != _SNAPSHOT_KEYS
        or not isinstance(signature, str)
        or len(signature) != 64
        or any(character not in "0123456789abcdef" for character in signature)
        or isinstance(snapshot.get("version"), bool)
        or not isinstance(snapshot.get("version"), int)
        or snapshot.get("version") != SNAPSHOT_VERSION
        or snapshot.get("handler") != handler.name
        or isinstance(snapshot.get("handler_schema_version"), bool)
        or not isinstance(snapshot.get("handler_schema_version"), int)
        or snapshot.get("handler_schema_version")
        != getattr(handler, "approval_schema_version", None)
        or not isinstance(snapshot.get("payload"), dict)
        or not isinstance(snapshot.get("credentials"), dict)
        or not isinstance(snapshot.get("description"), str)
        or not isinstance(snapshot.get("risk_score"), (int, float))
        or isinstance(snapshot.get("risk_score"), bool)
        or not math.isfinite(snapshot.get("risk_score"))
        or not 0 <= snapshot.get("risk_score") <= 1
    ):
        raise ProposalSnapshotError("Approval proposal is invalid or outdated")
    if not hmac.compare_digest(signature, _sign_execution(execution)):
        raise ProposalSnapshotError("Approval proposal is invalid or outdated")
    return _restore_proposal(snapshot, handler.name, handler, execution.site_id)


def load_approved_proposal(
    request: ApprovalRequest,
    handler: ActionHandler,
) -> ProposedAction:
    snapshot = request.proposal_snapshot
    signature = request.proposal_signature
    if (
        not isinstance(snapshot, dict)
        or set(snapshot) != _SNAPSHOT_KEYS
        or not isinstance(signature, str)
        or len(signature) != 64
        or any(character not in "0123456789abcdef" for character in signature)
        or isinstance(snapshot.get("version"), bool)
        or not isinstance(snapshot.get("version"), int)
        or snapshot.get("version") != SNAPSHOT_VERSION
        or snapshot.get("handler") != request.action_type
        or request.action_type != handler.name
        or isinstance(snapshot.get("handler_schema_version"), bool)
        or not isinstance(snapshot.get("handler_schema_version"), int)
        or snapshot.get("handler_schema_version") < 1
        or snapshot.get("handler_schema_version")
        != getattr(handler, "approval_schema_version", None)
        or not isinstance(snapshot.get("payload"), dict)
        or not isinstance(snapshot.get("credentials"), dict)
        or not isinstance(snapshot.get("description"), str)
        or not isinstance(snapshot.get("risk_score"), (int, float))
        or isinstance(snapshot.get("risk_score"), bool)
        or not math.isfinite(snapshot.get("risk_score"))
        or not 0 <= snapshot.get("risk_score") <= 1
        or snapshot.get("risk_score") != request.risk_score
        or request.payload != snapshot.get("payload")
    ):
        raise ProposalSnapshotError("Approval proposal is invalid or outdated")

    if not hmac.compare_digest(signature, _sign(request)):
        raise ProposalSnapshotError("Approval proposal is invalid or outdated")

    return _restore_proposal(snapshot, request.action_type, handler, request.site_id)
