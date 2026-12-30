"""A step that passed is still passed after a gateway crash.

Saved only at the end of its parallel group, it would read back as pending after a
crash while another step still runs, and the resume would carry it out a second time.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import git_coord, task_executor, taskrunner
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

    monkeypatch.setattr(taskrunner, "execute_single_task", execute)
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

    monkeypatch.setattr(taskrunner, "execute_single_task", execute)
    await runner._execute_tasks(run, "hk")

    assert restored[0][2] is StepStatus.PASSED


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [1, 99], ids=["once", "always"])
@pytest.mark.parametrize("plan", ["one group", "two groups", "revised plan"])
async def test_a_step_is_finished_only_once_that_is_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fails: int, plan: str
) -> None:
    """The disk is full when a step passes: nothing runs on, and the step runs once."""
    runner = _runner(tmp_path)
    monkeypatch.setattr(run_steps, "_SAVE_RETRY_DELAYS", (0, 0))
    # One slot: step 2 is queued while step 1 passes.
    monkeypatch.setattr(runner, "_max_parallel_steps", 1)
    pair = [Step(index=i, title=f"S{i}", description="d") for i in (1, 2)]
    if plan == "two groups":
        pair[1].depends_on = [1]
    broken = Step(index=1, title="S0", description="d")
    revised = plan == "revised plan"
    run = _registered(runner, tmp_path, *([broken] if revised else pair))
    replan = AsyncMock(return_value=pair)
    monkeypatch.setattr(runner, "_decompose", replan)
    run.workflow_run_id = "w1"
    published = AsyncMock()
    runner._workflow_service = MagicMock(step=published, set_source=AsyncMock())
    notified = AsyncMock()
    monkeypatch.setattr(runner, "_notify", notified)
    real_save, left = runner._apersist_runs, [fails]
    ran: list[Step] = []

    async def save() -> None:
        if ran and ran[-1] is not broken and left[0]:
            left[0] -= 1
            raise TaskSnapshotError("full")
        await real_save()

    async def execute(*, task: Step, **_kw) -> bool:
        ran.append(task)
        task.status = StepStatus.FAILED if task is broken else StepStatus.PASSED
        return task is not broken

    monkeypatch.setattr(taskrunner, "execute_single_task", execute)
    monkeypatch.setattr(runner, "_apersist_runs", save)
    await runner._execute_tasks(run, "hk")

    lasting = fails > 1
    finished = [c.args[1] for c in published.await_args_list if c.kwargs["status"] == "finished"]
    assert [t for t in ran if t is not broken] == (pair[:1] if lasting else pair)
    assert finished == ([] if lasting else [t.index for t in pair])
    assert [t.status for t in pair] == [
        StepStatus.PASSED,
        StepStatus.PENDING if lasting else StepStatus.PASSED,
    ]
    assert run.status == ("failed" if lasting else "running")
    assert ("could not be saved" in run.error) is lasting
    told = [c.args[0] for c in notified.await_args_list]
    assert told.count("Error: Task not saved") == int(lasting)
    assert replan.await_count == int(revised)
    assert not any(t.superseded for t in pair)

    if lasting:  # there is room again: Resume goes on after the step that passed
        left[0] = 0
        await runner.execute_plan(run.task_id)
        await runner._tasks[run.task_id]
        assert [t for t in ran if t is not broken] == pair
        assert run.status == "completed"


@pytest.mark.asyncio
async def test_a_passed_step_is_not_planned_around_when_its_save_fails_during_a_pause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = _runner(tmp_path)
    monkeypatch.setattr(run_steps, "_SAVE_RETRY_DELAYS", ())
    step = Step(index=1, title="S1", description="d")
    run = _registered(runner, tmp_path, step)
    replan = AsyncMock(return_value=[])
    monkeypatch.setattr(runner, "_decompose", replan)

    async def execute(*, task: Step, **_kw) -> bool:
        task.status = StepStatus.PASSED
        return True

    async def save() -> None:
        run.status = "pausing"
        raise TaskSnapshotError("full")

    monkeypatch.setattr(taskrunner, "execute_single_task", execute)
    monkeypatch.setattr(runner, "_apersist_runs", save)
    await runner._execute_tasks(run, "hk")
    replan.assert_not_awaited()
    assert (run.status, step.status, step.superseded) == ("pausing", StepStatus.PASSED, False)


@pytest.mark.asyncio
async def test_a_save_that_fails_while_the_gateway_stops_leaves_the_run_to_the_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = _runner(tmp_path)
    monkeypatch.setattr(run_steps, "_SAVE_RETRY_DELAYS", ())
    step = Step(index=1, title="S1", description="d")
    run = _registered(runner, tmp_path, step)
    monkeypatch.setattr(taskrunner, "execute_single_task", AsyncMock(return_value=True))
    monkeypatch.setattr(runner, "_apersist_runs", AsyncMock(side_effect=TaskSnapshotError("full")))
    monkeypatch.setattr(runner, "_stopping", lambda: True)
    assert await runner._execute_single_task(run, step, "hk") is False
    assert run.status == "running" and run.error == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("rejected", [False, True])
async def test_a_step_is_not_saved_as_passed_before_its_review_accepted_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rejected: bool
) -> None:
    """Another step of the group saves the run while this one commits or is reviewed."""
    runner = _runner(tmp_path)
    step = Step(index=1, title="S1", description="d")
    run = _registered(runner, tmp_path, step)
    run.branch_name = "task/r1"
    seen: list[StepStatus] = []

    async def execute(_run, task: Step, *_a, **_kw) -> bool:
        task.status = StepStatus.PASSED
        return True

    async def commit(_run, _task: Step) -> str:
        await runner._apersist_runs()
        seen.append(_after_a_crash(tmp_path)[1])
        return "sha"

    async def review(_run, task: Step, *_a, **_kw) -> bool:
        await runner._apersist_runs()
        seen.append(_after_a_crash(tmp_path)[1])
        task.error = "Self-review: wrong"
        return not rejected

    monkeypatch.setattr(task_executor, "execute_task", execute)
    monkeypatch.setattr(task_executor, "self_review", review)
    monkeypatch.setattr(git_coord, "commit_step", commit)
    monkeypatch.setattr(git_coord, "revert_step", AsyncMock(return_value=True))
    assert await runner._execute_single_task(run, step, "hk") is True

    assert len(seen) == (3 if rejected else 2)
    assert StepStatus.PASSED not in seen
    assert _after_a_crash(tmp_path)[1] is StepStatus.PASSED
