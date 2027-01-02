"""``TaskRunner`` mirrors a run onto its shared workflow run, best-effort once attached.

Pins the workflow-history port (``kiro_crew.taskrunner_parts.workflow_port``) through the
runner itself: each terminal status reaches the service as its own call, a publication
failure is logged and never fails the run, a task-snapshot failure while a run is being
registered is the one error that passes through, and the attachment gate refuses new work
until the service is attached.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.taskrunner import Project, Task, TaskRunner, WorkflowInitializing
from kiro_crew.testing.wait import await_until
from kiro_crew.workflow_memory import TaskSnapshotError


class _Service:
    """A workflow service that records every call and can fail any of them."""

    def __init__(self, *, failing: frozenset[str] = frozenset()) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        self.failing = failing
        self.registry = self

    async def persist_async(self, run_id: str, *, name: str | None = None) -> bool:
        self._record("persist_async", run_id, name=name)
        return True

    def _record(self, call: str, /, *args: Any, **kwargs: Any) -> None:
        self.calls.append((call, args, kwargs))
        if call in self.failing:
            raise RuntimeError(f"{call} is unavailable")

    async def begin_host_run(self, **kwargs: Any) -> str:
        self._record("begin_host_run", **kwargs)
        if "begin_host_run_snapshot" in self.failing:
            raise TaskSnapshotError("snapshot refused")
        return "wf-1"

    async def phase(self, run_id: str, title: str) -> None:
        self._record("phase", run_id, title)

    async def set_source(self, run_id: str, source: str, **kwargs: Any) -> bool:
        self._record("set_source", run_id, source, **kwargs)
        return True

    async def pause(self, run_id: str, *, reopen_task_id: str | None = None) -> bool:
        self._record("pause", run_id)
        return True

    async def rebind(self, run_id: str, task: Any, *, task_id: str = "") -> bool:
        self._record("rebind", run_id, task_id=task_id)
        return True

    async def finish(self, run_id: str, result: Any, *, duration_s: float = 0.0) -> None:
        self._record("finish", run_id, result)

    async def fail(self, run_id: str, error: str, *, where: str = "host") -> None:
        self._record("fail", run_id, error, where=where)

    async def cancel_host_run(self, run_id: str, reason: str = "cancelled") -> None:
        self._record("cancel_host_run", run_id, reason)

    async def delete_run(self, run_id: str) -> bool:
        self._record("delete_run", run_id)
        return True

    def status(self, run_id: str) -> dict[str, Any] | None:
        self._record("status", run_id)
        return {"run_id": run_id}


def _runner(tmp_path: Path, service: _Service | None) -> TaskRunner:
    return TaskRunner(
        sessions=MagicMock(), auto_test=False, work_dir=tmp_path, workflow_service=service
    )


def _run(tmp_path: Path, status: str, *, error: str = "") -> Project:
    run = Project(spec_path=str(tmp_path / "spec.md"), spec_content="s", status=status)
    run.task_id = "r1"
    run.workflow_run_id = "wf-1"
    run.error = error
    run.tasks = [Task(index=1, title="one", description="the only step")]
    return run


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "error", "expected"),
    [
        ("completed", "", ("finish", ("wf-1", {"task_id": "r1", "status": "completed"}), {})),
        ("paused", "", ("pause", ("wf-1",), {})),
        (
            "cancelled",
            "stopped by operator",
            ("cancel_host_run", ("wf-1", "stopped by operator"), {}),
        ),
        ("cancelled", "", ("cancel_host_run", ("wf-1", "cancelled"), {})),
        ("failed", "step 1 failed", ("fail", ("wf-1", "step 1 failed"), {"where": "taskrunner"})),
        ("failed", "", ("fail", ("wf-1", "TaskRunner failed"), {"where": "taskrunner"})),
    ],
)
async def test_each_terminal_status_reaches_the_service_as_its_own_call(
    tmp_path: Path, status: str, error: str, expected: tuple[str, tuple[Any, ...], dict[str, Any]]
) -> None:
    service = _Service()
    runner = _runner(tmp_path, service)
    await runner._workflow_finalize(_run(tmp_path, status, error=error))
    assert [c for c in service.calls if c[0] != "status"] == [expected]


@pytest.mark.asyncio
async def test_a_status_with_no_terminal_meaning_publishes_nothing(tmp_path: Path) -> None:
    service = _Service()
    await _runner(tmp_path, service)._workflow_finalize(_run(tmp_path, "running"))
    assert [c for c in service.calls if c[0] != "status"] == []


@pytest.mark.asyncio
async def test_a_failed_publication_is_logged_and_never_fails_the_run(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    service = _Service(failing=frozenset({"fail", "set_source", "status", "delete_run"}))
    runner = _runner(tmp_path, service)
    run = _run(tmp_path, "failed", error="boom")
    with caplog.at_level(logging.DEBUG, logger="kiro_crew.taskrunner"):
        await runner._workflow_finalize(run)
        await runner._workflow_set_plan(run)
        await runner._workflow_rebind(run)
        await runner._workflow_delete_link(run)
    messages = [r.getMessage() for r in caplog.records if r.name == "kiro_crew.taskrunner"]
    assert messages == [
        "TaskRunner workflow publication failed to save the run name",
        "TaskRunner workflow publication failed to finalize",
        "TaskRunner workflow plan publication failed",
        "TaskRunner workflow publication failed to bind",
        "delete linked workflow run failed for wf-1",
    ]


@pytest.mark.asyncio
async def test_a_failed_registration_is_logged_and_leaves_the_run_unlinked(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    service = _Service(failing=frozenset({"begin_host_run"}))
    run = _run(tmp_path, "planning")
    run.workflow_run_id = ""
    with caplog.at_level(logging.WARNING, logger="kiro_crew.taskrunner"):
        await _runner(tmp_path, service)._workflow_begin(run)
    assert run.workflow_run_id == ""
    records = [r for r in caplog.records if r.name == "kiro_crew.taskrunner"]
    assert [r.getMessage() for r in records] == ["TaskRunner workflow publication failed to start"]
    assert [str(r.exc_info[1]) for r in records if r.exc_info] == ["begin_host_run is unavailable"]


@pytest.mark.asyncio
async def test_a_snapshot_failure_while_registering_passes_through(tmp_path: Path) -> None:
    service = _Service(failing=frozenset({"begin_host_run_snapshot"}))
    run = _run(tmp_path, "planning")
    run.workflow_run_id = ""
    with pytest.raises(TaskSnapshotError):
        await _runner(tmp_path, service)._workflow_begin(run)


@pytest.mark.asyncio
async def test_a_plan_with_no_steps_publishes_no_source(tmp_path: Path) -> None:
    service = _Service()
    run = _run(tmp_path, "planned")
    run.tasks = []
    await _runner(tmp_path, service)._workflow_set_plan(run, pause=True)
    assert service.calls == []


@pytest.mark.asyncio
async def test_without_a_service_nothing_is_published_and_nothing_fails(tmp_path: Path) -> None:
    runner = _runner(tmp_path, None)
    run = _run(tmp_path, "failed", error="boom")
    await runner._workflow_finalize(run)
    await runner._workflow_set_plan(run)
    await runner._workflow_rebind(run)
    await runner._workflow_delete_link(run)
    assert run.workflow_run_id == "wf-1"


def test_new_work_waits_for_attachment_and_a_failed_host_says_restart(tmp_path: Path) -> None:
    runner = _runner(tmp_path, None)
    runner._require_workflow_ready()

    runner.defer_workflow_attachment()
    with pytest.raises(WorkflowInitializing) as pending:
        runner._require_workflow_ready()
    assert pending.value.code == "workflow_initializing"

    runner.defer_workflow_attachment(failed=True)
    with pytest.raises(WorkflowInitializing) as failed:
        runner._require_workflow_ready()
    assert failed.value.code == "workflow_initialization_failed"
    assert str(failed.value) == "Workflow initialization failed; restart the gateway."

    runner.attach_workflow_service(None)
    runner._require_workflow_ready()


def _paused(tmp_path: Path, service: _Service) -> tuple[TaskRunner, Project]:
    runner = _runner(tmp_path, service)
    run = _run(tmp_path, "paused")
    runner._runs = {"r1": run}
    return runner, run


@pytest.mark.asyncio
async def test_a_named_paused_run_is_cancelled_and_reaches_the_service(tmp_path: Path) -> None:
    service = _Service()
    runner, run = _paused(tmp_path, service)
    other = _run(tmp_path, "paused")
    other.task_id = "r2"
    runner._runs["r2"] = other

    assert await runner.cancel_paused("r1") is True
    assert run.status == "cancelled"
    assert [t.status.value for t in run.tasks] == [
        "cancelled"
    ]  # unfinished steps end cancelled too
    assert ("cancel_host_run", ("wf-1", "cancelled"), {}) in service.calls
    # Only the run that was named: another paused run stays resumable, whether
    # the cancel names no run or names one without asking for an exact match.
    runner.cancel()
    runner.cancel("r2")
    assert other.status == "paused"
    assert [t.status.value for t in other.tasks] == ["pending"]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["running", "cancelled", "completed"])
async def test_only_a_paused_or_planned_run_is_cancelled_by_cancel_paused(
    tmp_path: Path, status
) -> None:
    runner = _runner(tmp_path, _Service())
    run = _run(tmp_path, status)
    runner._runs = {"r1": run}

    assert await runner.cancel_paused("r1") is False
    assert await runner.cancel_paused("missing") is False
    assert run.status == status


@pytest.mark.asyncio
async def test_a_restart_waits_while_a_paused_run_is_still_being_cancelled(tmp_path: Path) -> None:
    runner, run = _paused(tmp_path, _Service())
    persisting = asyncio.Event()
    release = asyncio.Event()

    async def _persist() -> None:
        persisting.set()
        await release.wait()

    runner._apersist_runs = _persist  # type: ignore[method-assign]
    cancelling = asyncio.ensure_future(runner.cancel_paused("r1"))
    await await_until(persisting, what="the cancel to reach its persist step")
    # The cleanup that removes the worktree has not run yet: a restart now would
    # validate a workspace that cleanup is about to delete.
    with pytest.raises(ValueError, match="still finishing"):
        await runner._reserve_start("r1")
    release.set()
    await await_until(cancelling, what="the cancel to finish")
    assert cancelling.result() is True
    assert run.status == "cancelled"
    await runner._reserve_start("r1")  # the reservation was released


@pytest.mark.asyncio
async def test_a_cancel_loses_to_a_start_that_is_already_reserved(tmp_path: Path) -> None:
    runner, run = _paused(tmp_path, _Service())
    await runner._reserve_start("r1")  # a resume got there first

    assert await runner.cancel_paused("r1") is False
    assert run.status == "paused"
    assert [t.status.value for t in run.tasks] == ["pending"]


@pytest.mark.asyncio
async def test_a_failed_write_leaves_the_run_paused_and_cancellable_again(tmp_path: Path) -> None:
    runner, run = _paused(tmp_path, _Service())
    calls: list[int] = []

    async def _persist() -> None:
        calls.append(1)
        if len(calls) == 1:
            raise OSError("disk full")

    runner._apersist_runs = _persist  # type: ignore[method-assign]
    with pytest.raises(OSError, match="disk full"):
        await runner.cancel_paused("r1")
    assert run.status == "paused"
    assert [t.status.value for t in run.tasks] == ["pending"]

    assert await runner.cancel_paused("r1") is True  # the operator can try again
    assert run.status == "cancelled"


@pytest.mark.asyncio
async def test_cancelling_a_paused_run_never_removes_a_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    finalize = AsyncMock()
    monkeypatch.setattr("kiro_crew.git_coord.finalize", finalize)
    runner, run = _paused(tmp_path, _Service())
    run.branch_name = "crew/r1"
    run.worktree_path = str(tmp_path / "wt")

    assert await runner.cancel_paused("r1") is True
    finalize.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_plan_waiting_for_approval_is_cancelled(tmp_path: Path) -> None:
    service = _Service()
    runner = _runner(tmp_path, service)
    run = _run(tmp_path, "planned")  # a new plan: planned, with its Workflows run paused
    runner._runs = {"r1": run}

    assert await runner.cancel_paused("r1") is True
    assert run.status == "cancelled"
    assert [t.status.value for t in run.tasks] == ["cancelled"]
    assert ("cancel_host_run", ("wf-1", "cancelled"), {}) in service.calls


@pytest.mark.asyncio
async def test_a_failed_write_puts_a_planned_run_back_to_planned(tmp_path: Path) -> None:
    runner = _runner(tmp_path, _Service())
    run = _run(tmp_path, "planned")
    runner._runs = {"r1": run}

    async def _persist() -> None:
        raise OSError("disk full")

    runner._apersist_runs = _persist  # type: ignore[method-assign]
    with pytest.raises(OSError, match="disk full"):
        await runner.cancel_paused("r1")
    assert run.status == "planned"


@pytest.mark.asyncio
async def test_a_cancel_loses_to_a_settle_already_running(tmp_path: Path) -> None:
    runner, run = _paused(tmp_path, _Service())
    settling = asyncio.ensure_future(asyncio.sleep(3600))
    runner._stop_settles["r1"] = settling
    try:
        assert await runner.cancel_paused("r1") is False
        assert run.status == "paused"
    finally:
        settling.cancel()


@pytest.mark.asyncio
async def test_a_cancel_loses_to_a_driver_that_is_still_running(tmp_path: Path) -> None:
    runner, run = _paused(tmp_path, _Service())
    driver = asyncio.ensure_future(asyncio.sleep(3600))
    runner._tasks["r1"] = driver
    try:
        assert await runner.cancel_paused("r1") is False
        assert run.status == "paused"
    finally:
        driver.cancel()
