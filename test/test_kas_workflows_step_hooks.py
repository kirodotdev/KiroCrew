"""A workflow step fires the PreToolUse hooks a Kiro Agent turn of its agent fires.

``policy.step_gate`` hands the step's request to
``agent_sdk.turn_pre_tool_block``: the Hooks page's saved hooks, the step agent's
own spec hooks (the chat's agent file, a turned-on folder's agent file) and the
user's ``~/.kiro/hooks`` files, read from the chat's session, with the call's own
arguments (``raw_tool_params``). An edit's display input is the diff shown to the
person, which is not JSON, so a hook given only that sees no ``tool_input``. A step
run as another agent than the chat's also meets the chat agent's hooks
(``test_kas_workflows_step_chat_agent_hooks.py``).
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest
from kas_workflow_helpers import FakeRuntime, make_router, name_chat_session
from test_kas_workflows_step_gate import (
    _EDIT_FRAME,
    _EDIT_REQ,
    _ask_framed,
    _no_name_refusal,
    _real_identity_router,
    _sent,
)

from kiro_crew.kas_workflows import wire
from kiro_crew.testing.wait import async_wait_until

#: The command of every hook these tests plant; the fake runner refuses with it.
_GUARD = "guard-notes"
#: KAS's replace shape is shown as a diff, so its display input is not JSON.
_EDIT = {"path": "notes/out.txt", "oldStr": "a", "newStr": "b"}


@pytest.mark.asyncio
async def test_a_pretooluse_hook_that_blocks_an_edit_by_its_path_refuses_the_step(
    monkeypatch, tmp_path
):
    from kiro_crew import hooks as hooks_mod

    store = hooks_mod.ScriptHookStore(tmp_path / "hooks")
    store.create({"name": "no-notes", "event": hooks_mod.HOOK_EVENT_PRE_TOOL_USE, "command": "x"})
    seen: list[Any] = []

    async def _run(hook, _context="", hook_event=None, **_kw):
        tool_input = (hook_event or {}).get("tool_input")
        seen.append(tool_input)
        blocked = isinstance(tool_input, dict) and tool_input.get("path") == "notes/out.txt"
        return hooks_mod.ScriptHookResult(
            hook_id=hook.id,
            hook_name=hook.name,
            event=hook.event,
            stderr="notes/ is read-only" if blocked else "",
            exit_code=2 if blocked else 0,
        )

    monkeypatch.setattr(hooks_mod, "persisted_hook_store", lambda: store)
    monkeypatch.setattr(hooks_mod, "run_script_hook", _run)
    router, rt, sink, _, audits = await _real_identity_router("trust")
    await _ask_framed(sink, 1, dict(_EDIT_FRAME, rawInput=_EDIT), _EDIT_REQ)
    await async_wait_until(lambda: rt.responses)
    assert seen == [_EDIT], "the hook read the call's own arguments"
    assert _sent(rt) == ["no"], "the hook's block refuses the step under Trust"
    assert "notes/ is read-only" in audits[-1]["metadata"]["reason"]


@pytest.fixture
def layout(monkeypatch, tmp_path):
    """An empty Hooks page, a user hooks folder, a user agents folder and a project folder."""
    import kiro_crew.agent as agent_mod
    import kiro_crew.config.paths as paths_mod
    import kiro_crew.project_hooks_consent as consent
    from kiro_crew import hooks as hooks_mod
    from kiro_crew.agent_sdk import spec_hooks

    home = tmp_path / "home"
    (home / ".kiro" / "hooks").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("KIRO_HOME", raising=False)
    monkeypatch.setattr(agent_mod, "_DEFAULT_KIRO_HOOKS_DIR", home / ".kiro" / "hooks")
    monkeypatch.setattr(agent_mod, "_mc_config_path", lambda: home / "no-such-config.json")
    monkeypatch.setattr(spec_hooks, "_user_file_cache", {})
    agents = tmp_path / "user-agents"
    agents.mkdir()
    mates = tmp_path / "mate-agents"
    mates.mkdir()
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: agents)
    monkeypatch.setattr(paths_mod, "mate_agents_dir", lambda: mates)
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda _agent: None)
    monkeypatch.setattr(consent, "project_hooks_consent_path", lambda: tmp_path / "consent.json")
    folder = tmp_path / "project"
    (folder / ".kiro" / "agents").mkdir(parents=True)
    empty = hooks_mod.ScriptHookStore(tmp_path / "hooks-page")
    monkeypatch.setattr(hooks_mod, "persisted_hook_store", lambda: empty)
    return home, agents, folder


def _guard(monkeypatch) -> list[tuple[str, str | None]]:
    """Replace the hook runner: a hook whose command is :data:`_GUARD` exits 2.

    Each run is recorded as its command and the ACP session it was told it runs in.
    """
    from kiro_crew import hooks as hooks_mod

    ran: list[tuple[str, str | None]] = []

    async def _run(hook, _context="", hook_event=None, **kw):
        ran.append((hook.command, kw.get("acp_session_id")))
        blocked = hook.command == _GUARD
        return hooks_mod.ScriptHookResult(
            hook_id=hook.id,
            hook_name=hook.name,
            event=hook.event,
            stderr="notes/ is read-only" if blocked else "",
            exit_code=2 if blocked else 0,
        )

    monkeypatch.setattr(hooks_mod, "run_script_hook", _run)
    return ran


async def _step_router(folder, agent: str | None):
    """A Trust chat on Kiro Agent in *folder* whose run's step ``a`` names *agent*."""
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.agent_sdk.capabilities import capabilities_for

    audits: list[dict[str, Any]] = []
    router = make_router(
        audit=lambda **kw: audits.append(kw), identity=None, name_grant=_no_name_refusal
    )
    name_chat_session(router)
    provider = SimpleNamespace(
        capabilities=capabilities_for(ACP_BACKEND_KAS),
        cwd=str(folder),
        client=SimpleNamespace(runtime=FakeRuntime(), session_id="acp-parent"),
    )
    router.note_chat_session(
        "chat-1",
        provider,
        mode=lambda _: ("trust", "trust"),
        identity=lambda: ("", "", "dashboard:chat-1"),
    )
    rt = FakeRuntime()
    sink = router.sink_for(rt)
    step: dict[str, Any] = {"type": "step", "id": "a", "label": "Do"}
    if agent:
        step["agentName"] = agent
    sink.on_notification(
        wire.NOTIFY_RUN_START,
        {"workflowId": "w0", "parentSessionId": "acp-parent", "nodeTree": [step]},
    )
    sink.on_notification(
        wire.NOTIFY_NODE_START,
        {"workflowId": "w0", "nodeId": "a", "type": "step", "sessionId": "s0"},
    )
    return rt, sink, audits


