"""A finished Task Runner run's ``run_finished.duration_s`` says how long the run took."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from taskrunner_helpers import _make_mock_sessions

import kiro_crew.taskrunner as taskrunner_module
from kiro_crew import platform_compat
from kiro_crew.task_models import TaskStatus
from kiro_crew.taskrunner import Task, TaskRunner
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import await_until
from kiro_crew.workflows.service import WorkflowService

pytestmark = pytest.mark.asyncio

THREE_HOURS = 3 * 60 * 60.0


def _setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[ManualClock, WorkflowService, TaskRunner]:
    clock = ManualClock()
    clock.install(monkeypatch, taskrunner_module)  # the event loop keeps its own clock
    monkeypatch.setattr(platform_compat, "awake_now", clock.monotonic)
    service = WorkflowService(sessions=_make_mock_sessions(), persist=False)
    runner = TaskRunner(sessions=_make_mock_sessions(), auto_test=False, work_dir=tmp_path)
    runner.attach_workflow_service(service)
    runner._decompose = AsyncMock(
        return_value=[Task(index=1, title="Migrate the database", description="migrate")]
    )
    return clock, service, runner


async def test_a_three_hour_run_reports_three_hours(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, service, runner = _setup(tmp_path, monkeypatch)
    run = await runner.plan("migrate the database")
    clock.advance(600.0)  # the plan waits ten minutes for a person to press Run

    async def _three_hours(project, _history_key) -> None:
        clock.advance(THREE_HOURS)
        project.tasks[0].status = TaskStatus.PASSED

    runner._execute_tasks = AsyncMock(side_effect=_three_hours)
    runner._taskq_end_run = AsyncMock(side_effect=lambda _run: clock.advance(3_600.0))
    await runner.execute_plan(run.task_id)
    await await_until(runner._tasks[run.task_id], what="the run ends")

    assert run.status == "completed"
    event = service.result(run.workflow_run_id)["events"][-1]
    assert (event["type"], event["data"]["duration_s"]) == ("run_finished", THREE_HOURS), event
