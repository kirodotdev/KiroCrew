"""An agent spec's own PreToolUse guard on an eval scenario turn.

On a backend where Kiro Crew, not the harness, fires the agent spec's ``hooks`` (KAS,
goose, opencode, strands),
``kirocrew eval`` answers each scenario turn's permission requests itself
(``EvalRunner._run_turn``) and approves a call its read-only list names: KAS's grep with a
path, a strands ``web_search``. It asks ``channel_spec_hooks.SessionSpecGate`` first, so a
guard that exits 2 stops the call before the harness approves it, as on the other
unattended turns.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import MagicMock

import pytest

import kiro_crew.hooks as hooks_mod
from kiro_crew.agent_sdk import spec_hooks
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS, ACP_BACKEND_KIRO, ACP_BACKEND_STRANDS
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.eval import runner as runner_mod
from kiro_crew.eval.runner import EvalRunner
from kiro_crew.eval.scenario import Turn
from kiro_crew.hooks import HOOK_EVENT_PRE_TOOL_USE, ScriptHook, ScriptHookResult
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_PERMISSION_REQUEST, LLMEvent

#: Each backend's permission request for a call the harness approves, as that backend titles it.
_CALLS = {
    ACP_BACKEND_KAS: ("Grep Search", "grep_search", {"pattern": "hello", "path": "."}),
    ACP_BACKEND_STRANDS: ("web_search", "web_search", {"query": "hello"}),
    ACP_BACKEND_KIRO: ("read_file", "read_file", {"path": "."}),
}


class _Session:
    """An eval session on *backend* whose agent asks for one call the harness approves.

    It reports its backend's capabilities, as the provider ``kirocrew eval`` builds does.
    """

    supports_refusal_steer = True

    def __init__(self, backend: str) -> None:
        self.capabilities = capabilities_for(backend)
        self._call = _CALLS[backend]
        self._agent = "a1"
        self.session_id = "acp-1"
        self.cwd = "/w"
        self.approved: list[str] = []
        self.rejected: list[str] = []
        self.steered: list[str] = []

    async def stream(self, message, **_kw):
        title, tool_name, params = self._call
        yield LLMEvent(
            kind=EVENT_PERMISSION_REQUEST,
            request_id="rq1",
            title=title,
            tool_name=tool_name,
            mcp_identity_trusted=True,
            tool_input=json.dumps(params),
        )
        yield LLMEvent(kind=EVENT_COMPLETE)

    async def steer(self, message: str, *, origin: str = "user") -> bool:
        self.steered.append(message)
        return True

    async def approve_tool(self, request_id, **_kw):
        self.approved.append(request_id)
        return True

    async def reject_tool(self, request_id):
        self.rejected.append(request_id)


@pytest.fixture
def guard(monkeypatch) -> dict:
    """Agent ``a1``'s spec: one PreToolUse guard on every tool; ``exit`` is its exit code.

    The spec read always returns the guard, so whether Crew asks it on a backend is
    decided by the code under test, never by this fixture.
    """
    record: dict = {"exit": 2, "runs": [], "agents": [], "gate": 0}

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

    def fake_refusal_for(event, **_kw):
        # The permission gate reads the live config; it allows the call here.
        record["gate"] += 1
        return None

    monkeypatch.setattr(spec_hooks, "turn_spec_hooks", fake_turn_spec_hooks)
    monkeypatch.setattr(hooks_mod, "run_script_hook", fake_run)
    # No Hooks-page store in this process: only the spec's own guard may run.
    monkeypatch.setattr(hooks_mod, "get_global_hook_store", lambda: None)
    monkeypatch.setattr(runner_mod, "refusal_for", fake_refusal_for)
    return record


@pytest.mark.parametrize(
    ("backend", "exit_code", "refused", "runs"),
    [
        (ACP_BACKEND_KAS, 2, True, 1),
        (ACP_BACKEND_KAS, 0, False, 1),
        (ACP_BACKEND_STRANDS, 2, True, 1),
        (ACP_BACKEND_STRANDS, 0, False, 1),
        (ACP_BACKEND_KIRO, 2, False, 0),
    ],
)
def test_an_eval_turn_asks_its_agents_spec_guard(
    guard, monkeypatch, backend, exit_code, refused, runs
):
    guard["exit"] = exit_code
    fake_sel = MagicMock()
    monkeypatch.setattr(runner_mod, "sel", lambda: fake_sel)
    session = _Session(backend)
    runner = EvalRunner(provider_factory=lambda key, **kw: session)
    asyncio.run(runner._run_turn(session, Turn(user="go"), "eval_s1"))
    # Exit 2 refuses the call before the harness approves it; exit 0 lets it run as
    # before; kiro-cli runs the spec's hooks itself, so Crew never asks them.
    assert (session.rejected, session.approved) == ((["rq1"], []) if refused else ([], ["rq1"]))
    assert guard["runs"] == [("guard.sh", "eval_s1")] * runs
    assert guard["agents"] == ["a1"] * runs
    # A refused call is not judged again by the permission gate.
    assert guard["gate"] == (0 if refused else 1)
    rows = [c.kwargs for c in fake_sel.log_tool_invocation.call_args_list]
    spec_rows = [(r["outcome"], r["error"]) for r in rows if r.get("error") == "spec_hook"]
    assert spec_rows == [("rejected_hook_deny", "spec_hook")] * refused
    assert len(session.steered) == int(refused)
