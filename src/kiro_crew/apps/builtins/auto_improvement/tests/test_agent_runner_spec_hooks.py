"""The unattended runner asks the running agent's spec PreToolUse hooks before it approves.

On a backend where Kiro Crew, not the harness, fires the agent spec's ``hooks``
(``capabilities_of(provider).crew_fires_spec_hooks``: KAS, goose, opencode, strands; on
KAS the user's ``~/.kiro/hooks/*.json`` files with them), the other unattended turns ask
``channel_spec_hooks``'s gate on each permission request. ``SessionAgentRunner._run_async``
asks it first too: a guard that exits 2 refuses the call before the governance gate, the
shell denylist and the approval. With no guard every request is approved as before, also
when the provider factory takes no agent, and on kiro-cli, whose harness runs the spec's
hooks itself, no spec is read.

The spec and the hook files are real files read by the real reader; only the hook's
spawn is stubbed, answering the exit code a test sets.
"""

from __future__ import annotations

import inspect
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import kiro_crew.agent as agent_mod
import kiro_crew.config.paths as paths_mod
import kiro_crew.hooks as hooks_mod
from kiro_crew import channel_spec_hooks
from kiro_crew.agent_sdk import spec_hooks
from kiro_crew.agent_sdk.backends import ACP_BACKEND_GOOSE, ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.apps.builtins.auto_improvement.spine import agent_runner as R
from kiro_crew.hooks import ScriptHookResult
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_PERMISSION_REQUEST, LLMEvent

_AGENT = "auto-improvement-discovery"
_GUARD = "guard"


class _Session:
    """A session on *backend* whose agent asks to run one harmless shell command."""

    supports_refusal_steer = True

    def __init__(self, backend: str, agent: str, cwd: str) -> None:
        self.capabilities = capabilities_for(backend)
        self._agent = agent
        self.session_id = "acp-1"
        self.cwd = cwd
        self.approved: list[str] = []
        self.rejected: list[str] = []
        self.steered: list[str] = []

    async def start(self) -> None:
        pass

    async def shutdown(self) -> None:
        pass

    async def stream(self, message, **_kw):
        yield LLMEvent(
            kind=EVENT_PERMISSION_REQUEST,
            request_id="r1",
            title="Running: echo marker",
            tool_kind="execute_bash",
            tool_name="execute_bash",
            tool_input=json.dumps({"command": "echo marker"}),
            raw_tool_params={"command": "echo marker"},
        )
        yield LLMEvent(kind=EVENT_COMPLETE)

    async def steer(self, message: str, *, origin: str = "user") -> bool:
        self.steered.append(message)
        return True

    async def approve_tool(self, request_id, **_kw) -> bool:
        self.approved.append(request_id)
        return True

    async def reject_tool(self, request_id, **_kw) -> None:
        self.rejected.append(request_id)


class _Sel:
    """The Security Event Log: keeps the runner's tool rows, takes any other row."""

    def __init__(self) -> None:
        self.rows: list[dict] = []

    def log_tool_invocation(self, **kw) -> None:
        if kw.get("source") == "auto_improvement_loop":
            self.rows.append(kw)

    def __getattr__(self, _name):
        return lambda *a, **k: None


@pytest.fixture
def home(tmp_path, monkeypatch) -> SimpleNamespace:
    """The spec and hook-file homes under *tmp_path*, and a record of what the run asked.

    ``exit`` is what a spawn of any hook answers; ``runs`` the commands spawned;
    ``gov`` how often the governance gate was asked; ``specs`` the agents a spec was
    read for.
    """
    agents = tmp_path / "agents"
    agents.mkdir()
    hooks_dir = tmp_path / "home" / ".kiro" / "hooks"
    hooks_dir.mkdir(parents=True)
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: agents)
    monkeypatch.setattr(agent_mod, "_DEFAULT_KIRO_HOOKS_DIR", hooks_dir)
    monkeypatch.setattr(agent_mod, "_mc_config_path", lambda: tmp_path / "no-config.json")
    spec_hooks._user_file_cache.clear()
    record = SimpleNamespace(
        agents=agents, hooks_dir=hooks_dir, exit=2, runs=[], gov=0, specs=[], sel=_Sel()
    )

    async def fake_run(hook, context="", hook_event=None, cwd=None, **_kw):
        record.runs.append(hook.command)
        return ScriptHookResult(
            hook_id=hook.id, hook_name=hook.name, event=hook.event, exit_code=record.exit
        )

    def fake_governance(ev, **_kw) -> str:
        record.gov += 1
        return ""

    real_turn_spec = channel_spec_hooks.turn_spec

    async def turn_spec(client, agent_name):
        record.specs.append(agent_name)
        return await real_turn_spec(client, agent_name)

    monkeypatch.setattr(hooks_mod, "run_script_hook", fake_run)
    monkeypatch.setattr(hooks_mod, "get_global_hook_store", lambda: None)
    monkeypatch.setattr(hooks_mod, "_script_hooks_capability_denied", lambda *a, **k: None)
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: record.sel)
    monkeypatch.setattr(R, "_governance_denial", fake_governance)
    monkeypatch.setattr(channel_spec_hooks, "turn_spec", turn_spec)
    return record


