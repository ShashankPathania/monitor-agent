"""Structured price extraction and noise normalization for CoinDesk Bitcoin monitoring."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import math
import re
from typing import Any, Literal, Optional
from urllib.parse import urlparse

from bs4 import BeautifulSoup
from pydantic import BaseModel, Field

from core.entities.models import Entity

_COINDESK_HOSTS = ("coindesk.com", "www.coindesk.com")
_PRICE_NUMBER_RE = re.compile(r"^\$?\s*([\d,]+(?:\.\d+)?)\s*(?:USD)?$", re.IGNORECASE)
_MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]+\)")
_COINDESK_IMAGE_URL_RE = re.compile(
    r"https?://[^\s)\"'>]*(?:coindesk\.com/resizer|cloudfront\.net|images\.ctfassets\.net|coindesk\.com/[^\s)\"'>]*\.(?:png|jpe?g|webp|svg))(?:\?[^\s)\"'>]*)?",
    re.IGNORECASE,
)
_COINDESK_NOISE_LINE_RE = re.compile(
    r"^(?:advertisement|sponsored|subscribe|sign up|cookie|menu|close|share|follow us)\b",
    re.IGNORECASE,
)


class PriceExtractionResult(BaseModel):
    """Structured extraction result for a monitored cryptocurrency price."""

    entity: str = "Bitcoin"
    symbol: str = "BTC"
    quote_currency: str = "USD"
    price: Optional[float] = None
    raw_price: Optional[str] = None
    timestamp: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    source_url: str = ""
    status: Literal["extracted", "missing", "ambiguous", "invalid", "not_applicable"]
    confidence: float = 0.0
    source_method: Optional[str] = None
    failure_reason: Optional[str] = None


def is_coindesk_url(url: Optional[str]) -> bool:
    """Return True when the URL points to CoinDesk."""
    if not url:
        return False
    host = (urlparse(url).hostname or "").lower()
    return host in _COINDESK_HOSTS or host.endswith(".coindesk.com")


def is_coindesk_bitcoin_target(
    url: Optional[str],
    instruction: str = "",
    elements: Optional[list[str]] = None,
    focus: str = "",
) -> bool:
    """Return True when monitoring Bitcoin price on CoinDesk."""
    if not is_coindesk_url(url):
        return False
    path = (urlparse(url or "").path or "").lower()
    if "/price/bitcoin" in path or "/price/btc" in path:
        return True
    combined = " ".join(
        [instruction or "", focus or "", *(str(e) for e in (elements or []))]
    ).lower()
    return "bitcoin" in combined or "btc" in combined


def normalize_coindesk_markdown(markdown: str) -> str:
    """Strip volatile CoinDesk image URLs and promo chrome without touching general sites."""
    if not markdown:
        return ""
    cleaned_lines: list[str] = []
    for raw_line in markdown.splitlines():
        line = _MD_IMAGE_RE.sub("", raw_line)
        line = _COINDESK_IMAGE_URL_RE.sub("", line)
        line = re.sub(r"\s+", " ", line).strip()
        if not line:
            continue
        if _COINDESK_NOISE_LINE_RE.match(line):
            continue
        cleaned_lines.append(line)
    return "\n".join(cleaned_lines)


def _parse_numeric_price(raw: Any) -> Optional[float]:
    """Parse a positive finite numeric USD price; returns None if invalid or non-positive."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        return val if (math.isfinite(val) and val > 0) else None
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    match = _PRICE_NUMBER_RE.match(text)
    if not match:
        return None
    try:
        val = float(match.group(1).replace(",", ""))
    except ValueError:
        return None
    return val if (math.isfinite(val) and val > 0) else None


def _asset_markers(entity_name: str, symbol: str) -> set[str]:
    e = entity_name.strip().lower()
    s = symbol.strip().lower()
    return {e, s, f"{s}-usd", f"{e}-usd"}


