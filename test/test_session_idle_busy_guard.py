"""Tests for the idle sweep's busy guard and the keepalive's ``last_used`` bump.

The defect these pin: ``_expire_idle`` called ``reset()`` with ``skip_if_busy``
left at its default of ``False``, so the periodic sweep could tear down a session
with a turn in flight. Its sibling ``_rss_threshold_check`` already skipped busy
sessions — the guard was simply omitted here.

Why it reached a long turn: ``last_used`` is only bumped by ``get_or_create()``,
which a dashboard turn calls exactly once, so a turn running longer than
``timeout_secs`` looks idle to the arithmetic. The orphaned-dashboard-slot branch
is worse — it ignores the clock entirely, so a closed tab could reap a live turn
immediately.

The ``wait`` tool's keepalive did not help: it refreshed only the ACP runtime's
activity clock (which feeds ``is_responsive()``), never the session's
``last_used`` that the sweep actually reads.

The user-visible symptom was "⟳ Connection lost — retrying…" partway through a
long turn, never "your session was reaped for idleness".
"""

from __future__ import annotations

import asyncio
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.config import KiroCrewConfig
from kiro_crew.session import SessionManager


@pytest.fixture
def cfg():
    c = KiroCrewConfig()
    c.session.timeout_secs = 2
    return c


def _mock_provider_factory():
    def factory(session_key=None, agent=None, channel_id=None, **kwargs):
        m = AsyncMock()
        m.start = AsyncMock()
        m.shutdown = AsyncMock()
        m.context_usage_pct = lambda: 0.0
        m.has_active_turn = lambda: False
        return m

    return factory


class TestIdleSweepBusyGuard:
    @pytest.mark.asyncio
    async def test_busy_session_is_not_reaped_when_it_looks_idle(self, cfg) -> None:
        """The regression: a long turn must survive the sweep.

        The permit is still held (no release()), so the session has a turn in
        flight even though ``last_used`` is backdated well past the timeout.
        """
        mgr = SessionManager(cfg, provider_factory=_mock_provider_factory())
        await mgr.get_or_create("dashboard:tab1")  # holds the permit
        async with mgr._lock:
            mgr._sessions["dashboard:tab1"].last_used = time.monotonic() - 10_000

        await mgr._expire_idle(timeout_secs=1)

        assert "dashboard:tab1" in mgr._sessions, "a session mid-turn was reaped as idle"
        mgr.release("dashboard:tab1")
        await mgr.close_all()

    @pytest.mark.asyncio
    async def test_busy_session_is_not_reaped_as_an_orphaned_tab(self, cfg) -> None:
        """The orphan branch ignores the clock, so it needs the guard too."""
        mgr = SessionManager(cfg, provider_factory=_mock_provider_factory())
        await mgr.get_or_create("dashboard:tab1")  # holds the permit
        mgr.set_active_dashboard_slots({"dashboard:tab2"})  # tab1 looks orphaned

        await mgr._expire_idle(9999)

        assert "dashboard:tab1" in mgr._sessions, "a live turn was reaped as an orphan"
        mgr.release("dashboard:tab1")
        await mgr.close_all()

    @pytest.mark.asyncio
    async def test_genuinely_idle_session_is_still_reaped(self, cfg) -> None:
        """The guard must not disable the sweep it protects."""
        mgr = SessionManager(cfg, provider_factory=_mock_provider_factory())
        await mgr.get_or_create("thread1")
        mgr.release("thread1")
        async with mgr._lock:
            mgr._sessions["thread1"].last_used = time.monotonic() - 10

        await mgr._expire_idle(timeout_secs=1)

        assert mgr.count == 0
        await mgr.close_all()

    @pytest.mark.asyncio
    async def test_reset_is_asked_to_skip_busy_sessions(self, cfg) -> None:
        """Closes the collect→reset race: a turn may start after the lock drops.

        The race is staged for real: a turn takes the permit after the sweep
        collected the session and before its reset runs.
        """
        mgr = SessionManager(cfg, provider_factory=_mock_provider_factory())
        await mgr.get_or_create("thread1")
        mgr.release("thread1")
        async with mgr._lock:
            mgr._sessions["thread1"].last_used = time.monotonic() - 10
        real_reset = mgr.reset

        async def _a_turn_starts_first(key, **kwargs):
            await mgr._sessions[key].semaphore.acquire()
            return await real_reset(key, **kwargs)

        mgr.reset = _a_turn_starts_first  # type: ignore[method-assign]

        await mgr._expire_idle(timeout_secs=1)

        assert "thread1" in mgr._sessions, "a turn that started after collect was reaped"
        mgr.release("thread1")
        await mgr.close_all()


