"""A Crew sub-agent that meets a spent 5-hour limit waits for its reset, then goes on.

The rule is ``kiro_crew.usage_limit_pause`` (spec: ``error-handling.md``, "Usage limit
mid-turn"). Driven through the REAL ``SubagentManager.spawn`` run loop with only the
ACP stream faked (the run-loop integration suite's harness): a limit frame that
names its reset makes one refused call, parks the run on the
``provider:usage_limit`` scope with ``retry_at`` at the reset, sends nothing more
until the coordinator's clock passes the reset, and finishes after it. With no
known reset, the run fails on the first call.
"""

from __future__ import annotations

import asyncio
import time
from contextlib import ExitStack
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from taskq_runner_adapter_helpers import (  # noqa: F401 -- fixtures are requested by name
    _admission,
    clock_fixture,
    store_fixture,
)
from test_runloop_integration import (
    _complete,
    _drain_posted,
    _fast_coordinator,
    _mock_sessions,
    _ready_manager,
    _row,
    _text,
)
from test_usage_crew_vault import _request, _vault
from usage_limit_fakes import LIMIT_MESSAGE, kas_402_error

from kiro_crew import usage_limit_pause
from kiro_crew.acp.client import AcpError, _raise_acp_error
from kiro_crew.acp.types import STOP_REASON_END_TURN
from kiro_crew.dashboard.handlers import sessions
from kiro_crew.dashboard.handlers.kiro_usage_api import AUTH_OK, UsageResult
from kiro_crew.subagent import SubagentInfo, SubagentManager
from kiro_crew.subagent_manager import usage_limit_park
from kiro_crew.subagent_manager.usage_limit_park import resend_after_usage_limit
from kiro_crew.taskq import RUNNING, WAITING_DEPENDENCY
from kiro_crew.taskq.adapters import acp_provider
from kiro_crew.taskq.dependency import DependencyCoordinator, register_coordinator
from kiro_crew.taskq.model import KIND_TASKRUNNER_STEP
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until, await_until
from kiro_crew.usage_limit_contract import UsageWindowReading

pytestmark = pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")

#: A spent window whose sentence names its reset (the parser reads "resets in ...").
FIVE_HOUR_WITH_RESET = "Your 5-hour limit is reached. It resets in 2 hours."
SCOPE = usage_limit_pause.SCOPE


def _limit_error(message: str = FIVE_HOUR_WITH_RESET) -> AcpError:
    with pytest.raises(AcpError) as excinfo:
        _raise_acp_error(kas_402_error(message), backend="kas")
    return excinfo.value


@pytest.fixture(autouse=True)
def _fresh_pause_state():
    usage_limit_pause.reset_state()
    yield
    usage_limit_pause.reset_state()


def _limited_factory(calls: list[str], error: AcpError):
    def factory(msg: str, *a, **kw):
        calls.append(msg)

        async def _gen():
            if len(calls) == 1:
                raise error
            yield _text("done after the reset")
            yield _complete(STOP_REASON_END_TURN)

        return _gen()

    return factory


@pytest.mark.asyncio
async def test_the_run_waits_for_the_reset_then_finishes(monkeypatch):
    error = _limit_error()
    reset_at = error.usage_limit_reset_at
    assert error.usage_limit is True and reset_at is not None, "premise: a limit with a reset"
    calls: list[str] = []
    clock = [time.time()]
    mgr = await _ready_manager(_mock_sessions(_limited_factory(calls, error)))
    coordinator = _fast_coordinator(mgr, clock=lambda: clock[0])
    # A later report can move the scope's reset out, so the run's own wait is only a
    # backstop past any reset; the coordinator's deadline is the bound.
    timeouts: list[float] = []
    real_resume = mgr._await_lane_resume

    async def _resume(info, **kw):
        timeouts.append(kw["timeout"])
        return await real_resume(info, **kw)

    monkeypatch.setattr(mgr, "_await_lane_resume", _resume)

    with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
        info = mgr.spawn("do work")
        assert info is not None
        await async_wait_until(
            lambda: coordinator.waiters(SCOPE) == [info.id] and mgr._running_count == 0,
            describe=lambda: f"waiters={coordinator.waiters(SCOPE)}",
        )
        sched = coordinator.schedule(SCOPE)
        assert sched is not None and sched.retry_at == pytest.approx(reset_at)
        assert _row(mgr, info.id).state == WAITING_DEPENDENCY
        # Before the reset nothing goes out, however often the pump runs.
        clock[0] = reset_at - 1
        for _ in range(3):
            mgr._taskq_pump()
            await _drain_posted(mgr)
        assert len(calls) == 1
        assert usage_limit_pause.hold_until(now=reset_at - 1) == pytest.approx(reset_at)
        # Past the reset (and past the one-hour wall-clock budget, which counts
        # from the reset for a spent quota): one probe, and the run finishes.
        clock[0] = reset_at + 1
        mgr._taskq_pump()
        await await_until(mgr._tasks[info.id], what="the run finishes after the reset")

    assert info.outcome == "completed" and info.result == "done after the reset"
    assert len(calls) == 2
    from kiro_crew.limit_reset import MAX_RESET_AHEAD_SECS

    assert timeouts and timeouts[0] > reset_at - time.time() + MAX_RESET_AHEAD_SECS - 60


