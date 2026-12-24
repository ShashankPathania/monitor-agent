"""Comprehensive tests for generic MonitoringIntent, ExtractorRegistry, comparison, and thresholds."""

from dataclasses import dataclass, field
from typing import Optional

from core.agents.action import ActionAgent
from core.agents.analyst import AnalystAgent
from core.agents.scout import ScoutAgent
from core.entities.comparison import (
    EntityComparisonResult,
    compare_extraction_results,
    evaluate_threshold,
)
from core.entities.extractors import (
    CollectionExtractor,
    CryptoPriceExtractor,
    EntityExtractionResult,
    ExtractorRegistry,
    NumericMetricExtractor,
    ProductPriceExtractor,
    default_registry,
)
from core.entities.intent import MonitoringIntent, resolve_monitoring_intent
from db.models import MonitorChange, MonitorSite, MonitorSnapshot


@dataclass
class _StubParsed:
    url: str
    elements_to_watch: list[str] = field(default_factory=list)
    description: str = ""
    keywords: list[str] = field(default_factory=list)
    success: bool = True
    raw_instruction: str = ""
    error: Optional[str] = None
    focus: str = ""


@dataclass
class _StubScraped:
    success: bool = True
    markdown: str = ""
    html: str = ""
    metadata: dict = field(default_factory=dict)
    error: Optional[str] = None


# ---------------------------------------------------------------------------
# 1. Intent Parsing
# ---------------------------------------------------------------------------

def test_intent_parsing_bitcoin_ethereum_product_jobs_policy_ambiguous():
    btc = resolve_monitoring_intent("Monitor Bitcoin price change", "https://www.coindesk.com/price/bitcoin")
    assert btc.entity_name == "Bitcoin"
    assert btc.entity_type == "cryptocurrency"
    assert btc.symbol == "BTC"
    assert btc.currency == "USD"
    assert btc.metric_type == "numeric"
    assert btc.comparison_strategy == "percentage_change"
    assert btc.extraction_strategy == "crypto_price"

    eth = resolve_monitoring_intent("Monitor Ethereum price change", "https://www.coindesk.com/price/ethereum")
    assert eth.entity_name == "Ethereum"
    assert eth.entity_type == "cryptocurrency"
    assert eth.symbol == "ETH"
    assert eth.currency == "USD"
    assert eth.extraction_strategy == "crypto_price"

    prod = resolve_monitoring_intent("Monitor the price of this product", "https://shop.example.com/item/1")
    assert prod.entity_type == "product"
    assert prod.metric_name == "price"
    assert prod.currency is None  # Never invented when not specified
    assert prod.extraction_strategy == "product_price"

    jobs = resolve_monitoring_intent("Monitor new senior Python developer jobs", "https://jobs.example.com/careers")
    assert jobs.entity_type == "collection"
    assert jobs.metric_name == "new_listings"
    assert jobs.comparison_strategy == "new_item_detection"
    assert jobs.extraction_strategy == "collection"

    policy = resolve_monitoring_intent("Monitor changes in the company's pricing policy", "https://example.com/pricing-policy")
    assert policy.entity_type == "content"
    assert policy.metric_name == "meaningful_content_changes"
    assert policy.comparison_strategy == "content_diff"

    ambig = resolve_monitoring_intent("monitor this", "https://example.com")
    assert ambig.is_ambiguous is True
    assert ambig.ambiguity_reason is not None
    assert ambig.confidence < 0.5


# ---------------------------------------------------------------------------
# 2. Extractor Registry & Extraction
# ---------------------------------------------------------------------------

def test_registry_selects_extractors_deterministically():
    reg = default_registry()
    btc_intent = resolve_monitoring_intent("Monitor Bitcoin price", "https://www.coindesk.com/price/bitcoin")
    selected = reg.select(btc_intent, "https://www.coindesk.com/price/bitcoin")
    assert selected[0].name == "crypto_price"

    prod_intent = resolve_monitoring_intent("Monitor product price", "https://shop.example.com/p/1")
    assert reg.select(prod_intent, "https://shop.example.com/p/1")[0].name == "product_price"

    job_intent = resolve_monitoring_intent("Monitor new jobs", "https://example.com/jobs")
    assert reg.select(job_intent, "https://example.com/jobs")[0].name == "collection"


