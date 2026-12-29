"""The one rule for a usage limit that runs out mid-turn (``kiro_crew.usage_limit_pause``).

Spec: ``docs/system-specs/common/error-handling.md``, "Usage limit mid-turn". The
sub-agent half runs through the real run loop in ``test_usage_limit_pause_subagent.py``.
Pinned here:

* which errors the rule takes: a spent limit whose reset is known, from its own
  clause or, for a Kiro 402, from the spent windows of the newest usage reading;
  not a limit with no known reset, not a non-Kiro limit through the windows, not a
  throttle 429;
* the usage reading holds background passes only after a Kiro 402 asked for it;
* the dependency adapter: a retryable ``quota_exhausted`` on one scope with the
  reset as ``retry_at``, or the terminal verdict;
* the coordinator: a 5-hour wait outlives the one-hour budget and wakes one probe
  at the reset;
* the main turn: one limit row, and background passes held to the reset;
* a cron agent job: no charge, held to the reset, one bell per window for several
  jobs, a tab row each; with no known reset, the alert and charge.
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from overload_fakes import settle_store_writes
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
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until, await_until
from kiro_crew.usage_limit_contract import UsageWindowReading
from kiro_crew.usage_limit_cron_hold import (
    USAGE_LIMIT_HELD_KIND,
    hold_for_usage_limit,
    usage_limit_wait,
)

FIVE_HOUR_WITH_RESET = "Your 5-hour limit is reached. It resets in 2 hours."
MONTHLY_NO_RESET = "The monthly usage limit has been reached"
MONTHLY_WITH_RESET = "You've reached your monthly usage limit. It resets in 3 days."


@pytest.fixture(autouse=True)
def _fresh_pause_state():
    usage_limit_pause.reset_state()
    yield
    usage_limit_pause.reset_state()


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


def _other_limit() -> AcpError:
    """A spent limit that is not Kiro's and names no reset."""
    exc = AcpError("You've hit your usage limit.")
    exc.usage_limit = True
    return exc


def _windows(now: float, *, spent_in: float = 3600.0) -> list[UsageWindowReading]:
    return [
        UsageWindowReading("5-hour limit", 100.0, now + spent_in),
        UsageWindowReading("Weekly limit", 40.0, now + 3 * 86400),
    ]


# ── which errors the rule takes ─────────────────────────────────────────────


class TestLimitResetAt:
    def test_a_limit_that_names_its_reset(self):
        exc = _limit()
        assert exc.kiro_usage_limit is True
        assert usage_limit_pause.limit_reset_at(exc) == exc.usage_limit_reset_at

    def test_a_monthly_limit_that_names_its_reset_is_taken_too(self):
        assert usage_limit_pause.limit_reset_at(_limit(MONTHLY_WITH_RESET)) is not None

    def test_its_own_reset_outranks_the_windows(self):
        exc = _limit()
        now = time.time()
        usage_limit_pause.note_usage_windows(_windows(now, spent_in=5 * 3600))
        assert usage_limit_pause.limit_reset_at(exc, now) == exc.usage_limit_reset_at

    def test_a_kiro_limit_with_no_reset_takes_the_latest_spent_window(self):
        exc = _limit(MONTHLY_NO_RESET)
        assert exc.kiro_usage_limit is True and exc.usage_limit_reset_at is None
        now = 1_800_000_000.0
        usage_limit_pause.note_usage_windows(
            [*_windows(now), UsageWindowReading("Weekly spent", 100.0, now + 86400)]
        )
        assert usage_limit_pause.limit_reset_at(exc, now) == now + 86400

    def test_the_newest_reading_replaces_the_last(self):
        exc = _limit(MONTHLY_NO_RESET)
        now = 1_800_000_000.0
        usage_limit_pause.note_usage_windows(_windows(now))
        usage_limit_pause.note_usage_windows([])
        assert usage_limit_pause.limit_reset_at(exc, now) is None

    def test_a_non_kiro_limit_never_reads_the_windows(self):
        now = 1_800_000_000.0
        usage_limit_pause.note_usage_windows(_windows(now))
        assert usage_limit_pause.limit_reset_at(_other_limit(), now) is None

    @pytest.mark.parametrize(
        "make",
        [
            pytest.param(lambda: _limit(MONTHLY_NO_RESET), id="monthly-no-reset"),
            pytest.param(lambda: _limit("You've reached your usage limit."), id="generic"),
            pytest.param(_throttle, id="throttle-429"),
            pytest.param(lambda: AcpError("boom"), id="plain"),
            pytest.param(_other_limit, id="other-limit"),
        ],
    )
    def test_nothing_else(self, make):
        assert usage_limit_pause.limit_reset_at(make()) is None

    def test_a_throttle_never_reads_the_windows(self):
        now = 1_800_000_000.0
        usage_limit_pause.note_usage_windows(_windows(now))
        assert usage_limit_pause.limit_reset_at(_throttle(), now) is None

    def test_a_reset_not_ahead_or_too_far(self):
        exc = _limit()
        now = 1_800_000_000.0
        exc.usage_limit_reset_at = now - 1
        assert usage_limit_pause.limit_reset_at(exc, now) is None
        exc.usage_limit_reset_at = now + usage_limit_pause.MAX_RESET_AHEAD_SECS + 60
        assert usage_limit_pause.limit_reset_at(exc, now) is None
        exc.usage_limit_reset_at = True
        assert usage_limit_pause.limit_reset_at(exc, now) is None


