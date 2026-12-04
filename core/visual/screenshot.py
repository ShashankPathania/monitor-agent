from contextlib import AbstractContextManager
from io import BytesIO
import ipaddress
import os
import tempfile
from typing import Any, Callable, Optional, Protocol, runtime_checkable

from PIL import Image

from config import settings
from core.security.outbound import (
    OutboundRequestError,
    ValidatedDestination,
    validate_public_url,
)


@runtime_checkable
class ScreenshotProvider(Protocol):
    """Port for capturing a screenshot of a URL as PNG bytes."""

    def capture(self, url: str) -> bytes:
        """Capture a full-page screenshot and return PNG bytes."""
        ...


class ScreenshotError(Exception):
    """Raised when screenshot capture fails."""
    pass


class StaticScreenshotProvider:
    """Deterministic PNG provider for tests and CI."""

    def __init__(
        self,
        width: int = 1280,
        height: int = 720,
        color: Optional[tuple[int, int, int]] = None,
    ):
        self.width = width
        self.height = height
        self.color = color if color is not None else (100, 150, 200)

    def capture(self, url: str) -> bytes:
        image = Image.new("RGB", (self.width, self.height), self.color)
        buffer = BytesIO()
        image.save(buffer, format="PNG")
        return buffer.getvalue()


# Playwright context manager factory: called with no args returns a context manager
# that yields a Playwright object.
PlaywrightContextFactory = Callable[[], AbstractContextManager[Any]]


