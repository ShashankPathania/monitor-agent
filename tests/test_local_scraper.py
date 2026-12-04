import json
import logging
import socket
from unittest.mock import Mock, patch

import pytest
import requests

from config import settings
from src.modules.firecrawl_scraper import (
    FirecrawlResourceLimitError,
    FirecrawlScraper,
    _BoundedFirecrawlHttpClient,
)


def test_scraper_rejects_loopback_before_calling_firecrawl(caplog):
    scraper = FirecrawlScraper(api_key="not-used")
    scraper.client.scrape = Mock()

    target = "http://127.0.0.1:8000/monitor.html"
    with caplog.at_level(logging.WARNING):
        result = scraper.scrape(target)

    assert result.success is False
    assert "prohibited_destination" in result.error
    assert "127.0.0.1" not in result.error
    assert "127.0.0.1" not in caplog.text
    scraper.client.scrape.assert_not_called()


def test_scraper_validates_public_target_before_remote_fetch(monkeypatch):
    monkeypatch.setattr(
        "core.security.outbound.socket.getaddrinfo",
        lambda host, port, **kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", port))
        ],
    )
    scraper = FirecrawlScraper(api_key="not-used")
    scraper.client.scrape = Mock(
        return_value={"markdown": "Price: $100", "html": "", "metadata": {}}
    )

    result = scraper.scrape("https://public.example/monitor.html")

    assert result.success is True
    assert result.markdown == "Price: $100"
    scraper.client.scrape.assert_called_once()
    assert scraper.client.scrape.call_args.kwargs["timeout"] == 30000


def test_scraper_rejects_content_over_combined_local_limit(monkeypatch):
    monkeypatch.setattr(settings, "FIRECRAWL_MAX_CONTENT_BYTES", 10)
    monkeypatch.setattr(
        "core.security.outbound.socket.getaddrinfo",
        lambda host, port, **kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", port))
        ],
    )
    scraper = FirecrawlScraper(api_key="not-used")
    scraper.client.scrape = Mock(
        return_value={"markdown": "123456", "html": "12345", "metadata": {}}
    )

    result = scraper.scrape("https://public.example/monitor.html")

    assert result.success is False
    assert result.error == "Firecrawl content exceeded the configured size limit"
    scraper.client.scrape.assert_called_once()


def test_scraper_rejects_metadata_over_configured_limit(monkeypatch):
    monkeypatch.setattr(settings, "FIRECRAWL_MAX_METADATA_BYTES", 10)
    monkeypatch.setattr(
        "core.security.outbound.socket.getaddrinfo",
        lambda host, port, **kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", port))
        ],
    )
    scraper = FirecrawlScraper(api_key="not-used")
    scraper.client.scrape = Mock(
        return_value={"markdown": "price", "html": "", "metadata": {"title": "long title"}}
    )

    result = scraper.scrape("https://public.example/monitor.html")

    assert result.success is False
    assert result.error == "Firecrawl metadata exceeded the configured size limit"
    scraper.client.scrape.assert_called_once()


def test_scraper_uses_bounded_transport_with_firecrawl_sdk(monkeypatch):
    monkeypatch.setattr(
        "core.security.outbound.socket.getaddrinfo",
        lambda host, port, **kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", port))
        ],
    )
    body = json.dumps({
        "success": True,
        "data": {
            "markdown": "Current price: $42",
            "html": "<p>Current price: $42</p>",
            "metadata": {"title": "Sample item"},
        },
    }).encode("utf-8")
    response = requests.Response()
    response.status_code = 200
    response.headers = {}
    response.iter_content = Mock(return_value=[body])
    scraper = FirecrawlScraper(api_key="not-used")

    with patch("src.modules.firecrawl_scraper.requests.post", return_value=response) as post:
        result = scraper.scrape("https://public.example/monitor.html")

    assert result.success is True
    assert result.markdown == "Current price: $42"
    assert result.metadata["title"] == "Sample item"
    assert post.call_args.kwargs["stream"] is True


def test_firecrawl_http_client_rejects_oversized_content_length_before_read():
    response = Mock()
    response.status_code = 200
    response.headers = {"Content-Length": "5"}
    client = _BoundedFirecrawlHttpClient(
        api_key="not-used",
        api_url="https://api.firecrawl.dev",
        max_response_bytes=4,
        timeout_seconds=1,
    )

    with patch("src.modules.firecrawl_scraper.requests.post", return_value=response) as post:
        with pytest.raises(FirecrawlResourceLimitError, match="response exceeded"):
            client.post("/v2/scrape", {"url": "https://public.example"})

    post.assert_called_once()
    assert post.call_args.kwargs["stream"] is True
    assert post.call_args.kwargs["timeout"] == (1, 1)
    response.iter_content.assert_not_called()
    response.close.assert_called_once()


def test_firecrawl_http_client_caps_chunked_response_without_content_length():
    response = Mock()
    response.status_code = 200
    response.headers = {}
    response.iter_content.return_value = [b"1234", b"5"]
    client = _BoundedFirecrawlHttpClient(
        api_key="not-used",
        api_url="https://api.firecrawl.dev",
        max_response_bytes=4,
        timeout_seconds=1,
    )

    with patch("src.modules.firecrawl_scraper.requests.post", return_value=response):
        with pytest.raises(FirecrawlResourceLimitError, match="response exceeded"):
            client.post("/v2/scrape", {"url": "https://public.example"})

    response.close.assert_called_once()


def test_search_limits_provider_result_count(monkeypatch):
    monkeypatch.setattr(settings, "FIRECRAWL_MAX_SEARCH_RESULTS", 2)
    scraper = FirecrawlScraper(api_key="not-used")
    scraper.client.search = Mock(return_value={"data": []})

    assert scraper.search("monitor query", limit=20) == []
    scraper.client.search.assert_called_once_with("monitor query", limit=2, timeout=30000)


def test_scrape_multiple_rejects_batches_over_configured_limit(monkeypatch):
    monkeypatch.setattr(settings, "FIRECRAWL_MAX_BATCH_URLS", 1)
    scraper = FirecrawlScraper(api_key="not-used")
    scraper.scrape = Mock()

    with pytest.raises(ValueError, match="batch exceeds"):
        scraper.scrape_multiple(["https://example.com", "https://example.org"])

    scraper.scrape.assert_not_called()


def test_scraper_rejects_hostname_resolving_to_private_address(monkeypatch):
    monkeypatch.setattr(
        "core.security.outbound.socket.getaddrinfo",
        lambda host, port, **kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("192.168.1.10", port))
        ],
    )
    scraper = FirecrawlScraper(api_key="not-used")
    scraper.client.scrape = Mock()

    result = scraper.scrape("https://private.example/monitor.html")

    assert result.success is False
    assert "prohibited_destination" in result.error
    scraper.client.scrape.assert_not_called()
