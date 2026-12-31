"""A start's finished-run prune keeps the run that was restarted and finished last.

``start_background`` keeps ``_FINISHED_RUNS_KEPT`` finished runs (cron runs aside) and
prunes the older ones. A run that is restarted (``retry_from_task``) or resumed
(``execute_plan``) keeps its old place in ``_runs``, but it is stamped with a new
``started_at``, so the Projects page lists it at the top, as the newest run. The prune
must read the same age: with ten other finished runs, the next start must drop the
oldest of those, not the run the person just restarted and watched finish.
"""

from __future__ import annotations

import asyncio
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
from kiro_crew.testing.wait import async_wait_until, until_parked


def _sessions() -> MagicMock:
    sessions = MagicMock()
    sessions._sessions = {}
    sessions.get_or_create = AsyncMock(return_value=(MagicMock(), True, False))
    sessions.release = MagicMock()
    sessions.reset = AsyncMock()
    sessions.cancel_current = AsyncMock()
    sessions.release_subagent_runtime = AsyncMock()
    return sessions


_TASK_STATUS = {"failed": TaskStatus.FAILED, "cancelled": TaskStatus.CANCELLED}


def _seed(
    runner: TaskRunner, tmp_path: Path, task_id: str, status: str, at: float, ended_at: float = 0.0
) -> Project:
    step = Task(index=1, title="One", description="d")
    step.status = _TASK_STATUS.get(status, TaskStatus.PASSED)
    run = Project(
        spec_path=str(tmp_path / f"{task_id}.md"),
        spec_content="# spec",
        status=status,
        task_id=task_id,
        name=task_id,
        work_dir=str(tmp_path),
        started_at=at,
        finished_at=ended_at or at + 1.0,
        tasks=[step],
    )
    runner._runs[task_id] = run
    return run


async def _pass_all(self: TaskRunner, run: Project, history_key: str = "") -> None:
    for task in run.tasks:
        task.status = TaskStatus.PASSED


def _stored_ids(work_dir: Path) -> list[str]:
    rows = json.loads((work_dir / "runs.json").read_text(encoding="utf-8"))
    return [row["task_id"] for row in rows]


async def _restart(runner: TaskRunner, run_id: str) -> str:
    """Projects page Restart: ``POST /api/taskrunner/{id}/retry``."""
    return await runner.retry_from_task(run_id, 1)


async def _resume(runner: TaskRunner, run_id: str) -> str:
    """Projects page Resume, and the restart adoption sweep: ``execute_plan``."""
    return await runner.execute_plan(run_id)


Again = Callable[[TaskRunner, str], Awaitable[str]]


async def _run_again(runner: TaskRunner, again: Again, *run_ids: str) -> None:
    with (
        patch.object(TaskRunner, "_execute_tasks", _pass_all),
        patch.object(TaskRunner, "_watchdog_loop", AsyncMock()),
    ):
        for run_id in run_ids:
            task_id = await again(runner, run_id)
            await runner._tasks[task_id]


async def _prune_once(runner: TaskRunner, tmp_path: Path) -> list[str]:
    before = set(runner._runs)
    spec = tmp_path / "next.md"
    spec.write_text("# next\n", encoding="utf-8", newline="\n")
    with patch.object(TaskRunner, "run", AsyncMock()):
        new_id = await runner.start_background(str(spec))
        await runner._tasks[new_id]
    return sorted(before - set(runner._runs))


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    clock = ManualClock()
    clock.install(monkeypatch, taskrunner)
    return clock


@pytest.fixture
def runner(tmp_path: Path) -> TaskRunner:
    return TaskRunner(sessions=_sessions(), auto_test=False, work_dir=tmp_path)


@pytest.mark.asyncio
@pytest.mark.parametrize("again", [_restart, _resume], ids=["retry_from_task", "execute_plan"])
@pytest.mark.parametrize("ended", ["failed", "cancelled"])
@pytest.mark.parametrize("others", [_FINISHED_RUNS_KEPT, _FINISHED_RUNS_KEPT + 5])
async def test_the_restarted_run_survives_the_next_start(
    tmp_path: Path, clock: ManualClock, runner: TaskRunner, others: int, ended: str, again: Again
) -> None:
    # The oldest run failed or was cancelled; every other run started and finished after it.
    restarted = _seed(runner, tmp_path, "first", ended, at=1_000.0)
    for i in range(others):
        _seed(runner, tmp_path, f"later{i:02d}", "completed", at=2_000.0 + i)
    await _run_again(runner, again, "first")
    assert restarted.status == "completed"
    assert restarted.started_at == clock.time()  # the newest run on the Projects page

    pruned = await _prune_once(runner, tmp_path)
    assert "first" in runner._runs, f"the run restarted last was pruned: {pruned}"
    assert "first" in _stored_ids(tmp_path)
    # Still bounded: exactly the oldest by start time went, one more than before.
    finished = [
        r for r in runner._runs.values() if r.status in ("completed", "failed", "cancelled")
    ]
    assert len(finished) == _FINISHED_RUNS_KEPT
    assert pruned == [f"later{i:02d}" for i in range(others - _FINISHED_RUNS_KEPT + 1)]


