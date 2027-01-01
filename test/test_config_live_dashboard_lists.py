"""Three ``dashboard`` list settings apply with no restart.

``idle_slot_sweep_days`` is read by the hourly sweep at each pass,
``restore_window_minutes`` by the channel reconciler at each pass and by the
per-message surfacing hook, and ``surface_channel_sessions`` starts or stops the
channel reconciler through the dashboard's applier. Driven the way the watcher
drives a subscriber, with a hand-built ``ConfigChange``, and the loops with a
stand-in pass that ends them, so no test waits on a timer.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew.config.live import ConfigChange
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.schema import requires_restart
from kiro_crew.testing.wait import await_until, finished

_NAME = "dashboard.chat_list_surfacing"


def _snapshot(cfg: KiroCrewConfig):
    return patch("kiro_crew.config.live.snapshot", return_value=cfg)


class _Stop(BaseException):
    """Ends a loop under test after the pass it inspected."""


@pytest.mark.asyncio
async def test_dashboard_idle_slot_sweep_days_applies_without_restart(monkeypatch) -> None:
    from kiro_crew.dashboard import slot_retention

    assert not requires_restart("dashboard.idle_slot_sweep_days")
    seen: list[int] = []

    async def _sweep(state, idle_days):
        seen.append(idle_days)
        raise _Stop

    monkeypatch.setattr(slot_retention, "SWEEP_INTERVAL_SECS", 0)
    monkeypatch.setattr(slot_retention, "sweep_idle_slots", _sweep)
    cfg = KiroCrewConfig()
    cfg.dashboard.idle_slot_sweep_days = 3
    with _snapshot(cfg), pytest.raises(_Stop):
        # The boot value is 7; the pass takes the value the config holds now.
        await finished(slot_retention.idle_slot_sweep_loop(object(), 7), "the sweep loop")
    assert seen == [3]


@pytest.mark.asyncio
async def test_the_sweep_keeps_its_boot_value_before_the_watcher_primes(monkeypatch) -> None:
    from kiro_crew.dashboard import slot_retention

    seen: list[int] = []

    async def _sweep(state, idle_days):
        seen.append(idle_days)
        raise _Stop

    monkeypatch.setattr(slot_retention, "SWEEP_INTERVAL_SECS", 0)
    monkeypatch.setattr(slot_retention, "sweep_idle_slots", _sweep)
    with patch("kiro_crew.config.live.snapshot", return_value=None), pytest.raises(_Stop):
        await finished(slot_retention.idle_slot_sweep_loop(object(), 7), "the sweep loop")
    assert seen == [7]


@pytest.mark.asyncio
async def test_a_discarded_dashboard_section_keeps_the_boot_values(monkeypatch) -> None:
    """Its defaults are not the owner's: a "never" read back as the default would archive."""
    from kiro_crew.dashboard import channel_slots, slot_retention

    seen: list[int] = []

    async def _sweep(state, idle_days):
        seen.append(idle_days)
        raise _Stop

    monkeypatch.setattr(slot_retention, "SWEEP_INTERVAL_SECS", 0)
    monkeypatch.setattr(slot_retention, "sweep_idle_slots", _sweep)
    discarded = KiroCrewConfig()
    discarded._degraded_sections = frozenset({"dashboard"})
    boot = KiroCrewConfig().dashboard
    with _snapshot(discarded), pytest.raises(_Stop):
        await finished(slot_retention.idle_slot_sweep_loop(object(), 0), "the sweep loop")
    assert seen == [0]
    with _snapshot(discarded):
        assert channel_slots.live_dashboard(boot) is boot


@pytest.mark.asyncio
async def test_a_repaired_config_applies_though_the_loader_remembers_its_tear(monkeypatch) -> None:
    """The loader keeps a whole-file tear for the life of the process; its sections hold."""
    from kiro_crew.config.loader import DEGRADED_WHOLE_CONFIG
    from kiro_crew.dashboard import channel_slots, slot_retention

    seen: list[int] = []

    async def _sweep(state, idle_days):
        seen.append(idle_days)
        raise _Stop

    monkeypatch.setattr(slot_retention, "SWEEP_INTERVAL_SECS", 0)
    monkeypatch.setattr(slot_retention, "sweep_idle_slots", _sweep)
    repaired = KiroCrewConfig()
    repaired.dashboard.idle_slot_sweep_days = 3
    repaired._degraded_sections = frozenset({DEGRADED_WHOLE_CONFIG})
    with _snapshot(repaired), pytest.raises(_Stop):
        await finished(slot_retention.idle_slot_sweep_loop(object(), 7), "the sweep loop")
    assert seen == [3]
    with _snapshot(repaired):
        assert channel_slots.live_dashboard(KiroCrewConfig().dashboard) is repaired.dashboard


