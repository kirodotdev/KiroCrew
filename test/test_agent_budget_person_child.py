"""A person's own sub-agents in the agent budget's line: ahead of automation, still agent work.

On a 16 GB host 400 dispatched workers filled the width (106) and a person's chat then
asked for 32 sub-agents: 1 started on its parent's slot and 31 waited behind every
worker that had queued earlier, aged into the children's class. A sub-agent a
person's own turn spawned (``PRIORITY_PERSON_CHILD``) now waits ahead of every other
child and of aged background work. It is agent work all the same: the learned cap and
a throttle hold it, it never overdraws, and its first borrows its parent's slot.
"""

from __future__ import annotations

import asyncio

import pytest

from kiro_crew import agent_budget
from kiro_crew.agent_budget import (
    PRIORITY_BACKGROUND,
    PRIORITY_CHILD,
    PRIORITY_CONDUCTOR,
    PRIORITY_PERSON,
    PRIORITY_PERSON_CHILD,
    AgentBudget,
)
from kiro_crew.testing.wait import async_wait_until, finished

#: These tests exercise the runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _budget(width: int, clock: _Clock | None = None, **kwargs) -> AgentBudget:
    """A budget whose width is *width* whatever is held: the machine's size binds."""
    return AgentBudget(
        read_free=lambda: 10**6,
        read_machine=lambda: width,
        memory_lifted=lambda: False,
        engine_shares=lambda: False,
        floor=0,
        clock=clock or _Clock(),
        **kwargs,
    )


async def _cancel(tasks) -> None:
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_a_persons_sub_agents_take_the_next_places_ahead_of_aged_workers():
    """The X4-16b shape: 106 wide, 400 workers, then 32 sub-agents of a person's turn.
    Each freed place goes to a sub-agent: the 2nd after 2 freed places (the borrower
    keeps the person's slot one over the line) and the 32nd after 32."""
    clock = _Clock()
    budget = _budget(106, clock)
    workers = [
        asyncio.create_task(budget.acquire(f"w{i}", priority=PRIORITY_BACKGROUND))
        for i in range(400)
    ]
    await async_wait_until(lambda: budget.state()["waiting"] == 294)
    clock.now += 13 * 60  # every waiting worker is past BACKGROUND_PROMOTE_SECS
    await finished(budget.acquire("person-chat", priority=PRIORITY_PERSON), "person turn")
    subs = []
    for i in range(32):
        budget.note_parent(f"subagent:s{i}", "person-chat")
        subs.append(
            asyncio.create_task(budget.acquire(f"subagent:s{i}", priority=PRIORITY_PERSON_CHILD))
        )
    await async_wait_until(lambda: budget.state()["waiting"] == 294 + 31)
    assert sum(t.done() for t in subs) == 1  # the borrower
    budget.release("person-chat")
    assert budget.in_use == 107  # the borrower keeps the slot over the line

    started_at: dict[int, int] = {}
    freed = 0
    while 32 not in started_at:
        holder = next(f"w{i}" for i in range(400) if budget.holds(f"w{i}"))
        budget.release(holder)
        freed += 1
        await asyncio.sleep(0)
        count = sum(t.done() for t in subs)
        started_at.setdefault(count, freed)
    assert started_at[2] == 2
    assert started_at[32] == 32
    await _cancel(workers + subs)


@pytest.mark.asyncio
async def test_aged_background_work_waits_behind_a_persons_sub_agent_and_ahead_of_a_child():
    clock = _Clock()
    budget = _budget(1, clock)
    await finished(budget.acquire("running"), "running")
    cron = asyncio.create_task(budget.acquire("cron", priority=PRIORITY_BACKGROUND))
    await async_wait_until(lambda: budget.state()["waiting"] == 1)
    clock.now += agent_budget.BACKGROUND_PROMOTE_SECS
    step = asyncio.create_task(budget.acquire("step", priority=PRIORITY_CHILD))
    mine = asyncio.create_task(budget.acquire("subagent:p", priority=PRIORITY_PERSON_CHILD))
    await async_wait_until(lambda: budget.state()["waiting"] == 3)
    budget.release("running")
    await finished(mine, "the person's sub-agent")
    assert not cron.done() and not step.done()
    budget.release("subagent:p")
    await finished(cron, "the aged cron turn")
    assert not step.done()
    await _cancel([step])


