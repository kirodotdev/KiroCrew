"""A per-chat server request pushed out of a full queue: by a broadcast, and in relay order.

``test_mcp_http_queue_eviction`` pins the relay's own ``_deliver`` refusing what a full
``PerChatSession`` queue drops. These pin the two other places that order matters:
``PerChatCopy.broadcast`` refuses what its push drops, and ``PerChatCopy._relay``
records a request's owner BEFORE it delivers it, so a client answer that lands during
the refusal the delivery awaits reaches the server and leaves no request open.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Iterator

import pytest

from kiro_crew.mcp_gateway import http_front_events, http_per_chat, per_chat_record
from kiro_crew.testing.wait import async_wait_until, await_until

_CAP = http_front_events.MAX_QUEUED_EVENTS


def _request(req_id: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "method": "elicitation/create", "params": {}}


def _note(i: int) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "method": "notifications/message", "params": {"n": i}}


def _errors(frames: list[dict[str, Any]]) -> list[Any]:
    return [f["id"] for f in frames if "error" in f]


class _Virtual:
    """The copy's daemon connection: keeps what is sent; can hold a refusal mid-send."""

    def __init__(self, hold_refusals: bool = False) -> None:
        self.closed = False
        self.sent: list[dict[str, Any]] = []
        self.events: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.hold_refusals = hold_refusals
        #: Set when a refusal (an error frame) is inside :meth:`send`.
        self.refusing = asyncio.Event()
        #: Set by the test to let that refusal's send return.
        self.release = asyncio.Event()

    async def send(self, msg: dict[str, Any]) -> None:
        if self.closed:
            raise ConnectionError("the MCP session is closed")
        self.sent.append(msg)
        if self.hold_refusals and "error" in msg:
            self.refusing.set()
            await self.release.wait()

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[http_per_chat.PerChatCopy]:
    monkeypatch.setattr(per_chat_record, "record_dir", lambda: str(tmp_path))
    made = http_per_chat.copy_for("k-order", "browser", "rk", lambda: (_Virtual(), None))
    yield made
    for each in list(http_per_chat._COPIES.values()):
        each.close()


@pytest.mark.asyncio
async def test_a_broadcast_that_pushes_out_a_server_request_refuses_it_once_and_forgets_its_owner(
    copy: http_per_chat.PerChatCopy,
) -> None:
    virtual = _Virtual()
    copy.virtual = virtual
    full = http_per_chat.PerChatSession(copy, lambda sid: None)
    roomy = http_per_chat.PerChatSession(copy, lambda sid: None)
    full.push(copy._ask(full, _request("srv-1")))
    for i in range(_CAP - 1):
        full.push(_note(i))
    roomy.push(_note(0))
    assert full.events.full()

    await copy.broadcast(_note(_CAP))

    # Answered once, within the broadcast's own await, with the copy's error code.
    assert _errors(virtual.sent) == ["srv-1"] and len(virtual.sent) == 1
    assert virtual.sent[0]["error"]["code"] == -32603
    assert copy._owner_of == {}
    assert not full._refusals and not roomy._refusals
    # Each session got the notification; the one with room lost nothing.
    assert full.events.qsize() == _CAP
    assert roomy.events.qsize() == 2


@pytest.mark.asyncio
async def test_a_request_answered_during_the_refusal_its_delivery_awaits_leaves_no_owner(
    copy: http_per_chat.PerChatCopy,
) -> None:
    virtual = _Virtual(hold_refusals=True)
    copy.virtual = virtual
    session = http_per_chat.PerChatSession(copy, lambda sid: None)
    session.push(copy._ask(session, _request("srv-1")))
    for i in range(_CAP - 1):
        session.push(_note(i))
    virtual.events.put_nowait(_request("srv-2"))

    relay = asyncio.ensure_future(copy._relay(virtual))
    # srv-2's push dropped srv-1, and the relay now awaits srv-1's refusal.
    await await_until(virtual.refusing, what="the refusal of the evicted srv-1")
    assert _errors(virtual.sent) == ["srv-1"]
    # The client read srv-2 and answers it, under the id it was given, before that
    # refusal returns.
    (given,) = [m for m in session.events._queue if "id" in m]  # type: ignore[attr-defined]
    await session.send({"jsonrpc": "2.0", "id": given["id"], "result": {}})
    virtual.closed = True  # the relay ends after this one frame
    virtual.release.set()
    await await_until(relay, what="the relay's end")

    assert virtual.sent[-1] == {"jsonrpc": "2.0", "id": "srv-2", "result": {}}
    assert copy._owner_of == {}


