"""The host-wide gate for Kiro's per-user request limit (``acp.request_limit_gate``).

Every test drives the gate on a stepped clock. A waiter reads the clock when it is
woken, so a step is followed by ``poke()`` and a bounded wait for the waiter's task.
"""

from __future__ import annotations

import asyncio
import random

import pytest

from kiro_crew.acp import request_limit_gate as rlg
from kiro_crew.testing.wait import await_until

KAS = "kas"


class _Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def _gate(clock: _Clock, *, enabled: bool = True, seed: int = 7) -> rlg.RequestLimitGate:
    return rlg.RequestLimitGate(
        clock=clock, wall=lambda: clock.t, rng=random.Random(seed), enabled=lambda: enabled
    )


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


async def _admitted(task: asyncio.Task) -> rlg.Ticket:
    return await await_until(task, what="the gate admits")


async def _hold(gate: rlg.RequestLimitGate, n: int) -> list[rlg.Ticket]:
    return [await gate.admit(object(), KAS) for _ in range(n)]


@pytest.mark.asyncio
async def test_open_gate_counts_without_holding():
    gate = _gate(_Clock())
    ticket = await gate.admit(object(), KAS)
    assert ticket.counted and not ticket.aborted
    assert gate.in_flight == 1 and gate.limit is None
    ticket.release()
    ticket.release()
    assert gate.in_flight == 0


@pytest.mark.asyncio
async def test_other_backends_pass_uncounted():
    gate = _gate(_Clock())
    gate.note_throttle()
    ticket = await gate.admit(object(), "claude")
    assert not ticket.counted and gate.in_flight == 0


@pytest.mark.asyncio
async def test_throttle_halves_what_is_in_flight_and_opens_one_cool_down():
    clock = _Clock()
    gate = _gate(clock)
    held = await _hold(gate, 10)
    gate.note_throttle()
    assert gate.limit == 5
    first_end = gate.cool_until
    assert clock.t + rlg.COOL_BASE_SECS / 2 <= first_end <= clock.t + rlg.COOL_BASE_SECS
    # Throttles from prompts already in flight land inside the same window.
    clock.t += rlg.COOL_BASE_SECS / 4
    gate.note_throttle()
    gate.note_throttle()
    assert gate.limit == 5 and gate.cool_until == first_end and gate.streak == 1
    for t in held:
        t.release()


@pytest.mark.asyncio
async def test_a_stated_wait_that_ends_later_wins():
    clock = _Clock()
    gate = _gate(clock)
    held = await _hold(gate, 10)
    gate.note_throttle(300.0)
    assert gate.cool_until == clock.t + 300.0 and gate.limit == 5
    # In the same window a stated wait only moves the end later, and cuts nothing again.
    clock.t += 10
    gate.note_throttle(20.0)
    assert gate.cool_until == clock.t + 290.0
    gate.note_throttle(400.0)
    assert gate.cool_until == clock.t + 400.0
    assert gate.limit == 5 and gate.streak == 1
    for t in held:
        t.release()


@pytest.mark.parametrize("stated", [None, 0.0, 1.0])
def test_a_stated_wait_shorter_than_the_drawn_one_changes_nothing(stated):
    clock = _Clock()
    gate, plain = _gate(clock), _gate(clock)
    gate.note_throttle(stated)
    plain.note_throttle()
    assert gate.cool_until == plain.cool_until


def test_a_stated_wait_holds_the_gateway_for_an_hour_at_most():
    clock = _Clock()
    gate = _gate(clock)
    gate.note_throttle(999_999_999.0)
    assert gate.cool_until == clock.t + rlg.STATED_WAIT_MAX_SECS == clock.t + 3600.0


@pytest.mark.asyncio
async def test_cap_never_goes_below_the_floor():
    gate = _gate(_Clock())
    (await gate.admit(object(), KAS)).release()
    gate.note_throttle()
    assert gate.limit == rlg.FLOOR


