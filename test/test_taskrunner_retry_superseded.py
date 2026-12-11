"""Restart (``retry_from_task``) after a replan runs only the revised plan.

A replan marks the steps it replaced ``superseded`` (``_try_replan``); a resume
through ``execute_plan`` never resets them (taskrunner.md, § Implementation
notes). The Projects page's Restart button calls ``retry_from_task(task_id, 1)``,
and per-step Retry calls it with that step's index, so the same rule must hold
there: a replaced step is never run again.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from taskrunner_helpers import _make_mock_sessions

from kiro_crew.taskrunner import Step, StepStatus, TaskRun, TaskRunner
from kiro_crew.testing.wait import default_timeout


def _replanned_run(tmp_path: Path, revised: int) -> tuple[TaskRunner, TaskRun]:
    """A failed run whose step 1 failed and was replaced by *revised* new steps."""
    runner = TaskRunner(sessions=_make_mock_sessions(), auto_test=False, work_dir=tmp_path)
    runner._notify = AsyncMock()  # type: ignore[method-assign]
    run = TaskRun(task_id="r1", spec_path=str(tmp_path / "t.md"), spec_content="s")
    run.work_dir = str(tmp_path / "r1")
    run.status = "failed"
    run.error = "Task 3 failed: boom"
    original = [
        Step(index=1, title="check", description="d", status=StepStatus.FAILED, error="x"),
        Step(index=2, title="old-publish", description="d", depends_on=[1]),
    ]
    original[1].status = StepStatus.SKIPPED
    for step in original:
        step.superseded = True
    new = [
        Step(
            index=3 + i,
            title=f"revised-{i}",
            description="d",
            depends_on=[2 + i] if i else [],
            status=StepStatus.FAILED if i == 0 else StepStatus.PENDING,
        )
        for i in range(revised)
    ]
    run.tasks = original + new
    run.replan_count = 1
    runner._runs[run.task_id] = run
    runner._persist_runs()
    return runner, run


async def _restart(runner: TaskRunner, run: TaskRun, from_task: int) -> list[str]:
    ran: list[str] = []

    async def _step(run, task, history_key="", session_key=""):  # type: ignore[no-untyped-def]
        ran.append(task.title)
        task.status = StepStatus.PASSED
        return True

    runner._execute_single_task = _step  # type: ignore[method-assign]
    with patch("kiro_crew.taskrunner.git_coord"):
        await runner.retry_from_task(run.task_id, from_task)
        await asyncio.wait_for(runner._tasks[run.task_id], timeout=default_timeout())
    return ran


@pytest.mark.asyncio
@pytest.mark.parametrize("revised", [1, 3, 10])
async def test_restart_after_a_replan_runs_only_the_revised_plan(
    tmp_path: Path, revised: int
) -> None:
    runner, run = _replanned_run(tmp_path, revised)
    ran = await _restart(runner, run, 1)
    replaced_ran = [t for t in ran if not t.startswith("revised-")]
    assert replaced_ran == [], (
        f"Restart ran {len(ran)} steps for a {revised}-step revised plan, "
        f"including {len(replaced_ran)} the replan replaced: {replaced_ran}"
    )
    assert ran == [f"revised-{i}" for i in range(revised)]
    assert run.status == "completed"
    # The replaced steps keep the record the replan left.
    assert [(t.status, t.error) for t in run.tasks[:2]] == [
        (StepStatus.FAILED, "x"),
        (StepStatus.SKIPPED, ""),
    ]


@pytest.mark.asyncio
async def test_retry_from_a_revised_step_still_reruns_it_and_later_steps(tmp_path: Path) -> None:
    runner, run = _replanned_run(tmp_path, 3)
    run.tasks[2].status = StepStatus.PASSED
    run.tasks[3].status = StepStatus.FAILED
    ran = await _restart(runner, run, 4)
    assert ran == ["revised-1", "revised-2"]
    assert run.status == "completed"
