"""A chat on a shared KAS engine whose agent turns to having the engine start MCP servers.

A config change is applied at the chat's next turn (``session_provider_mcp_reinject``).
When it makes the agent load ``mcp.json`` servers, which the engine starts with no
session scope, a chat with no live work leaves the shared engine through the
lost-session recovery, and one with live work applies the change in place with those
servers held back. A close the engine does not answer refuses the turn.

The runtime is a real ``AcpRuntime`` on a fake process that records the verbs, the lease
table is the fabric's own, and the agent files are read from disk.
"""

from __future__ import annotations

import asyncio
import json
import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from acp_runtime_helpers import _fast_no_report_ceiling  # noqa: F401
from acp_runtime_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_runtime_helpers import _stub_sel_for_permission_tests  # noqa: F401
from test_chat_session_not_found_recovery import _NOT_FOUND, _client, _drain, _state, _wire
from test_kas_mcp_reinject_unchanged_set import _SID, _session

import kiro_crew.runtime_ownership as ro
from kiro_crew import agent as agent_mod
from kiro_crew import session_hibernate
from kiro_crew.acp import engine_native_leave as leave
from kiro_crew.acp import kas_env_launch, kas_mcp_json_legacy
from kiro_crew.acp.client import AcpError
from kiro_crew.acp.harness import harness_for
from kiro_crew.acp.kas_settings_mcp import excluded_whole, finish_settings_mcp
from kiro_crew.acp.types import ACP_BACKEND_KAS, METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD
from kiro_crew.config import paths as paths_mod
from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV
from kiro_crew.fabric_session_verdict import facts_at_placement, join_refusal
from kiro_crew.llm_helpers import acp_error_is_session_not_found
from kiro_crew.testing.ids import UNALLOCATABLE_PID

fabric = pytest.mark.usefixtures("runtime_fabric_on")

KEY = "dashboard:abc"
OTHER = "dashboard:neighbour"
_LISTS = {"toolsSettings": {"subagent": {"availableAgents": ["target"]}}}


@pytest.fixture
def agents(monkeypatch):
    """The agents folder; the list of files from before the opt-in rule is recorded empty."""
    monkeypatch.delenv("ASBX_KIRO_MANDATORY_MCPS", raising=False)
    folder = paths_mod.kiro_agents_dir()
    folder.mkdir(parents=True, exist_ok=True)
    kas_mcp_json_legacy._record(folder, kas_mcp_json_legacy.list_path())

    def write(name: str, opted_in: bool, **fields: Any) -> None:
        spec = {"name": name, "description": name, "prompt": "p", "mcpServers": {}, **fields}
        spec["includeMcpJson"] = opted_in
        (folder / f"{name}.json").write_text(json.dumps(spec), encoding="utf-8")

    write("mine", False, tools=["read"])
    return write


