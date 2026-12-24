"""Tests for the development-only local HTTP monitor scraper."""

import http.server
import socket
import threading
import time
from unittest.mock import MagicMock, Mock, patch

import pytest
import requests

import src.modules as modules_pkg
from config import settings
from core.agents.scout import ScoutAgent
from core.security.outbound import OutboundRequestError, validate_public_url
from db.models import MonitorSite
from src.modules.local_scraper import (
    LocalDevScraper,
    _verify_connected_peer,
    is_local_dev_target,
    parse_allowed_local_origins,
)


def _make_html_server(html_body: str, status: int = 200, headers: dict[str, str] | None = None):
    extra_headers = headers or {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            encoded = html_body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            for k, v in extra_headers.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, format, *args):
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port


def _loopback_records(address: str, port: int):
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    sockaddr = (address, port, 0, 0) if family == socket.AF_INET6 else (address, port)
    return [(family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", sockaddr)]


def test_localhost_monitoring_succeeds_in_enabled_dev_mode(monkeypatch):
    html = (
        "<!doctype html><html><head><title>Local Test</title></head><body>"
        "<h1>test223w product</h1><p>Price: <strong>$5000</strong></p>"
        "<p>Availability: in stock</p></body></html>"
    )
    server, port = _make_html_server(html)
    try:
        monkeypatch.setattr(settings, "ENV", "development")
        monkeypatch.setattr(settings, "ALLOW_LOCAL_DEV_MONITORING", True)
        monkeypatch.setattr(settings, "LOCAL_DEV_MONITOR_ORIGINS", [f"http://localhost:{port}"])

        result = modules_pkg.scrape_url(f"http://localhost:{port}/monitor-test.html")

        assert result.success is True
        assert result.url == f"http://localhost:{port}/monitor-test.html"
        assert result.metadata["source"] == "local"
        assert result.metadata["status_code"] == 200
        assert result.metadata["title"] == "Local Test"
        assert "test223w product" in result.markdown
        assert "Price: $5000" in result.markdown
        assert "Availability: in stock" in result.markdown
        assert "<h1>test223w product</h1>" in result.html
    finally:
        server.shutdown()
        server.server_close()


def test_scout_agent_can_monitor_allowlisted_localhost_page(monkeypatch):
    html = (
        "<!doctype html><html><body>"
        "<h1>test223w product</h1><p>Price: $5000</p>"
        "<p>Availability: in stock</p></body></html>"
    )
    server, port = _make_html_server(html)
    try:
        monkeypatch.setattr(settings, "ENV", "development")
        monkeypatch.setattr(settings, "ALLOW_LOCAL_DEV_MONITORING", True)
        monkeypatch.setattr(settings, "LOCAL_DEV_MONITOR_ORIGINS", [f"http://localhost:{port}"])

        target = f"http://localhost:{port}/monitor-test.html"
        site = MonitorSite(
            id=1,
            user_id=1,
            instruction=f"Monitor price on {target}",
            threshold=1.0,
        )
        parsed = MagicMock(
            success=True,
            url=target,
            elements_to_watch=["price"],
            focus="price",
            description="Monitor price",
        )
        agent = ScoutAgent(
            parse_instruction=MagicMock(return_value=parsed),
            scrape_url=modules_pkg.scrape_url,
        )
        event = agent.run(site, previous_snapshot=None)

        assert event.error is None
        assert event.has_change is True
        assert event.url == target
        assert "Price: $5000" in (event.content_markdown or "")
        assert event.metadata["source"] == "local"
    finally:
        server.shutdown()
        server.server_close()


def test_127_0_0_1_works_only_when_exact_origin_is_allowlisted(monkeypatch):
    html = "<html><body><p>Price: $42</p></body></html>"
    server, port = _make_html_server(html)
    try:
        monkeypatch.setattr(settings, "ENV", "development")
        monkeypatch.setattr(settings, "ALLOW_LOCAL_DEV_MONITORING", True)
        monkeypatch.setattr(settings, "FIRECRAWL_API_KEY", "test-only-key")
        monkeypatch.setattr(settings, "LOCAL_DEV_MONITOR_ORIGINS", [f"http://localhost:{port}"])

        # localhost is allowlisted, 127.0.0.1 is NOT -> rejected via SSRF guard before Firecrawl
        rejected = modules_pkg.scrape_url(f"http://127.0.0.1:{port}/monitor-test.html")
        assert rejected.success is False
        assert "prohibited_destination" in (rejected.error or "")

        # Now explicitly allowlist http://127.0.0.1:{port}
        monkeypatch.setattr(settings, "LOCAL_DEV_MONITOR_ORIGINS", [f"http://127.0.0.1:{port}"])
        accepted = modules_pkg.scrape_url(f"http://127.0.0.1:{port}/monitor-test.html")
        assert accepted.success is True
        assert accepted.metadata["source"] == "local"
        assert "Price: $42" in accepted.markdown
    finally:
        server.shutdown()
        server.server_close()


def test_localhost_rejected_when_feature_disabled(monkeypatch):
    monkeypatch.setattr(settings, "ENV", "development")
    monkeypatch.setattr(settings, "ALLOW_LOCAL_DEV_MONITORING", False)
    monkeypatch.setattr(settings, "LOCAL_DEV_MONITOR_ORIGINS", ["http://localhost:9000"])
    monkeypatch.setattr(settings, "FIRECRAWL_API_KEY", "test-only-key")

    target = "http://localhost:9000/monitor-test.html"
    assert is_local_dev_target(target) is False

    result = modules_pkg.scrape_url(target)
    assert result.success is False
    assert "prohibited_destination" in (result.error or "")

    direct = LocalDevScraper().scrape(target)
    assert direct.success is False
    assert "prohibited_destination" in (direct.error or "")

    # Also rejected when flag is enabled but allowlist is empty
    monkeypatch.setattr(settings, "ALLOW_LOCAL_DEV_MONITORING", True)
    monkeypatch.setattr(settings, "LOCAL_DEV_MONITOR_ORIGINS", [])
    assert is_local_dev_target(target) is False
    assert "prohibited_destination" in (modules_pkg.scrape_url(target).error or "")


@pytest.mark.parametrize("env_value", ["production", "PRODUCTION", "staging", ""])
def test_localhost_rejected_outside_development_even_if_allowlist_populated(monkeypatch, env_value):
    monkeypatch.setattr(settings, "ENV", env_value)
    monkeypatch.setattr(settings, "ALLOW_LOCAL_DEV_MONITORING", True)
    monkeypatch.setattr(settings, "LOCAL_DEV_MONITOR_ORIGINS", ["http://localhost:9000", "http://127.0.0.1:9000"])
    monkeypatch.setattr(settings, "FIRECRAWL_API_KEY", "test-only-key")

    target = "http://localhost:9000/monitor-test.html"
    assert parse_allowed_local_origins() == frozenset()
    assert is_local_dev_target(target) is False

    routed = modules_pkg.scrape_url(target)
    assert routed.success is False
    assert "prohibited_destination" in (routed.error or "")

    direct = LocalDevScraper().scrape(target)
    assert direct.success is False
    assert "prohibited_destination" in (direct.error or "")


@pytest.mark.parametrize(
    "bad_target",
    [
        "http://localhost:8000/monitor-test.html",
        "https://localhost:9000/monitor-test.html",
        "http://192.168.1.50:9000/monitor-test.html",
        "http://169.254.169.254/latest/meta-data/",
        "http://evil.example:9000/monitor-test.html",
    ],
)
def test_unapproved_ports_and_hosts_are_rejected(monkeypatch, bad_target):
    monkeypatch.setattr(settings, "ENV", "development")
    monkeypatch.setattr(settings, "ALLOW_LOCAL_DEV_MONITORING", True)
    monkeypatch.setattr(settings, "FIRECRAWL_API_KEY", "test-only-key")
    # Also verify non-loopback entries accidentally added to allowlist are ignored
    monkeypatch.setattr(
        settings,
        "LOCAL_DEV_MONITOR_ORIGINS",
        ["http://localhost:9000", "http://192.168.1.50:9000", "http://evil.example:9000"],
    )

    assert is_local_dev_target(bad_target) is False
    direct = LocalDevScraper().scrape(bad_target)
    assert direct.success is False
    assert "prohibited_destination" in (direct.error or "")


@pytest.mark.parametrize(
    "redirect_location",
    [
        "https://public.example/steal",
        "http://10.0.0.5/internal",
        "http://169.254.169.254/latest/meta-data/",
        "http://localhost:8000/api/admin",
        "http://127.0.0.1:9000/monitor-test.html",
        "/other-local-page.html",
    ],
)
def test_redirects_to_non_allowlisted_or_external_destinations_rejected(monkeypatch, redirect_location):
    server, port = _make_html_server("", status=302, headers={"Location": redirect_location})
    try:
        monkeypatch.setattr(settings, "ENV", "development")
        monkeypatch.setattr(settings, "ALLOW_LOCAL_DEV_MONITORING", True)
        monkeypatch.setattr(settings, "LOCAL_DEV_MONITOR_ORIGINS", [f"http://localhost:{port}"])

        result = LocalDevScraper().scrape(f"http://localhost:{port}/start")
        assert result.success is False
        assert "redirect_not_allowed" in (result.error or "")
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize(
    "resolved_addresses",
    [
        ["93.184.216.34"],
        ["10.0.0.8"],
        ["127.0.0.1", "192.168.1.10"],
        ["0.0.0.0"],
    ],
)
def test_dns_resolving_to_non_loopback_address_is_rejected(monkeypatch, resolved_addresses):
    monkeypatch.setattr(settings, "ENV", "development")
    monkeypatch.setattr(settings, "ALLOW_LOCAL_DEV_MONITORING", True)
    monkeypatch.setattr(settings, "LOCAL_DEV_MONITOR_ORIGINS", ["http://localhost:9000"])

    def fake_resolver(host, port, **kwargs):
        records = []
        for addr in resolved_addresses:
            records.extend(_loopback_records(addr, port))
        return records

    scraper = LocalDevScraper(resolver=fake_resolver)
    result = scraper.scrape("http://localhost:9000/monitor-test.html")
    assert result.success is False
    assert "prohibited_destination" in (result.error or "")


def test_connected_peer_verification_rejects_non_loopback_or_mismatched_socket():
    bad_sock = Mock()
    bad_sock.getpeername.return_value = ("10.0.0.8", 9000)
    with pytest.raises(OutboundRequestError) as err:
        _verify_connected_peer(bad_sock, "127.0.0.1", 9000)
    assert err.value.code == "prohibited_destination"

    wrong_port_sock = Mock()
    wrong_port_sock.getpeername.return_value = ("127.0.0.1", 8000)
    with pytest.raises(OutboundRequestError) as err2:
        _verify_connected_peer(wrong_port_sock, "127.0.0.1", 9000)
    assert err2.value.code == "prohibited_destination"


def test_response_size_limit_and_no_proxy_inheritance_enforced(monkeypatch):
    html = "<html><body><p>" + ("A" * 500) + "</p></body></html>"
    server, port = _make_html_server(html)
    try:
        monkeypatch.setattr(settings, "ENV", "development")
        monkeypatch.setattr(settings, "ALLOW_LOCAL_DEV_MONITORING", True)
        monkeypatch.setattr(settings, "LOCAL_DEV_MONITOR_ORIGINS", [f"http://localhost:{port}"])
        monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9999")
        monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9999")

        oversized = LocalDevScraper(max_response_bytes=100).scrape(
            f"http://localhost:{port}/monitor-test.html"
        )
        assert oversized.success is False
        assert "response_too_large" in (oversized.error or "")

        # Succeeds when size cap permits despite HTTP_PROXY env var (trust_env=False)
        ok = LocalDevScraper(max_response_bytes=4096).scrape(
            f"http://localhost:{port}/monitor-test.html"
        )
        assert ok.success is True
    finally:
        server.shutdown()
        server.server_close()


def test_timeout_limit_is_enforced(monkeypatch):
    class SlowHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            time.sleep(0.4)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"<p>late</p>")

        def log_message(self, format, *args):
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), SlowHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setattr(settings, "ENV", "development")
        monkeypatch.setattr(settings, "ALLOW_LOCAL_DEV_MONITORING", True)
        monkeypatch.setattr(settings, "LOCAL_DEV_MONITOR_ORIGINS", [f"http://localhost:{port}"])

        scraper = LocalDevScraper(timeout=(1.0, 0.1))
        result = scraper.scrape(f"http://localhost:{port}/slow.html")
        assert result.success is False
        assert "request_timeout" in (result.error or "")
    finally:
        server.shutdown()
        server.server_close()


