"""A profile bound to a hook's own agent governs whether that hook runs.

An agent spec's hook belongs to its agent (``hook_event_governance.hook_agent``), so
``capabilities.script_hooks`` -- the on/off gate and its ``events``, ``hooks`` and
``commands`` lists -- is judged by a ``{"type": "task", "id": "<agent>"}`` profile
that names the row. For a ``user`` spec's hook it answers in place of the surface's,
as that agent's tool calls are; for a ``project`` spec's hook both must permit, so it
can only narrow (RFC ``rfc-task-profile-script-hooks``, option C). A hook no agent owns (a
Hooks-page hook, a ``~/.kiro/hooks`` file, a ``hooks.json`` entry that copies the
spec id shape) is judged by the surface alone, as before. Every place a hook is
judged asks the same question: the run itself, a skills-only hook, KAS's execute
request, the sub-agent hook projection and the heartbeat turn's guard check.
"""

from __future__ import annotations

import dataclasses
import json
from types import SimpleNamespace

import pytest
from governance_chokepoints_helpers import _isolate  # noqa: F401 (autouse)
from governance_chokepoints_helpers import _install

import kiro_crew.hook_event_governance as heg_mod
import kiro_crew.hooks as hooks_mod
from kiro_crew.hooks import (
    HOOK_EVENT_PRE_TOOL_USE,
    HOOK_EVENT_USER_PROMPT_SUBMIT,
    ScriptHook,
    ScriptHookResult,
    run_script_hook,
)
from kiro_crew.platform import governance_profiles as gp

_real_user_specs_sealed = getattr(heg_mod, "user_specs_sealed", None)

_AGENT = "guarded"
_CRON_KEY = "cron:job"

