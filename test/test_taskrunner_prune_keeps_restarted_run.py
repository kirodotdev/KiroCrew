"""A start's finished-run prune keeps the run that was restarted and finished last.

``start_background`` keeps ``_FINISHED_RUNS_KEPT`` finished runs (cron runs aside) and
prunes the older ones. A run that is restarted (``retry_from_task``) or resumed
(``execute_plan``) keeps its old place in ``_runs``, but it is stamped with a new
``started_at``, so the Projects page lists it at the top, as the newest run. The prune
must read the same age: with ten other finished runs, the next start must drop the
oldest of those, not the run the person just restarted and watched finish.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew import taskrunner
from kiro_crew.task_models import Project, Task, TaskStatus
from kiro_crew.taskrunner import TaskRunner
from kiro_crew.taskrunner_parts.run_lifecycle import _FINISHED_RUNS_KEPT
from kiro_crew.testing.clock import ManualClock


def _sessions() -> MagicMock:
    sessions = MagicMock()
    sessions._sessions = {}
    sessions.get_or_create = AsyncMock(return_value=(MagicMock(), True, False))
    sessions.release = MagicMock()
    sessions.reset = AsyncMock()
    sessions.cancel_current = AsyncMock()
    sessions.release_subagent_runtime = AsyncMock()
    return sessions


def _seed(
    runner: TaskRunner,
    tmp_path: Path,
    task_id: str,
    status: str,
    at: float,
    ended_at: float = 0.0,
) -> Project:
    run = Project(
        spec_path=str(tmp_path / f"{task_id}.md"),
        spec_content="# spec",
        status=status,
        task_id=task_id,
        name=task_id,
        work_dir=str(tmp_path),
        started_at=at,
        finished_at=ended_at or at + 1.0,
        tasks=[
            Task(
                index=1,
                title="One",
                description="d",
                status={
                    "failed": TaskStatus.FAILED,
                    "cancelled": TaskStatus.CANCELLED,
                }.get(status, TaskStatus.PASSED),
            )
        ],
    )
    runner._runs[task_id] = run
    return run


async def _pass_all(self: TaskRunner, run: Project, history_key: str = "") -> None:
    for task in run.tasks:
        task.status = TaskStatus.PASSED


def _stored_ids(work_dir: Path) -> list[str]:
    rows = json.loads((work_dir / "runs.json").read_text(encoding="utf-8"))
    return [row["task_id"] for row in rows]


async def _restart(runner: TaskRunner) -> str:
    """Projects page Restart: ``POST /api/taskrunner/{id}/retry``."""
    return await runner.retry_from_task("first", 1)


async def _resume(runner: TaskRunner) -> str:
    """Projects page Resume, and the restart adoption sweep: ``execute_plan``."""
    return await runner.execute_plan("first")


@pytest.mark.asyncio
@pytest.mark.parametrize("again", [_restart, _resume], ids=["retry_from_task", "execute_plan"])
@pytest.mark.parametrize("ended", ["failed", "cancelled"])
@pytest.mark.parametrize("others", [_FINISHED_RUNS_KEPT, _FINISHED_RUNS_KEPT + 5])
async def test_the_restarted_run_survives_the_next_start(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    others: int,
    ended: str,
    again: Callable[[TaskRunner], Awaitable[str]],
) -> None:
    clock = ManualClock()
    clock.install(monkeypatch, taskrunner)
    runner = TaskRunner(sessions=_sessions(), auto_test=False, work_dir=tmp_path)
    # The oldest run failed or was cancelled; every other run started and finished after it.
    restarted = _seed(runner, tmp_path, "first", ended, at=1_000.0)
    for i in range(others):
        _seed(runner, tmp_path, f"later{i:02d}", "completed", at=2_000.0 + i)

    with (
        patch.object(TaskRunner, "_execute_tasks", _pass_all),
        patch.object(TaskRunner, "_watchdog_loop", AsyncMock()),
    ):
        task_id = await again(runner)
        await runner._tasks[task_id]
    assert restarted.status == "completed"
    assert restarted.started_at == clock.time()  # the newest run on the Projects page

    spec = tmp_path / "next.md"
    spec.write_text("# next\n", encoding="utf-8", newline="\n")
    with patch.object(TaskRunner, "run", AsyncMock()):
        new_id = await runner.start_background(str(spec))
        await runner._tasks[new_id]

    pruned = sorted(set([f"later{i:02d}" for i in range(others)] + ["first"]) - set(runner._runs))
    assert "first" in runner._runs, f"the run restarted last was pruned: {pruned}"
    assert "first" in _stored_ids(tmp_path)
    # Still bounded: exactly the oldest by start time went, one more than before.
    finished = [
        r for r in runner._runs.values() if r.status in ("completed", "failed", "cancelled")
    ]
    assert len(finished) == _FINISHED_RUNS_KEPT
    assert pruned == [f"later{i:02d}" for i in range(others - _FINISHED_RUNS_KEPT + 1)]


@pytest.mark.asyncio
async def test_runs_never_restarted_are_still_pruned_oldest_first(tmp_path: Path) -> None:
    """Runs with no restart and rising start stamps go in insertion order, as on main."""
    runner = TaskRunner(sessions=_sessions(), auto_test=False, work_dir=tmp_path)
    for i in range(_FINISHED_RUNS_KEPT + 2):
        _seed(runner, tmp_path, f"run{i:02d}", "completed", at=1_000.0 + i)
    cron = _seed(runner, tmp_path, "cron_done", "completed", at=9_000.0)
    cron.source = "cron"
    spec = tmp_path / "next.md"
    spec.write_text("# next\n", encoding="utf-8", newline="\n")
    with patch.object(TaskRunner, "run", AsyncMock()):
        new_id = await runner.start_background(str(spec))
        await runner._tasks[new_id]
    assert "cron_done" not in runner._runs
    assert "run00" not in runner._runs and "run01" not in runner._runs
    assert all(f"run{i:02d}" in runner._runs for i in range(2, _FINISHED_RUNS_KEPT + 2))


async def _prune_once(runner: TaskRunner, tmp_path: Path) -> list[str]:
    before = set(runner._runs)
    spec = tmp_path / "next.md"
    spec.write_text("# next\n", encoding="utf-8", newline="\n")
    with patch.object(TaskRunner, "run", AsyncMock()):
        new_id = await runner.start_background(str(spec))
        await runner._tasks[new_id]
    return sorted(before - set(runner._runs))


@pytest.mark.asyncio
@pytest.mark.parametrize("tie", [False, True], ids=["plan-newest", "plan-ties-at-the-cut"])
async def test_a_plan_cancelled_before_it_ran_keeps_its_place_unless_tied(
    tmp_path: Path, tie: bool
) -> None:
    """A run with no ``started_at`` keeps its place; tied at the cut, it goes before run00."""
    runner = TaskRunner(sessions=_sessions(), auto_test=False, work_dir=tmp_path)
    runs = _FINISHED_RUNS_KEPT + (0 if tie else 1)
    for i in range(runs):
        _seed(runner, tmp_path, f"run{i:02d}", "completed", at=1_000.0 + i)
        if i == (0 if tie else runs - 1):  # a plan cancelled before it ever ran
            _seed(runner, tmp_path, "plan", "cancelled", at=0.0, ended_at=1_000.5 + i)
    assert await _prune_once(runner, tmp_path) == (["plan"] if tie else ["run00", "run01"])
    assert ("plan" in _stored_ids(tmp_path)) is not tie


@pytest.mark.asyncio
@pytest.mark.parametrize("plans", [False, True], ids=["stamped", "plans-cancelled-in-reverse"])
async def test_equal_start_stamps_prune_in_insertion_order(tmp_path: Path, plans: bool) -> None:
    runner = TaskRunner(sessions=_sessions(), auto_test=False, work_dir=tmp_path)
    if plans:  # a restarted run, then two plans cancelled in reverse order before they ran
        _seed(runner, tmp_path, "restarted", "completed", at=5_000.0)
    at, status = (0.0, "cancelled") if plans else (500.0, "completed")
    _seed(runner, tmp_path, "tie_a", status, at=at, ended_at=4_000.0)
    _seed(runner, tmp_path, "tie_b", status, at=at, ended_at=3_000.0)
    for i in range(_FINISHED_RUNS_KEPT - 1 - plans):
        _seed(runner, tmp_path, f"run{i:02d}", "completed", at=6_000.0 + i)
    assert await _prune_once(runner, tmp_path) == ["tie_a"]


@pytest.mark.asyncio
@pytest.mark.parametrize("restart_next", [False, True], ids=["one-restart", "both-neighbours"])
async def test_a_plan_after_a_restarted_run_does_not_outlive_newer_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restart_next: bool
) -> None:
    """An unstamped run between restarted runs and later runs stays below the later ones."""
    ManualClock().install(monkeypatch, taskrunner)
    runner = TaskRunner(sessions=_sessions(), auto_test=False, work_dir=tmp_path)
    restarted = ["first", "second"] if restart_next else ["first"]
    _seed(runner, tmp_path, "first", "failed", at=1_000.0)
    _seed(runner, tmp_path, "plan", "cancelled", at=0.0, ended_at=1_001.0)
    if restart_next:
        _seed(runner, tmp_path, "second", "failed", at=1_500.0)
    for i in range(_FINISHED_RUNS_KEPT):
        _seed(runner, tmp_path, f"later{i:02d}", "completed", at=2_000.0 + i)
    with (
        patch.object(TaskRunner, "_execute_tasks", _pass_all),
        patch.object(TaskRunner, "_watchdog_loop", AsyncMock()),
    ):
        for run_id in restarted:
            task_id = await runner.retry_from_task(run_id, 1)
            await runner._tasks[task_id]
    # The plan goes first, then the oldest untouched runs; both restarted runs stay.
    expected = sorted(["plan"] + [f"later{i:02d}" for i in range(len(restarted))])
    assert await _prune_once(runner, tmp_path) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("again", [_restart, _resume], ids=["retry_from_task", "execute_plan"])
@pytest.mark.parametrize("after_restart", [False, True], ids=["cancel-first", "restart-first"])
async def test_plans_cancelled_after_a_restarted_run_do_not_outlive_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    after_restart: bool,
    again: Callable[[TaskRunner], Awaitable[str]],
) -> None:
    """Plans saved after a failed run, then cancelled before or after it is restarted."""
    clock = ManualClock()
    clock.install(monkeypatch, taskrunner)
    runner = TaskRunner(sessions=_sessions(), auto_test=False, work_dir=tmp_path)
    _seed(runner, tmp_path, "first", "failed", at=1_000.0)
    plans = [f"plan{i:02d}" for i in range(_FINISHED_RUNS_KEPT)]
    cancelled_at = clock.time() + 1.0 if after_restart else 1_002.0
    for i, plan in enumerate(plans):
        _seed(runner, tmp_path, plan, "cancelled", at=0.0, ended_at=cancelled_at + i)
    with (
        patch.object(TaskRunner, "_execute_tasks", _pass_all),
        patch.object(TaskRunner, "_watchdog_loop", AsyncMock()),
    ):
        task_id = await again(runner)
        await runner._tasks[task_id]
    assert await _prune_once(runner, tmp_path) == plans[:1]
    assert "first" in _stored_ids(tmp_path)


@pytest.mark.asyncio
async def test_a_run_whose_resume_is_reserved_is_not_pruned(tmp_path: Path) -> None:
    """A resume reserved but not yet running still reads failed; a start must keep it."""
    runner = TaskRunner(sessions=_sessions(), auto_test=False, work_dir=tmp_path)
    _seed(runner, tmp_path, "resuming", "failed", at=500.0)
    for i in range(_FINISHED_RUNS_KEPT):
        _seed(runner, tmp_path, f"run{i:02d}", "completed", at=1_000.0 + i)
    runner._start_ids_in_flight.add("resuming")  # execute_plan between reserve and run
    assert await _prune_once(runner, tmp_path) == []
    assert "resuming" in _stored_ids(tmp_path)
