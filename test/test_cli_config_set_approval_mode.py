"""`config set` refuses a Bot approval mode the dashboard refuses, and the loader names one.

The loader reads an ``agents.<name>.approval_mode`` it does not know as unset, and an
unset mode opens the Bot in the default mode. The CLI stored any string, so a typo
left the Bot there with no error and no warning (kirodotdev/KiroCrew#53340).
"""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path
from unittest.mock import patch

import pytest

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.paths import config_dir
from kiro_crew.config.sections import MEMBER_APPROVAL_MODES

KEY = "agents.default.approval_mode"
#: The dashboard's invalid_approval_mode wording (crew_records / crew_update).
MESSAGE = "approval_mode must be one of " + ", ".join(MEMBER_APPROVAL_MODES)


def _run(home: Path, key: str, value: str, *, local: bool = False) -> None:
    from kiro_crew.cli_config import _config_cmd

    args = argparse.Namespace(config_action="set", key=key, value=value, file=None, local=local)
    with (
        patch("kiro_crew.cli_config.config_path", return_value=home / "config.json"),
        patch("kiro_crew.cli_config.config_local_path", return_value=home / "config.local.json"),
        patch("kiro_crew.config.loader.config_dir", return_value=home),
        patch("kiro_crew.cli_config.sel"),
    ):
        _config_cmd(args)


def _home(tmp_path: Path) -> Path:
    home = tmp_path / ".kirocrew"
    home.mkdir()
    (home / "config.json").write_text(
        json.dumps({"agents": {"default": {"kiro_agent": "kirocrew"}}}), encoding="utf-8"
    )
    return home


@pytest.mark.parametrize("local", [False, True])
@pytest.mark.parametrize(
    ("key", "value"),
    [
        (KEY, "bogus"),
        (KEY, "nomal"),
        (KEY, "yolo"),
        (KEY, "7"),
        (KEY, '{"mode": "normal"}'),
        ("agents.default", '{"approval_mode": "bogus"}'),
    ],
)
def test_unknown_mode_is_refused_and_nothing_written(
    tmp_path: Path, capsys, key: str, value: str, local: bool
) -> None:
    home = _home(tmp_path)
    # A first write settles the file into the shape a write leaves; the refused one
    # must then leave every byte of it, and the mode it holds, as they are.
    _run(home, KEY, "normal")
    before = (home / "config.json").read_bytes()

    with pytest.raises(SystemExit) as exc:
        _run(home, key, value, local=local)

    assert exc.value.code == 1
    assert f"{KEY}: {MESSAGE}" in capsys.readouterr().err
    assert (home / "config.json").read_bytes() == before
    assert not (home / "config.local.json").exists()


@pytest.mark.parametrize(
    ("value", "mode"), [(m, m) for m in MEMBER_APPROVAL_MODES] + [('""', ""), ("null", None)]
)
def test_each_known_mode_and_unset_is_stored(tmp_path: Path, value: str, mode: object) -> None:
    """Unset is the field's default and what `config get` prints, so it can be written back."""
    home = _home(tmp_path)

    _run(home, KEY, value)

    stored = json.loads((home / "config.json").read_text(encoding="utf-8"))
    assert stored["agents"]["default"]["approval_mode"] == mode


def test_unknown_stored_mode_loads_as_unset_with_one_warning(caplog) -> None:
    KiroCrewConfig.load().save()
    path = config_dir() / "config.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data.setdefault("agents", {})["typo"] = {"kiro_agent": "kirocrew", "approval_mode": "nomal"}
    data["agents"]["fine"] = {"kiro_agent": "kirocrew", "approval_mode": "normal"}
    data["agents"]["unset"] = {"kiro_agent": "kirocrew"}
    path.write_text(json.dumps(data), encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger="kiro_crew.config.loader"):
        cfg = KiroCrewConfig.load()
    warned = [
        r.getMessage()
        for r in caplog.records
        if r.name == "kiro_crew.config.loader" and "approval_mode" in r.getMessage()
    ]

    # Same effective mode as before the warning existed: unset.
    assert cfg.agents["typo"].approval_mode == ""
    assert cfg.agents["fine"].approval_mode == "normal"
    assert cfg.agents["unset"].approval_mode == ""
    assert len(warned) == 1
    assert "'typo'" in warned[0] and "'nomal'" in warned[0]
