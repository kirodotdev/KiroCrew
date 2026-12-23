"""`config set` holds a member whose name has a dot to no range of the setting that name spells.

``memory '{"provider.timeout_secs": -1}'`` names one member, ``provider.timeout_secs``. It sets
no ``memory.provider.timeout_secs``, so the number range of that setting does not apply to it.
A value out of range written as a nested object or at the dotted key is refused with that range.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from unittest.mock import patch

import pytest


def _run(home: Path, key: str, value: str, *, local: bool = False) -> int:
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
    ("section", "member", "value"),
    [
        ("memory", "provider.timeout_secs", -1),
        ("memory", "provider.timeout_secs", 10**13),
        ("browser", "windows.max_open", -1),
        ("browser", "run.max_ops", 10**13),
        ("dashboard", "shared_crew.ssm_port", 80),
        ("dashboard", "shared_crew.principal_concurrency", 0),
    ],
)
def test_a_dotted_member_is_not_held_to_the_range_of_the_setting_its_name_spells(
    tmp_path: Path, section: str, member: str, value: int, local: bool
) -> None:
    home = _home(tmp_path)
    written = {member: value}

    assert _run(home, section, json.dumps(written), local=local) == 0
    stored = json.loads((home / ("config.local.json" if local else "config.json")).read_text())
    assert stored[section] == written


@pytest.mark.parametrize(
    ("section", "leaf", "value"),
    [
        ("memory", "provider.timeout_secs", -1),
        ("browser", "windows.max_open", -1),
        ("dashboard", "shared_crew.ssm_port", 80),
    ],
)
def test_the_nested_object_and_the_dotted_key_keep_the_range_refusal(
    tmp_path: Path, capsys, section: str, leaf: str, value: int
) -> None:
    home = _home(tmp_path)
    nested: object = value
    for name in reversed(leaf.split(".")):
        nested = {name: nested}

    assert _run(home, section, json.dumps(nested)) == 1
    object_err = capsys.readouterr().err
    assert leaf.split(".")[-1] not in (home / "config.json").read_text()
    assert _run(home, f"{section}.{leaf}", json.dumps(value)) == 1
    key_err = capsys.readouterr().err
    assert leaf.split(".")[-1] not in (home / "config.json").read_text()
    assert object_err.startswith(f"❌ {section}: {section}.{leaf}: ")
    assert key_err.startswith(f"❌ {section}.{leaf}: ")
    assert object_err.split(": ", 2)[2] == key_err.split(": ", 1)[1]


def test_a_dotted_bot_name_keeps_the_checks_that_read_the_parts(tmp_path: Path, capsys) -> None:
    from kiro_crew.config.sections import MEMBER_APPROVAL_MODES

    home = _home(tmp_path)

    assert _run(home, "agents", json.dumps({"a.b": {"approval_mode": "zzz"}})) == 1
    mode_err = capsys.readouterr().err
    assert "a.b" not in (home / "config.json").read_text()
    assert _run(home, "agents", json.dumps({"a.b": {"model": "auto:jev"}})) == 1
    model_err = capsys.readouterr().err
    assert "a.b" not in (home / "config.json").read_text()
    assert "approval_mode must be one of " + ", ".join(MEMBER_APPROVAL_MODES) in mode_err
    assert "auto:jev" in model_err