def _is_target_crypto_node(obj: dict[str, Any], entity_name: str = "Bitcoin", symbol: str = "BTC") -> bool:
    """Check whether a JSON dict explicitly refers to the requested cryptocurrency."""
    target_markers = _asset_markers(entity_name, symbol)
    markers = []
    for key in ("symbol", "slug", "name", "id", "code", "currency", "asset"):
        val = obj.get(key)
        if isinstance(val, str):
            markers.append(val.strip().lower())
    return any(m in target_markers for m in markers)


def _min_reasonable_crypto_price(symbol: str) -> float:
    return 100.0 if symbol.upper() == "BTC" else 10.0


def _collect_next_data_prices(
    node: Any,
    candidates: list[tuple[float, str]],
    invalid_seen: list[str],
    in_ctx: bool = False,
    entity_name: str = "Bitcoin",
    symbol: str = "BTC",
) -> None:
    min_price = _min_reasonable_crypto_price(symbol)
    if isinstance(node, dict):
        ctx_here = in_ctx or _is_target_crypto_node(node, entity_name, symbol)
        # Handle CoinDesk BPI shape for BTC: {"bpi": {"USD": {"rate_float": 65000.12}}}
        if symbol.upper() == "BTC":
            bpi = node.get("bpi")
            if isinstance(bpi, dict) and isinstance(bpi.get("USD"), dict):
                usd_node = bpi["USD"]
                raw = usd_node.get("rate_float") or usd_node.get("rate")
                val = _parse_numeric_price(raw)
                if val is not None and val >= min_price:
                    candidates.append((val, str(raw)))
                elif raw is not None:
                    invalid_seen.append(str(raw))

        if ctx_here:
            for key in ("price", "currentPrice", "usd", "rate_float", "last", "close", "value"):
                if key in node and not isinstance(node[key], (dict, list)):
                    raw = node[key]
                    val = _parse_numeric_price(raw)
                    if val is not None and val >= min_price:
                        candidates.append((val, str(raw)))
                    elif raw is not None and key in ("price", "currentPrice", "usd", "rate_float"):
                        invalid_seen.append(str(raw))

        target_keys = {entity_name.lower(), symbol.lower()}
        for k, v in node.items():
            child_ctx = ctx_here or k.lower() in target_keys
            _collect_next_data_prices(v, candidates, invalid_seen, child_ctx, entity_name, symbol)
    elif isinstance(node, list):
        for item in node:
            _collect_next_data_prices(item, candidates, invalid_seen, in_ctx, entity_name, symbol)


def _resolve_candidates(
    candidates: list[tuple[float, str]],
    source_url: str,
    timestamp: str,
    source_method: str,
    confidence: float,
) -> Optional[PriceExtractionResult]:
    """Return extracted or ambiguous result if candidates are present."""
    if not candidates:
        return None
    unique_prices: list[tuple[float, str]] = []
    for val, raw in candidates:
        if not any(abs(val - existing) / max(val, existing) <= 0.0001 for existing, _ in unique_prices):
            unique_prices.append((val, raw))

    values = [v for v, _ in unique_prices]
    if len(values) > 1:
        spread = (max(values) - min(values)) / max(values)
        if spread > 0.01:
            return PriceExtractionResult(
                price=None,
                timestamp=timestamp,
                source_url=source_url,
                status="ambiguous",
                confidence=0.0,
                source_method=source_method,
                failure_reason=(
                    f"Multiple conflicting Bitcoin USD prices found ({', '.join(f'${v:,.2f}' for v in values[:3])})"
                ),
            )

    chosen_val, chosen_raw = unique_prices[0]
    return PriceExtractionResult(
        price=round(chosen_val, 2),
        raw_price=chosen_raw,
        timestamp=timestamp,
        source_url=source_url,
        status="extracted",
        confidence=confidence,
        source_method=source_method,
        failure_reason=None,
    )


