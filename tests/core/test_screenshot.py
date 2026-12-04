from contextlib import contextmanager
from io import BytesIO
import socket
from unittest.mock import MagicMock

import pytest
from PIL import Image

from config import settings
from core.visual.screenshot import (
    PlaywrightScreenshotProvider,
    ScreenshotError,
    ScreenshotProvider,
    StaticScreenshotProvider,
)


def _write_test_png(path, **kwargs):
    with Image.new("RGB", (1, 1), (255, 0, 0)) as image:
        image.save(path, format="PNG")


def _public_dns(host, port, **kwargs):
    return [
        (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", port))
    ]


def test_static_provider_returns_png_bytes():
    provider = StaticScreenshotProvider(width=100, height=50, color=(255, 0, 0))
    data = provider.capture("https://example.com")
    assert data.startswith(b"\x89PNG")


def test_static_provider_can_produce_different_images():
    red = StaticScreenshotProvider(width=10, height=10, color=(255, 0, 0))
    blue = StaticScreenshotProvider(width=10, height=10, color=(0, 0, 255))
    assert red.capture("x") != blue.capture("x")


def test_static_provider_preserves_black_color():
    black = StaticScreenshotProvider(width=10, height=10, color=(0, 0, 0))
    data = black.capture("x")
    with Image.open(BytesIO(data)) as image:
        assert image.getpixel((0, 0)) == (0, 0, 0)


def test_playwright_provider_delegates_to_browser():
    mock_playwright = MagicMock()
    mock_browser = MagicMock()
    mock_context = MagicMock()
    mock_page = MagicMock()
    mock_playwright.chromium.launch.return_value = mock_browser
    mock_browser.new_context.return_value = mock_context
    mock_context.new_page.return_value = mock_page
    mock_page.evaluate.return_value = {
        "width": 1280,
        "height": 720,
        "domChars": 100,
        "domNodes": 1,
    }
    mock_page.screenshot.side_effect = _write_test_png

    @contextmanager
    def mock_sync_playwright():
        yield mock_playwright

    provider = PlaywrightScreenshotProvider(
        _sync_playwright=mock_sync_playwright,
        _resolver=_public_dns,
    )
    result = provider.capture("https://example.com")

    assert result.startswith(b"\x89PNG")
    mock_browser.new_context.assert_called_once_with(
        viewport={"width": 1280, "height": 720},
        service_workers="block",
    )
    mock_page.goto.assert_called_once_with(
        "https://example.com",
        wait_until="networkidle",
        timeout=settings.BROWSER_NAVIGATION_TIMEOUT_MS,
    )
    mock_page.route.assert_called_once()
    mock_page.route_web_socket.assert_called_once()
    websocket_handler = mock_page.route_web_socket.call_args.args[1]
    mock_websocket = MagicMock()
    websocket_handler(mock_websocket)
    mock_websocket.close.assert_called_once_with(
        code=1008,
        reason="Outbound WebSockets are disabled",
    )
    launch_args = mock_playwright.chromium.launch.call_args.kwargs["args"]
    assert "--no-proxy-server" in launch_args
    assert any("MAP example.com 93.184.216.34" in arg for arg in launch_args)
    assert mock_page.screenshot.call_args.kwargs["full_page"] is True
    assert mock_page.screenshot.call_args.kwargs["type"] == "png"
    assert mock_page.screenshot.call_args.kwargs["path"].endswith(".png")
    mock_page.close.assert_called_once()
    mock_context.close.assert_called_once()
    mock_browser.close.assert_called_once()


def test_playwright_provider_closes_browser_on_error():
    mock_playwright = MagicMock()
    mock_browser = MagicMock()
    mock_context = MagicMock()
    mock_page = MagicMock()
    mock_playwright.chromium.launch.return_value = mock_browser
    mock_browser.new_context.return_value = mock_context
    mock_context.new_page.return_value = mock_page
    mock_page.goto.side_effect = RuntimeError("network error")

    @contextmanager
    def mock_sync_playwright():
        yield mock_playwright

    provider = PlaywrightScreenshotProvider(
        _sync_playwright=mock_sync_playwright,
        _resolver=_public_dns,
    )
    with pytest.raises(ScreenshotError):
        provider.capture("https://example.com")

    mock_page.close.assert_called_once()
    mock_context.close.assert_called_once()
    mock_browser.close.assert_called_once()


def test_playwright_route_blocks_redirects_to_private_addresses():
    mock_playwright = MagicMock()
    mock_browser = MagicMock()
    mock_context = MagicMock()
    mock_page = MagicMock()
    mock_playwright.chromium.launch.return_value = mock_browser
    mock_browser.new_context.return_value = mock_context
    mock_context.new_page.return_value = mock_page
    mock_page.screenshot.side_effect = _write_test_png

    @contextmanager
    def mock_sync_playwright():
        yield mock_playwright

    provider = PlaywrightScreenshotProvider(
        _sync_playwright=mock_sync_playwright,
        _resolver=_public_dns,
    )
    provider.capture("https://example.com")

    route_handler = mock_page.route.call_args.args[1]
    private_route = MagicMock()
    private_route.request.url = "http://127.0.0.1/admin"
    private_route.request.resource_type = "document"
    route_handler(private_route)

    private_route.abort.assert_called_once()
    private_route.continue_.assert_not_called()


def test_playwright_route_blocks_cross_origin_resources():
    mock_playwright = MagicMock()
    mock_browser = MagicMock()
    mock_context = MagicMock()
    mock_page = MagicMock()
    mock_playwright.chromium.launch.return_value = mock_browser
    mock_browser.new_context.return_value = mock_context
    mock_context.new_page.return_value = mock_page
    mock_page.screenshot.side_effect = _write_test_png

    @contextmanager
    def mock_sync_playwright():
        yield mock_playwright

    provider = PlaywrightScreenshotProvider(
        _sync_playwright=mock_sync_playwright,
        _resolver=_public_dns,
    )
    provider.capture("https://example.com")

    route_handler = mock_page.route.call_args.args[1]
    cross_origin_route = MagicMock()
    cross_origin_route.request.url = "https://cdn.example.net/image.png"
    cross_origin_route.request.resource_type = "image"
    route_handler(cross_origin_route)

    cross_origin_route.abort.assert_called_once()
    cross_origin_route.continue_.assert_not_called()
    font_route = MagicMock()
    font_route.request.url = "https://example.com/font.woff"
    font_route.request.resource_type = "font"
    route_handler(font_route)

    font_route.abort.assert_called_once()
    font_route.continue_.assert_not_called()


def test_playwright_route_blocks_dns_rebinding():
    mock_playwright = MagicMock()
    mock_browser = MagicMock()
    mock_context = MagicMock()
    mock_page = MagicMock()
    mock_playwright.chromium.launch.return_value = mock_browser
    mock_browser.new_context.return_value = mock_context
    mock_context.new_page.return_value = mock_page
    mock_page.screenshot.side_effect = _write_test_png
    resolutions = iter(["93.184.216.34", "10.0.0.8"])

    def changing_dns(host, port, **kwargs):
        address = next(resolutions)
        return [
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (address, port))
        ]

    @contextmanager
    def mock_sync_playwright():
        yield mock_playwright

    provider = PlaywrightScreenshotProvider(
        _sync_playwright=mock_sync_playwright,
        _resolver=changing_dns,
    )
    provider.capture("https://example.com")

    route_handler = mock_page.route.call_args.args[1]
    changed_route = MagicMock()
    changed_route.request.url = "https://example.com/image.png"
    changed_route.request.resource_type = "image"
    route_handler(changed_route)

    changed_route.abort.assert_called_once()
    changed_route.continue_.assert_not_called()


