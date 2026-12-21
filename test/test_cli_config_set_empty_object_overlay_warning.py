"""A base ``config set <key> '{}'`` is not reported as shadowed by an overlay object.

``config.local.json`` deep-merges over ``config.json``: an object in the overlay merges
with the object the base holds, so clearing that object in the base still removes every
key the overlay does not hold. The "also set in config.local.json ... the value just
saved does not apply" warning is true only where the overlay replaces the written value
(a non-object there or at an ancestor). Each test counts the warning lines printed.

Every test writes under a temp data home; none touches ``~/.kiro/crew``.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from kiro_crew.cli_config import _config_cmd

SHADOWED = "is also set in config.local.json"
HINT = "Restart the gateway for a running instance to pick up"
URL = "https://lease.example.com"


def _set(home: Path, key: str, value: str, *, local: bool = False) -> None:
    args = argparse.Namespace(
        config_action="set",
        key=key,
        value=value,
        value_base64=None,
        file=None,
        local=local,
    )
    with (
        patch("kiro_crew.cli_config.config_path", return_value=home / "config.json"),
        patch("kiro_crew.cli_config.config_local_path", return_value=home / "config.local.json"),
        patch("kiro_crew.config.loader.config_path", return_value=home / "config.json"),
        patch("kiro_crew.config.loader.config_dir", return_value=home),
        patch("kiro_crew.cli_config.sel"),
    ):
        _config_cmd(args)


def _warned(err: str) -> list[str]:
    return [line for line in err.splitlines() if SHADOWED in line]


@pytest.fixture
def home(tmp_path: Path) -> Path:
    d = tmp_path / "crew"
    d.mkdir()
    return d


def test_clearing_a_section_the_overlay_holds_one_key_of_is_not_reported_shadowed(
    home: Path, capsys
) -> None:
    _set(home, "tunnel.relay_lease_token_type", "API_KEY")
    _set(home, "tunnel.relay_lease_url", URL, local=True)
    capsys.readouterr()
    _set(home, "tunnel", "{}")
    captured = capsys.readouterr()
    # The clear moved the token type (the restart line says so); it was not shadowed.
    assert f"{HINT}: tunnel.relay_lease_token_type (kirocrew restart)" in captured.out
    assert _warned(captured.err) == []


def test_an_empty_object_inside_a_written_object_is_not_reported_shadowed(
    home: Path, capsys
) -> None:
    _set(home, "dashboard.terminal.shell", "/bin/sh", local=True)
    capsys.readouterr()
    _set(home, "dashboard", json.dumps({"terminal": {}, "title_refresh_every_turns": 5}))
    assert _warned(capsys.readouterr().err) == []


def test_a_scalar_leaf_the_overlay_holds_is_still_reported(home: Path, capsys) -> None:
    _set(home, "tunnel.relay_lease_url", URL, local=True)
    capsys.readouterr()
    _set(home, "tunnel.relay_lease_url", "https://other.example.com")
    warned = _warned(capsys.readouterr().err)
    assert len(warned) == 1
    assert warned[0].startswith("⚠️  tunnel.relay_lease_url ")


def test_an_object_write_names_only_the_leaf_the_overlay_holds(home: Path, capsys) -> None:
    _set(home, "tunnel.relay_lease_url", URL, local=True)
    capsys.readouterr()
    _set(
        home,
        "tunnel",
        json.dumps(
            {"relay_lease_url": "https://other.example.com", "relay_lease_region": "eu-west-1"}
        ),
    )
    warned = _warned(capsys.readouterr().err)
    assert len(warned) == 1
    assert warned[0].startswith("⚠️  tunnel.relay_lease_url ")


def test_an_empty_object_the_overlay_replaces_whole_is_still_reported(home: Path, capsys) -> None:
    # A non-object in the overlay replaces the base object at load, so the clear is shadowed.
    _set(home, "tunnel", "null", local=True)
    capsys.readouterr()
    _set(home, "tunnel", "{}")
    warned = _warned(capsys.readouterr().err)
    assert len(warned) == 1
    assert warned[0].startswith("⚠️  tunnel ")
