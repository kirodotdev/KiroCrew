"""A step that pauses its run is not published to the shared workflow run as failed.

A Task Runner step whose reply ends with an ``[OPTIONS: ...]`` ask goes back to
PENDING and pauses the run (``task_executor._pause_on_options``): nothing failed, and
Resume runs the step again under the same agent id. The workflow spec says such a cut
step has no ``agent_finished`` (workflows.md, "A resumed host run reuses each step's
agent id ... a step a pause or a gateway restart cut has no finish"). These tests count
the failed ``agent_finished`` events the real ``WorkflowService`` records for it.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from test_workflows_service import FakeSessions

import kiro_crew.task_executor as task_executor
from kiro_crew.task_models import TaskStatus
from kiro_crew.taskrunner import Project, Task, TaskRunner
from kiro_crew.workflows.service import WorkflowService

pytestmark = pytest.mark.asyncio


async def _linked_run(tmp_path: Path, steps: int) -> tuple[TaskRunner, WorkflowService, Project]:
    svc = WorkflowService(sessions=FakeSessions([]), persist=False)
    runner = TaskRunner(
        sessions=MagicMock(), auto_test=False, work_dir=tmp_path, workflow_service=svc
    )
    run = Project(spec_path="", spec_content="s", status="running", agent="default")
    run.task_id = "task_ask"
    run.work_dir = str(tmp_path)
    run.tasks = [Task(index=i, title=f"step {i}", description="d") for i in range(1, steps + 1)]
    runner._runs = {run.task_id: run}
    run.workflow_run_id = await svc.begin_host_run(
        name="Plan", source_format="task-plan", task_id=run.task_id, driver="taskrunner"
    )
    await svc.rebind(run.workflow_run_id, asyncio.current_task(), task_id=run.task_id)
    return runner, svc, run


def _finishes(svc: WorkflowService, run_id: str, *, ok: bool) -> list[dict]:
    handle = svc.registry.get(run_id)
    assert handle is not None
    return [
        e.data for e in handle.events if e.type == "agent_finished" and bool(e.data.get("ok")) is ok
    ]


@pytest.mark.parametrize("asks", [1, 3, 10])
async def test_a_step_that_asks_the_user_is_not_published_as_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asks: int
) -> None:
    """Each [OPTIONS:] ask pauses the run; none of them is a failed step."""
    runner, svc, run = await _linked_run(tmp_path, steps=asks)

    async def _asks(
        run_: Project,
        task: Task,
        sessions,
        ctx,
        agent,
        on_tool_approval,
        auto_test,
        test_cmd,
        work_dir,
        on_notify,
        *_a,
        **_kw,
    ) -> bool:
        # What execute_task returns after its reply ends with an ask: the real
        # _pause_on_options moves the step back to PENDING and pauses the run.
        task.result = "Which database should I use? [OPTIONS: postgres | sqlite]"
        assert await task_executor._pause_on_options(run_, task, on_notify)
        return False

    monkeypatch.setattr(task_executor, "execute_task", _asks)
    for task in run.tasks:
        run.status = "running"  # the person answered and resumed
        ok = await runner._execute_single_task(run, task, session_key=f"k{task.index}")
        assert ok is False
        assert task.status == TaskStatus.PENDING
        assert run.status == "paused"

    # A paused step has no finish, so none of the asks is a failed agent call.
    failed = _finishes(svc, run.workflow_run_id, ok=False)
    assert (
        len(failed) == 0
    ), f"{len(failed)} of {asks} paused steps published as failed: {failed[0]}"


async def test_a_step_whose_approval_is_denied_is_not_published_as_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A denied approval gate pauses the run the same way an ask does."""
    runner, svc, run = await _linked_run(tmp_path, steps=1)
    task = run.tasks[0]
    task.requires_approval = True

    async def _deny(_task: Task) -> bool:
        return False

    async def _never_runs(*_a, **_kw) -> bool:
        raise AssertionError("a denied step must not run")

    runner._on_approval = _deny
    monkeypatch.setattr(task_executor, "execute_task", _never_runs)
    assert await runner._execute_single_task(run, task, session_key="k1") is False
    assert task.status == TaskStatus.PENDING
    assert run.status == "paused"
    assert _finishes(svc, run.workflow_run_id, ok=False) == []


async def test_a_step_that_really_fails_is_still_published_as_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, svc, run = await _linked_run(tmp_path, steps=1)

    async def _fails(run_: Project, task: Task, *_a, **_kw) -> bool:
        task.status = TaskStatus.FAILED
        task.error = "tests failed"
        return False

    monkeypatch.setattr(task_executor, "execute_task", _fails)
    monkeypatch.setattr(runner, "_extract_lesson", _noop_lesson)
    assert await runner._execute_single_task(run, run.tasks[0], session_key="k1") is False
    failed = _finishes(svc, run.workflow_run_id, ok=False)
    assert len(failed) == 1 and failed[0]["error"] == "tests failed"


async def _noop_lesson(*_a, **_kw) -> None:
    return None