def _extract_from_json_ld(
    soup: BeautifulSoup,
    entity_name: str = "Bitcoin",
    symbol: str = "BTC",
) -> tuple[list[tuple[float, str]], list[str]]:
    candidates: list[tuple[float, str]] = []
    invalid_seen: list[str] = []
    min_price = _min_reasonable_crypto_price(symbol)
    e_lower = entity_name.lower()
    s_lower = symbol.lower()

    def _walk(obj: Any) -> None:
        if isinstance(obj, dict):
            text_blob = " ".join(
                str(obj.get(k, "")) for k in ("name", "alternateName", "tickerSymbol", "currency")
            ).lower()
            is_target = e_lower in text_blob or s_lower in text_blob
            quote = str(obj.get("priceCurrency") or obj.get("currency") or "USD").upper()
            if is_target and quote == "USD":
                for key in ("price", "currentExchangeRate", "lowPrice", "highPrice"):
                    if key in obj and not isinstance(obj[key], (dict, list)):
                        val = _parse_numeric_price(obj[key])
                        if val is not None and val >= min_price:
                            candidates.append((val, str(obj[key])))
                        elif obj[key] is not None:
                            invalid_seen.append(str(obj[key]))
            for v in obj.values():
                _walk(v)
        elif isinstance(obj, list):
            for item in obj:
                _walk(item)

    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        raw_json = script.string or script.get_text() or ""
        if not raw_json.strip():
            continue
        try:
            data = json.loads(raw_json)
        except json.JSONDecodeError:
            continue
        _walk(data)
    return candidates, invalid_seen


def _extract_from_dom_or_meta(
    soup: BeautifulSoup,
    entity_name: str = "Bitcoin",
    symbol: str = "BTC",
) -> tuple[list[tuple[float, str]], list[str]]:
    candidates: list[tuple[float, str]] = []
    invalid_seen: list[str] = []
    min_price = _min_reasonable_crypto_price(symbol)

    # 1. Explicit CoinDesk price testid/attribute selectors
    selectors = [
        "[data-testid='price']",
        "[data-test='price']",
        f"[data-testid='{entity_name.lower()}-price']",
        "[data-cy='price']",
    ]
    for selector in selectors:
        for el in soup.select(selector):
            text = el.get_text(" ", strip=True)
            val = _parse_numeric_price(text)
            if val is not None and val >= min_price:
                candidates.append((val, text))
            elif text:
                invalid_seen.append(text)
    if candidates:
        return candidates, invalid_seen

    # 2. Meta tags / title explicitly naming target cryptocurrency
    meta_texts: list[str] = []
    for meta in soup.find_all("meta"):
        prop = (meta.get("property") or meta.get("name") or "").lower()
        if prop in {"og:title", "twitter:title", "description", "og:description"}:
            content = meta.get("content") or ""
            if content:
                meta_texts.append(content)
    if soup.title and soup.title.string:
        meta_texts.append(soup.title.string)

    meta_price_re = re.compile(
        rf"(?:{re.escape(entity_name)}|{re.escape(symbol)})[^$\d]{{0,40}}\$\s?([\d,]+(?:\.\d{{1,8}})?)",
        re.IGNORECASE,
    )
    for text in meta_texts:
        for match in meta_price_re.finditer(text):
            val = _parse_numeric_price(match.group(1))
            if val is not None and val >= min_price:
                candidates.append((val, f"${match.group(1)}"))
    return candidates, invalid_seen


