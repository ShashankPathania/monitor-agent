"""Pluggable entity extraction architecture, registry, and built-in extractors."""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime, timezone
import hashlib
import json
import math
import re
from typing import Any, Literal, Optional
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from bs4 import BeautifulSoup
from pydantic import BaseModel, Field

from core.entities.intent import MonitoringIntent
from core.entities.price_extractor import (
    extract_coindesk_crypto_price,
    extract_generic_crypto_price,
    is_coindesk_url,
    normalize_coindesk_markdown,
)


class EntityExtractionResult(BaseModel):
    """Unified typed result returned by all EntityExtractor implementations."""

    entity_name: str
    entity_type: str
    metric_name: str
    metric_type: str
    numeric_value: Optional[float] = None
    structured_value: Optional[Any] = None
    unit: Optional[str] = None
    currency: Optional[str] = None
    timestamp: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    source_url: str = ""
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    status: Literal["success", "missing", "ambiguous", "invalid", "unsupported"]
    extraction_method: Optional[str] = None
    failure_reason: Optional[str] = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class EntityExtractor(ABC):
    """Base interface for pluggable entity extractors."""

    name: str = "base"
    priority: int = 100  # Lower runs first

    @abstractmethod
    def supports(self, intent: MonitoringIntent, source_url: str) -> bool:
        """Return True if this extractor can handle the given intent and source."""

    @abstractmethod
    def extract(
        self,
        *,
        html: Optional[str],
        markdown: Optional[str],
        intent: MonitoringIntent,
        source_url: str,
    ) -> EntityExtractionResult:
        """Extract the structured entity/metric value from page content."""

    def normalize_content(self, markdown: str, source_url: str) -> str:
        """Optional source-specific noise normalization before diffing."""
        return markdown


class CryptoPriceExtractor(EntityExtractor):
    """Extracts cryptocurrency prices (CoinDesk BTC/ETH isolated provider)."""

    name = "crypto_price"
    priority = 10

    def supports(self, intent: MonitoringIntent, source_url: str) -> bool:
        return (
            intent.entity_type == "cryptocurrency"
            or intent.extraction_strategy == "crypto_price"
        )

    def normalize_content(self, markdown: str, source_url: str) -> str:
        if is_coindesk_url(source_url):
            return normalize_coindesk_markdown(markdown)
        return markdown

    def extract(
        self,
        *,
        html: Optional[str],
        markdown: Optional[str],
        intent: MonitoringIntent,
        source_url: str,
    ) -> EntityExtractionResult:
        ts = datetime.now(timezone.utc).isoformat()
        symbol = (intent.symbol or "BTC").upper()
        entity_name = intent.entity_name or "Bitcoin"

        if is_coindesk_url(source_url):
            res = extract_coindesk_crypto_price(
                html=html,
                markdown=markdown,
                source_url=source_url,
                entity_name=entity_name,
                symbol=symbol,
                timestamp=ts,
            )
        else:
            res = extract_generic_crypto_price(
                html=html,
                markdown=markdown,
                source_url=source_url,
                entity_name=entity_name,
                symbol=symbol,
                timestamp=ts,
            )

        status_map = {
            "extracted": "success",
            "missing": "missing",
            "ambiguous": "ambiguous",
            "invalid": "invalid",
            "not_applicable": "unsupported",
        }
        return EntityExtractionResult(
            entity_name=res.entity,
            entity_type="cryptocurrency",
            metric_name="price",
            metric_type="numeric",
            numeric_value=res.price,
            structured_value={
                "symbol": res.symbol,
                "quote_currency": res.quote_currency,
                "raw_price": res.raw_price,
            }
            if res.price is not None
            else None,
            unit=res.quote_currency,
            currency=res.quote_currency,
            timestamp=res.timestamp,
            source_url=source_url,
            confidence=res.confidence,
            status=status_map.get(res.status, "missing"),
            extraction_method=res.source_method,
            failure_reason=res.failure_reason,
            metadata={"symbol": res.symbol},
        )


_EXCLUDE_PRICE_CONTEXT_RE = re.compile(
    r"\b(?:shipping|delivery|freight|tax|vat|discount|save|off|coupon|review|rating|was|compare\s+at|msrp|list\s+price)\b",
    re.IGNORECASE,
)
_CURRENCY_SYMBOL_MAP = {"$": "USD", "€": "EUR", "£": "GBP"}
_NUMBER_RE = re.compile(r"([$€£])?\s*([\d,]+(?:\.\d{1,4})?)\s*(USD|EUR|GBP)?", re.IGNORECASE)


