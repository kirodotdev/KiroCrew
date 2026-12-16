"""A step the gateway stop broke is not published to the shared workflow run as failed.

Once ``TaskRunner.begin_shutdown`` has run (or the stop signal is set), a step whose
turn the stop breaks fails (``execute_task`` answers ``Shutdown`` on its next attempt),
but the run is not failed: it is stored ``running`` and the restart resumes it, running
the step again under the same agent id (``taskrunner:<index>``). The workflow spec says
such a cut step has no ``agent_finished`` (workflows.md, "a step a pause or a gateway
restart cut has no finish"). These tests count the failed ``agent_finished`` events the
real ``WorkflowService`` records for it.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from test_taskrunner_paused_step_workflow_outcome import _finishes, _linked_run

import kiro_crew.task_executor as task_executor
from kiro_crew import shutdown_event
from kiro_crew.task_models import TaskStatus
from kiro_crew.taskrunner import Project, Task

pytestmark = pytest.mark.asyncio


async def _noop_lesson(*_a, **_kw) -> None:
    return None


async def _broken_by_the_stop(run_: Project, task: Task, *_a, **_kw) -> bool:
    # What execute_task answers on the attempt after the stop signal: its own
    # top-of-loop check (task_executor.execute_task, ``if shutdown_event.is_set()``).
    task.status = TaskStatus.FAILED
    task.error = "Shutdown"
    return False


@pytest.mark.parametrize("steps", [1, 3, 10])
async def test_a_step_the_stop_broke_is_not_published_as_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, steps: int
) -> None:
    """Each step in flight when the gateway stops is resumed, not failed."""
    runner, svc, run = await _linked_run(tmp_path, steps=steps)
    monkeypatch.setattr(task_executor, "execute_task", _broken_by_the_stop)
    monkeypatch.setattr(runner, "_extract_lesson", _noop_lesson)
    runner.begin_shutdown()
    for task in run.tasks:
        ok = await runner._execute_single_task(run, task, session_key=f"k{task.index}")
        assert ok is False
        # The run is left for the restart to resume (begin_shutdown).
        assert run.status == "running"

    failed = _finishes(svc, run.workflow_run_id, ok=False)
    assert (
        len(failed) == 0
    ), f"{len(failed)} of {steps} steps the stop broke published as failed: {failed[0]}"


async def test_the_stop_signal_alone_publishes_no_failed_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, svc, run = await _linked_run(tmp_path, steps=1)
    monkeypatch.setattr(task_executor, "execute_task", _broken_by_the_stop)
    monkeypatch.setattr(runner, "_extract_lesson", _noop_lesson)
    shutdown_event.set()
    try:
        assert await runner._execute_single_task(run, run.tasks[0], session_key="k1") is False
    finally:
        shutdown_event.clear()
    assert _finishes(svc, run.workflow_run_id, ok=False) == []


async def _fails(run_: Project, task: Task, *_a, **_kw) -> bool:
    task.status = TaskStatus.FAILED
    task.error = "tests failed"
    return False


async def test_a_step_that_fails_for_real_is_still_published_as_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, svc, run = await _linked_run(tmp_path, steps=1)
    monkeypatch.setattr(task_executor, "execute_task", _fails)
    monkeypatch.setattr(runner, "_extract_lesson", _noop_lesson)
    assert await runner._execute_single_task(run, run.tasks[0], session_key="k1") is False
    failed = _finishes(svc, run.workflow_run_id, ok=False)
    assert len(failed) == 1 and failed[0]["error"] == "tests failed"


async def test_a_failure_once_the_stop_began_is_left_to_the_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The restart runs the step again under the same agent id and decides its outcome."""
    runner, svc, run = await _linked_run(tmp_path, steps=1)
    monkeypatch.setattr(task_executor, "execute_task", _fails)
    monkeypatch.setattr(runner, "_extract_lesson", _noop_lesson)
    runner.begin_shutdown()
    assert await runner._execute_single_task(run, run.tasks[0], session_key="k1") is False
    assert run.status == "running"
    assert _finishes(svc, run.workflow_run_id, ok=False) == []


async def test_an_operator_cancel_during_the_stop_still_publishes_the_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run the operator was cancelling ends as before; its broken step is not resumed."""
    runner, svc, run = await _linked_run(tmp_path, steps=1)
    monkeypatch.setattr(task_executor, "execute_task", _broken_by_the_stop)
    monkeypatch.setattr(runner, "_extract_lesson", _noop_lesson)
    run.status = "cancelling"
    runner.begin_shutdown()
    assert await runner._execute_single_task(run, run.tasks[0], session_key="k1") is False
    assert len(_finishes(svc, run.workflow_run_id, ok=False)) == 1
