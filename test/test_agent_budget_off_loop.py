"""The gateway's budget reads the host on a thread, never on its event loop.

A reading walks the mount table and the cgroup levels. With one kept, the line goes on from
it while the next is taken; a claim waits only for the first reading, or for one after an
idle time. Claims that wait for one reading share it and go on in the order they came.
"""

from __future__ import annotations

import asyncio
import threading

import pytest

from kiro_crew import agent_budget
from kiro_crew.agent_budget import AgentBudget
from kiro_crew.fabric_engine_capacity import LIMIT_TTL_SECS, STALE_SECS
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import await_until, finished

pytestmark = pytest.mark.usefixtures("runtime_fabric_on", "budget_reads_planted_memory")


class _Host:
    """Readers that note their thread and answer once :attr:`answer` is set."""

    def __init__(self, free: int = 10) -> None:
        self.free = free
        self.threads: list[int] = []
        self.answer = threading.Event()
        self.answer.set()

    def read_free(self) -> int:
        self.threads.append(threading.get_ident())
        self.answer.wait()
        return self.free

    def budget(self) -> AgentBudget:
        return AgentBudget(
            read_free=self.read_free, read_machine=lambda: 100, floor=0, read_off_loop=True
        )


@pytest.fixture
def clock(monkeypatch) -> ManualClock:
    clock = ManualClock()
    clock.install(monkeypatch, agent_budget)
    return clock


def _on_a_thread(read):
    """*read*, failing when the loop's own thread runs it."""
    loop_thread = threading.get_ident()

    def checked():
        assert threading.get_ident() != loop_thread, "the host was read on the loop"
        return read()

    return checked


async def _landed(budget: AgentBudget) -> None:
    assert budget._refreshing is not None
    await await_until(budget._refreshing, what="the reading")


@pytest.mark.asyncio
async def test_first_claims_share_one_reading_and_keep_their_order(clock):
    host = _Host(free=2)
    host.answer.clear()
    budget = host.budget()
    order: list[str] = []

    async def claim(key: str) -> None:
        await budget.acquire(key)
        order.append(key)

    claims = [asyncio.create_task(claim(key)) for key in ("a", "b", "c")]
    for _ in range(5):
        await asyncio.sleep(0)
    assert order == []  # the loop runs on while the host is read
    host.answer.set()
    await finished(asyncio.gather(*claims[:2]), "the two the reading has room for")
    assert order == ["a", "b"] and budget.state()["waiting"] == 1
    assert len(host.threads) == 1 and threading.get_ident() not in host.threads
    budget.release("a")
    await finished(claims[2], "the third")


@pytest.mark.asyncio
async def test_an_aged_reading_serves_until_the_next_lands_and_moves_the_line(clock):
    host = _Host(free=1)
    budget = host.budget()
    await finished(budget.acquire("a"), "the first claim")
    waiting = asyncio.create_task(budget.acquire("b"))
    for _ in range(5):
        await asyncio.sleep(0)
    assert not waiting.done()
    clock.advance(LIMIT_TTL_SECS + 1)
    host.free = 5
    host.answer.clear()
    before = budget.report()["read_age_s"]
    assert budget.limit() == 1 and budget.limit() == 1  # the last one, and one refresh
    assert before == LIMIT_TTL_SECS + 1
    host.answer.set()
    await finished(waiting, "the waiter the new reading has room for")
    assert len(host.threads) == 2 and threading.get_ident() not in host.threads


@pytest.mark.asyncio
async def test_a_claim_after_an_idle_time_is_not_granted_on_the_old_reading(clock):
    host = _Host(free=50)
    budget = host.budget()
    await finished(budget.acquire("a"), "the first claim")
    clock.advance(STALE_SECS + 1)
    host.free = 0  # another program took the memory meanwhile
    late = asyncio.create_task(budget.acquire("b"))
    for _ in range(5):
        await asyncio.sleep(0)
    await _landed(budget)
    for _ in range(5):
        await asyncio.sleep(0)
    assert not late.done()
    budget.release("a")
    late.cancel()
    await asyncio.gather(late, return_exceptions=True)


@pytest.mark.asyncio
async def test_a_status_read_never_reads_the_host_on_the_loop(monkeypatch):
    from kiro_crew.dashboard.handlers import spawn_resume

    host = _Host()
    budget = host.budget()
    monkeypatch.setattr(agent_budget, "AGENT_BUDGET", budget)
    report = spawn_resume._budget_report()
    assert report is not None and report["read_age_s"] is None
    await _landed(budget)
    assert spawn_resume._budget_report()["limit"] == 10
    assert threading.get_ident() not in host.threads


@pytest.mark.asyncio
async def test_the_spawn_gate_never_answers_from_a_missing_or_old_reading(clock, monkeypatch):
    """The gate lifts main's memory floor on this answer, so an unknown host must not."""
    from kiro_crew.fabric_engine_capacity import EngineCapacity

    available = [1.0]
    capacity = EngineCapacity(read_available_mb=lambda: available[0], read_critical_mb=lambda: 2.0)
    budget = AgentBudget(
        read_free=lambda: 0, read_machine=lambda: 100, capacity=capacity, read_off_loop=True
    )
    monkeypatch.setattr(budget, "_measure", _on_a_thread(budget._measure))
    for now_mb, low in ((3.0, False), (1.0, True), (3.0, False)):
        available[0] = now_mb
        assert budget.below_danger_line() is True  # unknown until the reading lands
        await budget.fresh_reading()
        await _landed(budget)  # a slow thread outlasts ``fresh_reading``'s own bound
        assert budget.below_danger_line() is low
        clock.advance(STALE_SECS + 1)


def test_off_a_loop_the_danger_line_is_read_on_the_spot():
    budget = _Host().budget()
    assert budget.below_danger_line() is False and budget._limit == 10


@pytest.mark.asyncio
async def test_a_stalled_reading_holds_no_message_past_the_bound(clock, monkeypatch):
    """The thread the readings share is stuck on another probe (a dead mount)."""
    from kiro_crew.fabric_engine_capacity import PRIORITY_PERSON

    monkeypatch.setattr(agent_budget, "READING_WAIT_SECS", 0.01)  # flake-ok: the bound under test
    host = _Host(free=50)
    host.answer.clear()
    budget = host.budget()
    try:
        # No reading at all: the floor, and never a lifted spawn floor.
        await finished(budget.acquire("chat", priority=PRIORITY_PERSON), "the first message")
        assert budget.limit() == budget._floor and budget.below_danger_line() is True
        monkeypatch.setattr(agent_budget, "READING_WAIT_SECS", 3600.0)  # flake-ok: never waited
        await finished(budget.acquire("chat", priority=PRIORITY_PERSON), "one to a running chat")
    finally:
        host.answer.set()
    await _landed(budget)
    assert budget.limit() > 40 and len(host.threads) == 1


@pytest.mark.asyncio
async def test_a_failed_reading_keeps_the_last_one(clock, monkeypatch):
    host = _Host()
    budget = host.budget()
    await finished(budget.acquire("a"), "the first claim")
    clock.advance(LIMIT_TTL_SECS + 1)

    def broken():
        raise OSError("no host")

    monkeypatch.setattr(budget, "_measure", broken)
    assert budget.limit() == 10
    await _landed(budget)
    assert budget.limit() == 10


def test_the_gateways_budget_reads_off_the_loop():
    assert agent_budget.AGENT_BUDGET._read_off_loop is True
