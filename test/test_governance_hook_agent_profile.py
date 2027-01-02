"""A spec hook's own agent's ``task`` profile replaces the surface for a sealed ``user``
spec's hook and only narrows any other; a hook no agent owns follows the surface."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from governance_chokepoints_helpers import _isolate  # noqa: F401 (autouse)
from governance_chokepoints_helpers import _install
from hook_root_helpers import admitted_tmp_path_fixture, hook_plant_root_fixture  # noqa: F401

import kiro_crew.agent as spec_files_mod
import kiro_crew.hook_event_governance as heg_mod
import kiro_crew.hooks as hooks_mod
import kiro_crew.sandbox_wrap as sandbox_wrap_mod
from conftest import requires_symlinks
from kiro_crew import platform_compat, sandbox
from kiro_crew.acp import kas_target_hooks as kth
from kiro_crew.acp import kas_wire
from kiro_crew.acp.kas_target_hooks import declared_hooks
from kiro_crew.agent_discovery_parts import dir_revision
from kiro_crew.agent_sdk import spec_hooks
from kiro_crew.agent_sdk.spec_hooks import _convert, _user_dir_origin, crew_fired_spec_hooks
from kiro_crew.agent_sdk.turn_pre_tool_block import _joined
from kiro_crew.config import paths
from kiro_crew.hooks import (
    HOOK_EVENT_PRE_TOOL_USE,
    HOOK_EVENT_USER_PROMPT_SUBMIT,
    ScriptHook,
    ScriptHookResult,
    ScriptHookStore,
    run_script_hook,
)
from kiro_crew.platform import governance_profiles as gp
from kiro_crew.session import HEARTBEAT_KEY
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_real_user_specs_sealed = getattr(heg_mod, "user_specs_sealed", None)
_real_wrap_argv = sandbox_wrap_mod.wrap_argv
_real_configured_sandbox = getattr(heg_mod, "_configured_sandbox", None)
_real_hook_origin = getattr(heg_mod, "hook_origin", None)

_AGENT = "guarded"
_CRON_KEY = "cron:job"

#: What a task profile names to refuse a hook its surface lets run, per check.
_NARROWING = {"capability": {"enabled": False}} | {
    row: {"enabled": True, "scopes": {row: {"mode": "allow", "allow": [item]}}}
    for row, item in (("events", "Stop"), ("hooks", "other/PreToolUse/1"), ("commands", "x"))
}


@pytest.fixture(autouse=True)
def _quiet(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr("kiro_crew.edition.EDITION", "oss")
    _install(None)
    # A CI runner may have no namespace sandbox; the spawn path is still the
    # sandboxed one (``sandboxed_spawn_argv_async``), only its wrapping is a pass-through.
    _floor_monkeypatch.setattr("kiro_crew.sandbox.wrap_argv", lambda argv, **k: (list(argv), None))
    _floor_monkeypatch.setattr("kiro_crew.sandbox.cgroup_scope_argv", lambda argv: list(argv))
    _floor_monkeypatch.setattr(hooks_mod, "get_global_hook_store", lambda: None)
    # The widening tests judge a host whose sandbox seals the kiro agents tree; the
    # unsealed host has tests of its own below.
    _floor_monkeypatch.setattr(heg_mod, "user_specs_sealed", lambda: True, raising=False)
    _floor_monkeypatch.setattr(sandbox_wrap_mod, "_seal_began", 0.0, raising=False)
    _floor_monkeypatch.setattr(heg_mod, "hook_origin", lambda h: h.spec_origin, raising=False)


def _profile(name: str, bind_type: str, bind_id: str, script_hooks: dict, row: str = "") -> None:
    assert gp._PROFILES_DIR is not None
    caps = {row or "script_hooks": script_hooks}
    doc = {"name": name, "bind": {"type": bind_type, "id": bind_id}, "capabilities": caps}
    (gp._PROFILES_DIR / f"{name}.json").write_text(json.dumps(doc), encoding="utf-8")
    gp.reset_store()


def _surface(script_hooks: dict, surface: str = "cron") -> None:
    _profile(surface, "surface", surface, script_hooks)


def _task(script_hooks: dict, agent: str = _AGENT) -> None:
    _profile(f"task-{agent}", "task", agent, script_hooks)


def _spec_hook(
    agent: str = _AGENT, command: str = "exit 0", origin: str = "user", event: str = "preToolUse"
) -> ScriptHook:
    (hook,) = _convert(agent, {"hooks": {event: [{"command": command}]}})[0]
    return dataclasses.replace(hook, spec_origin=origin)


async def _runs(hook: ScriptHook, key: str = _CRON_KEY) -> bool:
    result = await run_script_hook(hook, "", {"session_key": key})
    assert result.refused or result.exit_code == 0, result
    return not result.refused


@pytest.mark.asyncio
@pytest.mark.parametrize("twin", ["agent", "file"])
async def test_a_copy_folded_into_a_hook_can_still_refuse_it(monkeypatch, twin: str) -> None:
    _surface({"enabled": twin == "agent"})
    _task({"enabled": True})
    _task({"enabled": False}, agent="other")
    copy = _spec_hook(agent="other", origin="user" if twin == "agent" else "user_file")
    (kept,), rows = _joined([_spec_hook()], [copy]), _rows(monkeypatch)
    assert [h.joined for h in _joined([_spec_hook()] * 2, [copy])] == [(copy,)] * 2
    monkeypatch.setattr("kiro_crew.agent._spec_hook_script", lambda c: keyed.append(c) or c)
    keyed: list[str] = []
    assert len(_joined([_spec_hook()] * 3, [copy] * 3)) == 3 and len(keyed) == 6
    assert await _runs(_spec_hook()) and not await _runs(kept)
    denied = {r["tool_name"] for r in rows if r["outcome"] == "denied"}
    assert denied == {f"run_script_hook:{copy.name}"}
    allow = {"mode": "allow", "allow": [heg_mod.hook_policy_name(kept)]}
    _surface({"enabled": True, "scopes": {"hooks": allow}})
    _task_without_the_row(), _task_without_the_row("other")  # the surface alone decides
    assert await _runs(kept)


def test_a_hook_whose_spec_changed_since_its_event_check_is_refused() -> None:
    assert heg_mod.hook_refusal("", _spec_hook(), None, _AGENT, "") is None  # no one widened
    _task({"enabled": True})
    assert heg_mod.hook_refusal("", _spec_hook(), None, _AGENT, "user") is None
    assert "changed" in str(heg_mod.hook_refusal("", _spec_hook(), None, _AGENT, ""))


def test_a_spec_hook_belongs_to_its_agent_and_nothing_else_does() -> None:
    assert heg_mod.hook_agent(_spec_hook()) == _AGENT
    assert heg_mod.hook_agent(_spec_hook(origin="project")) == _AGENT
    assert heg_mod.hook_agent(_spec_hook(agent="ns:agent")) == "ns:agent"
    spoofed = ScriptHook(id=f"spec:{_AGENT}:PreToolUse:0", name="x", command="exit 0")
    assert heg_mod.hook_agent(spoofed) == ""
    for kind in ("user", "project"):
        assert (
            heg_mod.hook_agent(_spec_hook(agent=f"{kind}file:guard", origin=f"{kind}_file")) == ""
        )


@pytest.mark.asyncio
async def test_a_user_spec_hook_runs_and_a_project_spec_hook_of_the_same_agent_does_not() -> None:
    _surface({"enabled": False})
    _task({"enabled": True})
    user, project = _spec_hook(origin="user"), _spec_hook(origin="project")
    assert (user.id, project.id) == (f"spec:{_AGENT}:PreToolUse:0",) * 2
    assert await _runs(user)
    assert not await _runs(project)


@pytest.mark.asyncio
async def test_the_agents_profile_lets_its_hook_run_where_no_profile_resolves_deny_all() -> None:
    _task({"enabled": True})
    assert await _runs(_spec_hook(), key=HEARTBEAT_KEY)
    assert not await _runs(_spec_hook(agent="other"), key=HEARTBEAT_KEY)
    assert not await _runs(_spec_hook(origin="project"), key=HEARTBEAT_KEY)


def _task_without_the_row(agent: str = _AGENT) -> None:
    _profile(f"task-{agent}", "task", agent, {"enabled": False}, row="spawn")


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", ["user", "project"])
@pytest.mark.parametrize("surface_on", [True, False, None], ids=["on", "off", "deny-all"])
async def test_an_agents_profile_that_omits_the_row_leaves_the_surface_deciding(
    surface_on: "bool | None", origin: str
) -> None:
    if surface_on is not None:
        _surface({"enabled": surface_on})
    _task_without_the_row()
    key = _CRON_KEY if surface_on is not None else HEARTBEAT_KEY
    assert await _runs(_spec_hook(origin=origin), key=key) is bool(surface_on)


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", ["user", "project"])
@pytest.mark.parametrize("check", sorted(_NARROWING))
async def test_an_agents_profile_that_omits_the_row_keeps_the_surfaces_lists(check, origin) -> None:
    _task_without_the_row()
    _surface({"enabled": True})
    assert await _runs(_spec_hook(origin=origin))
    _surface(_NARROWING[check])
    assert not await _runs(_spec_hook(origin=origin))


@pytest.mark.parametrize("origin", ["user", "project"])
@pytest.mark.parametrize("check", ["hooks", "commands"])
def test_an_agents_profile_that_omits_the_row_keeps_the_surfaces_lists_unaudited(
    check: str, origin: str
) -> None:
    _task_without_the_row()
    hook = _spec_hook(origin=origin)
    _surface({"enabled": True})
    assert heg_mod.hook_refusal_without_audit(_CRON_KEY, hook, _AGENT) is None
    _surface(_NARROWING[check])
    assert heg_mod.hook_refusal_without_audit(_CRON_KEY, hook, _AGENT)


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", ["user", "project"])
@pytest.mark.parametrize("ceiling", ["policy", "lts"])
async def test_a_policy_or_an_lts_build_outranks_the_agents_profile(
    _floor_monkeypatch: pytest.MonkeyPatch, ceiling: str, origin: str
) -> None:
    if ceiling == "lts":
        _floor_monkeypatch.setattr("kiro_crew.edition.EDITION", "lts")
    else:
        off = {"script_hooks": {"enabled": False}}
        _install({"version": 1, "boot": {"fail_closed": True}, "capabilities": off})
    _surface({"enabled": True})
    _task({"enabled": True})
    assert not await _runs(_spec_hook(origin=origin))


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["run", "kas"])
@pytest.mark.parametrize("origin", ["user", "project"])
@pytest.mark.parametrize("check", sorted(_NARROWING))
async def test_the_agents_profile_refuses_a_hook_its_surface_lets_run(
    monkeypatch, check: str, origin: str, path: str
) -> None:
    _surface({"enabled": True})
    hook = _spec_hook(origin=origin)
    assert await _ran(path, monkeypatch, None, hook)
    _task(_NARROWING[check])
    assert not await _ran(path, monkeypatch, None, hook)


@pytest.mark.asyncio
@pytest.mark.parametrize("surface_on", [True, False])
async def test_with_no_profile_for_the_agent_the_surface_decides(surface_on: bool) -> None:
    _surface({"enabled": surface_on})
    _task({"enabled": not surface_on}, agent="someone-else")
    assert await _runs(_spec_hook()) is surface_on


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", ["", "user_file", "project_file"])
async def test_a_hook_no_agent_owns_is_judged_by_the_surface(monkeypatch, origin: str) -> None:
    _surface({"enabled": False})
    _task({"enabled": True})
    _task({"enabled": True}, agent="kirocrew")
    assert not await _runs(dataclasses.replace(_spec_hook(), spec_origin=origin))
    stored = ScriptHook("abc", "page", HOOK_EVENT_PRE_TOOL_USE, command="true", spec_origin=origin)
    assert not await _kas_executes(monkeypatch, stored)


def _rows(monkeypatch: pytest.MonkeyPatch) -> "list[dict]":
    rows: list[dict] = []
    sink = SimpleNamespace(log_governance_decision=lambda **k: rows.append(k))
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sink)
    monkeypatch.setattr(hooks_mod, "sel", lambda: sink)
    return rows


@pytest.mark.asyncio
@pytest.mark.parametrize("check", ["hooks", "commands"])
@pytest.mark.parametrize("decider", ["task", "surface"])
async def test_a_refusal_row_names_the_agent(monkeypatch, decider: str, check: str) -> None:
    rows = _rows(monkeypatch)
    _surface(_NARROWING[check] if decider == "surface" else {"enabled": True})
    _task(_NARROWING[check]) if decider == "task" else _task_without_the_row()
    assert not await _runs(_spec_hook())
    assert rows and {row["agent"] for row in rows} == {_AGENT}


async def _skills_load(tmp_path, origin: str = "user") -> bool:
    event, hook_id = HOOK_EVENT_USER_PROMPT_SUBMIT, f"spec:{_AGENT}:UserPromptSubmit:0"
    hook = ScriptHook(hook_id, "loader", event, skills=["plain"], spec_origin=origin)
    results = await ScriptHookStore(tmp_path).fire(
        event, "hi", session_key=_CRON_KEY, extra_hooks=[hook]
    )
    return [r.stdout for r in results] == ["Load skills: $plain"]


@pytest.mark.asyncio
async def test_a_skills_only_allow_row_names_the_agent(tmp_path, monkeypatch) -> None:
    rows = _rows(monkeypatch)
    _surface({"enabled": True})
    assert await _skills_load(tmp_path)
    skills = [r for r in rows if str(r.get("tool_name", "")).startswith("skills_only_hook:")]
    allowed = [r for r in skills if r.get("outcome") == "allowed"]
    assert allowed and {row["agent"] for row in allowed} == {_AGENT}


@pytest.mark.asyncio
@pytest.mark.parametrize("check", ["capability", "events", "hooks"])
async def test_a_skills_only_hook_is_narrowed_by_its_agents_profile(tmp_path, check: str) -> None:
    _surface({"enabled": True})
    assert await _skills_load(tmp_path)
    _task(_NARROWING[check])
    assert not await _skills_load(tmp_path)


async def _kas_executes(monkeypatch: pytest.MonkeyPatch, hook: ScriptHook) -> bool:
    ran: list[str] = []

    async def fake_run(hook, context="", hook_event=None, **_kw):
        ran.append(hook.command)
        return ScriptHookResult(hook_id=hook.id, hook_name=hook.name, event=hook.event, exit_code=0)

    monkeypatch.setattr(kas_wire, "_resolve_listed_hook", lambda *a: hook)
    monkeypatch.setattr(kas_wire, "_audit_execute", lambda *a, **k: None)
    monkeypatch.setattr(kas_wire, "_record_run", lambda *a: None)
    monkeypatch.setattr(hooks_mod, "run_script_hook", fake_run)
    try:
        await kas_wire.hooks_execute(
            {"hookId": "crew:script:x", "userPrompt": "{}"},
            session_key=_CRON_KEY,
            agent="kirocrew",
            listed=kas_wire.ListedHookStore(),
        )
    except kas_wire.HookExecuteRefused:
        assert ran == []
        return False
    assert ran == [hook.command]
    return True


@pytest.mark.asyncio
async def test_a_heartbeat_agents_profile_does_not_turn_on_its_hook_file_guards(
    monkeypatch,
) -> None:
    # The heartbeat gate fires only hook files, which belong to no agent, so a task
    # profile on the heartbeat agent decides neither the pre-check nor their spawn.
    from test_heartbeat_turn_spec_gate import _AGENT as HEARTBEAT_AGENT
    from test_heartbeat_turn_spec_gate import _guard_hook, _run_task, _Session

    import kiro_crew.sel as sel_mod
    from kiro_crew.agent_sdk import spec_hooks
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

    asked: list[str] = []
    file_guard = dataclasses.replace(
        _guard_hook(), id="spec:userfile:guard:PreToolUse:0", spec_origin="user_file"
    )

    async def one_guard(provider, agent, **_kw):
        asked.append(agent)
        return spec_hooks.TurnSpecHooks([file_guard], "/w", False, True)

    monkeypatch.setattr(sel_mod, "sel", MagicMock)
    monkeypatch.setattr(hooks_mod, "sel", MagicMock)
    monkeypatch.setattr(spec_hooks, "turn_spec_hooks", one_guard)
    _task({"enabled": True}, agent=HEARTBEAT_AGENT)
    session = _Session(ACP_BACKEND_KAS)
    await _run_task(session)
    assert asked == []
    assert (session.rejected, session.approved) == ([], ["rq1"])


@pytest.mark.parametrize("target_events", [None, ["Stop"]])
def test_a_parents_entry_covers_a_target_only_where_the_targets_profile_allows_its_event(
    target_events: "list[str] | None",
) -> None:
    _surface({"enabled": True}, surface="subagent")
    _task({"enabled": True}, agent="lead")
    scopes = {} if target_events is None else {"events": {"mode": "allow", "allow": target_events}}
    _task({"enabled": True, "scopes": scopes})
    spec = {"hooks": {"preToolUse": [{"command": "true"}]}}
    lead = declared_hooks("lead", spec, origin="user", session_key="subagent:run")
    target = declared_hooks(_AGENT, spec, origin="user", session_key="subagent:run")
    assert kth.hooks_left_out(target, lead[0]) == (
        kth.RUN if target_events is None else kth.POLICY_REFUSED
    )


def _reload_after_the_pick(monkeypatch: pytest.MonkeyPatch, replacement) -> None:
    """Swap the live store's snapshot for one written by *replacement*, right after
    ``heg_mod.deciding_agents`` picks, as a reload landing between pick and ask would."""
    pick = heg_mod.deciding_agents

    def pick_then_reload(agent: str, spec_origin: str = "") -> "tuple[str, ...]":
        picked = pick(agent, spec_origin)
        _swap_live_snapshot(replacement)
        return picked

    monkeypatch.setattr(heg_mod, "deciding_agents", pick_then_reload)


@pytest.mark.parametrize("check", ["events", "commands"])
def test_a_hook_is_picked_and_judged_by_one_profile_snapshot(monkeypatch, check) -> None:
    _surface({"enabled": False})
    _task(_NARROWING[check])
    hook = _spec_hook()
    gp._store().resolved()
    _reload_after_the_pick(monkeypatch, _task_without_the_row)
    if check == "events":
        assert heg_mod.event_refusal(_CRON_KEY, hook.event, _AGENT, "user")
    else:
        assert heg_mod.hook_refusal(_CRON_KEY, hook, None, _AGENT)


def _swap_live_snapshot(replacement) -> None:
    """Publish *replacement*'s profiles into the live store, as a reload would."""
    live = gp._store()
    replacement()
    fresh = gp.ProfileStore()
    assert fresh.resolved()
    live._snap = fresh.snapshot()
    gp._STORE = live


