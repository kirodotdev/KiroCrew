"""An agent spec's own PreToolUse guard on a session that shares a runtime.

A task run's sessions, a sub-agent on its parent's runtime and a workflow step placed
on its launching chat's process run on a bare ``AcpSessionProvider``, not the
``AcpProvider`` wrapper. It reports its runtime's backend, so on a backend where Kiro
Crew fires the spec's hooks (KAS) the guard those turns ask refuses a call on exit 2,
as on a session of its own.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import kiro_crew.hooks as hooks_mod
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.agent_sdk import spec_hooks
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CODEX, ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.channel_spec_hooks import SessionSpecGate, pre_tool_refusal
from kiro_crew.hooks import HOOK_EVENT_PRE_TOOL_USE, ScriptHook, ScriptHookResult


@pytest.fixture
def guard(monkeypatch) -> dict:
    """Agent ``a1``'s spec: one PreToolUse guard on every tool; ``exit`` is its exit code."""
    record: dict = {"exit": 2, "runs": []}
    hook = ScriptHook(
        id="spec:a1:preToolUse:0",
        name="guard.sh",
        event=HOOK_EVENT_PRE_TOOL_USE,
        matcher="*",
        command="guard.sh",
        spec_origin="user",
    )

    def fake_spec_read(agent_id, project_dir=None, **_kw):
        return [hook] if agent_id == "a1" else [], [], False

    async def fake_run(hook, context="", hook_event=None, cwd=None, **_kw):
        record["runs"].append((hook.command, (hook_event or {}).get("session_key")))
        return ScriptHookResult(
            hook_id=hook.id, hook_name=hook.name, event=hook.event, exit_code=record["exit"]
        )

    monkeypatch.setattr(spec_hooks, "crew_fired_spec_hooks", fake_spec_read)
    # No standalone user hook files and no Hooks-page store: only the spec's guard runs.
    monkeypatch.setattr(spec_hooks, "user_hook_files", lambda: [])
    monkeypatch.setattr(hooks_mod, "get_global_hook_store", lambda: None)
    monkeypatch.setattr(hooks_mod, "run_script_hook", fake_run)
    return record


def _shared_session(backend: str) -> AcpSessionProvider:
    """A real bare provider over a session of agent ``a1`` on a *backend* runtime."""
    handle = SimpleNamespace(session_id="acp-1", _bound_cwd="/w", kas_projected_agent="a1")
    runtime = SimpleNamespace(acp_backend=backend)
    return AcpSessionProvider(handle, runtime, session_key="task:r1:0")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("backend", "exit_code", "gated", "refused"),
    [
        (ACP_BACKEND_KAS, 2, True, True),
        (ACP_BACKEND_KAS, 0, True, False),
        # codex fires only the spec's observer events and kiro-cli runs the field itself.
        (ACP_BACKEND_CODEX, 2, False, False),
        (ACP_BACKEND_KIRO, 2, False, False),
    ],
)
async def test_a_shared_runtime_session_asks_its_agents_spec_guard(
    guard, backend, exit_code, gated, refused
):
    guard["exit"] = exit_code
    provider = _shared_session(backend)
    event = SimpleNamespace(title="Running: echo hi", tool_name="shell", tool_input={})
    spec = await spec_hooks.turn_spec_hooks(provider, "a1")
    reason = await pre_tool_refusal(spec, provider, event, "task:r1:0")
    assert SessionSpecGate(provider, "task:r1:0").gated is gated
    assert (reason is not None) is refused
    assert guard["runs"] == ([("guard.sh", "task:r1:0")] if gated else [])