def _role_spec(home: SimpleNamespace, *, guarded: bool) -> None:
    spec: dict = {"name": _AGENT, "prompt": "discover", "tools": []}
    if guarded:
        spec["hooks"] = {"preToolUse": [{"matcher": "*", "command": _GUARD}]}
    (home.agents / f"{_AGENT}.json").write_text(json.dumps(spec), encoding="utf-8")


def _user_hook_file(home: SimpleNamespace) -> None:
    doc = {
        "version": "v1",
        "hooks": [
            {
                "name": _GUARD,
                "trigger": "PreToolUse",
                "action": {"type": "command", "command": _GUARD},
            }
        ],
    }
    (home.hooks_dir / "guard.json").write_text(json.dumps(doc), encoding="utf-8")


async def _run(tmp_path: Path, backend: str, *, takes_agent: bool = True) -> _Session:
    """One real ``_run_async`` on a session its factory builds; returns the session."""
    work = tmp_path / "wt"
    work.mkdir(exist_ok=True)
    built: list[_Session] = []

    def factory(session_key, **kw):
        if kw and not takes_agent:
            raise TypeError("this factory takes the session key only")
        built.append(_Session(backend, kw.get("agent", ""), str(work)))
        return built[-1]

    options: dict[str, Any] = {
        "cwd": str(work),
        "append_system": None,
        "timeout_s": 30.0,
        "t0": time.monotonic(),
    }
    result = await R.SessionAgentRunner()._run_async("prompt", factory=factory, **options)
    assert result.ok, result.error
    (session,) = built
    return session


def _refused_by_the_guard(home: SimpleNamespace, session: _Session) -> None:
    assert (session.rejected, session.approved) == (["r1"], [])
    assert home.runs == [_GUARD]
    # Refused before the governance gate was asked, with the gate named on the record.
    assert home.gov == 0
    assert [(r["outcome"], r["error"]) for r in home.sel.rows] == [("denied", "spec_hook")]
    assert len(session.steered) == 1


@pytest.mark.parametrize("backend", [ACP_BACKEND_KAS, ACP_BACKEND_GOOSE])
@pytest.mark.asyncio
async def test_a_role_spec_guard_that_exits_2_refuses_the_call(home, tmp_path, backend):
    _role_spec(home, guarded=True)
    session = await _run(tmp_path, backend)
    _refused_by_the_guard(home, session)
    assert home.specs == [_AGENT]


@pytest.mark.asyncio
async def test_a_refusing_user_hook_file_refuses_the_call_on_kas(home, tmp_path):
    _role_spec(home, guarded=False)
    _user_hook_file(home)
    _refused_by_the_guard(home, await _run(tmp_path, ACP_BACKEND_KAS))


@pytest.mark.parametrize("takes_agent", [True, False], ids=["agent-kwarg", "session-key-only"])
@pytest.mark.asyncio
async def test_with_no_guard_the_call_is_approved_as_before(home, tmp_path, takes_agent):
    _role_spec(home, guarded=False)
    session = await _run(tmp_path, ACP_BACKEND_KAS, takes_agent=takes_agent)
    # A factory that takes no agent leaves the session naming none: the runner's own
    # agent is the one read, so the run is not refused for want of a name.
    assert (session.rejected, session.approved) == ([], ["r1"])
    assert home.runs == []
    assert home.gov == 1
    assert home.specs == [_AGENT]


@pytest.mark.asyncio
async def test_the_runners_agent_is_read_when_the_factory_takes_no_agent(home, tmp_path):
    _role_spec(home, guarded=True)
    session = await _run(tmp_path, ACP_BACKEND_GOOSE, takes_agent=False)
    _refused_by_the_guard(home, session)


@pytest.mark.asyncio
async def test_kiro_cli_runs_its_spec_hooks_itself_so_none_is_read(home, tmp_path):
    _role_spec(home, guarded=True)
    session = await _run(tmp_path, ACP_BACKEND_KIRO)
    assert (session.rejected, session.approved) == ([], ["r1"])
    assert home.runs == [] and home.specs == []
    assert home.gov == 1


def test_the_spec_gate_runs_before_the_governance_gate():
    src = inspect.getsource(R.SessionAgentRunner._run_async)
    assert "channel_spec_hooks.pre_tool_refusal(" in src, "the approval never asks the spec hooks"
    assert src.index("channel_spec_hooks.pre_tool_refusal(") < src.index(
        "_governance_denial("
    ), "the spec PreToolUse gate must run before the platform governance gate"
