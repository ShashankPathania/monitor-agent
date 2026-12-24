"""Generic entity/metric comparison and threshold evaluation engine."""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

from core.entities.extractors import EntityExtractionResult
from core.entities.intent import MonitoringIntent


class EntityComparisonResult(BaseModel):
    """Structured comparison between previous and current entity extraction results."""

    entity_name: str
    entity_type: str
    metric_name: str
    metric_type: str
    previous_value: Optional[Any] = None
    current_value: Optional[Any] = None
    absolute_change: Optional[float] = None
    percent_change: Optional[float] = None
    direction: Optional[Literal["increase", "decrease", "unchanged", "changed"]] = None
    unit: Optional[str] = None
    currency: Optional[str] = None
    extraction_status: str
    extraction_method: Optional[str] = None
    confidence: float = 0.0
    failure_reason: Optional[str] = None
    added_items: list[dict[str, Any]] = Field(default_factory=list)
    removed_items: list[dict[str, Any]] = Field(default_factory=list)
    modified_items: list[dict[str, Any]] = Field(default_factory=list)
    previous_availability: Optional[str] = None
    current_availability: Optional[str] = None
    availability_changed: bool = False
    has_entity_change: bool = False
    timestamp: Optional[str] = None
    source_url: Optional[str] = None


def _unit_key(result: EntityExtractionResult) -> Optional[str]:
    val = result.currency or result.unit
    return val.strip().upper() if isinstance(val, str) and val.strip() else None


