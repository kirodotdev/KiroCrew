"""The Claude settings row's sentence matches what the row offers.

A row with Turn on says the choice covers this folder only and that Turn off undoes it.
A row with no Turn on (too many rows, a file it cannot show) never names Show commands
or Turn on, and a file no yes can cover is named with the one change it needs.
"""

from __future__ import annotations

import asyncio
import json
import os

import pytest

import kiro_crew.project_hooks_consent as consent

_PLANTED = {
    "hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo planted"}]}]},
    "env": {"NODE_ENV": "development"},
}


@pytest.fixture(autouse=True)
def _store(monkeypatch, tmp_path):
    store = tmp_path / "crew-home" / "project_hooks_consent.json"
    store.parent.mkdir()
    monkeypatch.setattr(consent, "project_hooks_consent_path", lambda: store)


def _settings(repo, text: str) -> str:
    path = repo / ".claude" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return os.path.realpath(path)


def _rows(repo, monkeypatch) -> list[tuple]:
    import kiro_crew.dashboard.chat_runner  # noqa: F401 - binds the chat-turn names
    from kiro_crew.dashboard import claude_project_settings_notice as notice
    from kiro_crew.dashboard import state as dashboard_state

    rows: list[tuple] = []
    monkeypatch.setattr(dashboard_state, "append_and_surface", lambda *a, **k: rows.append((a, k)))
    asyncio.run(notice._surface_for_folder(None, object(), str(repo)))
    return rows


def _no_turn_on(row: str) -> None:
    assert "Show commands" not in row
    assert "Turn on loads" not in row and "Turn off" not in row


def test_the_turn_on_row_says_this_folder_only_and_turn_off_undoes_it(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    _settings(repo, json.dumps(_PLANTED))

    [(args, kwargs)] = _rows(repo, monkeypatch)

    assert kwargs["meta"]["project_hooks"] == "off"
    assert "Open Show commands to read them first." in args[3]
    assert "for this folder only. Turn off undoes it." in args[3]


def test_a_too_many_rows_row_names_no_show_commands_or_turn_on(tmp_path, monkeypatch):
    from kiro_crew.dashboard.chat_runner import _PROJECT_HOOK_ROWS

    entries = [{"type": "command", "command": f"echo {i}"} for i in range(_PROJECT_HOOK_ROWS + 3)]
    repo = tmp_path / "repo"
    _settings(repo, json.dumps({"hooks": {"SessionStart": [{"hooks": entries}]}}))

    [(args, kwargs)] = _rows(repo, monkeypatch)

    assert not (kwargs.get("meta") or {}).get("project_hooks")
    _no_turn_on(args[3])
    assert "sets hooks, which can run commands" in args[3]
    assert f"kirocrew project-settings status {os.path.realpath(repo)}" in args[3]


def test_an_unreadable_file_row_names_the_file_and_the_allow_step(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    path = _settings(repo, "{not json")

    [(args, _kwargs)] = _rows(repo, monkeypatch)

    _no_turn_on(args[3])
    assert "(unreadable)" not in args[3]
    assert f"This row cannot show what {path} sets." in args[3]
    assert f"turn it on with: kirocrew project-settings allow {os.path.realpath(repo)}" in args[3]


def test_a_file_over_the_bound_is_named_with_the_one_change(tmp_path, monkeypatch):
    from kiro_crew.agent_sdk import claude_project_settings_gate as gate

    monkeypatch.setattr(gate, "APPROVABLE_MAX_BYTES", 2 * 1024 * 1024)
    repo = tmp_path / "repo"
    path = _settings(repo, json.dumps({**_PLANTED, "padding": "x" * (3 * 1024 * 1024)}))

    [(args, _kwargs)] = _rows(repo, monkeypatch)

    _no_turn_on(args[3])
    assert gate.TOO_LARGE not in args[3] and "Do what its name says" not in args[3]
    assert f"{path} is over 2 MB; make it smaller." in args[3]
    assert "project-settings allow /" not in args[3]


def test_a_protected_link_is_named_with_the_one_change():
    from kiro_crew.agent_sdk.claude_project_settings_gate import SENSITIVE
    from kiro_crew.dashboard.claude_project_settings_notice import cannot_show_text

    text = cannot_show_text("/work/repo", [("/work/repo/.claude/settings.json", SENSITIVE)])

    assert text.startswith(
        " /work/repo/.claude/settings.json links to a protected file; replace the link "
        "with a real file."
    )
    assert "project-settings allow /work/repo" not in text
