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
from agent_capabilities_helpers import _accepting_kiro_cli  # noqa: F401
from agent_capabilities_helpers import editor_fixture

from kiro_crew import mate_capabilities, mate_worker, mate_worker_kit
from kiro_crew.agent_sdk import agent_specs
from kiro_crew.config import paths

SOP = "Release SOP: tag, build, announce."

editor = editor_fixture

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


REVISED = "Release SOP, revised."


def _saved_before_the_alias_was_read(editor, fork, parent_prompt, prompt_rows, *, legacy):
    """An enrolled fork whose saved prompt row was recorded by the ``prompt``-only reader.

    *prompt_rows* is that reader's ``(accepted, overrides)`` prompt row; *legacy*
    marks a copy enrolled with every choice its own.
    """
    from agent_capabilities_helpers import save, spec_for

    from kiro_crew import agent_state
    from kiro_crew.agent_capabilities import ORDINARY_FIELDS, _digest

    service, home, specs, parent = editor
    parent.pop("prompt")
    parent.update(parent_prompt)
    (specs / "parent.json").write_text(json.dumps(parent), encoding="utf-8")
    save(service, enroll=True)
    spec = spec_for(home, specs)
    spec.pop("prompt", None)
    spec.update(fork)
    (specs / (spec["name"] + ".json")).write_text(json.dumps(spec), encoding="utf-8")
    state = agent_state._read(strict=True)
    intent = state[spec["name"]]["capabilities"]
    del intent["prompt_alias"]
    intent["accepted"]["prompt"], intent["overrides"]["prompt"] = prompt_rows
    if legacy:
        intent["ordinary_local"] = dict.fromkeys(ORDINARY_FIELDS, True)
    intent["materialized"] = _digest(spec)
    agent_state._write(state)
    return lambda: agent_specs.spec_prompt(spec_for(home, specs))


def _edit_parent(editor, **fields):
    _, _, specs, parent = editor
    parent.update(fields)
    (specs / "parent.json").write_text(json.dumps(parent), encoding="utf-8")


@pytest.mark.parametrize(
    ("parent_prompt", "prompt_rows"),
    [
        # Under a ``prompt`` Parent the legacy enrollment recorded a Remove.
        ({"prompt": "original"}, ({"prompt": "original"}, {"prompt": {"action": "remove"}})),
        # Under a ``systemPrompt`` Parent it recorded no prompt row at all.
        ({"systemPrompt": "parent directions"}, ({}, {})),
    ],
)
def test_a_legacy_copy_saved_before_the_alias_was_read_keeps_its_system_prompt(
    editor, parent_prompt, prompt_rows
):
    from kiro_crew.agent_capabilities import reconcile_member_capabilities

    fork_prompt = _saved_before_the_alias_was_read(
        editor, {"systemPrompt": SOP}, parent_prompt, prompt_rows, legacy=True
    )
    reconcile_member_capabilities("A")
    assert fork_prompt() == SOP
    _edit_parent(editor, **{key: REVISED for key in parent_prompt})
    reconcile_member_capabilities("A")
    assert fork_prompt() == SOP


@pytest.mark.parametrize("parent_now", [SOP, REVISED])
def test_a_following_fork_saved_before_the_alias_was_read_follows_its_parent(editor, parent_now):
    from kiro_crew.agent_capabilities import reconcile_member_capabilities

    fork_prompt = _saved_before_the_alias_was_read(
        editor, {"systemPrompt": SOP}, {"systemPrompt": SOP}, ({}, {}), legacy=False
    )
    # A Parent edit made while its ``systemPrompt`` was unread arrives as a change.
    _edit_parent(editor, systemPrompt=parent_now)
    reconcile_member_capabilities("A")
    assert fork_prompt() == parent_now
    _edit_parent(editor, systemPrompt="Release SOP, third.")
    reconcile_member_capabilities("A")
    assert fork_prompt() == "Release SOP, third."


def test_an_owner_prompt_saved_before_the_alias_was_read_stays_the_owners(editor):
    from kiro_crew.agent_capabilities import reconcile_member_capabilities

    own = {"prompt": {"action": "set", "value": SOP}}
    fork_prompt = _saved_before_the_alias_was_read(
        editor, {"prompt": SOP}, {"systemPrompt": SOP}, ({}, own), legacy=False
    )
    _edit_parent(editor, systemPrompt=REVISED)
    reconcile_member_capabilities("A")
    assert fork_prompt() == SOP