def test_ethereum_coindesk_extraction():
    html = """
    <html><body>
      <script id="__NEXT_DATA__" type="application/json">
        {"props":{"pageProps":{"asset":{"name":"Ethereum","symbol":"ETH","price":3250.45,"currency":"USD"}}}}
      </script>
    </body></html>
    """
    reg = default_registry()
    intent = resolve_monitoring_intent("Monitor Ethereum price", "https://www.coindesk.com/price/ethereum")
    res = reg.extract(intent=intent, source_url="https://www.coindesk.com/price/ethereum", html=html, markdown="")
    assert res.status == "success"
    assert res.entity_name == "Ethereum"
    assert res.numeric_value == 3250.45
    assert res.currency == "USD"


def test_product_price_extractor_ignores_shipping_discount_and_reviews():
    html = """
    <html><head>
      <title>Noise Cancelling Headphones</title>
    </head><body>
      <div class="shipping-info">Shipping: <span class="price">$12.99</span></div>
      <div class="discount">Save <span class="price">$40.00</span> today!</div>
      <div class="review-summary">Rating: 4.8 stars</div>
      <div class="product-box">
        <span itemprop="price" content="199.99">$199.99</span>
      </div>
    </body></html>
    """
    intent = resolve_monitoring_intent("Monitor product price in USD", "https://shop.example.com/headphones")
    res = ProductPriceExtractor().extract(html=html, markdown="", intent=intent, source_url="https://shop.example.com/headphones")
    assert res.status == "success"
    assert res.numeric_value == 199.99
    assert res.currency == "USD"


def test_product_price_extractor_detects_currency_mismatch_and_ambiguity():
    html_eur = """
    <html><head>
      <script type="application/ld+json">
        {"@type":"Product","name":"Widget","offers":{"@type":"Offer","price":"50.00","priceCurrency":"EUR"}}
      </script>
    </head><body></body></html>
    """
    usd_intent = resolve_monitoring_intent("Monitor product price in USD", "https://shop.example.com/widget")
    res = ProductPriceExtractor().extract(html=html_eur, markdown="", intent=usd_intent, source_url="https://shop.example.com/widget")
    assert res.status == "invalid"
    assert "mismatch" in (res.failure_reason or "").lower()

    html_ambig = """
    <html><body>
      <span class="price">$100.00</span>
      <span class="price">$150.00</span>
    </body></html>
    """
    plain_intent = resolve_monitoring_intent("Monitor product price", "https://shop.example.com/widget")
    res_ambig = ProductPriceExtractor().extract(html=html_ambig, markdown="", intent=plain_intent, source_url="https://shop.example.com/widget")
    assert res_ambig.status == "ambiguous"
    assert res_ambig.numeric_value is None


def test_numeric_metric_extractor_requires_explicit_label():
    intent = resolve_monitoring_intent("Monitor product rating", "https://example.com/item")
    res_ok = NumericMetricExtractor().extract(
        html=None,
        markdown="Random number 99\nRating: 4.7 stars",
        intent=intent,
        source_url="https://example.com/item",
    )
    assert res_ok.status == "success"
    assert res_ok.numeric_value == 4.7

    res_missing = NumericMetricExtractor().extract(
        html=None,
        markdown="There are 42 things on this page near rating word",
        intent=intent,
        source_url="https://example.com/item",
    )
    assert res_missing.status == "missing"
    assert res_missing.numeric_value is None


