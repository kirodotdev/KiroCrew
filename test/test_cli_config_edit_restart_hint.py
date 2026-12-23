"""``config edit`` says when a running gateway needs a restart, as ``config set`` does.

The keyed ``config set`` and a ``--file`` install print ``Restart the gateway for a
running instance to pick up: <key> (kirocrew restart)`` for each ``restart=True`` leaf
whose value they moved (``_print_restart_hint``). A ``config edit`` save replaces
``config.json`` whole, as a ``--file`` install does, and prints the line through the
same code, per top-level key of the file before the edit and after it; a file that
held no config object before the edit counts as empty there. A hot key, an edit that
changes only the file's layout, a value edited to one that compares equal to it (``1``
to ``true``), a leaf ``config.local.json`` shadows, a top-level key with a literal dot
and an edit that is not saved ask for nothing.

The editor is replaced in every test, so no program is started. Tests named
``test_control_...`` hold on the code without the line too. The conftest pins
``KIROCREW_HOME`` per test, so ``config_dir()`` is a fresh temp dir.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Callable

import pytest

from kiro_crew.cli_config import _config_cmd
from kiro_crew.config import loosening_provenance as lp
from kiro_crew.config.loader import config_dir, config_path, update_config_locked

HINT = "Restart the gateway for a running instance to pick up"
WAIT = "agent.admit_wait_secs"
PORT = "dashboard.entry_port"
BASE = {
    "agent": {"admit_wait_secs": 60, "log_level": "INFO"},
    "dashboard": {"entry_port": 18081},
}


def _line(*keys: str) -> str:
    return f"{HINT}: {', '.join(keys)} (kirocrew restart)"


def _restart_lines(out: str) -> list[str]:
    return [line for line in out.splitlines() if line.startswith(HINT)]


def _stored() -> dict:
    return json.loads(config_path().read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def seeded(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """A ``config.json`` the product's own writer stored, read as it is on disk."""
    _floor_monkeypatch.setattr(lp, "enforcement_active", lambda: False)
    update_config_locked(config_path(), mutate=lambda _cur: json.loads(json.dumps(BASE)))


def _edit(
    monkeypatch: pytest.MonkeyPatch,
    change: Callable[[dict], None] | None = None,
    *,
    text: str | None = None,
    indent: int = 2,
    status: int = 0,
    meanwhile: Callable[[dict], dict] | None = None,
) -> None:
    """Run ``config edit`` with an editor that saves *change* (or *text*) over the copy.

    With neither, the editor returns without saving, as a launcher that does not wait.
    *meanwhile* is a write another process makes to ``config.json`` while the editor is open.
    """

    def save(path: Path) -> None:
        if text is not None:
            path.write_text(text, encoding="utf-8")
        elif change is not None:
            doc = json.loads(path.read_text(encoding="utf-8"))
            change(doc)
            path.write_text(json.dumps(doc, indent=indent) + "\n", encoding="utf-8")
        if meanwhile is not None:
            update_config_locked(config_path(), mutate=meanwhile)

    def run_editor(_editor: str, path: Path) -> int:
        save(Path(path))
        return status

    monkeypatch.setattr("kiro_crew.cli_config._run_editor", run_editor)
    monkeypatch.setenv("EDITOR", "fake-editor")
    _config_cmd(argparse.Namespace(config_action="edit"))


