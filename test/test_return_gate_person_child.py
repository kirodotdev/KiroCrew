"""A person's own sub-agent's held return goes first among held returns.

The return gate holds a parked agent turn coming back while there is no room for it
and lets the holds go first come first served. With a fleet's returns held ahead of
it, a person's sub-agent (``PRIORITY_PERSON_CHILD``, the class its spawn latched)
waited behind every one of them. Its return now goes before every other held return;
among a person's sub-agents and among the rest the order stays first come first
served, and nothing else about the gate moves.
"""

from __future__ import annotations

import asyncio

import pytest

from kiro_crew.agent_budget import (
    PRIORITY_BACKGROUND,
    PRIORITY_CHILD,
    PRIORITY_PERSON_CHILD,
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


async def _capped_line(keys: list[tuple[str, int]]) -> tuple[AgentBudget, list]:
    """*keys* parked and coming back, in that order, under a learned cap of 1 with
    two counted turns (``c-0``, ``c-1``) running: every return is held. Returns the
    budget and each key's hold."""
    clock = _Clock()
    budget = AgentBudget(
        read_free=lambda: 4000,
        read_machine=lambda: 0,  # no machine ceiling: 1,000 claims fit
        floor=0,
        clock=clock,
        cap_enabled=lambda: True,
    )
    for key, priority in keys:
        await finished(budget.acquire(key, priority=priority), "acquire")
    for key, _priority in keys:
        budget.note_in_tool(key, True)
    clock.now += 31
    for key in ("c-0", "c-1"):
        await finished(budget.acquire(key), "acquire")
    budget.note_throttle(key="c-1", per_account=True)
    assert budget.learned_cap == 1
    holds = []
    for key, _priority in keys:
        budget.note_in_tool(key, False, restart=True)
        holds.append(budget.takes_return(key))
    assert all(h is not None and not h.done() for h in holds)
    return budget, holds


def _free_one(budget: AgentBudget) -> None:
    """End the two counted turns: one place frees under the cap of 1."""
    budget.release("c-0")
    budget.release("c-1")


@pytest.mark.asyncio
async def test_a_persons_sub_agents_return_goes_before_returns_held_earlier():
    keys = [(f"w-{i}", PRIORITY_BACKGROUND) for i in range(5)]
    budget, holds = await _capped_line(keys + [("subagent:p", PRIORITY_PERSON_CHILD)])
    _free_one(budget)
    assert holds[-1].done()
    assert not any(h.done() for h in holds[:-1])


@pytest.mark.asyncio
async def test_two_persons_sub_agents_keep_their_order_and_the_rest_theirs():
    keys = [
        ("w-0", PRIORITY_BACKGROUND),
        ("subagent:p1", PRIORITY_PERSON_CHILD),
        ("w-1", PRIORITY_BACKGROUND),
        ("subagent:p2", PRIORITY_PERSON_CHILD),
        ("w-2", PRIORITY_BACKGROUND),
    ]
    budget, holds = await _capped_line(keys)
    order = [k for k, _ in keys]
    held = dict(zip(order, holds))
    released: list[str] = []
    _free_one(budget)
    for _ in order:
        if released:
            budget.release(released[-1])  # the turn that went ends: the next place frees
        went = [k for k in order if held[k].done() and k not in released]
        assert len(went) == 1
        released.append(went[0])
    assert released == ["subagent:p1", "subagent:p2", "w-0", "w-1", "w-2"]


@pytest.mark.asyncio
async def test_a_plain_childs_return_is_not_moved_ahead():
    keys = [(f"w-{i}", PRIORITY_BACKGROUND) for i in range(3)]
    budget, holds = await _capped_line(keys + [("subagent:c", PRIORITY_CHILD)])
    _free_one(budget)
    assert holds[0].done()
    assert not any(h.done() for h in holds[1:])


@pytest.mark.asyncio
async def test_behind_a_thousand_held_returns_it_goes_at_the_first_free_place():
    """1,000 automated returns held, then a person's sub-agent's: first come first
    served it went after 1,000 releases; now none go before it."""
    keys = [(f"w-{i}", PRIORITY_BACKGROUND) for i in range(1000)]
    budget, holds = await _capped_line(keys + [("subagent:p", PRIORITY_PERSON_CHILD)])
    _free_one(budget)
    before = 0
    while not holds[-1].done():
        went = next(k for (k, _), h in zip(keys, holds) if h.done() and budget.holds(k))
        budget.release(went)
        before += 1
    assert before == 0


@pytest.mark.asyncio
async def test_an_off_cap_waiter_keeps_its_place():
    """A turn back from its own retry sleep (``off_cap``) shares the list: it keeps
    its place, and only the held return ahead of it moves back."""
    clock = _Clock()
    budget = AgentBudget(read_free=lambda: 64, floor=0, clock=clock, cap_enabled=lambda: True)
    for key, priority in (("w-0", PRIORITY_BACKGROUND), ("subagent:p", PRIORITY_PERSON_CHILD)):
        await finished(budget.acquire(key, priority=priority), "acquire")
        budget.note_in_tool(key, True)
    clock.now += 31
    for key in ("o", "c-0", "c-1"):
        await finished(budget.acquire(key), "acquire")
    budget.note_throttle(key="c-1", per_account=True)
    assert budget.learned_cap == 2  # three counted, halved: full at one in flight
    budget.note_in_tool("w-0", False, restart=True)
    first = budget.takes_return("w-0")

    async def retry_sleep() -> None:
        async with budget.off_cap("o"):
            pass

    sleeper = asyncio.create_task(retry_sleep())
    await async_wait_until(lambda: len(budget.capacity.throttle(ANYONE).resumers) == 2)
    budget.note_in_tool("subagent:p", False, restart=True)
    mine = budget.takes_return("subagent:p")
    assert first is not None and mine is not None
    assert [k for k, _ in budget.capacity.throttle(ANYONE).resumers] == ["subagent:p", "o", "w-0"]
    _free_one(budget)
    assert mine.done() and not sleeper.done() and not first.done()
    budget.release("subagent:p")
    await finished(sleeper, "the off_cap waiter, second")
    assert not first.done()
