"""The one rule for a usage limit that runs out mid-turn (``kiro_crew.usage_limit_pause``).

Spec: ``docs/system-specs/common/error-handling.md``, "Usage limit mid-turn". The
sub-agent half runs through the real run loop in ``test_usage_limit_pause_subagent.py``.
Pinned here, each with the ``usage_limit_pause`` preview on and off:

* which errors the rule takes: a spent limit that names a reset ahead; not a limit
  with no reset (today's monthly/overage KAS sentences), not a throttle 429, and
  nothing at all with the preview off;
* the dependency adapter: a retryable ``quota_exhausted`` on one scope with the
  reset as ``retry_at``, or today's terminal verdict;
* the coordinator: a 5-hour wait outlives the one-hour budget and wakes one probe
  at the reset;
* the main turn: one limit row, as today, and background passes held to the reset;
* a cron agent job: no charge, held to the reset, one bell per window for several
  jobs, a tab row each; with the preview off, today's alert and charge.
"""

from __future__ import annotations

import time
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from usage_limit_fakes import kas_402_error

from kiro_crew import usage_limit_pause
from kiro_crew.acp.client import AcpError, _raise_acp_error
from kiro_crew.cron import CronJob, CronSchedule
from kiro_crew.cron_service.schedule import is_due
from kiro_crew.taskq.adapters import acp_provider
from kiro_crew.taskq.dependency import (
    KIND_QUOTA_EXHAUSTED,
    KIND_RATE_LIMITED,
    DependencyCoordinator,
    DependencySignal,
)
from kiro_crew.usage_limit_cron_hold import hold_for_usage_limit

FIVE_HOUR_WITH_RESET = "Your 5-hour limit is reached. It resets in 2 hours."
MONTHLY_NO_RESET = "The monthly usage limit has been reached"
MONTHLY_WITH_RESET = "You've reached your monthly usage limit. It resets in 3 days."


def _raised(error: dict[str, Any]) -> AcpError:
    with pytest.raises(AcpError) as excinfo:
        _raise_acp_error(error, backend="kas")
    return excinfo.value


def _limit(message: str = FIVE_HOUR_WITH_RESET) -> AcpError:
    return _raised(kas_402_error(message))


def _throttle() -> AcpError:
    return _raised(
        {"code": -32000, "message": "ThrottlingException: Rate exceeded (HTTP 429)", "data": {}}
    )


@pytest.fixture
def preview(monkeypatch):
    def _set(on: bool) -> None:
        monkeypatch.setattr(usage_limit_pause, "usage_limit_pause_on", lambda cfg=None: on)

    return _set


# ── which errors the rule takes ─────────────────────────────────────────────


class TestLimitResetAt:
    def test_a_limit_that_names_its_reset(self, preview):
        preview(True)
        exc = _limit()
        assert usage_limit_pause.limit_reset_at(exc) == exc.usage_limit_reset_at

    def test_a_monthly_limit_that_names_its_reset_is_taken_too(self, preview):
        preview(True)
        assert usage_limit_pause.limit_reset_at(_limit(MONTHLY_WITH_RESET)) is not None

    @pytest.mark.parametrize(
        "make",
        [
            pytest.param(lambda: _limit(MONTHLY_NO_RESET), id="monthly-no-reset"),
            pytest.param(lambda: _limit("You've reached your usage limit."), id="generic"),
            pytest.param(_throttle, id="throttle-429"),
            pytest.param(lambda: AcpError("boom"), id="plain"),
        ],
    )
    def test_nothing_else(self, preview, make):
        preview(True)
        assert usage_limit_pause.limit_reset_at(make()) is None

    def test_a_reset_not_ahead_or_too_far(self, preview):
        preview(True)
        exc = _limit()
        now = time.time()
        exc.usage_limit_reset_at = now - 1
        assert usage_limit_pause.limit_reset_at(exc, now) is None
        exc.usage_limit_reset_at = now + usage_limit_pause.MAX_RESET_AHEAD_SECS + 60
        assert usage_limit_pause.limit_reset_at(exc, now) is None
        exc.usage_limit_reset_at = True
        assert usage_limit_pause.limit_reset_at(exc, now) is None

    def test_preview_off(self, preview):
        preview(False)
        assert usage_limit_pause.limit_reset_at(_limit()) is None

    def test_the_preview_is_read_only_for_a_limit_with_a_reset(self, monkeypatch):
        reads: list[object] = []
        monkeypatch.setattr(
            usage_limit_pause, "usage_limit_pause_on", lambda cfg=None: reads.append(cfg)
        )
        usage_limit_pause.limit_reset_at(_throttle())
        usage_limit_pause.limit_reset_at(_limit(MONTHLY_NO_RESET))
        assert reads == []

    def test_the_real_switch_is_the_registered_preview(self):
        from kiro_crew.config.sections_dashboard import FEATURE_PREVIEW_FLAGS

        assert usage_limit_pause.USAGE_LIMIT_PAUSE_PREVIEW in FEATURE_PREVIEW_FLAGS