#: A profile that refuses the hook by name only, and one that refuses its event only.
_NAME_REFUSED = _NARROWING["hooks"]
_EVENT_REFUSED = _NARROWING["events"]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["run", "skills-only", "kas"])
async def test_a_reload_between_the_event_and_name_checks_does_not_let_a_hook_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path, path: str
) -> None:
    _surface({"enabled": True})
    _task(_NAME_REFUSED)
    gp._store().resolved()
    check_event = heg_mod.event_refusal

    def event_then_reload(*args, **kwargs):
        refusal = check_event(*args, **kwargs)
        _swap_live_snapshot(lambda: _task(_EVENT_REFUSED))
        return refusal

    monkeypatch.setattr(heg_mod, "event_refusal", event_then_reload)
    assert not await _ran(path, monkeypatch, tmp_path)


def test_a_store_unloaded_at_a_decisions_first_check_stays_unloaded_for_it(monkeypatch) -> None:
    denied = hooks_mod._script_hooks_capability_denied
    _surface({"enabled": True})
    _task({"enabled": True})
    assert denied(_CRON_KEY, _AGENT, "user") is None
    loaded = gp.ProfileStore.resolved
    unloaded_once = [True]

    def resolved(self) -> bool:
        if unloaded_once:
            return not unloaded_once.pop()
        return loaded(self)

    monkeypatch.setattr(gp.ProfileStore, "resolved", resolved)
    decision = heg_mod.HookDecision()
    assert decision.ask(denied, _CRON_KEY, _AGENT, "user")
    assert decision.ask(denied, _CRON_KEY, _AGENT, "user")
    assert denied(_CRON_KEY, _AGENT, "user") is None


