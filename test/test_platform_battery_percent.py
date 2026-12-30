"""``platform_compat_battery.battery_percent``: the system battery's charge, or None.

Every reader runs against a FIXTURE: a sysfs tree under ``tmp_path`` on Linux, and
the native query monkeypatched on Windows, as ``test_platform_power_source`` does.
"""

from __future__ import annotations

import os

import pytest

from kiro_crew import platform_compat_battery
from kiro_crew.platform_compat_battery import _linux_battery_percent, _windows_battery_percent


def _battery(root, name: str, scope: str | None = None, **attrs: int) -> None:
    path = os.path.join(root, name)
    os.makedirs(path)
    values = {"type": "Battery", "scope": scope, **attrs}
    for attr, value in values.items():
        if value is not None:
            with open(os.path.join(path, attr), "w", encoding="utf-8") as fh:
                fh.write(f"{value}\n")


class TestLinuxBatteryPercent:
    def test_one_system_battery_reads_its_capacity(self, tmp_path):
        _battery(tmp_path, "BAT0", scope="System", capacity=18)
        assert _linux_battery_percent(str(tmp_path)) == 18

    def test_a_device_battery_alone_is_none(self, tmp_path):
        # A wireless mouse's battery is never the host's.
        _battery(tmp_path, "hid-mouse-battery", scope="Device", capacity=18)
        assert _linux_battery_percent(str(tmp_path)) is None

    def test_two_system_batteries_sum_their_energy(self, tmp_path):
        # A mean of capacity would read (20 + 80) / 2 the same here, so the packs
        # differ in what they hold: 10 + 40 of 50 + 50 is 50%.
        _battery(tmp_path, "BAT0", energy_now=10, energy_full=50, capacity=20)
        _battery(tmp_path, "BAT1", energy_now=40, energy_full=50, capacity=80)
        assert _linux_battery_percent(str(tmp_path)) == 50

    def test_an_empty_bay_beside_the_battery_is_skipped(self, tmp_path):
        # The empty bay has no charge to sum, so counting it would read None.
        _battery(tmp_path, "BAT0", capacity=18, energy_now=9, energy_full=50)
        _battery(tmp_path, "BAT1", present=0)
        assert _linux_battery_percent(str(tmp_path)) == 18


class TestWindowsBatteryPercent:
    @pytest.mark.parametrize(
        ("status", "expected"),
        [((128, 50), None), ((0, 255), None), (None, None), ((0, 40), 40)],
    )
    def test_battery_flag_and_percent(self, monkeypatch, status, expected):
        # 128 is "no system battery" and 255 "charge unknown"; None is a failed query.
        monkeypatch.setattr(platform_compat_battery, "_windows_battery_status", lambda: status)
        assert _windows_battery_percent() == expected

    def test_the_windows_query_fails_soft_off_windows(self):
        # Off Windows there is no kernel32 to load; the query must answer None,
        # never raise into the heartbeat.
        if not platform_compat_battery.IS_WINDOWS:
            assert platform_compat_battery._windows_battery_status() is None


class TestDispatch:
    @pytest.mark.parametrize(
        ("flag", "reader"),
        [("IS_LINUX", "_linux_battery_percent"), ("IS_WINDOWS", "_windows_battery_percent")],
    )
    def test_each_platform_reads_its_own_battery(self, monkeypatch, flag, reader):
        for name in ("IS_LINUX", "IS_WINDOWS"):
            monkeypatch.setattr(platform_compat_battery, name, name == flag)
        monkeypatch.setattr(platform_compat_battery, reader, lambda: 42)
        assert platform_compat_battery.battery_percent() == 42

    def test_macos_and_any_other_platform_are_none(self, monkeypatch):
        for name in ("IS_LINUX", "IS_WINDOWS"):
            monkeypatch.setattr(platform_compat_battery, name, False)
        assert platform_compat_battery.battery_percent() is None

    def test_a_reader_that_raises_is_none(self, monkeypatch):
        def unreadable() -> int | None:
            raise OSError("power_supply went away")

        monkeypatch.setattr(platform_compat_battery, "IS_LINUX", True)
        monkeypatch.setattr(platform_compat_battery, "_linux_battery_percent", unreadable)
        assert platform_compat_battery.battery_percent() is None
