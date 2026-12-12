"""A Crew workflow run takes slots from the agent budget before it starts.

``WorkflowRunner.run`` takes one slot under ``agent_budget.workflow_run_key``, and
each step past the first takes its own as the run's child, behind a person's work.
The run is the child of the session that launched it, so a turn that waits on its
run lends it its slot rather than both waiting.
"""

from __future__ import annotations

import asyncio

import pytest

from kiro_crew.agent_budget import (
    AGENT_BUDGET,
    PRIORITY_PERSON,
    AgentBudget,
    workflow_run_key,
)
from kiro_crew.testing.wait import finished
from kiro_crew.workflows.runner import DEFAULT_BUDGET_WIDTH, WorkflowRunner

#: These tests exercise the runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


@pytest.fixture(autouse=True)
def _budget_reads_the_planted_free_memory(monkeypatch):
    """These cases plant the budget's free-memory reading, which it takes off a Mac only
    (``AgentBudget.limit``: a Mac's reading is never taken), so each runs as off a Mac."""
    from kiro_crew import platform_compat

    monkeypatch.setattr(platform_compat, "IS_MACOS", False)


NOW = "2026-10-28T00:00:00Z"
_WAIT = 5.0

_SCRIPT = 'META = {"name": "b"}\n' "async def workflow(ctx):\n" "    return await ctx.agent('hi')\n"


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


def _budget(monkeypatch, free: int) -> None:
    monkeypatch.setattr(AGENT_BUDGET, "_read_free", lambda: free)
    monkeypatch.setattr(AGENT_BUDGET, "_floor", 0)


@pytest.mark.asyncio
async def test_a_run_its_launching_turn_waits_on_runs_on_that_turn_s_slot(monkeypatch):
    """Budget full, and the one turn holding it waits on the run it launched: the
    run must start, or the turn and the run wait for each other."""
    _budget(monkeypatch, 1)
    await asyncio.create_task(AGENT_BUDGET.acquire("dashboard:launcher"))
    seen: list[bool] = []

    async def agent_fn(prompt: str, opts: dict):
        seen.append(AGENT_BUDGET.holds(workflow_run_key("wf_l")))
        return "ok"

    runner = WorkflowRunner(agent_fn=agent_fn, concurrency=4, audit=lambda *a, **k: None)
    res = await finished(
        runner.run(_SCRIPT, run_id="wf_l", now=NOW, session_key="dashboard:launcher"),
        'runner.run(_SCRIPT, run_id="wf_l", now=NOW, session_key="...',
    )
    assert res.ok, res.error
    assert seen == [True]
    assert AGENT_BUDGET.in_use == 1


@pytest.mark.asyncio
async def test_a_run_takes_what_is_free_and_waits_only_for_one_slot(monkeypatch):
    _budget(monkeypatch, 3)
    await asyncio.create_task(AGENT_BUDGET.acquire("dashboard:busy-1"))
    await asyncio.create_task(AGENT_BUDGET.acquire("dashboard:busy-2"))
    widths: list[int] = []

    async def agent_fn(prompt: str, opts: dict):
        widths.append(AGENT_BUDGET.in_use)
        return "ok"

    runner = WorkflowRunner(agent_fn=agent_fn, concurrency=4, audit=lambda *a, **k: None)
    res = await finished(
        runner.run(_SCRIPT, run_id="wf_b", now=NOW), 'runner.run(_SCRIPT, run_id="wf_b", now=NOW)'
    )
    assert res.ok, res.error
    # One slot was free: the run held it, not the four it asked for.
    assert widths == [3]
    assert not AGENT_BUDGET.holds(workflow_run_key("wf_b"))