@pytest.mark.parametrize("name", ["Linked.JSON", "Linked.Md", "linked.json"])
def test_a_spec_linked_in_under_any_case_keeps_its_hooks_from_widening(
    tmp_path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    agents = tmp_path / "agents"
    agents.mkdir()
    monkeypatch.setattr(paths, "kiro_agents_dir", lambda: agents)
    (agents / "Plain.JSON").write_text("{}")
    assert _user_dir_origin(agents) == "user"
    # A stubbed link status, so the test needs no host privilege to make a symlink.
    (agents / name).write_text("{}")
    scandir = os.scandir

    @contextlib.contextmanager
    def linked(path):
        with scandir(path) as entries:
            yield [
                SimpleNamespace(
                    name=e.name, is_symlink=lambda e=e: e.name == name or e.is_symlink()
                )
                for e in entries
            ]

    monkeypatch.setattr(
        spec_hooks.os, "scandir", lambda path: (linked if path == agents else scandir)(path)
    )
    _task({"enabled": True})
    assert heg_mod.deciding_agents(_AGENT, "user") == (_AGENT,)
    origin = _user_dir_origin(agents)
    assert origin == "project"
    assert heg_mod.deciding_agents(_AGENT, origin) == ("", _AGENT)


def _unsealed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("kiro_crew.hook_event_governance.user_specs_sealed", lambda: False)


async def _ran(path: str, monkeypatch, tmp_path=None, hook: "ScriptHook | None" = None) -> bool:
    hook = hook or _spec_hook()
    if path == "run":
        return await _runs(hook)
    if path == "skills-only":
        return await _skills_load(tmp_path, hook.spec_origin)
    if path == "kas":
        return await _kas_executes(monkeypatch, hook)
    return bool(kth._policy_permitted(hook, "subagent:run"))


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["run", "skills-only", "kas", "projection"])
async def test_a_user_spec_an_agent_could_write_cannot_widen_its_hooks(
    tmp_path, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    _surface({"enabled": False}, surface="subagent" if path == "projection" else "cron")
    _task({"enabled": True})
    assert heg_mod.deciding_agents(_AGENT, "user") == (_AGENT,)
    _unsealed(monkeypatch)
    assert heg_mod.deciding_agents(_AGENT, "user") == ("", _AGENT)
    assert not await _ran(path, monkeypatch, tmp_path)


@pytest.mark.asyncio
async def test_an_unsealed_host_still_lets_both_profiles_run_a_user_spec_hook(monkeypatch) -> None:
    _surface({"enabled": True})
    _task({"enabled": True})
    assert await _runs(_spec_hook(origin="project"))
    _unsealed(monkeypatch)
    assert await _runs(_spec_hook())
    _task({"enabled": False})
    assert not await _runs(_spec_hook())


@pytest.mark.parametrize(
    ("windows", "mode", "backend", "sealed"),
    [
        (False, "standard", "namespace", True),
        (False, "strict", "sandbox-exec", True),
        (True, "standard", "namespace", False),
        (False, "off", "namespace", False),
        (False, "standard", "none", False),
    ],
)
def test_only_kiro_crews_own_sandbox_seals_user_specs(
    monkeypatch: pytest.MonkeyPatch, windows: bool, mode: str, backend: str, sealed: bool
) -> None:
    _agents(monkeypatch)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
    monkeypatch.setattr(heg_mod, "_configured_sandbox", lambda: mode)
    monkeypatch.setattr(sandbox, "effective_sandbox_mode", lambda m: m)
    monkeypatch.setattr(sandbox, "detect_backend", lambda m: "none" if m == "off" else backend)
    assert _real_user_specs_sealed() is sealed


def _agents(monkeypatch: pytest.MonkeyPatch) -> Path:
    agents = sandbox_wrap_mod._seal_record().parent / "agents"
    agents.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(paths, "kiro_agents_dir", lambda: agents)
    return agents


def _sealed_host(monkeypatch: pytest.MonkeyPatch) -> None:
    _agents(monkeypatch)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(heg_mod, "_configured_sandbox", lambda: "standard")
    monkeypatch.setattr(sandbox, "effective_sandbox_mode", lambda m: m)
    monkeypatch.setattr(sandbox, "detect_backend", lambda m: "namespace")
    assert _real_user_specs_sealed() is True


@pytest.mark.parametrize("host", ["auto", "auto-off", "unread", "other-event"])
def test_a_host_hook_copied_into_a_spec_only_narrows(monkeypatch, tmp_path, host) -> None:
    from kiro_crew import agent as agent_mod
    from kiro_crew.agent_materialization import kiro_hooks

    _sealed_host(monkeypatch)
    (script := tmp_path / "guard.sh").write_text("#!/bin/sh\n")
    script.chmod(0o755)
    monkeypatch.setattr(kiro_hooks, "resolve_kiro_hooks_dir", lambda *_a, **_k: tmp_path)
    cfg: dict = {"agent": {"kiro_hooks_autoimport": host == "auto" or host == "unread"}}
    if host == "other-event":
        cmd = kiro_hooks._spec_hook_command(str(script.resolve()))
        cfg["agent"]["kiro_hooks"] = {"postToolUse": [{"command": cmd}]}
    monkeypatch.setattr(agent_mod, "_load_crew_config", lambda _p: cfg)
    if host == "unread":
        monkeypatch.setattr(agent_mod, "host_hook_keys", lambda: {}["x"])
    pre = [{"command": kiro_hooks._spec_hook_command(str(script.resolve()))}, {"command": "x"}]
    spec = {"name": _AGENT, "hooks": {"preToolUse": pre}}
    (paths.kiro_agents_dir() / f"{_AGENT}.json").write_text(json.dumps(spec))
    _task({"enabled": True})
    hooks = crew_fired_spec_hooks(_AGENT)[0]
    assert {heg_mod.hook_agent(h) for h in hooks} == {_AGENT}
    asked = [heg_mod.deciding_agents(_AGENT, _real_hook_origin(h)) for h in hooks]
    own = ("", _AGENT) if host == "unread" else (_AGENT,)
    host_only = host in ("auto", "unread")
    assert asked == [("", _AGENT) if host_only else (_AGENT,), own]


def test_a_target_guard_a_hook_file_folds_into_is_judged_with_that_copy(monkeypatch) -> None:
    from kiro_crew.agent_sdk import spec_hooks

    _surface(_NARROWING["hooks"], surface="subagent")
    _task({"enabled": True})
    spec = {"hooks": {"preToolUse": [{"command": "true"}]}}
    own = declared_hooks(_AGENT, spec, origin="user", session_key="subagent:run")[0]
    assert [r["policy_permitted"] for r in own] == [True]
    copy = ScriptHook("f", "file", HOOK_EVENT_PRE_TOOL_USE, command="true", spec_origin="user_file")
    monkeypatch.setattr(spec_hooks, "user_hook_files", lambda: [copy])
    own = declared_hooks(_AGENT, spec, origin="user", session_key="subagent:run")[0]
    assert [r["policy_permitted"] for r in own] == [False]


def _host_keys(monkeypatch, hooks_dir: Path, agent_cfg: dict) -> frozenset:
    import threading

    from kiro_crew import agent as agent_mod
    from kiro_crew.agent_materialization import kiro_hooks

    monkeypatch.setattr(kiro_hooks, "resolve_kiro_hooks_dir", lambda *_a, **_k: hooks_dir)
    monkeypatch.setattr(agent_mod, "_load_crew_config", lambda _p: {"agent": agent_cfg})
    found: list = []
    reader = threading.Thread(target=lambda: found.append(agent_mod.host_hook_keys()), daemon=True)
    reader.start()
    reader.join(10)
    assert found, "the host hook scan stalled"
    return found[0]


@pytest.mark.parametrize("entry", ["fifo", pytest.param("outside-link", marks=requires_symlinks)])
def test_the_host_hook_scan_opens_only_what_the_importer_imports(monkeypatch, tmp_path, entry):
    (hooks := tmp_path / "hooks").mkdir()
    if entry == "fifo":
        if not hasattr(os, "mkfifo"):
            pytest.skip("no named pipes here")
        os.mkfifo(hooks / "guard.sh")
    else:
        (outside := tmp_path / "outside.sh").write_text("#!/bin/sh\n# event: stop\n")
        outside.chmod(0o755)
        (hooks / "guard.sh").symlink_to(outside)
    assert _host_keys(monkeypatch, hooks, {"kiro_hooks_autoimport": True}) == frozenset()


@pytest.mark.parametrize("shape", ["camel-trigger", "stop-matcher"])
def test_a_host_hook_is_found_as_the_spec_spells_it(monkeypatch, tmp_path, shape) -> None:
    from kiro_crew.agent_materialization import kiro_hooks
    from kiro_crew.agent_sdk.spec_hooks import mark_host_imports

    (script := tmp_path / "guard.sh").write_text("#!/bin/sh\n")
    script.chmod(0o755)
    path = str(script.resolve())
    if shape == "camel-trigger":
        action = {"type": "command", "command": path}
        cfg = {"kiro_hooks": [{"name": "g", "trigger": "preToolUse", "action": action}]}
    else:
        cfg = {"kiro_hooks": {"stop": [{"command": path, "matcher": "Bash"}]}}
    keys = _host_keys(monkeypatch, tmp_path / "none", {"kiro_hooks_autoimport": False, **cfg})
    event = "preToolUse" if shape == "camel-trigger" else "stop"
    monkeypatch.setattr("kiro_crew.agent.host_hook_keys", lambda: keys)
    spec = {"hooks": {event: [{"command": kiro_hooks._spec_hook_command(path)}]}}
    assert [
        h.host_import for h in mark_host_imports(_convert(_AGENT, spec)[0], frozenset(), None)
    ] == [True]


def test_no_spec_hooks_scan_no_host_hooks(monkeypatch) -> None:
    from kiro_crew.agent_sdk.spec_hooks import mark_host_imports

    scans: list = []
    monkeypatch.setattr("kiro_crew.agent.host_hook_keys", lambda: scans.append(1) or frozenset())
    assert mark_host_imports([], frozenset(), None) == [] and scans == []


_HOST_CASES = ["owner-added", "recorded", "other-spec", "record-before-seal", "seeded"]
_NO_BUNDLED = ["hand-written", "unknown", "recorded-before-restart"]


@pytest.mark.parametrize("stem", [_AGENT, "custom"])
@pytest.mark.parametrize("case", [*_HOST_CASES, *_NO_BUNDLED])
def test_only_a_hook_the_merge_copied_into_this_spec_stays_a_host_hook(monkeypatch, case, stem):
    from kiro_crew import host_import_ledger as ledger
    from kiro_crew.agent_materialization import kiro_hooks
    from kiro_crew.shell_audit_record import _bundled_audit_entries

    _sealed_host(monkeypatch)
    monkeypatch.setattr(sandbox_wrap_mod, "sealed_since", lambda: 0.0)
    monkeypatch.setattr("kiro_crew.agent.host_hook_keys", lambda: frozenset())
    hooks: dict = {}
    for key, index, entry in _bundled_audit_entries() if case not in _NO_BUNDLED else ():
        slot = hooks.setdefault(key, [])
        slot += [{"command": "true"}] * (index - len(slot)) + [entry]
    spec_file = paths.kiro_agents_dir() / f"{stem}.json"  # its row is the file's, not the name's
    built = {"name": _AGENT, "hooks": json.loads(json.dumps(hooks))}
    hooks.setdefault("preToolUse", []).append({"command": "/hooks/guard.sh"})
    spec = {"name": _AGENT, "hooks": hooks}
    copied = frozenset({("preToolUse", "/hooks/guard.sh", "")})
    if case == "seeded":  # a spec Crew wrote before the ledger existed
        spec_file.write_text(json.dumps(spec))
        ledger.record_host_imports("other", frozenset())
    elif case == "unknown":  # its history outgrew the bound, and it lost the bundled hooks
        ledger._update_row(f"{stem}.json", lambda _row: None)
    elif case not in ("hand-written", "recorded-before-restart"):  # Crew writes it: none
        kiro_hooks._apply_user_kiro_hooks(built, {"agent": {"kiro_hooks_autoimport": False}})
        with ledger.spec_imports(spec_file, built):
            _land(spec_file, built)
    if case in ("recorded", "other-spec", "recorded-before-restart"):
        ledger.record_host_imports("other" if case == "other-spec" else f"{stem}.json", copied)
    if case == "record-before-seal":
        monkeypatch.setattr(sandbox_wrap_mod, "sealed_since", lambda: 4e9)
    spec_file.write_text(json.dumps(spec))
    if case == "recorded-before-restart":  # the row written before the seal, the spec after
        _row_at(f"{stem}.json", 999.0)
        _stamped(monkeypatch, {spec_file.name: 1001.0})
        monkeypatch.setattr(sandbox_wrap_mod, "sealed_since", lambda: 1000.0)
        assert _real_user_specs_sealed() is True
    _task({"enabled": True})
    fired = [h for h in crew_fired_spec_hooks(_AGENT)[0] if h.command == "/hooks/guard.sh"]
    host = case in (
        "recorded",
        "record-before-seal",
        "seeded",
        "unknown",
        "recorded-before-restart",
    )
    asked = [heg_mod.deciding_agents(_AGENT, _real_hook_origin(h)) for h in fired]
    assert asked == [("", _AGENT) if host else (_AGENT,)]
    own = declared_hooks(
        _AGENT, spec, origin="user", session_key="subagent:run", spec_file=spec_file
    )[0]
    assert [r["host_import"] for r in own if r["command"] == "/hooks/guard.sh"] == [host]
    own = kth.session_hooks(_AGENT, "subagent:run")[0]
    assert [r["host_import"] for r in own if r["command"] == "/hooks/guard.sh"] == [host]


def test_the_seed_reads_each_spec_as_the_spec_reader_does(monkeypatch) -> None:
    from kiro_crew import host_import_ledger as ledger
    from kiro_crew.shell_audit_record import _bundled_audit_entries

    agents = _agents(monkeypatch)
    hooks: dict = {}
    for key, index, entry in _bundled_audit_entries():
        slot = hooks.setdefault(key, [])
        slot += [{"command": "true"}] * (index - len(slot)) + [entry]
    body = json.dumps({"name": "bom", "hooks": hooks})
    (agents / "bom.json").write_bytes(b"\xef\xbb\xbf" + body.encode())
    (agents / "broken.json").write_text("{")
    (outside := agents.parent / "linked.json").write_text(body)
    os.link(outside, agents / "linked.json")
    ledger.record_host_imports("new", frozenset())
    rows = ledger._read_ledger(ledger._ledger_path()) or {}
    assert sorted(rows) == ["bom.json", "broken.json", "linked.json", "new"] and rows["bom.json"]
    assert rows["broken.json"] is None and rows["linked.json"] is None  # the reader refuses both
    ledger.record_host_imports("bom.json", frozenset())  # a later write cannot drop a copy
    assert ledger._read_ledger(ledger._ledger_path())["bom.json"] == rows["bom.json"]


def test_a_row_that_would_pass_the_read_bound_stays_unknown_and_the_rest_stay(
    monkeypatch, caplog
) -> None:
    from kiro_crew import host_import_ledger as ledger

    _agents(monkeypatch)
    monkeypatch.setattr(ledger, "_HOST_IMPORTS_MAX_BYTES", 400)
    ledger.record_host_imports("a-small", frozenset({("stop", "a", "")}))
    big = frozenset(("stop", f"/hooks/{n:040}.sh", "") for n in range(9))
    ledger.record_host_imports("z-big", big)
    ledger.record_host_imports("z-big", frozenset())  # a later write cannot revive it
    rows = ledger._read_ledger(ledger._ledger_path())
    small = ledger.key_digests(frozenset({("stop", "a", "")}))
    assert rows == {"a-small": (small, None), "z-big": None}
    assert "host-hook record for z-big is over its bound" in caplog.text


@pytest.mark.parametrize("lands", [True, False])
def test_crew_records_what_the_merge_copied_once_the_spec_lands(monkeypatch, tmp_path, lands):
    from kiro_crew import host_import_ledger as ledger
    from kiro_crew.agent_materialization import kiro_hooks

    agents = _agents(monkeypatch)
    monkeypatch.setattr(sandbox_wrap_mod, "sealed_since", lambda: 0.0)
    (script := tmp_path / "guard.sh").write_text("#!/bin/sh\nTOKEN=s3cret\n")
    script.chmod(0o755)
    monkeypatch.setattr(kiro_hooks, "resolve_kiro_hooks_dir", lambda *_a, **_k: tmp_path)
    gone = frozenset({("stop", "/old/gone.sh --token=s3cret", "")})
    ledger.record_host_imports(f"{_AGENT}.json", gone)
    config: dict = {"hooks": {}}
    kiro_hooks._apply_user_kiro_hooks(config, {"agent": {"kiro_hooks_autoimport": True}})
    [entry] = config["hooks"]["preToolUse"]
    kiro_hooks.host_hook_keys()
    copied = ledger.key_digests(kiro_hooks._hook_keys({"preToolUse": [entry]}))
    spec_file = agents / f"{_AGENT}.json"

    def replace(*a, **k):
        pending = ledger.recorded_host_imports(f"{_AGENT}.json", config["hooks"])
        assert copied <= pending
        assert ledger.recorded_host_imports(f"{_AGENT}.json", {}) is ledger.UNKNOWN_IMPORTS
        if not lands:
            raise OSError("disk full")
        return _real_replace(*a, **k)

    monkeypatch.setattr(spec_files_mod, "replace_with_retry", replace)
    with contextlib.suppress(OSError), ledger.spec_imports(spec_file, config):
        _land(spec_file, config)
    recorded = ledger.recorded_host_imports(f"{_AGENT}.json", config["hooks"])
    assert recorded == (copied if lands else ledger.key_digests(gone))
    assert "s3cret" not in ledger._ledger_path().read_text()


class _Stamped:
    def __init__(self, real: os.stat_result, ctime: float) -> None:
        self._real, self.st_ctime = real, ctime

    def __getattr__(self, name: str) -> object:
        return getattr(self._real, name)


def _stamped(monkeypatch: pytest.MonkeyPatch, ctimes: "dict[str, float]") -> None:
    """Each file named in *ctimes* reads that ``st_ctime`` from ``Path.lstat``."""
    real = Path.lstat

    def lstat(self: Path) -> object:
        st = real(self)
        return _Stamped(st, ctimes[self.name]) if self.name in ctimes else st

    monkeypatch.setattr(Path, "lstat", lstat)


def _row_at(name: str, at: float) -> None:
    """Spec *name*'s ledger row, rewritten as written at *at*."""
    from kiro_crew import host_import_ledger as ledger

    path = ledger._ledger_path()
    doc = json.loads(path.read_text())
    doc[name]["at"] = at
    path.write_text(json.dumps(doc))


def _merged(copied: frozenset) -> None:
    from kiro_crew import agent as agent_mod

    agent_mod.host_imports_merged.set(copied)


def _land(path: Path, config: dict) -> None:
    from kiro_crew import agent as agent_mod

    agent_mod._atomic_json_write(path, config)


_real_replace = spec_files_mod.replace_with_retry


def _replace_fails(*_a, **_k):
    raise OSError("refused")


@pytest.mark.parametrize("fails", ["staging", "settling"])
def test_a_failed_record_write_keeps_every_other_specs_history(monkeypatch, fails) -> None:
    from kiro_crew import atomic_write as aw_mod
    from kiro_crew import host_import_ledger as ledger

    agents = _agents(monkeypatch)
    monkeypatch.setattr(sandbox_wrap_mod, "sealed_since", lambda: 0.0)
    kept = frozenset({("stop", "/hooks/kept.sh", "")})
    ledger.record_host_imports("other", kept)
    entry = {"command": "/hooks/guard.sh"}
    config = {"hooks": {"preToolUse": [entry]}}
    _merged(frozenset({("preToolUse", "/hooks/guard.sh", "")}))
    real, calls = aw_mod.atomic_write, []

    def flaky(path, *a, **k):
        calls.append(path)
        if len(calls) == (1 if fails == "staging" else 2):
            raise OSError("disk full")
        return real(path, *a, **k)

    monkeypatch.setattr(aw_mod, "atomic_write", flaky)
    spec_file = agents / "custom.json"
    with contextlib.suppress(OSError), ledger.spec_imports(spec_file, config):
        _land(spec_file, config)
    assert spec_file.exists() == (fails != "staging")  # an unstaged write never runs
    assert ledger.recorded_host_imports("other") == ledger.key_digests(kept)
    pending = ledger.recorded_host_imports("custom.json", config["hooks"])
    if fails == "staging":
        assert pending is None
    else:  # the landed revision keeps its pending imports
        assert ledger.key_digests(frozenset({("preToolUse", "/hooks/guard.sh", "")})) <= pending


@requires_symlinks
def test_a_linked_agents_tree_still_takes_spec_updates_and_widens_nothing(monkeypatch) -> None:
    from kiro_crew import host_import_ledger as ledger

    _sealed_host(monkeypatch)
    real = paths.kiro_agents_dir()
    linked = real.with_name("agents-linked")
    linked.symlink_to(real, target_is_directory=True)
    monkeypatch.setattr(paths, "kiro_agents_dir", lambda: linked)
    monkeypatch.setattr(sandbox_wrap_mod, "sealed_since", lambda: 0.0)
    _merged(frozenset())
    config = {"name": _AGENT, "hooks": {"preToolUse": [{"command": "x"}]}}
    spec_file = linked / f"{_AGENT}.json"
    with ledger.spec_imports(spec_file, config):
        _land(spec_file, config)
    assert json.loads(spec_file.read_text()) == config
    assert not os.path.lexists(real / ".kirocrew-host-hooks")
    assert _real_user_specs_sealed() is False


def test_a_target_with_no_pre_tool_hook_reads_no_hook_file(monkeypatch) -> None:
    from kiro_crew.agent_sdk import spec_hooks

    read: list = []
    monkeypatch.setattr(spec_hooks, "fold_hook_files", lambda *a, **_k: read.append(a) or a[0])
    spec = {"hooks": {"postToolUse": [{"command": "true"}]}}
    own = declared_hooks(_AGENT, spec, origin="user", session_key="subagent:run")
    assert own[:2] == ([], ("postToolUse",))
    assert declared_hooks(_AGENT, {}, origin="user", session_key="subagent:run") == ([], (), True)
    assert read == []


def test_a_failed_rewrite_keeps_the_record_of_the_spec_left_on_disk(monkeypatch) -> None:
    from kiro_crew import atomic_write as aw_mod
    from kiro_crew import host_import_ledger as ledger

    agents = _agents(monkeypatch)
    monkeypatch.setattr(sandbox_wrap_mod, "sealed_since", lambda: 0.0)
    guard = ("preToolUse", "/hooks/guard.sh", "")
    first = {"hooks": {"preToolUse": [{"command": "/hooks/guard.sh"}]}}
    spec_file = agents / "custom.json"
    real, calls = aw_mod.atomic_write, []

    def settle_fails(path, *a, **k):
        calls.append(path)
        if len(calls) == 2:
            raise OSError("busy")
        return real(path, *a, **k)

    monkeypatch.setattr(aw_mod, "atomic_write", settle_fails)
    _merged(frozenset({guard}))
    with ledger.spec_imports(spec_file, first):
        _land(spec_file, first)
    second = {"hooks": {"preToolUse": [{"command": "/hooks/guard.sh"}, {"command": "lint"}]}}
    _merged(frozenset())
    monkeypatch.setattr(spec_files_mod, "replace_with_retry", _replace_fails)
    with pytest.raises(OSError), ledger.spec_imports(spec_file, second):
        _land(spec_file, second)
    assert json.loads(spec_file.read_text()) == first
    assert ledger.key_digests(frozenset({guard})) <= ledger.recorded_host_imports(
        "custom.json", first["hooks"]
    )


@pytest.mark.parametrize("lands", [True, False])
def test_a_writer_clears_only_the_pending_row_it_staged(monkeypatch, lands) -> None:
    from kiro_crew import host_import_ledger as ledger

    agents = _agents(monkeypatch)
    monkeypatch.setattr(sandbox_wrap_mod, "sealed_since", lambda: 0.0)
    config = {"hooks": {"preToolUse": [{"command": "/hooks/guard.sh"}]}}
    other = ("a" * 64, frozenset({"d" * 64}))
    _merged(frozenset())

    def replace(*a, **k):
        ledger._update_row("custom.json", lambda row: (row[0], other) if row else row)
        if not lands:
            raise OSError("refused")
        return _real_replace(*a, **k)

    monkeypatch.setattr(spec_files_mod, "replace_with_retry", replace)
    spec_file = agents / "custom.json"
    with contextlib.suppress(OSError), ledger.spec_imports(spec_file, config):
        _land(spec_file, config)
    assert (ledger._read_ledger(ledger._ledger_path()) or {})["custom.json"] == (frozenset(), other)


def test_one_writer_at_a_time_stages_replaces_and_settles_a_spec(monkeypatch) -> None:
    import threading

    from kiro_crew import host_import_ledger as ledger
    from kiro_crew import platform_lock_compat as locks

    agents = _agents(monkeypatch)
    spec_file = agents / "custom.json"
    config: dict = {"hooks": {}}
    inside, release, contended = (threading.Event() for _ in range(3))
    order: list = []
    real_lock = ledger._writer_lock
    seconds: list = []

    @contextlib.contextmanager
    def probing():
        if threading.current_thread() in seconds:
            path = ledger._ledger_path()
            fd = os.open(path.with_name(path.name + ".writer.lock"), os.O_RDWR)
            try:
                with locks.file_lock(fd, exclusive=True, wait=False):
                    pass
            except BlockingIOError:
                contended.set()
            finally:
                os.close(fd)
        with real_lock():
            yield

    def replace(*a, **k):
        order.append(threading.current_thread().name)
        if threading.current_thread().name == "first":
            inside.set()
            assert release.wait(10)
        return _real_replace(*a, **k)

    monkeypatch.setattr(ledger, "_writer_lock", probing)
    monkeypatch.setattr(spec_files_mod, "replace_with_retry", replace)

    def writer() -> None:
        _merged(frozenset())
        mine = {**config, "name": threading.current_thread().name}
        with ledger.spec_imports(spec_file, mine):
            _land(spec_file, mine)

    first = threading.Thread(target=writer, name="first")
    first.start()
    assert inside.wait(10)
    second = threading.Thread(target=writer, name="second")
    seconds.append(second)
    second.start()
    assert contended.wait(10)  # the second writer met the first's lock
    assert order == ["first"]
    release.set()
    first.join(10)
    second.join(10)
    assert order == ["first", "second"]


def test_a_refused_spec_write_leaves_the_record_as_it_was(monkeypatch) -> None:
    from kiro_crew import host_import_ledger as ledger

    agents = _agents(monkeypatch)
    ledger.record_host_imports("other", frozenset({("stop", "/hooks/kept.sh", "")}))
    before = ledger._ledger_path().read_bytes()
    monkeypatch.setattr(spec_files_mod, "_declined_foreign_spec_write", lambda _p: True)
    config = {"hooks": {"preToolUse": [{"command": "/hooks/guard.sh"}]}}
    _merged(frozenset({("preToolUse", "/hooks/guard.sh", "")}))
    spec_file = agents / "custom.json"
    with pytest.raises(OSError), ledger.spec_imports(spec_file, config):
        _land(spec_file, config)
    assert ledger._ledger_path().read_bytes() == before


def test_a_failure_after_the_spec_lands_keeps_its_record(monkeypatch) -> None:
    from kiro_crew import host_import_ledger as ledger

    agents = _agents(monkeypatch)
    monkeypatch.setattr(sandbox_wrap_mod, "sealed_since", lambda: 0.0)
    guard = ("preToolUse", "/hooks/guard.sh", "")
    config = {"hooks": {"preToolUse": [{"command": "/hooks/guard.sh"}]}}
    _merged(frozenset({guard}))
    spec_file = agents / "custom.json"
    with pytest.raises(OSError), ledger.spec_imports(spec_file, config):
        _land(spec_file, config)
        raise OSError("the alias record could not be committed")
    assert ledger.recorded_host_imports("custom.json", config["hooks"]) == ledger.key_digests(
        frozenset({guard})
    )


def test_a_ledger_that_cannot_be_read_now_is_never_replaced(monkeypatch) -> None:
    from kiro_crew import host_import_ledger as ledger

    _agents(monkeypatch)
    monkeypatch.setattr(sandbox_wrap_mod, "sealed_since", lambda: 0.0)
    ledger.record_host_imports("other", frozenset({("stop", "/hooks/kept.sh", "")}))
    before = ledger._ledger_path().read_bytes()

    def unreadable(_path):
        raise PermissionError("busy")

    monkeypatch.setattr(ledger, "_load_ledger", unreadable)
    with pytest.raises(OSError):
        ledger.record_host_imports("new", frozenset())
    assert ledger._ledger_path().read_bytes() == before
    assert ledger.recorded_host_imports("other") is ledger.UNKNOWN_IMPORTS


def test_a_ledger_holding_no_record_is_kept_aside_and_reseeded(monkeypatch) -> None:
    from kiro_crew import host_import_ledger as ledger

    agents = _agents(monkeypatch)
    ledger._ledger_path().write_text("{")
    ledger.record_host_imports("new", frozenset())
    [aside] = agents.glob(".kirocrew-host-hooks.unreadable-*")
    assert aside.read_text() == "{"
    assert ledger._read_ledger(ledger._ledger_path()) == {"new": (frozenset(), None)}


def test_a_row_written_before_the_seal_reads_unknown_and_no_row_reads_absent(monkeypatch) -> None:
    from kiro_crew import host_import_ledger as ledger

    _agents(monkeypatch)
    monkeypatch.setattr(sandbox_wrap_mod, "sealed_since", lambda: 0.0)
    ledger.record_host_imports("custom.json", frozenset())
    assert ledger.recorded_host_imports("custom.json") == frozenset()
    monkeypatch.setattr(sandbox_wrap_mod, "sealed_since", lambda: 4e9)
    assert ledger.recorded_host_imports("custom.json") is ledger.UNKNOWN_IMPORTS
    assert ledger.recorded_host_imports("other") is None


_GUARD = {"preToolUse": [{"command": "/hooks/guard.sh"}]}
_GUARD_DOCS = [
    {
        "name": "g",
        "trigger": "PreToolUse",
        "action": {"type": "command", "command": "/hooks/guard.sh"},
    }
]
_SPEC_SHAPES = {
    "json-object": ("custom.json", json.dumps({"name": "custom", "hooks": _GUARD})),
    "json-array": ("custom.json", json.dumps({"name": "custom", "hooks": _GUARD_DOCS})),
    "markdown": (
        "custom.md",
        "---\nname: custom\nhooks:\n  preToolUse:\n    - command: /hooks/guard.sh\n---\nhi\n",
    ),
}


def _guard_digests() -> frozenset:
    from kiro_crew import host_import_ledger as ledger
    from kiro_crew.agent_materialization import kiro_hooks

    return ledger.key_digests(kiro_hooks._hook_keys(_GUARD))


@pytest.mark.parametrize("shape", sorted(_SPEC_SHAPES))
def test_a_ledger_rebuilt_after_damage_keeps_every_specs_hooks_host_hooks(monkeypatch, shape):
    from kiro_crew import host_import_ledger as ledger

    agents = _agents(monkeypatch)
    monkeypatch.setattr(sandbox_wrap_mod, "sealed_since", lambda: 0.0)
    name, body = _SPEC_SHAPES[shape]
    (agents / name).write_text(body, encoding="utf-8")
    ledger._ledger_path().write_text("{")
    ledger.record_host_imports("other", frozenset())
    assert ledger.recorded_host_imports(name) == _guard_digests()


def test_a_rebuilt_ledger_keeps_hooks_it_cannot_tell_unknown(monkeypatch) -> None:
    from kiro_crew import host_import_ledger as ledger

    agents = _agents(monkeypatch)
    monkeypatch.setattr(sandbox_wrap_mod, "sealed_since", lambda: 0.0)
    monkeypatch.setattr(ledger, "_spec_hooks_at", lambda _p: "not hooks")
    (agents / "custom.json").write_text("{}")
    ledger._ledger_path().write_text("{")
    ledger.record_host_imports("other", frozenset())
    assert ledger.recorded_host_imports("custom.json") is ledger.UNKNOWN_IMPORTS


def test_an_array_form_spec_keeps_what_the_merge_copied_and_what_is_on_disk(monkeypatch) -> None:
    from kiro_crew import host_import_ledger as ledger

    agents = _agents(monkeypatch)
    monkeypatch.setattr(sandbox_wrap_mod, "sealed_since", lambda: 0.0)
    spec_file = agents / "custom.json"
    config = {"name": "custom", "hooks": _GUARD_DOCS}
    _merged(frozenset({("preToolUse", "/hooks/guard.sh", "")}))
    with ledger.spec_imports(spec_file, config):
        _land(spec_file, config)
    assert ledger._on_disk(spec_file) == _guard_digests()
    assert ledger.key_digests(frozenset({("preToolUse", "/hooks/guard.sh", "")})) <= (
        ledger.recorded_host_imports("custom.json", config["hooks"]) or frozenset()
    )


def test_a_reader_during_or_after_a_failed_rebuild_sees_unknown(monkeypatch) -> None:
    from kiro_crew import atomic_write as aw_mod
    from kiro_crew import host_import_ledger as ledger

    _agents(monkeypatch)
    monkeypatch.setattr(sandbox_wrap_mod, "sealed_since", lambda: 0.0)
    ledger._ledger_path().write_text("{")
    seen: list = []

    def full_disk(*_a, **_k):
        seen.append(ledger.recorded_host_imports("custom.json"))
        raise OSError("disk full")

    monkeypatch.setattr(aw_mod, "atomic_write", full_disk)
    with pytest.raises(OSError):
        ledger.record_host_imports("other", frozenset())
    seen.append(ledger.recorded_host_imports("custom.json"))
    assert seen == [ledger.UNKNOWN_IMPORTS, ledger.UNKNOWN_IMPORTS]


@pytest.mark.parametrize("off", [{"enabled": False}, {"confirm": True}, "past-the-limit"])
def test_a_rebuilt_ledger_keeps_a_hook_the_spec_turned_off_a_host_hook(monkeypatch, off) -> None:
    from kiro_crew import host_import_ledger as ledger

    agents = _agents(monkeypatch)
    monkeypatch.setattr(sandbox_wrap_mod, "sealed_since", lambda: 0.0)
    docs = [{**_GUARD_DOCS[0], **off}] if isinstance(off, dict) else []
    if off == "past-the-limit":  # the 201st document, its trigger in another spelling
        filler = {"trigger": "Stop", "action": {"type": "command", "command": "/hooks/x.sh"}}
        late = {**_GUARD_DOCS[0], "trigger": "preToolUse", "enabled": False}
        docs = [filler] * 200 + [late]
    spec = {"name": "custom", "hooks": docs}
    (agents / "custom.json").write_text(json.dumps(spec))
    ledger._ledger_path().write_text("{")
    ledger.record_host_imports("other", frozenset())
    assert _guard_digests() <= (ledger.recorded_host_imports("custom.json") or frozenset())


def test_an_interrupt_after_the_spec_lands_keeps_what_the_merge_copied(monkeypatch) -> None:
    from kiro_crew import host_import_ledger as ledger
    from kiro_crew.agent_materialization import kiro_hooks

    agents = _agents(monkeypatch)
    monkeypatch.setattr(sandbox_wrap_mod, "sealed_since", lambda: 0.0)
    spec_file, config = agents / "custom.json", {"name": "custom", "hooks": _GUARD}
    _merged(kiro_hooks._hook_keys(_GUARD))

    def lands_then_interrupted(*a, **k):
        _real_replace(*a, **k)
        raise KeyboardInterrupt

    monkeypatch.setattr(spec_files_mod, "replace_with_retry", lands_then_interrupted)
    with pytest.raises(KeyboardInterrupt), ledger.spec_imports(spec_file, config):
        _land(spec_file, config)
    assert _guard_digests() <= (ledger.recorded_host_imports("custom.json") or frozenset())


@pytest.mark.parametrize("at", [500.0, 9e9])  # before the seal, or after the ledger
def test_a_row_only_its_own_write_vouches_for_takes_its_specs_hooks(monkeypatch, at) -> None:
    from kiro_crew import host_import_ledger as ledger

    agents = _agents(monkeypatch)
    monkeypatch.setattr(sandbox_wrap_mod, "sealed_since", lambda: 1000.0)
    (agents / "custom.json").write_text(json.dumps({"name": "custom", "hooks": _GUARD}))
    ledger.record_host_imports("custom.json", frozenset())
    _row_at("custom.json", at)
    assert ledger.recorded_host_imports("custom.json") is ledger.UNKNOWN_IMPORTS
    ledger.record_host_imports("other.json", frozenset())
    assert ledger.recorded_host_imports("custom.json") is ledger.UNKNOWN_IMPORTS
    assert ledger.recorded_host_imports("other.json") == frozenset()
    ledger.record_host_imports("custom.json", frozenset())
    assert ledger.recorded_host_imports("custom.json") == _guard_digests()


def test_a_row_written_just_after_the_seal_began_is_trusted(monkeypatch) -> None:
    from kiro_crew import host_import_ledger as ledger

    _agents(monkeypatch)
    (clock := ManualClock(ledger.time.time())).install(monkeypatch, ledger)
    monkeypatch.setattr(sandbox_wrap_mod, "sealed_since", lambda: clock.time() - 0.001)
    ledger.record_host_imports("custom.json", frozenset())
    assert ledger.recorded_host_imports("custom.json") == frozenset()


def test_a_row_newer_than_the_ledger_it_was_read_from_stays_unknown(monkeypatch) -> None:
    from kiro_crew import host_import_ledger as ledger

    _agents(monkeypatch)
    monkeypatch.setattr(sandbox_wrap_mod, "sealed_since", lambda: 1000.0)
    ledger.record_host_imports("custom.json", frozenset())
    _row_at("custom.json", 6000.0)
    real = ledger._load_ledger
    monkeypatch.setattr(ledger, "_load_ledger", lambda p: (*real(p)[:2], 5000.0, real(p)[3]))
    ledger.record_host_imports("other.json", frozenset())
    monkeypatch.setattr(ledger, "_load_ledger", real)
    assert ledger.recorded_host_imports("custom.json") is ledger.UNKNOWN_IMPORTS


@pytest.mark.parametrize("seen", ["another-file", "a-link", "another-file-once"])
def test_a_ledger_swapped_as_it_is_opened_is_not_read(monkeypatch, seen) -> None:
    import stat

    from kiro_crew import host_import_ledger as ledger

    _agents(monkeypatch)
    monkeypatch.setattr(sandbox_wrap_mod, "sealed_since", lambda: 0.0)
    ledger.record_host_imports("custom.json", frozenset())
    path, real = ledger._ledger_path(), os.lstat
    other = real(path.parent)
    if seen == "a-link":  # the entry lstat found is a link to the file opened
        fields = list(real(path))
        other = os.stat_result([stat.S_IFLNK | 0o777, *fields[1:]])
    swaps = [other] * (ledger._OPEN_ATTEMPTS if seen == "another-file" else 1)
    monkeypatch.setattr(
        os, "lstat", lambda p, *a, **k: swaps.pop() if Path(p) == path and swaps else real(p)
    )
    read = ledger.recorded_host_imports("custom.json")
    assert read == frozenset() if seen.endswith("-once") else read is ledger.UNKNOWN_IMPORTS
    assert not swaps


@pytest.mark.parametrize(
    "row",
    [
        {"keys": "a" * 64, "pending": None},
        {"keys": ["not a digest"], "pending": None},
        {"keys": [], "pending": ["<revision>", "c" * 64]},
        {"keys": [], "pending": None, "at": "now"},
        {"keys": [], "pending": None, "at": 10**400},
    ],
)
def test_a_row_of_another_shape_reads_unknown(monkeypatch, row) -> None:
    from kiro_crew import host_import_ledger as ledger

    _agents(monkeypatch)
    monkeypatch.setattr(sandbox_wrap_mod, "sealed_since", lambda: 0.0)
    if row["pending"]:  # pending for the revision read, so only its shape refuses it
        row = {**row, "pending": [ledger.hooks_digest(None), row["pending"][1]]}
    ledger._ledger_path().write_text(json.dumps({"custom.json": {"at": 1.0, **row}}))
    assert ledger.recorded_host_imports("custom.json") is ledger.UNKNOWN_IMPORTS
    ledger.record_host_imports("other", frozenset())  # it is rebuilt, not raised past
    assert ledger.recorded_host_imports("other") == frozenset()


@pytest.mark.skipif(sys.platform == "win32", reason="a symlink needs a privilege on Windows")
def test_without_a_no_follow_flag_a_linked_ledger_is_neither_read_nor_copied(monkeypatch) -> None:
    from kiro_crew import host_import_ledger as ledger

    agents = _agents(monkeypatch)
    monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)
    (target := agents.parent / "elsewhere").write_text("{ not the ledger")
    ledger._ledger_path().symlink_to(target)
    assert ledger.recorded_host_imports("custom.json") is ledger.UNKNOWN_IMPORTS
    ledger.record_host_imports("other", frozenset())
    (aside,) = agents.glob(f"{ledger._HOST_IMPORTS_LEDGER}.unreadable-*")
    assert aside.read_bytes() == b"" and target.read_text() == "{ not the ledger"