async def _ask_edit(folder, agent: str | None) -> tuple[list[str | None], str]:
    rt, sink, audits = await _step_router(folder, agent)
    await _ask_framed(sink, 1, dict(_EDIT_FRAME, rawInput=_EDIT), _EDIT_REQ)
    await async_wait_until(lambda: rt.responses)
    return _sent(rt), audits[-1]["metadata"]["reason"]


def _spec(agents_dir, name: str) -> None:
    """Agent *name*'s file in *agents_dir*, with one PreToolUse hook on every tool."""
    hooks = {"preToolUse": [{"matcher": "*", "command": _GUARD}]}
    spec = {"name": name, "prompt": "p", "hooks": hooks}
    (agents_dir / f"{name}.json").write_text(json.dumps(spec), encoding="utf-8")


@pytest.mark.asyncio
async def test_a_users_hook_file_refuses_a_step_under_kiro_agents_own_agent(layout, monkeypatch):
    # Given: the user's ~/.kiro/hooks file has a PreToolUse hook that refuses the edit
    home, _agents, folder = layout
    document = {
        "name": "guard",
        "trigger": "PreToolUse",
        "matcher": "*",
        "action": {"type": "command", "command": _GUARD},
    }
    (home / ".kiro" / "hooks" / "guard.json").write_text(
        json.dumps({"version": "v1", "hooks": [document]}), encoding="utf-8"
    )
    ran = _guard(monkeypatch)
    # When: a Trust step under Kiro Agent's own wf-coder, which has no agent file, asks for it
    sent, reason = await _ask_edit(folder, "wf-coder")
    # Then: the user's hook ran in the step's session and its block refused the step
    assert ran == [(_GUARD, "s0")]
    assert sent == ["no"]
    assert "notes/ is read-only" in reason


@pytest.mark.asyncio
async def test_a_step_running_the_chats_agent_fires_that_agent_files_hooks(layout, monkeypatch):
    # Given: the chat's agent crew-dev has a PreToolUse hook in its agent file
    _home, agents, folder = layout
    _spec(agents, "crew-dev")
    ran = _guard(monkeypatch)
    # When: a Trust step that runs crew-dev asks for the edit
    sent, reason = await _ask_edit(folder, "crew-dev")
    # Then: the agent file's hook ran in the step's session and its block refused the step
    assert ran == [(_GUARD, "s0")]
    assert sent == ["no"]
    assert "notes/ is read-only" in reason


@pytest.mark.asyncio
async def test_a_turned_on_folders_hooks_refuse_a_step_running_its_agent(layout, monkeypatch):
    import kiro_crew.project_hooks_consent as consent

    # Given: the chat's folder declares agent proj with a PreToolUse hook, turned on
    _home, _agents, folder = layout
    _spec(folder / ".kiro" / "agents", "proj")
    consent.set_choice(folder, True)
    ran = _guard(monkeypatch)
    # When: a Trust step that runs proj asks for the edit
    sent, reason = await _ask_edit(folder, "proj")
    # Then: the folder's hook ran in the step's session and its block refused the step
    assert ran == [(_GUARD, "s0")]
    assert sent == ["no"]
    assert "notes/ is read-only" in reason


@pytest.mark.asyncio
async def test_a_step_whose_agent_the_plan_does_not_name_is_refused(layout, monkeypatch):
    # Given: a run whose plan names no agent for its step, on a Kiro Agent chat
    _home, _agents, folder = layout
    ran = _guard(monkeypatch)
    # When: the step asks for the edit under Trust
    sent, reason = await _ask_edit(folder, None)
    # Then: whose hooks apply is unknown, so no hook runs and the step is refused
    assert ran == []
    assert sent == ["no"]
    assert "no agent is known" in reason