def compare_extraction_results(
    old: Optional[EntityExtractionResult],
    new: Optional[EntityExtractionResult],
    intent: MonitoringIntent,
) -> EntityComparisonResult:
    """Compare previous and current EntityExtractionResult without mixing dimensions."""
    if new is None:
        return EntityComparisonResult(
            entity_name=intent.entity_name,
            entity_type=intent.entity_type,
            metric_name=intent.metric_name,
            metric_type=intent.metric_type,
            unit=intent.unit,
            currency=intent.currency,
            extraction_status="missing",
            failure_reason="Current snapshot has no structured extraction result",
        )

    if new.status != "success":
        return EntityComparisonResult(
            entity_name=new.entity_name,
            entity_type=new.entity_type,
            metric_name=new.metric_name,
            metric_type=new.metric_type,
            previous_value=old.numeric_value if (old and old.status == "success") else None,
            current_value=None,
            unit=new.unit or intent.unit,
            currency=new.currency or intent.currency,
            extraction_status=new.status,
            extraction_method=new.extraction_method,
            confidence=new.confidence,
            failure_reason=new.failure_reason or f"Extraction failed with status {new.status!r}",
            timestamp=new.timestamp,
            source_url=new.source_url,
        )

    if old is None:
        return EntityComparisonResult(
            entity_name=new.entity_name,
            entity_type=new.entity_type,
            metric_name=new.metric_name,
            metric_type=new.metric_type,
            previous_value=None,
            current_value=new.structured_value if new.metric_type == "collection" else new.numeric_value,
            unit=new.unit or intent.unit,
            currency=new.currency or intent.currency,
            extraction_status="baseline_missing",
            extraction_method=new.extraction_method,
            confidence=new.confidence,
            failure_reason="Previous baseline snapshot has no structured entity value",
            timestamp=new.timestamp,
            source_url=new.source_url,
        )

    if old.status != "success":
        return EntityComparisonResult(
            entity_name=new.entity_name,
            entity_type=new.entity_type,
            metric_name=new.metric_name,
            metric_type=new.metric_type,
            previous_value=None,
            current_value=new.structured_value if new.metric_type == "collection" else new.numeric_value,
            unit=new.unit or intent.unit,
            currency=new.currency or intent.currency,
            extraction_status=old.status,
            extraction_method=new.extraction_method,
            confidence=new.confidence,
            failure_reason=old.failure_reason or "Previous snapshot had no valid structured value",
            timestamp=new.timestamp,
            source_url=new.source_url,
        )

    # Collection comparison (stable item identifiers)
    if new.metric_type == "collection":
        old_items = old.structured_value if isinstance(old.structured_value, list) else []
        new_items = new.structured_value if isinstance(new.structured_value, list) else []
        old_by_id = {item["id"]: item for item in old_items if isinstance(item, dict) and "id" in item}
        new_by_id = {item["id"]: item for item in new_items if isinstance(item, dict) and "id" in item}

        added = [item for item_id, item in new_by_id.items() if item_id not in old_by_id]
        removed = [item for item_id, item in old_by_id.items() if item_id not in new_by_id]
        modified = [
            {"id": item_id, "before": old_by_id[item_id], "after": item}
            for item_id, item in new_by_id.items()
            if item_id in old_by_id and item.get("title") != old_by_id[item_id].get("title")
        ]
        changed = bool(added or removed or modified)
        return EntityComparisonResult(
            entity_name=new.entity_name,
            entity_type=new.entity_type,
            metric_name=new.metric_name,
            metric_type="collection",
            previous_value=len(old_items),
            current_value=len(new_items),
            absolute_change=float(len(new_items) - len(old_items)),
            direction="changed" if changed else "unchanged",
            unit="items",
            extraction_status="success",
            extraction_method=new.extraction_method,
            confidence=new.confidence,
            added_items=added,
            removed_items=removed,
            modified_items=modified,
            has_entity_change=changed,
            timestamp=new.timestamp,
            source_url=new.source_url,
        )

    # Boolean / availability state comparison
    if new.metric_type == "boolean":
        old_state = (old.structured_value or {}).get("availability") if isinstance(old.structured_value, dict) else old.numeric_value
        new_state = (new.structured_value or {}).get("availability") if isinstance(new.structured_value, dict) else new.numeric_value
        changed = old_state != new_state
        return EntityComparisonResult(
            entity_name=new.entity_name,
            entity_type=new.entity_type,
            metric_name=new.metric_name,
            metric_type="boolean",
            previous_value=old_state,
            current_value=new_state,
            direction="changed" if changed else "unchanged",
            extraction_status="success",
            extraction_method=new.extraction_method,
            confidence=new.confidence,
            has_entity_change=changed,
            timestamp=new.timestamp,
            source_url=new.source_url,
        )

    # Numeric comparison
    old_unit = _unit_key(old)
    new_unit = _unit_key(new)
    if old_unit and new_unit and old_unit != new_unit:
        return EntityComparisonResult(
            entity_name=new.entity_name,
            entity_type=new.entity_type,
            metric_name=new.metric_name,
            metric_type="numeric",
            previous_value=old.numeric_value,
            current_value=new.numeric_value,
            unit=new.unit,
            currency=new.currency,
            extraction_status="invalid",
            extraction_method=new.extraction_method,
            confidence=0.0,
            failure_reason=f"Incompatible units/currencies between snapshots: {old_unit} vs {new_unit}",
            timestamp=new.timestamp,
            source_url=new.source_url,
        )

    if old.numeric_value is None or new.numeric_value is None:
        return EntityComparisonResult(
            entity_name=new.entity_name,
            entity_type=new.entity_type,
            metric_name=new.metric_name,
            metric_type="numeric",
            extraction_status="missing",
            failure_reason="Numeric value missing from previous or current snapshot",
            timestamp=new.timestamp,
            source_url=new.source_url,
        )

    prev = float(old.numeric_value)
    curr = float(new.numeric_value)
    abs_change = round(curr - prev, 4)

    if prev == 0.0:
        pct_change = 0.0 if curr == 0.0 else None
        reason = None if curr == 0.0 else "Percentage change is undefined when previous value is zero"
    else:
        pct_change = round(((curr - prev) / abs(prev)) * 100.0, 4)
        reason = None

    if curr > prev:
        direction: Literal["increase", "decrease", "unchanged"] = "increase"
    elif curr < prev:
        direction = "decrease"
    else:
        direction = "unchanged"

    prev_avail = (old.structured_value or {}).get("availability") if isinstance(old.structured_value, dict) else None
    curr_avail = (new.structured_value or {}).get("availability") if isinstance(new.structured_value, dict) else None
    avail_changed = bool(
        intent.track_availability
        and prev_avail is not None
        and curr_avail is not None
        and prev_avail != curr_avail
    )

    return EntityComparisonResult(
        entity_name=new.entity_name,
        entity_type=new.entity_type,
        metric_name=new.metric_name,
        metric_type="numeric",
        previous_value=prev,
        current_value=curr,
        absolute_change=round(abs_change, 2) if abs(abs_change) >= 0.01 or abs_change == 0 else abs_change,
        percent_change=pct_change,
        direction=direction,
        unit=new.unit or old.unit,
        currency=new.currency or old.currency,
        extraction_status="success",
        extraction_method=new.extraction_method,
        confidence=new.confidence,
        failure_reason=reason,
        previous_availability=prev_avail,
        current_availability=curr_avail,
        availability_changed=avail_changed,
        has_entity_change=(curr != prev) or avail_changed,
        timestamp=new.timestamp,
        source_url=new.source_url,
    )


