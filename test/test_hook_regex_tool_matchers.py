"""Regex tool matchers in standalone hook files.

The engine reads a hook file's ``matcher`` as a regular expression. AWS AI-DLC's
guard is ``^(?!(?:read|fs_read|...)$)`` ("every tool but the reads") and its
sub-agent log hook is
``^(?!subagent_response$)(subagent_.+|invoke_sub_agent|orchestrate_subagent)$``.
These tests pin that a ``~/.kiro/hooks`` or ``.kiro/hooks`` file's such hook loads in
regex mode on a tool trigger only, meets the one tool id the call states, treats a
pattern it cannot evaluate as no match, is numbered and capped after its file's other
hooks, gates auto-approval and asks a turned-on folder again; agent-spec hooks keep
today's drop.
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
import re
from pathlib import Path

import pytest

import kiro_crew.agent as agent_mod
import kiro_crew.config.paths as paths_mod
import kiro_crew.project_hooks_consent as consent
from kiro_crew import hooks as hooks_mod
from kiro_crew import validation
from kiro_crew.acp import kas_agents
from kiro_crew.agent_sdk import project_hook_files, spec_hooks
from kiro_crew.hook_event_governance import hook_policy_name, hook_stable_name
from kiro_crew.hooks import (
    HOOK_EVENT_POST_TOOL_USE,
    HOOK_EVENT_PRE_TOOL_USE,
    ScriptHook,
    ScriptHookResult,
    ScriptHookStore,
)

#: AWS AI-DLC's two regex matchers, as its Kiro hook files ship them.
GUARD = (
    "^(?!(?:read|fs_read|read_file|read_files|read_code|list_directory|file_search|glob|"
    "grep_search|grep|web_fetch|web_search|disclose_context|tool_load|thinking|todo_list|"
    "report_progress|subagent_response)$)"
)
SUBAGENT_LOG = "^(?!subagent_response$)(subagent_.+|invoke_sub_agent|orchestrate_subagent)$"


def _doc(trigger: str, matcher: str, command: str = "echo ran", name: str = "h") -> dict:
    return {
        "name": name,
        "trigger": trigger,
        "matcher": matcher,
        "action": {"type": "command", "command": command},
    }


def _file_hooks(*docs: dict) -> list[ScriptHook]:
    """*docs* converted as one standalone hook file, as ``convert_hook_file`` does."""
    return [
        dataclasses.replace(h, spec_origin="user_file")
        for h in spec_hooks._from_documents("userfile:f", list(docs), [], hook_file=True)
    ]


def _searches(monkeypatch, *, stall: bool = False) -> list[tuple[str, str]]:
    """Record each bounded search, answered in process (``re.search``) or, with *stall*,
    never completed."""
    started: list[tuple[str, str]] = []

    def search(pattern: str, value: str) -> bool | None:
        started.append((pattern, value))
        return None if stall else re.search(pattern, value) is not None

    monkeypatch.setattr(hooks_mod, "_bounded_pattern_search", search)
    return started


@pytest.fixture
def ran(monkeypatch, tmp_path):
    """``ran(event, hook, tool_id, names=None)``: whether one call's fire runs the extra
    *hook*, with the hook's command never started."""
    started: list[str] = []

    async def run_script_hook(h, _context, _payload, **_kw):
        started.append(h.id)
        return ScriptHookResult(h.id, h.name, h.event, exit_code=0)

    monkeypatch.setattr(hooks_mod, "run_script_hook", run_script_hook)
    store = ScriptHookStore(tmp_path, load=False)

    def fire(event: str, hook: ScriptHook, tool_id: str | None, names=None) -> bool:
        started.clear()
        asyncio.run(
            store.fire(
                event,
                tool_name="Some title",
                tool_input={},
                extra_hooks=[hook],
                extra_hooks_tool_names=names if names is not None else (tool_id or "",),
                extra_hooks_tool_id=tool_id,
            )
        )
        return started == [hook.id]

    return fire


# -- loading -------------------------------------------------------------------------------


