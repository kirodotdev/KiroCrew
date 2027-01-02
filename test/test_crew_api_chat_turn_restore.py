"""A turn that ends while a close has its chat out of the registry: its
``chat.turn.completed`` is written when the close fails and puts the chat back
(``crew_api_chat_turn_events.announce_restored``, called from
``slot_lifecycle._emit_archived_rows``), and never when the close succeeds.

The close handlers run for real on a real dashboard state; only the archive save is
made to fail, and the write is recorded at ``_after``, the step every published end
goes through.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

import pytest
from chat_test_helpers import _make_state
from slot_close_recreation_race_helpers import _no_nudge_service  # noqa: F401
from slot_close_recreation_race_helpers import NAME, _json, _make_stale, _reached, _Req

from kiro_crew.dashboard import chat_handlers as handlers
from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events
from kiro_crew.dashboard.chat_api import slot_lifecycle
from kiro_crew.testing.wait import async_wait_until


@dataclass
class _Writes:
    """Each end that reaches the write step: the slot, the turn, the result, and
    whether the slot was back in the registry then."""

    state: Any
    seen: list[tuple[Any, int, str, bool]] = field(default_factory=list)


@pytest.fixture
def writes(tmp_path, monkeypatch) -> _Writes:
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot(NAME)
    slot.append("user", "watch the PR")
    slot.append("assistant", "watching")
    slot.drain()
    out = _Writes(state)

    async def _after(_previous, _reading, _owner, _row, slot, turn, result) -> None:
        out.seen.append((slot, turn, result, state._slots.get(slot.key) is slot))

    monkeypatch.setattr(turn_events, "_after", _after)
    return out


def _closing_save(
    monkeypatch, writes: _Writes, *, fail: bool = True, release: asyncio.Event | None = None
) -> tuple[asyncio.Event, list[Any]]:
    """The close's archive save: the close's turn ends while the chat is out, then
    the save raises (or, with *fail* false, succeeds)."""
    entered = asyncio.Event()
    ended: list[Any] = []
    real = handlers.save_slot_off_loop

    async def _save(st, slot, *args, **kwargs):
        if kwargs.get("closed"):
            assert writes.state._slots.get(slot.key) is not slot  # the close took it out
            assert turn_events.publish_chat_turn_end(st, slot, 7, "cancelled") is None
            ended.append(slot)
            entered.set()
            if release is not None:
                await release.wait()
            if fail:
                raise RuntimeError("disk wedged")
        return await real(st, slot, *args, **kwargs)

    monkeypatch.setattr(handlers, "save_slot_off_loop", _save)
    return entered, ended


@pytest.mark.asyncio
async def test_a_failed_close_writes_the_turn_end_once_the_chat_is_back(
    monkeypatch, writes
) -> None:
    _entered, ended = _closing_save(monkeypatch, writes)
    resp = await handlers.api_chat_slot_delete(_Req(writes.state, NAME))
    assert resp.status == 500
    slot = ended[0]
    assert writes.state._slots.get(NAME) is slot
    await async_wait_until(lambda: len(writes.seen) >= 1)
    assert writes.seen == [(slot, 7, "cancelled", True)]
    assert slot not in turn_events._DETACHED_ENDS


@pytest.mark.asyncio
async def test_a_failed_cleanup_archive_writes_the_turn_end_once_the_chat_is_back(
    monkeypatch, writes
) -> None:
    _make_stale(writes.state)
    _entered, ended = _closing_save(monkeypatch, writes)
    resp = await handlers.api_chat_slots_cleanup(_Req(writes.state, NAME))
    assert NAME in _json(resp)["failed"]
    slot = ended[0]
    assert writes.state._slots.get(NAME) is slot
    await async_wait_until(lambda: len(writes.seen) >= 1)
    assert writes.seen == [(slot, 7, "cancelled", True)]


@pytest.mark.asyncio
async def test_the_shared_restore_helper_writes_the_held_end(writes) -> None:
    state = writes.state
    slot = state._slots.pop(NAME)
    assert turn_events.publish_chat_turn_end(state, slot, 3, "failed") is None
    assert writes.seen == []
    assert await slot_lifecycle._restore_original_after_failed_close(state, NAME, slot, None)
    await async_wait_until(lambda: len(writes.seen) >= 1)
    assert writes.seen == [(slot, 3, "failed", True)]


@pytest.mark.asyncio
async def test_a_close_that_succeeds_writes_nothing_for_the_turn(monkeypatch, writes) -> None:
    _entered, ended = _closing_save(monkeypatch, writes, fail=False)
    resp = await handlers.api_chat_slot_delete(_Req(writes.state, NAME))
    assert resp.status == 200
    assert NAME not in writes.state._slots
    assert ended and not writes.seen
    # Nothing is pending that could still write it.
    assert not turn_events._PENDING_WRITES


@pytest.mark.asyncio
async def test_a_key_a_replacement_took_writes_nothing_for_the_original(
    monkeypatch, writes
) -> None:
    release = asyncio.Event()
    entered, _ended = _closing_save(monkeypatch, writes, release=release)
    close = asyncio.create_task(handlers.api_chat_slot_delete(_Req(writes.state, NAME)))
    await _reached(entered, close)
    replacement = writes.state.get_or_create_slot(NAME)
    release.set()
    resp = await close
    assert resp.status == 500
    assert writes.state._slots.get(NAME) is replacement
    assert not writes.seen
    assert not turn_events._PENDING_WRITES


@pytest.mark.asyncio
async def test_the_held_end_is_written_before_the_restored_chats_next_turn(writes) -> None:
    state = writes.state
    slot = state._slots.pop(NAME)
    turn_events.publish_chat_turn_end(state, slot, 4, "cancelled")
    state._slots[NAME] = slot
    slot_lifecycle._emit_archived_rows(slot, 0)
    turn_events.publish_chat_turn_end(state, slot, 5, "completed")
    await async_wait_until(lambda: len(writes.seen) >= 2)
    assert [(turn, result) for _slot, turn, result, _back in writes.seen] == [
        (4, "cancelled"),
        (5, "completed"),
    ]