def _read_usage(user: str, weekly: float, reset_at: float) -> None:
    """A usage reading for account *user* whose weekly window is *weekly* percent used."""
    usage_limit_pause.note_account(("", user))
    usage_limit_pause.note_usage_windows([UsageWindowReading("Weekly limit", weekly, reset_at)])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "user, weekly, resumes",
    [("a", 12.0, True), ("b", 100.0, True), ("a", 100.0, False)],
    ids=["upgraded", "another-account", "still-spent"],
)
async def test_the_wait_ends_early_when_the_account_can_run_again(user, weekly, resumes):
    reset_at = time.time() + 6 * 86400
    _read_usage("a", 100.0, reset_at)
    calls: list[str] = []
    clock = [time.time()]
    mgr = await _ready_manager(_mock_sessions(_limited_factory(calls, _limit_error(LIMIT_MESSAGE))))
    coordinator = _fast_coordinator(mgr, clock=lambda: clock[0])

    with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
        info = mgr.spawn("do work")
        assert info is not None
        await async_wait_until(
            lambda: coordinator.waiters(SCOPE) == [info.id] and mgr._running_count == 0,
            describe=lambda: f"waiters={coordinator.waiters(SCOPE)}",
        )
        # Longer than the scope's one-hour budget: the early end must wake, not fail, the run.
        clock[0] += 2 * 3600
        _read_usage(user, weekly, reset_at)
        mgr._taskq_pump()
        if resumes:
            await await_until(mgr._tasks[info.id], what="the run finishes before the reset")
            assert info.outcome == "completed" and info.result == "done after the reset"
            assert len(calls) == 2
        else:
            await _drain_posted(mgr)
            assert coordinator.waiters(SCOPE) == [info.id] and len(calls) == 1
    assert usage_limit_pause.hold_in_force() is not resumes


@pytest.fixture
def poll_usage():
    """The dashboard's own usage poll, run as an account ("" is signed out) with a spent week."""
    window = {"name": "Weekly limit", "percent": 100.0, "resets_at": time.time() + 6 * 86400}
    usage = {"credits_plan": 10.0, "credits_used": 1.0, "windows": [window]}
    signed_in = [""]
    fakes = _vault(fps=iter(lambda: signed_in[0], None), result=UsageResult(usage, AUTH_OK))
    fakes += [patch.object(sessions, "_vault_owns_usage", AsyncMock(return_value=True))]

    async def poll(account: str) -> None:
        signed_in[0] = account
        sessions._usage_cache_ts = 0.0
        request = _request()
        await sessions.api_sessions_usage(request)
        await asyncio.gather(*request.app["state"]._background_tasks)

    with ExitStack() as patches:
        for fake in fakes:
            patches.enter_context(fake)
        yield poll


_next_sign_in = pytest.mark.parametrize(
    "back_as", ["fp-a", "fp-b", ""], ids=["same", "another", "never"]
)


