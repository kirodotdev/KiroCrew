"""A full event queue on the front drops its oldest frame; a server request gets an error.

``http_front._VirtualSession`` and ``http_per_chat.PerChatSession`` each hold at most
``MAX_QUEUED_EVENTS`` frames for a GET stream. A dropped notification is owed nothing;
a dropped server request (``method`` and ``id``) never reached the client, so the
server is answered with a JSON-RPC error instead of waiting forever.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

import pytest

from kiro_crew.mcp_gateway import http_front, http_front_events, http_per_chat, per_chat_record
from kiro_crew.testing.wait import finished

_CAP = http_front_events.MAX_QUEUED_EVENTS
_ELICIT = {"jsonrpc": "2.0", "id": "srv-1", "method": "elicitation/create", "params": {}}


def _note(i: int) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "method": "notifications/message", "params": {"n": i}}


class _Writer:
    """The session's end of the daemon socket: keeps what is written."""

    def __init__(self, fail: bool = False) -> None:
        self.frames: list[dict[str, Any]] = []
        self.fail = fail
        self.drains = 0

    def write(self, data: bytes) -> None:
        self.frames.append(json.loads(data))
        if self.fail:
            raise ConnectionResetError("the daemon is gone")

    async def drain(self) -> None:
        self.drains += 1
        if self.fail:
            raise ConnectionResetError("the daemon is gone")

    def close(self) -> None:
        return None


async def _pumped(frames: list[dict[str, Any]], writer: _Writer) -> http_front._VirtualSession:
    """Run ``_pump`` over *frames* with no GET stream draining the queue."""
    session = http_front._VirtualSession(SimpleNamespace(sessions={}, opening=set()), "srv")  # type: ignore[arg-type]
    session.writer = writer  # type: ignore[assignment]
    reader = asyncio.StreamReader()
    reader.feed_data(b"".join(json.dumps(f).encode() + b"\n" for f in frames))
    reader.feed_eof()
    await session._pump(reader)
    await asyncio.sleep(0)  # the close answers what is left one loop turn later
    return session


def _errors(frames: list[dict[str, Any]]) -> list[Any]:
    return [f["id"] for f in frames if "error" in f]


@pytest.mark.asyncio
async def test_front_an_evicted_server_request_is_answered_with_an_error() -> None:
    writer = _Writer()
    session = await _pumped([_ELICIT] + [_note(i) for i in range(_CAP)], writer)
    assert _errors(writer.frames) == ["srv-1"]
    assert writer.frames[0]["error"]["code"] == -32603
    # The pump's end closed the session, whose close drops the notifications unanswered.
    assert session.closed and session.events.empty()


@pytest.mark.asyncio
async def test_front_evicted_notifications_and_orphan_responses_get_nothing() -> None:
    writer = _Writer()
    orphan = {"jsonrpc": "2.0", "id": "late-1", "result": {}}
    await _pumped([orphan] + [_note(i) for i in range(_CAP + 5)], writer)
    assert writer.frames == []


@pytest.mark.asyncio
async def test_front_a_queue_full_of_requests_refuses_each_one_it_drops_in_order() -> None:
    writer = _Writer()
    requests = [dict(_ELICIT, id=f"srv-{i}") for i in range(_CAP + 3)]
    await _pumped(requests, writer)
    # Evicted first, oldest first; the rest when the pump's end closes the session.
    answered = _errors(writer.frames)
    assert answered[:3] == ["srv-0", "srv-1", "srv-2"]
    assert sorted(answered) == sorted(r["id"] for r in requests)
    why = [f["error"]["message"] for f in writer.frames]
    assert why[:3] == ["not delivered: the client's event queue was full"] * 3
    assert set(why[3:]) == {"not delivered: the MCP session closed"}


@pytest.mark.asyncio
async def test_front_a_failed_refusal_write_does_not_stop_the_pump() -> None:
    writer = _Writer(fail=True)
    requests = [dict(_ELICIT, id=f"srv-{i}") for i in range(3)]
    session = await _pumped(requests + [_note(i) for i in range(_CAP)], writer)
    assert session.closed and session.events.empty()
    # Each of the three was tried as an eviction: the pump went on after each failure.
    why = [f["error"]["message"] for f in writer.frames]
    assert why == ["not delivered: the client's event queue was full"] * 3
    # Each waited for room after its write, and the failed wait did not stop the pump.
    assert writer.drains == 3


