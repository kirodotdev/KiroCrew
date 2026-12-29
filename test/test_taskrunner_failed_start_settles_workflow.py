"""A background task run that fails before its driver's lifecycle ``try`` ends its workflow run.

``start_background`` registers the shared workflow run with the planning placeholder. When
``TaskRunner.run`` then raises before its own ``try`` (the spec is empty, gone, or refused by
the file gate), ``_wrapped`` marks the placeholder ``failed``. The workflow run it began must
end ``failed`` too: left ``running`` it has no driver, ``workflow_status`` and the Runs view
show it running for the gateway's life, and ``has_pending_work_for`` tells the chat that
started it that a wake is still coming.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from taskrunner_helpers import _GENEROUS_DEADLINE, _make_mock_sessions

from kiro_crew.taskrunner import TaskRunner
from kiro_crew.workflows.service import WorkflowService
from kiro_crew.workflows.store import WorkflowRunStore


def _empty(spec: Path) -> None:
    spec.write_text("   \n", encoding="utf-8")


def _removed(spec: Path) -> None:
    spec.unlink()


@pytest.mark.asyncio
@pytest.mark.parametrize("break_spec", [_empty, _removed], ids=["empty-spec", "spec-removed"])
async def test_failed_background_start_ends_its_workflow_run(tmp_path: Path, break_spec) -> None:
    sessions = _make_mock_sessions()
    workflows = WorkflowService(sessions=sessions, store=WorkflowRunStore(tmp_path / "wf"))
    runner = TaskRunner(
        sessions=sessions, auto_test=False, work_dir=tmp_path, workflow_service=workflows
    )
    spec = tmp_path / "plan.md"
    spec.write_text("# Plan\n\nDo the thing.\n", encoding="utf-8")

    task_id = await runner.start_background(spec, session_key="dashboard:origin")
    driver = runner._tasks[task_id]
    # The driver task has not run yet: the spec breaks before run() reads it.
    break_spec(spec)
    # wait_for cancels and awaits the driver if it overruns, so nothing outlives the test.
    await asyncio.wait_for(driver, timeout=_GENEROUS_DEADLINE)

    run = runner._runs[task_id]
    assert run.status == "failed"
    assert run.workflow_run_id
    snapshot = workflows.status(run.workflow_run_id)
    assert snapshot is not None
    handle = workflows.registry.get(run.workflow_run_id)
    assert handle is not None and handle.session_key == "dashboard:origin"
    assert snapshot["status"] == "failed", (
        f"task run {task_id} failed ({run.error!r}) but its workflow run "
        f"{run.workflow_run_id} still reads {snapshot['status']!r}"
    )
    assert workflows.registry.has_pending_work_for(handle.session_key) is False
