"""A batch's session starts run up to ``BATCH_START_WIDTH`` at once, with no fixed wait.

Covers the start lane of ``dashboard/work_dispatch_batch.py``: one batch opens up to
the lane's width at once, and a second conductor's start takes the next free place
first; no start waits on a timer, and one waits only while a person's turn is being
built, for a total of its own. The parts one start at a time gave for free still hold
at that width: the board's start record is appended by one start at a time, one start
of an item runs at a time, and a start's seat counts from its seat check until its
create returns. A cancel or a raise ends the batch's starts and frees every place.

``_start_one`` (create, bind, seed) is a stub that parks on an event, so a test reads
how many starts are in flight, or it runs for real past stubbed session verbs. Every
wait is on a signal.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from loop_clock_helpers import fake_clock

from kiro_crew import cpu_lane
from kiro_crew import fabric_session_create as session_create_fabric
from kiro_crew import fabric_slot_directory, shutdown_event
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard import work_dispatch_batch as batch
from kiro_crew.dashboard.handlers import fabric_work_ledger_conductor as fabric
from kiro_crew.start_priority import StartPriority
from kiro_crew.testing.wait import async_wait_until, finished, until_parked

#: The runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

#: Loop turns a batch of starts that wait on nothing needs: a handful. A start that
#: awaited a timer would need the loop's clock to move, which here it never does.
_TURNS = 1000

#: How long a thread parked by a test waits before it gives up: only names a hang.
_HANG_SECS = 60.0


@pytest.fixture(autouse=True)
def _not_stopping():
    shutdown_event.clear()
    yield
    shutdown_event.clear()


@pytest.fixture
def open_seats(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every seat is free, as on a gateway where chats share (the caps are lifted)."""
    monkeypatch.setattr(batch, "_seat_refusal", lambda state, key: None)


class _ParkedStarts:
    """``_start_one`` as a stub: records each start, then parks it until released."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.entered: list[str] = []
        self.ended: list[str] = []
        self.release = asyncio.Event()

        async def start_one(state: Any, key: str, session: Any, item_id: str, spec: Any, **_k):
            self.entered.append(item_id)
            await self.release.wait()
            self.ended.append(item_id)

        monkeypatch.setattr(batch, "_start_one", start_one)


async def _quiet_write(*_a: Any) -> str:
    return ""


def _batch(key: str, n: int, write: Any = _quiet_write, bind: Any = _quiet_write) -> Any:
    """A batch of *n* items of conductor *key* (``{key}0`` ..), started as the route does."""
    queue = [(f"{key}{i}", {"title": "w", "seed": "go"}) for i in range(n)]
    return _items(key, queue, write, bind)


def _items(key: str, queue: list[tuple[str, dict[str, Any]]], write: Any, bind: Any) -> Any:
    batch.STARTS.add(key, [item_id for item_id, _ in queue])
    return asyncio.ensure_future(
        batch.start_items(SimpleNamespace(), key, {}, queue, fence=None, write=write, bind=bind)
    )


async def _turns_until(done: Any) -> None:
    for _ in range(_TURNS):
        if done():
            return
        await asyncio.sleep(0)


class _Verbs:
    """The session-control verbs a real start calls past the lane, recorded."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.bound: dict[str, str] = {}
        self.created: list[str] = []
        self.sent: list[str] = []
        self.closed: list[str] = []
        self.writes: list[tuple[str, dict[str, Any]]] = []
        self.hold_create = asyncio.Event()
        self.hold_create.set()
        self.on_create: Any = None
        monkeypatch.setattr(
            fabric, "batch_item_unstarted", lambda key, item_id, **_k: item_id not in self.bound
        )
        monkeypatch.setattr(fabric, "batch_note_start", lambda key, item_id: True)
        monkeypatch.setattr(sc, "prewarm_enabled_check", AsyncMock())
        monkeypatch.setattr(sc, "create_session", self.create)
        monkeypatch.setattr(fabric, "send_seed", self.seed)
        monkeypatch.setattr(sc, "close_target", self.close)
        monkeypatch.setattr(session_create_fabric, "release_ledger_exempt", lambda *a, **k: None)

    async def create(self, state: Any, *, ledger_item_id: str, **_kw: Any) -> dict[str, Any]:
        self.created.append(ledger_item_id)
        await self.hold_create.wait()
        if self.on_create is not None:
            self.on_create()
        return {"target": f"chat-{ledger_item_id}-w"}

    async def seed(
        self, state: Any, key: str, item_id: str, worker: str, *_a: Any, **_k: Any
    ) -> bool:
        self.sent.append(worker)
        return True

    async def close(self, state: Any, *, caller_session_key: str, target: str) -> None:
        self.closed.append(target)

    async def write(self, action: str, fields: dict[str, Any]) -> str:
        self.writes.append((action, fields))
        return ""

    async def bind(self, item_id: str, worker: str) -> str:
        self.bound[item_id] = worker
        return ""


