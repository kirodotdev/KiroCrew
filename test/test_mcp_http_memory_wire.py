"""The in-memory wire's own model, pinned so ``test_mcp_http_close_reaches_serve`` can trust it."""

from __future__ import annotations

import asyncio
from test import mcp_http_memory_wire as wire
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.testing.wait import async_wait_until


async def _pair(monkeypatch: pytest.MonkeyPatch, **kw: Any) -> tuple[Any, Any, Any, Any]:
    front = SimpleNamespace(socket=None, asyncio=None)
    wire.install(monkeypatch, front, **kw)
    mine, theirs = front.socket.socketpair()
    reader_a, writer_a = await front.asyncio.open_connection(sock=mine, limit=100)
    reader_b, writer_b = await front.asyncio.open_connection(sock=theirs, limit=100)
    return reader_a, writer_a, reader_b, writer_b


@pytest.mark.asyncio
async def test_a_reader_that_stops_holds_the_writers_buffer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, writer, reader, _ = await _pair(monkeypatch)
    writer.write(b"x" * 200_000)
    parked = asyncio.ensure_future(writer.drain())
    await async_wait_until(lambda: reader._paused)  # the peer's reader stopped at twice its limit
    assert not parked.done()
    assert 0 < writer.transport.get_write_buffer_size() < 200_000
    await reader.readexactly(100)  # reading again lets the flow go on
    await reader.readexactly(10_000)
    assert writer.transport.get_write_buffer_size() < 200_000 - 10_000
    parked.cancel()


@pytest.mark.asyncio
async def test_a_close_flushes_then_ends_with_eof(monkeypatch: pytest.MonkeyPatch) -> None:
    _, writer, reader, _ = await _pair(monkeypatch)
    writer.write(b"abc\n")
    writer.close()
    assert await reader.read() == b"abc\n"
    assert writer.transport.is_closing()


@pytest.mark.asyncio
@pytest.mark.parametrize("rst", [False, True])
async def test_a_close_with_unread_bytes_drops_what_it_wrote_only_when_it_resets(
    monkeypatch: pytest.MonkeyPatch, rst: bool
) -> None:
    reader_a, writer_a, reader_b, writer_b = await _pair(monkeypatch, rst_drops_unread=rst)
    reader_b._transport.pause_reading()  # the peer reads nothing
    writer_a.write(b"refusal\n")
    writer_b.write(b"unread by a\n")
    reader_a._transport.pause_reading()  # a reads nothing either
    await asyncio.sleep(0)
    writer_a.close()
    reader_b._transport.resume_reading()
    got = await reader_b.read()
    assert (got == b"") == rst  # a reset takes the refusal with it, an orderly close keeps it


@pytest.mark.asyncio
async def test_a_write_after_write_eof_raises_as_the_stdlibs_transports_do(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, writer, _, _ = await _pair(monkeypatch)
    writer.write_eof()
    with pytest.raises(RuntimeError, match="after write_eof"):
        writer.write(b"x")


@pytest.mark.asyncio
async def test_an_abort_resets_the_peer(monkeypatch: pytest.MonkeyPatch) -> None:
    _, writer, reader, _ = await _pair(monkeypatch)
    writer.transport.abort()
    with pytest.raises(ConnectionResetError):
        await reader.readline()
