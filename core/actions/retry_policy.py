"""Bounded retry timing and provider error classification."""

import random
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Optional

BASE_RETRY_SECONDS = 30
MAX_RETRY_SECONDS = 30 * 60
MAX_ACTION_ATTEMPTS = 5
ACTION_CLAIM_SECONDS = 15 * 60
PENDING_ACTION_GRACE_SECONDS = 30


def retry_after_seconds(value: Optional[str], now: Optional[datetime] = None) -> Optional[int]:
    if not value:
        return None
    try:
        return max(0, int(value.strip()))
    except (ValueError, AttributeError):
        pass
    try:
        retry_at = parsedate_to_datetime(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if retry_at.tzinfo is None:
        retry_at = retry_at.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return max(0, int((retry_at - current).total_seconds()))


def calculate_retry_delay(
    attempt_number: int,
    retry_after: Optional[int] = None,
    *,
    uniform=random.uniform,
) -> int:
    ceiling = min(
        MAX_RETRY_SECONDS,
        BASE_RETRY_SECONDS * (2 ** max(0, attempt_number - 1)),
    )
    delay = int(uniform(ceiling / 2, ceiling))
    if retry_after is not None:
        delay = max(delay, min(MAX_RETRY_SECONDS, max(0, retry_after)))
    return min(MAX_RETRY_SECONDS, max(1, delay))


def classify_outbound_error(code: str) -> tuple[bool, bool, str]:
    if code in {"connect_timeout", "dns_resolution_failed"}:
        return True, False, "pre_send"
    if code in {"request_failed", "response_read_failed", "response_too_large"}:
        return False, True, "transport_unknown"
    return False, False, "destination_rejected"


def classify_http_status(status_code: int) -> tuple[bool, bool, str]:
    if status_code == 429:
        return True, False, "rate_limited"
    if status_code >= 500:
        return False, True, "provider_server_error"
    return False, False, "provider_rejected"
