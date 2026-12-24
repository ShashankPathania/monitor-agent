import logging
import re
import time
from typing import Optional, Union

from core.agents.events import ScoutEvent, AnalysisEvent
from core.llm.router import LLMRouter
from core.llm.config import TaskProfile

logger = logging.getLogger(__name__)
from core.visual.diff import VisualDiffEngine
from core.visual.models import VisualDiffResult
from core.visual.storage import ScreenshotStorage
from db.models import MonitorSnapshot
from src.modules import compare_content
from core.entities.comparison import (
    EntityComparisonResult,
    compare_extraction_results,
    to_legacy_entity_price,
)
from core.entities.correlator import correlate_entities
from core.entities.extractors import EntityExtractionResult, ExtractorRegistry, default_registry
from core.entities.intent import MonitoringIntent, resolve_monitoring_intent
from core.entities.models import CorrelatedEntity, Entity


def _normalize_snapshot_entities(raw_entities: Optional[Union[list, dict]]) -> list[Entity]:
    """Convert DB JSON list/dict into typed Entity objects."""
    if raw_entities is None:
        return []
    if isinstance(raw_entities, dict):
        raw_entities = raw_entities.get("entities", [])
    entities = []
    for raw in raw_entities:
        if isinstance(raw, Entity):
            entities.append(raw)
        elif isinstance(raw, dict):
            entities.append(Entity(**raw))
    return entities


def _ensure_price_entity(content: Optional[str], entities: list[Entity]) -> list[Entity]:
    """Recover price values from snapshots created before deterministic extraction."""
    if any(entity.name.casefold() == "price" for entity in entities):
        return entities
    match = re.search(
        r"\bprice\b\s*[:=-]?\s*([$€£]\s?\d[\d,]*(?:\.\d{1,2})?|\d[\d,]*(?:\.\d{1,2})?\s?(?:USD|EUR|GBP))",
        content or "",
        re.IGNORECASE,
    )
    if not match:
        return entities
    value = match.group(1).strip()
    return entities + [
        Entity(
            entity_id="price",
            name="Price",
            value=value,
            unit="USD" if "$" in value or "USD" in value.upper() else None,
        )
    ]