def _extract_from_markdown(
    markdown: str,
    entity_name: str = "Bitcoin",
    symbol: str = "BTC",
) -> tuple[list[tuple[float, str]], list[str]]:
    candidates: list[tuple[float, str]] = []
    invalid_seen: list[str] = []
    if not markdown:
        return candidates, invalid_seen
    min_price = _min_reasonable_crypto_price(symbol)

    # Require explicit non-prefixed "$" (rejects CA$, A$, HK$, NZ$, etc.) and reject B/M/T market cap suffixes
    crypto_price_re = re.compile(
        rf"(?:"
        rf"(?:{re.escape(entity_name)}(?!\s+(?:Cash|SV|Gold|Diamond)\b)(?:\s*\({re.escape(symbol)}\))?|{re.escape(symbol)}(?:/USD)?)\s*(?:Price)?\s*(?:is|:|\-|–|\|)\s*"
        rf"|(?:price|cost)\s+of\s+(?:one\s+)?(?:{re.escape(entity_name)}(?!\s+(?:Cash|SV|Gold|Diamond)\b)|{re.escape(symbol)})\s+(?:right\s+now\s+)?is\s+"
        rf")(?<![A-Z])\$\s?([\d,]+(?:\.\d{{1,8}})?)(?![\d.,BMTK%])",
        re.IGNORECASE,
    )
    _NON_SPOT_PREFIX_RE = re.compile(
        r"\b(?:market\s+cap|all[-\s]time\s+high|all[-\s]time\s+low|trading\s+volume|volume|previous\s+week)\b",
        re.IGNORECASE,
    )
    for match in crypto_price_re.finditer(markdown):
        prefix = markdown[max(0, match.start() - 40) : match.start()]
        if _NON_SPOT_PREFIX_RE.search(prefix):
            continue
        val = _parse_numeric_price(match.group(1))
        if val is not None and val >= min_price:
            candidates.append((val, f"${match.group(1)}"))

    if not candidates:
        lines = [line.strip() for line in markdown.splitlines() if line.strip()]
        heading_re = re.compile(
            rf"^(?:#+\s*)?(?:{re.escape(entity_name)}|{re.escape(symbol)})\b",
            re.IGNORECASE,
        )
        # Matches "$44,358.81", "$44,358.81 USD", or CoinDesk RSC "$44,358.81Down 13.84 percent..."
        # Rejects CA$/A$ prefixes and market cap / volume suffixes like "$892.50B" or "$56.15B"
        price_line_re = re.compile(
            r"^(?<![A-Z])\$\s?([\d,]+(?:\.\d{1,8})?)(?:\s*(?:USD)?$|(?:Up|Down|[+-]\d))",
            re.IGNORECASE,
        )
        for idx, line in enumerate(lines):
            if heading_re.match(line):
                window = lines[idx : min(len(lines), idx + 6)]
                for wline in window:
                    m = price_line_re.match(wline)
                    if m:
                        val = _parse_numeric_price(m.group(1))
                        if val is not None and val >= min_price:
                            candidates.append((val, f"${m.group(1)}"))
                            break
            if candidates:
                break
    return candidates, invalid_seen


def extract_generic_crypto_price(
    html: Optional[str],
    markdown: Optional[str],
    source_url: str,
    entity_name: str = "Bitcoin",
    symbol: str = "BTC",
    timestamp: Optional[str] = None,
) -> PriceExtractionResult:
    """Deterministically extract a cryptocurrency USD price from any website's HTML/markdown."""
    ts = timestamp or datetime.now(timezone.utc).isoformat()
    invalid_seen: list[str] = []

    if html:
        soup = BeautifulSoup(html, "html.parser")

        # Tier 1: JSON-LD
        ld_candidates, ld_invalid = _extract_from_json_ld(soup, entity_name, symbol)
        invalid_seen.extend(ld_invalid)
        resolved = _resolve_candidates(ld_candidates, source_url, ts, "json_ld", 0.95)
        if resolved is not None:
            return resolved.model_copy(update={"entity": entity_name, "symbol": symbol})

        # Tier 2: __NEXT_DATA__ or embedded JSON scripts
        for script in soup.find_all("script"):
            sid = (script.get("id") or "").strip()
            stype = (script.get("type") or "").strip().lower()
            if sid != "__NEXT_DATA__" and stype != "application/json":
                continue
            raw_json = script.string or script.get_text() or ""
            if not raw_json.strip():
                continue
            try:
                data = json.loads(raw_json)
            except json.JSONDecodeError:
                continue
            next_candidates: list[tuple[float, str]] = []
            _collect_next_data_prices(
                data, next_candidates, invalid_seen, False, entity_name, symbol
            )
            resolved = _resolve_candidates(next_candidates, source_url, ts, "embedded_json", 0.93)
            if resolved is not None:
                return resolved.model_copy(update={"entity": entity_name, "symbol": symbol})

        # Tier 3: DOM selectors / Meta tags
        dom_candidates, dom_invalid = _extract_from_dom_or_meta(soup, entity_name, symbol)
        invalid_seen.extend(dom_invalid)
        resolved = _resolve_candidates(dom_candidates, source_url, ts, "dom_selector", 0.88)
        if resolved is not None:
            return resolved.model_copy(update={"entity": entity_name, "symbol": symbol})

    # Tier 4: Scoped Markdown / prose extraction
    md_candidates, md_invalid = _extract_from_markdown(markdown or "", entity_name, symbol)
    invalid_seen.extend(md_invalid)
    resolved = _resolve_candidates(md_candidates, source_url, ts, "markdown_text", 0.82)
    if resolved is not None:
        return resolved.model_copy(update={"entity": entity_name, "symbol": symbol})

    if invalid_seen:
        return PriceExtractionResult(
            entity=entity_name,
            symbol=symbol,
            price=None,
            raw_price=invalid_seen[0],
            timestamp=ts,
            source_url=source_url,
            status="invalid",
            confidence=0.0,
            failure_reason=f"{entity_name} price value was invalid or non-numeric: {invalid_seen[0]!r}",
        )

    return PriceExtractionResult(
        entity=entity_name,
        symbol=symbol,
        price=None,
        timestamp=ts,
        source_url=source_url,
        status="missing",
        confidence=0.0,
        failure_reason=f"{entity_name} ({symbol}) USD price could not be located on {source_url}",
    )


