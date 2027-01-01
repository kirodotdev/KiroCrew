"""Monitoring-loop stop/finish notices ride their own ``system.monitor`` channel.

A separate channel from ``system.agent``, which carries the notes agents write
when a human must decide something, lets a user mute the "watch finished"
notices alone. These tests pin the split end to end: the channel is registered and
mutable, both gateway producers (structured monitor and legacy loop) land on
it with their legacy ``kind`` unchanged, muting it leaves ``system.agent``
alone, and the Settings channel listing shows it.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from kiro_crew.autonudge import MONITOR_TERMINAL_REASON, NudgeLoop
from kiro_crew.dashboard.handlers.messaging import api_notification_channels
from kiro_crew.dashboard.notification_coordinator import unread_count
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.events.mcp_source import ID_PREFIX
from kiro_crew.monitoring.models import MonitorCreationSurface, MonitorOutcome, MonitorState
from kiro_crew.notifications.bus import (
    MONITOR_CHANNEL,
    SYSTEM_CHANNELS,
    NotificationValidationError,
    payload_from_legacy,
)
from kiro_crew.notifications.settings import PROTECTED_CHANNELS
from kiro_crew.slack.gateway import GatewayOrchestrator
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


def _make_state(monkeypatch, tmp_path) -> DashboardState:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.notifications.settings.config_dir", lambda: tmp_path)
    return DashboardState(
        sessions=MagicMock(count=0),
        crons=MagicMock(),
        lessons=MagicMock(),
        start_time=0.0,
    )


def _orch(state: DashboardState) -> SimpleNamespace:
    # What _notify_nudge_expired reads.
    meta = GatewayOrchestrator._notif_meta
    return SimpleNamespace(dashboard_state=state, _notif_meta=meta, autonudge_svc=MagicMock())


def _merged_monitor_loop() -> NudgeLoop:
    loop = NudgeLoop(id="monitor-1", slot_key="chat-1-1700000000", message="")
    loop.active = False
    loop.monitor = MonitorState(
        kind="github_pull_request",
        target="https://github.com/acme/widgets/pull/7",
        objective="review_ready",
        created_ts=1.0,
        outcome=MonitorOutcome.SUCCESS,
        stopped_at=2.0,
        stopped_reason="pull_request_merged",
    )
    return loop


def _signed_out_monitor_loop(reason: str = "provider_authentication") -> NudgeLoop:
    loop = _merged_monitor_loop()
    assert loop.monitor is not None
    loop.monitor.outcome, loop.monitor.stopped_reason = MonitorOutcome.BLOCKED, reason
    return loop


@pytest.mark.parametrize(
    "reason,said",
    [
        ("provider_setup", "sign in with `gh auth login`, then restart the monitor."),
        ("provider_authentication", "Restore its credentials before restarting."),
        (
            "provider_authorization",
            "If you use self-managed GitLab, also check the allowed hosts setting.",
        ),
        ("provider_not_found", "Check the address and your access before restarting."),
        ("pull_request_closed", ""),
    ],
)
def test_a_watch_without_its_signed_in_tool_says_so_in_its_chat(
    monkeypatch, tmp_path, reason, said
) -> None:
    state, loop = _make_state(monkeypatch, tmp_path), _signed_out_monitor_loop(reason)
    slot = state.get_or_create_slot(loop.slot_key)
    assert GatewayOrchestrator._notify_nudge_expired(_orch(state), loop) is True
    bell = state._notification_log[-1]
    assert loop.monitor is not None and loop.monitor.target in bell["body"]
    rows = [(row["role"], row["content"]) for row in slot.messages]
    words = bell["body"].removesuffix(f"\n\n{loop.monitor.target}")
    assert rows == ([("notice", f"Warning: {bell['title']}. {words}")] if said else [])
    assert words.endswith(said)


@pytest.mark.asyncio
@pytest.mark.parametrize("twice", [True, False])
async def test_a_watch_that_stops_during_a_reply_is_told_below_it(
    monkeypatch, tmp_path, twice
) -> None:
    state, loop = _make_state(monkeypatch, tmp_path), _signed_out_monitor_loop()
    slot = state.get_or_create_slot(loop.slot_key)
    reply_over = asyncio.Event()

    async def turn(more: bool) -> None:
        await reply_over.wait()
        slot.append("assistant", "the whole reply", "msg msg-a")
        slot.task = asyncio.ensure_future(turn(False)) if more else None

    slot.task = asyncio.ensure_future(turn(twice))
    try:
        assert GatewayOrchestrator._notify_nudge_expired(_orch(state), loop) is True
        assert list(slot.messages) == [] and slot._deferred_notes == []  # the hold is saved
    finally:
        reply_over.set()
        await asyncio.wait_for(asyncio.gather(*state._background_tasks), FALLBACK_TIMEOUT_SECS)
    rows = [row["role"] for row in slot.messages]
    assert rows == ["assistant"] * (1 + twice) + ["notice"]


@pytest.mark.asyncio
@pytest.mark.parametrize("gone", ["", "chat", "watch"])
async def test_a_stopped_watch_waits_for_a_held_recovery(monkeypatch, tmp_path, gone) -> None:
    state, loop = _make_state(monkeypatch, tmp_path), _signed_out_monitor_loop()
    slot = state.get_or_create_slot(loop.slot_key)
    slot._queue.append({"kind": "recovery"})
    orch = _orch(state)
    assert GatewayOrchestrator._notify_nudge_expired(orch, loop) is True
    assert list(slot.messages) == []
    slot._queue.clear()
    if gone == "chat":
        state._slots.pop(slot.key)
    elif gone == "watch":  # Restart was pressed
        orch.autonudge_svc.get_by_id.return_value = None
    await asyncio.wait_for(asyncio.gather(*state._background_tasks), FALLBACK_TIMEOUT_SECS)
    assert len(slot.messages) == (not gone)


@pytest.mark.parametrize("why", ["rows on disk", "MCP events", "Slack", "Bitbucket"])
def test_a_chat_that_gets_no_line_leaves_the_stop_to_the_bell(monkeypatch, tmp_path, why) -> None:
    state, loop = _make_state(monkeypatch, tmp_path), _signed_out_monitor_loop()
    slot = state.get_or_create_slot(loop.slot_key)
    assert loop.monitor is not None
    if why == "MCP events":
        loop.id = f"{ID_PREFIX}0123456789ab"
    elif why == "rows on disk":
        slot._lazy_window = MagicMock()
    elif why == "Slack":
        loop.monitor.creation_surface = MonitorCreationSurface.CHANNEL
    else:
        loop.monitor.kind = "bitbucket_pull_request"
    assert GatewayOrchestrator._notify_nudge_expired(_orch(state), loop) is True
    assert len(state._notification_log) == 1
    if why == "rows on disk":
        assert slot._lazy_window.mock_calls == [] and slot.window_pending
        slot._lazy_window = None
    assert list(slot.messages) == []


def _closed_monitor_loop() -> NudgeLoop:
    loop = _merged_monitor_loop()
    assert loop.monitor is not None
    loop.monitor.outcome = MonitorOutcome.BLOCKED
    loop.monitor.stopped_reason = "pull_request_closed"
    return loop


def _gated_legacy_loop(outcome: MonitorOutcome) -> NudgeLoop:
    """A gated prompt loop whose pull-request watch settled on *outcome*."""
    return NudgeLoop(
        id="loop-gated",
        slot_key="chat-9-1700000000",
        message="watch https://github.com/acme/widgets/pull/7 until it merges",
        max_cycles=24,
        cycle_count=3,
        stopped_reason=MONITOR_TERMINAL_REASON,
        gate=True,
        monitor=MonitorState(
            kind="github_pull_request",
            target="https://github.com/acme/widgets/pull/7",
            objective="watch until it merges",
            created_ts=1.0,
            outcome=outcome,
            stopped_at=2.0,
        ),
    )


def _merged_legacy_loop() -> NudgeLoop:
    return _gated_legacy_loop(MonitorOutcome.SUCCESS)


def _closed_legacy_loop() -> NudgeLoop:
    return _gated_legacy_loop(MonitorOutcome.BLOCKED)


def _capped_legacy_loop() -> NudgeLoop:
    return NudgeLoop(
        id="loop-x",
        slot_key="chat-7-1700000000",
        message="babysit the PR",
        idle_secs=300,
        max_cycles=24,
        cycle_count=24,
    )


class TestChannelRegistration:
    def test_monitor_channel_is_a_system_channel_with_the_agent_default(self):
        # Same default as system.agent, so nothing changes until the user acts.
        assert MONITOR_CHANNEL == "system.monitor"
        assert SYSTEM_CHANNELS[MONITOR_CHANNEL] == SYSTEM_CHANNELS["system.agent"]

    def test_monitor_channel_is_not_protected(self, monkeypatch, tmp_path):
        assert MONITOR_CHANNEL not in PROTECTED_CHANNELS
        state = _make_state(monkeypatch, tmp_path)
        state.notification_channel_settings.update(MONITOR_CHANNEL, muted=True, priority="passive")
        assert state.notification_channel_settings.get(MONITOR_CHANNEL) == {
            "muted": True,
            "priority": "passive",
        }


class TestLegacyChannelOverride:
    def test_channel_override_keeps_the_legacy_kind(self):
        payload = payload_from_legacy("agent", "t", "b", channel=MONITOR_CHANNEL)
        assert payload.channel == MONITOR_CHANNEL
        assert payload.kind == "agent"

    def test_no_override_still_maps_kind_to_its_channel(self):
        assert payload_from_legacy("agent", "t", "b").channel == "system.agent"

    @pytest.mark.parametrize("channel", ["system.nope", "someapp.alerts", ""])
    def test_override_must_name_a_system_channel(self, channel):
        with pytest.raises(NotificationValidationError):
            payload_from_legacy("agent", "t", "b", channel=channel)


class TestGatewayNoticesLandOnMonitorChannel:
    @pytest.mark.parametrize(
        ("make_loop", "priority"),
        [
            # A merge needs nothing from the user: feed only, no bell.
            (_merged_monitor_loop, "passive"),
            (_merged_legacy_loop, "passive"),
            (_closed_monitor_loop, SYSTEM_CHANNELS[MONITOR_CHANNEL]),
            (_closed_legacy_loop, SYSTEM_CHANNELS[MONITOR_CHANNEL]),
            (_capped_legacy_loop, SYSTEM_CHANNELS[MONITOR_CHANNEL]),
        ],
    )
    def test_notice_lands_on_system_monitor_with_kind_agent(
        self, monkeypatch, tmp_path, make_loop, priority
    ):
        state = _make_state(monkeypatch, tmp_path)
        assert GatewayOrchestrator._notify_nudge_expired(_orch(state), make_loop()) is True
        [note] = state._notification_log
        assert note["channel"] == MONITOR_CHANNEL
        assert note["kind"] == "agent"  # feed badge and per-kind sound unchanged
        assert note["priority"] == priority
        assert unread_count(state._notification_log) == (0 if priority == "passive" else 1)

    def test_muting_monitor_silences_notices_but_not_agent_notes(self, monkeypatch, tmp_path):
        state = _make_state(monkeypatch, tmp_path)
        state.notification_channel_settings.update(MONITOR_CHANNEL, muted=True)

        GatewayOrchestrator._notify_nudge_expired(_orch(state), _merged_monitor_loop())
        GatewayOrchestrator._notify_nudge_expired(_orch(state), _capped_legacy_loop())
        state.notify("agent", "PR #1 parked: needs your call", "Decide the design question.")

        monitor_notes = [n for n in state._notification_log if n["channel"] == MONITOR_CHANNEL]
        [agent_note] = [n for n in state._notification_log if n["channel"] == "system.agent"]
        assert len(monitor_notes) == 2
        assert all(n["silenced"] is True and n["priority"] == "passive" for n in monitor_notes)
        assert "silenced" not in agent_note
        assert agent_note["priority"] == "default"
        assert unread_count(state._notification_log) == 1  # only the agent note counts

    def test_muting_agent_no_longer_silences_monitor_notices(self, monkeypatch, tmp_path):
        state = _make_state(monkeypatch, tmp_path)
        state.notification_channel_settings.update("system.agent", muted=True)
        GatewayOrchestrator._notify_nudge_expired(_orch(state), _merged_monitor_loop())
        [note] = state._notification_log
        assert "silenced" not in note


class TestSettingsListing:
    @pytest.mark.asyncio
    async def test_channels_endpoint_lists_monitor_as_mutable(self, monkeypatch, tmp_path):
        state = _make_state(monkeypatch, tmp_path)
        request = MagicMock()
        request.app = {"state": state}
        resp = await api_notification_channels(request)
        channels = {c["channel"]: c for c in json.loads(resp.body)["channels"]}
        entry = channels[MONITOR_CHANNEL]
        assert entry["source"] == "system"
        assert entry["registered"] is True
        assert entry["protected"] is False
        assert entry["default_priority"] == "default"


class TestApprovalHoldNotice:
    def test_held_notice_lands_on_system_monitor_and_names_the_resume(self, monkeypatch, tmp_path):
        state = _make_state(monkeypatch, tmp_path)
        loop = NudgeLoop(
            id="loop-h", slot_key="chat-7-1700000000", message="patrol", cycle_count=47
        )
        loop.approval_stalled = True
        assert GatewayOrchestrator._notify_nudge_held(_orch(state), loop) is True
        [note] = state._notification_log
        assert note["channel"] == MONITOR_CHANNEL
        assert note["kind"] == "agent"
        assert "paused" in note["title"].lower()
        assert "Play" in note["body"] and "cycle 47" in note["body"]

    def test_held_notice_without_a_dashboard_is_a_no_op(self):
        loop = NudgeLoop(id="loop-h", slot_key="chat-7-1700000000", message="patrol")
        orch = SimpleNamespace(dashboard_state=None, _notif_meta=GatewayOrchestrator._notif_meta)
        assert GatewayOrchestrator._notify_nudge_held(orch, loop) is False