class TestUsageRefresh:
    def test_a_kiro_402_asks_for_one_refresh(self):
        assert usage_limit_pause.take_refresh_request() is False
        _limit(MONTHLY_NO_RESET)
        assert usage_limit_pause.take_refresh_request() is True
        assert usage_limit_pause.take_refresh_request() is False

    def test_a_throttle_asks_for_none(self):
        _throttle()
        assert usage_limit_pause.take_refresh_request() is False

    def test_a_spent_window_alone_holds_nothing(self):
        now = time.time()
        usage_limit_pause.note_usage_windows(_windows(now))
        assert usage_limit_pause.hold_until(now) is None

    def test_after_a_kiro_402_the_reading_holds_until_the_spent_window_resets(self, monkeypatch):
        clock = ManualClock()
        clock.install(monkeypatch, usage_limit_pause)
        now = clock.time()
        usage_limit_pause.request_usage_refresh()
        # A reading with no spent window keeps the request for the next one.
        usage_limit_pause.note_usage_windows([UsageWindowReading("5-hour limit", 90.0, now + 60)])
        assert usage_limit_pause.hold_until(now) is None
        usage_limit_pause.note_usage_windows(_windows(now))
        assert usage_limit_pause.hold_until(now) == now + 3600
        # One 402, one hold: a later reading does not move it.
        usage_limit_pause.note_usage_windows(_windows(now, spent_in=7200))
        assert usage_limit_pause.hold_until(now) == now + 3600

    def test_a_402_too_long_ago_holds_nothing(self, monkeypatch):
        clock = ManualClock()
        clock.install(monkeypatch, usage_limit_pause)
        usage_limit_pause.request_usage_refresh()
        clock.advance(usage_limit_pause._LIMIT_MET_SECS + 1)
        now = clock.time()
        usage_limit_pause.note_usage_windows(_windows(now))
        assert usage_limit_pause.hold_until(now) is None

    def test_a_far_reset_holds_nothing_as_it_waits_for_nothing(self, monkeypatch):
        clock = ManualClock()
        clock.install(monkeypatch, usage_limit_pause)
        now = clock.time()
        far = now + usage_limit_pause.MAX_RESET_AHEAD_SECS + 3600
        usage_limit_pause.request_usage_refresh()
        usage_limit_pause.note_usage_windows([UsageWindowReading("Monthly limit", 100.0, far)])
        assert usage_limit_pause.hold_until(now) is None

    def test_the_card_shows_the_reset_the_rule_resolved(self):
        from kiro_crew.dashboard.chat_turn.recovery import _limit_reset_meta

        exc = _limit(MONTHLY_NO_RESET)
        assert _limit_reset_meta(exc) == {}
        assert _limit_reset_meta(exc, 1_797_400_000.0) == {"reset_at": "2026-12-16T05:46:40+00:00"}

    def test_resolve_reset_reads_usage_before_the_caller_decides(self):
        exc = _limit(MONTHLY_NO_RESET)
        exc.kiro_usage_limit = True
        now = time.time()
        calls: list[int] = []

        async def refresher() -> None:
            calls.append(1)
            usage_limit_pause.note_usage_windows(_windows(now))

        usage_limit_pause.request_usage_refresh()
        assert usage_limit_pause.limit_reset_at(exc, now) is None
        usage_limit_pause.set_usage_refresher(refresher)
        try:
            asyncio.run(usage_limit_pause.resolve_reset(exc))
            assert calls == [1]
            assert usage_limit_pause.limit_reset_at(exc, now) == now + 3600
            # Known now: no second read.
            asyncio.run(usage_limit_pause.resolve_reset(exc))
            assert calls == [1]
        finally:
            usage_limit_pause.set_usage_refresher(None)

    @pytest.mark.asyncio
    async def test_runs_that_meet_the_limit_together_share_one_read(self):
        """Parallel sub-agents hit one 402 each before the first read lands: all of them
        learn the reset, and usage is read once."""
        now = time.time()
        landed = asyncio.Event()
        calls: list[int] = []

        async def refresher() -> None:
            calls.append(1)
            await landed.wait()
            usage_limit_pause.note_usage_windows(_windows(now))

        limits = [_limit(MONTHLY_NO_RESET) for _ in range(3)]
        for exc in limits:
            exc.kiro_usage_limit = True
        usage_limit_pause.set_usage_refresher(refresher)
        waits = [asyncio.ensure_future(usage_limit_pause.resolve_reset(e)) for e in limits]
        await async_wait_until(lambda: calls)
        assert not any(w.done() for w in waits)
        landed.set()
        await await_until(asyncio.gather(*waits))
        assert calls == [1]
        assert [usage_limit_pause.limit_reset_at(e, now) for e in limits] == [now + 3600] * 3

    def test_resolve_reset_reads_nothing_for_another_error_or_without_a_refresher(self):
        calls: list[int] = []

        async def refresher() -> None:
            calls.append(1)

        plain = _limit(MONTHLY_NO_RESET)
        plain.kiro_usage_limit = False  # another harness's limit
        asyncio.run(usage_limit_pause.resolve_reset(plain))
        kiro = _limit(MONTHLY_NO_RESET)
        kiro.kiro_usage_limit = True
        asyncio.run(usage_limit_pause.resolve_reset(kiro))  # no refresher: returns at once
        usage_limit_pause.set_usage_refresher(refresher)
        try:
            asyncio.run(usage_limit_pause.resolve_reset(plain))
        finally:
            usage_limit_pause.set_usage_refresher(None)
        assert calls == []

    def test_a_slow_read_is_bounded(self):
        exc = _limit(MONTHLY_NO_RESET)
        exc.kiro_usage_limit = True

        async def never() -> None:
            await asyncio.Event().wait()

        usage_limit_pause.set_usage_refresher(never)
        try:
            asyncio.run(usage_limit_pause.resolve_reset(exc, timeout=0))
        finally:
            usage_limit_pause.set_usage_refresher(None)
        assert usage_limit_pause.limit_reset_at(exc) is None

    def test_reset_state_drops_the_refresher(self):
        async def refresher() -> None:
            return None

        usage_limit_pause.set_usage_refresher(refresher)
        usage_limit_pause.reset_state()
        assert usage_limit_pause._refresher is None and not usage_limit_pause._refreshing

    def test_reset_state_forgets_everything(self):
        now = time.time()
        usage_limit_pause.request_usage_refresh()
        usage_limit_pause.note_usage_windows(_windows(now))
        usage_limit_pause.first_notice(now)
        usage_limit_pause.reset_state()
        assert usage_limit_pause.hold_until(now) is None
        assert usage_limit_pause.take_refresh_request() is False
        assert usage_limit_pause.limit_reset_at(_limit(MONTHLY_NO_RESET), now) is None
        assert usage_limit_pause.first_notice(now)