@pytest.mark.asyncio
async def test_one_batch_opens_up_to_the_lane_width_at_once(monkeypatch, open_seats):
    width = batch.BATCH_START_WIDTH
    starts = _ParkedStarts(monkeypatch)
    task = _batch("a", width + 1)
    try:
        await async_wait_until(
            lambda: len(starts.entered) == width,
            describe=lambda: f"{len(starts.entered)} start(s) in flight, want {width}",
        )
        assert starts.entered == [f"a{i}" for i in range(width)]  # in the queue's order
    finally:
        starts.release.set()
        await finished(task, "the batch")
    assert sorted(starts.ended) == sorted(f"a{i}" for i in range(width + 1))


@pytest.mark.asyncio
async def test_a_second_conductor_queued_behind_a_full_lane_takes_the_next_place(
    monkeypatch, open_seats
):
    width = batch.BATCH_START_WIDTH
    starts = _ParkedStarts(monkeypatch)
    first = _batch("a", 2 * width)
    tasks = [first]
    try:
        await async_wait_until(
            lambda: len(starts.entered) == width,
            describe=lambda: f"{len(starts.entered)} start(s) in flight, want {width}",
        )
        tasks.append(_batch("b", 1))
        await until_parked(batch.STARTS.lane(), count=1)
        assert len(starts.entered) == width  # the lane is full: the newcomer waits
    finally:
        starts.release.set()
        await finished(asyncio.gather(*tasks), "both batches")
    # First come, first served: the waiting conductor before the first's own next start.
    assert starts.entered[width] == "b0"
    assert sorted(starts.ended) == sorted([*(f"a{i}" for i in range(2 * width)), "b0"])


@pytest.mark.asyncio
async def test_no_start_waits_on_a_timer_when_no_person_is_building(monkeypatch, open_seats):
    starts = _ParkedStarts(monkeypatch)
    starts.release.set()
    with fake_clock() as clock:  # the loop's clock stands still, so no timer ever fires
        task = _batch("a", 3)
        await _turns_until(task.done)
        armed = clock.armed
    if not task.done():
        task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await finished(task, "the batch")
    assert (
        not task.cancelled()
    ), f"a start waited on a timer: entered {starts.entered}, {armed} timer(s) armed"
    assert starts.ended == ["a0", "a1", "a2"]


class _PersonTurn:
    _turn_priority = StartPriority.FOREGROUND


@pytest.mark.asyncio
async def test_a_start_waits_while_a_persons_turn_is_being_built(monkeypatch, open_seats):
    # Held until the build ends, never released by the hold's bound mid-test.
    monkeypatch.setattr(cpu_lane, "THREAD_HOLD_MAX_SECS", 3600.0)  # flake-ok: outlasts the test
    starts = _ParkedStarts(monkeypatch)
    starts.release.set()
    turn = _PersonTurn()
    cpu_lane.person_turn_begin(turn)  # a person's claim and prompt build
    try:
        task = _batch("a", 1)
        gate = cpu_lane._background_gate()
        await async_wait_until(
            lambda: any(not waiter.done() for waiter in gate._waiters),
            describe=lambda: f"no start waits on the person's build; entered {starts.entered}",
        )
        assert starts.entered == []
    finally:
        cpu_lane.person_turn_end(turn)  # the prompt is built
    await finished(task, "the batch")
    assert starts.ended == ["a0"]
    assert gate.running == 0  # a start leaves no background place held