def test_playwright_enforces_browser_request_count(monkeypatch):
    monkeypatch.setattr(settings, "BROWSER_MAX_REQUESTS", 1)
    mock_playwright = MagicMock()
    mock_browser = MagicMock()
    mock_context = MagicMock()
    mock_page = MagicMock()
    mock_playwright.chromium.launch.return_value = mock_browser
    mock_browser.new_context.return_value = mock_context
    mock_context.new_page.return_value = mock_page
    mock_page.screenshot.side_effect = _write_test_png

    @contextmanager
    def mock_sync_playwright():
        yield mock_playwright

    provider = PlaywrightScreenshotProvider(
        _sync_playwright=mock_sync_playwright,
        _resolver=_public_dns,
    )
    provider.capture("https://example.com")

    route_handler = mock_page.route.call_args.args[1]
    allowed_route = MagicMock()
    allowed_route.request.url = "https://example.com/image.png"
    allowed_route.request.resource_type = "image"
    route_handler(allowed_route)
    rejected_route = MagicMock()
    rejected_route.request.url = "https://example.com/image-2.png"
    rejected_route.request.resource_type = "image"
    route_handler(rejected_route)

    allowed_route.continue_.assert_called_once()
    rejected_route.abort.assert_called_once()


def test_playwright_rejects_oversized_document_from_response_header(monkeypatch):
    monkeypatch.setattr(settings, "BROWSER_MAX_DOCUMENT_BYTES", 10)
    mock_playwright = MagicMock()
    mock_browser = MagicMock()
    mock_context = MagicMock()
    mock_page = MagicMock()
    mock_playwright.chromium.launch.return_value = mock_browser
    mock_browser.new_context.return_value = mock_context
    mock_context.new_page.return_value = mock_page

    def trigger_oversized_response(*args, **kwargs):
        response_handler = next(
            call.args[1] for call in mock_page.on.call_args_list if call.args[0] == "response"
        )
        response = MagicMock()
        response.request.resource_type = "document"
        response.headers = {"content-length": "11"}
        response_handler(response)

    mock_page.goto.side_effect = trigger_oversized_response

    @contextmanager
    def mock_sync_playwright():
        yield mock_playwright

    provider = PlaywrightScreenshotProvider(
        _sync_playwright=mock_sync_playwright,
        _resolver=_public_dns,
    )
    with pytest.raises(ScreenshotError, match="response exceeded"):
        provider.capture("https://example.com")

    mock_page.screenshot.assert_not_called()


