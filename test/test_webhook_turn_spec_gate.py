"""An agent spec's own PreToolUse guard on a webhook agent turn.

On a backend where Kiro Crew, not the harness, fires the agent spec's ``hooks`` (KAS), a
webhook turn (``dashboard.handlers.hooks._run_hook_inner``) answers its own permission
requests with nobody watching: it approves what the Hooks-page gate auto-approves (a
read-only call, a hook rule). It asks ``channel_spec_hooks.SessionSpecGate`` first, so a
guard that exits 2 stops the call before that approval, as on the other unattended turns.
"""

from __future__ import annotations

import asyncio

import pytest

import kiro_crew.dashboard.handlers as handlers_pkg
import kiro_crew.hooks as hooks_mod
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_TEXT_CHUNK,
    AcpEvent,
    TurnUsage,
)
from kiro_crew.agent_sdk import spec_hooks
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.dashboard.handlers import usage
from kiro_crew.dashboard.handlers.hooks import _run_hook_inner
from kiro_crew.hooks import (
    HOOK_EVENT_PRE_TOOL_USE,
    TOOL_AUTO_APPROVE,
    ScriptHook,
    ScriptHookResult,
    ToolHookResult,
)
from kiro_crew.testing.wait import finished

_KEY = "hook:test:spec"


class _Session:
    """A webhook session on *backend* whose agent asks to run one tool."""

    def __init__(self, backend: str) -> None:
        self.capabilities = capabilities_for(backend)
        self._agent = "a1"
        self._model = "claude-test"
        self.session_id = "acp-1"
        self.approved: list[str] = []
        self.rejected: list[str] = []

    async def stream(self, _message: str):
        yield AcpEvent(
            kind=EVENT_PERMISSION_REQUEST, title="Run a tool", tool_kind="execute", request_id="rq1"
        )
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="done")
        yield AcpEvent(kind=EVENT_COMPLETE, usage=TurnUsage(duration_ms=0, credits=1.0))

    async def approve_tool(self, request_id, *, always: bool = False) -> bool:
        self.approved.append(request_id)
        return True

    async def reject_tool(self, request_id) -> None:
        self.rejected.append(request_id)


class _Sessions:
    def __init__(self, session: _Session) -> None:
        self._session = session

    async def get_or_create(self, _key: str, agent: str | None = None):
        return (self._session, False, False)

    def record_success(self, _key: str) -> None:
        pass


class _AutoApproveGate:
    """The Hooks-page gate's verdict for a call it auto-approves (a read-only call)."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    def on_tool_call(self, title: str, **_kw) -> ToolHookResult:
        self.asked.append(title)
        return ToolHookResult(action=TOOL_AUTO_APPROVE)


class _State:
    def __init__(self, session: _Session, gate: _AutoApproveGate) -> None:
        self.sessions = _Sessions(session)
        self.context_builder = type("_Builder", (), {"hooks": gate})()


class _Sel:
    def __init__(self) -> None:
        self.rows: list[dict] = []

    def log_tool_invocation(self, **kwargs) -> None:
        self.rows.append(kwargs)

    def __getattr__(self, _name):
        return lambda *a, **k: None


@pytest.fixture
def guard(monkeypatch) -> dict:
    """Agent ``a1``'s spec: one PreToolUse guard on every tool; ``exit`` is its exit code.

    The spec read always returns the guard, so whether Crew asks it on a backend is
    decided by the code under test, never by this fixture.
    """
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

    monkeypatch.setattr(spec_hooks, "turn_spec_hooks", fake_turn_spec_hooks)
    monkeypatch.setattr(hooks_mod, "run_script_hook", fake_run)
    monkeypatch.setattr(usage, "_write_token_record", lambda _record, _now: None)
    return record


def _run(monkeypatch, backend: str) -> tuple[_Session, _Sel, _AutoApproveGate]:
    sel = _Sel()
    monkeypatch.setattr(handlers_pkg, "sel", lambda: sel)
    session, gate = _Session(backend), _AutoApproveGate()
    turn = _run_hook_inner(_State(session, gate), _KEY, "go", None)
    assert asyncio.run(finished(turn, "the webhook turn")) == "done"
    return session, sel, gate


def test_kas_guard_exit_2_refuses_the_call_the_gate_would_approve(monkeypatch, guard):
    session, sel, gate = _run(monkeypatch, ACP_BACKEND_KAS)

    assert guard["runs"] == [("guard.sh", _KEY)]
    assert guard["agents"] == ["a1"]
    assert session.rejected == ["rq1"]
    assert session.approved == []
    assert gate.asked == []
    [row] = [r for r in sel.rows if r.get("outcome") == "denied"]
    assert row["error"] == "spec_hook"
    assert row["metadata"] == {"mechanism": "spec_hook"}
    assert row["source"] == "webhook"


def test_kas_guard_exit_0_leaves_the_call_to_the_gate(monkeypatch, guard):
    guard["exit"] = 0
    session, sel, gate = _run(monkeypatch, ACP_BACKEND_KAS)

    assert guard["runs"] == [("guard.sh", _KEY)]
    assert gate.asked == ["Run a tool"]
    assert session.approved == ["rq1"]
    assert session.rejected == []
    assert not [r for r in sel.rows if r.get("outcome") == "denied"]


def test_kiro_cli_runs_the_guard_itself(monkeypatch, guard):
    session, _sel, _gate = _run(monkeypatch, ACP_BACKEND_KIRO)

    assert guard["runs"] == []
    assert session.approved == ["rq1"]