class TestHoldAndNotice:
    def test_the_hold_runs_to_the_latest_reset(self, preview):
        preview(True)
        now = 1_000.0
        usage_limit_pause.note_hold(now + 100)
        usage_limit_pause.note_hold(now + 50)
        assert usage_limit_pause.hold_until(now) == now + 100
        assert usage_limit_pause.hold_in_force(now + 99)
        assert not usage_limit_pause.hold_in_force(now + 100)

    def test_the_hold_reads_off_with_the_preview_off(self, preview):
        usage_limit_pause.note_hold(time.time() + 100)
        preview(False)
        assert not usage_limit_pause.hold_in_force()

    def test_one_notice_per_window(self):
        assert usage_limit_pause.first_notice(10_000.0)
        assert not usage_limit_pause.first_notice(10_030.0)
        assert usage_limit_pause.first_notice(28_000.0)


# ── Crew sub-agents and TaskRunner steps: the dependency adapter ─────────────


class TestDependencyAdapter:
    def test_preview_on_a_limit_with_a_reset_waits_on_one_scope(self, preview):
        preview(True)
        exc = _limit()
        signal = acp_provider.classify(exc)
        assert signal is not None
        assert signal.kind == KIND_QUOTA_EXHAUSTED
        assert signal.dependency_scope == usage_limit_pause.SCOPE
        assert signal.retry_at == exc.usage_limit_reset_at
        assert not signal.terminal

    @pytest.mark.parametrize("on", [True, False], ids=["preview-on", "preview-off"])
    def test_a_monthly_limit_with_no_reset_stays_terminal(self, preview, on):
        preview(on)
        signal = acp_provider.classify(_limit(MONTHLY_NO_RESET))
        assert signal is not None and signal.kind == KIND_QUOTA_EXHAUSTED
        assert signal.terminal and signal.retry_at is None
        assert signal.dependency_scope != usage_limit_pause.SCOPE

    def test_preview_off_a_limit_with_a_reset_is_todays_terminal_quota(self, preview):
        preview(False)
        signal = acp_provider.classify(_limit())
        assert signal is not None and signal.kind == KIND_QUOTA_EXHAUSTED
        assert signal.terminal and signal.retry_at is None

    @pytest.mark.parametrize("on", [True, False], ids=["preview-on", "preview-off"])
    def test_a_throttle_429_is_unchanged(self, preview, on):
        preview(on)
        signal = acp_provider.classify(_throttle())
        assert signal is not None and signal.kind == KIND_RATE_LIMITED


