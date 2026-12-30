"""Session snooze adds no close rule: every close that closes a pinned tab closes a snoozed one.

Driven through the real closes and the real save over a real ``ConversationLog``:
a crewmate's ``session_close`` (``session_control.close_target``) and the close of
a conductor, which closes the workers it opened (``api_chat_slot_delete``). Each
leaves the due time on the closed session's line, so a reopen comes back snoozed.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from chat_test_helpers import _make_state
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
    _slot,
)

from kiro_crew import crew_mode
from kiro_crew.dashboard import chat_handlers as handlers
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard import session_managers
from kiro_crew.dashboard.chat_persistence import _save_slot_to_history
from kiro_crew.dashboard.chat_utils import slot_history_key

DUE = 1_900_000_000.0


class _Req:
    """The few parts of the aiohttp request the delete handler reads."""

    def __init__(self, state, slot: str) -> None:
        self.app = {"state": state}
        self.match_info = {"slot": slot}
        self.query: dict[str, str] = {}

    def get(self, key: str, default: str = "") -> str:
        return default


@pytest.fixture(autouse=True)
def _no_manager_chain(_floor_monkeypatch):
    session_managers.reset_cache()
    _floor_monkeypatch.setattr(sc, "manager_chain_enabled", lambda: False)
    yield
    session_managers.reset_cache()


def _snoozed_worker(state, name: str, creator: str):
    """A worker tab with one message, snoozed until DUE in memory only."""
    worker = state.get_or_create_slot(name)
    worker._created_by = creator
    worker.append("user", "work", ts="2026-01-01T00:00:00+00:00")
    worker.drain()
    worker.snoozed_until = DUE
    return worker


def _save_snoozed(state, worker) -> str:
    """Save *worker*, then put its snooze on the line alone, as the route writes it.

    Returns its history key.
    """
    assert _save_slot_to_history(state, worker, force=True)
    history_key = slot_history_key(worker)
    state.conversation_log.update_metadata(history_key, {"snoozed_until": DUE})
    return history_key


def test_a_crewmates_session_close_closes_a_snoozed_tab_and_keeps_its_due_time(tmp_path):
    state = _make_state(tmp_path)
    state.sessions.remove = AsyncMock()
    conductor = _slot(state, "chat-1")
    worker = _snoozed_worker(state, "chat-7", conductor.key)
    history_key = _save_snoozed(state, worker)

    asyncio.run(sc.close_target(state, caller_session_key=_key(conductor), target=worker.key))

    assert worker.key not in state._slots
    line = state.conversation_log.get_metadata(history_key)
    assert line.get("closed") is True
    assert line["snoozed_until"] == DUE


@pytest.mark.asyncio
async def test_closing_a_conductor_closes_its_snoozed_worker_and_keeps_its_due_time(tmp_path):
    state = _make_state(tmp_path)
    state.sessions.remove = AsyncMock()
    conductor = state.get_or_create_slot("cond")
    conductor.mode = crew_mode.MATE_SLOT_MODE
    worker = _snoozed_worker(state, "w1", "cond")
    # Off the loop, where the save keeps its rename retry (K20 in testing-conventions.md).
    history_key = await asyncio.to_thread(_save_snoozed, state, worker)

    resp = await handlers.api_chat_slot_delete(_Req(state, "cond"))

    body = json.loads(resp.text)
    assert resp.status == 200, body
    assert body.get("closed_workers") == ["w1"]
    assert body.get("failed_workers") == []
    assert "w1" not in state._slots and "cond" not in state._slots
    line = state.conversation_log.get_metadata(history_key)
    assert line.get("closed") is True
    assert line["snoozed_until"] == DUE
