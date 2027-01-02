"""Nothing opens a session the organization's sandbox rule holds back, whatever asked for it.

A session's open asks the daemon for its backend, and starts one when none runs. A POST
passed the rule's gate (``http_rule.held_back``) before it; an event stream reconnecting
after a gatewayd restart and a session opened ahead of any request pass it too, because
``_VirtualSession.open`` asks it itself.
"""

from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace
from typing import Any

import aiohttp
import pytest
from mcp_http_front_helpers import needs_listener_handoff
from test_mcp_http_front_rejoin import (
    TOKEN,
    _frame,
    _front,
    _headers,
    _mine,
    _post,
    daemon,
)

from kiro_crew.mcp_gateway import http_front, http_rule
from kiro_crew.testing.wait import async_wait_until, finished

__all__ = ["daemon"]

_HELD = [http_rule.STOPPED, http_rule.HAND_BACK]


def _name(rule: str) -> None:
    frame = {"stub_session_token": f"stub-{TOKEN[:4]}", "rule": rule}
    assert http_rule.apply_rule(frame, os.getpid(), os.getpid())["grants"] == 1


async def _stream_status(port: int) -> int:
    async with aiohttp.ClientSession() as http:
        url = f"http://127.0.0.1:{port}/mcp/fetch"
        async with http.get(url, headers=_headers()) as resp:
            return resp.status


@needs_listener_handoff
@pytest.mark.asyncio
@pytest.mark.parametrize("rule", _HELD)
async def test_an_event_stream_after_a_restart_rebuilds_nothing_the_rule_refuses(daemon, rule):
    port = await _front(daemon, dict(_frame(), rule=rule))
    try:
        assert await _stream_status(port) == 405  # "no stream here": the engine keeps its session
        assert _mine(daemon) == []
        assert not http_front._GRANTS[http_front.token_digest(TOKEN)].sessions
    finally:
        await http_front.stop()


@needs_listener_handoff
@pytest.mark.asyncio
async def test_an_event_stream_waits_for_the_verdict_then_rebuilds(daemon):
    frame = _frame()
    del frame["rule"]
    port = await _front(daemon, frame)
    try:
        async with aiohttp.ClientSession() as http:
            url = f"http://127.0.0.1:{port}/mcp/fetch"
            stream = asyncio.ensure_future(http.get(url, headers=_headers()))
            grant = http_front._GRANTS[http_front.token_digest(TOKEN)]
            await async_wait_until(lambda: grant.rule_known._waiters or stream.done())
            assert not stream.done(), "the stream opened before the verdict"
            assert _mine(daemon) == []
            _name(http_rule.NOT_IN_FORCE)
            async with await finished(stream, "the stream") as resp:
                assert resp.status == 200
        assert len(_mine(daemon)) == 1
    finally:
        await http_front.stop()


@needs_listener_handoff
@pytest.mark.asyncio
async def test_a_kept_session_gets_no_new_stream_once_the_rule_refuses_it(daemon):
    port = await _front(daemon, _frame())
    try:
        assert (await _post(port, _headers()))[0] == 200
        _name(http_rule.HAND_BACK)
        assert await _stream_status(port) == 405
        assert len(_mine(daemon)) == 1
    finally:
        await http_front.stop()


async def _ahead(monkeypatch: Any, daemon: Any, rule: str) -> Any:
    """A first grant of a person's server whose backend is up, and what opened ahead."""
    monkeypatch.setitem(http_front._STATE, "port", 1)
    monkeypatch.setitem(http_front._STATE, "serve", daemon.serve)
    monkeypatch.setitem(http_front._STATE, "backend_up", lambda register: True)
    monkeypatch.setattr(http_front, "_kept_per_chat", lambda register: False)
    frame = _frame(regrant=False)
    del frame["rule"]  # a first grant carries none: the engine names it later
    assert http_front.apply_grant(frame, os.getpid(), os.getpid())["served"] == ["fetch"]
    ahead = http_front._GRANTS[http_front.token_digest(TOKEN)].ahead["fetch"]
    await asyncio.sleep(0)
    assert _mine(daemon) == []  # no verdict yet
    _name(rule)
    return await finished(ahead, "the session opened ahead")


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", _HELD)
async def test_an_open_ahead_asks_for_no_backend_the_rule_refuses(monkeypatch, daemon, rule):
    assert await _ahead(monkeypatch, daemon, rule) is None
    assert _mine(daemon) == []


@pytest.mark.asyncio
async def test_an_open_ahead_opens_once_no_rule_is_in_force(monkeypatch, daemon):
    session = await _ahead(monkeypatch, daemon, http_rule.NOT_IN_FORCE)
    assert session is not None and len(_mine(daemon)) == 1
    session.close()
    await finished(session.serve_task, "its serve")


def _calls(daemon: Any) -> list[str]:
    return [m["method"] for c in daemon.conns for m in c["msgs"] if m["method"] == "tools/call"]


@needs_listener_handoff
@pytest.mark.asyncio
@pytest.mark.parametrize("rule", _HELD)
async def test_a_call_waiting_to_be_written_is_not_sent_once_the_rule_refuses_it(daemon, rule):
    port = await _front(daemon, _frame())
    try:
        assert (await _post(port, _headers()))[0] == 200
        ((session,),) = [g.sessions.values() for g in http_front._GRANTS.values() if g.rejoined]
        async with session.write_lock:
            call = asyncio.ensure_future(_post(port, _headers(), msg_id=8))
            await async_wait_until(lambda: session.write_lock._waiters or call.done())
            _name(rule)
        status, body, _sid = await finished(call, "the waiting call")
        assert status == 200 and "is not started" in body["error"]["message"]
        assert len(_calls(daemon)) == 1  # the first one alone
    finally:
        await http_front.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("refused", ["asker", "opener"])
async def test_a_call_on_a_shared_copy_waits_under_its_own_sessions_rule(refused):
    """The copy's connection is of the grant that opened it, each call of its session's."""
    grants = {
        name: SimpleNamespace(
            rule=http_rule.HAND_BACK if name == refused else http_rule.NOT_IN_FORCE,
            own=frozenset(),
            caller=SimpleNamespace(session_key="dashboard:chat-a"),
            sessions={},
            opening=set(),
        )
        for name in ("asker", "opener")
    }
    written: list[bytes] = []

    async def drain() -> None:
        session.waiters['"c"'].set_result({"id": "c", "result": {}})

    session = http_front._VirtualSession(grants["opener"], "browser", object())
    session.writer = SimpleNamespace(write=written.append, drain=drain)  # type: ignore[assignment]
    call = {"jsonrpc": "2.0", "id": "c", "method": "tools/call"}
    reply = await session.request(call, grants["asker"])
    assert ("error" in reply, len(written)) == ((True, 0) if refused == "asker" else (False, 1))


@pytest.mark.asyncio
async def test_a_backend_is_not_asked_for_once_the_rule_refuses_it(monkeypatch, daemon):
    """The verdict changes while the open waits for room, after the gate let it through."""
    real = http_front.pair_when_room

    async def room(*args: Any) -> Any:
        _name(http_rule.HAND_BACK)
        return await real(*args)

    monkeypatch.setattr(http_front, "pair_when_room", room)
    assert await _ahead(monkeypatch, daemon, http_rule.NOT_IN_FORCE) is None
