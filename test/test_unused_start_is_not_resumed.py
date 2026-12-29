"""A start nobody prompted is not resumed, and a process with MCP off waits for no report.

Two costs a switch on an unused chat paid before its first reply:

* An agent, model or workspace switch on a chat whose session no turn ever
  prompted (an eager prewarm) reset that session but kept its resume pointer. The
  replacement then refused its own eager start as a resume and the first turn
  tried a ``session/load`` of a session with no turn in it, which the load
  refuses, before starting fresh. ``reset(forget_unused_start=True)`` drops that
  pointer, and only for a session still holding its fresh first-turn observation.
  The prewarm cap's eviction (``remove_if_unclaimed``), a queued reset consumed
  before a turn (``_consume_pending_reset``), the retire of what a refused
  app-owned turn finds registered (``_retire_app_agent_session``), a chat close
  and a bulk archive make the same decision. So do a session environment switch,
  the channel thread commands and the end-session action, tested beside their
  other cases.
* A KAS process spawned for a tool-less agent has MCP switched off, so no server
  can report; the post-``set_mode`` drain still held for a first report until its
  ceiling. It now passes no ceiling for such a process.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_runner_coverage_helpers import _slot, _state
from chat_test_helpers import _make_state
from slot_close_recreation_race_helpers import _Req

from kiro_crew.acp import runtime_session_load
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.types import ACP_BACKEND_KAS
from kiro_crew.config import KiroCrewConfig
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.chat_handlers import api_chat_slots_cleanup, close_slot
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.history import ConversationLog
from kiro_crew.session import FirstTurnState, SessionManager, _Session
from kiro_crew.start_priority import StartPriority

_KEY = "dashboard:unused-start"


def _provider() -> MagicMock:
    provider = MagicMock()
    provider.is_process_alive = lambda: True
    provider.is_alive = lambda: True
    provider.has_active_turn = lambda: False
    provider.has_unfinished_turn = lambda: False
    provider.shutdown = AsyncMock()
    return provider


def _manager_with(first_turn: FirstTurnState, key: str = _KEY) -> SessionManager:
    manager = SessionManager(KiroCrewConfig(), provider_factory=lambda **_: _provider())
    manager._session_map.set(key, "sid-of-the-start")
    manager._sessions[key] = _Session(provider=_provider(), first_turn=first_turn)
    return manager


def _stored_sid(manager: SessionManager, key: str = _KEY) -> str | None:
    return (manager._session_map._data.get(key) or {}).get("sid") or None


@pytest.mark.asyncio
async def test_a_start_no_turn_prompted_loses_its_resume_pointer() -> None:
    manager = _manager_with(FirstTurnState.FRESH)

    assert await manager.reset(_KEY, skip_if_busy=True, forget_unused_start=True) is True

    assert _stored_sid(manager) is None
    # Nothing was thrown away, so the successor's first turn is not made amnesiac.
    assert _KEY not in manager._lifecycle_boundary()._suppress_replay


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "first_turn",
    [FirstTurnState.NOTHING_ARMED, FirstTurnState.RESUMED],
    ids=["a-turn-claimed-it", "a-resumed-conversation"],
)
async def test_a_session_with_a_conversation_keeps_its_resume_pointer(
    first_turn: FirstTurnState,
) -> None:
    manager = _manager_with(first_turn)

    assert await manager.reset(_KEY, skip_if_busy=True, forget_unused_start=True) is True

    assert _stored_sid(manager) == "sid-of-the-start"


@pytest.mark.asyncio
async def test_a_plain_reset_keeps_the_pointer_of_an_unused_start() -> None:
    manager = _manager_with(FirstTurnState.FRESH)

    assert await manager.reset(_KEY, skip_if_busy=True) is True

    assert _stored_sid(manager) == "sid-of-the-start"


@pytest.mark.asyncio
async def test_a_declined_reset_keeps_the_pointer() -> None:
    manager = _manager_with(FirstTurnState.FRESH)
    await manager._sessions[_KEY].semaphore.acquire()  # a turn holds the session

    assert await manager.reset(_KEY, skip_if_busy=True, forget_unused_start=True) is False

    assert _stored_sid(manager) == "sid-of-the-start"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("first_turn", "sid_after"),
    [(FirstTurnState.FRESH, None), (FirstTurnState.RESUMED, "sid-of-the-start")],
    ids=["an-unused-start", "a-resumed-conversation"],
)
async def test_the_prewarm_cap_eviction_forgets_only_an_unused_start(
    first_turn: FirstTurnState, sid_after: str | None
) -> None:
    manager = _manager_with(first_turn)

    assert await manager.remove_if_unclaimed(_KEY) is True

    assert _stored_sid(manager) == sid_after


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("first_turn", "sid_after"),
    [(FirstTurnState.FRESH, None), (FirstTurnState.RESUMED, "sid-of-the-start")],
    ids=["an-unused-start", "a-resumed-conversation"],
)
async def test_a_queued_reset_forgets_only_an_unused_start(
    tmp_path, first_turn: FirstTurnState, sid_after: str | None
) -> None:
    manager = _manager_with(first_turn)
    state, slot = _state(tmp_path), _slot()
    state.sessions = manager
    slot.linked_session_key = _KEY
    slot._pending_reset_history_key = _KEY

    with patch.object(chat_runner, "subagents_attached_async", AsyncMock(return_value=False)):
        assert await chat_runner._consume_pending_reset(state, slot) is True

    assert _stored_sid(manager) == sid_after
    assert slot._pending_reset_history_key is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("first_turn", "sid_after"),
    [(FirstTurnState.FRESH, None), (FirstTurnState.RESUMED, "sid-of-the-start")],
    ids=["an-unused-start", "a-resumed-conversation"],
)
async def test_an_app_turn_refusal_forgets_only_an_unused_start(
    tmp_path, first_turn: FirstTurnState, sid_after: str | None
) -> None:
    manager = _manager_with(first_turn)
    state, slot = _state(tmp_path), _slot()
    state.sessions = manager

    await chat_runner._retire_app_agent_session(state, slot, _KEY)

    assert _KEY not in manager._sessions
    assert _stored_sid(manager) == sid_after


@pytest.mark.asyncio
@pytest.mark.parametrize("close", ["tab-close", "bulk-archive"])
@pytest.mark.parametrize(
    ("first_turn", "sid_after"),
    [(FirstTurnState.FRESH, None), (FirstTurnState.RESUMED, "sid-of-the-start")],
    ids=["an-unused-start", "a-resumed-conversation"],
)
async def test_a_chat_close_forgets_only_an_unused_start(
    tmp_path, monkeypatch, close: str, first_turn: FirstTurnState, sid_after: str | None
) -> None:
    monkeypatch.setattr("kiro_crew.autonudge._INSTANCE", None)
    state = _make_state(tmp_path)
    state.conversation_log = ConversationLog()
    slot = state.get_or_create_slot("closing")
    key = slot_history_key(slot)
    manager = _manager_with(first_turn, key)
    state.sessions.remove = manager.remove

    if close == "tab-close":
        await close_slot(state, slot, slot.key)
    else:
        slot.created_at = "2020-01-01T00:00:00+00:00"
        assert (await api_chat_slots_cleanup(_Req(state, slot.key))).status == 200

    assert state.get_slot(slot.key) is None
    assert key not in manager._sessions
    assert _stored_sid(manager, key) == sid_after


_NO_SERVERS: dict[str, Any] = {
    "mcpServers": [],
    "_meta": {"kiro": {"customAgents": [{"id": "lite", "tools": [], "includeMcpJson": False}]}},
}


@pytest.fixture
def runtime(tmp_path, monkeypatch) -> AcpRuntime:
    monkeypatch.setattr(runtime_session_load, "_declared_governed", lambda: False)
    return AcpRuntime(work_dir=tmp_path / "ws", sandbox_mode="off", acp_backend=ACP_BACKEND_KAS)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("switched_off", "ceiling"),
    [(True, 0.0), (False, None)],
    ids=["mcp-switched-off", "mcp-on"],
)
async def test_the_drain_holds_for_a_report_only_where_one_can_come(
    runtime: AcpRuntime, switched_off: bool, ceiling: float | None
) -> None:
    runtime._mcp_switched_off = switched_off
    handle = MagicMock()
    handle.drain_init = AsyncMock()
    handle.settle_kas_model_select = AsyncMock()

    await runtime._wait_managed_mcp(handle, _NO_SERVERS, "lite", 1.0, 0, StartPriority.FOREGROUND)

    handle.drain_init.assert_awaited_once_with(stale_report_frames=0, no_report_ceiling=ceiling)