class TestHoldAndNotice:
    def test_the_hold_runs_to_the_latest_reset(self):
        now = 1_000.0
        usage_limit_pause.note_hold(now + 100)
        usage_limit_pause.note_hold(now + 50)
        assert usage_limit_pause.hold_until(now) == now + 100
        assert usage_limit_pause.hold_in_force(now + 99)
        assert not usage_limit_pause.hold_in_force(now + 100)

    @pytest.mark.parametrize(
        "spent, ends",
        [([(12.0, 900.0)], True), ([(12.0, 900.0), (100.0, 900.0)], False)]
        + [([(100.0, None)], False), ([], False)],
        ids=["none-spent", "one-spent", "spent-with-no-reset", "no-windows"],
    )
    def test_only_a_reading_with_no_spent_window_ends_a_kiro_hold(self, spent, ends):
        now = time.time()
        usage_limit_pause.note_hold(now + 100)  # another harness's limit: no reading ends it
        usage_limit_pause.note_usage_windows([UsageWindowReading("w", 100.0, now + 900)])
        usage_limit_pause.note_hold(now + 900, from_usage=True)
        usage_limit_pause.note_usage_windows(
            [UsageWindowReading("w", used, now + at if at else None) for used, at in spent]
        )
        assert usage_limit_pause.hold_until(now) == now + (100 if ends else 900)

    @pytest.mark.parametrize("end", ["room", "forget_account"])
    def test_a_reset_read_before_the_hold_ended_holds_nothing(self, end):
        reset_at = time.time() + 900
        usage_limit_pause.note_usage_windows([UsageWindowReading("w", 100.0, reset_at)])
        if end == "room":
            usage_limit_pause.note_usage_windows([UsageWindowReading("w", 12.0, reset_at)])
        else:
            usage_limit_pause.forget_account()
        usage_limit_pause.note_hold(reset_at, from_usage=True)
        assert not usage_limit_pause.hold_in_force()

    @pytest.mark.parametrize("ahead", [True, False], ids=["reset-ahead", "reset-past"])
    @pytest.mark.parametrize("end", ["room", "sign-in"])
    def test_the_end_of_a_kiro_hold_wakes_the_waiting_work_once(self, monkeypatch, end, ahead):
        coordinator = MagicMock()
        monkeypatch.setattr("kiro_crew.taskq.dependency._current", coordinator)
        reset_at = time.time() + (900 if ahead else -1)
        usage_limit_pause.note_usage_windows([UsageWindowReading("w", 100.0, reset_at)])
        usage_limit_pause.note_hold(reset_at, from_usage=True)
        if end == "sign-in":
            usage_limit_pause.forget_account()
        coordinator.recovered.assert_not_called()
        for _ in range(3):
            if end == "room":
                usage_limit_pause.note_usage_windows([UsageWindowReading("w", 12.0, reset_at)])
            else:
                usage_limit_pause.note_account(("a", None))
        assert coordinator.recovered.call_count == ahead

    def test_a_limit_met_before_the_hold_ended_starts_no_new_one(self):
        reset_at = time.time() + 900
        usage_limit_pause.note_usage_windows([UsageWindowReading("w", 100.0, reset_at)])
        usage_limit_pause.note_hold(reset_at, from_usage=True)
        usage_limit_pause.request_usage_refresh()
        for used in (12.0, 100.0):
            usage_limit_pause.note_usage_windows([UsageWindowReading("w", used, reset_at)])
        assert not usage_limit_pause.hold_in_force()

    def test_one_notice_per_window(self):
        assert usage_limit_pause.first_notice(10_000.0)
        assert not usage_limit_pause.first_notice(10_030.0)
        assert usage_limit_pause.first_notice(28_000.0)