@pytest.mark.asyncio
async def test_front_a_close_while_the_pump_waits_for_room_leaves_no_request_unanswered(
    monkeypatch,
) -> None:
    """One frame past the byte bound drops a batch; the close cancels the wait behind it."""
    parked = asyncio.Event()

    class _Parked(_Writer):
        async def drain(self) -> None:
            parked.set()
            await asyncio.Event().wait()

    monkeypatch.setattr(http_front_events, "MAX_QUEUED_BYTES", 2000)
    session = http_front._VirtualSession(SimpleNamespace(sessions={}, opening=set()), "srv")  # type: ignore[arg-type]
    writer = _Parked()
    session.writer = writer  # type: ignore[assignment]
    small = [dict(_ELICIT, id=f"srv-{i}") for i in range(5)]
    big = dict(_ELICIT, id="big", params={"message": "x" * 1900})
    reader = asyncio.StreamReader()
    reader.feed_data(b"".join(json.dumps(f).encode() + b"\n" for f in [*small, big]))
    pump = asyncio.ensure_future(session._pump(reader))
    session.tasks.append(pump)
    await finished(parked.wait(), "the pump waiting for room")
    session.close()
    await asyncio.wait([pump])
    await asyncio.sleep(0)  # the close answers what is left one loop turn later
    assert _errors(writer.frames) == [f"srv-{i}" for i in range(5)] + ["big"]


@pytest.mark.asyncio
async def test_front_a_stream_cancelled_as_it_takes_a_request_refuses_it() -> None:
    session = http_front._VirtualSession(SimpleNamespace(sessions={}, opening=set()), "srv")  # type: ignore[arg-type]
    writer = session.writer = _Writer()  # type: ignore[assignment]
    stream = asyncio.ensure_future(http_front._next_event(session))
    await asyncio.sleep(0)  # it waits on the empty queue
    session.events.put_nowait(dict(_ELICIT))
    await asyncio.sleep(0)  # the queue hands it over
    stream.cancel()
    with pytest.raises(asyncio.CancelledError):
        await stream
    left = [session.events.get_nowait()["id"] for _ in range(session.events.qsize())]
    assert left + _errors(writer.frames) == ["srv-1"], "still queued, or refused"


class _RunningVirtual:
    def __init__(self) -> None:
        self.closed = False
        self.sent: list[dict[str, Any]] = []
        self.events: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

    async def send(self, msg: dict[str, Any]) -> None:
        if self.closed:
            raise ConnectionError("the MCP session is closed")
        self.sent.append(msg)

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[http_per_chat.PerChatCopy]:
    monkeypatch.setattr(per_chat_record, "record_dir", lambda: str(tmp_path))
    made = http_per_chat.copy_for("k-evict", "browser", "rk", lambda: (_RunningVirtual(), None))
    yield made
    for each in list(http_per_chat._COPIES.values()):
        each.close()


@pytest.mark.asyncio
async def test_per_chat_an_evicted_server_request_is_answered_and_its_owner_forgotten(
    copy: http_per_chat.PerChatCopy,
) -> None:
    virtual = _RunningVirtual()
    copy.virtual = virtual
    session = http_per_chat.PerChatSession(copy, lambda sid: None)
    await http_per_chat._deliver(session, copy._ask(session, _ELICIT))
    for i in range(_CAP):
        await http_per_chat._deliver(session, _note(i))
    # A notification pushed out is owed nothing.
    await http_per_chat._deliver(session, _note(_CAP))
    # Answered within the relay's own await (_deliver), not by a task left behind.
    assert not session._refusals
    assert _errors(virtual.sent) == ["srv-1"] and len(virtual.sent) == 1
    assert virtual.sent[0]["error"]["code"] == -32603
    assert copy._owner_of == {}
    assert session.events.qsize() == _CAP


@pytest.mark.asyncio
async def test_per_chat_a_refusal_with_the_copy_gone_raises_nothing(
    copy: http_per_chat.PerChatCopy,
) -> None:
    virtual = _RunningVirtual()
    copy.virtual = virtual
    session = http_per_chat.PerChatSession(copy, lambda sid: None)
    for i in range(_CAP):
        await http_per_chat._deliver(session, dict(_ELICIT, id=f"srv-{i}"))
    virtual.closed = True  # the backend ended: running is False, nothing is sent
    await http_per_chat._deliver(session, _note(0))
    copy.virtual = SimpleNamespace(closed=False, send=_raising_send, close=lambda: None)
    await http_per_chat._deliver(session, _note(1))
    assert virtual.sent == [] and session.events.qsize() == _CAP
    assert not session._refusals


async def _raising_send(msg: dict[str, Any]) -> None:
    raise ConnectionError("the MCP session is closed")


# -- a close with server requests still queued -------------------------------
_REPLY = {"jsonrpc": "2.0", "id": "late-1", "result": {}}


@pytest.mark.asyncio
async def test_front_close_answers_each_queued_server_request_over_the_socket() -> None:
    """The refusal is written before the writer closes, and reaches the daemon end."""
    import socket

    mine, theirs = socket.socketpair()
    daemon_reader, daemon_writer = await asyncio.open_connection(sock=theirs)
    _, writer = await asyncio.open_connection(sock=mine)
    session = http_front._VirtualSession(SimpleNamespace(sessions={}, opening=set()), "srv")  # type: ignore[arg-type]
    session.writer = writer
    for frame in (_ELICIT, _note(0), _REPLY, dict(_ELICIT, id=0)):
        session._queue(session._as_asked(frame))
    session.close()
    got = [json.loads(line) async for line in daemon_reader]
    daemon_writer.close()
    assert _errors(got) == ["srv-1", 0]
    assert {f["error"]["code"] for f in got} == {-32603}
    assert session.events.empty()


