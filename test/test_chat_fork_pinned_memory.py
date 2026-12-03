"""A fork keeps its parent's pinned memory when the child reads the same store.

A pin names a record of one store, so the child of a fork that stays on the parent's
store starts with the parent's pins, and one bound to another store starts with none.
The Fork route and ``session_fork`` share ``fork_slot``, which does the copy.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew import pinned_memory
from kiro_crew.dashboard.chat_utils_slots import slot_history_key

_PINS = pinned_memory.Pins("", (pinned_memory.Pin("fact", "user.target", "r1", 1.0),))


async def _fork(state) -> object:
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat/slots/parent/fork", json={})
        body = await resp.json()
    assert resp.status == 200, body
    return state._slots[body["key"]]


def _seeded_state(tmp_path):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("parent")
    slot.append("user", "Reply in Chinese for the rest of this chat.", "msg msg-u")
    slot.append("assistant", "好的。", "msg msg-a")
    state.flush_slot_now(slot)
    key = slot_history_key(slot)
    assert pinned_memory.save(key, pinned_memory.Pins(), _PINS, state.conversation_log)
    return state, key


@pytest.mark.asyncio
async def test_a_same_store_fork_carries_the_pins(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state, parent_key = _seeded_state(tmp_path)

    child = await _fork(state)

    assert pinned_memory.load(slot_history_key(child), state.conversation_log) == _PINS
    assert pinned_memory.load(parent_key, state.conversation_log) == _PINS


@pytest.mark.asyncio
async def test_a_fork_onto_another_store_starts_with_none(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state, parent_key = _seeded_state(tmp_path)
    real = pinned_memory.chat_binding

    def _binding(key, log=None):
        bound = real(key, log)
        # The child is bound to another store than its parent.
        return bound if key == parent_key else replace(bound, store="member-alice")

    monkeypatch.setattr(pinned_memory, "chat_binding", _binding)

    child = await _fork(state)

    assert pinned_memory.load(slot_history_key(child), state.conversation_log).pins == ()
