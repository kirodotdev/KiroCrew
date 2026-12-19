"""Main's own tests for ``test_mcp_policy_cache_lru.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

from __future__ import annotations

import http.server
import json
import socketserver
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

import kiro_crew.mcp_shared as mcp_shared
import kiro_crew.mcp_shared_policy as policy_mod


@pytest.fixture(autouse=True)
def _switch_off(_floor_monkeypatch):
    """Main's tests: the runtime fabric stays off here, even in a run that turns it on."""
    _floor_monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


_delay = {"seconds": 0.0}
_status = {"code": 200}
#: Set at teardown so a handler still holding back a slow answer returns at once.
_released = threading.Event()

#: The read timeout a slow case gives the policy client, in place of the product's
#: own 5 s: what these cases need is a read that times out, not the length of the
#: wait. A fast read keeps the product's timeout.
_SLOW_READ_TIMEOUT = 0.5
#: How long a slow gateway holds its answer: far past the read timeout, and cut
#: short by ``_released`` at teardown.
_SLOW_ANSWER = 30.0


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 - http.server API
        if _delay["seconds"]:
            _released.wait(_delay["seconds"])
        if _status["code"] == 409:
            body = json.dumps({"code": "policy_unreadable", "reason": "spec"}).encode("ascii")
        else:
            body = json.dumps({"exclude": ["denied_tool"]}).encode("ascii")
        try:
            self.send_response(_status["code"])
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            pass  # the client gave up on a slow answer

    def log_message(self, *args: object) -> None:
        pass


class _Server(http.server.ThreadingHTTPServer):
    def server_bind(self) -> None:
        # Skips HTTPServer's socket.getfqdn lookup, which can stall on macOS.
        socketserver.TCPServer.server_bind(self)
        self.server_port = self.server_address[1]


@pytest.fixture
def gateway(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    server = _Server(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    (tmp_path / "run").mkdir(mode=0o700)
    (tmp_path / "run" / f"gateway-{port}.secret").write_text("synthetic", encoding="ascii")
    monkeypatch.setenv("KIROCREW_BOUND_PORT", str(port))
    monkeypatch.delenv("KIROCREW_PORT", raising=False)
    monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:in-use")
    for name, value in (
        ("_last_failure_time", 0.0),
        ("_last_probe_time", 0.0),
        ("_last_startup_race_time", 0.0),
        ("_last_startup_race_key", ""),
        ("_failure_count", 0),
        ("_last_failure_class", ""),
    ):
        monkeypatch.setattr(mcp_shared, name, value)
    monkeypatch.setattr(mcp_shared, "_excluded_tools_by_session", {})
    monkeypatch.setattr(mcp_shared, "_included_tools_by_session", {})
    monkeypatch.setattr(mcp_shared, "_retired_policy_by_session", {})
    monkeypatch.setattr(mcp_shared, "_policy_last_used", {})
    real_urlopen = mcp_shared.loopback_urlopen

    def short_when_slow(req, timeout, **kwargs):
        if _delay["seconds"]:
            timeout = min(timeout, _SLOW_READ_TIMEOUT)
        return real_urlopen(req, timeout, **kwargs)

    # Through the facade: it forwards the patch to every member that binds the name.
    monkeypatch.setattr(mcp_shared, "loopback_urlopen", short_when_slow)
    _delay["seconds"] = 0.0
    _status["code"] = 200
    _released.clear()
    yield
    _released.set()
    _delay["seconds"] = 0.0
    _status["code"] = 200
    server.shutdown()
    server.server_close()


def test_last_good_record_is_bounded(gateway: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(policy_mod, "_EXCLUDED_TOOLS_CACHE_MAX", 2)
    monkeypatch.setattr(policy_mod, "_RETIRED_POLICY_CACHE_MAX", 3)
    for n in range(10):
        policy_mod._resolve_tool_policy(f"dashboard:s-{n}")

    assert len(policy_mod._excluded_tools_by_session) == 2
    assert len(policy_mod._retired_policy_by_session) == 3
