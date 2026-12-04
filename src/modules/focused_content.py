"""Reduce scraped pages to the signal requested by the monitoring instruction."""

import re
from typing import Iterable


_PATTERNS = {
    "price": re.compile(
        r"\b(price|prix|cost|sale|deal|from)\b|[$€£]\s?\d|"
        r"\b\d[\d,.]*\s?(?:usd|eur|gbp|dollars?|euros?|pounds?)\b",
        re.IGNORECASE,
    ),
    "stock_price": re.compile(
        r"\b(stock price|share price|current price|current quote|quote|ticker|"
        r"price|prix|change|previous close|market cap|regular market price)\b|"
        r"[$€£]\s?\d|\b\d[\d,.]*\s?(?:usd|eur|gbp|dollars?|euros?)\b",
        re.IGNORECASE,
    ),
    "availability": re.compile(
        r"\b(in stock|out of stock|available|unavailable|availability|"
        r"inventory|left|remaining|disponible|stock)\b",
        re.IGNORECASE,
    ),
    "quantity": re.compile(
        r"\b(quantity|count|number of|remaining|left|total|units?|"
        r"quantité|nombre)\b|\b\d[\d,.]*\s?(?:units?|items?)\b",
        re.IGNORECASE,
    ),
}


def _request_text(elements: Iterable[str], focus: str) -> tuple[str, str]:
    safe_focus = focus if isinstance(focus, str) else ""
    safe_elements = elements if isinstance(elements, (list, tuple, set)) else []
    return safe_focus, " ".join([safe_focus, *[str(item) for item in safe_elements]]).lower()


def focus_content(markdown: str, elements: Iterable[str], focus: str = "") -> str:
    """Keep relevant lines for scalar requests; preserve full-page monitoring."""
    safe_focus, requested = _request_text(elements, focus)
    scalar_terms = ("price", "prix", "stock", "availability", "available", "quantity", "count")
    if safe_focus.lower() in ("", "full_page") and not any(term in requested for term in scalar_terms):
        return markdown

    patterns = _patterns_for_request(requested)
    if patterns is None:
        return markdown

    lines = markdown.splitlines()
    selected: set[int] = set()
    for index, line in enumerate(lines):
        if any(pattern.search(line) for pattern in patterns) and _is_relevant_line(line, requested):
            selected.update(range(max(0, index - 1), min(len(lines), index + 2)))
    focused = "\n".join(
        _compact_line(lines[index], patterns)
        for index in sorted(selected)
        if lines[index].strip() and _is_relevant_line(lines[index], requested)
    )
    return focused or ""


def _is_relevant_line(line: str, requested: str) -> bool:
    """Exclude navigation/table labels that match a broad stock-page vocabulary."""
    if any(term in requested for term in ("stock_price", "stock", "share", "quote", "ticker")):
        lowered = line.lower()
        if lowered.strip() in {"open", "high", "low", "close", "adj close"}:
            return False
        if "finance.yahoo.com/quote/" in lowered and not re.search(r"\b(?:usd|eur|gbp)\b|[$€£]\s?\d", lowered):
            return False
        if "yahoo finance" in lowered and not re.search(r"\d", line):
            return False
    return True


def _patterns_for_request(requested: str):
    patterns = []
    if any(term in requested for term in ("stock_price", "stock", "share", "quote", "ticker")):
        patterns.append(_PATTERNS["stock_price"])
    if any(term in requested for term in ("price", "prix", "cost", "sale")):
        patterns.append(_PATTERNS["price"])
    if any(term in requested for term in ("availability", "available", "in stock", "out of stock")):
        patterns.append(_PATTERNS["availability"])
    if any(term in requested for term in ("quantity", "count", "units", "remaining")):
        patterns.append(_PATTERNS["quantity"])
    return patterns or None


def _compact_line(line: str, patterns: list[re.Pattern[str]], limit: int = 600) -> str:
    """Prevent Firecrawl's concatenated navigation/media lines from leaking into diffs."""
    if len(line) <= limit:
        return line
    match = next((pattern.search(line) for pattern in patterns if pattern.search(line)), None)
    if match is None:
        return line[:limit].rstrip() + "…"
    start = max(0, match.start() - 180)
    end = min(len(line), match.end() + 420)
    prefix = "…" if start else ""
    suffix = "…" if end < len(line) else ""
    return prefix + line[start:end].strip() + suffix


def has_requested_signal(markdown: str, elements: Iterable[str], focus: str = "") -> bool:
    """Whether a scalar request has at least one matching line."""
    safe_focus, requested = _request_text(elements, focus)
    if safe_focus.lower() in ("", "full_page") and not any(
        term in requested
        for term in ("price", "prix", "stock", "availability", "available", "quantity", "count")
    ):
        return True
    patterns = _patterns_for_request(requested)
    return patterns is not None and any(pattern.search(markdown) for pattern in patterns)
