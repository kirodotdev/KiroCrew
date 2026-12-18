"""A sub-agent start waiting in the agent budget's line is bounded as main bounds it.

Main ends a spawn the memory floor kept waiting past ``agent.subagent_queue_max_wait_secs``
with ``QUEUED_WAIT_EXPIRED_TEXT``, which its run reports to the parent. With the Runtime
Fabric on the budget's line replaces that wait, so its wait ends the same way: the run's
start raises main's text, and main's run failure tells the parent. 0 is no bound, as main.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from kiro_crew import agent_budget
from kiro_crew.subagent_wait_reasons import QUEUED_WAIT_EXPIRED_TEXT

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

#: Every wait in this file ends within this many seconds.
_CAP = 10.0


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
        # The test's own cap: a hold that ignores its bound fails here, never hangs.
        await asyncio.wait_for(hold(), _CAP)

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
        await asyncio.wait_for(task, _CAP)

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