def test_collection_extractor_uses_stable_ids_and_strips_tracking():
    html1 = """
    <html><body>
      <ul>
        <li data-job-id="job-101"><a href="https://jobs.example.com/101?utm_source=abc">Senior Python Engineer</a></li>
        <li data-job-id="job-102"><a href="https://jobs.example.com/102?ref=xyz">Backend Engineer</a></li>
      </ul>
    </body></html>
    """
    html2 = """
    <html><body>
      <ul>
        <li data-job-id="job-101"><a href="https://jobs.example.com/101?utm_source=different">Senior Python Engineer</a></li>
        <li data-job-id="job-102"><a href="https://jobs.example.com/102">Backend Engineer</a></li>
        <li data-job-id="job-103"><a href="https://jobs.example.com/103">Staff AI Engineer</a></li>
      </ul>
    </body></html>
    """
    intent = resolve_monitoring_intent("Monitor new Python developer jobs", "https://jobs.example.com")
    ext1 = CollectionExtractor().extract(html=html1, markdown="", intent=intent, source_url="https://jobs.example.com")
    ext2 = CollectionExtractor().extract(html=html2, markdown="", intent=intent, source_url="https://jobs.example.com")
    comp = compare_extraction_results(ext1, ext2, intent)
    assert comp.extraction_status == "success"
    assert len(comp.added_items) == 1
    assert comp.added_items[0]["id"] == "job-103"
    assert len(comp.removed_items) == 0


# ---------------------------------------------------------------------------
# 3. Comparison & Threshold Edge Cases
# ---------------------------------------------------------------------------

def test_comparison_zero_previous_missing_and_incompatible_units():
    intent = resolve_monitoring_intent("Monitor product price", "https://shop.example.com/x")

    zero_old = EntityExtractionResult(
        entity_name="Widget", entity_type="product", metric_name="price", metric_type="numeric",
        numeric_value=0.0, currency="USD", unit="USD", status="success", source_url="https://shop.example.com/x",
    )
    curr_10 = EntityExtractionResult(
        entity_name="Widget", entity_type="product", metric_name="price", metric_type="numeric",
        numeric_value=10.0, currency="USD", unit="USD", status="success", source_url="https://shop.example.com/x",
    )
    comp_zero = compare_extraction_results(zero_old, curr_10, intent)
    assert comp_zero.percent_change is None
    assert comp_zero.absolute_change == 10.0
    assert "zero" in (comp_zero.failure_reason or "").lower()

    comp_baseline = compare_extraction_results(None, curr_10, intent)
    assert comp_baseline.extraction_status == "baseline_missing"

    curr_eur = EntityExtractionResult(
        entity_name="Widget", entity_type="product", metric_name="price", metric_type="numeric",
        numeric_value=12.0, currency="EUR", unit="EUR", status="success", source_url="https://shop.example.com/x",
    )
    comp_unit = compare_extraction_results(curr_10, curr_eur, intent)
    assert comp_unit.extraction_status == "invalid"
    assert "incompatible" in (comp_unit.failure_reason or "").lower()


def test_directional_and_collection_thresholds():
    # Decrease by > 5%
    dec_intent = resolve_monitoring_intent("Monitor product price decreases by more than 5%", "https://shop.example.com/x")
    up_comp = EntityComparisonResult(
        entity_name="Widget", entity_type="product", metric_name="price", metric_type="numeric",
        previous_value=100.0, current_value=110.0, percent_change=10.0, direction="increase", extraction_status="success",
    )
    down_comp = EntityComparisonResult(
        entity_name="Widget", entity_type="product", metric_name="price", metric_type="numeric",
        previous_value=100.0, current_value=92.0, percent_change=-8.0, direction="decrease", extraction_status="success",
    )
    assert evaluate_threshold(dec_intent, up_comp, change_score=0.0, threshold=5.0) is False
    assert evaluate_threshold(dec_intent, down_comp, change_score=0.0, threshold=5.0) is True

    # 3 or more new job listings
    job_intent = resolve_monitoring_intent("Monitor 3 or more new Python jobs", "https://jobs.example.com")
    two_new = EntityComparisonResult(
        entity_name="job listings", entity_type="collection", metric_name="new_listings", metric_type="collection",
        extraction_status="success", added_items=[{"id": "1"}, {"id": "2"}], has_entity_change=True,
    )
    three_new = EntityComparisonResult(
        entity_name="job listings", entity_type="collection", metric_name="new_listings", metric_type="collection",
        extraction_status="success", added_items=[{"id": "1"}, {"id": "2"}, {"id": "3"}], has_entity_change=True,
    )
    assert evaluate_threshold(job_intent, two_new, change_score=10.0, threshold=1.0) is False
    assert evaluate_threshold(job_intent, three_new, change_score=10.0, threshold=1.0) is True