class TestIdleExpiredSeam:
    @pytest.mark.asyncio
    async def test_an_idle_reset_tells_on_idle_expired_and_an_orphan_reap_does_not(
        self, cfg
    ) -> None:
        """Only a reset on the idle clock is reported."""
        mgr = SessionManager(cfg, provider_factory=_mock_provider_factory())
        told: list[str] = []
        mgr.on_idle_expired = told.append
        for key in ("dashboard:idle", "dashboard:closed"):
            await mgr.get_or_create(key)
            mgr.release(key)
        mgr.set_active_dashboard_slots({"dashboard:idle", "dashboard:closed"})
        mgr.set_active_dashboard_slots({"dashboard:idle"})  # its tab closed
        async with mgr._lock:
            mgr._sessions["dashboard:idle"].last_used = time.monotonic() - 10_000

        await mgr._expire_idle(3600)

        assert mgr.count == 0
        assert told == ["dashboard:idle"]
        await mgr.close_all()

    @pytest.mark.asyncio
    async def test_a_raising_on_idle_expired_does_not_stop_the_sweep(self, cfg) -> None:
        mgr = SessionManager(cfg, provider_factory=_mock_provider_factory())

        told: list[str] = []

        def _boom(key: str) -> None:
            told.append(key)
            raise RuntimeError("the chat could not be told")

        mgr.on_idle_expired = _boom
        for key in ("thread1", "thread2"):
            await mgr.get_or_create(key)
            mgr.release(key)
            async with mgr._lock:
                mgr._sessions[key].last_used = time.monotonic() - 10_000

        await mgr._expire_idle(3600)

        assert mgr.count == 0
        assert sorted(told) == ["thread1", "thread2"]
        await mgr.close_all()


class TestTouchLastUsed:
    @pytest.mark.asyncio
    async def test_touch_advances_last_used(self, cfg) -> None:
        mgr = SessionManager(cfg, provider_factory=_mock_provider_factory())
        await mgr.get_or_create("thread1")
        mgr.release("thread1")
        async with mgr._lock:
            mgr._sessions["thread1"].last_used = time.monotonic() - 10_000

        assert mgr.touch("thread1") is True

        await mgr._expire_idle(timeout_secs=1)
        assert "thread1" in mgr._sessions, "touch() did not protect the session"
        await mgr.close_all()

    @pytest.mark.asyncio
    async def test_touch_reports_a_missing_session(self, cfg) -> None:
        mgr = SessionManager(cfg, provider_factory=_mock_provider_factory())
        assert mgr.touch("nope") is False
        await mgr.close_all()


class TestKeepaliveHandler:
    @pytest.mark.asyncio
    async def test_keepalive_touches_last_used_as_well_as_the_acp_clock(self) -> None:
        """Without this, a session blocking in `wait` still ages toward reaping."""
        from kiro_crew.dashboard.handlers.sessions import api_session_keepalive

        provider = MagicMock()
        sessions = MagicMock()
        sessions.get_provider = MagicMock(return_value=provider)
        sessions.touch = MagicMock(return_value=True)
        request = MagicMock()
        request.app = {"state": MagicMock(sessions=sessions)}
        request.headers = {"X-Session-Key": "dashboard:tab1"}

        resp = await api_session_keepalive(request)

        assert resp.status == 200
        provider.touch_activity.assert_called_once()
        sessions.touch.assert_called_once_with("dashboard:tab1")

    @pytest.mark.asyncio
    async def test_keepalive_still_succeeds_when_touch_is_absent(self) -> None:
        """Older session managers / test stubs must not 500 the keepalive."""
        from kiro_crew.dashboard.handlers.sessions import api_session_keepalive

        sessions = MagicMock(spec=["get_provider"])
        sessions.get_provider = MagicMock(return_value=MagicMock())
        request = MagicMock()
        request.app = {"state": MagicMock(sessions=sessions)}
        request.headers = {"X-Session-Key": "dashboard:tab1"}

        resp = await api_session_keepalive(request)

        assert resp.status == 200


