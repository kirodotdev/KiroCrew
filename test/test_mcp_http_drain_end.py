"""A closed front session's draining task ends with the listener and raises nothing late.

``http_front._VirtualSession.close`` starts ``_read_to_eof`` to drop what the daemon
still sends, so a close with unread bytes never resets its connection. That task
ends at ``stop()``: a task left pending when its loop closed would raise
``RuntimeError('Event loop is closed')`` from its ``finally`` as an unraisable error.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from test_mcp_http_close_reaches_serve import _Daemon, _opened

from kiro_crew.mcp_gateway import http_front


@pytest.mark.asyncio
async def test_stop_ends_the_draining_task_of_a_closed_session() -> None:
    daemon = _Daemon(keep_open=True)  # the daemon's end stays open: the drain has no EOF
    session = await _opened(daemon)
    session.close()
    draining = session.tasks[-1]
    assert not draining.done()
    await http_front.stop()
    assert draining.done()
    assert draining.cancelled()


@pytest.mark.asyncio
@pytest.mark.parametrize("keep_open", [False, True])
async def test_stop_closes_the_writer_of_a_drain_that_never_ran(keep_open: bool) -> None:
    session = await _opened(_Daemon(keep_open=keep_open))
    writer = session.writer
    assert writer is not None
    session.close()
    await http_front.stop()  # the drain is cancelled before its first step
    assert writer.transport.is_closing()


class _ClosedLoopWriter:
    def close(self) -> None:
        raise RuntimeError("Event loop is closed")


@pytest.mark.asyncio
async def test_a_drain_that_meets_a_closed_loop_raises_nothing() -> None:
    reader = asyncio.StreamReader()
    reader.feed_eof()
    pump: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
    pump.set_result(None)
    await http_front._read_to_eof(reader, _ClosedLoopWriter(), pump)  # type: ignore[arg-type]