@pytest.mark.asyncio
async def test_a_start_waits_out_the_cool_down():
    clock = _Clock()
    gate = _gate(clock)
    held = await _hold(gate, 6)
    gate.note_throttle()
    for t in held:
        t.release()
    task = asyncio.create_task(gate.admit(object(), KAS))
    await _settle()
    assert not task.done()
    clock.t = gate.cool_until + 0.1
    gate.poke()
    ticket = await _admitted(task)
    assert ticket.counted and gate.in_flight == 1


@pytest.mark.asyncio
async def test_a_typed_turn_waits_for_the_cool_down_but_not_the_cap():
    clock = _Clock()
    gate = _gate(clock)
    held = await _hold(gate, 4)
    gate.note_throttle()
    assert gate.limit == 2 and gate.in_flight == 4
    typed = asyncio.create_task(gate.admit(object(), KAS, rlg.PRIORITY_INTERACTIVE))
    normal = asyncio.create_task(gate.admit(object(), KAS, rlg.PRIORITY_NORMAL))
    await _settle()
    assert not typed.done() and not normal.done()
    clock.t = gate.cool_until + 0.1
    gate.poke()
    assert (await _admitted(typed)).counted
    await _settle()
    assert not normal.done(), "the cap still holds a turn nobody typed"
    for t in held:
        t.release()
    assert (await _admitted(normal)).counted


@pytest.mark.asyncio
async def test_waiters_start_by_priority_then_arrival():
    clock = _Clock()
    gate = _gate(clock)
    held = await _hold(gate, 4)
    gate.note_throttle()
    assert gate.limit == 2
    held.pop().release()
    held.pop().release()
    clock.t = gate.cool_until + 0.1
    order: list[str] = []

    async def start(name: str, level: int) -> None:
        ticket = await gate.admit(object(), KAS, level)
        order.append(name)
        held.append(ticket)

    tasks = [
        asyncio.create_task(start("bg", rlg.PRIORITY_BACKGROUND)),
        asyncio.create_task(start("cron-1", rlg.PRIORITY_NORMAL)),
        asyncio.create_task(start("cron-2", rlg.PRIORITY_NORMAL)),
    ]
    await _settle()
    assert order == []
    for step in range(3):
        held.pop(0).release()
        clock.t += rlg.SPACING_SECS
        gate.poke()
        await _settle()
        assert len(order) == step + 1
    assert order == ["cron-1", "cron-2", "bg"]
    await await_until(asyncio.gather(*tasks), what="every waiter starts")


@pytest.mark.asyncio
async def test_starts_are_spaced_while_the_cap_applies():
    clock = _Clock()
    gate = _gate(clock)
    held = await _hold(gate, 8)
    gate.note_throttle()
    assert gate.limit == 4
    for t in held:
        t.release()
    clock.t = gate.cool_until + 0.1
    first = asyncio.create_task(gate.admit(object(), KAS))
    second = asyncio.create_task(gate.admit(object(), KAS))
    gate.poke()
    await _admitted(first)
    await _settle()
    assert not second.done(), "a second start inside the spacing waits"
    clock.t += rlg.SPACING_SECS
    gate.poke()
    await _admitted(second)


@pytest.mark.asyncio
async def test_the_cap_grows_only_while_it_holds_work_back():
    clock = _Clock()
    gate = _gate(clock)
    held = await _hold(gate, 4)
    gate.note_throttle()
    assert gate.limit == 2
    held[2].release()
    held[3].release()
    clock.t = gate.cool_until + rlg.GROW_SECS + 1
    snap = gate.snapshot()
    assert snap["limit"] == 3, "two of two in flight is demand at the cap"
    held[0].release()
    held[1].release()
    clock.t += rlg.GROW_SECS + 1
    assert gate.snapshot()["limit"] == 3, "no demand, no growth"