@pytest.mark.asyncio
@_next_sign_in
async def test_a_sign_out_wakes_nothing_and_the_next_sign_in_wakes_once(poll_usage, back_as):
    """Through the dashboard's own usage poll: signed out, a woken run would fail for good."""
    await poll_usage("fp-a")
    calls: list[str] = []
    mgr = await _ready_manager(_mock_sessions(_limited_factory(calls, _limit_error(LIMIT_MESSAGE))))
    coordinator = _fast_coordinator(mgr, clock=time.time)
    with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
        info = mgr.spawn("do work")
        assert info is not None
        await async_wait_until(
            lambda: coordinator.waiters(SCOPE) == [info.id] and mgr._running_count == 0
        )
        with patch.object(coordinator, "recovered", wraps=coordinator.recovered) as recovered:
            for account in ("", "", back_as, back_as):
                await poll_usage(account)
                assert recovered.call_count == bool(account)
                mgr._taskq_pump()
                await _drain_posted(mgr)
        await async_wait_until(lambda: info.done is bool(back_as))
        assert len(calls) == 1 + info.done and info.outcome != "failed"


@pytest.mark.asyncio
@_next_sign_in
async def test_a_parked_step_waits_through_a_sign_out(store, clock, poll_usage, back_as):
    """The same for a TaskRunner step, parked on the durable queue by the limit's own error."""
    await poll_usage("fp-a")
    clock.t = time.time()
    coordinator = DependencyCoordinator(store, clock=clock)
    admission, _ = _admission(store, clock, coordinator=coordinator)
    coordinator._on_wake = admission.on_wake
    register_coordinator(coordinator)
    step = await admission.admit(admission.accept(kind=KIND_TASKRUNNER_STEP, task_id="step").id)
    step.running()
    signal = acp_provider.classify(_limit_error(LIMIT_MESSAGE))
    wait = asyncio.create_task(admission.yield_dependency(step, signal))
    await async_wait_until(lambda: coordinator.waiters(SCOPE) == ["step"])
    for _ in range(2):
        await poll_usage("")
        assert admission.tick() == [] and store.get("step").state == WAITING_DEPENDENCY
    await poll_usage(back_as)
    assert admission.tick() == (["step"] if back_as else [])
    if back_as:
        assert await await_until(wait, what="the step resumes after the sign-in") is True
        assert store.get("step").state == RUNNING
    else:
        wait.cancel()
        await asyncio.gather(wait, return_exceptions=True)


@pytest.mark.asyncio
async def test_a_reading_that_lands_while_the_run_parks_ends_the_wait():
    reset_at = time.time() + 6 * 86400
    _read_usage("a", 100.0, reset_at)
    calls: list[str] = []
    mgr = await _ready_manager(_mock_sessions(_limited_factory(calls, _limit_error(LIMIT_MESSAGE))))
    coordinator = _fast_coordinator(mgr, clock=time.time)
    report = coordinator.report

    def upgraded_first(*args, **kwargs):
        _read_usage("a", 12.0, reset_at)
        return report(*args, **kwargs)

    def finished():
        mgr._taskq_pump()
        return info.done

    with (
        patch("kiro_crew.subagent.Stats"),
        patch("kiro_crew.subagent.sel"),
        patch.object(coordinator, "report", upgraded_first),
    ):
        info = mgr.spawn("do work")
        assert info is not None
        await async_wait_until(finished)
    assert info.outcome == "completed" and len(calls) == 2
    assert not usage_limit_pause.hold_in_force()


@pytest.mark.asyncio
async def test_with_no_known_reset_the_run_fails_on_its_first_call():
    error = _limit_error("The monthly usage limit has been reached")
    calls: list[str] = []
    mgr = await _ready_manager(_mock_sessions(_limited_factory(calls, error)))
    coordinator = _fast_coordinator(mgr)
    with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
        info = mgr.spawn("do work")
        assert info is not None
        await await_until(mgr._tasks[info.id], what="the run ends")

    assert info.outcome == "failed"
    assert len(calls) == 1
    assert coordinator.scopes() == []
    assert usage_limit_pause.hold_until() is None


def _park_args(**overrides: Any) -> dict[str, Any]:
    coordinator = overrides.pop("coordinator", object())
    manager = MagicMock()
    manager._shutting_down = False
    # The wake resets activity through the manager's own path, so that one is real.
    manager._touch_activity = SubagentManager(
        sessions=MagicMock(), ctx_builder=MagicMock()
    )._touch_activity
    manager._yield_for_dependency = AsyncMock(return_value=True)
    manager.dependency_coordinator_async = AsyncMock(return_value=coordinator)
    args: dict[str, Any] = dict(
        run=MagicMock(_manager=manager),
        info=SubagentInfo(id="run-1", task="work"),
        exc=_limit_error(),
        client=MagicMock(),
        output="",
        full_message="the prompt",
    )
    args.update(overrides)
    return args


