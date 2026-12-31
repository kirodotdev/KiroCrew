"""A tab's whole-history load and its channel refresh take another writer's rows once.

A finished dashboard turn saves its rows and then leaves a ``done`` row in the tab's
window that the transcript never stores. ``GET /api/chat/slots/{slot}`` with no page
arguments returns the whole session and first adds the rows the file holds past the
window; the channel tab's refresh does the same for a channel-bound tab. Each test
saves through the real save path and lets another writer append to the same
transcript. The full load must return exactly the window's rows plus the appended
ones, in order, and on both paths a row the last save kept for the other writer is
in the file once after the next save, whether the refresh appends it to the window or
rebuilds the window around it. A transcript whose rows do not line up with
the window (rotation), a tab with a row not yet saved and a tab whose turn is still
streaming are left alone by the full load.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew.dashboard import channel_slots
from kiro_crew.dashboard.chat_utils_slots import slot_history_key
from kiro_crew.history import _safe_key

TAB_TURN = [("user", "typed in the tab"), ("assistant", "answered in the tab")]
FOREIGN = [("user", "written by another writer"), ("assistant", "answered elsewhere")]
CHANNEL_KEY = "slack:1785370133.085470"


@pytest.fixture()
def state(tmp_path: Any) -> Any:
    st = _make_state(tmp_path)
    st.push_slots_update = lambda: None  # type: ignore[method-assign]
    return st


def _tab_after_a_finished_turn(state: Any, saved_again: bool = False) -> tuple[Any, str]:
    slot = state.get_or_create_slot("s1")
    for role, content in TAB_TURN:
        slot.append(role, content)
    if saved_again:
        # A later save also covers the turn-end row (no save writes it).
        slot.append("done", "", "done")
        slot.drain()
        state.flush_slot_now(slot)
    else:
        # The turn saves its rows, then appends the turn-end row.
        slot.drain()
        state.flush_slot_now(slot)
        slot.append("done", "", "done")
        slot.drain()
    key = slot_history_key(slot)
    on_disk = [(m["role"], m["content"]) for m in state.conversation_log.read_messages(key)]
    assert on_disk == TAB_TURN, on_disk
    assert slot.messages[-1]["role"] == "done" and not slot._dirty
    assert slot._disk_older_count == 0, "precondition: the window is the whole session"
    return slot, key


def _durable(rows: list[dict[str, Any]]) -> list[tuple[str, str]]:
    return [(m["role"], m["content"]) for m in rows if m["role"] != "done"]


async def _full_load(state: Any, slot_name: str = "s1") -> list[tuple[str, str]]:
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.get(f"/api/chat/slots/{slot_name}")
        assert resp.status == 200
        return _durable((await resp.json())["messages"])


def _kept_for_another_writer(state: Any, slot: Any, key: str, inside: bool = False) -> None:
    """Let another writer's row land before the tab's turn is saved, then save the turn.

    The save keeps that row as the other writer's line, placed by its stamp: after
    the turn's answer, or (*inside*) between the turn's question and its answer.
    The stamps are set apart so a coarse clock cannot reorder them.
    """
    start = datetime.fromisoformat(slot.messages[-1]["ts"])
    for i, (role, content) in enumerate(TAB_TURN):
        slot.append(role, content, ts=(start + timedelta(seconds=1 + 2 * i)).isoformat())
    slot.drain()
    role, content = FOREIGN[1]
    ts = (start + timedelta(seconds=2 if inside else 4)).isoformat()
    state.conversation_log.append(
        key, role, content, entry={"role": role, "content": content, "ts": ts}
    )
    state.flush_slot_now(slot)
    on_disk = [m["content"] for m in state.conversation_log.read_messages(key)]
    where = on_disk.index(FOREIGN[1][1]) - on_disk.index(TAB_TURN[0][1])
    assert where == (1 if inside else 2), f"precondition: the save kept the row there: {on_disk}"
    slot.append("done", "", "done")
    slot.drain()


def _written_once_after_the_next_save(state: Any, slot: Any, key: str) -> None:
    assert FOREIGN[1] in _durable(slot.messages), f"the window: {_durable(slot.messages)}"
    slot.append("user", "the next question")
    slot.drain()
    state.flush_slot_now(slot)
    on_disk = [m["content"] for m in state.conversation_log.read_messages(key)]
    assert on_disk.count(FOREIGN[1][1]) == 1, f"the transcript after the next save: {on_disk}"
    assert on_disk[-1] == "the next question", on_disk


@pytest.mark.asyncio
@pytest.mark.parametrize("saved_again", [False, True], ids=["turn-save", "later-save"])
@pytest.mark.parametrize("appended", [1, 2])
async def test_the_full_load_returns_rows_appended_after_a_finished_turn(
    state: Any, appended: int, saved_again: bool
) -> None:
    slot, key = _tab_after_a_finished_turn(state, saved_again)
    for role, content in FOREIGN[:appended]:
        state.conversation_log.append(key, role, content)

    got = await _full_load(state)

    assert got == TAB_TURN + FOREIGN[:appended], f"the full load: {got}"
    assert _durable(slot.messages) == got, f"the window after the full load: {slot.messages}"


@pytest.mark.asyncio
async def test_a_row_the_save_kept_is_written_once_after_the_full_load(state: Any) -> None:
    slot = state.get_or_create_slot("s1")
    slot.append("user", "an earlier question")
    slot.drain()
    state.flush_slot_now(slot)
    key = slot_history_key(slot)
    _kept_for_another_writer(state, slot, key)

    got = await _full_load(state)
    assert FOREIGN[1] in got, f"the full load: {got}"
    _written_once_after_the_next_save(state, slot, key)


@pytest.mark.asyncio
@pytest.mark.parametrize("inside", [False, True], ids=["appended", "rebuilt"])
async def test_a_row_the_save_kept_is_written_once_after_a_channel_refresh(
    state: Any, tmp_path: Any, inside: bool
) -> None:
    path = tmp_path / f"{_safe_key(CHANNEL_KEY)}.jsonl"
    path.write_text(
        json.dumps({"_type": "metadata", "created_at": "2026-07-30T00:00:00"}) + "\n",
        encoding="utf-8",
    )
    state.conversation_log.append(CHANNEL_KEY, "user", "an earlier question")
    slot = channel_slots.surface_channel_session(
        state,
        {"key": _safe_key(CHANNEL_KEY), "title": "Ship the thing"},
        state.conversation_log.get_metadata(CHANNEL_KEY),
        state.conversation_log.read_messages_chained(CHANNEL_KEY),
        session_key=CHANNEL_KEY,
    )
    assert slot is not None and slot_history_key(slot) == CHANNEL_KEY
    _kept_for_another_writer(state, slot, CHANNEL_KEY, inside)

    # A row after the window is appended to it; one inside it does not line up with
    # the window, so the refresh rebuilds the window from the file.
    added = await channel_slots.refresh_linked_channel_slot(state, CHANNEL_KEY)
    assert added == (0 if inside else 1), added
    _written_once_after_the_next_save(state, slot, CHANNEL_KEY)


@pytest.mark.asyncio
async def test_a_rotated_transcript_is_not_added_by_the_full_load(state: Any) -> None:
    slot, key = _tab_after_a_finished_turn(state)
    path = state.conversation_log._path(key)
    lines = path.read_text(encoding="utf-8").splitlines()
    # Rotation archives the head: the file now starts one row later.
    path.write_text("\n".join([lines[0], *lines[2:]]) + "\n", encoding="utf-8")
    assert json.loads(lines[2])["content"] == TAB_TURN[1][1]
    for role, content in FOREIGN:
        state.conversation_log.append(key, role, content)

    await _full_load(state)

    assert _durable(slot.messages) == TAB_TURN, "rows were added from a transcript that rotated"


@pytest.mark.asyncio
async def test_a_tab_with_a_row_not_yet_saved_is_left_for_the_next_save(state: Any) -> None:
    slot, key = _tab_after_a_finished_turn(state)
    slot.append("user", "typed, not saved yet")
    slot.drain()
    state.conversation_log.append(key, *FOREIGN[0])

    await _full_load(state)

    assert _durable(slot.messages) == [*TAB_TURN, ("user", "typed, not saved yet")], slot.messages


@pytest.mark.asyncio
async def test_a_turn_still_streaming_is_left_alone_by_the_full_load(state: Any) -> None:
    slot = state.get_or_create_slot("s1")
    for role, content in TAB_TURN:
        slot.append(role, content)
    slot.drain()
    state.flush_slot_now(slot)
    state.conversation_log.append(slot_history_key(slot), *FOREIGN[0])
    slot.task = asyncio.get_running_loop().create_future()
    slot.append("chunk", "the next reply, streaming")
    try:
        await _full_load(state)
    finally:
        slot.task.cancel()
        slot.task = None

    roles = [m["role"] for m in slot.messages]
    assert roles == ["user", "assistant", "chunk"], f"the window after the full load: {roles}"
    assert slot._pending and slot._pending[-1]["role"] == "chunk", "the live frame was drained"