@pytest.mark.asyncio
async def test_a_cap_learned_from_few_prompts_lets_a_backlog_go_in_about_a_minute():
    """A throttle can find almost nothing in flight, and the cap it leaves then says
    little about what Kiro takes. With no throttle after it, the cap has to reach a
    backlog of 30 soon: each clean interval adds half of the cap."""
    clock = _Clock()
    gate = _gate(clock)
    held = await _hold(gate, 3)
    gate.note_throttle()
    assert gate.limit == rlg.FLOOR
    clock.t = gate.cool_until
    caps = []
    for _ in range(8):
        clock.t += rlg.GROW_SECS
        # Every start the cap allows is in flight.
        gate.in_flight = gate.limit
        caps.append(gate.snapshot()["limit"])
    assert caps == [3, 4, 6, 9, 13, 19, 28, 42]
    assert len(caps) * rlg.GROW_SECS <= 90
    for t in held:
        t.release()


@pytest.mark.asyncio
async def test_the_cap_is_dropped_after_a_quiet_spell():
    clock = _Clock()
    gate = _gate(clock)
    for t in await _hold(gate, 6):
        t.release()
    gate.note_throttle()
    clock.t += rlg.OPEN_AFTER_SECS + 1
    snap = gate.snapshot()
    assert snap["state"] == "open" and snap["limit"] is None
    assert gate.streak == 0


@pytest.mark.asyncio
async def test_a_throttle_right_after_the_cool_down_doubles_the_next_one():
    clock = _Clock()
    gate = _gate(clock)
    held = await _hold(gate, 8)
    gate.note_throttle()
    clock.t = gate.cool_until + rlg.GROW_SECS / 2
    gate.note_throttle()
    assert gate.streak == 2
    assert gate.limit == 2, "the cut reads the cap, not the prompts left in flight"
    span = 2 * rlg.COOL_BASE_SECS
    assert clock.t + span / 2 <= gate.cool_until <= clock.t + span
    for t in held:
        t.release()


def test_a_streak_past_a_thousand_windows_still_opens_the_longest_cool_down():
    clock = _Clock()
    gate = _gate(clock)
    gate.streak = 2000
    gate.last_throttle_at = gate.cool_until = clock.t
    clock.t += rlg.GROW_SECS / 2
    gate.note_throttle()
    assert gate.streak == 2001
    span = rlg.COOL_MAX_SECS
    assert clock.t + span / 2 <= gate.cool_until <= clock.t + span


def test_the_cool_down_comes_from_the_shared_retry_schedule(monkeypatch):
    from kiro_crew.recovery.policy import LayerPolicy

    fixed = LayerPolicy(
        layer="t", trigger="t", max_attempts=1, base_secs=7.0, max_secs=7.0, jitter=False
    )
    monkeypatch.setattr(rlg, "_COOL_SCHEDULE", fixed)
    clock = _Clock()
    gate = _gate(clock)
    gate.note_throttle()
    assert gate.cool_until == clock.t + 7.0


@pytest.mark.asyncio
async def test_abort_ends_a_wait_with_nothing_counted():
    clock = _Clock()
    gate = _gate(clock)
    gate.note_throttle()
    owner = object()
    task = asyncio.create_task(gate.admit(owner, KAS))
    await _settle()
    assert gate.is_waiting(owner)
    assert gate.abort(owner) is True
    ticket = await _admitted(task)
    assert ticket.aborted and not ticket.counted
    assert gate.in_flight == 0 and not gate.is_waiting(owner)
    assert gate.abort(owner) is False


@pytest.mark.asyncio
async def test_a_cancelled_waiter_leaves_the_queue():
    clock = _Clock()
    gate = _gate(clock)
    gate.note_throttle()
    owner = object()
    task = asyncio.create_task(gate.admit(owner, KAS))
    await _settle()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await await_until(task, what="the gate admits")
    assert not gate.is_waiting(owner)
    assert gate.snapshot()["waiting"] == {"interactive": 0, "normal": 0, "background": 0}


@pytest.mark.asyncio
async def test_the_hold_listener_is_told_once():
    clock = _Clock()
    gate = _gate(clock)
    gate.note_throttle()
    gate.cool_until = clock.t + 60.0
    told: list[float] = []

    async def bound_admit():
        token = rlg.bind(rlg.PRIORITY_NORMAL, listener=told.append)
        try:
            return await gate.admit(object(), KAS)
        finally:
            rlg.unbind(token)

    task = asyncio.create_task(bound_admit())
    await _settle()
    assert told == []
    clock.t += rlg.NOTICE_AFTER_SECS + 0.5
    gate.poke()
    await _settle()
    assert len(told) == 1 and told[0] > 0
    clock.t += 1
    gate.poke()
    await _settle()
    assert len(told) == 1
    clock.t = gate.cool_until + 0.1
    gate.poke()
    await _admitted(task)


