"""A loopback HTTP proxy that keeps a test gateway's usage reads off the network.

The offline E2E gateway carries a placeholder Kiro sign-in in its own vault, so
its usage poll (``dashboard.handlers.sessions._refresh_from_vault``) would send
that placeholder as a bearer token to the production usage endpoints
(``kiro_usage_api._USAGE_ENDPOINTS``). This proxy is the test-only seam that
stops it without touching product code: the gateway is launched with
``HTTPS_PROXY`` and ``HTTP_PROXY`` naming it (``urllib`` honours both), every
``CONNECT`` to a usage host is answered ``403`` and recorded, so the TLS session
that would carry the token is never opened, and every other ``CONNECT`` is
tunnelled as before. A plain-HTTP request through it is refused and recorded.
Loopback is exempt (``NO_PROXY``), so the gateway's own traffic never reaches it.
"""

from __future__ import annotations

import contextlib
import select
import socket
import socketserver
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from kiro_crew.testing.wait import default_timeout

#: The loopback names ``NO_PROXY`` exempts, so the gateway, its engine and the
#: browser reach each other directly.
LOOPBACK_NO_PROXY = "localhost,127.0.0.1,::1"

_PROXY_ENV = ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy")
_NO_PROXY_ENV = ("NO_PROXY", "no_proxy")
_IDLE_SECS = 30.0


def usage_hosts() -> frozenset[str]:
    """Every host the usage reader posts to, from the reader's own table."""
    from kiro_crew.dashboard.handlers import kiro_usage_api

    urls = [*kiro_usage_api._USAGE_ENDPOINTS.values(), kiro_usage_api._USAGE_ENDPOINT]
    return frozenset(str(urlsplit(url).hostname) for url in urls)


@dataclass
class EgressRecord:
    """What the proxy saw: hosts it refused and hosts it tunnelled."""

    refused: list[str] = field(default_factory=list)
    tunnelled: list[str] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def note(self, bucket: list[str], host: str) -> None:
        with self.lock:
            bucket.append(host)


def _relay(a: socket.socket, b: socket.socket) -> None:
    sockets = [a, b]
    while True:
        ready, _, _ = select.select(sockets, [], [], _IDLE_SECS)
        if not ready:
            return
        for sock in ready:
            data = sock.recv(65536)
            if not data:
                return
            (b if sock is a else a).sendall(data)


def _handler(record: EgressRecord, blocked: frozenset[str]) -> type:
    class _Handler(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            line = self.rfile.readline(8192).decode("latin-1").strip()
            while self.rfile.readline(8192) not in (b"\r\n", b"\n", b""):
                pass
            parts = line.split()
            if len(parts) < 2 or parts[0].upper() != "CONNECT":
                target = urlsplit(parts[1]).hostname if len(parts) > 1 else ""
                record.note(record.refused, target or "")
                self.wfile.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
                return
            host, _, port = parts[1].rpartition(":")
            host = host.strip("[]")
            if host in blocked:
                record.note(record.refused, host)
                self.wfile.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                return
            try:
                upstream = socket.create_connection((host, int(port)), timeout=default_timeout())
            except (OSError, ValueError):
                record.note(record.refused, host)
                self.wfile.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
                return
            record.note(record.tunnelled, host)
            with upstream:
                self.wfile.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                self.wfile.flush()
                _relay(self.connection, upstream)

    return _Handler


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


@contextlib.contextmanager
def usage_egress_guard(
    blocked: frozenset[str] | None = None,
) -> Iterator[tuple[dict[str, str], EgressRecord]]:
    """Run the proxy; yield the environment that routes a child through it, and its record.

    *blocked* defaults to :func:`usage_hosts`. The proxy binds an ephemeral
    loopback port and stops on exit.
    """
    record = EgressRecord()
    server = _Server(("127.0.0.1", 0), _handler(record, blocked or usage_hosts()))
    thread = threading.Thread(target=server.serve_forever, name="usage-egress-guard", daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    env = {name: url for name in _PROXY_ENV}
    env.update({name: LOOPBACK_NO_PROXY for name in _NO_PROXY_ENV})
    try:
        yield env, record
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=default_timeout())
