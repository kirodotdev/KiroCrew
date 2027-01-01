"""A background Task Runner start's workflow run carries the name Projects shows.

It is registered under the spec file's stem before ``run()`` names the project, and a
person can rename a stopped project; these tests read ``workflow_list`` beside Projects.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from taskrunner_helpers import _make_mock_sessions

from kiro_crew.task_models import Project, TaskStatus
from kiro_crew.taskrunner import Task, TaskRunner
from kiro_crew.testing.wait import await_until
from kiro_crew.workflow_memory import TaskSnapshotError
from kiro_crew.workflows.service import WorkflowService
from kiro_crew.workflows.store import WorkflowRunStore

pytestmark = pytest.mark.asyncio


def _pair(
    tmp_path: Path, service: WorkflowService | None = None
) -> tuple[TaskRunner, WorkflowService]:
    service = service or WorkflowService(sessions=_make_mock_sessions(), persist=False)
    runner = TaskRunner(sessions=_make_mock_sessions(), auto_test=False, work_dir=tmp_path / "w")
    runner.attach_workflow_service(service)
    runner._decompose = AsyncMock(
        return_value=[Task(index=1, title="Build the page", description="build it")]
    )

    async def _passes(project, _history_key) -> None:
        for task in project.tasks:
            task.status = TaskStatus.PASSED

    runner._execute_tasks = AsyncMock(side_effect=_passes)
    return runner, service


def _only(runner: TaskRunner) -> Project:
    return next(iter(runner._runs.values()))


def _saved_name(runner: TaskRunner, task_id: str) -> str:  # Projects after a restart
    rows = json.loads(runner._runs_path().read_text(encoding="utf-8"))
    return next(r["name"] for r in rows if r["task_id"] == task_id)


def _listed_name(service: WorkflowService, run_id: str) -> str:
    return next(r["name"] for r in service.list_runs() if r["run_id"] == run_id)


async def _start(
    runner: TaskRunner, tmp_path: Path, text: str = "# Add a login page\n", name: str = ""
) -> Project:
    """Start ``TASK_3f9a1c2e.md`` (heading "Add a login page") in the background."""
    spec = tmp_path / "TASK_3f9a1c2e.md"
    spec.write_text(text, encoding="utf-8")
    task_id = await runner.start_background(str(spec), name=name, source="mcp")
    await await_until(runner._tasks[task_id], what="the run finishing")
    return runner._runs[task_id]


def _named(runner: TaskRunner, name: str = "Add a login page") -> bool:
    return any(r.name == name for r in runner._runs.values())


def _hook(runner: TaskRunner, service: WorkflowService, before, after=None) -> None:
    """Run ``before(point, name)`` ahead of each checkpoint and name publication."""
    checkpoint, publish = runner._apersist_runs, service.registry.persist_async

    async def _checkpoint() -> None:
        before("checkpoint", None)
        await checkpoint()
        (after or (lambda: None))()

    async def _publish(run_id: str, *, name: str | None = None) -> bool:
        if name is None:  # a checkpoint of the run's own state, not a rename
            return await publish(run_id)
        before("publish", name)
        published = await publish(run_id, name=name)
        if name == "Second name":  # Projects saves another rename meanwhile
            _only(runner).name = "Third name"
            await runner._apersist_runs()
        return published

    runner._apersist_runs = _checkpoint  # type: ignore[method-assign]
    service.registry.persist_async = _publish  # type: ignore[method-assign]


@pytest.mark.parametrize(
    ("how", "spec_text", "shown"),
    [
        ("start", "# Add a login page\n\nA form with two fields.\n", "Add a login page"),
        ("start", "A form with two fields.\n", "Task 3F9A1C2E"),
        ("named-start", "# Add a login page\n", "Login"),
        ("plan", "", "Login"),
    ],
    ids=["heading", "no-heading", "named-start", "plan"],
)
async def test_a_run_publishes_the_name_projects_shows(
    tmp_path: Path, how: str, spec_text: str, shown: str
) -> None:
    """A heading or stem, an explicit name and a plan's name all reach the record."""
    runner, service = _pair(tmp_path)
    if how == "plan":
        task_id = (await runner.plan("build the page", workflow_name="Login")).task_id
        await runner.execute_plan(task_id)
        await await_until(runner._tasks[task_id], what="the run finishing")
    else:
        name = "Login" if how == "named-start" else ""
        task_id = (await _start(runner, tmp_path, spec_text, name=name)).task_id
    run = runner._runs[task_id]
    assert run.status == "completed"
    assert next(r["name"] for r in runner.status()["runs"] if r["task_id"] == task_id) == shown
    assert _listed_name(service, run.workflow_run_id) == shown
    assert len(service.list_runs()) == 1


