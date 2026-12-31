"""Local clients dial the loopback literal the gateway exported, IPv6 included.

A gateway bound to ``::1`` exports ``KIROCREW_BOUND_HOST=::1``; on a host whose
``lo`` carries no ``127.0.0.1`` nothing answers the IPv4 literal. The CLI, the cron
trigger, cron scripts and MCP-core's TCP fallback must dial ``[::1]`` then, and keep
``127.0.0.1`` for every other bind.
"""

from __future__ import annotations

import importlib
import inspect
import io
import json
import socket
import sys
from http.server import BaseHTTPRequestHandler
from threading import Thread
from unittest.mock import Mock
from urllib.parse import urlsplit

import pytest
from loopback_servers import LoopbackHTTPServer

from kiro_crew import loopback_http

_SECRET = "dial-host-secret"
_GATEWAY_ID = "0123456789abcdef0123456789abcdef"


class _V6OnlyServer(LoopbackHTTPServer):
    """An HTTP server on ``[::1]`` that IPv4 cannot reach, like a ``::1``-only gateway."""

    address_family = socket.AF_INET6

    def server_bind(self) -> None:
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        super().server_bind()


class _Handler(BaseHTTPRequestHandler):
    def _answer(self, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802
        self._answer({"gateway_id": _GATEWAY_ID})

    def do_POST(self):  # noqa: N802
        if self.headers.get("X-Internal-Secret") != _SECRET:
            self.send_response(403)
            self.end_headers()
            return
        self._answer({"ok": True, "name": "v6-job"})

    def log_message(self, format, *args):  # noqa: A002
        pass


@pytest.fixture()
def v6_only_gateway(monkeypatch):
    """A ``::1``-only listener plus the bind evidence a ``::1`` gateway exports."""
    try:
        server = _V6OnlyServer(("::1", 0), _Handler)
    except OSError as exc:
        pytest.skip(f"this host cannot bind IPv6 loopback: {exc}")
    port = server.server_address[1]
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("KIROCREW_BOUND_HOST", "::1")
    monkeypatch.setenv("KIROCREW_BOUND_PORT", str(port))
    try:
        yield port
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


class TestDialHost:
    def test_no_bound_host_dials_ipv4(self, monkeypatch):
        monkeypatch.delenv("KIROCREW_BOUND_HOST", raising=False)
        monkeypatch.setenv("KIROCREW_BOUND_PORT", "6776")
        dial = (loopback_http.loopback_dial_host(6776), loopback_http.loopback_url_host(6776))
        assert dial == ("127.0.0.1", "127.0.0.1")

    def test_ipv6_loopback_bind_dials_ipv6(self, monkeypatch):
        monkeypatch.setenv("KIROCREW_BOUND_HOST", " ::1 ")
        monkeypatch.setenv("KIROCREW_BOUND_PORT", "6776")
        dial = (loopback_http.loopback_dial_host(6776), loopback_http.loopback_url_host(6776))
        assert dial == ("::1", "[::1]")

    def test_sibling_port_keeps_ipv4(self, monkeypatch):
        """The exported host describes the bound port only, not a sibling gateway."""
        monkeypatch.setenv("KIROCREW_BOUND_HOST", "::1")
        monkeypatch.setenv("KIROCREW_BOUND_PORT", "6776")
        assert loopback_http.loopback_dial_host(6777) == "127.0.0.1"

    def test_no_bound_port_keeps_ipv4(self, monkeypatch):
        monkeypatch.setenv("KIROCREW_BOUND_HOST", "::1")
        monkeypatch.delenv("KIROCREW_BOUND_PORT", raising=False)
        assert loopback_http.loopback_dial_host(6776) == "127.0.0.1"

    def test_specific_interface_bind_keeps_ipv4(self, monkeypatch):
        """Loopback reaches neither literal's listener there; never dial the interface."""
        monkeypatch.setenv("KIROCREW_BOUND_HOST", "192.0.2.7")
        monkeypatch.setenv("KIROCREW_BOUND_PORT", "6776")
        assert loopback_http.loopback_dial_host(6776) == "127.0.0.1"


class TestClientsReachAnIpv6OnlyGateway:
    def test_cron_trigger_reaches_the_gateway(self, v6_only_gateway, tmp_path):
        from kiro_crew.cron_trigger import trigger_cron_job_status

        secret_path = tmp_path / ".local_secret"
        secret_path.write_text(_SECRET)
        ok, msg, status = trigger_cron_job_status("abcd1234", v6_only_gateway, secret_path)
        assert (ok, status) == (True, None), msg
        assert "v6-job" in msg

    def test_cli_health_read_reaches_the_gateway(self, v6_only_gateway, capsys):
        from kiro_crew import cli_server

        cli_server._print_gateway_id_line(v6_only_gateway)
        assert _GATEWAY_ID[:8] in capsys.readouterr().err

    def test_mcp_core_tcp_base_names_ipv6(self, v6_only_gateway, monkeypatch):
        from kiro_crew.mcp_core_parts import gateway

        monkeypatch.setattr(gateway, "_API", None)
        monkeypatch.setattr(gateway, "_api_port", lambda: v6_only_gateway)
        assert gateway._api_base() == f"http://[::1]:{v6_only_gateway}"


@pytest.mark.parametrize("client", ["lessons", "conformance", "models"])
def test_client_uses_the_listener_it_reads_the_secret_for(client, monkeypatch):
    from kiro_crew import cli_commands, cli_memory_provider, cli_models, loopback_http
    from kiro_crew.memory_provider import conformance

    port = 6776
    monkeypatch.setenv("KIROCREW_BOUND_HOST", "::1")
    monkeypatch.setenv("KIROCREW_BOUND_PORT", str(port))
    lookup = Mock(return_value=_SECRET)
    send = Mock(return_value=io.BytesIO(b"{}"))
    monkeypatch.setattr(cli_commands, "read_local_secret", lookup)
    monkeypatch.setattr(loopback_http, "loopback_urlopen", send)
    monkeypatch.setattr(cli_models, "_gateway_send", send)
    if client == "lessons":
        cli_memory_provider._call("GET", "/api/lessons", None, port)
    elif client == "conformance":
        conformance._ask_gateway("example", port)
    else:
        cli_models._fetch(port)

    request = send.call_args.args[0]
    target = urlsplit(request.full_url)
    assert (target.hostname, target.port) == ("::1", port)
    lookup.assert_called_once_with(port, dial_host=target.hostname)
    assert request.get_header("X-internal-secret") == _SECRET


def test_no_client_builds_an_ipv4_literal_url():
    """Every local client takes its dial host from the one shared rule."""
    import kiro_crew.cli_chat_headless
    import kiro_crew.cli_commands_gateway_api
    import kiro_crew.cli_grants
    import kiro_crew.cli_memory_provider
    import kiro_crew.cli_models
    import kiro_crew.cli_restart_idle
    import kiro_crew.cli_restart_in_place
    import kiro_crew.cli_server
    import kiro_crew.cron_script_context
    import kiro_crew.cron_trigger
    import kiro_crew.mcp_core_parts.gateway
    import kiro_crew.memory_provider.conformance

    # The other local gateway clients, imported by name.
    gateway_clients = (
        "kiro_crew.cli_resource_subs",
        "kiro_crew.computer_use.screencast",
        "kiro_crew.cron_script_child_env",
        "kiro_crew.dashboard.handlers.hooks_webhooks",
        "kiro_crew.doctor_checks.channels",
        "kiro_crew.doctor_checks.services",
        "kiro_crew.kas_connection_bridge",
        "kiro_crew.mcp_cron_list_render",
        "kiro_crew.mcp_listing_relay",
        "kiro_crew.mcp_relay_first",
        "kiro_crew.mcp_secrets",
        "kiro_crew.mcp_shared_policy",
    )
    for name in gateway_clients:
        importlib.import_module(name)

    names = (
        "kiro_crew.cli_chat_headless",
        "kiro_crew.cli_commands_gateway_api",
        "kiro_crew.cli_grants",
        "kiro_crew.cli_memory_provider",
        "kiro_crew.cli_models",
        "kiro_crew.cli_restart_idle",
        "kiro_crew.cli_restart_in_place",
        "kiro_crew.cron_script_context",
        "kiro_crew.cron_trigger",
        "kiro_crew.mcp_core_parts.gateway",
        "kiro_crew.memory_provider.conformance",
        "kiro_crew.cli_server",
        *kiro_crew.cli_server._OWNERS,
        *gateway_clients,
    )
    for name in names:
        src = inspect.getsource(sys.modules[name])
        assert "http://127.0.0.1:{" not in src, name
        assert 'dial_host="127.0.0.1"' not in src, name
        assert 'read_local_secret(port, "127.0.0.1")' not in src, name
