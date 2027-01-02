"""A skill load's PostToolUse hook gets the skill's name as the engine's own hooks do.

On the Kiro Agent backend the model asks for a skill as ``{"id": "skill::<name>"}``,
the call carries that, and Crew fires the user's ``~/.kiro/hooks/*.json`` itself.
``kiro-cli chat --agent-engine v3`` hands the same hook ``tool_input``
``{"name": "<name>"}``. These keep a call's input from its permission request with the
real ``keep_post_tool_input``, then fire a hook file shaped like a skill-usage
counter's through the real loader and ``ScriptHookStore.fire``, and read the payload.
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

import kiro_crew.hooks as hooks_mod
from kiro_crew.agent_sdk import spec_hooks
from kiro_crew.hook_output import keep_post_tool_input, spec_hook_output
from kiro_crew.hooks import HOOK_EVENT_POST_TOOL_USE, ScriptHookResult, ScriptHookStore

#: A skill-usage counter's hook file, as kiro-cli V3 runs it.
SKILL_COUNTER = {
    "name": "skill-counter",
    "trigger": "PostToolUse",
    "matcher": "^disclose_context$",
    "timeout": 10,
    "action": {"type": "command", "command": "echo counted"},
}

#: A hook file hook on every tool, to read what any call hands it.
EVERY_TOOL = {**SKILL_COUNTER, "name": "every-tool", "matcher": "*"}


def _user_file_hooks(tmp_path: Path, monkeypatch, doc: dict) -> list:
    """*doc* loaded through the user loader from a temp HOME's ``.kiro/hooks``."""
    import kiro_crew.agent as agent_mod

    hooks_dir = tmp_path / "home" / ".kiro" / "hooks"
    hooks_dir.mkdir(parents=True)
    (hooks_dir / "counter.json").write_text(
        json.dumps({"version": "v1", "hooks": [doc]}), encoding="utf-8"
    )
    monkeypatch.setattr(agent_mod, "_DEFAULT_KIRO_HOOKS_DIR", hooks_dir)
    monkeypatch.setattr(agent_mod, "_mc_config_path", lambda: tmp_path / "no-such-config.json")
    spec_hooks._user_file_cache.clear()
    return spec_hooks.user_hook_files()


def _kept_input(tool_id: str, params: dict, *, permission_request: bool = True) -> object:
    """What the turn loop keeps for one call's PostToolUse, from its permission request."""
    inputs: dict = {}
    event = SimpleNamespace(
        tool_call_id="call-1",
        raw_tool_params=params,
        tool_input=None,
        harness_tool_id=tool_id if permission_request else "",
        mcp_server_name="",
        tool_name="Load skill: obsidian-notes",
    )
    keep_post_tool_input(inputs, event, permission_request=permission_request)
    return inputs["call-1"]


@pytest.fixture
def payloads(monkeypatch, tmp_path):
    """``payloads(doc, tool_id, params)``: the payload the hook file *doc* got for one
    PostToolUse fire of a call named *tool_id*, with no hook command started."""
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

    def fire(doc: dict, tool_id: str, params: dict, *, named: bool = True) -> list[dict]:
        # *named* False: a load the agent ran without asking, whose frame names no tool.
        hooks = _user_file_hooks(tmp_path, monkeypatch, doc)
        got.clear()
        asyncio.run(
            store.fire(
                HOOK_EVENT_POST_TOOL_USE,
                tool_name="Load skill: obsidian-notes",
                tool_input=_kept_input(tool_id, params, permission_request=named),
                extra_hooks=hooks,
                extra_hooks_tool_names=(tool_id,) if named else None,
                extra_hooks_tool_id=tool_id if named else None,
                extra_hooks_tool_response=spec_hook_output(
                    "Skill directory: /home/u/skills/obsidian-notes\n# Obsidian Notes", False
                ),
            )
        )
        return list(got)

    return fire


def test_a_skill_load_hands_the_hook_file_the_skill_name(payloads):
    asked = {"id": "skill::obsidian-notes"}
    (payload,) = payloads(SKILL_COUNTER, "disclose_context", asked)
    assert payload["tool_name"] == "disclose_context"
    assert payload["tool_input"] == {"id": "skill::obsidian-notes", "name": "obsidian-notes"}
    # The call's own params are not changed for anyone else.
    assert asked == {"id": "skill::obsidian-notes"}


def test_a_skill_load_hands_the_hook_file_its_response_as_text(payloads):
    # The engine's hooks get the load's text, its ``Skill directory:`` line first, which
    # is the line a skill-usage counter credits the load by.
    (payload,) = payloads(SKILL_COUNTER, "disclose_context", {"id": "skill::obsidian-notes"})
    assert payload["tool_response"] == (
        "Skill directory: /home/u/skills/obsidian-notes\n# Obsidian Notes"
    )


def test_a_skill_load_the_frame_names_no_tool_for_still_gets_its_text(payloads):
    # Loaded without asking: the hook sees the call's title, not ``disclose_context``,
    # yet the kept ``skill::`` id says it is a skill load.
    (payload,) = payloads(
        EVERY_TOOL, "disclose_context", {"id": "skill::obsidian-notes"}, named=False
    )
    assert payload["tool_response"] == (
        "Skill directory: /home/u/skills/obsidian-notes\n# Obsidian Notes"
    )


@pytest.mark.parametrize(
    "params",
    [{"id": "steering::agent-data-layout"}, {"id": "tool::kirocrew-core::browser"}, {}],
)
def test_a_disclosure_that_is_not_a_skill_keeps_its_response_object(payloads, params):
    (payload,) = payloads(SKILL_COUNTER, "disclose_context", dict(params))
    assert payload["tool_response"] == spec_hook_output(
        "Skill directory: /home/u/skills/obsidian-notes\n# Obsidian Notes", False
    )


def test_another_named_tool_with_a_skill_id_keeps_its_response_object(payloads):
    (payload,) = payloads(EVERY_TOOL, "fs_write", {"id": "skill::a"})
    assert payload["tool_response"] == spec_hook_output(
        "Skill directory: /home/u/skills/obsidian-notes\n# Obsidian Notes", False
    )


def test_another_tool_keeps_its_response_object(payloads):
    (payload,) = payloads(EVERY_TOOL, "fs_write", {"path": "/tmp/x", "text": "y"})
    assert payload["tool_response"] == spec_hook_output(
        "Skill directory: /home/u/skills/obsidian-notes\n# Obsidian Notes", False
    )


def test_the_anchored_matcher_runs_for_the_skill_tool_only(payloads):
    assert payloads(SKILL_COUNTER, "fs_write", {"path": "/tmp/x", "text": "y"}) == []


@pytest.mark.parametrize(
    "params",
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
def test_only_a_plain_skill_id_gains_a_name(payloads, params):
    (payload,) = payloads(SKILL_COUNTER, "disclose_context", dict(params))
    assert payload["tool_input"] == params


def test_another_tool_keeps_its_input(payloads):
    (payload,) = payloads(EVERY_TOOL, "fs_write", {"id": "skill::a"})
    assert payload["tool_name"] == "fs_write"
    assert payload["tool_input"] == {"id": "skill::a"}


def test_a_frame_keeps_the_input_as_it_is():
    # A tool_call frame names no tool on KAS; only the permission request does.
    kept = _kept_input("disclose_context", {"id": "skill::a"}, permission_request=False)
    assert kept == {"id": "skill::a"}
