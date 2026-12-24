"""`config set` holds a leaf inside an object to its declared enum, as the dotted key does.

`config set agent '{"sandbox": "zzz"}'` was confirmed and the loader then ran `auto`,
while `config set agent.sandbox zzz` is refused (kirodotdev/KiroCrew#56137).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from unittest.mock import patch

import pytest


def _run(home: Path, key: str, value: str, *, local: bool) -> int:
    """Run ``config set`` and return its exit code (0 when the command returns)."""
    from kiro_crew.cli_config import _config_cmd

    args = argparse.Namespace(config_action="set", key=key, value=value, file=None, local=local)
    with (
        patch("kiro_crew.cli_config.config_path", return_value=home / "config.json"),
        patch("kiro_crew.cli_config.config_local_path", return_value=home / "config.local.json"),
        patch("kiro_crew.config.loader.config_dir", return_value=home),
        patch("kiro_crew.cli_config.sel"),
    ):
        try:
            _config_cmd(args)
        except SystemExit as exc:
            return int(exc.code) if isinstance(exc.code, int) else 1
    return 0


def _home(tmp_path: Path) -> Path:
    home = tmp_path / ".kirocrew"
    home.mkdir()
    (home / "config.json").write_text(json.dumps({"agent": {"sandbox": "auto"}}), encoding="utf-8")
    return home


@pytest.mark.parametrize("local", [False, True], ids=["base", "local"])
@pytest.mark.parametrize(
    ("key", "leaf"),
    [
        ("agent", "agent.sandbox"),
        ("agent", "agent.reasoning_effort"),
        ("memory", "memory.lesson_triggers"),
        ("browser", "browser.live.quality"),
        ("dashboard.terminal", "dashboard.terminal.external_app"),
        ("dashboard", "dashboard.remote_editor.editor"),
    ],
)
def test_a_leaf_outside_its_enum_is_refused_as_its_dotted_key(
    tmp_path: Path, capsys, key: str, leaf: str, local: bool
) -> None:
    home = _home(tmp_path)
    before = (home / "config.json").read_bytes()
    assert _run(home, leaf, "zzz", local=local) == 1
    dotted_err = capsys.readouterr().err
    value: object = "zzz"
    for name in reversed(leaf[len(key) + 1 :].split(".")):
        value = {name: value}

    assert _run(home, key, json.dumps(value), local=local) == 1
    assert capsys.readouterr().err == dotted_err
    assert dotted_err.startswith(f"❌ {leaf}: 'zzz' is not one of the selectable values")
    assert (home / "config.json").read_bytes() == before
    assert not (home / "config.local.json").exists()


@pytest.mark.parametrize("local", [False, True], ids=["base", "local"])
def test_a_leaf_inside_its_enum_is_written_in_its_spelling_and_null_is_saved(
    tmp_path: Path, local: bool
) -> None:
    home = _home(tmp_path)
    value = '{"reasoning_effort": "HIGH", "sandbox": null}'

    assert _run(home, "agent", value, local=local) == 0
    stored = json.loads((home / ("config.local.json" if local else "config.json")).read_text())
    assert stored["agent"] == {"reasoning_effort": "high", "sandbox": None}
