"""An edited ended Task Runner run reads paused in its workflow run; real runner and service."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from taskrunner_helpers import _make_mock_sessions
from test_workflows_registry import gate_one_save

import kiro_crew.taskrunner as taskrunner_module
from kiro_crew.task_models import TaskStatus
from kiro_crew.taskrunner import TaskRunner, WorkflowInitializing
from kiro_crew.testing.wait import async_wait_until, await_until, until_parked
from kiro_crew.workflows.service import WorkflowService
from kiro_crew.workflows.store import WorkflowRunStore

pytestmark = pytest.mark.asyncio

_PLAN = "agents:\n  build:\n    prompt: build it\n"


def _steps(run, *, edit: str = "") -> list[dict]:
    return [
        {"title": t.title + edit, "description": t.description, "depends_on": t.depends_on}
        for t in run.tasks
    ]


async def _planned(tmp_path: Path) -> tuple[TaskRunner, WorkflowService, object]:
    sessions = _make_mock_sessions()
    svc = WorkflowService(sessions=sessions, store=WorkflowRunStore(tmp_path / "wf"))
    runner = TaskRunner(
        sessions=sessions, auto_test=False, work_dir=tmp_path / "work", workflow_service=svc
    )
    run = await runner.plan(_PLAN, source="yaml")
    assert run.status == "planned"
    assert svc.status(run.workflow_run_id)["status"] == "paused"
    return runner, svc, run


async def _failed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    runner, svc, run = await _planned(tmp_path)

    async def _step_fails(*, run, task, **_kw) -> bool:
        task.status = TaskStatus.FAILED
        task.error = "tests failed"
        return False

    monkeypatch.setattr(taskrunner_module, "execute_single_task", _step_fails)
    monkeypatch.setattr(runner, "_try_replan", AsyncMock(return_value=False))
    monkeypatch.setattr(runner, "_extract_lesson", AsyncMock(return_value=None))
    await runner.execute_plan(run.task_id)
    await await_until(runner._tasks[run.task_id], what="the run ends")
    assert run.status == "failed"
    assert svc.status(run.workflow_run_id)["status"] == "failed"
    return runner, svc, run


async def _cancelled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    runner, svc, run = await _planned(tmp_path)
    assert await runner.cancel_paused(run.task_id) is True
    assert (run.status, svc.status(run.workflow_run_id)["status"]) == ("cancelled", "cancelled")
    return runner, svc, run


@pytest.mark.parametrize("ended", [_failed, _cancelled], ids=["failed", "cancelled"])
async def test_an_edited_ended_run_reads_paused_like_a_fresh_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ended
) -> None:
    runner, svc, run = await ended(tmp_path, monkeypatch)
    svc.attach_task_runner(runner)  # as the gateway does, so Cancel reaches the Task Runner
    await runner.update_plan(run.task_id, _steps(run, edit=" (edited)"))
    snap = svc.status(run.workflow_run_id)
    assert (snap["status"], snap["error"]) == ("paused", None), snap
    assert "(edited)" in (svc.result(run.workflow_run_id) or {}).get("source", "")
    assert svc.registry.get(run.workflow_run_id).task is None  # Stop then stops the run itself
    assert await svc.cancel(run.workflow_run_id) is True
    assert svc.status(run.workflow_run_id)["status"] == "cancelled"


@pytest.mark.parametrize("ended", [_failed, _cancelled], ids=["failed", "cancelled"])
async def test_the_edited_run_still_starts_and_ends_on_the_same_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ended
) -> None:
    runner, svc, run = await ended(tmp_path, monkeypatch)
    await runner.update_plan(run.task_id, _steps(run, edit=" (edited)"))

    async def _step_passes(*, run, task, **_kw) -> bool:
        task.status = TaskStatus.PASSED
        task.result = "ok"
        return True

    monkeypatch.setattr(taskrunner_module, "execute_single_task", _step_passes)
    await runner.execute_plan(run.task_id)
    await await_until(runner._tasks[run.task_id], what="the run ends")
    assert run.status == "completed"
    assert svc.status(run.workflow_run_id)["status"] == "finished"
    assert [r["run_id"] for r in svc.list_runs()] == [run.workflow_run_id]
    events = [e["type"] for e in svc.result(run.workflow_run_id)["events"]]
    assert [t for t in events if t.startswith("run_") and t != "run_started"] == ["run_finished"]


async def test_overlapping_edits_reopen_the_record_with_the_plan_they_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, svc, run = await _failed(tmp_path, monkeypatch)
    save, store_save, reopens, second = runner._apersist_runs, svc.registry._store.save, [], []
    saved_status: dict[str, str] = {}

    async def _save_while_another_edit_runs() -> None:
        saving = asyncio.ensure_future(save())
        if not second:  # a second edit arrives while this one's runs.json write is out
            second.append(
                asyncio.ensure_future(runner.update_plan(run.task_id, _steps(run, edit=" (B)")))
            )
            await until_parked(runner._edit_locks[run.task_id])
        await saving

    def _spy(run_id: str, payload: dict) -> None:
        if payload["status"] == "paused" and saved_status.get(run_id, "failed") == "failed":
            saved = runner._runs_path().read_text(encoding="utf-8")
            reopens.append(("(B)" in payload["source"], "(B)" in saved))
        saved_status[run_id] = payload["status"]
        store_save(run_id, payload)

    monkeypatch.setattr(runner, "_apersist_runs", _save_while_another_edit_runs)
    monkeypatch.setattr(svc.registry._store, "save", _spy)
    await runner.update_plan(run.task_id, _steps(run, edit=" (A)"))
    await await_until(second[0], what="the second edit")
    assert [source == saved for source, saved in reopens] == [True], reopens


async def test_an_unsaved_reopen_refuses_the_edit_as_retryable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, svc, run = await _failed(tmp_path, monkeypatch)

    def _disk_full(run_id: str, payload: dict) -> None:
        raise OSError("disk full")

    with monkeypatch.context() as disk_full:
        disk_full.setattr(svc.registry._store, "save", _disk_full)
        with pytest.raises(WorkflowInitializing) as refused:
            await runner.update_plan(run.task_id, _steps(run, edit=" (edited)"))
        assert refused.value.code == "workflow_checkpoint_failed"
        assert svc.status(run.workflow_run_id)["status"] == "failed"
        assert [r["status"] for r in WorkflowRunStore(tmp_path / "wf").load_all()] == ["failed"]
    await runner.update_plan(run.task_id, _steps(run, edit=" (edited)"))
    assert svc.status(run.workflow_run_id)["status"] == "paused"


async def test_a_stop_while_the_reopen_is_written_stops_the_edited_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, svc, run = await _failed(tmp_path, monkeypatch)
    svc.attach_task_runner(runner)  # as the gateway does, so Cancel reaches the Task Runner
    written, release = gate_one_save(
        monkeypatch, svc.registry, run.workflow_run_id, lambda p: p["status"] == "paused"
    )
    cancel, stop_waits = svc.registry.cancel, asyncio.Event()

    async def _cancel(run_id: str) -> bool:
        stop_waits.set()  # it runs on to its first wait before the test resumes
        return await cancel(run_id)

    monkeypatch.setattr(svc.registry, "cancel", _cancel)
    edit = asyncio.ensure_future(runner.update_plan(run.task_id, _steps(run, edit=" (edited)")))
    try:
        await async_wait_until(written.is_set, describe=lambda: "the paused record's write")
        stop = asyncio.ensure_future(svc.cancel(run.workflow_run_id))  # Stop in Workflows
        await await_until(stop_waits, what="the stop reaching the registry")
        assert not stop.done()
    finally:
        release.set()
    await await_until(edit, what="the edit")
    assert await await_until(stop, what="the stop") is True
    assert run.status == "cancelled"
    assert svc.status(run.workflow_run_id)["status"] == "cancelled"


async def test_a_stop_queued_before_the_reopen_takes_its_lock_stops_the_edited_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, svc, run = await _failed(tmp_path, monkeypatch)
    svc.attach_task_runner(runner)  # as the gateway does, so Cancel reaches the Task Runner
    reopen, stops = svc.registry.reopen_host_run_paused_async, []

    async def _reopen_with_a_stop_queued(run_id: str, *, task_id: str) -> bool:
        stops.append(asyncio.ensure_future(svc.cancel(run_id)))  # Stop in Workflows, already queued
        return await reopen(run_id, task_id=task_id)

    monkeypatch.setattr(svc.registry, "reopen_host_run_paused_async", _reopen_with_a_stop_queued)
    await runner.update_plan(run.task_id, _steps(run, edit=" (edited)"))
    assert await await_until(stops[0], what="the stop") is True
    assert run.status == "cancelled"
    assert svc.status(run.workflow_run_id)["status"] == "cancelled"


async def test_a_step_edit_of_another_run_does_not_wait_for_a_plan_edit_save(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, _svc, held = await _planned(tmp_path)
    other = await runner.plan(_PLAN, source="yaml")
    save, saving, release = runner._apersist_runs, asyncio.Event(), asyncio.Event()

    async def _held_save() -> None:
        if not saving.is_set():
            saving.set()
            await await_until(release, what="the test releasing the plan edit's save")
        await save()

    monkeypatch.setattr(runner, "_apersist_runs", _held_save)
    edit = asyncio.ensure_future(runner.update_plan(held.task_id, _steps(held, edit=" (A)")))
    try:
        await await_until(saving, what="the plan edit's save")
        index = other.tasks[0].index
        step = await await_until(
            asyncio.ensure_future(runner.update_task(other.task_id, index, {"title": "B"})),
            what="the other run's step edit",
        )
        assert step["title"] == "B"
    finally:
        release.set()
    await await_until(edit, what="the plan edit")


async def test_a_step_edit_sent_after_a_plan_edit_waits_for_it_behind_an_admission(
    tmp_path: Path,
) -> None:
    runner, _svc, run = await _planned(tmp_path)
    plan, index = _steps(run, edit=" (plan)"), run.tasks[0].index
    async with runner._start_lock:  # held, as another run's admission holds it
        whole = asyncio.ensure_future(runner.update_plan(run.task_id, plan))
        await until_parked(runner._start_lock)
        step = asyncio.ensure_future(runner.update_task(run.task_id, index, {"title": "step"}))
        await until_parked(runner._edit_locks[run.task_id])  # the plan edit holds it
    await await_until(whole, what="the plan edit")
    with pytest.raises(ValueError, match="changed while the edit waited"):
        await await_until(step, what="the step edit")
    assert [t.title for t in run.tasks] == [s["title"] for s in plan]


@pytest.mark.parametrize("replaced_by", [2, 3], ids=["fewer-steps", "as-many-steps"])
async def test_a_retry_queued_behind_a_plan_edit_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replaced_by: int
) -> None:
    sessions = _make_mock_sessions()
    svc = WorkflowService(sessions=sessions, store=WorkflowRunStore(tmp_path / "wf"))
    runner = TaskRunner(
        sessions=sessions, auto_test=False, work_dir=tmp_path / "work", workflow_service=svc
    )
    run = await runner.plan(
        "agents:\n  one:\n    prompt: one\n  two:\n    prompt: two\n    depends_on: [one]\n"
        "  three:\n    prompt: three\n    depends_on: [two]\n",
        source="yaml",
    )
    ran: list[str] = []

    async def _third_fails(*, run, task, **_kw) -> bool:
        ran.append(task.title)
        task.status = TaskStatus.FAILED if task.title == "Three" else TaskStatus.PASSED
        return task.status == TaskStatus.PASSED

    monkeypatch.setattr(taskrunner_module, "execute_single_task", _third_fails)
    monkeypatch.setattr(runner, "_try_replan", AsyncMock(return_value=False))
    monkeypatch.setattr(runner, "_extract_lesson", AsyncMock(return_value=None))
    await runner.execute_plan(run.task_id)
    await await_until(runner._tasks[run.task_id], what="the first attempt")
    third = max(t.index for t in run.tasks)
    ran.clear()
    replacement = [
        {"title": f"New {n}", "description": str(n), "depends_on": [n - 1] if n > 1 else []}
        for n in range(1, replaced_by + 1)
    ]
    async with runner._start_lock:  # held, as another run's admission holds it
        edit = asyncio.ensure_future(runner.update_plan(run.task_id, replacement))
        await until_parked(runner._start_lock)
        retry = asyncio.ensure_future(runner.retry_from_task(run.task_id, third))
        await until_parked(runner._start_lock, count=2)
    await await_until(edit, what="the plan edit")
    with pytest.raises(ValueError, match="changed while the retry waited"):
        await await_until(retry, what="the retry")
    assert ran == [] and [t.title for t in run.tasks] == [s["title"] for s in replacement]


async def test_a_step_edit_queued_behind_a_plan_edit_is_refused_not_lost(tmp_path: Path) -> None:
    runner, _svc, run = await _planned(tmp_path)
    plan, index = _steps(run, edit=" (plan)"), run.tasks[0].index
    edits = runner._edit_locks.setdefault(run.task_id, asyncio.Lock())
    async with edits:  # held, so both edits of this run queue in order
        whole = asyncio.ensure_future(runner.update_plan(run.task_id, plan))
        step = asyncio.ensure_future(runner.update_task(run.task_id, index, {"title": "step"}))
        await until_parked(edits, count=2)
    await await_until(whole, what="the plan edit")
    with pytest.raises(ValueError, match="changed while the edit waited"):
        await await_until(step, what="the step edit")
    assert [t.title for t in run.tasks] == [s["title"] for s in plan]
