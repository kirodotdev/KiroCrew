"""A step run as another agent than its chat's also meets the chat agent's PreToolUse hooks.

The chat's own turn fires its agent file's PreToolUse hooks on every call. A
workflow step whose plan names another agent fires that agent's hooks and the
chat agent's too, in one fire, and either block refuses, as the gate and the held
rules already judge the call as both agents. The Hooks page's hooks, the user's
``~/.kiro/hooks`` files and a hook both agent files name fire once. The chat's
agent is the one its Kiro Agent session runs (``kas_projected_agent``), or the
chat's own agent when the session names none.
"""

from __future__ import annotations

import json
from collections import Counter
from types import SimpleNamespace
from typing import Any

import pytest
from kas_workflow_helpers import FakeRuntime, make_router, name_chat_session
from test_kas_workflows_step_gate import (
    _EDIT_FRAME,
    _EDIT_REQ,
    _ask_framed,
    _no_name_refusal,
    _sent,
)
from test_kas_workflows_step_hooks import _EDIT, _GUARD, _guard, _spec, layout  # noqa: F401

from kiro_crew.kas_workflows import wire
from kiro_crew.testing.wait import async_wait_until

#: A hook command that runs and lets the call through.
_NOTE = "note-call"


async def _ask_edit(
    folder, step_agent: str, *, chat_agent: str = "", session_agent: str = ""
) -> tuple[list[str | None], str]:
    """A Trust chat on Kiro Agent in *folder* whose step, run as *step_agent*, asks for an edit.

    *chat_agent* is the chat's own agent (its identity reader); *session_agent* the
    agent its Kiro Agent session runs, when the session names one.
    """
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
        kas_projected_agent=session_agent,
    )
    router.note_chat_session(
        "chat-1",
        provider,
        mode=lambda _: ("trust", "trust"),
        identity=lambda: (chat_agent, "", "dashboard:chat-1"),
    )
    rt = FakeRuntime()
    sink = router.sink_for(rt)
    step = {"type": "step", "id": "a", "label": "Do", "agentName": step_agent}
    sink.on_notification(
        wire.NOTIFY_RUN_START,
        {"workflowId": "w0", "parentSessionId": "acp-parent", "nodeTree": [step]},
    )
    sink.on_notification(
        wire.NOTIFY_NODE_START,
        {"workflowId": "w0", "nodeId": "a", "type": "step", "sessionId": "s0"},
    )
    await _ask_framed(sink, 1, dict(_EDIT_FRAME, rawInput=_EDIT), _EDIT_REQ)
    await async_wait_until(lambda: rt.responses)
    return _sent(rt), audits[-1]["metadata"].get("reason", "")


@pytest.mark.parametrize("named_by", ["chat", "session"])
@pytest.mark.asyncio
async def test_a_step_run_as_another_agent_meets_the_chat_agents_hook(
    layout, monkeypatch, named_by  # noqa: F811
):
    # Given: the chat's agent crew-dev has a PreToolUse hook that refuses the edit
    _home, agents, folder = layout
    _spec(agents, "crew-dev")
    ran = _guard(monkeypatch)
    names = {"chat_agent": "crew-dev"} if named_by == "chat" else {"session_agent": "crew-dev"}
    # When: a Trust step run as Kiro Agent's own wf-coder asks for the edit
    sent, reason = await _ask_edit(folder, "wf-coder", **names)
    # Then: the chat agent's hook ran in the step's session and refused it, as on the chat's turn
    assert ran == [(_GUARD, "s0")]
    assert sent == ["no"]
    assert "notes/ is read-only" in reason


def _user_hook_file(home) -> None:
    """A ``~/.kiro/hooks`` file with one PreToolUse hook, :data:`_NOTE`, on every tool."""
    document = {
        "name": "note",
        "trigger": "PreToolUse",
        "matcher": "*",
        "action": {"type": "command", "command": _NOTE},
    }
    (home / ".kiro" / "hooks" / "note.json").write_text(
        json.dumps({"version": "v1", "hooks": [document]}), encoding="utf-8"
    )


def _agent_file(agents_dir, name: str, *commands: str) -> None:
    """Agent *name*'s file in *agents_dir*, with one PreToolUse hook per command."""
    hooks = {"preToolUse": [{"matcher": "*", "command": command} for command in commands]}
    (agents_dir / f"{name}.json").write_text(
        json.dumps({"name": name, "prompt": "p", "hooks": hooks}), encoding="utf-8"
    )


