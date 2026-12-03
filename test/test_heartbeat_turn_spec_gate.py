"""The PreToolUse guards a heartbeat task's turn asks before the heartbeat allowlist.

On a backend where Kiro Crew, not the harness, fires the agent spec's ``hooks`` (KAS,
goose, opencode, strands; on KAS the user's ``~/.kiro/hooks`` files with them), a
heartbeat task's turn asks those PreToolUse hooks (``channel_spec_hooks.SessionSpecGate``)
before the heartbeat allowlist (``_heartbeat_approval``) once the heartbeat key's
governance lets a script hook run: a profile bound to the ``heartbeat`` surface that
enables ``capabilities.script_hooks``. With none (the default) no hook can run on that
key, so the allowlist decides as it does without hooks.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest
from governance_chokepoints_helpers import _isolate  # noqa: F401 (autouse)
from governance_chokepoints_helpers import _install

import kiro_crew.hooks as hooks_mod
import kiro_crew.sel as sel_mod
from kiro_crew.acp.types import AcpEvent
from kiro_crew.agent_sdk import spec_hooks
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS, ACP_BACKEND_KIRO, ACP_BACKEND_STRANDS
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.hooks import (
    HOOK_EVENT_PRE_TOOL_USE,
    HookManager,
    HooksConfig,
    ScriptHook,
    ScriptHookResult,
)
from kiro_crew.platform import governance_profiles as gp
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_PERMISSION_REQUEST
from kiro_crew.session import HEARTBEAT_KEY

_AGENT = "kirocrew-heartbeat"


class _Session:
    """A heartbeat session on *backend* whose agent asks to run one core read."""

    def __init__(self, backend: str, cwd: str = "/w") -> None:
        self.capabilities = capabilities_for(backend)
        self._agent = _AGENT
        self.session_id = "acp-1"
        self.cwd = cwd
        self.approved: list[str] = []
        self.rejected: list[str] = []

    async def stream(self, message, **_kw):
        yield AcpEvent(
            kind=EVENT_PERMISSION_REQUEST,
            request_id="rq1",
            title="local_knowledge_search",
            tool_name="local_knowledge_search",
            mcp_server_name="kirocrew-core",
            mcp_identity_trusted=True,
        )
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    async def approve_tool(self, request_id, **_kw):
        self.approved.append(request_id)
        return True

    async def reject_tool(self, request_id):
        self.rejected.append(request_id)


def _heartbeat_profile(script_hooks: dict) -> None:
    """Bind a governance profile to the heartbeat surface, as an operator would."""
    assert gp._PROFILES_DIR is not None
    (gp._PROFILES_DIR / "heartbeat.json").write_text(
        json.dumps(
            {
                "name": "heartbeat",
                "bind": {"type": "surface", "id": "heartbeat"},
                "capabilities": {"script_hooks": script_hooks},
            }
        ),
        encoding="utf-8",
    )
    gp.reset_store()


def _guard_hook() -> ScriptHook:
    return ScriptHook(
        id="spec:guard:preToolUse:0",
        name="guard.sh",
        event=HOOK_EVENT_PRE_TOOL_USE,
        matcher="*",
        command="guard.sh",
        spec_origin="user",
    )


@pytest.fixture
def quiet(monkeypatch) -> dict:
    """No governance ceiling, no Hooks-page store and no security log; records each spawn.

    ``exit`` is what a spawn of a hook answers.
    """
    record: dict = {"exit": 2, "runs": [], "agents": []}

    async def fake_run(hook, context="", hook_event=None, cwd=None, **_kw):
        record["runs"].append((hook.command, (hook_event or {}).get("session_key")))
        return ScriptHookResult(
            hook_id=hook.id, hook_name=hook.name, event=hook.event, exit_code=record["exit"]
        )

    class _Sel:
        def __getattr__(self, _name):
            return lambda *a, **k: None

    _install(None)
    record["fake_run"] = fake_run
    # No Hooks-page store in this process: only the session's own guards may run.
    monkeypatch.setattr(hooks_mod, "get_global_hook_store", lambda: None)
    monkeypatch.setattr(sel_mod, "sel", lambda: _Sel())
    # The hook runner's governance audit reads the name ``kiro_crew.hooks`` bound.
    monkeypatch.setattr(hooks_mod, "sel", lambda: _Sel())
    return record


@pytest.fixture
def guard(quiet, monkeypatch) -> dict:
    """The session's spec hands one guard, whose spawn answers ``exit``."""

    async def fake_turn_spec_hooks(provider, agent, **_kw):
        quiet["agents"].append(agent)
        return spec_hooks.TurnSpecHooks([_guard_hook()], "/w", False, True)

    monkeypatch.setattr(spec_hooks, "turn_spec_hooks", fake_turn_spec_hooks)
    monkeypatch.setattr(hooks_mod, "run_script_hook", quiet["fake_run"])
    return quiet


