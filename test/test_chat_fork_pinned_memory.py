"""A fork keeps its parent's pinned memory when the child reads the same store.

A pin names a record of one store, so the child of a fork that stays on the parent's
store starts with the parent's pins, and one bound to another store starts with none.
The Fork route and ``session_fork`` share ``fork_slot``, which does the copy.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew import pinned_memory
from kiro_crew.atomic_write import on_event_loop
from kiro_crew.dashboard.chat_utils_slots import slot_history_key

_PINS = pinned_memory.Pins("", (pinned_memory.Pin("fact", "user.target", "r1", 1.0),))


async def _fork(state) -> object:
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat/slots/parent/fork", json={})
        body = await resp.json()
    assert resp.status == 200, body
    return state._slots[body["key"]]


def _seeded_state(tmp_path):
    """Run off the loop, as the product writes: on the loop, a rename Windows
    refuses for a moment gets no retry (``atomic_write``), and the save fails."""
    if on_event_loop():
        raise RuntimeError("_seeded_state called on the event loop: use asyncio.to_thread")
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
    state, parent_key = await asyncio.to_thread(_seeded_state, tmp_path)

    child = await _fork(state)

    assert pinned_memory.load(slot_history_key(child), state.conversation_log) == _PINS
    assert pinned_memory.load(parent_key, state.conversation_log) == _PINS


@pytest.mark.asyncio
async def test_a_fork_onto_another_store_starts_with_none(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state, parent_key = await asyncio.to_thread(_seeded_state, tmp_path)
    real = pinned_memory.chat_binding

    def _binding(key, log=None):
        bound = real(key, log)
        # The child is bound to another store than its parent.
        return bound if key == parent_key else replace(bound, store="member-alice")

    monkeypatch.setattr(pinned_memory, "chat_binding", _binding)

    child = await _fork(state)

    assert pinned_memory.load(slot_history_key(child), state.conversation_log).pins == ()


@pytest.mark.asyncio
async def test_a_fork_carries_only_the_newest_pins_its_header_can_keep(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state, parent_key = await asyncio.to_thread(_seeded_state, tmp_path)
    many = pinned_memory.Pins(
        "", tuple(pinned_memory.Pin("fact", f"user.k{n}", "r1", float(n)) for n in range(6))
    )
    log = state.conversation_log
    assert await asyncio.to_thread(pinned_memory.save, parent_key, _PINS, many, log)
    # A child's header carries fork fields its parent's lacks, so the room is sized
    # from a real child: one fork with room for all six, then one with room for two.
    sized = await _fork(state)
    assert pinned_memory.load(slot_history_key(sized), log).pins == many.pins
    metadata, _ = log.get_metadata_status(slot_history_key(sized))
    metadata = {k: v for k, v in metadata.items() if k != pinned_memory.FIELD}
    two = replace(many, pins=many.pins[-2:])
    room = pinned_memory._line_bytes(metadata, {pinned_memory.FIELD: two.to_json()}) + 20
    monkeypatch.setattr(pinned_memory, "HEADER_MAX_BYTES", room)

    child = await _fork(state)

    kept = pinned_memory.load(slot_history_key(child), log).pins
    assert kept and len(kept) < len(many.pins)
    assert [p.id for p in kept] == [p.id for p in many.pins[-len(kept) :]]
    assert pinned_memory.load(parent_key, log) == many


class _Log:
    """A metadata line per chat; *readable* is what the child's read answers."""

    def __init__(self, readable: bool = True) -> None:
        self.readable = readable

    def get_metadata_status(self, key):
        return ({"_type": "metadata"} if self.readable else {}), self.readable


def _bound(monkeypatch, *, load=None, save=None, binding=None) -> None:
    def _binding(key, log=None):
        if binding is not None:
            raise binding
        return pinned_memory.Binding(key, "", "persistent", log)

    def _load(key, log=None):
        if isinstance(load, Exception):
            raise load
        return _PINS

    monkeypatch.setattr(pinned_memory, "chat_binding", _binding)
    monkeypatch.setattr(pinned_memory, "load", _load)
    monkeypatch.setattr(pinned_memory, "save", save or (lambda *a, **k: True))


def test_carry_copies_the_pins_with_the_room_check(monkeypatch) -> None:
    from kiro_crew.dashboard.chat_fork_pins import carry_pins

    calls = []
    _bound(monkeypatch, save=lambda *a, **k: calls.append(k) or True)
    assert carry_pins(_Log(), "dashboard:p", "dashboard:c") is True
    assert calls[0]["check_room"] is True


@pytest.mark.parametrize(
    "case",
    ["unreadable_child", "not_saved", "no_room", "refused", "header_full", "read_failed"],
)
def test_carry_gives_the_child_nothing_when_it_cannot(monkeypatch, case) -> None:
    from kiro_crew.dashboard.chat_fork_pins import carry_pins

    def _full(*a, **k):
        raise pinned_memory.HeaderFull("dashboard:c")

    saves = {"not_saved": lambda *a, **k: False, "header_full": _full}
    _bound(
        monkeypatch,
        load=pinned_memory.ReadError("dashboard:p") if case == "read_failed" else None,
        save=saves.get(case),
        binding=pinned_memory.Refused("channel_chat") if case == "refused" else None,
    )
    if case == "no_room":
        monkeypatch.setattr(pinned_memory, "HEADER_MAX_BYTES", 0)
    log = _Log(readable=case != "unreadable_child")
    assert carry_pins(log, "dashboard:p", "dashboard:c") is False