#: What a task profile names to refuse a hook its surface lets run, per check.
_NARROWING = {
    "capability": {"enabled": False},
    "events": {"enabled": True, "scopes": {"events": {"mode": "allow", "allow": ["Stop"]}}},
    "hooks": {
        "enabled": True,
        "scopes": {"hooks": {"mode": "allow", "allow": ["other/PreToolUse/1"]}},
    },
    "commands": {
        "enabled": True,
        "scopes": {"commands": {"mode": "allow", "allow": ["something else"]}},
    },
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


def _profile(name: str, bind_type: str, bind_id: str, script_hooks: dict) -> None:
    assert gp._PROFILES_DIR is not None
    (gp._PROFILES_DIR / f"{name}.json").write_text(
        json.dumps(
            {
                "name": name,
                "bind": {"type": bind_type, "id": bind_id},
                "capabilities": {"script_hooks": script_hooks},
            }
        ),
        encoding="utf-8",
    )
    gp.reset_store()


def _surface(script_hooks: dict, surface: str = "cron") -> None:
    _profile(surface, "surface", surface, script_hooks)


def _task(script_hooks: dict, agent: str = _AGENT) -> None:
    _profile(f"task-{agent}", "task", agent, script_hooks)


def _spec_hook(
    agent: str = _AGENT, command: str = "exit 0", origin: str = "user", event: str = "preToolUse"
) -> ScriptHook:
    from kiro_crew.agent_sdk.spec_hooks import _convert

    (hook,) = _convert(agent, {"hooks": {event: [{"command": command}]}})[0]
    return dataclasses.replace(hook, spec_origin=origin)


async def _runs(hook: ScriptHook, key: str = _CRON_KEY) -> bool:
    result = await run_script_hook(hook, "", {"session_key": key})
    assert result.refused or result.exit_code == 0, result
    return not result.refused


def test_a_spec_hook_belongs_to_its_agent_and_nothing_else_does() -> None:
    from kiro_crew.hook_event_governance import hook_agent

    assert hook_agent(_spec_hook()) == _AGENT
    assert hook_agent(_spec_hook(origin="project")) == _AGENT
    assert hook_agent(_spec_hook(agent="ns:agent")) == "ns:agent"
    spoofed = ScriptHook(id=f"spec:{_AGENT}:PreToolUse:0", name="x", command="exit 0")
    assert hook_agent(spoofed) == ""
    user_file = dataclasses.replace(_spec_hook(agent="userfile:guard"), spec_origin="user_file")
    assert hook_agent(user_file) == ""
    project_file = dataclasses.replace(
        _spec_hook(agent="projectfile:guard"), spec_origin="project_file"
    )
    assert hook_agent(project_file) == ""


@pytest.mark.asyncio
async def test_the_agents_profile_lets_its_hook_run_where_the_surface_refuses() -> None:
    _surface({"enabled": False})
    _task({"enabled": True})
    assert await _runs(_spec_hook())


@pytest.mark.asyncio
async def test_a_user_spec_hook_runs_and_a_project_spec_hook_of_the_same_agent_does_not() -> None:
    # One agent name, a user spec and a project spec, a task profile that turns
    # hooks on and a surface that turns them off.
    _surface({"enabled": False})
    _task({"enabled": True})
    user, project = _spec_hook(origin="user"), _spec_hook(origin="project")
    assert (user.id, project.id) == (f"spec:{_AGENT}:PreToolUse:0",) * 2
    assert await _runs(user)
    assert not await _runs(project)


@pytest.mark.asyncio
async def test_a_project_spec_hook_runs_where_both_profiles_let_it() -> None:
    _surface({"enabled": True})
    _task({"enabled": True})
    assert await _runs(_spec_hook(origin="project"))


@pytest.mark.asyncio
async def test_the_agents_profile_lets_its_hook_run_where_no_profile_resolves_deny_all() -> None:
    from kiro_crew.session import HEARTBEAT_KEY

    _task({"enabled": True})
    assert await _runs(_spec_hook(), key=HEARTBEAT_KEY)
    assert not await _runs(_spec_hook(agent="other"), key=HEARTBEAT_KEY)
    assert not await _runs(_spec_hook(origin="project"), key=HEARTBEAT_KEY)


def _task_without_the_row(agent: str = _AGENT) -> None:
    assert gp._PROFILES_DIR is not None
    (gp._PROFILES_DIR / f"task-{agent}.json").write_text(
        json.dumps(
            {
                "name": f"task-{agent}",
                "bind": {"type": "task", "id": agent},
                "capabilities": {"spawn": {"enabled": False}},
            }
        ),
        encoding="utf-8",
    )
    gp.reset_store()


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", ["user", "project"])
@pytest.mark.parametrize("surface_on", [True, False])
async def test_an_agents_profile_that_omits_the_row_leaves_the_surface_deciding(
    surface_on: bool, origin: str
) -> None:
    _surface({"enabled": surface_on})
    _task_without_the_row()
    assert await _runs(_spec_hook(origin=origin)) is surface_on


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", ["user", "project"])
@pytest.mark.parametrize("check", sorted(_NARROWING))
async def test_an_agents_profile_that_omits_the_row_keeps_the_surfaces_lists(
    check: str, origin: str
) -> None:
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
    from kiro_crew.hook_event_governance import hook_refusal_without_audit

    _task_without_the_row()
    hook = _spec_hook(origin=origin)
    _surface({"enabled": True})
    assert hook_refusal_without_audit(_CRON_KEY, hook, _AGENT) is None
    _surface(_NARROWING[check])
    assert hook_refusal_without_audit(_CRON_KEY, hook, _AGENT)


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", ["user", "project"])
async def test_an_agents_profile_that_omits_the_row_keeps_the_deny_all(origin: str) -> None:
    from kiro_crew.session import HEARTBEAT_KEY

    _task_without_the_row()
    assert not await _runs(_spec_hook(origin=origin), key=HEARTBEAT_KEY)


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", ["user", "project"])
async def test_a_policy_that_turns_hooks_off_outranks_the_agents_profile(origin: str) -> None:
    _install(
        {
            "version": 1,
            "boot": {"fail_closed": True},
            "capabilities": {"script_hooks": {"enabled": False}},
        }
    )
    _surface({"enabled": True})
    _task({"enabled": True})
    assert not await _runs(_spec_hook(origin=origin))


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", ["user", "project"])
async def test_an_lts_build_keeps_hooks_off_when_only_the_agents_profile_turns_them_on(
    _floor_monkeypatch: pytest.MonkeyPatch, origin: str
) -> None:
    _floor_monkeypatch.setattr("kiro_crew.edition.EDITION", "lts")
    _surface({"enabled": True})
    _task({"enabled": True})
    assert not await _runs(_spec_hook(origin=origin))


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", ["user", "project"])
@pytest.mark.parametrize("check", sorted(_NARROWING))
async def test_the_agents_profile_refuses_a_hook_its_surface_lets_run(
    check: str, origin: str
) -> None:
    _surface({"enabled": True})
    assert await _runs(_spec_hook(origin=origin))
    _task(_NARROWING[check])
    assert not await _runs(_spec_hook(origin=origin))


@pytest.mark.asyncio
@pytest.mark.parametrize("surface_on", [True, False])
async def test_with_no_profile_for_the_agent_the_surface_decides(surface_on: bool) -> None:
    _surface({"enabled": surface_on})
    _task({"enabled": not surface_on}, agent="someone-else")
    assert await _runs(_spec_hook()) is surface_on


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", ["", "user_file", "project_file"])
async def test_a_hook_no_agent_owns_is_judged_by_the_surface(origin: str) -> None:
    _surface({"enabled": False})
    _task({"enabled": True})
    hook = ScriptHook(
        id=f"spec:{_AGENT}:PreToolUse:0",
        name="page hook",
        event=HOOK_EVENT_PRE_TOOL_USE,
        command="exit 0",
        spec_origin=origin,
    )
    assert not await _runs(hook)


@pytest.mark.asyncio
async def test_a_refusal_row_names_the_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    rows: list[dict] = []
    sink = SimpleNamespace(log_governance_decision=lambda **k: rows.append(k))
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sink)
    monkeypatch.setattr(hooks_mod, "sel", lambda: sink)
    _surface({"enabled": True})
    _task(_NARROWING["hooks"])
    assert not await _runs(_spec_hook())
    assert rows and {row["agent"] for row in rows} == {_AGENT}


