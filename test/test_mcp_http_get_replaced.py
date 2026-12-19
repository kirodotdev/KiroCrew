"""A GET stream a newer one replaced takes no further event of its session.

An engine that reconnects opens a new GET for the same MCP session while the old
one's handler, whose client is gone, still waits (aiohttp does not cancel it). Both
waited on the session's one event queue, so the old handler could take the next
event: a server request it then failed to write was refused, a notification was lost.
The newer stream retires the older one, and an event the older one already took
goes back to the head of the queue for the newer one (``http_front._handle_get``).
"""

from __future__ import annotations

import asyncio
import json
import os
from types import SimpleNamespace
from typing import Any

import aiohttp
import pytest
import pytest_asyncio
from mcp_http_front_helpers import release, start_front

from kiro_crew.mcp_gateway import http_front
from kiro_crew.testing.wait import async_wait_until, finished

TOKEN = "e" * 64
_NEVER = 3600.0
_ELICIT = {"jsonrpc": "2.0", "id": "srv-1", "method": "elicitation/create", "params": {}}
_NOTE = {"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}

pytestmark = pytest.mark.xdist_group("mcp_gateway")


class _Daemon:
    """The stub handler: on :attr:`send`, a server request then a notification."""

    def __init__(self) -> None:
        self.send = asyncio.Event()
        self.got: list[dict[str, Any]] = []

    async def serve(self, reader, writer, identity) -> None:
        json.loads(await reader.readline())
        writer.write(b'{"type":"registered"}\n')
        json.loads(await reader.readline())
        writer.write(b'{"type":"ready"}\n')
        await writer.drain()

        async def ask() -> None:
            await self.send.wait()
            writer.write(json.dumps(_ELICIT).encode() + b"\n" + json.dumps(_NOTE).encode() + b"\n")
            await writer.drain()

        asker = asyncio.ensure_future(ask())
        try:
            while line := await reader.readline():
                msg = json.loads(line)
                self.got.append(msg)
                if "id" in msg and "method" in msg:
                    reply = {"jsonrpc": "2.0", "id": msg["id"], "result": {}}
                    writer.write(json.dumps(reply).encode() + b"\n")
                    await writer.drain()
        finally:
            asker.cancel()


@pytest_asyncio.fixture
async def daemon(monkeypatch):
    monkeypatch.setattr(
        http_front,
        "_register_for",
        lambda name, argv, pid, tok: {"type": "register", "server_name": name},
    )
    monkeypatch.setattr(http_front, "_SSE_KEEPALIVE_SECS", _NEVER)  # flake-ok: never waited out
    d = _Daemon()
    port = await start_front(d.serve)
    frame = {
        "type": "http_grant",
        "token": TOKEN,
        "pid": os.getpid(),
        "pid_start_id": None,
        "stub_session_token": "stub-token-replaced",
        "caller": {"session_key": "dashboard:chat-replaced", "session_type": "dashboard"},
        "servers": {"kirocrew-core": []},
    }
    assert http_front.apply_grant(frame, os.getpid(), os.getpid())["type"] == "http-granted"
    d.url = f"http://127.0.0.1:{port}/mcp/kirocrew-core"  # type: ignore[attr-defined]
    try:
        yield d
    finally:
        await http_front.stop()
        release()


async def _open(d: _Daemon) -> dict[str, str]:
    auth = {"Authorization": f"Bearer {TOKEN}"}
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    async with aiohttp.ClientSession() as http:
        async with http.post(d.url, json=init, headers=auth) as resp:  # type: ignore[attr-defined]
            return {**auth, "Mcp-Session-Id": resp.headers["Mcp-Session-Id"]}


async def _gone_get(d: _Daemon, headers: dict[str, str]) -> None:
    """Attach a GET stream, then drop its client; its handler keeps waiting."""
    server = http_front._STATE["runner"].server
    async with aiohttp.ClientSession() as gone:
        resp = await gone.get(d.url, headers=headers)  # type: ignore[attr-defined]
        assert resp.status == 200
        resp.close()
    await async_wait_until(
        lambda: server.connections and all(h.transport is None for h in server.connections)
    )


async def _events(resp: aiohttp.ClientResponse, count: int) -> list[dict[str, Any]]:
    got: list[dict[str, Any]] = []
    while len(got) < count:
        line = await resp.content.readline()
        if line.startswith(b"data: "):
            got.append(json.loads(line[len(b"data: ") :]))
    return got


@pytest.mark.asyncio
@pytest.mark.parametrize("stale", [1, 2])
async def test_the_newer_get_gets_every_event_and_the_server_no_refusal(daemon, stale):
    headers = await _open(daemon)
    await async_wait_until(lambda: not http_front._STATE["runner"].server.connections)
    for _ in range(stale):  # one stale stream, or two in a row before the live one
        await _gone_get(daemon, headers)
    async with aiohttp.ClientSession() as http:
        async with http.get(daemon.url, headers=headers) as resp:  # type: ignore[attr-defined]
            assert resp.status == 200
            daemon.send.set()
            got = await finished(_events(resp, 2), "both events on the newer stream")
    assert got == [_ELICIT, _NOTE]
    assert not [m for m in daemon.got if m.get("id") == "srv-1"]  # no refusal answered


# -- the hand-over at the queue, on a stand-in session --------------------------
class _Refilled(asyncio.Queue):
    """A queue whose next take is followed at once by one more event (*refill*)."""

    def __init__(self, maxsize: int) -> None:
        super().__init__(maxsize=maxsize)
        self.refill: list[dict[str, Any]] = []

    def get_nowait(self) -> Any:
        msg = super().get_nowait()
        if self.refill:
            self.put_nowait(self.refill.pop())
        return msg


def _session(maxsize: int = 8) -> Any:
    refused: list[dict[str, Any]] = []
    return SimpleNamespace(
        events=_Refilled(maxsize),
        ended=asyncio.Event(),
        closed=False,
        refused=refused,
        _refuse_dropped=lambda msg, why: refused.append(msg),
    )


@pytest.mark.asyncio
async def test_a_stream_retired_before_its_wait_takes_nothing() -> None:
    session, retired = _session(), asyncio.Event()
    retired.set()
    session.events.put_nowait(_ELICIT)
    assert await finished(http_front._next_event(session, retired), "the wait") is None
    assert session.events.get_nowait() == _ELICIT and session.refused == []


@pytest.mark.asyncio
async def test_an_event_taken_as_the_stream_is_retired_goes_back_first() -> None:
    session, retired = _session(), asyncio.Event()
    waiting = asyncio.ensure_future(http_front._next_event(session, retired))
    await async_wait_until(lambda: session.events._getters)  # the wait has begun
    session.events.put_nowait(_ELICIT)  # wakes the waiting get: the event is taken
    retired.set()  # in the same tick, a newer stream attached
    session.events.put_nowait(_NOTE)
    assert await finished(waiting, "the retired wait") is None
    assert [session.events.get_nowait(), session.events.get_nowait()] == [_ELICIT, _NOTE]
    assert session.refused == []


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["closed", "full"])
async def test_an_event_no_stream_can_take_back_is_refused(why) -> None:
    session, retired = _session(maxsize=1), asyncio.Event()
    waiting = asyncio.ensure_future(http_front._next_event(session, retired))
    await async_wait_until(lambda: session.events._getters)
    if why == "full":
        session.events.refill.append(_NOTE)  # full again the moment it is taken
    session.events.put_nowait(_ELICIT)
    retired.set()
    session.closed = why == "closed"
    assert await finished(waiting, "the retired wait") is None
    assert session.refused == [_ELICIT]