@pytest.mark.asyncio
async def test_a_persons_sub_agent_never_overdraws_and_counts_as_agent_work():
    budget = _budget(2)
    # A conductor's own turns fill it: no agent work, so the count is the sub-agent's.
    await finished(budget.acquire("a", priority=PRIORITY_CONDUCTOR), "a")
    await finished(budget.acquire("b", priority=PRIORITY_CONDUCTOR), "b")
    mine = asyncio.create_task(budget.acquire("subagent:p", priority=PRIORITY_PERSON_CHILD))
    await async_wait_until(lambda: budget.state()["waiting"] == 1)
    assert budget.overdrawn == 0 and not mine.done()
    assert budget.agent_in_flight == 0
    budget.release("a")
    await finished(mine, "the person's sub-agent")
    assert budget.agent_in_flight == 1


@pytest.mark.asyncio
async def test_the_first_borrows_its_parents_slot_as_a_child_does():
    budget = _budget(1)
    await finished(budget.acquire("person-chat", priority=PRIORITY_PERSON), "person turn")
    budget.note_parent("subagent:p", "person-chat")
    await finished(budget.acquire("subagent:p", priority=PRIORITY_PERSON_CHILD), "borrowed at once")
    assert budget.overdrawn == 0 and budget.in_use == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("priority", [PRIORITY_PERSON_CHILD, PRIORITY_CHILD])
async def test_a_throttle_hold_holds_a_persons_sub_agent_as_it_holds_a_child(priority):
    clock = _Clock()
    budget = _budget(64, clock)
    budget.note_throttle()
    held = asyncio.create_task(budget.acquire("subagent:p", priority=priority))
    await async_wait_until(lambda: budget.state()["waiting"] == 1)
    await finished(budget.acquire("conductor", priority=PRIORITY_CONDUCTOR), "conductor")
    assert not held.done()
    clock.now += agent_budget.THROTTLE_HOLD_SECS + 1
    budget._wake()
    await finished(held, "after the hold")


@pytest.mark.asyncio
@pytest.mark.parametrize("priority", [PRIORITY_PERSON_CHILD, PRIORITY_CHILD])
async def test_the_learned_cap_holds_a_persons_sub_agent_as_it_holds_a_child(priority):
    budget = _budget(64, cap_enabled=lambda: True)
    budget._grant("w", agent_budget._Held(1, agent=True))
    budget._grant("w2", agent_budget._Held(1, agent=True))
    budget.note_throttle(per_account=True, key="w")
    assert budget.learned_cap == 1
    held = asyncio.create_task(budget.acquire("subagent:p", priority=priority))
    await async_wait_until(lambda: budget.state()["waiting"] == 1)
    assert not held.done()
    await _cancel([held])


@pytest.mark.asyncio
async def test_a_persons_sub_agent_leaves_the_set_when_its_last_claim_ends():
    """``_forget`` drops the key: a continuation that later claims the same key as a
    plain child is not taken for a person's (its returns are not moved ahead)."""
    budget = _budget(4)
    await finished(budget.acquire("subagent:p", priority=PRIORITY_PERSON_CHILD), "acquire")
    assert "subagent:p" in budget._person_children
    budget.release("subagent:p")
    assert "subagent:p" not in budget._person_children


@pytest.mark.asyncio
async def test_a_cancelled_wait_leaves_the_set():
    budget = _budget(1)
    await finished(budget.acquire("running"), "running")
    waiting = asyncio.create_task(budget.acquire("subagent:p", priority=PRIORITY_PERSON_CHILD))
    await async_wait_until(lambda: budget.state()["waiting"] == 1)
    assert "subagent:p" in budget._person_children
    await _cancel([waiting])
    assert "subagent:p" not in budget._person_children