# ---------------------------------------------------------------------------
# 4. End-to-End Pipeline (Scout -> Analyst -> ActionAgent)
# ---------------------------------------------------------------------------

def test_end_to_end_product_price_drop_pipeline():
    site = MonitorSite(
        id=99,
        user_id=1,
        instruction="Monitor the price of this product",
        url="https://shop.example.com/camera",
        threshold=5.0,
    )
    html_old = '<html><body><script type="application/ld+json">{"@type":"Product","name":"Camera","offers":{"price":"500.00","priceCurrency":"USD"}}</script></body></html>'
    html_new = '<html><body><script type="application/ld+json">{"@type":"Product","name":"Camera","offers":{"price":"450.00","priceCurrency":"USD"}}</script></body></html>'

    scout1 = ScoutAgent(
        parse_instruction=lambda _: _StubParsed(url="https://shop.example.com/camera", focus="price", elements_to_watch=["price"]),
        scrape_url=lambda _: _StubScraped(html=html_old, markdown="Camera Price: $500.00"),
    )
    ev1 = scout1.run(site, previous_snapshot=None)
    snap1 = MonitorSnapshot(
        id=1, site_id=99, content_markdown=ev1.content_markdown, content_hash=ev1.content_hash,
        status="success", extracted_entities=[e.model_dump() for e in ev1.entities], scrape_metadata=ev1.metadata,
    )

    scout2 = ScoutAgent(
        parse_instruction=lambda _: _StubParsed(url="https://shop.example.com/camera", focus="price", elements_to_watch=["price"]),
        scrape_url=lambda _: _StubScraped(html=html_new, markdown="Camera Price: $450.00"),
    )
    ev2 = scout2.run(site, previous_snapshot=snap1)
    snap2 = MonitorSnapshot(
        id=2, site_id=99, content_markdown=ev2.content_markdown, content_hash=ev2.content_hash,
        status="success", extracted_entities=[e.model_dump() for e in ev2.entities], scrape_metadata=ev2.metadata,
    )

    analysis = AnalystAgent().run(ev2, snap1, snap2)
    assert analysis.change_metric == "entity_percent"
    assert analysis.metric_value == 10.0
    assert analysis.change_type == "price_drop"
    assert analysis.entity_comparison["direction"] == "decrease"

    change = MonitorChange(
        id=500,
        site_id=99,
        change_score=analysis.change_score,
        agent_reasoning={
            "change_metric": analysis.change_metric,
            "metric_value": analysis.metric_value,
            "entity_comparison": analysis.entity_comparison,
            "monitoring_intent": analysis.monitoring_intent,
        },
    )
    assert ActionAgent._threshold_reached(site, change) is True


# ---------------------------------------------------------------------------
# 5. Live-Format & Edge-Case Regressions + Isolated DB Persistence (Scenarios A-I)
# ---------------------------------------------------------------------------