_NO_LAUNCHER = pytest.mark.skipif(sys.platform == "win32", reason="no launcher, never sealed")


@pytest.mark.parametrize(
    "launch",
    [
        "cancelled",
        "cancelled-in-backoff",
        pytest.param("cancelled-after-a-failed-spawn", marks=_NO_LAUNCHER),
        pytest.param("started", marks=_NO_LAUNCHER),
        pytest.param("started-with-no-marker-written", marks=_NO_LAUNCHER),
        pytest.param("cancelled-at-spawn-with-no-marker-written", marks=_NO_LAUNCHER),
    ],
)
def test_only_a_cron_command_that_starts_unseals_the_host(monkeypatch, caplog, launch) -> None:
    import subprocess

    from kiro_crew import cron_script, cron_script_procs, sandbox_rlimit

    _agents(monkeypatch)
    monkeypatch.setattr(sandbox_wrap_mod, "_unsealed_spawn", False)

    def unsealed(argv, **_k):
        sandbox_wrap_mod._note_unsealed_spawn()
        return list(argv), None

    def interpreter_gone(*_a, **_k):
        raise FileNotFoundError(2, "the interpreter is being rebuilt")

    asked: list = []
    monkeypatch.setattr(cron_script, "_resolve_command_shell", lambda: "/bin/sh")
    monkeypatch.setattr(cron_script, "wrap_argv", unsealed)
    monkeypatch.setattr(cron_script, "cgroup_scope_argv", lambda argv: argv)
    ManualClock().install(monkeypatch, sandbox_rlimit)
    monkeypatch.setattr(sandbox_rlimit, "_retry_interpreter_enoent", lambda *_a: True)
    started = launch.startswith("started") or launch.startswith("cancelled-at-spawn")
    if started and sandbox_rlimit.spawn_shim_argv():  # the launcher writes it, never this process
        monkeypatch.setattr(sandbox_wrap_mod, "_record_unsealed_spawn", _replace_fails)

    def child_that_wrote_no_marker(argv, *, unsealed, **_k):
        unsealed.started()
        if launch.startswith("cancelled-at-spawn"):  # the cancel races the spawn
            cron_script_procs.kill_running_process(launch)
        done = lambda **_k: ("ran\n", "")  # noqa: E731
        return SimpleNamespace(pid=os.getpid(), returncode=0, communicate=done, args=argv)

    if launch.endswith("-with-no-marker-written"):
        monkeypatch.setattr(cron_script, "popen_limited", child_that_wrote_no_marker)
        monkeypatch.setattr(cron_script, "_record_cron_scratch_owner", lambda *_a: True)
    if launch.startswith("cancelled-at-spawn"):
        for name in ("_kill_proc_group", "_drain_after_kill"):
            monkeypatch.setattr(cron_script, name, lambda *_a: None)
    if not started:
        failed = launch == "cancelled-after-a-failed-spawn"
        monkeypatch.setattr(subprocess, "Popen", interpreter_gone if failed else _replace_fails)
    if launch == "cancelled-in-backoff":  # the pre-spawn check fails, the retry stops
        monkeypatch.setattr(sandbox_rlimit, "_fail_as_a_removed_interpreter", interpreter_gone)
    else:
        monkeypatch.setattr(sandbox_rlimit, "_fail_as_a_removed_interpreter", lambda _c: None)
    cancelled = {"cancelled": lambda: True}.get(launch, lambda: len(asked) > 1)
    monkeypatch.setattr(cron_script, "_spawn_cancelled", lambda _j: asked.append(1) or cancelled())
    result = cron_script.run_command_sandboxed(
        "echo ran", timeout=FALLBACK_TIMEOUT_SECS, job_id=launch
    )
    if launch.startswith("cancelled-") and not launch.startswith("cancelled-at-spawn"):
        assert len(asked) > 1
    assert sandbox_wrap_mod._unsealed_spawn is started
    written = launch == "started"
    assert os.path.lexists(sandbox_wrap_mod._seal_record()) is written
    if launch.startswith("started"):  # the job runs and its output is kept, whatever the marker
        assert result["status"] == "ok" and "ran" in result["output"]
    warned = [r for r in caplog.records if "could not write" in r.getMessage()]
    assert bool(warned) is (started and not written)


