"""A hook file's skill-load hook gets the skill's name as the engine's own hooks do.

On the Kiro Agent backend the model asks for a skill as ``{"id": "skill::<name>"}``,
the call's frame carries that, and Crew fires the user's ``~/.kiro/hooks/*.json``
itself. ``kiro-cli chat --agent-engine v3`` hands the same hook ``tool_input``
``{"name": "<name>"}``. These drive the real loader and ``ScriptHookStore.fire`` with
a hook file shaped like a skill-usage counter's, and read the payload the hook gets.
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import pytest

import kiro_crew.hooks as hooks_mod
from kiro_crew.agent_sdk import spec_hooks
from kiro_crew.hook_output import spec_hook_output
from kiro_crew.hooks import HOOK_EVENT_POST_TOOL_USE, ScriptHookResult, ScriptHookStore

#: A skill-usage counter's hook file, as kiro-cli V3 runs it.
SKILL_COUNTER = {
    "name": "skill-counter",
    "trigger": "PostToolUse",
    "matcher": "^disclose_context$",
    "timeout": 10,
    "action": {"type": "command", "command": "echo counted"},
}


def _user_file_hooks(tmp_path: Path, monkeypatch, *docs: dict) -> list:
    """*docs* loaded through the user loader from a temp HOME's ``.kiro/hooks``."""
    import kiro_crew.agent as agent_mod

    hooks_dir = tmp_path / "home" / ".kiro" / "hooks"
    hooks_dir.mkdir(parents=True)
    (hooks_dir / "counter.json").write_text(
        json.dumps({"version": "v1", "hooks": list(docs)}), encoding="utf-8"
    )
    monkeypatch.setattr(agent_mod, "_DEFAULT_KIRO_HOOKS_DIR", hooks_dir)
    monkeypatch.setattr(agent_mod, "_mc_config_path", lambda: tmp_path / "no-such-config.json")
    spec_hooks._user_file_cache.clear()
    return spec_hooks.user_hook_files()


@pytest.fixture
def payloads(monkeypatch, tmp_path):
    """``payloads(hooks, tool_id, tool_input)``: the payload each extra hook got for one
    PostToolUse fire, with no hook command started."""
    got: list[dict] = []

    async def run_script_hook(h, _context, payload, **_kw):
        got.append(payload)
        return ScriptHookResult(h.id, h.name, h.event, exit_code=0)

    monkeypatch.setattr(hooks_mod, "run_script_hook", run_script_hook)
    # The regex matcher's bounded search, answered in process.
    monkeypatch.setattr(
        hooks_mod, "_bounded_pattern_search", lambda p, v: re.search(p, v) is not None
    )
    store = ScriptHookStore(tmp_path, load=False)

    def fire(hooks: list, tool_id: str, tool_input: dict) -> list[dict]:
        got.clear()
        asyncio.run(
            store.fire(
                HOOK_EVENT_POST_TOOL_USE,
                tool_name="Load skill: obsidian-notes",
                tool_input=tool_input,
                extra_hooks=hooks,
                extra_hooks_tool_names=(tool_id,),
                extra_hooks_tool_id=tool_id,
                extra_hooks_tool_response=spec_hook_output(
                    "Skill directory: /home/u/skills/obsidian-notes\n# Obsidian Notes", False
                ),
            )
        )
        return list(got)

    return fire


def test_a_skill_load_hands_the_hook_file_the_skill_name(tmp_path, monkeypatch, payloads):
    hooks = _user_file_hooks(tmp_path, monkeypatch, SKILL_COUNTER)
    asked = {"id": "skill::obsidian-notes"}
    (payload,) = payloads(hooks, "disclose_context", asked)
    assert payload["tool_name"] == "disclose_context"
    assert payload["tool_input"] == {"id": "skill::obsidian-notes", "name": "obsidian-notes"}
    # The call's own input is not changed for anyone else.
    assert asked == {"id": "skill::obsidian-notes"}


def test_the_anchored_matcher_runs_for_the_skill_tool_only(tmp_path, monkeypatch, payloads):
    hooks = _user_file_hooks(tmp_path, monkeypatch, SKILL_COUNTER)
    assert payloads(hooks, "fs_write", {"path": "/tmp/x", "text": "y"}) == []


#: A hook file hook on every tool, to read what any call hands it.
EVERY_TOOL = {**SKILL_COUNTER, "name": "every-tool", "matcher": "*"}


@pytest.mark.parametrize(
    "tool_input",
    [
        {"id": "tool::kirocrew-core::browser"},
        {"id": "steering::agent-data-layout"},
        {"id": "plugin::p::skill::s"},
        {"id": "skill::"},
        {"id": 7},
        {"id": "skill::a", "name": "b"},
        {},
    ],
)
def test_only_a_plain_skill_id_gains_a_name(tmp_path, monkeypatch, payloads, tool_input):
    hooks = _user_file_hooks(tmp_path, monkeypatch, SKILL_COUNTER)
    (payload,) = payloads(hooks, "disclose_context", dict(tool_input))
    assert payload["tool_input"] == tool_input


def test_another_tool_keeps_its_input(tmp_path, monkeypatch, payloads):
    hooks = _user_file_hooks(tmp_path, monkeypatch, EVERY_TOOL)
    (payload,) = payloads(hooks, "fs_write", {"id": "skill::a"})
    assert payload["tool_name"] == "fs_write"
    assert payload["tool_input"] == {"id": "skill::a"}