@pytest.mark.asyncio
async def test_a_run_holds_one_slot_and_leaves_the_rest_for_people(monkeypatch):
    """D3 (final review): with no launcher holding a slot (a dashboard Run, a resume
    at startup) the run took up to its width at start, so at the budget floor a
    person's chat waited behind slots no step was using."""
    _budget(monkeypatch, 4)
    seen: list[tuple[int, bool]] = []
    person_admitted = asyncio.Event()

    async def agent_fn(prompt: str, opts: dict):
        person = asyncio.create_task(
            AGENT_BUDGET.acquire("dashboard:person", priority=PRIORITY_PERSON)
        )
        await finished(person, "person")
        person_admitted.set()
        seen.append((AGENT_BUDGET.in_use, AGENT_BUDGET.holds(workflow_run_key("wf_d"))))
        AGENT_BUDGET.release("dashboard:person")
        return "ok"

    runner = WorkflowRunner(agent_fn=agent_fn, audit=lambda *a, **k: None)
    res = await finished(
        runner.run(_SCRIPT, run_id="wf_d", now=NOW), 'runner.run(_SCRIPT, run_id="wf_d", now=NOW)'
    )
    assert res.ok, res.error
    assert person_admitted.is_set()
    assert seen == [(2, True)]
    assert DEFAULT_BUDGET_WIDTH == 16


@pytest.mark.asyncio
async def test_steps_up_to_the_width_run_on_the_reserved_slots():
    budget = AgentBudget(read_free=lambda: 2, floor=0)
    await budget.reserve(workflow_run_key("r"), 2)
    for n in range(3):
        budget.note_parent(f"wf:r:{n}", workflow_run_key("r"))
    await finished(budget.acquire("wf:r:0"), 'budget.acquire("wf:r:0")')
    await finished(budget.acquire("wf:r:1"), 'budget.acquire("wf:r:1")')
    assert budget.in_use == 2
    third = asyncio.create_task(budget.acquire("wf:r:2"))
    await _settle()
    assert not third.done()
    budget.release("wf:r:0")
    await finished(third, "third")
    assert budget.in_use == 2


@pytest.mark.asyncio
async def test_a_fan_out_past_its_cap_is_refused_not_cut_short():
    from kiro_crew.workflows.runner import MAX_FANOUT_ENTRIES

    script = (
        'META = {"name": "f"}\n'
        "async def workflow(ctx):\n"
        f"    return await ctx.parallel([ctx.agent('x') for _ in range({MAX_FANOUT_ENTRIES + 1})])\n"
    )
    calls: list[str] = []

    async def agent_fn(prompt: str, opts: dict):
        calls.append(prompt)
        return "ok"

    runner = WorkflowRunner(agent_fn=agent_fn, concurrency=4, audit=lambda *a, **k: None)
    res = await finished(
        runner.run(script, run_id="wf_f", now=NOW), 'runner.run(script, run_id="wf_f", now=NOW)'
    )
    assert not res.ok
    assert f"at most {MAX_FANOUT_ENTRIES} per call" in str(res.error)


@pytest.mark.asyncio
async def test_an_in_run_author_borrows_its_runs_slot(monkeypatch):
    """Budget full with the run's own slot: the author the run starts for its intent
    must borrow that slot, or the run waits on an author that waits on a slot."""
    import kiro_crew.workflows.service as svc_mod
    from kiro_crew.testing.wait import async_wait_until
    from kiro_crew.workflows.service import WorkflowService

    _budget(monkeypatch, 1)
    script = 'META = {"name": "a"}\n' "async def workflow(ctx):\n" "    return {'ok': True}\n"

    async def fake_stream(provider, message, **kw):
        return script

    monkeypatch.setattr(svc_mod, "stream_and_collect", fake_stream)
    seen: list[tuple[str | None, float]] = []

    class _Sessions:
        """Claims the budget the way ``SessionManager.get_or_create`` does."""

        async def get_or_create(self, key, **kw):
            parent = AGENT_BUDGET._parent_of(key)
            if parent is None:
                seen.append((None, AGENT_BUDGET.in_use))
                raise ValueError("no budget parent")  # not retried: no wait in line
            await AGENT_BUDGET.acquire(key)
            seen.append((AGENT_BUDGET._held[key].lender, AGENT_BUDGET.in_use))
            return object(), True, False

        def release(self, key, *, cleanup=False):
            AGENT_BUDGET.release(key)

        async def destroy(self, key):
            AGENT_BUDGET.release(key)

    svc = WorkflowService(sessions=_Sessions())
    out = await svc.start_from_intent("do a tiny thing")
    run_id = out["run_id"]

    def _done():
        status = svc.status(run_id)
        return status if status and status["status"] != "running" else None

    await async_wait_until(_done, describe=lambda: svc.status(run_id))
    # The author borrowed the run's slot: one slot in use, lent by the run.
    assert seen == [(workflow_run_key(run_id), 1)]
