"""The shared deadline clock (routing part ``scheduler``): one task, keyed deadlines.

Every test drives an injected :class:`ManualClock` and runs what is due with
``fire_due()``; the few that need the run task wait on a predicate, never a sleep.
"""

from __future__ import annotations

import asyncio

import pytest

from kiro_crew import deadline_clock as dc
from kiro_crew.deadline_clock import DeadlineClock, DueFanout
from kiro_crew.event_core import KIND_DUE, DueSink, Event
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until, await_until


class _Sink:
    """A ``DueSink`` that keeps ``(schedule_id, occurrence)`` of every due event."""

    def __init__(self) -> None:
        self.events: list[Event] = []

    def __call__(self, event: Event) -> None:
        assert event.kind == KIND_DUE and event.resource_id == event.payload["schedule_id"]
        self.events.append(event)

    @property
    def dues(self) -> list[str]:
        return [e.resource_id for e in self.events]


def _clock(**kw) -> tuple[DeadlineClock, _Sink, ManualClock]:
    manual = ManualClock()
    sink = _Sink()
    return DeadlineClock(sink, now=manual.monotonic, wall=manual.time, **kw), sink, manual


def test_deadlines_fire_in_due_order_and_only_once_due() -> None:
    clock, sink, manual = _clock()
    clock.schedule("b", 20)
    clock.schedule("a", 10)
    clock.schedule("c", 20)  # ties keep the order they were scheduled in
    assert clock.fire_due() == 0
    manual.advance(10)
    assert clock.fire_due() == 1
    manual.advance(10)
    clock.fire_due()
    assert sink.dues == ["a", "b", "c"]
    assert clock.pending() == []
    assert isinstance(sink, DueSink)


def test_a_due_event_carries_only_the_schedule_id_and_when_it_fell_due() -> None:
    clock, sink, manual = _clock()
    clock.schedule("t", 10)
    manual.advance(10)
    clock.fire_due()
    (event,) = sink.events
    assert dict(event.payload) == {"schedule_id": "t", "occurrence": manual.time()}


def test_scheduling_a_key_again_replaces_its_deadline() -> None:
    clock, sink, manual = _clock()
    clock.schedule("t", 10)
    clock.schedule("t", 30)
    manual.advance(10)
    assert clock.fire_due() == 0
    assert [key for key, _left in clock.pending()] == ["t"]
    manual.advance(20)
    clock.fire_due()
    clock.schedule("t", 5)
    manual.advance(5)
    clock.fire_due()
    assert sink.dues == ["t", "t"]


def test_cancel_drops_the_deadline() -> None:
    clock, sink, manual = _clock()
    clock.schedule("t", 10)
    clock.cancel("t")
    clock.cancel("never-scheduled")
    manual.advance(60)
    assert clock.fire_due() == 0
    assert sink.dues == []


def test_a_wall_due_fires_after_a_suspend_the_monotonic_clock_missed() -> None:
    manual = ManualClock()
    wall = [manual.time()]
    sink = _Sink()
    clock = DeadlineClock(sink, now=manual.monotonic, wall=lambda: wall[0])
    clock.schedule("nudge", 1800, wall_due=wall[0] + 1800)
    clock.schedule("plain", 1800)
    # A suspended host: the wall clock moves, the monotonic clock stands still.
    wall[0] += 3600
    assert clock.fire_due() == 1
    assert sink.dues == ["nudge"]
    assert [key for key, _left in clock.pending()] == ["plain"]


def test_a_raising_receiver_is_logged_and_the_others_still_fire(caplog) -> None:
    fanout = DueFanout()
    manual = ManualClock()
    clock = DeadlineClock(fanout, now=manual.monotonic, wall=manual.time)
    seen: list[str] = []

    def boom(_event: Event) -> None:
        raise RuntimeError("receiver broke")

    fanout.register("bad", boom)
    fanout.register("good", lambda _event: seen.append("good"))
    clock.schedule("bad", 1)
    clock.schedule("good", 1)
    manual.advance(1)
    assert clock.fire_due() == 2
    assert seen == ["good"]
    assert clock.errors == 1
    assert "due(bad) failed" in caplog.text


def test_shadow_notes_are_recorded_and_never_fire() -> None:
    clock, sink, manual = _clock()
    clock.note("cron.timer", 30)
    manual.advance(60)
    assert clock.fire_due() == 0
    assert sink.dues == []
    assert [key for key, _left in clock.shadow_pending()] == ["cron.timer"]
    assert clock.notes == 1
    clock.drop_note("cron.timer")
    assert clock.shadow_pending() == []


@pytest.mark.asyncio
async def test_sleep_wakes_when_due_and_cancelling_it_removes_the_key() -> None:
    clock, _sink, manual = _clock()
    sleeper = asyncio.ensure_future(clock.sleep("loop:a", 30))
    await asyncio.sleep(0)
    assert [key for key, _left in clock.pending()] == ["loop:a"]
    manual.advance(30)
    clock.fire_due()
    await await_until(sleeper)

    parked = asyncio.ensure_future(clock.sleep("loop:b", 30))
    await asyncio.sleep(0)
    parked.cancel()
    with pytest.raises(asyncio.CancelledError):
        await parked
    assert clock.pending() == []


