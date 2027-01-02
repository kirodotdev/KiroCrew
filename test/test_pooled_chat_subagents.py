"""Sub-agents of two chats that share one KAS process.

On this line chats share a process by default, and the process also hosts each
chat's ``spawn_run`` sub-agents (``providers/acp.py``, the one place this line
differs from main's ``runtime_hosts_subagents``). Two things must hold there that
main never meets, because on main a chat's process is its own:

* identity: each sub-agent's Crew tool calls name that sub-agent, whose parent is
  its own chat, and never the other chat; a caller with no token of its own on
  the shared pid resolves to nobody;
* lifetime: one chat releasing its lease while the other chat's sub-agent runs
  ends nothing, and a sub-agent leaving never ends the process under the chats.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_kas_subagent_sharing import _runtime as _kas_runtime
from test_kas_subagent_sharing import cfg  # noqa: F401 - the fixture is used by name
from test_kas_subagent_sharing import _started_provider
from test_shared_child_pid_tenants import (  # noqa: F401 - the fixture is used by name
    PID,
    _runtime,
    _tokenless_identity,
    pid_home_fixture,
)
from test_shared_kas_child_lifecycle import _Handle
from test_shared_kas_child_lifecycle import _Runtime as _KillGateRuntime

from kiro_crew import runtime_ownership as ro
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.config import KiroCrewConfig
from kiro_crew.messaging.identity import publish_turn_identity
from kiro_crew.session import SessionManager
from kiro_crew.session_parts.record import _Session
from kiro_crew.session_pid_sig import read_session_pid_mapping
from kiro_crew.session_token_sig import verify_session_token
from kiro_crew.subagent import SubagentInfo, SubagentManager

#: Every test here pins the runtime fabric's shared process: on only.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

CHATS = ("dashboard:chat-a", "dashboard:chat-b")


@pytest.mark.asyncio
async def test_each_childs_calls_name_its_own_chat_never_the_other(pid_home, tmp_path):
    sessions = SessionManager(KiroCrewConfig())
    manager = SubagentManager(sessions=sessions, ctx_builder=SimpleNamespace())
    sessions.set_child_teardown_handler(manager)
    runtime = _runtime(tmp_path)
    children: dict[str, SubagentInfo] = {}
    try:
        for chat in CHATS:
            sid = f"sess-{chat[-1]}"
            queue: asyncio.Queue = asyncio.Queue()
            runtime._session_queues[sid] = queue
            chat_provider = AcpSessionProvider(
                AcpSessionHandle(sid, queue, runtime),
                runtime,
                shared_runtime=True,
                session_key=chat,
            )
            sessions._sessions[chat] = _Session(
                provider=SimpleNamespace(
                    client=chat_provider, _client=chat_provider, session_id=sid
                ),
                agent="kirocrew",
            )
        sessions.get_subagent_runtime = AsyncMock(return_value=runtime)
        for chat in CHATS:
            child_sid = f"sess-child-{chat[-1]}"
            queue = asyncio.Queue()
            runtime._session_queues[child_sid] = queue
            runtime.create_session = AsyncMock(
                return_value=AcpSessionHandle(child_sid, queue, runtime)
            )
            info = SubagentInfo(
                id=f"child-{chat[-1]}", task="t", parent_session_key=chat, cwd=str(tmp_path)
            )
            manager._agents[info.id] = info
            await manager._create_shared_session(info, f"subagent:{info.id}", "kirocrew")
            children[chat] = info
        for chat in CHATS:
            await publish_turn_identity(sessions, chat)
        mapping = read_session_pid_mapping(PID, pid_home)
        assert mapping.shared
        assert set(mapping.tenants) >= {*CHATS, "subagent:child-a", "subagent:child-b"}
        # A caller with no token of its own on the shared pid is nobody's.
        assert _tokenless_identity().failed

        # Each child session's own token (the one its Crew servers carry) names
        # that child alone, and the child's parent is its own chat.
        tokens = {}
        for chat, info in children.items():
            _entries, token = await runtime._own_stub_session([], f"subagent:{info.id}")
            tokens[chat] = token
            assert verify_session_token(token) == f"subagent:{info.id}"
            assert manager._agents[info.id].parent_session_key == chat
        assert tokens[CHATS[0]] != tokens[CHATS[1]]
        # Each child joins its own chat's user servers, never the other chat's.
        from kiro_crew.acp.kas_mcp_session_scope import scope_owner

        for chat, info in children.items():
            assert scope_owner(f"subagent:{info.id}") == chat
    finally:
        for sid in list(runtime._session_queues):
            runtime.unregister_session(sid)
        for chat in CHATS:
            sessions._sessions.pop(chat, None)
        manager.close()
        await sessions.close_all()


async def _bind_child_of(runtime, chat: str, child_id: str):
    """A child of *chat* placed on the shared process: the real bind, before its turn."""
    from unittest.mock import MagicMock, patch

    from kiro_crew.config.loader import AgentConfig

    manager = SubagentManager(sessions=MagicMock(), ctx_builder=None)
    info = SubagentInfo(id=child_id, task="t", agent="kirocrew", parent_session_key=chat)
    handle = _Handle(f"sess-{child_id}", runtime)
    loaded = KiroCrewConfig(agent=AgentConfig())
    with patch("kiro_crew.config.loader.KiroCrewConfig.load", classmethod(lambda c: loaded)):
        await manager._bind_shared_handle(info, f"subagent:{child_id}", runtime, handle)
    assert info.parent_session_key == chat
    return info, handle


async def _lease(chat: str, spawn: AsyncMock) -> str:
    """One chat's lease on the shared process, its start already done."""
    got = await ro.table().acquire("k", chat, spawn, cap=8)
    ro.table().mark_started(got.lease)
    return got.lease


