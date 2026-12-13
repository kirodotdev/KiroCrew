"""Workflow retention applies to task admission as well as run checkpoints, with the runtime fabric on."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from kiro_crew.taskq import model
from kiro_crew.taskq.adapters.runner import RunnerAdmission, RunnerLane
from kiro_crew.taskq.store import TaskStore
from kiro_crew.testing.wait import async_wait_until, await_until
from kiro_crew.workflows import service

#: A run's own admission lane is the runtime fabric's (``conftest_limits_on``);
#: ``test_workflow_taskq_retention.py`` pins main's shared lane with it off.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

CANARY = "TRANSIENT_WORKFLOW_BODY"


def _runner(monkeypatch, admission, mode, agent, run_id="retention", width=1):
    """A run of *width* whose own admission lane is the run's ``lane`` attribute.

    Each run admits its steps through a lane of its own (``RunnerAdmission.with_lane``);
    the store and the pressure check stay the shared admission's.
    """
    monkeypatch.setattr(service, "build_agent_fn", lambda *args, **kwargs: agent)
    views: list[RunnerAdmission] = []
    real_with_lane = RunnerAdmission.with_lane

    def with_lane(self, lane):
        views.append(real_with_lane(self, lane))
        return views[-1]

    monkeypatch.setattr(RunnerAdmission, "with_lane", with_lane)
    workflows = service.WorkflowService(
        sessions=object(), persist=False, pool_agents=False, concurrency=width
    )
    workflows.attach_task_admission(admission)
    scope = SimpleNamespace(memory_mode=mode, validate=AsyncMock())
    runner = workflows._runner(run_id, session_key="chat:owner", memory_scope=scope)
    runner.lane = views[-1].lane
    return runner


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["persistent", "incognito", "temporary"])
@pytest.mark.parametrize("outcome", ["done", "failed", "cancelled"])
async def test_workflow_taskq_retains_only_persistent_calls(tmp_path, monkeypatch, mode, outcome):
    store = TaskStore(tmp_path / "tasks.db", network_fs=False).open()
    admission = RunnerAdmission(store, lane=RunnerLane(1), require_store=True)

    async def agent(prompt, opts):
        assert runner.lane.running == 1
        if outcome == "failed":
            raise RuntimeError(CANARY)
        if outcome == "cancelled":
            raise asyncio.CancelledError
        return prompt

    try:
        runner = _runner(monkeypatch, admission, mode, agent)
        if outcome == "done":
            assert await runner._agent_fn(CANARY, {"session": CANARY}) == CANARY
        else:
            expected = RuntimeError if outcome == "failed" else asyncio.CancelledError
            with pytest.raises(expected):
                await runner._agent_fn(CANARY, {"session": CANARY})
        assert runner.lane.running == runner.lane.waiting == 0
        rows = store.list_rows(kind=model.KIND_WORKFLOW_AGENT)
        if mode == "persistent":
            assert len(rows) == 1 and rows[0].state == outcome
            assert rows[0].params["session"] == CANARY
        else:
            assert rows == []
            assert store.events("workflow:retention:agent1") == []
    finally:
        store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["incognito", "temporary"])
async def test_restricted_workflow_keeps_pressure_and_its_runs_cap(tmp_path, monkeypatch, mode):
    store = TaskStore(tmp_path / "tasks.db", network_fs=False).open()
    decision = SimpleNamespace(admitted=False, reason="memory pressure")
    deferred = asyncio.Event()
    released = asyncio.Event()

    async def sleep(delay):
        deferred.set()
        await released.wait()

    admission = RunnerAdmission(
        store, lane=RunnerLane(1), pressure=lambda: decision, sleep=sleep, require_store=True
    )
    agent = AsyncMock(return_value="complete")
    task = None
    try:
        runner = _runner(monkeypatch, admission, mode, agent)
        task = asyncio.create_task(runner._agent_fn(CANARY, {}))
        await await_until(deferred, what="deferred")
        agent.assert_not_awaited()
        assert store.list_rows() == []
        runner.lane.set_effective_cap(0)
        decision.admitted = True
        released.set()
        await async_wait_until(
            lambda: runner.lane.waiting,
            describe=lambda: f"waiting={runner.lane.waiting}",
        )
        assert runner.lane.waiting == 1
        agent.assert_not_awaited()
        runner.lane.set_effective_cap(1)
        assert await await_until(task, what="agent task") == "complete"
        agent.assert_awaited_once()
        assert store.list_rows() == []
        assert runner.lane.running == 0
    finally:
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["incognito", "temporary"])
async def test_restricted_workflow_dependency_retry_never_reaches_durable_coordinator(
    tmp_path, monkeypatch, mode
):
    from kiro_crew.taskq.dependency import KIND_RATE_LIMITED, SIGNAL_ATTR, DependencySignal

    store = TaskStore(tmp_path / "tasks.db", network_fs=False).open()
    sleeps = []
    calls = []

    async def sleep(delay):
        assert runner.lane.running == 0
        sleeps.append(delay)

    coordinator = SimpleNamespace(report=Mock(side_effect=AssertionError("durable report")))
    admission = RunnerAdmission(
        store, lane=RunnerLane(1), coordinator=coordinator, clock=lambda: 100, sleep=sleep
    )

    async def agent(prompt, opts):
        calls.append(prompt)
        if len(calls) == 1:
            error = RuntimeError(CANARY)
            setattr(
                error,
                SIGNAL_ATTR,
                DependencySignal(
                    kind=KIND_RATE_LIMITED,
                    dependency_scope="provider",
                    source="test",
                    retry_at=130,
                    detail=CANARY,
                ),
            )
            raise error
        return "complete"

    try:
        runner = _runner(monkeypatch, admission, mode, agent)
        assert await runner._agent_fn(CANARY, {}) == "complete"
        assert calls == [CANARY, CANARY] and sleeps == [30]
        coordinator.report.assert_not_called()
        assert store.list_rows() == []
        assert runner.lane.running == runner.lane.waiting == 0
    finally:
        store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["incognito", "temporary"])
async def test_restricted_workflow_holds_its_own_width_and_releases_cancelled_wait(
    tmp_path, monkeypatch, mode
):
    """A run's steps wait on the run's own lane, so a persistent run beside it is not
    held, and a step cancelled while it waits gives its place back."""
    store = TaskStore(tmp_path / "tasks.db", network_fs=False).open()
    admission = RunnerAdmission(store, lane=RunnerLane(1))
    started: list[str] = []
    finish = asyncio.Event()

    async def agent(prompt, opts):
        started.append(prompt)
        await finish.wait()
        return prompt

    tasks: list[asyncio.Task] = []
    try:
        persistent = _runner(monkeypatch, admission, "persistent", agent, "persistent")
        transient = _runner(monkeypatch, admission, mode, agent, "transient")
        tasks.append(asyncio.create_task(transient._agent_fn("first", {})))
        await async_wait_until(lambda: started == ["first"], describe=lambda: f"{started}")
        tasks.append(asyncio.create_task(persistent._agent_fn("persistent", {})))
        await async_wait_until(lambda: "persistent" in started, describe=lambda: f"{started}")
        waiting = asyncio.create_task(transient._agent_fn(CANARY, {}))
        tasks.append(waiting)
        await async_wait_until(
            lambda: transient.lane.waiting,
            describe=lambda: f"waiting={transient.lane.waiting}",
        )
        assert transient.lane.running == transient.lane.waiting == 1
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert transient.lane.waiting == 0
        finish.set()
        assert await tasks[0] == "first" and await tasks[1] == "persistent"
        assert transient.lane.running == persistent.lane.running == 0
        assert CANARY not in started
        assert [row.id for row in store.list_rows()] == ["workflow:persistent:agent1"]
    finally:
        finish.set()
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        store.close()


@pytest.mark.asyncio
async def test_a_run_started_before_the_coordinator_reports_its_wait_to_it(tmp_path, monkeypatch):
    """A run's lane is made when the run starts. A coordinator the gateway attaches
    later (its store opened late) owns every wait from then on, and nothing scans
    the ledger any more, so that run's dependency wait must reach it too."""
    from kiro_crew.taskq.dependency import KIND_RATE_LIMITED, SIGNAL_ATTR, DependencySignal

    store = TaskStore(tmp_path / "tasks.db", network_fs=False).open()
    reported: list[str] = []
    coordinator = SimpleNamespace(
        report=Mock(
            side_effect=lambda task_id, *a, **k: reported.append(task_id)
            or SimpleNamespace(outcome="fail")
        ),
        forget=Mock(),
    )
    admission = RunnerAdmission(store, lane=RunnerLane(1), clock=lambda: 100, require_store=True)

    async def agent(prompt, opts):
        error = RuntimeError(CANARY)
        signal = DependencySignal(
            kind=KIND_RATE_LIMITED, dependency_scope="provider", source="test", retry_at=130
        )
        setattr(error, SIGNAL_ATTR, signal)
        raise error

    task = None
    try:
        runner = _runner(monkeypatch, admission, "persistent", agent)
        admission.attach_coordinator(coordinator)  # the store-ready pass, after the start
        task = asyncio.create_task(runner._agent_fn(CANARY, {}))
        await async_wait_until(
            lambda: reported
            or [r for r in store.list_rows() if r.state == model.WAITING_DEPENDENCY],
            describe=lambda: f"reported={reported} rows={store.list_rows()}",
        )
        assert reported == ["workflow:retention:agent1"]
    finally:
        if task is not None and not task.done():
            task.cancel()
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)
        store.close()
