"""The launcher at the user's process limit: a request is answered, and the next one works.

``threading.Thread.start`` raises ``RuntimeError`` there. The launcher once recorded the
writer thread before starting it, so after the limit was lifted every request went to a
thread that never ran: a chat's tool call waited forever. The server here is a real child.
"""

from __future__ import annotations

import json
import sys
import threading
from typing import Any

import pytest

from kiro_crew import kas_mcp_lazy as lazy
from kiro_crew.testing.wait import wait_until

#: Each case starts real children (a launcher, a server): one worker, so one case's at a time.
pytestmark = pytest.mark.xdist_group("kas_mcp_lazy")

_SERVER = r"""
import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    if "id" in msg:
        print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {"m": msg["method"]}}), flush=True)
"""
_INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}


class _Out:
    def __init__(self) -> None:
        self.answers: dict[Any, dict[str, Any]] = {}

    def write(self, data: bytes) -> None:
        for line in data.splitlines():
            msg = json.loads(line)
            self.answers[msg.get("id")] = msg

    def flush(self) -> None:
        return None


def _line(req_id: int, method: str = "tools/call") -> bytes:
    return json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": {}}).encode()


@pytest.fixture()
def launched():
    out = _Out()
    server = lazy.LazyServer([sys.executable, "-c", _SERVER], 0.0, out)
    server.from_client(json.dumps(_INIT).encode())
    wait_until(lambda: 1 in out.answers, describe=lambda: "the handshake answer")
    yield server, out
    for backend in list(server.running):  # chosen stops: one the server chose ends this process
        server._stop_backend(backend)


@pytest.fixture()
def limit(monkeypatch: pytest.MonkeyPatch):
    """Threads whose target is named are refused while they are in the returned set."""
    refused: set[str] = set()
    start = threading.Thread.start

    def limited(self: threading.Thread) -> None:
        if getattr(self._target, "__name__", "") in refused:  # type: ignore[attr-defined]
            raise RuntimeError("can't start new thread")
        start(self)

    monkeypatch.setattr(threading.Thread, "start", limited)
    return refused


@pytest.mark.parametrize("thread", ["_drain_writes", "_pump"])
def test_a_call_at_the_limit_is_answered_and_the_next_one_reaches_the_server(
    launched, limit, thread
) -> None:
    server, out = launched
    with server.lock:  # an idle stop: the next request starts the server again
        idle, server.backend = server.backend, None
    server._stop_backend(idle)
    limit.add(thread)
    server.from_client(_line(2))
    assert "error" in out.answers[2]
    assert server.backend is None, "a half-started server was left"
    wait_until(lambda: not server.running, describe=lambda: server.running)
    limit.clear()
    server.from_client(_line(3))
    wait_until(lambda: 3 in out.answers, describe=lambda: "the next call's answer")
    assert out.answers[3]["result"] == {"m": "tools/call"}


def test_a_write_refused_for_want_of_a_thread_is_asked_again(launched, limit) -> None:
    server, _out = launched
    backend = lazy._Backend([sys.executable, "-c", _SERVER])
    try:
        limit.add("_drain_writes")
        assert backend.write(_line(1)) is False
        limit.clear()
        assert backend.write(_line(2)) is True
        assert backend.proc.stdout is not None
        assert json.loads(backend.proc.stdout.readline())["id"] == 2
    finally:
        backend.stop()
