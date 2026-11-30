"""Design Tweak's loopback preview listeners answer only a loopback Host.

A DNS-rebinding page re-points its own name at 127.0.0.1 and then reads these
listeners same-origin, sending its own name as ``Host``. The dev proxy rewrites
Host to the dev server's before relaying, so without this check it also carries
that page past the dev server's own Host guard (Vite ``allowedHosts``).
"""

from __future__ import annotations

import socket
import threading
from http.server import BaseHTTPRequestHandler
from typing import Any

import pytest

from kiro_crew.apps.builtins.design_tweak.backend import server

_ALLOWED_HOSTS = [
    "127.0.0.1:{port}",
    "localhost:{port}",
    "[::1]:{port}",
    "127.0.0.1",
    "localhost",
    "[::1]",
    "LOCALHOST:{port}",
    "LocalHost",
    "127.0.0.1:9000",  # a forwarded port still names loopback
]

_REFUSED_HOSTS = [
    "attacker.example",
    "attacker.example:{port}",
    "ATTACKER.example:{port}",
    "localhost.:{port}",
    "127.0.0.1.:{port}",
    "localhost.attacker.example:{port}",
    "127.0.0.1.nip.io:{port}",
    "attacker.example:{port}@127.0.0.1",
    "127.0.0.1:{port}@attacker.example",
    "127.0.0.1:{port}:80",
    "127.0.0.1:",
    "127.0.0.1:0",
    "127.0.0.1:65536",
    "127.0.0.1:abc",
    "[::1",
    "[::1]x",
    "[::1]:{port}:1",
    "[0:0:0:0:0:0:0:1]:{port}",
    "127.0.0.2:{port}",
    "0.0.0.0:{port}",
    "",
]


class TestIsLoopbackRequest:
    @pytest.mark.parametrize("host", _ALLOWED_HOSTS)
    def test_loopback_names_pass(self, host):
        assert server._is_loopback_request("/", [host.format(port=5173)])

    @pytest.mark.parametrize("host", _REFUSED_HOSTS)
    def test_other_names_are_refused(self, host):
        assert not server._is_loopback_request("/", [host.format(port=5173)])

    def test_missing_host_is_refused(self):
        assert not server._is_loopback_request("/", None)
        assert not server._is_loopback_request("/", [])

    def test_two_host_headers_are_refused(self):
        assert not server._is_loopback_request("/", ["127.0.0.1:1", "attacker.example"])
        assert not server._is_loopback_request("/", ["attacker.example", "127.0.0.1:1"])

    @pytest.mark.parametrize(
        "path", ["http://attacker.example/", "http://127.0.0.1:1/", "*", "", "x"]
    )
    def test_non_origin_form_target_is_refused(self, path):
        assert not server._is_loopback_request(path, ["127.0.0.1:1"])


class _Upstream(BaseHTTPRequestHandler):
    """Stands in for the project's dev server; counts what reaches it."""

    protocol_version = "HTTP/1.1"
    seen: list[str]

    def log_message(self, *args: Any) -> None:
        pass

    def do_GET(self) -> None:  # noqa: N802
        self.seen.append(self.path)
        body = b'{"ok": true}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_POST = do_GET


def _raw(port: int, head: str, body: bytes = b"") -> tuple[int, bytes]:
    with socket.create_connection(
        ("127.0.0.1", port), timeout=30
    ) as sock:  # flake-ok: read ceiling

        sock.sendall(head.encode("latin-1") + b"\r\n" + body)
        data = b""
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            data += chunk
    status = int(data.split(b" ", 2)[1]) if data else 0
    return status, data


def _request(port: int, host: str | None, path: str = "/src/app.js", extra: str = "") -> str:
    lines = [f"GET {path} HTTP/1.1"]
    if host is not None:
        lines.append(f"Host: {host}")
    lines.append("Connection: close")
    if extra:
        lines.append(extra)
    return "\r\n".join(lines) + "\r\n"