def evaluate_threshold(
    intent: MonitoringIntent,
    comparison: Optional[EntityComparisonResult],
    change_score: float,
    threshold: float,
) -> bool:
    """Evaluate configured threshold strictly against the appropriate monitoring dimension."""
    effective_threshold = float(intent.threshold if intent.threshold is not None else threshold or 0.0)

    if intent.entity_type == "content" or intent.extraction_strategy == "content":
        return float(change_score or 0.0) >= effective_threshold

    if comparison is None or comparison.extraction_status != "success":
        return False

    if comparison.metric_type == "boolean":
        return bool(comparison.has_entity_change)

    if intent.track_availability and comparison.availability_changed:
        return True

    if comparison.metric_type == "collection":
        new_count = len(comparison.added_items)
        if intent.metric_name.startswith("new_"):
            return new_count >= max(1.0, effective_threshold) if effective_threshold > 0 else new_count > 0
        total_changed = new_count + len(comparison.removed_items) + len(comparison.modified_items)
        return total_changed >= effective_threshold if effective_threshold > 0 else total_changed > 0

    # Numeric metric
    if comparison.percent_change is None:
        if comparison.previous_value == 0.0 and comparison.absolute_change is not None:
            abs_delta = abs(float(comparison.absolute_change))
            return abs_delta > 0.0 if effective_threshold == 0.0 else abs_delta >= effective_threshold
        return False

    pct = float(comparison.percent_change)
    direction = intent.threshold_direction
    if direction == "increase":
        if pct <= 0:
            return False
        return pct > 0.0 if effective_threshold == 0.0 else pct >= effective_threshold
    if direction == "decrease":
        if pct >= 0:
            return False
        return abs(pct) > 0.0 if effective_threshold == 0.0 else abs(pct) >= effective_threshold

    mag = abs(pct)
    return mag > 0.0 if effective_threshold == 0.0 else mag >= effective_threshold


def to_legacy_entity_price(comparison: EntityComparisonResult, symbol: Optional[str] = None) -> dict[str, Any]:
    """Build backward-compatible entity_price dict for existing UI/consumers."""
    return {
        "entity": comparison.entity_name,
        "symbol": symbol or ("BTC" if comparison.entity_name.lower() == "bitcoin" else "ETH" if comparison.entity_name.lower() == "ethereum" else comparison.entity_name[:4].upper()),
        "quote_currency": comparison.currency or comparison.unit or "USD",
        "previous_price": comparison.previous_value if isinstance(comparison.previous_value, (int, float)) else None,
        "current_price": comparison.current_value if isinstance(comparison.current_value, (int, float)) else None,
        "absolute_change": comparison.absolute_change,
        "percent_change": comparison.percent_change,
        "direction": comparison.direction,
        "extraction_status": "extracted" if comparison.extraction_status == "success" else comparison.extraction_status,
        "failure_reason": comparison.failure_reason,
        "confidence": comparison.confidence,
        "source_method": comparison.extraction_method,
        "timestamp": comparison.timestamp,
        "source_url": comparison.source_url,
    }
