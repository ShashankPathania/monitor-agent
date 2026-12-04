import socket

import pytest


@pytest.fixture(autouse=True)
def resolve_test_domains_to_public_ip(monkeypatch):
    def resolve(host, port, **kwargs):
        return [
            (
                socket.AF_INET,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                ("93.184.216.34", port),
            )
        ]

    monkeypatch.setattr("core.security.outbound.socket.getaddrinfo", resolve)
