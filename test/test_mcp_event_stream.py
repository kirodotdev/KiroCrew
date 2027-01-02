"""``event_stream.run_stream``: one row's read of one ``events/stream``.

The connection is a stand-in: each test puts frames in the open stream's queue as the
connection's pump would, and the listener answers as the Event service would. Pinned:
the cursor moves only after a STORED answer, a refused event stops everything later on
the stream (a heartbeat behind it included), a full queue reopens once what is queued
was taken, silence for three heartbeats reopens, ``terminated`` ends the row, and the
stream is cancelled on the server whenever it closes.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, Optional

import pytest

from kiro_crew.mcp_gateway import event_stream as es
from kiro_crew.mcp_gateway.event_holder import AGAIN, ENDING, REFUSED, STORED, _Poll
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

SUB = "io.modelcontextprotocol/subscriptionId"


class _Listener:
    def __init__(self, answers: Optional[list[str]] = None) -> None:
        self.pages: list[tuple[list[dict[str, Any]], Optional[str]]] = []
        self.answers = list(answers or [])
        self.ended: list[str] = []
        self.trouble: list[str] = []
        self.gate = asyncio.Event()
        self.gate.set()
        #: Whether the row's outbox still owes a send; :attr:`room` is the sender's signal.
        self.owes = False
        self.room = asyncio.Event()
        self.asked = asyncio.Event()
        #: The policy's answer; a no takes the row off its holder, as ``_stop`` does.
        self.allowed = True
        self.audits = 0
        self.faults = 0
        self.polls: dict[str, Any] = {}
        self.gaps = 0

    async def on_page(
        self, row_id: str, events: list[dict[str, Any]], cursor: Optional[str], truncated: bool
    ) -> str:
        await self.gate.wait()
        self.pages.append((events, cursor))
        self.gaps += not events and truncated
        return self.answers.pop(0) if self.answers else STORED

    async def on_trouble(self, row_ids: list[str], reason: str) -> None:
        self.trouble.append(reason)

    async def on_error(
        self, row_id: str, reason: str, kind: str, provider: str = "", provider_reason: str = ""
    ) -> bool:
        """As the Event service: the row ends (stored) on these errors."""
        self.ended.append(kind)
        return True

    async def may_stream(self, row_id: str) -> bool:
        self.audits += 1  # Every read of the stream's policy is a recorded one.
        if not self.allowed:
            self.polls.pop(row_id, None)
        return self.allowed

    async def wait_room(self, row_id: str, timeout: float) -> bool:
        self.asked.set()
        if self.faults:
            self.faults -= 1
            raise OSError("database is locked")
        if not self.owes:
            return True
        try:
            await asyncio.wait_for(self.room.wait(), timeout)
        except asyncio.TimeoutError:
            return False
        return not self.owes

    def make_room(self) -> None:
        self.owes = False
        self.room.set()


class _Rig:
    def __init__(self, listener: _Listener) -> None:
        self.poll = _Poll("thing.happened", {}, "c0")
        listener.polls = {"r": self.poll}
        self.holder = SimpleNamespace(
            _listener=listener,
            _polls=listener.polls,
            spec=SimpleNamespace(server="fake"),
            _report=listener.on_trouble,
            _sleep=self._sleep,
        )
        self.streams: dict[str, es.Stream] = {}
        self.sent: list[dict[str, Any]] = []
        self.opened = asyncio.Event()

    async def _sleep(self, secs: float) -> None:
        await asyncio.sleep(0)

    async def send(self, writer: Any, frame: dict[str, Any]) -> None:
        self.sent.append(frame)

    async def open_stream(self, params: dict[str, Any]) -> es.Stream:
        stream = es.Stream("s1")
        self.streams["s1"] = stream
        self.params = params
        self.opened.set()
        return stream

    def close_stream(self, stream: es.Stream) -> None:
        self.streams.pop(stream.request_id, None)

    def run(self, clock: Any = None) -> "asyncio.Task[str]":
        loop = asyncio.get_running_loop()
        return asyncio.create_task(
            es.run_stream(
                self.holder,  # type: ignore[arg-type]
                SimpleNamespace(writer=None),  # type: ignore[arg-type]
                "r",
                self.poll,
                self.open_stream,
                self.close_stream,
                self.send,
                max_age_ms=1,
                meta={},
                clock=clock or loop.time,
            )
        )

    async def frame(self, method: str, **params: Any) -> None:
        await asyncio.wait_for(self.opened.wait(), FALLBACK_TIMEOUT_SECS)
        self.streams["s1"].offer(
            {"jsonrpc": "2.0", "method": method, "params": {**params, "_meta": {SUB: "s1"}}}
        )

    async def event(self, n: int) -> None:
        await self.frame(
            "notifications/events/event",
            eventId=f"e{n}",
            name="thing.happened",
            timestamp="2026-12-26T00:00:00Z",
            data={},
            cursor=f"c{n}",
        )

    def cancelled(self) -> bool:
        return any(f.get("method") == "notifications/cancelled" for f in self.sent)


async def _done(task: "asyncio.Task[str]") -> str:
    return await asyncio.wait_for(task, FALLBACK_TIMEOUT_SECS)


@pytest.mark.asyncio
async def test_each_event_is_stored_alone_and_its_cursor_moves_only_after() -> None:
    listener = _Listener()
    rig = _Rig(listener)
    task = rig.run()
    await rig.frame("notifications/events/active", cursor="c0", truncated=False, heartbeatMs=1000)
    await rig.event(1)
    await rig.event(2)
    await rig.frame("notifications/events/heartbeat", cursor="c3")
    await rig.frame("notifications/events/terminated", error={"code": -32024, "message": "Gone"})
    assert await _done(task) == es.ENDED
    assert rig.params["cursor"] == "c0"
    assert [(len(ev), c) for ev, c in listener.pages] == [
        (0, "c0"),
        (1, "c1"),
        (1, "c2"),
        (0, "c3"),
    ]
    assert rig.poll.cursor == "c3"
    assert listener.ended == [ENDING] and "r" not in rig.holder._polls
    assert rig.cancelled() and not rig.streams


@pytest.mark.asyncio
async def test_a_refused_event_stops_the_stream_before_any_later_cursor() -> None:
    listener = _Listener([STORED, STORED, AGAIN])
    rig = _Rig(listener)
    task = rig.run()
    await rig.frame("notifications/events/active", cursor="c0", truncated=False, heartbeatMs=1000)
    await rig.event(1)
    await rig.event(2)
    await rig.frame("notifications/events/heartbeat", cursor="c9")
    assert await _done(task) == es.WAIT
    # e2 was not stored: the cursor stays at e1 and the heartbeat after it is not read.
    assert rig.poll.cursor == "c1"
    assert [c for _, c in listener.pages] == ["c0", "c1", "c2"]
    assert rig.cancelled()


@pytest.mark.asyncio
async def test_a_full_queue_ends_the_stream_and_the_next_opens_from_the_stored_cursor() -> None:
    listener = _Listener()
    listener.gate.clear()  # the store is slow
    rig = _Rig(listener)
    task = rig.run()
    for n in range(1, es.QUEUE_MAX + 10):
        await rig.event(n)
    assert rig.streams["s1"].overflowed
    assert rig.streams["s1"].queue.qsize() == es.QUEUE_MAX  # memory stays bounded
    listener.gate.set()
    assert await _done(task) == es.REOPEN
    # The event being stored when the queue filled is the last one taken.
    assert [c for _, c in listener.pages] == ["c1"] and rig.poll.cursor == "c1"
    assert rig.cancelled()


@pytest.mark.asyncio
async def test_a_silent_stream_counts_as_dead_after_three_heartbeats() -> None:
    now = [0.0]
    listener = _Listener()
    rig = _Rig(listener)
    task = rig.run(clock=lambda: now[0])
    await rig.frame("notifications/events/active", cursor="c0", truncated=False, heartbeatMs=1)
    await asyncio.wait_for(_until(lambda: listener.pages), FALLBACK_TIMEOUT_SECS)
    now[0] = 1.0  # far past three 1 ms heartbeats
    assert await _done(task) == es.REOPEN
    assert listener.trouble and rig.cancelled()


async def _until(pred: Any) -> None:
    while not pred():
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_a_first_answer_that_refuses_ends_the_row() -> None:
    listener = _Listener()
    rig = _Rig(listener)
    task = rig.run()
    await asyncio.wait_for(rig.opened.wait(), FALLBACK_TIMEOUT_SECS)
    rig.streams["s1"].offer(
        {"jsonrpc": "2.0", "id": "s1", "error": {"code": -32001, "message": "already ended"}}
    )
    assert await _done(task) == es.ENDED
    assert listener.ended == [REFUSED] and rig.poll.first.is_set()
    assert "r" not in rig.holder._polls


def test_the_pump_routes_a_frame_to_its_stream_only() -> None:
    stream = es.Stream("s1")
    streams = {"s1": stream}
    tagged = {"jsonrpc": "2.0", "method": "notifications/events/heartbeat"}
    assert es.route(streams, {**tagged, "params": {"cursor": "c", "_meta": {SUB: "s1"}}})
    assert not es.route(streams, {**tagged, "params": {"cursor": "c", "_meta": {SUB: "s2"}}})
    assert es.route(streams, {"jsonrpc": "2.0", "id": "s1", "result": {}})
    assert not es.route(streams, {"jsonrpc": "2.0", "id": "kc-holder-1", "result": {}})
    assert not es.route(streams, {"jsonrpc": "2.0", "method": "ping", "id": 3})
    assert stream.queue.qsize() == 2


@pytest.mark.asyncio
async def test_frames_that_came_while_one_was_stored_are_no_silence() -> None:
    now = [0.0]
    listener = _Listener()
    rig = _Rig(listener)
    slow = asyncio.Event()

    async def on_page(*args: Any) -> str:
        if args[2] == "c1":
            now[0] = 10.0  # storing e1 takes far past three 1 ms heartbeats
            await slow.wait()
        listener.pages.append((args[1], args[2]))
        return STORED

    listener.on_page = on_page  # type: ignore[method-assign]
    task = rig.run(clock=lambda: now[0])
    await rig.frame("notifications/events/active", cursor="c0", truncated=False, heartbeatMs=1)
    await rig.event(1)
    await rig.event(2)
    slow.set()
    await rig.frame("notifications/events/terminated", error={"code": -32024, "message": "Gone"})
    assert await _done(task) == es.ENDED
    assert [c for _, c in listener.pages] == ["c0", "c1", "c2"]
    assert not listener.trouble


@pytest.mark.asyncio
async def test_a_long_event_id_is_kept_under_a_stable_key() -> None:
    listener = _Listener()
    rig = _Rig(listener)
    task = rig.run()
    long_id = "x" * 5000
    for _ in range(2):
        await rig.frame(
            "notifications/events/event",
            eventId=long_id,
            name="thing.happened",
            timestamp="2026-12-26T00:00:00Z",
            data={},
            cursor="c1",
        )
    await rig.frame("notifications/events/terminated", error={"code": -32024, "message": "Gone"})
    assert await _done(task) == es.ENDED
    keys = [events[0]["eventId"] for events, _ in listener.pages]
    assert keys[0] == keys[1] and keys[0].startswith("sha256:") and len(keys[0]) < 80


@pytest.mark.asyncio
async def test_a_lost_backend_is_the_connection_s_failure_not_a_refusal() -> None:
    listener = _Listener()
    rig = _Rig(listener)
    task = rig.run()
    await asyncio.wait_for(rig.opened.wait(), FALLBACK_TIMEOUT_SECS)
    from kiro_crew.mcp_gateway.resource_holder import _DAEMON_ERROR_CODE, _LOST_BACKEND_PREFIXES

    error = {"code": _DAEMON_ERROR_CODE, "message": f"{_LOST_BACKEND_PREFIXES[0]} x"}
    rig.streams["s1"].offer({"jsonrpc": "2.0", "id": "s1", "error": error})
    with pytest.raises(ConnectionError):
        await _done(task)
    assert not listener.ended and "r" in rig.holder._polls


@pytest.mark.asyncio
async def test_the_same_subscription_added_again_keeps_its_reader() -> None:
    from kiro_crew.mcp_gateway.event_holder import EventHolder
    from kiro_crew.mcp_gateway.resource_holder import HolderSpec

    holder = EventHolder(HolderSpec("s", "", "fake", {}, {}), lambda: None, _Listener())
    first = holder.add("r", "thing.happened", {"topic": "a"}, "c0")
    kept = holder._polls["r"]
    # A repeat subscribe that only changes its text: nothing unread is dropped.
    assert holder.add("r", "thing.happened", {"topic": "a"}, "c0") is first
    assert holder._polls["r"] is kept
    # Other arguments are another subscription: a new reader.
    holder.add("r", "thing.happened", {"topic": "b"}, None)
    assert holder._polls["r"] is not kept


def _cursorless(rig: _Rig, opened: bool = False) -> None:
    rig.poll = _Poll("thing.happened", {}, None, opened=opened)
    rig.holder._polls["r"] = rig.poll


async def _asked(listener: _Listener) -> None:
    listener.asked.clear()
    await asyncio.wait_for(listener.asked.wait(), FALLBACK_TIMEOUT_SECS)


async def _end(rig: _Rig) -> None:
    await rig.frame("notifications/events/terminated", error={"code": -32024, "message": "Gone"})


@pytest.mark.asyncio
async def test_a_wake_owed_past_the_check_keeps_the_stream_and_its_queue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(es, "IDLE_CHECK_SECS", 0.01)  # flake-ok: the tests wait on asks, not time
    listener = _Listener()
    rig = _Rig(listener)
    _cursorless(rig)
    task = rig.run()
    await rig.frame("notifications/events/active", truncated=False)
    listener.owes = True
    await rig.event(1)
    await rig.event(2)
    await rig.event(3)
    for _ in range(3):  # Several checks pass while the wake stays owed.
        await _asked(listener)
    assert [c for _, c in listener.pages] == [None] and not rig.cancelled()
    listener.make_room()
    await _end(rig)
    assert await _done(task) == es.ENDED
    assert [c for _, c in listener.pages] == [None, "c1", "c2", "c3"]
    # Each event was let through on a policy read of its own; nothing was lost.
    assert listener.audits >= 3 and listener.gaps == 0


@pytest.mark.asyncio
async def test_a_revoke_while_a_wake_is_owed_ends_the_stream_at_the_next_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(es, "IDLE_CHECK_SECS", 0.01)  # flake-ok: the tests wait on asks, not time
    listener = _Listener()
    rig = _Rig(listener)
    _cursorless(rig)
    task = rig.run()
    await rig.frame("notifications/events/active", truncated=False)
    listener.owes = True
    await rig.event(1)
    await rig.event(2)
    await _asked(listener)
    listener.allowed = False
    assert await _done(task) == es.ENDED
    assert [c for _, c in listener.pages] == [None] and rig.cancelled()


@pytest.mark.asyncio
async def test_a_store_fault_in_the_check_holds_the_event_and_asks_again() -> None:
    listener = _Listener()
    listener.faults = 1
    rig = _Rig(listener)
    _cursorless(rig)
    task = rig.run()
    await rig.frame("notifications/events/active", truncated=False)
    await rig.event(1)
    await _end(rig)
    assert await _done(task) == es.ENDED
    assert [c for _, c in listener.pages] == [None, "c1"] and listener.gaps == 0


@pytest.mark.asyncio
async def test_a_server_close_behind_an_owed_wake_still_takes_every_queued_event() -> None:
    listener = _Listener()
    rig = _Rig(listener)
    _cursorless(rig)
    task = rig.run()
    await rig.frame("notifications/events/active", truncated=False)
    listener.owes = True
    await rig.event(1)
    await rig.event(2)
    # The server closes the stream (its final answer) while e1 waits for room.
    await asyncio.wait_for(rig.opened.wait(), FALLBACK_TIMEOUT_SECS)
    rig.streams["s1"].offer({"jsonrpc": "2.0", "id": "s1", "result": {}})
    await _asked(listener)
    listener.make_room()
    assert await _done(task) == es.REOPEN
    assert [c for _, c in listener.pages] == [None, "c1", "c2"] and listener.gaps == 0


async def _end_first(rig: _Rig, listener: _Listener, how: str) -> None:
    """Run the subscription's first stream and end it as *how*."""
    task = rig.run()
    await rig.frame("notifications/events/active", truncated=False)
    await asyncio.wait_for(_until(lambda: listener.pages), FALLBACK_TIMEOUT_SECS)
    stream = rig.streams["s1"]
    if how == "final answer":
        stream.offer({"jsonrpc": "2.0", "id": "s1", "result": {}})
    elif how == "full queue":
        stream.queue.put_nowait({"jsonrpc": "2.0", "method": "notifications/events/heartbeat"})
        stream.overflowed = True
    elif how == "refused store":
        listener.answers = [AGAIN]
        await rig.event(1)
    elif how == "lost backend":
        from kiro_crew.mcp_gateway.resource_holder import _DAEMON_ERROR_CODE, _LOST_BACKEND_PREFIXES

        error = {"code": _DAEMON_ERROR_CODE, "message": f"{_LOST_BACKEND_PREFIXES[0]} x"}
        stream.offer({"jsonrpc": "2.0", "id": "s1", "error": error})
    elif how == "cancel":
        task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    rig.opened.clear()