def test_playwright_rejects_oversized_completed_resource(monkeypatch):
    monkeypatch.setattr(settings, "BROWSER_MAX_RESOURCE_BYTES", 4)
    mock_playwright = MagicMock()
    mock_browser = MagicMock()
    mock_context = MagicMock()
    mock_page = MagicMock()
    mock_playwright.chromium.launch.return_value = mock_browser
    mock_browser.new_context.return_value = mock_context
    mock_context.new_page.return_value = mock_page

    def trigger_oversized_request(*args, **kwargs):
        finished_handler = next(
            call.args[1] for call in mock_page.on.call_args_list if call.args[0] == "requestfinished"
        )
        request = MagicMock()
        request.resource_type = "image"
        request.sizes.return_value = {"responseBodySize": 5}
        finished_handler(request)

    mock_page.goto.side_effect = trigger_oversized_request

    @contextmanager
    def mock_sync_playwright():
        yield mock_playwright

    provider = PlaywrightScreenshotProvider(
        _sync_playwright=mock_sync_playwright,
        _resolver=_public_dns,
    )
    with pytest.raises(ScreenshotError, match="response exceeded"):
        provider.capture("https://example.com")

    mock_page.screenshot.assert_not_called()


def test_playwright_reserves_declared_bytes_across_subresources(monkeypatch):
    monkeypatch.setattr(settings, "BROWSER_MAX_RESOURCE_BYTES", 10)
    monkeypatch.setattr(settings, "BROWSER_MAX_TOTAL_BYTES", 10)
    mock_playwright = MagicMock()
    mock_browser = MagicMock()
    mock_context = MagicMock()
    mock_page = MagicMock()
    mock_playwright.chromium.launch.return_value = mock_browser
    mock_browser.new_context.return_value = mock_context
    mock_context.new_page.return_value = mock_page

    def trigger_aggregate_limit(*args, **kwargs):
        response_handler = next(
            call.args[1] for call in mock_page.on.call_args_list if call.args[0] == "response"
        )
        for _ in range(2):
            response = MagicMock()
            response.request.resource_type = "image"
            response.headers = {"content-length": "6"}
            response_handler(response)

    mock_page.goto.side_effect = trigger_aggregate_limit

    @contextmanager
    def mock_sync_playwright():
        yield mock_playwright

    provider = PlaywrightScreenshotProvider(
        _sync_playwright=mock_sync_playwright,
        _resolver=_public_dns,
    )
    with pytest.raises(ScreenshotError, match="response exceeded"):
        provider.capture("https://example.com")

    mock_page.screenshot.assert_not_called()