def extract_coindesk_crypto_price(
    html: Optional[str],
    markdown: Optional[str],
    source_url: str,
    entity_name: str = "Bitcoin",
    symbol: str = "BTC",
    timestamp: Optional[str] = None,
) -> PriceExtractionResult:
    """Deterministically extract a cryptocurrency USD price from CoinDesk HTML/markdown."""
    ts = timestamp or datetime.now(timezone.utc).isoformat()
    invalid_seen: list[str] = []

    if html:
        soup = BeautifulSoup(html, "html.parser")

        # Tier 1: __NEXT_DATA__
        next_script = soup.find("script", id="__NEXT_DATA__")
        if next_script and (next_script.string or next_script.get_text()):
            try:
                next_data = json.loads(next_script.string or next_script.get_text())
                next_candidates: list[tuple[float, str]] = []
                _collect_next_data_prices(
                    next_data, next_candidates, invalid_seen, False, entity_name, symbol
                )
                resolved = _resolve_candidates(next_candidates, source_url, ts, "next_data", 0.98)
                if resolved is not None:
                    return resolved.model_copy(update={"entity": entity_name, "symbol": symbol})
            except json.JSONDecodeError:
                pass

        # Tier 2: JSON-LD
        ld_candidates, ld_invalid = _extract_from_json_ld(soup, entity_name, symbol)
        invalid_seen.extend(ld_invalid)
        resolved = _resolve_candidates(ld_candidates, source_url, ts, "json_ld", 0.95)
        if resolved is not None:
            return resolved.model_copy(update={"entity": entity_name, "symbol": symbol})

        # Tier 3: CoinDesk DOM selectors / Meta
        dom_candidates, dom_invalid = _extract_from_dom_or_meta(soup, entity_name, symbol)
        invalid_seen.extend(dom_invalid)
        resolved = _resolve_candidates(dom_candidates, source_url, ts, "dom_selector", 0.90)
        if resolved is not None:
            return resolved.model_copy(update={"entity": entity_name, "symbol": symbol})

    # Tier 4: Scoped Markdown fallback
    md_candidates, md_invalid = _extract_from_markdown(markdown or "", entity_name, symbol)
    invalid_seen.extend(md_invalid)
    resolved = _resolve_candidates(md_candidates, source_url, ts, "markdown_heading", 0.80)
    if resolved is not None:
        return resolved.model_copy(update={"entity": entity_name, "symbol": symbol})

    if invalid_seen:
        return PriceExtractionResult(
            entity=entity_name,
            symbol=symbol,
            price=None,
            raw_price=invalid_seen[0],
            timestamp=ts,
            source_url=source_url,
            status="invalid",
            confidence=0.0,
            failure_reason=f"{entity_name} price value was invalid or non-numeric: {invalid_seen[0]!r}",
        )

    return PriceExtractionResult(
        entity=entity_name,
        symbol=symbol,
        price=None,
        timestamp=ts,
        source_url=source_url,
        status="missing",
        confidence=0.0,
        failure_reason=f"{entity_name} ({symbol}) USD price could not be located in CoinDesk metadata or page content",
    )


