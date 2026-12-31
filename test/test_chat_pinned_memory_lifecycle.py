"""A chat's pins outlive closing the tab, reopening it, resetting it and a restart.

The pins live on the chat's transcript metadata line, so every path that keeps the
transcript keeps them: closing a tab leaves the transcript in History, reopening it
loads the same transcript, a conversation reset drops only the agent's session, and
a gateway restart reads the line from disk again.
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state, close_before_resume
from session_control_revive_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _settle_metadata_rewrite_before_read,
)

from kiro_crew import pinned_memory
from kiro_crew.atomic_write import on_event_loop
from kiro_crew.dashboard.chat_handlers import api_chat_slot_reset_conversation
from kiro_crew.dashboard.chat_utils_slots import slot_history_key

_PINS = pinned_memory.Pins("", (pinned_memory.Pin("fact", "user.target", "r1", 1.0),))


def _seeded_state(tmp_path):
    """Run off the loop, as the product writes: on the loop, a rename Windows
    refuses for a moment gets no retry (``atomic_write``), and the save fails."""
    if on_event_loop():
        raise RuntimeError("_seeded_state called on the event loop: use asyncio.to_thread")
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("pinned")
    slot.append("user", "Reply in Chinese for the rest of this chat.", "msg msg-u")
    slot.append("assistant", "好的。", "msg msg-a")
    state.flush_slot_now(slot)
    key = slot_history_key(slot)
    assert pinned_memory.save(key, pinned_memory.Pins(), _PINS, state.conversation_log)
    return state, key


async def _close(client) -> None:
    resp = await client.delete("/api/chat/slots/pinned")
    assert resp.status == 200, await resp.text()


@pytest.mark.asyncio
async def test_closing_the_tab_keeps_the_pins(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state, key = await asyncio.to_thread(_seeded_state, tmp_path)

    async with TestClient(TestServer(_make_app(state))) as client:
        await _close(client)

    assert "pinned" not in state._slots
    assert pinned_memory.load(key, state.conversation_log) == _PINS


@pytest.mark.asyncio
async def test_reopening_a_closed_chat_keeps_the_pins(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state, key = await asyncio.to_thread(_seeded_state, tmp_path)

    async with TestClient(TestServer(_make_app(state))) as client:
        await _close(client)
        # A resume in the same clock tick as the close refuses; Windows ticks ~15.6 ms.
        await asyncio.to_thread(close_before_resume, state.conversation_log, key)
        resp = await client.post("/api/chat/slots/pinned/resume", json={"key": key})
        assert resp.status == 200, await resp.text()

    assert slot_history_key(state._slots["pinned"]) == key
    assert pinned_memory.load(key, state.conversation_log) == _PINS


@pytest.mark.asyncio
async def test_resetting_the_conversation_keeps_the_pins(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state, key = await asyncio.to_thread(_seeded_state, tmp_path)
    app = _make_app(state)
    app.router.add_post(
        "/api/chat/slots/{slot}/reset-conversation", api_chat_slot_reset_conversation
    )

    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat/slots/pinned/reset-conversation", json={})
        assert resp.status == 200, await resp.text()

    state.sessions.discard_conversation.assert_awaited_once()
    assert pinned_memory.load(key, state.conversation_log) == _PINS


@pytest.mark.asyncio
async def test_the_real_discard_leaves_the_pins(tmp_path, monkeypatch) -> None:
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.session import SessionManager

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state, key = await asyncio.to_thread(_seeded_state, tmp_path)
    manager = SessionManager(KiroCrewConfig(), provider_factory=MagicMock())

    await manager.discard_conversation(key, replay=True, skip_if_busy=True)

    assert pinned_memory.load(key, state.conversation_log) == _PINS


def test_a_restart_reads_the_pins_back_from_disk(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state, key = _seeded_state(tmp_path)

    # A new process: a fresh state and conversation log over the same files.
    restarted = _make_state(tmp_path)

    assert restarted.conversation_log is not state.conversation_log
    assert pinned_memory.load(key, restarted.conversation_log) == _PINS
