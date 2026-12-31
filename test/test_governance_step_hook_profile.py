"""A workflow step's hook (``governed_as``) is judged by the surface and by the step's
agent and app profiles, read from real profile files: any one of them that refuses refuses."""

from __future__ import annotations

import dataclasses
import json

import pytest
from governance_chokepoints_helpers import _isolate  # noqa: F401 (autouse)
from governance_chokepoints_helpers import _install
from hook_root_helpers import admitted_tmp_path_fixture, hook_plant_root_fixture  # noqa: F401

import kiro_crew.hook_event_governance as heg_mod
import kiro_crew.hooks as hooks_mod
from kiro_crew.agent_sdk.spec_hooks import _convert
from kiro_crew.hook_runtime.governance_gate import _script_hooks_capability_denied
from kiro_crew.hooks import HOOK_EVENT_PRE_TOOL_USE, ScriptHook, run_script_hook
from kiro_crew.platform import governance_profiles as gp

_AGENT = "step-agent"
_APP = "step-app"
_KEY = "cron:job"

#: What a profile names to refuse the Hooks-page hook below, per check.
_REFUSING = {"capability": {"enabled": False}} | {
    row: {"enabled": True, "scopes": {row: {"mode": "allow", "allow": [item]}}}
    for row, item in (("events", "Stop"), ("hooks", "other"), ("commands", "x"))
}