def _parse_money(text: str) -> tuple[Optional[float], Optional[str]]:
    if not text:
        return None, None
    cleaned = text.strip()
    m = _NUMBER_RE.search(cleaned)
    if not m:
        return None, None
    sym, num_str, code = m.groups()
    try:
        val = float(num_str.replace(",", ""))
    except ValueError:
        return None, None
    if not math.isfinite(val) or val <= 0:
        return None, None
    currency = code.upper() if code else _CURRENCY_SYMBOL_MAP.get(sym or "")
    return val, currency


def _normalize_availability(raw: str) -> Optional[str]:
    lower = (raw or "").lower()
    if any(k in lower for k in ("instock", "in stock", "in_stock", "available")):
        if "out of stock" in lower or "outofstock" in lower or "unavailable" in lower:
            return "out_of_stock"
        return "in_stock"
    if any(k in lower for k in ("outofstock", "out of stock", "out_of_stock", "sold out", "unavailable")):
        return "out_of_stock"
    return None


class ProductPriceExtractor(EntityExtractor):
    """Extracts structured product price & availability from JSON-LD, OpenGraph, and DOM."""

    name = "product_price"
    priority = 20

    def supports(self, intent: MonitoringIntent, source_url: str) -> bool:
        return (
            intent.entity_type == "product"
            or intent.extraction_strategy == "product_price"
        )

    def extract(
        self,
        *,
        html: Optional[str],
        markdown: Optional[str],
        intent: MonitoringIntent,
        source_url: str,
    ) -> EntityExtractionResult:
        ts = datetime.now(timezone.utc).isoformat()
        want_availability = intent.metric_name == "availability"

        if not html:
            return self._extract_from_markdown(markdown or "", intent, source_url, ts)

        soup = BeautifulSoup(html, "html.parser")
        candidates: list[tuple[float, Optional[str], str, Optional[str], Optional[str]]] = []
        # tuple: (price, currency, method, product_name, availability)
        invalid_reasons: list[str] = []

        # Tier 1: JSON-LD Product / Offer
        for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
            raw = script.string or script.get_text() or ""
            if not raw.strip():
                continue
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                continue
            self._collect_json_ld_products(data, candidates, invalid_reasons)

        if candidates:
            return self._finalize_product_candidates(
                candidates, intent, source_url, ts, confidence=0.95
            )

        # Tier 2: OpenGraph / Product Meta
        meta_price = None
        meta_currency = None
        meta_name = None
        meta_avail = None
        for meta in soup.find_all("meta"):
            prop = (meta.get("property") or meta.get("name") or "").lower()
            content = (meta.get("content") or "").strip()
            if not content:
                continue
            if prop in {"product:price:amount", "og:price:amount"}:
                meta_price = content
            elif prop in {"product:price:currency", "og:price:currency"}:
                meta_currency = content.upper()
            elif prop in {"og:title", "twitter:title"} and not meta_name:
                meta_name = content
            elif prop in {"product:availability", "og:availability"}:
                meta_avail = _normalize_availability(content)

        if meta_price is not None:
            val, inferred_curr = _parse_money(meta_price)
            if val is not None:
                candidates.append(
                    (val, meta_currency or inferred_curr, "product_meta", meta_name, meta_avail)
                )
                return self._finalize_product_candidates(
                    candidates, intent, source_url, ts, confidence=0.90
                )
            invalid_reasons.append(f"Invalid product meta price: {meta_price!r}")

        if want_availability and meta_avail is not None:
            return EntityExtractionResult(
                entity_name=meta_name or intent.entity_name,
                entity_type="product",
                metric_name="availability",
                metric_type="boolean",
                numeric_value=1.0 if meta_avail == "in_stock" else 0.0,
                structured_value={"availability": meta_avail, "name": meta_name},
                timestamp=ts,
                source_url=source_url,
                confidence=0.90,
                status="success",
                extraction_method="product_meta",
            )

        # Tier 3: Explicit DOM selectors (excluding shipping/tax/discount/review)
        if meta_avail is None:
            for avail_el in soup.select(".instock, .availability, [itemprop='availability']"):
                parsed_avail = _normalize_availability(avail_el.get("content") or avail_el.get_text(" ", strip=True))
                if parsed_avail is not None:
                    meta_avail = parsed_avail
                    break

        for selector in ("[itemprop='price']", "[data-testid='product-price']", ".product-price", ".price_color", ".price"):
            for el in soup.select(selector):
                context_text = " ".join([
                    el.get_text(" ", strip=True),
                    " ".join(el.get("class") or []),
                    el.parent.get_text(" ", strip=True) if el.parent else "",
                ])
                if _EXCLUDE_PRICE_CONTEXT_RE.search(context_text):
                    continue
                raw_attr = el.get("content") or el.get_text(" ", strip=True)
                val, curr = _parse_money(str(raw_attr))
                if val is not None and curr is None:
                    _, curr = _parse_money(el.get_text(" ", strip=True))
                if val is not None:
                    candidates.append((val, curr, "dom_selector", meta_name, meta_avail))

        if candidates:
            return self._finalize_product_candidates(
                candidates, intent, source_url, ts, confidence=0.85
            )

        if invalid_reasons:
            return EntityExtractionResult(
                entity_name=intent.entity_name,
                entity_type="product",
                metric_name=intent.metric_name,
                metric_type=intent.metric_type,
                timestamp=ts,
                source_url=source_url,
                confidence=0.0,
                status="invalid",
                failure_reason=invalid_reasons[0],
            )

        return self._extract_from_markdown(markdown or "", intent, source_url, ts)

    def _collect_json_ld_products(
        self,
        node: Any,
        candidates: list[tuple[float, Optional[str], str, Optional[str], Optional[str]]],
        invalid_reasons: list[str],
        product_name: Optional[str] = None,
    ) -> None:
        if isinstance(node, dict):
            node_type = str(node.get("@type") or "").lower()
            name = node.get("name") if isinstance(node.get("name"), str) else product_name
            if "product" in node_type or "offer" in node_type:
                avail = _normalize_availability(str(node.get("availability") or ""))
                if "price" in node and not isinstance(node["price"], (dict, list)):
                    raw_p = node["price"]
                    curr = str(node.get("priceCurrency") or "").upper() or None
                    val, parsed_curr = _parse_money(str(raw_p))
                    if val is not None:
                        candidates.append((val, curr or parsed_curr, "json_ld", name, avail))
                    else:
                        invalid_reasons.append(f"Invalid JSON-LD price value: {raw_p!r}")
                offers = node.get("offers")
                if offers is not None:
                    self._collect_json_ld_products(offers, candidates, invalid_reasons, name)
            for k, v in node.items():
                if k != "offers":
                    self._collect_json_ld_products(v, candidates, invalid_reasons, name)
        elif isinstance(node, list):
            for item in node:
                self._collect_json_ld_products(item, candidates, invalid_reasons, product_name)

    def _finalize_product_candidates(
        self,
        candidates: list[tuple[float, Optional[str], str, Optional[str], Optional[str]]],
        intent: MonitoringIntent,
        source_url: str,
        ts: str,
        confidence: float,
    ) -> EntityExtractionResult:
        unique: list[tuple[float, Optional[str], str, Optional[str], Optional[str]]] = []
        for item in candidates:
            if not any(abs(item[0] - u[0]) <= 0.01 and item[1] == u[1] for u in unique):
                unique.append(item)

        if len(unique) > 1:
            return EntityExtractionResult(
                entity_name=unique[0][3] or intent.entity_name,
                entity_type="product",
                metric_name=intent.metric_name,
                metric_type=intent.metric_type,
                timestamp=ts,
                source_url=source_url,
                confidence=0.0,
                status="ambiguous",
                extraction_method=unique[0][2],
                failure_reason=f"Multiple conflicting product prices found ({', '.join(str(u[0]) for u in unique[:3])})",
            )

        price, curr, method, name, avail = unique[0]
        if intent.currency and curr and intent.currency.upper() != curr.upper():
            return EntityExtractionResult(
                entity_name=name or intent.entity_name,
                entity_type="product",
                metric_name=intent.metric_name,
                metric_type=intent.metric_type,
                timestamp=ts,
                source_url=source_url,
                confidence=0.0,
                status="invalid",
                extraction_method=method,
                failure_reason=f"Currency mismatch: expected {intent.currency}, found {curr}",
            )

        if intent.metric_name == "availability":
            if avail is None:
                return EntityExtractionResult(
                    entity_name=name or intent.entity_name,
                    entity_type="product",
                    metric_name="availability",
                    metric_type="boolean",
                    timestamp=ts,
                    source_url=source_url,
                    confidence=0.0,
                    status="missing",
                    extraction_method=method,
                    failure_reason="Product availability indicator not found",
                )
            return EntityExtractionResult(
                entity_name=name or intent.entity_name,
                entity_type="product",
                metric_name="availability",
                metric_type="boolean",
                numeric_value=1.0 if avail == "in_stock" else 0.0,
                structured_value={"availability": avail, "name": name, "price": price, "currency": curr},
                timestamp=ts,
                source_url=source_url,
                confidence=confidence,
                status="success",
                extraction_method=method,
            )

        return EntityExtractionResult(
            entity_name=name or intent.entity_name,
            entity_type="product",
            metric_name="price",
            metric_type="numeric",
            numeric_value=round(price, 2),
            structured_value={"name": name, "price": round(price, 2), "currency": curr, "availability": avail},
            unit=curr,
            currency=curr,
            timestamp=ts,
            source_url=source_url,
            confidence=confidence,
            status="success",
            extraction_method=method,
        )

    def _extract_from_markdown(
        self,
        markdown: str,
        intent: MonitoringIntent,
        source_url: str,
        ts: str,
    ) -> EntityExtractionResult:
        if intent.metric_name == "availability":
            avail = _normalize_availability(markdown)
            if avail is not None:
                return EntityExtractionResult(
                    entity_name=intent.entity_name,
                    entity_type="product",
                    metric_name="availability",
                    metric_type="boolean",
                    numeric_value=1.0 if avail == "in_stock" else 0.0,
                    structured_value={"availability": avail},
                    timestamp=ts,
                    source_url=source_url,
                    confidence=0.75,
                    status="success",
                    extraction_method="markdown_label",
                )
            return EntityExtractionResult(
                entity_name=intent.entity_name,
                entity_type="product",
                metric_name="availability",
                metric_type="boolean",
                timestamp=ts,
                source_url=source_url,
                confidence=0.0,
                status="missing",
                failure_reason="Product availability indicator not found in page content",
            )

        for line in markdown.splitlines():
            if _EXCLUDE_PRICE_CONTEXT_RE.search(line):
                continue
            m = re.search(
                r"\b(?:price|cost)\b\s*[:=-]\s*([$€£]?\s*[\d,]+(?:\.\d{1,2})?\s*(?:USD|EUR|GBP)?)",
                line,
                re.IGNORECASE,
            )
            if m:
                val, curr = _parse_money(m.group(1))
                if val is not None:
                    return EntityExtractionResult(
                        entity_name=intent.entity_name,
                        entity_type="product",
                        metric_name="price",
                        metric_type="numeric",
                        numeric_value=round(val, 2),
                        structured_value={"price": round(val, 2), "currency": curr},
                        unit=curr,
                        currency=curr,
                        timestamp=ts,
                        source_url=source_url,
                        confidence=0.75,
                        status="success",
                        extraction_method="markdown_label",
                    )

        return EntityExtractionResult(
            entity_name=intent.entity_name,
            entity_type="product",
            metric_name=intent.metric_name,
            metric_type=intent.metric_type,
            timestamp=ts,
            source_url=source_url,
            confidence=0.0,
            status="missing",
            failure_reason="Product price could not be reliably located without ambiguity",
        )