def test_an_edit_that_moves_a_restart_key_asks_for_a_restart(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    _edit(monkeypatch, lambda doc: doc["agent"].update(admit_wait_secs=120))
    out = capsys.readouterr().out.splitlines()
    assert _stored()["agent"]["admit_wait_secs"] == 120
    assert [line for line in out if line.startswith(HINT)] == [_line(WAIT)]
    # After the success line, where the keyed write and the install print theirs.
    saved = next(i for i, line in enumerate(out) if line.startswith("✅ Saved"))
    assert out.index(_line(WAIT)) > saved


def test_an_edit_that_drops_a_restart_key_asks_for_a_restart(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    _edit(monkeypatch, lambda doc: doc["agent"].pop("admit_wait_secs"))
    assert _restart_lines(capsys.readouterr().out) == [_line(WAIT)]


def test_an_edit_that_drops_a_section_asks_for_a_restart_for_its_key(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    _edit(monkeypatch, lambda doc: doc.pop("dashboard"))
    assert "dashboard" not in _stored()
    assert _restart_lines(capsys.readouterr().out) == [_line(PORT)]


def test_an_edit_that_adds_a_section_asks_for_a_restart_for_its_key(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    _edit(monkeypatch, lambda doc: doc.update(instances={"tunnel_base_port": 18200}))
    assert _restart_lines(capsys.readouterr().out) == [_line("instances.tunnel_base_port")]


def test_restart_keys_in_two_sections_are_named_in_one_line(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    def change(doc: dict) -> None:
        doc["agent"]["admit_wait_secs"] = 120
        doc["dashboard"]["entry_port"] = 18082

    _edit(monkeypatch, change)
    assert _restart_lines(capsys.readouterr().out) == [_line(WAIT, PORT)]


def test_restart_keys_are_named_in_the_old_files_order_then_the_new_keys(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    update_config_locked(config_path(), mutate=lambda _cur: {"dashboard": {"entry_port": 18081}})
    edited = {"agent": {"admit_wait_secs": 120}, "dashboard": {"entry_port": 18082}}
    _edit(monkeypatch, text=json.dumps(edited))
    # The saved file holds the new section first; the line follows the file before the edit.
    assert [top for top in _stored() if top != "meta"] == ["agent", "dashboard"]
    assert _restart_lines(capsys.readouterr().out) == [_line(PORT, WAIT)]


@pytest.mark.parametrize(
    "unreadable", ["{not json", "[120]"], ids=["invalid-json", "not-an-object"]
)
def test_a_file_that_held_no_config_object_counts_as_empty_before_the_edit(
    monkeypatch: pytest.MonkeyPatch, capsys, unreadable: str
) -> None:
    config_path().write_text(unreadable, encoding="utf-8")
    _edit(monkeypatch, text=json.dumps(BASE))
    assert _stored()["agent"]["admit_wait_secs"] == 60
    assert _restart_lines(capsys.readouterr().out) == [_line(WAIT, PORT)]


def test_an_edit_and_a_keyed_write_print_the_same_line(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    _edit(monkeypatch, lambda doc: doc["agent"].update(admit_wait_secs=120))
    edited = _restart_lines(capsys.readouterr().out)
    _config_cmd(
        argparse.Namespace(
            config_action="set",
            key=WAIT,
            value="180",
            value_base64=None,
            file=None,
            local=False,
        )
    )
    assert edited == _restart_lines(capsys.readouterr().out) == [_line(WAIT)]


def test_control_a_hot_key_edit_asks_for_nothing(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    _edit(monkeypatch, lambda doc: doc["agent"].update(log_level="ERROR"))
    out = capsys.readouterr().out
    assert _stored()["agent"]["log_level"] == "ERROR"
    assert "✅ Saved" in out
    assert _restart_lines(out) == []


def test_control_a_value_edited_to_one_that_compares_equal_asks_for_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    update_config_locked(
        config_path(), mutate=lambda cur: {**cur, "agent": {**cur["agent"], "admit_wait_secs": 1}}
    )
    # The helper compares the two values with ``==``, under which 1 equals true.
    _edit(monkeypatch, lambda doc: doc["agent"].update(admit_wait_secs=True))
    out = capsys.readouterr().out
    assert _stored()["agent"]["admit_wait_secs"] is True
    assert "✅ Saved" in out
    assert _restart_lines(out) == []


def test_control_a_layout_only_edit_asks_for_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    _edit(monkeypatch, lambda doc: None, indent=6)
    out = capsys.readouterr().out
    assert "✅ Saved" in out
    assert _restart_lines(out) == []


def test_control_a_restart_key_the_overlay_shadows_asks_for_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    (config_dir() / "config.local.json").write_text(
        json.dumps({"agent": {"admit_wait_secs": 45}}), encoding="utf-8"
    )
    _edit(monkeypatch, lambda doc: doc["agent"].update(admit_wait_secs=120))
    out = capsys.readouterr().out
    assert _stored()["agent"]["admit_wait_secs"] == 120
    assert _restart_lines(out) == []


def test_control_a_top_level_key_with_a_literal_dot_asks_for_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    _edit(monkeypatch, lambda doc: doc.update({WAIT: 120}))
    out = capsys.readouterr().out
    assert _stored()[WAIT] == 120
    assert _restart_lines(out) == []


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({"change": lambda doc: doc["agent"].update(admit_wait_secs=120), "status": 1}, 1),
        ({"text": '{"agent": {"admit_wait_secs": 120'}, 1),
        ({"text": "[120]"}, 1),
        ({}, 0),
        (
            {
                "change": lambda doc: doc["agent"].update(admit_wait_secs=120),
                "meanwhile": lambda cur: {**cur, "agent": {**cur["agent"], "log_level": "DEBUG"}},
            },
            1,
        ),
    ],
    ids=["editor-failed", "invalid-json", "not-an-object", "nothing-saved", "changed-while-open"],
)
def test_control_an_edit_that_is_not_saved_asks_for_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys, kwargs: dict, code: int
) -> None:
    try:
        _edit(monkeypatch, **kwargs)
    except SystemExit as stop:
        assert stop.code == code
    else:
        assert code == 0
    assert _stored()["agent"]["admit_wait_secs"] == 60
    assert _restart_lines(capsys.readouterr().out) == []


def test_an_overlay_nested_past_the_decoder_limit_still_gets_the_restart_line(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """``json.loads`` raises ``RecursionError`` on it; the overlay then counts as empty."""
    depth = 100_000
    (config_dir() / "config.local.json").write_text(
        '{"x": ' + "[" * depth + "]" * depth + "}", encoding="utf-8"
    )
    _edit(monkeypatch, lambda doc: doc["agent"].update(admit_wait_secs=120))
    assert _stored()["agent"]["admit_wait_secs"] == 120
    assert _restart_lines(capsys.readouterr().out) == [_line(WAIT)]


@pytest.mark.parametrize("spelling", ["yolo", "dangerouslySkipPermissions"])
def test_an_edit_of_an_older_spelling_asks_for_a_restart_for_its_current_name(
    monkeypatch: pytest.MonkeyPatch, capsys, spelling: str
) -> None:
    _edit(monkeypatch, lambda doc: doc["agent"].update({spelling: True}))
    capsys.readouterr()
    _edit(monkeypatch, lambda doc: doc["agent"].update({spelling: False}))
    assert _restart_lines(capsys.readouterr().out) == [
        _line("agent.dangerously_skip_permissions")
    ]