def _bound(gate: rlg.RequestLimitGate, owner: object, left: float, expired: list[bool]):
    """A task that admits *owner* with a wait expiry of *left* seconds bound."""

    async def run() -> rlg.Ticket:
        token = rlg.bind(rlg.PRIORITY_NORMAL, expiry=(lambda: left, lambda: expired.append(True)))
        try:
            return await gate.admit(owner, KAS)
        finally:
            rlg.unbind(token)

    return asyncio.create_task(run())


@pytest.mark.asyncio
async def test_a_wait_past_its_bound_expiry_ends_unsent():
    clock = _Clock()
    gate = _gate(clock)
    gate.note_throttle()
    gate.cool_until = clock.t + 600.0
    owner = object()
    expired: list[bool] = []
    task = _bound(gate, owner, 60.0, expired)
    await _settle()
    clock.t += 59.0
    gate.poke()
    await _settle()
    assert gate.is_waiting(owner) and expired == []
    clock.t += 1.0
    gate.poke()
    ticket = await _admitted(task)
    assert ticket.aborted and not ticket.counted
    assert expired == [True]
    assert gate.in_flight == 0 and not gate.is_waiting(owner)


@pytest.mark.asyncio
async def test_an_admission_at_the_expiry_goes_first():
    clock = _Clock()
    gate = _gate(clock)
    gate.note_throttle()
    gate.cool_until = clock.t + 60.0
    expired: list[bool] = []
    task = _bound(gate, object(), 60.0, expired)
    await _settle()
    clock.t += 60.0
    gate.poke()
    ticket = await _admitted(task)
    assert ticket.counted and not ticket.aborted and expired == []
    ticket.release()


@pytest.mark.asyncio
async def test_a_wake_past_the_expiry_ends_unsent_with_the_cool_down_over():
    clock = _Clock()
    gate = _gate(clock)
    gate.note_throttle()
    gate.cool_until = clock.t + 90.0
    expired: list[bool] = []
    task = _bound(gate, object(), 60.0, expired)
    await _settle()
    clock.t += 91.0
    gate.poke()
    ticket = await _admitted(task)
    assert ticket.aborted and expired == [True] and gate.in_flight == 0


@pytest.mark.asyncio
async def test_a_prompt_with_no_wait_left_is_not_sent_by_an_open_gate():
    gate = _gate(_Clock())
    expired: list[bool] = []
    ticket = await _admitted(_bound(gate, object(), 0.0, expired))
    assert ticket.aborted and not ticket.counted and expired == [True]
    assert gate.in_flight == 0


@pytest.mark.asyncio
async def test_a_gate_that_is_off_reads_no_expiry():
    gate = _gate(_Clock(), enabled=False)
    expired: list[bool] = []
    ticket = await _admitted(_bound(gate, object(), 0.0, expired))
    assert ticket.counted and not ticket.aborted and expired == []
    ticket.release()


@pytest.mark.asyncio
async def test_a_gate_switched_off_during_a_bound_wait_admits_as_main_does():
    clock = _Clock()
    switch = {"on": True}
    gate = rlg.RequestLimitGate(
        clock=clock, wall=lambda: clock.t, rng=random.Random(7), enabled=lambda: switch["on"]
    )
    gate.note_throttle()
    gate.cool_until = clock.t + 600.0
    expired: list[bool] = []
    task = _bound(gate, object(), 60.0, expired)
    await _settle()
    switch["on"] = False
    clock.t += 120.0
    gate.poke()
    ticket = await _admitted(task)
    assert ticket.counted and not ticket.aborted and expired == []
    ticket.release()