def _returning(budget: AgentBudget, clock: _Clock, keys: list[str]) -> list:
    """Park *keys* past PARK_SECS, then each comes back and its ``postToolUse`` list asks."""
    for key in keys:
        budget.note_in_tool(key, True)
    clock.now += agent_budget.PARK_SECS + 1
    out = []
    for key in keys:
        budget.note_in_tool(key, False, restart=True)
        out.append(budget.takes_return(key))
    return out


@pytest.mark.asyncio
@pytest.mark.parametrize("priority", [PRIORITY_PERSON_CHILD, PRIORITY_CHILD])
async def test_the_return_gate_holds_a_persons_sub_agent_as_it_holds_a_child(priority):
    """Back from a park under a learned cap it is held at its return, the person's
    pause holds it, and a stuck line lets it go: the same as any child."""
    clock = _Clock()
    budget = AgentBudget(read_free=lambda: 4000, floor=0, clock=clock, cap_enabled=lambda: True)
    keys = [f"subagent:s{i}" for i in range(3)]
    for key in keys:
        await finished(budget.acquire(key, priority=priority), "acquire")
    await finished(budget.acquire("w", priority=PRIORITY_BACKGROUND), "w")
    await finished(budget.acquire("p", priority=PRIORITY_PERSON), "p")
    budget.note_throttle(key="w", per_account=True)
    assert budget.learned_cap is not None
    futures = _returning(budget, clock, keys)
    assert all(f is not None and not f.done() for f in futures)
    budget.note_throttle(key="p", per_account=True)  # a person's pause begins
    budget.release("w")
    assert not any(f.done() for f in futures)
    clock.now += agent_budget.RETURN_HOLD_MAX_SECS
    budget._wake()  # the line counts as stuck: its front hold goes, once
    assert [f.done() for f in futures] == [True, False, False]
    for key, future in zip(keys, futures):
        budget.drop_return(key, future)


def _record():
    from kiro_crew.subagent_parts.run_record import SubagentInfo

    return SubagentInfo(id="r", task="t")


@pytest.mark.asyncio
async def test_the_latch_does_not_reach_a_task_or_callback_the_admission_started():
    """A run's task, a drain or an announce scheduled inside the admission runs after
    it returns: a record it builds then is not a person's."""
    loop = asyncio.get_running_loop()
    seen: dict[str, bool] = {}

    async def later() -> None:
        seen["task"] = _record().person_child

    def admit():
        seen["inside"] = _record().person_child
        task = loop.create_task(later())
        loop.call_soon(lambda: seen.__setitem__("callback", _record().person_child))
        return task

    task = agent_budget.admitting(True, admit)
    await task
    await asyncio.sleep(0)
    assert seen == {"inside": True, "task": False, "callback": False}
    assert _record().person_child is False


def test_the_latch_does_not_reach_another_thread():
    """The off-loop pump's thread, or any worker an admission hands work to, also one
    that copies the caller's context as ``asyncio.to_thread`` does."""
    import contextvars
    import threading
    from concurrent.futures import ThreadPoolExecutor

    seen: dict[str, bool] = {}

    def admit():
        seen["inside"] = _record().person_child
        worker = threading.Thread(target=lambda: seen.__setitem__("thread", _record().person_child))
        worker.start()
        worker.join(60)
        with ThreadPoolExecutor(1) as pool:
            copied = contextvars.copy_context()
            seen["copied"] = pool.submit(copied.run, lambda: _record().person_child).result(60)

    agent_budget.admitting(True, admit)
    assert seen == {"inside": True, "thread": False, "copied": False}


def test_a_nested_admission_gives_the_outer_latch_back():
    seen: list[bool] = []

    def inner():
        seen.append(_record().person_child)

    def outer():
        agent_budget.admitting(False, inner)
        seen.append(_record().person_child)

    agent_budget.admitting(True, outer)
    assert seen == [False, True]


def test_an_admission_that_raises_gives_the_latch_back():
    """A ``spawn_impl`` that raises inside a person's admission: every later record on
    this thread is plain again."""

    def admit():
        assert _record().person_child is True
        raise RuntimeError("the gate raised")

    with pytest.raises(RuntimeError):
        agent_budget.admitting(True, admit)
    assert _record().person_child is False