async def _run_task(session: _Session):
    """One heartbeat task on *session*; ``_heartbeat_approval`` stands for the allowlist."""
    from test_heartbeat_task_timeout import _capture_task, _make_orchestrator

    orch, sessions = _make_orchestrator()
    sessions.get_or_create = AsyncMock(return_value=(session, False, False))
    # The gateway's own hooks, as the heartbeat scopes them: no rule settles the call.
    orch.ctx_builder.hooks = HookManager(HooksConfig())
    on_task = await _capture_task(orch)
    await on_task("check the build", "")
    return orch._heartbeat_approval


@pytest.mark.asyncio
async def test_with_no_heartbeat_profile_no_guard_is_asked(guard):
    # The default install: no profile on the heartbeat surface, so its key runs no
    # script hook and the allowlist decides, exactly as without hooks.
    session = _Session(ACP_BACKEND_KAS)
    approver = await _run_task(session)
    assert (session.rejected, session.approved) == ([], ["rq1"])
    assert (guard["agents"], guard["runs"]) == ([], [])
    assert approver.await_count == 1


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
async def test_a_heartbeat_task_asks_its_sessions_guard(guard, backend, exit_code, refused, runs):
    _heartbeat_profile({"enabled": True})
    guard["exit"] = exit_code
    session = _Session(backend)
    approver = await _run_task(session)
    # Exit 2 refuses the call before the allowlist approves it; exit 0 lets it be
    # approved as before; kiro-cli runs the spec's hooks itself, so Crew never does.
    assert (session.rejected, session.approved) == ((["rq1"], []) if refused else ([], ["rq1"]))
    assert guard["runs"] == [("guard.sh", HEARTBEAT_KEY)] * runs
    assert guard["agents"] == [_AGENT] * runs
    assert approver.await_count == int(not refused)


@pytest.mark.asyncio
async def test_a_guard_the_heartbeat_profile_does_not_list_refuses_the_call(quiet, monkeypatch):
    # The profile lets only another hook run: the real spawn refuses this guard before
    # running it, and the covered call fails closed, as on every other gated turn.
    _heartbeat_profile(
        {"enabled": True, "scopes": {"hooks": {"mode": "allow", "allow": ["other/PreToolUse/1"]}}}
    )

    async def one_guard(provider, agent, **_kw):
        return spec_hooks.TurnSpecHooks([_guard_hook()], "/w", False, True)

    monkeypatch.setattr(spec_hooks, "turn_spec_hooks", one_guard)
    session = _Session(ACP_BACKEND_KAS)
    approver = await _run_task(session)
    assert (session.rejected, session.approved) == (["rq1"], [])
    assert approver.await_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("with_file", [True, False])
async def test_a_kas_heartbeat_task_runs_the_users_hook_file_guard(
    quiet, tmp_path, monkeypatch, with_file
):
    """The real spec read: the derived heartbeat spec, and the user's hook file on KAS."""
    from test_kas_user_hook_files import _point_hooks_dir, _write_user_hook

    import kiro_crew.config.paths as paths_mod
    from kiro_crew import agent
    from kiro_crew.agent_files import AGENT_FILENAME

    monkeypatch.setattr(hooks_mod, "run_script_hook", quiet["fake_run"])
    _heartbeat_profile({"enabled": True})
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    monkeypatch.setattr(agent, "kiro_agents_dir_path", lambda: agents_dir)
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: agents_dir)
    default = {
        "name": "kirocrew",
        "prompt": "the default prompt",
        "tools": ["@kirocrew-core"],
        "mcpServers": {
            "kirocrew-core": {
                "command": "kirocrew-mcp",
                "args": ["core"],
                "autoApprove": ["local_knowledge_search"],
            }
        },
    }
    (agents_dir / AGENT_FILENAME).write_text(json.dumps(default), encoding="utf-8")
    # The heartbeat spec as the product derives it from the default one.
    agent._install_heartbeat_agent()
    home = tmp_path / "home"
    _point_hooks_dir(monkeypatch, home)
    if with_file:
        _write_user_hook(
            home,
            "guard.json",
            [
                {
                    "name": "guard",
                    "trigger": "PreToolUse",
                    "action": {"type": "command", "command": "guard.sh"},
                }
            ],
        )
    session = _Session(ACP_BACKEND_KAS, cwd=str(tmp_path))
    approver = await _run_task(session)
    if with_file:
        # The user's file guard runs once for the heartbeat key and refuses the call.
        assert quiet["runs"] == [("guard.sh", HEARTBEAT_KEY)]
        assert (session.rejected, session.approved) == (["rq1"], [])
        assert approver.await_count == 0
    else:
        # No guard: the derived spec reads clean and the allowlist approves, as before.
        assert quiet["runs"] == []
        assert (session.rejected, session.approved) == ([], ["rq1"])
        assert approver.await_count == 1