def _skills_only(agent: str = _AGENT, origin: str = "user") -> ScriptHook:
    return ScriptHook(
        id=f"spec:{agent}:UserPromptSubmit:0",
        name="loader",
        event=HOOK_EVENT_USER_PROMPT_SUBMIT,
        command="",
        skills=["plain"],
        spec_origin=origin,
    )


async def _skills_load(tmp_path, origin: str = "user") -> bool:
    from kiro_crew.hooks import ScriptHookStore

    results = await ScriptHookStore(tmp_path).fire(
        HOOK_EVENT_USER_PROMPT_SUBMIT,
        "hi",
        session_key=_CRON_KEY,
        extra_hooks=[_skills_only(origin=origin)],
    )
    return [r.stdout for r in results] == ["Load skills: $plain"]


@pytest.mark.asyncio
async def test_a_skills_only_hook_follows_its_agents_profile(tmp_path) -> None:
    _surface({"enabled": False})
    assert not await _skills_load(tmp_path)
    _task({"enabled": True})
    assert await _skills_load(tmp_path)
    assert not await _skills_load(tmp_path, origin="project")


@pytest.mark.asyncio
async def test_a_skills_only_allow_row_names_the_agent(tmp_path, monkeypatch) -> None:
    rows: list[dict] = []
    sink = SimpleNamespace(log_governance_decision=lambda **k: rows.append(k))
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sink)
    monkeypatch.setattr(hooks_mod, "sel", lambda: sink)
    _surface({"enabled": True})
    assert await _skills_load(tmp_path)
    allowed = [
        r
        for r in rows
        if r.get("outcome") == "allowed"
        and str(r.get("tool_name", "")).startswith("skills_only_hook:")
    ]
    assert allowed and {row["agent"] for row in allowed} == {_AGENT}


@pytest.mark.asyncio
@pytest.mark.parametrize("check", ["capability", "events", "hooks"])
async def test_a_skills_only_hook_is_narrowed_by_its_agents_profile(tmp_path, check: str) -> None:
    _surface({"enabled": True})
    assert await _skills_load(tmp_path)
    _task(_NARROWING[check])
    assert not await _skills_load(tmp_path)


async def _kas_executes(monkeypatch: pytest.MonkeyPatch, hook: ScriptHook) -> bool:
    from kiro_crew.acp import kas_wire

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
async def test_a_kas_execute_request_follows_the_hooks_agents_profile(monkeypatch) -> None:
    _surface({"enabled": False})
    assert not await _kas_executes(monkeypatch, _spec_hook(command="true"))
    _task({"enabled": True})
    assert await _kas_executes(monkeypatch, _spec_hook(command="true"))
    assert not await _kas_executes(monkeypatch, _spec_hook(command="true", origin="project"))