class TestCoordinatorBudget:
    def _coordinator(self, clock: list[float]) -> DependencyCoordinator:
        return DependencyCoordinator(
            None,
            clock=lambda: clock[0],
            wait_deadline_secs=3600.0,  # flake-ok: a budget the manual clock steps past
        )

    def test_a_five_hour_wait_outlives_the_hour_and_wakes_one_probe_at_the_reset(self):
        clock = [1_000_000.0]
        reset = clock[0] + 5 * 3600
        coordinator = self._coordinator(clock)
        signal = DependencySignal(
            kind=KIND_QUOTA_EXHAUSTED,
            dependency_scope=usage_limit_pause.SCOPE,
            source="acp_provider",
            retry_at=reset,
        )
        for task in ("a", "b"):
            assert coordinator.report(task, signal, hold_rowless=True).outcome in (
                "wait",
                "no_row",
            )
        clock[0] = reset - 1
        assert coordinator.tick() == []
        clock[0] = reset + 1
        sched = coordinator.schedule(usage_limit_pause.SCOPE)
        assert sched is not None and not coordinator._deadline_passed(sched, clock[0])
        # The persisted wait's deadline and a parked row's eligibility count from it too.
        instant = sched.snapshot()
        assert instant.deadline_start == reset
        assert coordinator._park_until(instant) == reset + 3600.0

    def test_a_later_reset_keeps_every_persisted_waiter_alive(self, tmp_path):
        """Two runs report resets two and five hours out: neither row carries a deadline
        the later reset could leave stale, and the scope's own deadline counts from five."""
        from overload_fakes import Clock, open_task_store
        from test_dependency_coordinator import _coord, _running

        from kiro_crew.taskq import model
        from kiro_crew.taskq.waits import WaitRecord

        t0 = 1_000_000.0
        clock = Clock(t0)
        gen = open_task_store(tmp_path, clock, name="tasks/tasks.db", window=64)
        store = next(gen)
        try:
            coord = _coord(store, clock, wait_deadline_secs=3600.0)  # flake-ok: manual clock
            for tid, ahead in (("early", 2 * 3600), ("late", 5 * 3600)):
                signal = DependencySignal(
                    kind=KIND_QUOTA_EXHAUSTED,
                    dependency_scope=usage_limit_pause.SCOPE,
                    source="acp_provider",
                    retry_at=t0 + ahead,
                )
                coord.report(tid, signal, generation=_running(store, tid))
            for tid in ("early", "late"):
                record = WaitRecord.from_dict(store.get(tid).wait)
                assert record is not None and record.deadline_at is None
            clock.advance(4 * 3600)
            assert store.state_of("early") == model.WAITING_DEPENDENCY
            sched = coord.schedule(usage_limit_pause.SCOPE)
            assert sched is not None and not coord._deadline_passed(sched, clock())
            assert coord._deadline_passed(sched, t0 + 6 * 3600 + 1)
        finally:
            gen.close()

    def test_a_throttle_keeps_its_budget_from_the_first_report(self):
        clock = [1_000_000.0]
        coordinator = self._coordinator(clock)
        signal = DependencySignal(
            kind=KIND_RATE_LIMITED,
            dependency_scope="provider:acp",
            source="acp_provider",
            retry_at=clock[0] + 5 * 3600,
        )
        coordinator.report("a", signal, hold_rowless=True)
        sched = coordinator.schedule("provider:acp")
        assert sched is not None and coordinator._deadline_passed(sched, clock[0] + 3601)
        assert sched.snapshot().deadline_start == sched.since


# ── the main turn and background passes ─────────────────────────────────────


