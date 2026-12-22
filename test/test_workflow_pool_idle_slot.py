"""An idle workflow pool worker holds no agent-budget slot.

Final review D2: a pool worker claimed its slot at start and kept it while idle
until the run ended. With the budget at its floor, the run's idle workers held
every slot the run could lend, and a worker of another agent, model, cwd or effort
(a new sub-pool, which the run was waiting on) queued forever. A worker now gives
its slot back after each task and claims it again for the next.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from kiro_crew import agent_budget
from kiro_crew.agent_budget import MIN_SLOTS, AgentBudget, workflow_run_key
from kiro_crew.testing.wait import finished
from kiro_crew.workflows import agent_exec, agent_pool

_WAIT = 5.0


class _Provider:
    def set_delete_delay(self, _secs: int) -> None:
        pass


class _Sessions:
    """``get_or_create`` and ``release`` claim and end the slot, as SessionManager does."""

    def __init__(self, budget: AgentBudget) -> None:
        self.budget = budget

    async def get_or_create(self, key: str, **_kw: Any) -> tuple[Any, bool, bool]:
        await self.budget.acquire(key)
        return _Provider(), True, False

    def get_provider(self, _key: str) -> None:
        return None

    def release(self, key: str) -> None:
        self.budget.release(key)

    async def destroy(self, key: str) -> None:
        pass


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


@pytest.mark.asyncio
# The give-back is the fabric's: off has no budget.
@pytest.mark.usefixtures("runtime_fabric_on", "budget_reads_planted_memory")
async def test_idle_pool_workers_leave_room_for_a_worker_of_another_identity(monkeypatch):
    budget = AgentBudget(read_free=lambda: 0)  # at the memory floor
    monkeypatch.setattr(agent_budget, "AGENT_BUDGET", budget)  # read by workflow_memory_fabric
    monkeypatch.setattr(agent_pool._WorkflowSessionWorker, "_configured_delete_delay", _zero)
    monkeypatch.setattr(agent_pool, "publish_turn_identity", _nothing)
    monkeypatch.setattr(agent_pool, "wait_for_declared_mcp", _nothing)
    monkeypatch.setattr(agent_exec, "persist_step_usage_row", _nothing)
    monkeypatch.setattr(agent_pool, "_run_step", _answer)
    run = workflow_run_key("r1")
    await budget.reserve(run, 16)
    sessions = _Sessions(budget)

    def worker(wid: int) -> agent_pool._WorkflowSessionWorker:
        key = f"wf-pool:r1:{wid}"
        budget.note_parent(key, run)
        w = agent_pool._WorkflowSessionWorker(sessions, key=key, agent=None, model=None, cwd=None)
        w._budget_parent = run  # what build_pooled_agent_fn's factory passes
        return w

    pool = [worker(i) for i in range(MIN_SLOTS)]
    for w in pool:
        assert await finished(w.send_message("task"), 'w.send_message("task")') == "ok"
    assert budget.in_use <= MIN_SLOTS and not any(budget.holds(w._key) for w in pool)

    other = worker(MIN_SLOTS)
    assert await finished(other.send_message("task"), 'other.send_message("task")') == "ok"

    # An idle worker claims again for its next task, and its shutdown leaves nothing held.
    assert await finished(pool[0].send_message("again"), 'pool[0].send_message("again")') == "ok"
    for w in [*pool, other]:
        await w.shutdown()
    budget.release(run)
    await _settle()
    assert budget.in_use == 0 and budget.state()["waiting"] == 0


class _ResettingSessions(_Sessions):
    """A provider with no ``new_conversation``: every reuse takes the hard reset."""

    async def run_identity_check(self) -> None:
        pass

    async def reset(self, key: str, **_kw: Any) -> None:
        self.budget.release(key)


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on", "budget_reads_planted_memory")
async def test_a_hard_reset_restarts_on_the_runs_slot(monkeypatch):
    """Giving the slot back drops the worker's link to its run; the restart that
    re-enters ``start`` borrows the run's slot again instead of queueing for one."""
    budget = AgentBudget(read_free=lambda: 0)  # at the memory floor
    monkeypatch.setattr(agent_budget, "AGENT_BUDGET", budget)
    monkeypatch.setattr(agent_pool._WorkflowSessionWorker, "_configured_delete_delay", _zero)
    monkeypatch.setattr(agent_pool, "publish_turn_identity", _nothing)
    monkeypatch.setattr(agent_pool, "wait_for_declared_mcp", _nothing)
    monkeypatch.setattr(agent_exec, "persist_step_usage_row", _nothing)
    monkeypatch.setattr(agent_pool, "_run_step", _answer)
    run = workflow_run_key("r1")
    await budget.reserve(run, 16)  # the run holds every slot there is
    key = "wf-pool:r1:0"
    budget.note_parent(key, run)  # what build_pooled_agent_fn's factory notes
    w = agent_pool._WorkflowSessionWorker(
        _ResettingSessions(budget), key=key, agent=None, model=None, cwd=None, budget_parent=run
    )
    assert await finished(w.send_message("task"), 'w.send_message("task")') == "ok"

    await finished(w.reset(), "w.reset()")

    assert budget.holds(key)
    await w.shutdown()
    budget.release(run)


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on", "budget_reads_planted_memory")
async def test_a_step_placed_on_its_chats_process_keeps_its_run_link():
    """A step opened on its chat's engine process (``claims_fabric.open_task_session``)
    notes the chat as its parent; a step its run already holds stays the run's child,
    so its start borrows the run's slot instead of queueing for one of its own."""
    budget = AgentBudget(read_free=lambda: 0)  # at the memory floor
    run = workflow_run_key("r1")
    await budget.reserve(run, 16)  # the run holds every slot there is
    key = "wf-pool:r1:0"
    budget.note_parent(key, run)  # the pool's factory (note_run_child) or a reset's relink
    budget.note_parent(key, "dashboard:chat-a")  # open_task_session, placed on the chat

    await finished(budget.acquire(key), "budget.acquire(key)")

    assert budget.holds(key)
    budget.release(key)
    budget.release(run)


async def _zero(_self: Any) -> int:
    return 0


async def _answer(*_a: Any, **_kw: Any) -> str:
    return "ok"


async def _nothing(*_a: Any, **_kw: Any) -> None:
    return None
