"""Regex tool matchers in hook files.

Kiro reads a hook file's ``matcher`` as a regular expression. AWS AI-DLC's guard
is ``^(?!(?:read|fs_read|...)$)`` ("every tool but the reads") and its sub-agent
log hook is ``^(?!subagent_response$)(subagent_.+|invoke_sub_agent|orchestrate_subagent)$``.
Crew runs both in a dashboard chat. These tests pin that
such a hook is kept in regex mode, matches the calls Kiro would match, treats a
pattern it cannot evaluate in time as no match, and gates auto-approval.
"""

from __future__ import annotations

import asyncio
import dataclasses
import tempfile
from collections import OrderedDict
from pathlib import Path

import pytest

from kiro_crew import hooks as hooks_mod
from kiro_crew import sandbox
from kiro_crew.acp import kas_agents
from kiro_crew.agent_sdk import spec_hooks
from kiro_crew.hook_runtime.hook_dispatch import pre_tool_match_names
from kiro_crew.hooks import HOOK_EVENT_PRE_TOOL_USE, ScriptHook, ScriptHookStore

#: AWS AI-DLC's two regex matchers, as its Kiro hook files ship them.
GUARD = (
    "^(?!(?:read|fs_read|read_file|read_files|read_code|list_directory|file_search|glob|"
    "grep_search|grep|web_fetch|web_search|disclose_context|tool_load|thinking|todo_list|"
    "report_progress|subagent_response)$)"
)
SUBAGENT_LOG = "^(?!subagent_response$)(subagent_.+|invoke_sub_agent|orchestrate_subagent)$"


def _regex_matches(pattern: str, names: tuple[str, ...]) -> bool:
    # Looked up at call time, so a build without regex tool matchers fails here as
    # an assertion rather than at collection.
    fn = getattr(hooks_mod, "_hook_tool_regex_matches", None)
    assert fn is not None, "tool hooks have no regex matcher"
    return fn(pattern, names)


@pytest.fixture(autouse=True)
def _passthrough_sandbox(_floor_monkeypatch):
    _floor_monkeypatch.setattr(sandbox, "wrap_argv", lambda argv, **_k: (list(argv), None))
    _floor_monkeypatch.setattr(sandbox, "cgroup_scope_argv", lambda argv: list(argv))


def _doc(trigger: str, matcher: str, command: str = "true") -> dict:
    return {
        "name": "h",
        "trigger": trigger,
        "matcher": matcher,
        "action": {"type": "command", "command": command},
    }


def _spec_names(tool_id: str) -> tuple[str, ...]:
    _every, spec = pre_tool_match_names(tool_id, harness_tool_id=tool_id)
    return spec or (tool_id,)


def test_a_regex_matcher_is_kept_in_regex_mode():
    for trigger, matcher in (("PreToolUse", GUARD), ("PostToolUse", SUBAGENT_LOG)):
        hooks = spec_hooks._from_documents("t", [_doc(trigger, matcher)], [])
        assert len(hooks) == 1
        assert hooks[0].matcher == matcher
        assert hooks[0].matcher_mode == "regex"


def test_a_glob_matcher_stays_glob():
    (hook,) = spec_hooks._from_documents("t", [_doc("PreToolUse", "fs_*")], [])
    assert hook.matcher_mode == "glob"


def test_an_invalid_multiline_or_overlong_regex_is_still_dropped():
    for matcher in ("^(unclosed", "^a$\n^b$", "^" + "x" * 512):
        assert spec_hooks._from_documents("t", [_doc("PreToolUse", matcher)], []) == [], matcher


def test_a_malformed_name_with_no_regex_syntax_is_still_dropped():
    for matcher in ("sh;rm", "@github/create;issue", "@git hub/create_issue"):
        assert spec_hooks._from_documents("t", [_doc("PreToolUse", matcher)], []) == [], matcher


def test_the_object_form_still_takes_names_and_globs_only():
    spec = {"hooks": {"preToolUse": [{"matcher": GUARD, "command": "g.sh"}]}}
    assert spec_hooks.spec_script_hooks("t", spec) == []
    assert spec_hooks._matcher_ok(GUARD) is False


