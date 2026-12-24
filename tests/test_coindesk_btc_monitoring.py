"""Tests for CoinDesk Bitcoin (BTC) structured price extraction, noise filtering, and threshold behavior."""

from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Optional

from core.agents.action import ActionAgent
from core.agents.analyst import AnalystAgent
from core.agents.scout import ScoutAgent
from core.actions.registry import ActionHandlerRegistry
from core.entities.price_extractor import (
    compare_btc_prices,
    extract_coindesk_btc_price,
    normalize_coindesk_markdown,
)
from db.models import MonitorChange, MonitorSite, MonitorSnapshot
from src.modules.content_comparator import ContentComparator
from src.modules.focused_content import focus_content


@dataclass
class _StubParsed:
    url: str
    elements_to_watch: list[str] = field(default_factory=lambda: ["bitcoin price"])
    description: str = "Monitor Bitcoin price change"
    keywords: list[str] = field(default_factory=lambda: ["bitcoin", "btc", "price"])
    success: bool = True
    raw_instruction: str = "monitor bitcoin price change"
    error: Optional[str] = None
    focus: str = "price"


@dataclass
class _StubScraped:
    success: bool = True
    markdown: str = ""
    html: str = ""
    metadata: dict = field(default_factory=dict)
    error: Optional[str] = None


def _coindesk_html_next_data(price: float, image_hash: str = "abc123") -> str:
    return f"""
    <html>
      <head><title>Bitcoin Price | BTC Price Index - CoinDesk</title></head>
      <body>
        <img src="https://www.coindesk.com/resizer/{image_hash}/cloudfront-us-east-1.images.arcpublishing.com/coindesk/test.jpg?w=1200" />
        <div>Related moves: $0.57, $69.06, $56.85, $14.48</div>
        <script id="__NEXT_DATA__" type="application/json">
          {{"props":{{"pageProps":{{"asset":{{"name":"Bitcoin","symbol":"BTC","price":{price},"currency":"USD"}}}}}}}}
        </script>
      </body>
    </html>
    """


def _coindesk_markdown(price_line: str, image_hash: str = "abc123") -> str:
    return (
        f"![CoinDesk Hero](https://www.coindesk.com/resizer/{image_hash}/img.png?t=12345)\n"
        "Advertisement\n"
        f"{price_line}\n"
        "Other tokens: $0.57 $69.06 $56.85 $14.48\n"
    )


def test_extract_btc_price_from_next_data_ignores_unrelated_dollars():
    html = _coindesk_html_next_data(84250.75)
    md = _coindesk_markdown("Bitcoin (BTC) $84,250.75")
    res = extract_coindesk_btc_price(html, md, "https://www.coindesk.com/price/bitcoin")
    assert res.status == "extracted"
    assert res.entity == "Bitcoin"
    assert res.symbol == "BTC"
    assert res.quote_currency == "USD"
    assert res.price == 84250.75
    assert res.source_method == "next_data"
    assert res.confidence >= 0.95
    assert res.failure_reason is None


def test_extract_btc_price_from_json_ld():
    html = """
    <html><head>
      <script type="application/ld+json">
        {"@type": "Product", "name": "Bitcoin (BTC)", "offers": {"price": "91234.50", "priceCurrency": "USD", "name": "Bitcoin"}}
      </script>
    </head><body></body></html>
    """
    res = extract_coindesk_btc_price(html, "", "https://www.coindesk.com/price/bitcoin")
    assert res.status == "extracted"
    assert res.price == 91234.50
    assert res.source_method == "json_ld"


def test_extract_btc_price_missing_does_not_grab_unrelated_dollars():
    html = "<html><body><div>Fees: $0.57, $69.06, $56.85, $14.48</div></body></html>"
    md = "Fees: $0.57\nPromo: $69.06\nCard: $56.85\nGas: $14.48"
    res = extract_coindesk_btc_price(html, md, "https://www.coindesk.com/price/bitcoin")
    assert res.status == "missing"
    assert res.price is None
    assert res.failure_reason is not None


