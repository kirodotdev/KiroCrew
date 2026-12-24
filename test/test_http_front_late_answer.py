"""An answer that comes after its call stopped waiting reaches no MCP session.

Every request a shared or private session sends goes out through
``_VirtualSession.request``, so a server answer (an ``id`` and no ``method``) that
finds no waiter is late: its call was cancelled by its client
(``notifications/cancelled``) or its caller hung up, and the session's reader drops
it (``_VirtualSession._pump``). On a per-chat copy a call is also cancelled by its
session's close while the copy runs on for another grant
(``PerChatCopy.session_closed``), which sends a ping behind the cancels; every answer
no waiter takes goes to the copy's relay, which reads that ping's answer and drops a
late one (``PerChatCopy._answered``). A server that answers anyway, or whose answer
was already on its way, is ignored, as MCP has the canceller do: a GET stream carries
no response, and on a per-chat copy the answer is under the copy's own id, which no
session of the chat sent.

Each case runs the session's real reader (``_pump``) and, for a per-chat copy, the
copy's real relay, then feeds the late answer followed by a notification: the
notification is the first frame any session gets.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any, Iterator

import pytest

from kiro_crew.mcp_gateway import http_front, http_front_events, http_per_chat
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import await_until, finished

_KEY = "copy-late-answer"
_NOTE = {"jsonrpc": "2.0", "method": "notifications/message", "params": {"data": "after"}}


class _Wire:
    """What the session writes to its daemon end; ``wrote`` is set on each frame."""

    def __init__(self) -> None:
        self.frames: list[dict[str, Any]] = []
        self.wrote = asyncio.Event()

    async def write(self, frame: dict[str, Any], asker: Any = None) -> None:
        self.frames.append(frame)
        self.wrote.set()

    def calls(self) -> list[dict[str, Any]]:
        return [f for f in self.frames if f.get("method") == "tools/call"]

    def cancels(self) -> list[dict[str, Any]]:
        return [f for f in self.frames if f.get("method") == "notifications/cancelled"]

    def pings(self) -> list[dict[str, Any]]:
        return [f for f in self.frames if f.get("method") == "ping"]


def _virtual(
    per_chat: Any = None,
) -> tuple[http_front._VirtualSession, asyncio.StreamReader, _Wire]:
    """A session whose daemon end is a stream this test feeds, read by its real ``_pump``.

    *per_chat* is the launch a per-chat copy's connection carries; ``None`` for a shared
    or private session's."""
    grant = SimpleNamespace(
        caller=None,
        pid=UNALLOCATABLE_PID,
        stub_session_token="t",
        pid_start_id=None,
        sessions={},
        opening=set(),
    )
    session = http_front._VirtualSession(grant, "srv", per_chat)  # type: ignore[arg-type]
    wire = _Wire()
    session._write = wire.write  # type: ignore[method-assign]
    reader = asyncio.StreamReader()
    session.tasks.append(asyncio.ensure_future(session._pump(reader)))
    return session, reader, wire


def _feed(reader: asyncio.StreamReader, *frames: dict[str, Any]) -> None:
    reader.feed_data(b"".join(json.dumps(f).encode() + b"\n" for f in frames))


def _late(req_id: Any) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "result": {"content": [{"type": "text", "text": "done"}]},
    }


def _call(req_id: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "method": "tools/call", "params": {"name": "wait"}}


async def _sent_call(wire: _Wire) -> dict[str, Any]:
    while not wire.calls():
        wire.wrote.clear()
        await await_until(wire.wrote, what="the call written to the daemon")
    return wire.calls()[-1]


@pytest.fixture(autouse=True)
def _no_copies_left() -> Iterator[None]:
    yield
    for copy in list(http_per_chat._COPIES.values()):
        copy.close()
    http_per_chat._HOLDERS.pop(_KEY, None)


