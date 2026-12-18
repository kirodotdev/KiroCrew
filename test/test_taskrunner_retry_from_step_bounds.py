"""``retry_from_task`` refuses a start step that no runnable step satisfies.

A ``from_step`` past the last step reset nothing, flipped the run to ``running`` and
then ended it ``completed`` with its failed step still failed; a non-integer one
raised ``TypeError`` out of the reset (a 500 from the retry endpoint).
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from taskrunner_helpers import _make_mock_sessions

from kiro_crew.taskrunner import Step, StepStatus, TaskRun, TaskRunner


def _failed_run(tmp_path: Path) -> tuple[TaskRunner, TaskRun]:
    runner = TaskRunner(sessions=_make_mock_sessions(), auto_test=False, work_dir=tmp_path)
    runner._notify = AsyncMock()  # type: ignore[method-assign]
    run = TaskRun(task_id="r1", spec_path=str(tmp_path / "t.md"), spec_content="s")
    run.work_dir = str(tmp_path / "r1")
    run.status = "failed"
    run.tasks = [Step(index=1, title="a", description="d", status=StepStatus.FAILED, error="x")]
    runner._runs[run.task_id] = run
    return runner, run


@pytest.mark.asyncio
@pytest.mark.parametrize("from_task", [2, 99, "1", None, 1.5, True])
async def test_a_start_step_with_nothing_to_run_is_refused(
    tmp_path: Path, from_task: object
) -> None:
    runner, run = _failed_run(tmp_path)
    with pytest.raises(ValueError):
        await runner.retry_from_task(run.task_id, from_task)  # type: ignore[arg-type]
    assert run.status == "failed"
    assert run.tasks[0].status == StepStatus.FAILED
    assert run.task_id not in runner._tasks
    assert run.task_id not in runner._start_ids_in_flight
