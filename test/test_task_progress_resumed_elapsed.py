"""A resumed run's ``TASK_PROGRESS.md`` counts its elapsed time from the resume.

A pause (or a failure or cancel) stamps ``run.finished_at``. Resume
(``execute_plan`` on a ``paused``, ``failed`` or ``cancelled`` run: the Projects
page's Resume, ``POST /api/taskrunner/{id}/execute`` and the adoption sweep after a
gateway restart) stamps a new ``started_at`` and writes the checkpoint before the
first step. It clears ``finished_at`` as it stamps, as ``retry_from_task`` does, so
the file reads ``0s`` at the resume: never ``-3600s`` for a run paused an hour ago,
nor the gap after a backward clock correction for a stop stamped ahead of the resume.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import task_reporter, taskrunner
from kiro_crew.task_models import PROGRESS_FILE, Project, Task, TaskStatus
from kiro_crew.task_reporter import save_progress
from kiro_crew.taskrunner import TaskRunner
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import await_until


def _elapsed(spec: Path) -> int:
    text = (spec.parent / PROGRESS_FILE).read_text(encoding="utf-8")
    match = re.search(r"^\*\*Elapsed:\*\* (-?\d+)s$", text, re.MULTILINE)
    assert match, text
    return int(match.group(1))


def _spec(tmp_path: Path) -> Path:
    spec = tmp_path / "specs" / "feature.md"
    spec.parent.mkdir(parents=True)
    spec.write_text("# Feature\n\nDo it.\n", encoding="utf-8")
    return spec


def _stopped_run(spec: Path, status: str, now: float, stopped_ago: float) -> Project:
    steps = [
        Task(index=1, title="Step A", description="Do A", status=TaskStatus.PASSED),
        Task(index=2, title="Step B", description="Do B", depends_on=[1]),
    ]
    steps[0].attempts = 1
    return Project(
        spec_path=str(spec),
        spec_content="# Feature",
        task_id="resume_me",
        name="resume me",
        status=status,
        source="spec",
        work_dir=str(spec.parent / "work"),
        tasks=steps,
        started_at=now - stopped_ago - 1800,
        finished_at=now - stopped_ago,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["paused", "failed", "cancelled"])
# A negative age is a stop stamped ahead of the resume: the clock was corrected back.
@pytest.mark.parametrize("stopped_ago", [60.0, 3600.0, 86400.0, -3600.0])
async def test_a_resumed_runs_checkpoint_counts_from_the_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str, stopped_ago: float
) -> None:
    clock = ManualClock()
    clock.install(monkeypatch, taskrunner)
    clock.install(monkeypatch, task_reporter)
    spec = _spec(tmp_path)
    sessions = MagicMock()
    sessions.reset = AsyncMock()
    sessions.release_subagent_runtime = AsyncMock()
    runner = TaskRunner(sessions=sessions, auto_test=False, work_dir=tmp_path / "runs")
    run = _stopped_run(spec, status, clock.time(), stopped_ago)
    runner._runs[run.task_id] = run

    started = asyncio.Event()
    release = asyncio.Event()

    async def _block(*_args: object) -> None:
        started.set()
        await release.wait()

    runner._execute_tasks = _block  # type: ignore[assignment]
    await runner.execute_plan(run.task_id)
    task = runner._tasks[run.task_id]
    try:
        await await_until(started, what="the resumed run's first step")
        assert run.status == "running"
        assert run.finished_at == 0.0
        elapsed = _elapsed(spec)
        assert elapsed == 0, (
            f"a {status} run resumed {int(stopped_ago)} s after it stopped writes "
            f"'**Elapsed:** {elapsed}s' to {PROGRESS_FILE} at the resume"
        )
    finally:
        release.set()
        await await_until(task, what="the resumed run's driver")


def test_a_finished_run_still_reads_its_own_finish(tmp_path: Path) -> None:
    """A run that ended after its start keeps ``finished_at - started_at``."""
    spec = _spec(tmp_path)
    save_progress(_stopped_run(spec, "completed", 10_000.0, 600.0))
    assert _elapsed(spec) == 1800


def test_a_never_stopped_run_counts_to_now(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A first run (no finish stamp yet) counts from its start to now."""
    spec = _spec(tmp_path)
    clock = ManualClock()
    clock.install(monkeypatch, task_reporter)
    run = _stopped_run(spec, "running", clock.time(), 0.0)
    run.started_at = clock.time() - 90
    run.finished_at = 0.0
    save_progress(run)
    assert _elapsed(spec) == 90