@pytest.fixture(autouse=True)
def _quiet(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr("kiro_crew.edition.EDITION", "oss")
    _install(None)
    _floor_monkeypatch.setattr("kiro_crew.sandbox.wrap_argv", lambda argv, **k: (list(argv), None))
    _floor_monkeypatch.setattr("kiro_crew.sandbox.cgroup_scope_argv", lambda argv: list(argv))
    _floor_monkeypatch.setattr(hooks_mod, "get_global_hook_store", lambda: None)


def _profile(name: str, bind_type: str, bind_id: str, caps: dict) -> None:
    assert gp._PROFILES_DIR is not None
    doc = {"name": name, "bind": {"type": bind_type, "id": bind_id}, "capabilities": caps}
    (gp._PROFILES_DIR / f"{name}.json").write_text(json.dumps(doc), encoding="utf-8")
    gp.reset_store()


def _hook() -> ScriptHook:
    return ScriptHook("page-1", "page", HOOK_EVENT_PRE_TOOL_USE, command="exit 0")


async def _runs(agent: str = "", app: str = "") -> bool:
    with heg_mod.governed_as(agent, app):
        result = await run_script_hook(_hook(), "", {"session_key": _KEY})
    assert result.refused or result.exit_code == 0, result
    return not result.refused


@pytest.mark.asyncio
@pytest.mark.parametrize("agent_names_row", [False, True], ids=["agent-silent", "agent-allows"])
@pytest.mark.parametrize("check", sorted(_REFUSING))
async def test_the_surface_refusal_holds_whatever_the_step_agent_profile_says(
    check: str, agent_names_row: bool
) -> None:
    _profile("cron", "surface", "cron", {"script_hooks": _REFUSING[check]})
    caps = {"script_hooks": {"enabled": True}} if agent_names_row else {"spawn": {"enabled": False}}
    _profile(f"task-{_AGENT}", "task", _AGENT, caps)
    assert not await _runs(_AGENT)
    assert not await _runs(_AGENT, _APP)
    if check == "capability":
        with heg_mod.governed_as(_AGENT, _APP):
            assert _script_hooks_capability_denied(_KEY)


@pytest.mark.asyncio
@pytest.mark.parametrize("decider", ["agent", "app"])
@pytest.mark.parametrize("check", sorted(_REFUSING))
async def test_the_step_agent_or_app_profile_refuses_a_hook_the_surface_allows(
    check: str, decider: str
) -> None:
    _profile("cron", "surface", "cron", {"script_hooks": {"enabled": True}})
    if decider == "agent":
        _profile(f"task-{_AGENT}", "task", _AGENT, {"script_hooks": _REFUSING[check]})
    else:
        _profile(f"app-{_APP}", "app", _APP, {"script_hooks": _REFUSING[check]})
    assert await _runs()  # outside a step the surface alone decides
    assert not await _runs(_AGENT, _APP)
    if check == "capability":
        with heg_mod.governed_as(_AGENT, _APP):
            assert _script_hooks_capability_denied(_KEY)
        assert _script_hooks_capability_denied(_KEY) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("app", ["", _APP])
async def test_a_step_keeps_the_widening_its_agents_profile_gives_a_sealed_user_spec_hook(
    _floor_monkeypatch: pytest.MonkeyPatch, app: str
) -> None:
    _floor_monkeypatch.setattr(heg_mod, "user_specs_sealed", lambda: True)
    _floor_monkeypatch.setattr(heg_mod, "hook_origin", lambda h: h.spec_origin)
    _profile("cron", "surface", "cron", {"script_hooks": {"enabled": False}})
    _profile(f"task-{_AGENT}", "task", _AGENT, {"script_hooks": {"enabled": True}})
    (hook,) = _convert(_AGENT, {"hooks": {"preToolUse": [{"command": "exit 0"}]}})[0]
    hook = dataclasses.replace(hook, spec_origin="user")
    # An app with no profile of its own asks nothing more, so the widening holds.
    with heg_mod.governed_as(_AGENT, app):
        result = await run_script_hook(hook, "", {"session_key": _KEY})
    assert not result.refused and result.exit_code == 0, result
    _profile(f"app-{_APP}", "app", _APP, {"script_hooks": {"enabled": False}})
    with heg_mod.governed_as(_AGENT, _APP):
        assert (await run_script_hook(hook, "", {"session_key": _KEY})).refused


@pytest.mark.asyncio
@pytest.mark.parametrize("check", sorted(_REFUSING))
async def test_the_launching_sessions_surface_refuses_a_step_hook(check: str) -> None:
    # A step's worker key names no surface of its own (it reads as Slack, with no
    # profile here); the dashboard chat that launched the run refuses.
    _profile("dashboard", "surface", "dashboard", {"script_hooks": _REFUSING[check]})
    step_key = "wf:wf1:0"
    with heg_mod.governed_as(_AGENT, ""):
        assert not (await run_script_hook(_hook(), "", {"session_key": step_key})).refused
    with heg_mod.governed_as(_AGENT, "", "dashboard:slot-1"):
        assert (await run_script_hook(_hook(), "", {"session_key": step_key})).refused
        if check == "capability":
            assert _script_hooks_capability_denied(step_key)


@pytest.mark.asyncio
async def test_a_launching_surface_with_no_profile_asks_nothing_more() -> None:
    # An unattended surface with no profile would deny every call; it is not asked.
    with heg_mod.governed_as(_AGENT, "", "cron:job"):
        assert not (await run_script_hook(_hook(), "", {"session_key": "wf:wf1:0"})).refused


@pytest.mark.asyncio
async def test_the_launching_surface_does_not_overrule_a_task_profiles_widening(
    _floor_monkeypatch: pytest.MonkeyPatch,
) -> None:
    _floor_monkeypatch.setattr(heg_mod, "user_specs_sealed", lambda: True)
    _floor_monkeypatch.setattr(heg_mod, "hook_origin", lambda h: h.spec_origin)
    _profile("dashboard", "surface", "dashboard", {"script_hooks": {"enabled": False}})
    _profile(f"task-{_AGENT}", "task", _AGENT, {"script_hooks": {"enabled": True}})
    (hook,) = _convert(_AGENT, {"hooks": {"preToolUse": [{"command": "exit 0"}]}})[0]
    hook = dataclasses.replace(hook, spec_origin="user")
    with heg_mod.governed_as(_AGENT, "", "dashboard:slot-1"):
        result = await run_script_hook(hook, "", {"session_key": "wf:wf1:0"})
    assert not result.refused and result.exit_code == 0, result


def test_a_step_fire_matches_the_launching_chats_folder(
    _floor_monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    from kiro_crew import hook_scope

    project = tmp_path / "proj"
    project.mkdir()
    folders = {"dashboard:slot-1": str(project)}
    _floor_monkeypatch.setattr(hook_scope, "_project_resolver", folders.get)
    _floor_monkeypatch.setattr(hook_scope, "_root_resolver", lambda key: key)
    hook = ScriptHook("scoped", "scoped", HOOK_EVENT_PRE_TOOL_USE, command="exit 0")
    hook = dataclasses.replace(hook, scope_folder=str(project))
    assert not hook_scope.hook_in_scope(hook, session_key="wf:wf1:0")
    with heg_mod.governed_as(_AGENT, "", "dashboard:slot-1"):
        assert hook_scope.hook_in_scope(hook, session_key="wf:wf1:0")