def test_a_legacy_copy_that_inherits_its_prompt_follows_a_parent_moved_to_system_prompt(editor):
    from kiro_crew.agent_capabilities import reconcile_member_capabilities

    # The owner chose Inherit: no prompt override, the baseline is the Parent's prompt.
    fork_prompt = _saved_before_the_alias_was_read(
        editor, {"prompt": SOP}, {"prompt": SOP}, ({"prompt": SOP}, {}), legacy=True
    )
    parent = editor[3]
    parent.pop("prompt")
    _edit_parent(editor, systemPrompt=REVISED)
    reconcile_member_capabilities("A")
    assert fork_prompt() == REVISED
    _edit_parent(editor, systemPrompt="Release SOP, third.")
    reconcile_member_capabilities("A")
    assert fork_prompt() == "Release SOP, third."


def test_a_saved_mark_that_is_not_true_is_refused_as_corrupt_state(editor):
    from agent_capabilities_helpers import save, spec_for

    from kiro_crew import agent_state

    service, home, specs, _ = editor
    save(service, enroll=True)
    name = spec_for(home, specs)["name"]
    state = agent_state._read(strict=True)
    state[name]["capabilities"]["prompt_alias"] = "false"
    agent_state._write(state)
    with pytest.raises(ValueError, match="capability_state_invalid"):
        agent_state.get_capabilities(name)


@pytest.mark.parametrize("operation", [{"action": "set", "value": REVISED}, {"action": "remove"}])
def test_editing_system_prompt_directions_saves_over_inert_drift(editor, operation):
    from agent_capabilities_helpers import save, spec_for

    service, home, specs, parent = editor
    parent.pop("prompt")
    parent["systemPrompt"] = SOP
    (specs / "parent.json").write_text(json.dumps(parent), encoding="utf-8")
    save(service, enroll=True)
    spec = spec_for(home, specs)
    assert (spec.get("prompt"), spec.get("systemPrompt")) == (None, SOP)
    spec["$schema"] = "https://example.invalid/agent.schema.json"
    (specs / (spec["name"] + ".json")).write_text(json.dumps(spec), encoding="utf-8")

    save(service, [{"section": "prompt", "id": "prompt", **operation}])
    saved = spec_for(home, specs)
    assert "systemPrompt" not in saved
    assert saved.get("prompt") == operation.get("value")


def test_a_system_prompt_the_review_never_shows_is_never_stamped(editor):
    from agent_capabilities_helpers import save, spec_for

    from kiro_crew import agent_state
    from kiro_crew.agent_capabilities import CapabilityError

    service, home, specs, _ = editor
    save(service, enroll=True)
    spec = spec_for(home, specs)
    path = specs / (spec["name"] + ".json")
    intent = agent_state.get_capabilities(spec["name"])
    # Beside a ``prompt`` the prompt row never reads ``systemPrompt``.
    spec["systemPrompt"] = "Unreviewed directions."
    path.write_text(json.dumps(spec), encoding="utf-8")
    on_disk = path.read_bytes()

    with pytest.raises(CapabilityError, match="unreviewable_drift"):
        save(service)
    assert path.read_bytes() == on_disk
    assert agent_state.get_capabilities(spec["name"]) == intent
    # A reviewed prompt edit writes ``prompt`` alone: the unshown value is dropped.
    save(service, [{"section": "prompt", "id": "prompt", "action": "set", "value": REVISED}])
    saved = spec_for(home, specs)
    assert (saved.get("prompt"), saved.get("systemPrompt")) == (REVISED, None)


def test_a_hand_edited_system_prompt_is_put_back_to_the_reviewed_directions(editor):
    from agent_capabilities_helpers import save, spec_for

    service, home, specs, parent = editor
    parent.pop("prompt")
    parent["systemPrompt"] = SOP
    (specs / "parent.json").write_text(json.dumps(parent), encoding="utf-8")
    save(service, enroll=True)
    spec = spec_for(home, specs)
    spec["systemPrompt"] = "Unreviewed directions."
    (specs / (spec["name"] + ".json")).write_text(json.dumps(spec), encoding="utf-8")

    save(service)
    assert agent_specs.spec_prompt(spec_for(home, specs)) == SOP
