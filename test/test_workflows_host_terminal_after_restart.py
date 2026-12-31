"""A host run restored after a gateway restart still ends on one terminal event.

A Task Runner plan waiting for approval (or a paused Task Runner run) keeps its
Workflows run ``paused`` across a gateway restart. Cancelling it in the new
process goes through ``WorkflowService.cancel_host_run`` without a ``rebind``
first, so the service has no event stream cached for the run. The spec's
ordering invariant (``docs/system-specs/modules/workflows.md``, "Run event
stream": exactly one terminal event is always last) and the host lifecycle
("A restored paused host run ... rebuilds its event stream at the next sequence
number") say the cancel is still journalled. Real ``WorkflowService`` +
``WorkflowRunStore`` under ``tmp_path`` and a real ``TaskRunner``; no gateway.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from test_workflows_service import FakeSessions

from kiro_crew.workflows.registry import _TERMINAL_EVENT_TYPES as _TERMINAL
from kiro_crew.workflows.service import WorkflowService
from kiro_crew.workflows.store import WorkflowRunStore

pytestmark = pytest.mark.asyncio


async def _paused_plan(store: WorkflowRunStore) -> str:
    """A plan run that paused for approval, then the gateway stopped."""
    original = WorkflowService(sessions=FakeSessions([]), store=store)
    run_id = await original.begin_host_run(
        name="Plan",
        source="agents:\n  test:\n    prompt: run tests\n",
        source_format="task-plan",
        task_id="task_123",
        driver="taskrunner",
    )
    await original.phase(run_id, "Planning")
    await original.log(run_id, "Waiting for approval")
    assert await original.pause(run_id) is True
    return run_id


async def test_a_plan_cancelled_after_a_restart_journals_its_cancel(tmp_path) -> None:
    from kiro_crew.taskrunner import Project, Task, TaskRunner

    store = WorkflowRunStore(tmp_path / "store")
    run_id = await _paused_plan(store)

    # The new process: the run is restored paused, the Task Runner project too.
    restored = WorkflowService(sessions=FakeSessions([]), store=store)
    runner = TaskRunner(
        sessions=MagicMock(), auto_test=False, work_dir=tmp_path, workflow_service=restored
    )
    restored._task_runner = runner
    run = Project(spec_path=str(tmp_path / "spec.md"), spec_content="s", status="planned")
    run.task_id = "task_123"
    run.workflow_run_id = run_id
    run.tasks = [Task(index=1, title="one", description="the only step")]
    runner._runs = {"task_123": run}
    assert restored.status(run_id)["status"] == "paused"
    assert restored.status(run_id)["ended_at"] is None

    assert await restored.cancel(run_id) is True

    snapshot = restored.result(run_id)
    events = snapshot["events"]
    assert snapshot["status"] == "cancelled"
    terminal = [e["type"] for e in events if e["type"] in _TERMINAL]
    assert terminal == ["run_cancelled"], (
        f"a plan cancelled after a restart ended with {len(terminal)} terminal events; "
        f"its journal ends with {events[-1]['type']!r}"
    )
    assert events[-1]["type"] == "run_cancelled"
    assert [e["seq"] for e in events] == list(range(len(events)))
    # ended_at is the cancel's own time, not the last event before the pause.
    assert snapshot["ended_at"] == events[-1]["ts"]

    # The record the next restart reads says the same.
    again = WorkflowService(sessions=FakeSessions([]), store=store)
    reloaded = [e["type"] for e in again.result(run_id)["events"] if e["type"] in _TERMINAL]
    assert reloaded == ["run_cancelled"]


@pytest.mark.parametrize("outcome", ["finish", "fail", "cancel_host_run"])
async def test_each_host_outcome_after_a_restart_is_journalled_once(tmp_path, outcome) -> None:
    store = WorkflowRunStore(tmp_path / "store")
    run_id = await _paused_plan(store)
    restored = WorkflowService(sessions=FakeSessions([]), store=store)

    end = getattr(restored, outcome)
    await (end(run_id, {"task_id": "task_123"}) if outcome == "finish" else end(run_id, "stop"))
    # A second outcome for a run that already ended adds nothing.
    await restored.fail(run_id, "late")

    events = restored.result(run_id)["events"]
    terminal = [e["type"] for e in events if e["type"] in _TERMINAL]
    expected = {"finish": "run_finished", "fail": "run_failed"}.get(outcome, "run_cancelled")
    assert terminal == [expected], f"{outcome} after a restart journalled {terminal}"
    assert [e["seq"] for e in events] == list(range(len(events)))


async def test_a_run_demoted_by_the_restart_gets_no_second_outcome(tmp_path) -> None:
    """A run the restart already ended (failed, interrupted) is not journalled again."""
    store = WorkflowRunStore(tmp_path / "store")
    first = WorkflowService(sessions=FakeSessions([]), store=store)
    run_id = await first.begin_host_run(
        name="Interrupted", source_format="task-plan", task_id="task_9", driver="taskrunner"
    )
    restored = WorkflowService(sessions=FakeSessions([]), store=store)
    assert restored.status(run_id)["status"] == "failed"
    before = len(restored.result(run_id)["events"])

    await restored.cancel_host_run(run_id, "stop")

    assert len(restored.result(run_id)["events"]) == before
    assert restored.status(run_id)["status"] == "failed"
