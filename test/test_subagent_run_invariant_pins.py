"""Mutation pins for the sub-agent run loop's own lines that no test fully held.

These lines in ``kiro_crew.subagent_manager`` (the run loop that ``run.py``'s
``RunEventCoordinator`` binds from ``run_yields.py``, ``run_start.py``, ``run_turn.py`` and
``run_lifecycle.py``) carry invariants that no other test fully holds: each mutation the
list below pins leaves green every test that executes its line and every test that
scans the run loop's source. Their silent removal hands the lane slot of a working run to
queued work, advances a row another dispatcher re-claimed, leaves a resume entry behind
for a run that gave up waiting or already ended, leaves a run that gave up reading
resume-pending so its next wait is refused, recovers or retries a run the user stopped,
binds a late session to a run that is gone, or leaves an adopted live run on a row a
dispatcher may claim.

Per pinned line, what no existing test held on the base:

- ``lane_wait_for_status``'s ``wait_reason != WAIT_REASON_INPUT`` guard: the deletion and
  the loosening (``if status is None:``);
- ``_dependency_report_db``'s ``generation=generation`` on the ``running`` mark: the
  deletion (the keyword dropped) and the loosening (``generation=None``);
- ``_withdraw_resume``'s body: only the loosening that drops the ``_resume_pending``
  reset (the deletion and the loosening that drops the queue pop are held by
  ``test_run_bindings.py``'s scan of the module's ``Writes`` list, which names ``_queue``);
- ``_await_lane_resume_impl``'s three ``_withdraw_resume`` calls: the deletion of each
  (the timed-out, the runtime-gone and the failed-wait arm);
- the run's terminal ``if info._resume_pending: self._withdraw_resume(info)``: the
  deletion (``if False:``);
- ``_stop_recovery_wanted_impl``'s ``and not info.user_stopped``: the deletion;
- ``_late_adopter``'s refusal: the deletion and the drop of each of its five terminal
  markers and of its attempt check;
- ``_await_late_start_impl``'s ``taskq_mark(info, "running")`` on adoption: the deletion
  (mark and flag) and the loosening (the flag kept, the mark dropped);
- the infra withhold's ``not user_stopped / not _reap_started / not _shutting_down``: the
  deletion of all three and the drop of each.

``AUTOSDE.yaml``'s ``an-invariant-line-needs-a-mutation-pin`` requires each pin to red
under three mutations, not one:

1. the line DELETED,
2. the line LOOSENED to the next-weakest thing a reader might write,
3. the HEALTHY side asserted -- the input wait yields, the run's own row advances, the
   granted wait resumes, the live run is recovered, retried or adopts its session.

Every class below carries all three (a line whose deletion IS its loosening carries
two). Lines whose mutations an existing test already reds are left to that test; a line
that is redundant with a guard its only callee applies is left out, and so are the
unheld lines this file's nine-pin cap leaves for a later one. The counts are in the PR
description.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from overload_fakes import Clock, open_task_store, task_record
from test_runloop_integration import (
    _STALL_EVIDENCE,
    _complete,
    _drain_posted,
    _fast_coordinator,
    _live_row,
    _mock_sessions,
    _ready_manager,
    _row,
    _runtime_handle,
    _spawn_and_wait,
    _status_event,
    _text,
    _transitions,
)
from test_session_sharing import _cfg_patch, _mock_ctx_builder_auto
from test_session_sharing import _mock_sessions as _sharing_sessions
from test_session_start_gate import _FakeCollector

from kiro_crew.acp.runtime import (
    START_OUTCOME_ADOPTED,
    START_OUTCOME_TORN_DOWN,
    AcpSessionStartTimeout,
    StartCollector,
)
from kiro_crew.acp.transport_errors import AcpProcessDied
from kiro_crew.acp.types import (
    ACP_BACKEND_KIRO,
    STATUS_PHASE_WAITING,
    STOP_REASON_END_TURN,
    STOP_REASON_TOOL_STALL,
    WAIT_REASON_INPUT,
    WAIT_REASON_PERMISSION,
    StructuredStatus,
)
from kiro_crew.recovery import ladder as ladder_mod
from kiro_crew.recovery.ladder import InfraError
from kiro_crew.subagent import SubagentInfo, SubagentManager, classify_stop_reason
from kiro_crew.subagent_manager.run import RunEventCoordinator
from kiro_crew.taskq import (
    ADMITTED,
    RECOVERING,
    RUNNING,
    STARTING,
    WAITING_DEPENDENCY,
    WAITING_INPUT,
)
from kiro_crew.taskq.dependency import KIND_RATE_LIMITED, DependencyCoordinator, DependencySignal
from kiro_crew.taskq.waits import WaitRecord
from kiro_crew.testing.ids import unallocatable_pids
from kiro_crew.testing.wait import async_wait_until, await_until, default_timeout

pytestmark = pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")

T0 = 1_000_000.0

#: The ceiling a give-up pin parks on. The lane is full for the whole park and nothing
#: else can set the waiter's event, so it bounds no race: only what the give-up costs.
_GIVE_UP_SECS = 0.05


@pytest.fixture(autouse=True)
def _fresh_ladder() -> Any:
    ladder_mod._reset_default_ladder_for_tests()
    yield
    ladder_mod._reset_default_ladder_for_tests()


async def _manager() -> SubagentManager:
    return await _ready_manager(_mock_sessions(lambda *a, **k: None))


def _holding(mgr: SubagentManager, agent_id: str) -> SubagentInfo:
    """A registered run holding one lane slot."""
    info = SubagentInfo(id=agent_id, task="t", parent_session_key="dash:1")
    mgr._agents[info.id] = info
    mgr._running_count += 1
    return info


def _parked_behind_a_full_lane(mgr: SubagentManager, *agent_ids: str) -> list[SubagentInfo]:
    """Runs that yielded their slots and asked for them back while the lane is full.

    Nothing can grant the resume entries, so they stay queued, in front of a queued
    spawn of another parent: a withdrawal that takes the wrong entry shows.
    """
    parked = []
    for agent_id in agent_ids:
        info = _holding(mgr, agent_id)
        record = WaitRecord.children(["kid-1"], since=T0, tool_call_id="call-1")
        assert mgr._admission.yield_slot(info, record, persist=False) is True
        mgr._running_count = mgr._max_concurrent
        parked.append(info)
    mgr._queue.append(
        {"task": "other", "_preassigned_id": "other-spawn", "parent_session_key": "dash:2"}
    )
    for info in parked:
        info._resume_event = asyncio.Event()
        assert mgr._admission.request_resume(info, reason="probe") is True
    assert _queued_ids(mgr) == [*reversed(agent_ids), "other-spawn"]
    return parked


def _queued_ids(mgr: SubagentManager) -> list[str]:
    return [str(p.get("_resume_id") or p.get("_preassigned_id")) for p in mgr._queue]


class TestOnlyATypedInputWaitYieldsTheLaneSlot:
    """``lane_wait_for_status``'s ``if status is None or getattr(status, "wait_reason", "")
    != WAIT_REASON_INPUT: return False``, reached from the run loop's structured-status
    arm in ``run_turn.py``.

    - deleted: a ``running`` status frame releases the slot of a run that is working;
    - loosened (``if status is None:``): the same, and a permission wait yields too;
    - healthy: a typed ``waiting_input`` status yields the slot with an input record.
    """

    @pytest.mark.asyncio
    async def test_a_running_or_other_wait_status_keeps_the_slot(self) -> None:
        mgr = await _manager()
        info = _holding(mgr, "running")
        for status in (
            StructuredStatus(tool_call_id="call-1"),
            StructuredStatus(
                phase=STATUS_PHASE_WAITING, wait_reason=WAIT_REASON_PERMISSION, tool_call_id="c"
            ),
        ):
            assert mgr._run_events.lane_wait_for_status(info, _status_event(status)) is False
        assert info._slot_released is False and mgr._running_count == 1

    @pytest.mark.asyncio
    async def test_the_healthy_side_yields_the_slot_for_a_typed_input_wait(self) -> None:
        mgr = await _manager()
        info = _holding(mgr, "input")
        status = StructuredStatus(
            phase=STATUS_PHASE_WAITING, wait_reason=WAIT_REASON_INPUT, tool_call_id="call-7"
        )
        assert mgr._run_events.lane_wait_for_status(info, _status_event(status)) is True
        assert info._slot_released is True and mgr._running_count == 0
        record = WaitRecord.from_dict(info._wait_record)
        assert record is not None and record.state == WAITING_INPUT
        assert record.resume_condition.kind == "input"


def _throttle() -> DependencySignal:
    return DependencySignal(
        kind=KIND_RATE_LIMITED, dependency_scope="provider:kiro", source="acp", detail="429"
    )


class TestTheDependencyMarkStaysOnTheRunsOwnGeneration:
    """``_dependency_report_db``'s ``store.advance(task_id, RUNNING, generation=generation)``,
    reached from a dependency park (``_dependency_verdict``, under ``_yield_for_dependency``).

    - deleted (the keyword dropped) or loosened (``generation=None``): a run whose row
      went ``recovering`` and was re-claimed by another dispatcher walks that claim's
      ``admitted`` row to ``running`` -- one row, two runs;
    - healthy: the mark under the run's own generation advances its own row.
    """

    def test_a_row_reclaimed_under_a_newer_generation_is_not_advanced(self, tmp_path: Path) -> None:
        clock = Clock()
        for store in open_task_store(tmp_path, clock):
            store.accept_one(task_record("sa-1", session_key="dash:1"))
            first = store.claim("sa-1", owner="this-incarnation")
            assert first is not None
            for state in (STARTING, RUNNING, RECOVERING):
                assert store.transition("sa-1", state, generation=first.generation)
            assert store.release_lease("sa-1")
            second = store.claim("sa-1", owner="another-incarnation")
            assert second is not None and second.generation > first.generation
            coordinator = DependencyCoordinator(store, clock=clock, wake_per_tick=1)

            RunEventCoordinator._dependency_report_db(
                coordinator, store, "sa-1", _throttle(), first.generation
            )

            row = store.get("sa-1")
            assert row is not None and row.state == ADMITTED
            assert row.generation == second.generation
            assert row.lease_owner == "another-incarnation"

    def test_the_healthy_side_the_runs_own_row_is_advanced(self, tmp_path: Path) -> None:
        clock = Clock()
        for store in open_task_store(tmp_path, clock):
            store.accept_one(task_record("sa-1", session_key="dash:1"))
            claim = store.claim("sa-1", owner="this-incarnation")
            assert claim is not None
            assert store.transition("sa-1", STARTING, generation=claim.generation)
            coordinator = DependencyCoordinator(store, clock=clock, wake_per_tick=1)

            verdict = RunEventCoordinator._dependency_report_db(
                coordinator, store, "sa-1", _throttle(), claim.generation
            )

            assert verdict.outcome == "wait"
            assert store.state_of("sa-1") == WAITING_DEPENDENCY


class TestAWithdrawalTakesOnlyTheRunsOwnEntry:
    """``_withdraw_resume``'s body: pop the queued entry whose ``_resume_id`` is the run's,
    then ``info._resume_pending = False``; reached from ``_await_lane_resume_impl``'s
    give-up arms and the run's terminal block.

    - loosened, reset dropped (the mutation no other test holds): the run still reads
      pending, so ``request_resume`` refuses its next wait for good;
    - deleted (body ``return``) or loosened, pop dropped: the entry stays queued too, so
      a pump pass that lands before the run ends hands it a lane slot;
    - healthy: another run's entry and a queued spawn stay, that run still pending.
    """

    @pytest.mark.asyncio
    async def test_a_give_up_withdraws_its_own_entry_and_clears_its_flag(self) -> None:
        mgr = await _manager()
        gives_up, still_parked = _parked_behind_a_full_lane(mgr, "gives-up", "still-parked")
        woke = await mgr._await_lane_resume(
            gives_up,
            reason="probe",
            timeout=_GIVE_UP_SECS,  # flake-ok: the wait must expire; nothing can grant it
            request=False,
        )
        assert woke is False
        assert gives_up._resume_pending is False
        assert _queued_ids(mgr) == ["still-parked", "other-spawn"]
        assert still_parked._resume_pending is True


class TestAWaiterThatGivesUpLeavesNoResumeEntry:
    """``_await_lane_resume_impl``'s three ``self._withdraw_resume(info)`` calls: the
    ``except asyncio.TimeoutError:`` arm, the runtime-gone arm and the ``_wait_failed``
    arm; reached from ``_yield_for_stop_recovery_impl`` and ``_yield_for_dependency_impl``.

    - each call deleted: that arm returns (or raises) with the run's resume entry still
      queued, so a pump pass that lands before the run ends hands it a lane slot;
    - healthy: a granted wait returns True with the slot held again.
    """

    @pytest.mark.asyncio
    async def test_a_timed_out_wait_withdraws_its_entry(self) -> None:
        mgr = await _manager()
        (info,) = _parked_behind_a_full_lane(mgr, "timed-out")
        woke = await mgr._await_lane_resume(
            info,
            reason="probe",
            timeout=_GIVE_UP_SECS,  # flake-ok: the wait must expire; nothing can grant it
            request=False,
        )
        assert woke is False
        assert _queued_ids(mgr) == ["other-spawn"] and info._resume_pending is False

    @pytest.mark.asyncio
    async def test_a_failed_wait_withdraws_its_entry(self) -> None:
        mgr = await _manager()
        (info,) = _parked_behind_a_full_lane(mgr, "failed")
        mgr._monitor.taskq_on_wait_failed(info.id, "scope gave up")
        woke = await mgr._await_lane_resume(
            info, reason="probe", timeout=default_timeout(), request=False
        )
        assert woke is False
        assert _queued_ids(mgr) == ["other-spawn"] and info._resume_pending is False

    @pytest.mark.asyncio
    async def test_a_wait_on_a_dead_runtime_withdraws_its_entry(self) -> None:
        mgr = await _manager()
        (info,) = _parked_behind_a_full_lane(mgr, "runtime-gone")
        event = info._resume_event
        assert event is not None
        info._runtime_gone = (event, _runtime_handle(alive=False))
        event.set()
        with pytest.raises(AcpProcessDied):
            await mgr._await_lane_resume(
                info, reason="probe", timeout=default_timeout(), request=False
            )
        assert _queued_ids(mgr) == ["other-spawn"] and info._resume_pending is False

    @pytest.mark.asyncio
    async def test_the_healthy_side_a_granted_wait_returns_true(self) -> None:
        mgr = await _manager()
        (info,) = _parked_behind_a_full_lane(mgr, "granted")
        event = info._resume_event
        assert event is not None
        waiter = asyncio.ensure_future(
            mgr._await_lane_resume(info, reason="probe", timeout=default_timeout(), request=False)
        )
        # Parked first, so the grant wakes the wait instead of being seen before it.
        await async_wait_until(
            lambda: bool(event._waiters), describe=lambda: "the waiter never parked"
        )
        mgr._running_count = mgr._max_concurrent - 1  # one slot: the resume's, at the front
        mgr._drain_queue()
        assert await asyncio.wait_for(waiter, timeout=default_timeout()) is True
        assert info._slot_released is False and info._resume_pending is False


class TestARunThatEndsWhileParkedLeavesNoResumeEntry:
    """The run's terminal block in ``run_lifecycle.py``: ``if info._resume_pending:
    self._withdraw_resume(info)``, reached by every run that ends while a resume entry is
    queued for it (a stop while it waits for the lane).

    - deleted (``if False:``): the stopped run's entry stays queued and the run still
      reads pending, until a later pump pass with a free slot refuses and drops it;
    - no loosening: the guard reads one flag, and dropping it is the deletion's effect;
    - healthy: the run holding the lane finishes and the lane ends empty.
    """

    @pytest.mark.asyncio
    async def test_a_run_stopped_behind_a_full_lane_takes_its_entry_with_it(self) -> None:
        release = asyncio.Event()
        calls: list[str] = []

        def factory(msg: str, *a: Any, **kw: Any) -> Any:
            calls.append(msg)

            async def _gen() -> Any:
                if msg.endswith("stalls"):
                    yield _text("partial ")
                    yield _complete(STOP_REASON_TOOL_STALL, _STALL_EVIDENCE)
                    return
                await release.wait()
                yield _text("ok")
                yield _complete(STOP_REASON_END_TURN)

            return _gen()

        mgr = await _ready_manager(_mock_sessions(factory))
        mgr._max_concurrent = 1
        with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
            parked = mgr.spawn("stalls")
            holder = mgr.spawn("holds the lane")
            assert parked is not None and holder is not None
            await async_wait_until(
                lambda: parked._resume_pending and len(calls) == 2,
                describe=lambda: f"no park behind the lane: {len(calls)} calls, {mgr._queue}",
            )
            run, held = mgr._tasks[parked.id], mgr._tasks[holder.id]
            assert await mgr.cancel(parked.id)
            await await_until(run, what="the stopped run ends")
            assert [p for p in mgr._queue if p.get("_resume_id")] == []
            assert parked._resume_pending is False
            release.set()
            await await_until(held, what="the holder finishes")
        assert holder.outcome == "completed" and mgr._running_count == 0


class TestAUserStopVetoesAnInPlaceRecovery:
    """``_stop_recovery_wanted_impl``'s ``and not info.user_stopped``, reached from the run
    loop's completion arm in ``run_turn.py`` (``SubagentManager._stop_recovery_wanted``).

    - deleted: a stalled completion on a run the user stopped is recovered in place,
      so the stopped run gives up its slot and parks on a resume admission refuses;
    - no loosening: the term is one flag, and dropping it is the deletion;
    - healthy: the same stall with budget left on a live run is recovered.
    """

    @pytest.mark.asyncio
    async def test_a_user_stopped_run_is_not_recovered(self) -> None:
        mgr = await _manager()
        stall = classify_stop_reason(STOP_REASON_TOOL_STALL)
        live, stopped = _holding(mgr, "live"), _holding(mgr, "stopped")
        stopped.user_stopped = True
        assert mgr._stop_recovery_wanted(live, stall) is True
        assert mgr._stop_recovery_wanted(stopped, stall) is False


class TestALateSessionIsAdoptedOnlyByARunStillWaiting:
    """``_late_adopter``'s ``if (info.user_stopped or info.reaped or info._reap_started or
    info.done or self._manager._shutting_down or info._cancel_retry_used !=
    retry_used_at_start): return False``; the closure is what
    ``_create_shared_session_impl`` passes as ``late_adopter=`` to ``create_session``.

    - deleted (``if False:``): a stopped, reaped or shut-down run binds the late
      session as its provider, which nothing then tears down;
    - loosened (each marker dropped in turn): that marker's run binds it, and without
      the attempt check a respawned run binds it over the session it opened;
    - healthy: a run still waiting adopts it and binds the provider.
    """

    @staticmethod
    async def _offer(marker: str | None) -> tuple[list[bool], SubagentInfo]:
        sessions = _sharing_sessions(sharing_eligible=True)
        mgr = SubagentManager(
            sessions=sessions, ctx_builder=_mock_ctx_builder_auto(), is_yolo=lambda: True
        )
        runtime = sessions.get_subagent_runtime.return_value
        runtime.acp_backend = ACP_BACKEND_KIRO
        late = MagicMock(session_id="late-session", memory_mode="persistent")
        answers: list[bool] = []

        async def _timeout_then_offer(**kwargs: Any) -> Any:
            answers.append(await kwargs["late_adopter"](late))
            raise RuntimeError("session/new timed out")

        runtime.create_session.side_effect = _timeout_then_offer
        info = SubagentInfo(id="late", task="t", parent_session_key="dashboard:slot1", cwd="/w")
        if marker == "shutting_down":
            mgr._shutting_down = True
        elif marker is not None:
            setattr(info, marker, True)
        with pytest.raises(RuntimeError):
            await mgr._create_shared_session(info, "subagent:late", "kc")
        return answers, info

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "marker", ["user_stopped", "reaped", "_reap_started", "done", "shutting_down"]
    )
    async def test_a_stopped_reaped_or_shut_down_run_declines_it(self, marker: str) -> None:
        answers, info = await self._offer(marker)
        assert answers == [False]
        assert info._late_start_provider is None

    @pytest.mark.asyncio
    async def test_the_healthy_side_a_waiting_run_adopts_it(self) -> None:
        answers, info = await self._offer(None)
        assert answers == [True]
        assert info._late_start_provider is not None
        await info._late_start_provider.shutdown()

    @pytest.mark.asyncio
    async def test_the_healthy_side_a_respawned_run_adopts_its_own_late_session(self) -> None:
        answers, info = await self._offer("_cancel_retry_used")
        assert answers == [True]
        await info._late_start_provider.shutdown()

    @pytest.mark.asyncio
    async def test_a_bind_that_outlives_its_attempt_keeps_the_respawns_provider(self) -> None:
        """The first attempt is replaced while its adopter is suspended inside the bind;
        that bind ends after the respawn adopted its own late session on another process.
        The answer is True: the first attempt's teardown owns the session it bound, and a
        False would have the collector close it again and delete the record kept."""
        sessions = _sharing_sessions(sharing_eligible=True)
        mgr = SubagentManager(
            sessions=sessions, ctx_builder=_mock_ctx_builder_auto(), is_yolo=lambda: True
        )
        runtime = sessions.get_subagent_runtime.return_value
        runtime.acp_backend = ACP_BACKEND_KIRO
        adopters: list[Any] = []

        async def _time_out(*, late_adopter: Any, **_kw: Any) -> Any:
            adopters.append(late_adopter)
            raise RuntimeError("session/new timed out")

        runtime.create_session.side_effect = _time_out
        info = SubagentInfo(id="late", task="t", parent_session_key="dashboard:slot1", cwd="/w")
        binding, release = asyncio.Event(), asyncio.Event()

        async def _remember(*_a: Any, **_kw: Any) -> None:
            if not binding.is_set():  # the first bind alone is held
                binding.set()
                await release.wait()

        first_pid, own_pid = unallocatable_pids(2)
        first_runtime = MagicMock(pid=first_pid, acp_backend=ACP_BACKEND_KIRO)
        first_runtime.create_session = runtime.create_session
        runtime.pid = own_pid
        sessions.get_subagent_runtime.side_effect = [first_runtime, runtime]
        write_state = AsyncMock(return_value=True)
        with (
            patch.object(type(mgr._run_events), "_remember_identity_off_loop", _remember),
            patch.object(mgr, "_write_state_off_loop", write_state),
        ):
            with pytest.raises(RuntimeError):
                await mgr._create_shared_session(info, "subagent:late", "kc")
            stale = asyncio.ensure_future(
                adopters[0](MagicMock(session_id="first", memory_mode="persistent"))
            )
            try:
                await asyncio.wait_for(binding.wait(), default_timeout())
                info._cancel_retry_used = True  # what the unexpected-cancel arm spends
                with pytest.raises(RuntimeError):
                    await mgr._create_shared_session(info, "subagent:late", "kc")
                own = MagicMock(session_id="second", memory_mode="persistent")
                assert await adopters[1](own) is True
                respawns = info._late_start_provider
            finally:
                release.set()
                answer = await asyncio.wait_for(stale, default_timeout())
        assert answer is True
        assert info._pid == own_pid
        assert [call.kwargs["pid"] for call in write_state.await_args_list] == [own_pid]
        assert info._late_start_provider is respawns is info._shared_provider
        assert respawns.session_id == "second"
        await respawns.shutdown()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("answer_lands", ["before_the_respawn_starts", "after_it_bound"])
    async def test_a_cancel_recovered_run_declines_the_first_attempts_session(
        self, answer_lands: str
    ) -> None:
        """An outside cancel ends the attempt that waits on a real ``StartCollector``; the
        late answer is torn down and the respawn finishes on the session it opened."""
        sessions = _sharing_sessions(sharing_eligible=True)
        runtime = sessions.get_subagent_runtime.return_value
        runtime._dead = False
        runtime._pending_requests, runtime._start_collectors = {}, {}
        runtime._unclaimed_new_sessions, runtime._session_queues = set(), {}
        runtime._teardown_late_session = AsyncMock()
        own = runtime.create_session.return_value
        own_prompt = own.prompt
        late = MagicMock(session_id="late-session", memory_mode="persistent")
        late.destroy = AsyncMock()
        answer: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        collector = StartCollector(runtime, 1, answer, permit=None, timeout=default_timeout())
        starts: list[Any] = []

        async def _late_answer() -> None:
            answer.set_result({"sessionId": "late-session"})
            await asyncio.wait_for(collector.settled.wait(), default_timeout())

        async def _create(*, late_adopter: Any, **_kw: Any) -> Any:
            starts.append(late_adopter)
            if len(starts) == 2:
                return own
            collector.adopt(lambda _sid, _resp: late_adopter(late))
            raise AcpSessionStartTimeout("session/new timed out", collector=collector.start())

        async def _runtime(*_a: Any, **_kw: Any) -> Any:
            if starts and answer_lands == "before_the_respawn_starts":
                await _late_answer()
            return runtime

        async def _prompt(*args: Any, **kwargs: Any) -> Any:
            if answer_lands == "after_it_bound":
                await _late_answer()
            async for event in own_prompt(*args, **kwargs):
                yield event

        runtime.create_session = AsyncMock(side_effect=_create)
        sessions.get_subagent_runtime = AsyncMock(side_effect=_runtime)
        own.prompt = _prompt
        mgr = SubagentManager(
            sessions=sessions, ctx_builder=_mock_ctx_builder_auto(), is_yolo=lambda: True
        )
        with (
            _cfg_patch(session_sharing=True),
            patch("kiro_crew.subagent.Stats"),
            patch("kiro_crew.subagent.sel"),
        ):
            info = mgr.spawn("test task", parent_session_key="dashboard:slot1")
            assert info is not None
            await async_wait_until(
                lambda: bool(collector.settled._waiters),
                describe=lambda: "the first attempt never waited on its collector",
            )
            first = mgr._tasks[info.id]
            first.cancel()  # from outside the manager: no terminal marker
            await async_wait_until(
                lambda: info.done and info.id not in mgr._tasks,
                describe=lambda: "the respawned run never finished",
            )
        assert first.cancelled() and len(starts) == 2
        assert collector.outcome == START_OUTCOME_TORN_DOWN
        runtime._teardown_late_session.assert_awaited_once_with("late-session")
        assert info.error == "" and info.result == "shared response"
        assert info._session_id == own.session_id
        own.destroy.assert_awaited()


class TestAnAdoptedLateSessionTakesItsRowOutOfRecovering:
    """``_await_late_start_impl``'s ``self._manager._admission.taskq_mark(info, "running")``
    and ``info._taskq_running_marked = True`` on an adopted session, reached from the
    session start's ``AcpSessionStartTimeout`` arm (``turn_session.py``).

    - deleted (both lines), or loosened (the flag kept, the mark dropped): the adopted
      live run's row stays ``recovering``, the lost-owner state a dispatcher may claim;
    - healthy: the row goes ``recovering`` and back to ``running``, the flag says so.
    """

    @pytest.mark.asyncio
    async def test_the_adopted_runs_row_is_running_again(self) -> None:
        mgr = await _manager()
        info = _holding(mgr, "adopted")
        info._taskq_generation = _live_row(mgr, info.id)
        provider = MagicMock()
        info._late_start_provider = provider
        exc = AcpSessionStartTimeout(
            "Request session/new timed out after 90s",
            collector=_FakeCollector(START_OUTCOME_ADOPTED, session_id="late-session"),
        )
        assert await mgr._await_late_start(info, "subagent:adopted", exc) is provider
        await _drain_posted(mgr)
        row = _row(mgr, info.id)
        assert row is not None and row.state == RUNNING, row.state if row else None
        assert _transitions(mgr, info.id)[-2:] == [
            ("transition", RUNNING, RECOVERING),
            ("transition", RECOVERING, RUNNING),
        ]
        assert info._taskq_running_marked is True


class TestAnEndingRunIsNotWithheldForAnInfraRetry:
    """The infra withhold in ``run_turn.py``'s completion arm: ``and not info.user_stopped
    and not info._reap_started and not self._manager._shutting_down`` beside a recorded
    ``InfraError``; the withheld completion goes to ``_yield_for_infra_retry``.

    - deleted (all three terms): a run the user stopped, one being reaped and one
      under a shutting-down manager are each held back for the L1 retry;
    - loosened (each term dropped in turn): that marker's run is held back;
    - healthy: a live run's success with a recorded ``InfraError`` is retried.
    """

    @staticmethod
    async def _retries(marker: str | None) -> tuple[int, SubagentInfo]:
        mgr_ref: dict[str, SubagentManager] = {}

        def factory(msg: str, *a: Any, **kw: Any) -> Any:
            async def _gen() -> Any:
                mgr = mgr_ref["mgr"]
                mgr._sessions._provider.last_infra_error = InfraError("capacity")
                yield _text("first half ")
                info = next(iter(mgr._agents.values()))
                if marker == "shutting_down":
                    mgr._shutting_down = True
                elif marker is not None:
                    setattr(info, marker, True)
                yield _complete(STOP_REASON_END_TURN)

            return _gen()

        mgr = mgr_ref["mgr"] = await _ready_manager(_mock_sessions(factory))
        _fast_coordinator(mgr)
        with patch.object(
            SubagentManager, "_yield_for_infra_retry", autospec=True, return_value=None
        ) as retry:
            info = await _spawn_and_wait(mgr)
        return retry.await_count, info

    @pytest.mark.asyncio
    @pytest.mark.parametrize("marker", ["user_stopped", "_reap_started", "shutting_down"])
    async def test_a_stopped_reaping_or_shutting_down_run_is_not_withheld(
        self, marker: str
    ) -> None:
        retries, _info = await self._retries(marker)
        assert retries == 0

    @pytest.mark.asyncio
    async def test_the_healthy_side_a_live_run_is_withheld_for_the_retry(self) -> None:
        retries, info = await self._retries(None)
        assert retries == 1
        assert info.outcome == "completed"
