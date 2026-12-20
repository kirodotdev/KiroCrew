"""``workflow_run`` of a saved task plan answers while the plan is still running.

``start_workflow_definition`` awaits ``TaskRunner.execute_plan``, which schedules the
plan in the background and returns, so the run is ``running`` when the tool replies.
The reply must not tell the caller the plan already ran to completion.

Drives a real ``WorkflowService`` and ``TaskRunner``; only the plan's step body is
replaced, and it waits on an event the test sets, as a minutes-long step would.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from taskrunner_helpers import _make_mock_sessions

from kiro_crew import mcp_core
from kiro_crew.taskrunner import StepStatus, TaskRunner
from kiro_crew.testing.wait import await_until
from kiro_crew.workflows.service import WorkflowService

# These tests start runs; a new install starts with Task Runner off.
pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("task_runner_on")]

_PLAN = "agents:\n  check:\n    prompt: run the checks\n"


async def test_saved_plan_reply_does_not_say_it_already_finished(tmp_path: Path, monkeypatch):
    sessions = _make_mock_sessions()
    workflows = WorkflowService(sessions=sessions, persist=False)
    runner = TaskRunner(
        sessions=sessions, auto_test=False, work_dir=tmp_path, workflow_service=workflows
    )
    workflows.attach_task_runner(runner)
    saved = workflows.save_definition(
        _PLAN, name="Checks", slug="checks", source_format="task-plan"
    )["definition"]

    started_step = asyncio.Event()
    finish_step = asyncio.Event()

    async def step(project, history_key):
        started_step.set()
        await finish_step.wait()
        project.tasks[0].status = StepStatus.PASSED
        project.tasks[0].result = "ok"

    runner._execute_tasks = step  # type: ignore[method-assign]

    started = await workflows.start_definition(saved["slug"])
    run_id = started["run_id"]
    try:
        await await_until(started_step, what="the plan's step started")
        assert workflows.status(run_id)["status"] == "running"

        monkeypatch.setattr(mcp_core, "_resolve_session_key", lambda: "dashboard:main")
        monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: "dashboard:main")
        monkeypatch.setattr(mcp_core, "_post", lambda path, body=None, **_kw: dict(started))
        reply = await asyncio.to_thread(mcp_core._call_tool, "workflow_run", {"workflow": "checks"})

        assert f"as `{run_id}`" in reply, reply
        assert "ran to completion" not in reply, reply
        assert f"workflow_status('{run_id}')" in reply, reply
    finally:
        finish_step.set()
        await await_until(runner._tasks[started["task_id"]], what="the plan finished")
    assert workflows.status(run_id)["status"] == "finished"
