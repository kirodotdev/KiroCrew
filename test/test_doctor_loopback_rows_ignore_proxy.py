"""``kirocrew doctor``'s gateway, Discord and auth-check rows reach the gateway, not a proxy.

The first two rows dial ``http://127.0.0.1:<port>`` and must reach the gateway even with
``http_proxy`` set and ``no_proxy=localhost``, which does not cover the literal
``127.0.0.1``: a plain ``urllib.request.urlopen`` would send them to the proxy. The
sibling ``running:`` row pins the same for its own read
(``test_cli_doctor_gateway_row.py::test_running_version_ignores_a_configured_proxy``).
The auth check dials the dashboard's configured host, which may be off loopback, and
must hear the dashboard itself too: a proxy's refusal is not the dashboard's.
"""

from __future__ import annotations

import contextlib
import http.server
import threading
import urllib.request
from collections.abc import Iterator

import pytest
from loopback_servers import LoopbackHTTPServer

from kiro_crew.doctor_checks import channels, services
from kiro_crew.doctor_checks.services import DashboardBinding

_PROXY_ENV = ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY", "no_proxy", "NO_PROXY")


@contextlib.contextmanager
def _server(hits: list[str], *, status: int, body: bytes) -> Iterator[int]:
    """A loopback listener on a free port that answers every GET with *status* and *body*."""

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - http.server's name
            hits.append(self.path)
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_a: object) -> None:
            pass

    server = LoopbackHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        assert not thread.is_alive(), "loopback server thread did not stop"


@pytest.fixture
def behind_a_proxy(monkeypatch: pytest.MonkeyPatch):
    """A gateway on its own port, and a proxy that answers 502 to anything sent to it."""
    gateway_hits: list[str] = []
    proxy_hits: list[str] = []
    gateway_body = (
        b'{"uptime": "1h", "ok": true, "version": "1.2.3", "connected": true, "token": "t"}'
    )
    with (
        _server(gateway_hits, status=200, body=gateway_body) as gateway_port,
        _server(proxy_hits, status=502, body=b"bad gateway") as proxy_port,
    ):
        for key in (*_PROXY_ENV, "REQUEST_METHOD"):
            monkeypatch.delenv(key, raising=False)
        monkeypatch.setenv("http_proxy", f"http://127.0.0.1:{proxy_port}")
        monkeypatch.setenv("no_proxy", "localhost")
        # A fresh global opener, so the proxy env above is what a plain urlopen would see.
        monkeypatch.setattr(urllib.request, "_opener", None)
        yield gateway_port, gateway_hits, proxy_hits


def test_the_gateway_row_reads_the_gateway_not_the_proxy(
    behind_a_proxy, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    port, gateway_hits, proxy_hits = behind_a_proxy
    monkeypatch.setattr(services, "_doctor_remote_access_hint", lambda _port: None)
    monkeypatch.setattr(services, "_doctor_running_version", lambda _port, _issues: None)
    binding = DashboardBinding(host="127.0.0.1", port=port, creds={}, has_slack=False, local=True)
    issues: list[str] = []
    services._doctor_gateway_reachability(binding, issues)
    out = capsys.readouterr().out

    assert "gateway:     ✅ running (uptime 1h)" in out, out
    assert proxy_hits == []
    assert "/api/status" in gateway_hits


def test_the_auth_check_reads_the_dashboard_not_a_proxy_that_refuses_it(
    behind_a_proxy, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The public build always reads the dashboard as loopback-only, so only a build that
    # reads it as reachable beyond loopback runs this row; the binding below stands in.
    port, _gateway_hits, _proxy_hits = behind_a_proxy
    refusals: list[str] = []
    monkeypatch.setattr(services, "_doctor_remote_access_hint", lambda _port: None)
    monkeypatch.setattr(services, "_doctor_running_version", lambda _port, _issues: None)
    with _server(refusals, status=403, body=b"forbidden") as refusing_proxy_port:
        monkeypatch.setenv("http_proxy", f"http://127.0.0.1:{refusing_proxy_port}")
        binding = DashboardBinding(
            host="127.0.0.1", port=port, creds={}, has_slack=False, local=False
        )
        issues: list[str] = []
        services._doctor_gateway_reachability(binding, issues)
    out = capsys.readouterr().out

    assert "auth check:  ❌ external access allowed without token!" in out, out
    assert "dashboard auth: no token required on external interface" in issues
    assert refusals == []


def _owner_read_reaches(monkeypatch: pytest.MonkeyPatch, port: int) -> None:
    """Let ``cli_server._owner_get`` mint against the stand-in gateway on *port*.

    The listener stands in for this install's recorded gateway: a local secret for
    its port, no owner-only socket, so the send takes the TCP arm, whose
    connected-peer verdict is MATCH. The transport itself stays real.
    """
    from kiro_crew import cli_server

    monkeypatch.setattr(
        cli_server,
        "read_local_secret",
        lambda asked, dial_host=None: "s3cret" if asked == port else "",
    )
    monkeypatch.setattr(cli_server, "_existing_dashboard_socket", lambda _p: "")
    monkeypatch.setattr(
        cli_server, "_connected_peer_verdict", lambda _s: cli_server._ConnectedPeerVerdict.MATCH
    )


def test_the_discord_row_reads_the_gateway_not_the_proxy(
    behind_a_proxy, monkeypatch: pytest.MonkeyPatch
) -> None:
    port, gateway_hits, proxy_hits = behind_a_proxy
    _owner_read_reaches(monkeypatch, port)
    state = channels._discord_live_state(port)

    assert proxy_hits == []
    assert state == {"connected": True}
    assert [hit.split("?")[0] for hit in gateway_hits] == [
        "/api/token/local",
        "/api/discord/config",
    ]


def test_with_no_proxy_both_rows_read_the_gateway(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    hits: list[str] = []
    for key in (*_PROXY_ENV, "REQUEST_METHOD"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(urllib.request, "_opener", None)
    monkeypatch.setattr(services, "_doctor_remote_access_hint", lambda _port: None)
    monkeypatch.setattr(services, "_doctor_running_version", lambda _port, _issues: None)
    body = b'{"uptime": "2h", "connected": false, "token": "t"}'
    with _server(hits, status=200, body=body) as port:
        _owner_read_reaches(monkeypatch, port)
        binding = DashboardBinding(
            host="127.0.0.1", port=port, creds={}, has_slack=False, local=True
        )
        services._doctor_gateway_reachability(binding, [])
        state = channels._discord_live_state(port)

    assert "gateway:     ✅ running (uptime 2h)" in capsys.readouterr().out
    assert state == {"connected": False}
