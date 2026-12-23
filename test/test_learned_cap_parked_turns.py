"""A turn parked in a tool call does not count against the learned throttle cap.

An agent turn whose every open call has been parkable for ``PARK_SECS`` sends no
model request, so the cap stops counting it (``AgentBudget.note_in_tool``); it
counts again the moment its call ends. Parking and a retry sleep (``off_cap``) are
one state per held turn, moved by one function: every order of the two keeps the
count equal to the held turns that count.
"""

from __future__ import annotations

import asyncio
import random

import pytest

from kiro_crew.agent_budget import (
    PARK_SECS,
    PRIORITY_BACKGROUND,
    PRIORITY_CHILD,
    PRIORITY_CONDUCTOR,
    PRIORITY_PERSON,
    AgentBudget,
)
from kiro_crew.fabric_engine_capacity import ANYONE
from kiro_crew.testing.wait import async_wait_until, finished

#: These tests exercise the runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _budget(clock: _Clock, on: bool = True) -> AgentBudget:
    return AgentBudget(
        read_free=lambda: 200,
        read_machine=lambda: 4000,  # a machine of 4,000 slots, whatever this host has
        floor=0,
        clock=clock,
        cap_enabled=lambda: on,
    )


async def _hold(
    budget: AgentBudget, n: int, prefix: str = "w", priority: int = PRIORITY_BACKGROUND
):
    for i in range(n):
        await finished(budget.acquire(f"{prefix}-{i}", priority=priority), "acquire")


def _counted(budget: AgentBudget) -> int:
    """The held turns the cap counts, read off each turn's own state."""
    return sum(1 for held in budget._held.values() if held.counts)


def _check(budget: AgentBudget) -> None:
    assert budget.agent_in_flight == _counted(budget) >= 0
    assert budget.parked == sum(1 for held in budget._held.values() if held.parked) >= 0


async def _capped_at(budget: AgentBudget, clock: _Clock, n: int) -> int:
    """Hold *n* agent turns and teach a cap from one throttle; the cap."""
    await _hold(budget, n)
    budget.note_throttle(key="w-0", per_account=True)
    cap = budget.learned_cap
    assert cap is not None and cap < n
    return cap


@pytest.mark.asyncio
async def test_a_turn_parked_past_park_secs_frees_a_place_under_the_cap():
    clock = _Clock()
    budget = _budget(clock)
    cap = await _capped_at(budget, clock, 10)
    waiter = asyncio.create_task(budget.acquire("w-new", priority=PRIORITY_BACKGROUND))
    await async_wait_until(lambda: budget.state()["waiting"] == 1)
    for i in range(10 - cap + 2):
        budget.note_in_tool(f"w-{i}", True)
    clock.now += PARK_SECS - 1
    assert budget.agent_in_flight == 10 and not waiter.done()
    clock.now += 1
    assert budget.agent_in_flight == cap - 2 and budget.parked == 10 - cap + 2
    budget._wake()  # the line's next read: a release, an acquire, its recheck
    await finished(waiter, "waiter")
    _check(budget)


@pytest.mark.asyncio
async def test_the_line_s_own_recheck_admits_a_waiter_when_every_holder_parks(monkeypatch):
    """The stall shape, cured by nothing but the product's recheck timer: no hand
    wake, no read of the count, no acquire or release after the reports."""
    from kiro_crew import agent_budget

    monkeypatch.setattr(
        agent_budget, "LIMIT_TTL_SECS", 0.01
    )  # flake-ok: the recheck delay; the test waits on the waiter
    monkeypatch.setattr(
        agent_budget, "_RECHECK_MIN_SECS", 0.01
    )  # flake-ok: the recheck delay; the test waits on the waiter
    clock = _Clock()
    budget = _budget(clock)
    await _capped_at(budget, clock, 10)
    waiter = asyncio.create_task(budget.acquire("w-new", priority=PRIORITY_BACKGROUND))
    await async_wait_until(lambda: budget.state()["waiting"] == 1)
    for i in range(10):
        budget.note_in_tool(f"w-{i}", True)
    clock.now += PARK_SECS
    await finished(waiter, "the waiter, admitted by the recheck timer alone")
    assert budget.holds("w-new")