class TestMainTurn:
    def test_preview_on_one_limit_row_and_background_held(self, preview):
        from kiro_crew.dashboard.chat_turn.recovery import _terminal_error_meta

        preview(True)
        exc = _limit()
        meta = _terminal_error_meta(exc)
        assert meta is not None and meta["kind"] == "usage_limit" and "reset_at" in meta
        assert usage_limit_pause.hold_until() == exc.usage_limit_reset_at

    @pytest.mark.parametrize(
        ("on", "message"),
        [(False, FIVE_HOUR_WITH_RESET), (True, MONTHLY_NO_RESET)],
        ids=["preview-off", "no-reset"],
    )
    def test_otherwise_the_row_is_todays_and_nothing_is_held(self, preview, on, message):
        from kiro_crew.dashboard.chat_turn.recovery import _terminal_error_meta

        preview(on)
        exc = _limit(message)
        meta = _terminal_error_meta(exc)
        assert meta is not None and meta["kind"] == "usage_limit"
        assert usage_limit_pause.hold_until() is None

    @pytest.mark.parametrize("backend", ["kiro", "kas"])
    def test_background_one_liners_wait_while_held_on_a_kiro_harness(self, preview, backend):
        from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS, ACP_BACKEND_KIRO
        from kiro_crew.agent_sdk.user_rate_limit_pause import user_rate_limit_pauses_background

        backend = {"kiro": ACP_BACKEND_KIRO, "kas": ACP_BACKEND_KAS}[backend]

        preview(True)
        sessions = MagicMock()
        sessions._configured_bg_backend_raw = lambda: backend
        assert not user_rate_limit_pauses_background(sessions)
        usage_limit_pause.note_hold(time.time() + 3600)
        assert user_rate_limit_pauses_background(sessions)
        preview(False)
        assert not user_rate_limit_pauses_background(sessions)

    @pytest.mark.asyncio
    async def test_consolidation_dispatches_nothing_while_held(self, preview):
        from kiro_crew.history_consolidation_pass import _call_llm
        from kiro_crew.history_consolidation_span import _ConsolidationNotDispatched

        preview(True)
        usage_limit_pause.note_hold(time.time() + 3600)
        consolidator = MagicMock()
        consolidator._sessions = MagicMock()
        with pytest.raises(_ConsolidationNotDispatched, match="usage limit"):
            await _call_llm(consolidator, "prompt")
        consolidator._sessions.assert_not_called()


# ── scheduled jobs ──────────────────────────────────────────────────────────


def _job(job_id: str = "j", **kwargs: Any) -> CronJob:
    return CronJob(
        id=job_id,
        name=f"watcher {job_id}",
        message="m",
        schedule=CronSchedule(kind="every", every_secs=300),
        **kwargs,
    )


