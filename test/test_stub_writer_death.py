"""Regression test for stub run_bridge stdout writer-thread death.

If the dedicated stdout writer thread dies (write raised), producers must get
an error instead of blocking forever on a full queue while the bridge hangs
waiting on output that will never be flushed. A pump that ends with frames
still queued for kiro-cli, or with its writer dead, says so in one INFO line;
a clean end says nothing.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import threading
from unittest.mock import MagicMock

import pytest

from kiro_crew.mcp_gateway import stub
from kiro_crew.testing.wait import finished


class _RaisingBuffer:
    """A sys.stdout.buffer replacement whose write always fails."""

    def write(self, data: bytes) -> int:  # noqa: D401
        raise OSError("simulated broken stdout")

    def flush(self) -> None:
        pass


class _FakeStdout:
    buffer = _RaisingBuffer()


_PUMP_ENDED = "stub stdout pump ended:"


def _pump_lines(caplog) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.levelno == logging.INFO and r.getMessage().startswith(_PUMP_ENDED)
    ]


@pytest.mark.asyncio
async def test_bridge_terminates_when_writer_thread_dies(monkeypatch, caplog) -> None:
    """A dead writer thread must tear down the bridge, not hang it."""
    caplog.set_level(logging.INFO, logger=stub.logger.name)
    monkeypatch.setattr(sys, "stdout", _FakeStdout())

    # Socket-side reader feeds output lines to the stdout pump.
    reader = asyncio.StreamReader()
    for _ in range(400):  # more than the queue's maxsize (256)
        reader.feed_data(b"line\n")

    # stdin reader is never fed and stop_event never set, so the stdout pump is
    # the branch that must complete on writer death.
    stdin = asyncio.StreamReader()
    stop_event = asyncio.Event()
    writer = MagicMock()

    # Falls back to the real writer-thread path (stdout_writer=None).
    await finished(
        stub.run_bridge(
            reader,
            writer,
            stop_event,
            stdin=stdin,
            stdout_writer=None,
            session=stub.StubSession(),
        ),
        "the bridge tearing down after the writer thread died",
    )
    [line] = _pump_lines(caplog)
    assert line.endswith(" writer_failed=True")


@pytest.mark.asyncio
async def test_bridge_terminates_when_writer_dies_and_upstream_silent(
    monkeypatch,
) -> None:
    """Writer dies after one line, then upstream goes quiet — bridge must still
    tear down.

    The producer-side check only fires while _emit is processing a NEW line, so
    if the writer thread dies and no further upstream line arrives, stdout_pump
    would park in reader.readuntil() forever. The loop-level writer-failure
    event must wake a dedicated bridge task and complete the bridge anyway.
    """
    monkeypatch.setattr(sys, "stdout", _FakeStdout())

    # Exactly one line: it is enqueued successfully, the writer thread then
    # fails writing it, and NOTHING more is fed (no EOF) so the read side
    # blocks. Only the loop-level failure signal can end the bridge here.
    reader = asyncio.StreamReader()
    reader.feed_data(b"only-line\n")

    stdin = asyncio.StreamReader()  # never fed
    stop_event = asyncio.Event()  # never set
    writer = MagicMock()

    await finished(
        stub.run_bridge(
            reader,
            writer,
            stop_event,
            stdin=stdin,
            stdout_writer=None,
            session=stub.StubSession(),
        ),
        "the bridge tearing down on the loop-level writer failure",
    )


class _BlockingBuffer:
    """A sys.stdout.buffer replacement whose write waits for ``release``."""

    def __init__(self) -> None:
        self.release = threading.Event()

    def write(self, data: bytes) -> int:
        self.release.wait(timeout=10.0)
        return len(data)

    def flush(self) -> None:
        pass


class _BlockingStdout:
    def __init__(self) -> None:
        self.buffer = _BlockingBuffer()


@pytest.mark.asyncio
@pytest.mark.parametrize("lines", [3, 0], ids=["frames-queued", "clean"])
async def test_a_pump_ending_with_frames_queued_says_so(monkeypatch, caplog, lines) -> None:
    """The writer holds the first frame, so at least two of three stay queued
    when the socket ends; with none sent, the end is clean and writes nothing."""
    caplog.set_level(logging.INFO, logger=stub.logger.name)
    stdout = _BlockingStdout()
    monkeypatch.setattr(sys, "stdout", stdout)
    reader = asyncio.StreamReader()
    for _ in range(lines):
        reader.feed_data(b"line\n")
    reader.feed_eof()
    try:
        await finished(
            stub.run_bridge(
                reader,
                MagicMock(),
                asyncio.Event(),
                stdin=asyncio.StreamReader(),
                stdout_writer=None,
                session=stub.StubSession(),
            ),
            "the bridge ending at socket EOF",
        )
    finally:
        stdout.buffer.release.set()  # the writer drains and stops on the pump's sentinel
    if lines:
        [line] = _pump_lines(caplog)
        assert line.startswith(f"{_PUMP_ENDED} queued_frames=")
        assert int(line.split("queued_frames=")[1].split()[0]) >= lines - 1
        assert line.endswith(" writer_failed=False")
    else:
        assert _pump_lines(caplog) == []
