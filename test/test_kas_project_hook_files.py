"""A checkout's own ``.kiro/hooks/*.json`` files run on KAS once the folder is on.

``kiro-cli chat --agent-engine v3`` runs a trusted project's standalone hook files
(AI-DLC ships its hooks this way). Crew runs them under the same choice as a folder
agent's own hooks: the folder's Turn on, bound to a fingerprint that covers the
files, or kiro-cli's trust of the folder.
Behaviour tests: they drive the real consent store, loader and fire path.
"""

from __future__ import annotations

import asyncio
import errno
import hashlib
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import kiro_crew.agent as agent_mod
import kiro_crew.config.paths as paths_mod
import kiro_crew.hooks as hooks_mod
import kiro_crew.project_hooks_consent as consent
from kiro_crew import kiro_cli_workspace_trust as kct
from kiro_crew.acp.kas_agents import pre_tool_hook_matchers
from kiro_crew.agent_sdk import spec_hooks
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.agent_sdk.project_hook_files import (
    PROJECT_FILE_ORIGIN,
    project_files_pre_tool,
    project_hook_files_for_gating,
)
from kiro_crew.dashboard.project_hooks_last_shown import note_project_hooks_click
from kiro_crew.hook_event_governance import hook_policy_name
from kiro_crew.hooks import HOOK_EVENT_PRE_TOOL_USE, HOOK_EVENT_USER_PROMPT_SUBMIT, ScriptHookStore

_AGENT_HOOKS = {"preToolUse": [{"matcher": "*", "command": "echo agent-file-hook"}]}


@pytest.fixture
def layout(monkeypatch, tmp_path):
    home = tmp_path / "home"
    (home / ".kiro" / "hooks").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("KIRO_HOME", raising=False)
    user = tmp_path / "user-agents"
    user.mkdir()
    mates = tmp_path / "mate-agents"
    mates.mkdir()
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: user)
    monkeypatch.setattr(paths_mod, "mate_agents_dir", lambda: mates)
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda _agent: None)
    monkeypatch.setattr(agent_mod, "_DEFAULT_KIRO_HOOKS_DIR", home / ".kiro" / "hooks")
    monkeypatch.setattr(agent_mod, "_mc_config_path", lambda: home / "no-such-config.json")
    store = tmp_path / "crew" / "project_hooks_consent.json"
    store.parent.mkdir()
    monkeypatch.setattr(consent, "project_hooks_consent_path", lambda: store)
    spec_hooks._user_file_cache.clear()
    checkout = tmp_path / "checkout"
    (checkout / ".kiro" / "hooks").mkdir(parents=True)
    return home, checkout


def _hook_file(checkout: Path, name: str, hooks: list[dict]) -> Path:
    path = checkout / ".kiro" / "hooks" / name
    path.write_text(json.dumps({"version": "v1", "hooks": hooks}), encoding="utf-8")
    return path


def _prompt_hook(command: str = "echo prompt") -> dict:
    return {
        "name": "record-turn",
        "trigger": "UserPromptSubmit",
        "action": {"type": "command", "command": command},
    }


def _guard_hook() -> dict:
    return {
        "name": "guard",
        "trigger": "PreToolUse",
        "matcher": "execute_bash",
        "action": {"type": "command", "command": "echo guard"},
    }


def _kiro_cli_trust(home: Path, folder: Path) -> None:
    root = kct._normalize(os.path.realpath(folder), fold=os.name == "nt")
    bucket = hashlib.sha256(root.encode("utf-8")).hexdigest()[:16]
    path = home / ".kiro" / "workspace-roots" / bucket / "permissions.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("rules: []\nworkspaceTrusted: true\n", encoding="utf-8")


def _agent_file(checkout: Path) -> None:
    agents = checkout / ".kiro" / "agents"
    agents.mkdir(parents=True, exist_ok=True)
    (agents / "proj.json").write_text(
        json.dumps({"name": "proj", "prompt": "p", "hooks": _AGENT_HOOKS}), encoding="utf-8"
    )


def test_nothing_runs_until_the_folder_is_turned_on(layout):
    _home, checkout = layout
    _hook_file(checkout, "aidlc-record-human-turn.json", [_prompt_hook()])
    assert project_hook_files_for_gating(str(checkout)) == []
    found = spec_hooks.kas_project_hooks_state("any-agent", str(checkout))
    assert (found.state, found.path) == ("off", ".kiro/hooks")
    assert found.hooks == ((HOOK_EVENT_USER_PROMPT_SUBMIT, "echo prompt"),)

    consent.set_choice(checkout, True)
    hooks = project_hook_files_for_gating(str(checkout))
    assert [(h.event, h.command) for h in hooks] == [(HOOK_EVENT_USER_PROMPT_SUBMIT, "echo prompt")]
    # Fully deny-list vetted (not the user-level exemption), and named apart from
    # a ~/.kiro/hooks file so a rule for a personal hook never matches it.
    assert hooks[0].spec_origin == PROJECT_FILE_ORIGIN
    assert hook_policy_name(hooks[0]).startswith("projectfile:aidlc-record-human-turn/")
    found = spec_hooks.kas_project_hooks_state("any-agent", str(checkout))
    assert (found.state, found.path) == ("on", ".kiro/hooks")