@pytest.fixture
def _clean_ownership_tables():
    ro._reset_for_tests()
    yield
    ro._reset_for_tests()


@pytest.mark.usefixtures("cfg")
def test_a_pooled_kas_chat_hosts_its_sub_agents(tmp_path) -> None:
    """Difference 1 through the class: a provider whose lease is on a process several
    chats share answers eligible. Main's ``chat_shared`` refusal turns this red."""
    provider = _started_provider(_kas_runtime(tmp_path), chat_shared=True)
    assert provider._client._shared_runtime is True
    assert provider.is_session_sharing_eligible is True


@pytest.mark.asyncio
@pytest.mark.usefixtures(
    "_clean_ownership_tables", "healthy_host_memory", "close_subagent_managers"
)
async def test_one_chat_leaving_spares_the_other_chats_running_child() -> None:
    runtime = _KillGateRuntime(pid=7301)
    spawn = AsyncMock(return_value=runtime)
    lease_a = await _lease(CHATS[0], spawn)
    lease_b = await _lease(CHATS[1], spawn)
    assert ro.table().leases_on_runtime(runtime) == 2
    info_b, _ = await _bind_child_of(runtime, CHATS[1], "child-b")

    # Chat A leaves: chat B still holds the process, so nothing ends.
    assert await ro.table().release(lease_a) is None
    await runtime.kill(reason="chat a left")
    assert runtime.is_alive() and not runtime.kills

    # Chat B leaves too while its child is mid-flight: the last lease hands the
    # process back, and the child's hold refuses the kill.
    assert await ro.table().release(lease_b) is runtime
    await runtime.kill(reason="chat b left")
    assert runtime.is_alive() and not runtime.kills, "a running child lost its process"

    # The child's own end: the last party off the orphan ends it.
    await info_b._shared_provider.shutdown()
    assert runtime.kills