@pytest.mark.asyncio
@pytest.mark.parametrize("check", sorted(_NARROWING))
async def test_a_kas_execute_request_is_narrowed_by_the_hooks_agents_profile(
    monkeypatch, check: str
) -> None:
    _surface({"enabled": True})
    assert await _kas_executes(monkeypatch, _spec_hook(command="true"))
    _task(_NARROWING[check])
    assert not await _kas_executes(monkeypatch, _spec_hook(command="true"))


@pytest.mark.asyncio
async def test_a_kas_execute_request_for_a_stored_hook_is_judged_by_the_surface(
    monkeypatch,
) -> None:
    _surface({"enabled": False})
    _task({"enabled": True}, agent="kirocrew")
    stored = ScriptHook(id="abc", name="page", event=HOOK_EVENT_PRE_TOOL_USE, command="true")
    assert not await _kas_executes(monkeypatch, stored)


def test_the_sub_agent_projection_follows_the_hooks_agents_profile() -> None:
    from kiro_crew.acp.kas_target_hooks import _policy_permitted

    listed = {"enabled": True, "scopes": {"hooks": {"mode": "allow", "allow": []}}}
    _surface(listed, surface="subagent")
    hook = _spec_hook(command="true")
    assert _policy_permitted(hook, "subagent:run") is False
    _task({"enabled": True, "scopes": {"hooks": {"mode": "allow", "allow": ["guarded/*"]}}})
    assert _policy_permitted(hook, "subagent:run") is True
    project = _spec_hook(command="true", origin="project")
    assert _policy_permitted(project, "subagent:run") is False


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

    class _Sel:
        def __getattr__(self, _name):
            return lambda *a, **k: None

    file_guard = dataclasses.replace(
        _guard_hook(), id="spec:userfile:guard:PreToolUse:0", spec_origin="user_file"
    )

    async def one_guard(provider, agent, **_kw):
        asked.append(agent)
        return spec_hooks.TurnSpecHooks([file_guard], "/w", False, True)

    monkeypatch.setattr(sel_mod, "sel", lambda: _Sel())
    monkeypatch.setattr(hooks_mod, "sel", lambda: _Sel())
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
    from kiro_crew.acp.kas_target_hooks import NOT_FIRED, RUN, declared_hooks, hooks_left_out

    _surface({"enabled": True}, surface="subagent")
    _task({"enabled": True}, agent="lead")
    scopes = {} if target_events is None else {"events": {"mode": "allow", "allow": target_events}}
    _task({"enabled": True, "scopes": scopes})
    spec = {"hooks": {"preToolUse": [{"command": "true"}]}}
    lead = declared_hooks("lead", spec, origin="user", session_key="subagent:run")
    target = declared_hooks(_AGENT, spec, origin="user", session_key="subagent:run")
    assert hooks_left_out(target, lead[0]) == (RUN if target_events is None else NOT_FIRED)


def _reload_after_the_pick(monkeypatch: pytest.MonkeyPatch, replacement) -> None:
    """Swap the live store's snapshot for one written by *replacement*, right after
    ``deciding_agents`` picks, as a reload landing between pick and ask would."""
    import kiro_crew.hook_event_governance as heg

    pick = heg.deciding_agents

    def pick_then_reload(agent: str, spec_origin: str = "") -> "tuple[str, ...]":
        picked = pick(agent, spec_origin)
        live = gp._store()
        replacement()
        fresh = gp.ProfileStore()
        assert fresh.resolved()
        live._snap = fresh.snapshot()
        gp._STORE = live
        return picked

    monkeypatch.setattr(heg, "deciding_agents", pick_then_reload)