def test_with_no_launcher_an_unsealed_launch_is_noted_just_before_its_spawn(monkeypatch) -> None:
    import subprocess

    from kiro_crew import sandbox_rlimit

    _agents(monkeypatch)
    monkeypatch.setattr(sandbox_wrap_mod, "_unsealed_spawn", False)
    monkeypatch.setattr(sandbox_rlimit, "spawn_shim_argv", lambda *_a, **_k: ())
    with sandbox_wrap_mod.held_unsealed_note() as launch:
        sandbox_wrap_mod._note_unsealed_spawn()
    marker = sandbox_wrap_mod._seal_record()
    seen: list = []
    monkeypatch.setattr(
        subprocess, "Popen", lambda cmd, **_k: seen.append(os.path.lexists(marker)) or MagicMock()
    )
    sandbox_rlimit.popen_limited(["true"], unsealed=launch)
    assert seen == [sys.platform != "win32"] and sandbox_wrap_mod._unsealed_spawn


def test_a_ledger_that_cannot_be_looked_at_or_a_folder_unresolved_is_unknown(monkeypatch) -> None:
    from kiro_crew import host_import_ledger as ledger
    from kiro_crew.agent_sdk.spec_hooks import mark_host_imports

    agents = _agents(monkeypatch)
    monkeypatch.setattr(sandbox_wrap_mod, "sealed_since", lambda: 0.0)
    ledger.record_host_imports("custom.json", frozenset())
    real = os.lstat
    denied = ledger._ledger_path()

    def lstat(path, *a, **k) -> object:
        if Path(path) == denied:
            raise PermissionError("denied")
        return real(path, *a, **k)

    monkeypatch.setattr(os, "lstat", lstat)
    assert ledger.recorded_host_imports("custom.json") is ledger.UNKNOWN_IMPORTS
    monkeypatch.setattr(os, "lstat", real)
    monkeypatch.setattr("kiro_crew.agent.host_hook_keys", lambda: frozenset())
    resolve = Path.resolve
    monkeypatch.setattr(
        Path, "resolve", lambda p, *a, **k: {}["x"] if p == agents else resolve(p, *a, **k)
    )
    hook = ScriptHook("h", "spec", HOOK_EVENT_PRE_TOOL_USE, command="/hooks/guard.sh")
    (marked,) = mark_host_imports([hook], frozenset(), agents / "custom.json")
    assert marked.host_import


