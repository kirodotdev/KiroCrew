"""``config set --file`` on ``config.json`` prints the keyed base write's shadow warning.

A keyed ``config set <key> <value>`` of a leaf ``config.local.json`` also sets prints a
stderr warning per overlay key that decides a written leaf, because the saved value
does not load. A ``--file`` install on ``config.json`` prints that warning too, by the
keyed write's rule with each top-level key of the document as the written key. A
top-level key with a literal dot names no section and is left out. The reserved top-level
keys (``meta``, ``agent_template_pane``, ``orchestrator``) are not named either: that rule
leaves out a key no reader takes from the overlay. A ``--local`` install, a refused
install and a document that leaves the overlay's keys alone print none.

Tests named ``test_control_...`` hold on the code without the warning too. Every test
builds its config files and its document under its own ``tmp_path``.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from kiro_crew.cli_config import _config_cmd

SHADOW = "is also set in config.local.json"
RESTART = "Restart the gateway for a running instance to pick up"
BASE = {"agent": {"log_level": "INFO", "admit_wait_secs": 60}, "session": {"autocompact_pct": 80}}


def _home(root: Path, name: str, overlay: object | None = None) -> Path:
    home = root / name / "crew"
    home.mkdir(parents=True)
    (home / "config.json").write_text(json.dumps(BASE), encoding="utf-8")
    if overlay is not None:
        (home / "config.local.json").write_text(json.dumps(overlay), encoding="utf-8")
    return home


def _run(home: Path, **fields: object) -> None:
    args = argparse.Namespace(
        config_action="set",
        key=fields.get("key"),
        value=fields.get("value"),
        value_base64=None,
        file=fields.get("file"),
        local=fields.get("local", False),
    )
    with (
        patch("kiro_crew.cli_config.config_path", return_value=home / "config.json"),
        patch("kiro_crew.cli_config.config_local_path", return_value=home / "config.local.json"),
        patch("kiro_crew.config.loader.config_path", return_value=home / "config.json"),
        patch("kiro_crew.config.loader.config_dir", return_value=home),
        patch("kiro_crew.cli_config.sel"),
    ):
        _config_cmd(args)


def _install(home: Path, doc: object, *, local: bool = False) -> None:
    path = home.parent / "doc.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    _run(home, file=str(path), local=local)


def _shadow_lines(err: str) -> list[str]:
    return [line for line in err.splitlines() if SHADOW in line]


def _named(err: str) -> list[str]:
    """The key each shadow line names, in the order the lines print."""
    return [line.split()[1] for line in _shadow_lines(err)]


def _stored(home: Path, *path: str) -> object:
    node: object = json.loads((home / "config.json").read_text(encoding="utf-8"))
    for part in path:
        assert isinstance(node, dict)
        node = node[part]
    return node


def test_an_install_names_a_leaf_the_overlay_sets_and_saves_the_document(
    tmp_path: Path, capsys
) -> None:
    home = _home(tmp_path, "a", {"agent": {"log_level": "DEBUG"}})
    _install(home, {"agent": {"log_level": "WARNING", "admit_wait_secs": 60}})
    captured = capsys.readouterr()
    assert captured.out.startswith("✅ Config loaded from ")
    assert _shadow_lines(captured.err) == [
        "\u26a0\ufe0f  agent.log_level is also set in config.local.json, which overrides config.json, "
        "so the value just saved does not apply until that key is removed there. "
        "`kirocrew config get agent.log_level` shows the value that loads; "
        "`kirocrew config set --local agent.log_level <value>` changes it."
    ]
    assert _stored(home, "agent", "log_level") == "WARNING"


def test_an_install_and_a_keyed_write_print_the_same_line_for_one_leaf(
    tmp_path: Path, capsys
) -> None:
    overlay = {"agent": {"log_level": "DEBUG"}}
    keyed = _home(tmp_path, "keyed", overlay)
    _run(keyed, key="agent.log_level", value="WARNING")
    from_keyed = _shadow_lines(capsys.readouterr().err)
    installed = _home(tmp_path, "installed", overlay)
    _install(installed, {"agent": {"log_level": "WARNING", "admit_wait_secs": 60}})
    from_install = _shadow_lines(capsys.readouterr().err)
    assert len(from_keyed) == 1
    assert from_install == from_keyed


def test_an_overlay_scalar_at_a_section_names_that_section_once(tmp_path: Path, capsys) -> None:
    home = _home(tmp_path, "a", {"agent": "off"})
    _install(home, {"agent": {"log_level": "WARNING", "admit_wait_secs": 60}})
    assert _named(capsys.readouterr().err) == ["agent"]


def test_leaves_in_two_sections_are_named_in_sorted_order(tmp_path: Path, capsys) -> None:
    overlay = {"agent": {"log_level": "DEBUG"}, "session": {"autocompact_pct": 70}}
    home = _home(tmp_path, "a", overlay)
    # The document lists the later section first.
    _install(
        home,
        {
            "session": {"autocompact_pct": 80},
            "agent": {"log_level": "WARNING", "admit_wait_secs": 60},
        },
    )
    assert _named(capsys.readouterr().err) == ["agent.log_level", "session.autocompact_pct"]


def test_six_shadowed_leaves_are_named_in_sorted_order(tmp_path: Path, capsys) -> None:
    overlay = {
        "timezone": "UTC",
        "session": {"autocompact_pct": 70},
        "memory": {"backup_enabled": False},
        "agent": {"log_level": "DEBUG", "admit_wait_secs": 30, "chat_turn_timeout_secs": 900},
    }
    document = {
        "timezone": "local",
        "session": {"autocompact_pct": 80},
        "memory": {"backup_enabled": True},
        "agent": {"log_level": "WARNING", "admit_wait_secs": 60, "chat_turn_timeout_secs": 1200},
    }
    home = _home(tmp_path, "a", overlay)
    _install(home, document)
    assert _named(capsys.readouterr().err) == [
        "agent.admit_wait_secs",
        "agent.chat_turn_timeout_secs",
        "agent.log_level",
        "memory.backup_enabled",
        "session.autocompact_pct",
        "timezone",
    ]


def test_a_value_equal_to_the_overlays_is_named_as_the_keyed_write_names_it(
    tmp_path: Path, capsys
) -> None:
    overlay = {"agent": {"log_level": "DEBUG"}}
    keyed = _home(tmp_path, "keyed", overlay)
    _run(keyed, key="agent.log_level", value="DEBUG")
    from_keyed = _named(capsys.readouterr().err)
    installed = _home(tmp_path, "installed", overlay)
    _install(installed, {"agent": {"log_level": "DEBUG", "admit_wait_secs": 60}})
    assert _named(capsys.readouterr().err) == from_keyed == ["agent.log_level"]


def test_a_shadowed_mapping_key_with_a_dot_is_named_by_its_parent(tmp_path: Path, capsys) -> None:
    overlay = {"agent": {"model_context_tokens": {"custom.v1": 200000}}}
    home = _home(tmp_path, "a", overlay)
    _install(
        home, {"agent": {"model_context_tokens": {"custom.v1": 100000}, "admit_wait_secs": 60}}
    )
    assert _named(capsys.readouterr().err) == ["agent.model_context_tokens"]


@pytest.mark.parametrize("first", ["agent", "session"])
def test_the_keys_named_together_are_decided_by_one_read_of_the_overlay(
    tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch, first: str
) -> None:
    """Each read of the overlay answers another document; one of them decides the lines.

    The reader alternates between an overlay that sets a leaf of ``agent`` and one that
    sets a leaf of ``session``, and the document writes both leaves, in either order. A
    judgement per top-level key would name both leaves or neither.
    """
    from kiro_crew import cli_config

    overlays = [{"agent": {"log_level": "DEBUG"}}, {"session": {"autocompact_pct": 70}}]
    reads: list[dict] = []

    def _changing_overlay() -> dict:
        reads.append(overlays[len(reads) % 2])
        return reads[-1]

    monkeypatch.setattr(cli_config, "_read_overlay", _changing_overlay)
    sections = {
        "agent": {"log_level": "WARNING", "admit_wait_secs": 60},
        "session": {"autocompact_pct": 80},
    }
    home = _home(tmp_path, "a", overlays[0])
    _install(home, {first: sections[first], **sections})
    assert _named(capsys.readouterr().err) in (["agent.log_level"], ["session.autocompact_pct"])


def test_the_restart_line_and_the_shadow_line_name_their_own_keys(tmp_path: Path, capsys) -> None:
    home = _home(tmp_path, "a", {"agent": {"log_level": "DEBUG"}})
    _install(home, {"agent": {"log_level": "WARNING", "admit_wait_secs": 120}})
    captured = capsys.readouterr()
    assert _named(captured.err) == ["agent.log_level"]
    restart = [line for line in captured.out.splitlines() if line.startswith(RESTART)]
    assert restart == [f"{RESTART}: agent.admit_wait_secs (kirocrew restart)"]


@pytest.mark.parametrize(
    ("top", "in_document", "in_overlay"),
    [
        ("meta", {"installed": "document"}, {"installed": "overlay"}),
        ("orchestrator", {"made_up": 1}, {"made_up": 2}),
        ("agent_template_pane", False, True),
    ],
)
def test_a_reserved_top_level_key_is_not_named_beside_a_shadowed_leaf(
    tmp_path: Path, capsys, top: str, in_document: object, in_overlay: object
) -> None:
    home = _home(tmp_path, "a", {top: in_overlay, "agent": {"log_level": "DEBUG"}})
    _install(home, {top: in_document, "agent": {"log_level": "WARNING", "admit_wait_secs": 60}})
    assert _named(capsys.readouterr().err) == ["agent.log_level"]


def test_control_a_document_meta_is_replaced_by_the_stamp_and_prints_no_shadow_line(
    tmp_path: Path, capsys
) -> None:
    home = _home(tmp_path, "a", {"meta": {"installed": "overlay"}})
    _install(home, {"meta": {"installed": "document"}, "agent": {"admit_wait_secs": 60}})
    assert _shadow_lines(capsys.readouterr().err) == []
    stamp = _stored(home, "meta")
    assert isinstance(stamp, dict)
    assert sorted(stamp) == ["lastTouchedAt", "lastTouchedVersion"]


def test_control_a_document_that_leaves_the_overlay_leaf_alone_prints_no_shadow_line(
    tmp_path: Path, capsys
) -> None:
    home = _home(tmp_path, "a", {"agent": {"log_level": "DEBUG"}})
    _install(home, {"agent": {"admit_wait_secs": 90}, "session": {"autocompact_pct": 80}})
    assert _shadow_lines(capsys.readouterr().err) == []


def test_control_no_overlay_file_prints_no_shadow_line(tmp_path: Path, capsys) -> None:
    home = _home(tmp_path, "a")
    _install(home, {"agent": {"log_level": "WARNING", "admit_wait_secs": 60}})
    assert _shadow_lines(capsys.readouterr().err) == []


def test_control_an_overlay_that_does_not_parse_prints_no_shadow_line(
    tmp_path: Path, capsys
) -> None:
    home = _home(tmp_path, "a")
    (home / "config.local.json").write_text('{"agent": {"log_level": ', encoding="utf-8")
    _install(home, {"agent": {"log_level": "WARNING", "admit_wait_secs": 60}})
    assert _shadow_lines(capsys.readouterr().err) == []


def test_control_a_local_install_prints_no_shadow_line(tmp_path: Path, capsys) -> None:
    home = _home(tmp_path, "a", {"agent": {"log_level": "DEBUG"}})
    _install(home, {"agent": {"log_level": "WARNING"}}, local=True)
    captured = capsys.readouterr()
    assert captured.out.startswith("✅ Overlay loaded from ")
    assert _shadow_lines(captured.err) == []


def test_control_an_empty_object_over_an_overlay_object_prints_no_shadow_line(
    tmp_path: Path, capsys
) -> None:
    home = _home(tmp_path, "a", {"agent": {"log_level": "DEBUG"}})
    _install(home, {"agent": {}, "session": {"autocompact_pct": 80}})
    assert _shadow_lines(capsys.readouterr().err) == []


def test_control_a_top_level_key_with_a_literal_dot_prints_no_shadow_line(
    tmp_path: Path, capsys
) -> None:
    overlay = {"agent.log_level": "DEBUG", "agent": {"log_level": "DEBUG"}}
    home = _home(tmp_path, "a", overlay)
    _install(home, {"agent.log_level": "WARNING", "agent": {"admit_wait_secs": 60}})
    assert _shadow_lines(capsys.readouterr().err) == []


def test_control_a_json_array_is_refused_without_a_shadow_line(tmp_path: Path, capsys) -> None:
    home = _home(tmp_path, "a", {"agent": {"log_level": "DEBUG"}})
    with pytest.raises(SystemExit) as raised:
        _install(home, ["agent"])
    assert raised.value.code == 1
    assert _shadow_lines(capsys.readouterr().err) == []
    assert _stored(home, "agent", "log_level") == "INFO"


def test_control_a_missing_workspace_dir_is_refused_without_a_shadow_line(
    tmp_path: Path, capsys
) -> None:
    home = _home(tmp_path, "a", {"agent": {"log_level": "DEBUG"}})
    doc = {
        "agent": {"log_level": "WARNING"},
        "workspaces": {"w": {"dir": str(home.parent / "no-such-dir")}},
    }
    with pytest.raises(SystemExit) as raised:
        _install(home, doc)
    assert raised.value.code == 1
    assert _shadow_lines(capsys.readouterr().err) == []
    assert _stored(home, "agent", "log_level") == "INFO"


@pytest.mark.parametrize("section", ["role_models", "role_efforts"])
def test_an_install_does_not_name_a_role_the_loader_drops(
    tmp_path: Path, capsys, section: str
) -> None:
    value = "claude-x" if section == "role_models" else "high"
    overlay = {"agent": {section: {"review": value, "background": value}}}
    home = _home(tmp_path, section, overlay)
    _install(home, {"agent": {section: {"review": value, "background": value}}})
    assert _named(capsys.readouterr().err) == [f"agent.{section}.background"]