class TestCronHold:
    def test_preview_on_held_uncharged_and_one_bell_per_window(self, preview):
        preview(True)
        exc = _limit()
        reset = exc.usage_limit_reset_at
        state = MagicMock()
        jobs = [_job("a"), _job("b"), _job("c", silent=True)]
        with patch(
            "kiro_crew.dashboard.cron_run_ending.inject_cron_run_ending_to_dashboard"
        ) as tab:
            for job in jobs:
                assert hold_for_usage_limit(job, exc, state) == reset
        for job in jobs:
            assert job.limit_hold_until == reset
            assert job.consecutive_failures == 0 and not job.failure_recorded
            assert not job.auto_paused
        assert state.notify.call_count == 1
        assert tab.call_count == 3
        assert tab.call_args.args[2].startswith("Usage limit reached. The next run starts after")
        assert usage_limit_pause.hold_until() == reset

    def test_the_held_job_is_not_due_until_the_reset(self, preview):
        preview(True)
        job = _job(last_run_ts=1_000.0)
        job.limit_hold_until = 1_000.0 + 3 * 3600
        assert job.failure_backoff_until(1_400.0) == job.limit_hold_until
        assert not is_due(job, 1_400.0)
        assert is_due(job, job.limit_hold_until + 1)
        assert job.failure_backoff_until(job.limit_hold_until + 1) is None
        job.record_success()
        assert job.limit_hold_until == 0.0

    def test_turning_the_preview_off_releases_a_held_job(self, preview):
        preview(False)
        job = _job(last_run_ts=1_000.0)
        job.limit_hold_until = 1_000.0 + 3 * 3600
        assert job.failure_backoff_until(1_400.0) is None
        assert is_due(job, 1_400.0)

    def test_the_board_does_not_report_a_hold_as_failures(self, preview):
        from kiro_crew.cron_service.schedule import backoff_delaying_next_run, compute_next_run_ts

        preview(True)
        now = time.time()
        job = _job(last_run_ts=now)
        job.limit_hold_until = now + 3 * 3600
        assert backoff_delaying_next_run(job, now=now) is None
        assert compute_next_run_ts(job, now) >= job.limit_hold_until

    def test_a_paused_job_waits_for_no_hold(self):
        job = _job(last_run_ts=1_000.0)
        job.limit_hold_until = 1_000.0 + 3600
        job.enabled = False
        assert job.failure_backoff_until(1_400.0) is None

    @pytest.mark.parametrize(
        ("on", "make"),
        [
            (False, lambda: _limit()),
            (True, lambda: _limit(MONTHLY_NO_RESET)),
            (True, _throttle),
        ],
        ids=["preview-off", "no-reset", "throttle"],
    )
    def test_otherwise_nothing_is_held(self, preview, on, make):
        preview(on)
        job = _job()
        assert hold_for_usage_limit(job, make(), MagicMock()) is None
        assert job.limit_hold_until == 0.0

    def test_a_command_job_is_not_held(self, preview):
        preview(True)
        job = _job(command="echo hi")
        assert hold_for_usage_limit(job, _limit(), MagicMock()) is None

    @pytest.mark.parametrize("one_shot", ["at", "delete_after_run"])
    def test_a_one_shot_is_not_held(self, preview, one_shot):
        """A one-shot never runs again after a failed run, so it keeps its alert."""
        preview(True)
        if one_shot == "at":
            job = CronJob(
                id="o", name="o", message="m", schedule=CronSchedule(kind="at", at_ts=1.0)
            )
        else:
            job = _job(delete_after_run=True)
        assert hold_for_usage_limit(job, _limit(), MagicMock()) is None
        assert job.limit_hold_until == 0.0

    def test_the_hold_survives_a_store_round_trip(self, tmp_path):
        from kiro_crew.cron import CronService

        svc = CronService(base_dir=tmp_path)
        svc._load()
        job = svc.add_job(name="w", message="m", every_secs=600)
        stored = svc.get_job(job.id)
        stored.limit_hold_until = 2_000_000_000.0
        svc._save()
        again = CronService(base_dir=tmp_path)
        again._load()
        assert again.get_job(job.id).limit_hold_until == 2_000_000_000.0
        # Cleared (a success) and saved: a reload must not bring the old hold back.
        again.get_job(job.id).limit_hold_until = 0.0
        again._save()
        third = CronService(base_dir=tmp_path)
        third._load()
        assert third.get_job(job.id).limit_hold_until == 0.0


class TestCronFailurePath:
    """Through the agent run's one failure path, ``_cron_single_failure``."""

    def _orchestrator(self) -> Any:
        from test_cron_alert_after_failures import _orchestrator

        return _orchestrator()

    async def _fail(self, orch: Any, job: CronJob, exc: Exception) -> None:
        from kiro_crew.slack import gateway as gw

        with patch.object(gw, "sel", lambda: MagicMock()):
            await orch._cron_single_failure(job, exc, f"cron:{job.id}", False, True, False)

    @pytest.mark.asyncio
    async def test_preview_on_two_jobs_one_bell_no_slack_no_charge(self, preview):
        preview(True)
        orch = self._orchestrator()
        exc = _limit()
        a, b = _job("a"), _job("b")
        await self._fail(orch, a, exc)
        await self._fail(orch, b, exc)
        assert orch.dashboard_state.notify.call_count == 1
        orch.slack.post_message.assert_not_awaited()
        assert a.consecutive_failures == 0 and b.consecutive_failures == 0
        assert a.limit_hold_until == b.limit_hold_until == exc.usage_limit_reset_at

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("on", "message"),
        [(False, FIVE_HOUR_WITH_RESET), (True, MONTHLY_NO_RESET)],
        ids=["preview-off", "no-reset"],
    )
    async def test_otherwise_todays_alert_and_charge(self, preview, on, message):
        preview(on)
        orch = self._orchestrator()
        job = _job()
        await self._fail(orch, job, _limit(message))
        orch.slack.post_message.assert_awaited_once()
        assert job.consecutive_failures == 1
        assert job.limit_hold_until == 0.0


