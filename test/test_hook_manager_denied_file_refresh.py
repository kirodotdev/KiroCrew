"""The chat gate follows a hand edit of ``denied_commands.json`` at its next check.

Cron and script-hook vetting read the keystone file on every call. The gateway's
own ``HookManager`` held the copy it parsed at boot, refreshed only by a Settings >
Security save or a ``config.json`` ``hooks`` write, so a rule the owner added to the
file by hand refused cron jobs while chat tool calls still ran the command.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_crew import hooks
from kiro_crew.config import loosening_provenance
from kiro_crew.slack.gateway import _build_heartbeat_hooks

_PATTERN = r"\bterraform\s+destroy\b"
_RULE = {"id": "user-hand-1", "pattern": _PATTERN, "enabled": True}


@pytest.fixture
def keystone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    return tmp_path / "denied_commands.json"


def _write(path: Path, rules: list[dict]) -> None:
    path.write_text(json.dumps({"user_added": rules}), encoding="utf-8")


def _gateway_manager() -> hooks.HookManager:
    """The manager the gateway builds from the loaded config and has follow it."""
    manager = hooks.HookManager(hooks.hooks_config_from_config_dict({}))
    manager.watch_config()
    return manager


def test_a_hand_added_rule_reaches_the_chat_gate_at_its_next_check(keystone: Path) -> None:
    manager = _gateway_manager()
    assert _PATTERN not in manager.effective_denied_regexes()

    _write(keystone, [_RULE])

    assert _PATTERN in hooks.effective_denied_regexes_from_config()
    assert _PATTERN in manager.effective_denied_regexes()
    assert manager.operator_denied_regexes() == [_PATTERN]


def test_a_hand_removed_rule_leaves_the_chat_gate_at_its_next_check(keystone: Path) -> None:
    _write(keystone, [_RULE])
    manager = _gateway_manager()
    assert _PATTERN in manager.effective_denied_regexes()

    _write(keystone, [])

    assert _PATTERN not in manager.effective_denied_regexes()


def test_a_hand_deleted_file_drops_its_rules_at_the_next_check(keystone: Path) -> None:
    _write(keystone, [_RULE])
    manager = _gateway_manager()
    assert [p.pattern for p in manager._config.denied_commands_user_added] == [_PATTERN]

    keystone.unlink()

    assert _PATTERN not in manager.effective_denied_regexes()
    assert _PATTERN not in hooks.effective_denied_regexes_from_config()

    # A Settings > Security save recreates the file and reloads the manager.
    _write(keystone, [_RULE])
    manager.reload(hooks.splice_denied_commands(manager._config))
    keystone.unlink()

    assert _PATTERN not in manager.effective_denied_regexes()


def test_a_failed_read_keeps_the_rules_the_gate_had(
    keystone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(keystone, [_RULE])
    manager = _gateway_manager()
    assert _PATTERN in manager.effective_denied_regexes()

    def _refuse(target: Path) -> bytes:
        raise PermissionError(13, "being used by another process", str(target))

    monkeypatch.setattr(loosening_provenance, "_read_regular", _refuse)
    _write(keystone, [])

    assert _PATTERN in manager.effective_denied_regexes()


def test_an_edit_whose_read_failed_applies_once_the_file_reads_again(
    keystone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(keystone, [_RULE])
    manager = _gateway_manager()
    assert _PATTERN in manager.effective_denied_regexes()

    def _refuse(target: Path) -> bytes:
        raise PermissionError(13, "being used by another process", str(target))

    read = loosening_provenance._read_regular
    monkeypatch.setattr(loosening_provenance, "_read_regular", _refuse)
    _write(keystone, [])
    assert _PATTERN in manager.effective_denied_regexes()

    monkeypatch.setattr(loosening_provenance, "_read_regular", read)

    assert _PATTERN not in manager.effective_denied_regexes()


def test_a_manager_built_from_an_explicit_config_keeps_it(keystone: Path) -> None:
    manager = hooks.HookManager(
        hooks.HooksConfig.from_dict({"denied_commands": {"user_added": [_RULE]}})
    )
    _write(keystone, [])

    assert _PATTERN in manager.effective_denied_regexes()


def test_the_heartbeat_manager_carries_a_hand_added_rule(keystone: Path) -> None:
    primary = _gateway_manager()

    _write(keystone, [_RULE])

    scoped = _build_heartbeat_hooks(primary)
    assert [p.pattern for p in scoped._config.denied_commands_user_added] == [_PATTERN]