def test_extract_btc_price_ambiguous_conflicting_candidates():
    html = """
    <html><body>
      <script id="__NEXT_DATA__" type="application/json">
        {"props":{"a":{"symbol":"BTC","price":80000},"b":{"symbol":"BTC","price":92000}}}
      </script>
    </body></html>
    """
    res = extract_coindesk_btc_price(html, "", "https://www.coindesk.com/price/bitcoin")
    assert res.status == "ambiguous"
    assert res.price is None
    assert "conflicting" in (res.failure_reason or "").lower()


def test_coindesk_noise_normalization_removes_dynamic_image_urls():
    md1 = _coindesk_markdown("Bitcoin (BTC) $80,000.00", image_hash="hash_one_111")
    md2 = _coindesk_markdown("Bitcoin (BTC) $80,000.00", image_hash="hash_two_222")
    norm1 = normalize_coindesk_markdown(md1)
    norm2 = normalize_coindesk_markdown(md2)
    assert "resizer" not in norm1
    assert "Advertisement" not in norm1
    assert norm1 == norm2


def test_compare_btc_prices_increase_decrease_unchanged():
    base = {"status": "extracted", "price": 80000.0, "confidence": 0.98}
    up = {"status": "extracted", "price": 84000.0, "confidence": 0.98}
    down = {"status": "extracted", "price": 76000.0, "confidence": 0.98}
    same = {"status": "extracted", "price": 80000.0, "confidence": 0.98}

    res_up = compare_btc_prices(base, up)
    assert res_up["direction"] == "increase"
    assert res_up["percent_change"] == 5.0
    assert res_up["absolute_change"] == 4000.0

    res_down = compare_btc_prices(base, down)
    assert res_down["direction"] == "decrease"
    assert res_down["percent_change"] == -5.0
    assert res_down["absolute_change"] == -4000.0

    res_same = compare_btc_prices(base, same)
    assert res_same["direction"] == "unchanged"
    assert res_same["percent_change"] == 0.0


def test_scout_and_analyst_end_to_end_coindesk_btc_baseline_and_threshold():
    site = MonitorSite(
        id=1,
        user_id=1,
        instruction="monitor bitcoin price change",
        url="https://www.coindesk.com/price/bitcoin",
        threshold=2.0,
        actions_enabled=["email"],
    )

    # 1. Baseline snapshot
    scout1 = ScoutAgent(
        parse_instruction=lambda _: _StubParsed(url="https://www.coindesk.com/price/bitcoin"),
        scrape_url=lambda _: _StubScraped(
            html=_coindesk_html_next_data(80000.0, "img1"),
            markdown=_coindesk_markdown("Bitcoin (BTC) $80,000.00", "img1"),
        ),
    )
    ev1 = scout1.run(site, previous_snapshot=None)
    assert ev1.error is None
    assert ev1.metadata["price_extraction"]["status"] == "extracted"
    assert ev1.metadata["price_extraction"]["price"] == 80000.0
    assert any(e.entity_id == "bitcoin_btc_usd_price" for e in ev1.entities)

    snap1 = MonitorSnapshot(
        id=10,
        site_id=1,
        content_markdown=ev1.content_markdown,
        content_hash=ev1.content_hash,
        status="success",
        extracted_entities=[e.model_dump() for e in ev1.entities],
        scrape_metadata=ev1.metadata,
    )

    # 2. Small +1.5% move (below 2.0% threshold) + volatile image URL change
    scout2 = ScoutAgent(
        parse_instruction=lambda _: _StubParsed(url="https://www.coindesk.com/price/bitcoin"),
        scrape_url=lambda _: _StubScraped(
            html=_coindesk_html_next_data(81200.0, "img2_volatile"),
            markdown=_coindesk_markdown("Bitcoin (BTC) $81,200.00", "img2_volatile"),
        ),
    )
    ev2 = scout2.run(site, previous_snapshot=snap1)
    assert ev2.has_change is True
    snap2 = MonitorSnapshot(
        id=11,
        site_id=1,
        content_markdown=ev2.content_markdown,
        content_hash=ev2.content_hash,
        status="success",
        extracted_entities=[e.model_dump() for e in ev2.entities],
        scrape_metadata=ev2.metadata,
    )

    analyst = AnalystAgent()
    analysis2 = analyst.run(ev2, snap1, snap2)
    assert analysis2.change_metric == "entity_percent"
    assert analysis2.metric_value == 1.5
    assert analysis2.change_type == "price_rise"
    assert analysis2.entity_price["direction"] == "increase"

    change2 = MonitorChange(
        id=100,
        site_id=1,
        change_score=analysis2.change_score,
        agent_reasoning={
            "change_metric": analysis2.change_metric,
            "metric_value": analysis2.metric_value,
            "entity_price": analysis2.entity_price,
        },
    )
    assert ActionAgent._threshold_reached(site, change2) is False

    # 3. Large -3.0% move (above 2.0% threshold)
    scout3 = ScoutAgent(
        parse_instruction=lambda _: _StubParsed(url="https://www.coindesk.com/price/bitcoin"),
        scrape_url=lambda _: _StubScraped(
            html=_coindesk_html_next_data(77600.0, "img3_volatile"),
            markdown=_coindesk_markdown("Bitcoin (BTC) $77,600.00", "img3_volatile"),
        ),
    )
    ev3 = scout3.run(site, previous_snapshot=snap1)
    snap3 = MonitorSnapshot(
        id=12,
        site_id=1,
        content_markdown=ev3.content_markdown,
        content_hash=ev3.content_hash,
        status="success",
        extracted_entities=[e.model_dump() for e in ev3.entities],
        scrape_metadata=ev3.metadata,
    )
    analysis3 = analyst.run(ev3, snap1, snap3)
    assert analysis3.change_metric == "entity_percent"
    assert analysis3.metric_value == 3.0
    assert analysis3.change_type == "price_drop"
    assert analysis3.entity_price["direction"] == "decrease"
    change3 = MonitorChange(
        id=101,
        site_id=1,
        change_score=analysis3.change_score,
        agent_reasoning={
            "change_metric": analysis3.change_metric,
            "metric_value": analysis3.metric_value,
            "entity_price": analysis3.entity_price,
        },
    )
    assert ActionAgent._threshold_reached(site, change3) is True