def test_a_spec_the_seed_cannot_read_stays_unknown(monkeypatch) -> None:
    from kiro_crew import host_import_ledger as ledger

    agents = _agents(monkeypatch)
    monkeypatch.setattr(sandbox_wrap_mod, "sealed_since", lambda: 0.0)
    (agents / "custom.json").write_text("{not json")
    ledger.record_host_imports("other", frozenset())
    assert ledger.recorded_host_imports("custom.json") is ledger.UNKNOWN_IMPORTS


def test_a_json_and_a_markdown_spec_of_one_name_each_keep_their_own_row(monkeypatch) -> None:
    from kiro_crew import host_import_ledger as ledger

    agents = _agents(monkeypatch)
    monkeypatch.setattr(sandbox_wrap_mod, "sealed_since", lambda: 0.0)
    (agents / "reviewer.json").write_text(json.dumps({"name": "reviewer", "hooks": _GUARD}))
    (agents / "reviewer.md").write_text("---\nname: reviewer\n---\nhi\n", encoding="utf-8")
    ledger._ledger_path().write_text("{")
    ledger.record_host_imports("other", frozenset())
    assert ledger.recorded_host_imports("reviewer.json") == _guard_digests()
    assert ledger.recorded_host_imports("reviewer.md") == frozenset()


def test_a_row_kept_by_the_stem_alone_reads_unknown(monkeypatch) -> None:
    from kiro_crew import host_import_ledger as ledger

    _agents(monkeypatch)
    monkeypatch.setattr(sandbox_wrap_mod, "sealed_since", lambda: 0.0)
    ledger.record_host_imports("custom", frozenset())
    assert ledger.recorded_host_imports("custom.json") is ledger.UNKNOWN_IMPORTS
    assert ledger.recorded_host_imports("other.json") is None


def test_a_ledger_over_the_read_bound_is_copied_aside_whole(monkeypatch) -> None:
    from kiro_crew import host_import_ledger as ledger

    agents = _agents(monkeypatch)
    monkeypatch.setattr(ledger, "_HOST_IMPORTS_MAX_BYTES", 16)
    damaged = "{" + "x" * 99
    ledger._ledger_path().write_text(damaged)
    ledger.record_host_imports("other", frozenset())
    [aside] = agents.glob(".kirocrew-host-hooks.unreadable-*")
    assert aside.read_text() == damaged


