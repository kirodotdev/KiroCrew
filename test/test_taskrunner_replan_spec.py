"""A replan of a plan made from typed text still carries the text it was made from.

``plan()`` keeps typed input in ``original_input`` and leaves ``spec_content`` empty
(only file, spec and yaml sources fill it), and the step prompt falls back from one to
the other. The replan prompt must do the same, or the planner re-plans the remaining
work with an empty "Original Specification".
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew.taskrunner import Step, StepStatus, TaskRun, TaskRunner


@pytest.mark.asyncio
async def test_replan_prompt_includes_typed_input_when_spec_content_is_empty(
    tmp_path: Path,
) -> None:
    sessions = MagicMock()
    sessions.reset = AsyncMock()
    runner = TaskRunner(sessions=sessions, auto_test=False, work_dir=tmp_path)
    run = TaskRun(spec_path="", spec_content="", status="running")
    run.original_input = "Build the CSV importer with streaming"
    failed = Step(index=1, title="Write importer", description="d")
    failed.status = StepStatus.FAILED
    failed.error = "boom"
    run.tasks = [failed]
    decompose = AsyncMock(return_value=[Step(index=1, title="Retry", description="d")])
    with (
        patch.object(runner, "_decompose", decompose),
        patch.object(runner, "_notify", AsyncMock()),
        patch.object(runner, "_execute_single_task", AsyncMock(return_value=True)),
        patch.object(runner, "_apersist_runs", AsyncMock()),
    ):
        assert await runner._try_replan(run, failed) is True
    assert "Build the CSV importer with streaming" in decompose.await_args.args[0]


@pytest.mark.asyncio
async def test_replan_of_a_restored_typed_text_run_keeps_the_typed_input(
    tmp_path: Path,
) -> None:
    sessions = MagicMock()
    sessions.reset = AsyncMock()
    runner = TaskRunner(sessions=sessions, auto_test=False, work_dir=tmp_path)
    run = TaskRun(spec_path="", spec_content="", status="paused", task_id="restore1")
    run.original_input = "Build the CSV importer with streaming"
    runner._runs[run.task_id] = run
    runner._persist_runs()

    restored = TaskRunner(sessions=sessions, auto_test=False, work_dir=tmp_path)
    restored._load_runs()
    back = restored._runs["restore1"]
    failed = Step(index=1, title="Write importer", description="d")
    failed.status = StepStatus.FAILED
    failed.error = "boom"
    back.status = "running"
    back.tasks = [failed]
    decompose = AsyncMock(return_value=[Step(index=1, title="Retry", description="d")])
    with (
        patch.object(restored, "_decompose", decompose),
        patch.object(restored, "_notify", AsyncMock()),
        patch.object(restored, "_execute_single_task", AsyncMock(return_value=True)),
        patch.object(restored, "_apersist_runs", AsyncMock()),
    ):
        assert await restored._try_replan(back, failed) is True
    assert "Build the CSV importer with streaming" in decompose.await_args.args[0]
