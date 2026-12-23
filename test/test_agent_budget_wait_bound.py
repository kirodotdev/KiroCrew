"""A sub-agent start waiting in the agent budget's line is bounded as main bounds it.

Main ends a spawn the memory floor kept waiting past ``agent.subagent_queue_max_wait_secs``
with ``QUEUED_WAIT_EXPIRED_TEXT``, which its run reports to the parent. With the Runtime
Fabric on the budget's line replaces that wait, so its wait ends the same way: the run's
start raises main's text, and main's run failure tells the parent. 0 is no bound, as main.
A throttle's hold on the account is no wait for memory: a claim it holds waits it out.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from kiro_crew import agent_budget
from kiro_crew.subagent_wait_reasons import QUEUED_WAIT_EXPIRED_TEXT
from kiro_crew.testing.wait import async_wait_until, await_until, finished

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


@pytest.fixture
def line(monkeypatch) -> list[str]:
    """A budget whose line never admits: every acquire waits until cancelled."""
    left: list[str] = []
    budget = agent_budget.AGENT_BUDGET

    async def acquire(key, **_kw):
        try:
            await asyncio.Event().wait()
        finally:
            left.append(key)

    monkeypatch.setattr(budget, "note_parent", lambda key, parent: None)
    monkeypatch.setattr(budget, "acquire", acquire)
    monkeypatch.setattr(budget, "release", lambda key: pytest.fail("released a claim never held"))
    return left


def test_a_wait_past_the_bound_ends_with_mains_text(line) -> None:
    async def hold() -> None:
        async with agent_budget.hold("subagent:a", parent="chat-1-1", bound=0.01):
            pytest.fail("admitted past a line that never admits")

    async def run() -> None:
        # A hold that ignores its bound fails here by name, never hangs.
        await finished(hold(), "the bounded hold")

    with pytest.raises(RuntimeError, match="not enough memory freed up in time") as exc:
        asyncio.run(run())

    assert str(exc.value) == QUEUED_WAIT_EXPIRED_TEXT
    assert line == ["subagent:a"]  # the waiter left the line


def test_no_bound_waits_as_main_does(monkeypatch) -> None:
    budget = agent_budget.AGENT_BUDGET
    granted = asyncio.Event()
    seen: list[str] = []

    async def acquire(key, **_kw):
        await granted.wait()

    monkeypatch.setattr(budget, "note_parent", lambda key, parent: None)
    monkeypatch.setattr(budget, "acquire", acquire)
    monkeypatch.setattr(budget, "release", lambda key: seen.append(key))

    async def run() -> None:
        async def body() -> None:
            async with agent_budget.hold("subagent:a", bound=0):
                seen.append("body")

        task = asyncio.ensure_future(body())
        await asyncio.sleep(0)
        assert not task.done()
        granted.set()
        await await_until(task, what="the admitted hold")

    asyncio.run(run())
    assert seen == ["body", "subagent:a"]


def test_a_runs_hold_takes_mains_bound(monkeypatch) -> None:
    from kiro_crew.subagent_manager.admission import start_backend

    seen: dict = {}
    monkeypatch.setattr(agent_budget, "hold", lambda key, **kw: seen.update(kw) or "held")
    manager = SimpleNamespace(
        _subagent_queue_max_wait_secs=1800, _get_parent_runtime=lambda parent: None
    )
    info = SimpleNamespace(person_child=False, start_backend=lambda backend: "kiro")

    assert start_backend.run_held(manager, info, "subagent:a", "chat-1-1") == "held"
    assert seen["bound"] == 1800


def _throttled(monkeypatch) -> tuple[agent_budget.AgentBudget, dict[str, float]]:
    """A budget with room for everyone whose account was just throttled."""
    clock = {"now": 1000.0}
    budget = agent_budget.AgentBudget(
        read_free=lambda: 200, read_machine=lambda: 4000, floor=0, clock=lambda: clock["now"]
    )
    budget.note_throttle(retry_after=60)
    monkeypatch.setattr(agent_budget, "AGENT_BUDGET", budget)
    return budget, clock


def _count_waits(monkeypatch) -> list[object]:
    """Every pass of the bound over a wait that is not over, as the wait itself reports it."""
    passes: list[object] = []
    real = asyncio.wait

    async def wait(tasks, **kw):
        done, pending = await real(tasks, **kw)
        if kw.get("timeout") and not done:
            passes.append(pending)
        return done, pending

    monkeypatch.setattr(agent_budget, "asyncio", SimpleNamespace(**{**vars(asyncio), "wait": wait}))
    return passes


def test_a_throttles_hold_outlasts_the_bound(monkeypatch) -> None:
    budget, clock = _throttled(monkeypatch)
    passes = _count_waits(monkeypatch)
    ran: list[bool] = []

    async def body() -> None:
        async with agent_budget.hold("subagent:a", bound=0.01):
            ran.append(True)

    async def run() -> None:
        await budget.fresh_reading()  # the short bound measures the wait in line alone
        task = asyncio.ensure_future(body())
        await async_wait_until(lambda: task.done() or len(passes) >= 2)
        assert not task.done(), "the bound for memory ended a wait for the account"
        clock["now"] += 120  # the hold is over
        budget._wake()
        await finished(task, "the held start")

    asyncio.run(run())
    assert ran == [True]
    assert budget.in_use == 0


def test_a_cancelled_hold_leaves_nothing_behind(monkeypatch) -> None:
    budget, clock = _throttled(monkeypatch)

    async def body() -> None:
        async with agent_budget.hold("subagent:a", bound=60):
            pytest.fail("ran after its cancel")

    async def run(granted: bool) -> None:
        task = asyncio.ensure_future(body())
        await async_wait_until(lambda: bool(budget._waiters))
        if granted:  # the grant and the cancel land in one pass of the loop
            clock["now"] += 120
            budget._wake()
            assert budget.in_use > 0
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert budget.in_use == 0 and not budget._waiters

    asyncio.run(run(False))
    asyncio.run(run(True))