@pytest.mark.asyncio
async def test_each_start_of_a_batch_is_held_for_its_own_total(monkeypatch, open_seats):
    """The gateway calls of a start may still wait for a person's turn although the starts
    before it waited their whole ``THREAD_HOLD_TOTAL_SECS``."""
    may_wait: list[bool] = []

    async def start_one(*_a: Any, **_k: Any) -> None:
        may_wait.append(cpu_lane.THREAD_GATE.background_now())
        budget = cpu_lane._HOLD_BUDGET.get()
        assert budget is not None
        budget.left = 0.0  # this start's calls were held for the whole total

    monkeypatch.setattr(batch, "_start_one", start_one)
    n = batch.BATCH_START_WIDTH + 2
    await finished(_batch("a", n), "the batch")
    assert may_wait == [True] * n


@pytest.mark.asyncio
async def test_the_boards_start_record_is_appended_by_one_start_at_a_time(monkeypatch, open_seats):
    width = batch.BATCH_START_WIDTH
    verbs = _Verbs(monkeypatch)
    lock = threading.Lock()
    go = threading.Event()
    in_flight = [0]
    most = [0]

    def note(key: str, item_id: str) -> bool:  # runs on a pool thread, as the append does
        with lock:
            in_flight[0] += 1
            most[0] = max(most[0], in_flight[0])
        try:
            go.wait(_HANG_SECS)
        finally:
            with lock:
                in_flight[0] -= 1
        return True

    monkeypatch.setattr(fabric, "batch_note_start", note)
    task = _batch("a", width, write=verbs.write, bind=verbs.bind)
    try:
        await until_parked(batch.STARTS.record_lane(), count=width - 1)
        await async_wait_until(lambda: in_flight[0] == 1, describe=lambda: in_flight)
        assert most[0] == 1
    finally:
        go.set()
        await finished(task, "the batch")
    assert most[0] == 1
    assert sorted(verbs.created) == sorted(f"a{i}" for i in range(width))
    assert verbs.writes == []


@pytest.mark.asyncio
async def test_a_second_start_of_one_item_reads_the_first_ones_bind(monkeypatch, open_seats):
    verbs = _Verbs(monkeypatch)
    verbs.hold_create.clear()
    item = "it_aaaaaaaa"
    tasks = [_items("k", [(item, {"seed": "go"})], verbs.write, verbs.bind)]
    try:
        await async_wait_until(lambda: verbs.created == [item], describe=lambda: verbs.created)
        # The route's retry_unbound beside the start pass: the same item queued again.
        tasks.append(_items("k", [(item, {"seed": "go"})], verbs.write, verbs.bind))
        await until_parked(batch.STARTS._starting[("k", item)], count=1)
        assert verbs.created == [item]
    finally:
        verbs.hold_create.set()
        await finished(asyncio.gather(*tasks), "both starts")
    assert verbs.created == [item]  # the second read the first one's bind and made nothing
    assert verbs.sent == [f"chat-{item}-w"] and verbs.closed == []
    assert verbs.writes == []
    assert ("k", item) not in batch.STARTS._starting


class _Slots:
    """A conductor's live sessions, as the seat check counts them."""

    def __init__(self) -> None:
        self.held = 0

    def live_slot_count(self) -> int:
        return self.held

    def creator_slot_count(self, _key: str) -> int:
        return self.held


