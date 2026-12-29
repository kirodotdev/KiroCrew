"""A retried Task Runner run ends with the notices a first run ends with.

``retry_from_task`` drives its own copy of the run loop. Its completion notice
must carry the run summary (``format_completion_summary``: verdicts, folder,
branch) the plan and spec paths send, and a retry that raises must send the
"Error: Task error" notice they send, so the person is not left with a bare
"N/N passed" or with no notice at all.
"""

from __future__ import annotations

import asyncio
import unittest.mock
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from taskrunner_helpers import _make_mock_sessions

from kiro_crew.taskrunner import Step, StepStatus, TaskRun, TaskRunner
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


def _failed_run(tmp_path: Path) -> tuple[TaskRunner, TaskRun, list[tuple[str, str]]]:
    sessions = _make_mock_sessions()
    sessions.admission_closed = False
    runner = TaskRunner(sessions=sessions, auto_test=True, work_dir=tmp_path)
    steps = [
        Step(index=1, title="kept", description="d", status=StepStatus.PASSED),
        Step(index=2, title="redo", description="d", status=StepStatus.FAILED),
    ]
    steps[0].verification = "passed"
    run = TaskRun(
        spec_path=str(tmp_path / "t.md"),
        spec_content="s",
        status="failed",
        task_id="plan_1",
        name="demo",
        work_dir=str(tmp_path),
        tasks=steps,
    )
    runner._runs["plan_1"] = run
    notes: list[tuple[str, str]] = []

    async def _notify(title: str, body: str = "", **_kw: object) -> None:
        notes.append((title, body))

    runner._notify = _notify  # type: ignore[method-assign]
    return runner, run, notes


async def _retry(runner: TaskRunner, execute: object) -> None:
    with (
        unittest.mock.patch.object(TaskRunner, "_execute_tasks", execute),
        unittest.mock.patch.object(TaskRunner, "_watchdog_loop", AsyncMock()),
    ):
        async with asyncio.timeout(FALLBACK_TIMEOUT_SECS):
            started = await runner.retry_from_task("plan_1", 2)
            await runner._tasks[started]


@pytest.mark.asyncio
async def test_a_retried_run_reports_the_run_summary(tmp_path: Path) -> None:
    runner, _run, notes = _failed_run(tmp_path)

    async def _pass_unverified(self: TaskRunner, run: TaskRun, _key: str) -> None:
        # The step ran to PASSED but no test run verified it.
        for step in run.tasks:
            step.status = StepStatus.PASSED

    await _retry(runner, _pass_unverified)
    done = [body for title, body in notes if title == "Task completed"]
    assert len(done) == 1, notes
    assert "1/2 verified" in done[0]
    assert f"Folder: `{tmp_path}`" in done[0]


@pytest.mark.asyncio
async def test_a_retry_that_raises_sends_the_error_notice(tmp_path: Path) -> None:
    runner, run, notes = _failed_run(tmp_path)

    async def _boom(self: TaskRunner, run: TaskRun, _key: str) -> None:
        raise RuntimeError("step dispatch broke")

    await _retry(runner, _boom)
    assert run.status == "failed"
    assert ("Error: Task error", "step dispatch broke") in notes


@pytest.mark.asyncio
async def test_a_retry_that_passes_sends_no_error_notice(tmp_path: Path) -> None:
    runner, run, notes = _failed_run(tmp_path)

    async def _pass(self: TaskRunner, run: TaskRun, _key: str) -> None:
        for step in run.tasks:
            step.status = StepStatus.PASSED

    await _retry(runner, _pass)
    assert run.status == "completed"
    assert not [title for title, _body in notes if title.startswith("Error:")]