@pytest.mark.asyncio
async def test_front_close_answers_each_question_still_open_read_or_not() -> None:
    writer = _Writer()
    session = http_front._VirtualSession(SimpleNamespace(sessions={}, opening=set()), "srv")  # type: ignore[arg-type]
    session.writer = writer  # type: ignore[assignment]
    for name in ("srv-1", "srv-2", "srv-3"):
        session._queue(session._as_asked(dict(_ELICIT, id=name)))
    read = [session.events.get_nowait()["id"] for _ in range(2)]  # a GET stream took two
    await session.send({"jsonrpc": "2.0", "id": read[0], "result": {}})  # one is answered
    session.close()
    await asyncio.sleep(0)
    assert sorted(_errors(writer.frames)) == ["srv-2", "srv-3"]


@pytest.mark.asyncio
async def test_per_chat_close_answers_each_server_request_it_was_asked_and_forgets_its_owner(
    copy: http_per_chat.PerChatCopy,
) -> None:
    """Read or not: a closed session's client can answer none, so each is refused at once."""
    virtual = _RunningVirtual()
    copy.virtual = virtual
    session = http_per_chat.PerChatSession(copy, lambda sid: None)
    other = http_per_chat.PerChatSession(copy, lambda sid: None)
    read = dict(_ELICIT, id="read-1")
    for frame in (read, _ELICIT):
        session.push(copy._ask(session, frame))
    other.push(copy._ask(other, dict(_ELICIT, id="other-1")))
    for frame in (_note(0), _REPLY):
        session.push(frame)
    session.events.get_nowait()  # the client read read-1
    session.close()
    await asyncio.gather(*session._refusals)
    assert sorted(_errors(virtual.sent)) == ["read-1", "srv-1"]
    assert {f["error"]["code"] for f in virtual.sent} == {-32603}
    assert [a.server_id for a in copy._owner_of.values()] == ["other-1"]


def test_per_chat_close_with_no_running_loop_raises_nothing(
    copy: http_per_chat.PerChatCopy,
) -> None:
    copy.virtual = _RunningVirtual()
    session = http_per_chat.PerChatSession(copy, lambda sid: None)
    session.push(copy._ask(session, _ELICIT))
    session.close()
    assert session.closed and not session._refusals
    assert copy._owner_of == {}  # nothing can be written, and nothing stays open


@pytest.mark.asyncio
async def test_per_chat_a_request_queued_in_the_same_tick_as_the_close_is_delivered(
    copy: http_per_chat.PerChatCopy,
) -> None:
    """As ``test_mcp_http_front_stop`` pins for the front: the woken stream takes it."""
    virtual = _RunningVirtual()
    copy.virtual = virtual
    session = http_per_chat.PerChatSession(copy, lambda sid: None)
    waiting = asyncio.ensure_future(session.events.get())
    await asyncio.sleep(0)  # the stream now waits on the queue
    session.push(_ELICIT)
    session.close()
    assert await waiting == _ELICIT
    await asyncio.sleep(0)
    assert not session._refusals and virtual.sent == []


@pytest.mark.asyncio
async def test_per_chat_close_with_the_copy_stopped_still_forgets_the_owner(
    copy: http_per_chat.PerChatCopy,
) -> None:
    virtual = _RunningVirtual()
    copy.virtual = virtual
    session = http_per_chat.PerChatSession(copy, lambda sid: None)
    session.push(copy._ask(session, _ELICIT))
    session.close()
    virtual.close()  # the copy stops before the close's refusal is written
    await asyncio.gather(*session._refusals)
    assert virtual.sent == []
    assert copy._owner_of == {}


@pytest.mark.asyncio
async def test_front_a_reply_read_after_a_failed_refusal_write_reaches_its_caller() -> None:
    """The pump that failed to write a refusal keeps reading: a reply behind it is delivered."""
    writer = _Writer(fail=True)
    session = http_front._VirtualSession(SimpleNamespace(sessions={}, opening=set()), "srv")  # type: ignore[arg-type]
    session.writer = writer  # type: ignore[assignment]
    waiter: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
    session.waiters[http_front._id_key("call-1")] = waiter
    reply = {"jsonrpc": "2.0", "id": "call-1", "result": {"ok": True}}
    reader = asyncio.StreamReader()
    frames = [_ELICIT] + [_note(i) for i in range(_CAP)] + [reply]
    reader.feed_data(b"".join(json.dumps(f).encode() + b"\n" for f in frames))
    reader.feed_eof()
    await session._pump(reader)
    assert _errors(writer.frames) == ["srv-1"] and writer.drains == 1
    assert waiter.done() and waiter.result() == reply