@pytest.mark.parametrize(
    "how", ["final answer", "full queue", "refused store", "lost backend", "cancel"]
)
@pytest.mark.asyncio
async def test_every_reopen_of_a_cursorless_stream_stores_the_gap_with_its_first_frame(
    how: str,
) -> None:
    listener = _Listener()
    rig = _Rig(listener)
    _cursorless(rig)
    await _end_first(rig, listener, how)
    # The first open of the subscription starts from now: no gap.
    assert listener.gaps == 0 and rig.poll.opened
    task = rig.run()
    await rig.frame("notifications/events/active", truncated=False)
    await rig.event(2)
    await _end(rig)
    assert await _done(task) == es.ENDED
    # The reopen's active frame carries the gap, stored before its first event.
    reopen = listener.pages.index(([], None), 1)
    assert listener.gaps == 1 and listener.pages[reopen + 1][1] == "c2"


@pytest.mark.asyncio
async def test_a_reopen_with_a_cursor_stores_no_gap() -> None:
    listener = _Listener()
    rig = _Rig(listener)
    rig.poll.opened = True
    task = rig.run()
    await rig.frame("notifications/events/active", cursor="c0", truncated=False)
    await _end(rig)
    assert await _done(task) == es.ENDED
    assert listener.gaps == 0


@pytest.mark.asyncio
async def test_a_failed_gap_write_takes_no_event_and_the_next_open_writes_it_again() -> None:
    listener = _Listener(answers=[AGAIN])
    rig = _Rig(listener)
    _cursorless(rig, opened=True)
    task = rig.run()
    await rig.frame("notifications/events/active", truncated=False)
    await rig.event(1)
    assert await _done(task) == es.WAIT
    # The gap's write failed: the stream closed before any event was taken.
    assert listener.pages == [([], None)] and rig.cancelled()
    rig.opened.clear()
    task = rig.run()
    await rig.frame("notifications/events/active", truncated=False)
    await _end(rig)
    assert await _done(task) == es.ENDED
    assert listener.gaps == 2  # tried once, stored the second time


@pytest.mark.asyncio
async def test_a_policy_read_comes_before_each_event_and_none_is_cached() -> None:
    listener = _Listener()
    rig = _Rig(listener)
    task = rig.run()
    for n in range(1, 4):
        await rig.event(n)
    await _end(rig)
    assert await _done(task) == es.ENDED
    assert listener.audits == 3
