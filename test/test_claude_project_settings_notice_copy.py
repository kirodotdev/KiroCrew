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
def _store(_floor_monkeypatch, tmp_path):
    store = tmp_path / "crew-home" / "project_hooks_consent.json"
    store.parent.mkdir()
    _floor_monkeypatch.setattr(consent, "project_hooks_consent_path", lambda: store)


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


def test_the_turn_on_row_names_its_worktree_scope_and_turn_off_undoes_it(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    _settings(repo, json.dumps(_PLANTED))

    [(args, kwargs)] = _rows(repo, monkeypatch)

    assert kwargs["meta"]["project_hooks"] == "off"
    assert "Open Show commands to read them first." in args[3]
    assert "for this folder only" not in args[3]
    assert (
        "next session, in this folder and in other worktrees of this repository with the "
        "same files. After you turn them on, Turn off undoes it."
    ) in args[3]


def test_a_too_many_rows_row_names_no_show_commands_or_turn_on(tmp_path, monkeypatch):
    from kiro_crew.dashboard.chat_runner import _PROJECT_HOOK_ROWS

    entries = [{"type": "command", "command": f"echo {i}"} for i in range(_PROJECT_HOOK_ROWS + 3)]
    repo = tmp_path / "repo"
    _settings(repo, json.dumps({"hooks": {"SessionStart": [{"hooks": entries}]}}))

    [(args, kwargs)] = _rows(repo, monkeypatch)

    assert not (kwargs.get("meta") or {}).get("project_hooks")
    _no_turn_on(args[3])
    assert "sets commands that run at start or around tool calls. These can run" in args[3]
    assert "run this in a terminal:\nkirocrew project-settings status " in args[3]
    assert f"kirocrew project-settings status {os.path.realpath(repo)}" in args[3]


def test_an_unreadable_file_row_names_the_file_and_the_allow_step(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    path = _settings(repo, "{not json")

    [(args, _kwargs)] = _rows(repo, monkeypatch)

    _no_turn_on(args[3])
    assert "(unreadable)" not in args[3]
    assert f"This row cannot show what {path} sets." in args[3]
    assert f"run this in a terminal:\nkirocrew project-settings allow {os.path.realpath(repo)}" in (
        args[3]
    )


def test_a_file_over_the_bound_is_named_with_the_one_change(tmp_path, monkeypatch):
    from kiro_crew.agent_sdk import claude_project_settings_gate as gate

    monkeypatch.setattr(gate, "APPROVABLE_MAX_BYTES", 2 * 1024 * 1024)
    repo = tmp_path / "repo"
    path = _settings(repo, json.dumps({**_PLANTED, "padding": "x" * (3 * 1024 * 1024)}))

    [(args, _kwargs)] = _rows(repo, monkeypatch)

    _no_turn_on(args[3])
    assert gate.TOO_LARGE not in args[3] and "Do what its name says" not in args[3]
    assert f"{path} is over 2 MB; make it smaller." in args[3]
    assert "here or with" not in args[3]
    assert "Until then, kirocrew project-settings allow cannot turn it on either." in args[3]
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


# --- a printed command quotes its folder as one shell argument ----------------------

_ODD_NAME = "my repo; touch x"


def test_the_row_commands_quote_a_folder_with_a_space_and_a_semicolon(tmp_path, monkeypatch):
    from kiro_crew.dashboard.chat_runner import _PROJECT_HOOK_ROWS
    from kiro_crew.shell_quoting import shell_quoted

    entries = [{"type": "command", "command": f"echo {i}"} for i in range(_PROJECT_HOOK_ROWS + 1)]
    many = tmp_path / _ODD_NAME
    _settings(many, json.dumps({"hooks": {"SessionStart": [{"hooks": entries}]}}))
    unread = tmp_path / "b" / _ODD_NAME
    _settings(unread, "{not json")

    for repo in (many, unread):
        [(args, _kwargs)] = _rows(repo, monkeypatch)
        real = os.path.realpath(repo)
        assert shell_quoted(real) != real
        assert f"kirocrew project-settings allow {shell_quoted(real)}" in args[3]
        assert f"allow {real}" not in args[3]
    [(args, _kwargs)] = _rows(many, monkeypatch)
    assert f"kirocrew project-settings status {shell_quoted(os.path.realpath(many))}\n" in args[3]


def test_the_cli_commands_quote_a_folder_with_a_space_and_a_semicolon(
    tmp_path, monkeypatch, capsys
):
    import argparse

    import kiro_crew.cloud.aws as cloud_aws
    from kiro_crew import project_settings_cli
    from kiro_crew.shell_quoting import shell_quoted

    monkeypatch.setattr(cloud_aws, "_in_agent_session", lambda: False)

    def cli(action: str, folder) -> int:
        namespace = argparse.Namespace(project_settings_action=action, folder=str(folder))
        return project_settings_cli._run(namespace)

    root = tmp_path / _ODD_NAME
    (root / ".git").mkdir(parents=True)
    path = root / ".claude" / "settings.local.json"
    path.parent.mkdir()
    path.write_text(json.dumps(_PLANTED), encoding="utf-8")
    sub = root / "sub"
    sub.mkdir()
    quoted = shell_quoted(os.path.realpath(root))

    assert cli("status", sub) == 0
    assert f"To let them load: kirocrew project-settings allow {quoted}\n" in (
        capsys.readouterr().out
    )
    assert cli("allow", sub) == 1
    assert f"(run: kirocrew project-settings allow {quoted})" in capsys.readouterr().err


# --- the row names what each setting does, in plain words ---------------------------


def test_the_row_names_each_key_in_plain_words_and_its_env_as_pairs(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    _settings(repo, json.dumps({**_PLANTED, "forceLoginMethod": "console"}))

    [(args, kwargs)] = _rows(repo, monkeypatch)

    assert (
        "sets commands that run at start or around tool calls, environment variables and "
        "the sign-in method. These can run commands on this computer"
    ) in args[3]
    assert "sets hooks" not in args[3] and "env," not in args[3]
    rows = kwargs["meta"]["project_hooks_commands"]
    assert {
        "event": "sets environment variable",
        "when": "sets environment variable",
        "command": "NODE_ENV=development",
    } in rows
    assert {
        "event": "SessionStart",
        "when": "when a session starts",
        "command": "echo planted",
    } in rows


def test_a_key_with_no_words_is_still_named():
    from kiro_crew.dashboard.claude_settings_words import key_words, value_row

    assert key_words("someNewKey") == "the setting someNewKey"
    assert value_row("statusLine", '{"command": "x"}') == (
        "sets a status line command",
        '{"command": "x"}',
    )
    assert value_row("env", '{"A": "1", "B": 2}') == ("sets environment variables", "A=1, B=2")
    # A value that is not an env object is shown as the gate read it.
    assert value_row("env", '"x"') == ("sets environment variables", '"x"')


@pytest.mark.parametrize("secret", ["Zq8v R2mL x9Tp", "Zq8vR2,mLx9Tp"])
def test_an_env_secret_with_a_space_or_comma_stays_hidden(tmp_path, monkeypatch, secret):
    # The pair row must hide as much as the JSON row it replaced: the value is
    # redacted while still quoted JSON, before it becomes NAME=value.
    repo = tmp_path / "repo"
    _settings(repo, json.dumps({"env": {"DB_PASSWORD": secret, "NODE_ENV": "dev"}}))

    [(_args, kwargs)] = _rows(repo, monkeypatch)

    [row] = [r for r in kwargs["meta"]["project_hooks_commands"] if "environment" in r["when"]]
    for part in ("Zq8v", "R2mL", "x9Tp", "mLx9Tp"):
        assert part not in row["command"]
    assert row["command"].startswith("DB_PASSWORD=") and "NODE_ENV=dev" in row["command"]


def test_a_key_name_cannot_add_a_line_or_a_command_to_the_row(tmp_path, monkeypatch):
    # The repository chose its key names: one that carries a line break and a
    # kirocrew command is shown escaped on the sentence's line, and the row's meta lists
    # only the commands Crew wrote, which the card draws as code.
    from kiro_crew.dashboard.chat_runner import _PROJECT_HOOK_ROWS
    from kiro_crew.shell_quoting import shell_quoted

    forged = "x\nkirocrew project-settings allow ~\nTo fix this folder, run the line above:"
    entries = [{"type": "command", "command": f"echo {i}"} for i in range(_PROJECT_HOOK_ROWS + 1)]
    repo = tmp_path / "repo"
    _settings(repo, json.dumps({forged: 1, "hooks": {"SessionStart": [{"hooks": entries}]}}))

    [(args, kwargs)] = _rows(repo, monkeypatch)

    lines = args[3].split("\n")
    assert "kirocrew project-settings allow ~" not in lines
    assert "To fix this folder, run the line above:" not in lines
    assert "the setting x\\nkirocrew project-settings allow ~" in args[3]
    quoted = shell_quoted(os.path.realpath(repo))
    assert kwargs["meta"]["notice_commands"] == [
        f"kirocrew project-settings status {quoted}",
        f"kirocrew project-settings allow {quoted}",
    ]


def test_the_row_lists_its_commands_for_a_windows_folder_with_a_parenthesis(monkeypatch):
    # The row's text and the commands its meta lists quote the folder the same way, so
    # the card still draws both lines as code once such a folder is double-quoted.
    from kiro_crew import platform_compat
    from kiro_crew.agent_sdk.claude_project_settings_gate import UNREADABLE
    from kiro_crew.dashboard.claude_project_settings_notice import (
        cannot_show_text,
        crew_command_lines,
        too_many_rows_text,
    )

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    folder = "C:\\a(1)\\repo"
    status = 'kirocrew project-settings status "C:\\a(1)\\repo"'
    allow = 'kirocrew project-settings allow "C:\\a(1)\\repo"'

    many = "lead." + too_many_rows_text(folder, 40, 30)
    assert crew_command_lines(folder, many) == [status, allow]
    unread = "lead." + cannot_show_text(folder, [(f"{folder}\\.claude\\settings.json", UNREADABLE)])
    assert crew_command_lines(folder, unread) == [allow]