def test_a_turned_on_file_hook_fires(layout, tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.sandbox.wrap_argv", lambda argv, **k: (list(argv), None))
    monkeypatch.setattr("kiro_crew.sandbox.cgroup_scope_argv", lambda argv: list(argv))
    monkeypatch.setattr(hooks_mod, "_script_hooks_capability_denied", lambda *_a, **_k: None)
    _home, checkout = layout
    marker = tmp_path / "fired.marker"
    script = tmp_path / "probe.py"
    script.write_text(f"open({str(marker)!r}, 'w').write('x')\n", encoding="utf-8")
    _hook_file(checkout, "probe.json", [_prompt_hook(f'"{sys.executable}" "{script}"')])
    consent.set_choice(checkout, True)
    hooks = project_hook_files_for_gating(str(checkout))
    asyncio.run(
        ScriptHookStore(tmp_path).fire(HOOK_EVENT_USER_PROMPT_SUBMIT, "hi", extra_hooks=hooks)
    )
    assert marker.exists()


@pytest.mark.parametrize("change", ["edit", "add", "rename"])
def test_a_changed_file_needs_a_new_turn_on(layout, change):
    _home, checkout = layout
    path = _hook_file(checkout, "a.json", [_prompt_hook()])
    consent.set_choice(checkout, True)
    assert project_hook_files_for_gating(str(checkout))
    if change == "edit":
        _hook_file(checkout, "a.json", [_prompt_hook("echo planted")])
    elif change == "add":
        _hook_file(checkout, "b.json", [_prompt_hook("echo planted")])
    else:
        path.rename(path.with_name("c.json"))
    assert project_hook_files_for_gating(str(checkout)) == []
    assert consent.crew_choice(checkout) == consent.STALE
    assert spec_hooks.kas_project_hooks_state("any", str(checkout)).state == "off"
    consent.set_choice(checkout, True)
    assert project_hook_files_for_gating(str(checkout))


def test_an_on_saved_before_fingerprints_does_not_adopt_hook_files(layout):
    _home, checkout = layout
    _hook_file(checkout, "a.json", [_prompt_hook()])
    consent._write({"folders": {consent.folder_key(checkout): consent.ON}})
    assert project_hook_files_for_gating(str(checkout)) == []
    assert consent.crew_choice(checkout) == consent.STALE


def test_a_folder_without_hook_files_keeps_its_fingerprint(layout):
    """The digest an existing ``on`` was saved with, written out as the base computed it."""
    _home, checkout = layout
    _agent_file(checkout)
    base = json.dumps([["proj.json", "proj", _AGENT_HOOKS]], sort_keys=True, separators=(",", ":"))
    expected = hashlib.sha256(base.encode("utf-8")).hexdigest()
    assert consent.hooks_fingerprint(str(checkout)) == expected


def test_kiro_cli_trust_starts_hook_files(layout):
    home, checkout = layout
    _hook_file(checkout, "a.json", [_prompt_hook(), _guard_hook()])
    _kiro_cli_trust(home, checkout)
    assert consent.hooks_enabled(checkout) == (True, consent.SOURCE_KIRO_CLI)
    assert [h.command for h in project_hook_files_for_gating(str(checkout))] == [
        "echo prompt",
        "echo guard",
    ]
    assert project_files_pre_tool(str(checkout)) is True
    found = spec_hooks.kas_project_hooks_state("any", str(checkout))
    assert (found.state, found.path) == ("kiro_cli", ".kiro/hooks")


def test_kiro_cli_trust_starts_both_sources_in_one_row(layout):
    home, checkout = layout
    _agent_file(checkout)
    _hook_file(checkout, "a.json", [_prompt_hook()])
    _kiro_cli_trust(home, checkout)
    assert spec_hooks._agent_spec("proj", None, kas_checkout=str(checkout)) == {
        "hooks": _AGENT_HOOKS
    }
    assert project_hook_files_for_gating(str(checkout))
    found = spec_hooks.kas_project_hooks_state("proj", str(checkout))
    assert found.state == "kiro_cli"
    assert found.path.endswith(" and .kiro/hooks")
    assert len(found.hooks) == 2


def test_a_crew_turn_off_beats_kiro_cli_trust_for_hook_files(layout):
    home, checkout = layout
    _hook_file(checkout, "a.json", [_prompt_hook()])
    _kiro_cli_trust(home, checkout)
    consent.set_choice(checkout, False)
    assert project_hook_files_for_gating(str(checkout)) == []


def test_a_crew_turn_on_covers_both_and_names_both(layout):
    _home, checkout = layout
    _agent_file(checkout)
    _hook_file(checkout, "a.json", [_prompt_hook()])
    consent.set_choice(checkout, True)
    found = spec_hooks.kas_project_hooks_state("proj", str(checkout))
    assert found.state == "on"
    assert found.path.endswith(" and .kiro/hooks")
    assert len(found.hooks) == 2
    assert project_hook_files_for_gating(str(checkout))


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_symlinked_hook_file_is_never_loaded(layout, tmp_path):
    _home, checkout = layout
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps({"version": "v1", "hooks": [_prompt_hook()]}), encoding="utf-8")
    (checkout / ".kiro" / "hooks" / "link.json").symlink_to(outside)
    consent.set_choice(checkout, True)
    assert project_hook_files_for_gating(str(checkout)) == []
    assert spec_hooks.kas_project_hooks_state("any", str(checkout)).state == ""


def test_a_hooks_dir_that_leads_outside_the_checkout_is_never_loaded(layout, tmp_path):
    from kiro_crew.testing.links import make_dir_link

    _home, checkout = layout
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "a.json").write_text(
        json.dumps({"version": "v1", "hooks": [_prompt_hook()]}), encoding="utf-8"
    )
    (checkout / ".kiro" / "hooks").rmdir()
    make_dir_link(checkout / ".kiro" / "hooks", elsewhere)
    consent.set_choice(checkout, True)
    assert project_hook_files_for_gating(str(checkout)) == []


def test_the_consent_record_is_read_only_inside_the_sandbox():
    from kiro_crew.sandbox_leaves import _CREW_READONLY_LEAVES

    assert "project_hooks_consent.json" in _CREW_READONLY_LEAVES


def test_a_file_pre_tool_hook_withholds_auto_approval_only_when_on(layout):
    _home, checkout = layout
    _hook_file(checkout, "g.json", [_guard_hook()])
    assert "execute_bash" not in pre_tool_hook_matchers("a1", {}, checkout=str(checkout))
    consent.set_choice(checkout, True)
    assert "execute_bash" in pre_tool_hook_matchers("a1", {}, checkout=str(checkout))
    assert "execute_bash" not in pre_tool_hook_matchers("a1", {})
    assert project_files_pre_tool(str(checkout)) is True


def test_the_turn_seam_folds_them_in_and_a_scheduled_turn_does_not(layout):
    _home, checkout = layout
    _hook_file(checkout, "a.json", [_prompt_hook()])
    consent.set_choice(checkout, True)
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

    provider = SimpleNamespace(
        capabilities=capabilities_for(ACP_BACKEND_KAS), cwd=str(checkout), _session_key="dash:1"
    )

    def commands(project_hooks: bool) -> list[str]:
        turn = asyncio.run(spec_hooks.turn_spec_hooks(provider, "a1", project_hooks=project_hooks))
        assert turn.unreadable is False
        return [h.command for h in turn.hooks if h.spec_origin == PROJECT_FILE_ORIGIN]

    assert commands(True) == ["echo prompt"]
    assert commands(False) == []


def test_a_cron_session_projected_for_a_schedule_runs_none(layout):
    _home, checkout = layout
    _hook_file(checkout, "a.json", [_prompt_hook()])
    consent.set_choice(checkout, True)
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

    provider = SimpleNamespace(
        capabilities=capabilities_for(ACP_BACKEND_KAS),
        cwd=str(checkout),
        _session_key="cron:job",
        kas_folder_hooks_projected=False,
    )
    turn = asyncio.run(spec_hooks.turn_spec_hooks(provider, "a1"))
    assert [h for h in turn.hooks if h.spec_origin == PROJECT_FILE_ORIGIN] == []


def test_aidlc_hook_files_that_the_converter_keeps(layout):
    """AI-DLC's kiro-ide files run once on, the regex-matcher guard included."""
    _home, checkout = layout
    for name, trigger in (
        ("aidlc-session-start.json", "SessionStart"),
        ("aidlc-record-human-turn.json", "UserPromptSubmit"),
        ("aidlc-continue-workflow.json", "Stop"),
    ):
        _hook_file(
            checkout,
            name,
            [
                {
                    "name": name,
                    "trigger": trigger,
                    "action": {"type": "command", "command": "aidlc x"},
                }
            ],
        )
    _hook_file(
        checkout,
        "aidlc-guard-tool-call.json",
        [
            {
                "name": "guard",
                "trigger": "PreToolUse",
                "matcher": "^(?!(?:read|fs_read)$)",
                "action": {"type": "command", "command": "aidlc guard"},
            }
        ],
    )
    consent.set_choice(checkout, True)
    hooks = project_hook_files_for_gating(str(checkout))
    events = sorted(h.event for h in hooks)
    assert HOOK_EVENT_PRE_TOOL_USE in events
    assert len(events) == 4
    (guard,) = [h for h in hooks if h.event == HOOK_EVENT_PRE_TOOL_USE]
    assert guard.matcher_mode == "regex"


def _rows(monkeypatch, checkout: Path, agent: str) -> list[tuple[str, dict]]:
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat_turn import turn_spec_hooks as tsh

    rows: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        chat_runner,
        "append_and_surface",
        lambda state, slot, role, text, cls, **kw: rows.append((text, kw.get("meta") or {})),
    )
    client = SimpleNamespace(
        capabilities=capabilities_for(ACP_BACKEND_KAS), cwd=str(checkout), _session_key="dash:1"
    )
    asyncio.run(tsh._surface_kas_project_hooks(SimpleNamespace(), SimpleNamespace(), client, agent))
    return rows


def test_the_row_for_hook_files_only(layout, monkeypatch):
    _home, checkout = layout
    _hook_file(checkout, "a.json", [_prompt_hook()])
    [(text, meta)] = _rows(monkeypatch, checkout, "any")
    assert meta["project_hooks"] == "off"
    assert "This repo's .kiro/hooks gives agent any checks" in text
    assert "agent file" not in text
    assert [r["command"] for r in meta["project_hooks_commands"]] == ["echo prompt"]