def test_coindesk_rsc_live_markdown_format_btc_and_eth():
    from core.entities.price_extractor import extract_coindesk_crypto_price, _parse_numeric_price

    btc_md = (
        "# Bitcoin\n\nBTC\n\n#1\n\n"
        "$44,358.81Down 13.84 percent13.84%($7,126.90)\n"
        "Market Cap$892.50BDown 13.84 percent13.84%\n"
        "Other: $0.57 $10 Free Crypto\n"
    )
    res_btc = extract_coindesk_crypto_price(
        html="<html><body><h1>Bitcoin</h1></body></html>",
        markdown=btc_md,
        source_url="https://www.coindesk.com/price/bitcoin",
        entity_name="Bitcoin",
        symbol="BTC",
    )
    assert res_btc.status == "extracted"
    assert res_btc.price == 44358.81
    assert res_btc.source_method == "markdown_heading"

    eth_md = "# Ethereum\n\nETH\n\n#2\n\n$2,815.40Up 2.15 percent2.15%\n"
    res_eth = extract_coindesk_crypto_price(
        html="<html><body><h1>Ethereum</h1></body></html>",
        markdown=eth_md,
        source_url="https://www.coindesk.com/price/ethereum",
        entity_name="Ethereum",
        symbol="ETH",
    )
    assert res_eth.status == "extracted"
    assert res_eth.price == 2815.40

    # Infinity / NaN / negative rejection
    assert _parse_numeric_price(float("inf")) is None
    assert _parse_numeric_price(float("nan")) is None
    assert _parse_numeric_price(-100.0) is None


def test_product_price_color_and_instock_availability_and_missing_availability():
    html = """
    <html><body>
      <h1>A Light in the Attic</h1>
      <p class="price_color">£51.77</p>
      <p class="instock availability">In stock (22 available)</p>
    </body></html>
    """
    price_intent = resolve_monitoring_intent("Monitor product price", "https://books.toscrape.com/item/1")
    res_p = ProductPriceExtractor().extract(html=html, markdown="", intent=price_intent, source_url="https://books.toscrape.com/item/1")
    assert res_p.status == "success"
    assert res_p.numeric_value == 51.77
    assert res_p.currency == "GBP"

    avail_intent = resolve_monitoring_intent("Monitor product availability", "https://books.toscrape.com/item/1")
    res_a = ProductPriceExtractor().extract(html=html, markdown="", intent=avail_intent, source_url="https://books.toscrape.com/item/1")
    assert res_a.status == "success"
    assert res_a.structured_value["availability"] == "in_stock"

    # Missing availability must NOT be treated as out_of_stock
    html_no_avail = '<html><body><script type="application/ld+json">{"@type":"Product","name":"Item","offers":{"price":"10.00","priceCurrency":"USD"}}</script></body></html>'
    res_missing_a = ProductPriceExtractor().extract(html=html_no_avail, markdown="", intent=avail_intent, source_url="https://shop.example.com/item")
    assert res_missing_a.status == "missing"
    assert res_missing_a.structured_value is None


def test_collection_card_extraction_and_modified_item():
    html1 = """
    <html><body>
      <div class="card"><h2 class="title">Senior Python Developer</h2><p>Acme Corp</p></div>
      <div class="card"><h2 class="title">Data Engineer</h2><p>Beta LLC</p></div>
    </body></html>
    """
    html2 = """
    <html><body>
      <div class="card"><h2 class="title">Senior Python Developer</h2><p>Acme Corp</p></div>
      <div class="card"><h2 class="title">Staff ML Engineer</h2><p>Gamma AI</p></div>
    </body></html>
    """
    intent = resolve_monitoring_intent("Monitor new jobs", "https://jobs.example.com")
    e1 = CollectionExtractor().extract(html=html1, markdown="", intent=intent, source_url="https://jobs.example.com")
    e2 = CollectionExtractor().extract(html=html2, markdown="", intent=intent, source_url="https://jobs.example.com")
    assert e1.status == "success"
    assert len(e1.structured_value) == 2
    comp = compare_extraction_results(e1, e2, intent)
    assert len(comp.added_items) == 1
    assert comp.added_items[0]["title"] == "Staff ML Engineer"
    assert len(comp.removed_items) == 1
    assert comp.removed_items[0]["title"] == "Data Engineer"


