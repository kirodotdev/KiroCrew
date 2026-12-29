"""Computer Use runs only Kiro Crew's own drivers, whatever an older keystone says.

The downloaded driver and the keystone's ``driver`` key are retired: nothing in
``src/kiro_crew/`` reads the key or names the retired symbols, each OS builds its own
driver for every value an older release could have written, and the setup actions
are the native check's, its reset and the private desktop's two. A stale client that
posts a removed action gets a typed refusal (``test_computer_use_setup_api.py``); the
PUT and Apply keep the key as it is (``test_computer_use_api_keystone.py``,
``test_config_pending.py``); the old files go at the next start
(``test_computer_use_driver_removal_migration.py``).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_crew import platform_compat
from kiro_crew.computer_use import backend as backend_mod
from kiro_crew.computer_use import setup
from kiro_crew.computer_use.backend import UnsupportedBackend, select_default_backend
from kiro_crew.computer_use.types import PLATFORM_LINUX, PLATFORM_MACOS, PLATFORM_WINDOWS
from kiro_crew.config import loader as config_loader
from kiro_crew.dashboard.handlers import computer_use_setup as setup_api

SRC = Path(__file__).resolve().parents[1] / "src" / "kiro_crew"
#: Names only the retired path used; none may come back.
RETIRED_NAMES = ("driver_runtime", "STATE_KEY_DRIVER", "DRIVER_CHOICES", "driver_choice")
#: What setup still does: the native check, its reset and the private desktop's two.
ACTIONS = ("verify", "reset", "start_private_desktop", "stop_private_desktop")
#: Each value an older release could have left in the keystone's ``driver``, plus
#: values no release wrote. ``None`` here means the key is absent.
OLD_VALUES = (None, "auto", "native", "upstream", "remote", "", 3, False, [], {})
#: Each OS's own driver, by class name, so the test needs no OS framework.
OWN_DRIVER = {
    PLATFORM_MACOS: "MacOSBackend",
    PLATFORM_WINDOWS: "WindowsBackend",
    PLATFORM_LINUX: "LinuxBackend",
}


def test_src_names_no_retired_driver_symbol() -> None:
    # A checkout that ran an older release keeps ignored bytecode there; no source may be.
    assert list((SRC / "computer_use" / "driver_runtime").rglob("*.py")) == []
    found = []
    for path in sorted(SRC.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        found += [f"{path.relative_to(SRC)}: {name}" for name in RETIRED_NAMES if name in text]
        if "effective_driver" in text:
            found.append(f"{path.relative_to(SRC)}: effective_driver")
    assert found == []


def test_setup_actions_are_the_check_its_reset_and_the_private_desktop() -> None:
    assert setup.ACTIONS == ACTIONS
    assert tuple(setup_api.SETUP_ACTIONS) == ACTIONS


def _pin(monkeypatch: pytest.MonkeyPatch, platform: str) -> None:
    monkeypatch.setattr(platform_compat, "IS_MACOS", platform == PLATFORM_MACOS)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", platform == PLATFORM_WINDOWS)
    monkeypatch.setattr(platform_compat, "IS_LINUX", platform == PLATFORM_LINUX)


@pytest.mark.parametrize("value", OLD_VALUES, ids=repr)
@pytest.mark.parametrize("platform", sorted(OWN_DRIVER))
def test_every_driver_value_selects_the_os_driver(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, platform: str, value: object
) -> None:
    keystone = tmp_path / "computer_use.json"
    state: dict[str, object] = {"enabled": True}
    if value is not None:
        state["driver"] = value
    keystone.write_text(json.dumps(state), encoding="utf-8")
    before = keystone.read_bytes()
    monkeypatch.setattr(config_loader, "computer_use_state_path", lambda: keystone)
    _pin(monkeypatch, platform)

    driver = select_default_backend()

    assert not isinstance(driver, UnsupportedBackend), driver.status().reason
    assert type(driver).__name__ == OWN_DRIVER[platform]
    assert driver.platform_id == platform
    assert keystone.read_bytes() == before


def test_macos_upstream_runs_the_native_driver(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An older release refused ``driver: upstream`` on macOS; it now runs the own driver."""
    keystone = tmp_path / "computer_use.json"
    keystone.write_text(json.dumps({"enabled": True, "driver": "upstream"}), encoding="utf-8")
    monkeypatch.setattr(config_loader, "computer_use_state_path", lambda: keystone)
    _pin(monkeypatch, PLATFORM_MACOS)

    driver = select_default_backend()

    assert type(driver).__name__ == "MacOSBackend"
    assert not hasattr(backend_mod, "MACOS_UPSTREAM_REASON")