class NumericMetricExtractor(EntityExtractor):
    """Extracts explicitly labeled numeric metrics (rating, percentage, quantity, count)."""

    name = "numeric_metric"
    priority = 30

    def supports(self, intent: MonitoringIntent, source_url: str) -> bool:
        return (
            intent.entity_type == "numeric_metric"
            or intent.extraction_strategy == "numeric_metric"
        )

    def extract(
        self,
        *,
        html: Optional[str],
        markdown: Optional[str],
        intent: MonitoringIntent,
        source_url: str,
    ) -> EntityExtractionResult:
        ts = datetime.now(timezone.utc).isoformat()
        text = markdown or ""
        if not text and html:
            text = BeautifulSoup(html, "html.parser").get_text("\n", strip=True)

        metric = re.escape(intent.metric_name)
        label_re = re.compile(
            rf"\b{metric}\b\s*[:=-]\s*([-+]?\d[\d,]*(?:\.\d+)?)\s*(%|stars?|units?|items?)?",
            re.IGNORECASE,
        )
        matches = []
        for line in text.splitlines():
            m = label_re.search(line)
            if m:
                try:
                    val = float(m.group(1).replace(",", ""))
                except ValueError:
                    continue
                matches.append((val, m.group(2) or intent.unit))

        if not matches:
            return EntityExtractionResult(
                entity_name=intent.entity_name,
                entity_type="numeric_metric",
                metric_name=intent.metric_name,
                metric_type="numeric",
                unit=intent.unit,
                timestamp=ts,
                source_url=source_url,
                confidence=0.0,
                status="missing",
                failure_reason=f"Explicitly labeled numeric value for {intent.metric_name!r} was not found",
            )

        distinct = {round(v, 4) for v, _ in matches}
        if len(distinct) > 1:
            return EntityExtractionResult(
                entity_name=intent.entity_name,
                entity_type="numeric_metric",
                metric_name=intent.metric_name,
                metric_type="numeric",
                timestamp=ts,
                source_url=source_url,
                confidence=0.0,
                status="ambiguous",
                failure_reason=f"Multiple conflicting values found for {intent.metric_name!r}",
            )

        val, unit = matches[0]
        return EntityExtractionResult(
            entity_name=intent.entity_name,
            entity_type="numeric_metric",
            metric_name=intent.metric_name,
            metric_type="numeric",
            numeric_value=val,
            unit=unit,
            timestamp=ts,
            source_url=source_url,
            confidence=0.85,
            status="success",
            extraction_method="labeled_metric",
        )