class PlaywrightScreenshotProvider:
    """Full-page screenshot via Playwright/Chromium."""

    def __init__(
        self,
        viewport_width: int = 1280,
        viewport_height: int = 720,
        _sync_playwright: Optional[PlaywrightContextFactory] = None,
        _resolver: Optional[Callable[..., list]] = None,
    ):
        if viewport_width <= 0 or viewport_height <= 0:
            raise ValueError("Browser viewport dimensions must be positive")
        if viewport_width * viewport_height > settings.BROWSER_MAX_SCREENSHOT_PIXELS:
            raise ValueError("Browser viewport exceeds the configured pixel limit")
        self.viewport = {"width": viewport_width, "height": viewport_height}
        self._sync_playwright = _sync_playwright
        self._resolver = _resolver

    def capture(self, url: str) -> bytes:
        try:
            destination = validate_public_url(url, self._resolver)
        except OutboundRequestError as exc:
            raise ScreenshotError(f"Screenshot target rejected ({exc.code})") from None

        try:
            if self._sync_playwright is not None:
                cm = self._sync_playwright()
            else:
                from playwright.sync_api import sync_playwright
                cm = sync_playwright()
            with cm as playwright:
                return self._capture_with_playwright(playwright, url, destination)
        except ScreenshotError:
            raise
        except Exception:
            raise ScreenshotError("Failed to capture screenshot") from None

    def _capture_with_playwright(
        self,
        playwright: Any,
        url: str,
        destination: ValidatedDestination,
    ) -> bytes:
        pinned_address = destination.addresses[0]
        try:
            ipaddress.ip_address(destination.hostname)
            host_rule = "MAP * ~NOTFOUND"
        except ValueError:
            mapped_address = f"[{pinned_address}]" if ":" in pinned_address else pinned_address
            host_rule = (
                f"MAP {destination.hostname} {mapped_address},"
                "MAP * ~NOTFOUND"
            )

        browser = playwright.chromium.launch(
            args=[
                "--no-proxy-server",
                "--disable-background-networking",
                f"--host-resolver-rules={host_rule}",
            ]
        )
        context = None
        page = None
        screenshot_path = None
        budget = {"requests": 0, "bytes": 0, "declared": {}, "error": None}
        try:
            context = browser.new_context(
                viewport=self.viewport,
                service_workers="block",
            )
            page = context.new_page()

            def stop_for_limit(message):
                if budget["error"] is None:
                    budget["error"] = message
                try:
                    page.close()
                except Exception:
                    pass

            def validate_browser_request(route):
                budget["requests"] += 1
                if budget["requests"] > settings.BROWSER_MAX_REQUESTS:
                    route.abort()
                    stop_for_limit("Browser request count exceeded the configured limit")
                    return
                if route.request.resource_type not in {
                    "document",
                    "stylesheet",
                    "script",
                    "image",
                    "xhr",
                    "fetch",
                }:
                    route.abort()
                    return
                try:
                    request_destination = validate_public_url(route.request.url, self._resolver)
                    if (
                        request_destination.origin != destination.origin
                        or pinned_address not in request_destination.addresses
                    ):
                        raise OutboundRequestError("browser_destination_changed")
                except OutboundRequestError:
                    route.abort()
                    return
                route.continue_()

            def validate_response_size(response):
                resource_type = response.request.resource_type
                limit = (
                    settings.BROWSER_MAX_DOCUMENT_BYTES
                    if resource_type == "document"
                    else settings.BROWSER_MAX_RESOURCE_BYTES
                )
                content_length = response.headers.get("content-length")
                if content_length is None:
                    return
                try:
                    response_bytes = int(content_length)
                except (TypeError, ValueError):
                    return
                if response_bytes > limit:
                    stop_for_limit("Browser response exceeded the configured size limit")
                    return
                request_key = id(response.request)
                budget["declared"][request_key] = (
                    budget["declared"].get(request_key, 0) + response_bytes
                )
                budget["bytes"] += response_bytes
                if budget["bytes"] > settings.BROWSER_MAX_TOTAL_BYTES:
                    stop_for_limit("Browser response exceeded the configured size limit")

            def record_finished_request(request):
                try:
                    response_bytes = int(request.sizes()["responseBodySize"])
                except (KeyError, TypeError, ValueError, AttributeError):
                    stop_for_limit("Browser response size could not be verified")
                    return
                limit = (
                    settings.BROWSER_MAX_DOCUMENT_BYTES
                    if request.resource_type == "document"
                    else settings.BROWSER_MAX_RESOURCE_BYTES
                )
                declared_bytes = budget["declared"].pop(id(request), 0)
                budget["bytes"] += response_bytes - declared_bytes
                if response_bytes > limit or budget["bytes"] > settings.BROWSER_MAX_TOTAL_BYTES:
                    stop_for_limit("Browser response exceeded the configured size limit")

            def release_failed_request(request):
                budget["bytes"] -= budget["declared"].pop(id(request), 0)

            page.route("**/*", validate_browser_request)
            page.route_web_socket(
                "**/*",
                lambda websocket: websocket.close(
                    code=1008,
                    reason="Outbound WebSockets are disabled",
                ),
            )
            page.on("response", validate_response_size)
            page.on("requestfinished", record_finished_request)
            page.on("requestfailed", release_failed_request)
            try:
                page.goto(
                    url,
                    wait_until="networkidle",
                    timeout=settings.BROWSER_NAVIGATION_TIMEOUT_MS,
                )
            except Exception as exc:
                if budget["error"] is not None:
                    raise ScreenshotError(budget["error"]) from None
                if "Timeout" in type(exc).__name__:
                    raise ScreenshotError("Screenshot navigation timed out") from None
                raise
            if budget["error"] is not None:
                raise ScreenshotError(budget["error"])

            dimensions = page.evaluate(
                """limits => {
                    const root = document.documentElement;
                    const body = document.body;
                    const walker = document.createTreeWalker(root, NodeFilter.SHOW_ALL);
                    let nodeCount = 0;
                    let domChars = 0;
                    let node;
                    while ((node = walker.nextNode())) {
                        nodeCount += 1;
                        if (node.nodeType === Node.TEXT_NODE) {
                            domChars += node.textContent.length;
                        }
                        if (nodeCount > limits.maxNodes || domChars > limits.maxChars) {
                            break;
                        }
                    }
                    return {
                        width: Math.max(root.scrollWidth, body ? body.scrollWidth : 0),
                        height: Math.max(root.scrollHeight, body ? body.scrollHeight : 0),
                        domChars,
                        domNodes: nodeCount
                    };
                }""",
                {
                    "maxNodes": settings.BROWSER_MAX_DOM_NODES,
                    "maxChars": settings.BROWSER_MAX_DOM_CHARS,
                },
            )
            width = int(dimensions["width"])
            height = int(dimensions["height"])
            dom_chars = int(dimensions["domChars"])
            dom_nodes = int(dimensions["domNodes"])
            if (
                width <= 0
                or height <= 0
                or width * height > settings.BROWSER_MAX_SCREENSHOT_PIXELS
            ):
                raise ScreenshotError("Screenshot dimensions exceeded the configured pixel limit")
            if (
                dom_chars > settings.BROWSER_MAX_DOM_CHARS
                or dom_nodes > settings.BROWSER_MAX_DOM_NODES
            ):
                raise ScreenshotError("Browser document exceeded the configured content limit")

            descriptor, screenshot_path = tempfile.mkstemp(suffix=".png")
            os.close(descriptor)
            page.screenshot(
                path=screenshot_path,
                full_page=True,
                type="png",
                timeout=settings.BROWSER_NAVIGATION_TIMEOUT_MS,
            )
            screenshot_bytes = os.path.getsize(screenshot_path)
            if screenshot_bytes <= 0 or screenshot_bytes > settings.BROWSER_MAX_SCREENSHOT_BYTES:
                raise ScreenshotError("Screenshot output exceeded the configured size limit")
            with Image.open(screenshot_path) as screenshot:
                if (
                    screenshot.format != "PNG"
                    or screenshot.width * screenshot.height > settings.BROWSER_MAX_SCREENSHOT_PIXELS
                ):
                    raise ScreenshotError("Screenshot output exceeded the configured pixel limit")
            with open(screenshot_path, "rb") as screenshot_file:
                return screenshot_file.read()
        except ScreenshotError:
            raise
        except Exception as exc:
            if budget["error"] is not None:
                raise ScreenshotError(budget["error"]) from None
            raise
        finally:
            if screenshot_path is not None:
                try:
                    os.remove(screenshot_path)
                except OSError:
                    pass
            if page is not None:
                try:
                    page.close()
                except Exception:
                    pass
            if context is not None:
                try:
                    context.close()
                except Exception:
                    pass
            try:
                browser.close()
            except Exception:
                pass
