import hashlib
import logging
import re
import time
from typing import Optional
from sqlalchemy.orm import Session

from core.agents.events import ScoutEvent

logger = logging.getLogger(__name__)
from core.entities.extractor import extract_entities
from core.entities.extractors import EntityExtractionResult, ExtractorRegistry, default_registry
from core.entities.intent import MonitoringIntent, resolve_monitoring_intent
from core.entities.models import Entity
from core.entities.price_extractor import (
    PriceExtractionResult,
    is_coindesk_url,
    price_result_to_entity,
)
from core.llm.router import LLMRouter
from core.visual.screenshot import ScreenshotProvider
from db.models import MonitorSite, MonitorSnapshot
from src.modules import parse_instruction, scrape_url, focus_content, has_requested_signal
from src.modules.ai_agent import _explicit_url
from src.utils import is_valid_url, normalize_url


class ScoutAgent:
    def __init__(
        self,
        llm_router: Optional[LLMRouter] = None,
        db: Optional[Session] = None,
        parse_instruction=parse_instruction,
        scrape_url=scrape_url,
        screenshot_provider: Optional[ScreenshotProvider] = None,
        extractor_registry: Optional[ExtractorRegistry] = None,
    ):
        self.llm_router = llm_router
        self.db = db
        self.parse_instruction = parse_instruction
        self.scrape_url = scrape_url
        self.screenshot_provider = screenshot_provider
        self.extractor_registry = extractor_registry or default_registry()

    def run(self, site: MonitorSite, previous_snapshot: Optional[MonitorSnapshot] = None) -> ScoutEvent:
        start = time.time()
        parsed = self.parse_instruction(site.instruction)
        if not parsed.success:
            err_lower = (parsed.error or "").lower()
            is_transient_llm_error = any(
                marker in err_lower
                for marker in ("429", "rate_limit", "rate limit", "tokens per day", "timeout", "connection")
            )
            fallback_url = _explicit_url(site.instruction or "") or (
                normalize_url(site.url) if getattr(site, "url", None) else None
            )
            if is_transient_llm_error and fallback_url and is_valid_url(fallback_url):
                logger.warning(
                    "Instruction parsing failed with transient LLM error (%s); using deterministic URL %s",
                    parsed.error,
                    fallback_url,
                )
                parsed = type(parsed)(
                    url=fallback_url,
                    elements_to_watch=[],
                    description=site.instruction or "",
                    keywords=[],
                    success=True,
                    raw_instruction=site.instruction or "",
                    focus="",
                )
            else:
                return ScoutEvent(
                    run_id="", site_id=site.id, has_change=False, url="", error=parsed.error
                )

        if not site.url or site.url != parsed.url:
            site.url = parsed.url
            if self.db:
                self.db.commit()

        target_url = parsed.url
        scraped = self.scrape_url(target_url)
        if not scraped.success:
            return ScoutEvent(
                run_id="", site_id=site.id, has_change=False, url=target_url, error=scraped.error
            )
        if not scraped.markdown or not scraped.markdown.strip():
            return ScoutEvent(
                run_id="", site_id=site.id, has_change=False, url=target_url,
                error="The selected page returned no usable content. Check the URL or choose a more specific page."
            )
        raw_elements = getattr(parsed, "elements_to_watch", None)
        elements = [str(e) for e in raw_elements] if isinstance(raw_elements, (list, tuple, set)) else []
        raw_focus = getattr(parsed, "focus", "")
        focus = raw_focus if isinstance(raw_focus, str) else ""
        raw_threshold = getattr(site, "threshold", None)
        threshold_val = float(raw_threshold) if isinstance(raw_threshold, (int, float)) else None
        intent: MonitoringIntent = resolve_monitoring_intent(
            site.instruction if isinstance(site.instruction, str) else "",
            target_url,
            elements=elements,
            focus=focus,
            threshold=threshold_val,
        )
        if intent.entity_type == "cryptocurrency" and intent.metric_name == "price" and not focus:
            focus = "price"

        if self._is_error_page(scraped.markdown):
            return ScoutEvent(
                run_id="", site_id=site.id, has_change=False, url=target_url,
                error="The resolved URL returned an error or not-found page. The site was not saved as a successful snapshot."
            )

        extraction_result: Optional[EntityExtractionResult] = None
        if intent.extraction_strategy != "content":
            extraction_result = self.extractor_registry.extract(
                intent=intent,
                source_url=target_url,
                html=scraped.html,
                markdown=scraped.markdown,
            )

        if not (extraction_result and extraction_result.status == "success") and not has_requested_signal(
            scraped.markdown, elements, focus
        ):
            return ScoutEvent(
                run_id="", site_id=site.id, has_change=False, url=target_url,
                error="The page loaded, but it does not contain the requested signal. Check the URL or use a page that shows the value directly."
            )

        markdown_for_focus = (
            self.extractor_registry.normalize_content(scraped.markdown, intent, target_url)
            if intent.extraction_strategy != "content"
            else scraped.markdown
        )
        focused_markdown = focus_content(
            markdown_for_focus,
            elements,
            focus,
        )
        if not focused_markdown and extraction_result and extraction_result.status == "success":
            if extraction_result.numeric_value is not None:
                unit_str = f" {extraction_result.currency or extraction_result.unit}" if (extraction_result.currency or extraction_result.unit) else ""
                focused_markdown = f"{extraction_result.entity_name} {extraction_result.metric_name}: {extraction_result.numeric_value}{unit_str}"
            elif extraction_result.structured_value is not None:
                focused_markdown = f"{extraction_result.entity_name}: {len(extraction_result.structured_value) if isinstance(extraction_result.structured_value, list) else extraction_result.structured_value}"

        content_hash = hashlib.md5(focused_markdown.encode("utf-8")).hexdigest()
        prev_meta = (previous_snapshot.scrape_metadata or {}) if previous_snapshot else {}
        prev_extraction = prev_meta.get("entity_extraction") or prev_meta.get("price_extraction") or {}
        prev_num = prev_extraction.get("numeric_value") if "numeric_value" in prev_extraction else prev_extraction.get("price")
        prev_struct = prev_extraction.get("structured_value")
        structured_changed = False
        if extraction_result is not None and extraction_result.status == "success" and previous_snapshot is not None:
            if extraction_result.numeric_value is not None and prev_num is not None:
                structured_changed = float(prev_num) != float(extraction_result.numeric_value)
            elif extraction_result.structured_value is not None and prev_struct is not None:
                structured_changed = extraction_result.structured_value != prev_struct

        has_change = (
            previous_snapshot is None
            or previous_snapshot.content_hash != content_hash
            or structured_changed
        )

        entities: list[Entity] = []
        if has_change:
            if (
                extraction_result is not None
                and extraction_result.status == "success"
                and intent.entity_type == "cryptocurrency"
                and extraction_result.numeric_value is not None
            ):
                sym = (intent.symbol or "BTC").upper()
                entities = [
                    Entity(
                        entity_id=f"{intent.entity_name.lower()}_{sym.lower()}_usd_price",
                        name=f"{extraction_result.entity_name} Price ({extraction_result.currency or 'USD'})",
                        value=f"${extraction_result.numeric_value:,.2f}",
                        unit=extraction_result.currency or "USD",
                        context=f"{sym}/{extraction_result.currency or 'USD'}",
                    )
                ]
            else:
                desc = parsed.description if isinstance(getattr(parsed, "description", None), str) else ""
                entities = extract_entities(
                    focused_markdown,
                    self.llm_router,
                    task_context=(
                        f"{desc or ', '.join(elements)}; "
                        f"focus={focus}; only return the requested current value"
                    ),
                )
                if focus in ("price", "stock_price"):
                    entities = [
                        entity for entity in entities
                        if any(character.isdigit() for character in entity.value)
                    ]
                    entities = self._ensure_price_entity(focused_markdown, entities)

        screenshot_bytes = self._capture_screenshot(target_url, site)

        latency_ms = (time.time() - start) * 1000
        legacy_price_meta: Optional[dict] = None
        if extraction_result is not None and intent.entity_type == "cryptocurrency":
            legacy_price_meta = PriceExtractionResult(
                entity=extraction_result.entity_name,
                symbol=(intent.symbol or "BTC").upper(),
                quote_currency=extraction_result.currency or "USD",
                price=extraction_result.numeric_value,
                timestamp=extraction_result.timestamp,
                source_url=target_url,
                status="extracted" if extraction_result.status == "success" else (
                    "not_applicable" if extraction_result.status == "unsupported" else extraction_result.status
                ),
                confidence=extraction_result.confidence,
                source_method=extraction_result.extraction_method,
                failure_reason=extraction_result.failure_reason,
            ).model_dump()

        return ScoutEvent(
            run_id="",
            site_id=site.id,
            has_change=has_change,
            url=target_url,
            content_markdown=focused_markdown,
            content_html=scraped.html,
            content_hash=content_hash,
            metadata={
                **(scraped.metadata if isinstance(scraped.metadata, dict) else {}),
                "monitor_focus": focus,
                "monitored_elements": elements,
                "source_url": target_url,
                "is_coindesk_btc": bool(is_coindesk_url(target_url) and (intent.symbol or "").upper() == "BTC"),
                "monitoring_intent": intent.model_dump(),
                **({"entity_extraction": extraction_result.model_dump()} if extraction_result is not None else {}),
                **({"price_extraction": legacy_price_meta} if legacy_price_meta is not None else {}),
            },
            entities=entities,
            screenshot_bytes=screenshot_bytes,
            latency_ms=latency_ms,
        )

    @staticmethod
    def _ensure_price_entity(markdown: str, entities: list[Entity]) -> list[Entity]:
        """Keep price tracking reliable when an LLM omits the scalar value."""
        price_match = re.search(
            r"\bprice\b\s*[:=-]?\s*([$€£]\s?\d[\d,]*(?:\.\d{1,2})?|\d[\d,]*(?:\.\d{1,2})?\s?(?:USD|EUR|GBP))",
            markdown,
            re.IGNORECASE,
        )
        if not price_match:
            return entities
        value = price_match.group(1).strip()
        deterministic = Entity(
            entity_id="price",
            name="Price",
            value=value,
            unit="USD" if "$" in value or "USD" in value.upper() else None,
        )
        return [entity for entity in entities if entity.name.casefold() != "price"] + [deterministic]

    def _capture_screenshot(self, url: str, site: MonitorSite) -> Optional[bytes]:
        if not site.screenshot_enabled or self.screenshot_provider is None:
            return None
        try:
            return self.screenshot_provider.capture(url)
        except Exception:
            logger.warning("Screenshot capture failed")
            return None

    @staticmethod
    def _is_error_page(markdown: str) -> bool:
        lines = [line.strip().lower() for line in markdown.splitlines() if line.strip()]
        header = " ".join(lines[:8])
        return any(
            marker in header
            for marker in (
                "404 not found",
                "page not found",
                "product not found",
                "access denied",
                "internal server error",
            )
        ) and not any(
            marker in "\n".join(lines[:40])
            for marker in ("price", "stock price", "quote", "in stock", "out of stock")
        )
