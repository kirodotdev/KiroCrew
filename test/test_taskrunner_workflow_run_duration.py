"""A finished Task Runner run's ``run_finished`` event says how long the run took.

The event contract gives ``run_finished.duration_s`` as host ``time.monotonic()``
elapsed (docs/system-specs/modules/workflows.md, the event table), and
``workflow_result`` hands that event to the Bot that asks. These tests drive a real
``TaskRunner`` on a real ``WorkflowService`` and read the event back. The workflow
port's clock is a ``ManualClock`` the steps move forward, so nothing here
waits or reads the wall clock.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from taskrunner_helpers import _make_mock_sessions

import kiro_crew.taskrunner_parts.workflow_port as workflow_port
from kiro_crew.task_models import TaskStatus
from kiro_crew.taskrunner import Task, TaskRunner
from kiro_crew.testing.clock import ManualClock
from kiro_crew.workflows.service import WorkflowService

pytestmark = pytest.mark.asyncio

THREE_HOURS = 3 * 60 * 60.0


def _setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[ManualClock, WorkflowService, TaskRunner]:
    clock = ManualClock()
    # Only the port's ``time`` is replaced: the event loop keeps its own clock.
    clock.install(monkeypatch, workflow_port)
    service = WorkflowService(sessions=_make_mock_sessions(), persist=False)
    runner = TaskRunner(sessions=_make_mock_sessions(), auto_test=False, work_dir=tmp_path)
    runner.attach_workflow_service(service)
    runner._decompose = AsyncMock(
        return_value=[Task(index=1, title="Migrate the database", description="migrate")]
    )
    return clock, service, runner


def _terminal(service: WorkflowService, run_id: str) -> dict:
    events = service.result(run_id)["events"]
    return events[-1]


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
    await runner.execute_plan(run.task_id)
    await runner._tasks[run.task_id]

    assert run.status == "completed"
    event = _terminal(service, run.workflow_run_id)
    assert event["type"] == "run_finished"
    assert (
        event["data"]["duration_s"] == THREE_HOURS
    ), f"a {THREE_HOURS:.0f}s run reported duration_s={event['data']['duration_s']}"
    assert "_workflow_bound_at" not in run.__dict__


async def test_a_retried_run_reports_the_attempt_that_finished(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Like the Projects page, which restarts ``started_at`` for a retry."""
    clock, service, runner = _setup(tmp_path, monkeypatch)
    run = await runner.plan("migrate the database")
    attempts: list[float] = [3_600.0, 2 * 3_600.0]

    async def _attempt(project, _history_key) -> None:
        clock.advance(attempts.pop(0))
        if attempts:
            project.tasks[0].status = TaskStatus.FAILED
            project.status = "failed"
            project.error = "Task 1 failed"
        else:
            project.tasks[0].status = TaskStatus.PASSED

    runner._execute_tasks = AsyncMock(side_effect=_attempt)
    await runner.execute_plan(run.task_id)
    await runner._tasks[run.task_id]
    assert run.status == "failed"
    clock.advance(86_400.0)  # the person retries the next day
    await runner.retry_from_task(run.task_id, 1)
    await runner._tasks[run.task_id]

    assert run.status == "completed"
    event = _terminal(service, run.workflow_run_id)
    assert event["type"] == "run_finished"
    assert event["data"]["duration_s"] == 2 * 3_600.0


@pytest.mark.parametrize("outcome", ["failed", "cancelled"])
async def test_a_run_that_does_not_finish_keeps_its_terminal_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    """``run_failed`` and ``run_cancelled`` carry no duration."""
    clock, service, runner = _setup(tmp_path, monkeypatch)
    run = await runner.plan("migrate the database")

    async def _ends(project, _history_key) -> None:
        clock.advance(THREE_HOURS)
        project.status = outcome if outcome == "failed" else "cancelling"
        project.error = "Task 1 failed" if outcome == "failed" else ""

    runner._execute_tasks = AsyncMock(side_effect=_ends)
    await runner.execute_plan(run.task_id)
    await runner._tasks[run.task_id]

    assert run.status == outcome
    event = _terminal(service, run.workflow_run_id)
    assert event["type"] == {"failed": "run_failed", "cancelled": "run_cancelled"}[outcome]
    assert "duration_s" not in event["data"]
    assert "_workflow_bound_at" not in run.__dict__


async def test_a_run_with_no_bind_in_this_process_keeps_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Known limit: a run that ends with no bind in this process has no start to count from."""
    clock, service, runner = _setup(tmp_path, monkeypatch)
    run = await runner.plan("migrate the database")
    clock.advance(THREE_HOURS)
    run.status = "completed"
    await runner._workflow_finalize(run)
    assert _terminal(service, run.workflow_run_id)["data"]["duration_s"] == 0.0
