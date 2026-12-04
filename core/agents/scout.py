import hashlib
import logging
import re
import time
from typing import Optional
from sqlalchemy.orm import Session

from core.agents.events import ScoutEvent

logger = logging.getLogger(__name__)
from core.entities.extractor import extract_entities
from core.entities.models import Entity
from core.llm.router import LLMRouter
from core.visual.screenshot import ScreenshotProvider
from db.models import MonitorSite, MonitorSnapshot
from src.modules import parse_instruction, scrape_url, focus_content, has_requested_signal


class ScoutAgent:
    def __init__(
        self,
        llm_router: Optional[LLMRouter] = None,
        db: Optional[Session] = None,
        parse_instruction=parse_instruction,
        scrape_url=scrape_url,
        screenshot_provider: Optional[ScreenshotProvider] = None,
    ):
        self.llm_router = llm_router
        self.db = db
        self.parse_instruction = parse_instruction
        self.scrape_url = scrape_url
        self.screenshot_provider = screenshot_provider

    def run(self, site: MonitorSite, previous_snapshot: Optional[MonitorSnapshot] = None) -> ScoutEvent:
        start = time.time()
        parsed = self.parse_instruction(site.instruction)
        if not parsed.success:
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
        elements = getattr(parsed, "elements_to_watch", []) or []
        focus = getattr(parsed, "focus", "") or ""
        if self._is_error_page(scraped.markdown):
            return ScoutEvent(
                run_id="", site_id=site.id, has_change=False, url=target_url,
                error="The resolved URL returned an error or not-found page. The site was not saved as a successful snapshot."
            )
        if not has_requested_signal(scraped.markdown, elements, focus):
            return ScoutEvent(
                run_id="", site_id=site.id, has_change=False, url=target_url,
                error="The page loaded, but it does not contain the requested signal. Check the URL or use a page that shows the value directly."
            )

        focused_markdown = focus_content(
            scraped.markdown,
            elements,
            focus,
        )
        content_hash = hashlib.md5(focused_markdown.encode("utf-8")).hexdigest()
        has_change = previous_snapshot is None or previous_snapshot.content_hash != content_hash

        entities: list[Entity] = []
        if has_change:
            entities = extract_entities(
                focused_markdown,
                self.llm_router,
                task_context=(
                    f"{parsed.description or ', '.join(elements)}; "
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