_TRACKING_PARAMS = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "ref", "fbclid", "gclid"}


def _canonicalize_item_url(raw_url: str) -> str:
    if not raw_url:
        return ""
    parsed = urlparse(raw_url.strip())
    kept = [(k, v) for k, v in parse_qsl(parsed.query) if k.lower() not in _TRACKING_PARAMS]
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path.rstrip("/"), "", urlencode(kept), ""))


def _stable_item_id(title: str, url: str = "", explicit_id: Optional[str] = None) -> str:
    if explicit_id:
        return str(explicit_id).strip()
    canonical = _canonicalize_item_url(url)
    if canonical:
        return hashlib.sha1(canonical.encode("utf-8")).hexdigest()[:12]
    normalized_title = re.sub(r"\s+", " ", title.strip().lower())
    return hashlib.sha1(normalized_title.encode("utf-8")).hexdigest()[:12]


class CollectionExtractor(EntityExtractor):
    """Extracts structured collections (job listings, products, articles, announcements)."""

    name = "collection"
    priority = 40

    def supports(self, intent: MonitoringIntent, source_url: str) -> bool:
        return (
            intent.entity_type == "collection"
            or intent.extraction_strategy == "collection"
        )

    def extract(
        self,
        *,
        html: Optional[str],
        markdown: Optional[str],
        intent: MonitoringIntent,
        source_url: str,
    ) -> EntityExtractionResult:
        ts = datetime.now(timezone.utc).isoformat()
        items: list[dict[str, str]] = []
        method = "markdown_list"

        if html:
            soup = BeautifulSoup(html, "html.parser")
            # 1. JSON-LD JobPosting / Article / ItemList
            for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
                raw = script.string or script.get_text() or ""
                if not raw.strip():
                    continue
                try:
                    data = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                self._collect_json_ld_items(data, items)
            if items:
                method = "json_ld"
            else:
                # 2. Semantic HTML elements with stable IDs, cards, or links
                for el in soup.select("[data-job-id], [data-item-id], article, .card, li"):
                    explicit_id = el.get("data-job-id") or el.get("data-item-id") or el.get("id")
                    heading = el.find(["h1", "h2", "h3", "h4"])
                    link = el.find("a", href=True)
                    if heading is not None:
                        title = heading.get_text(" ", strip=True)
                    elif link is not None:
                        title = link.get_text(" ", strip=True)
                    else:
                        title = el.get_text(" ", strip=True)
                    title = title.strip()
                    if not title or len(title) < 4:
                        continue
                    href = _canonicalize_item_url(str(link["href"])) if link else ""
                    # For .card without explicit ID or non-generic link, include subtitle/company to avoid collisions
                    if not explicit_id and not href:
                        sub = el.find(["h3", "h4", "p", "span"])
                        sub_txt = sub.get_text(" ", strip=True) if sub and sub is not heading else ""
                        id_seed = f"{title}::{sub_txt}" if sub_txt else title
                        item_id = _stable_item_id(id_seed, href, None)
                    else:
                        item_id = _stable_item_id(title, href, str(explicit_id) if explicit_id else None)
                    items.append({
                        "id": item_id,
                        "title": title,
                        "url": href,
                    })
                if items:
                    method = "html_collection"

        if not items and markdown:
            for line in markdown.splitlines():
                m = re.match(r"^\s*(?:[-*]|\d+\.)\s+\[([^\]]+)\]\(([^)]+)\)", line)
                if m:
                    title, href = m.group(1).strip(), _canonicalize_item_url(m.group(2))
                    items.append({"id": _stable_item_id(title, href), "title": title, "url": href})
                else:
                    plain = re.match(r"^\s*(?:[-*]|\d+\.)\s+(.+)$", line)
                    if plain and len(plain.group(1).strip()) >= 4:
                        title = plain.group(1).strip()
                        items.append({"id": _stable_item_id(title), "title": title, "url": ""})

        # Deduplicate by stable ID preserving order
        deduped: list[dict[str, str]] = []
        seen_ids: set[str] = set()
        for item in items:
            if item["id"] not in seen_ids:
                seen_ids.add(item["id"])
                deduped.append(item)

        if not deduped:
            return EntityExtractionResult(
                entity_name=intent.entity_name,
                entity_type="collection",
                metric_name=intent.metric_name,
                metric_type="collection",
                unit="items",
                timestamp=ts,
                source_url=source_url,
                confidence=0.0,
                status="missing",
                failure_reason=f"No structured {intent.entity_name} items could be extracted",
            )

        return EntityExtractionResult(
            entity_name=intent.entity_name,
            entity_type="collection",
            metric_name=intent.metric_name,
            metric_type="collection",
            numeric_value=float(len(deduped)),
            structured_value=deduped,
            unit="items",
            timestamp=ts,
            source_url=source_url,
            confidence=0.90 if method == "json_ld" else 0.82,
            status="success",
            extraction_method=method,
        )

    def _collect_json_ld_items(self, node: Any, items: list[dict[str, str]]) -> None:
        if isinstance(node, dict):
            t = str(node.get("@type") or "").lower()
            if any(k in t for k in ("jobposting", "article", "newsarticle", "blogposting", "listitem")):
                title = str(node.get("title") or node.get("name") or node.get("headline") or "").strip()
                url = _canonicalize_item_url(str(node.get("url") or ""))
                explicit_id = node.get("identifier") or node.get("@id")
                if isinstance(explicit_id, dict):
                    explicit_id = explicit_id.get("value")
                if title:
                    items.append({
                        "id": _stable_item_id(title, url, str(explicit_id) if explicit_id else None),
                        "title": title,
                        "url": url,
                    })
            for v in node.values():
                self._collect_json_ld_items(v, items)
        elif isinstance(node, list):
            for item in node:
                self._collect_json_ld_items(item, items)


