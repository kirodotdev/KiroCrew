"""A background build never holds what a person's build needs while it waits for them.

While a person's turn is in its claim and prompt build, no new background build
starts (``cpu_lane.BACKGROUND_WIDTH_UNDER_PERSON``). A background build that took a
memory-admission slot and THEN waited for that person held one of the six slots the
person's own build waits for, so six worker builds and one person waited on each
other until the person's 60 s admission timeout failed the turn (1 conductor and 300 workers).
A background build takes its place first; the async gate's wait is bounded too.
"""

from __future__ import annotations

import asyncio
import contextvars

import pytest

from kiro_crew import cpu_lane, executors, limits_off
from kiro_crew.start_priority import StartPriority
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, default_timeout

#: These tests exercise the runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

#: More background builds than the admission has slots.
_QUEUED = executors._EMBED_ADMISSION_WIDTH + 2


@pytest.fixture(autouse=True)
def _gates(_floor_monkeypatch):
    _floor_monkeypatch.delenv(limits_off.ENV, raising=False)
    # No background build may go early at its bound here: the person must get a
    # slot because none is held, not because the waits ran out.
    _floor_monkeypatch.setattr(cpu_lane, "THREAD_HOLD_MAX_SECS", FALLBACK_TIMEOUT_SECS)


def _as(priority: StartPriority, coro_fn):
    def start():
        cpu_lane.set_priority(priority)
        return asyncio.ensure_future(coro_fn())

    return contextvars.copy_context().run(start)


async def _person_gets_a_slot_while(background) -> None:
    assert cpu_lane.person_turn_started()
    try:
        tasks = [_as(StartPriority.BACKGROUND, background) for _ in range(_QUEUED)]
        gate = cpu_lane._background_gate()
        # Every background build is parked: at the person gate (holding nothing) or,
        # before the fix, at the gate holding an admission slot.
        await async_wait_until(lambda: len(gate._waiters) == _QUEUED)

        async def person() -> None:
            slot = await executors.acquire_embed_admission(timeout=FALLBACK_TIMEOUT_SECS)
            slot.release()

        await asyncio.wait_for(_as(StartPriority.FOREGROUND, person), default_timeout())
    finally:
        cpu_lane.person_turn_ended()
    await asyncio.wait_for(asyncio.gather(*tasks), default_timeout())


@pytest.mark.asyncio
async def test_unreserved_background_builds_hold_no_slot_while_a_person_waits():
    """``run_in_embed_pool`` with no reservation: the place first, then the slot."""

    async def background() -> None:
        await executors.run_in_embed_pool(lambda: None)

    await _person_gets_a_slot_while(background)


@pytest.mark.asyncio
async def test_reserving_background_builds_hold_no_slot_while_a_person_waits():
    """``acquire_embed_admission`` (a turn build's reservation): the place first."""

    async def background() -> None:
        slot = await executors.acquire_embed_admission(timeout=FALLBACK_TIMEOUT_SECS)
        await executors.run_in_embed_pool(lambda: None, _admission_held=slot)

    await _person_gets_a_slot_while(background)


@pytest.mark.asyncio
async def test_a_background_build_waits_at_the_person_gate_no_longer_than_the_bound(
    monkeypatch,
):
    """The async gate's wait ends at ``THREAD_HOLD_MAX_SECS``, as a held thread call's
    does, so a person's work that ends up waiting on it is late, never stuck."""
    monkeypatch.setattr(cpu_lane, "THREAD_HOLD_MAX_SECS", 0)
    assert cpu_lane.person_turn_started()
    try:
        leave = await asyncio.wait_for(
            _as(StartPriority.BACKGROUND, cpu_lane.background_place), default_timeout()
        )
        leave()
    finally:
        cpu_lane.person_turn_ended()


@pytest.mark.asyncio
async def test_a_build_holding_a_reserved_slot_is_not_held_at_the_thread_gate():
    """Between its reservation and its build a turn does other thread calls (the
    preamble, the folder steering). Held at the thread gate, each one kept a slot a
    person's build waits for; the holder is not held until it hands the slot off."""
    cpu_lane.set_priority(StartPriority.BACKGROUND)
    assert cpu_lane.THREAD_GATE.background_now()
    slot = await executors.acquire_embed_admission(timeout=FALLBACK_TIMEOUT_SECS)
    try:
        assert not cpu_lane.THREAD_GATE.background_now()
    finally:
        slot.release()
    assert cpu_lane.THREAD_GATE.background_now()