Row = tuple[str, str, float, float]  # (task_id, status, started_at, finished_at)
_K = _FINISHED_RUNS_KEPT


def _done(stop: int, at: float, start: int = 0) -> list[Row]:
    return [(f"run{i:02d}", "completed", at + i, 0.0) for i in range(start, stop)]


#: Seeded runs and the ids a start prunes. A ``cron_`` id is a cron run; an id holding
#: ``resuming`` is a run whose resume is reserved (``_start_ids_in_flight``) but not yet running;
#: an id holding ``settling`` is a run whose stop is still being written (``_stop_settles``).
_PRUNE_CASES: dict[str, tuple[list[Row], str]] = {
    # Runs never restarted, with rising stamps, go in insertion order; cron runs prune apart.
    "never-restarted": (
        _done(_K + 2, 1e3) + [("cron_done", "completed", 9e3, 0.0)],
        "cron_done run00 run01",
    ),
    # A plan cancelled before it ran keeps its place; tied at the cut, it goes before run00.
    "plan-newest": (_done(_K + 1, 1e3) + [("plan", "cancelled", 0.0, 1_010.5)], "run00 run01"),
    "plan-ties-at-the-cut": (
        _done(1, 1e3) + [("plan", "cancelled", 0.0, 1_000.5)] + _done(_K, 1e3, 1),
        "plan",
    ),
    # Equal start keys keep insertion order: stamped, or plans cancelled in reverse order.
    "equal-stamps": (
        [("tie_a", "completed", 500.0, 4e3), ("tie_b", "completed", 500.0, 3e3)]
        + _done(_K - 1, 6e3),
        "tie_a",
    ),
    "plans-cancelled-in-reverse": (
        [("restarted", "completed", 5e3, 0.0), ("tie_a", "cancelled", 0.0, 4e3)]
        + [("tie_b", "cancelled", 0.0, 3e3)]
        + _done(_K - 2, 6e3),
        "tie_a",
    ),
    # A reserved run still reads failed; a start keeps it, and it keys the plan after it.
    "resume-reserved": ([("resuming", "failed", 500.0, 0.0)] + _done(_K, 1e3), ""),
    "resume-reserved-before-a-plan": (
        [("saved", "completed", 15.0, 0.0), ("older", "completed", 10.0, 0.0)]
        + [("resuming", "failed", 20.0, 0.0), ("plan", "cancelled", 0.0, 25.0)]
        + _done(_K - 2, 30.0),
        "older",
    ),
    "cron-resume-reserved": (
        [("cron_resuming", "failed", 500.0, 0.0), ("cron_done", "completed", 9e3, 0.0)]
        + _done(_K, 1e3),
        "cron_done",
    ),
    # A reserved cron run keys no other run: the plan still ties run_10 and goes first.
    "cron-resume-reserved-before-a-plan": (
        [("run_10", "completed", 10.0, 0.0), ("cron_resuming", "failed", 20.0, 0.0)]
        + [("plan", "cancelled", 0.0, 21.0)]
        + _done(_K - 1, 30.0),
        "plan",
    ),
    # A plan whose cancel is still being written is kept, as a reserved run is.
    "stop-settling": (
        _done(1, 1e3) + [("settling_plan", "cancelled", 0.0, 1_000.5)] + _done(_K, 1e3, 1),
        "",
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("seeded, pruned", _PRUNE_CASES.values(), ids=_PRUNE_CASES)
async def test_a_start_prunes_the_runs_that_started_longest_ago(
    tmp_path: Path, runner: TaskRunner, seeded: list[Row], pruned: str
) -> None:
    for task_id, status, at, ended_at in seeded:
        run = _seed(runner, tmp_path, task_id, status, at=at, ended_at=ended_at)
        run.source = "cron" if task_id.startswith("cron_") else run.source
    runner._start_ids_in_flight.update(i for i, *_ in seeded if "resuming" in i)
    settles = {i: asyncio.get_running_loop().create_future() for i, *_ in seeded if "settling" in i}
    runner._stop_settles.update(settles)  # type: ignore[arg-type]
    try:
        assert await _prune_once(runner, tmp_path) == pruned.split()
    finally:
        for settle in settles.values():
            settle.cancel()
    stored = set(_stored_ids(tmp_path))
    # runs.json holds no cron run.
    kept = {i for i in runner._runs if not i.startswith("cron_")}
    assert not stored & set(pruned.split()) and stored >= kept
    assert all(i in runner._runs for i in runner._start_ids_in_flight | set(settles))


@pytest.mark.asyncio
@pytest.mark.parametrize("restart_next", [False, True], ids=["one-restart", "both-neighbours"])
async def test_a_plan_after_a_restarted_run_does_not_outlive_newer_runs(
    tmp_path: Path, clock: ManualClock, runner: TaskRunner, restart_next: bool
) -> None:
    """An unstamped run between restarted runs and later runs stays below the later ones."""
    restarted = ["first", "second"] if restart_next else ["first"]
    _seed(runner, tmp_path, "first", "failed", at=1_000.0)
    _seed(runner, tmp_path, "plan", "cancelled", at=0.0, ended_at=1_001.0)
    if restart_next:
        _seed(runner, tmp_path, "second", "failed", at=1_500.0)
    for i in range(_FINISHED_RUNS_KEPT):
        _seed(runner, tmp_path, f"later{i:02d}", "completed", at=2_000.0 + i)
    await _run_again(runner, _restart, *restarted)
    # The plan goes first, then the oldest untouched runs; both restarted runs stay.
    expected = sorted(["plan"] + [f"later{i:02d}" for i in range(len(restarted))])
    assert await _prune_once(runner, tmp_path) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("again", [_restart, _resume], ids=["retry_from_task", "execute_plan"])
@pytest.mark.parametrize("after_restart", [False, True], ids=["cancel-first", "restart-first"])
async def test_plans_cancelled_after_a_restarted_run_do_not_outlive_it(
    tmp_path: Path, clock: ManualClock, runner: TaskRunner, after_restart: bool, again: Again
) -> None:
    """Plans saved after a failed run, then cancelled before or after it is restarted."""
    _seed(runner, tmp_path, "first", "failed", at=1_000.0)
    plans = [f"plan{i:02d}" for i in range(_FINISHED_RUNS_KEPT)]
    cancelled_at = clock.time() + 1.0 if after_restart else 1_002.0
    for i, plan in enumerate(plans):
        _seed(runner, tmp_path, plan, "cancelled", at=0.0, ended_at=cancelled_at + i)
    await _run_again(runner, again, "first")
    assert await _prune_once(runner, tmp_path) == plans[:1]
    assert "first" in _stored_ids(tmp_path)


@pytest.mark.asyncio
@pytest.mark.parametrize("again", [_restart, _resume], ids=["retry_from_task", "execute_plan"])
async def test_a_restart_queued_behind_the_start_that_prunes_its_run_is_refused(
    tmp_path: Path, runner: TaskRunner, again: Again
) -> None:
    """A Restart or Resume reads its run before it waits on ``_start_lock``; a Start
    queued ahead of it can prune that run, and the restart must not drive it detached."""
    _seed(runner, tmp_path, "first", "failed", at=1_000.0)
    for i in range(_FINISHED_RUNS_KEPT):
        _seed(runner, tmp_path, f"later{i:02d}", "completed", at=2_000.0 + i)
    spec = tmp_path / "next.md"
    spec.write_text("# next\n", encoding="utf-8", newline="\n")
    lock = runner._start_lock
    with (
        patch.object(TaskRunner, "run", AsyncMock()),
        patch.object(TaskRunner, "_execute_tasks", _pass_all),
        patch.object(TaskRunner, "_watchdog_loop", AsyncMock()),
    ):
        async with lock:
            start = asyncio.create_task(runner.start_background(str(spec)))
            await until_parked(lock, count=1)
            restart = asyncio.create_task(again(runner, "first"))
            await until_parked(lock, count=2)
        new_id = await start
        with pytest.raises(ValueError, match="not found"):
            await restart
        await async_wait_until(lambda: not runner.running)
    assert new_id in _stored_ids(tmp_path)
    assert "first" not in runner._runs and "first" not in runner._tasks
    assert "first" not in runner._start_ids_in_flight