def test_the_guard_matches_writes_and_shell_but_not_reads():
    for tool_id in ("fs_write", "str_replace", "execute_bash", "delete_file"):
        assert _regex_matches(GUARD, _spec_names(tool_id)), tool_id
    for tool_id in ("read_file", "fs_read", "grep_search", "list_directory"):
        assert not _regex_matches(GUARD, _spec_names(tool_id)), tool_id


def test_kind_names_do_not_widen_a_negative_pattern():
    # A read call also answers to ``@builtin`` and its tag ``read``; only its tool
    # names are tried, or "every tool but the reads" would match it.
    assert not _regex_matches(GUARD, ("fs_read", "@builtin", "@builtin/fs_read", "read"))
    assert _regex_matches(r"^@docs/", ("@docs/search", "@docs", "@mcp"))


def test_the_subagent_log_matcher():
    assert _regex_matches(SUBAGENT_LOG, ("invoke_sub_agent",))
    assert _regex_matches(SUBAGENT_LOG, ("subagent_reviewer",))
    assert not _regex_matches(SUBAGENT_LOG, ("subagent_response",))
    assert not _regex_matches(SUBAGENT_LOG, ("fs_write",))


def test_a_runaway_pattern_counts_as_no_match():
    assert _regex_matches("^(a+)+$", ("a" * 40 + "!",)) is False


def test_a_regex_pre_tool_hook_withholds_auto_approval(monkeypatch):
    hook = spec_hooks._from_documents("t", [_doc("PreToolUse", GUARD)], [])[0]
    monkeypatch.setattr(kas_agents, "spec_script_hooks", lambda agent_id, spec: [hook])
    monkeypatch.setattr(kas_agents, "user_hook_files", lambda: [])
    monkeypatch.setattr(kas_agents, "project_hook_files_for_gating", lambda checkout: [])

    class _Store:
        def list_all(self):
            return []

    monkeypatch.setattr(kas_agents, "get_global_hook_store", lambda: _Store())
    assert kas_agents.pre_tool_hook_matchers("t", {}) == ("*",)


def test_the_fire_path_runs_the_hook_for_a_write_and_not_for_a_read():
    async def run() -> dict[str, bool]:
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "ran.txt"
            hook = spec_hooks._from_documents(
                "t", [_doc("PreToolUse", GUARD, f"echo run >> {marker}")], []
            )[0]
            hook = dataclasses.replace(hook, spec_origin="project_file")
            store = ScriptHookStore(Path(tmp) / "hooks.json")
            ran: dict[str, bool] = {}
            for tool_id in ("fs_write", "read_file"):
                before = marker.read_text().count("run") if marker.exists() else 0
                await store.fire(
                    HOOK_EVENT_PRE_TOOL_USE,
                    tool_name=tool_id,
                    tool_input={"path": "x"},
                    extra_hooks=[hook],
                    extra_hooks_cwd=tmp,
                    extra_hooks_tool_names=_spec_names(tool_id),
                )
                after = marker.read_text().count("run") if marker.exists() else 0
                ran[tool_id] = after > before
            return ran

    assert asyncio.run(run()) == {"fs_write": True, "read_file": False}


def _count_children(monkeypatch, *, stall: bool = False) -> list[tuple[str, str]]:
    """Record each bounded match started; with *stall*, each one does not complete."""
    started: list[tuple[str, str]] = []
    real = hooks_mod._bounded_pattern_search

    def search(pattern: str, value: str):
        started.append((pattern, value))
        return None if stall else real(pattern, value)

    monkeypatch.setattr(hooks_mod, "_bounded_pattern_search", search)
    monkeypatch.setattr(hooks_mod, "_tool_regex_cache", OrderedDict())
    return started


def test_the_match_runs_in_the_shared_bounded_child(monkeypatch):
    started = _count_children(monkeypatch)
    assert _regex_matches(GUARD, ("fs_write",))
    assert started == [(GUARD, "fs_write")]