# ── Crew sub-agents and TaskRunner steps: the dependency adapter ─────────────


class TestDependencyAdapter:
    def test_a_limit_with_a_reset_waits_on_one_scope(self):
        exc = _limit()
        signal = acp_provider.classify(exc)
        assert signal is not None
        assert signal.kind == KIND_QUOTA_EXHAUSTED
        assert signal.dependency_scope == usage_limit_pause.SCOPE
        assert signal.retry_at == exc.usage_limit_reset_at
        assert not signal.terminal

    def test_a_monthly_limit_with_no_reset_stays_terminal(self):
        signal = acp_provider.classify(_limit(MONTHLY_NO_RESET))
        assert signal is not None and signal.kind == KIND_QUOTA_EXHAUSTED
        assert signal.terminal and signal.retry_at is None
        assert signal.dependency_scope != usage_limit_pause.SCOPE

    def test_a_kiro_limit_waits_for_the_spent_window_of_the_reading(self):
        exc = _limit(MONTHLY_NO_RESET)
        reset = time.time() + 3600
        usage_limit_pause.note_usage_windows([UsageWindowReading("5-hour limit", 100.0, reset)])
        signal = acp_provider.classify(exc)
        assert signal is not None and signal.kind == KIND_QUOTA_EXHAUSTED
        assert signal.dependency_scope == usage_limit_pause.SCOPE
        assert signal.retry_at == reset and not signal.terminal

    def test_a_throttle_429_is_unchanged(self):
        signal = acp_provider.classify(_throttle())
        assert signal is not None and signal.kind == KIND_RATE_LIMITED


