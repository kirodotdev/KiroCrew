"""A timed-out session start against the adaptive controller's two-signal cut.

One ``session/new`` that runs out its whole budget is the slowest start of a quiet
window and its attributable timeout at once, and a subagent whose own start timed out
then fails with that same timeout. These cases drive the real controller with a fake
manager and clock: one such start is one signal and holds both caps, while two
distinct timeouts in one window still cut. A run whose session start failed pairs only
with the start whose sample id it kept, and every start path keeps it.
"""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_adaptive_controller import FakeGate, FakeManager, _controller

from kiro_crew.acp.runtime import AcpSessionStartTimeout
from kiro_crew.adaptive.controller import AdaptiveController
from kiro_crew.adaptive.policy import ACTION_DECREASE, ACTION_HOLD
from kiro_crew.adaptive.signals import SIGNAL_START_LATENCY, SIGNAL_TIMEOUTS
from kiro_crew.subagent import RunEventCoordinator
from kiro_crew.subagent_manager import turn_session

#: The error a subagent run ends with when its own ``session/new`` timed out.
_START_TIMED_OUT = "RuntimeError: start_timeout: Request session/new timed out after 90s"
_TIMED_OUT = "Request session/new timed out after 90s"


def _record_timed_out_start(ctl: AdaptiveController, key: str = "acp:session/new") -> int:
    """One ``session/new`` that ran out its whole 90 s budget, recorded as the runtime does."""
    return ctl.record_start(
        90_000.0,
        ok=False,
        attributable_timeout=True,  # flake-ok: a yes/no flag for a timed-out start, not a wait
        key=key,
    )


def _failed_while_starting(sample: int = 0, **fields: Any) -> SimpleNamespace:
    """A run that ended with its start timeout before it had a session or a stream."""
    run = SimpleNamespace(
        done=True,
        error=_START_TIMED_OUT,
        stalled=False,
        _first_stream_started=None,
        _timed_out_start_sample=sample,
    )
    for name, value in fields.items():
        setattr(run, name, value)
    return run


class _Collector:
    """A ``StartCollector`` for a timed-out ``session/new``: settled with *outcome*, or
    still holding the request."""

    def __init__(self, outcome: str, *, settled: bool = True) -> None:
        self.outcome = outcome
        self.req_id = 7
        self.timeout = 1.0 if settled else 3600.0
        self.session_id = "late-session"
        self.settled = asyncio.Event()
        if settled:
            self.settled.set()


def _start_timeout(sample: int, collector: _Collector | None = None) -> AcpSessionStartTimeout:
    return AcpSessionStartTimeout(_TIMED_OUT, collector=collector, start_sample=sample)


def _starting_run(**fields: Any) -> SimpleNamespace:
    """A subagent run on its way into ``acquire_session``, as ``_run_inner`` leaves it."""
    run = SimpleNamespace(
        id="sub-1",
        parent_session_key="parent",
        done=False,
        error="",
        stalled=False,
        _first_stream_started=None,
        _timed_out_start_sample=0,
    )
    for name, value in fields.items():
        setattr(run, name, value)
    return run


def _coordinator() -> SimpleNamespace:
    """The ``RunEventCoordinator`` ``acquire_session`` takes, over a mock manager whose
    late-start wait is the real one (bound to ``kiro_crew.subagent``'s globals)."""
    manager = MagicMock()
    manager._ensure_dedicated_start_priced = AsyncMock()
    manager._is_cc_provider = MagicMock(return_value=False)
    manager._fire_event = AsyncMock()
    coordinator = SimpleNamespace(_manager=manager)
    manager._await_late_start = functools.partial(
        RunEventCoordinator._await_late_start_impl, coordinator
    )
    return coordinator


async def _acquire(coordinator: SimpleNamespace, run: SimpleNamespace, *, shared: bool) -> Any:
    return await turn_session.acquire_session(
        coordinator,
        run,
        "subagent:sub-1",
        "kirocrew",
        parent_policy="auto",
        extra_kwargs={},
        use_session_sharing=shared,
    )