@pytest.mark.asyncio
async def test_a_returning_turn_counts_again_at_once_even_over_the_cap():
    clock = _Clock()
    budget = _budget(clock)
    cap = await _capped_at(budget, clock, 10)
    for i in range(10):
        budget.note_in_tool(f"w-{i}", True)
    clock.now += PARK_SECS
    assert budget.agent_in_flight == 0
    for i in range(10):
        budget.note_in_tool(f"w-{i}", False)
    assert budget.agent_in_flight == 10 > cap and budget.parked == 0
    waiter = asyncio.create_task(budget.acquire("w-new", priority=PRIORITY_BACKGROUND))
    await async_wait_until(lambda: budget.state()["waiting"] == 1)
    assert not waiter.done()
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    _check(budget)


@pytest.mark.asyncio
async def test_a_status_read_counts_a_due_park_and_parks_nothing():
    """A status read runs on worker threads too, and only the loop may park a turn: a read
    that raced the call's end would mark a turn parked that is running again."""
    clock = _Clock()
    budget = _budget(clock)
    await _hold(budget, 3)
    budget.note_in_tool("w-0", True)
    clock.now += PARK_SECS
    state = budget.learned_cap_state()
    assert (state["agent_in_flight"], state["parked"]) == (2, 1)
    assert "w-0" in budget._in_tool and not budget._held["w-0"].parked
    assert (budget.agent_in_flight, budget.parked) == (2, 1)  # the loop's read parks it
    state = budget.learned_cap_state()
    assert (state["agent_in_flight"], state["parked"]) == (2, 1)


@pytest.mark.asyncio
async def test_a_dispatch_restarts_the_wait():
    clock = _Clock()
    budget = _budget(clock)
    await _hold(budget, 1)
    budget.note_in_tool("w-0", True)
    clock.now += PARK_SECS - 1
    budget.note_in_tool("w-0", True, restart=True)
    clock.now += PARK_SECS - 1
    assert budget.parked == 0
    clock.now += 1
    assert budget.parked == 1
    budget.note_in_tool("w-0", True, restart=True)
    assert budget.parked == 0 and budget.agent_in_flight == 1


@pytest.mark.asyncio
async def test_park_return_end_and_park_end_and_park_prompt_clear():
    clock = _Clock()
    budget = _budget(clock)
    await _hold(budget, 3)
    for key in ("w-0", "w-1", "w-2"):
        budget.note_in_tool(key, True)
    clock.now += PARK_SECS
    assert budget.agent_in_flight == 0 and budget.parked == 3
    budget.note_in_tool("w-0", False)  # return
    budget.release("w-0")  # end
    budget.release("w-1")  # park, end
    budget.note_in_tool("w-2", False)  # park, the next prompt's clear
    assert budget.agent_in_flight == 1 and budget.parked == 0
    budget.release("w-2")
    assert budget.agent_in_flight == 0 and budget._in_tool == {}
    _check(budget)


@pytest.mark.asyncio
async def test_park_then_retry_sleep_and_retry_sleep_then_park():
    clock = _Clock()
    budget = _budget(clock)
    await _capped_at(budget, clock, 4)
    # Park, then a retry sleep: the sleep changes no count, and on waking it stays parked.
    budget.note_in_tool("w-0", True)
    clock.now += PARK_SECS
    assert budget.parked == 1 and budget.agent_in_flight == 3
    async with budget.off_cap("w-0"):
        assert budget.agent_in_flight == 3
    assert budget.agent_in_flight == 3 and budget.parked == 1
    budget.note_in_tool("w-0", False)
    assert budget.agent_in_flight == 4
    # A retry sleep, then park inside it: on waking it is still parked, not counted.
    async with budget.off_cap("w-1"):
        assert budget.agent_in_flight == 3
        budget.note_in_tool("w-1", True)
        clock.now += PARK_SECS
        assert budget.agent_in_flight == 3 and budget.parked == 1
    assert budget.agent_in_flight == 3
    budget.note_in_tool("w-1", False)
    assert budget.agent_in_flight == 4 and budget.parked == 0
    _check(budget)


@pytest.mark.asyncio
async def test_a_throttle_on_a_parked_turn_cuts_from_the_turns_that_count():
    clock = _Clock()
    budget = _budget(clock)
    await _hold(budget, 10)
    for i in range(6):
        budget.note_in_tool(f"w-{i}", True)
    clock.now += PARK_SECS
    budget.note_throttle(key="w-0", per_account=True)
    # Four turns count, the parked one that was named among none of them: half of 4.
    assert budget.learned_cap == 2
    _check(budget)


