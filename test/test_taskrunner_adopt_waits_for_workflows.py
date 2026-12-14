"""The restart sweep resumes its runs once workflows attach, not never.

The dashboard defers TaskRunner admission until the WorkflowService recovers
(``defer_workflow_attachment``), and the gateway arms the adoption sweep at the
task-store-ready boundary, which does not wait for that recovery. A sweep that
reaches its resumes while workflows are still initializing must hold them
until the service attaches; refusing them leaves every interrupted run paused
for the rest of the gateway's life, with no notice. A failed initialization,
or a deferral made while the gateway stops, ends the hold.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
import test_taskrunner_taskq as taskq
from test_taskrunner import _make_mock_sessions
from test_taskrunner_taskq import _admission, _done, _gateway_lives_that_resumed, _provider, _run

from kiro_crew.taskq.adapters import runner as runner_adapter
from kiro_crew.taskq.reconcile import reconcile_on_boot
from kiro_crew.taskq.store import TaskStore
from kiro_crew.taskrunner import Step, TaskRunner
from kiro_crew.testing.wait import await_until

clock = taskq.clock  # the fixture, made visible to this module
_no_self_review = taskq._no_self_review

_RUN_IDS = ("a", "b")
_RESUMED = "Resumed after a gateway restart"


async def _sweep_decided_while_workflows_initialize(
    tmp_path: Path, clock: Any, monkeypatch: pytest.MonkeyPatch, store: TaskStore
) -> tuple[TaskRunner, asyncio.Task[Any], list[str]]:
    """The gateway's order after a restart, up to the sweep deciding its rows."""
    sessions = _make_mock_sessions()
    sessions.get_or_create = AsyncMock(return_value=(_provider(lambda n, m: _done()), True, False))
    runner = TaskRunner(sessions=sessions, auto_test=False, work_dir=tmp_path)
    titles: list[str] = []

    async def _notify(title, body, *args, **kw):
        titles.append(title)

    runner._on_notify = _notify
    # The dashboard defers attachment before it first yields, and the runs come
    # back paused from runs.json ...
    runner.defer_workflow_attachment()
    for run_id in _RUN_IDS:
        run = _run(tmp_path, Step(index=1, title="x", description="d"), task_id=run_id)
        run.status = "paused"
        runner._runs[run_id] = run

    decided = asyncio.Event()
    real_adopt = runner_adapter.adopt_orphaned_rows

    def adopt(*args, **kwargs):
        return real_adopt(*args, **kwargs)

    real_to_thread = asyncio.to_thread

    async def to_thread(fn, *args, **kwargs):
        if fn is adopt:  # on the loop, so the sweep goes straight on to its resumes
            try:
                return fn(*args, **kwargs)
            finally:
                decided.set()
        return await real_to_thread(fn, *args, **kwargs)

    monkeypatch.setattr(runner_adapter, "adopt_orphaned_rows", adopt)
    monkeypatch.setattr(asyncio, "to_thread", to_thread)
    # ... and the task-store-ready pass attaches admission, which arms the sweep.
    runner.attach_task_admission(_admission(store, clock))
    sweep = runner._adopt_inflight
    assert sweep is not None
    await await_until(decided, what="the sweep decided its rows")
    monkeypatch.setattr(asyncio, "to_thread", real_to_thread)
    return runner, sweep, titles


def _open_store(tmp_path: Path, clock: Any) -> TaskStore:
    path = tmp_path / "tasks.db"
    for run_id in _RUN_IDS:
        _gateway_lives_that_resumed(path, clock, f"taskrunner:{run_id}", run_id, 0)
    store = TaskStore(path, window=8, clock=clock, network_fs=False).open()
    reconcile_on_boot(store)
    return store


async def _sweep_outcome(sweep: asyncio.Task[Any]) -> Any:
    return (await await_until(asyncio.gather(sweep, return_exceptions=True), what="the sweep"))[0]


@pytest.mark.asyncio
async def test_a_sweep_that_runs_while_workflows_initialize_resumes_after_attach(
    tmp_path: Path, clock, monkeypatch
) -> None:
    store = _open_store(tmp_path, clock)
    try:
        runner, sweep, titles = await _sweep_decided_while_workflows_initialize(
            tmp_path, clock, monkeypatch, store
        )
        # Workflow recovery lands afterwards; the service attaches (standalone here).
        runner.attach_workflow_service(None)
        outcome = await _sweep_outcome(sweep)
        statuses = {run_id: runner._runs[run_id].status for run_id in _RUN_IDS}
        resumed = [t for t in titles if _RESUMED in t]
        assert len(resumed) == len(_RUN_IDS), (
            f"{len(resumed)} of {len(_RUN_IDS)} interrupted runs resumed after "
            f"workflows attached; sweep outcome {outcome!r}; run statuses {statuses}"
        )
        assert not isinstance(outcome, BaseException), outcome
        pending = [t for t in runner._tasks.values() if not t.done()]
        if pending:
            await await_until(asyncio.gather(*pending), what="the resumed runs ended")
        assert {runner._runs[run_id].status for run_id in _RUN_IDS} == {"completed"}
    finally:
        store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("settle", ["initialization_failed", "gateway_stopping"])
async def test_a_sweep_held_for_workflows_ends_when_attachment_will_not_come(
    tmp_path: Path, clock, monkeypatch, settle: str
) -> None:
    store = _open_store(tmp_path, clock)
    try:
        runner, sweep, titles = await _sweep_decided_while_workflows_initialize(
            tmp_path, clock, monkeypatch, store
        )
        if settle == "initialization_failed":
            runner.defer_workflow_attachment(failed=True)
        else:
            # The gateway's stop: the runner's shutdown gate first, then the
            # dashboard's stop-time deferral.
            runner.begin_shutdown()
            runner.defer_workflow_attachment()
        outcome = await _sweep_outcome(sweep)
        assert not isinstance(outcome, BaseException), outcome
        assert not [t for t in titles if _RESUMED in t]
        assert {runner._runs[run_id].status for run_id in _RUN_IDS} == {"paused"}
    finally:
        store.close()