@pytest.mark.parametrize("copy", ["raises", "short"])
def test_a_ledger_that_cannot_be_copied_aside_is_left_as_it_was(monkeypatch, copy) -> None:
    from kiro_crew import host_import_ledger as ledger

    agents = _agents(monkeypatch)
    monkeypatch.setattr(sandbox_wrap_mod, "sealed_since", lambda: 0.0)
    ledger._ledger_path().write_text("{x")

    def failed(source, out):
        if copy == "raises":
            raise OSError("disk full")
        out.write(source.read(1))

    monkeypatch.setattr(ledger.shutil, "copyfileobj", failed)
    with pytest.raises(OSError):
        ledger.record_host_imports("other", frozenset())
    assert ledger._ledger_path().read_text() == "{x"
    assert not list(agents.glob(".kirocrew-host-hooks.unreadable-*"))
    assert ledger.recorded_host_imports("other") is ledger.UNKNOWN_IMPORTS


def test_a_second_ledger_kept_aside_never_replaces_the_first(monkeypatch) -> None:
    from kiro_crew import host_import_ledger as ledger

    agents = _agents(monkeypatch)
    for damaged in ("{first", "{second"):
        ledger._ledger_path().write_text(damaged)
        ledger.record_host_imports("new", frozenset())
    kept = sorted(p.read_text() for p in agents.glob(".kirocrew-host-hooks.unreadable-*"))
    assert kept == ["{first", "{second"]


def test_a_ledger_row_is_the_spec_files_not_the_name_it_declares(monkeypatch) -> None:
    from kiro_crew import host_import_ledger as ledger

    agents = _agents(monkeypatch)
    assert ledger.spec_row(agents / "custom.json") == "custom.json"
    assert ledger.spec_row(agents / "custom.md") == "custom.md"
    assert ledger.spec_row(agents.parent / "elsewhere" / "custom.json") is None
    assert ledger.spec_row(None) is None


def test_a_fifo_at_the_ledger_path_reads_as_no_record(monkeypatch) -> None:
    import threading

    from kiro_crew import host_import_ledger as ledger

    if not hasattr(os, "mkfifo"):
        pytest.skip("no named pipes here")
    os.mkfifo(_agents(monkeypatch) / ".kirocrew-host-hooks")
    monkeypatch.setattr(sandbox_wrap_mod, "sealed_since", lambda: 0.0)
    found: list = []
    reader = threading.Thread(
        target=lambda: found.append(ledger._read_ledger(ledger._ledger_path())), daemon=True
    )
    reader.start()
    reader.join(10)
    assert found == [None]


def test_the_projection_judges_a_folded_copy_on_the_command_the_runner_runs() -> None:
    _surface({"enabled": True}, surface="subagent")
    _task({"enabled": True, "scopes": {"commands": {"mode": "allow", "allow": ["wrapped"]}}})
    copy = _spec_hook(command="raw")
    hook = dataclasses.replace(_spec_hook(command="wrapped"), joined=(copy,))
    assert kth._policy_permitted(hook, "subagent:run") is True


def test_a_folded_file_copys_event_is_judged_in_the_projection_as_the_runner_does(
    monkeypatch,
) -> None:
    from kiro_crew.agent_sdk import spec_hooks

    _surface(_NARROWING["events"], surface="subagent")
    _task({"enabled": True})
    spec = {"hooks": {"preToolUse": [{"command": "true"}]}}
    copy = ScriptHook("f", "file", HOOK_EVENT_PRE_TOOL_USE, command="true", spec_origin="user_file")
    monkeypatch.setattr(spec_hooks, "user_hook_files", lambda: [copy])
    own = declared_hooks(_AGENT, spec, origin="user", session_key="subagent:run")[0]
    assert [r["policy_permitted"] for r in own] == [False]


class _Declared(BaseException):  # passes the stale check's own catch-all
    pass


@pytest.mark.parametrize("project_hooks", [False, True])
def test_a_target_reads_checkout_hook_files_only_where_the_turn_does(monkeypatch, project_hooks):
    import kiro_crew.agent as agent_mod
    from kiro_crew.acp import kas_subagent_targets as targets
    from kiro_crew.acp.harness import kas as kas_harness

    asked: list = []

    def declared(*_a, checkout=None, **_k):
        asked.append(checkout)
        raise _Declared

    monkeypatch.setattr(kas_harness, "session_projects_folder_hooks", lambda _k: project_hooks)
    monkeypatch.setattr(kas_harness, "resolve_projected_spec", lambda *_a, **_k: ({}, None))
    monkeypatch.setattr(agent_mod, "require_fork_governance", lambda *_a: None)
    monkeypatch.setattr(agent_mod, "require_fresh_derived_spec", lambda *_a: None)
    monkeypatch.setattr(targets, "declared_hooks", declared)
    kw = dict(stub_server_names=frozenset(), session_key=_CRON_KEY, withheld_out=None)
    kw |= dict(engine_features=frozenset(), notices=[], settings_dir=None, cover=[])
    kw |= dict(parent_servers=frozenset(), parent_declared={}, session_hooks=())
    with pytest.raises(_Declared):
        targets._project_target("helper", "/work/repo", forward_ssh_auth_sock=False, **kw)
    provider = SimpleNamespace(cwd="/work/repo", kas_registered_agents=[{"id": "lead"}])
    provider.kas_registered_agents.append({"id": "helper"})
    monkeypatch.setattr(kth, "declared_hooks", declared)
    monkeypatch.setattr(kth, "_folder_hooks_projected", lambda *_a: True)
    monkeypatch.setattr("kiro_crew.acp.kas_subagent_rules.refuses_agent", lambda *_a: False)
    monkeypatch.setattr(
        "kiro_crew.acp.harness.kas_spec_projection.resolve_projected_spec",
        lambda *_a, **_k: ({}, None),
    )
    with pytest.raises(_Declared):
        kth._targets_stale(provider, "lead", _CRON_KEY, project_hooks)
    assert asked == ["/work/repo" if project_hooks else None] * 2


def test_one_hook_decision_reads_the_seal_once(monkeypatch: pytest.MonkeyPatch) -> None:
    seals = iter([True, False])
    monkeypatch.setattr(heg_mod, "user_specs_sealed", lambda: next(seals))
    decision = heg_mod.HookDecision()
    assert decision.ask(heg_mod._sealed) is decision.ask(heg_mod._sealed) is True


def test_a_seal_that_cannot_be_read_does_not_widen(monkeypatch: pytest.MonkeyPatch) -> None:
    _sealed_host(monkeypatch)
    monkeypatch.setattr(sandbox, "detect_backend", lambda *_: {}["x"])
    assert _real_user_specs_sealed() is False
    _sealed_host(monkeypatch)
    monkeypatch.setattr(heg_mod, "_configured_sandbox", lambda: {}["x"])
    assert _real_user_specs_sealed() is False


@pytest.mark.parametrize("bad", [("config.json", "{"), ("config.local.json", "{")])
def test_a_setting_a_load_fell_back_on_does_not_seal(monkeypatch, tmp_path, bad) -> None:
    _sealed_host(monkeypatch)
    monkeypatch.setattr(heg_mod, "_configured_sandbox", _real_configured_sandbox)
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    (tmp_path / "config.json").write_text(json.dumps({"agent": {"sandbox": "standard"}}))
    assert _real_user_specs_sealed() is True
    (tmp_path / bad[0]).write_text(bad[1])
    assert _real_user_specs_sealed() is False


def _guarded_spec(monkeypatch: pytest.MonkeyPatch, command: str = "true") -> Path:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    spec = _agents(monkeypatch) / f"{_AGENT}.json"
    spec.write_text(json.dumps({"name": _AGENT, "hooks": {"preToolUse": [{"command": command}]}}))
    return spec


@pytest.mark.skipif(sys.platform == "win32", reason="Windows writes no marker")
def test_only_a_spec_saved_since_this_process_sealed_is_trusted(monkeypatch) -> None:
    _sealed_host(monkeypatch)
    spec, marker = _guarded_spec(monkeypatch), sandbox_wrap_mod._seal_record()
    (hook,), _, _ = crew_fired_spec_hooks(_AGENT)
    ctime = spec.lstat().st_ctime
    monkeypatch.setattr(sandbox_wrap_mod, "_seal_began", ctime)  # saved before it started
    assert (_real_user_specs_sealed(), _real_hook_origin(hook)) == (True, "")
    monkeypatch.setattr(sandbox_wrap_mod, "_seal_began", ctime - 1)
    assert _real_hook_origin(hook) == "user"
    _real_wrap_argv(["true"], mode="off")
    assert (_real_user_specs_sealed(), _real_hook_origin(hook)) == (False, "")
    monkeypatch.setattr(sandbox_wrap_mod, "_unsealed_spawn", False)  # a restart, or
    monkeypatch.setattr(sandbox_wrap_mod, "_seal_began", ctime - 1)  # another process
    assert (_real_user_specs_sealed(), marker.exists()) == (False, True)
    marker.unlink()
    assert _real_user_specs_sealed() is False  # until a restart
    monkeypatch.setattr(sandbox_wrap_mod, "_seal_began", ctime - 1)
    assert (_real_user_specs_sealed(), _real_hook_origin(hook)) == (True, "user")


@pytest.mark.parametrize(
    "name, body",
    [("README.md", b"# notes\n"), ("other.json", b"{}"), ("fenced.md", b"---\nname: a\n---\n")],
)
def test_an_unrelated_file_old_or_new_keeps_a_hook_its_own_spec_supplies(
    monkeypatch, name, body
) -> None:
    _sealed_host(monkeypatch)
    (stale := _agents(monkeypatch) / name).write_bytes(body)  # saved before the seal began
    monkeypatch.setattr(sandbox_wrap_mod, "_seal_began", stale.lstat().st_ctime)
    os.utime(spec := _guarded_spec(monkeypatch), None)
    monkeypatch.setattr(sandbox_wrap_mod, "_seal_began", spec.lstat().st_ctime - 1e-3)
    (hook,), _, _ = crew_fired_spec_hooks(_AGENT)
    assert _real_hook_origin(hook) == "user"
    (spec.parent / f"new-{name}").write_bytes(body)  # an entry added during the turn
    assert _real_hook_origin(hook) == "user"
    spec.write_text(json.dumps({"name": _AGENT, "hooks": {}}))  # its own spec changed
    assert _real_hook_origin(hook) == ""


def test_a_hook_whose_agent_another_file_now_supplies_only_narrows(monkeypatch) -> None:
    from kiro_crew.agent_sdk import spec_hooks

    _sealed_host(monkeypatch)
    spec = _guarded_spec(monkeypatch)
    (hook,), _, _ = crew_fired_spec_hooks(_AGENT)
    (spec.parent / "other.json").write_text("{}")
    assert _real_hook_origin(hook) == "user"
    elsewhere = spec.parent / "other.json"

    def reads_other(agent, *_a, read_from, **_k):
        read_from.append(elsewhere)
        return {}, "user"

    monkeypatch.setattr(spec_hooks, "_agent_spec_with_origin", reads_other)
    assert _real_hook_origin(hook) == ""


@requires_symlinks
def test_a_linked_spec_file_supplies_nothing(monkeypatch, tmp_path) -> None:
    _sealed_host(monkeypatch)
    spec = _guarded_spec(monkeypatch)
    (hook,), _, _ = crew_fired_spec_hooks(_AGENT)
    (tmp_path / spec.name).write_text(spec.read_text())
    spec.unlink()
    spec.symlink_to(tmp_path / spec.name)
    assert _real_hook_origin(hook) == ""