@pytest.mark.asyncio
async def test_dashboard_restore_window_minutes_applies_without_restart(monkeypatch) -> None:
    from kiro_crew.dashboard import channel_slots

    assert not requires_restart("dashboard.restore_window_minutes")
    windows: list[int] = []

    async def _pass(state, window_minutes):
        windows.append(window_minutes)
        raise _Stop

    monkeypatch.setattr(channel_slots, "_reconcile_pass", _pass)
    cfg = KiroCrewConfig()
    cfg.dashboard.restore_window_minutes = 120
    with _snapshot(cfg), pytest.raises(_Stop):
        await finished(channel_slots.channel_slot_reconciler(MagicMock(), 30), "the reconciler")
    assert windows == [120]


@pytest.mark.asyncio
async def test_the_per_message_hook_reads_the_live_dashboard_section(monkeypatch) -> None:
    from kiro_crew.dashboard import channel_slots

    reconcile = AsyncMock()
    monkeypatch.setattr(channel_slots, "reconcile_channel_slots", reconcile)
    boot = SimpleNamespace(surface_channel_sessions=True, restore_window_minutes=30)
    cfg = KiroCrewConfig()
    cfg.dashboard.restore_window_minutes = 90
    with _snapshot(cfg):
        await channel_slots.surface_channel_state(object(), boot)
    assert reconcile.await_args.args[1] == 90

    reconcile.reset_mock()
    cfg.dashboard.surface_channel_sessions = False
    with _snapshot(cfg):
        await channel_slots.surface_channel_state(object(), boot)
    reconcile.assert_not_awaited()


def _register(state) -> dict[str, Any]:
    from aiohttp import web

    from kiro_crew.dashboard.server import _register_config_watch

    app = web.Application()
    state.set_dynamic_cards_enabled = MagicMock()
    _register_config_watch(app, state, None)
    return {s.name: s for s in app["config_watch_subscriptions"]}


def _surfacing_change(on: bool) -> ConfigChange:
    old = KiroCrewConfig()
    new = KiroCrewConfig()
    old.dashboard.surface_channel_sessions = not on
    new.dashboard.surface_channel_sessions = on
    new.dashboard.restore_window_minutes = 45
    return ConfigChange(old=old, new=new, changed=frozenset({"dashboard.surface_channel_sessions"}))


def _state(*, restored: bool = True) -> SimpleNamespace:
    known = asyncio.Event()
    if restored:
        known.set()
    return SimpleNamespace(
        workflow_service=None,
        channel_manager=None,
        sessions=None,
        owed_slot_keys_known=known,
        _channel_slot_reconciler=None,
        replace_channel_slot_holds=MagicMock(return_value=True),
        push_slots_update=MagicMock(),
        finish_slot_list_rebuild=MagicMock(),
        end_restore_progress=MagicMock(),
    )


@pytest.mark.asyncio
async def test_dashboard_surface_channel_sessions_applies_without_restart(monkeypatch) -> None:
    from kiro_crew.dashboard import channel_slots

    assert not requires_restart("dashboard.surface_channel_sessions")
    started = asyncio.Event()
    windows: list[int] = []

    async def _reconciler(state, window_minutes):
        windows.append(window_minutes)
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(channel_slots, "channel_slot_reconciler", _reconciler)
    state = _state()
    callback = _register(state)[_NAME].callback()

    # Turned on: the reconciler starts with the window the config holds.
    await callback(_surfacing_change(True))
    task = state._channel_slot_reconciler
    assert task is not None
    await await_until(started, what="the reconciler's first pass")
    assert windows == [45]

    # Turned off: it stops and the list stops holding channel rows, as a boot with
    # surfacing off leaves it.
    await callback(_surfacing_change(False))
    with pytest.raises(asyncio.CancelledError):
        await await_until(task, what="the stopped reconciler")
    assert state._channel_slot_reconciler is None
    state.replace_channel_slot_holds.assert_called_once_with((), hold_channels=False)
    state.finish_slot_list_rebuild.assert_called_once_with()
    state.end_restore_progress.assert_called_once_with()


@pytest.mark.asyncio
async def test_a_running_reconciler_is_not_started_twice(monkeypatch) -> None:
    from kiro_crew.dashboard import channel_slots

    reconciler = MagicMock()
    monkeypatch.setattr(channel_slots, "channel_slot_reconciler", reconciler)
    state = _state()
    running = asyncio.get_running_loop().create_future()
    state._channel_slot_reconciler = running
    callback = _register(state)[_NAME].callback()
    await callback(_surfacing_change(True))
    assert state._channel_slot_reconciler is running
    reconciler.assert_not_called()
    running.cancel()


@pytest.mark.asyncio
async def test_a_change_during_the_boot_restore_is_left_to_the_restore(monkeypatch) -> None:
    from kiro_crew.dashboard import channel_slots

    reconciler = MagicMock()
    monkeypatch.setattr(channel_slots, "channel_slot_reconciler", reconciler)
    state = _state(restored=False)
    callback = _register(state)[_NAME].callback()
    await callback(_surfacing_change(True))
    # The restore reads the live value when it reaches the reconciler's start.
    assert state._channel_slot_reconciler is None
    reconciler.assert_not_called()
