"""A step the gateway stop broke sends no failure notice and teaches no lesson.

Once ``TaskRunner.begin_shutdown`` has run (or the stop signal is set), a step whose
turn the stop breaks fails: ``execute_task`` answers ``Shutdown`` on its next attempt,
or the turn fails with the error the stopped session raised. The run is not failed:
it is stored ``running`` and the restart runs the step again (``begin_shutdown``). So
the run's chat must not read ``Error: Task N/M failed`` for it, and no failure lesson
is extracted from it. A run the operator was cancelling or pausing still ends as
before, so its broken step still notifies and learns.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from taskrunner_helpers import _make_mock_provider, _make_mock_sessions

from kiro_crew import shutdown_event
from kiro_crew.task_executor import _REVIEW_UNVERIFIED
from kiro_crew.taskrunner import Step, StepStatus, TaskRun, TaskRunner

pytestmark = pytest.mark.asyncio


def _setup(tmp_path: Path, provider: MagicMock, steps: int = 1, status: str = "running"):
    sessions = _make_mock_sessions()
    sessions.get_or_create = AsyncMock(return_value=(provider, True, False))
    runner = TaskRunner(sessions=sessions, auto_test=False, work_dir=tmp_path)
    runner._notify = AsyncMock()
    runner._extract_lesson = AsyncMock()
    run = TaskRun(spec_path=str(tmp_path / "t.md"), spec_content="s", status=status)
    run.tasks = [Step(index=i, title=f"step {i}", description="d") for i in range(1, steps + 1)]
    return runner, run


def _failure_notices(runner: TaskRunner) -> list[tuple]:
    return [
        c.args
        for c in runner._notify.await_args_list
        if c.args[0].startswith("Error: Task ") and c.args[0].endswith(" failed")
    ]


def _provider_raising(message: str) -> MagicMock:
    """A provider whose every turn raises the error the stopped session gave."""
    provider = _make_mock_provider()

    async def _stream(_message: str):
        raise RuntimeError(message)
        yield  # an async generator, like a real provider stream

    provider.stream = _stream
    return provider


@pytest.mark.parametrize("steps", [1, 3])
async def test_the_stop_signal_sends_no_failure_notice_or_lesson(
    tmp_path: Path, steps: int
) -> None:
    runner, run = _setup(tmp_path, _make_mock_provider("done"), steps=steps)
    runner.begin_shutdown()
    shutdown_event.set()
    try:
        for step in run.tasks:
            assert await runner._execute_single_task(run, step, "key") is False
            assert (step.status, step.error) == (StepStatus.FAILED, "Shutdown")
    finally:
        shutdown_event.clear()
    assert run.status == "running"
    notices = _failure_notices(runner)
    assert notices == [], f"{len(notices)} failure notices for a resumed run: {notices}"
    assert runner._extract_lesson.await_count == 0


async def test_begin_shutdown_alone_sends_no_failure_notice_or_lesson(tmp_path: Path) -> None:
    """The session error the stop caused, before the stop signal is set."""
    runner, run = _setup(tmp_path, _provider_raising("the session was stopped"))
    runner.begin_shutdown()
    assert await runner._execute_single_task(run, run.tasks[0], "key") is False
    assert run.tasks[0].status == StepStatus.FAILED
    assert _failure_notices(runner) == []
    assert runner._extract_lesson.await_count == 0


async def test_a_review_the_stop_broke_sends_no_failure_notice(tmp_path: Path) -> None:
    runner, run = _setup(tmp_path, _make_mock_provider("done"))

    async def _review_cut_by_the_stop(r, s, *_a, **_kw) -> bool:
        runner.begin_shutdown()
        s.error = f"{_REVIEW_UNVERIFIED}: the review itself failed"
        return False

    with patch("kiro_crew.task_executor.self_review", side_effect=_review_cut_by_the_stop):
        assert await runner._execute_single_task(run, run.tasks[0], "key") is False
    assert run.tasks[0].status == StepStatus.FAILED
    assert _failure_notices(runner) == []
    assert runner._extract_lesson.await_count == 0


@pytest.mark.parametrize("status", ["cancelling", "pausing"])
async def test_a_run_the_operator_ends_during_the_stop_still_notifies_and_learns(
    tmp_path: Path, status: str
) -> None:
    runner, run = _setup(tmp_path, _provider_raising("the session was stopped"), status=status)
    runner.begin_shutdown()
    assert await runner._execute_single_task(run, run.tasks[0], "key") is False
    assert [a[0] for a in _failure_notices(runner)] == ["Error: Task 1/1 failed"]
    assert runner._extract_lesson.await_count == 1