def test_kiro_cli_trust_with_both_shows_one_row_that_names_both(layout, monkeypatch):
    home, checkout = layout
    _agent_file(checkout)
    _hook_file(checkout, "a.json", [_prompt_hook()])
    _kiro_cli_trust(home, checkout)
    [(text, meta)] = _rows(monkeypatch, checkout, "proj")
    assert meta["project_hooks"] == "kiro_cli"
    assert "proj.json and .kiro/hooks give agent proj" in text
    assert "proj.json and .kiro/hooks give agent proj" in meta["project_hooks_saved_text"]
    # The kiro-cli row shows once per folder.
    assert _rows(monkeypatch, checkout, "proj") == []


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_link_inside_the_checkout_is_not_loaded_either(layout):
    _home, checkout = layout
    real = checkout / "shared-hooks.json"
    real.write_text(json.dumps({"version": "v1", "hooks": [_prompt_hook()]}), encoding="utf-8")
    (checkout / ".kiro" / "hooks" / "link.json").symlink_to(real)
    consent.set_choice(checkout, True)
    assert project_hook_files_for_gating(str(checkout)) == []


def test_a_checkout_at_home_lists_no_project_hook_files(layout):
    home, _checkout = layout
    (home / ".kiro" / "hooks" / "mine.json").write_text(
        json.dumps({"version": "v1", "hooks": [_prompt_hook("echo mine")]}), encoding="utf-8"
    )
    # They run as the user's own files, so they are never shown as project hooks that are off.
    assert [h.command for h in spec_hooks.user_hook_files()] == ["echo mine"]
    assert spec_hooks.kas_project_hooks_state("any", str(home)).state == ""
    consent.set_choice(home, True)
    assert project_hook_files_for_gating(str(home)) == []


@pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0, reason="needs POSIX permissions and a non-root user"
)
@pytest.mark.parametrize("source", ["crew", "kiro_cli"])
def test_an_unreadable_hook_file_withholds_every_auto_approval(layout, source):
    home, checkout = layout
    _hook_file(checkout, "a.json", [_prompt_hook()])
    guard = _hook_file(checkout, "guard.json", [_guard_hook()])
    if source == "crew":
        consent.set_choice(checkout, True)
    else:
        _kiro_cli_trust(home, checkout)
    guard.chmod(0)
    try:
        with pytest.raises(consent.HookFilesUnreadable):
            project_hook_files_for_gating(str(checkout))
        assert pre_tool_hook_matchers("a1", {}, checkout=str(checkout)) == ("*",)
    finally:
        guard.chmod(0o644)


@pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0, reason="needs POSIX permissions and a non-root user"
)
@pytest.mark.parametrize("kas", ["off", "on"])
def test_a_claude_yes_keeps_the_kas_choice_for_an_unreadable_hook_file(layout, kas):
    # A Claude-settings yes never turns a KAS off into a yes: the unreadable file
    # blocks nothing then. A KAS on still blocks tool calls for the unreadable file.
    _home, checkout = layout
    guard = _hook_file(checkout, "guard.json", [_guard_hook()])
    consent.set_choice(checkout, kas == "on", tier="kas")
    consent.set_choice(checkout, True, tier="claude")
    guard.chmod(0)
    try:
        if kas == "off":
            assert consent.crew_choice(checkout) == consent.OFF
            assert project_hook_files_for_gating(str(checkout)) == []
            assert pre_tool_hook_matchers("a1", {}, checkout=str(checkout)) == ()
        else:
            with pytest.raises(consent.HookFilesUnreadable):
                project_hook_files_for_gating(str(checkout))
            assert pre_tool_hook_matchers("a1", {}, checkout=str(checkout)) == ("*",)
    finally:
        guard.chmod(0o644)


def test_a_folder_with_no_choice_and_an_unreadable_file_stays_quietly_off(layout):
    _home, checkout = layout
    (checkout / ".kiro" / "hooks" / "a.json").write_bytes(b"\xff\xfe not json")
    assert project_hook_files_for_gating(str(checkout)) == []
    assert pre_tool_hook_matchers("a1", {}, checkout=str(checkout)) == ()


def test_hooks_past_the_cap_are_reported_once(layout, monkeypatch, caplog):
    import kiro_crew.agent as agent_module

    _home, checkout = layout
    cap = spec_hooks._MAX_SPEC_HOOKS
    _hook_file(checkout, "many.json", [_prompt_hook(f"echo {i}") for i in range(cap + 1)])
    consent.set_choice(checkout, True)
    audited: list[str] = []
    monkeypatch.setattr(agent_module, "_sel_hook_rejected", lambda *a, **k: audited.append(a[2]))
    with caplog.at_level("WARNING", logger="kiro_crew.agent_sdk.spec_hooks"):
        assert len(project_hook_files_for_gating(str(checkout))) == cap
        assert len(project_hook_files_for_gating(str(checkout))) == cap
    assert len(audited) == 1 and "exceed the caps" in audited[0]
    assert sum("project hook files:" in r.getMessage() for r in caplog.records) == 1


def test_the_cap_audit_row_names_the_caps_field(layout, monkeypatch):
    import kiro_crew.agent as agent_module

    _home, checkout = layout
    cap = spec_hooks._MAX_SPEC_HOOKS
    _hook_file(checkout, "many.json", [_prompt_hook(f"echo {i}") for i in range(cap + 1)])
    consent.set_choice(checkout, True)
    rows: list[tuple[tuple, dict]] = []
    monkeypatch.setattr(agent_module, "_sel_hook_rejected", lambda *a, **k: rows.append((a, k)))
    project_hook_files_for_gating(str(checkout))
    assert len(rows) == 1
    args, kwargs = rows[0]
    # The caps are what was refused, not a hook command.
    assert args[0] == "project_hook_files" and args[1] == ""
    assert kwargs == {"field": "caps"}


def test_files_past_the_file_cap_are_reported_once(layout, monkeypatch):
    import kiro_crew.agent as agent_module

    _home, checkout = layout
    for i in range(spec_hooks._MAX_HOOK_FILES + 1):
        _hook_file(checkout, f"f{i:03d}.json", [_prompt_hook(f"echo {i}")])
    consent.set_choice(checkout, True)
    audited: list[str] = []
    monkeypatch.setattr(agent_module, "_sel_hook_rejected", lambda *a, **k: audited.append(a[2]))
    assert len(project_hook_files_for_gating(str(checkout))) == spec_hooks._MAX_HOOK_FILES
    project_hook_files_for_gating(str(checkout))
    assert len(audited) == 1 and "exceed the caps" in audited[0]


def test_a_file_past_the_cap_is_reported_when_the_kept_files_hold_no_hooks(layout, monkeypatch):
    import kiro_crew.agent as agent_module

    _home, checkout = layout
    for i in range(spec_hooks._MAX_HOOK_FILES):
        _hook_file(checkout, f"a{i:03d}.json", [])
    _hook_file(checkout, "z-last.json", [_guard_hook()])
    consent.set_choice(checkout, True)
    audited: list[str] = []
    monkeypatch.setattr(agent_module, "_sel_hook_rejected", lambda *a, **k: audited.append(a[2]))
    assert project_hook_files_for_gating(str(checkout)) == []
    assert len(audited) == 1 and "exceed the caps" in audited[0]