class TestWorkflowCall:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("run_secs, waits", [(3600, False), (3 * 3600, True), (None, True)])
    async def test_a_call_waits_only_for_a_reset_inside_its_run(self, tmp_path, run_secs, waits):
        """A reset past the run's ceiling fails the call at once with the limit's own error:
        the wait could only end in the run's timeout, and the script's result with it."""
        from kiro_crew.taskq import model as m
        from kiro_crew.taskq.adapters.runner import RunnerAdmission, RunnerLane, workflow_task_id
        from kiro_crew.taskq.store import TaskStore
        from kiro_crew.workflows.agent_pool import admitted_agent_fn

        exc = _limit()  # resets in 2 hours

        async def agent_fn(prompt: str, opts: dict) -> str:
            raise exc

        store = TaskStore(tmp_path / "tasks.db", network_fs=False).open()
        row = workflow_task_id("wf", 1)
        try:
            admission = RunnerAdmission(store, lane=RunnerLane(1))
            fn = admitted_agent_fn(agent_fn, admission, run_id="wf", run_secs=run_secs)
            call = asyncio.ensure_future(fn("p", {}))
            if waits:
                await async_wait_until(lambda: store.state_of(row) == m.WAITING_DEPENDENCY)
                assert not call.done()
                call.cancel()
            with pytest.raises(asyncio.CancelledError if waits else AcpError):
                await await_until(call)
            await settle_store_writes(store)
            assert store.state_of(row) == (m.CANCELLED if waits else m.FAILED)
        finally:
            store.close()

    @pytest.mark.asyncio
    async def test_a_run_s_wait_for_its_slot_is_not_run_time(
        self, tmp_path, monkeypatch, runtime_fabric_on
    ):
        """A run of 3 hours that stood in line for 2: a limit that resets in 2 hours resets
        inside it, so its first step waits for the reset."""
        from kiro_crew import agent_budget
        from kiro_crew.taskq import model as m
        from kiro_crew.taskq.adapters.runner import RunnerAdmission, RunnerLane, workflow_task_id
        from kiro_crew.taskq.store import TaskStore
        from kiro_crew.workflows import agent_pool
        from kiro_crew.workflows.runner import WorkflowRunner

        clock = [time.monotonic()]
        monkeypatch.setattr(
            agent_pool, "time", SimpleNamespace(monotonic=lambda: clock[0], time=time.time)
        )

        async def in_line(*_a: Any, **_k: Any) -> None:
            clock[0] += 2 * 3600

        monkeypatch.setattr(agent_budget.AGENT_BUDGET, "acquire", in_line)
        monkeypatch.setattr(agent_budget.AGENT_BUDGET, "release", lambda _key: None)
        exc = _limit()  # resets in 2 hours

        async def agent_fn(prompt: str, opts: dict) -> str:
            raise exc

        store = TaskStore(tmp_path / "tasks.db", network_fs=False).open()
        try:
            admission = RunnerAdmission(store, lane=RunnerLane(1))
            ceiling = 3 * 3600  # never reached: the clock is the test's
            fn = agent_pool.admitted_agent_fn(agent_fn, admission, run_id="wf", run_secs=ceiling)
            source = (
                "META = {'name': 'one', 'description': 'one step'}\n"
                "async def workflow(ctx):\n    return await ctx.agent('p')\n"
            )
            runner = WorkflowRunner(agent_fn=fn, timeout_secs=ceiling)  # flake-ok: never waited
            run = asyncio.ensure_future(runner.run(source, run_id="wf", now="n"))
            row = workflow_task_id("wf", 1)
            await async_wait_until(
                lambda: run.done() or store.state_of(row) == m.WAITING_DEPENDENCY
            )
            assert not run.done()
            run.cancel()
            await asyncio.gather(run, return_exceptions=True)
            await settle_store_writes(store)
        finally:
            store.close()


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
    def test_one_limit_row_and_background_held(self):
        from kiro_crew.dashboard.chat_turn.recovery import _terminal_error_meta

        exc = _limit()
        meta = _terminal_error_meta(exc)
        assert meta is not None and meta["kind"] == "usage_limit" and "reset_at" in meta
        assert usage_limit_pause.hold_until() == exc.usage_limit_reset_at

    def test_with_no_known_reset_the_row_is_plain_and_nothing_is_held(self):
        from kiro_crew.dashboard.chat_turn.recovery import _terminal_error_meta

        exc = _limit(MONTHLY_NO_RESET)
        meta = _terminal_error_meta(exc)
        assert meta == {"kind": "usage_limit"}
        assert usage_limit_pause.hold_until() is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("handler", ["_on_acp_error_card", "_on_error"])
    async def test_a_cancel_during_the_usage_read_keeps_the_partial_reply(
        self, monkeypatch, handler
    ):
        from kiro_crew.dashboard import chat_runner

        order: list[str] = []

        async def keep(_turn: Any, _reason: str) -> None:
            order.append("reply kept")

        async def read(_exc: BaseException, timeout: float) -> None:
            order.append("usage read")
            raise asyncio.CancelledError

        monkeypatch.setattr(chat_runner, "_persist_partial_reply", keep)
        monkeypatch.setattr(usage_limit_pause, "resolve_reset", read)
        turn = MagicMock(_wake_cycle=None)
        with pytest.raises(asyncio.CancelledError):
            await getattr(chat_runner, handler)(turn, _limit(MONTHLY_NO_RESET))
        assert order == ["reply kept", "usage read"]

    @pytest.mark.parametrize("backend", ["kiro", "kas"])
    def test_background_one_liners_wait_while_held_on_a_kiro_harness(self, backend):
        from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS, ACP_BACKEND_KIRO
        from kiro_crew.agent_sdk.user_rate_limit_pause import user_rate_limit_pauses_background

        backend = {"kiro": ACP_BACKEND_KIRO, "kas": ACP_BACKEND_KAS}[backend]

        sessions = MagicMock()
        sessions._configured_bg_backend_raw = lambda: backend
        assert not user_rate_limit_pauses_background(sessions)
        usage_limit_pause.note_hold(time.time() + 3600)
        assert user_rate_limit_pauses_background(sessions)

    @pytest.mark.asyncio
    async def test_consolidation_dispatches_nothing_while_held(self):
        from kiro_crew.history_consolidation_pass import _call_llm
        from kiro_crew.history_consolidation_span import _ConsolidationNotDispatched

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
    def test_held_uncharged_and_one_bell_per_window(self):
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

    def test_the_held_job_is_not_due_until_the_reset(self):
        job = _job(last_run_ts=1_000.0)
        job.limit_hold_until = 1_000.0 + 3 * 3600
        assert job.failure_backoff_until(1_400.0) == job.limit_hold_until
        assert not is_due(job, 1_400.0)
        assert is_due(job, job.limit_hold_until + 1)
        assert job.failure_backoff_until(job.limit_hold_until + 1) is None
        job.record_success()
        assert job.limit_hold_until == 0.0

    def test_the_hold_always_applies_and_is_not_a_failure_streak(self):
        job = _job(last_run_ts=1_000.0)
        job.limit_hold_until = 1_000.0 + 3 * 3600
        assert job.failure_backoff_until(1_400.0) == job.limit_hold_until
        assert job.failure_backoff_until(1_400.0, hold=False) is None

    def test_the_board_does_not_report_a_hold_as_failures(self):
        from kiro_crew.cron_service.schedule import backoff_delaying_next_run, compute_next_run_ts

        now = time.time()
        job = _job(last_run_ts=now)
        job.limit_hold_until = now + 3 * 3600
        assert backoff_delaying_next_run(job, now=now) is None
        assert compute_next_run_ts(job, now) >= job.limit_hold_until

    def test_a_run_that_held_its_job_is_recorded_as_held(self):
        from kiro_crew.cron_service import execution

        exc = _limit()
        job = _job(last_run_ts=1_000.0)
        job.last_status = "error"
        with patch("kiro_crew.dashboard.cron_run_ending.inject_cron_run_ending_to_dashboard"):
            assert hold_for_usage_limit(job, exc, MagicMock()) is not None
        assert job.usage_limit_held_run is True
        _t, status, _r = execution.close_run(
            job, started_at=1_000.0, generation=1, being_cancelled=False
        )
        assert status == "held" and job.last_error_kind == USAGE_LIMIT_HELD_KIND

    def test_a_later_unrelated_failure_under_a_pending_hold_is_a_failure(self):
        from kiro_crew.cron_service import execution

        # An earlier run held the job; a manual run then fails for another reason.
        job = _job(last_run_ts=1_000.0)
        job.limit_hold_until = 1_000.0 + 3 * 3600
        job.last_status = "error"
        job.usage_limit_held_run = False
        _t, status, _r = execution.close_run(
            job, started_at=1_100.0, generation=1, being_cancelled=False
        )
        assert status == "failure"

    def test_a_deadline_after_the_hold_is_a_timeout_not_held(self, tmp_path):
        import asyncio
        import contextlib

        from kiro_crew import cron as cron_seams
        from kiro_crew.cron import CronService
        from kiro_crew.cron_service import execution
        from kiro_crew.testing.wait import finished

        svc = CronService(base_dir=tmp_path)
        job = _job(timeout_secs=1)  # flake-ok: the deadline is the value under test

        async def turn(run: CronJob) -> None:
            # The run met the limit and held its job, then its cleanup outlived the deadline.
            run.usage_limit_held_run = True
            run.last_status = "error"
            await asyncio.Event().wait()

        svc._on_job = turn
        with contextlib.ExitStack() as stack:
            for name in ("_pool_queue_allowance", "_gate_budget_allowance", "_vet_allowance"):
                stack.enter_context(patch.object(cron_seams, name, lambda job: 0))
            asyncio.run(finished(svc._execute_with_timeout(job), "the job's own deadline"))
        assert job.usage_limit_held_run is False
        _t, status, _r = execution.close_run(
            job, started_at=1_000.0, generation=1, being_cancelled=False
        )
        assert status == "failure"

    def test_the_schedule_row_names_the_wait_and_keeps_it_no_failure_after_the_reset(self):
        job = _job(last_run_ts=1_000.0)
        job.last_status = "error"
        job.last_error_kind = USAGE_LIMIT_HELD_KIND
        job.limit_hold_until = 5_000.0
        assert usage_limit_wait(job, 4_999.0) == (True, 5_000.0)
        # The reset passed and the next run has not run yet: still no failure.
        assert usage_limit_wait(job, 5_000.0) == (True, None)
        # Paused before the reset: still no failure, and no run time it will not keep.
        job.enabled = False
        assert usage_limit_wait(job, 4_999.0) == (True, None)
        job.enabled = True
        job.last_error_kind = ""
        assert usage_limit_wait(job, 4_999.0) == (False, None)

    def test_a_paused_job_waits_for_no_hold(self):
        job = _job(last_run_ts=1_000.0)
        job.limit_hold_until = 1_000.0 + 3600
        job.enabled = False
        assert job.failure_backoff_until(1_400.0) is None

    @pytest.mark.parametrize(
        "make",
        [lambda: _limit(MONTHLY_NO_RESET), _throttle, _other_limit],
        ids=["no-reset", "throttle", "other-limit"],
    )
    def test_otherwise_nothing_is_held(self, make):
        job = _job()
        assert hold_for_usage_limit(job, make(), MagicMock()) is None
        assert job.limit_hold_until == 0.0

    def test_a_command_job_is_not_held(self):
        job = _job(command="echo hi")
        assert hold_for_usage_limit(job, _limit(), MagicMock()) is None

    @pytest.mark.parametrize("one_shot", ["at", "delete_after_run"])
    def test_a_one_shot_is_not_held(self, one_shot):
        """A one-shot never runs again after a failed run, so it keeps its alert."""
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


