"""Validation and pinned HTTP requests for public destinations."""

import ipaddress
import re
import socket
from dataclasses import dataclass
from typing import Callable, Optional
from urllib.parse import SplitResult, urljoin, urlsplit

import requests
from requests.adapters import HTTPAdapter
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool


Resolver = Callable[..., list]


class OutboundRequestError(Exception):
    """A safe, non-sensitive outbound request failure."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(f"Outbound request rejected ({code})")


@dataclass(frozen=True)
class ValidatedDestination:
    url: str
    scheme: str
    hostname: str
    port: int
    authority: str
    addresses: tuple[str, ...]

    @property
    def origin(self) -> tuple[str, str, int]:
        return self.scheme, self.hostname, self.port


def _parse_http_url(url: str) -> tuple[SplitResult, str, int, str]:
    if not isinstance(url, str) or not url:
        raise OutboundRequestError("invalid_url")
    if "\\" in url or any(ord(char) < 0x20 or ord(char) == 0x7F for char in url):
        raise OutboundRequestError("invalid_url")
    if re.search(r"%(?![0-9A-Fa-f]{2})", url):
        raise OutboundRequestError("invalid_url")

    try:
        parsed = urlsplit(url)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        raise OutboundRequestError("invalid_url") from None

    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise OutboundRequestError("unsupported_scheme")
    if not parsed.netloc or not hostname or parsed.username is not None or parsed.password is not None:
        raise OutboundRequestError("invalid_url")
    if "%" in hostname:
        raise OutboundRequestError("invalid_url")

    try:
        address = ipaddress.ip_address(hostname)
        normalized_host = address.compressed
    except ValueError:
        try:
            normalized_host = hostname.rstrip(".").encode("idna").decode("ascii").lower()
        except UnicodeError:
            raise OutboundRequestError("invalid_url") from None
        if not normalized_host:
            raise OutboundRequestError("invalid_url")

    effective_port = port or (443 if scheme == "https" else 80)
    host_header = f"[{normalized_host}]" if ":" in normalized_host else normalized_host
    authority = f"{host_header}:{port}" if port is not None else host_header
    return parsed, normalized_host, effective_port, authority


def is_http_url(url: str) -> bool:
    """Return whether a URL has a syntactically valid HTTP(S) destination."""
    try:
        _parse_http_url(url)
        return True
    except OutboundRequestError:
        return False


def _is_public_address(value: str) -> bool:
    try:
        address = ipaddress.ip_address(value.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    return (
        address.is_global
        and not address.is_private
        and not address.is_loopback
        and not address.is_link_local
        and not address.is_multicast
        and not address.is_reserved
        and not address.is_unspecified
    )


def validate_public_url(
    url: str,
    resolver: Optional[Resolver] = None,
) -> ValidatedDestination:
    """Resolve and reject any URL with a non-public destination address."""
    parsed, hostname, port, authority = _parse_http_url(url)
    resolver = resolver or socket.getaddrinfo

    try:
        literal = ipaddress.ip_address(hostname)
        addresses = [literal.compressed]
    except ValueError:
        try:
            records = resolver(hostname, port, type=socket.SOCK_STREAM)
            addresses = [record[4][0] for record in records]
        except (OSError, UnicodeError, ValueError):
            raise OutboundRequestError("dns_resolution_failed") from None

    unique_addresses = tuple(dict.fromkeys(addresses))
    if not unique_addresses:
        raise OutboundRequestError("dns_resolution_failed")
    if any(not _is_public_address(address) for address in unique_addresses):
        raise OutboundRequestError("prohibited_destination")

    return ValidatedDestination(
        url=url,
        scheme=parsed.scheme.lower(),
        hostname=hostname,
        port=port,
        authority=authority,
        addresses=unique_addresses,
    )


class _PinnedHTTPAdapter(HTTPAdapter):
    """Connect to a validated IP while preserving the original Host and TLS name."""

    def __init__(self, resolver: Optional[Resolver] = None):
        super().__init__(max_retries=0)
        self._resolver = resolver
        self._destination: Optional[ValidatedDestination] = None
        self._active_pool = None

    def _close_active_pool(self):
        if self._active_pool is not None:
            self._active_pool.close()
            self._active_pool = None

    def send(self, request, stream=False, timeout=None, verify=True, cert=None, proxies=None):
        if proxies and any(proxies.values()):
            raise OutboundRequestError("proxy_not_supported")
        self._close_active_pool()
        destination = validate_public_url(request.url, self._resolver)
        request.headers["Host"] = destination.authority
        self._destination = destination
        try:
            return super().send(
                request,
                stream=stream,
                timeout=timeout,
                verify=verify,
                cert=cert,
                proxies=None,
            )
        finally:
            self._destination = None

    def get_connection(self, url, proxies=None):
        if proxies and any(proxies.values()):
            raise OutboundRequestError("proxy_not_supported")
        destination = self._destination
        if destination is None:
            destination = validate_public_url(url, self._resolver)

        address = destination.addresses[0]
        if destination.scheme == "https":
            self._active_pool = HTTPSConnectionPool(
                host=address,
                port=destination.port,
                maxsize=1,
                block=True,
                assert_hostname=destination.hostname,
                server_hostname=destination.hostname,
            )
        else:
            self._active_pool = HTTPConnectionPool(
                host=address,
                port=destination.port,
                maxsize=1,
                block=True,
            )
        return self._active_pool

    def close(self):
        self._close_active_pool()
        super().close()


def _origin(url: str) -> tuple[str, str, int]:
    parsed, hostname, port, _ = _parse_http_url(url)
    return parsed.scheme.lower(), hostname, port


def _read_bounded(response: requests.Response, max_response_bytes: int) -> requests.Response:
    content_length = response.headers.get("Content-Length")
    if content_length:
        try:
            if int(content_length) > max_response_bytes:
                response.close()
                raise OutboundRequestError("response_too_large")
        except ValueError:
            pass

    body = bytearray()
    try:
        for chunk in response.iter_content(chunk_size=64 * 1024):
            if len(body) + len(chunk) > max_response_bytes:
                response.close()
                raise OutboundRequestError("response_too_large")
            body.extend(chunk)
    except requests.RequestException:
        response.close()
        raise OutboundRequestError("response_read_failed") from None
    response._content = bytes(body)
    response._content_consumed = True
    response.close()
    return response


def safe_request(
    method: str,
    url: str,
    *,
    timeout: tuple[float, float] = (3.0, 10.0),
    max_response_bytes: int = 5 * 1024 * 1024,
    max_redirects: int = 5,
    resolver: Optional[Resolver] = None,
    **request_kwargs,
) -> requests.Response:
    """Make a bounded HTTP request, pinning each validated hop to its resolved IP."""
    if max_response_bytes <= 0 or max_redirects < 0:
        raise ValueError("Request limits must be positive")
    _parse_http_url(url)
    options = dict(request_kwargs)
    if options.pop("verify", True) is not True:
        raise ValueError("TLS verification cannot be disabled")

    session = requests.Session()
    session.trust_env = False
    adapter = _PinnedHTTPAdapter(resolver)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    current_method = method.upper()
    current_url = url

    try:
        for redirect_count in range(max_redirects + 1):
            try:
                response = session.request(
                    current_method,
                    current_url,
                    timeout=timeout,
                    allow_redirects=False,
                    stream=True,
                    verify=True,
                    **options,
                )
            except OutboundRequestError:
                raise
            except requests.ConnectTimeout:
                raise OutboundRequestError("connect_timeout") from None
            except requests.RequestException:
                raise OutboundRequestError("request_failed") from None

            location = response.headers.get("Location")
            if response.status_code in {301, 302, 303, 307, 308} and location:
                if redirect_count >= max_redirects:
                    response.close()
                    raise OutboundRequestError("redirect_limit")

                next_url = urljoin(current_url, location)
                previous_origin = _origin(current_url)
                next_origin = _origin(next_url)
                if current_method not in {"GET", "HEAD"} and response.status_code in {307, 308}:
                    if previous_origin != next_origin:
                        response.close()
                        raise OutboundRequestError("cross_origin_redirect")

                if response.status_code in {301, 302, 303} and current_method not in {"GET", "HEAD"}:
                    current_method = "GET"
                    for key in ("data", "json", "files"):
                        options.pop(key, None)
                    headers = dict(options.get("headers") or {})
                    options["headers"] = {
                        key: value
                        for key, value in headers.items()
                        if key.lower() not in {"content-length", "content-type", "x-signature"}
                    }

                if previous_origin != next_origin:
                    if current_method not in {"GET", "HEAD"}:
                        response.close()
                        raise OutboundRequestError("cross_origin_redirect")
                    headers = dict(options.get("headers") or {})
                    safe_headers = {"accept", "accept-encoding", "accept-language", "user-agent"}
                    options["headers"] = {
                        key: value for key, value in headers.items() if key.lower() in safe_headers
                    }
                    for key in ("auth", "cert", "cookies", "data", "files", "json", "params"):
                        options.pop(key, None)
                    session.cookies.clear()

                response.close()
                current_url = next_url
                continue

            return _read_bounded(response, max_response_bytes)

        raise OutboundRequestError("redirect_limit")
    finally:
        session.close()


__all__ = [
    "OutboundRequestError",
    "ValidatedDestination",
    "is_http_url",
    "safe_request",
    "validate_public_url",
]
