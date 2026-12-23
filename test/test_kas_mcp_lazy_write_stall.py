"""A write to the server never holds the relay lock while the server's output waits.

A server that sends a notification and a large answer while a large request is
still being written fills both pipes. The relay must drain the server's stdout
while that write is in flight. These tests start a real child process.
"""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

import pytest

from kiro_crew import kas_mcp_lazy
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

#: Each case starts real children (a launcher, a server): one worker, so one case's at a time.
pytestmark = pytest.mark.xdist_group("kas_mcp_lazy")

_MIB = 1 << 20

_SERVER = r"""
import json, os, re, sys, time

def out(data):
    while data:
        data = data[os.write(1, data):]

buf = b""
fired = False
while True:
    chunk = os.read(0, 65536)
    if not chunk:
        # Stays up with its stdin closed: an unchosen end would end the relay's process.
        time.sleep(3600)
    buf += chunk
    if not fired and b'"name":"big"' in buf:
        fired = True
        req_id = int(re.search(rb'"id":(\d+)', buf).group(1))
        out(b'{"jsonrpc":"2.0","method":"notifications/message","params":{}}\n')
        body = {"jsonrpc": "2.0", "id": req_id, "result": {"blob": "y" * (1 << 20)}}
        out(json.dumps(body, separators=(",", ":")).encode() + b"\n")
    while b"\n" in buf:
        line, buf = buf.split(b"\n", 1)
        msg = json.loads(line)
        if "id" in msg and msg.get("method") != "tools/call":
            reply = {"jsonrpc": "2.0", "id": msg["id"], "result": {}}
            out(json.dumps(reply, separators=(",", ":")).encode() + b"\n")
"""


class _Out:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.lines: list[bytes] = []
        self._part = b""

    def write(self, data: bytes) -> None:
        with self.lock:
            self._part += data
            *done, self._part = self._part.split(b"\n")
            self.lines.extend(done)

    def flush(self) -> None:
        pass

    def has(self, needle: bytes) -> bool:
        with self.lock:
            return any(needle in line[:200] for line in self.lines)


def _relay(tmp_path: Path) -> tuple[kas_mcp_lazy.LazyServer, _Out]:
    script = tmp_path / "server.py"
    script.write_text(_SERVER, encoding="utf-8")
    sink = _Out()
    return kas_mcp_lazy.LazyServer([sys.executable, "-u", str(script)], 3600.0, sink), sink


def _request(req_id: int, method: str, blob: int = 0) -> bytes:
    name = "big" if method == "tools/call" else "small"
    params = {"name": name, "arguments": {"blob": "x" * blob}}
    msg = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}
    return json.dumps(msg, separators=(",", ":")).encode()


@pytest.fixture
def relay(tmp_path):
    lazy, sink = _relay(tmp_path)
    yield lazy, sink
    backend = lazy.backend
    if backend is not None:
        # Marked as chosen first: an unchosen end of the server ends this process.
        backend.stopping = True
        backend._signal_group(kill=True)
        backend.proc.wait(FALLBACK_TIMEOUT_SECS)
        backend.stop()
        backend.proc.stdout.close()


def test_a_large_request_does_not_stop_the_servers_large_answer(relay):
    lazy, sink = relay
    caller = threading.Thread(target=lazy.from_client, args=(_request(2, "tools/call", _MIB),))
    caller.daemon = True
    caller.start()
    wait_until(
        lambda: sink.has(b'"id":2'),
        describe=lambda: "the answer to the large request, written while it was being sent",
    )
    assert sink.has(b"notifications/message")


def test_writes_to_one_server_keep_their_order(relay):
    lazy, sink = relay
    for req_id in (1, 2, 3):
        lazy.from_client(_request(req_id, "tools/list"))
    wait_until(lambda: all(sink.has(b'"id":%d' % i) for i in (1, 2, 3)))
    answered = [line for line in sink.lines if b'"result"' in line[:200]]
    assert [b'"id":%d' % i in line for i, line in enumerate(answered, 1)] == [True] * 3


def test_a_request_the_server_cannot_take_gets_its_error_answer(relay):
    lazy, sink = relay
    lazy.from_client(_request(1, "tools/list"))
    wait_until(lambda: sink.has(b'"id":1'))
    backend = lazy.backend
    assert backend is not None
    backend.proc.stdin.close()
    lazy.from_client(_request(2, "tools/list"))
    wait_until(lambda: sink.has(b"not accepting requests"))
    assert "2" not in lazy.owed
    lazy.from_client(_request(3, "tools/list"))
    wait_until(lambda: sum(b"not accepting" in line for line in sink.lines) == 2)
    assert lazy.owed == {}


def test_stopping_the_server_ends_its_writer_thread_and_child(relay):
    lazy, _sink = relay
    lazy.from_client(_request(1, "tools/list"))
    wait_until(lambda: lazy.backend is not None and lazy.backend._writer is not None)
    backend = lazy.backend
    writer = backend._writer
    before = threading.active_count()
    backend.stop()
    wait_until(lambda: not writer.is_alive(), describe=lambda: "the writer thread")
    assert threading.active_count() < before
    assert backend.proc.poll() is not None
    assert backend.write(b"{}") is False
    backend.proc.stdout.close()