class ExtractorRegistry:
    """Central registry selecting EntityExtractor implementations deterministically."""

    def __init__(self, extractors: Optional[list[EntityExtractor]] = None) -> None:
        self._extractors: list[EntityExtractor] = []
        for ext in extractors or []:
            self.register(ext)

    def register(self, extractor: EntityExtractor) -> None:
        self._extractors.append(extractor)
        self._extractors.sort(key=lambda e: e.priority)

    def select(self, intent: MonitoringIntent, source_url: str) -> list[EntityExtractor]:
        return [ext for ext in self._extractors if ext.supports(intent, source_url)]

    def normalize_content(self, markdown: str, intent: MonitoringIntent, source_url: str) -> str:
        text = markdown
        for ext in self.select(intent, source_url):
            text = ext.normalize_content(text, source_url)
        return text

    def extract(
        self,
        *,
        intent: MonitoringIntent,
        source_url: str,
        html: Optional[str],
        markdown: Optional[str],
    ) -> EntityExtractionResult:
        matching = self.select(intent, source_url)
        if not matching:
            return EntityExtractionResult(
                entity_name=intent.entity_name,
                entity_type=intent.entity_type,
                metric_name=intent.metric_name,
                metric_type=intent.metric_type,
                unit=intent.unit,
                currency=intent.currency,
                source_url=source_url,
                confidence=0.0,
                status="unsupported",
                failure_reason=f"No extractor registered for entity_type={intent.entity_type!r}",
            )

        last_result: Optional[EntityExtractionResult] = None
        for ext in matching:
            result = ext.extract(
                html=html, markdown=markdown, intent=intent, source_url=source_url
            )
            if result.status == "success":
                return result
            last_result = result
            if result.status in {"ambiguous", "invalid"}:
                return result
        assert last_result is not None
        return last_result


def default_registry() -> ExtractorRegistry:
    """Return the default registry with all implemented generic extractors."""
    return ExtractorRegistry(
        [
            CryptoPriceExtractor(),
            ProductPriceExtractor(),
            NumericMetricExtractor(),
            CollectionExtractor(),
        ]
    )
