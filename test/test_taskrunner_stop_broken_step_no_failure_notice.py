"""A step the gateway stop broke sends no failure notice and learns no lesson.

Once the gateway has begun to stop (``TaskRunner.begin_shutdown`` or the stop
signal), a step whose turn the stop breaks fails (``execute_task`` answers
``Shutdown`` on its next attempt), but the run is not failed: it is stored
``running`` and the restart resumes it, running the step again (taskrunner.md,
"A graceful gateway stop or restart ends active runs the same way a crash does").
These tests count the ``Error: Task N/M failed`` notices and the failure lessons
``execute_single_task`` sends for such a step.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

import kiro_crew.task_executor as task_executor
from kiro_crew import shutdown_event
from kiro_crew.task_models import TaskStatus
from kiro_crew.taskrunner import Project, Task, TaskRunner

pytestmark = pytest.mark.asyncio


def _runner(tmp_path: Path, steps: int) -> tuple[TaskRunner, Project, list, list]:
    runner = TaskRunner(sessions=MagicMock(), auto_test=False, work_dir=tmp_path)
    run = Project(spec_path="", spec_content="s", status="running", agent="default")
    run.task_id = "task_stop_notice"
    run.work_dir = str(tmp_path)
    run.tasks = [Task(index=i, title=f"step {i}", description="d") for i in range(1, steps + 1)]
    runner._runs = {run.task_id: run}
    notices: list[tuple[str, str]] = []
    lessons: list[str] = []

    async def _notify(title: str, body: str, run: Project | None = None) -> None:
        notices.append((title, body))

    async def _lesson(task: Task, run: Project | None = None) -> None:
        lessons.append(task.error)

    runner._notify = _notify  # type: ignore[method-assign]
    runner._extract_lesson = _lesson  # type: ignore[method-assign]
    return runner, run, notices, lessons


def _failure_notices(notices: list[tuple[str, str]]) -> list[tuple[str, str]]:
    return [n for n in notices if n[0].startswith("Error: Task")]


async def _broken_by_the_stop(run_: Project, task: Task, *_a, **_kw) -> bool:
    # What execute_task answers on the attempt after the stop signal: its own
    # top-of-loop check (``if shutdown_event.is_set()``).
    task.status = TaskStatus.FAILED
    task.error = "Shutdown"
    return False


async def _broken_session(run_: Project, task: Task, *_a, **_kw) -> bool:
    # The stop tore down the step's session under it (begin_shutdown runs before
    # sessions and the MCP broker stop): every attempt failed on that.
    task.status = TaskStatus.FAILED
    task.error = "ACP process died"
    return False


@pytest.mark.parametrize("steps", [1, 3])
async def test_the_stop_signal_sends_no_failure_notice_or_lesson(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, steps: int
) -> None:
    runner, run, notices, lessons = _runner(tmp_path, steps)
    monkeypatch.setattr(task_executor, "execute_task", _broken_by_the_stop)
    shutdown_event.set()
    try:
        runner.begin_shutdown()
        for task in run.tasks:
            assert (
                await runner._execute_single_task(run, task, session_key=f"k{task.index}") is False
            )
            assert run.status == "running"
    finally:
        shutdown_event.clear()
    assert _failure_notices(notices) == [], f"{len(notices)} failure notices for a resumed run"
    assert lessons == [], f"{len(lessons)} lessons learned from the stop: {lessons}"


async def test_begin_shutdown_alone_sends_no_failure_notice_or_lesson(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, run, notices, lessons = _runner(tmp_path, 1)
    monkeypatch.setattr(task_executor, "execute_task", _broken_session)
    runner.begin_shutdown()
    assert await runner._execute_single_task(run, run.tasks[0], session_key="k1") is False
    assert _failure_notices(notices) == []
    assert lessons == []


async def test_a_step_that_fails_for_real_still_notifies_and_learns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, run, notices, lessons = _runner(tmp_path, 1)

    async def _fails(run_: Project, task: Task, *_a, **_kw) -> bool:
        task.status = TaskStatus.FAILED
        task.error = "tests failed"
        return False

    monkeypatch.setattr(task_executor, "execute_task", _fails)
    assert await runner._execute_single_task(run, run.tasks[0], session_key="k1") is False
    assert _failure_notices(notices) == [("Error: Task 1/1 failed", "step 1\ntests failed")]
    assert lessons == ["tests failed"]


async def test_an_operator_cancel_during_the_stop_still_notifies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run the operator was cancelling ends as before; its broken step is not resumed."""
    runner, run, notices, lessons = _runner(tmp_path, 1)
    monkeypatch.setattr(task_executor, "execute_task", _broken_by_the_stop)
    run.status = "cancelling"
    runner.begin_shutdown()
    assert await runner._execute_single_task(run, run.tasks[0], session_key="k1") is False
    assert len(_failure_notices(notices)) == 1
    assert lessons == ["Shutdown"]


async def test_an_unverified_review_during_the_stop_sends_its_own_notice_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stop does not silence an unverified review's own notice: one notice, no lesson."""
    runner, run, notices, lessons = _runner(tmp_path, 1)

    async def _done(run_: Project, task: Task, *_a, **_kw) -> bool:
        task.result = "wrote widgets.py"
        return True

    async def _unverified(run_: Project, task: Task, *_a, **_kw) -> bool:
        task.error = f"{task_executor._REVIEW_UNVERIFIED}: the reviewer raised"
        return False

    monkeypatch.setattr(task_executor, "execute_task", _done)
    monkeypatch.setattr(task_executor, "self_review", _unverified)
    runner.begin_shutdown()
    assert await runner._execute_single_task(run, run.tasks[0], session_key="k1") is False
    assert len(_failure_notices(notices)) == 1, notices
    assert lessons == []
    assert run.tasks[0].status == TaskStatus.FAILED
    assert run.status == "running"