def test_a_hook_files_regex_tool_matcher_is_kept_in_regex_mode():
    for trigger, matcher in (("PreToolUse", GUARD), ("PostToolUse", SUBAGENT_LOG)):
        (hook,) = _file_hooks(_doc(trigger, matcher))
        assert hook.matcher == matcher
        assert hook.matcher_mode == "regex"


def test_a_glob_matcher_stays_glob():
    (hook,) = _file_hooks(_doc("PreToolUse", "fs_*"))
    assert hook.matcher_mode == "glob"


def test_an_invalid_multiline_or_overlong_regex_is_still_dropped():
    for matcher in ("^(unclosed", "^a$\n^b$", "^" + "x" * 512):
        assert _file_hooks(_doc("PreToolUse", matcher)) == [], matcher


def test_a_malformed_name_with_no_regex_syntax_is_still_dropped():
    for matcher in ("sh;rm", "@github/create;issue", "@git hub/create_issue"):
        assert _file_hooks(_doc("PreToolUse", matcher)) == [], matcher


def test_a_regex_looking_matcher_on_another_trigger_is_still_dropped():
    assert _file_hooks(_doc("UserPromptSubmit", "^x")) == []
    assert consent._regex_marker(".kiro/hooks/a.json", [_doc("UserPromptSubmit", "^x")]) == []


def test_an_agent_spec_regex_matcher_is_still_dropped_in_either_form():
    assert spec_hooks.spec_script_hooks("t", {"hooks": [_doc("PreToolUse", GUARD)]}) == []
    spec = {"hooks": {"preToolUse": [{"matcher": GUARD, "command": "g.sh"}]}}
    assert spec_hooks.spec_script_hooks("t", spec) == []


# -- numbering, names and the cap ----------------------------------------------------------


def _places(hooks: list[ScriptHook]) -> list[tuple[str, str, str, str]]:
    return [(h.id, h.name, hook_policy_name(h), hook_stable_name(h)) for h in hooks]


def test_a_regex_document_between_two_globs_moves_neither_globs_number_or_name():
    docs = [
        _doc("PreToolUse", "fs_write", "echo a", name="first"),
        _doc("PreToolUse", GUARD, "echo guard", name="guard"),
        _doc("PreToolUse", "execute_bash", "echo b", name="second"),
    ]
    # The agent-spec path drops the regex document, as every hook file did before.
    before = [
        dataclasses.replace(h, spec_origin="user_file")
        for h in spec_hooks._from_documents("userfile:f", docs, [])
    ]
    after = _file_hooks(*docs)
    assert [h.command for h in after] == ["echo a", "echo b", "echo guard"]
    assert _places(after[:2]) == _places(before)
    assert hook_policy_name(after[2]) == "userfile:f/PreToolUse/3"
    assert hook_stable_name(after[2]) == "userfile:f/PreToolUse/guard"


def test_a_same_name_regex_document_does_not_blank_the_globs_name():
    glob, regex = _file_hooks(
        _doc("PreToolUse", GUARD, "echo guard", name="guard"),
        _doc("PreToolUse", "fs_write", "echo glob", name="guard"),
    )
    assert glob.command == "echo glob" and glob.spec_name == "guard"
    assert regex.command == "echo guard" and regex.spec_name == ""


def _cap_files() -> list[tuple[str, list[dict]]]:
    return [
        ("a", [_doc("PreToolUse", GUARD, "a-regex"), _doc("PreToolUse", "fs_write", "a-glob")]),
        (
            "b",
            [
                _doc("PostToolUse", "fs_write", "b-glob-1"),
                _doc("PostToolUse", "execute_bash", "b-glob-2"),
            ],
        ),
        ("c", [_doc("PostToolUse", SUBAGENT_LOG, "c-regex")]),
    ]


#: At a cap of 4 the three hooks that loaded before keep their slots, the first file's
#: regex hook takes the last one in its file's place, and the last file's is cut.
_CAPPED = ["a-glob", "a-regex", "b-glob-1", "b-glob-2"]


