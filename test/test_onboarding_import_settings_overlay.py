"""An imported setting that ``config.local.json`` already sets is not reported imported.

``config.local.json`` deep-merges over ``config.json`` on every load, so a setting the
overlay sets (or a section it replaces with ``null``) loads from the overlay. Merging the
foreign value into the base and answering "imported" tells the person they got a
setting they never get.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from onboarding_import_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _register_predecessor_source,
)

from kiro_crew import atomic_write, onboarding_apply
from kiro_crew import onboarding_import as api
from kiro_crew import platform_compat
from kiro_crew.config import loader
from kiro_crew.config.loader import KiroCrewConfig

pytestmark = pytest.mark.usefixtures("isolate_mcp_host_paths")


def _claude_home(tmp_path: Path, settings: dict) -> Path:
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / "settings.json").write_text(json.dumps(settings), "utf-8")
    return home


def _apply(tmp_path: Path, monkeypatch, settings: dict, overlay: dict | None) -> tuple[dict, Path]:
    destination = tmp_path / "data"
    destination.mkdir()
    (destination / "config.json").write_text("{}\n", "utf-8")
    if overlay is not None:
        (destination / "config.local.json").write_text(json.dumps(overlay), "utf-8")
    monkeypatch.setenv("KIROCREW_HOME", str(destination))
    plan = api.preview_import(home=_claude_home(tmp_path, settings), env={})
    return api.apply_import(plan, data_home=destination), destination


def _base(destination: Path) -> dict:
    return json.loads((destination / "config.json").read_text("utf-8"))


def test_timezone_the_overlay_sets_is_not_reported_imported(tmp_path, monkeypatch) -> None:
    result, destination = _apply(
        tmp_path, monkeypatch, {"timezone": "Asia/Tokyo"}, {"timezone": "Europe/Berlin"}
    )

    # What loads is the overlay's zone, so the import added nothing the person gets.
    assert KiroCrewConfig.load().timezone == "Europe/Berlin"
    assert result["imported"]["settings"] == 0
    assert result["already_imported"] == 1
    assert "timezone" not in _base(destination)


def test_theme_under_an_overlay_null_section_is_not_reported_imported(
    tmp_path, monkeypatch
) -> None:
    result, destination = _apply(tmp_path, monkeypatch, {"theme_mode": "dark"}, {"dashboard": None})

    assert result["imported"]["settings"] == 0
    assert "dashboard" not in _base(destination)


def test_setting_with_no_overlay_still_imports(tmp_path, monkeypatch) -> None:
    result, destination = _apply(tmp_path, monkeypatch, {"timezone": "Asia/Tokyo"}, None)

    assert result["imported"]["settings"] == 1
    assert _base(destination)["timezone"] == "Asia/Tokyo"
    assert KiroCrewConfig.load().timezone == "Asia/Tokyo"


def test_overlay_of_other_keys_leaves_the_setting_imported(tmp_path, monkeypatch) -> None:
    result, destination = _apply(
        tmp_path,
        monkeypatch,
        {"timezone": "Asia/Tokyo", "theme_mode": "dark"},
        {"dashboard": {"theme_color": "#112233"}, "agent": {}},
    )

    # The overlay sets neither imported key, so both land in the base and load.
    assert result["imported"]["settings"] == 1
    assert _base(destination)["timezone"] == "Asia/Tokyo"
    assert _base(destination)["dashboard"]["theme_mode"] == "dark"


def test_only_the_keys_the_overlay_leaves_open_are_written(tmp_path, monkeypatch) -> None:
    result, destination = _apply(
        tmp_path,
        monkeypatch,
        {"timezone": "Asia/Tokyo", "theme_mode": "dark"},
        {"timezone": "Europe/Berlin"},
    )

    assert result["imported"]["settings"] == 1
    assert _base(destination)["dashboard"]["theme_mode"] == "dark"
    assert "timezone" not in _base(destination)


def test_a_malformed_overlay_shadows_nothing(tmp_path, monkeypatch) -> None:
    destination = tmp_path / "data"
    destination.mkdir()
    (destination / "config.json").write_text("{}\n", "utf-8")
    (destination / "config.local.json").write_text("{not json", "utf-8")
    monkeypatch.setenv("KIROCREW_HOME", str(destination))
    plan = api.preview_import(home=_claude_home(tmp_path, {"timezone": "Asia/Tokyo"}), env={})

    result = api.apply_import(plan, data_home=destination)

    # The load drops a malformed overlay, so the base value is what loads.
    assert result["imported"]["settings"] == 1
    assert KiroCrewConfig.load().timezone == "Asia/Tokyo"


def test_overlay_read_retries_a_windows_sharing_violation(
    tmp_path, monkeypatch, _floor_monkeypatch
) -> None:
    (tmp_path / "config.local.json").write_text(json.dumps({"timezone": "Europe/Berlin"}), "utf-8")
    real = loader.read_endorsed_config_text
    attempts: list[Path] = []

    def contended_once(path: Path) -> str:
        attempts.append(path)
        if len(attempts) == 1:
            raise PermissionError(32, "The process cannot access the file", str(path))
        return real(path)

    monkeypatch.setattr(loader, "read_endorsed_config_text", contended_once)
    _floor_monkeypatch.setattr(atomic_write, "_REPLACE_BACKOFF_SECONDS", 0)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)

    # The load retries the same window, so the overlay it pins is what the import reads.
    assert onboarding_apply._overlay_document(tmp_path) == {"timezone": "Europe/Berlin"}
    assert len(attempts) == 2
