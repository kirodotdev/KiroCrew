"""A loopback stand-in for one Kiro control-plane host, for the usage API tests.

It answers every POST from a script (one ``(status, body)`` or ``(status, body,
location)`` per request, the last one repeating) and keeps each request's target,
headers and JSON body in memory, so a test can check what was sent and to which
host. Bound to ``127.0.0.1`` on a port the system picks.
"""

from __future__ import annotations

import contextlib
import http.server
import json
import threading
from typing import Any, Iterator

from loopback_servers import LoopbackHTTPServer

#: A ``GetUsageLimits`` answer with a credit plan and the billed account's e-mail.
USAGE_BODY: dict[str, Any] = {
    "usageBreakdownList": [
        {
            "resourceType": "CREDIT",
            "currentUsageWithPrecision": 120.5,
            "usageLimitWithPrecision": 1000.0,
        }
    ],
    "subscriptionInfo": {"subscriptionTitle": "KIRO PRO"},
    "userInfo": {"email": "seat-owner@example.com"},
}


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802 -- BaseHTTPRequestHandler's required spelling
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        server: Any = self.server
        server.requests.append(
            {
                "target": self.headers.get("X-Amz-Target", ""),
                "headers": {k.lower(): v for k, v in self.headers.items()},
                "body": json.loads(raw or b"{}"),
            }
        )
        step = server.script[min(len(server.requests), len(server.script)) - 1]
        status, body, location = (*step, "")[:3]
        payload = json.dumps(body).encode()
        self.send_response(status)
        if location:
            self.send_header("Location", location)
        self.send_header("Content-Type", "application/x-amz-json-1.0")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args: object) -> None:  # keep pytest output clean
        return


@contextlib.contextmanager
def control_plane(*script: tuple) -> Iterator[Any]:
    """Serve *script* (default: one good reading) until the block ends.

    Yields the server: ``.url`` is its endpoint and ``.requests`` what it received.
    """
    # 127.0.0.1 explicitly: a test listener must never be reachable off the machine.
    server: Any = LoopbackHTTPServer(("127.0.0.1", 0), _Handler)
    server.requests = []
    server.script = script or ((200, USAGE_BODY),)
    host, port = server.server_address[:2]
    server.url = f"http://{host}:{port}/"
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)