class TestActivityClockSeparation:
    """The runtime activity clock and ``last_used`` answer different questions.

    ``touch_activity()`` refreshes the ACP child's ``_last_activity``, which
    ``is_responsive()`` reads to decide whether that process has gone silent.
    ``_expire_idle`` reads ``last_used``. Both directions are pinned so a change
    cannot quietly point the sweep at responsiveness: a live-but-quiet runtime
    would then never be reaped, and a session doing work over a slow runtime
    would be reaped while it is still wanted.
    """

    @pytest.mark.asyncio
    async def test_fresh_runtime_activity_does_not_protect_a_released_session(self, cfg) -> None:
        """A quiet session is reaped even while its runtime reports responsive."""
        mgr = SessionManager(cfg, provider_factory=_mock_provider_factory())
        await mgr.get_or_create("thread1")
        mgr.release("thread1")
        provider = mgr._sessions["thread1"].provider
        provider._last_activity = time.monotonic()
        provider.is_responsive = lambda stale_threshold=600.0: True
        async with mgr._lock:
            mgr._sessions["thread1"].last_used = time.monotonic() - 10_000

        await mgr._expire_idle(timeout_secs=1)

        assert mgr.count == 0, "the runtime activity clock kept a quiet session alive"
        await mgr.close_all()

    @pytest.mark.asyncio
    async def test_a_silent_runtime_does_not_reap_a_session_that_is_not_idle(self, cfg) -> None:
        """A fresh ``last_used`` survives, whatever the runtime clock says.

        The stall watchdog owns the silent-runtime case and cancels the turn;
        the idle sweep must not also act on it, or one slow runtime costs the
        session its whole conversation.
        """
        mgr = SessionManager(cfg, provider_factory=_mock_provider_factory())
        await mgr.get_or_create("thread1")
        mgr.release("thread1")
        provider = mgr._sessions["thread1"].provider
        provider._last_activity = time.monotonic() - 10_000
        provider.is_responsive = lambda stale_threshold=600.0: False

        await mgr._expire_idle(timeout_secs=1)

        assert "thread1" in mgr._sessions, "the idle sweep reaped on the responsiveness clock"
        await mgr.close_all()


#: The sweep's idle limits for these tests, against ``last_used`` aged 10,000 s:
#: one the session is past, one it is inside.
_PAST_IT = 1
_INSIDE_IT = 100_000


class TestIdleSweepKeepsATurnWaitingToStart:
    """A session whose turn is admitted but has not yet taken it is not idle.

    The turn waits for its claim (the agent budget, a start lane) before it takes
    the session's semaphore, so the semaphore is free and ``last_used`` is old.
    The owner's ``turn_waiting`` names such a key; once the turn ends by any path
    it stops naming it, and the sweep then expires the session at the same limit.
    The runtime fabric's: off the sweep asks no probe, as on main.
    """

    @pytest.fixture(autouse=True)
    def _fabric(self, runtime_fabric_on) -> None:
        return None

    @staticmethod
    async def _aged(cfg) -> SessionManager:
        mgr = SessionManager(cfg, provider_factory=_mock_provider_factory())
        await mgr.get_or_create("dashboard:tab1")
        mgr.release("dashboard:tab1")
        async with mgr._lock:
            mgr._sessions["dashboard:tab1"].last_used = time.monotonic() - 10_000
        return mgr

    @pytest.mark.asyncio
    async def test_a_waiting_turn_keeps_its_session_and_writes_no_row(self, cfg) -> None:
        mgr = await self._aged(cfg)
        mgr.turn_waiting = lambda key: key == "dashboard:tab1"
        mgr.on_idle_expired = MagicMock()

        await mgr._expire_idle(_PAST_IT)

        assert "dashboard:tab1" in mgr._sessions, "a session whose turn waits to start was reaped"
        mgr.on_idle_expired.assert_not_called()
        await mgr.close_all()

    @pytest.mark.asyncio
    async def test_after_the_turn_ends_the_session_expires_at_the_same_limit(self, cfg) -> None:
        mgr = await self._aged(cfg)
        waiting = {"dashboard:tab1"}
        mgr.turn_waiting = lambda key: key in waiting
        await mgr._expire_idle(_PAST_IT)
        assert "dashboard:tab1" in mgr._sessions

        waiting.clear()  # the turn ended: its marker is cleared
        await mgr._expire_idle(_PAST_IT)

        assert "dashboard:tab1" not in mgr._sessions
        await mgr.close_all()

    @pytest.mark.asyncio
    async def test_a_session_inside_its_limit_is_kept_whether_or_not_a_turn_waits(
        self, cfg
    ) -> None:
        mgr = SessionManager(cfg, provider_factory=_mock_provider_factory())
        await mgr.get_or_create("dashboard:tab1")
        mgr.release("dashboard:tab1")
        mgr.turn_waiting = lambda key: False

        await mgr._expire_idle(_INSIDE_IT)

        assert "dashboard:tab1" in mgr._sessions
        await mgr.close_all()

    @pytest.mark.asyncio
    async def test_a_running_turn_is_kept_as_before(self, cfg) -> None:
        mgr = SessionManager(cfg, provider_factory=_mock_provider_factory())
        await mgr.get_or_create("dashboard:tab1")  # holds the permit
        async with mgr._lock:
            mgr._sessions["dashboard:tab1"].last_used = time.monotonic() - 10_000
        mgr.turn_waiting = lambda key: False

        await mgr._expire_idle(_PAST_IT)

        assert "dashboard:tab1" in mgr._sessions
        mgr.release("dashboard:tab1")
        await mgr.close_all()


