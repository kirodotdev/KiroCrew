"""The task review sent to chat does not call a replanned, completed run failed.

When a step fails and ``_try_replan`` installs a revised plan, the failed step keeps
``FAILED`` and its error and is marked ``superseded``; the original steps that never
started become ``SKIPPED`` and ``superseded`` (``taskrunner_parts/run_steps.py``,
spec ``taskrunner.md`` "Installing a revised plan ..."). If the revised steps pass,
the run ends ``completed``. Its review chat must then be asked to review a completed
run, not told the run failed at the step the revised plan replaced.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from handlers_taskrunner_coverage_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _chat_state,
    _request,
    _runner,
    _stub_sel,
)
from taskrunner_helpers import _make_mock_sessions

from kiro_crew.dashboard.handlers.taskrunner import api_taskrunner_to_chat
from kiro_crew.taskrunner import Step, StepStatus, TaskRun, TaskRunner


async def _noop_run_chat(*_a: Any, **_kw: Any) -> None:
    return None


async def _review_summary(tmp_path: Path, run: TaskRun) -> str:
    runner = _runner(tmp_path)
    runner._runs[run.task_id] = run
    state = _chat_state(runner)
    with patch("kiro_crew.dashboard.chat._run_chat", new=_noop_run_chat):
        await api_taskrunner_to_chat(_request(state, match_info={"task_id": run.task_id}))
        for task in list(state._background_tasks):
            await task
    return state.get_or_create_slot.return_value.append.call_args.args[1]


def _replanned_failed_steps() -> list[Step]:
    failed = Step(index=2, title="Wire the API", description="", status=StepStatus.FAILED)
    failed.error = "tests failed: 3 errors"
    failed.superseded = True
    never_started = Step(index=3, title="Add docs", description="", status=StepStatus.SKIPPED)
    never_started.superseded = True
    return [
        Step(index=1, title="Scaffold", description="", status=StepStatus.PASSED),
        failed,
        never_started,
        Step(index=4, title="Wire the API (revised)", description="", status=StepStatus.PASSED),
        Step(index=5, title="Add docs (revised)", description="", status=StepStatus.FAILED),
    ]


@pytest.mark.asyncio
async def test_review_of_a_replanned_completed_run_says_it_completed(tmp_path: Path) -> None:
    # The real runner installs and runs the revised plan, as a run whose step 2 failed.
    real = TaskRunner(sessions=_make_mock_sessions(), auto_test=False, work_dir=tmp_path / "r")
    real._notify = AsyncMock()  # type: ignore[method-assign]
    run = TaskRun(
        task_id="t1", spec_path="/specs/api.md", spec_content="build the api", work_dir="/w"
    )
    run.status = "running"
    failed = Step(index=2, title="Wire the API", description="d", status=StepStatus.FAILED)
    failed.error = "tests failed: 3 errors"
    run.tasks = [
        Step(index=1, title="Scaffold", description="d", status=StepStatus.PASSED),
        failed,
        Step(index=3, title="Add docs", description="d", depends_on=[2]),
    ]
    real._decompose = AsyncMock(  # type: ignore[method-assign]
        return_value=[Step(index=1, title="Wire the API (revised)", description="d")]
    )

    async def _passes(run, task, history_key="", session_key=""):  # type: ignore[no-untyped-def]
        task.status = StepStatus.PASSED
        return True

    real._execute_single_task = _passes  # type: ignore[method-assign]
    assert await real._try_replan(run, failed) is True
    # ``_execute_tasks`` returns with the run still running, so the runner ends it so.
    run.status = "completed"

    summary = await _review_summary(tmp_path, run)
    prompt = summary.rsplit("\n---\n", 1)[1]
    assert (
        "This task failed" not in prompt
    ), f"a completed run's review chat is told it failed: {prompt.splitlines()[0]!r}"
    assert "completed successfully" in prompt


@pytest.mark.asyncio
async def test_review_of_a_replanned_run_that_failed_names_the_revised_step(
    tmp_path: Path,
) -> None:
    run = TaskRun(
        spec_path="/specs/api.md",
        spec_content="build the api",
        status="failed",
        task_id="t1",
        work_dir="/w",
        replan_count=1,
        error="Task 5 failed: lint",
        tasks=_replanned_failed_steps(),
    )
    summary = await _review_summary(tmp_path, run)
    prompt = summary.rsplit("\n---\n", 1)[1]
    assert prompt.startswith("This task failed at Step 5."), prompt.splitlines()[0]
    # The replaced step's own line and error stay in the step list.
    assert "Error: **Step 2: Wire the API**" in summary
    assert "Error: tests failed: 3 errors" in summary