def extract_coindesk_btc_price(
    html: Optional[str],
    markdown: Optional[str],
    source_url: str,
    timestamp: Optional[str] = None,
) -> PriceExtractionResult:
    """Deterministically extract Bitcoin (BTC) USD price from CoinDesk HTML/markdown."""
    return extract_coindesk_crypto_price(
        html=html,
        markdown=markdown,
        source_url=source_url,
        entity_name="Bitcoin",
        symbol="BTC",
        timestamp=timestamp,
    )


def price_result_to_entity(result: PriceExtractionResult) -> Optional[Entity]:
    """Convert an extracted PriceExtractionResult into a standard Entity."""
    if result.status != "extracted" or result.price is None:
        return None
    return Entity(
        entity_id="bitcoin_btc_usd_price",
        name="Bitcoin Price (USD)",
        value=f"${result.price:,.2f}",
        unit=result.quote_currency,
        context=f"{result.symbol}/{result.quote_currency}",
    )


def compare_btc_prices(
    old_meta: Optional[dict],
    new_meta: Optional[dict],
) -> dict[str, Any]:
    """Compare previous and current structured BTC price extraction metadata."""
    old_status = (old_meta or {}).get("status")
    new_status = (new_meta or {}).get("status")
    old_price = (old_meta or {}).get("price") if old_status == "extracted" else None
    new_price = (new_meta or {}).get("price") if new_status == "extracted" else None

    if new_price is None:
        reason = (
            (new_meta or {}).get("failure_reason")
            or "Current Bitcoin (BTC) USD price could not be extracted"
        )
        return {
            "entity": "Bitcoin",
            "symbol": "BTC",
            "quote_currency": "USD",
            "previous_price": old_price,
            "current_price": None,
            "absolute_change": None,
            "percent_change": None,
            "direction": None,
            "extraction_status": new_status or "missing",
            "failure_reason": reason,
            "confidence": (new_meta or {}).get("confidence", 0.0),
            "source_method": (new_meta or {}).get("source_method"),
            "timestamp": (new_meta or {}).get("timestamp"),
            "source_url": (new_meta or {}).get("source_url"),
        }

    if old_price is None:
        reason = (
            (old_meta or {}).get("failure_reason")
            or "Previous baseline snapshot has no valid Bitcoin (BTC) USD price"
        )
        return {
            "entity": "Bitcoin",
            "symbol": "BTC",
            "quote_currency": "USD",
            "previous_price": None,
            "current_price": float(new_price),
            "absolute_change": None,
            "percent_change": None,
            "direction": None,
            "extraction_status": "baseline_missing" if not old_meta else (old_status or "baseline_missing"),
            "failure_reason": reason,
            "confidence": (new_meta or {}).get("confidence", 0.0),
            "source_method": (new_meta or {}).get("source_method"),
            "timestamp": (new_meta or {}).get("timestamp"),
            "source_url": (new_meta or {}).get("source_url"),
        }

    prev = float(old_price)
    curr = float(new_price)
    abs_change = round(curr - prev, 2)
    pct_change = round(((curr - prev) / prev) * 100.0, 4) if prev > 0 else None
    if curr > prev:
        direction = "increase"
    elif curr < prev:
        direction = "decrease"
    else:
        direction = "unchanged"

    return {
        "entity": "Bitcoin",
        "symbol": "BTC",
        "quote_currency": "USD",
        "previous_price": prev,
        "current_price": curr,
        "absolute_change": abs_change,
        "percent_change": pct_change,
        "direction": direction,
        "extraction_status": "extracted",
        "failure_reason": None,
        "confidence": (new_meta or {}).get("confidence", 0.0),
        "source_method": (new_meta or {}).get("source_method"),
        "timestamp": (new_meta or {}).get("timestamp"),
        "source_url": (new_meta or {}).get("source_url"),
    }