@pytest.mark.parametrize("check", ["events", "commands"])
def test_a_hook_is_picked_and_judged_by_one_profile_snapshot(
    monkeypatch: pytest.MonkeyPatch, check: str
) -> None:
    from kiro_crew.hook_event_governance import event_refusal, hook_refusal

    _surface({"enabled": False})
    _task(_NARROWING[check])
    hook = _spec_hook()
    gp._store().resolved()
    _reload_after_the_pick(monkeypatch, _task_without_the_row)
    if check == "events":
        assert event_refusal(_CRON_KEY, hook.event, _AGENT, "user")
    else:
        assert hook_refusal(_CRON_KEY, hook, None, _AGENT)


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
    import kiro_crew.hook_event_governance as heg

    _surface({"enabled": True})
    _task(_NAME_REFUSED)
    gp._store().resolved()
    check_event = heg.event_refusal

    def event_then_reload(*args, **kwargs):
        refusal = check_event(*args, **kwargs)
        _swap_live_snapshot(lambda: _task(_EVENT_REFUSED))
        return refusal

    monkeypatch.setattr(heg, "event_refusal", event_then_reload)
    if path == "run":
        assert not await _runs(_spec_hook())
    elif path == "skills-only":
        assert not await _skills_load(tmp_path)
    else:
        assert not await _kas_executes(monkeypatch, _spec_hook(command="true"))


def test_a_store_unloaded_at_a_decisions_first_check_stays_unloaded_for_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.hook_event_governance import HookDecision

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
    decision = HookDecision()
    assert decision.ask(denied, _CRON_KEY, _AGENT, "user")
    assert decision.ask(denied, _CRON_KEY, _AGENT, "user")
    assert denied(_CRON_KEY, _AGENT, "user") is None


@pytest.mark.parametrize("name", ["Linked.JSON", "Linked.Md", "linked.json"])
def test_a_spec_linked_in_under_any_case_keeps_its_hooks_from_widening(
    tmp_path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    from kiro_crew.agent_sdk.spec_hooks import _user_dir_origin
    from kiro_crew.config import paths
    from kiro_crew.hook_event_governance import deciding_agents

    agents = tmp_path / "agents"
    agents.mkdir()
    monkeypatch.setattr(paths, "kiro_agents_dir", lambda: agents)
    (agents / "Plain.JSON").write_text("{}")
    assert _user_dir_origin(agents) == "user"
    outside = tmp_path / "checkout" / "spec.json"
    outside.parent.mkdir()
    outside.write_text("{}")
    (agents / name).symlink_to(outside)
    _task({"enabled": True})
    origin = _user_dir_origin(agents)
    assert origin == "project"
    assert deciding_agents(_AGENT, origin) == ("", _AGENT)


def _unsealed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("kiro_crew.hook_event_governance.user_specs_sealed", lambda: False)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["run", "skills-only", "kas", "projection"])
async def test_a_user_spec_an_agent_could_write_cannot_widen_its_hooks(
    tmp_path, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    from kiro_crew.acp.kas_target_hooks import _policy_permitted
    from kiro_crew.hook_event_governance import deciding_agents

    surface = "subagent" if path == "projection" else "cron"
    _surface({"enabled": False}, surface=surface)
    _task({"enabled": True})
    _unsealed(monkeypatch)
    assert deciding_agents(_AGENT, "user") == ("", _AGENT)
    if path == "run":
        assert not await _runs(_spec_hook())
    elif path == "skills-only":
        assert not await _skills_load(tmp_path)
    elif path == "kas":
        assert not await _kas_executes(monkeypatch, _spec_hook(command="true"))
    else:
        assert _policy_permitted(_spec_hook(command="true"), "subagent:run") is False


@pytest.mark.asyncio
async def test_an_unsealed_host_still_lets_both_profiles_run_a_user_spec_hook(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _surface({"enabled": True})
    _task({"enabled": True})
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
    from kiro_crew import platform_compat, sandbox

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
    monkeypatch.setattr(sandbox, "configured_sandbox_mode", lambda: mode)
    monkeypatch.setattr(sandbox, "effective_sandbox_mode", lambda m: m)
    monkeypatch.setattr(sandbox, "detect_backend", lambda m: "none" if m == "off" else backend)
    assert _real_user_specs_sealed() is sealed


def test_a_seal_that_cannot_be_read_does_not_widen(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew import platform_compat, sandbox

    def broken(_mode: str) -> str:
        raise RuntimeError("probe failed")

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(sandbox, "configured_sandbox_mode", lambda: "standard")
    monkeypatch.setattr(sandbox, "effective_sandbox_mode", lambda m: m)
    monkeypatch.setattr(sandbox, "detect_backend", broken)
    assert _real_user_specs_sealed() is False
