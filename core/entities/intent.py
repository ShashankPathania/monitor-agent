"""Generic MonitoringIntent schema and deterministic instruction-to-intent resolver."""

from __future__ import annotations

import re
from typing import Literal, Optional
from urllib.parse import urlparse

from pydantic import BaseModel, Field


class MonitoringIntent(BaseModel):
    """Structured interpretation of a natural-language monitoring instruction."""

    entity_name: str
    entity_type: Literal[
        "cryptocurrency",
        "product",
        "numeric_metric",
        "collection",
        "content",
        "unknown",
    ]
    metric_name: str
    metric_type: Literal["numeric", "collection", "boolean", "content"]
    unit: Optional[str] = None
    currency: Optional[str] = None
    symbol: Optional[str] = None
    comparison_strategy: Literal[
        "percentage_change",
        "absolute_change",
        "new_item_detection",
        "state_change",
        "content_diff",
    ]
    threshold: Optional[float] = None
    threshold_direction: Literal["any", "increase", "decrease"] = "any"
    extraction_strategy: Literal[
        "crypto_price",
        "product_price",
        "numeric_metric",
        "collection",
        "content",
    ]
    source_url: str = ""
    confidence: float = Field(default=0.8, ge=0.0, le=1.0)
    is_ambiguous: bool = False
    ambiguity_reason: Optional[str] = None
    track_availability: bool = False


_CRYPTO_ASSETS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("Bitcoin", "BTC", ("bitcoin", "btc", "/price/bitcoin", "/price/btc")),
    ("Ethereum", "ETH", ("ethereum", "eth", "/price/ethereum", "/price/eth")),
)

_CURRENCY_HINTS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("USD", re.compile(r"\b(?:usd|us\s*dollars?|dollars?)\b|\$", re.IGNORECASE)),
    ("EUR", re.compile(r"\b(?:eur|euros?)\b|€", re.IGNORECASE)),
    ("GBP", re.compile(r"\b(?:gbp|pounds?|sterling)\b|£", re.IGNORECASE)),
)

_COLLECTION_PATTERNS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    ("job listings", "new_listings", re.compile(r"\b(?:jobs?|careers?|openings?|positions?|roles?|hiring)\b", re.IGNORECASE)),
    ("product listings", "new_items", re.compile(r"\b(?:products?\s+list|catalog|new\s+arrivals|listings?)\b", re.IGNORECASE)),
    ("articles", "new_articles", re.compile(r"\b(?:articles?|blog\s+posts?|news|posts?)\b", re.IGNORECASE)),
    ("announcements", "new_announcements", re.compile(r"\b(?:announcements?|press\s+releases?|releases?|changelog)\b", re.IGNORECASE)),
)


def _infer_explicit_currency(instruction: str, source_url: str) -> Optional[str]:
    """Only infer currency when explicitly present in the instruction (never invent)."""
    for code, pattern in _CURRENCY_HINTS:
        if pattern.search(instruction or ""):
            return code
    return None


def _extract_threshold_hint(instruction: str) -> tuple[Optional[float], Literal["any", "increase", "decrease"]]:
    text = (instruction or "").lower()
    direction: Literal["any", "increase", "decrease"] = "any"
    if any(w in text for w in ("decrease", "decreases", "drop", "drops", "fall", "falls", "below", "cheaper", "lower")):
        direction = "decrease"
    elif any(w in text for w in ("increase", "increases", "rise", "rises", "above", "higher", "more than", "at least")):
        direction = "increase"

    pct_match = re.search(r"(\d+(?:\.\d+)?)\s*%", text)
    if pct_match:
        return float(pct_match.group(1)), direction

    count_match = re.search(r"(\d+)\s*(?:or\s+more\s+)?new\b", text)
    if count_match:
        return float(count_match.group(1)), "increase"

    return None, direction