def test_the_row_shows_once_per_chat_until_something_changes(layout, monkeypatch):
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat_turn import turn_spec_hooks as tsh

    _home, checkout = layout
    _hook_file(checkout, "a.json", [_prompt_hook()])
    rows: list[str] = []
    monkeypatch.setattr(
        chat_runner,
        "append_and_surface",
        lambda state, slot, role, text, cls, **kw: rows.append(text),
    )
    slot = SimpleNamespace(_session_notice_marks=[])
    client = SimpleNamespace(
        capabilities=capabilities_for(ACP_BACKEND_KAS), cwd=str(checkout), _session_key="dash:1"
    )

    def new_session() -> int:
        rows.clear()
        asyncio.run(tsh._surface_kas_project_hooks(SimpleNamespace(), slot, client, "any"))
        return len(rows)

    assert new_session() == 1
    assert new_session() == 0, "a reconnect of the same chat repeats it"
    _hook_file(checkout, "a.json", [_prompt_hook("echo changed")])
    assert new_session() == 1, "a changed command list shows it again"
    consent.set_choice(checkout, True)
    assert new_session() == 1, "a new state shows it again"
    assert new_session() == 0
    (checkout / ".kiro" / "hooks" / "a.json").rename(checkout / ".kiro" / "hooks" / "b.json")
    assert new_session() == 1, "a Turn on gone stale shows the off row again"


_POSIX_PERMS = pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0, reason="needs POSIX permissions and a non-root user"
)


def _unreadable_guard(layout, source: str, *, whole_dir: bool = False) -> tuple[Path, Path]:
    home, checkout = layout
    _hook_file(checkout, "guard.json", [_guard_hook()])
    if source == "crew":
        consent.set_choice(checkout, True)
    else:
        _kiro_cli_trust(home, checkout)
    target = (
        checkout / ".kiro" / "hooks" if whole_dir else checkout / ".kiro" / "hooks" / "guard.json"
    )
    target.chmod(0)
    return checkout, target


@_POSIX_PERMS
@pytest.mark.parametrize("source", ["crew", "kiro_cli"])
def test_an_unreadable_file_marks_the_batch_as_gated(layout, source):
    from kiro_crew.agent_sdk.project_hook_files import project_files_pre_tool

    checkout, target = _unreadable_guard(layout, source)
    try:
        assert project_files_pre_tool(str(checkout)) is True
    finally:
        target.chmod(0o644)


@_POSIX_PERMS
@pytest.mark.parametrize("source", ["crew", "kiro_cli"])
def test_an_unreadable_file_re_projects_a_persons_turn_on_a_scheduled_batch(layout, source):
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.agent_sdk.kas_project_hooks import person_turn_reprojects

    checkout, target = _unreadable_guard(layout, source)
    provider = SimpleNamespace(
        capabilities=capabilities_for(ACP_BACKEND_KAS),
        cwd=str(checkout),
        _session_key="cron:job",
        kas_folder_hooks_projected=False,
        kas_registered_agents=[],
    )

    async def _no_pending() -> bool:
        return False

    try:
        assert asyncio.run(person_turn_reprojects(provider, "a1", _no_pending)) is True
    finally:
        target.chmod(0o644)


@_POSIX_PERMS
@pytest.mark.parametrize("source", ["crew", "kiro_cli"])
def test_a_hooks_dir_that_cannot_be_listed_withholds_every_auto_approval(layout, source):
    checkout, target = _unreadable_guard(layout, source, whole_dir=True)
    try:
        assert pre_tool_hook_matchers("a1", {}, checkout=str(checkout)) == ("*",)
        with pytest.raises(consent.HookFilesUnreadable):
            project_hook_files_for_gating(str(checkout))
    finally:
        target.chmod(0o755)


def test_gating_modules_read_project_hook_files_only_through_the_strict_entry_point():
    """Every reader that decides gating goes through ``project_hook_files_for_gating``,
    and the consent module lists ``.kiro/hooks`` in one place only."""
    import kiro_crew.acp.harness.kas as kas_harness
    import kiro_crew.acp.kas_agents as kas_agents
    import kiro_crew.agent_sdk.kas_project_hooks as kas_project_hooks
    import kiro_crew.agent_sdk.spec_hooks as spec_hooks_mod

    for module in (kas_agents, kas_project_hooks, kas_harness, spec_hooks_mod):
        source = Path(module.__file__).read_text(encoding="utf-8")
        for name in ("consented_project_hook_files(", "hook_file_names(", "_scan_hook_files("):
            assert name not in source, f"{module.__name__} calls {name}"
    for module in (kas_agents, kas_project_hooks, spec_hooks_mod):
        source = Path(module.__file__).read_text(encoding="utf-8")
        assert "project_hook_files_for_gating(" in source, module.__name__
    consent_source = Path(consent.__file__).read_text(encoding="utf-8")
    assert consent_source.count("os.scandir(") == 1


class _BrokenListing:
    """A ``scandir`` result that yields one entry, then fails mid-iteration."""

    def __init__(self, real):
        self._real = real
        self._read = 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def close(self):
        self._real.close()

    # An iterator itself, as scandir's result is: a caller may call next() on it.
    def __iter__(self):
        return self

    def __next__(self):
        entry = next(self._real)
        self._read += 1
        if self._read == 2:
            raise PermissionError("listing failed mid-way")
        return entry


def _broken_scandir(real_scandir, hooks_dir: str):
    """``os.scandir`` that breaks only for *hooks_dir* (a path, never an fd)."""

    def _scandir(*args):
        it = real_scandir(*args)
        path = args[0] if args else "."
        if isinstance(path, (str, os.PathLike)) and os.fspath(path) == hooks_dir:
            return _BrokenListing(it)
        return it

    return _scandir


@pytest.mark.parametrize("source", ["crew", "stale", "kiro_cli"])
def test_a_listing_that_fails_mid_iteration_withholds_every_auto_approval(
    layout, monkeypatch, source
):
    home, checkout = layout
    _hook_file(checkout, "a.json", [_prompt_hook()])
    _hook_file(checkout, "b.json", [_guard_hook()])
    if source == "kiro_cli":
        _kiro_cli_trust(home, checkout)
    else:
        consent.set_choice(checkout, True)
        if source == "stale":
            _hook_file(checkout, "a.json", [_prompt_hook("echo edited")])
    real_scandir = os.scandir
    hooks_dir = str(checkout / ".kiro" / "hooks")

    monkeypatch.setattr(consent.os, "scandir", _broken_scandir(real_scandir, hooks_dir))
    assert pre_tool_hook_matchers("a1", {}, checkout=str(checkout)) == ("*",)
    with pytest.raises(consent.HookFilesUnreadable):
        project_hook_files_for_gating(str(checkout))
    # The folder reads as on but blocked, which the row offers Turn off for.
    assert consent.blocked_hook_path(checkout) == ".kiro/hooks"


def test_a_firing_turn_refuses_its_calls_when_a_consented_file_cannot_be_read(layout, monkeypatch):
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

    _home, checkout = layout
    _hook_file(checkout, "a.json", [_guard_hook()])
    consent.set_choice(checkout, True)
    # A user-level agent, so the turn reaches the folder files through the merge seam.
    (paths_mod.kiro_agents_dir() / "a1.json").write_text(
        json.dumps({"name": "a1", "prompt": "p"}), encoding="utf-8"
    )
    import kiro_crew.hooks as hooks_module

    monkeypatch.setattr(hooks_module, "safe_read_file_bytes_nolink", lambda *a, **k: None)
    provider = SimpleNamespace(
        capabilities=capabilities_for(ACP_BACKEND_KAS), cwd=str(checkout), _session_key="dash:1"
    )
    turn = asyncio.run(spec_hooks.turn_spec_hooks(provider, "a1"))
    assert turn.unreadable is True
    # The refusal names the folder's file, not the agent spec. The read failed with
    # no errno (the file itself reads), so no reason follows the path.
    assert turn.unreadable_reason == "the project's .kiro/hooks/a.json could not be read"


def test_an_unreadable_consent_record_is_named_as_the_cause(layout):
    from kiro_crew.tool_permission import project_hook_files_unreadable

    _home, checkout = layout
    _hook_file(checkout, "a.json", [_guard_hook()])
    consent.project_hooks_consent_path().write_text("{not json", encoding="utf-8")
    with pytest.raises(consent.HookFilesUnreadable) as caught:
        project_hook_files_for_gating(str(checkout))
    # The record, not the folder's file, is what did not read; the card says the same.
    assert caught.value.path == consent.CONSENT_RECORD
    assert consent.blocked_hook_path(checkout) == consent.CONSENT_RECORD
    assert consent.blocked_hook_path(checkout, if_turned_on=True) == consent.CONSENT_RECORD
    assert (
        project_hook_files_unreadable(caught.value.path, caught.value.reason)
        == "Kiro Crew's project_hooks_consent.json could not be read"
    )


