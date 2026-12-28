"""Local clients dial the loopback address the gateway exported.

A gateway bound to ``::1`` alone exports ``KIROCREW_BOUND_HOST=::1`` and holds
nothing at ``127.0.0.1``. The CLI, ``cron trigger``, the cron script context and
the MCP-core TCP fallback must dial ``[::1]`` for that gateway, as the app
backends already do, and keep dialling ``127.0.0.1`` for every other bind.
"""

from __future__ import annotations

import json
import socket
from http.server import BaseHTTPRequestHandler
from threading import Thread

import pytest
from loopback_servers import LoopbackHTTPServer

_SECRET = "dial-host-test-secret"


class _V6OnlyLoopbackServer(LoopbackHTTPServer):
    """An HTTP server on ``[::1]`` that IPv4 ``127.0.0.1`` cannot reach."""

    address_family = socket.AF_INET6

    def server_bind(self) -> None:
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        super().server_bind()


class _RunHandler(BaseHTTPRequestHandler):
    """Answers the cron run endpoint for a caller presenting the secret."""

    def do_POST(self):  # noqa: N802
        if self.headers.get("X-Internal-Secret") != _SECRET:
            self.send_response(403)
            self.end_headers()
            return
        body = json.dumps({"ok": True, "name": "v6-job"}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):  # noqa: A002
        pass


@pytest.fixture
def v6_only_gateway(monkeypatch: pytest.MonkeyPatch):
    """A ``::1``-only listener, with the bind evidence a ``::1`` gateway exports."""
    try:
        server = _V6OnlyLoopbackServer(("::1", 0), _RunHandler)
    except OSError as exc:
        pytest.skip(f"this host has no IPv6 loopback: {exc}")
    port = server.server_address[1]
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("KIROCREW_BOUND_HOST", "::1")
    monkeypatch.setenv("KIROCREW_BOUND_PORT", str(port))
    yield port
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


@pytest.mark.parametrize(
    ("bound_host", "bound_port", "port", "expected"),
    [
        ("::1", "5476", 5476, "[::1]"),
        (None, "5476", 5476, "127.0.0.1"),
        ("::1", "5476", 5477, "127.0.0.1"),
        ("::1", None, 5476, "127.0.0.1"),
        ("10.0.0.7", "5476", 5476, "127.0.0.1"),
        ("::1", "not-a-port", 5476, "127.0.0.1"),
        ("::1", "\u00b2", 5476, "127.0.0.1"),
    ],
)
def test_dial_host_follows_the_bound_host_for_its_own_port(
    monkeypatch: pytest.MonkeyPatch, bound_host, bound_port, port, expected
) -> None:
    from kiro_crew.loopback_http import gateway_dial_host

    for name, value in (("KIROCREW_BOUND_HOST", bound_host), ("KIROCREW_BOUND_PORT", bound_port)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    assert gateway_dial_host(port) == expected


def test_cron_trigger_reaches_a_v6_only_gateway(v6_only_gateway: int, tmp_path) -> None:
    from kiro_crew.cron_trigger import trigger_cron_job

    secret_path = tmp_path / ".local_secret"
    secret_path.write_text(_SECRET)
    ok, msg = trigger_cron_job("abcd1234", v6_only_gateway, secret_path)
    assert ok is True, msg
    assert "v6-job" in msg


def test_mcp_core_tcp_base_names_the_v6_gateway(
    v6_only_gateway: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.mcp_core_parts import gateway

    monkeypatch.setattr(gateway, "_API_PORT", None)
    monkeypatch.setattr(gateway, "_API", None)
    monkeypatch.setattr(gateway, "_API_UNIX_SOCKET", None)
    monkeypatch.setattr(gateway, "_resolve_api_port", lambda: (v6_only_gateway, "bound"))
    assert gateway._api_base() == f"http://[::1]:{v6_only_gateway}"


def test_cli_dials_the_v6_gateway(v6_only_gateway: int) -> None:
    from kiro_crew import cli_server

    assert cli_server._cli_loopback(v6_only_gateway) == "[::1]"
    assert cli_server._cli_loopback(v6_only_gateway + 1) == "127.0.0.1"