def test_public_urls_still_use_firecrawl_and_ssrf_guard(monkeypatch):
    monkeypatch.setattr(settings, "ENV", "development")
    monkeypatch.setattr(settings, "ALLOW_LOCAL_DEV_MONITORING", True)
    monkeypatch.setattr(settings, "LOCAL_DEV_MONITOR_ORIGINS", ["http://localhost:9000"])
    monkeypatch.setattr(settings, "FIRECRAWL_API_KEY", "test-only-key")

    def fake_getaddrinfo(host, port, **kwargs):
        if host == "public.example":
            return _loopback_records("93.184.216.34", port)
        return _loopback_records("127.0.0.1", port)

    monkeypatch.setattr("core.security.outbound.socket.getaddrinfo", fake_getaddrinfo)

    with patch("src.modules.firecrawl_scraper.FirecrawlApp") as app_cls:
        fake_app = Mock()
        fake_app._v2_client = Mock()
        fake_app.api_url = "https://api.firecrawl.dev"
        fake_app.scrape.return_value = {
            "markdown": "Price: $99",
            "html": "<p>Price: $99</p>",
            "metadata": {},
        }
        app_cls.return_value = fake_app

        res = modules_pkg.scrape_url("https://public.example/page")
        assert res.success is True
        assert res.markdown == "Price: $99"
        fake_app.scrape.assert_called_once()

    # Core outbound SSRF validator still rejects localhost unconditionally
    with pytest.raises(OutboundRequestError) as err:
        validate_public_url("http://localhost:9000/monitor-test.html")
    assert err.value.code == "prohibited_destination"


