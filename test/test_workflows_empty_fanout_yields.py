"""``parallel`` and ``pipeline`` give the event loop one turn when they have nothing to run.

A workflow script imports nothing, so it can only give the loop a turn inside a
``ctx`` call. A fan-out with an empty list, no items or no stages answers without
creating a task, so a script that loops over such a call suspends nowhere. These
tests count the turns a side task gets while the call is awaited, directly and
through a real ``WorkflowService`` run with a stubbed model. Every loop in this
file has a fixed bound, and each result is compared with the literal the call
returns.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from test_workflows_service import FakeSessions

import kiro_crew.workflows.service as service_module
from kiro_crew.testing.wait import async_wait_until, await_until
from kiro_crew.workflows.dsl import parallel, pipeline
from kiro_crew.workflows.service import WorkflowService

pytestmark = pytest.mark.asyncio

CALLS = 300
BEGIN = "fan-outs begin"
END = "fan-outs end"
TERMINAL = ("finished", "failed", "cancelled")


async def _double(value: int) -> int:
    return value * 2


def _empty_parallel() -> Any:
    return parallel([])


def _empty_pipeline() -> Any:
    return pipeline([])


def _empty_pipeline_with_a_stage() -> Any:
    return pipeline([], _double)


def _pipeline_without_stages() -> Any:
    return pipeline([1, 2])


_NOTHING_TO_RUN = [
    pytest.param(_empty_parallel, [], id="parallel-empty"),
    pytest.param(_empty_pipeline, [], id="pipeline-no-items"),
    pytest.param(_empty_pipeline_with_a_stage, [], id="pipeline-no-items-one-stage"),
    pytest.param(_pipeline_without_stages, [1, 2], id="pipeline-no-stages"),
]


async def _turns_while_awaited(call: Any) -> tuple[Any, int]:
    """Return the call's result and the turns a side task got before it returned."""
    turns = {"count": 0}

    async def side_task() -> None:
        for _ in range(5):
            turns["count"] += 1
            await asyncio.sleep(0)

    task = asyncio.ensure_future(side_task())
    try:
        result = await call()
        seen = turns["count"]
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    return result, seen


@pytest.mark.parametrize(("call", "expected"), _NOTHING_TO_RUN)
async def test_a_fan_out_with_nothing_to_run_gives_the_loop_a_turn(call, expected) -> None:
    result, seen = await _turns_while_awaited(call)
    assert result == expected, result
    assert seen >= 1, seen


def _script(call: str) -> str:
    return (
        'META = {"name": "empty-fan-out", "description": "d", "phases": []}\n'
        "async def workflow(ctx):\n"
        f'    ctx.log("{BEGIN}")\n'
        "    made = 0\n"
        f"    for _ in range({CALLS}):\n"
        f"        await {call}\n"
        "        made += 1\n"
        f'    ctx.log("{END}")\n'
        '    return {"made": made}\n'
    )


@pytest.fixture
def service(monkeypatch: pytest.MonkeyPatch) -> WorkflowService:
    async def model(prompt: str, opts: dict) -> str:
        await asyncio.sleep(0)
        return "ok"

    monkeypatch.setattr(service_module, "build_agent_fn", lambda sessions, **kw: model)
    return WorkflowService(sessions=FakeSessions([]), persist=False, pool_agents=False)


def _logs(handle) -> list[str]:
    return [str(e.data.get("message", "")) for e in handle.events if e.type == "log"]


async def _loop_turns_during_run(service: WorkflowService, script: str):
    """Run the script; count side-task turns between its begin and end log lines."""
    started = await service.start(script, name="", args={}, author="s", session_key="s")
    handle = service.registry.get(started["run_id"])
    assert handle is not None
    turns = {"count": 0}
    over = asyncio.Event()

    async def side_task() -> None:
        try:
            for _ in range(100_000):
                logs = _logs(handle)
                if END in logs or handle.status in TERMINAL:
                    break
                if BEGIN in logs:
                    turns["count"] += 1
                await asyncio.sleep(0)
        finally:
            over.set()

    task = asyncio.ensure_future(side_task())
    try:
        await await_until(over, what="the side task sees the run end")
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    await async_wait_until(
        lambda: handle.status in TERMINAL, describe=lambda: f"run is {handle.status}"
    )
    return handle, turns["count"]


@pytest.mark.parametrize(
    "call",
    [
        pytest.param("ctx.parallel([])", id="parallel-empty"),
        pytest.param("ctx.pipeline([], lambda value: value)", id="pipeline-no-items"),
        pytest.param("ctx.pipeline([1, 2])", id="pipeline-no-stages"),
    ],
)
async def test_a_script_looping_over_an_empty_fan_out_gives_the_loop_a_turn_per_call(
    service, call
) -> None:
    handle, turns = await _loop_turns_during_run(service, _script(call))
    assert (handle.status, handle.result) == ("finished", {"made": CALLS}), handle.error
    assert turns >= 200, turns


# Controls: the results below are the same with and without the loop turn.


async def test_parallel_with_thunks_keeps_its_results_and_order() -> None:
    async def first() -> str:
        await asyncio.sleep(0)
        return "a"

    async def second() -> str:
        return "b"

    async def broken() -> str:
        raise RuntimeError("one task fails")

    assert await parallel([first, second, broken]) == ["a", "b", None]


async def test_pipeline_with_items_and_stages_keeps_its_results_and_order() -> None:
    def fails_on_two(value: int) -> int:
        if value == 2:
            raise RuntimeError("one item fails")
        return value

    assert await pipeline([1, 2, 3], fails_on_two, _double) == [2, None, 6]


async def test_pipeline_without_stages_returns_a_new_list_of_the_items() -> None:
    items = [1, 2]
    result = await pipeline(items)
    assert result == [1, 2]
    assert result is not items
    assert await pipeline((3, 4)) == [3, 4]


async def test_pipeline_without_stages_copies_the_items_as_the_call_receives_them() -> None:
    items = [1, 2]

    async def side_task() -> None:
        items.append(3)

    task = asyncio.ensure_future(side_task())
    try:
        result = await pipeline(items)
    finally:
        await asyncio.gather(task, return_exceptions=True)
    assert result == [1, 2]