def test_the_user_files_cap_keeps_every_other_hook_first_in_file_order(tmp_path, monkeypatch):
    hooks_dir = tmp_path / "hooks"
    hooks_dir.mkdir()
    for name, docs in _cap_files():
        (hooks_dir / f"{name}.json").write_text(
            json.dumps({"version": "v1", "hooks": docs}), encoding="utf-8"
        )
    monkeypatch.setattr(spec_hooks, "_user_hooks_dir", lambda: hooks_dir)
    monkeypatch.setattr(agent_mod, "_sel_hook_rejected", lambda *a, **k: None)
    monkeypatch.setattr(spec_hooks, "_MAX_SPEC_HOOKS", 4)
    spec_hooks._user_file_cache.clear()
    assert [h.command for h in spec_hooks.user_hook_files()] == _CAPPED


def test_the_project_files_cap_keeps_every_other_hook_first_in_file_order(monkeypatch):
    monkeypatch.setattr(spec_hooks, "_MAX_SPEC_HOOKS", 4)
    spec_hooks._user_file_cache.clear()
    hooks = project_hook_files._converted("/checkout", _cap_files())
    assert [h.command for h in hooks] == _CAPPED


# -- firing --------------------------------------------------------------------------------


def test_the_log_hook_fires_on_a_sub_agent_call_and_not_on_its_response(monkeypatch, ran):
    _searches(monkeypatch)
    (hook,) = _file_hooks(_doc("PostToolUse", SUBAGENT_LOG))
    assert ran(HOOK_EVENT_POST_TOOL_USE, hook, "invoke_sub_agent")
    assert not ran(HOOK_EVENT_POST_TOOL_USE, hook, "subagent_response")


def test_the_guard_skips_reads_and_fires_on_a_write(monkeypatch, ran):
    _searches(monkeypatch)
    (hook,) = _file_hooks(_doc("PreToolUse", GUARD))
    assert not ran(HOOK_EVENT_PRE_TOOL_USE, hook, "read_file")
    assert not ran(HOOK_EVENT_PRE_TOOL_USE, hook, "grep_search")
    assert ran(HOOK_EVENT_PRE_TOOL_USE, hook, "fs_write")


def test_a_negative_pattern_meets_the_stated_id_as_the_engine_does(monkeypatch, ran):
    _searches(monkeypatch)
    (hook,) = _file_hooks(_doc("PreToolUse", "^(?!web_search$)"))
    names = ("web_search", "remote_web_search")
    assert ran(HOOK_EVENT_PRE_TOOL_USE, hook, "remote_web_search", names)


def test_another_name_for_the_tool_does_not_decide(monkeypatch, ran):
    # Only the stated id is tried: an alias among the call's names (``fs_read``) is not.
    _searches(monkeypatch)
    (named,) = _file_hooks(_doc("PreToolUse", "^fs_read$"))
    (guard,) = _file_hooks(_doc("PreToolUse", "^(?!read_file$)"))
    names = ("fs_read", "read", "read_file")
    assert not ran(HOOK_EVENT_PRE_TOOL_USE, named, "read_file", names)
    assert not ran(HOOK_EVENT_PRE_TOOL_USE, guard, "read_file", names)


def test_with_no_stated_id_a_pre_tool_hook_runs_and_a_post_tool_hook_does_not(monkeypatch, ran):
    started = _searches(monkeypatch)
    (pre,) = _file_hooks(_doc("PreToolUse", GUARD))
    (post,) = _file_hooks(_doc("PostToolUse", SUBAGENT_LOG))
    assert ran(HOOK_EVENT_PRE_TOOL_USE, pre, None, ())
    assert not ran(HOOK_EVENT_POST_TOOL_USE, post, None, ())
    assert started == []


def test_a_pattern_that_does_not_finish_counts_as_no_match(monkeypatch, ran):
    _searches(monkeypatch, stall=True)
    (hook,) = _file_hooks(_doc("PreToolUse", GUARD))
    assert not ran(HOOK_EVENT_PRE_TOOL_USE, hook, "fs_write")


