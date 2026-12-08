"""A step run as another agent than its chat's also meets the chat agent's PreToolUse hooks.

The chat's own turn fires its agent file's PreToolUse hooks on every call. A
workflow step whose plan names another agent fires that agent's hooks and the
chat agent's too, in one fire, and either block refuses, as the gate and the held
rules already judge the call as both agents. The Hooks page's hooks and the user's
``~/.kiro/hooks`` files still fire once. The chat's agent is the one its Kiro Agent
session runs (``kas_projected_agent``), or the chat's own agent when the session
names none.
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


@pytest.mark.asyncio
async def test_either_agents_hook_refuses_and_the_shared_hooks_fire_once(
    layout, monkeypatch  # noqa: F811
):
    # Given: a user hook file that lets every call through, the chat agent crew-dev
    # with a hook that lets it through too, and the step's agent proj with the guard
    home, agents, folder = layout
    document = {
        "name": "note",
        "trigger": "PreToolUse",
        "matcher": "*",
        "action": {"type": "command", "command": _NOTE},
    }
    (home / ".kiro" / "hooks" / "note.json").write_text(
        json.dumps({"version": "v1", "hooks": [document]}), encoding="utf-8"
    )
    hooks = {"preToolUse": [{"matcher": "*", "command": _NOTE}]}
    (agents / "crew-dev.json").write_text(
        json.dumps({"name": "crew-dev", "prompt": "p", "hooks": hooks}), encoding="utf-8"
    )
    _spec(agents, "proj")
    ran = _guard(monkeypatch)
    # When: a Trust step run as proj in crew-dev's chat asks for the edit
    sent, reason = await _ask_edit(folder, "proj", chat_agent="crew-dev")
    # Then: each hook ran once, the user's file, crew-dev's and proj's, and proj's refused it
    assert Counter(command for command, _session in ran) == Counter(
        {_NOTE: 2, _GUARD: 1}
    ), "the user's hook and crew-dev's hook once each, proj's guard once"
    assert sent == ["no"]
    assert "notes/ is read-only" in reason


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
