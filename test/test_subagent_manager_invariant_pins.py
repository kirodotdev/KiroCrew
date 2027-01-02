"""Mutation pins for the sub-agent manager's pump, wave and run-loop lines no test held.

These lines in ``kiro_crew.subagent_manager`` carry invariants that no other test fully
holds: each mutation the list below pins leaves green every test that executes its line
and every test that scans these modules' source. Their silent removal makes every pump
pass arm one more one-shot timer beside the one still armed, announces a phantom "never
arrived" member for a wave whose digest already fired, drops the retry time an MCP
gateway refusal asked for or makes one run's backoff the schedule of every run behind
the gateway, or leaves the row of a recovered run that is streaming in ``starting``.

Per pinned line, what no existing test held on the base:

- ``taskq_arm_tick``'s ``if now_loop < when <= now_loop + delay: return``: the deletion
  (its loosening to ``if now_loop < when:`` is held by the two-run throttle tests in
  ``test_runloop_integration.py`` and ``test_runloop_rowless_throttle.py``);
- ``_reconcile_stuck_wave``'s ``if _bs is None: return``: the deletion and the loosening
  (``.get(batch_id, (0, 0))`` with the guard gone);
- ``_yield_for_infra_retry_impl``'s ``retry_at`` from the server's ``retry_after_secs``:
  the deletion (``retry_at=None``) and the loosening (the ladder's ``delay_secs`` as the
  scope's time when the server named none);
- the run attempt's entry reset ``info._taskq_running_marked = False``: the deletion.

The last two are the run-loop lines ``test_subagent_run_invariant_pins.py`` left for a
later file.

``AUTOSDE.yaml``'s ``an-invariant-line-needs-a-mutation-pin`` requires each pin to red
under three mutations, not one:

1. the line DELETED,
2. the line LOOSENED to the next-weakest thing a reader might write,
3. the HEALTHY side asserted -- the earlier timer is kept, the stuck wave is reconciled,
   the server's delay is the scope's, the respawned attempt marks its own row.

Every class below carries all three (a line whose deletion IS its loosening carries
two). Lines whose mutations an existing test already reds are left to that test, and so
are a line whose effect no product caller reaches and the lines that are redundant with
a check their callee repeats or inert; the counts are in the PR description.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from test_runloop_integration import (
    _complete,
    _drain_posted,
    _mock_sessions,
    _ready_manager,
    _row,
    _text,
)
from test_subagent_wave_clock import _WAVE, _count_one_submission, _SteppedClock

from kiro_crew import subagent as sa
from kiro_crew.platform_compat import awake_now
from kiro_crew.recovery import ladder as ladder_mod
from kiro_crew.recovery.ladder import InfraError
from kiro_crew.subagent import SubagentInfo, SubagentManager
from kiro_crew.subagent_manager import monitoring as monitoring_mod
from kiro_crew.subagent_manager.admission import SpawnAdmissionCoordinator
from kiro_crew.taskq import RUNNING, STARTING
from kiro_crew.taskq.store import TaskStoreUnavailable
from kiro_crew.testing.wait import async_wait_until, await_until, default_timeout

pytestmark = pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")

T0 = 1_000_000.0


class _FrozenTime:
    """The ``time`` module with its wall clock stood still at *now*."""

    def __init__(self, now: float) -> None:
        self.now = now

    def time(self) -> float:
        return self.now

    def __getattr__(self, name: str) -> Any:
        return getattr(time, name)


@pytest.fixture(autouse=True)
def _fresh_ladder() -> Any:
    ladder_mod._reset_default_ladder_for_tests()
    yield
    ladder_mod._reset_default_ladder_for_tests()


async def _manager() -> SubagentManager:
    return await _ready_manager(_mock_sessions(lambda *a, **k: None))


def _noop() -> None:
    return None


class TestAnEarlierArmedPumpTimerIsKept:
    """``taskq_arm_tick``'s ``if now_loop < when <= now_loop + delay: return``, reached from
    every pump pass (``taskq_pump`` and the off-loop ``taskq_sweep_pass``) with the
    coordinator's ``next_deadline()``.

    - deleted (the mutation no other test holds): every pass arms one more one-shot
      beside the still-armed earlier one, so each park and each reaper sweep while a
      scope is scheduled adds a timer chain, and every chain runs a full pump pass at
      each deadline; the manager keeps only the newest handle, so nothing cancels the rest;
    - loosened (``if now_loop < when:``, held by the two-run throttle tests too): a
      still-armed timer due AFTER the new deadline suppresses the earlier one-shot, so a
      scope due sooner waits for the later timer or the next reaper sweep;
    - healthy: a timer due at or before the new deadline is kept (the same handle, none
      added); one due after it gets an earlier one-shot armed.
    """

    @pytest.mark.asyncio
    async def test_a_later_armed_timer_gets_an_earlier_one_shot(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mgr = await _manager()
        monkeypatch.setattr(monitoring_mod, "_time", _FrozenTime(T0))
        loop = asyncio.get_running_loop()
        later = loop.call_later(3600.0, _noop)
        mgr._taskq_pump_timer = later
        try:
            mgr._monitor.taskq_arm_tick([], T0 + 30.0)
            armed = mgr._taskq_pump_timer
            assert armed is not later, "a timer due in an hour held back a scope due in 30s"
            assert armed.when() <= loop.time() + 30.0
        finally:
            later.cancel()
            mgr._taskq_pump_timer.cancel()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("armed_in", [5.0, 30.0])
    async def test_the_healthy_side_an_armed_timer_due_first_is_kept(
        self, monkeypatch: pytest.MonkeyPatch, armed_in: float
    ) -> None:
        mgr = await _manager()
        monkeypatch.setattr(monitoring_mod, "_time", _FrozenTime(T0))
        loop = asyncio.get_running_loop()
        armed: list[asyncio.TimerHandle] = []
        real_call_later = loop.call_later

        def _recording(delay: float, callback: Any, *args: Any) -> asyncio.TimerHandle:
            handle = real_call_later(delay, callback, *args)
            armed.append(handle)
            return handle

        earlier = real_call_later(armed_in, _noop)
        mgr._taskq_pump_timer = earlier
        try:
            with monkeypatch.context() as mp:
                mp.setattr(loop, "call_later", _recording)
                mgr._monitor.taskq_arm_tick([], T0 + 30.0)
            assert mgr._taskq_pump_timer is earlier
            assert armed == [], f"a second one-shot was armed beside the first: {armed!r}"
        finally:
            for handle in (earlier, *armed):
                handle.cancel()


class TestAWaveFinalizedDuringTheStuckCheckIsLeftAlone:
    """``_reconcile_stuck_wave``'s ``_bs = self._manager._batch_submitted.get(batch_id)`` /
    ``if _bs is None: return``, reached from the reaper's ``_sweep_stuck_waves_async``
    after it awaited ``taskq_batch_pending_async`` on the store's writer thread.

    - deleted: a wave whose digest fired during that await (``finalize_batch`` popped
      its counters) raises ``TypeError`` on ``None[0]``; the reaper logs it at debug
      and the waves after it in the same sweep are not looked at;
    - loosened (``.get(batch_id, (0, 0))``): the finalized wave gets a phantom "submission
      never arrived" member announced, and ``record_lost_submission`` puts its popped
      counters back;
    - healthy: a stuck wave whose counters are still there gets one lost submission.
    """

    @staticmethod
    async def _sweep(monkeypatch: pytest.MonkeyPatch, finalize: bool) -> tuple[Any, list]:
        announced: list[SubagentInfo] = []

        async def _record(info: SubagentInfo) -> None:
            announced.append(info)

        mgr = SubagentManager(sessions=MagicMock(), ctx_builder=None)
        await _count_one_submission(mgr, _SteppedClock(), "lost-submission")
        mgr._on_done = _record

        async def _pending(_admission: Any, batch_id: str) -> bool:
            if finalize:
                mgr.finalize_batch(batch_id)  # the wave digest fired meanwhile
            return False

        monkeypatch.setattr(SpawnAdmissionCoordinator, "taskq_batch_pending_async", _pending)
        with patch.object(sa, "sel"):
            await mgr._sweep_stuck_waves_async(awake_now() + sa._WAVE_STUCK_SECS + 60)
            announces = asyncio.gather(*list(mgr._tasks.values()))
            await asyncio.wait_for(announces, timeout=default_timeout())
        return mgr, announced

    @pytest.mark.asyncio
    async def test_a_wave_finalized_meanwhile_gets_no_phantom_member(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mgr, announced = await self._sweep(monkeypatch, finalize=True)
        assert _WAVE not in mgr._batch_submitted
        assert announced == []

    @pytest.mark.asyncio
    async def test_the_healthy_side_a_stuck_wave_gets_one_lost_submission(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mgr, announced = await self._sweep(monkeypatch, finalize=False)
        assert mgr._batch_submitted[_WAVE] == [2, 3]
        assert [info.batch_id for info in announced] == [_WAVE]
        assert announced[0].error.startswith("spawn submission lost")


class TestAnInfraRetryWaitsForTheServersStatedDelay:
    """``_yield_for_infra_retry_impl``'s ``DependencySignal(..., retry_at=(time.time() +
    float(infra.retry_after_secs) if ... else None))``, reached from the run loop's
    completion arm in ``run_turn.py`` when a turn ended on a recorded ``InfraError``.

    - deleted (``retry_at=None``): the gateway's ``retry_after`` is dropped, and the
      shared ``mcp_gateway:<class>`` scope retries on its own backoff, sooner than the
      server asked;
    - loosened (no server value -> ``time.time() + decision.delay_secs``): one run's
      jittered ladder delay becomes the schedule of every run behind the scope;
    - healthy: ``retry_after_secs=30`` waits until now + 30; no server value, no time.
    """

    @staticmethod
    async def _signal(retry_after: float | None) -> Any:
        mgr = await _manager()
        info = SubagentInfo(id="infra", task="t", parent_session_key="dash:1")
        mgr._agents[info.id] = info
        with (
            patch.object(
                SubagentManager, "_yield_for_dependency", autospec=True, return_value=False
            ) as park,
            patch.object(sa, "time", _FrozenTime(T0)),
        ):
            nudge = await mgr._yield_for_infra_retry(
                info, InfraError("capacity", retry_after_secs=retry_after)
            )
        assert nudge is None and park.await_count == 1
        signal = park.await_args.args[2]
        assert signal.dependency_scope == "mcp_gateway:capacity"
        return signal

    @pytest.mark.asyncio
    async def test_the_servers_retry_after_is_the_scopes_retry_time(self) -> None:
        assert (await self._signal(30.0)).retry_at == T0 + 30.0

    @pytest.mark.asyncio
    async def test_no_server_value_leaves_the_scope_on_its_own_schedule(self) -> None:
        assert (await self._signal(None)).retry_at is None


class TestARespawnedAttemptMarksItsOwnRowRunning:
    """``_run_inner``'s attempt entry ``info._taskq_running_marked = False`` (``run_turn.py``),
    reached by the cancel-recovery respawn, which re-runs the same record's entry after
    the first attempt issued its ``running`` mark.

    - deleted: the respawned attempt keeps the first attempt's flag and issues no mark
      of its own, so a first mark the store refused is never replayed and the row of a
      run that is streaming stays ``starting`` for the whole attempt;
    - no loosening: the line resets one flag;
    - healthy: the respawned attempt marks its row ``running`` at its first stream event.
    """

    @pytest.mark.asyncio
    async def test_the_respawn_replays_a_refused_running_mark(self) -> None:
        started = asyncio.Event()

        def factory(msg: str, *a: Any, **kw: Any) -> Any:
            async def _gen() -> Any:
                yield _text("partial ")
                started.set()
                await asyncio.Event().wait()  # hang until cancelled
                yield _complete("end_turn")

            return _gen()

        mgr = await _ready_manager(_mock_sessions(factory))
        refused: list[str] = []
        real_advance = SpawnAdmissionCoordinator.taskq_advance

        def _advance(self: Any, agent_id: str, state: str, generation: Any) -> bool:
            if state == RUNNING and not refused:
                refused.append(agent_id)
                raise TaskStoreUnavailable("database is locked")
            return real_advance(self, agent_id, state, generation)

        with (
            patch.object(SpawnAdmissionCoordinator, "taskq_advance", _advance),
            patch.object(sa, "Stats"),
            patch.object(sa, "sel"),
        ):
            info = mgr.spawn("interruptible job")
            assert info is not None
            await await_until(started, what="the first attempt's first stream event")
            await _drain_posted(mgr)
            assert refused == [info.id] and _row(mgr, info.id).state == STARTING
            first = mgr._tasks[info.id]
            started.clear()
            first.cancel()  # an unexpected cancel: one-shot recovery respawn
            await asyncio.gather(first, return_exceptions=True)
            await async_wait_until(
                lambda: mgr._tasks.get(info.id) not in (None, first),
                describe=lambda: f"no respawn: tasks={sorted(mgr._tasks)}, error={info.error!r}",
            )
            await await_until(started, what="the respawned attempt's first stream event")
            await _drain_posted(mgr)
            assert _row(mgr, info.id).state == RUNNING
            assert await mgr.cancel(info.id)