# -- A real dashboard turn waiting in the agent-budget line -----------------------------


async def _a_turn_waiting_in_the_line(tmp_path, monkeypatch, name: str):
    """A dashboard state whose ``get_or_create`` waits on a width-1 agent budget held
    by another turn, a slot, and that slot's real ``_run_chat`` task waiting in the
    line. The idle sweep's seam is the real ``session_events._turn_waiting``."""
    from chat_test_helpers import _make_state

    from kiro_crew.agent_budget import PRIORITY_BACKGROUND, AgentBudget
    from kiro_crew.dashboard.chat_runner import _run_chat
    from kiro_crew.dashboard.state_parts import session_events
    from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
    from kiro_crew.testing.wait import async_wait_until

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    budget = AgentBudget(read_free=lambda: 1, floor=0, cap_enabled=lambda: False)
    assert budget.limit() == 1
    state = _make_state(tmp_path)
    client = MagicMock()
    client.shutdown = AsyncMock()

    async def _complete(_msg):
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="ok")
        yield LLMEvent(kind=EVENT_COMPLETE)

    client.stream = _complete
    client.stream_command = _complete
    client.context_usage_pct = MagicMock(return_value=1.0)

    async def _get_or_create(key, *_a, **_kw):
        await budget.acquire(key, priority=PRIORITY_BACKGROUND)
        return client, False, False

    state.sessions.get_or_create = _get_or_create
    state.sessions.release = lambda key, *_a, **_kw: budget.release(key)
    state.sessions.reset = AsyncMock()
    state.sessions.set_approval_policy = MagicMock()
    state.sessions.check_context_usage = MagicMock()
    state.sessions.get_slack_link = MagicMock(return_value=(None, None))
    state.sessions.record_failure = AsyncMock()
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    state.is_yolo_active = MagicMock(return_value=False)
    state._background_tasks = set()
    session_events.wire_session_recycle_callback(state)

    await budget.acquire("dashboard:holder", priority=PRIORITY_BACKGROUND)
    slot = state.get_or_create_slot(name)
    slot.append("user", "hello", "msg msg-u")
    turn = asyncio.create_task(_run_chat(state, slot, "seed"))
    slot.task = turn  # as the dispatchers set it
    await async_wait_until(
        lambda: budget._waiters or turn.done(), describe=lambda: f"done={turn.done()}"
    )
    assert budget._waiters and not turn.done(), "the turn never waited in the line"
    return state, slot, turn, budget


async def _aged_session(cfg, key: str, turn_waiting) -> SessionManager:
    """A released session under *key*, aged past any idle limit, swept through *turn_waiting*."""
    mgr = SessionManager(cfg, provider_factory=_mock_provider_factory())
    await mgr.get_or_create(key)
    mgr.release(key)
    async with mgr._lock:
        mgr._sessions[key].last_used = time.monotonic() - 10_000
    mgr.turn_waiting = turn_waiting
    return mgr