@pytest.mark.asyncio
async def test_with_no_cap_parking_is_tracked_and_admission_is_unchanged():
    clock = _Clock()
    budget = _budget(clock)
    await _hold(budget, 150)
    for i in range(100):
        budget.note_in_tool(f"w-{i}", True)
    clock.now += PARK_SECS
    assert budget.learned_cap is None and budget.parked == 100
    await _hold(budget, 50, prefix="x")
    assert budget.state()["waiting"] == 0 and budget.in_use == 200
    # The first throttle's base is the turns that count: 100 of 200 held.
    budget.note_throttle(key="x-0", per_account=True)
    assert budget.learned_cap == 50


@pytest.mark.asyncio
async def test_with_the_setting_off_nothing_is_tracked():
    clock = _Clock()
    budget = _budget(clock, on=False)
    await _hold(budget, 3)
    budget.note_in_tool("w-0", True)
    clock.now += PARK_SECS
    assert budget.parked == 0 and budget.agent_in_flight == 3 and budget._in_tool == {}
    assert budget.learned_cap_state()["park_unknown_keys"] == 0


@pytest.mark.asyncio
async def test_a_person_and_a_conductor_are_never_touched():
    clock = _Clock()
    budget = _budget(clock)
    await finished(budget.acquire("person", priority=PRIORITY_PERSON), "person")
    await finished(budget.acquire("cond", priority=PRIORITY_CONDUCTOR), "cond")
    budget.note_in_tool("person", True)
    budget.note_in_tool("cond", True)
    clock.now += PARK_SECS
    assert budget.parked == 0 and budget.agent_in_flight == 0
    assert not budget._held["person"].parked and not budget._held["cond"].parked


@pytest.mark.asyncio
async def test_a_parkable_report_for_a_key_with_no_slot_is_counted_and_changes_nothing():
    clock = _Clock()
    budget = _budget(clock)
    await _hold(budget, 1)
    budget.note_in_tool("dashboard:nobody", True)
    budget.note_in_tool("", True)
    clock.now += PARK_SECS
    state = budget.learned_cap_state()
    # A handle with no key (a ``_bg`` one-liner's) holds no slot by design.
    assert state["park_unknown_keys"] == 1 and state["parked"] == 0
    assert state["agent_in_flight"] == 1


@pytest.mark.asyncio
async def test_a_legacy_slack_key_reaches_its_canonical_slot():
    clock = _Clock()
    budget = _budget(clock)
    await finished(budget.acquire("slack:1700000000.123456", priority=PRIORITY_CHILD), "acq")
    budget.note_in_tool("1700000000.123456", True)
    clock.now += PARK_SECS
    assert budget.parked == 1 and budget.learned_cap_state()["park_unknown_keys"] == 0


@pytest.mark.asyncio
async def test_a_random_sequence_keeps_the_count_equal_to_the_turns_that_count():
    rng = random.Random(20261129)
    clock = _Clock()
    budget = _budget(clock)
    keys = [f"w-{i}" for i in range(12)]
    held: set[str] = set()
    sleeping: dict[str, object] = {}
    queued: dict[str, asyncio.Task[None]] = {}
    seen = {"parked": 0, "both": 0, "waited": 0, "queued": 0}
    for step in range(3000):
        key = rng.choice(keys)
        op = rng.randrange(8)
        cap = budget.learned_cap
        admits = cap is None or (
            budget.agent_in_flight < max(1, cap - 1)
            and not budget.capacity.throttle(ANYONE).resumers
        )
        if op == 0 and key not in held and key not in queued and admits:
            await finished(budget.acquire(key, priority=PRIORITY_CHILD), "acquire")
            held.add(key)
        elif op == 0 and key not in held and key not in queued:
            # Past the cap: new work waits in line while holders park and return.
            queued[key] = asyncio.ensure_future(budget.acquire(key, priority=PRIORITY_CHILD))
            await async_wait_until(
                lambda: queued[key].done() or any(w.key == key for w in budget._waiters)
            )
        elif op == 1 and key in held and key not in sleeping:
            budget.release(key)
            held.discard(key)
        elif op == 2:
            budget.note_in_tool(key, True, restart=rng.random() < 0.3)
        elif op == 3:
            budget.note_in_tool(key, False)
        elif op == 4:
            clock.now += rng.choice((1.0, PARK_SECS / 2, PARK_SECS))
        elif op == 5 and key in held and key not in sleeping:
            if budget.learned_cap is None:
                budget.note_throttle(key=key, per_account=True)
            ctx = budget.off_cap(key)
            await ctx.__aenter__()
            sleeping[key] = ctx
        elif op == 6 and key in sleeping and not isinstance(sleeping[key], asyncio.Future):
            # Waking: past a full cap it waits in line until the count falls.
            waking = asyncio.ensure_future(sleeping.pop(key).__aexit__(None, None, None))
            await async_wait_until(
                lambda: waking.done()
                or any(k == key for k, _ in budget.capacity.throttle(ANYONE).resumers)
            )
            if not waking.done():
                sleeping[key] = waking
        elif op == 7 and budget.learned_cap is not None and rng.random() < 0.05:
            budget.note_throttle(key=key, per_account=True)
        _check(budget)
        seen["parked"] += budget.parked > 0
        seen["both"] += any(h.parked and h.retrying for h in budget._held.values())
        seen["waited"] += bool(budget.capacity.throttle(ANYONE).resumers)
        budget._wake()  # what the line's recheck does while work waits
        await asyncio.sleep(0)
        for k in [k for k, t in queued.items() if t.done()]:
            queued.pop(k).result()
            held.add(k)
        _check(budget)
        seen["queued"] += bool(budget._waiters)
        for k in [
            k for k, ctx in sleeping.items() if isinstance(ctx, asyncio.Future) and ctx.done()
        ]:
            sleeping.pop(k).result()
    assert all(seen.values()), seen  # every state, and their overlap, was reached
    budget.capacity.throttle(ANYONE).learned = None  # no cap: every sleeper and waiter goes at once
    budget._wake()
    for k, t in queued.items():
        await finished(t, "queued")
        held.add(k)
    for ctx in sleeping.values():
        if isinstance(ctx, asyncio.Future):
            await finished(ctx, "wake")
        else:
            await finished(ctx.__aexit__(None, None, None), "wake")
    for key in held:
        budget.release(key)
    assert budget.agent_in_flight == 0 and budget.parked == 0 and budget._in_tool == {}


