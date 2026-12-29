"""A step that passed is still passed after a gateway crash.

Saved only at the end of its parallel group, it would read back as pending after a
crash while another step still runs, and the resume would carry it out a second time.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.taskrunner import Step, StepStatus, TaskRun, TaskRunner
from kiro_crew.taskrunner_parts import run_steps
from kiro_crew.workflow_memory import TaskSnapshotError


def _runner(tmp_path: Path) -> TaskRunner:
    sessions = MagicMock(reset=AsyncMock())
    return TaskRunner(sessions=sessions, auto_test=False, work_dir=tmp_path)


def _registered(runner: TaskRunner, tmp_path: Path, *steps: Step) -> TaskRun:
    run = TaskRun(spec_path=str(tmp_path / "t.md"), spec_content="s", status="running")
    run.task_id = "r1"
    run.agent = "agent"
    run.tasks = list(steps)
    runner._runs[run.task_id] = run
    return run


def _after_a_crash(tmp_path: Path) -> dict[int, StepStatus]:
    """The steps' statuses as a gateway that starts now restores them."""
    return {t.index: t.status for t in _runner(tmp_path)._runs["r1"].tasks}


@pytest.mark.asyncio
async def test_a_step_that_passed_beside_a_running_one_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = _runner(tmp_path)
    run = _registered(
        runner, tmp_path, *(Step(index=i, title=f"S{i}", description="d") for i in (1, 2))
    )
    # One slot: step 2 starts when step 1's slot is free, so "while it runs" is exact.
    monkeypatch.setattr(runner, "_max_parallel_steps", 1)
    restored: list[dict[int, StepStatus]] = []

    async def execute(*, task: Step, **_kw) -> bool:
        task.status = StepStatus.IN_PROGRESS
        if task.index == 2:
            restored.append(_after_a_crash(tmp_path))
        task.status = StepStatus.PASSED
        return True

    monkeypatch.setattr(run_steps, "execute_single_task", execute)
    await runner._execute_tasks(run, "hk")

    assert restored == [{1: StepStatus.PASSED, 2: StepStatus.PENDING}]


@pytest.mark.asyncio
async def test_a_passed_step_of_a_revised_plan_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = _runner(tmp_path)
    run = _registered(runner, tmp_path, Step(index=1, title="S1", description="d"))
    revised = [Step(index=i, title=f"R{i}", description="d") for i in (1, 2)]
    monkeypatch.setattr(runner, "_decompose", AsyncMock(return_value=revised))
    restored: list[dict[int, StepStatus]] = []

    async def execute(*, task: Step, **_kw) -> bool:
        if task.index == 3:
            restored.append(_after_a_crash(tmp_path))
        task.status = StepStatus.FAILED if task.index == 1 else StepStatus.PASSED
        return task.index != 1

    monkeypatch.setattr(run_steps, "execute_single_task", execute)
    await runner._execute_tasks(run, "hk")

    assert restored[0][2] is StepStatus.PASSED


@pytest.mark.asyncio
async def test_a_failed_save_does_not_fail_the_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = _runner(tmp_path)
    step = Step(index=1, title="S1", description="d")
    run = _registered(runner, tmp_path, step)

    async def execute(*, task: Step, **_kw) -> bool:
        task.status = StepStatus.PASSED
        return True

    monkeypatch.setattr(run_steps, "execute_single_task", execute)
    monkeypatch.setattr(runner, "_apersist_runs", AsyncMock(side_effect=TaskSnapshotError("full")))
    assert await runner._execute_single_task(run, step, "hk") is True
    assert step.status is StepStatus.PASSED
