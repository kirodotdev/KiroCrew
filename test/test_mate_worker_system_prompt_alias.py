# SPDX-License-Identifier: Apache-2.0
"""A Bot's directions written as kiro-cli's ``systemPrompt`` reach its worker.

kiro-cli reads ``systemPrompt`` as another spelling of ``prompt`` (``prompt`` wins
when both are set), and every other Crew spec reader does too
(``agent_specs.spec_prompt``; ``docs/architecture/harness-requirements.md`` R-SPEC-7).
The Bot's worker merge (``mate_worker.resolve_worker_spec``) and Add abilities
(``mate_worker_kit``) must read the same field, or the directions are dropped with
no word to the Bot or its owner while a KAS session handed the same file keeps them.
The Bot page reads it through the capabilities rows too, so an edit or Remove there
must replace the ``systemPrompt`` spelling rather than leave it behind.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew import mate_capabilities, mate_worker, mate_worker_kit
from kiro_crew.agent_sdk import agent_specs
from kiro_crew.config import paths

SOP = "Release SOP: tag, build, announce."

BASE = {
    "name": "kirocrew-mate-worker",
    "prompt": "You are the worker.",
    "tools": ["fs_read", "@kirocrew-core"],
    "allowedTools": ["fs_read"],
    "mcpServers": {"kirocrew-core": {"command": "kirocrew", "args": ["mcp", "core"]}},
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
    (mates / "pixel.json").write_text(
        json.dumps({"name": "pixel", "prompt": "", "tools": [], "mcpServers": {}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(paths, "kiro_agents_dir", lambda: user)
    monkeypatch.setattr(paths, "mate_agents_dir", lambda: mates)
    monkeypatch.setattr(mate_capabilities, "binding_is_mate", lambda member: member == "pixel")
    monkeypatch.setattr(mate_worker, "mate_file_for_member", lambda member_id: "pixel")
    return user, mates


def _worker_prompt() -> str:
    return mate_worker.resolve_worker_spec(dict(BASE), "pixel")["prompt"]


def test_a_bot_file_written_with_system_prompt_gives_its_worker_the_directions(home):
    _, mates = home
    (mates / "pixel.json").write_text(
        json.dumps({"name": "pixel", "systemPrompt": SOP, "mcpServers": {}}), encoding="utf-8"
    )
    # The KAS reader of the very same file reads the directions ...
    spec = agent_specs.load_agent_spec(mates, "pixel")
    assert agent_specs.resolve_prompt(spec, agent_id="pixel", agents_dir=mates) == SOP
    # ... so the worker the Bot hands its work to carries them, once.
    assert _worker_prompt() == f"{BASE['prompt']}\n\n{SOP}"
    # And the Bot's page shows the directions its worker reads.
    assert (
        mate_worker_kit.slot_directions(
            json.loads((mates / "pixel.json").read_text(encoding="utf-8")), None, "pixel"
        )
        == SOP
    )


def test_prompt_wins_over_system_prompt_as_kiro_cli_reads_it(home):
    _, mates = home
    (mates / "pixel.json").write_text(
        json.dumps({"name": "pixel", "prompt": "Be brief.", "systemPrompt": SOP}), encoding="utf-8"
    )
    assert _worker_prompt() == f"{BASE['prompt']}\n\nBe brief."


def test_add_abilities_from_an_agent_written_with_system_prompt_carries_its_directions(home):
    _, mates = home
    preview = mate_worker_kit.preview("pixel", {"template": "release-bot"})
    assert preview["directions"] == SOP
    assert ("prompt", "prompt", "added") in {
        (row["section"], row["id"], row["change"]) for row in preview["changes"]
    }
    mate_worker_kit.apply("pixel", {"template": "release-bot", "revision": preview["revision"]})
    written = json.loads((mates / "pixel.json").read_text(encoding="utf-8"))
    # The servers came across on the pinned commit too; the directions did not.
    assert "jira" in written["mcpServers"]
    assert written["prompt"] == SOP
    assert _worker_prompt() == f"{BASE['prompt']}\n\n{SOP}"


def test_the_bot_page_shows_directions_written_as_system_prompt(monkeypatch):
    base = {"name": "kirocrew-mate-worker", "prompt": "Worker.", "mcpServers": {}, "tools": []}
    file_spec = {"name": "ben", "systemPrompt": SOP, "mcpServers": {}}
    monkeypatch.setattr(mate_worker, "member_worker_spec", lambda member: {"tools": []})
    monkeypatch.setattr(mate_capabilities, "_load_spec", lambda member: (None, file_spec))
    monkeypatch.setattr(agent_specs, "load_agent_spec", lambda *a, **k: dict(base))
    rows = mate_capabilities.worker_summary("ben", {})["rows"]
    assert [(r["value"], r["remove"]) for r in rows if r["section"] == "prompt"] == [
        (SOP, {"section": "prompt", "id": "prompt"})
    ]


@pytest.mark.parametrize(
    ("operation", "written"),
    [
        ({"action": "remove"}, None),
        ({"action": "set", "value": "Be brief."}, "Be brief."),
    ],
)
def test_editing_directions_written_as_system_prompt_replaces_that_spelling(operation, written):
    from kiro_crew.agent_capabilities import _materialize, _rows
    from kiro_crew.mate_capabilities import _apply_operations

    spec = {"name": "ben", "systemPrompt": SOP, "mcpServers": {}, "tools": []}
    rows = _rows(spec, {})
    _apply_operations(rows, [{"section": "prompt", "id": "prompt", **operation}], {})
    result = _materialize(spec, rows, {})
    assert "systemPrompt" not in result
    assert result.get("prompt") == written


def test_an_untouched_system_prompt_is_written_back_as_it_was():
    from kiro_crew.agent_capabilities import _materialize, _rows

    spec = {"name": "ben", "systemPrompt": SOP, "mcpServers": {}, "tools": ["fs_read"]}
    rows = _rows(spec, {})
    rows["tools"].pop("fs_read")
    result = _materialize(spec, rows, {})
    assert (result.get("prompt"), result.get("systemPrompt")) == (None, SOP)


def test_the_crewmate_migration_reads_directions_written_as_system_prompt(home):
    from kiro_crew import mate_config_migration

    _, mates = home
    assert mate_config_migration._governed_source("release-bot")["prompt"] == SOP
    (mates / "pixel.json").write_text(
        json.dumps({"name": "pixel", "systemPrompt": SOP, "mcpServers": {}}), encoding="utf-8"
    )
    assert mate_config_migration._read_back("pixel")["prompt"] == SOP
