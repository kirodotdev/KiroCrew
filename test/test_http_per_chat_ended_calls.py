"""Calls and sessions of a per-chat copy that end while the server or another session works.

A cancel, a hard stop, a hang-up or a session's end takes exactly what it names: not an
older call under the same id, and not the start another session of the chat waits for.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from test_http_per_chat_calls import (  # noqa: F401
    _call,
    _cancel,
    _copy,
    _session,
    servers,
)

from kiro_crew.mcp_gateway import http_per_chat
from kiro_crew.testing.wait import async_wait_until, await_until

_INITIALIZED = "notifications/initialized"
_INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 0,
    "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {}},
}

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("runtime_fabric_on")]


async def _hang_up(call: "asyncio.Task[Any]") -> None:
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call


async def test_a_cancel_ends_the_call_now_under_its_id_not_the_one_left_before(
    servers,  # noqa: F811
):
    server = servers[0]
    session = _session(_copy(servers))
    left = _call(session, 7, "hold")
    await async_wait_until(lambda: len(server.calls()) == 1)
    await _hang_up(left)
    again = _call(session, 7, "hold")
    await async_wait_until(lambda: len(server.calls()) == 2)
    await session.send(_cancel(7))
    named = [c["params"]["requestId"] for c in server.calls("notifications/cancelled")]
    assert named == [server.calls()[1]["id"]]
    # A hard stop ends both.
    session.stub_session_token = "stub-chat"
    await http_per_chat.abort_session_calls("stub-chat", set())
    named = {c["params"]["requestId"] for c in server.calls("notifications/cancelled")}
    assert named == {c["id"] for c in server.calls()}
    server.release.set()
    await await_until(again, what="the second call")


async def test_a_hard_stop_leaves_the_start_another_session_waits_for(servers):  # noqa: F811
    server = servers[0]
    server.stub_uuid = "conn-1"  # type: ignore[attr-defined]
    server.may_open.clear()
    copy = _copy(servers)
    stopped, chat = _session(copy), _session(copy)
    stopped.stub_session_token = "stub-stopped"
    calls = [_call(stopped, 1, "navigate"), _call(chat, 1, "navigate")]
    await await_until(server.opening, what="the start")
    # The connection being opened is the stopped session's; its handshake serves both.
    stubs = {"conn-1", "conn-other"}
    await http_per_chat.abort_session_calls("stub-stopped", stubs)
    assert stubs == {"conn-other"}
    server.may_open.set()
    ended, kept = [await await_until(c, what="a call") for c in calls]
    assert "error" in ended and "result" in kept


async def test_a_copy_started_again_is_told_the_handshake_ended_on_the_first(servers):  # noqa: F811
    """A server refuses every call until it is told, and the engine says it only once."""
    first, second = servers
    copy = _copy(servers)
    session = _session(copy)
    # Nothing is on record, so the handshake itself starts the copy.
    assert "result" in await session.request(_INITIALIZE)
    assert copy.running
    await session.send({"jsonrpc": "2.0", "method": _INITIALIZED})
    assert len(first.calls(_INITIALIZED)) == 1
    first.close()
    assert "result" in await await_until(_call(session, 2, "navigate"), what="the next call")
    told = [m["method"] for m in second.sent]
    assert told[:2] == ["initialize", _INITIALIZED]