@pytest.mark.asyncio
async def test_a_task_that_a_bound_task_starts_has_no_wait_expiry():
    clock = _Clock()
    gate = _gate(clock)
    gate.note_throttle()
    gate.cool_until = clock.t + 600.0
    child_owner = object()
    expired: list[bool] = []

    async def run() -> asyncio.Task:
        token = rlg.bind(rlg.PRIORITY_NORMAL, expiry=(lambda: 1.0, lambda: expired.append(True)))
        try:
            return asyncio.create_task(gate.admit(child_owner, KAS))
        finally:
            rlg.unbind(token)

    child = await run()
    await _settle()
    clock.t += 300.0
    gate.poke()
    await _settle()
    assert gate.is_waiting(child_owner) and expired == []
    clock.t = gate.cool_until + 0.1
    gate.poke()
    ticket = await _admitted(child)
    assert ticket.counted and expired == []
    ticket.release()


@pytest.mark.asyncio
async def test_switched_off_the_gate_holds_nothing():
    clock = _Clock()
    gate = _gate(clock, enabled=False)
    gate.note_throttle()
    ticket = await await_until(
        asyncio.ensure_future(gate.admit(object(), KAS)), what="the gate admits"
    )
    assert ticket.counted


def test_the_gate_is_on_unless_the_config_turns_it_off(monkeypatch):
    from kiro_crew.config import live, load_memo
    from kiro_crew.config.sections_agent import AgentConfig

    assert AgentConfig().request_limit_gate is True
    # No config watcher in this process: the read goes through load_memo.
    monkeypatch.setattr(live, "snapshot", lambda: None)

    def read(value):
        def memoized(name, load, derive):
            if isinstance(value, Exception):
                raise value
            return value

        monkeypatch.setattr(load_memo, "memoized", memoized)
        rlg._config_cache.clear()
        return rlg.gate_enabled()

    assert read(OSError("config.json unreadable")) is True
    assert read("yes") is False
    assert read(False) is False
    assert read(True) is True


def test_a_gateway_reads_the_switch_from_the_watcher_snapshot(monkeypatch):
    from types import SimpleNamespace

    from kiro_crew.config import live, load_memo

    def no_disk(*_a, **_kw):
        raise AssertionError("admission must not load the config on the event loop")

    monkeypatch.setattr(load_memo, "memoized", no_disk)
    for value, enabled in ((True, True), (False, False), ("yes", False)):
        snap = SimpleNamespace(agent=SimpleNamespace(request_limit_gate=value))
        monkeypatch.setattr(live, "snapshot", lambda snap=snap: snap)
        rlg._config_cache.clear()
        assert rlg.gate_enabled() is enabled


@pytest.mark.asyncio
async def test_priority_comes_from_the_context():
    clock = _Clock()
    gate = _gate(clock)
    held = await _hold(gate, 4)
    gate.note_throttle()
    clock.t = gate.cool_until + 0.1

    async def typed_admit():
        rlg.set_task_priority(rlg.PRIORITY_INTERACTIVE)
        return await gate.admit(object(), KAS)

    ticket = await await_until(asyncio.ensure_future(typed_admit()), what="the gate admits")
    assert ticket.counted and gate.in_flight == 5
    for t in held:
        t.release()


@pytest.mark.asyncio
async def test_without_an_installed_gate_nothing_is_held_or_recorded():
    rlg.uninstall()
    rlg.note_throttle()
    ticket = await rlg.admit(object(), KAS)
    assert not ticket.counted and rlg.snapshot() is None
    assert rlg.cool_until_wall() is None and not rlg.active()


@pytest.mark.asyncio
async def test_an_admitted_block_releases_its_ticket_however_it_ends():
    gate = rlg.install(_gate(_Clock()))

    async def _stream():
        async with rlg.admitted(object(), KAS):
            yield 1
            yield 2

    try:
        async with rlg.admitted(object(), KAS) as ticket:
            assert ticket.counted and gate.in_flight == 1
        assert gate.in_flight == 0
        with pytest.raises(RuntimeError):
            async with rlg.admitted(object(), KAS):
                raise RuntimeError("the send failed")
        assert gate.in_flight == 0
        stream = _stream()
        assert await stream.__anext__() == 1 and gate.in_flight == 1
        await stream.aclose()
        assert gate.in_flight == 0
    finally:
        rlg.uninstall()