def resolve_monitoring_intent(
    instruction: str,
    source_url: str = "",
    elements: Optional[list[str]] = None,
    focus: str = "",
    threshold: Optional[float] = None,
) -> MonitoringIntent:
    """Resolve a natural-language monitoring instruction into a typed MonitoringIntent."""
    raw = (instruction or "").strip()
    lower = raw.lower()
    url_lower = (source_url or "").lower()
    combined = " ".join([lower, url_lower, (focus or "").lower(), *(str(e).lower() for e in (elements or []))]).strip()

    hint_threshold, direction = _extract_threshold_hint(raw)
    effective_threshold = threshold if threshold is not None else hint_threshold
    explicit_currency = _infer_explicit_currency(raw, source_url)

    # 1. Ambiguity check for empty or overly vague instructions
    vague_only = re.fullmatch(
        r"(?:monitor|watch|track|check)(?:\s+(?:this|it|page|site|website|changes?))?",
        lower,
    )
    if not raw or vague_only:
        return MonitoringIntent(
            entity_name="webpage",
            entity_type="unknown",
            metric_name="meaningful_content_changes",
            metric_type="content",
            comparison_strategy="content_diff",
            threshold=effective_threshold,
            threshold_direction=direction,
            extraction_strategy="content",
            source_url=source_url,
            confidence=0.35,
            is_ambiguous=True,
            ambiguity_reason="Instruction does not specify a clear entity or metric to monitor.",
        )

    # 2. Cryptocurrency price monitoring (Bitcoin, Ethereum)
    for asset_name, symbol, markers in _CRYPTO_ASSETS:
        if any(re.search(rf"(?<![a-z0-9]){re.escape(m)}(?![a-z0-9])" if not m.startswith("/") else re.escape(m), combined) for m in markers):
            # Default CoinDesk /price/ pages to USD only when CoinDesk USD page is targeted or USD specified
            currency = explicit_currency
            if currency is None and "coindesk.com" in (urlparse(source_url).hostname or "").lower():
                currency = "USD"
            return MonitoringIntent(
                entity_name=asset_name,
                entity_type="cryptocurrency",
                metric_name="price",
                metric_type="numeric",
                unit=currency,
                currency=currency,
                symbol=symbol,
                comparison_strategy="percentage_change",
                threshold=effective_threshold,
                threshold_direction=direction,
                extraction_strategy="crypto_price",
                source_url=source_url,
                confidence=0.95,
            )

    # 3. Structured collection monitoring (jobs, listings, articles, announcements)
    for entity_label, metric_label, pattern in _COLLECTION_PATTERNS:
        if pattern.search(lower):
            return MonitoringIntent(
                entity_name=entity_label,
                entity_type="collection",
                metric_name=metric_label,
                metric_type="collection",
                unit="items",
                comparison_strategy="new_item_detection",
                threshold=effective_threshold,
                threshold_direction=direction,
                extraction_strategy="collection",
                source_url=source_url,
                confidence=0.9,
            )

    # 4. Policy / document / general content monitoring
    if any(term in lower for term in ("policy", "terms", "privacy", "tos", "document", "section", "documentation", "faq")):
        entity_name = "pricing policy" if "pricing policy" in lower else "policy document"
        return MonitoringIntent(
            entity_name=entity_name,
            entity_type="content",
            metric_name="meaningful_content_changes",
            metric_type="content",
            comparison_strategy="content_diff",
            threshold=effective_threshold,
            threshold_direction=direction,
            extraction_strategy="content",
            source_url=source_url,
            confidence=0.9,
        )

    # 5 & 6. Product price and/or availability monitoring
    wants_availability = focus == "availability" or any(
        term in lower for term in ("availability", "in stock", "out of stock", "back in stock")
    )
    wants_price = focus in ("price", "stock_price") or any(
        term in lower for term in ("price", "cost", "pricing", "prix")
    )
    if wants_price and wants_availability:
        return MonitoringIntent(
            entity_name="product",
            entity_type="product",
            metric_name="price",
            metric_type="numeric",
            unit=explicit_currency,
            currency=explicit_currency,
            comparison_strategy="percentage_change",
            threshold=effective_threshold,
            threshold_direction=direction,
            extraction_strategy="product_price",
            source_url=source_url,
            confidence=0.92,
            track_availability=True,
        )

    if wants_availability:
        return MonitoringIntent(
            entity_name="product",
            entity_type="product",
            metric_name="availability",
            metric_type="boolean",
            comparison_strategy="state_change",
            threshold=effective_threshold,
            threshold_direction=direction,
            extraction_strategy="product_price",
            source_url=source_url,
            confidence=0.88,
            track_availability=True,
        )

    if wants_price:
        return MonitoringIntent(
            entity_name="product",
            entity_type="product",
            metric_name="price",
            metric_type="numeric",
            unit=explicit_currency,
            currency=explicit_currency,
            comparison_strategy="percentage_change",
            threshold=effective_threshold,
            threshold_direction=direction,
            extraction_strategy="product_price",
            source_url=source_url,
            confidence=0.88,
        )

    # 7. Generic numeric metric monitoring (rating, quantity, count, percentage)
    for metric_name, pattern, unit in (
        ("rating", re.compile(r"\b(?:rating|stars?|review\s+score)\b", re.IGNORECASE), "stars"),
        ("percentage", re.compile(r"\b(?:percentage|percent|discount\s*%)\b", re.IGNORECASE), "%"),
        ("quantity", re.compile(r"\b(?:quantity|quantities|units?|remaining|inventory|count)\b", re.IGNORECASE), "units"),
    ):
        if focus == metric_name or pattern.search(lower):
            return MonitoringIntent(
                entity_name=metric_name,
                entity_type="numeric_metric",
                metric_name=metric_name,
                metric_type="numeric",
                unit=unit,
                comparison_strategy="percentage_change",
                threshold=effective_threshold,
                threshold_direction=direction,
                extraction_strategy="numeric_metric",
                source_url=source_url,
                confidence=0.82,
            )

    # 8. Default: generic webpage content monitoring
    return MonitoringIntent(
        entity_name="webpage",
        entity_type="content",
        metric_name="meaningful_content_changes",
        metric_type="content",
        comparison_strategy="content_diff",
        threshold=effective_threshold,
        threshold_direction=direction,
        extraction_strategy="content",
        source_url=source_url,
        confidence=0.75,
    )