# -- the bounded search and its cache ------------------------------------------------------


def test_the_match_runs_in_the_shared_bounded_child(monkeypatch):
    started: list[tuple[str, str]] = []

    def search(pattern: str, value: str) -> bool | None:
        started.append((pattern, value))
        return validation._bounded_pattern_search(pattern, value)

    monkeypatch.setattr(hooks_mod, "_bounded_pattern_search", search)
    assert hooks_mod._hook_tool_regex_matches(GUARD, "fs_write")
    assert started == [(GUARD, "fs_write")]


def test_a_repeated_pattern_and_id_start_one_search(monkeypatch):
    started = _searches(monkeypatch)
    for _ in range(3):
        assert hooks_mod._hook_tool_regex_matches(GUARD, "fs_write")
        assert not hooks_mod._hook_tool_regex_matches(GUARD, "read_file")
    assert len(started) == 2


def test_a_search_that_does_not_complete_is_not_cached(monkeypatch):
    started = _searches(monkeypatch, stall=True)
    assert not hooks_mod._hook_tool_regex_matches(GUARD, "fs_write")
    assert not hooks_mod._hook_tool_regex_matches(GUARD, "fs_write")
    assert len(started) == 2
    assert hooks_mod._tool_regex_cache == {}


def test_an_edited_pattern_is_matched_again(monkeypatch):
    started = _searches(monkeypatch)
    assert hooks_mod._hook_tool_regex_matches(GUARD, "fs_write")
    assert not hooks_mod._hook_tool_regex_matches("^(?!fs_write$)", "fs_write")
    assert len(started) == 2


def test_the_cache_keeps_the_most_recent_entries(monkeypatch):
    _searches(monkeypatch)
    monkeypatch.setattr(hooks_mod, "_TOOL_REGEX_CACHE_MAX", 2)
    for tool_id in ("tool_a", "tool_b", "tool_c"):
        assert hooks_mod._hook_tool_regex_matches(GUARD, tool_id)
    assert list(hooks_mod._tool_regex_cache) == [(GUARD, "tool_b"), (GUARD, "tool_c")]


def test_the_cache_is_reset_between_tests():
    from conftest_resets import _forget_hook_tool_regex_answers

    assert hooks_mod._tool_regex_cache == {}
    hooks_mod._tool_regex_cache[(GUARD, "fs_write")] = True
    _forget_hook_tool_regex_answers()
    assert hooks_mod._tool_regex_cache == {}


# -- auto-approval -------------------------------------------------------------------------


class _Store:
    def __init__(self, hooks: list[ScriptHook]) -> None:
        self._hooks = hooks

    def list_all(self) -> list[ScriptHook]:
        return self._hooks


def _matchers(monkeypatch, *, stored=(), user_files=()) -> tuple[str, ...]:
    monkeypatch.setattr(kas_agents, "spec_script_hooks", lambda agent_id, spec: [])
    monkeypatch.setattr(kas_agents, "user_hook_files", lambda: list(user_files))
    monkeypatch.setattr(kas_agents, "project_hook_files_for_gating", lambda checkout: [])
    monkeypatch.setattr(kas_agents, "get_global_hook_store", lambda: _Store(list(stored)))
    return kas_agents.pre_tool_hook_matchers("t", {})


def test_a_hook_files_regex_pre_tool_hook_withholds_every_auto_approval(monkeypatch):
    assert _matchers(monkeypatch, user_files=_file_hooks(_doc("PreToolUse", GUARD))) == ("*",)


def _stored_regex_hook(matcher: str) -> ScriptHook:
    return ScriptHook(
        id="stored-1",
        name="stored",
        event=HOOK_EVENT_PRE_TOOL_USE,
        matcher=matcher,
        matcher_mode="regex",
        command="echo ran",
    )


def test_a_hooks_page_hook_projects_its_glob_whatever_its_mode(monkeypatch):
    stored = _stored_regex_hook("execute_bash")
    assert _matchers(monkeypatch, stored=[stored]) == ("execute_bash",)