def test_docker_test_site_9000_origin_narrow_exception_and_ssrf_guards(monkeypatch):
    from src.modules.local_scraper import validate_local_dev_url

    monkeypatch.setattr(settings, "ENV", "development")
    monkeypatch.setattr(settings, "ALLOW_LOCAL_DEV_MONITORING", True)
    monkeypatch.setattr(
        settings,
        "LOCAL_DEV_MONITOR_ORIGINS",
        [
            "http://test-site:9000",
            "http://test-site:8000",
            "https://test-site:9000",
            "http://backend:8000",
            "http://172.18.0.5:9000",
            "http://169.254.169.254:80",
        ],
    )

    allowed = parse_allowed_local_origins()
    assert allowed == frozenset({("http", "test-site", 9000)})

    # Valid Docker bridge IP for exact http://test-site:9000 succeeds
    dest = validate_local_dev_url(
        "http://test-site:9000/monitor-test.html",
        resolver=lambda host, port, **kw: _loopback_records("172.18.0.5", port),
    )
    assert dest.hostname == "test-site"
    assert dest.port == 9000
    assert dest.addresses == ("172.18.0.5",)

    # Link-local / cloud metadata IP even for test-site:9000 must be rejected
    with pytest.raises(OutboundRequestError) as meta_err:
        validate_local_dev_url(
            "http://test-site:9000/monitor-test.html",
            resolver=lambda host, port, **kw: _loopback_records("169.254.169.254", port),
        )
    assert meta_err.value.code == "prohibited_destination"

    # Arbitrary Docker services, wrong ports, and raw private IPs remain rejected
    for blocked in (
        "http://test-site:8000/monitor-test.html",
        "https://test-site:9000/monitor-test.html",
        "http://backend:8000/health",
        "http://172.18.0.5:9000/monitor-test.html",
    ):
        assert is_local_dev_target(blocked) is False
        with pytest.raises(OutboundRequestError) as exc_info:
            validate_local_dev_url(
                blocked,
                resolver=lambda host, port, **kw: _loopback_records("172.18.0.5", port),
            )
        assert exc_info.value.code == "prohibited_destination"

    # Disabled outside development
    monkeypatch.setattr(settings, "ENV", "production")
    assert parse_allowed_local_origins() == frozenset()
    assert is_local_dev_target("http://test-site:9000/monitor-test.html") is False