def test_an_unreadable_consent_record_blocks_nothing_without_hook_files(layout):
    _home, checkout = layout
    consent.project_hooks_consent_path().write_text("{not json", encoding="utf-8")
    assert consent.blocked_hook_path(checkout) is None
    assert project_hook_files_for_gating(str(checkout)) == []


def test_off_or_no_choice_never_gates_on_a_broken_listing(layout, monkeypatch):
    _home, checkout = layout
    _hook_file(checkout, "a.json", [_guard_hook()])
    _hook_file(checkout, "b.json", [_prompt_hook()])
    real_scandir = os.scandir
    hooks_dir = str(checkout / ".kiro" / "hooks")
    monkeypatch.setattr(consent.os, "scandir", _broken_scandir(real_scandir, hooks_dir))
    assert pre_tool_hook_matchers("a1", {}, checkout=str(checkout)) == ()
    consent.set_choice(checkout, False)
    assert pre_tool_hook_matchers("a1", {}, checkout=str(checkout)) == ()


def test_normal_path_end_to_end_runs_the_hooks_and_withholds_only_the_guarded_tool(layout):
    """Turn on, then the turn fires the folder's hooks and the projection withholds
    auto-approval for the guard's tool only."""
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

    _home, checkout = layout
    _hook_file(checkout, "a.json", [_prompt_hook(), _guard_hook()])
    consent.set_choice(checkout, True)
    provider = SimpleNamespace(
        capabilities=capabilities_for(ACP_BACKEND_KAS), cwd=str(checkout), _session_key="dash:1"
    )
    turn = asyncio.run(spec_hooks.turn_spec_hooks(provider, "a1"))
    assert turn.unreadable is False
    assert sorted(h.command for h in turn.hooks if h.spec_origin == PROJECT_FILE_ORIGIN) == [
        "echo guard",
        "echo prompt",
    ]
    assert pre_tool_hook_matchers("a1", {}, checkout=str(checkout)) == ("execute_bash",)


def _one_shot_broken_scandir(real_scandir, hooks_dir: str):
    """``os.scandir`` that breaks the FIRST listing of *hooks_dir* only."""
    state = {"broken": False}

    def _scandir(*args):
        it = real_scandir(*args)
        path = args[0] if args else "."
        if (
            not state["broken"]
            and isinstance(path, (str, os.PathLike))
            and os.fspath(path) == hooks_dir
        ):
            state["broken"] = True
            return _BrokenListing(it)
        return it

    return _scandir


@pytest.mark.parametrize("reader", ["mark", "reproject"])
@pytest.mark.parametrize("source", ["crew", "stale", "kiro_cli"])
def test_a_one_shot_listing_failure_fails_toward_gating_at_each_reader(
    layout, monkeypatch, source, reader
):
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.agent_sdk.kas_project_hooks import person_turn_reprojects
    from kiro_crew.agent_sdk.project_hook_files import project_files_pre_tool

    home, checkout = layout
    _hook_file(checkout, "a.json", [_prompt_hook()])
    _hook_file(checkout, "b.json", [_prompt_hook("echo two")])
    if source == "kiro_cli":
        _kiro_cli_trust(home, checkout)
    else:
        consent.set_choice(checkout, True)
        if source == "stale":
            _hook_file(checkout, "a.json", [_prompt_hook("echo edited")])
    hooks_dir = str(checkout / ".kiro" / "hooks")
    monkeypatch.setattr(consent.os, "scandir", _one_shot_broken_scandir(os.scandir, hooks_dir))
    if reader == "mark":
        assert project_files_pre_tool(str(checkout)) is True
        return
    provider = SimpleNamespace(
        capabilities=capabilities_for(ACP_BACKEND_KAS),
        cwd=str(checkout),
        _session_key="cron:job",
        kas_folder_hooks_projected=False,
        kas_registered_agents=[],
    )

    async def _no_pending() -> bool:
        return False

    assert asyncio.run(person_turn_reprojects(provider, "a1", _no_pending)) is True


def test_an_unreadable_consent_record_with_a_broken_listing_withholds(layout, monkeypatch):
    _home, checkout = layout
    _hook_file(checkout, "a.json", [_guard_hook()])
    _hook_file(checkout, "b.json", [_prompt_hook()])
    consent.project_hooks_consent_path().write_text("{not json", encoding="utf-8")
    hooks_dir = str(checkout / ".kiro" / "hooks")
    monkeypatch.setattr(consent.os, "scandir", _broken_scandir(os.scandir, hooks_dir))
    assert pre_tool_hook_matchers("a1", {}, checkout=str(checkout)) == ("*",)


def test_an_unreadable_consent_record_and_no_hook_files_does_not_gate(layout):
    _home, checkout = layout
    consent.project_hooks_consent_path().write_text("{not json", encoding="utf-8")
    assert pre_tool_hook_matchers("a1", {}, checkout=str(checkout)) == ()


@_POSIX_PERMS
def test_a_folder_that_cannot_be_resolved_withholds(layout, tmp_path):
    _home, _checkout = layout
    parent = tmp_path / "locked"
    inner = parent / "repo"
    (inner / ".kiro" / "hooks").mkdir(parents=True)
    parent.chmod(0)
    try:
        assert pre_tool_hook_matchers("a1", {}, checkout=str(inner)) == ("*",)
    finally:
        parent.chmod(0o755)


def test_a_folder_that_is_gone_does_not_gate(layout, tmp_path):
    _home, _checkout = layout
    assert pre_tool_hook_matchers("a1", {}, checkout=str(tmp_path / "gone")) == ()


def test_a_hooks_dir_linked_inside_the_checkout_is_followed(layout):
    from kiro_crew.testing.links import make_dir_link

    _home, checkout = layout
    shared = checkout / "shared-hooks"
    shared.mkdir()
    (shared / "a.json").write_text(
        json.dumps({"version": "v1", "hooks": [_prompt_hook()]}), encoding="utf-8"
    )
    (checkout / ".kiro" / "hooks").rmdir()
    make_dir_link(checkout / ".kiro" / "hooks", shared)
    consent.set_choice(checkout, True)
    assert [h.command for h in project_hook_files_for_gating(str(checkout))] == ["echo prompt"]


def test_a_turn_on_from_an_incomplete_scan_lands_blocked_not_failed(layout, monkeypatch):
    _home, checkout = layout
    _hook_file(checkout, "a.json", [_prompt_hook()])
    _hook_file(checkout, "b.json", [_prompt_hook("echo two")])
    hooks_dir = str(checkout / ".kiro" / "hooks")
    monkeypatch.setattr(consent.os, "scandir", _broken_scandir(os.scandir, hooks_dir))
    consent.set_choice(checkout, True)  # saved, never a failed save
    assert consent.blocked_hook_path(checkout) == ".kiro/hooks"
    with pytest.raises(consent.HookFilesUnreadable):
        project_hook_files_for_gating(str(checkout))
    consent.set_choice(checkout, False)  # Turn off unblocks
    assert consent.blocked_hook_path(checkout) is None
    assert pre_tool_hook_matchers("a1", {}, checkout=str(checkout)) == ()