class TestAHeldJobIsNoFailure:
    """Every reader that calls a stored ``error`` a failure leaves a held job out."""

    def _held(self) -> CronJob:
        return _job(
            last_run_ts=1_797_000_000.0,
            last_status="error",
            last_error="You have reached your usage limit.",
            last_error_kind=USAGE_LIMIT_HELD_KIND,
        )

    def test_the_doctor_and_cron_list_health(self):
        job = self._held()
        assert job.health() is None
        job.last_error_kind = ""
        assert job.health() == "error"
        job.auto_paused = True
        job.last_error_kind = USAGE_LIMIT_HELD_KIND
        assert job.health() == "auto_paused"
        # The dashboard's flag agrees, so its marks for that job stay.
        assert usage_limit_wait(job, 0.0) == (False, None)

    def test_the_run_counts_of_the_cost_audit(self):
        from kiro_crew.mcp_cron_list_render import _fold_runs

        rows = [{"status": s, "summary": s} for s in ("held", "success", "failure")]
        counts = _fold_runs(rows)
        assert (counts["runs"], counts["failures"]) == (1, 1)

    def test_the_channel_list(self):
        from kiro_crew.messaging.commands import _cron_list

        service = MagicMock(spec=["list_jobs"])
        service.list_jobs.return_value = [self._held()]
        text = _cron_list(service, {})
        assert "⏳" in text and "❌" not in text

    def test_the_diagnosis(self, tmp_path, monkeypatch):
        import json

        from kiro_crew import diagnose_probes as dp
        from kiro_crew.config.loader import config_dir

        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        record = {"id": "j", "name": "w", "last_status": "error"}
        store = config_dir() / "crons.json"
        for kind, status in ((USAGE_LIMIT_HELD_KIND, dp.OK), ("throttle", dp.PROBLEM)):
            store.write_text(json.dumps({"jobs": [{**record, "last_error_kind": kind}]}))
            assert dp.probe_cron_failing(MagicMock())["status"] == status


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
    async def test_two_jobs_one_bell_no_slack_no_charge(self):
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
    async def test_with_no_known_reset_the_alert_and_charge(self):
        orch = self._orchestrator()
        job = _job()
        await self._fail(orch, job, _limit(MONTHLY_NO_RESET))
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


