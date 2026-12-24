"""Regression tests for prompt URL extraction, normalization, and Docker devtest SSRF bounds."""

from unittest.mock import MagicMock

from config import settings
from core.agents.scout import ScoutAgent
from db.models import MonitorSite
from src.modules.ai_agent import _explicit_url
from src.modules.local_scraper import LocalDevScraper, is_local_dev_target
from src.utils import is_valid_url, normalize_url


def test_explicit_url_extracts_docker_service_url_with_port_and_path():
    prompt = (
        "Monitor the price and availability of DemoTech Wireless Headphones on the following website: "
        "http://test-site:9000/demo-product.html\n\n"
        "Track the product's price in USD and its stock availability."
    )
    extracted = _explicit_url(prompt)
    assert extracted == "http://test-site:9000/demo-product.html"
    assert is_valid_url(extracted) is True


def test_explicit_url_preserves_http_scheme_port_path_and_query():
    assert _explicit_url("Check http://test-site:9000/demo-product.html?sku=DT-WH-001.") == (
        "http://test-site:9000/demo-product.html?sku=DT-WH-001"
    )
    assert _explicit_url("Check http://localhost:9000/monitor-test.html)") == (
        "http://localhost:9000/monitor-test.html"
    )
    assert _explicit_url("Check test-site:9000/demo-product.html") == (
        "https://test-site:9000/demo-product.html"
    )


def test_explicit_url_does_not_treat_bare_filename_as_hostname():
    assert _explicit_url("Monitor demo-product.html for changes") is None
    assert _explicit_url("Inspect config.json or report.pdf") is None


def test_explicit_url_preserves_public_https_and_domain_urls():
    assert _explicit_url("Monitor https://www.coindesk.com/price/bitcoin") == (
        "https://www.coindesk.com/price/bitcoin"
    )
    assert _explicit_url("Track prices on example.com/products") == (
        "https://example.com/products"
    )


def test_invalid_or_malformed_urls_rejected():
    assert is_valid_url("not a url") is False
    assert is_valid_url("ftp://example.com/file") is False
    assert normalize_url("http://test-site:9000/demo-product.html") == "http://test-site:9000/demo-product.html"


def test_scout_agent_falls_back_deterministically_on_llm_error_when_explicit_url_present():
    site = MonitorSite(
        id=4,
        user_id=1,
        instruction="Monitor the price and availability of DemoTech Wireless Headphones on http://test-site:9000/demo-product.html",
        url=None,
        threshold=2.0,
    )
    rate_limited = MagicMock(success=False, error="429 rate_limit_exceeded")
    scraped = MagicMock(
        success=True,
        html='<html><body><script type="application/ld+json">{"@type":"Product","name":"DemoTech Wireless Headphones","offers":{"@type":"Offer","price":"199.99","priceCurrency":"USD","availability":"https://schema.org/InStock"}}</script></body></html>',
        markdown="# DemoTech Wireless Headphones\nPrice: $199.99 USD\nAvailability: In stock",
        metadata={},
    )
    agent = ScoutAgent(parse_instruction=lambda _: rate_limited, scrape_url=lambda _: scraped)
    ev = agent.run(site, previous_snapshot=None)
    assert ev.error is None
    assert ev.url == "http://test-site:9000/demo-product.html"
    assert ev.metadata["entity_extraction"]["status"] == "success"
    assert ev.metadata["entity_extraction"]["structured_value"]["price"] == 199.99
    assert ev.metadata["entity_extraction"]["structured_value"]["availability"] == "in_stock"


def test_local_dev_scraper_allows_test_site_9000_and_blocks_other_internal_targets(monkeypatch):
    monkeypatch.setattr(settings, "ENV", "development", raising=False)
    monkeypatch.setattr(settings, "ALLOW_LOCAL_DEV_MONITORING", True, raising=False)
    monkeypatch.setattr(
        settings,
        "LOCAL_DEV_MONITOR_ORIGINS",
        "http://localhost:9000,http://test-site:9000",
        raising=False,
    )

    assert is_local_dev_target("http://test-site:9000/demo-product.html") is True
    assert is_local_dev_target("http://test-site:8000/demo-product.html") is False
    assert is_local_dev_target("http://backend:8000/health") is False
    assert is_local_dev_target("http://169.254.169.254/latest/meta-data/") is False
    assert is_local_dev_target("http://192.168.1.10/admin") is False

    scraper = LocalDevScraper()
    for blocked in (
        "http://test-site:8000/demo-product.html",
        "http://backend:8000/health",
        "http://169.254.169.254/latest/meta-data/",
        "http://192.168.1.10/admin",
    ):
        res = scraper.scrape(blocked)
        assert res.success is False
        assert "rejected" in (res.error or "").lower() or res.error
