"""Development-only local HTTP scraper with strict loopback and origin controls."""

import ipaddress
import re
import socket
import time
from collections.abc import Iterable
from typing import Optional

import requests
from bs4 import BeautifulSoup, NavigableString
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool

from config import settings
from core.security.outbound import (
    OutboundRequestError,
    Resolver,
    ValidatedDestination,
    _parse_http_url,
    _read_bounded,
)
from src.modules.firecrawl_scraper import ScrapedContent
from src.utils import is_valid_url, normalize_url, setup_logger


logger = setup_logger(__name__)

_BLOCK_TAGS = frozenset(
    {
        "address",
        "article",
        "aside",
        "blockquote",
        "br",
        "dd",
        "div",
        "dl",
        "dt",
        "fieldset",
        "figcaption",
        "figure",
        "footer",
        "form",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "li",
        "main",
        "nav",
        "ol",
        "p",
        "pre",
        "section",
        "table",
        "td",
        "th",
        "tr",
        "ul",
    }
)


_DOCKER_TEST_SITE_ORIGIN = ("http", "test-site", 9000)


def _normalize_ip(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    address = ipaddress.ip_address(value.split("%", 1)[0])
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        return address.ipv4_mapped
    return address


def _is_loopback_ip(value: str) -> bool:
    try:
        address = _normalize_ip(value)
    except ValueError:
        return False
    return bool(address.is_loopback and not address.is_unspecified)


def _is_allowed_docker_test_ip(value: str) -> bool:
    """Permit Docker bridge/loopback IPs only for the exact test-site:9000 dev origin."""
    try:
        address = _normalize_ip(value)
    except ValueError:
        return False
    if address.is_unspecified or address.is_link_local or address.is_multicast:
        return False
    return bool(address.is_loopback or address.is_private)


def is_local_dev_environment() -> bool:
    """Return True only when ENV is development and local dev monitoring is explicitly enabled."""
    is_dev = str(getattr(settings, "ENV", "") or "").strip().lower() == "development"
    explicitly_enabled = bool(getattr(settings, "ALLOW_LOCAL_DEV_MONITORING", False))
    return is_dev and explicitly_enabled


def parse_allowed_local_origins(
    raw_origins: Optional[str | Iterable[str]] = None,
) -> frozenset[tuple[str, str, int]]:
    """Parse exact loopback origins from configuration; disabled outside development."""
    if not is_local_dev_environment():
        return frozenset()

    if raw_origins is None:
        raw_origins = getattr(settings, "LOCAL_DEV_MONITOR_ORIGINS", ())

    if isinstance(raw_origins, str):
        entries = [part.strip() for part in raw_origins.split(",") if part.strip()]
    elif isinstance(raw_origins, Iterable):
        entries = [str(part).strip() for part in raw_origins if str(part).strip()]
    else:
        return frozenset()

    origins: set[tuple[str, str, int]] = set()
    for entry in entries:
        try:
            parsed, hostname, port, _ = _parse_http_url(entry)
        except OutboundRequestError:
            logger.warning("Ignoring invalid LOCAL_DEV_MONITOR_ORIGINS entry")
            continue

        if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
            logger.warning("Ignoring non-origin LOCAL_DEV_MONITOR_ORIGINS entry")
            continue

        origin = (parsed.scheme.lower(), hostname, port)
        if (
            hostname != "localhost"
            and not _is_loopback_ip(hostname)
            and origin != _DOCKER_TEST_SITE_ORIGIN
        ):
            logger.warning("Ignoring non-loopback LOCAL_DEV_MONITOR_ORIGINS entry")
            continue

        origins.add(origin)

    return frozenset(origins)


def is_local_dev_target(url: str) -> bool:
    """Return True only when development mode is active and the target origin is allowlisted."""
    allowed_origins = parse_allowed_local_origins()
    if not allowed_origins:
        return False
    try:
        parsed, hostname, port, _ = _parse_http_url(url)
    except OutboundRequestError:
        return False
    return (parsed.scheme.lower(), hostname, port) in allowed_origins


def validate_local_dev_url(
    url: str,
    *,
    resolver: Optional[Resolver] = None,
) -> ValidatedDestination:
    """Validate that a target is explicitly allowlisted for local dev and strictly loopback."""
    if not is_local_dev_environment():
        raise OutboundRequestError("prohibited_destination")

    parsed, hostname, port, authority = _parse_http_url(url)
    allowed_origins = parse_allowed_local_origins()
    origin = (parsed.scheme.lower(), hostname, port)
    if not allowed_origins or origin not in allowed_origins:
        raise OutboundRequestError("prohibited_destination")

    active_resolver = resolver or socket.getaddrinfo
    try:
        literal = _normalize_ip(hostname)
        addresses = [literal.compressed]
    except ValueError:
        try:
            records = active_resolver(hostname, port, type=socket.SOCK_STREAM)
            addresses = [record[4][0] for record in records]
        except (OSError, UnicodeError, ValueError):
            raise OutboundRequestError("dns_resolution_failed") from None

    unique_addresses = tuple(dict.fromkeys(addresses))
    if not unique_addresses:
        raise OutboundRequestError("dns_resolution_failed")
    ip_check = (
        _is_allowed_docker_test_ip
        if origin == _DOCKER_TEST_SITE_ORIGIN
        else _is_loopback_ip
    )
    if any(not ip_check(address) for address in unique_addresses):
        raise OutboundRequestError("prohibited_destination")

    return ValidatedDestination(
        url=url,
        scheme=parsed.scheme.lower(),
        hostname=hostname,
        port=port,
        authority=authority,
        addresses=unique_addresses,
    )


def _verify_connected_peer(
    sock: Optional[socket.socket],
    expected_address: str,
    expected_port: int,
    *,
    allow_docker_test_site: bool = False,
) -> None:
    if sock is None or not hasattr(sock, "getpeername"):
        return
    try:
        peer = sock.getpeername()
    except OSError:
        raise OutboundRequestError("prohibited_destination") from None
    if not isinstance(peer, tuple) or len(peer) < 2:
        raise OutboundRequestError("prohibited_destination")
    peer_host, peer_port = str(peer[0]), peer[1]
    ip_ok = (
        _is_allowed_docker_test_ip(peer_host)
        if allow_docker_test_site
        else _is_loopback_ip(peer_host)
    )
    if not ip_ok:
        raise OutboundRequestError("prohibited_destination")
    try:
        if _normalize_ip(peer_host) != _normalize_ip(expected_address) or int(peer_port) != int(expected_port):
            raise OutboundRequestError("prohibited_destination")
    except ValueError:
        raise OutboundRequestError("prohibited_destination") from None


def _make_checked_pool(
    destination: ValidatedDestination,
    pinned_address: str,
) -> HTTPConnectionPool:
    """Create a urllib3 connection pool pinned to one verified loopback address."""

    allow_docker_test_site = destination.origin == _DOCKER_TEST_SITE_ORIGIN

    class _CheckedHTTPConnection(HTTPConnection):
        def connect(self):
            super().connect()
            try:
                _verify_connected_peer(
                    self.sock,
                    pinned_address,
                    destination.port,
                    allow_docker_test_site=allow_docker_test_site,
                )
            except OutboundRequestError:
                if self.sock is not None:
                    try:
                        self.sock.close()
                    except OSError:
                        pass
                    self.sock = None
                raise

    class _CheckedHTTPSConnection(HTTPSConnection):
        def connect(self):
            super().connect()
            try:
                _verify_connected_peer(
                    self.sock,
                    pinned_address,
                    destination.port,
                    allow_docker_test_site=allow_docker_test_site,
                )
            except OutboundRequestError:
                if self.sock is not None:
                    try:
                        self.sock.close()
                    except OSError:
                        pass
                    self.sock = None
                raise

    class _CheckedHTTPConnectionPool(HTTPConnectionPool):
        ConnectionCls = _CheckedHTTPConnection

    class _CheckedHTTPSConnectionPool(HTTPSConnectionPool):
        ConnectionCls = _CheckedHTTPSConnection

    if destination.scheme == "https":
        return _CheckedHTTPSConnectionPool(
            host=pinned_address,
            port=destination.port,
            maxsize=1,
            block=True,
            assert_hostname=destination.hostname,
            server_hostname=destination.hostname,
        )
    return _CheckedHTTPConnectionPool(
        host=pinned_address,
        port=destination.port,
        maxsize=1,
        block=True,
    )


class _PinnedLoopbackHTTPAdapter(HTTPAdapter):
    """Connect only to a validated loopback IP and verify the peer socket."""

    def __init__(self, destination: ValidatedDestination, pinned_address: str):
        super().__init__(max_retries=0)
        self._destination = destination
        self._pinned_address = pinned_address
        self._active_pool: Optional[HTTPConnectionPool] = None

    def _close_active_pool(self) -> None:
        if self._active_pool is not None:
            self._active_pool.close()
            self._active_pool = None

    def send(self, request, stream=False, timeout=None, verify=True, cert=None, proxies=None):
        if proxies and any(proxies.values()):
            raise OutboundRequestError("proxy_not_supported")
        self._close_active_pool()
        request.headers["Host"] = self._destination.authority
        return super().send(
            request,
            stream=stream,
            timeout=timeout,
            verify=verify,
            cert=cert,
            proxies=None,
        )

    def get_connection(self, url, proxies=None):
        if proxies and any(proxies.values()):
            raise OutboundRequestError("proxy_not_supported")
        self._active_pool = _make_checked_pool(self._destination, self._pinned_address)
        return self._active_pool

    def close(self) -> None:
        self._close_active_pool()
        super().close()


def _html_to_markdown(html: str, content_type: str = "") -> tuple[str, str]:
    """Extract clean line-oriented markdown/text and optional page title from HTML."""
    lowered_ct = (content_type or "").lower()
    if "text/plain" in lowered_ct:
        lines = [line.strip() for line in html.splitlines() if line.strip()]
        return "\n".join(lines), ""

    soup = BeautifulSoup(html, "html.parser")
    title_tag = soup.find("title")
    title = title_tag.get_text(" ", strip=True) if title_tag else ""

    for tag in soup(["script", "style", "noscript", "svg", "template"]):
        tag.decompose()

    root = soup.body if soup.body is not None else soup
    for tag in list(root.find_all(True)):
        if tag.name in _BLOCK_TAGS:
            if tag.name == "br":
                tag.replace_with(NavigableString("\n"))
            else:
                tag.insert_before(NavigableString("\n"))
                tag.insert_after(NavigableString("\n"))

    raw_text = root.get_text()
    cleaned_lines: list[str] = []
    for raw_line in raw_text.splitlines():
        normalized_line = re.sub(r"[ \t\r\f\v]+", " ", raw_line).strip()
        if normalized_line:
            cleaned_lines.append(normalized_line)
    return "\n".join(cleaned_lines), title


class LocalDevScraper:
    """Bounded local HTTP scraper active only in explicit development allowlist mode."""

    def __init__(
        self,
        *,
        resolver: Optional[Resolver] = None,
        timeout: Optional[tuple[float, float]] = None,
        max_response_bytes: Optional[int] = None,
        max_redirects: int = 3,
    ) -> None:
        self._resolver = resolver
        connect_timeout = float(getattr(settings, "LOCAL_DEV_SCRAPER_CONNECT_TIMEOUT_SECONDS", 3.0))
        read_timeout = float(getattr(settings, "LOCAL_DEV_SCRAPER_READ_TIMEOUT_SECONDS", 10.0))
        self.timeout = timeout or (connect_timeout, read_timeout)
        self.max_response_bytes = (
            max_response_bytes
            if max_response_bytes is not None
            else int(getattr(settings, "LOCAL_DEV_SCRAPER_MAX_RESPONSE_BYTES", 5 * 1024 * 1024))
        )
        self.max_redirects = max_redirects
        if self.timeout[0] <= 0 or self.timeout[1] <= 0 or self.max_response_bytes <= 0:
            raise ValueError("LocalDevScraper timeout and max_response_bytes must be positive")

    def _error_result(self, url: str, error: str) -> ScrapedContent:
        return ScrapedContent(
            url=url,
            markdown="",
            html="",
            metadata={},
            timestamp=time.time(),
            success=False,
            error=error,
        )

    def _fetch_hop(
        self,
        url: str,
        destination: ValidatedDestination,
    ) -> tuple[int, dict[str, str], Optional[str], Optional[requests.Response]]:
        last_conn_error: Optional[Exception] = None
        for address in destination.addresses:
            session = requests.Session()
            session.trust_env = False
            adapter = _PinnedLoopbackHTTPAdapter(destination, address)
            session.mount("http://", adapter)
            session.mount("https://", adapter)
            response: Optional[requests.Response] = None
            try:
                response = session.request(
                    "GET",
                    url,
                    timeout=self.timeout,
                    allow_redirects=False,
                    stream=True,
                    verify=True,
                    headers={
                        "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.8",
                        "User-Agent": "MonitorAgent-LocalDev/1.0",
                    },
                )
                location = response.headers.get("Location")
                if response.status_code in {301, 302, 303, 307, 308} and location:
                    status_code = response.status_code
                    headers = dict(response.headers)
                    response.close()
                    return status_code, headers, location, None

                bounded_response = _read_bounded(response, self.max_response_bytes)
                return (
                    bounded_response.status_code,
                    dict(bounded_response.headers),
                    None,
                    bounded_response,
                )
            except OutboundRequestError:
                raise
            except (requests.ConnectTimeout, requests.ReadTimeout, requests.Timeout):
                raise OutboundRequestError("request_timeout") from None
            except requests.ConnectionError as exc:
                last_conn_error = exc
                continue
            except requests.RequestException:
                raise OutboundRequestError("request_failed") from None
            finally:
                if response is not None:
                    try:
                        response.close()
                    except Exception:
                        pass
                session.close()

        raise OutboundRequestError("request_failed") from last_conn_error

    def scrape(self, url: str) -> ScrapedContent:
        normalized = normalize_url(url)
        if not is_valid_url(normalized):
            logger.warning("Local dev scraping target rejected (invalid_url)")
            return self._error_result(normalized, "URL invalide")

        try:
            destination = validate_local_dev_url(normalized, resolver=self._resolver)
            status_code, headers, location, bounded_response = self._fetch_hop(
                normalized, destination
            )

            if location is not None:
                raise OutboundRequestError("redirect_not_allowed")

            assert bounded_response is not None
            if status_code >= 400:
                return self._error_result(
                    normalized,
                    f"Local HTTP request failed with status {status_code}",
                )

            if not bounded_response.encoding:
                bounded_response.encoding = bounded_response.apparent_encoding or "utf-8"
            html = bounded_response.text
            content_type = headers.get("Content-Type", "")
            markdown, title = _html_to_markdown(html, content_type=content_type)
            metadata = {
                "source": "local",
                "status_code": status_code,
            }
            if title:
                metadata["title"] = title
            return ScrapedContent(
                url=normalized,
                markdown=markdown,
                html=html,
                metadata=metadata,
                timestamp=time.time(),
                success=True,
            )
        except OutboundRequestError as exc:
            logger.warning("Scraping target rejected (%s)", exc.code)
            return self._error_result(normalized, f"Scraping target rejected ({exc.code})")


__all__ = [
    "LocalDevScraper",
    "is_local_dev_environment",
    "is_local_dev_target",
    "parse_allowed_local_origins",
    "validate_local_dev_url",
]