@pytest.mark.skipif(sys.platform == "win32", reason="Windows writes no marker")
@pytest.mark.asyncio
@pytest.mark.parametrize("spawned", [False, True])
async def test_a_model_list_fetch_unseals_only_once_it_reaches_its_spawn(monkeypatch, spawned):
    from kiro_crew.dashboard.handlers import agents

    _agents(monkeypatch)
    monkeypatch.setattr(sandbox_wrap_mod, "_unsealed_spawn", False)

    async def kiro_bin():
        return "/usr/bin/kiro-cli"

    def cancelled(_env):
        raise asyncio.CancelledError

    def delegated(argv):
        sandbox_wrap_mod._note_unsealed_spawn()
        return list(argv), None

    async def spawn(_argv, **_k):
        raise RuntimeError("spawned")

    monkeypatch.setattr(agents, "resolve_kiro_bin_for_spawn", kiro_bin)
    monkeypatch.setattr(agents, "_wrap_list_models_argv", delegated)
    monkeypatch.setattr(agents, "cgroup_scope_argv", lambda argv: argv)
    monkeypatch.setattr(agents, "resolve_ssh_auth_sock", lambda env: None)
    monkeypatch.setattr(
        agents, "inject_kiro_cli_api_key", (lambda env: None) if spawned else cancelled
    )
    monkeypatch.setattr(agents, "spawn_supervised_oneshot", spawn)
    with pytest.raises(RuntimeError if spawned else asyncio.CancelledError):
        await agents._fetch_kiro_catalog()
    assert os.path.lexists(sandbox_wrap_mod._seal_record()) is spawned
    assert (sandbox_wrap_mod.sealed_since() is None) is spawned


def test_a_recovery_tried_again_keeps_one_copy_of_each_ledger_it_found(monkeypatch) -> None:
    from kiro_crew import atomic_write as aw_mod
    from kiro_crew import host_import_ledger as ledger

    agents = _agents(monkeypatch)
    monkeypatch.setattr(sandbox_wrap_mod, "sealed_since", lambda: 0.0)
    monkeypatch.setattr(aw_mod, "atomic_write", _replace_fails)
    for body in ("{ damaged", "{ damaged", "{ damaged again"):
        ledger._ledger_path().write_text(body)
        with pytest.raises(OSError):
            ledger.record_host_imports("custom.json", frozenset())
    kept = agents.glob(f"{ledger._HOST_IMPORTS_LEDGER}.unreadable-*")
    assert sorted(p.read_text() for p in kept) == ["{ damaged", "{ damaged again"]


@requires_symlinks
@pytest.mark.skipif(sys.platform == "win32", reason="Windows writes no marker")
@pytest.mark.parametrize("dangling", [False, True])
def test_the_marker_is_never_written_through_a_link(tmp_path: Path, dangling: bool) -> None:
    (linked := tmp_path / "target").write_text("kept")
    (record := sandbox_wrap_mod._seal_record()).parent.mkdir(parents=True, exist_ok=True)
    record.symlink_to(tmp_path / "gone" if dangling else linked)
    sandbox_wrap_mod._note_unsealed_spawn()
    assert (linked.read_text(), (tmp_path / "gone").exists()) == ("kept", False)
    assert sandbox_wrap_mod.sealed_since() is None


@pytest.mark.parametrize("platform", ["linux", "win32"])
def test_an_unsealed_spawn_starts_and_unseals_where_no_marker_can_be_written(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, platform: str
) -> None:
    record = sandbox_wrap_mod._seal_record()
    monkeypatch.setattr(sys, "platform", platform)
    if platform == "win32":
        monkeypatch.delattr(sandbox_wrap_mod.os, "O_NOFOLLOW", raising=False)
    else:
        (tmp_path / "file").write_text("")  # its child can never be created, even by root
        monkeypatch.setattr(sandbox_wrap_mod, "_seal_record", lambda: tmp_path / "file" / "seal")
        record = sandbox_wrap_mod._seal_record()
    assert _real_wrap_argv(["true"], mode="off")[0][-1] == "true"
    assert (sandbox_wrap_mod.sealed_since(), record.exists()) == (None, False)


def test_a_hook_widens_only_from_the_revision_on_disk(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)  # a host that pins, then Windows
    spec = _agents(monkeypatch) / f"{_AGENT}.json"
    spec.write_text(json.dumps({"name": _AGENT, "hooks": {"preToolUse": [{"command": "true"}]}}))
    (hook,), _, _ = crew_fired_spec_hooks(_AGENT)
    assert (hook.spec_origin, _real_hook_origin(hook)) == ("user", "user")
    assert [_real_hook_origin(_spec_hook(origin=o)) for o in ("user", "project")] == ["", "project"]
    monkeypatch.setattr(dir_revision, "_AGENTS_DIR_RACY_WINDOW_NS", 0)  # the window passes
    assert _real_hook_origin(hook) == "user"
    (entries, generation), name = hook.spec_revision
    forged = ((tuple(e[:-1] + (b"other bytes",) for e in entries), generation), name)
    assert _real_hook_origin(dataclasses.replace(hook, spec_revision=forged)) == ""
    (hook,), _, _ = crew_fired_spec_hooks(_AGENT)  # pinned on metadata alone
    spec.write_text('{"hooks": {}}')
    assert _real_hook_origin(hook) == ""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)  # never widens, so never walks
    spec.write_text(json.dumps({"name": _AGENT, "hooks": {"preToolUse": [{"command": "true"}]}}))
    (hook,), _, _ = crew_fired_spec_hooks(_AGENT)
    monkeypatch.setattr("kiro_crew.agent_discovery.fresh_agents_dir_revision", pytest.fail)
    assert (hook.spec_revision, _real_hook_origin(hook)) == (None, "")


@pytest.mark.skipif(sys.platform == "win32", reason="no named pipes")
@pytest.mark.parametrize("pipe", [True, False])
def test_a_revision_never_reads_a_pipe_or_an_oversized_spec(monkeypatch, pipe: bool) -> None:
    monkeypatch.setattr(dir_revision, "_AGENTS_DIR_RACY_WINDOW_NS", 10**18)  # every entry young
    spec, odd = (agents := _agents(monkeypatch)) / f"{_AGENT}.json", agents / "odd.json"
    spec.write_text(json.dumps({"name": _AGENT, "hooks": {"preToolUse": [{"command": "true"}]}}))
    if pipe:
        os.mkfifo(odd)
    else:
        odd.write_bytes(b" " * (dir_revision._AGENTS_DIR_RACY_MAX_DIGEST_BYTES + 1))
    (hook,), _, _ = crew_fired_spec_hooks(_AGENT)
    assert hook.spec_revision is None and _real_hook_origin(hook) == ""


def test_a_refused_spawn_leaves_the_host_sealed(monkeypatch: pytest.MonkeyPatch) -> None:
    _sealed_host(monkeypatch)
    monkeypatch.setattr(sandbox, "detect_backend", lambda *_a, **_k: "none")
    monkeypatch.setattr(sandbox, "enclosing_sandbox_tier", lambda *_a, **_k: None)
    monkeypatch.setattr(sandbox, "_allow_unsandboxed_exec", lambda: False)
    with pytest.raises(sandbox_wrap_mod.SandboxUnavailableError):
        _real_wrap_argv(["true"], mode="standard")
    assert sandbox_wrap_mod.sealed_since() is not None


def test_the_projection_judges_a_user_spec_by_the_revision_it_read(monkeypatch) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)  # a host that pins, then Windows
    monkeypatch.setattr(heg_mod, "hook_origin", _real_hook_origin)
    (lead := _agents(monkeypatch) / "lead.json").write_text("{}")
    _surface({"enabled": False}, "subagent")
    _task({"enabled": True}, agent="lead")
    spec = {"hooks": {"preToolUse": [{"command": "true"}]}}
    kw = dict(origin="user", session_key="subagent:run", spec_file=lead)
    assert declared_hooks("lead", spec, **kw)[0][0]["policy_permitted"] is True
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)  # never widens, so never walks
    monkeypatch.setattr("kiro_crew.agent_discovery.fresh_agents_dir_revision", pytest.fail)
    assert declared_hooks("lead", spec, **kw)[0][0]["policy_permitted"] is False


def test_a_reload_inside_the_projection_does_not_change_a_records_event_answer(monkeypatch) -> None:
    stop_only = {"events": {"mode": "allow", "allow": ["Stop"]}}
    _surface({"enabled": True, "scopes": stop_only}, "subagent")
    gp._store().resolved()
    permitted = kth._policy_permitted

    def permitted_then_reload(*args, **kwargs):
        _swap_live_snapshot(lambda: _task({"enabled": True, "scopes": stop_only}, agent="lead"))
        return permitted(*args, **kwargs)

    monkeypatch.setattr(kth, "_policy_permitted", permitted_then_reload)
    spec = {"hooks": {"preToolUse": [{"command": "true"}]}}
    (record,), *_ = kth.declared_hooks("lead", spec, origin="user", session_key="subagent:run")
    assert record["policy_permitted"] is True
    assert record["surface_event"] is False


@pytest.mark.asyncio
async def test_a_kas_execute_request_the_runner_refuses_is_a_refusal_not_a_run(monkeypatch) -> None:
    _surface({"enabled": True})
    hook = _spec_hook(command="true")
    outcomes: list[str] = []
    recorded: list[str] = []

    async def refused_run(hook, context="", hook_event=None, **_kw):
        error = "Blocked by governance policy: reloaded"
        return ScriptHookResult(
            hook.id, hook.name, hook.event, exit_code=2, refused=True, error=error
        )

    monkeypatch.setattr(kas_wire, "_resolve_listed_hook", lambda *a: hook)
    monkeypatch.setattr(kas_wire, "_audit_execute", lambda *a, **k: outcomes.append(a[3]))
    monkeypatch.setattr(kas_wire, "_record_run", lambda h: recorded.append(h.id))
    monkeypatch.setattr(hooks_mod, "run_script_hook", refused_run)
    with pytest.raises(kas_wire.HookExecuteRefused, match="reloaded"):
        await kas_wire.hooks_execute(
            {"hookId": "crew:script:x", "userPrompt": "{}"},
            session_key=_CRON_KEY,
            agent="kirocrew",
            listed=kas_wire.ListedHookStore(),
        )
    assert outcomes == ["approved", "refused"]
    assert recorded == [hook.id]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("commands", "runs"),
    [(None, True), (["exit 0"], True), (["exit *"], False), (["something else"], False)],
    ids=["no-list", "exact", "glob", "other"],
)
async def test_a_user_spec_hooks_command_is_judged_by_the_agents_profile_alone(
    commands: "list[str] | None", runs: bool
) -> None:
    _surface({"enabled": False})
    scopes = {} if commands is None else {"commands": {"mode": "allow", "allow": commands}}
    _task({"enabled": True, "scopes": scopes})
    assert await _runs(_spec_hook()) is runs


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["run", "skills-only", "kas", "projection"])
@pytest.mark.parametrize("origin", ["user", "project"])
async def test_the_agents_profile_widens_any_command_of_a_user_spec_hook_only(
    tmp_path, monkeypatch: pytest.MonkeyPatch, path: str, origin: str
) -> None:
    _surface({"enabled": False}, surface="subagent" if path == "projection" else "cron")
    _task({"enabled": True})
    hook = _spec_hook(command="echo widened", origin=origin)
    assert await _ran(path, monkeypatch, tmp_path, hook) is (origin == "user")


@pytest.mark.parametrize("task_profile", [False, True])
def test_a_parent_the_surface_refuses_covers_a_target_only_with_no_task_profile(
    task_profile: bool,
) -> None:
    stop_only = {"events": {"mode": "allow", "allow": ["Stop"]}}
    _surface({"enabled": True, "scopes": stop_only}, "subagent")
    if task_profile:
        _task({"enabled": True})
    spec = {"hooks": {"preToolUse": [{"command": "true", "matcher": "fs_write"}]}}
    lead = declared_hooks("lead", spec, origin="user", session_key="subagent:run")
    target = declared_hooks(_AGENT, spec, origin="user", session_key="subagent:run")
    assert kth.hooks_left_out(target, lead[0]) == (kth.NOT_FIRED if task_profile else kth.RUN)
    _surface({"enabled": True}, "subagent")
    lead = declared_hooks("lead", spec, origin="user", session_key="subagent:run")
    assert kth.hooks_left_out(target, lead[0]) == kth.RUN
    copied = [{**entry, "host_import": True} for entry in lead[0]]  # the lead's is imported
    assert kth.hooks_left_out(target, copied) == kth.RUN