async def test_the_record_gets_the_name_the_checkpoint_saved(tmp_path: Path) -> None:
    """The record gets a name only once a checkpoint wrote it, never a later rename."""
    runner, service = _pair(tmp_path)
    pending: list[set[str]] = []
    written: list[set[str]] = []
    published: list[str] = []

    def _before(point: str, name: object) -> None:
        if point == "checkpoint":
            pending.append({r.name for r in runner._runs.values()})
            return
        assert any(name in names for names in written), f"{name!r} published before saved"
        published.append(str(name))

    def _after() -> None:
        written.append(pending.pop())
        for run in runner._runs.values():  # a Projects rename lands during the write
            run.name = "Renamed meanwhile" if run.name == "Add a login page" else run.name

    _hook(runner, service, _before, _after)
    run = await _start(runner, tmp_path)
    assert run.status == "completed"
    assert published == ["Add a login page", "Renamed meanwhile"]
    assert _listed_name(service, run.workflow_run_id) == "Renamed meanwhile"


async def test_a_name_write_lands_before_reads_show_it_and_a_failed_one_keeps_the_old(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    store = WorkflowRunStore(tmp_path / "wf")
    service = WorkflowService(sessions=_make_mock_sessions(), store=store)
    live_during_write: list[str] = []
    save = store.save

    def _save(run_id: str, store_json: dict) -> None:
        if store_json.get("name") == "Add a login page":
            live_during_write.append(service.registry._runs[run_id].name)
            raise OSError("read-only file system")
        save(run_id, store_json)

    monkeypatch.setattr(store, "save", _save)
    run = await _start(_pair(tmp_path, service)[0], tmp_path)
    run_id = run.workflow_run_id
    assert run.status == "completed"
    assert set(live_during_write) == {"TASK_3f9a1c2e"}
    assert _listed_name(service, run_id) == "TASK_3f9a1c2e"
    assert "failed to save the run name" in caplog.text
    assert not await service.registry.persist_async(run_id, name="Add a login page")
    assert _listed_name(service, run_id) == "TASK_3f9a1c2e"


async def test_the_name_survives_restarts_and_queued_checkpoints(tmp_path: Path) -> None:
    store_dir = tmp_path / "wf"
    service = WorkflowService(sessions=_make_mock_sessions(), store=WorkflowRunStore(store_dir))
    run_id = (await _start(_pair(tmp_path, service)[0], tmp_path)).workflow_run_id
    restarted = WorkflowService(sessions=_make_mock_sessions(), store=WorkflowRunStore(store_dir))
    assert restarted.status(run_id)["name"] == "Add a login page"

    registry = service.registry
    assert await asyncio.gather(
        registry.persist_async(run_id, name="New"), registry.persist_async(run_id)
    ) == [True, True]
    reloaded = WorkflowService(sessions=_make_mock_sessions(), store=WorkflowRunStore(store_dir))
    assert reloaded.status(run_id)["name"] == "New"


@pytest.mark.parametrize("how", ["fail", "cancel"])
async def test_a_failed_or_cancelled_rename_checkpoint_at_rebind(tmp_path: Path, how: str) -> None:
    runner, service = _pair(tmp_path)
    service.phase = AsyncMock(wraps=service.phase)  # type: ignore[method-assign]
    stopped: list[bool] = []

    def _fail(_point: str, _name: object) -> None:
        if how == "fail" and _point == "checkpoint" and _named(runner) and not stopped:
            stopped.append(True)
            raise TaskSnapshotError("Task snapshot persistence failed; retry the operation")

    def _cancel() -> None:  # after the write lands
        if how == "cancel" and _named(runner) and not stopped:
            stopped.append(True)
            raise asyncio.CancelledError

    _hook(runner, service, _fail, _cancel)
    run = await _start(runner, tmp_path)
    assert stopped == [True]
    assert run.status == ("completed" if how == "fail" else "cancelled")
    assert how == "cancel" or "Execution" in [c.args[1] for c in service.phase.await_args_list]
    assert _listed_name(service, run.workflow_run_id) == "Add a login page"


@pytest.mark.parametrize(
    ("scenario", "rename", "shown"),
    [
        ("cancel-in-checkpoint", "Renamed meanwhile", "Renamed meanwhile"),
        ("cancel-in-publish", "Renamed meanwhile", "Renamed meanwhile"),
        ("renamed-in-publish", "Second name", "Third name"),
        ("failed-checkpoint-renamed-in-publish", "Second name", "Third name"),
        ("skipped-checkpoint", "Unsaved name", "Add a login page"),
    ],
)
async def test_the_terminal_publication_ends_on_the_saved_name(
    tmp_path: Path, scenario: str, rename: str, shown: str
) -> None:
    """Whatever lands meanwhile, the finished record and the runs file name agree."""
    runner, service = _pair(tmp_path)
    finalize, passes, hits = runner._workflow_finalize, runner._execute_tasks.side_effect, []

    async def _renamed(project, history_key) -> None:
        await passes(project, history_key)
        project.name = rename
        if scenario != "skipped-checkpoint":  # what PATCH /api/projects/{id} does
            await runner._apersist_runs()

    async def _finalize(project: Project, *, duration_s: float = 0.0) -> None:
        hits.append("finalize")
        await finalize(project, duration_s=duration_s)

    def _before(point: str, _name: object) -> None:
        if scenario == "skipped-checkpoint" and _named(runner, rename):
            runner._persist_written = runner._persist_seq + 2  # a newer write claims the file
            hits.append("skipped")
        elif scenario == f"cancel-in-{point}" and hits == ["finalize"]:
            hits.append("cancel")
            runner._tasks[_only(runner).task_id].cancel()  # Cancel in Workflows does this
        elif scenario.startswith("failed") and point == "checkpoint" and hits == ["finalize"]:
            hits.append("failed")
            raise TaskSnapshotError("Task snapshot persistence failed; retry the operation")

    _hook(runner, service, _before)
    runner._execute_tasks.side_effect = _renamed
    runner._workflow_finalize = _finalize  # type: ignore[method-assign]
    if scenario.startswith("cancel"):
        with pytest.raises(asyncio.CancelledError):
            await _start(runner, tmp_path)
        assert hits == ["finalize", "cancel"]
    else:
        await _start(runner, tmp_path)
        assert ("skipped" in hits) == (scenario == "skipped-checkpoint")
        assert ("failed" in hits) == scenario.startswith("failed")
    run = _only(runner)
    assert service.status(run.workflow_run_id)["status"] == "finished"
    assert _saved_name(runner, run.task_id) == shown
    assert _listed_name(service, run.workflow_run_id) == shown


async def test_a_rename_before_a_retry_reaches_the_workflow_run(tmp_path: Path) -> None:
    runner, service = _pair(tmp_path)
    run = await runner.plan("build the page")
    run.tasks[0].status = TaskStatus.FAILED
    run.status = "failed"
    # PATCH /api/taskrunner/{id}/name does exactly this (dashboard/handlers/taskrunner.py).
    run.name = "Login page, second try"
    await runner._apersist_runs()

    await runner.retry_from_task(run.task_id, 1)
    await await_until(runner._tasks[run.task_id], what="the retried run finishing")
    assert run.status == "completed"
    assert _listed_name(service, run.workflow_run_id) == "Login page, second try"
    assert len(service.list_runs()) == 1