def test_missing_btc_price_never_triggers_threshold_on_page_noise():
    site = MonitorSite(
        id=2,
        user_id=1,
        instruction="monitor bitcoin price change",
        url="https://www.coindesk.com/price/bitcoin",
        threshold=2.0,
    )
    snap_old = MonitorSnapshot(
        id=20,
        site_id=2,
        content_markdown="Bitcoin (BTC) $80,000.00",
        content_hash="old",
        status="success",
        scrape_metadata={
            "is_coindesk_btc": True,
            "source_url": "https://www.coindesk.com/price/bitcoin",
            "price_extraction": {"status": "extracted", "price": 80000.0},
        },
    )
    snap_new = MonitorSnapshot(
        id=21,
        site_id=2,
        content_markdown="Promo $0.57\nPromo $69.06\nPromo $56.85\nPromo $14.48",
        content_hash="new",
        status="success",
        scrape_metadata={
            "is_coindesk_btc": True,
            "source_url": "https://www.coindesk.com/price/bitcoin",
            "price_extraction": {
                "status": "missing",
                "price": None,
                "failure_reason": "Bitcoin (BTC) USD price could not be located in CoinDesk metadata or page content",
            },
        },
    )
    ev = SimpleNamespace(
        run_id="r1",
        site_id=2,
        has_change=True,
        url="https://www.coindesk.com/price/bitcoin",
        content_html="",
    )
    analysis = AnalystAgent().run(ev, snap_old, snap_new)
    assert analysis.change_metric == "entity_percent_unavailable"
    assert analysis.metric_value is None
    assert "could not be located" in analysis.metric_label

    change = MonitorChange(
        id=102,
        site_id=2,
        change_score=25.0,  # large webpage diff
        agent_reasoning={
            "change_metric": analysis.change_metric,
            "metric_value": analysis.metric_value,
            "entity_price": analysis.entity_price,
        },
    )
    assert ActionAgent._threshold_reached(site, change) is False


def test_general_website_monitoring_preserves_dollar_values_regression():
    comp = ContentComparator(threshold=0.0)
    res = comp.compare("Product A\nPrice: $49.99", "Product A\nPrice: $59.99")
    assert res.has_changes is True
    assert res.change_score > 0
    focused = focus_content("Product A\nPrice: $49.99", ["price"], "price")
    assert "$49.99" in focused
