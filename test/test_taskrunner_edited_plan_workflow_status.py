"""An edited ended Task Runner run reads paused in its workflow run; real runner and service."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from taskrunner_helpers import _make_mock_sessions

import kiro_crew.taskrunner as taskrunner_module
from kiro_crew.task_models import TaskStatus
from kiro_crew.taskrunner import TaskRunner, WorkflowInitializing
from kiro_crew.testing.wait import await_until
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
            for _ in range(20):
                await asyncio.sleep(0)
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


async def test_a_step_edit_queued_behind_a_plan_edit_is_refused_not_lost(tmp_path: Path) -> None:
    runner, _svc, run = await _planned(tmp_path)
    plan, index = _steps(run, edit=" (plan)"), run.tasks[0].index
    async with runner._start_lock:  # held, as another run's admission holds it
        whole = asyncio.ensure_future(runner.update_plan(run.task_id, plan))
        step = asyncio.ensure_future(runner.update_task(run.task_id, index, {"title": "step"}))
        await asyncio.sleep(0)
    await await_until(whole, what="the plan edit")
    with pytest.raises(ValueError, match="changed while the edit waited"):
        await await_until(step, what="the step edit")
    assert [t.title for t in run.tasks] == [s["title"] for s in plan]
