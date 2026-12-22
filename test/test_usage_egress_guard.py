"""The E2E gateway's usage egress guard (``usage_egress_guard``) stops the real usage transport.

The offline E2E gateway carries a placeholder Kiro sign-in, so its usage poll
would post that placeholder to the production usage endpoint. These tests run
the reader's own transport (``kiro_usage_api._post``) through the guard, on
loopback only, and prove the request is refused before any TLS session opens,
while a connection to any other host is still tunnelled.
"""

from __future__ import annotations

import ipaddress
import socket
import threading
import time

import pytest
from usage_egress_guard import usage_egress_guard, usage_hosts

from kiro_crew.dashboard.handlers import kiro_usage_api
from kiro_crew.testing.wait import default_timeout

_LOOPBACK_NAMES = frozenset({"localhost"})


def _is_loopback(host: object) -> bool:
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    if not isinstance(host, str):
        return False
    if host in _LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


@pytest.fixture
def loopback_only(monkeypatch):
    """Refuse, and record, any name lookup or connect that leaves loopback.

    Independent of the proxy: if proxy routing ever regresses, the real
    transport fails here, before DNS or a connect to a production host.
    """
    escaped: list[object] = []
    real_getaddrinfo = socket.getaddrinfo
    real_create_connection = socket.create_connection

    def getaddrinfo(host, *args, **kwargs):
        if not _is_loopback(host):
            escaped.append(host)
            raise OSError(f"test refused a lookup of non-loopback host {host!r}")
        return real_getaddrinfo(host, *args, **kwargs)

    def create_connection(address, *args, **kwargs):
        if not _is_loopback(address[0]):
            escaped.append(address[0])
            raise OSError(f"test refused a connect to non-loopback host {address[0]!r}")
        return real_create_connection(address, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket, "create_connection", create_connection)
    return escaped


def _read_headers(sock: socket.socket, deadline: float) -> bytes:
    """The response head up to the blank line; fails on EOF or past *deadline*."""
    reply = b""
    while not reply.endswith(b"\r\n\r\n"):
        remaining = deadline - time.monotonic()
        assert remaining > 0, f"no complete response head before the deadline: {reply!r}"
        sock.settimeout(remaining)
        chunk = sock.recv(1)
        assert chunk, f"the proxy closed before the response head ended: {reply!r}"
        reply += chunk
    return reply


def test_the_guard_blocks_every_host_the_usage_reader_posts_to():
    hosts = usage_hosts()
    assert hosts
    assert "management.us-east-1.kiro.dev" in hosts
    assert "management.eu-central-1.kiro.dev" in hosts


def test_the_loopback_guard_refuses_a_production_host(loopback_only):
    with pytest.raises(OSError):
        socket.create_connection(("management.us-east-1.kiro.dev", 443))
    with pytest.raises(OSError):
        socket.getaddrinfo("management.us-east-1.kiro.dev", 443)
    assert loopback_only == ["management.us-east-1.kiro.dev"] * 2


def test_the_real_usage_transport_never_reaches_the_endpoint(monkeypatch, loopback_only):
    with usage_egress_guard() as (env, record):
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        with pytest.raises(kiro_usage_api._RequestError):
            kiro_usage_api._post(
                "placeholder-token", kiro_usage_api._TARGET_GET_USAGE, {"origin": "test"}
            )
    host = "management.us-east-1.kiro.dev"
    assert record.refused == [host]
    assert record.tunnelled == []
    # Nothing left loopback: the request went to the proxy and stopped there.
    assert loopback_only == []


def test_another_host_is_still_tunnelled(loopback_only):
    deadline = time.monotonic() + default_timeout()
    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    echo_errors: list[BaseException] = []

    def echo_once() -> None:
        try:
            listener.settimeout(max(deadline - time.monotonic(), 0.0))
            conn, _ = listener.accept()
            with conn:
                conn.settimeout(max(deadline - time.monotonic(), 0.0))
                conn.sendall(conn.recv(64))
        except BaseException as exc:  # noqa: BLE001 - reported by the test thread
            echo_errors.append(exc)

    server = threading.Thread(target=echo_once, name="usage-guard-echo", daemon=True)
    server.start()
    try:
        with usage_egress_guard() as (env, record):
            proxy_port = int(env["HTTPS_PROXY"].rsplit(":", 1)[1])
            with socket.create_connection(
                ("127.0.0.1", proxy_port), timeout=default_timeout()
            ) as client:
                client.sendall(f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\n\r\n".encode())
                assert _read_headers(client, deadline).startswith(b"HTTP/1.1 200")
                client.settimeout(max(deadline - time.monotonic(), 0.0))
                client.sendall(b"ping")
                assert client.recv(4) == b"ping"
    finally:
        listener.close()
        server.join(timeout=default_timeout())
    assert not server.is_alive(), "the echo worker did not finish"
    assert echo_errors == []
    assert record.tunnelled == ["127.0.0.1"]
    assert record.refused == []
    assert loopback_only == []


def test_loopback_is_exempt_from_the_proxy():
    with usage_egress_guard() as (env, _record):
        assert env["NO_PROXY"] == env["no_proxy"]
        assert {"localhost", "127.0.0.1", "::1"} <= set(env["NO_PROXY"].split(","))