@pytest.mark.asyncio
async def test_a_burst_ahead_of_the_relay_evicts_no_answer_the_copy_waits_for(
    copy: http_per_chat.PerChatCopy,
) -> None:
    """The ping behind a closed session's cancels clears its calls, however much follows it."""
    virtual = _Virtual()
    virtual.events = queue = http_front_events.EventQueue()
    copy.virtual = virtual
    copy.orphaned, copy._barriers = {"call-1"}, {http_per_chat._key("ping-1"): {"call-1"}}
    queue.admit(_note(-1))
    queue.admit({"jsonrpc": "2.0", "id": "ping-1", "result": {}})
    dropped = [frame for i in range(_CAP) for frame in queue.admit(_note(i))]

    assert dropped == [_note(-1), _note(0)] and queue.qsize() == _CAP
    assert queue.held_bytes == sum(map(http_front_events.frame_bytes, queue._queue))
    relay = asyncio.ensure_future(copy._relay(virtual))
    try:
        await async_wait_until(lambda: queue.empty())
    finally:
        relay.cancel()
    assert copy.orphaned == set() and copy._barriers == {}


def test_a_queue_of_answers_alone_still_keeps_its_bound() -> None:
    queue = http_front_events.EventQueue()
    answers = [{"jsonrpc": "2.0", "id": n, "result": {}} for n in range(_CAP + 1)]
    assert [old for each in answers for old in queue.admit(each)] == answers[:1]
    assert queue.qsize() == _CAP


def test_a_list_change_outlives_a_burst_and_waits_once() -> None:
    """Nothing sends it again, so a dropped one leaves the chat its old list."""
    queue = http_front_events.EventQueue()
    changed = {"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}
    assert queue.admit(dict(changed)) == [] and queue.admit(dict(changed)) == []
    assert queue.qsize() == 1
    dropped = [frame for i in range(_CAP) for frame in queue.admit(_note(i))]
    assert dropped == [_note(0)] and queue.qsize() == _CAP
    assert queue.get_nowait() == changed
    # Alone they keep the bound too.
    for i in range(2 * _CAP):
        queue.admit({**changed, "params": {"n": i}})
    assert queue.qsize() == _CAP


def test_a_frame_with_no_room_beside_one_being_written_is_counted_and_said(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    queue = http_front_events.EventQueue()
    queue.taken, queue.taken_bytes = 1, http_front_events.MAX_QUEUED_BYTES
    late = {"jsonrpc": "2.0", "method": "notifications/message", "params": {"n": 1}}
    with caplog.at_level("WARNING", logger=http_front_events.logger.name):
        assert queue.admit(late) == [late]
        assert queue.admit(late) == [late]
    assert queue.dropped == 2
    said = [r for r in caplog.records if r.name == http_front_events.logger.name]
    assert len(said) == 1, "one line, for the first"


def test_a_list_change_waits_behind_a_frame_that_fills_the_queue() -> None:
    """Nothing sends it again: dropped, the client keeps a stale tool list."""
    queue = http_front_events.EventQueue()
    queue.taken, queue.taken_bytes = 1, http_front_events.MAX_QUEUED_BYTES
    change = {"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}
    assert queue.admit(change) == []
    assert queue.get_nowait() == change and queue.dropped == 0
    big = dict(change, params={"x": "y" * http_front_events.LIST_CHANGE_BYTES})
    assert queue.admit(big) == [big], "its size is bounded"
    queue.taken = queue.maxsize
    assert queue.admit(change) == [change], "and so is their number"
