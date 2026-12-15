"""Pre-warmed chat sessions under low memory.

Two rules. A pre-warm is admitted only when the host stays out of the critical
band once that session is up, so the re-probe after registration does not end
what was just started. And the resource-pressure sample ends idle pre-warms beyond
the posture's allowance, oldest first; after that no more pre-warms start than
that allowance until memory has read ample for ``PREWARM_REARM_HOLD_SECS``.
Every reading is injected.
"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from eager_spawn_helpers import (  # noqa: F401 -- fixtures are used by name
    _bindings,
    _cfg,
    _isolate_armed_registry,
    _mock_state,
    _pin_prewarm_allowance,
)

from kiro_crew import resource_status
from kiro_crew.dashboard import chat_runner, prewarm_pressure
from kiro_crew.dashboard.chat_runner import _eager_spawn
from kiro_crew.dashboard.prewarm_pressure import PREWARM_REARM_HOLD_SECS, PrewarmHold
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.notifications import resource_pressure
from kiro_crew.notifications.bus import NotificationBus
from kiro_crew.notifications.resource_pressure import ResourcePressureNotifier
from kiro_crew.resource_status import (
    POSTURE_AMPLE,
    POSTURE_CRITICAL,
    POSTURE_TIGHT,
    POSTURE_UNKNOWN,
    ResourceStatus,
)
from kiro_crew.testing.wait import await_until


@pytest.fixture(autouse=True)
def _no_slice_io(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(resource_pressure, "check_agents_slice_pressure", lambda: None)
    _floor_monkeypatch.setattr(resource_pressure, "reclaim_agents_slice_page_cache", lambda: None)


def _cfg_thresholds() -> SimpleNamespace:
    return SimpleNamespace(
        agent=SimpleNamespace(resource_pressure_gb=4.0, resource_critical_gb=2.0)
    )


def _status(posture: str, gb: float) -> ResourceStatus:
    return ResourceStatus(
        available_gb=gb,
        cpu_count=8,
        load_per_cpu=0.5,
        posture=posture,
        pressure_gb=4.0,
        critical_gb=2.0,
    )


async def _spawn(state, slot) -> None:
    with (
        patch.object(chat_runner.KiroCrewConfig, "load", _cfg(True)),
        patch.object(chat_runner, "resolve_agent_bindings", return_value=_bindings()),
    ):
        await _eager_spawn(state, slot)


class TestStartCost:
    def test_a_start_that_would_take_the_host_critical_has_no_allowance(self):
        # 2.3 GB free reads tight now; with the start's own 0.5 GB taken off it
        # reads critical, so the host has no room for that start.
        cfg = _cfg_thresholds()
        assert resource_status.prewarm_allowance(2.3, cfg) == 1
        assert (
            resource_status.prewarm_allowance(
                2.3, cfg, start_cost_gb=resource_status.PREWARM_START_COST_GB
            )
            == 0
        )

    def test_an_unreadable_host_keeps_the_fixed_cap(self):
        cfg = _cfg_thresholds()
        assert (
            resource_status.prewarm_allowance(-1.0, cfg, start_cost_gb=0.5)
            == resource_status.PREWARM_MAX_LIVE
        )

    @pytest.mark.asyncio
    async def test_no_spawn_when_the_start_itself_would_be_ended(self, monkeypatch):
        monkeypatch.setattr(chat_runner, "_prewarm_allowance", lambda: 1)
        monkeypatch.setattr(chat_runner, "_prewarm_start_allowance", lambda: 0)
        # Older than any signal, so an admission at allowance 1 would evict it.
        chat_runner._armed_prefetches["dashboard:old"] = None
        slot = _ChatSlot("t1")
        state = _mock_state(slot)
        await _spawn(state, slot)
        state.sessions.get_or_create.assert_not_awaited()
        # The pre-warm already live is not ended for a start that never happened.
        state.sessions.remove_if_unclaimed.assert_not_awaited()
        assert "dashboard:old" in chat_runner._armed_prefetches

    @pytest.mark.asyncio
    async def test_room_is_made_before_the_spawn_on_the_after_start_allowance(self, monkeypatch):
        # Ample now (3), tight once started (1): the old pre-warm is ended BEFORE
        # the new one spawns, so the population never passes one during the start.
        readings = iter([3, 1])
        monkeypatch.setattr(chat_runner, "_prewarm_allowance", lambda: next(readings))
        monkeypatch.setattr(chat_runner, "_prewarm_start_allowance", lambda: 1)
        chat_runner._armed_prefetches["dashboard:old"] = None
        slot = _ChatSlot("t1")
        state = _mock_state(slot)

        async def _create(*_a, **_k):
            assert "dashboard:old" not in chat_runner._armed_prefetches
            state.sessions.remove_if_unclaimed.assert_awaited_once_with("dashboard:old")
            return (MagicMock(), True, False)

        state.sessions.get_or_create = AsyncMock(side_effect=_create)
        await _spawn(state, slot)
        state.sessions.get_or_create.assert_awaited_once()
        assert list(chat_runner._armed_prefetches) == [
            state.sessions.get_or_create.await_args.args[0]
        ]

    @pytest.mark.asyncio
    async def test_a_start_the_re_probe_ends_arms_the_hold(self, monkeypatch):
        # The cost estimate fell short: the re-probe reads critical and ends the
        # new session. The next chat open must not repeat that start.
        readings = iter([1, 0])
        monkeypatch.setattr(chat_runner, "_prewarm_allowance", lambda: next(readings))
        monkeypatch.setattr(chat_runner, "_prewarm_start_allowance", lambda: 1)
        slot = _ChatSlot("t1")
        state = _mock_state(slot)
        state.prewarm_hold = PrewarmHold(lambda: 0.0)
        await _spawn(state, slot)
        state.sessions.get_or_create.assert_awaited_once()
        assert state.prewarm_hold.cap() == 0


class TestPressureTrim:
    @pytest.mark.asyncio
    async def test_ends_the_oldest_beyond_the_allowance_and_counts_them(self):
        sessions = SimpleNamespace(remove_if_unclaimed=AsyncMock(return_value=True))
        for i in range(3):
            chat_runner._armed_prefetches[f"dashboard:k{i}"] = float(i + 1)
        ended = await chat_runner.trim_prefetches_for_pressure(sessions, 1)
        assert ended == 2
        assert [c.args[0] for c in sessions.remove_if_unclaimed.await_args_list] == [
            "dashboard:k0",
            "dashboard:k1",
        ]
        assert list(chat_runner._armed_prefetches) == ["dashboard:k2"]

    @pytest.mark.asyncio
    async def test_a_claimed_session_is_not_counted_as_ended(self):
        # remove_if_unclaimed refuses a claimed chat, a running turn and one with
        # children; such an entry only leaves the accounting.
        sessions = SimpleNamespace(remove_if_unclaimed=AsyncMock(return_value=False))
        chat_runner._armed_prefetches["dashboard:claimed"] = 1.0
        assert await chat_runner.trim_prefetches_for_pressure(sessions, 0) == 0

    def test_the_sample_trims_to_the_postures_allowance_and_holds_at_it(self):
        sessions = SimpleNamespace(remove_if_unclaimed=AsyncMock(return_value=True))
        notifier = SimpleNamespace(prewarm_pressure=None)
        state = SimpleNamespace(resource_pressure_notifier=notifier, sessions=sessions)
        prewarm_pressure.wire_prewarm_pressure(state)
        for i in range(3):
            chat_runner._armed_prefetches[f"dashboard:k{i}"] = float(i + 1)

        async def scenario() -> None:
            # Ample: three live is within the allowance, so no trim starts.
            assert notifier.prewarm_pressure(_status(POSTURE_AMPLE, 40.0)) is None
            trim = notifier.prewarm_pressure(_status(POSTURE_TIGHT, 3.0))
            await await_until(trim, what="the tight trim")
            assert list(chat_runner._armed_prefetches) == ["dashboard:k2"]
            assert state.prewarm_hold.cap() == 1
            trim = notifier.prewarm_pressure(_status(POSTURE_CRITICAL, 1.5))
            await await_until(trim, what="the critical trim")

        asyncio.run(scenario())
        assert chat_runner._armed_prefetches == {}
        assert state.prewarm_hold.cap() == 0

    def test_only_an_unbroken_ample_run_releases_the_hold(self):
        clock = [0.0]
        hold = PrewarmHold(lambda: clock[0])
        hold.note_trim(0)
        hold.note_posture(POSTURE_AMPLE)  # the run starts at t=0
        clock[0] = PREWARM_REARM_HOLD_SECS - 1
        hold.note_posture(POSTURE_AMPLE)
        assert hold.cap() == 0
        hold.note_posture(POSTURE_TIGHT)  # one dip restarts the run
        clock[0] += 1
        hold.note_posture(POSTURE_AMPLE)
        clock[0] += PREWARM_REARM_HOLD_SECS
        hold.note_posture(POSTURE_UNKNOWN)  # an unreadable probe changes nothing
        assert hold.cap() == 0  # the clock alone never releases it
        hold.note_posture(POSTURE_AMPLE)
        assert hold.cap() is None

    @pytest.mark.asyncio
    async def test_a_hold_at_zero_stops_a_new_prewarm(self, caplog):
        slot = _ChatSlot("t1")
        state = _mock_state(slot)
        state.prewarm_hold = PrewarmHold(lambda: 0.0)
        await _spawn(state, slot)
        state.sessions.get_or_create.assert_awaited_once()  # not held: it spawns
        chat_runner._armed_prefetches.clear()
        state = _mock_state(slot)
        state.prewarm_hold = PrewarmHold(lambda: 0.0)
        state.prewarm_hold.note_trim(0)
        with caplog.at_level(logging.INFO):
            await _spawn(state, slot)
        state.sessions.get_or_create.assert_not_awaited()
        assert "no room for another pre-warmed session" in caplog.text

    @pytest.mark.asyncio
    async def test_a_hold_at_one_still_lets_the_prewarm_follow_the_open_chat(self):
        chat_runner._armed_prefetches["dashboard:old"] = None
        slot = _ChatSlot("t1")
        state = _mock_state(slot)
        state.prewarm_hold = PrewarmHold(lambda: 0.0)
        state.prewarm_hold.note_trim(1)
        await _spawn(state, slot)
        state.sessions.remove_if_unclaimed.assert_awaited_once_with("dashboard:old")
        state.sessions.get_or_create.assert_awaited_once()

    def test_the_notifier_hands_every_sample_to_the_hook(self):
        clock = [0.0]
        statuses = [_status(POSTURE_AMPLE, 40.0), _status(POSTURE_CRITICAL, 1.5)]
        notifier = ResourcePressureNotifier(
            NotificationBus(sink=lambda note: None),
            probe_fn=lambda: statuses.pop(0),
            clock=lambda: clock[0],
            disk_fn=lambda: (POSTURE_AMPLE, "", None),
            on_posture_change=lambda: None,
            psi_fn=lambda: None,
            view_stall_fn=lambda: None,
            sharing_hint_fn=lambda: None,
        )
        seen: list[str] = []
        notifier.prewarm_pressure = lambda status: seen.append(status.decision_posture)

        async def scenario() -> None:
            await notifier.maybe_sample()
            clock[0] = 40.0
            await notifier.maybe_sample()

        asyncio.run(scenario())
        assert seen == [POSTURE_AMPLE, POSTURE_CRITICAL]