def test_a_repeated_pattern_and_name_start_one_child(monkeypatch):
    started = _count_children(monkeypatch)
    for _ in range(3):
        assert _regex_matches(GUARD, ("fs_write",))
        assert not _regex_matches(GUARD, ("read_file",))
    assert len(started) == 2


def test_a_match_that_does_not_complete_is_not_cached(monkeypatch):
    started = _count_children(monkeypatch, stall=True)
    assert not _regex_matches(GUARD, ("fs_write",))
    assert not _regex_matches(GUARD, ("fs_write",))
    assert len(started) == 2
    assert hooks_mod._tool_regex_cache == {}


def test_an_edited_pattern_is_matched_again(monkeypatch):
    started = _count_children(monkeypatch)
    assert _regex_matches(GUARD, ("fs_write",))
    assert not _regex_matches("^(?!fs_write$)", ("fs_write",))
    assert len(started) == 2


def test_the_cache_keeps_the_most_recent_entries(monkeypatch):
    _count_children(monkeypatch)
    monkeypatch.setattr(hooks_mod, "_TOOL_REGEX_CACHE_MAX", 2)
    for name in ("tool_a", "tool_b", "tool_c"):
        assert _regex_matches(GUARD, (name,))
    assert list(hooks_mod._tool_regex_cache) == [(GUARD, "tool_b"), (GUARD, "tool_c")]


def test_a_bare_tool_tag_does_not_satisfy_a_negative_pattern():
    # ``web_fetch`` also answers to the tag ``web``, and ``grep`` to ``read``; only
    # the tool's own names are tried, so excluding the tool excludes the call.
    assert "web" in _spec_names("web_fetch")
    assert not _regex_matches("^(?!web_fetch$)", _spec_names("web_fetch"))
    assert not _regex_matches(GUARD, _spec_names("web_fetch"))
    assert not _regex_matches("^(?!grep$)", _spec_names("grep"))


def test_a_tag_that_is_the_tools_kiro_cli_name_is_still_tried():
    assert _regex_matches("^shell$", _spec_names("execute_bash"))
    assert _regex_matches("^read$", _spec_names("fs_read"))


def _stored_regex_hook(matcher: str, command: str = "true") -> ScriptHook:
    return ScriptHook(
        id="stored-1",
        name="stored",
        event=HOOK_EVENT_PRE_TOOL_USE,
        matcher=matcher,
        matcher_mode="regex",
        command=command,
    )


def test_a_hooks_page_hook_projects_its_glob_whatever_its_mode(monkeypatch):
    stored = _stored_regex_hook("execute_bash")
    monkeypatch.setattr(kas_agents, "spec_script_hooks", lambda agent_id, spec: [])
    monkeypatch.setattr(kas_agents, "user_hook_files", lambda: [])
    monkeypatch.setattr(kas_agents, "project_hook_files_for_gating", lambda checkout: [])

    class _Store:
        def list_all(self):
            return [stored]

    monkeypatch.setattr(kas_agents, "get_global_hook_store", lambda: _Store())
    assert kas_agents.pre_tool_hook_matchers("t", {}) == ("execute_bash",)


def test_a_hooks_page_hook_fires_on_its_glob_whatever_its_mode(monkeypatch):
    started = _count_children(monkeypatch)

    async def run() -> dict[str, bool]:
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "ran.txt"
            store = ScriptHookStore(Path(tmp) / "hooks.json")
            store._hooks = {"stored-1": _stored_regex_hook("execute_*", f"echo run >> {marker}")}
            ran: dict[str, bool] = {}
            for tool_id in ("execute_bash", "fs_write"):
                before = marker.read_text().count("run") if marker.exists() else 0
                await store.fire(HOOK_EVENT_PRE_TOOL_USE, tool_name=tool_id, tool_input={})
                after = marker.read_text().count("run") if marker.exists() else 0
                ran[tool_id] = after > before
            return ran

    assert asyncio.run(run()) == {"execute_bash": True, "fs_write": False}
    assert started == []