class TestTaskRunnerWatchdog:
    @pytest.mark.asyncio
    async def test_a_step_waiting_out_a_usage_limit_is_not_cancelled_as_stalled(self, monkeypatch):
        from taskrunner_helpers import _make_mock_sessions
        from test_taskrunner_run_steps import _run_watchdog

        from kiro_crew.taskrunner import _STALL_CANCEL_TIMEOUT, TaskRun, TaskRunner

        notes: list[str] = []

        async def _on_notify(title: str, body: str, task_id: str = "") -> None:
            notes.append(title)

        sessions = _make_mock_sessions()
        runner = TaskRunner(sessions=sessions, auto_test=False, on_notify=_on_notify)
        run = TaskRun(spec_path="/t.md", spec_content="s", status="running")
        run.started_at = time.time()
        run.last_task_time = time.time() - _STALL_CANCEL_TIMEOUT - 60
        run.__dict__["_usage_limit_waiting"] = 1
        await _run_watchdog(monkeypatch, runner, run, ticks=1)
        assert notes == [] and run.task_id not in runner._stall_cancelled_ids
        sessions.reset.assert_not_called()

    @pytest.mark.asyncio
    async def test_the_step_holds_the_skip_for_the_whole_wait_and_restarts_its_clock(
        self, tmp_path, monkeypatch
    ):
        """Through ``execute_task``: the skip is on while ``yield_dependency`` runs,
        however long past the reset it takes, and ``last_task_time`` restarts after."""
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        from taskrunner_helpers import _make_mock_sessions

        from kiro_crew import task_executor
        from kiro_crew.providers.base import LLMEvent
        from kiro_crew.task_models import Project, Task
        from kiro_crew.taskq import dependency

        prompts: list[str] = []
        provider = MagicMock()

        async def _stream(msg: str):
            prompts.append(msg)
            if len(prompts) == 1:
                raise RuntimeError("usage limit")
            yield LLMEvent(kind="text_chunk", text="done")
            yield LLMEvent(kind="complete")

        provider.stream = _stream
        provider.approve_tool = AsyncMock()
        provider.context_usage_pct = MagicMock(return_value=0.0)
        sessions = _make_mock_sessions()
        sessions.get_or_create = AsyncMock(return_value=(provider, True, False))
        signal = DependencySignal(
            kind=KIND_QUOTA_EXHAUSTED,
            dependency_scope=usage_limit_pause.SCOPE,
            source="acp_provider",
            retry_at=time.time() + 3600,
        )
        monkeypatch.setattr(dependency, "classify_exception", lambda exc: signal)
        run = Project(spec_path=str(tmp_path / "t.md"), spec_content="s", status="running")
        run.last_task_time = 1.0
        seen: list[object] = []

        async def _yield(_taskq, _signal):
            seen.append(run.__dict__.get("_usage_limit_waiting"))
            return True

        # A parallel step of the same run is still waiting: its count stays.
        run.__dict__["_usage_limit_waiting"] = 1

        admission = SimpleNamespace(
            yield_dependency=_yield,
            consume_answer_async=AsyncMock(),
            recorded_answer_async=AsyncMock(return_value=None),
        )
        task = Task(index=1, title="t", description="d")
        run.tasks = [task]
        await task_executor.execute_task(
            run=run,
            task=task,
            sessions=sessions,
            ctx=None,
            agent="",
            on_tool_approval=None,
            auto_test=False,
            test_cmd=None,
            work_dir=tmp_path,
            on_notify=AsyncMock(),
            session_key="k",
            taskq=SimpleNamespace(task_id="row-1", admission=admission),
        )
        assert seen == [2]
        assert run.__dict__["_usage_limit_waiting"] == 1
        assert run.last_task_time > 1.0
