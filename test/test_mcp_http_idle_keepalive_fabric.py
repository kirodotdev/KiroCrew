"""The idle event streams of the loopback MCP front are all written by one wake.

The engine holds one stream per session and server, some 350 with 60 chats open, and every
line on one of them wakes it. It ends a stream only after 300 silent seconds (its fetch's
``bodyTimeout``), so a line each 240 s keeps them all, and one clock for all of them lets
gatewayd and the engine sleep in between. What is under way keeps its own, shorter
interval: a held call's stream.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import aiohttp.web
import pytest
from virtual_loop_helpers import VirtualLoop, run_in_virtual_time

from kiro_crew.mcp_gateway import http_front, http_front_events, http_front_stream, http_rule

#: KAS's fetch ends a body that has been silent for this long.
ENGINE_READ_LIMIT = 300.0
SERVER = "kirocrew-core"
NOTE = {"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}


class _Response:
    """aiohttp's ``StreamResponse``: what was written to it, and when."""

    opened: list[_Response] = []

    def __init__(self, headers: Any = None) -> None:
        self.written: list[tuple[float, bytes]] = []
        self.opened.append(self)

    async def prepare(self, request: Any) -> None:
        self.written.append((asyncio.get_running_loop().time(), b""))

    async def write(self, data: bytes) -> None:
        self.written.append((asyncio.get_running_loop().time(), data))

    def lines(self, data: bytes) -> list[float]:
        return [at for at, sent in self.written if sent == data]


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[_Response]:
    async def nothing_held(grant: Any, server: str) -> None:
        return None

    async def grant_of(request: Any) -> Any:
        return request.grant

    monkeypatch.setattr(_Response, "opened", [])
    monkeypatch.setattr(aiohttp.web, "StreamResponse", _Response)
    monkeypatch.setattr(http_front, "_authorized_or_held", grant_of)
    monkeypatch.setattr(http_rule, "held_back", nothing_held)
    return _Response.opened


def _session() -> SimpleNamespace:
    return SimpleNamespace(
        server=SERVER,
        session_id="s",
        events=http_front_events.EventQueue(),
        ended=asyncio.Event(),
        closed=False,
    )


def _get(session: Any) -> asyncio.Task[Any]:
    """*session*'s GET stream, as the engine opens it."""
    grant = SimpleNamespace(
        sessions={"s": session}, registers=frozenset(), rebuilding=frozenset(), own=frozenset()
    )
    request = SimpleNamespace(
        grant=grant, headers={"Mcp-Session-Id": "s"}, match_info={"server": SERVER}
    )
    return asyncio.ensure_future(http_front_stream._handle_get(request))


async def _close(*streams: tuple[Any, asyncio.Task[Any]]) -> None:
    for session, _task in streams:
        session.closed = True
        session.ended.set()
    await asyncio.gather(*(task for _session, task in streams))


def test_one_wake_writes_every_idle_stream(opened: list[_Response]) -> None:
    async def main(loop: VirtualLoop) -> list[float]:
        streams = []
        for _ in range(40):
            session = _session()
            streams.append((session, _get(session)))
            await asyncio.sleep(1.5)  # flake-ok: virtual time, each stream opens at its own
        loop.wakes.clear()
        await asyncio.sleep(1000 - loop.time())
        woken = list(loop.wakes)
        await _close(*streams)
        return woken

    assert run_in_virtual_time(main) == [240.0, 480.0, 720.0, 960.0, 1000.0]
    assert [stream.lines(b": keepalive\n\n") for stream in opened] == [
        [240.0, 480.0, 720.0, 960.0]
    ] * 40


def test_no_stream_is_silent_as_long_as_the_engine_waits(opened: list[_Response]) -> None:
    async def main(loop: VirtualLoop) -> None:
        streams = []
        for opens_at in (0.25, 1.0, 239.75, 240.0, 240.25, 400.0):
            await asyncio.sleep(opens_at - loop.time())
            session = _session()
            streams.append((session, _get(session)))
        await asyncio.sleep(500 - loop.time())
        for session, _task in streams[::2]:  # an event is no reason to skip the next line
            session.events.put_nowait(NOTE)
        await asyncio.sleep(2000 - loop.time())
        await _close(*streams)

    run_in_virtual_time(main)
    for stream in opened:
        instants = [at for at, _data in stream.written] + [2000.0]
        silent = max(later - earlier for earlier, later in zip(instants, instants[1:]))
        assert silent <= 240.0 < ENGINE_READ_LIMIT


def test_an_event_on_a_resting_stream_is_written_when_it_comes(opened: list[_Response]) -> None:
    async def main(loop: VirtualLoop) -> None:
        session = _session()
        stream = _get(session)
        await asyncio.sleep(3700.0 - loop.time())
        session.events.put_nowait(NOTE)
        await asyncio.sleep(3700.25 - loop.time())
        await _close((session, stream))

    run_in_virtual_time(main)
    (stream,) = opened
    assert [at for at, data in stream.written if data.startswith(b"event: message")] == [3700.0]


def test_a_held_call_keeps_its_own_interval(
    opened: list[_Response], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def main(loop: VirtualLoop) -> None:
        answer: asyncio.Future[Any] = loop.create_future()

        async def held(*_args: Any) -> Any:
            return await answer

        monkeypatch.setattr(http_front, "_answer", held)
        monkeypatch.setattr(http_front.http_front_handshakes, "is_out", lambda *_args: False)
        session = _session()
        grant = SimpleNamespace(sessions={"s": session}, own=frozenset(), arriving={})
        call = {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "wait"}}
        request = SimpleNamespace(headers={"Mcp-Session-Id": "s"})
        posted = asyncio.ensure_future(http_front._answer_call(request, grant, session, call))
        await asyncio.sleep(3600.0 - loop.time())
        answer.set_result({"jsonrpc": "2.0", "id": 7, "result": {}})
        await posted

    run_in_virtual_time(main)
    (stream,) = opened
    lines = stream.lines(b": keepalive\n\n")
    assert lines[:3] == [16.0, 31.0, 46.0]  # 1 s for a plain answer, then every 15 s
    assert {later - earlier for earlier, later in zip(lines, lines[1:])} == {15.0}
    assert lines[-1] > 3585.0