@pytest.mark.asyncio
async def test_failover_wins_over_the_wait(monkeypatch):
    args = _park_args()
    with patch("kiro_crew.acp_failover_chain.runtime_hop_verdict", return_value="usage_limit"):
        with pytest.raises(AcpError):
            await resend_after_usage_limit(*args.values())
    args["run"]._manager._yield_for_dependency.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("hop, reads", [("usage_limit", []), (None, [True])])
async def test_the_usage_read_waits_for_failover_and_spends_no_run_time(hop, reads):
    """A run that fails over reads no usage; any other reads it with its budget paused."""
    info = SubagentInfo(id="run-1", task="work")
    error = _limit_error("The monthly usage limit has been reached")
    error.kiro_usage_limit = True
    paused: list[bool] = []

    async def refresher() -> None:
        paused.append(info._exec_pause_started_mono is not None)

    usage_limit_pause.set_usage_refresher(refresher)
    with patch("kiro_crew.acp_failover_chain.runtime_hop_verdict", return_value=hop):
        with pytest.raises(AcpError):
            await resend_after_usage_limit(*_park_args(exc=error, info=info).values())
    assert paused == reads


@pytest.mark.asyncio
async def test_a_run_with_output_sends_the_continuation(monkeypatch):
    from kiro_crew.subagent import _TRANSIENT_CONTINUE_MSG

    args = _park_args(output="some text")
    with patch("kiro_crew.acp_failover_chain.runtime_hop_verdict", return_value=None):
        assert await resend_after_usage_limit(*args.values()) == _TRANSIENT_CONTINUE_MSG
    signal = args["run"]._manager._yield_for_dependency.await_args.args[1]
    assert signal.dependency_scope == SCOPE and not signal.terminal


@pytest.mark.asyncio
@pytest.mark.parametrize("coordinator", [None, object()], ids=["no-coordinator", "not-a-limit"])
async def test_anything_else_is_raised_again(monkeypatch, coordinator):
    exc = AcpError("plain failure") if coordinator is not None else _limit_error()
    args = _park_args(exc=exc, coordinator=coordinator)
    with pytest.raises(AcpError):
        await resend_after_usage_limit(*args.values())
    args["run"]._manager._yield_for_dependency.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_wait_is_outside_both_execution_budgets(monkeypatch):
    """Time parked is not run time, lane re-admission included: during the wait the
    run's timeout is off and the reaper's ``timeout_secs`` is out past any reset;
    after it the timeout gets back exactly what it had left, and ``timeout_secs`` is
    its old value plus the time the wait took. One fake clock drives both."""
    from types import SimpleNamespace

    now = [1_000.0]
    monkeypatch.setattr(
        usage_limit_park,
        "time",
        SimpleNamespace(monotonic=lambda: now[0], time=lambda: time.time()),
    )
    monkeypatch.setattr(
        usage_limit_park.asyncio,
        "get_running_loop",
        lambda: SimpleNamespace(time=lambda: now[0]),
    )

    class _Deadline:
        def __init__(self, at: float) -> None:
            self.at: float | None = at

        def when(self) -> float | None:
            return self.at

        def reschedule(self, at: float | None) -> None:
            self.at = at

    deadline = _Deadline(now[0] + 600.0)
    info = SubagentInfo(id="run-1", task="work")
    info._exec_timeout = deadline
    info.timeout_secs = 10_800
    during: list[tuple[object, int]] = []
    args = _park_args(info=info)

    async def _yield(_info, _signal):
        during.append((deadline.when(), info.timeout_secs))
        now[0] += 7_200.0  # the wait, re-admission included
        return True

    args["run"]._manager._yield_for_dependency = _yield
    with patch("kiro_crew.acp_failover_chain.runtime_hop_verdict", return_value=None):
        await resend_after_usage_limit(*args.values())
    assert during == [(None, 10_800 + usage_limit_park._REAPER_HOLD_SECS)]
    assert deadline.when() == now[0] + 600.0
    assert info.timeout_secs == 10_800 + 7_200


