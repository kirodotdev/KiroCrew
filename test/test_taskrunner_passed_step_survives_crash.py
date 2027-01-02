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
        return await _kw["save_passed"]()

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
        return task.index != 1 and await _kw["save_passed"]()

    monkeypatch.setattr(taskrunner, "execute_single_task", execute)
    await runner._execute_tasks(run, "hk")

    assert restored[0][2] is StepStatus.PASSED


@pytest.mark.asyncio
@pytest.mark.parametrize("plan", ["one group", "two groups", "revised plan"])
async def test_a_step_is_done_only_once_that_is_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plan: str
) -> None:
    """The disk is full when a step passes: nobody hears that it is done, nothing runs on,
    and Resume does not run it again."""
    runner = _runner(tmp_path)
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
    monkeypatch.setattr(runner, "_extract_lesson", AsyncMock())
    published = AsyncMock()
    runner._workflow_service = MagicMock(step=published, set_source=AsyncMock())
    run.workflow_run_id = "w1"
    row = MagicMock(running_async=AsyncMock(return_value=True))
    row.done_async, row.fail_async, row.cancel_async = AsyncMock(), AsyncMock(), AsyncMock()
    runner._task_admission = MagicMock()
    monkeypatch.setattr(runner, "_taskq_admit_step", AsyncMock(return_value=row))
    notified = AsyncMock()
    monkeypatch.setattr(runner, "_notify", notified)
    real_save, full = runner._apersist_runs, [True]
    ran: list[Step] = []

    async def save() -> None:
        if full[0] and any(t.status is StepStatus.PASSED for t in run.tasks):
            raise TaskSnapshotError("full")
        await real_save()

    async def execute(_run, task: Step, *_a, **_kw) -> bool:
        ran.append(task)
        task.status = StepStatus.FAILED if task is broken else StepStatus.PASSED
        return task is not broken

    monkeypatch.setattr(task_executor, "execute_task", execute)
    monkeypatch.setattr(task_executor, "self_review", AsyncMock(return_value=True))
    monkeypatch.setattr(runner, "_apersist_runs", save)
    await runner._execute_tasks(run, "hk")

    told = [c.args[0] for c in notified.await_args_list]
    assert [t for t in ran if t is not broken] == pair[:1]
    assert [t.status for t in pair] == [StepStatus.PASSED, StepStatus.PENDING]
    assert not any(t.superseded for t in pair) and replan.await_count == int(revised)
    assert run.status == "paused" and "could not be saved" in run.error
    assert told.count("Error: Task not saved") == 1
    assert not [title for title in told if title.startswith("Done")]
    assert "finished" not in [c.kwargs["status"] for c in published.await_args_list]
    row.done_async.assert_not_awaited()
    row.cancel_async.assert_awaited_once_with(run.error)

    full[0] = False  # there is room again
    runner._task_admission = runner._workflow_service = None
    await runner.execute_plan(run.task_id)
    await runner._tasks[run.task_id]
    assert [t for t in ran if t is not broken] == pair
    assert run.status == "completed"


@pytest.mark.asyncio
async def test_a_run_that_is_never_saved_does_not_stop_for_a_failed_save(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = _runner(tmp_path)
    step = Step(index=1, title="S1", description="d")
    run = _registered(runner, tmp_path, step)
    run.source = "cron"
    monkeypatch.setattr(runner, "_apersist_runs", AsyncMock(side_effect=TaskSnapshotError("full")))
    assert await run_steps._save_passed_step(runner, run, step) is True
    assert run.status == "running"


@pytest.mark.asyncio
@pytest.mark.parametrize("ends", ["stopping", "pausing"])
async def test_a_failed_save_leaves_a_run_that_is_ending_as_it_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ends: str
) -> None:
    """A gateway stop leaves it to the restart; a pause is not answered with a new plan."""
    runner = _runner(tmp_path)
    step = Step(index=1, title="S1", description="d")
    run = _registered(runner, tmp_path, step)
    replan = AsyncMock(return_value=[])
    monkeypatch.setattr(runner, "_decompose", replan)

    async def execute(*, task: Step, **_kw) -> bool:
        task.status = StepStatus.PASSED
        return await _kw["save_passed"]()

    async def save() -> None:
        if ends == "pausing":
            run.status = "pausing"
        else:
            monkeypatch.setattr(runner, "_stopping", lambda: True)
        raise TaskSnapshotError("full")

    monkeypatch.setattr(taskrunner, "execute_single_task", execute)
    monkeypatch.setattr(runner, "_apersist_runs", save)
    await runner._execute_tasks(run, "hk")
    replan.assert_not_awaited()
    assert run.status == ("pausing" if ends == "pausing" else "running")
    assert run.error == "" and step.status is StepStatus.PASSED and not step.superseded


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
    reviews: list[int] = []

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
        reviews.append(1)
        return not rejected or len(reviews) == 2

    monkeypatch.setattr(task_executor, "execute_task", execute)
    monkeypatch.setattr(task_executor, "self_review", review)
    monkeypatch.setattr(git_coord, "commit_step", commit)
    monkeypatch.setattr(git_coord, "revert_step", AsyncMock(return_value=True))
    assert await runner._execute_single_task(run, step, "hk") is True

    assert len(seen) == (4 if rejected else 2)
    assert StepStatus.PASSED not in seen
    assert _after_a_crash(tmp_path)[1] is StepStatus.PASSED