@pytest.mark.usefixtures("runtime_fabric_on", "budget_reads_planted_memory")
@pytest.mark.asyncio
async def test_a_real_turn_waiting_in_the_line_keeps_its_session_until_it_ends(
    runtime_fabric_on, cfg, tmp_path, monkeypatch
):
    from kiro_crew.testing.wait import finished

    state, slot, turn, budget = await _a_turn_waiting_in_the_line(tmp_path, monkeypatch, "b-1")
    key = "dashboard:b-1"
    assert slot._active_turn_session_key == key
    mgr = await _aged_session(cfg, key, state.sessions.turn_waiting)
    mgr.on_idle_expired = MagicMock()

    await mgr._expire_idle(_PAST_IT)
    assert key in mgr._sessions, "a session whose turn waits in the line was expired"
    mgr.on_idle_expired.assert_not_called()

    budget.release("dashboard:holder")  # the line moves: the turn runs and ends
    await finished(turn, "the waiting turn")
    assert slot._active_turn_session_key == ""
    async with mgr._lock:
        mgr._sessions[key].last_used = time.monotonic() - 10_000
    await mgr._expire_idle(_PAST_IT)
    assert key not in mgr._sessions, "the session was kept after its turn ended"
    await mgr.close_all()
    budget._reset_for_tests()


@pytest.mark.usefixtures("runtime_fabric_on", "budget_reads_planted_memory")
@pytest.mark.asyncio
async def test_a_turn_cancelled_in_the_line_whose_teardown_raises_keeps_no_session(
    runtime_fabric_on, cfg, tmp_path, monkeypatch
):
    """A teardown step that raises before the release leaves the admission marker set;
    the turn is over, so the sweep must still expire its session."""
    from kiro_crew.dashboard import chat_runner

    real_close = chat_runner._turn_close_crew_log
    raised = []

    async def _raise_once(turn):
        if not raised:
            raised.append(True)
            raise RuntimeError("a teardown step raised")
        return await real_close(turn)

    monkeypatch.setattr(chat_runner, "_turn_close_crew_log", _raise_once)
    state, slot, turn, budget = await _a_turn_waiting_in_the_line(tmp_path, monkeypatch, "c-2")
    key = "dashboard:c-2"
    turn.cancel()
    with pytest.raises(BaseException):
        await turn
    assert raised and slot._active_turn_session_key == key  # the marker was stranded
    mgr = await _aged_session(cfg, key, state.sessions.turn_waiting)

    await mgr._expire_idle(_PAST_IT)

    assert key not in mgr._sessions, "a stranded marker kept its session for ever"
    await mgr.close_all()
    budget._reset_for_tests()


@pytest.mark.asyncio
async def test_the_scan_skips_a_waiting_turn_without_a_line_per_sweep(
    runtime_fabric_on, cfg, caplog
) -> None:
    """The scan itself leaves a waiting session out, so a sweep over many waiting
    sessions writes no "left running" line for each of them."""
    import logging

    mgr = await _aged_session(cfg, "dashboard:tab1", lambda key: key == "dashboard:tab1")

    with caplog.at_level(logging.INFO, logger="kiro_crew.session"):
        await mgr._expire_idle(_PAST_IT)

    assert "dashboard:tab1" in mgr._sessions
    assert not [r for r in caplog.records if "mid-sweep" in r.getMessage()]
    await mgr.close_all()


@pytest.mark.asyncio
async def test_the_recheck_keeps_a_turn_admitted_after_the_scan(runtime_fabric_on, cfg) -> None:
    """A turn admitted while the sweep's awaits ran: the scan saw no turn, the check
    right before the act sees it."""
    asked: list[str] = []

    def _admitted_after_the_scan(key: str) -> bool:
        asked.append(key)
        return len(asked) > 1

    mgr = await _aged_session(cfg, "dashboard:tab1", _admitted_after_the_scan)

    await mgr._expire_idle(_PAST_IT)

    assert len(asked) == 2  # the scan, then the check before the act
    assert "dashboard:tab1" in mgr._sessions
    await mgr.close_all()


@pytest.mark.asyncio
async def test_off_the_sweep_asks_no_turn_probe_and_expires_as_main(cfg, monkeypatch) -> None:
    """With the runtime fabric off a released, aged session expires whatever the probe says."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    mgr = await TestIdleSweepKeepsATurnWaitingToStart._aged(cfg)
    mgr.turn_waiting = lambda key: pytest.fail("off the sweep asks no probe")
    await mgr._expire_idle(_PAST_IT)
    assert "dashboard:tab1" not in mgr._sessions
    await mgr.close_all()


@pytest.mark.parametrize(("fabric", "wired"), [("0", False), ("1", True)])
def test_the_dashboard_wires_the_turn_probe_only_on(tmp_path, monkeypatch, fabric, wired) -> None:
    from chat_test_helpers import _make_state

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", fabric)
    state = _make_state(tmp_path)
    state.sessions.turn_waiting = None
    state.wire_session_recycle_callback()
    assert (state.sessions.turn_waiting is not None) is wired