class TestAccountChange:
    def test_forget_account_drops_the_windows_the_hold_and_the_pending_402(self):
        now = time.time()
        exc = _limit(MONTHLY_NO_RESET)  # a Kiro 402: it asks for a refresh
        exc.kiro_usage_limit = True
        usage_limit_pause.note_usage_windows(_windows(now))
        assert usage_limit_pause.hold_until(now) == now + 3600
        usage_limit_pause.request_usage_refresh()
        usage_limit_pause.forget_account()
        assert usage_limit_pause.hold_until(now) is None
        assert usage_limit_pause.limit_reset_at(exc, now) is None
        # The 402 before the switch lets no later reading start a hold.
        usage_limit_pause.note_usage_windows(_windows(now))
        assert usage_limit_pause.hold_until(now) is None


class TestLimitRefreshGates:
    @pytest.mark.asyncio
    async def test_a_read_follows_the_refresh_already_running(self, monkeypatch):
        """The dashboard's poll may refresh for the same 402: its single flight makes a
        second refresh read nothing, so the read waits for it to end, then reads."""
        from kiro_crew.dashboard import usage_limit_refresh
        from kiro_crew.dashboard.handlers import sessions

        fetched: list[bool] = []

        async def fetch(*, vault_owned: bool = False) -> None:
            fetched.append(vault_owned)

        async def vault() -> bool:
            return True

        polled = asyncio.Event()

        async def sleep(_secs: float) -> None:
            polled.set()
            await asyncio.wait({asyncio.ensure_future(running_ends.wait())})

        running_ends = asyncio.Event()
        monkeypatch.setattr(sessions, "_vault_owns_usage", vault)
        monkeypatch.setattr(sessions, "_fetch_usage_bg", fetch)
        monkeypatch.setattr(sessions, "_usage_fetching", True)
        monkeypatch.setattr(usage_limit_refresh, "_pause", sleep)
        read = asyncio.ensure_future(usage_limit_refresh._read(MagicMock()))
        await await_until(polled)
        assert fetched == []
        sessions._usage_fetching = False
        running_ends.set()
        await await_until(read)
        assert fetched == [True]

    def test_a_signed_out_kiro_cli_is_never_read(self):
        import asyncio
        from types import SimpleNamespace

        from kiro_crew.dashboard import usage_limit_refresh
        from kiro_crew.dashboard.handlers import sessions

        fetched: list[bool] = []

        async def fetch(*, vault_owned: bool = False) -> None:
            fetched.append(vault_owned)

        async def not_vault() -> bool:
            return False

        async def not_ready(service: object, *, max_age_secs: float) -> bool:
            return False

        with (
            patch.object(sessions, "_vault_owns_usage", not_vault),
            patch.object(sessions, "_whoami_skip_allowed", lambda: False),
            patch.object(sessions, "_fetch_usage_bg", fetch),
            patch("kiro_crew.dashboard.kiro_readiness.kiro_verified_ready", not_ready),
        ):
            asyncio.run(usage_limit_refresh._read(SimpleNamespace()))
        assert fetched == []