def test_playwright_rejects_oversized_document_object_model(monkeypatch):
    monkeypatch.setattr(settings, "BROWSER_MAX_DOM_CHARS", 5)
    mock_playwright = MagicMock()
    mock_browser = MagicMock()
    mock_context = MagicMock()
    mock_page = MagicMock()
    mock_playwright.chromium.launch.return_value = mock_browser
    mock_browser.new_context.return_value = mock_context
    mock_context.new_page.return_value = mock_page
    mock_page.evaluate.return_value = {
        "width": 10,
        "height": 10,
        "domChars": 6,
        "domNodes": 1,
    }

    @contextmanager
    def mock_sync_playwright():
        yield mock_playwright

    provider = PlaywrightScreenshotProvider(
        viewport_width=10,
        viewport_height=10,
        _sync_playwright=mock_sync_playwright,
        _resolver=_public_dns,
    )
    with pytest.raises(ScreenshotError, match="content limit"):
        provider.capture("https://example.com")

    mock_page.screenshot.assert_not_called()


def test_playwright_rejects_excessive_screenshot_dimensions(monkeypatch):
    monkeypatch.setattr(settings, "BROWSER_MAX_SCREENSHOT_PIXELS", 100)
    mock_playwright = MagicMock()
    mock_browser = MagicMock()
    mock_context = MagicMock()
    mock_page = MagicMock()
    mock_playwright.chromium.launch.return_value = mock_browser
    mock_browser.new_context.return_value = mock_context
    mock_context.new_page.return_value = mock_page
    mock_page.evaluate.return_value = {
        "width": 11,
        "height": 10,
        "domChars": 10,
        "domNodes": 1,
    }

    @contextmanager
    def mock_sync_playwright():
        yield mock_playwright

    provider = PlaywrightScreenshotProvider(
        viewport_width=10,
        viewport_height=10,
        _sync_playwright=mock_sync_playwright,
        _resolver=_public_dns,
    )
    with pytest.raises(ScreenshotError, match="pixel limit"):
        provider.capture("https://example.com")

    mock_page.screenshot.assert_not_called()


def test_playwright_rejects_oversized_screenshot_output(monkeypatch):
    monkeypatch.setattr(settings, "BROWSER_MAX_SCREENSHOT_BYTES", 4)
    mock_playwright = MagicMock()
    mock_browser = MagicMock()
    mock_context = MagicMock()
    mock_page = MagicMock()
    mock_playwright.chromium.launch.return_value = mock_browser
    mock_browser.new_context.return_value = mock_context
    mock_context.new_page.return_value = mock_page
    mock_page.evaluate.return_value = {
        "width": 10,
        "height": 10,
        "domChars": 10,
        "domNodes": 1,
    }
    mock_page.screenshot.side_effect = _write_test_png

    @contextmanager
    def mock_sync_playwright():
        yield mock_playwright

    provider = PlaywrightScreenshotProvider(
        viewport_width=10,
        viewport_height=10,
        _sync_playwright=mock_sync_playwright,
        _resolver=_public_dns,
    )
    with pytest.raises(ScreenshotError, match="output exceeded"):
        provider.capture("https://example.com")


def test_playwright_reports_navigation_timeout():
    mock_playwright = MagicMock()
    mock_browser = MagicMock()
    mock_context = MagicMock()
    mock_page = MagicMock()
    mock_playwright.chromium.launch.return_value = mock_browser
    mock_browser.new_context.return_value = mock_context
    mock_context.new_page.return_value = mock_page
    mock_page.goto.side_effect = TimeoutError("navigation")

    @contextmanager
    def mock_sync_playwright():
        yield mock_playwright

    provider = PlaywrightScreenshotProvider(
        _sync_playwright=mock_sync_playwright,
        _resolver=_public_dns,
    )
    with pytest.raises(ScreenshotError, match="navigation timed out"):
        provider.capture("https://example.com")


def test_screenshot_provider_is_runtime_checkable():
    assert isinstance(StaticScreenshotProvider(), ScreenshotProvider)
