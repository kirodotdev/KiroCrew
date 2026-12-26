"""A workflow step is judged under the session key its chat's own turn is judged under.

The chat turn hands its tool gate, a moved Bot's held rules and the PreToolUse hooks
the key its turns run on (``effective_session_key``: ``dashboard:<slot>``, or the
channel's own key for a chat linked to a channel), never the bare slot name. The
dashboard's identity reader gives the router that key with the chat's agent and app,
read when the step asks, and the step gate judges the call under it, so a profile,
a held rule or a scoped hook bound to the chat's surface or session reaches its
steps as it reaches its own calls.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from kas_workflow_helpers import FakeRuntime, make_router, name_chat_session
from test_kas_workflows_step_gate import (
    _SHELL_FRAME,
    _SHELL_REQ,
    _ask_framed,
    _no_name_refusal,
    _sent,
)

from kiro_crew.dashboard.chat_runner import _kas_step_identity_reader
from kiro_crew.dashboard.chat_utils_slots import effective_session_key
from kiro_crew.kas_workflows import wire
from kiro_crew.testing.wait import async_wait_until


def _slot(linked: str = "") -> SimpleNamespace:
    """Chat ``chat-1`` with no agent and no app, linked to *linked* when given."""
    return SimpleNamespace(key="chat-1", agent="", _app="", linked_session_key=linked)


async def _ask(slot: SimpleNamespace) -> tuple[list[str | None], list[dict[str, Any]], Any, Any]:
    """A Trust step of ``chat-1``'s run asks to run ``make build``, through the real gate.

    Returns what was sent, the audit rows, the router and the step's process, which
    must outlive the check of a held request (a held request of a dead process is
    dropped).
    """
    audits: list[dict[str, Any]] = []
    router = make_router(
        audit=lambda **kw: audits.append(kw), identity=None, name_grant=_no_name_refusal
    )
    name_chat_session(router)
    router.note_chat_session(
        "chat-1",
        None,
        mode=lambda _: ("trust", "trust"),
        identity=_kas_step_identity_reader(slot),
    )
    rt = FakeRuntime()
    sink = router.sink_for(rt)
    tree = [{"type": "step", "id": "a", "label": "Do"}]
    sink.on_notification(
        wire.NOTIFY_RUN_START,
        {"workflowId": "w0", "parentSessionId": "acp-parent", "nodeTree": tree},
    )
    sink.on_notification(
        wire.NOTIFY_NODE_START,
        {"workflowId": "w0", "nodeId": "a", "type": "step", "sessionId": "s0"},
    )
    await _ask_framed(sink, 1, _SHELL_FRAME, _SHELL_REQ)
    await async_wait_until(lambda: rt.responses or router.approvals())
    return _sent(rt), audits, router, rt


def _chat_event() -> Any:
    from kiro_crew.kas_workflows.step_identity import StepToolCalls

    calls = StepToolCalls()
    calls.observe("s0", _SHELL_FRAME)
    event, why = calls.event_for(_SHELL_REQ)
    assert why is None
    return event


@pytest.fixture
def surface_profile(tmp_path, monkeypatch):
    """Writes a profile bound to one surface that allows only reads."""
    from kiro_crew.platform import governance_profiles as gp

    monkeypatch.setattr(gp, "_PROFILES_DIR", tmp_path)

    def write(surface: str) -> None:
        body = {
            "name": "reads-only",
            "bind": {"type": "surface", "id": surface},
            "tools": {"mode": "allow", "allow": ["read"]},
        }
        (tmp_path / "reads-only.json").write_text(json.dumps(body), encoding="utf-8")
        gp.reset_store()

    yield write
    gp.reset_store()


@pytest.mark.parametrize(
    "linked, surface",
    [("", "dashboard"), ("discord:crew-dev:thread-1", "discord")],
    ids=["dashboard-chat", "discord-linked-chat"],
)
@pytest.mark.asyncio
async def test_a_profile_bound_to_the_chats_surface_refuses_its_step_as_it_refuses_the_chat(
    surface_profile, linked, surface
):
    from kiro_crew.permission_floor import refusal_for

    # Given: a profile bound to the chat's own surface that allows only reads
    slot = _slot(linked)
    surface_profile(surface)
    chat = refusal_for(
        _chat_event(),
        session_key=effective_session_key(slot),
        agent="",
        app="",
        security_only=False,
    )
    assert chat and "governance" in chat, "the chat's own make build is refused"
    # When: a step of the chat's run asks for the same call under Trust
    sent, audits, _router, _rt = await _ask(slot)
    # Then: the step is refused for the same reason
    assert sent == ["no"]
    assert audits[-1]["outcome"] == "auto_rejected"
    assert audits[-1]["metadata"]["reason"] == f"tool gate: {chat}"


@pytest.mark.asyncio
async def test_a_held_rule_found_by_the_chats_session_holds_its_step(tmp_path, monkeypatch):
    import kiro_crew.config.paths as paths_mod
    from kiro_crew import execution_context

    # Given: the Bot the chat's session was admitted as has a held rule on shell calls
    mates = tmp_path / "home" / "mates" / "agents"
    mates.mkdir(parents=True)
    monkeypatch.setattr(paths_mod, "kiro_home", lambda: tmp_path / "home")
    rules = [{"text": "ask before a shell command", "capability": "shell"}]
    (mates.parent / "migrated.json").write_text(
        json.dumps({"held_rules": {"zxc": {"member_id": "m1", "rules": rules}}})
    )
    slot = _slot()
    key = effective_session_key(slot)

    def _admitted(session_key: str) -> Any:
        return SimpleNamespace(member_id="m1") if session_key == key else None

    monkeypatch.setattr(execution_context, "read_session_execution", _admitted)
    monkeypatch.setattr(execution_context, "read_vouched_session_execution", lambda _k: None)
    # When: a step of the chat's run asks for a shell call under Trust
    sent, _audits, router, _rt = await _ask(slot)
    # Then: it waits for a person, as the chat's own shell call does
    assert sent == []
    assert len(router.approvals()) == 1


@pytest.mark.asyncio
async def test_a_hook_scoped_to_the_chats_folder_fires_for_its_step(tmp_path, monkeypatch):
    from kiro_crew import hook_scope
    from kiro_crew import hooks as hooks_mod

    # Given: a Hooks-page PreToolUse hook scoped to the chat's folder, which blocks
    folder = Path(os.path.realpath(tmp_path)) / "project"
    folder.mkdir()
    store = hooks_mod.ScriptHookStore(tmp_path / "hooks")
    store.create(
        {
            "name": "guard",
            "event": hooks_mod.HOOK_EVENT_PRE_TOOL_USE,
            "command": "guard",
            "scope_folder": str(folder),
        }
    )
    slot = _slot()
    key = effective_session_key(slot)
    ran: list[str | None] = []

    async def _run(hook, _context="", hook_event=None, **_kw):
        ran.append((hook_event or {}).get("session_key"))
        return hooks_mod.ScriptHookResult(
            hook_id=hook.id, hook_name=hook.name, event=hook.event, stderr="no", exit_code=2
        )

    monkeypatch.setattr(hooks_mod, "persisted_hook_store", lambda: store)
    monkeypatch.setattr(hooks_mod, "run_script_hook", _run)
    # The dashboard's lookup answers a folder for the key the chat's turns run on.
    hook_scope.set_project_resolver(lambda k: str(folder) if k == key else None)
    try:
        # When: a step of the chat's run asks for a shell call under Trust
        sent, audits, _router, _rt = await _ask(slot)
    finally:
        hook_scope.set_project_resolver(None)
    # Then: the hook fired under the chat's session key and its block refused the step
    assert ran == [key]
    assert sent == ["no"]
    assert audits[-1]["metadata"]["reason"].startswith("tool gate: PreToolUse hook: ")
