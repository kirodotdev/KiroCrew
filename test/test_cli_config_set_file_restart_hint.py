"""``config set --file`` says when a running gateway needs a restart, as the keyed set does.

The keyed ``config set`` prints ``Restart the gateway for a running instance to pick
up: <key> (kirocrew restart)`` for each ``restart=True`` leaf whose loaded value it
moved (``_print_restart_hint``). ``--file`` installs a whole document, which moves
the same keys, through the same per-leaf code. Hot keys, unchanged values, leaves
``config.local.json`` shadows and a refused install ask for nothing.

Every test writes under a temp data home; none touches ``~/.kiro/crew``.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from kiro_crew.cli_config import _config_cmd

RESTART_KEY = "agent.task_store_journal_mode"
HINT = "Restart the gateway for a running instance to pick up"
LINE = f"{HINT}: {RESTART_KEY} (kirocrew restart)"


def _install(home: Path, doc: object, *, local: bool = False) -> None:
    path = home.parent / "doc.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    args = argparse.Namespace(
        config_action="set",
        key=None,
        value=None,
        value_base64=None,
        file=str(path),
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
    (d / "config.json").write_text(
        json.dumps({"agent": {"task_store_journal_mode": "wal", "log_level": "INFO"}}),
        encoding="utf-8",
    )
    return d


def test_a_document_that_moves_a_restart_key_asks_for_a_restart(home: Path, capsys) -> None:
    _install(home, {"agent": {"task_store_journal_mode": "delete", "log_level": "INFO"}})
    assert LINE in capsys.readouterr().out


def test_a_document_that_drops_a_restart_key_asks_for_a_restart(home: Path, capsys) -> None:
    _install(home, {"agent": {"log_level": "INFO"}})
    assert LINE in capsys.readouterr().out


def test_an_overlay_document_that_moves_a_restart_key_asks_for_a_restart(
    home: Path, capsys
) -> None:
    _install(home, {"agent": {"task_store_journal_mode": "auto"}}, local=True)
    assert LINE in capsys.readouterr().out


def test_an_overlay_document_that_drops_its_restart_pin_asks_for_a_restart(
    home: Path, capsys
) -> None:
    # Dropping the pin uncovers config.json's 60 under the overlay's 30.
    _install(home, {"agent": {"task_store_journal_mode": "auto"}}, local=True)
    capsys.readouterr()
    _install(home, {}, local=True)
    assert LINE in capsys.readouterr().out


def test_a_document_that_moves_a_part_key_names_the_part(home: Path, capsys) -> None:
    from kiro_crew.config.component_parts import PARTS

    _install(
        home,
        {
            "agent": {"task_store_journal_mode": "wal", "log_level": "INFO"},
            "cron": {"max_workers": 7},
        },
    )
    out = capsys.readouterr().out
    assert HINT not in out
    assert (
        "A running gateway restarts the cron worker pool alone to pick up: cron.max_workers" in out
    )
    assert f"  Interrupts: {PARTS['cron_pool'].interrupts}" in out


def test_the_same_document_again_asks_for_nothing(home: Path, capsys) -> None:
    _install(home, {"agent": {"task_store_journal_mode": "wal", "log_level": "INFO"}})
    assert HINT not in capsys.readouterr().out


def test_a_hot_key_change_asks_for_nothing(home: Path, capsys) -> None:
    _install(home, {"agent": {"task_store_journal_mode": "wal", "log_level": "DEBUG"}})
    assert HINT not in capsys.readouterr().out


def test_a_restart_key_the_overlay_shadows_asks_for_nothing(home: Path, capsys) -> None:
    (home / "config.local.json").write_text(
        json.dumps({"agent": {"task_store_journal_mode": "auto"}}), encoding="utf-8"
    )
    _install(home, {"agent": {"task_store_journal_mode": "delete", "log_level": "INFO"}})
    assert HINT not in capsys.readouterr().out


def test_an_overlay_document_that_loads_the_same_value_asks_for_nothing(home: Path, capsys) -> None:
    # The overlay pins the value config.json already holds: what loads does not move.
    _install(home, {"agent": {"task_store_journal_mode": "wal"}}, local=True)
    assert HINT not in capsys.readouterr().out


@pytest.mark.parametrize("local", [False, True], ids=["base", "local"])
def test_a_dotted_top_level_key_asks_for_nothing(home: Path, capsys, local: bool) -> None:
    # The loader reads no section spelled "agent.task_store_journal_mode", so nothing moves.
    doc = {"agent": {"task_store_journal_mode": "wal", "log_level": "INFO"}, RESTART_KEY: 120}
    _install(home, doc, local=local)
    assert HINT not in capsys.readouterr().out


@pytest.mark.parametrize("local", [False, True], ids=["base", "local"])
def test_a_refused_install_asks_for_nothing(home: Path, capsys, local: bool) -> None:
    # A workspace dir that does not exist refuses the write inside the lock.
    doc = {
        "agent": {"task_store_journal_mode": "delete"},
        "workspaces": {"w": {"dir": str(home.parent / "no-such-dir")}},
    }
    with pytest.raises(SystemExit) as raised:
        _install(home, doc, local=local)
    assert raised.value.code == 1
    assert HINT not in capsys.readouterr().out
    stored = json.loads((home / "config.json").read_text(encoding="utf-8"))
    assert stored["agent"]["task_store_journal_mode"] == "wal"