async def _two_chats_with_a_child_each(pid: int):
    """Chats A and B on one process, each with a live child, ended through the real
    parent-end path: a ``SessionManager`` whose child teardown is a ``SubagentManager``."""
    from session_helpers import _mock_provider_factory

    runtime = _KillGateRuntime(pid=pid)
    spawn = AsyncMock(return_value=runtime)
    lease_a = await _lease(CHATS[0], spawn)
    await _lease(CHATS[1], spawn)
    sessions = SessionManager(KiroCrewConfig(), provider_factory=_mock_provider_factory())
    manager = SubagentManager(sessions=sessions, ctx_builder=None)
    sessions.set_child_teardown_handler(manager)
    for chat in CHATS:
        await sessions.get_or_create(chat)
    children = []
    for chat, child_id in zip(CHATS, ("child-a", "child-b")):
        info, handle = await _bind_child_of(runtime, chat, child_id)
        manager._agents[child_id] = info
        children.append((info, handle))
    assert ro.RUNTIME_TENANCY.claims_on(runtime) == 2
    return runtime, lease_a, sessions, manager, children


async def _chat_a_leaves(sessions, lease_a: str) -> None:
    """Chat A ends: its lease goes and the ending reset runs its parent end."""
    assert await ro.table().release(lease_a) is None, "B still holds the process"
    await sessions.reset(CHATS[0], ends_conversation=True)
    # The parent end's background work (a cancel past its bound, the session close
    # behind it) is drained here so the assertions read where it ends.
    pending = list(sessions._background_tasks)
    if pending:
        await asyncio.wait(pending, timeout=30)


def _assert_a_ended_by_session_only(runtime, handle_a, info_b, handle_b) -> None:
    assert handle_a.closes == [True], "A's child keeps its session on the shared process"
    assert handle_b.closes == [] and not info_b.done, "B's child is not touched"
    assert runtime.is_alive() and not runtime.kills, "the process B holds was killed"
    assert ro.table().leases_on_runtime(runtime) == 1, "B still holds its lease"
    assert ro.RUNTIME_TENANCY.claims_on(runtime) == 1, "only B's child holds the process"


@pytest.mark.asyncio
@pytest.mark.usefixtures(
    "_clean_ownership_tables", "healthy_host_memory", "close_subagent_managers"
)
async def test_chat_a_leaving_reaps_its_child_and_leaves_b_and_bs_child() -> None:
    runtime, lease_a, sessions, manager, children = await _two_chats_with_a_child_each(7303)
    (info_a, handle_a), (info_b, handle_b) = children

    await _chat_a_leaves(sessions, lease_a)

    assert info_a.done, "A's child outlived the chat that asked for it"
    _assert_a_ended_by_session_only(runtime, handle_a, info_b, handle_b)
    await info_b._shared_provider.shutdown()
    await sessions.close_all()


@pytest.mark.asyncio
@pytest.mark.usefixtures(
    "_clean_ownership_tables", "healthy_host_memory", "close_subagent_managers"
)
async def test_a_child_whose_cancel_raises_still_leaves_the_shared_process() -> None:
    """The cancel fails, and the process B holds refuses the release that backs it up
    on main: the child's own session is closed instead, and nothing else."""
    runtime, lease_a, sessions, manager, children = await _two_chats_with_a_child_each(7304)
    (info_a, handle_a), (info_b, handle_b) = children

    async def _raises(_agent_id: str) -> bool:
        raise RuntimeError("the child's cancel failed")

    manager.cancel = _raises  # type: ignore[method-assign]
    await _chat_a_leaves(sessions, lease_a)

    _assert_a_ended_by_session_only(runtime, handle_a, info_b, handle_b)
    await info_b._shared_provider.shutdown()
    await sessions.close_all()


