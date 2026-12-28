"""The opt-in low-battery bell note (dashboard/low_battery_notice.py)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

import kiro_crew.dashboard.server as server
from kiro_crew.config import live
from kiro_crew.config.service_sections import PowerConfig, normalize_low_battery_pct
from kiro_crew.dashboard import low_battery_notice as notice
from kiro_crew.platform_compat import POWER_AC, POWER_BATTERY, POWER_UNKNOWN
from kiro_crew.testing.wait import async_wait_until


class _Bus:
    def __init__(self) -> None:
        self.notes: list = []

    def push(self, payload) -> None:
        self.notes.append(payload)


class _Host:
    """A fake clock, setting and power reader the notifier is built on."""

    def __init__(self, level: int, source: str, percent: int | None) -> None:
        self.now = 0.0
        self.level = level
        self.source = source
        self.percent = percent
        self.charge_reads = 0
        self.state = SimpleNamespace(notification_bus=_Bus())
        self.notifier = notice.LowBatteryNotifier(
            monotonic=lambda: self.now,
            level=lambda: self.level,
            source=lambda: self.source,
            percent=self._percent,
        )

    def _percent(self) -> int | None:
        self.charge_reads += 1
        return self.percent

    async def check(self, source: str | None = None, percent: int | None = None) -> None:
        """Move the clock to the next check and run it to the end."""
        if source is not None:
            self.source = source
        if percent is not None:
            self.percent = percent
        self.now += notice.CHECK_INTERVAL_SECS
        self.notifier.maybe_check(self.state)
        await self.notifier._task

    @property
    def notes(self) -> list:
        return self.state.notification_bus.notes


@pytest.mark.asyncio
async def test_a_low_battery_sends_one_note_over_several_checks():
    host = _Host(level=20, source=POWER_BATTERY, percent=18)
    for _ in range(4):
        await host.check()
    assert len(host.notes) == 1
    assert host.notes[0].i18n == {"id": "low_battery", "params": {"n": 18}}


@pytest.mark.asyncio
async def test_back_on_wall_power_re_arms_the_note():
    host = _Host(level=20, source=POWER_BATTERY, percent=18)
    await host.check()
    await host.check(source=POWER_AC)
    await host.check(source=POWER_BATTERY, percent=18)
    assert len(host.notes) == 2


@pytest.mark.asyncio
async def test_an_unknown_power_source_re_arms_the_note():
    host = _Host(level=20, source=POWER_BATTERY, percent=18)
    await host.check()
    await host.check(source=POWER_UNKNOWN)
    assert len(host.notes) == 1
    await host.check(source=POWER_BATTERY)
    assert len(host.notes) == 2


@pytest.mark.asyncio
async def test_setting_0_sends_nothing_and_reads_no_charge():
    host = _Host(level=0, source=POWER_BATTERY, percent=18)
    for _ in range(3):
        await host.check()
    assert host.notes == []
    assert host.charge_reads == 0


@pytest.mark.parametrize(
    "source_while_off, percent_on_again, notes",
    [
        pytest.param(POWER_BATTERY, 18, 1, id="still-on-battery"),
        pytest.param(POWER_AC, 90, 2, id="charged-while-off"),
    ],
)
@pytest.mark.asyncio
async def test_off_then_on_again_re_arms_only_after_wall_power(
    source_while_off, percent_on_again, notes
):
    host = _Host(level=20, source=POWER_BATTERY, percent=18)
    await host.check()
    host.level = 0
    await host.check(source=source_while_off)
    host.level = 20
    await host.check(source=POWER_BATTERY, percent=percent_on_again)
    assert len(host.notes) == 1
    await host.check(percent=18)
    assert len(host.notes) == notes


@pytest.mark.asyncio
async def test_off_on_battery_then_a_lower_level_sends_no_second_note():
    host = _Host(level=20, source=POWER_BATTERY, percent=18)
    await host.check()
    host.level = 0
    await host.check()
    host.level = 10
    await host.check(percent=15)
    await host.check(percent=9)
    assert len(host.notes) == 1


@pytest.mark.asyncio
async def test_the_note_is_on_the_host_battery_channel():
    host = _Host(level=20, source=POWER_BATTERY, percent=18)
    await host.check()
    assert host.notes[0].channel == "system.battery"
    assert host.notes[0].group_key == notice.NOTE_GROUP_KEY
    # The person asked to be told, so Smart notification never holds it.
    assert host.notes[0].waits_on_person is True


@pytest.mark.asyncio
async def test_the_heartbeat_builds_the_note_only_once_the_setting_is_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With the setting at 0 the heartbeat never builds the note, so nothing of it
    loads; the first beat that finds it on builds it once, and each beat after
    that asks it whether a check is due."""
    # Virtual intervals: each sleep takes one permit, so the heartbeat beats as many
    # times as the test hands out permits and then parks in its next sleep.
    sleeps: list[float] = []
    permits = asyncio.Semaphore(3)

    async def _sleep(delay: float, *args: Any, **kwargs: Any) -> None:
        sleeps.append(delay)
        await permits.acquire()

    monkeypatch.setattr(asyncio, "sleep", _sleep)  # flake-ok: virtual beats, one permit each
    cfg = SimpleNamespace(power=SimpleNamespace(low_battery_pct=0))
    monkeypatch.setattr(live, "snapshot", lambda: cfg)
    built: list[Any] = []

    class _Notifier:
        def __init__(self) -> None:
            self.checks: list[Any] = []
            built.append(self)

        def maybe_check(self, state: Any) -> None:
            self.checks.append(state)

    monkeypatch.setattr(notice, "LowBatteryNotifier", _Notifier)
    state = MagicMock()
    state.resource_pressure_notifier.maybe_sample = AsyncMock()
    trimmer = MagicMock()
    trimmer.maybe_trim = AsyncMock(return_value=0)
    watchdog = MagicMock()
    watchdog.claim_lag_enrichment.return_value = False
    watchdog.take_reasons_pending.return_value = False
    task = server._start_loop_heartbeat(state, watchdog, trimmer)
    try:
        # Three beats with the setting at 0, then parked in the fourth sleep.
        await async_wait_until(lambda: len(sleeps) >= 4, describe=lambda: sleeps)
        assert watchdog.beat.call_count == 3
        assert built == []
        cfg.power.low_battery_pct = 20
        for _ in range(3):
            permits.release()
        await async_wait_until(lambda: len(sleeps) >= 7, describe=lambda: sleeps)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert len(built) == 1
    assert built[0].checks == [state, state, state]


class TestSetting:
    def test_a_level_from_1_to_99_is_kept(self):
        assert normalize_low_battery_pct(20) == 20

    @pytest.mark.parametrize("value", [0, True, "20", 150, -5, None])
    def test_anything_else_reads_as_off(self, value):
        assert normalize_low_battery_pct(value) == 0

    def test_the_default_is_off(self):
        assert PowerConfig().low_battery_pct == 0
