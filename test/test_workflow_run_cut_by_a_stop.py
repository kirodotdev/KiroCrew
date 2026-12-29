"""A workflow run whose step a gateway stop cuts is told to its chat by the next start."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from kiro_crew.dashboard import interrupted_job_turns
from kiro_crew.workflows.registry import RunRegistry, start_background_run
from kiro_crew.workflows.store import WorkflowRunStore

CUT = "WorkflowStepInterrupted: agent turn was stopped before it finished"
INTERRUPTED = "interrupted: gateway restarted while running"


def _registry(root, told):
    registry = RunRegistry(store=WorkflowRunStore(root))
    registry.set_on_done(lambda run_id, snap: told.append((run_id, snap["status"], snap["error"])))
    return registry


async def _started(registry, outcome=("failed", CUT), **kwargs):
    """Start a run that ends with *outcome* once the returned gate opens."""
    gate = asyncio.Event()

    async def _run(_record):
        await gate.wait()
        status, error = outcome
        return "done" if status == "finished" else None, status, error, {}

    await start_background_run(
        registry,
        lambda record: _run(record),
        run_id="wf_000001",
        name="nightly",
        session_key="dashboard:chat-1",
        **kwargs,
    )
    return gate, registry.get("wf_000001").task


async def _told_by_the_next_start(root):
    told: list = []
    successor = _registry(root, told)
    await successor.load_persisted_async()
    successor.notify_runs_ended_by_restart()
    return told


@pytest.mark.asyncio
async def test_a_run_a_stop_cuts_is_told_by_the_next_start_only(tmp_path):
    told: list = []
    registry = _registry(tmp_path, told)
    gate, task = await _started(registry)

    await interrupted_job_turns.record_stop(
        SimpleNamespace(workflow_service=SimpleNamespace(registry=registry), _slots={}),
        restart=True,
    )
    gate.set()
    await task

    assert told == [], "the stopping gateway told a chat whose turn dies with it"
    assert await _told_by_the_next_start(tmp_path) == [("wf_000001", "failed", INTERRUPTED)]
    assert await _told_by_the_next_start(tmp_path) == [], "a second start told it again"


@pytest.mark.asyncio
async def test_a_driver_the_stop_cancels_leaves_its_run_to_the_next_start(tmp_path):
    told: list = []
    registry = _registry(tmp_path, told)
    _gate, task = await _started(registry)
    await asyncio.sleep(0)

    registry.begin_shutdown()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert told == []
    assert await _told_by_the_next_start(tmp_path) == [("wf_000001", "failed", INTERRUPTED)]


@pytest.mark.asyncio
async def test_a_run_that_finishes_during_the_stop_keeps_its_result(tmp_path):
    told: list = []
    registry = _registry(tmp_path, told)
    gate, task = await _started(registry, outcome=("finished", None))

    registry.begin_shutdown()
    gate.set()
    await task

    assert told == [("wf_000001", "finished", None)]
    assert await _told_by_the_next_start(tmp_path) == []


@pytest.mark.asyncio
async def test_a_run_a_person_cancelled_stays_cancelled_through_a_stop(tmp_path):
    told: list = []
    registry = _registry(tmp_path, told)
    _gate, task = await _started(registry)
    await asyncio.sleep(0)

    assert await registry.cancel("wf_000001") is True
    registry.begin_shutdown()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert told == [("wf_000001", "cancelled", "cancelled")]
    assert await _told_by_the_next_start(tmp_path) == []


@pytest.mark.asyncio
async def test_a_run_kept_in_memory_only_settles_at_once(tmp_path):
    """An Incognito run is in no store, so no later start could tell its chat."""
    told: list = []
    registry = _registry(tmp_path, told)
    gate, task = await _started(registry, memory_mode="incognito")

    registry.begin_shutdown()
    gate.set()
    await task

    assert told == [("wf_000001", "failed", CUT)]


@pytest.mark.asyncio
async def test_a_run_no_record_was_written_for_settles_at_once(tmp_path, monkeypatch):
    told: list = []
    registry = _registry(tmp_path, told)
    monkeypatch.setattr(registry, "_persist_snapshot", lambda *_args: "disk full")
    gate, task = await _started(registry)

    registry.begin_shutdown()
    gate.set()
    await task

    assert told == [("wf_000001", "failed", f"disk full; {CUT}")]


@pytest.mark.asyncio
async def test_a_store_that_fails_only_at_the_stop_gives_one_notice(tmp_path, monkeypatch):
    """The record of the run's start is still there, and the next start tells from it."""
    told: list = []
    registry = _registry(tmp_path, told)
    gate, task = await _started(registry)
    monkeypatch.setattr(registry, "_persist_snapshot", lambda *_args: "read-only")

    registry.begin_shutdown()
    gate.set()
    await task

    assert told == []
    assert await _told_by_the_next_start(tmp_path) == [("wf_000001", "failed", INTERRUPTED)]


@pytest.mark.asyncio
async def test_a_failure_with_no_stop_under_way_is_told_at_once(tmp_path):
    told: list = []
    registry = _registry(tmp_path, told)
    gate, task = await _started(registry)
    gate.set()
    await task
    assert told == [("wf_000001", "failed", CUT)]