class _Shared:
    """One chat on a shared engine beside a neighbour, and the gateway's live-work answer."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.provider, self.sent, self.batch = _session(monkeypatch)
        self.runtime = self.provider._runtime
        self.runtime._process.pid = UNALLOCATABLE_PID + 1
        self.provider._handle.active_agent = "mine"
        self.busy = False
        self.answers_close = True
        send = self.runtime._send_and_await

        async def _send(method: str, params: dict, timeout: float | None = None) -> dict:
            got = await send(method, params, timeout)
            if method == METHOD_SESSION_CLOSE and not self.answers_close:
                raise asyncio.TimeoutError
            return got

        monkeypatch.setattr(self.runtime, "_send_and_await", _send)

        async def live_work(session_key: str) -> bool:
            assert session_key == KEY
            return self.busy

        ro.table().live_work = live_work

    async def place(self) -> None:
        async def spawn() -> Any:
            return self.runtime

        for key in (OTHER, KEY):
            got = await ro.table().acquire("k", key, spawn, cap=64)
            ro.table().mark_started(got.lease)
        self.provider._runtime_lease = got.lease
        self.provider._shared_runtime = True

    async def turn(self) -> None:
        self.provider.mark_mcp_config_changed()
        await self.provider.apply_pending_mcp_reinjection()

    @property
    def deferred(self) -> bool:
        return leave.deferred(self.runtime._harness, KEY)


@pytest.fixture
def shared(monkeypatch, agents):
    ro._reset_for_tests()
    yield _Shared(monkeypatch)
    ro._reset_for_tests()


# ── No live work: the chat leaves ────────────────────────────────────────────────


@fabric
@pytest.mark.parametrize("comparable", [False, True])
@pytest.mark.asyncio
async def test_a_flip_with_no_live_work_leaves_through_the_lost_session(shared, agents, comparable):
    await shared.place()
    if comparable:  # a first load records the set this session runs
        await shared.turn()
        shared.sent.clear()
        assert shared.provider._handle.mcp_projection_fingerprint
        shared.provider._handle.active_agent = "mine"
    agents("mine", True, tools=["read"])

    with pytest.raises(leave.EngineNativeLeave) as raised:
        await shared.turn()

    # Closed with its record kept (no delete verb), and nothing loaded on the old engine.
    assert shared.sent == [METHOD_SESSION_CLOSE]
    assert acp_error_is_session_not_found(raised.value)
    assert shared.provider._mcp_reinject_pending is False
    assert not shared.deferred
    # The next start asks the same question of the same files: an engine of its own.
    facts = facts_at_placement(
        KEY, remote_workspace=False, backend=ACP_BACKEND_KAS, agent="mine", work_dir=None
    )
    assert join_refusal(facts) == "session_engine_native"


@fabric
@pytest.mark.asyncio
async def test_the_reset_after_a_leave_returns_the_lease_and_spares_the_neighbour(
    shared, agents, monkeypatch
):
    await shared.place()
    agents("mine", True, tools=["read"])
    with pytest.raises(leave.EngineNativeLeave):
        await shared.turn()
    kill = AsyncMock()
    monkeypatch.setattr(shared.runtime, "kill", kill)
    shared.provider._handle.is_turn_active = False
    shared.provider._handle.destroy = AsyncMock()

    await shared.provider.shutdown()

    assert shared.provider._runtime_lease is None
    assert ro.table().leases_on_runtime(shared.runtime) == 1
    kill.assert_not_awaited()

    async def spawn() -> Any:
        raise AssertionError("the engine left behind still takes chats")

    assert (await ro.table().acquire("k", "dashboard:new", spawn, cap=64)).joined


@fabric
@pytest.mark.asyncio
async def test_no_flip_reloads_in_place(shared):
    await shared.place()
    await shared.turn()
    assert shared.sent == [METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD]
    assert not shared.deferred


@fabric
@pytest.mark.asyncio
async def test_a_chat_on_an_engine_of_its_own_applies_a_flip_as_main_does(shared, agents):
    agents("mine", True, tools=["read"])
    await shared.turn()
    assert shared.sent == [METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD]
    assert not shared.deferred


@pytest.mark.asyncio
async def test_with_the_switch_off_nothing_leaves(shared, agents, monkeypatch):
    monkeypatch.delenv(RUNTIME_FABRIC_ENV, raising=False)
    monkeypatch.setattr(leave, "settle_engine_native", MagicMock(side_effect=AssertionError))
    shared.provider._shared_runtime = True
    agents("mine", True, tools=["read"])
    await shared.turn()
    assert shared.sent == [METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD]


@fabric
@pytest.mark.asyncio
async def test_a_cancel_while_the_agent_is_read_keeps_the_change_pending(shared, monkeypatch):
    await shared.place()
    monkeypatch.setattr(leave, "read_engine_native", MagicMock(side_effect=asyncio.CancelledError))
    with pytest.raises(asyncio.CancelledError):
        await shared.turn()
    assert shared.provider._mcp_reinject_pending is True
    assert shared.sent == []


# ── The close goes unanswered ────────────────────────────────────────────────────


@fabric
@pytest.mark.asyncio
async def test_an_unanswered_close_refuses_the_turn_and_loads_nowhere(shared, agents):
    await shared.place()
    agents("mine", True, tools=["read"])
    shared.answers_close = False

    with pytest.raises(AcpError) as raised:
        await shared.turn()

    assert not acp_error_is_session_not_found(raised.value)
    assert "could not be applied to this chat yet" in str(raised.value)
    assert shared.sent == [METHOD_SESSION_CLOSE]
    assert shared.provider._mcp_reinject_pending is True
    [entry] = ro.table()._entries
    assert entry.closed

    # The next turn asks the engine again; answered, the chat leaves.
    shared.answers_close = True
    with pytest.raises(leave.EngineNativeLeave):
        await shared.provider.apply_pending_mcp_reinjection()


@fabric
@pytest.mark.asyncio
async def test_the_next_placement_after_an_unanswered_close_is_the_same_engine(shared, agents):
    await shared.place()
    agents("mine", True, tools=["read"])
    shared.answers_close = False
    with pytest.raises(AcpError):
        await shared.turn()
    shared.provider._handle.is_turn_active = False
    # The reset's own close is not answered either: the engine may still hold the session.
    shared.provider._handle.destroy = AsyncMock()
    await shared.provider.shutdown()

    async def spawn() -> Any:
        raise AssertionError("KAS refuses this session's prompts from another engine")

    back = await ro.table().acquire("k", KEY, spawn, cap=64)
    assert back.runtime.pid == shared.runtime.pid


# ── Live work: applied in place, the engine's own servers held back ──────────────


@fabric
@pytest.mark.asyncio
async def test_live_work_applies_the_change_in_place_and_holds_the_servers_back(shared, agents):
    await shared.place()
    agents("mine", True, tools=["read"])
    shared.busy = True

    await shared.turn()

    assert shared.sent == [METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD]
    assert shared.deferred
    assert shared.provider._mcp_reinject_pending is False
    assert shared.provider._runtime is shared.runtime
    # The agent opts out again: nothing is held back any more.
    shared.provider._handle.active_agent = "mine"
    agents("mine", False, tools=["read"])
    await shared.turn()
    assert not shared.deferred


@fabric
@pytest.mark.asyncio
async def test_a_later_change_with_the_work_done_leaves(shared, agents):
    await shared.place()
    agents("mine", True, tools=["read"])
    shared.busy = True
    await shared.turn()
    shared.provider._handle.active_agent = "mine"
    shared.busy = False
    with pytest.raises(leave.EngineNativeLeave):
        await shared.turn()


@fabric
@pytest.mark.parametrize("ask", [None, AsyncMock(side_effect=RuntimeError("no answer"))])
@pytest.mark.asyncio
async def test_a_question_nobody_answers_counts_as_live_work(shared, agents, ask):
    await shared.place()
    agents("mine", True, tools=["read"])
    ro.table().live_work = ask
    await shared.turn()
    assert shared.deferred and shared.sent == [METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD]


@fabric
@pytest.mark.parametrize("key", ["wf:run-1:2", "wf-pool:run-1:0", "_consolidate", "odd-key"])
@pytest.mark.asyncio
async def test_a_surface_with_no_lost_session_recovery_stays_in_place(shared, agents, key):
    """A step that lost its session fails; applied in place, it goes on, as on main."""
    await shared.place()
    shared.provider._session_key = key
    agents("mine", True, tools=["read"])
    await shared.turn()
    assert shared.sent == [METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD]
    assert leave.deferred(shared.runtime._harness, key)


@pytest.mark.parametrize("held_by", ["", "attached", "resident", "injection", "unknown session"])
@pytest.mark.asyncio
async def test_what_counts_as_live_work(monkeypatch, held_by):
    asked: list[str] = []

    def answer(name: str) -> bool:
        asked.append(name)
        return held_by == name

    async def attached(_key: str) -> bool:
        return answer("attached")

    cleanup = SimpleNamespace(
        _has_attached_subagents=attached, _injection_pending=lambda _key: answer("injection")
    )
    monkeypatch.setattr(session_hibernate, "keeps_resident", lambda *_a: answer("resident"))
    held = {} if held_by == "unknown session" else {KEY: object()}
    sessions = SimpleNamespace(_cleanup_boundary=lambda: cleanup, _sessions=held)

    assert await session_hibernate.holds_live_work(sessions, KEY) is bool(held_by)
    if not held_by:  # the one that awaits first, so the last answer is the present
        assert asked == ["attached", "resident", "injection"]


@fabric
@pytest.mark.asyncio
async def test_an_armed_monitor_loop_is_live_work(monkeypatch):
    from kiro_crew import autonudge

    loops = SimpleNamespace(get_by_slot=lambda _slot: object())
    monkeypatch.setattr(autonudge, "get_instance", lambda: loops)
    cleanup = SimpleNamespace(
        _has_attached_subagents=AsyncMock(return_value=False),
        _injection_pending=lambda _key: False,
        _harness_background_launch=lambda _session: None,
    )
    sessions = SimpleNamespace(_cleanup_boundary=lambda: cleanup, _sessions={KEY: object()})
    assert await session_hibernate.holds_live_work(sessions, KEY) is True


@fabric
@pytest.mark.asyncio
async def test_the_dashboard_binds_the_question_to_its_sessions(shared, monkeypatch):
    from kiro_crew.dashboard import person_chats_fabric

    asked: list[tuple[Any, str]] = []

    async def holds(sessions: Any, key: str) -> bool:
        asked.append((sessions, key))
        return False

    monkeypatch.setattr(person_chats_fabric, "holds_live_work", holds)
    sessions = object()
    person_chats_fabric.bind(SimpleNamespace(sessions=sessions, _slots={}))  # type: ignore[arg-type]
    assert await ro.table().live_work(KEY) is False
    assert asked == [(sessions, KEY)]


# ── What the engine is told while they are held back ─────────────────────────────


def _stdio(**env: str) -> dict[str, Any]:
    return {"command": sys.executable, "args": ["-c", "pass"], "env": env}


@pytest.fixture
def projected(agents, monkeypatch, tmp_path):
    """``projected(files, held=)``: the batch one session start sends for ``mine``, by agent
    id, with *files* as the global ``mcp.json``."""
    path = tmp_path / "mcp.json"
    monkeypatch.setattr(agent_mod, "_KIRO_MCP_JSON", path)

    async def _projected(files: dict[str, Any], *, held: bool) -> dict[str, dict[str, Any]]:
        path.write_text(json.dumps({"mcpServers": files}), encoding="utf-8")
        harness = harness_for(ACP_BACKEND_KAS)
        leave._defer(harness, KEY, held)
        extras = await harness.session_extras("mine", work_dir=None, session_key=KEY)
        return {a["id"]: a for a in extras.custom_agents}

    return _projected


@fabric
@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.asyncio
async def test_settings_servers_are_held_back_and_a_muted_server_is_gone(agents, projected, legacy):
    """One edit mutes ``gone`` and opts in to ``mcp.json``: the mute holds in this very
    turn, and the engine is told to start nothing from the file."""
    muted = {"gone": {**_stdio(), "disabled": True}}
    agents("mine", True, tools=["*"], mcpServers=muted)
    if legacy:  # a file from before the opt-in rule, which states no key
        path = paths_mod.kiro_agents_dir() / "mine.json"
        spec = json.loads(path.read_text(encoding="utf-8"))
        del spec["includeMcpJson"]
        path.write_text(json.dumps(spec), encoding="utf-8")
        kas_mcp_json_legacy.list_path().unlink()
    files = {"browser": _stdio(), "gone": _stdio()}

    free = (await projected(files, held=False))["mine"]
    held = (await projected(files, held=True))["mine"]

    assert "browser" not in excluded_whole(free)
    assert "browser" in excluded_whole(held)
    sent = finish_settings_mcp(held)
    assert {"@browser", "@gone"} <= set(sent["excludedTools"])
    assert not {"browser", "gone"} & set(sent.get("mcpServers", {}))


@fabric
@pytest.mark.asyncio
async def test_a_shadow_of_a_settings_server_is_held_back_too(agents, projected, monkeypatch):
    monkeypatch.setenv("K0C_VALUE", "v")
    agents("mine", True, tools=["*"])
    files = {"envy": _stdio(TOKEN="${env:K0C_VALUE}")}
    free = (await projected(files, held=False))["mine"]
    assert "envy" in free["mcpServers"]
    held = (await projected(files, held=True))["mine"]
    assert "envy" not in held["mcpServers"]
    assert "@envy" in finish_settings_mcp(held)["excludedTools"]
    assert kas_env_launch.batch_snapshot_names([held]) == []


@fabric
@pytest.mark.asyncio
async def test_a_registered_sub_agent_starts_none_either(agents, projected):
    agents("target", True, tools=["*"])
    agents("mine", False, tools=["*"], **_LISTS)
    files = {"browser": _stdio()}
    free = await projected(files, held=False)
    held = await projected(files, held=True)
    assert "browser" not in excluded_whole(free["target"])
    assert "browser" in excluded_whole(held["target"])


@fabric
@pytest.mark.asyncio
async def test_a_sub_agent_the_engine_loads_itself_is_denied(agents, projected, monkeypatch):
    from kiro_crew.acp import kas_engine_native

    monkeypatch.setattr(kas_engine_native, "_engine_roster", lambda *_a: ["from-disk"])
    agents("mine", False, tools=["*"])

    def denied(batch: dict[str, dict[str, Any]]) -> bool:
        rules = (batch["mine"].get("permissions") or {}).get("rules") or []
        return any(r.get("effect") == "deny" and "from-disk" in r.get("match", ()) for r in rules)

    assert not denied(await projected({}, held=False))
    assert denied(await projected({}, held=True))


# ── The dashboard turn ───────────────────────────────────────────────────────────


@fabric
@pytest.mark.parametrize("retry_spent", [False, True])
@pytest.mark.asyncio
async def test_a_leave_does_not_spend_the_turns_lost_session_retry(
    tmp_path, monkeypatch, retry_spent
):
    """The leave replays the message; a real loss right after it still gets its one retry."""
    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

    calls: list[str] = []
    spent: list[bool] = []

    async def _stream(msg):
        calls.append(msg)
        spent.append(slot._session_not_found_retry_used)
        if len(calls) == 1:
            raise leave.EngineNativeLeave()
        if len(calls) == 2 and not retry_spent:
            raise AcpError(_NOT_FOUND)
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="answered on its own engine")
        yield LLMEvent(kind=EVENT_COMPLETE)

    state = _state(tmp_path, monkeypatch)
    _wire(state, _client(_stream))
    slot = state.get_or_create_slot("s1")
    slot._titled = True
    slot._session_not_found_retry_used = retry_spent

    await _run_chat(state, slot, "what next?")
    await _drain(state)

    assert set(calls) == {"what next?"}
    assert spent == ([True, True] if retry_spent else [False, False, True])
    assert state.sessions.reset.await_count == len(calls) - 1
    state.sessions.discard_conversation.assert_not_awaited()
    assert any("own engine" in m["content"] for m in slot.messages if m["role"] == "assistant")


def test_the_leave_is_no_other_kind_of_failure():
    """The turn's ladder asks these before the lost-session arm."""
    from kiro_crew.llm_helpers import acp_error_is_pipe_death, acp_error_needs_fresh_credentials

    exc = leave.EngineNativeLeave()
    assert not acp_error_is_pipe_death(exc) and not acp_error_needs_fresh_credentials(exc)
    assert _SID not in str(exc)