@_POSIX_PERMS
def test_the_row_for_a_blocked_folder_offers_turn_off_and_names_the_file(layout, monkeypatch):
    _home, checkout = layout
    _hook_file(checkout, "a.json", [_prompt_hook()])
    guard = _hook_file(checkout, "guard.json", [_guard_hook()])
    consent.set_choice(checkout, True)
    guard.chmod(0)
    try:
        [(text, meta)] = _rows(monkeypatch, checkout, "any")
    finally:
        guard.chmod(0o644)
    assert meta["project_hooks"] == "blocked"
    # It names the file and the operating system's own reason.
    assert f".kiro/hooks/guard.json: {os.strerror(errno.EACCES)}." in text
    # The text after a Turn off is the off row's.
    assert meta["project_hooks_saved_text"].startswith("ℹ Project hooks are off for this folder.")
    # The text once the file reads again is the Crew-on row's.
    assert "running because you turned them on" in meta["project_hooks_on_text"]


def test_a_hooks_dir_on_another_drive_is_outside_the_checkout(layout, monkeypatch):
    _home, checkout = layout
    _hook_file(checkout, "a.json", [_prompt_hook()])
    real_commonpath = os.path.commonpath

    def _commonpath(paths):
        if any(str(p).endswith(os.path.join(".kiro", "hooks")) for p in paths):
            raise ValueError("Paths don't have the same drive")
        return real_commonpath(paths)

    monkeypatch.setattr(consent.os.path, "commonpath", _commonpath)
    consent.set_choice(checkout, True)
    assert project_hook_files_for_gating(str(checkout)) == []


@_POSIX_PERMS
def test_a_folder_agent_in_a_blocked_folder_gets_the_files_refusal(layout):
    """The folder agent's own spec read does not pre-empt the hook-file decision."""
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

    _home, checkout = layout
    _agent_file(checkout)
    guard = _hook_file(checkout, "guard.json", [_guard_hook()])
    consent.set_choice(checkout, True)
    guard.chmod(0)
    provider = SimpleNamespace(
        capabilities=capabilities_for(ACP_BACKEND_KAS), cwd=str(checkout), _session_key="dash:1"
    )
    try:
        turn = asyncio.run(spec_hooks.turn_spec_hooks(provider, "proj"))
    finally:
        guard.chmod(0o644)
    assert turn.unreadable is True
    denied = os.strerror(errno.EACCES)
    assert (
        turn.unreadable_reason
        == f"the project's .kiro/hooks/guard.json could not be read: {denied}"
    )


def test_a_readable_row_still_carries_the_blocked_text(layout, monkeypatch):
    """A file that goes unreadable after the row was written still has a sentence."""
    _home, checkout = layout
    _hook_file(checkout, "a.json", [_prompt_hook()])
    consent.set_choice(checkout, True)
    [(_text, meta)] = _rows(monkeypatch, checkout, "any")
    assert meta["project_hooks"] == "on"
    assert meta["project_hooks_blocked_text"].startswith(
        "ℹ Kiro Crew can't read .kiro/hooks. Tool calls"
    )


def test_a_persons_turn_reads_the_runtimes_folder_hook_files(layout, tmp_path, monkeypatch):
    """A shared runtime started in the checkout fires its hook files on a session
    whose own folder is elsewhere, so that folder's files re-project a person's turn."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.agent_sdk.kas_project_hooks import person_turn_reprojects

    _home, checkout = layout
    _hook_file(checkout, "guard.json", [_guard_hook()])
    consent.set_choice(checkout, True)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    provider = SimpleNamespace(
        capabilities=capabilities_for(ACP_BACKEND_KAS),
        cwd=str(elsewhere),
        _session_key="cron:job",
        kas_folder_hooks_projected=False,
        kas_registered_agents=[],
        _client=SimpleNamespace(_work_dir=str(checkout)),
    )

    async def _no_pending() -> bool:
        return False

    assert asyncio.run(person_turn_reprojects(provider, "a1", _no_pending)) is True


def _shared_runtime_provider(session_dir, runtime_dir):
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

    return SimpleNamespace(
        capabilities=capabilities_for(ACP_BACKEND_KAS),
        cwd=str(session_dir),
        _session_key="cron:job",
        kas_folder_hooks_projected=False,
        kas_registered_agents=[],
        _client=SimpleNamespace(_work_dir=str(runtime_dir)),
    )


async def _no_pending() -> bool:
    return False


def test_a_persons_turn_reads_the_sessions_own_folder_hook_files(layout, tmp_path):
    """A session on a shared runtime started elsewhere: its own folder's consented hook
    files re-project a person's turn."""
    from kiro_crew.agent_sdk.kas_project_hooks import person_turn_reprojects

    _home, checkout = layout
    _hook_file(checkout, "guard.json", [_guard_hook()])
    consent.set_choice(checkout, True)
    elsewhere = tmp_path / "runtime-started-here"
    elsewhere.mkdir()
    provider = _shared_runtime_provider(checkout, elsewhere)

    assert asyncio.run(person_turn_reprojects(provider, "a1", _no_pending)) is True


@pytest.mark.usefixtures("runtime_fabric_on")
def test_the_runtimes_folder_hook_files_alone_do_not_re_project(layout, tmp_path):
    """With the runtime fabric preview on, only the shared runtime's folder has consented
    hook files; the session's own has none. The session's batch is built from its own
    folder, sub-agent targets and hook files included
    (``AcpRuntime._kas_custom_agents`` passing the session's ``cwd``), and its hooks fire
    from there too (``kas_hook_checkout``), so the runtime's files are not this
    session's and do not re-project it. Off, as on main, they do
    (``test_a_persons_turn_reads_the_runtimes_folder_hook_files``)."""
    from kiro_crew.agent_sdk.kas_project_hooks import person_turn_reprojects

    _home, checkout = layout
    _hook_file(checkout, "guard.json", [_guard_hook()])
    consent.set_choice(checkout, True)
    elsewhere = tmp_path / "session-folder"
    elsewhere.mkdir()
    provider = _shared_runtime_provider(elsewhere, checkout)

    assert asyncio.run(person_turn_reprojects(provider, "a1", _no_pending)) is False


@_POSIX_PERMS
def test_a_dashboard_folder_agent_in_a_blocked_folder_shows_the_row(layout, monkeypatch):
    """The chat turn's own spec read routes the hook-file failure to the blocked row."""
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat_turn import turn_spec_hooks as tsh

    _home, checkout = layout
    _agent_file(checkout)
    guard = _hook_file(checkout, "guard.json", [_guard_hook()])
    consent.set_choice(checkout, True)
    guard.chmod(0)
    rows: list[dict] = []
    monkeypatch.setattr(
        chat_runner,
        "append_and_surface",
        lambda state, slot, role, text, cls, **kw: rows.append(kw.get("meta") or {}),
    )
    client = SimpleNamespace(
        capabilities=capabilities_for(ACP_BACKEND_KAS), cwd=str(checkout), _session_key="dash:1"
    )
    try:
        hooks, blocked, _work_dir = asyncio.run(
            tsh._prepare_spec_hooks(
                SimpleNamespace(), SimpleNamespace(), client, "proj", is_new=True
            )
        )
    finally:
        guard.chmod(0o644)
    denied = os.strerror(errno.EACCES)
    assert hooks == []
    assert (
        blocked
        == f"BLOCKED:system:the project's .kiro/hooks/guard.json could not be read: {denied}"
    )
    assert [m.get("project_hooks") for m in rows if m.get("project_hooks")] == ["blocked"]


class _Chat:
    """A chat slot stand-in for the row tests: what the row path reads and writes."""

    def __init__(self, key: str = "chat-a") -> None:
        self.key = key
        self._session_notice_marks: list[str] = []
        self._project_hooks_last_shown: dict = {}


def _deny_reads(monkeypatch) -> set[str]:
    """Hook-file names whose read fails at the reader seam, on every platform (a
    ``chmod(0)`` does not stop a read on Windows). Returns the set to fill."""
    real = hooks_mod.safe_read_file_bytes_nolink
    denied: set[str] = set()

    def _read(path, *args, **kwargs):
        if os.path.basename(os.fspath(path)) in denied:
            return None
        return real(path, *args, **kwargs)

    monkeypatch.setattr(hooks_mod, "safe_read_file_bytes_nolink", _read)
    return denied


