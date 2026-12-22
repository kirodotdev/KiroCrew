"""``/api/system`` carries the host battery only when the host has one to read.

Each case runs the real Linux power readers against a supply tree under
``tmp_path``, as ``test_platform_battery_percent`` does, and reads the frame
``_collect_system_metrics`` builds.
"""

from __future__ import annotations

import os
from unittest.mock import patch

import pytest

from kiro_crew import platform_compat_battery, platform_compat_metrics
from kiro_crew.dashboard import handlers_system


def _supply(root, name: str, **attrs: object) -> None:
    path = os.path.join(root, name)
    os.makedirs(path)
    for attr, value in attrs.items():
        with open(os.path.join(path, attr), "w", encoding="utf-8") as fh:
            fh.write(f"{value}\n")


@pytest.fixture
def supplies(tmp_path, monkeypatch):
    """Answer both power reads from the Linux readers on *tmp_path*, on any OS."""
    root = str(tmp_path)
    read_source = platform_compat_metrics._linux_power_source
    read_percent = platform_compat_battery._linux_battery_percent
    monkeypatch.setattr(handlers_system.platform_compat, "power_source", lambda: read_source(root))
    monkeypatch.setattr(platform_compat_battery, "battery_percent", lambda: read_percent(root))
    return tmp_path


def _frame() -> dict:
    with (
        patch.object(handlers_system, "_get_static_system_info", return_value={}),
        patch.object(handlers_system, "_local_ip", return_value="127.0.0.1"),
    ):
        return handlers_system._collect_system_metrics()


def test_a_laptop_on_battery_reports_its_charge(supplies):
    _supply(supplies, "AC", type="Mains", online=0)
    _supply(supplies, "BAT0", type="Battery", scope="System", capacity=18)
    frame = _frame()
    assert frame["battery_pct"] == 18
    assert frame["on_battery"] is True


def test_a_laptop_on_wall_power_reports_its_charge(supplies):
    _supply(supplies, "AC", type="Mains", online=1)
    _supply(supplies, "BAT0", type="Battery", scope="System", capacity=95)
    frame = _frame()
    assert frame["battery_pct"] == 95
    assert frame["on_battery"] is False


@pytest.mark.parametrize(
    "tree",
    [
        # A desktop: wall power and no system battery.
        [("AC", {"type": "Mains", "online": 1})],
        # A desktop whose only battery is a wireless mouse's.
        [
            ("AC", {"type": "Mains", "online": 1}),
            ("hid-mouse", {"type": "Battery", "scope": "Device", "capacity": 40}),
        ],
        # A battery but no readable external supply: the power state is unknown.
        [("BAT0", {"type": "Battery", "scope": "System", "capacity": 50})],
        # No supplies at all: a server or a container.
        [],
    ],
)
def test_no_battery_or_no_power_state_leaves_both_keys_out(supplies, tree):
    for name, attrs in tree:
        _supply(supplies, name, **attrs)
    frame = _frame()
    assert "battery_pct" not in frame
    assert "on_battery" not in frame