def test_resource_status_shows_parked_turns_beside_the_count():
    from kiro_crew.resource_status import adaptive_summary_lines

    state = {
        "enabled": True,
        "learned_throttle_cap": {
            "cap": 44,
            "agent_in_flight": 20,
            "parked": 900,
            "park_unknown_keys": 3,
        },
    }
    line = next(x for x in adaptive_summary_lines(state) if "Learned throttle cap" in x)
    assert "agent turns in flight: 20" in line and "parked in a tool call: 900" in line
    assert "park reports for unknown sessions: 3" in line
    state["learned_throttle_cap"] = {"cap": 44, "agent_in_flight": 20, "parked": 0}
    line = next(x for x in adaptive_summary_lines(state) if "Learned throttle cap" in x)
    assert "parked" not in line and "unknown" not in line


def test_the_park_window_is_the_learned_caps_clean_window():
    from kiro_crew.adaptive.policy import DEFAULT_INCREASE_CLEAN_SECS

    assert PARK_SECS == DEFAULT_INCREASE_CLEAN_SECS


@pytest.mark.parametrize("priority", [PRIORITY_PERSON, PRIORITY_CONDUCTOR])
def test_a_turn_that_joins_a_pre_warms_slot_is_not_agent_work(priority) -> None:
    """A chat's pre-warm holds its slot when the person's message comes: the turn is theirs,
    so the cap does not count it and the place it leaves goes to waiting agent work."""

    async def run() -> None:
        clock = _Clock()
        budget = _budget(clock)
        await finished(budget.acquire("chat", priority=PRIORITY_BACKGROUND), "the pre-warm")
        assert budget.agent_in_flight == 1
        await finished(budget.acquire("chat", priority=PRIORITY_BACKGROUND), "a second claim")
        assert budget.agent_in_flight == 1
        await finished(budget.acquire("chat", priority=priority), "the turn")
        _check(budget)
        assert budget.agent_in_flight == 0
        for _ in range(3):
            budget.release("chat")
        _check(budget)
        assert budget.in_use == 0

    asyncio.run(run())


def test_the_place_a_persons_turn_leaves_goes_to_waiting_agent_work() -> None:
    async def run() -> None:
        clock = _Clock()
        budget = _budget(clock)
        cap = await _capped_at(budget, clock, 8)
        waiting = asyncio.ensure_future(budget.acquire("late", priority=PRIORITY_BACKGROUND))
        await async_wait_until(lambda: bool(budget._waiters))
        # Down to the last count that still holds the line.
        for i in range(8 - max(1, cap - 1)):
            budget.release(f"w-{7 - i}")
        assert not waiting.done() and budget._waiters
        await finished(budget.acquire("w-0", priority=PRIORITY_PERSON), "the person's turn")
        await finished(waiting, "the agent work that waited")
        _check(budget)

    asyncio.run(run())
