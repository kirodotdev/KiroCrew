"""The agent budget's line says what holds it back, and says so while it waits.

The queued line names the holder: the learned cap with the agent turns in flight,
a throttle hold, or the width. While waiters remain, the existing re-check writes
at most one INFO line a minute with the count waiting and the holder, so a line
that drains slowly is visible in the log without a new timer.
"""

from __future__ import annotations

import asyncio
import logging

import pytest

from kiro_crew.agent_budget import PRIORITY_BACKGROUND, AgentBudget
from kiro_crew.testing.wait import finished

# The agent budget runs only with the Runtime Fabric preview on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_LOGGER = "kiro_crew.agent_budget"


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _budget(clock: _Clock) -> AgentBudget:
    return AgentBudget(read_free=lambda: 200, floor=0, clock=clock, cap_enabled=lambda: True)


async def _capped(budget: AgentBudget, clock: _Clock) -> None:
    """Two agent turns held and a cap of 2 learned: agent work waits (2 >= 2 - 1)."""
    for i in range(4):
        await finished(budget.acquire(f"h-{i}", priority=PRIORITY_BACKGROUND), "acquire")
    budget.note_throttle(key="h-0", per_account=True)  # cap 2
    budget.release("h-2")
    budget.release("h-3")


async def _queue(budget: AgentBudget, n: int) -> list[asyncio.Task[None]]:
    tasks = [
        asyncio.create_task(budget.acquire(f"w-{i}", priority=PRIORITY_BACKGROUND))
        for i in range(n)
    ]
    for _ in range(3):
        await asyncio.sleep(0)
    return tasks


def _done(budget: AgentBudget, tasks: list[asyncio.Task[None]]) -> None:
    for task in tasks:
        task.cancel()
    budget._reset_for_tests()


def _lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == _LOGGER]


@pytest.mark.asyncio
async def test_the_queued_line_names_the_learned_cap_and_the_turns_in_flight(caplog) -> None:
    clock = _Clock()
    budget = _budget(clock)
    await _capped(budget, clock)
    assert budget.learned_cap == 2

    with caplog.at_level(logging.INFO, logger=_LOGGER):
        tasks = await _queue(budget, 1)
    try:
        [line] = [m for m in _lines(caplog) if "queued" in m]
        assert line.startswith("agent budget: queued (in use 2 of ")
        assert line.endswith("held by learned cap 2 with 2 in flight")
    finally:
        _done(budget, tasks)


@pytest.mark.asyncio
async def test_the_queued_line_names_a_throttle_hold(caplog) -> None:
    clock = _Clock()
    budget = _budget(clock)
    budget.note_throttle()  # not per account: a hold of new agent turns

    with caplog.at_level(logging.INFO, logger=_LOGGER):
        tasks = await _queue(budget, 1)
    try:
        [line] = [m for m in _lines(caplog) if "queued" in m]
        assert line.endswith("held by a throttle hold")
    finally:
        _done(budget, tasks)


@pytest.mark.asyncio
async def test_the_recheck_logs_the_waiting_line_at_most_once_a_minute(caplog) -> None:
    clock = _Clock()
    budget = _budget(clock)
    await _capped(budget, clock)
    loop = asyncio.get_running_loop()
    tasks = await _queue(budget, 3)
    try:
        with caplog.at_level(logging.INFO, logger=_LOGGER):
            for step in (0.0, 30.0, 59.0, 60.0, 90.0, 120.0):
                clock.now = 1000.0 + step  # inside the cap's probe and lift windows
                budget._recheck(loop)
        waiting = [m for m in _lines(caplog) if "waiting, held by" in m]
        assert waiting == ["agent budget: 3 waiting, held by learned cap 2 with 2 in flight"] * 3
    finally:
        if budget._recheck_handle is not None:
            budget._recheck_handle.cancel()
        _done(budget, tasks)


@pytest.mark.asyncio
async def test_the_recheck_writes_nothing_with_no_waiter(caplog) -> None:
    clock = _Clock()
    budget = _budget(clock)
    loop = asyncio.get_running_loop()
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        budget._recheck(loop)
    assert [m for m in _lines(caplog) if "waiting, held by" in m] == []
    budget._reset_for_tests()