@pytest.mark.asyncio
async def test_either_agents_hook_refuses_and_every_hook_fires_once(
    layout, monkeypatch, tmp_path  # noqa: F811
):
    from kiro_crew import hooks as hooks_mod

    # Given: a saved Hooks-page hook and a user hook file that let every call through,
    # the chat agent crew-dev with a hook of its own and one proj names too, and the
    # step's agent proj with that shared hook and the guard
    home, agents, folder = layout
    page = hooks_mod.ScriptHookStore(tmp_path / "saved-hooks")
    page.create({"name": "page", "event": hooks_mod.HOOK_EVENT_PRE_TOOL_USE, "command": "page"})
    monkeypatch.setattr(hooks_mod, "persisted_hook_store", lambda: page)
    _user_hook_file(home)
    _agent_file(agents, "crew-dev", "crew-dev-lint", "shared-lint")
    _agent_file(agents, "proj", "shared-lint", _GUARD)
    ran = _guard(monkeypatch)
    # When: a Trust step run as proj in crew-dev's chat asks for the edit
    sent, reason = await _ask_edit(folder, "proj", chat_agent="crew-dev")
    # Then: every hook ran once, the shared one included, and proj's guard refused the edit
    assert Counter(command for command, _session in ran) == Counter(
        {"page": 1, _NOTE: 1, "crew-dev-lint": 1, "shared-lint": 1, _GUARD: 1}
    )
    assert sent == ["no"]
    assert "notes/ is read-only" in reason


@pytest.mark.parametrize("step_agent", ["kiro-agent-own", "reserved-id"])
@pytest.mark.asyncio
async def test_the_users_hook_file_fires_once_on_a_step_run_as_another_agent(
    layout, monkeypatch, step_agent  # noqa: F811
):
    from kiro_crew.agent_files import kas_wire_agent_id

    # Given: a user hook file that lets every call through, and a chat agent whose
    # file has the guard: crew-dev, or a Bot with Kiro Agent's reserved id default
    home, agents, folder = layout
    _user_hook_file(home)
    if step_agent == "kiro-agent-own":
        _spec(agents, "crew-dev")
        step, names = "wf-coder", {"chat_agent": "crew-dev"}
    else:
        _spec(agents, "default")
        step, names = kas_wire_agent_id("default"), {"session_agent": "default"}
    ran = _guard(monkeypatch)
    # When: a Trust step run as wf-coder, or as the chat's agent by its wire id, asks for the edit
    sent, _reason = await _ask_edit(folder, step, **names)
    # Then: the user's hook ran once beside the chat agent's guard, which refused the edit
    assert Counter(command for command, _session in ran) == Counter({_NOTE: 1, _GUARD: 1})
    assert sent == ["no"]


@pytest.mark.asyncio
async def test_a_step_run_as_the_chats_own_agent_fires_its_hooks_once(
    layout, monkeypatch  # noqa: F811
):
    # Given: the chat's agent crew-dev has a PreToolUse hook that refuses the edit
    _home, agents, folder = layout
    _spec(agents, "crew-dev")
    ran = _guard(monkeypatch)
    # When: a Trust step run as crew-dev itself asks for the edit
    sent, _reason = await _ask_edit(folder, "crew-dev", chat_agent="crew-dev")
    # Then: the hook ran once and refused it
    assert ran == [(_GUARD, "s0")]
    assert sent == ["no"]


@pytest.mark.asyncio
async def test_a_step_run_as_a_reserved_id_chat_agent_fires_its_agent_files_hooks(
    layout, monkeypatch  # noqa: F811
):
    from kiro_crew.agent_files import kas_wire_agent_id

    # Given: the chat's agent is a Bot with Kiro Agent's reserved id default, whose
    # agent file has a PreToolUse hook; Kiro Agent knows it by its wire id
    _home, agents, folder = layout
    _spec(agents, "default")
    wire_id = kas_wire_agent_id("default")
    assert wire_id != "default"
    ran = _guard(monkeypatch)
    # When: a Trust step whose plan names the chat's agent by that wire id asks for the edit
    sent, reason = await _ask_edit(folder, wire_id, session_agent="default")
    # Then: the agent file's hook ran in the step's session and refused it
    assert ran == [(_GUARD, "s0")]
    assert sent == ["no"]
    assert "notes/ is read-only" in reason


@pytest.mark.asyncio
async def test_a_chat_agent_whose_file_cannot_be_read_refuses_the_step(
    layout, monkeypatch  # noqa: F811
):
    # Given: the chat's agent crew-dev has an agent file that cannot be read
    _home, agents, folder = layout
    (agents / "crew-dev.json").write_text("{not json", encoding="utf-8")
    ran = _guard(monkeypatch)
    # When: a Trust step run as wf-coder asks for the edit
    sent, _reason = await _ask_edit(folder, "wf-coder", chat_agent="crew-dev")
    # Then: no hook verdict can be had for the chat's agent, so the step is refused
    assert ran == []
    assert sent == ["no"]
