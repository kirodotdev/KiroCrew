"""`config set` refuses a number or time zone the Settings page refuses.

The Settings PATCH holds an integer or number key to its spec's range, and
``timezone`` to its reader's check (``config_all_settings._TEXT_CHECKS``). The CLI
stored any value of the right type, and the loader then clamped the number or ran
zone-less schedules in UTC, so the setting read back as something other than the
command printed (kirodotdev/KiroCrew#48647).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from kiro_crew.dashboard.handlers.config_all_settings import _TEXT_CHECKS
from kiro_crew.dashboard.handlers.core import _editable_config_spec


def _run(config_dir: Path, key: str, value: str, *, local: bool = False) -> None:
    from kiro_crew.cli_config import _config_cmd

    args = argparse.Namespace(config_action="set", key=key, value=value, file=None, local=local)
    with (
        patch("kiro_crew.cli_config.config_path", return_value=config_dir / "config.json"),
        patch(
            "kiro_crew.cli_config.config_local_path",
            return_value=config_dir / "config.local.json",
        ),
        patch("kiro_crew.config.loader.config_dir", return_value=config_dir),
        patch("kiro_crew.cli_config.sel"),
    ):
        _config_cmd(args)


def _config(tmp_path: Path) -> Path:
    config_dir = tmp_path / ".kirocrew"
    config_dir.mkdir()
    (config_dir / "config.json").write_text("{}", encoding="utf-8")
    return config_dir


def _stored(config_dir: Path, key: str) -> object:
    """The value ``config.json`` holds at dotted *key*, or None when it holds none."""
    node: object = json.loads((config_dir / "config.json").read_text(encoding="utf-8"))
    for part in key.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def _bounds(key: str) -> tuple[int | float, int | float]:
    spec = _editable_config_spec(key)
    assert spec is not None and not spec.get("clamp_fn")
    return spec["min"], spec["max"]


#: Number keys with a range rule: curated ones of each type, and one whose rule is
#: the schema-derived one the Advanced page writes through (``generic_spec``).
_RANGED = [
    "session.max_per_creator",
    "agent.chat_turn_timeout_secs",
    "dashboard.shared_crew.ssm_port",
    "session.autocompact_pct",
    "session.reconcile_max_kills",
]


def _settings_message(key: str, value: str) -> str:
    """The refusal the Settings PATCH gives for *value* at *key*, derived from its rule."""
    if key in _TEXT_CHECKS:
        message = _TEXT_CHECKS[key](value)
        assert message
        return message
    low, high = _bounds(key)
    return f"must be between {low} and {high}"


def _outside(key: str) -> list[str]:
    low, high = _bounds(key)
    return [json.dumps(low - 1), json.dumps(high + 1)]


@pytest.mark.parametrize("local", [False, True])
@pytest.mark.parametrize(
    ("key", "bad"),
    [(key, bad) for key in _RANGED for bad in _outside(key)]
    + [("timezone", "Mars/Phobos"), ("timezone", "Sydney")],
)
def test_value_settings_refuses_is_refused(
    tmp_path: Path, capsys, key: str, bad: str, local: bool
) -> None:
    config_dir = _config(tmp_path)

    with pytest.raises(SystemExit) as exc:
        _run(config_dir, key, bad, local=local)

    assert exc.value.code == 1
    assert f"{key}: {_settings_message(key, bad)}" in capsys.readouterr().err
    assert _stored(config_dir, key) is None
    assert not (config_dir / "config.local.json").exists()


@pytest.mark.parametrize(
    ("key", "good"),
    [(key, edge) for key in _RANGED for edge in _bounds(key)]
    + [("timezone", "Australia/Melbourne"), ("timezone", "local")],
)
def test_value_settings_accepts_is_stored(tmp_path: Path, key: str, good: object) -> None:
    config_dir = _config(tmp_path)

    _run(config_dir, key, good if isinstance(good, str) else json.dumps(good))

    assert _stored(config_dir, key) == good


#: Numbers Settings shows read-only, with the range the loader clamps each to and one
#: value on each side of it.
_READ_ONLY = [
    ("agent.tool_approval_timeout_secs", 29, "between 30 and 7200"),
    ("agent.tool_approval_timeout_secs", 99999, "between 30 and 7200"),
    ("agent.subagent_auto_max", 2, "between 3 and 64"),
    ("agent.subagent_auto_max", 65, "between 3 and 64"),
    ("agent.max_subagents", 2, "between 3 and 64, or 0"),
    ("agent.max_subagents", 65, "between 3 and 64, or 0"),
    ("agent.subagent_timeout_secs", 5, "60 or more, or 0"),
]


@pytest.mark.parametrize(("key", "bad", "allowed"), _READ_ONLY)
def test_number_the_loader_would_clamp_is_refused(
    tmp_path: Path, capsys, key: str, bad: int, allowed: str
) -> None:
    """Settings has no rule for these, so the command stored the value, printed it as
    set, and the next load used another one and warned of a tampered file."""
    assert _editable_config_spec(key) is None
    config_dir = _config(tmp_path)

    with pytest.raises(SystemExit) as exc:
        _run(config_dir, key, str(bad))

    assert exc.value.code == 1
    assert f"{key}: must be {allowed}" in capsys.readouterr().err
    assert _stored(config_dir, key) is None


@pytest.mark.parametrize(
    ("key", "good"),
    [
        ("agent.tool_approval_timeout_secs", 30),
        ("agent.tool_approval_timeout_secs", 7200),
        ("agent.subagent_auto_max", 3),
        ("agent.max_subagents", 0),
        ("agent.max_subagents", 64),
        ("agent.subagent_timeout_secs", 0),
        ("agent.subagent_timeout_secs", 60),
        ("agent.subagent_timeout_secs", 100000),
    ],
)
def test_number_the_loader_keeps_is_stored(tmp_path: Path, key: str, good: int) -> None:
    config_dir = _config(tmp_path)

    _run(config_dir, key, str(good))

    assert _stored(config_dir, key) == good


def test_object_value_is_checked_leaf_by_leaf(tmp_path: Path, capsys) -> None:
    key = "session.max_per_creator"
    bad = _outside(key)[1]
    config_dir = _config(tmp_path)

    with pytest.raises(SystemExit) as exc:
        _run(config_dir, "session", json.dumps({"max_per_creator": json.loads(bad)}))

    assert exc.value.code == 1
    assert f"session: {key}: {_settings_message(key, bad)}" in capsys.readouterr().err
    assert _stored(config_dir, "session") is None


def test_rule_with_a_clamp_function_keeps_its_current_write(tmp_path: Path) -> None:
    """Settings stores the clamped value for such a key, and the loader clamps the same."""
    key = "session.compact_wait_secs"
    spec = _editable_config_spec(key)
    assert spec is not None and spec.get("clamp_fn")
    below = spec["min"] - 1
    config_dir = _config(tmp_path)

    _run(config_dir, key, json.dumps(below))

    assert _stored(config_dir, key) == below


@pytest.mark.parametrize("local", [False, True])
@pytest.mark.parametrize(
    ("key", "bad", "floor"),
    [
        ("memory.history_max_days", "-5", "0"),
        ("memory.history_max_days", "-1", "0"),
        ("memory.history_idle_hours", "-5", "0.5"),
        ("memory.history_idle_hours", "0.1", "0.5"),
    ],
)
def test_history_number_the_loader_replaces_is_refused(
    tmp_path: Path, capsys, key: str, bad: str, floor: str, local: bool
) -> None:
    """The Memory page writes these by its own route, so no PATCH rule covers them."""
    config_dir = _config(tmp_path)
    section, leaf = key.split(".")

    for target, value in ((key, bad), (section, json.dumps({leaf: json.loads(bad)}))):
        with pytest.raises(SystemExit) as exc:
            _run(config_dir, target, value, local=local)

        assert exc.value.code == 1
        assert f"{key}: must be {floor} or more" in capsys.readouterr().err
    assert _stored(config_dir, section) is None
    assert not (config_dir / "config.local.json").exists()


@pytest.mark.parametrize(
    ("key", "good"),
    [
        ("memory.history_max_days", 0),
        ("memory.history_max_days", 30),
        ("memory.history_idle_hours", 0.5),
        ("memory.history_idle_hours", 48),
    ],
)
def test_history_number_the_loader_keeps_is_stored(tmp_path: Path, key: str, good: float) -> None:
    from kiro_crew.config import KiroCrewConfig

    config_dir = _config(tmp_path)

    _run(config_dir, key, json.dumps(good))

    assert _stored(config_dir, key) == good
    with patch("kiro_crew.config.loader.config_dir", return_value=config_dir):
        loaded = KiroCrewConfig.load()
    assert getattr(loaded.memory, key.split(".")[1]) == good


def test_number_settings_has_no_rule_for_is_stored(tmp_path: Path) -> None:
    key = "memory.history_max_days"
    assert _editable_config_spec(key) is None
    config_dir = _config(tmp_path)

    _run(config_dir, key, "100000")

    assert _stored(config_dir, key) == 100000
