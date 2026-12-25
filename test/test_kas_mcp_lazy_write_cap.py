"""The lines queued for a server that is not reading are capped in bytes.

The relay writes to the server on a writer thread, so a session's own lines
must not pile up without end when the server stops reading its stdin. These
tests start a real child that reads nothing until the test opens a FIFO.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from kiro_crew import kas_mcp_lazy
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

#: Each case starts real children (a launcher, a server): one worker, so one case's at a time.
pytestmark = [
    pytest.mark.skipif(os.name == "nt", reason="the gate is a POSIX FIFO"),
    pytest.mark.xdist_group("kas_mcp_lazy"),
]

_MIB = 1 << 20
_CAP = kas_mcp_lazy._WRITE_QUEUE_CAP

# Blocks on the FIFO until the test opens it, then reads stdin and says how long
# each line was, so a test can see a line reached the server whole.
_SERVER = r"""
import json, os, sys
gate = sys.argv[1]
with open(gate, "rb"):
    pass
for line in sys.stdin.buffer:
    note = {"jsonrpc": "2.0", "method": "x/len", "params": {"n": len(line)}}
    os.write(1, json.dumps(note, separators=(",", ":")).encode() + b"\n")
"""


class _Out:
    def __init__(self) -> None:
        self.lines: list[bytes] = []
        self._part = b""

    def write(self, data: bytes) -> None:
        self._part += data
        *done, self._part = self._part.split(b"\n")
        self.lines.extend(done)

    def flush(self) -> None:
        pass

    def count(self, needle: bytes) -> int:
        return sum(needle in line for line in list(self.lines))


def _call(req_id: int, blob: int) -> bytes:
    params = {"name": "big", "arguments": {"blob": "x" * blob}}
    msg = {"jsonrpc": "2.0", "id": req_id, "method": "tools/call", "params": params}
    return json.dumps(msg, separators=(",", ":")).encode()


def _cancel(req_id: int) -> bytes:
    msg = {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": req_id}}
    return json.dumps(msg, separators=(",", ":")).encode()


class _Gated:
    def __init__(self, tmp_path: Path) -> None:
        self.gate = tmp_path / "gate"
        os.mkfifo(self.gate)
        script = tmp_path / "server.py"
        script.write_text(_SERVER, encoding="utf-8")
        self.out = _Out()
        argv = [sys.executable, "-u", str(script), str(self.gate)]
        self.lazy = kas_mcp_lazy.LazyServer(argv, 3600.0, self.out)
        self._opened: int | None = None

    def backend(self) -> kas_mcp_lazy._Backend:
        backend = self.lazy.backend
        assert backend is not None
        return backend

    def start(self) -> kas_mcp_lazy._Backend:
        self.lazy.from_client(_call(1, 0))
        return self.backend()

    def open_gate(self) -> None:
        # Opening the write end lets the child past its own open and start reading.
        self._opened = os.open(self.gate, os.O_WRONLY)

    def fill(self, line: bytes) -> int:
        """Write *line* until it is refused; the number taken (bounded)."""
        backend = self.backend()
        for taken in range(4 * _CAP // len(line) + 4):
            if not backend.write(line):
                return taken
        raise AssertionError(f"never refused; {backend._queued} bytes queued")

    def close(self) -> None:
        backend = self.lazy.backend
        if backend is not None:
            # Chosen first: an unchosen end of the server ends this process.
            backend.stopping = True
            backend._signal_group(kill=True)
            backend.proc.wait(FALLBACK_TIMEOUT_SECS)
            backend.stop()
            backend.proc.stdout.close()
        if self._opened is not None:
            os.close(self._opened)


@pytest.fixture
def gated(tmp_path):
    relay = _Gated(tmp_path)
    yield relay
    relay.close()


@pytest.mark.parametrize("line", [_call(9, _MIB), _cancel(9)], ids=["1MiB-calls", "cancels"])
def test_a_flood_to_a_server_not_reading_stops_at_the_cap(gated, line):
    backend = gated.start()
    taken = gated.fill(line)
    assert taken > 0
    assert backend._queued <= _CAP
    assert backend.write(line) is False


def test_a_request_refused_at_the_cap_gets_one_error_answer(gated):
    gated.start()
    gated.fill(_cancel(9))
    gated.lazy.from_client(_call(7, _MIB))
    assert gated.out.count(b'"id":7') == 1
    assert gated.out.count(b"not accepting requests") == 1
    assert "7" not in gated.lazy.owed
    gated.open_gate()
    wait_until(lambda: gated.backend()._queued == 0, describe=lambda: gated.backend()._queued)
    assert gated.out.count(b'"id":7') == 1


def test_one_line_over_the_cap_is_taken_when_nothing_is_queued(gated):
    backend = gated.start()
    gated.open_gate()
    wait_until(lambda: backend._queued == 0, describe=lambda: backend._queued)
    big = _call(8, _CAP + _MIB)
    assert backend.write(big) is True
    note = b'"params":{"n":%d}' % (len(big) + 1)
    wait_until(lambda: gated.out.count(note) == 1, describe=lambda: gated.out.lines[-3:])


def test_writes_are_taken_again_once_the_server_drains(gated):
    backend = gated.start()
    gated.fill(_call(9, _MIB))
    gated.fill(_cancel(9))
    assert backend.write(_cancel(9)) is False
    gated.open_gate()
    wait_until(lambda: backend._queued == 0, describe=lambda: backend._queued)
    assert backend.write(_cancel(10)) is True