@pytest.mark.asyncio
async def test_a_start_holds_its_seat_until_its_create_returns(monkeypatch):
    """Cap 1, not lifted: the second of two starts sees the first one's seat while that
    one creates, and waits for a seat instead of writing a failed start on its item."""
    monkeypatch.setattr(batch, "SEAT_RECHECK_SECS", 0.0)
    monkeypatch.setattr(sc, "caller_slot_key", lambda state, key: key)
    monkeypatch.setattr(fabric_slot_directory, "creator_cap_lifted", lambda: False)
    monkeypatch.setattr(fabric_slot_directory, "fabric_max_slots_per_creator", lambda: 1)
    slots = _Slots()
    verbs = _Verbs(monkeypatch)
    verbs.hold_create.clear()

    def made() -> None:  # the create made its slot: it counts from here
        slots.held += 1

    verbs.on_create = made
    refused = [0]
    seat_refusal = batch._seat_refusal

    def counted(state: Any, key: str) -> str | None:
        why = seat_refusal(state, key)
        refused[0] += bool(why)
        return why

    monkeypatch.setattr(batch, "_seat_refusal", counted)
    queue = [("a0", {"seed": "go"}), ("a1", {"seed": "go"})]
    batch.STARTS.add("k", ["a0", "a1"])
    task = asyncio.ensure_future(
        batch.start_items(slots, "k", {}, queue, fence=None, write=verbs.write, bind=verbs.bind)
    )
    try:
        await async_wait_until(
            lambda: verbs.created == ["a0"] and refused[0] > 0,
            describe=lambda: (verbs.created, refused),
        )
        assert batch.STARTS.seats("k") == 1 and verbs.writes == []
        verbs.hold_create.set()  # the first create returns: its slot holds the seat now
        await async_wait_until(lambda: slots.held == 1 and batch.STARTS.seats("k") == 0)
        refused[0] = 0
        await async_wait_until(lambda: refused[0] > 0, describe=lambda: refused)
        assert verbs.created == ["a0"] and verbs.writes == []
    finally:
        verbs.hold_create.set()
        slots.held = 0  # the conductor closed its finished worker: the next seat frees
        await finished(task, "the batch")
    assert verbs.created == ["a0", "a1"] and verbs.writes == []
    assert batch.STARTS.seats() == 0


@pytest.mark.asyncio
async def test_a_cancel_ends_the_starts_in_flight_and_frees_every_place(monkeypatch, open_seats):
    width = batch.BATCH_START_WIDTH
    starts = _ParkedStarts(monkeypatch)
    task = _batch("a", width + 1)
    await async_wait_until(lambda: len(starts.entered) == width, describe=lambda: starts.entered)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await finished(task, "the cancelled batch")
    assert starts.ended == []
    assert not set(starts.entered) & batch.STARTS.queued("a")
    assert batch.STARTS.seats() == 0 and cpu_lane._background_gate().running == 0
    nxt = _ParkedStarts(monkeypatch)
    later = _batch("b", width)
    try:
        await async_wait_until(lambda: len(nxt.entered) == width, describe=lambda: nxt.entered)
    finally:
        nxt.release.set()
        await finished(later, "the next batch")


class _Killed(BaseException):
    """What a start that takes the gateway down raises."""


@pytest.mark.asyncio
async def test_a_start_that_raises_ends_its_batch_once_its_other_starts_end(
    monkeypatch, open_seats
):
    width = batch.BATCH_START_WIDTH
    entered: list[str] = []
    ended: list[str] = []
    kill, release = asyncio.Event(), asyncio.Event()

    async def start_one(state: Any, key: str, session: Any, item_id: str, spec: Any, **_k):
        entered.append(item_id)
        if item_id == "a0":
            await kill.wait()
            raise _Killed
        await release.wait()
        ended.append(item_id)

    monkeypatch.setattr(batch, "_start_one", start_one)
    task = _batch("a", width + 2)
    try:
        await async_wait_until(lambda: len(entered) == width, describe=lambda: entered)
        kill.set()
        await async_wait_until(lambda: "a0" not in batch.STARTS.queued("a"))
        assert not task.done()  # its other starts in flight are still running
    finally:
        release.set()
    with pytest.raises(_Killed):
        await finished(task, "the batch")
    assert entered == [f"a{i}" for i in range(width)]  # none begun after the raise
    assert sorted(ended) == sorted(f"a{i}" for i in range(1, width))


def test_the_tool_says_how_many_starts_run_at_once():
    from kiro_crew import dispatch_batch_tool_fabric as tool

    assert tool._START_WIDTH == batch.BATCH_START_WIDTH
    ctx = MagicMock()
    ctx.client.post.return_value = {"created": 5, "batch_id": "b_1", "starting": 5}
    out = tool.run_work_dispatch_batch({"title": "t", "items": [{}] * 5}, ctx)
    assert f"starting 5 session(s), up to {batch.BATCH_START_WIDTH} at a time." in out
