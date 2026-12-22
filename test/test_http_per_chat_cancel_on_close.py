"""A per-chat session that closes cancels its calls in flight, as a shared one's close does.

A shared or private session's close ends its own daemon connection, whose teardown
cancels its calls. A chat's per-chat copy is one connection that every grant of the
chat holds (the chat and a sub-agent on its process), so one grant's revoke closes
that grant's sessions while the copy runs on: each call such a session has in flight
is cancelled under the copy's own id (``PerChatCopy.session_closed``), then a ping is
sent behind the cancels, and the calls stay ``orphaned`` until the server answers it. A
copy that closes ends its connection, which cancels its calls the same way, so it is
sent nothing.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from kiro_crew.mcp_gateway import http_per_chat
from kiro_crew.testing.wait import async_wait_until, await_until, finished

_KEY = "copy-k"


class _Virtual:
    """The copy's daemon connection, answering a cancel as ``http_front._VirtualSession`` does.

    A ``tools/call`` waits until cancelled or the connection closes.
    """

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.closed = False
        self.events: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.waiters: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self.at_server = asyncio.Event()

    async def open(self, serve: Any) -> None:
        return None

    async def request(self, msg: dict[str, Any]) -> dict[str, Any]:
        if self.closed:
            raise ConnectionError("closed")
        key = json.dumps(msg["id"], sort_keys=True)
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self.waiters[key] = future
        self.at_server.set()
        try:
            return await future
        finally:
            self.waiters.pop(key, None)

    async def send(self, msg: dict[str, Any]) -> None:
        if self.closed:
            raise ConnectionError("closed")
        self.sent.append(msg)
        params = msg.get("params")
        if msg.get("method") == "notifications/cancelled" and isinstance(params, dict):
            waiter = self.waiters.pop(json.dumps(params.get("requestId"), sort_keys=True), None)
            if waiter is not None and not waiter.done():
                error = {"code": -32603, "message": "request cancelled"}
                waiter.set_result({"jsonrpc": "2.0", "id": params["requestId"], "error": error})

    def close(self) -> None:
        self.closed = True
        for waiter in self.waiters.values():
            if not waiter.done():
                waiter.set_exception(ConnectionError("the MCP session closed"))


def _cancels(virtual: _Virtual) -> list[dict[str, Any]]:
    return [m for m in virtual.sent if m.get("method") == "notifications/cancelled"]


def _pings(virtual: _Virtual) -> list[dict[str, Any]]:
    return [m for m in virtual.sent if m.get("method") == "ping"]


async def _copy_with_a_call_in_flight(
    holders: tuple[str, ...],
) -> tuple[_Virtual, http_per_chat.PerChatCopy, http_per_chat.PerChatSession, asyncio.Task]:
    """A copy every grant in *holders* holds, and a session of the first with a call at the server."""
    virtual = _Virtual()
    for digest in holders:
        http_per_chat.hold(_KEY, digest)
    copy = http_per_chat.copy_for(_KEY, "browser", "rk", lambda: (virtual, None))
    session = http_per_chat.PerChatSession(copy, lambda sid: None)
    call = {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "wait"}}
    task = asyncio.ensure_future(session.request(call))
    await await_until(virtual.at_server, what="the call at the server")
    return virtual, copy, session, task


def _revoke(session: http_per_chat.PerChatSession, digest: str) -> None:
    """What ``http_front._drop`` does for a revoked grant: its sessions close, then the copy is released."""
    session.close()
    http_per_chat.release(_KEY, digest)


@pytest.fixture(autouse=True)
def _no_copies_left():
    yield
    for copy in list(http_per_chat._COPIES.values()):
        copy.close()


@pytest.mark.asyncio
async def test_a_revoked_grants_call_is_cancelled_while_another_grant_holds_the_copy():
    virtual, copy, x, call = await _copy_with_a_call_in_flight(("grant-x", "grant-y"))
    (inner,) = x.outstanding
    y = http_per_chat.PerChatSession(copy, lambda sid: None)

    _revoke(x, "grant-x")
    reply = await finished(call, "the revoked session's call")

    assert reply == {
        "jsonrpc": "2.0",
        "id": 7,
        "error": {"code": -32603, "message": "request cancelled"},
    }
    params = {"requestId": inner, "reason": "the MCP session closed"}
    assert _cancels(virtual) == [
        {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": params}
    ]
    assert copy.running and not copy.closed
    assert list(copy.sessions) == [y.session_id]
    # The ping behind the cancel: until the server answers it, the call may still run.
    await async_wait_until(lambda: _pings(virtual), describe=lambda: virtual.sent)
    assert [m.get("method") for m in virtual.sent] == ["notifications/cancelled", "ping"]
    assert copy.orphaned == {inner}
    (ping,) = _pings(virtual)
    virtual.events.put_nowait({"jsonrpc": "2.0", "id": ping["id"], "result": {}})
    await async_wait_until(lambda: not copy.orphaned, describe=lambda: copy.orphaned)


@pytest.mark.asyncio
async def test_a_copy_that_closes_with_its_last_grant_is_sent_no_cancel():
    virtual, copy, x, call = await _copy_with_a_call_in_flight(("grant-x",))

    _revoke(x, "grant-x")
    reply = await finished(call, "the revoked session's call")

    assert copy.closed and virtual.closed
    assert "ended mid-call, so it may or may not have executed" in reply["error"]["message"]
    for task in list(copy._closing):
        await finished(task, "the closed session's cancels")
    assert virtual.sent == [] and not copy.orphaned


@pytest.mark.asyncio
async def test_a_session_with_no_call_in_flight_sends_nothing_when_it_closes():
    virtual, copy, x, call = await _copy_with_a_call_in_flight(("grant-x", "grant-y"))
    idle = http_per_chat.PerChatSession(copy, lambda sid: None)

    idle.close()

    # A cancel would be a task made at the close, held until it is sent.
    assert not copy._closing and not copy.orphaned and virtual.sent == []
    _revoke(x, "grant-x")
    await finished(call, "the revoked session's call")