@pytest.fixture(scope="module")
def _proxy_pair():
    seen: list[str] = []
    handler = type("_BoundUpstream", (_Upstream,), {"seen": seen})
    # The backend's own server class: it skips the getfqdn lookup in server_bind.
    upstream = server._Server(("127.0.0.1", 0), handler)
    upstream.daemon_threads = True
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    proxy, url = server._start_inject_proxy(f"http://127.0.0.1:{upstream.server_address[1]}")
    assert url, "proxy did not bind"
    try:
        yield proxy.server_address[1], seen
    finally:
        proxy.shutdown()
        proxy.server_close()
        upstream.shutdown()
        upstream.server_close()


@pytest.fixture()
def dev_proxy(_proxy_pair):
    _proxy_pair[1].clear()
    return _proxy_pair


class TestDevProxyRefusesForeignHost:
    @pytest.mark.parametrize("host", _ALLOWED_HOSTS)
    def test_loopback_host_still_relays(self, dev_proxy, host):
        port, seen = dev_proxy
        status, data = _raw(port, _request(port, host.format(port=port)))
        assert status == 200 and data.endswith(b'{"ok": true}')
        assert seen == ["/src/app.js"]

    @pytest.mark.parametrize("host", _REFUSED_HOSTS)
    def test_foreign_host_never_reaches_the_dev_server(self, dev_proxy, host):
        port, seen = dev_proxy
        status, _data = _raw(port, _request(port, host.format(port=port)))
        assert status in (400, 421)
        assert seen == []

    def test_missing_host_is_refused(self, dev_proxy):
        port, seen = dev_proxy
        assert _raw(port, _request(port, None))[0] == 421
        assert seen == []

    def test_absolute_form_target_is_refused(self, dev_proxy):
        port, seen = dev_proxy
        head = _request(port, f"127.0.0.1:{port}", path="http://attacker.example/src/app.js")
        assert _raw(port, head)[0] == 421
        assert seen == []

    def test_post_with_body_is_refused_before_relay(self, dev_proxy):
        port, seen = dev_proxy
        head = (
            f"POST /api/write HTTP/1.1\r\nHost: attacker.example:{port}\r\n"
            "Content-Length: 4\r\nConnection: close\r\n"
        )
        assert _raw(port, head, b"data")[0] == 421
        assert seen == []

    def test_websocket_upgrade_with_foreign_host_is_refused(self, dev_proxy):
        port, seen = dev_proxy
        head = _request(
            port,
            f"attacker.example:{port}",
            path="/",
            extra="Upgrade: websocket\r\nSec-WebSocket-Key: abc\r\nSec-WebSocket-Version: 13",
        )
        assert _raw(port, head)[0] == 421
        assert seen == []

    def test_overlay_script_still_served_on_loopback(self, dev_proxy):
        port, _seen = dev_proxy
        status, _data = _raw(port, _request(port, f"127.0.0.1:{port}", path=server._OVERLAY_PATH))
        assert status == 200


@pytest.fixture()
def static_port(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "index.html").write_text("<html><body>preview</body></html>")
    monkeypatch.setitem(server._CFG, "projects", [{"id": "p1", "path": str(root)}])
    monkeypatch.setattr(server, "_STATIC_SRV", {})
    assert server._static_preview_base("p1")
    srv = server._STATIC_SRV["p1"]["srv"]
    try:
        yield srv.server_address[1]
    finally:
        srv.shutdown()
        srv.server_close()


class TestStaticPreviewRefusesForeignHost:
    def test_loopback_host_is_served(self, static_port):
        port = static_port
        status, data = _raw(port, _request(port, f"127.0.0.1:{port}", path="/p1/index.html"))
        assert status == 200 and b"preview" in data

    def test_post_body_is_not_parsed_as_a_second_request(self, static_port):
        port = static_port
        smuggled = f"GET /p1/index.html HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode()
        head = (
            f"POST /x HTTP/1.1\r\nHost: attacker.example:{port}\r\n"
            f"Content-Type: text/plain\r\nContent-Length: {len(smuggled)}\r\n"
        )
        status, data = _raw(port, head, smuggled)
        assert status == 405 and b"preview</body>" not in data

    @pytest.mark.parametrize("host", ["attacker.example:{port}", "localhost.:{port}", None])
    def test_foreign_or_missing_host_is_refused(self, static_port, host):
        port = static_port
        value = host.format(port=port) if host else None
        status, data = _raw(port, _request(port, value, path="/p1/index.html"))
        assert status == 421 and b"preview</body>" not in data
