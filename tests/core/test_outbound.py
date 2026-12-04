import socket
from unittest.mock import patch

import pytest
import requests
import responses
from requests.adapters import HTTPAdapter

from core.security.outbound import (
    OutboundRequestError,
    _PinnedHTTPAdapter,
    safe_request,
    validate_public_url,
)


def _records(address, port, **kwargs):
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    sockaddr = (address, port, 0, 0) if family == socket.AF_INET6 else (address, port)
    return [(family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", sockaddr)]


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://10.1.2.3/",
        "http://169.254.10.20/",
        "http://224.0.0.1/",
        "http://240.0.0.1/",
        "http://[::1]/",
        "http://[fc00::1]/",
        "http://[fe80::1]/",
        "http://[ff02::1]/",
        "http://[::ffff:127.0.0.1]/",
    ],
)
def test_validate_public_url_rejects_prohibited_ip_ranges(url):
    with pytest.raises(OutboundRequestError) as error:
        validate_public_url(url)
    assert error.value.code == "prohibited_destination"


@pytest.mark.parametrize(
    ("url", "address"),
    [
        ("https://public.example/path", "93.184.216.34"),
        ("https://public.example/path", "2606:4700:4700::1111"),
    ],
)
def test_validate_public_url_accepts_public_addresses(url, address):
    destination = validate_public_url(
        url,
        resolver=lambda host, port, **kwargs: _records(address, port),
    )
    assert destination.addresses == (address,)


def test_validate_public_url_rejects_a_hostname_with_mixed_public_and_private_answers():
    def resolver(host, port, **kwargs):
        return _records("93.184.216.34", port) + _records("10.0.0.8", port)

    with pytest.raises(OutboundRequestError) as error:
        validate_public_url("https://mixed.example/", resolver=resolver)
    assert error.value.code == "prohibited_destination"


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "javascript:alert(1)",
        "http://user:pass@example.com/",
        "https://example.com:invalid/",
        "https://example.com/%invalid",
    ],
)
def test_safe_request_rejects_invalid_urls_before_network_access(url):
    with pytest.raises(OutboundRequestError):
        safe_request("GET", url)


@responses.activate
def test_safe_request_rejects_redirect_to_private_destination(monkeypatch):
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, **kwargs: _records("93.184.216.34", port),
    )
    responses.add(
        responses.GET,
        "https://public.example/start",
        status=302,
        headers={"Location": "http://127.0.0.1/admin"},
    )

    with pytest.raises(OutboundRequestError) as error:
        safe_request("GET", "https://public.example/start")

    assert error.value.code == "prohibited_destination"
    assert len(responses.calls) == 1


@responses.activate
def test_safe_request_rejects_dns_rebinding_between_redirects(monkeypatch):
    addresses = iter(["93.184.216.34", "10.0.0.8"])
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, **kwargs: _records(next(addresses), port),
    )
    responses.add(
        responses.GET,
        "https://public.example/start",
        status=302,
        headers={"Location": "/next"},
    )

    with pytest.raises(OutboundRequestError) as error:
        safe_request("GET", "https://public.example/start")

    assert error.value.code == "prohibited_destination"
    assert len(responses.calls) == 1


@responses.activate
def test_safe_request_strips_credentials_and_parameters_on_cross_origin_redirect(monkeypatch):
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, **kwargs: _records("93.184.216.34", port),
    )
    responses.add(
        responses.GET,
        "https://public.example/start",
        status=302,
        headers={"Location": "https://other.example/target"},
    )
    responses.add(responses.GET, "https://other.example/target", status=200)

    safe_request(
        "GET",
        "https://public.example/start",
        headers={"Authorization": "Bearer hidden", "X-Secret": "hidden"},
        auth=("user", "hidden"),
        cookies={"session": "hidden"},
        params={"token": "hidden"},
    )

    redirected_request = responses.calls[1].request
    assert "Authorization" not in redirected_request.headers
    assert "X-Secret" not in redirected_request.headers
    assert "Cookie" not in redirected_request.headers
    assert "token=" not in redirected_request.url


@responses.activate
def test_safe_request_caps_response_size(monkeypatch):
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, **kwargs: _records("93.184.216.34", port),
    )
    responses.add(responses.GET, "https://public.example/data", body=b"12345")

    with pytest.raises(OutboundRequestError) as error:
        safe_request("GET", "https://public.example/data", max_response_bytes=4)

    assert error.value.code == "response_too_large"


def test_adapter_uses_one_validated_dns_answer_for_the_connection():
    answers = iter(
        [
            _records("93.184.216.34", 443),
            _records("10.0.0.8", 443),
        ]
    )
    resolver = lambda host, port, **kwargs: next(answers)
    adapter = _PinnedHTTPAdapter(resolver)
    request = requests.Request("GET", "https://public.example/").prepare()
    observed_pools = []

    def inspect_connection(adapter_instance, request, **kwargs):
        observed_pools.append(adapter_instance.get_connection(request.url))
        return requests.Response()

    with patch.object(HTTPAdapter, "send", inspect_connection):
        adapter.send(request)

    assert len(observed_pools) == 1
    assert observed_pools[0].host == "93.184.216.34"
    assert observed_pools[0].assert_hostname == "public.example"
    assert observed_pools[0].conn_kw["server_hostname"] == "public.example"
    adapter.close()


def test_safe_request_does_not_allow_disabling_tls_verification():
    with pytest.raises(ValueError, match="TLS verification"):
        safe_request("GET", "https://public.example/", verify=False)