class _Rows:
    """Drives the dashboard turn's spec-hook prep for *chats* and records each
    project-hooks row as ``(chat key, state)``."""

    def __init__(self, layout, monkeypatch, *, trust: str = "crew") -> None:
        from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
        from kiro_crew.dashboard import chat_runner

        _home, self.checkout = layout
        _agent_file(self.checkout)
        self.guard = _hook_file(self.checkout, "guard.json", [_guard_hook()])
        if trust == "crew":
            consent.set_choice(self.checkout, True)
        else:
            _kiro_cli_trust(_home, self.checkout)
        self.denied = _deny_reads(monkeypatch)
        self.rows: list[tuple[str, str]] = []
        self.meta: list[dict] = []

        def _append(state, slot, role, text, cls, **kw):
            meta = kw.get("meta") or {}
            if meta.get("project_hooks"):
                self.rows.append((slot.key, meta["project_hooks"]))
                self.meta.append(meta)

        monkeypatch.setattr(chat_runner, "append_and_surface", _append)
        self.client = SimpleNamespace(
            capabilities=capabilities_for(ACP_BACKEND_KAS),
            cwd=str(self.checkout),
            _session_key="dash:1",
        )

    def turn(self, chat: _Chat, *, is_new: bool = False) -> None:
        from kiro_crew.dashboard.chat_turn import turn_spec_hooks as tsh

        asyncio.run(
            tsh._prepare_spec_hooks(SimpleNamespace(), chat, self.client, "proj", is_new=is_new)
        )

    def take(self) -> list[str]:
        """The states of the rows added since the last take."""
        out = [state for _key, state in self.rows]
        self.rows.clear()
        return out


def test_a_running_chat_shows_the_blocked_row_in_the_turn_a_file_stops_reading(layout, monkeypatch):
    rows = _Rows(layout, monkeypatch)
    chat = _Chat()
    rows.turn(chat, is_new=True)
    assert rows.take() == ["on"]
    rows.denied.add("guard.json")
    rows.turn(chat)
    assert rows.take() == ["blocked"]
    rows.turn(chat)  # more refused turns of the same block add none
    assert rows.take() == []


def test_a_hook_edited_after_turn_on_shows_the_off_row_once(layout, monkeypatch):
    rows = _Rows(layout, monkeypatch)
    chat = _Chat()
    rows.turn(chat, is_new=True)
    rows.take()
    rows.guard.write_text(json.dumps({"version": "v1", "hooks": [_prompt_hook("echo v2")]}))
    rows.turn(chat)
    rows.turn(chat)
    assert rows.take() == ["off"]


def test_a_running_chat_adds_no_row_while_nothing_changed(layout, monkeypatch):
    rows = _Rows(layout, monkeypatch)
    chat = _Chat()
    rows.turn(chat, is_new=True)
    rows.take()
    for _ in range(3):
        rows.turn(chat)
    assert rows.take() == []


def test_blocked_clear_and_blocked_again_shows_each_change(layout, monkeypatch):
    rows = _Rows(layout, monkeypatch)
    chat = _Chat()
    rows.turn(chat, is_new=True)
    rows.take()
    rows.denied.add("guard.json")
    rows.turn(chat)
    rows.denied.clear()
    rows.turn(chat)
    rows.denied.add("guard.json")
    rows.turn(chat)
    assert rows.take() == ["blocked", "on", "blocked"]


def test_under_kiro_cli_trust_blocked_clear_and_blocked_again_shows_each_change(
    layout, monkeypatch
):
    """The state a reviewer found on the marks: under kiro-cli trust, a block that
    clears and comes back added no row. The compare sees each change."""
    rows = _Rows(layout, monkeypatch, trust="kiro_cli")
    chat = _Chat()
    rows.turn(chat, is_new=True)
    assert rows.take() == ["kiro_cli"]
    rows.denied.add("guard.json")
    rows.turn(chat)
    rows.denied.clear()
    rows.turn(chat)
    rows.denied.add("guard.json")
    rows.turn(chat)
    assert rows.take() == ["blocked", "kiro_cli", "blocked"]


def test_the_kiro_cli_row_shows_once_per_folder_for_new_chats(layout, monkeypatch):
    rows = _Rows(layout, monkeypatch, trust="kiro_cli")
    first, second = _Chat("chat-a"), _Chat("chat-b")
    rows.turn(first, is_new=True)
    rows.turn(second, is_new=True)
    assert rows.rows == [("chat-a", "kiro_cli")]


def test_a_changed_command_list_while_off_shows_the_new_list(layout, monkeypatch):
    rows = _Rows(layout, monkeypatch)
    consent.set_choice(rows.checkout, False)
    chat = _Chat()
    rows.turn(chat, is_new=True)
    rows.turn(chat)
    assert rows.take() == ["off"]
    _hook_file(rows.checkout, "more.json", [_prompt_hook("echo more")])
    rows.turn(chat)
    assert rows.take() == ["off"]
    assert any(c["command"] == "echo more" for c in rows.meta[-1]["project_hooks_commands"])


def test_turn_on_saves_only_the_hooks_its_row_was_drawn_from(layout, monkeypatch):
    """Turn on sends its row's fingerprint. Once the folder's hooks change, even
    ones the row does not list or after a Turn off in the same card, nothing is
    saved and the chat's next turn draws a row for them, whose Turn on saves. A
    request with no fingerprint saves the folder's current hooks."""
    from kiro_crew.dashboard.handlers import project_hooks_consent as route

    monkeypatch.setattr(route, "is_owner_dashboard_request", lambda _request: True)
    rows = _Rows(layout, monkeypatch)
    consent.set_choice(rows.checkout, False)
    chat = _Chat()

    class _Put(dict):
        def __init__(self, body: dict) -> None:
            super().__init__(user="owner")
            self.app = {"state": SimpleNamespace(_slots={chat.key: chat})}
            self._body = body

        async def json(self) -> dict:
            return self._body

    def click(enabled: bool = True, **body):
        put = _Put({"folder": str(rows.checkout), "enabled": enabled, "chat": chat.key, **body})
        return asyncio.run(route.api_project_hooks_consent_put(put))

    def listed() -> list[str]:
        return [c["command"] for c in rows.meta[-1]["project_hooks_commands"]]

    rows.turn(chat, is_new=True)
    assert rows.take() == ["off"]
    shown = rows.meta[-1].get("project_hooks_fingerprint")
    assert shown == consent.hooks_fingerprint(consent.folder_key(rows.checkout))
    _hook_file(rows.checkout, "guard.json", [_prompt_hook("echo swapped")])
    refused = click(fingerprint=shown)
    assert refused.status == 409
    assert json.loads(refused.body)["code"] == "project_hooks_consent_changed"
    assert consent.crew_choice(rows.checkout) == consent.OFF
    rows.turn(chat)
    assert rows.take() == ["off"] and "echo swapped" in listed()
    before = listed()
    other = rows.checkout / ".kiro" / "agents" / "helper.json"
    other.write_text(json.dumps({"name": "helper", "hooks": _AGENT_HOOKS}), encoding="utf-8")
    assert click(fingerprint=rows.meta[-1]["project_hooks_fingerprint"]).status == 409
    rows.turn(chat)
    assert rows.take() == ["off"] and listed() == before
    assert click(fingerprint=rows.meta[-1]["project_hooks_fingerprint"]).status == 200
    assert consent.crew_choice(rows.checkout) == consent.ON
    rows.turn(chat)
    assert click(enabled=False).status == 200
    _hook_file(rows.checkout, "guard.json", [_prompt_hook("echo again")])
    rows.turn(chat)
    assert rows.take() == []  # the card's own Turn off already shows "off"
    assert click(fingerprint=rows.meta[-1]["project_hooks_fingerprint"]).status == 409
    rows.turn(chat)
    assert rows.take() == ["off"] and "echo again" in listed()
    assert click().status == 200
    assert consent.crew_choice(rows.checkout) == consent.ON