class _Throttle(Exception):
    user_rate_limit = True
    user_rate_limit_gated = True


@pytest.mark.asyncio
async def test_recovery_window_needs_an_active_gate(monkeypatch):
    monkeypatch.setattr(rlg, "gate_enabled", lambda: True)
    monkeypatch.setattr(rlg, "wait_secs", lambda: 900.0)  # flake-ok: a window read on a fixed now
    rlg.uninstall()
    assert not rlg.recovery_open(_Throttle(), 100.0, now=200.0)
    rlg.install(_gate(_Clock()))
    try:
        assert rlg.paces(_Throttle()) and not rlg.paces(Exception())
        assert rlg.recovery_open(_Throttle(), 100.0, now=200.0)
        assert not rlg.recovery_open(_Throttle(), 100.0, now=1001.0)
        assert not rlg.recovery_open(Exception(), 100.0, now=200.0)
        # No retry yet: the ladder starts with this throttle.
        assert rlg.recovery_open(_Throttle(), 0.0, now=200.0)
        assert rlg.recovery_left(0.0, now=200.0) == 900.0
    finally:
        rlg.uninstall()


@pytest.mark.asyncio
async def test_a_re_send_after_the_wait_is_not_open(monkeypatch):
    monkeypatch.setattr(rlg, "gate_enabled", lambda: True)
    monkeypatch.setattr(rlg, "wait_secs", lambda: 60.0)  # flake-ok: a window read on a fixed now
    rlg.install(_gate(_Clock()))
    try:
        assert rlg.recovery_left(100.0, now=130.0) == 30.0
        assert rlg.recovery_open(_Throttle(), 100.0, delay=29.0, now=130.0)
        assert not rlg.recovery_open(_Throttle(), 100.0, delay=30.0, now=130.0)
        assert not rlg.recovery_open(_Throttle(), 0.0, delay=60.0, now=130.0)
        assert rlg.recovery_left(100.0, now=500.0) == 0.0
    finally:
        rlg.uninstall()


@pytest.mark.asyncio
async def test_the_wait_watch_brackets_each_wait():
    clock = _Clock()
    gate = _gate(clock)
    calls: list[tuple] = []

    async def run() -> rlg.Ticket:
        rlg.set_task_wait_watch(
            lambda: calls.append(("queued",)), lambda ms: calls.append(("done", ms))
        )
        first = await gate.admit(object(), KAS)
        assert calls == [], "an admission that does not wait reports nothing"
        first.release()
        gate.note_throttle()
        return await gate.admit(object(), KAS)

    task = asyncio.create_task(run())
    await _settle()
    assert calls == [("queued",)]
    clock.t = gate.cool_until + 0.5
    gate.poke()
    await _admitted(task)
    assert calls[-1][0] == "done" and calls[-1][1] > 0 and len(calls) == 2


@pytest.mark.asyncio
async def test_the_cap_is_soft_after_a_long_hold():
    clock = _Clock()
    gate = _gate(clock)
    held = await _hold(gate, 4)
    gate.note_throttle()
    clock.t = gate.cool_until + 0.1
    task = asyncio.create_task(gate.admit(object(), KAS, rlg.PRIORITY_BACKGROUND))
    gate.poke()
    await _settle()
    assert not task.done(), "four in flight against a cap of two"
    clock.t += rlg.MAX_CAP_HOLD_SECS
    gate.poke()
    assert (await _admitted(task)).counted
    assert gate.in_flight == 5
    for t in held:
        t.release()


