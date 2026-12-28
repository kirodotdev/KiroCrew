# SPDX-License-Identifier: Apache-2.0
"""A Bot's directions written as kiro-cli's ``systemPrompt`` reach its workers.

kiro-cli reads ``systemPrompt`` as another spelling of ``prompt`` (``prompt`` wins when
both are set), and so does KAS when it runs the same file (``agent_specs.spec_prompt``).
The Bot's worker merge, Add abilities and the crewmate move read the same field, or the
directions are dropped with no word to the Bot's owner.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew import mate_capabilities, mate_config_migration, mate_worker, mate_worker_kit
from kiro_crew.config import paths

SOP = "Release SOP: tag, build, announce."

BASE = {
    "name": "kirocrew-mate-worker",
    "prompt": "You are the worker.",
    "tools": ["fs_read"],
    "mcpServers": {},
}

TEMPLATE = {
    "name": "release-bot",
    "systemPrompt": SOP,
    "tools": ["*"],
    "mcpServers": {"jira": {"command": "jira-mcp"}},
}


@pytest.fixture
def home(tmp_path, monkeypatch):
    user, mates = tmp_path / "agents", tmp_path / "mates" / "agents"
    user.mkdir()
    mates.mkdir(parents=True)
    (user / "release-bot.json").write_text(json.dumps(TEMPLATE), encoding="utf-8")
    (mates / "kirocrew-mate-worker.json").write_text(json.dumps(BASE), encoding="utf-8")
    _write_bot(mates, {"prompt": ""})
    monkeypatch.setattr(paths, "kiro_agents_dir", lambda: user)
    monkeypatch.setattr(paths, "mate_agents_dir", lambda: mates)
    monkeypatch.setattr(mate_capabilities, "mate_agents_dir", lambda: mates)
    monkeypatch.setattr(mate_capabilities, "binding_is_mate", lambda member: member == "pixel")
    monkeypatch.setattr(mate_worker, "mate_file_for_member", lambda member, config=None: "pixel")
    return mates


def _write_bot(mates, fields: dict) -> None:
    spec = {"name": "pixel", "tools": [], "mcpServers": {}, **fields}
    (mates / "pixel.json").write_text(json.dumps(spec), encoding="utf-8")


def _bot_file(mates) -> dict:
    return json.loads((mates / "pixel.json").read_text(encoding="utf-8"))


def _remove_directions_on_the_bot_page() -> None:
    body = {
        "revision": mate_capabilities.get("pixel", {})["revision"],
        "operations": [{"section": "prompt", "id": "prompt", "action": "remove"}],
    }
    preview = mate_capabilities.preview("pixel", body, {})
    mate_capabilities.put("pixel", {**body, "preview_token": preview["preview_token"]}, {})


def _worker_prompt() -> str:
    return mate_worker.resolve_worker_spec(dict(BASE), "pixel")["prompt"]


def test_a_bot_file_written_with_system_prompt_gives_its_worker_the_directions(home):
    _write_bot(home, {"systemPrompt": SOP})
    assert _worker_prompt() == f"{BASE['prompt']}\n\n{SOP}"


def test_prompt_wins_over_system_prompt_as_kiro_cli_reads_them(home):
    _write_bot(home, {"prompt": "Be brief.", "systemPrompt": SOP})
    assert _worker_prompt() == f"{BASE['prompt']}\n\nBe brief."


def test_add_abilities_from_an_agent_written_with_system_prompt_carries_its_directions(home):
    preview = mate_worker_kit.preview("pixel", {"template": "release-bot"})
    assert preview["directions"] == SOP
    assert {"section": "prompt", "id": "prompt", "change": "added"} in preview["changes"]
    mate_worker_kit.apply("pixel", {"template": "release-bot", "revision": preview["revision"]})
    assert json.loads((home / "pixel.json").read_text(encoding="utf-8"))["prompt"] == SOP
    assert _worker_prompt() == f"{BASE['prompt']}\n\n{SOP}"


def test_add_abilities_shows_the_system_prompt_directions_it_replaces(home):
    _write_bot(home, {"systemPrompt": "Triage SOP."})
    preview = mate_worker_kit.preview("pixel", {"template": "release-bot"})
    assert {"section": "prompt", "id": "prompt", "change": "replaced"} in preview["changes"]
    assert preview["current_directions"] == "Triage SOP."


def test_the_crewmate_move_carries_directions_written_as_system_prompt(home):
    source = mate_config_migration._governed_source("release-bot")
    assert mate_config_migration.migration_file("pixel", BASE, source).get("prompt") == SOP
    _write_bot(home, {"systemPrompt": SOP})
    assert mate_config_migration._read_back("pixel")["prompt"] == SOP


def test_removing_directions_an_add_replaced_leaves_no_system_prompt_behind(home):
    _write_bot(home, {"systemPrompt": "Triage SOP."})
    preview = mate_worker_kit.preview("pixel", {"template": "release-bot"})
    mate_worker_kit.apply("pixel", {"template": "release-bot", "revision": preview["revision"]})
    assert "systemPrompt" not in _bot_file(home)
    _remove_directions_on_the_bot_page()
    assert not _bot_file(home).get("prompt")
    assert _worker_prompt() == BASE["prompt"]


def test_the_bot_page_lists_system_prompt_directions_and_remove_clears_them(home, monkeypatch):
    monkeypatch.setattr(mate_worker, "member_worker_spec", lambda member: {"tools": []})
    _write_bot(home, {"systemPrompt": "Triage SOP."})
    rows = mate_capabilities.worker_summary("pixel", {})["rows"]
    assert [r["value"] for r in rows if r["section"] == "prompt"] == ["Triage SOP."]
    _remove_directions_on_the_bot_page()
    assert "systemPrompt" not in _bot_file(home)
    assert _worker_prompt() == BASE["prompt"]


def test_a_system_prompt_that_is_not_text_leaves_the_bot_page_as_it_was(home):
    _write_bot(home, {"systemPrompt": 42})
    view = mate_capabilities.get("pixel", {})
    assert [r for r in view["rows"] if r["section"] == "prompt" and r.get("value")] == []