def test_isolated_db_persistence_and_restart_scenario_i(tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from db.base import Base
    from db.models import User

    db_file = tmp_path / "isolated_entity.db"
    engine = create_engine(f"sqlite:///{db_file}")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)

    # Session 1: establish baseline + persist first snapshot
    s1 = Session()
    user = User(email="isolated@example.com", hashed_password="hash", is_active=True)
    s1.add(user)
    s1.flush()
    site = MonitorSite(
        user_id=user.id,
        instruction="Monitor Bitcoin price change",
        url="https://www.coindesk.com/price/bitcoin",
        threshold=2.0,
        active=True,
    )
    s1.add(site)
    s1.commit()
    site_id = site.id

    scout1 = ScoutAgent(
        parse_instruction=lambda _: _StubParsed(url="https://www.coindesk.com/price/bitcoin", focus="price", elements_to_watch=["price"]),
        scrape_url=lambda _: _StubScraped(
            html="<html><body><h1>Bitcoin</h1></body></html>",
            markdown="# Bitcoin\nBTC\n$50,000.00Up 1.0 percent",
        ),
    )
    ev1 = scout1.run(site, previous_snapshot=None)
    snap1 = MonitorSnapshot(
        site_id=site_id,
        content_markdown=ev1.content_markdown,
        content_hash=ev1.content_hash,
        status="success",
        extracted_entities=[e.model_dump() for e in ev1.entities],
        scrape_metadata=ev1.metadata,
    )
    s1.add(snap1)
    s1.commit()
    s1.close()

    # Session 2 (simulated process restart): reload baseline and run second check (+4%)
    s2 = Session()
    reloaded_site = s2.get(MonitorSite, site_id)
    prev_snap = (
        s2.query(MonitorSnapshot)
        .filter_by(site_id=site_id, status="success")
        .order_by(MonitorSnapshot.scraped_at.desc())
        .first()
    )
    assert prev_snap is not None
    assert prev_snap.scrape_metadata["entity_extraction"]["numeric_value"] == 50000.0

    scout2 = ScoutAgent(
        parse_instruction=lambda _: _StubParsed(url="https://www.coindesk.com/price/bitcoin", focus="price", elements_to_watch=["price"]),
        scrape_url=lambda _: _StubScraped(
            html="<html><body><h1>Bitcoin</h1></body></html>",
            markdown="# Bitcoin\nBTC\n$52,000.00Up 4.0 percent",
        ),
    )
    ev2 = scout2.run(reloaded_site, previous_snapshot=prev_snap)
    snap2 = MonitorSnapshot(
        site_id=site_id,
        content_markdown=ev2.content_markdown,
        content_hash=ev2.content_hash,
        status="success",
        extracted_entities=[e.model_dump() for e in ev2.entities],
        scrape_metadata=ev2.metadata,
    )
    s2.add(snap2)
    s2.flush()

    analysis = AnalystAgent().run(ev2, prev_snap, snap2)
    assert analysis.change_metric == "entity_percent"
    assert analysis.metric_value == 4.0
    assert analysis.entity_comparison["previous_value"] == 50000.0
    assert analysis.entity_comparison["current_value"] == 52000.0
    assert analysis.entity_comparison["direction"] == "increase"

    change = MonitorChange(
        site_id=site_id,
        change_score=analysis.change_score,
        change_type=analysis.change_type,
        severity=analysis.severity,
        diff_summary=analysis.semantic_diff_summary,
        old_snapshot_id=prev_snap.id,
        new_snapshot_id=snap2.id,
        agent_reasoning={
            "change_metric": analysis.change_metric,
            "metric_value": analysis.metric_value,
            "metric_label": analysis.metric_label,
            "entity_comparison": analysis.entity_comparison,
            "monitoring_intent": analysis.monitoring_intent,
            "entity_price": analysis.entity_price,
        },
    )
    s2.add(change)
    s2.commit()
    assert ActionAgent._threshold_reached(reloaded_site, change) is True
    s2.close()
    engine.dispose()