@pytest.mark.asyncio
async def test_a_long_hold_lifts_the_cap_but_keeps_the_spacing():
    clock = _Clock()
    gate = _gate(clock)
    held = await _hold(gate, 4)
    gate.note_throttle()
    clock.t = gate.cool_until + 0.1
    first = asyncio.create_task(gate.admit(object(), KAS, rlg.PRIORITY_BACKGROUND))
    second = asyncio.create_task(gate.admit(object(), KAS, rlg.PRIORITY_BACKGROUND))
    gate.poke()
    await _settle()
    assert not first.done() and not second.done(), "four in flight against a cap of two"
    clock.t += rlg.MAX_CAP_HOLD_SECS
    gate.poke()
    await _admitted(first)
    await _settle()
    assert not second.done(), "both are overdue, but the second start waits its spacing"
    clock.t += rlg.SPACING_SECS
    gate.poke()
    await _admitted(second)
    for t in held:
        t.release()


@pytest.mark.asyncio
async def test_a_typed_turn_queued_in_the_cool_down_goes_before_a_cron_queued_earlier():
    clock = _Clock()
    gate = _gate(clock)
    held = await _hold(gate, 4)
    gate.note_throttle()
    assert gate.limit == 2
    for _ in range(4):
        held.pop().release()
    order: list[str] = []

    async def start(name: str, level: int) -> None:
        held.append(await gate.admit(object(), KAS, level))
        order.append(name)

    cron = asyncio.create_task(start("cron", rlg.PRIORITY_NORMAL))
    await _settle()
    typed = asyncio.create_task(start("typed", rlg.PRIORITY_INTERACTIVE))
    await _settle()
    assert order == []
    clock.t = gate.cool_until + 0.1
    gate.poke()
    await await_until(asyncio.gather(cron, typed), what="both start")
    assert order == ["typed", "cron"]


@pytest.mark.asyncio
async def test_a_waiter_left_on_a_closed_loop_does_not_hold_the_queue():
    clock = _Clock()
    gate = _gate(clock)
    held = await _hold(gate, 4)
    gate.note_throttle()
    for _ in range(3):
        held.pop().release()
    dead = asyncio.new_event_loop()
    dead.close()
    with gate._lock:
        gate._waiters.append(
            rlg._Waiter(rlg.PRIORITY_NORMAL, 0, object(), dead, asyncio.Event(), clock.t)
        )
    clock.t = gate.cool_until + 0.1
    task = asyncio.create_task(gate.admit(object(), KAS, rlg.PRIORITY_BACKGROUND))
    gate.poke()
    assert (await _admitted(task)).counted
    assert gate.snapshot()["waiting"]["normal"] == 0


@pytest.mark.asyncio
async def test_switched_off_the_gate_records_a_throttle_without_announcing_a_cool_down(caplog):
    switch = {"on": False}
    clock = _Clock()
    gate = rlg.RequestLimitGate(
        clock=clock, wall=lambda: clock.t, rng=random.Random(7), enabled=lambda: switch["on"]
    )
    held = await _hold(gate, 4)
    with caplog.at_level("DEBUG", logger=rlg.__name__):
        gate.note_throttle()
    assert gate.throttles_total == 1
    warned = [r for r in caplog.records if r.name == rlg.__name__ and r.levelname == "WARNING"]
    assert warned == []
    assert any("the gate is off" in r.getMessage() for r in caplog.records)
    # Nothing was learned, so a gate turned on during the burst starts clean.
    assert gate.limit is None and gate.cool_remaining() == 0.0 and gate.streak == 0
    assert gate.last_throttle_at is None
    # The status line still says when it was.
    clock.t += 12
    assert gate.snapshot()["last_throttle_age_secs"] == 12
    switch["on"] = True
    assert gate.snapshot()["state"] == "open"
    for t in held:
        t.release()


@pytest.mark.asyncio
async def test_what_a_caller_binds_before_a_send_is_awaited_in_its_own_task_only():
    seen: list[str] = []

    async def take_off() -> None:
        seen.append("taken off")

    await rlg.before_send()
    rlg.going_out()
    token = rlg.bind(rlg.PRIORITY_NORMAL, send=(take_off, lambda: seen.append("going out")))
    try:
        await await_until(asyncio.create_task(rlg.before_send()), what="another task's prompt")
        assert seen == []
        await rlg.before_send()
        assert seen == ["taken off"]
        rlg.going_out()
        assert seen == ["taken off", "going out"]
    finally:
        rlg.unbind(token)
