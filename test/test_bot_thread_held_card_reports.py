"""A worker's report reaches a Bot thread that a restart left with a held queue card.

The card is a queued prompt the startup restore brings back for its person; it never
sends on its own, so it must not keep the thread's report flush waiting.
"""

from __future__ import annotations

import sys
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_ready_kiro_prerequisite

import kiro_crew.dashboard.chat_persistence  # noqa: F401
from kiro_crew import members as members_mod
from kiro_crew.dashboard import mate_thread_wakes as wakes
from kiro_crew.dashboard import mate_welcome
from kiro_crew.dashboard.chat_persistence import _save_slot_to_history, restore_recent_sessions
from kiro_crew.dashboard.slot_queue_repository import is_held_queue_entry
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.history import ConversationLog


@pytest.fixture(autouse=True)
def _env(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)

    def ident(name):
        return ("atlas", members_mod.DM_SLOT_MODE) if name.startswith("member-") else None

    for mod in list(sys.modules.values()):
        if getattr(mod, "__name__", "").startswith("kiro_crew.dashboard") and hasattr(
            mod, "_member_restore_identity"
        ):
            _floor_monkeypatch.setattr(mod, "_member_restore_identity", ident)


@pytest.fixture
def dispatched(monkeypatch):
    calls = []
    monkeypatch.setattr(
        mate_welcome, "dispatch_hidden_turn", lambda st, slot, prompt, **kw: calls.append(slot.key)
    )
    monkeypatch.setattr(wakes, "page_line", lambda slug: "")
    monkeypatch.setattr(wakes, "board_line", lambda *a: "")
    monkeypatch.setattr(mate_welcome, "hidden_turn_language", lambda *a: "")
    return calls


def _state(tmp_path):
    sessions = MagicMock(count=0, remove=AsyncMock(), recycle_background=AsyncMock())
    sessions.get_pid = MagicMock(return_value=None)
    st = DashboardState(
        sessions=sessions,
        crons=MagicMock(list_jobs=MagicMock(return_value=[]), status=MagicMock(return_value={})),
        lessons=MagicMock(load_all=MagicMock(return_value=[])),
        start_time=0.0,
        conversation_log=ConversationLog(base_dir=tmp_path),
    )
    st.kiro_prerequisite_service = _make_ready_kiro_prerequisite()
    st.broadcast_ws = MagicMock()
    return st


@pytest.mark.asyncio
@pytest.mark.parametrize("with_card", [False, True])
async def test_a_worker_report_reaches_a_restored_bot_thread(tmp_path, dispatched, with_card):
    state = _state(tmp_path)
    bot = state.get_or_create_slot("member-atlas", agent="atlas", mode=members_mod.DM_SLOT_MODE)
    bot.append("user", "the running turn")
    bot.drain()
    if with_card:
        bot.queue_append("my follow-up")
    _save_slot_to_history(state, bot, closed=False)
    del state._slots[bot.key]
    restore_recent_sessions(state, window_minutes=0)  # what a restart runs
    bot = state._slots["member-atlas"]
    assert [is_held_queue_entry(e) for e in bot._queue] == ([True] if with_card else [])

    worker = state.get_or_create_slot("chat-worker-1")
    worker._created_by, worker._lineage_minted = bot.key, True
    wakes.note_turn_end(state, worker, "finding: the build passed")
    for task in list(state._mate_wake_tasks.values()):
        await task

    assert dispatched == ["member-atlas"]
    assert list(wakes._pending(state).get(bot.key, {})) == []
