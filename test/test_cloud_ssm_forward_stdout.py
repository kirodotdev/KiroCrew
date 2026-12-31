"""The port-forward stdout drain and its port-opened record (cloud/ssm_forward_stdout.py)."""

from __future__ import annotations

import socket
import threading

from kiro_crew.cloud import ssm
from kiro_crew.testing.wait import default_timeout, wait_until

try:  # prove.py also runs these tests on the base's code, which has no such module
    from kiro_crew.cloud import ssm_forward_stdout
except ImportError:
    ssm_forward_stdout = None  # type: ignore[assignment]

_PORT = 5599


class _Pipe:
    """A piped stdout whose ``read1`` hands back one queued chunk per call, then EOF."""

    def __init__(self, chunks: tuple[bytes, ...]) -> None:
        self._chunks = list(chunks)

    def read1(self, _size: int) -> bytes:
        return self._chunks.pop(0) if self._chunks else b""

    def close(self) -> None:
        pass


class _Proc:
    def __init__(self, chunks: tuple[bytes, ...]) -> None:
        self.stdout = _Pipe(chunks)


def _drained(*chunks: bytes) -> _Proc:
    """Run the drain over *chunks* for a forward of ``_PORT`` until it reaches EOF."""
    proc = _Proc(chunks)
    ssm_forward_stdout.start_stdout_drain(proc, _PORT)  # type: ignore[arg-type]
    wait_until(
        lambda: not proc.stdout_drain.is_alive(),  # type: ignore[attr-defined]
        describe=lambda: "the drain never reached EOF",
    )
    return proc


def _opened(proc: _Proc) -> bool:
    return ssm_forward_stdout.port_opened(proc).is_set()  # type: ignore[arg-type]


class TestPortOpenedReport:
    def test_the_report_for_the_port_sets_it(self):
        proc = _drained(
            b"\nStarting session with SessionId: s-1\n",
            b"Port 5599 opened for sessionId s-1.\nWaiting for connections...\n",
        )
        assert _opened(proc)

    def test_a_report_split_across_reads_sets_it(self):
        proc = _drained(b"Starting session with SessionId: s-1\nPort 55", b"99 opened for ", b"s")
        assert not _opened(proc)  # the line never ended
        proc = _drained(b"Port 55", b"99 opened for sessionId s-1.", b"\n")
        assert _opened(proc)

    def test_a_report_naming_another_port_leaves_it_unset(self):
        proc = _drained(b"Port 55990 opened for sessionId s-1.\n", b"Port 559 opened for x.\n")
        assert not _opened(proc)

    def test_the_report_only_counts_at_the_start_of_a_line(self):
        proc = _drained(b"closed: Port 5599 opened for sessionId s-1.\n")
        assert not _opened(proc)

    def test_it_stays_set_once_the_buffer_rolled_the_report_out(self):
        noise = b"Connection accepted for session [s-1]\n" * ssm_forward_stdout.MAX_FORWARD_STDOUT
        proc = _drained(b"Port 5599 opened for sessionId s-1.\n", noise)
        assert "opened for sessionId" not in proc.stdout_buf[0]  # type: ignore[attr-defined]
        assert _opened(proc)

    def test_a_report_after_an_overlong_unfinished_line_sets_it(self):
        long_line = b"x" * (ssm_forward_stdout.MAX_FORWARD_STDOUT * 2)
        proc = _drained(long_line, long_line, b"\nPort 5599 opened for sessionId s-1.\n")
        assert _opened(proc)

    def test_a_forward_without_a_drain_never_reports_it(self):
        assert not ssm_forward_stdout.port_opened(None).is_set()
        assert not ssm_forward_stdout.port_opened(object()).is_set()  # type: ignore[arg-type]


class TestWaitForLocalPortNeedsTheReport:
    def test_a_listener_counts_only_once_the_report_is_set(self, monkeypatch):
        monkeypatch.setattr(ssm, "_sleep", lambda *_a: None)  # its polls spend no time
        opened = threading.Event()
        with socket.create_server(("127.0.0.1", 0)) as listener:
            port = listener.getsockname()[1]
            assert ssm.wait_for_local_port(port, timeout=default_timeout(), opened=opened) is False
            opened.set()
            assert ssm.wait_for_local_port(port, timeout=default_timeout(), opened=opened) is True
