"""An open tab's self-heal adds the rows another writer appended after a finished turn.

A finished dashboard turn saves its rows and then leaves a ``done`` row in the tab's
window that the transcript never stores. Each test saves one dashboard turn through
the real save path, lets another writer append to the same transcript, and runs the
self-heal that the resume of an open tab and the thread-parent lookup run first. The
window must gain exactly the appended rows, in order, and a row the save kept for the
other writer is written once after the window takes it in. A transcript whose rows do
not line up with the window (rotation), a tab with a row not yet saved and a tab whose
turn is still streaming are left alone.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta
from typing import Any

import pytest
from chat_test_helpers import _make_state

from kiro_crew.dashboard.chat_handlers import _reconcile_slot_window
from kiro_crew.dashboard.chat_utils_slots import slot_history_key

TAB_TURN = [("user", "typed in the tab"), ("assistant", "answered in the tab")]
FOREIGN = [("user", "written by another writer"), ("assistant", "answered elsewhere")]


def _tab_after_a_finished_turn(tmp_path: Any, saved_again: bool = False) -> tuple[Any, Any, str]:
    state = _make_state(tmp_path)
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
    return state, slot, key


def _durable(slot: Any) -> list[tuple[str, str]]:
    return [(m["role"], m["content"]) for m in slot.messages if m["role"] != "done"]


@pytest.mark.parametrize("saved_again", [False, True], ids=["turn-save", "later-save"])
@pytest.mark.parametrize("appended", [1, 2])
def test_rows_appended_after_a_finished_turn_reach_the_window(
    tmp_path: Any, appended: int, saved_again: bool
) -> None:
    state, slot, key = _tab_after_a_finished_turn(tmp_path, saved_again)
    for role, content in FOREIGN[:appended]:
        state.conversation_log.append(key, role, content)

    asyncio.run(_reconcile_slot_window(state, slot))

    got = _durable(slot)
    assert got == TAB_TURN + FOREIGN[:appended], f"the window after the self-heal: {got}"


def test_a_row_the_save_kept_for_another_writer_reaches_the_window_once(tmp_path: Any) -> None:
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    slot.append("user", "an earlier question")
    slot.drain()
    state.flush_slot_now(slot)
    key = slot_history_key(slot)
    for role, content in TAB_TURN:
        slot.append(role, content)
    slot.drain()
    # Another writer's row lands before the turn is saved, so the save keeps it as that
    # writer's line. Its stamp is set past the answer's so a coarse clock cannot order it
    # before the turn.
    role, content = FOREIGN[1]
    ts = (datetime.fromisoformat(slot.messages[-1]["ts"]) + timedelta(seconds=1)).isoformat()
    state.conversation_log.append(
        key, role, content, entry={"role": role, "content": content, "ts": ts}
    )
    state.flush_slot_now(slot)
    slot.append("done", "", "done")
    slot.drain()

    asyncio.run(_reconcile_slot_window(state, slot))
    slot.append("user", "the next question")
    slot.drain()
    state.flush_slot_now(slot)

    assert FOREIGN[1] in _durable(slot), f"the window after the self-heal: {_durable(slot)}"
    on_disk = [m["content"] for m in state.conversation_log.read_messages(key)]
    assert on_disk.count(FOREIGN[1][1]) == 1, f"the transcript after the next save: {on_disk}"
    assert on_disk[-1] == "the next question", on_disk


def test_a_rotated_transcript_is_not_appended(tmp_path: Any) -> None:
    state, slot, key = _tab_after_a_finished_turn(tmp_path)
    path = state.conversation_log._path(key)
    lines = path.read_text(encoding="utf-8").splitlines()
    # Rotation archives the head: the file now starts one row later.
    path.write_text("\n".join([lines[0], *lines[2:]]) + "\n", encoding="utf-8")
    assert json.loads(lines[2])["content"] == TAB_TURN[1][1]
    for role, content in FOREIGN:
        state.conversation_log.append(key, role, content)

    asyncio.run(_reconcile_slot_window(state, slot))

    assert _durable(slot) == TAB_TURN, "rows were appended from a transcript that rotated"


def test_a_tab_with_a_row_not_yet_saved_is_left_for_the_next_save(tmp_path: Any) -> None:
    state, slot, key = _tab_after_a_finished_turn(tmp_path)
    slot.append("user", "typed, not saved yet")
    slot.drain()
    state.conversation_log.append(key, *FOREIGN[0])

    asyncio.run(_reconcile_slot_window(state, slot))

    assert _durable(slot) == [*TAB_TURN, ("user", "typed, not saved yet")], _durable(slot)


def test_a_turn_still_streaming_is_left_alone(tmp_path: Any) -> None:
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    for role, content in TAB_TURN:
        slot.append(role, content)
    slot.drain()
    state.flush_slot_now(slot)
    key = slot_history_key(slot)
    state.conversation_log.append(key, *FOREIGN[0])

    async def heal_while_the_next_reply_streams() -> None:
        slot.task = asyncio.get_running_loop().create_future()
        slot.append("chunk", "the next reply, streaming")
        try:
            await _reconcile_slot_window(state, slot)
        finally:
            slot.task.cancel()
            slot.task = None

    asyncio.run(heal_while_the_next_reply_streams())

    roles = [m["role"] for m in slot.messages]
    assert roles == ["user", "assistant", "chunk"], f"the window after the self-heal: {roles}"
    assert slot._pending and slot._pending[-1]["role"] == "chunk", "the live frame was drained"