@pytest.mark.asyncio
async def test_a_replacing_schedule_cancels_the_parked_sleep() -> None:
    clock, sink, _manual = _clock()
    parked = asyncio.ensure_future(clock.sleep("k", 30))
    await asyncio.sleep(0)
    clock.schedule("k", 5)
    with pytest.raises(asyncio.CancelledError):
        await parked
    assert [key for key, _left in clock.pending()] == ["k"]  # the newer deadline stays
    assert sink.dues == []


@pytest.mark.asyncio
async def test_the_run_task_fires_due_work_and_an_off_loop_schedule_hops_onto_it() -> None:
    sink = _Sink()
    clock = DeadlineClock(sink)
    clock.start()
    try:
        clock.schedule("now", 0)
        await async_wait_until(lambda: sink.dues == ["now"])
        await asyncio.to_thread(clock.schedule, "from-thread", 0)
        await async_wait_until(lambda: "from-thread" in sink.dues)
    finally:
        await clock.stop()


@pytest.mark.asyncio
async def test_the_run_task_restarts_after_it_crashes(monkeypatch, caplog) -> None:
    sink = _Sink()
    clock = DeadlineClock(sink)
    real = DeadlineClock._next_timeout
    calls = {"n": 0}

    def flaky(self: DeadlineClock) -> float | None:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("loop broke")
        return real(self)

    monkeypatch.setattr(DeadlineClock, "_next_timeout", flaky)
    clock.start()
    try:
        await async_wait_until(lambda: clock.restarts == 1 and clock.running)
        clock.schedule("after", 0)
        await async_wait_until(lambda: sink.dues == ["after"])
        assert "starting it again" in caplog.text
    finally:
        await clock.stop()


@pytest.mark.asyncio
async def test_stop_ends_the_task_drops_deadlines_and_cancels_parked_sleeps() -> None:
    clock = DeadlineClock(_Sink())
    clock.start()
    assert clock.runs_here()
    clock.schedule("t", 3600)
    parked = asyncio.ensure_future(clock.sleep("s", 3600))
    await asyncio.sleep(0)
    await clock.stop()
    assert not clock.running
    assert clock.pending() == []
    with pytest.raises(asyncio.CancelledError):
        await parked


def test_mode_at_start_needs_a_running_clock_for_on(monkeypatch) -> None:
    from kiro_crew import routing_core
    from kiro_crew.config.service_sections import RoutingConfig

    clock, _sink, _manual = _clock()
    for core, injected, expected in [
        ("off", clock, "off"),
        ("shadow", None, "off"),
        ("shadow", clock, "shadow"),
        ("on", clock, "off"),  # injected but not running here
    ]:
        routing = RoutingConfig(core=core)
        monkeypatch.setattr(routing_core, "routing_of", lambda _cfg, r=routing: r)
        assert dc.mode_at_start(injected, "test") == expected


@pytest.mark.asyncio
async def test_the_injected_sleep_drives_the_clock_and_a_finished_sleep_counts_its_seconds() -> (
    None
):
    """A frozen ``now`` and a no-op ``sleep``: the deadline fires once the clock has slept it."""
    slept: list[float] = []

    async def no_wait(secs: float) -> None:
        slept.append(secs)

    sink = _Sink()
    clock = DeadlineClock(sink, now=lambda: 1000.0, sleep=no_wait)
    clock.start()
    try:
        clock.schedule("a", 15)
        clock.schedule("b", 40)
        await async_wait_until(lambda: sink.dues == ["a", "b"])
        assert slept == [15, 25]
    finally:
        await clock.stop()


@pytest.mark.asyncio
async def test_a_new_schedule_cuts_the_injected_sleep_short() -> None:
    gate = asyncio.Event()  # never set: the sleep only ends when the clock cuts it
    slept: list[float] = []

    async def parked(secs: float) -> None:
        slept.append(secs)
        await gate.wait()

    sink = _Sink()
    clock = DeadlineClock(sink, now=lambda: 0.0, sleep=parked)
    clock.start()
    try:
        clock.schedule("far", 3000)
        await async_wait_until(lambda: slept == [60.0])  # capped at max_nap
        clock.schedule("near", 5)
        await async_wait_until(lambda: len(slept) == 2)
        assert 0 < slept[1] <= 5
    finally:
        await clock.stop()


@pytest.mark.asyncio
async def test_a_sleep_that_raises_raises_into_the_parked_sleeps_it_was_for() -> None:
    async def broken(_secs: float) -> None:
        raise asyncio.CancelledError

    clock = DeadlineClock(_Sink(), now=lambda: 0.0, sleep=broken)
    clock.start()
    try:
        with pytest.raises(asyncio.CancelledError):
            await await_until(asyncio.ensure_future(clock.sleep("nap", 10)))
        assert clock.pending() == []
        assert clock.running  # the clock itself goes on
    finally:
        await clock.stop()


@pytest.mark.asyncio
async def test_the_default_sleep_is_looked_up_when_the_clock_waits(monkeypatch) -> None:
    calls: list[float] = []

    async def fake(secs: float) -> None:
        calls.append(secs)

    sink = _Sink()
    clock = DeadlineClock(sink, now=lambda: 0.0)
    monkeypatch.setattr(
        asyncio, "sleep", fake
    )  # flake-ok: the patched sleep is the subject, set after construction
    clock.start()
    try:
        clock.schedule("t", 7)
        await async_wait_until(lambda: sink.dues == ["t"])
        assert calls == [7]
    finally:
        await clock.stop()