# -- a shared or private session: its own GET stream -------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("stopped_by", ["client cancel", "caller hung up"])
async def test_a_late_answer_never_reaches_the_sessions_own_stream(stopped_by: str) -> None:
    session, reader, wire = _virtual()
    call = asyncio.ensure_future(session.request(_call(7)))
    await _sent_call(wire)
    if stopped_by == "client cancel":
        params = {"requestId": 7, "reason": "client"}
        await session.send(
            {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": params}
        )
        assert (await await_until(call, what="the cancelled call"))["error"]["message"] == (
            "request cancelled"
        )
    else:
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
    assert session.waiters == {}

    # The daemon's own keepalive on the same connection is no MCP message either.
    _feed(reader, {"type": "keepalive"}, _late(7), _NOTE)

    assert await finished(session.events.get(), "the session's next event") == _NOTE
    assert session.events.empty() and not session.closed
    session.close()


@pytest.mark.asyncio
async def test_a_lost_servers_question_is_void_though_its_call_hung_up() -> None:
    session, reader, wire = _virtual()
    call = asyncio.ensure_future(session.request(_call(7)))
    await _sent_call(wire)
    _feed(reader, {"jsonrpc": "2.0", "id": "q1", "method": "elicitation/create", "params": {}})
    asked = await finished(session.events.get(), "the server's question")
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call

    prefix = http_per_chat._SERVER_LOST_PREFIXES[0]
    gone = {"code": http_per_chat._DAEMON_ERROR_CODE, "message": f"{prefix}: exit 1"}
    _feed(reader, {"jsonrpc": "2.0", "id": 7, "error": gone}, _NOTE)

    void = await finished(session.events.get(), "the question's end")
    assert void["method"] == "notifications/cancelled"
    assert void["params"]["requestId"] == asked["id"] and len(session.asked) == 0
    assert await finished(session.events.get(), "the session's next event") == _NOTE
    written = len(wire.frames)
    await session.send({"jsonrpc": "2.0", "id": asked["id"], "result": {}})
    assert len(wire.frames) == written, "the server that took its place is not answered"
    session.close()


@pytest.mark.asyncio
async def test_a_close_while_the_pump_waits_for_room_keeps_a_lost_servers_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The questions' end pushed one out of a full queue, so the pump waits for the daemon."""
    session, reader, wire = _virtual()
    call = asyncio.ensure_future(session.request(_call(7)))
    await _sent_call(wire)
    queue, waits = session._queue, asyncio.Event()

    def full(frames: list[dict[str, Any]]) -> bool:
        queue(frames)
        return True

    async def never_read() -> None:
        waits.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(session, "_queue", full)
    monkeypatch.setattr(session, "_room", never_read)
    prefix = http_per_chat._SERVER_LOST_PREFIXES[0]
    gone = {"code": http_per_chat._DAEMON_ERROR_CODE, "message": f"{prefix}: exit 1"}
    _feed(reader, {"jsonrpc": "2.0", "id": 7, "error": gone})
    await await_until(waits, what="the pump's wait for room")
    session.close()

    assert (await await_until(call, what="the lost call"))["error"] == gone


@pytest.mark.asyncio
async def test_an_answer_a_call_awaits_still_reaches_that_call() -> None:
    session, reader, wire = _virtual()
    call = asyncio.ensure_future(session.request(_call(7)))
    await _sent_call(wire)

    _feed(reader, _late(7), _NOTE)

    assert await await_until(call, what="the call's answer") == _late(7)
    assert await finished(session.events.get(), "the session's next event") == _NOTE
    session.close()


@pytest.mark.asyncio
async def test_an_answer_owed_longer_than_the_record_is_kept_ends_no_later_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The record of owed answers is bounded. Once one was forgotten, a call under its id
    goes under a name of its own, so the old answer still finds no waiter."""
    monkeypatch.setattr(http_front_events, "_OWED_KEPT", 1)
    session, reader, wire = _virtual()
    for req_id in (7, 8):
        call = asyncio.ensure_future(session.request(_call(req_id)))
        while len(wire.calls()) < req_id - 6:
            wire.wrote.clear()
            await await_until(wire.wrote, what="the call written to the daemon")
        params = {"requestId": req_id, "reason": "client"}
        await session.send(
            {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": params}
        )
        await await_until(call, what="the cancelled call")

    again = asyncio.ensure_future(session.request(_call(7)))
    while len(wire.calls()) < 3:
        wire.wrote.clear()
        await await_until(wire.wrote, what="the second call written to the daemon")
    own = _late(wire.calls()[-1]["id"])
    own["result"] = {"content": [{"type": "text", "text": "the second call's"}]}
    _feed(reader, _late(7), own)

    answer = await await_until(again, what="the second call's answer")
    assert answer == {**own, "id": 7}
    session.close()


# -- a per-chat copy: every session of the chat ------------------------------
def _running_copy(virtual: http_front._VirtualSession) -> http_per_chat.PerChatCopy:
    """A chat's copy two grants hold, running on *virtual* with its real relay."""
    for digest in ("grant-x", "grant-y"):
        http_per_chat.hold(_KEY, digest)
    copy = http_per_chat.copy_for(_KEY, "browser", "rk", lambda: (virtual, None))
    copy.virtual = virtual
    copy._pump = asyncio.ensure_future(copy._relay(virtual))
    return copy


@pytest.mark.asyncio
@pytest.mark.parametrize("stopped_by", ["grant revoked", "client cancel", "caller hung up"])
async def test_a_late_answer_on_a_per_chat_copy_reaches_no_session_of_the_chat(
    stopped_by: str,
) -> None:
    virtual, reader, wire = _virtual(per_chat=SimpleNamespace(scope_owner="chat"))
    copy = _running_copy(virtual)
    x = http_per_chat.PerChatSession(copy, lambda sid: None)
    y = http_per_chat.PerChatSession(copy, lambda sid: None)
    call = asyncio.ensure_future(x.request(_call(7)))
    inner = (await _sent_call(wire))["id"]
    assert inner != 7  # the copy's own id, which no session of the chat ever sent

    if stopped_by == "grant revoked":
        # What ``http_front._drop`` does: the grant's sessions close, then the copy
        # is released, and grant-y still holds it.
        x.close()
        http_per_chat.release(_KEY, "grant-x")
        reply = await await_until(call, what="the revoked session's call")
        assert reply["error"]["message"] == "request cancelled"
        assert [c["params"]["requestId"] for c in wire.cancels()] == [inner]
        while not wire.pings():
            wire.wrote.clear()
            await await_until(wire.wrote, what="the ping behind the cancel")
        # Its answer, read behind the late one, says the server read the cancel.
        (ping,) = wire.pings()
        after = [{"jsonrpc": "2.0", "id": ping["id"], "result": {}}]
        listeners = [y]
    elif stopped_by == "client cancel":
        after = []
        params = {"requestId": 7, "reason": "client"}
        await x.send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": params})
        reply = await await_until(call, what="the cancelled call")
        assert reply == {
            "jsonrpc": "2.0",
            "id": 7,
            "error": {"code": -32603, "message": "request cancelled"},
        }
        listeners = [x, y]
    else:
        after = []
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        listeners = [x, y]
    assert virtual.waiters == {} and copy.running

    _feed(reader, _late(inner), *after, _NOTE)

    for session in listeners:
        assert await finished(session.events.get(), "the session's next event") == _NOTE
        assert session.events.empty()
    assert not copy.orphaned and not x.outstanding
    virtual.close()
