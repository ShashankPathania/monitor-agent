"""Dedicated authenticated encryption for user-level integration credentials."""

import json
import os
from typing import Any

from cryptography.fernet import Fernet, InvalidToken


class IntegrationEncryptionError(Exception):
    """Raised when user integration credentials cannot be encrypted or decrypted."""


def _get_fernet() -> Fernet:
    raw_key = os.environ.get("USER_INTEGRATION_ENCRYPTION_KEY", "").strip()
    if not raw_key:
        raise IntegrationEncryptionError(
            "USER_INTEGRATION_ENCRYPTION_KEY environment variable is missing"
        )
    try:
        return Fernet(raw_key.encode("utf-8"))
    except (ValueError, TypeError) as exc:
        raise IntegrationEncryptionError(
            "USER_INTEGRATION_ENCRYPTION_KEY is invalid"
        ) from exc


def encrypt_integration_credentials(credentials: dict[str, Any]) -> str:
    """Encrypt a JSON-compatible credential dictionary using Fernet."""
    if not isinstance(credentials, dict):
        raise IntegrationEncryptionError("Credentials must be a dictionary")
    fernet = _get_fernet()
    try:
        payload = json.dumps(credentials, separators=(",", ":"), sort_keys=True).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise IntegrationEncryptionError("Credentials are not JSON-serializable") from exc
    return fernet.encrypt(payload).decode("utf-8")


def decrypt_integration_credentials(encrypted_credentials: str) -> dict[str, Any]:
    """Decrypt and parse a Fernet-encrypted credential dictionary."""
    if not encrypted_credentials or not isinstance(encrypted_credentials, str):
        raise IntegrationEncryptionError("Encrypted credentials are missing or invalid")
    fernet = _get_fernet()
    try:
        plaintext = fernet.decrypt(encrypted_credentials.encode("utf-8"))
        data = json.loads(plaintext.decode("utf-8"))
    except (InvalidToken, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise IntegrationEncryptionError("Failed to decrypt integration credentials") from exc
    if not isinstance(data, dict):
        raise IntegrationEncryptionError("Decrypted credentials must be a dictionary")
    return data
