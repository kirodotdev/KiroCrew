"""A Bot seat whose memory store changes starts its next session with no store memory.

It starts a Bot seat through the real room loop on a real ``SessionManager`` whose
KAS memory setting is on, moves the Bot to another store of its own, re-binds the
seat as the loop does before a turn, and re-acquires the seat's session as the loop
does after a clear. Every seat session start states KAS memory ``disabled``; the
owner's own chat on the same manager states ``read_only``, so the check can see a
session that does read stored memory. The seat's memory call is refused until its
record is re-bound, then lands in the new store and nowhere else.
"""

import asyncio
import contextlib
from unittest.mock import AsyncMock

import pytest
from test_kas_orchestrator_memory import OWNER_CHAT, _resumable_provider
from test_room_seat_bot_memory import (  # noqa: F401 -- env and room are fixtures
    BOT,
    BOT_STORE,
    NEXT_STORE,
    _assert_refused,
    _edit_config,
    _learn,
    _open_next_store,
    _reassign,
    _stores_holding,
    env,
    room,
)

from kiro_crew.acp import kas_memory
from kiro_crew.acp.types import ACP_BACKEND_KAS
from kiro_crew.channel import _reacquire_cleared_session, run_channel_agent
from kiro_crew.config import KiroCrewConfig
from kiro_crew.execution_context import (
    ExecutionContext,
    MemoryStoreRef,
    bind_session_execution,
    read_session_execution,
)
from kiro_crew.session import SessionManager
from kiro_crew.testing.wait import async_wait_until

EARLY_RULE = "lesson sent before the seat is re-bound"
NEXT_RULE = "lesson the seat learns after its bot moved"


@pytest.mark.asyncio
async def test_a_bot_seat_whose_store_changes_starts_its_next_session_with_no_store_memory(
    env, room, monkeypatch  # noqa: F811 -- the imported fixtures, by name
):
    from kiro_crew.channel_seat_memory import refresh_seat_memory

    monkeypatch.setattr(kas_memory, "crew_reachable_by_others", lambda: False)
    monkeypatch.setattr(
        "kiro_crew.session_allocation_parts.get_or_create._session_runs_remotely",
        AsyncMock(return_value=False),
    )
    cfg = KiroCrewConfig()
    cfg.agent.acp_backend = ACP_BACKEND_KAS
    cfg.agent.orchestrator_memory = True
    cfg.session.pool_size = 0
    started: dict[str, list[list[tuple[str, str]]]] = {}

    def factory(session_key=None, agent=None, channel_id=None, **_kwargs):
        runs = started.setdefault(session_key, [])
        provider, modes = _resumable_provider(f"{session_key}-sid-{len(runs)}")
        runs.append(modes)
        return provider

    manager = SessionManager(cfg, provider_factory=factory)
    env.state.sessions = manager
    owner = ExecutionContext(None, MemoryStoreRef("default"), "template", "kirocrew")
    await asyncio.to_thread(bind_session_execution, OWNER_CHAT, owner)
    seat = room.add_agent(role="Seat", agent_name=BOT, task="t")
    loop = asyncio.create_task(run_channel_agent(seat, room, manager))
    try:
        await manager.get_or_create(OWNER_CHAT)
        await async_wait_until(lambda: seat.state == "listening", describe=lambda: seat.state)
        bound_at_start = read_session_execution(seat.session_key).store.legacy_name

        _open_next_store(env)
        _edit_config(env, monkeypatch, _reassign)
        early = await _learn(env, seat, EARLY_RULE)
        await refresh_seat_memory(seat)
        reset = await manager.reset(seat.session_key)
        replacement = await _reacquire_cleared_session(manager, seat)
        learned = await _learn(env, seat, NEXT_RULE)
        bound_after = read_session_execution(seat.session_key).store.legacy_name
    finally:
        loop.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await loop
        await manager.close_all()

    assert started[OWNER_CHAT] == [[(kas_memory.MODE_READ_ONLY, kas_memory.MODE_READ_ONLY)]]
    seat_starts = started[seat.session_key]
    assert reset is True and replacement is not None
    assert len(seat_starts) == 2, seat_starts
    assert all(
        mode == kas_memory.MODE_DISABLED for modes in seat_starts for pair in modes for mode in pair
    ), seat_starts
    assert (bound_at_start, bound_after) == (BOT_STORE, NEXT_STORE)
    _assert_refused(early)
    assert learned.status == 200, learned.text
    assert _stores_holding(env, NEXT_RULE) == [NEXT_STORE]
    assert _stores_holding(env, EARLY_RULE) == []
