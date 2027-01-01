"""A GET stream a newer one replaced takes no further event of its session.

An engine that reconnects opens a new GET for the same MCP session while the old
one's handler, whose client is gone, still waits (aiohttp does not cancel it). With
both on the session's one event queue, the old handler can take the next event: a
server request it then fails to write is refused, a notification is lost.
A newer GET cancels the older stream's pending queue wait, so the older one takes
nothing more; an event it had taken and not written yet it gives back (``_handle_get``).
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
from mcp_http_front_helpers import grant_frame, registers_name_only, release, start_front

from kiro_crew.mcp_gateway import http_front, http_front_events, http_front_stream
from kiro_crew.testing.wait import async_wait_until, finished

TOKEN = "e" * 64
_NEVER = 1e9  # past any uptime: a keepalive comes at its multiples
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
    registers_name_only(monkeypatch)
    monkeypatch.setattr(
        http_front_stream, "_IDLE_KEEPALIVE_SECS", _NEVER
    )  # flake-ok: never waited out
    d = _Daemon()
    port = await start_front(d.serve)
    frame = grant_frame(
        TOKEN,
        "stub-token-replaced",
        caller={"session_key": "dashboard:chat-replaced", "session_type": "dashboard"},
    )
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
        assert line, f"the stream ended after {got}"  # EOF: fail now, never spin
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
    assert got == [dict(_ELICIT, id=got[0]["id"]), _NOTE]
    assert got[0]["id"].endswith('-"srv-1"')
    assert not [m for m in daemon.got if m.get("id") == "srv-1"]  # no refusal answered


@pytest.mark.asyncio
async def test_of_three_live_gets_the_newest_gets_every_event_and_the_others_end(daemon):
    headers = await _open(daemon)
    async with aiohttp.ClientSession() as http:
        first = await http.get(daemon.url, headers=headers)  # type: ignore[attr-defined]
        second = await http.get(daemon.url, headers=headers)  # type: ignore[attr-defined]
        async with http.get(daemon.url, headers=headers) as resp:  # type: ignore[attr-defined]
            daemon.send.set()
            got = await finished(_events(resp, 2), "both events on the newest stream")
            for old in (first, second):  # each ended, with nothing written on it
                assert await finished(old.content.read(), "an older stream's end") == b""
                old.close()
    assert got == [dict(_ELICIT, id=got[0]["id"]), _NOTE]
    assert got[0]["id"].endswith('-"srv-1"')
    assert not [m for m in daemon.got if m.get("id") == "srv-1"]  # no refusal answered


@pytest.mark.asyncio
async def test_an_event_the_older_get_took_goes_to_the_newer_one(daemon, monkeypatch):
    """The older GET holds the server's question, on its way to the socket, when the newer
    one takes over: written on the old socket, which still accepts it, it is never read and
    the tool call waits for an answer nobody was asked for."""
    from kiro_crew.mcp_gateway import http_rule

    headers = await _open(daemon)
    judge, took, go_on = http_rule.held_back, asyncio.Event(), asyncio.Event()

    async def held_back(grant, server):
        if daemon.send.is_set() and not took.is_set():  # the older stream's first event
            took.set()
            await go_on.wait()
        return await judge(grant, server)

    async with aiohttp.ClientSession() as http:
        old = await http.get(daemon.url, headers=headers)  # type: ignore[attr-defined]
        monkeypatch.setattr(http_rule, "held_back", held_back)
        daemon.send.set()
        await finished(took.wait(), "the older stream's take")
        async with http.get(daemon.url, headers=headers) as resp:  # type: ignore[attr-defined]
            go_on.set()
            got = await finished(_events(resp, 2), "both events on the newer stream")
            assert await finished(old.content.read(), "the older stream's end") == b""
            old.close()
    assert sorted(m["method"] for m in got) == sorted([_ELICIT["method"], _NOTE["method"]])
    assert not [m for m in daemon.got if m.get("id") == "srv-1"]  # no refusal answered


# -- the retire at the queue, on a stand-in session -----------------------------
def _session() -> Any:
    refused: list[dict[str, Any]] = []
    return SimpleNamespace(
        events=http_front_events.EventQueue(),
        ended=asyncio.Event(),
        closed=False,
        refused=refused,
        _refuse_dropped=lambda msg, why: refused.append(msg),
    )


def _retire(session: Any) -> None:
    """What a newer GET does to the older stream when it attaches (``_handle_get``)."""
    if session.getter is not None:
        session.getter.cancel()


def _note(n: int) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "method": "notifications/progress", "params": {"n": n}}


async def _stale_waiting(session: Any) -> "asyncio.Future[Any]":
    stale = asyncio.ensure_future(http_front._next_event(session))
    await async_wait_until(lambda: session.events._getters)  # its wait has begun
    return stale


@pytest.mark.asyncio
@pytest.mark.parametrize("puts_first", [False, True])
async def test_a_retire_and_two_events_in_one_tick_reach_the_newer_stream_in_order(puts_first):
    session = _session()
    stale = await _stale_waiting(session)
    if not puts_first:
        _retire(session)
    session.events.put_nowait(_note(1))  # the older wait is woken for this one
    session.events.put_nowait(_note(2))
    if puts_first:
        _retire(session)  # same tick: the older task has not run its dequeue
    assert await finished(stale, "the retired wait") is None
    live = [await finished(http_front._next_event(session), "a live read") for _ in (1, 2)]
    assert live == [_note(1), _note(2)] and session.refused == []
    session.events.put_nowait(_note(3))  # a later tick: only the live stream reads
    assert await finished(http_front._next_event(session), "a later read") == _note(3)


@pytest.mark.asyncio
async def test_an_event_taken_before_the_retire_stays_with_the_older_stream_once() -> None:
    session = _session()
    stale = await _stale_waiting(session)
    session.events.put_nowait(_note(1))
    await async_wait_until(lambda: stale.done())  # dequeued: no wait is pending now
    assert session.getter is None  # the finished get, and its frame, are not kept
    _retire(session)  # no pending get: nothing to cancel
    assert stale.result() == _note(1)  # ``_handle_get`` gives it back when a newer GET took over
    session.events.put_nowait(_note(2))
    assert await finished(http_front._next_event(session), "the live read") == _note(2)
    assert session.events.empty() and session.refused == []


@pytest.mark.asyncio
async def test_a_single_stream_still_gets_its_event() -> None:
    session = _session()
    session.events.put_nowait(_note(1))
    assert await finished(http_front._next_event(session), "the wait") == _note(1)


@pytest.mark.asyncio
async def test_a_get_that_cannot_start_leaves_the_live_stream_attached(daemon, monkeypatch):
    headers = await _open(daemon)
    async with aiohttp.ClientSession() as http:
        async with http.get(daemon.url, headers=headers) as live:  # type: ignore[attr-defined]
            assert live.status == 200
            real = aiohttp.web.StreamResponse.prepare

            async def gone(self, request):
                raise ConnectionResetError("the client went away")

            monkeypatch.setattr(aiohttp.web.StreamResponse, "prepare", gone)
            async with aiohttp.ClientSession() as other:
                with pytest.raises(aiohttp.ClientError):  # its handler raised in prepare
                    await other.get(daemon.url, headers=headers)  # type: ignore[attr-defined]
            monkeypatch.setattr(aiohttp.web.StreamResponse, "prepare", real)
            daemon.send.set()
            got = await finished(_events(live, 2), "both events on the live stream")
    assert got == [dict(_ELICIT, id=got[0]["id"]), _NOTE]
    assert got[0]["id"].endswith('-"srv-1"')
    assert not [m for m in daemon.got if m.get("id") == "srv-1"]  # no refusal answered


@pytest.mark.asyncio
async def test_a_head_request_is_refused(daemon):
    headers = await _open(daemon)
    async with aiohttp.ClientSession() as http:
        async with http.head(daemon.url, headers=headers) as resp:  # type: ignore[attr-defined]
            assert resp.status == 405


@pytest.mark.asyncio
async def test_a_finished_wait_leaves_no_get_on_the_session() -> None:
    session = _session()
    session.events.put_nowait(_note(1))
    assert await finished(http_front._next_event(session), "the wait") == _note(1)
    assert session.getter is None
    stale = await _stale_waiting(session)  # a later wait is still the one a newer GET ends
    older = session.getter
    _retire(session)
    assert await finished(stale, "the retired wait") is None and older.cancelled()
    assert session.getter is None
