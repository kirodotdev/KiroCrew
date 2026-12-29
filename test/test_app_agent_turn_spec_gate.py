"""An agent spec's own PreToolUse guard on an app's agent turn (``ctx.turns.run``).

On a backend where Kiro Crew, not the harness, fires the agent spec's ``hooks`` (KAS,
goose, opencode, strands), an app turn runs through ``stream_and_collect`` under the hook gate and the owner's
app approval prompt, which under the gateway's ``auto`` mode approves a call of the
app's own agent without asking. The turn asks the spec's PreToolUse hooks first
(``channel_spec_hooks.SessionSpecGate``), so a guard that exits 2 stops the call
before any approval.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

import kiro_crew.hooks as hooks_mod
import kiro_crew.sel as sel_mod
from kiro_crew.acp.types import AcpEvent
from kiro_crew.agent_sdk import spec_hooks
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS, ACP_BACKEND_KIRO, ACP_BACKEND_STRANDS
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.apps import agent_turn_sdk
from kiro_crew.apps.agent_turn_sdk import AgentTurnSDK
from kiro_crew.hooks import HOOK_EVENT_PRE_TOOL_USE, ScriptHook, ScriptHookResult
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_PERMISSION_REQUEST
from kiro_crew.shared_crew import turn_gate

APP = "notes"
_KEY = f"{APP}-s1"


class _Session:
    """An app session on *backend* whose agent ``a1`` asks to run one shell command."""

    def __init__(self, backend: str) -> None:
        self.capabilities = capabilities_for(backend)
        self._agent = "a1"
        self.session_id = "acp-1"
        self.cwd = "/w"
        self.approved: list[str] = []
        self.rejected: list[str] = []

    async def stream(self, message, **_kw):
        yield AcpEvent(kind=EVENT_PERMISSION_REQUEST, request_id="rq1", title="Running: echo hi")
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    async def approve_tool(self, request_id, **_kw):
        self.approved.append(request_id)
        return True

    async def reject_tool(self, request_id):
        self.rejected.append(request_id)


class _Manager:
    """The session manager: one live session, recorded as running ``a1``."""

    def __init__(self, session: _Session) -> None:
        self.session = session

    async def get_or_create(self, key, agent=None, **_kw):
        return self.session, True, False

    def get_agent(self, key):
        return "a1"

    def release(self, key):
        pass


@pytest.fixture
def guard(monkeypatch) -> dict:
    """Agent ``a1``'s spec: one PreToolUse guard on every tool; ``exit`` is its exit code."""
    record: dict = {"exit": 2, "runs": [], "agents": []}

    async def fake_turn_spec_hooks(provider, agent, **_kw):
        record["agents"].append(agent)
        hook = ScriptHook(
            id="spec:a1:preToolUse:0",
            name="guard.sh",
            event=HOOK_EVENT_PRE_TOOL_USE,
            matcher="*",
            command="guard.sh",
            spec_origin="user",
        )
        return spec_hooks.TurnSpecHooks([hook], "/w", False, True)

    async def fake_run(hook, context="", hook_event=None, cwd=None, **_kw):
        record["runs"].append((hook.command, (hook_event or {}).get("session_key")))
        return ScriptHookResult(
            hook_id=hook.id, hook_name=hook.name, event=hook.event, exit_code=record["exit"]
        )

    async def admitted(work, **_kw):
        return await work

    class _Sel:
        def __getattr__(self, _name):
            return lambda *a, **k: None

    monkeypatch.setattr(spec_hooks, "turn_spec_hooks", fake_turn_spec_hooks)
    monkeypatch.setattr(hooks_mod, "run_script_hook", fake_run)
    # No Hooks-page store in this process: only the spec's own guard may run.
    monkeypatch.setattr(hooks_mod, "get_global_hook_store", lambda: None)
    monkeypatch.setattr(sel_mod, "sel", lambda: _Sel())
    monkeypatch.setattr(turn_gate, "run_admitted_or_raise", admitted)
    # The app's spawn ceiling permits ``a1``, one of its own agents.
    monkeypatch.setattr(agent_turn_sdk, "_spawn_denial", lambda key, agent, app: ("a1", None))
    monkeypatch.setattr(agent_turn_sdk, "_is_own_agent", lambda app, agent: True)
    # A new conversation: no session-map entry names an owner for the key.
    monkeypatch.setattr(agent_turn_sdk, "_entry_owner", lambda sessions, key: None)
    monkeypatch.setattr(agent_turn_sdk, "_own_agent_by_session", {})
    # The launch of the registered spec (the launch copy, the claimed-session check)
    # has its own file, ``test_app_agent_turn_launch.py``.
    monkeypatch.setattr(agent_turn_sdk, "_launch_plan", lambda _app, _agent, _backend: (None, ""))
    monkeypatch.setattr(agent_turn_sdk, "_turn_backend", AsyncMock(return_value=None))
    monkeypatch.setattr(agent_turn_sdk, "_claim_refusal", lambda app, provider, copy: None)
    return record


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("backend", "exit_code", "refused", "runs"),
    [
        (ACP_BACKEND_KAS, 2, True, 1),
        (ACP_BACKEND_KAS, 0, False, 1),
        (ACP_BACKEND_STRANDS, 2, True, 1),
        (ACP_BACKEND_KIRO, 2, False, 0),
    ],
)
async def test_an_app_turn_asks_its_agents_spec_guard(
    guard, monkeypatch, backend, exit_code, refused, runs
):
    guard["exit"] = exit_code
    session = _Session(backend)
    # The owner's app approval prompt, which under ``auto`` approves an own agent's call.
    approver = AsyncMock(return_value=True)
    monkeypatch.setattr(agent_turn_sdk, "_turn_approver", lambda app, own_agent=False: approver)
    sdk = AgentTurnSDK(APP, lambda: _Manager(session), lambda: None)
    await sdk.run(_KEY, "go")
    # Exit 2 refuses the call before anyone approves it; exit 0 lets it run as
    # before; kiro-cli runs the spec's hooks itself, so Crew never does.
    assert (session.rejected, session.approved) == ((["rq1"], []) if refused else ([], ["rq1"]))
    assert guard["runs"] == [("guard.sh", _KEY)] * runs
    assert guard["agents"] == ["a1"] * runs
    assert approver.await_count == int(not refused)