@pytest.mark.asyncio
async def test_a_single_stream_still_gets_its_event() -> None:
    session, retired = _session(), asyncio.Event()
    session.events.put_nowait(_NOTE)
    assert await finished(http_front._next_event(session, retired), "the wait") == _NOTE


# -- a put-back while the pump evicts ---------------------------------------------
class _HeldWriter:
    """The pump's writer: records each line; the first drain waits for :attr:`go`."""

    def __init__(self) -> None:
        self.lines: list[dict[str, Any]] = []
        self.draining = asyncio.Event()
        self.go = asyncio.Event()

    def write(self, data: bytes) -> None:
        self.lines.append(json.loads(data))

    async def drain(self) -> None:
        self.draining.set()
        await self.go.wait()

    def close(self) -> None:
        pass

    def write_eof(self) -> None:
        pass


def _ask(n: int) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": f"srv-{n}", "method": "elicitation/create", "params": {}}


@pytest.mark.asyncio
async def test_a_put_back_during_an_eviction_does_not_close_the_session() -> None:
    grant: Any = SimpleNamespace(sessions={})
    session = http_front._VirtualSession(grant, "kirocrew-core")
    session.events = asyncio.Queue(maxsize=1)
    writer, reader = _HeldWriter(), asyncio.StreamReader()
    session.writer = writer  # type: ignore[assignment]
    session.events.put_nowait(_ask(0))  # full
    pump = asyncio.ensure_future(session._pump(reader))
    try:
        reader.feed_data(json.dumps(_ask(2)).encode() + b"\n")
        await finished(writer.draining.wait(), "the pump waiting on its refusal's drain")
        assert [m["id"] for m in writer.lines] == ["srv-0"] and session.events.empty()
        # In that window a stale GET takes an event and is retired: it puts it back.
        retired = asyncio.Event()
        stale = asyncio.ensure_future(http_front._next_event(session, retired))
        await async_wait_until(lambda: session.events._getters)  # the wait has begun
        session.events.put_nowait(_ask(1))
        retired.set()
        assert await finished(stale, "the retired wait") is None
        assert session.events.full()  # the put-back filled the room the pump freed
        writer.go.set()
        await async_wait_until(lambda: pump.done() or len(writer.lines) == 2)
        await async_wait_until(lambda: pump.done() or session.events.qsize() == 1)
        assert not pump.done(), pump.exception()  # a QueueFull would end the pump
        assert not session.closed
        assert session.events.get_nowait() == _ask(2)
        assert [m["id"] for m in writer.lines] == ["srv-0", "srv-1"]
        assert all(m["error"]["code"] == -32603 for m in writer.lines)
    finally:
        pump.cancel()
        await asyncio.gather(pump, return_exceptions=True)
