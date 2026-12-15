"""A plan's run runtime is released when the plan ends without a run that continues.

``task_planner.decompose`` opens its session on the run's shared runtime
(``taskrunner:<task_id>:runtime``, ``SessionManager.open_task_session``), and the
manager keeps that process in ``_subagent_runtimes`` until someone releases the key.
An executed run's ``_cleanup_run_sessions`` does that at its end. A plan that fails
(no steps, the planning timeout, Cancel planning, a sandbox refusal, a failed commit)
and a planned run that is discarded never end as a run, so without their own release
one agent process per such plan stays alive until the gateway restarts.

The fake manager keeps the registry the real one keeps: an open registers the
runtime under its parent key, a release pops it. Counted: runtimes left registered.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from session_helpers import cfg_fixture  # noqa: F401 -- the fixture is requested by name

from kiro_crew.providers.base import LLMEvent
from kiro_crew.sandbox import SandboxUnavailableError
from kiro_crew.task_models import TaskStatus
from kiro_crew.taskrunner import TaskRunner
from kiro_crew.taskrunner_parts import run_scope
from kiro_crew.testing.wait import async_wait_until, await_until

_TWO_STEPS = json.dumps(
    {
        "steps": [
            {"title": "Write it", "description": "Write the module"},
            {"title": "Test it", "description": "Run the tests", "depends_on": [1]},
        ]
    }
)


class _Registry:
    """The ``_subagent_runtimes`` half of a ``SessionManager`` the planner reaches."""

    def __init__(self, reply: str) -> None:
        self.live: dict[str, object] = {}
        self.opened = 0
        self.releases = 0
        self.reply = reply
        self.events: list[str] = []
        self.released = asyncio.Event()

    def provider(self) -> MagicMock:
        provider = MagicMock()
        reply = self.reply

        async def _stream(message: str, **_kwargs: Any):
            yield LLMEvent(kind="text_chunk", text=reply)
            yield LLMEvent(kind="complete")

        provider.stream = _stream
        provider.approve_tool = AsyncMock()
        provider.reject_tool = AsyncMock()
        provider.context_usage_pct = MagicMock(return_value=0.0)
        return provider

    async def open_task_session(self, parent_key: str, session_key: str, **_kwargs: Any):
        # ``_get_or_bootstrap_run_runtime``: one process per parent key, reused.
        if parent_key not in self.live:
            self.live[parent_key] = object()
            self.opened += 1
        return self.provider(), True, False

    async def release_subagent_runtime(self, parent_key: str, **_kwargs: Any) -> bool:
        self.releases += 1
        self.events.append("release")
        self.released.set()
        return self.live.pop(parent_key, None) is not None


def _runner(tmp_path: Path, reply: str = _TWO_STEPS) -> tuple[TaskRunner, _Registry]:
    registry = _Registry(reply)
    sessions = MagicMock()
    sessions.get_pid = MagicMock(return_value=None)
    sessions._lock = asyncio.Lock()
    sessions._sessions = {}
    sessions.open_task_session = registry.open_task_session
    sessions.release_subagent_runtime = registry.release_subagent_runtime
    sessions.release = MagicMock()
    sessions.reset = AsyncMock()
    sessions.close_all = AsyncMock()
    runner = TaskRunner(sessions=sessions, auto_test=False, work_dir=tmp_path)
    runner._workflow_service = None
    return runner, registry


def _decompose_then(runner: TaskRunner, registry: _Registry, exc: BaseException):
    """A decompose that opens the run runtime, as the real one does, then fails."""

    async def _decompose(_input, _work_dir, task_id, **_kw):
        await registry.open_task_session(f"taskrunner:{task_id}:runtime", "decompose")
        raise exc

    runner._decompose = _decompose  # type: ignore[method-assign]


@pytest.mark.asyncio
@pytest.mark.parametrize("plans", [1, 5, 20])
async def test_a_plan_with_no_steps_leaves_no_run_runtime(tmp_path: Path, plans: int) -> None:
    runner, registry = _runner(tmp_path, "I could not split this into steps.")
    for _ in range(plans):
        with pytest.raises(ValueError, match="Could not generate a plan"):
            await runner.plan("do something", source="text")
    assert registry.opened == plans
    assert runner._runs == {}
    assert len(registry.live) == 0, f"{len(registry.live)} of {plans} run runtimes still alive"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("exc", "message"),
    [
        (asyncio.TimeoutError(), "Planning timed out"),
        (
            SandboxUnavailableError("no sandbox", kind="no_backend", detail="userns denied"),
            "Could not generate a plan",
        ),
    ],
)
async def test_a_timed_out_or_refused_plan_releases_its_runtime(
    tmp_path: Path, exc: BaseException, message: str
) -> None:
    runner, registry = _runner(tmp_path)
    _decompose_then(runner, registry, exc)
    with pytest.raises(ValueError, match=message):
        await runner.plan("do something", source="text")
    assert registry.opened == 1 and registry.live == {}


@pytest.mark.asyncio
async def test_cancel_planning_releases_the_runtime_and_reports_the_cancel(
    tmp_path: Path,
) -> None:
    runner, registry = _runner(tmp_path)
    entered = asyncio.Event()

    async def _decompose(_input, _work_dir, task_id, **_kw):
        await registry.open_task_session(f"taskrunner:{task_id}:runtime", "decompose")
        entered.set()
        await asyncio.Event().wait()

    runner._decompose = _decompose  # type: ignore[method-assign]
    task = asyncio.ensure_future(runner.plan("do something", source="text"))
    await await_until(entered, what="decompose opened the run runtime")
    task.cancel()
    with pytest.raises(ValueError, match="Planning was cancelled"):
        await await_until(task, what="the cancelled plan")
    assert registry.opened == 1 and registry.live == {}


@pytest.mark.asyncio
async def test_a_cancel_during_the_release_still_propagates_and_the_release_finishes(
    tmp_path: Path,
) -> None:
    runner, registry = _runner(tmp_path, "no steps")
    releasing, proceed = asyncio.Event(), asyncio.Event()
    real_release = registry.release_subagent_runtime

    async def _slow_release(key: str, **kw: Any) -> bool:
        releasing.set()
        await proceed.wait()
        return await real_release(key, **kw)

    runner._sessions.release_subagent_runtime = _slow_release
    task = asyncio.ensure_future(runner.plan("do something", source="text"))
    await await_until(releasing, what="the rollback reached the release")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await await_until(task, what="the plan cancelled in its rollback")
    proceed.set()
    await async_wait_until(lambda: not registry.live, describe=lambda: registry.live)
    assert registry.opened == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", ["workflow_begin", "persist"])
async def test_a_failed_commit_after_a_good_plan_releases_its_runtime(
    tmp_path: Path, fail: str
) -> None:
    runner, registry = _runner(tmp_path)
    if fail == "workflow_begin":
        runner._workflow_begin = AsyncMock(side_effect=RuntimeError("begin failed"))  # type: ignore[method-assign]
    else:
        runner._apersist_runs = AsyncMock(side_effect=RuntimeError("persist failed"))  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="failed"):
        await runner.plan("do something", source="text")
    assert registry.opened == 1 and registry.live == {}
    assert runner._runs == {}


@pytest.mark.asyncio
async def test_a_raising_release_keeps_the_original_error(tmp_path: Path) -> None:
    runner, registry = _runner(tmp_path, "no steps")
    runner._sessions.release_subagent_runtime = AsyncMock(side_effect=RuntimeError("kill failed"))
    with pytest.raises(ValueError, match="Could not generate a plan"):
        await runner.plan("do something", source="text")
    runner._sessions.release_subagent_runtime.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("plans", [1, 5, 20])
async def test_a_discarded_plan_leaves_no_run_runtime(tmp_path: Path, plans: int) -> None:
    runner, registry = _runner(tmp_path)
    task_ids = []
    for _ in range(plans):
        run = await runner.plan("do something", source="text")
        assert run.status == "planned"
        task_ids.append(run.task_id)
    assert registry.opened == plans
    # The Projects page's Discard on a planned run (DELETE /api/taskrunner/<id>).
    for task_id in task_ids:
        assert await runner.delete_run(task_id) is True
    assert runner._runs == {}
    assert len(registry.live) == 0, f"{len(registry.live)} of {plans} run runtimes still alive"


@pytest.mark.asyncio
async def test_a_plan_waiting_for_execute_keeps_its_runtime(tmp_path: Path) -> None:
    runner, registry = _runner(tmp_path)
    run = await runner.plan("do something", source="text")
    assert list(registry.live) == [f"taskrunner:{run.task_id}:runtime"]
    assert registry.releases == 0


@pytest.mark.asyncio
async def test_an_executed_plan_is_released_once_at_its_run_end(tmp_path: Path) -> None:
    runner, registry = _runner(tmp_path)
    run = await runner.plan("do something", source="text")
    assert registry.releases == 0

    async def _execute(project, _history_key):
        assert registry.live, "the run executes on the runtime its planning opened"
        for task in project.tasks:
            task.status = TaskStatus.PASSED

    runner._execute_tasks = AsyncMock(side_effect=_execute)  # type: ignore[method-assign]
    await runner.execute_plan(run.task_id)
    await await_until(runner._tasks[run.task_id], what="the executed run")
    assert registry.opened == 1 and registry.live == {}
    assert registry.releases == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["running", "completed", "failed"])
async def test_delete_run_releases_only_after_a_started_driver_cleaned_up(
    tmp_path: Path, status: str
) -> None:
    # A driver's ``finally`` awaits ``_cleanup_run_sessions`` under ``shield``: it resets
    # the run's sessions, then frees the runtime. A delete that cancels the driver in
    # its body, or already in that cleanup (a terminal status is published first),
    # must not kill the process under the cleanup, even when the driver ends first.
    runner, registry = _runner(tmp_path)
    run = await runner.plan("do something", source="text")
    runner._sessions._sessions[f"taskrunner:{run.task_id}:step-1"] = object()
    in_body, resetting, cleanup_done = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def _reset(_key: str, **_kwargs: Any) -> None:
        resetting.set()
        await cleanup_done.wait()
        registry.events.append("reset")

    runner._sessions.reset = _reset

    async def _driver() -> None:
        try:
            if status == "running":
                in_body.set()
                await asyncio.Event().wait()
        finally:
            try:
                await asyncio.shield(runner._cleanup_run_sessions(run))
            except asyncio.CancelledError:
                pass

    driver = asyncio.ensure_future(_driver())
    runner._tasks[run.task_id] = driver
    run.status = status
    await await_until(in_body if status == "running" else resetting, what="the driver's step")
    assert await runner.delete_run(run.task_id) is True
    await await_until(resetting, what="the driver's cleanup began")
    if status != "running":
        await await_until(driver, what="the driver, ended while its cleanup goes on")
        await async_wait_until(lambda: bool(registry.events or run_scope._RELEASES_AFTER_DRIVER))
        # The release after the driver is scheduling only (a shielded release task),
        # so these turns run it to its release unless it waits for the cleanup.
        for _ in range(5):
            await asyncio.sleep(0)
    assert registry.events == [], "the runtime was released under the driver's cleanup"
    assert list(registry.live) == [f"taskrunner:{run.task_id}:runtime"]
    cleanup_done.set()
    with contextlib.suppress(asyncio.CancelledError):
        await await_until(driver, what="the cancelled driver")
    await async_wait_until(lambda: registry.releases == 2, describe=lambda: registry.events)
    assert registry.events == ["reset", "release", "release"]
    assert registry.live == {}


@pytest.mark.asyncio
async def test_a_delete_after_the_driver_ended_waits_for_its_cleanup(tmp_path: Path) -> None:
    # A second cancel ends the driver on its shielded cleanup and the driver leaves
    # ``_tasks``; a delete then finds no live driver, and must still not kill the
    # process while that cleanup resets the run's sessions.
    runner, registry = _runner(tmp_path)
    run = await runner.plan("do something", source="text")
    runner._sessions._sessions[f"taskrunner:{run.task_id}:step-1"] = object()
    resetting, cleanup_done = asyncio.Event(), asyncio.Event()

    async def _reset(_key: str, **_kwargs: Any) -> None:
        resetting.set()
        await cleanup_done.wait()
        registry.events.append("reset")

    runner._sessions.reset = _reset
    unlinked = asyncio.Event()

    async def _unlink(_run: object) -> None:
        unlinked.set()

    runner._workflow_delete_link = _unlink  # type: ignore[method-assign]

    async def _driver() -> None:
        try:
            await asyncio.shield(runner._cleanup_run_sessions(run))
        except asyncio.CancelledError:
            pass

    driver = asyncio.ensure_future(_driver())
    run.status = "cancelled"
    await await_until(resetting, what="the driver's cleanup began")
    driver.cancel()
    await await_until(driver, what="the driver, ended while its cleanup goes on")
    deleting = asyncio.ensure_future(runner.delete_run(run.task_id))
    await await_until(unlinked, what="the delete reached its release")
    # From the unlink on the delete is scheduling only, so these turns reach its release.
    for _ in range(5):
        await asyncio.sleep(0)
    assert registry.events == [], "the runtime was released under the driver's cleanup"
    assert not deleting.done()
    cleanup_done.set()
    assert await await_until(deleting, what="the delete") is True
    assert registry.events == ["reset", "release", "release"]
    assert registry.live == {}


@pytest.mark.asyncio
async def test_delete_right_after_execute_releases_the_runtime_the_driver_never_ran(
    tmp_path: Path,
) -> None:
    # The driver task is created but has not started, so cancelling it skips its
    # finally: the release scheduled for after the driver frees the runtime.
    runner, registry = _runner(tmp_path)
    run = await runner.plan("do something", source="text")
    runner._execute_tasks = AsyncMock()  # type: ignore[method-assign]
    await runner.execute_plan(run.task_id)
    driver = runner._tasks[run.task_id]
    assert await runner.delete_run(run.task_id) is True
    with pytest.raises(asyncio.CancelledError):
        await await_until(driver, what="the unstarted driver")
    await await_until(registry.released, what="the release after the driver")
    runner._execute_tasks.assert_not_awaited()
    assert registry.live == {}


@pytest.mark.asyncio
async def test_cancelling_a_planned_run_releases_its_runtime(tmp_path: Path) -> None:
    # Cancel on a plan waiting for approval (``cancel_paused``) ends it for good, so
    # nothing else would free the runtime its planning opened; a later prune of the
    # finished run releases nothing.
    runner, registry = _runner(tmp_path)
    run = await runner.plan("do something", source="text")
    assert await runner.cancel_paused(run.task_id) is True
    assert run.status == "cancelled"
    assert registry.opened == 1 and registry.live == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["commit_rollback", "delete_run"])
async def test_a_cancel_during_the_workflow_unlink_still_releases(
    tmp_path: Path, path: str
) -> None:
    runner, registry = _runner(tmp_path)
    unlinking, proceed, unlinked = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def _blocked_unlink(_run) -> None:
        unlinking.set()
        await proceed.wait()
        unlinked.set()

    if path == "delete_run":
        run = await runner.plan("do something", source="text")
        call = runner.delete_run(run.task_id)
    else:
        runner._workflow_begin = AsyncMock(side_effect=RuntimeError("begin failed"))  # type: ignore[method-assign]
        call = runner.plan("do something", source="text")
    runner._workflow_delete_link = _blocked_unlink  # type: ignore[method-assign]
    task = asyncio.ensure_future(call)
    await await_until(unlinking, what="the rollback reached the workflow unlink")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await await_until(task, what="the call cancelled in its unlink")
    assert registry.opened == 1 and registry.live == {}
    proceed.set()
    if path == "commit_rollback":
        # The shielded unlink outlives the cancel; let it finish inside the test.
        await await_until(unlinked, what="the detached workflow unlink")


@pytest.mark.asyncio
async def test_deleting_a_terminal_run_or_a_yaml_plan_is_a_no_op(tmp_path: Path) -> None:
    runner, registry = _runner(tmp_path)
    done = await runner.plan("do something", source="text")
    await registry.release_subagent_runtime(f"taskrunner:{done.task_id}:runtime")
    done.status = "completed"
    yaml_plan = await runner.plan("agents:\n  first:\n    prompt: do a thing\n", source="yaml")
    assert registry.opened == 1
    assert await runner.delete_run(done.task_id) is True
    assert await runner.delete_run(yaml_plan.task_id) is True
    assert registry.live == {} and runner._runs == {}


@pytest.mark.asyncio
async def test_the_new_releases_leave_the_auto_approve_grant_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    grant = MagicMock()
    # Through the facade, which mirrors the patch onto every owner holding the name.
    monkeypatch.setattr("kiro_crew.taskrunner.safety_override", lambda: grant)
    runner, registry = _runner(tmp_path, "no steps")
    with pytest.raises(ValueError):
        await runner.plan("do something", source="text")
    registry.reply = _TWO_STEPS
    run = await runner.plan("do something", source="text")
    assert await runner.delete_run(run.task_id) is True
    assert registry.live == {}
    grant.deactivate_scope.assert_not_called()


@pytest.mark.asyncio
async def test_a_failed_plan_on_the_real_session_manager_kills_its_run_runtime(
    tmp_path: Path, cfg
) -> None:
    """The same failed plan through ``SessionManager.open_task_session`` itself."""
    from kiro_crew.session import SessionManager
    from kiro_crew.testing.ids import UNALLOCATABLE_PID

    created: list[MagicMock] = []

    def factory(session_key=None, agent=None, channel_id=None, **kwargs):
        runtime = MagicMock()
        runtime.is_alive = MagicMock(return_value=True)
        runtime.pid = UNALLOCATABLE_PID
        runtime.create_session = AsyncMock(
            side_effect=lambda **kw: MagicMock(
                session_id="step-session", memory_mode=kw.get("memory_mode", "persistent")
            )
        )
        runtime.terminate_session = AsyncMock()
        runtime.kill = AsyncMock()
        created.append(runtime)
        boot_handle = MagicMock()
        boot_handle.session_id = "bootstrap-sess"
        session_provider = MagicMock()
        session_provider._runtime = runtime
        session_provider._handle = boot_handle
        session_provider._owns_runtime = True
        provider = AsyncMock()
        provider.start = AsyncMock()
        provider.shutdown = AsyncMock()
        provider._client = session_provider
        return provider

    mgr = SessionManager(cfg, provider_factory=factory)
    runner = TaskRunner(sessions=mgr, auto_test=False, work_dir=tmp_path)
    try:
        with pytest.raises(ValueError):
            await await_until(
                asyncio.ensure_future(runner.plan("do something", source="text")),
                what="the failed plan",
            )
        assert len(created) == 1, "decomposition bootstrapped one run runtime"
        assert [k for k in mgr._subagent_runtimes if k.endswith(":runtime")] == []
        created[0].kill.assert_awaited_once()
    finally:
        await mgr.close_all()