@pytest.fixture()
def start_helpers(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """The session re-checks ``acquire_session`` reads off ``kiro_crew.subagent``, the
    recovery ladder, the MCP wait and the backend guard checks, all inert."""
    import kiro_crew.subagent as sa
    from kiro_crew import subagent_backend_guards as guards
    from kiro_crew.recovery import ladder

    async def keep(client: Any, *_a: Any, **_k: Any) -> Any:
        return client

    async def reproject(_sessions: Any, _key: str, _agent: str, claimed: Any, _claim: Any) -> Any:
        return claimed

    monkeypatch.setattr(sa, "replace_stale_shared_session", keep)
    monkeypatch.setattr(sa, "invalidate_stale_kas_session", AsyncMock())
    monkeypatch.setattr(sa, "reproject_claimed_session", reproject)
    monkeypatch.setattr(ladder, "default_ladder", MagicMock)
    monkeypatch.setattr(turn_session, "wait_for_declared_mcp", AsyncMock())
    monkeypatch.setattr(guards, "planned_dedicated_backend", AsyncMock(return_value=None))
    monkeypatch.setattr(guards, "planned_host_backend", MagicMock(return_value=None))
    monkeypatch.setattr(guards, "check_started", AsyncMock())
    return monkeypatch


def _shared(coordinator: SimpleNamespace, run: SimpleNamespace, sample: int, _mp: Any) -> bool:
    """The shared runtime's ``session/new`` times out and nothing owns its answer."""
    coordinator._manager._create_shared_session = AsyncMock(side_effect=_start_timeout(sample))
    return True


def _shared_torn_down(
    coordinator: SimpleNamespace, run: SimpleNamespace, sample: int, _mp: Any
) -> bool:
    """The late answer was bound to the run, then torn down when its adoption failed."""
    run._session_id = "late-session"
    coordinator._manager._create_shared_session = AsyncMock(
        side_effect=_start_timeout(sample, _Collector("torn_down"))
    )
    return True


def _replacement_shared(
    coordinator: SimpleNamespace, run: SimpleNamespace, sample: int, mp: pytest.MonkeyPatch
) -> bool:
    """The first shared session was stale, and its replacement's ``session/new`` times out."""
    import kiro_crew.subagent as sa

    run._session_id = "stale-session"
    coordinator._manager._create_shared_session = AsyncMock(return_value=MagicMock())

    async def replacement_timed_out(*_a: Any, **_k: Any) -> Any:
        raise _start_timeout(sample)

    mp.setattr(sa, "replace_stale_shared_session", replacement_timed_out)
    return True


def _fallback_dedicated(
    coordinator: SimpleNamespace, run: SimpleNamespace, sample: int, _mp: Any
) -> bool:
    """The shared runtime is gone, and the dedicated process's ``session/new`` times out."""
    manager = coordinator._manager
    manager._create_shared_session = AsyncMock(side_effect=RuntimeError("shared runtime exited"))
    manager._sessions.get_or_create = AsyncMock(side_effect=_start_timeout(sample))
    return True


def _dedicated(coordinator: SimpleNamespace, run: SimpleNamespace, sample: int, _mp: Any) -> bool:
    coordinator._manager._sessions.get_or_create = AsyncMock(side_effect=_start_timeout(sample))
    return False


def _dedicated_wrapped(
    coordinator: SimpleNamespace, run: SimpleNamespace, sample: int, _mp: Any
) -> bool:
    """The provider raises its own error from the timeout, as ``AcpProvider.start`` does."""

    async def provider_start(*_a: Any, **_k: Any) -> Any:
        try:
            raise _start_timeout(sample)
        except AcpSessionStartTimeout as exc:
            raise RuntimeError(f"the session did not start: {exc}") from exc

    coordinator._manager._sessions.get_or_create = provider_start
    return False


_START_PATHS: list[Callable[..., bool]] = [
    _shared,
    _shared_torn_down,
    _replacement_shared,
    _fallback_dedicated,
    _dedicated,
    _dedicated_wrapped,
]


class TestTimedOutStarts:
    @pytest.mark.asyncio
    async def test_one_timed_out_start_on_an_idle_gateway_keeps_both_caps(self) -> None:
        """A start that runs out its whole budget is the slowest in a quiet
        window and the only one finished, so it reads as a slow start AND a
        timeout rate of 1.0. It is still one start: one signal, no cut."""
        mgr = FakeManager(user_max=20)
        gate = FakeGate()
        ctl, clock = _controller(mgr, gate)
        await ctl.tick()
        clock.advance(31.0)
        _record_timed_out_start(ctl)
        clock.advance(1.0)
        d = await ctl.tick()
        assert d.action == ACTION_HOLD, (d.signals, d.reason)
        assert set(d.signals) == {SIGNAL_START_LATENCY}
        assert (mgr.effective, gate.gate.capacity) == (20, 4)

    @pytest.mark.asyncio
    async def test_one_timed_out_start_among_four_fast_ones_keeps_the_exec_cap(self) -> None:
        mgr = FakeManager(user_max=20)
        ctl, clock = _controller(mgr)
        await ctl.tick()
        clock.advance(5.0)
        for _ in range(4):
            ctl.record_start(5_000.0, ok=True, key="acp:session/new")
        _record_timed_out_start(ctl)
        clock.advance(1.0)
        d = await ctl.tick()
        assert d.action == ACTION_HOLD, (d.signals, d.reason)
        assert set(d.signals) == {SIGNAL_START_LATENCY}
        assert mgr.effective == 20

    def test_record_start_hands_out_a_new_sample_id_each_time(self) -> None:
        ctl, _clock = _controller(FakeManager(user_max=20))
        ids = [ctl.record_start(1_000.0, ok=True), _record_timed_out_start(ctl)]
        ids.append(_record_timed_out_start(ctl))
        assert ids == sorted(set(ids)) and ids[0] > 0

    @pytest.mark.asyncio
    async def test_a_run_that_fails_at_its_timed_out_start_counts_once(self) -> None:
        """A subagent whose ``session/new`` timed out ends with that timeout as its
        error before any stream event, and it kept that start's sample id. The
        start and the run's failure are one timeout, so both caps hold."""
        mgr = FakeManager(user_max=20)
        gate = FakeGate()
        ctl, clock = _controller(mgr, gate)
        await ctl.tick()
        clock.advance(31.0)
        mgr._agents["sub-1"] = _failed_while_starting(_record_timed_out_start(ctl))
        clock.advance(1.0)
        d = await ctl.tick()
        assert d.action == ACTION_HOLD, (d.signals, d.reason)
        assert set(d.signals) == {SIGNAL_START_LATENCY}
        assert ctl._samples[-1].attributable_timeouts == 1
        assert (mgr.effective, gate.gate.capacity) == (20, 4)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("start_path", _START_PATHS, ids=lambda path: path.__name__[1:])
    async def test_one_timed_out_start_counts_once_on_every_start_path(
        self, start_helpers: pytest.MonkeyPatch, start_path: Callable[..., bool]
    ) -> None:
        """End to end from the timeout error: whichever path the run's session start
        took, ``acquire_session`` keeps the error's sample id on the run, and the run's
        failure counts once with it, so both caps hold."""
        mgr = FakeManager(user_max=20)
        gate = FakeGate()
        ctl, clock = _controller(mgr, gate)
        await ctl.tick()
        clock.advance(31.0)
        sample = _record_timed_out_start(ctl)
        coordinator, run = _coordinator(), _starting_run()
        shared = start_path(coordinator, run, sample, start_helpers)
        with pytest.raises(Exception, match="timed out") as caught:
            await _acquire(coordinator, run, shared=shared)
        assert run._timed_out_start_sample == sample
        run.done, run.error = True, f"{type(caught.value).__name__}: {caught.value}"
        mgr._agents["sub-1"] = run
        clock.advance(1.0)
        d = await ctl.tick()
        assert ctl._samples[-1].attributable_timeouts == 1
        assert d.action == ACTION_HOLD, (d.signals, d.reason)
        assert (mgr.effective, gate.gate.capacity) == (20, 4)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "streamed", [False, True], ids=["before-it-streams", "after-it-streamed"]
    )
    async def test_a_run_whose_late_session_was_adopted_keeps_no_id(
        self, start_helpers: pytest.MonkeyPatch, streamed: bool
    ) -> None:
        """The start timed out and its late answer was adopted, so the session start
        did not fail: the run keeps no id, and its later failure is a second timeout."""
        mgr = FakeManager(user_max=20)
        ctl, clock = _controller(mgr)
        await ctl.tick()
        clock.advance(31.0)
        coordinator, run = _coordinator(), _starting_run(_late_start_provider=MagicMock())
        coordinator._manager._create_shared_session = AsyncMock(
            side_effect=_start_timeout(_record_timed_out_start(ctl), _Collector("adopted"))
        )
        await _acquire(coordinator, run, shared=True)
        assert run._timed_out_start_sample == 0
        run._session_id = "late-session"
        run._first_stream_started = 950.0 if streamed else None
        run.done, run.error = True, "Timed out after 30 minutes"
        mgr._agents["sub-1"] = run
        clock.advance(1.0)
        d = await ctl.tick()
        assert ctl._samples[-1].attributable_timeouts == 2
        assert d.action == ACTION_DECREASE, (d.signals, d.reason)
        assert set(d.signals) == {SIGNAL_START_LATENCY, SIGNAL_TIMEOUTS}

    @pytest.mark.asyncio
    async def test_a_run_cancelled_while_it_waits_for_its_late_answer_counts_once(
        self, start_helpers: pytest.MonkeyPatch
    ) -> None:
        """The run's deadline ends it while its timed-out start's collector still holds
        the request: the run failed with that start, so the two count once."""
        mgr = FakeManager(user_max=20)
        ctl, clock = _controller(mgr)
        await ctl.tick()
        clock.advance(31.0)
        sample = _record_timed_out_start(ctl)
        coordinator, run = _coordinator(), _starting_run()
        coordinator._manager._create_shared_session = AsyncMock(
            side_effect=_start_timeout(sample, _Collector("", settled=False))
        )
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(_acquire(coordinator, run, shared=True), timeout=0.05)
        assert run._timed_out_start_sample == sample
        run.done, run.error = True, "Timed out after 30 minutes"
        mgr._agents["sub-1"] = run
        clock.advance(1.0)
        d = await ctl.tick()
        assert ctl._samples[-1].attributable_timeouts == 1
        assert d.action == ACTION_HOLD, (d.signals, d.reason)

    @pytest.mark.asyncio
    async def test_a_run_without_its_own_timed_out_start_is_a_second_timeout(self) -> None:
        """A chat's start timed out while a different run, which kept no sample id
        (its own start went through, or it is a continuation or a later attempt),
        failed while starting: two timeouts, so the caps cut."""
        mgr = FakeManager(user_max=20)
        ctl, clock = _controller(mgr)
        await ctl.tick()
        clock.advance(31.0)
        _record_timed_out_start(ctl)
        mgr._agents["sub-1"] = _failed_while_starting(
            error="RuntimeError: start_timeout: scope admission timed out"
        )
        clock.advance(1.0)
        d = await ctl.tick()
        assert d.action == ACTION_DECREASE, (d.signals, d.reason)
        assert set(d.signals) == {SIGNAL_START_LATENCY, SIGNAL_TIMEOUTS}
        assert ctl._samples[-1].attributable_timeouts == 2
        assert mgr.effective == 10

    @pytest.mark.asyncio
    async def test_a_run_pairs_only_with_the_start_whose_id_it_kept(self) -> None:
        """Two subagents' starts timed out and one of the runs failed: its failure
        pairs with its own start and the other start is still a timeout."""
        mgr = FakeManager(user_max=20)
        ctl, clock = _controller(mgr)
        await ctl.tick()
        clock.advance(31.0)
        first = _record_timed_out_start(ctl)
        _record_timed_out_start(ctl)
        mgr._agents["sub-1"] = _failed_while_starting(first)
        clock.advance(1.0)
        d = await ctl.tick()
        assert ctl._samples[-1].attributable_timeouts == 2
        assert d.action == ACTION_DECREASE, (d.signals, d.reason)

    @pytest.mark.asyncio
    async def test_two_runs_finishing_in_one_tick_each_keep_their_own_start(self) -> None:
        """Between two samples an original run finishes and its continuation times
        out at its own start and fails while starting: one timeout, so the caps hold."""
        mgr = FakeManager(user_max=20)
        ctl, clock = _controller(mgr)
        await ctl.tick()
        mgr._agents["orig"] = SimpleNamespace(
            done=True, error="", stalled=False, _first_stream_started=950.0, _session_id="s1"
        )
        clock.advance(120.0)
        mgr._agents["cont"] = _failed_while_starting(
            _record_timed_out_start(ctl), conversation_key="subagent:orig"
        )
        clock.advance(1.0)
        d = await ctl.tick()
        assert ctl._samples[-1].attributable_timeouts == 1
        assert d.action == ACTION_HOLD, (d.signals, d.reason)

    @pytest.mark.asyncio
    async def test_one_run_with_two_timed_out_starts_is_still_two_timeouts(self) -> None:
        """A run whose start and retry both timed out keeps the retry's id, so its
        failure pairs with the retry and the first start stays a timeout."""
        mgr = FakeManager(user_max=20)
        ctl, clock = _controller(mgr)
        await ctl.tick()
        clock.advance(20.0)
        _record_timed_out_start(ctl)
        clock.advance(20.0)
        mgr._agents["sub-1"] = _failed_while_starting(_record_timed_out_start(ctl))
        clock.advance(1.0)
        d = await ctl.tick()
        assert ctl._samples[-1].attributable_timeouts == 2
        assert d.action == ACTION_DECREASE, (d.signals, d.reason)

    @pytest.mark.asyncio
    async def test_a_failure_after_its_start_left_the_window_counts_on_its_own(self) -> None:
        """The run's own timed-out start is 61 s old when the run is seen failing, so
        the failure counts on its own, beside a chat's timed-out start: two."""
        mgr = FakeManager(user_max=20)
        ctl, clock = _controller(mgr)
        await ctl.tick()
        clock.advance(1.0)
        sample = _record_timed_out_start(ctl)
        clock.advance(61.0)
        _record_timed_out_start(ctl)
        mgr._agents["sub-1"] = _failed_while_starting(sample)
        d = await ctl.tick()
        assert ctl._samples[-1].attributable_timeouts == 2
        assert d.action == ACTION_DECREASE, (d.signals, d.reason)

    @pytest.mark.asyncio
    async def test_a_paired_failure_counts_on_its_own_after_its_start_leaves(self) -> None:
        """The run failed 5 s after its own timed-out start, so the two counted once.
        Once the start has left the window the failure is still in it, and counts
        beside a chat's new timed-out start."""
        mgr = FakeManager(user_max=20)
        ctl, clock = _controller(mgr)
        await ctl.tick()
        clock.advance(1.0)
        sample = _record_timed_out_start(ctl)
        clock.advance(5.0)
        mgr._agents["sub-1"] = _failed_while_starting(sample)
        await ctl.tick()
        assert ctl._samples[-1].attributable_timeouts == 1
        clock.advance(56.0)
        _record_timed_out_start(ctl)
        d = await ctl.tick()
        assert ctl._samples[-1].attributable_timeouts == 2
        assert d.action == ACTION_DECREASE, (d.signals, d.reason)

    @pytest.mark.asyncio
    async def test_two_timed_out_starts_in_one_window_still_cut(self) -> None:
        mgr = FakeManager(user_max=20)
        gate = FakeGate()
        ctl, clock = _controller(mgr, gate)
        await ctl.tick()
        clock.advance(31.0)
        _record_timed_out_start(ctl)
        clock.advance(30.0)
        _record_timed_out_start(ctl)
        clock.advance(1.0)
        d = await ctl.tick()
        assert d.action == ACTION_DECREASE, (d.signals, d.reason)
        assert set(d.signals) == {SIGNAL_START_LATENCY, SIGNAL_TIMEOUTS}
        assert (mgr.effective, gate.gate.capacity) == (10, 2)

    @pytest.mark.asyncio
    async def test_ten_starts_with_four_timing_out_still_cut_ten_six_four(self) -> None:
        """The policy's shaped descent, fed through ``record_start``: the six
        starts that succeeded are running, so the cut stops at them."""
        mgr = FakeManager(user_max=10)
        ctl, clock = _controller(mgr)
        await ctl.tick()
        caps = [mgr.effective]
        key = "acp:session/new"
        for running, timed_out in ((6, 4), (4, 2)):
            clock.advance(61.0)
            mgr.running_count = running
            for _ in range(running):
                ctl.record_start(2_000.0, ok=True, key=key)
            for _ in range(timed_out):
                _record_timed_out_start(ctl, key=key)
            d = await ctl.tick()
            assert d.action == ACTION_DECREASE, (d.signals, d.reason)
            assert {SIGNAL_START_LATENCY, SIGNAL_TIMEOUTS} <= set(d.signals)
            caps.append(mgr.effective)
        assert caps == [10, 6, 4]
