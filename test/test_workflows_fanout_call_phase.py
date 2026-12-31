"""A fan-out call is filed under the phase its own branch set before the call.

Each branch of the scripts below sets a phase with ``ctx.phase`` and then awaits
``ctx.agent``. A run the service starts always has an execution guard, and
``ctx.agent`` awaits that guard, so every branch has set its phase before any call
resumes. The call is recorded under the phase current when it started, and the
model is handed that phase in ``opts["phase"]``.

The first four tests fail without the change; the ``control`` tests pass either way.
The model is a stub; nothing here depends on a clock.
"""

from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable, Optional

import pytest
from test_workflows_service import FakeSessions, _wait_terminal

import kiro_crew.workflows.service as svc_mod
from kiro_crew.workflows.runner import WorkflowRunner
from kiro_crew.workflows.service import WorkflowService

pytestmark = pytest.mark.asyncio

NOW = "2026-01-01T00:00:00Z"
NAMES = ("a", "b", "c")
EXPECTED = [("a", "review a", 1), ("b", "review b", 2), ("c", "review c", 3)]

PARALLEL_SRC = """META = {"name": "per-file", "description": "d", "phases": []}
async def workflow(ctx):
    async def review(name):
        ctx.phase("review " + name)
        return await ctx.agent("review the file " + name, label=name)
    return await ctx.parallel([lambda n=n: review(n) for n in ["a", "b", "c"]])
"""

PIPELINE_SRC = """META = {"name": "per-file", "description": "d", "phases": []}
async def workflow(ctx):
    async def stage(name):
        ctx.phase("review " + name)
        return await ctx.agent("review the file " + name, label=name)
    return await ctx.pipeline(["a", "b", "c"], stage)
"""

OWN_PHASE_SRC = """META = {"name": "own", "description": "d", "phases": []}
async def workflow(ctx):
    async def review(name):
        ctx.phase("review " + name)
        return await ctx.agent("review the file " + name, label=name, phase="own")
    return await ctx.parallel([lambda n=n: review(n) for n in ["a", "b", "c"]])
"""

SEQUENTIAL_SRC = """META = {"name": "seq", "description": "d", "phases": []}
async def workflow(ctx):
    await ctx.agent("before any phase", label="zero")
    ctx.phase("review a")
    await ctx.agent("first", label="a")
    ctx.phase("review b")
    await ctx.agent("second", label="b")
    return "done"
"""

SINGLE_CALL_SRC = """META = {"name": "one", "description": "d", "phases": []}
async def workflow(ctx):
    return await ctx.agent("one call", label="only")
"""

Guard = Optional[Callable[[], Awaitable[None]]]


class _Model:
    """Stub model: records the phase each call is handed."""

    def __init__(self) -> None:
        self.phases: dict[str, str] = {}

    async def __call__(self, prompt: str, opts: dict[str, Any]) -> str:
        self.phases[opts["label"]] = opts["phase"]
        await asyncio.sleep(0)
        return "ok"


async def _yield_once() -> None:
    await asyncio.sleep(0)


async def _refuse() -> None:
    raise RuntimeError("guard refuses")


def _calls(events) -> list[tuple[str, str, int]]:
    return [
        (e.data["label"], e.data["phase"], e.data["phase_index"])
        for e in events
        if e.type == "agent_started"
    ]


def _calls_by_label(events) -> list[tuple[str, str, int]]:
    # A service run's guard ends on a worker thread, so the calls of one
    # fan-out may start in any order: compare them by label.
    return sorted(_calls(events))


async def _run_runner(source: str, model: _Model, guard: Guard):
    runner = WorkflowRunner(agent_fn=model, execution_guard=guard)
    return await runner.run(source, run_id="p", now=NOW)


async def _run_service(monkeypatch, source: str, model: _Model):
    monkeypatch.setattr(svc_mod, "build_agent_fn", lambda sessions, **kw: model)
    svc = WorkflowService(sessions=FakeSessions([]), persist=False, pool_agents=False)
    started = await svc.start(source, name="", args={}, author="s", session_key="s")
    snap = await _wait_terminal(svc, started["run_id"])
    assert snap["status"] == "finished", snap
    return svc.registry.get(started["run_id"]).events


async def test_a_service_run_files_each_fan_out_call_under_its_branch_phase(monkeypatch) -> None:
    events = await _run_service(monkeypatch, PARALLEL_SRC, _Model())
    assert _calls_by_label(events) == EXPECTED


async def test_a_service_run_files_each_pipeline_stage_call_under_its_phase(monkeypatch) -> None:
    events = await _run_service(monkeypatch, PIPELINE_SRC, _Model())
    assert _calls_by_label(events) == EXPECTED


async def test_a_runner_guard_that_yields_once_files_each_call_under_its_phase() -> None:
    res = await _run_runner(PARALLEL_SRC, _Model(), _yield_once)
    assert res.ok, res.error
    assert _calls(res.events) == EXPECTED


async def test_the_model_is_handed_the_phase_of_its_own_branch(monkeypatch) -> None:
    expected = {"a": "review a", "b": "review b", "c": "review c"}
    through_service = _Model()
    await _run_service(monkeypatch, PARALLEL_SRC, through_service)
    through_guard = _Model()
    res = await _run_runner(PARALLEL_SRC, through_guard, _yield_once)
    assert res.ok, res.error
    assert (through_service.phases, through_guard.phases) == (expected, expected)


async def test_control_a_runner_without_a_guard_files_each_call_under_its_phase() -> None:
    res = await _run_runner(PARALLEL_SRC, _Model(), None)
    assert res.ok, res.error
    assert _calls(res.events) == EXPECTED


@pytest.mark.parametrize("guard", [None, _yield_once], ids=["no-guard", "yielding-guard"])
async def test_control_a_script_without_a_fan_out_records_each_phase_in_order(guard: Guard) -> None:
    res = await _run_runner(SEQUENTIAL_SRC, _Model(), guard)
    assert res.ok, res.error
    assert _calls(res.events) == [("zero", "", 0), ("a", "review a", 1), ("b", "review b", 2)]


@pytest.mark.parametrize("guard", [None, _yield_once], ids=["no-guard", "yielding-guard"])
async def test_control_a_call_naming_its_own_phase_keeps_it_with_index_zero(guard: Guard) -> None:
    model = _Model()
    res = await _run_runner(OWN_PHASE_SRC, model, guard)
    assert res.ok, res.error
    assert _calls(res.events) == [("a", "own", 0), ("b", "own", 0), ("c", "own", 0)]
    assert model.phases == {"a": "own", "b": "own", "c": "own"}


async def test_control_a_call_before_any_phase_has_the_empty_phase_and_index_zero() -> None:
    res = await _run_runner(SINGLE_CALL_SRC, _Model(), _yield_once)
    assert res.ok, res.error
    assert _calls(res.events) == [("only", "", 0)]


async def test_control_a_guard_that_raises_leaves_no_agent_started_for_the_call() -> None:
    model = _Model()
    res = await _run_runner(SINGLE_CALL_SRC, model, _refuse)
    assert not res.ok
    assert [e.type for e in res.events if e.type == "agent_started"] == []
    assert model.phases == {}