@pytest.mark.asyncio
async def test_pause_accounting_accumulates_normal_and_interrupted_waits(monkeypatch):
    clock = ManualClock(start=10_000, monotonic_start=4_000)
    clock.install(monkeypatch, usage_limit_park)
    info = SubagentInfo(id="parked", task="work")
    with usage_limit_park._execution_budget_paused(info):
        assert info._exec_pause_started_mono == clock.monotonic()
        clock.advance(12.5)
    assert info._exec_pause_started_mono is None
    assert info._exec_paused_secs == 12.5
    clock.advance(42)
    with pytest.raises(RuntimeError, match="interrupted"):
        with usage_limit_park._execution_budget_paused(info):
            assert info._exec_pause_started_mono == clock.monotonic()
            clock.advance(3.25)
            raise RuntimeError("interrupted")
    assert info._exec_pause_started_mono is None
    assert info._exec_paused_secs == 15.75


@pytest.mark.asyncio
async def test_a_queued_follow_up_outlives_a_long_usage_limit_wait(monkeypatch):
    """The follow-up watcher reads the run's deadline each poll, so a park that moved
    ``timeout_secs`` out does not drop the parent's queued correction at the old one."""
    from types import SimpleNamespace

    from test_spawn_followup import _manager, _patch_continue

    import kiro_crew.subagent as subagent_module

    mgr = _manager()
    info = SubagentInfo(
        id="parked-follow-up", task="t", timeout_secs=60  # flake-ok: the test drives the clock
    )
    mgr._agents[info.id] = info
    info.pending_followups = ["important correction"]
    continues: list[str] = []
    _patch_continue(
        monkeypatch,
        mgr,
        lambda cid, task, **kw: (continues.append(cid), SubagentInfo(id="child", task=task))[1],
    )
    # 361 is past the old deadline (60 + 300); the park moves it out at the first poll.
    ticks = iter((0.0, 100.0, 361.0, 362.0))
    polls = [0]

    async def _poll(_delay: float) -> None:
        polls[0] += 1
        if polls[0] == 1:
            info.timeout_secs += 10_000
        else:
            info.done = True

    monkeypatch.setattr(subagent_module, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    monkeypatch.setattr(subagent_module, "asyncio", SimpleNamespace(sleep=_poll))

    await mgr._deliver_followups(info)

    assert continues == [info.id]
    assert info.pending_followups == []


@pytest.mark.asyncio
async def test_a_run_waiting_out_a_usage_limit_is_not_flagged_stalled():
    """The idle-stall flag skips a run parked for a usage limit's reset; the same
    silence with no such wait is flagged."""
    from subagent_coverage_helpers import _info, _manager

    import kiro_crew.subagent as sa

    mgr = _manager(stall_idle_secs=10)
    waiting = _info(turns=1, last_activity=0.0)
    waiting._stall_suspect_at = 1.0
    waiting._usage_limit_wait = True
    silent = _info(turns=1, last_activity=0.0)
    silent._stall_suspect_at = 1.0
    with patch.object(sa, "record_slow_command"):
        await mgr._maybe_flag_stall("a1", waiting, now=200.0)
        await mgr._maybe_flag_stall("a2", silent, now=200.0)
    assert waiting.stalled is False and silent.stalled is True


@pytest.mark.asyncio
async def test_the_park_marks_the_wait_and_restarts_idle_time(monkeypatch):
    seen: list[bool] = []
    args = _park_args()

    async def _yield(info, _signal):
        seen.append(info._usage_limit_wait)
        return True

    args["run"]._manager._yield_for_dependency = _yield
    args["info"]._usage_limit_wait = False
    args["info"].last_activity = 0.0
    with patch("kiro_crew.acp_failover_chain.runtime_hop_verdict", return_value=None):
        await resend_after_usage_limit(*args.values())
    assert seen == [True]
    assert args["info"]._usage_limit_wait is False
    assert args["info"].last_activity > 0.0


@pytest.mark.asyncio
async def test_the_wake_ends_a_stall_flagged_before_the_wait(monkeypatch):
    """A stall and its owed notice describe the silence before the wait. The wake ends
    both, so a silence after it is flagged and told on a fresh liveness reading."""
    args = _park_args()
    info = args["info"]
    info.stalled = True
    info._stall_suspect_at = 5.0
    info._stall_notice_owed = ("dead", 5.0)
    with patch("kiro_crew.acp_failover_chain.runtime_hop_verdict", return_value=None):
        await resend_after_usage_limit(*args.values())
    assert info.stalled is False
    assert info._stall_suspect_at == 0.0
    assert info._stall_notice_owed is None