def test_scout_reuses_persisted_url_on_llm_rate_limit():
    site = MonitorSite(
        id=2,
        user_id=1,
        instruction="monitor bitcoin price change",
        url="https://www.coindesk.com/price/bitcoin",
        threshold=2.0,
    )
    rate_limited = _StubParsed(url="", success=False, error="Error code: 429 - rate_limit_exceeded")
    agent = ScoutAgent(
        parse_instruction=lambda _: rate_limited,
        scrape_url=lambda _: _StubScraped(
            html="<html><body><h1>Bitcoin</h1></body></html>",
            markdown="# Bitcoin\nBTC\n$44,500.00Down 1.0 percent",
        ),
    )
    ev = agent.run(site, previous_snapshot=None)
    assert ev.error is None
    assert ev.url == "https://www.coindesk.com/price/bitcoin"
    assert ev.metadata["entity_extraction"]["status"] == "success"
    assert ev.metadata["entity_extraction"]["numeric_value"] == 44500.0


def test_crypto_price_extractor_works_on_coinbase_and_other_sites():
    coinbase_md = (
        "# Bitcoin\n"
        "Price of BTC is $44,856.23 right now. Looking at Bitcoin's historical prices...\n"
        "BTC Price was $44,797.44\n"
        "CA$63,489.98\n"
        "£34,397.33\n"
    )
    reg = default_registry()
    intent = resolve_monitoring_intent("Monitor Bitcoin price", "https://www.coinbase.com/price/bitcoin")
    res = reg.extract(
        intent=intent,
        source_url="https://www.coinbase.com/price/bitcoin",
        html="<html><body><h1>Bitcoin</h1></body></html>",
        markdown=coinbase_md,
    )
    assert res.status == "success"
    assert res.numeric_value == 44856.23
    assert res.currency == "USD"
    assert res.entity_name == "Bitcoin"

    # Generic JSON-LD crypto page (e.g. any exchange/tracker)
    generic_html = """
    <html><head>
      <script type="application/ld+json">
        {"@type": "ExchangeRateSpecification", "name": "Ethereum (ETH)", "currentExchangeRate": "2845.60", "currency": "USD"}
      </script>
    </head><body></body></html>
    """
    eth_intent = resolve_monitoring_intent("Monitor Ethereum price", "https://www.kraken.com/prices/ethereum")
    res_eth = reg.extract(
        intent=eth_intent,
        source_url="https://www.kraken.com/prices/ethereum",
        html=generic_html,
        markdown="",
    )
    assert res_eth.status == "success"
    assert res_eth.numeric_value == 2845.60
    assert res_eth.currency == "USD"


def test_llm_router_falls_back_to_qwen3_4b_on_groq_429_and_strips_think_tags(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import MagicMock
    from config import settings
    from core.llm.config import TaskProfile
    from core.llm.router import LLMRouter

    monkeypatch.setattr(settings, "OLLAMA_ENABLED", True, raising=False)
    monkeypatch.setattr(settings, "OLLAMA_MODEL", "qwen3:4b", raising=False)
    monkeypatch.setattr(settings, "OLLAMA_PREFER_SIMPLE_TASKS", False, raising=False)

    cfg = settings.load_llm_router_config()
    assert cfg["ollama_fallback"]["model"] == "qwen3:4b"
    assert cfg["ollama_fallback"]["timeout"] == settings.OLLAMA_TIMEOUT_SECONDS

    router = LLMRouter(cfg)
    assert router.route(TaskProfile(name="report", complexity="simple")).provider != "ollama"

    groq_client = MagicMock()
    groq_client.chat.completions.create.side_effect = RuntimeError("429 rate_limit_exceeded")

    ollama_client = MagicMock()
    ollama_client.chat.completions.create.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="<think>internal</think>\nFinal summary."))],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
    )

    monkeypatch.setattr(
        router,
        "_get_client",
        lambda c: ollama_client if c.provider == "ollama" else groq_client,
    )

    resp = router.chat(
        [{"role": "user", "content": "Summarize"}],
        TaskProfile(name="report", complexity="simple"),
    )
    assert resp.model == "qwen3:4b"
    assert resp.content == "Final summary."