def _parse_price(value: str) -> Optional[float]:
    """Parse a price string. Returns None if unparseable.

    NOTE: This is a simple parser. It strips non-numeric characters and treats
    commas as thousand separators, so European-style decimals like "19,99" will
    be parsed as 1999.0. A locale-aware parser can be added later.
    """
    if not value:
        return None
    cleaned = re.sub(r"[^\d.,]", "", value)
    cleaned = cleaned.replace(",", "")
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def _clean_value(value: Optional[str]) -> str:
    if not value:
        return "not present"
    cleaned = re.sub(r"\\+", "", value)
    cleaned = re.sub(r"(\$[\d,.]+)\1+", r"\1", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _structured_changes(
    correlated: list[CorrelatedEntity],
    focus: str = "",
) -> list[dict]:
    numeric_focus = focus.casefold() in {"price", "stock_price", "quantity"}
    changes = []
    for entity in correlated:
        if not entity.changed:
            continue
        old_value = _clean_value(entity.old_value)
        new_value = _clean_value(entity.new_value)
        item = {
            "name": entity.name,
            "before": old_value,
            "after": new_value,
            "unit": entity.unit,
            "status": entity.status,
        }
        old_price = _parse_price(entity.old_value or "") if numeric_focus else None
        new_price = _parse_price(entity.new_value or "") if numeric_focus else None
        if old_price is not None and new_price is not None:
            item["numeric_change"] = round(new_price - old_price, 2)
            item["percent_change"] = round((new_price - old_price) / old_price * 100, 2) if old_price else None
        changes.append(item)
    return changes


class AnalystAgent:
    def __init__(
        self,
        llm_router: Optional[LLMRouter] = None,
        visual_diff_engine: Optional[VisualDiffEngine] = None,
        screenshot_storage: Optional[ScreenshotStorage] = None,
        extractor_registry: Optional[ExtractorRegistry] = None,
    ):
        self.llm_router = llm_router
        self.visual_diff_engine = visual_diff_engine
        self.screenshot_storage = screenshot_storage
        self.extractor_registry = extractor_registry or default_registry()

    def run(self, scout: ScoutEvent, old_snapshot: Optional[MonitorSnapshot], new_snapshot: Optional[MonitorSnapshot]) -> AnalysisEvent:
        start = time.time()
        if not scout.has_change or old_snapshot is None or new_snapshot is None:
            return AnalysisEvent(
                run_id=scout.run_id,
                site_id=scout.site_id,
                has_change=False,
                change_type="content_update",
                severity="low",
            )

        scrape_metadata = new_snapshot.scrape_metadata if isinstance(new_snapshot.scrape_metadata, dict) else {}
        old_scrape_metadata = old_snapshot.scrape_metadata if isinstance(old_snapshot.scrape_metadata, dict) else {}
        source_url = scrape_metadata.get("source_url") or old_scrape_metadata.get("source_url") or scout.url or ""
        focus = str(scrape_metadata.get("monitor_focus", ""))

        raw_intent = scrape_metadata.get("monitoring_intent") or old_scrape_metadata.get("monitoring_intent")
        if isinstance(raw_intent, dict):
            intent = MonitoringIntent(**raw_intent)
        else:
            inferred_instruction = (
                "bitcoin price"
                if (scrape_metadata.get("is_coindesk_btc") or old_scrape_metadata.get("is_coindesk_btc"))
                else ""
            )
            intent = resolve_monitoring_intent(
                instruction=inferred_instruction,
                source_url=source_url,
                elements=scrape_metadata.get("monitored_elements") or [],
                focus=focus,
            )

        old_md = old_snapshot.content_markdown or ""
        new_md = new_snapshot.content_markdown or ""
        if intent.extraction_strategy != "content":
            old_md = self.extractor_registry.normalize_content(old_md, intent, source_url)
            new_md = self.extractor_registry.normalize_content(new_md, intent, source_url)

        comparison = compare_content(
            old_md,
            new_md,
            threshold=0.0,
        )

        old_entities = _normalize_snapshot_entities(old_snapshot.extracted_entities or [])
        new_entities = _normalize_snapshot_entities(new_snapshot.extracted_entities or [])
        if intent.extraction_strategy == "content":
            old_entities = _ensure_price_entity(old_snapshot.content_markdown, old_entities)
            new_entities = _ensure_price_entity(new_snapshot.content_markdown, new_entities)
        correlated = correlate_entities(old_entities, new_entities)
        if not focus and any(
            entity.name.casefold() in {"price", "stock price"}
            for entity in new_entities
        ):
            focus = "price"

        entity_comparison_res: Optional[EntityComparisonResult] = None
        entity_price: Optional[dict] = None
        if intent.extraction_strategy != "content":
            old_ext = self._extraction_from_metadata(
                old_scrape_metadata, intent, source_url, old_snapshot.content_markdown
            )
            new_ext = self._extraction_from_metadata(
                scrape_metadata, intent, source_url, new_snapshot.content_markdown, scout.content_html
            )
            entity_comparison_res = compare_extraction_results(old_ext, new_ext, intent)
            if intent.entity_type in ("cryptocurrency", "product") and intent.metric_name == "price":
                entity_price = to_legacy_entity_price(entity_comparison_res, symbol=intent.symbol)

        change_type = self._classify_change(correlated, comparison)
        if entity_comparison_res:
            if entity_comparison_res.direction == "increase" and intent.metric_name == "price":
                change_type = "price_rise"
            elif entity_comparison_res.direction == "decrease" and intent.metric_name == "price":
                change_type = "price_drop"

        severity = self._severity(change_type, comparison.change_score)
        structured_changes = _structured_changes(correlated, focus)

        if entity_comparison_res is not None:
            if entity_comparison_res.extraction_status == "success":
                if entity_comparison_res.metric_type == "collection":
                    metric_value = float(len(entity_comparison_res.added_items))
                    metric_label = f"{entity_comparison_res.entity_name} ({len(entity_comparison_res.added_items)} new)"
                    metric_type = "collection_count"
                elif entity_comparison_res.metric_type == "boolean":
                    metric_value = 1.0 if entity_comparison_res.has_entity_change else 0.0
                    metric_label = f"{entity_comparison_res.entity_name} {entity_comparison_res.metric_name}"
                    metric_type = "state_change"
                else:
                    pct = entity_comparison_res.percent_change
                    metric_value = (
                        round(abs(float(pct)), 2)
                        if pct is not None
                        else (
                            abs(float(entity_comparison_res.absolute_change))
                            if entity_comparison_res.absolute_change is not None
                            else None
                        )
                    )
                    metric_label = f"{entity_comparison_res.entity_name} {entity_comparison_res.metric_name} change"
                    metric_type = "entity_percent" if pct is not None else "entity_absolute"
                    if not structured_changes and entity_comparison_res.direction in ("increase", "decrease"):
                        curr_unit = entity_comparison_res.currency or entity_comparison_res.unit or ""
                        prefix = "$" if curr_unit == "USD" else ""
                        structured_changes = [
                            {
                                "name": f"{entity_comparison_res.entity_name} {entity_comparison_res.metric_name}".strip(),
                                "before": f"{prefix}{entity_comparison_res.previous_value}",
                                "after": f"{prefix}{entity_comparison_res.current_value}",
                                "unit": curr_unit or None,
                                "status": "changed",
                                "numeric_change": entity_comparison_res.absolute_change,
                                "percent_change": round(float(pct), 2) if pct is not None else None,
                            }
                        ]
            else:
                metric_value = None
                metric_label = entity_comparison_res.failure_reason or "Entity metric unavailable"
                metric_type = "entity_percent_unavailable"
        else:
            metric_value, metric_label, metric_type = self._metric(
                focus, structured_changes, correlated, comparison.has_changes
            )

        if entity_comparison_res and entity_comparison_res.extraction_status == "success":
            if entity_comparison_res.metric_type == "collection":
                summary = (
                    f"{entity_comparison_res.entity_name}: {len(entity_comparison_res.added_items)} new, "
                    f"{len(entity_comparison_res.removed_items)} removed"
                )
            elif entity_comparison_res.metric_type == "boolean":
                summary = (
                    f"{entity_comparison_res.entity_name} {entity_comparison_res.metric_name}: "
                    f"{entity_comparison_res.previous_value} -> {entity_comparison_res.current_value}"
                )
            elif entity_comparison_res.direction in ("increase", "decrease") and entity_comparison_res.percent_change is not None:
                summary = (
                    f"{entity_comparison_res.entity_name} {entity_comparison_res.direction}d from "
                    f"{entity_comparison_res.previous_value} to {entity_comparison_res.current_value} "
                    f"({entity_comparison_res.percent_change:+.2f}%)"
                )
            else:
                summary = f"{entity_comparison_res.entity_name} {entity_comparison_res.metric_name} unchanged at {entity_comparison_res.current_value}"
        elif structured_changes:
            summary = f"{len(structured_changes)} tracked value(s) changed"
        else:
            summary = self._human_summary(
                comparison,
                fallback=comparison.diff_summary if comparison.has_changes else "No significant changes",
            )

        visual_diff = self._compute_visual_diff(old_snapshot, new_snapshot)
        overall_has_change = comparison.has_changes or bool(
            entity_comparison_res and entity_comparison_res.has_entity_change
        )

        latency_ms = (time.time() - start) * 1000
        return AnalysisEvent(
            run_id=scout.run_id,
            site_id=scout.site_id,
            has_change=overall_has_change,
            change_type=change_type,
            severity=severity,
            change_score=comparison.change_score,
            change_metric=metric_type,
            metric_value=metric_value,
            metric_label=metric_label,
            added_lines=len(comparison.added_lines),
            removed_lines=len(comparison.removed_lines),
            modified_lines=len(comparison.modified_lines),
            semantic_diff_summary=summary,
            latency_ms=latency_ms,
            correlated_entities=correlated,
            structured_changes=structured_changes,
            entity_price=entity_price,
            entity_comparison=entity_comparison_res.model_dump() if entity_comparison_res else None,
            monitoring_intent=intent.model_dump(),
            visual_diff_bytes=visual_diff.diff_bytes if visual_diff else None,
            visual_diff_score=visual_diff.diff_score if visual_diff else None,
            vision_description=f"Screenshot changed in {visual_diff.changed_regions} regions" if visual_diff else None,
        )

    def _extraction_from_metadata(
        self,
        meta: dict,
        intent: MonitoringIntent,
        source_url: str,
        markdown: Optional[str],
        html: Optional[str] = None,
    ) -> Optional[EntityExtractionResult]:
        raw = meta.get("entity_extraction")
        if isinstance(raw, dict):
            return EntityExtractionResult(**raw)
        legacy = meta.get("price_extraction")
        if isinstance(legacy, dict):
            status = legacy.get("status", "missing")
            mapped_status = "success" if status == "extracted" else ("unsupported" if status == "not_applicable" else status)
            return EntityExtractionResult(
                entity_name=legacy.get("entity", intent.entity_name),
                entity_type=intent.entity_type,
                metric_name="price",
                metric_type="numeric",
                numeric_value=legacy.get("price"),
                unit=legacy.get("quote_currency"),
                currency=legacy.get("quote_currency"),
                source_url=legacy.get("source_url") or source_url,
                confidence=float(legacy.get("confidence") or 0.0),
                status=mapped_status,
                extraction_method=legacy.get("source_method"),
                failure_reason=legacy.get("failure_reason"),
            )
        if markdown or html:
            return self.extractor_registry.extract(
                intent=intent, source_url=source_url, html=html, markdown=markdown
            )
        return None

    @staticmethod
    def _metric(
        focus: str,
        structured_changes: list[dict],
        correlated: list[CorrelatedEntity],
        has_change: bool,
    ) -> tuple[Optional[float], str, str]:
        """Return an alert metric appropriate for the requested monitoring focus."""
        if focus.casefold() in {"price", "stock_price", "quantity"}:
            percentages = [
                abs(float(item["percent_change"]))
                for item in structured_changes
                if item.get("percent_change") is not None
            ]
            if percentages:
                return max(percentages), "Entity percentage change", "entity_percent"
            return None, "Entity percentage change unavailable", "content"

        changed = any(entity.changed for entity in correlated)
        return (
            1.0 if (changed or has_change) else 0.0,
            "Meaningful change",
            "meaningful_change",
        )

    def _human_summary(self, comparison, fallback: str) -> str:
        """Summarize raw comparison text when entity extraction found no values."""
        if not self.llm_router or not comparison.has_changes:
            return fallback
        changed_lines = "\n".join(
            [f"Added: {line}" for line in comparison.added_lines[:12]]
            + [f"Removed: {line}" for line in comparison.removed_lines[:12]]
            + [f"Before: {before}\nAfter: {after}" for before, after in comparison.modified_lines[:12]]
        )
        if not changed_lines.strip():
            return fallback
        messages = [
            {
                "role": "system",
                "content": (
                    "Write one concise human-readable sentence describing the meaningful "
                    "website change. Ignore layout noise, markdown escapes, repeated prices, "
                    "URLs, and unrelated text. Do not mention diffs, lines, hashes, or extraction. "
                    "Do not invent facts."
                ),
            },
            {"role": "user", "content": changed_lines[:6000]},
        ]
        try:
            response = self.llm_router.chat(
                messages,
                TaskProfile(name="report", complexity="simple"),
                max_tokens=120,
            )
            return response.content.strip() or fallback
        except Exception:
            return fallback

    def _compute_visual_diff(
        self,
        old_snapshot: Optional[MonitorSnapshot],
        new_snapshot: Optional[MonitorSnapshot],
    ) -> Optional[VisualDiffResult]:
        if self.visual_diff_engine is None or self.screenshot_storage is None:
            return None
        if old_snapshot is None or new_snapshot is None:
            return None
        old_bytes = self._load_screenshot(old_snapshot)
        new_bytes = self._load_screenshot(new_snapshot)
        if old_bytes is None or new_bytes is None:
            return None
        try:
            result = self.visual_diff_engine.compare(old_bytes, new_bytes)
            if not result.changed or result.diff_bytes is None:
                return None
            return result
        except Exception:
            logger.warning("Visual diff failed for snapshots %s -> %s", old_snapshot.id, new_snapshot.id, exc_info=True)
            return None

    def _load_screenshot(self, snapshot: MonitorSnapshot) -> Optional[bytes]:
        if not snapshot.screenshot_path:
            return None
        try:
            return self.screenshot_storage.load_snapshot(snapshot.site_id, snapshot.id)
        except Exception:
            return None

    def _classify_change(self, correlated: list[CorrelatedEntity], comparison) -> str:
        for entity in correlated:
            if entity.status != "changed":
                continue
            name = entity.name.lower()
            unit = (entity.unit or "").upper()
            is_price = "price" in name or unit in ("USD", "EUR", "GBP", "$")
            if is_price:
                old_val = _parse_price(entity.old_value)
                new_val = _parse_price(entity.new_value)
                if old_val is None or new_val is None:
                    continue
                if new_val < old_val:
                    return "price_drop"
                if new_val > old_val:
                    return "price_rise"

        has_added = any(e.status == "added" for e in correlated)
        has_removed = any(e.status == "removed" for e in correlated)
        if has_added and not has_removed:
            return "new_product"
        return "content_update"

    def _severity(self, change_type: str, change_score: float) -> str:
        if change_type in ("price_drop", "price_rise"):
            return "high" if change_score > 1.0 else "medium"
        if change_score > 5.0:
            return "critical"
        if change_score > 1.0:
            return "medium"
        return "low"