@pytest.mark.asyncio
@pytest.mark.usefixtures(
    "_clean_ownership_tables", "healthy_host_memory", "close_subagent_managers"
)
async def test_a_child_that_ignores_its_cancel_past_the_bound_leaves_the_shared_process(
    monkeypatch,
) -> None:
    """The cancel never returns. The parent end's 20 s bound is set to zero, so the
    timeout branch is taken with no wait; the child's session is closed from it."""
    import kiro_crew.session_lifecycle as session_lifecycle

    monkeypatch.setattr(session_lifecycle, "_CHILD_CANCEL_TIMEOUT_SECS", 0.0)
    runtime, lease_a, sessions, manager, children = await _two_chats_with_a_child_each(7305)
    (info_a, handle_a), (info_b, handle_b) = children
    never = asyncio.Event()

    async def _ignores(_agent_id: str) -> bool:
        await never.wait()
        return True

    manager.cancel = _ignores  # type: ignore[method-assign]
    reset = asyncio.ensure_future(sessions.reset(CHATS[0], ends_conversation=True))
    assert await ro.table().release(lease_a) is None
    await asyncio.wait_for(reset, timeout=30)
    closes = [t for t in sessions._background_tasks if "close_live_shared" in repr(t)]
    if closes:
        await asyncio.wait(closes, timeout=30)

    _assert_a_ended_by_session_only(runtime, handle_a, info_b, handle_b)
    never.set()
    await info_b._shared_provider.shutdown()
    await sessions.close_all()


@pytest.mark.asyncio
@pytest.mark.usefixtures(
    "_clean_ownership_tables", "healthy_host_memory", "close_subagent_managers"
)
async def test_a_child_leaving_never_ends_the_process_under_the_chats() -> None:
    runtime = _KillGateRuntime(pid=7302)
    spawn = AsyncMock(return_value=runtime)
    for chat in CHATS:
        await _lease(chat, spawn)
    info, _ = await _bind_child_of(runtime, CHATS[1], "child-b")

    await info._shared_provider.shutdown()

    assert runtime.is_alive() and not runtime.kills
    assert ro.table().leases_on_runtime(runtime) == 2
    assert ro.RUNTIME_TENANCY.claims_on(runtime) == 0


@pytest.mark.asyncio
@pytest.mark.usefixtures(
    "_clean_ownership_tables", "healthy_host_memory", "close_subagent_managers"
)
async def test_the_fallback_beside_a_reap_still_in_flight_closes_once_and_spares_b(
    monkeypatch,
) -> None:
    """The real cancel reaches the reap, whose session close is held open past the
    parent end's bound (set to zero). The fallback then runs beside it on the same
    child. Both finish; the child's session is closed once and B keeps its claim."""
    import kiro_crew.session_lifecycle as session_lifecycle

    monkeypatch.setattr(session_lifecycle, "_CHILD_CANCEL_TIMEOUT_SECS", 0.0)
    runtime, lease_a, sessions, manager, children = await _two_chats_with_a_child_each(7306)
    (info_a, handle_a), (info_b, handle_b) = children
    entered, release = asyncio.Event(), asyncio.Event()
    real_destroy = handle_a.destroy

    async def _held_destroy() -> None:
        entered.set()
        await release.wait()
        await real_destroy()

    handle_a.destroy = _held_destroy  # type: ignore[method-assign]
    reset = asyncio.ensure_future(sessions.reset(CHATS[0], ends_conversation=True))
    assert await ro.table().release(lease_a) is None
    await asyncio.wait_for(entered.wait(), timeout=30)  # flake-ok: a hang bound, not a barrier
    await asyncio.wait_for(reset, timeout=30)  # flake-ok: a hang bound, not a barrier
    assert info_a._reap_started, "the reap is in flight while the fallback runs"
    release.set()
    pending = list(sessions._background_tasks) + list(manager._reap_tasks)
    if pending:
        await asyncio.wait(pending, timeout=30)

    assert len(handle_a.closes) == 1, f"A's child closed {len(handle_a.closes)} times"
    assert handle_b.closes == [] and not info_b.done, "B's child is not touched"
    assert runtime.is_alive() and not runtime.kills
    assert ro.RUNTIME_TENANCY.claims_on(runtime) == 1, "only B's child holds the process"
    await info_b._shared_provider.shutdown()
    await sessions.close_all()
