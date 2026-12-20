"""The PreToolUse guards a Side Chat turn and a reply-thread turn ask before the read-only gate.

On a backend where Kiro Crew, not the harness, fires the agent spec's ``hooks`` (on KAS the
user's ``~/.kiro/hooks`` files with them), a read-only side or thread turn asks the
PreToolUse hooks of the spec its session runs (``channel_spec_hooks.SessionSpecGate``)
before the READ_ONLY gate: a guard that exits 2 refuses a read the gate would approve, one
that exits 0 leaves the gate's verdict. kiro-cli runs its spec's hooks itself, so Crew asks
none there. The derived ``<agent>--readonly`` spec carries no hooks of its own, so on KAS the
user's hook files are what is asked. A guard a dashboard-bound governance profile does not
let run refuses the call, as on the main chat.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from chat_test_helpers import _make_state
from governance_chokepoints_helpers import _isolate  # noqa: F401 (autouse)
from governance_chokepoints_helpers import _install
from side_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _SIDE_QUESTION,
    _capture_broadcasts,
    _published_readonly_spec_fixture,
)
from test_chat_threads import _member_slot, _prime_threads_flag
from test_side_readonly_kas import _READ_FILE, _replay
from test_side_turn_confinement import _configure_backend

import kiro_crew.hooks as hooks_mod
import kiro_crew.sel as sel_mod
from kiro_crew.agent_sdk import spec_hooks
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS, ACP_BACKEND_KIRO, ACP_BACKEND_STRANDS
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.dashboard import chat_threads
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.handlers.side import _run_side_turn
from kiro_crew.dashboard.side_readonly_spec import PublishedSpec, derive_readonly_spec
from kiro_crew.dashboard.side_state import SideState
from kiro_crew.hooks import (
    HOOK_EVENT_PRE_TOOL_USE,
    HookManager,
    HooksConfig,
    ScriptHook,
    ScriptHookResult,
)
from kiro_crew.platform import governance_profiles as gp
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent


class _Session:
    """A side or thread session on *backend* whose agent asks to read a file in its folder."""

    def __init__(self, backend: str, agent: str, cwd: str) -> None:
        self.capabilities = capabilities_for(backend)
        self._agent = agent
        self.session_id = "acp-1"
        self.cwd = cwd
        self.approved: list[str] = []
        self.rejected: list[str] = []

    async def stream(self, message, **_kw):
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="looked it up")
        yield _replay(*_READ_FILE)
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    async def approve_tool(self, request_id, **_kw):
        self.approved.append(request_id)
        return True

    async def reject_tool(self, request_id, reason: str = ""):
        self.rejected.append(request_id)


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
    monkeypatch.setattr(hooks_mod, "get_global_hook_store", lambda: None)
    monkeypatch.setattr(sel_mod, "sel", lambda: _Sel())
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


async def _side_turn(tmp_path, monkeypatch, backend: str) -> tuple[_Session, str]:
    """One side turn on *backend* through the real stream; returns the session and its key."""
    _configure_backend(monkeypatch, backend)
    state = _make_state(tmp_path, context_builder=SimpleNamespace(hooks=HookManager(HooksConfig())))
    _capture_broadcasts(state)
    parent = state.get_or_create_slot("parent")
    parent._side = SideState(open=True, created_at="2026-01-01T00:00:00Z")
    parent._side.append_user(_SIDE_QUESTION)
    parent._side.last_run_id = "run-1"
    parent._side.is_complete = False
    holder: dict = {}

    async def _get_or_create(key, **kwargs):
        holder["session"] = _Session(backend, kwargs["agent"], str(tmp_path))
        return holder["session"], True, False

    state.sessions.get_or_create = _get_or_create
    await _run_side_turn(state, parent, "run-1", _SIDE_QUESTION, is_first_turn=True)
    return holder["session"], f"side:parent:{parent._side.gen}"


async def _thread_turn(tmp_path, monkeypatch, backend: str) -> tuple[_Session, str]:
    """One reply-thread turn on *backend* through the real stream."""
    _prime_threads_flag(True)
    state = _make_state(tmp_path, context_builder=SimpleNamespace(hooks=HookManager(HooksConfig())))
    _capture_broadcasts(state)
    slot, mid = _member_slot(state)
    monkeypatch.setattr(
        chat_threads.KiroCrewConfig,
        "load",
        classmethod(lambda cls: SimpleNamespace(agent=SimpleNamespace(acp_backend=backend))),
    )

    async def _no_warm(*_a, **_kw):
        return None

    monkeypatch.setattr(chat_threads, "warm_project_agent_names", _no_warm)
    monkeypatch.setattr(
        "kiro_crew.dashboard.side_confinement.publish_readonly_spec",
        lambda base, project=None: PublishedSpec(name=f"{base}--readonly", digest="d" * 64),
    )
    monkeypatch.setattr(
        chat_threads,
        "resolve_agent_bindings",
        lambda *a, **k: SimpleNamespace(kiro_agent="kirocrew", requested_resolved=True),
    )
    holder: dict = {}

    async def _get_or_create(key, **kwargs):
        holder["session"] = _Session(backend, kwargs["agent"], str(tmp_path))
        return holder["session"], True, False

    state.sessions.get_or_create = _get_or_create
    key = chat_threads.thread_session_key(slot.key, mid)
    identity = state.conversation_log.thread_transcript_identity(slot_history_key(slot))
    await chat_threads._thread_turn_body(
        state, slot, mid, "run-1", "where?", slot.messages[1], [], key, identity
    )
    return holder["session"], key


_TURNS = {"side": _side_turn, "thread": _thread_turn}


@pytest.mark.asyncio
@pytest.mark.parametrize("turn", sorted(_TURNS))
@pytest.mark.parametrize(
    ("backend", "exit_code", "refused", "runs"),
    [
        (ACP_BACKEND_KAS, 2, True, 1),
        (ACP_BACKEND_KAS, 0, False, 1),
        (ACP_BACKEND_STRANDS, 2, True, 1),
        (ACP_BACKEND_KIRO, 2, False, 0),
    ],
)
async def test_a_read_only_turn_asks_its_sessions_guard(
    guard, tmp_path, monkeypatch, turn, backend, exit_code, refused, runs
):
    guard["exit"] = exit_code
    session, key = await _TURNS[turn](tmp_path, monkeypatch, backend)
    # Exit 2 refuses the read the READ_ONLY gate approves; exit 0 leaves it approved;
    # kiro-cli runs the spec's hooks itself, so Crew never does.
    assert (session.rejected, session.approved) == ((["7"], []) if refused else ([], ["7"]))
    assert guard["runs"] == [("guard.sh", key)] * runs
    assert guard["agents"] == [session._agent] * runs


@pytest.mark.asyncio
@pytest.mark.parametrize("turn", sorted(_TURNS))
@pytest.mark.parametrize("with_file", [True, False])
async def test_a_kas_turn_runs_the_users_hook_file_guard_not_the_base_specs(
    quiet, tmp_path, monkeypatch, turn, with_file
):
    """The real spec read: the derived spec on disk, and the user's hook file on KAS."""
    from test_kas_user_hook_files import _point_hooks_dir, _write_user_hook

    import kiro_crew.config.paths as paths_mod
    from kiro_crew import agent

    monkeypatch.setattr(hooks_mod, "run_script_hook", quiet["fake_run"])
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    monkeypatch.setattr(agent, "kiro_agents_dir_path", lambda: agents_dir)
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: agents_dir)
    base = {
        "name": "kirocrew",
        "prompt": "the default prompt",
        "tools": ["*"],
        "hooks": {"preToolUse": [{"matcher": "*", "command": "base-guard.sh"}]},
    }
    # The base agent on disk too, so a read of its spec would run its own guard.
    (agents_dir / "kirocrew.json").write_text(json.dumps(base), encoding="utf-8")
    # The derived spec the side and thread turns run, as the product derives it.
    derived = derive_readonly_spec(base, base_name="kirocrew")
    assert "hooks" not in derived
    (agents_dir / "kirocrew--readonly.json").write_text(json.dumps(derived), encoding="utf-8")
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
    session, key = await _TURNS[turn](tmp_path, monkeypatch, ACP_BACKEND_KAS)
    assert session._agent == "kirocrew--readonly"
    if with_file:
        # Only the user's file guard runs, once for the turn's own key, and refuses.
        assert quiet["runs"] == [("guard.sh", key)]
        assert (session.rejected, session.approved) == (["7"], [])
    else:
        # No guard: the derived spec reads clean and the gate approves the read, as before.
        assert quiet["runs"] == []
        assert (session.rejected, session.approved) == ([], ["7"])


@pytest.mark.asyncio
@pytest.mark.parametrize("turn", sorted(_TURNS))
async def test_a_guard_a_dashboard_profile_does_not_let_run_refuses_the_call(
    quiet, tmp_path, monkeypatch, turn
):
    # The profile turns script hooks off on the dashboard surface: the real spawn refuses
    # the guard before running it, and the covered call fails closed, as on the main chat.
    assert gp._PROFILES_DIR is not None
    (gp._PROFILES_DIR / "dashboard.json").write_text(
        json.dumps(
            {
                "name": "dashboard",
                "bind": {"type": "surface", "id": "dashboard"},
                "capabilities": {"script_hooks": {"enabled": False}},
            }
        ),
        encoding="utf-8",
    )
    gp.reset_store()

    async def one_guard(provider, agent, **_kw):
        return spec_hooks.TurnSpecHooks([_guard_hook()], "/w", False, True)

    monkeypatch.setattr(spec_hooks, "turn_spec_hooks", one_guard)
    session, _key = await _TURNS[turn](tmp_path, monkeypatch, ACP_BACKEND_KAS)
    assert (session.rejected, session.approved) == (["7"], [])