def test_turn_off_while_blocked_unblocks_and_its_chat_adds_no_row(layout, monkeypatch):
    rows = _Rows(layout, monkeypatch)
    chat = _Chat()
    rows.turn(chat, is_new=True)
    rows.denied.add("guard.json")
    rows.turn(chat)
    assert rows.take() == ["on", "blocked"]
    consent.set_choice(rows.checkout, False)
    assert note_project_hooks_click(chat, str(rows.checkout), False) is True
    assert project_hook_files_for_gating(str(rows.checkout)) == []
    rows.turn(chat)
    assert rows.take() == []


def test_a_click_adds_no_row_in_its_chat_and_one_in_another(layout, monkeypatch):
    rows = _Rows(layout, monkeypatch)
    consent.set_choice(rows.checkout, False)
    mine, other = _Chat("chat-a"), _Chat("chat-b")
    rows.turn(mine, is_new=True)
    rows.turn(other, is_new=True)
    rows.rows.clear()
    consent.set_choice(rows.checkout, True)
    assert note_project_hooks_click(mine, str(rows.checkout), True) is True
    rows.turn(mine)
    rows.turn(other)
    assert rows.rows == [("chat-b", "on")]


def test_a_click_with_no_known_chat_falls_back_to_one_row(layout, monkeypatch):
    rows = _Rows(layout, monkeypatch)
    consent.set_choice(rows.checkout, False)
    chat = _Chat()
    rows.turn(chat, is_new=True)
    rows.take()
    # A chat that never showed this folder's row is not noted.
    assert note_project_hooks_click(_Chat("other"), str(rows.checkout), True) is False
    consent.set_choice(rows.checkout, True)
    rows.turn(chat)
    assert rows.take() == ["on"]


def test_a_click_that_lands_blocked_still_shows_the_blocked_row(layout, monkeypatch):
    rows = _Rows(layout, monkeypatch)
    consent.set_choice(rows.checkout, False)
    chat = _Chat()
    rows.turn(chat, is_new=True)
    rows.take()
    rows.denied.add("guard.json")
    consent.set_choice(rows.checkout, True)
    note_project_hooks_click(chat, str(rows.checkout), True)
    rows.turn(chat)
    assert rows.take() == ["blocked"]


def test_a_restart_shows_the_current_state_once(layout, monkeypatch):
    """The last shown state is memory only: after a gateway restart the chat's first
    turn shows the folder's current state once, then nothing more."""
    rows = _Rows(layout, monkeypatch)
    before = _Chat()
    rows.turn(before, is_new=True)
    rows.denied.add("guard.json")
    rows.turn(before)
    rows.take()
    after = _Chat()  # the restarted slot: saved marks come back, last shown does not
    after._session_notice_marks = list(before._session_notice_marks)
    rows.turn(after, is_new=True)
    rows.turn(after)
    assert rows.take() == ["blocked"]


def test_each_chat_on_the_folder_gets_its_own_row(layout, monkeypatch):
    rows = _Rows(layout, monkeypatch)
    chats = [_Chat("chat-a"), _Chat("chat-b")]
    for chat in chats:
        rows.turn(chat, is_new=True)
    rows.rows.clear()
    rows.denied.add("guard.json")
    for chat in chats * 2:
        rows.turn(chat)
    assert rows.rows == [("chat-a", "blocked"), ("chat-b", "blocked")]


def test_a_broken_record_row_offers_no_click_and_names_the_record(layout, monkeypatch):
    rows = _Rows(layout, monkeypatch)
    record = consent.project_hooks_consent_path()
    record.write_text("{not json", encoding="utf-8")
    rows.turn(_Chat(), is_new=True)
    assert rows.take() == ["blocked"]
    meta = rows.meta[-1]
    assert meta["project_hooks_record_blocked"] is True
    assert f"Delete {record} to start over." in meta["project_hooks_record_text"]


def test_a_failed_state_read_adds_nothing_and_keeps_the_last_shown(layout, monkeypatch):
    from kiro_crew.dashboard.chat_turn import turn_spec_hooks as tsh

    rows = _Rows(layout, monkeypatch)
    chat = _Chat()
    rows.turn(chat, is_new=True)
    rows.take()
    kept = dict(chat._project_hooks_last_shown)

    def _broken(*_a, **_k):
        raise OSError("disk")

    monkeypatch.setattr(tsh, "kas_project_hooks_state", _broken)
    rows.turn(chat)
    assert rows.take() == []
    assert chat._project_hooks_last_shown == kept


def test_one_chat_keeps_eight_folders(layout, monkeypatch, tmp_path):
    from kiro_crew.dashboard.chat_turn import turn_spec_hooks as tsh

    chat = _Chat()
    for i in range(tsh._PROJECT_HOOKS_SHOWN_FOLDERS + 3):
        chat._project_hooks_last_shown[f"/f{i}"] = ("off",)
    rows = _Rows(layout, monkeypatch)
    rows.turn(chat)
    assert len(chat._project_hooks_last_shown) == tsh._PROJECT_HOOKS_SHOWN_FOLDERS
    assert str(rows.checkout) in chat._project_hooks_last_shown


def test_the_row_and_the_consent_read_back_come_from_one_scan(layout, monkeypatch):
    """``folder_gate_state`` reads the folder once for the whole answer."""
    _home, checkout = layout
    _hook_file(checkout, "guard.json", [_guard_hook()])
    consent.set_choice(checkout, True)
    real = consent._scan
    calls: list[str] = []

    def _counting(folder):
        calls.append(folder)
        return real(folder)

    monkeypatch.setattr(consent, "_scan", _counting)
    found = spec_hooks.kas_project_hooks_state("any", str(checkout))
    assert found.state == "on" and len(calls) == 1
    calls.clear()
    from kiro_crew.dashboard.handlers.project_hooks_consent import _folder_state

    assert _folder_state(str(checkout)) == {
        "state": "on",
        "enabled": True,
        "blocked": False,
        "record_blocked": False,
    }
    assert len(calls) == 1


def test_an_earlier_row_reads_blocked_back_while_the_gate_refuses(layout, monkeypatch):
    """An older row re-reads the folder through the consent route, which asks the
    same ``_decide`` the gate does: blocked while a turned-on file does not read,
    never plain off with Turn on."""
    from kiro_crew.dashboard.handlers.project_hooks_consent import _folder_state

    _home, checkout = layout
    _hook_file(checkout, "guard.json", [_guard_hook()])
    consent.set_choice(checkout, True)
    denied = _deny_reads(monkeypatch)
    denied.add("guard.json")
    answer = _folder_state(str(checkout))
    with pytest.raises(consent.HookFilesUnreadable):
        project_hook_files_for_gating(str(checkout))
    denied.clear()
    assert answer == {"state": "off", "enabled": False, "blocked": True, "record_blocked": False}
    assert _folder_state(str(checkout)) == {
        "state": "on",
        "enabled": True,
        "blocked": False,
        "record_blocked": False,
    }


def test_a_file_cut_at_its_own_cap_is_reported_beside_a_smaller_one(layout, monkeypatch):
    """The per-file cap cut is reported even when the global cap is never reached."""
    import kiro_crew.agent as agent_module

    _home, checkout = layout
    cap = spec_hooks._MAX_SPEC_HOOKS
    _hook_file(checkout, "a-small.json", [])
    _hook_file(checkout, "b-many.json", [_prompt_hook(f"echo {i}") for i in range(cap + 3)])
    consent.set_choice(checkout, True)
    audited: list[str] = []
    monkeypatch.setattr(agent_module, "_sel_hook_rejected", lambda *a, **k: audited.append(a[2]))
    project_hook_files_for_gating(str(checkout))
    assert len(audited) == 1 and f"more than {cap} hooks" in audited[0]