def test_a_hooks_page_hook_fires_on_its_glob_whatever_its_mode(monkeypatch, tmp_path):
    started = _searches(monkeypatch)
    ran: list[str] = []

    async def run_script_hook(h, _context, _payload, **_kw):
        ran.append(h.id)
        return ScriptHookResult(h.id, h.name, h.event, exit_code=0)

    monkeypatch.setattr(hooks_mod, "run_script_hook", run_script_hook)
    store = ScriptHookStore(tmp_path, load=False)
    store._hooks = {"stored-1": _stored_regex_hook("execute_*")}
    for tool_id in ("execute_bash", "fs_write"):
        asyncio.run(store.fire(HOOK_EVENT_PRE_TOOL_USE, tool_name=tool_id, tool_input={}))
    assert ran == ["stored-1"]
    assert started == []


# -- the folder's Turn on ------------------------------------------------------------------


@pytest.fixture
def checkout(monkeypatch, tmp_path):
    """A checkout with a ``.kiro/hooks`` directory and a consent store of its own."""
    home = tmp_path / "home"
    (home / ".kiro" / "hooks").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("KIRO_HOME", raising=False)
    for name, attr in (("user-agents", "kiro_agents_dir"), ("mate-agents", "mate_agents_dir")):
        (tmp_path / name).mkdir()
        monkeypatch.setattr(paths_mod, attr, lambda path=tmp_path / name: path)
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda _agent: None)
    monkeypatch.setattr(agent_mod, "_DEFAULT_KIRO_HOOKS_DIR", home / ".kiro" / "hooks")
    monkeypatch.setattr(agent_mod, "_mc_config_path", lambda: home / "no-such-config.json")
    store = tmp_path / "crew" / "project_hooks_consent.json"
    store.parent.mkdir()
    monkeypatch.setattr(consent, "project_hooks_consent_path", lambda: store)
    folder = tmp_path / "checkout"
    (folder / ".kiro" / "hooks").mkdir(parents=True)
    return folder


def _turned_on_before(folder: Path, hooks: list[dict]) -> None:
    """*folder* holding one hook file *hooks*, turned on with the fingerprint its
    entry had before regex matchers were read: ``[file, name, hooks]``."""
    (folder / ".kiro" / "hooks" / "f.json").write_text(
        json.dumps({"version": "v1", "hooks": hooks}), encoding="utf-8"
    )
    entries = [[".kiro/hooks/f.json", None, hooks]]
    data = json.dumps(entries, sort_keys=True, separators=(",", ":"), default=str)
    key = consent.folder_key(folder)
    consent._write(
        {
            "folders": {key: consent.ON},
            "hook_fingerprints": {key: hashlib.sha256(data.encode("utf-8")).hexdigest()},
        }
    )


def test_a_folder_whose_file_gains_a_runnable_regex_hook_asks_again(checkout):
    _turned_on_before(checkout, [_doc("PreToolUse", "fs_write"), _doc("PreToolUse", GUARD)])
    assert consent.crew_choice(checkout) == consent.STALE


@pytest.mark.parametrize(
    ("trigger", "matcher"),
    [
        ("PreToolUse", "sh;rm"),
        ("PreToolUse", "^" + "x" * 600),
        ("PostToolUse", "^(unclosed"),
        ("UserPromptSubmit", "^x"),
    ],
    ids=["no-syntax", "long", "invalid", "not-a-tool-trigger"],
)
def test_a_folder_whose_regex_matcher_is_still_dropped_keeps_its_on(checkout, trigger, matcher):
    _turned_on_before(checkout, [_doc("PreToolUse", "fs_write"), _doc(trigger, matcher)])
    assert consent.crew_choice(checkout) == consent.ON


def test_a_folder_with_glob_hook_files_only_keeps_its_on(checkout):
    _turned_on_before(checkout, [_doc("PreToolUse", "fs_*"), _doc("PostToolUse", "execute_bash")])
    assert consent.crew_choice(checkout) == consent.ON
