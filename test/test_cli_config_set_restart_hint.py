"""``kirocrew config set`` says when a running gateway needs a restart to adopt a key.

A ``restart=True`` key is reloaded by the config watcher but no applier adopts it,
so without the line the person sees the ``✅`` echo and nothing changes until a
restart nobody asked for.

Every test writes under a temp data home; none touches ``~/.kiro/crew``.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from kiro_crew.cli_config import _config_cmd

TOKEN_TYPE = "tunnel.relay_lease_token_type"
HINT = "Restart the gateway for a running instance to pick up"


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


@pytest.fixture
def home(tmp_path: Path) -> Path:
    d = tmp_path / "crew"
    d.mkdir()
    return d


@pytest.mark.parametrize("local", [False, True], ids=["base", "local"])
def test_a_restart_key_that_moved_asks_for_a_restart(home: Path, capsys, local: bool) -> None:
    _set(home, TOKEN_TYPE, "API_KEY", local=local)
    out = capsys.readouterr().out
    assert f"{HINT}: {TOKEN_TYPE} (kirocrew restart)" in out


@pytest.mark.parametrize("local", [False, True], ids=["base", "local"])
def test_the_same_value_again_asks_for_nothing(home: Path, capsys, local: bool) -> None:
    _set(home, TOKEN_TYPE, "API_KEY", local=local)
    capsys.readouterr()
    _set(home, TOKEN_TYPE, "API_KEY", local=local)
    assert HINT not in capsys.readouterr().out


def test_a_hot_key_asks_for_nothing(home: Path, capsys) -> None:
    _set(home, "agent.log_level", "warning")
    assert HINT not in capsys.readouterr().out


def test_a_base_value_the_overlay_shadows_asks_for_nothing(home: Path, capsys) -> None:
    _set(home, TOKEN_TYPE, "EXTERNAL_IDP", local=True)
    capsys.readouterr()
    _set(home, TOKEN_TYPE, "API_KEY")
    captured = capsys.readouterr()
    assert "also set in config.local.json" in captured.err
    assert HINT not in captured.out


def test_an_object_write_names_only_its_unshadowed_moved_restart_keys(home: Path, capsys) -> None:
    _set(home, TOKEN_TYPE, "EXTERNAL_IDP", local=True)
    _set(home, "tunnel.relay_lease_url", "https://lease.example.com")
    capsys.readouterr()
    written = {
        "relay_lease_token_type": "API_KEY",
        "relay_lease_region": "eu-west-1",
        "relay_lease_url": "https://lease.example.com",
    }
    _set(home, "tunnel", json.dumps(written))
    out = capsys.readouterr().out
    # The shadowed token type never loads and the URL did not move: only the Region.
    assert f"{HINT}: tunnel.relay_lease_region (kirocrew restart)" in out


@pytest.mark.parametrize("local", [False, True], ids=["base", "local"])
def test_an_object_write_that_drops_a_restart_key_asks_for_a_restart(
    home: Path, capsys, local: bool
) -> None:
    url = "https://lease.example.com"
    _set(
        home,
        "tunnel",
        json.dumps({"relay_lease_token_type": "API_KEY", "relay_lease_url": url}),
        local=local,
    )
    capsys.readouterr()
    _set(home, "tunnel", json.dumps({"relay_lease_url": url}), local=local)
    out = capsys.readouterr().out
    assert f"{HINT}: {TOKEN_TYPE} (kirocrew restart)" in out


def test_a_dropped_leaf_the_overlay_does_not_hold_asks_for_a_restart(home: Path, capsys) -> None:
    _set(home, TOKEN_TYPE, "API_KEY")
    _set(home, "tunnel.relay_lease_url", "https://lease.example.com", local=True)
    capsys.readouterr()
    # The overlay holds a tunnel sibling, which must not shadow the dropped token type.
    _set(home, "tunnel", "{}")
    assert f"{HINT}: {TOKEN_TYPE} (kirocrew restart)" in capsys.readouterr().out


def test_a_local_write_of_the_loaded_value_asks_for_nothing(home: Path, capsys) -> None:
    _set(home, TOKEN_TYPE, "API_KEY")
    capsys.readouterr()
    _set(home, TOKEN_TYPE, "API_KEY", local=True)
    assert HINT not in capsys.readouterr().out


def test_a_local_drop_that_uncovers_the_same_value_asks_for_nothing(home: Path, capsys) -> None:
    url = "https://lease.example.com"
    _set(home, TOKEN_TYPE, "API_KEY")
    _set(
        home,
        "tunnel",
        json.dumps({"relay_lease_token_type": "API_KEY", "relay_lease_url": url}),
        local=True,
    )
    capsys.readouterr()
    _set(home, "tunnel", json.dumps({"relay_lease_url": url}), local=True)
    assert HINT not in capsys.readouterr().out


def test_a_dropped_leaf_the_overlay_shadows_asks_for_nothing(home: Path, capsys) -> None:
    url = "https://lease.example.com"
    _set(home, "tunnel", json.dumps({"relay_lease_token_type": "API_KEY", "relay_lease_url": url}))
    _set(home, TOKEN_TYPE, "EXTERNAL_IDP", local=True)
    capsys.readouterr()
    _set(home, "tunnel", json.dumps({"relay_lease_url": url}))
    assert HINT not in capsys.readouterr().out
