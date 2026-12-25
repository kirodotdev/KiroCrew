"""A dashboard save after another writer's size rotation writes each row once, in order.

``ConversationLog.append`` rotates a transcript past ``_SESSION_MAX_BYTES``: it keeps
the newest ``_SESSION_KEEP_LINES`` (200) rows and archives the rest. A dashboard
chat's own save rotates too (``test_save_rotates_dashboard_chat``), but only rows of
its frozen prefix; another writer's append rotates the file under the open slot past
that bound: a workflow result's durable copy (``append_if_absent``), or a channel
transport's turn on a channel tab. The slot's
``_disk_older_count`` still counts the rows older than its window in the file as it
was; the next save must not take that many lines of the rotated file, rows its
window also holds, as its frozen prefix.
"""

from __future__ import annotations

import asyncio
from collections import Counter

import pytest
from chat_test_helpers import _make_state

from kiro_crew.history import mint_row_mid
from kiro_crew.testing.wait import await_until


async def _restored(tmp_path, monkeypatch, turns):
    """A chat of *turns* turns, saved and restored with its newest 500 rows in memory."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    from kiro_crew.dashboard.chat import (
        _history_key_for,
        _save_slot_to_history,
        restore_recent_sessions,
    )

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    for i in range(turns):
        slot.append("user", f"question {i}")
        slot.append("assistant", f"answer {i}")
    slot.drain()
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    # A gateway restart: the chat comes back with its newest 500 rows in memory.
    state._slots.clear()
    restore_recent_sessions(state, window_minutes=9999)
    slot = state._slots["s1"]
    assert slot._disk_older_count == 2 * turns - 500
    assert len(slot.messages) == 500
    key = _history_key_for("s1")
    return state, slot, key, state.conversation_log._path(key)


def _inject_workflow_result(state, key, monkeypatch):
    """A workflow the chat launched finishes: a window row and its durable copy."""
    from kiro_crew.dashboard import workflow_inject

    futures: list = []
    real = workflow_inject.append_if_absent_off_loop

    def _recording(*args, **kwargs):
        future = real(*args, **kwargs)
        futures.append(future)
        return future

    monkeypatch.setattr(workflow_inject, "append_if_absent_off_loop", _recording)
    snapshot = {
        "session_key": key,
        "run_id": "run-1",
        "name": "nightly",
        "status": "finished",
        "result": {"ok": True},
    }
    assert workflow_inject.inject_workflow_result(state, "run-1", snapshot)
    assert futures and futures[0] is not None
    return await_until(futures[0], what="the workflow result's durable copy")


async def _rotate_under(state, slot, key, path, monkeypatch, writer):
    """Another writer's append rotates the chat, which is at the size cap."""
    import kiro_crew.history as history

    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", path.stat().st_size + 50)
    if writer == "workflow_result":
        await _inject_workflow_result(state, key, monkeypatch)
    else:
        # The person types in the tab while the channel side appends its own turn,
        # with the row id a channel transport stamps on it.
        slot.append("user", "typed in the dashboard")
        await asyncio.to_thread(
            state.conversation_log.append, key, "user", "sent from the channel", mid=mint_row_mid()
        )
    assert len(state.conversation_log.read_messages(key)) == history._SESSION_KEEP_LINES
    assert state.conversation_log.rotation_generation(key) == 1


# 260 turns leave a 20-row prefix, fewer rows than the rotation keeps; 400 turns
# leave 300, more than it keeps.
@pytest.mark.asyncio
@pytest.mark.parametrize("turns", [260, 400])
@pytest.mark.parametrize("writer", ["workflow_result", "channel_turn"])
async def test_save_after_rotation_writes_each_row_once(tmp_path, monkeypatch, turns, writer):
    from kiro_crew.dashboard.chat import _save_slot_to_history

    state, slot, key, path = await _restored(tmp_path, monkeypatch, turns)
    await _rotate_under(state, slot, key, path, monkeypatch, writer)
    assert slot._dirty
    await asyncio.to_thread(_save_slot_to_history, state, slot)

    rows = [m.get("content") for m in state.conversation_log.read_messages(key)]
    doubled = sorted(text for text, n in Counter(rows).items() if n > 1)
    assert doubled == [], f"{len(doubled)} rows written twice, e.g. {doubled[:3]}"
    asked = [int(c.split()[1]) for c in rows if c.startswith("question ")]
    assert asked == list(range(turns - 250, turns))
    if writer == "channel_turn":
        assert "sent from the channel" in rows
        assert "typed in the dashboard" in rows
    # The rotation took the rows older than the window, so none is counted, and
    # the slot now counts against the file's generation.
    assert slot._disk_older_count == 0
    assert slot._disk_older_generation == 1


@pytest.mark.asyncio
async def test_rotation_keeping_only_other_writers_rows_orders_them_after_the_window(
    tmp_path, monkeypatch
):
    """Another writer appends more rows than a rotation keeps, so none is the window's."""
    import kiro_crew.history as history
    from kiro_crew.dashboard.chat import _save_slot_to_history

    state, slot, key, path = await _restored(tmp_path, monkeypatch, 400)
    notes = 250
    for i in range(notes - 1):
        await asyncio.to_thread(
            state.conversation_log.append, key, "assistant", f"note {i}", mid=mint_row_mid()
        )
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", path.stat().st_size + 50)
    await asyncio.to_thread(
        state.conversation_log.append, key, "assistant", f"note {notes - 1}", mid=mint_row_mid()
    )
    assert len(state.conversation_log.read_messages(key)) == history._SESSION_KEEP_LINES
    slot.append("user", "typed in the dashboard")
    await asyncio.to_thread(_save_slot_to_history, state, slot)

    rows = [m.get("content") for m in state.conversation_log.read_messages(key)]
    kept = [f"note {i}" for i in range(notes - history._SESSION_KEEP_LINES, notes)]
    window = [m.get("content") for m in slot.messages]
    assert len(rows) == len(set(rows)) == len(window) + len(kept)
    assert set(rows) == set(window + kept)
    # The kept notes are newer than every restored row, so they follow them.
    assert [r for r in rows if r.startswith("note ")] == kept
    assert rows[:500] == window[:500]


@pytest.mark.asyncio
async def test_a_rewind_after_a_rotated_save_keeps_the_rows_folded_since(tmp_path, monkeypatch):
    """After the rotated save the count holds again: a rewind keeps the rows released into it."""
    from kiro_crew.dashboard.chat import _save_slot_to_history

    state, slot, key, path = await _restored(tmp_path, monkeypatch, 400)
    await _rotate_under(state, slot, key, path, monkeypatch, "workflow_result")
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    slot._dirty = False
    saved = [m.get("content") for m in state.conversation_log.read_messages(key)]
    assert len(saved) == len(set(saved)) == 501
    # The idle chat hands its older saved rows back to the file.
    assert slot.release_saved_head(100) == 401
    assert slot._disk_older_count == 401

    del slot.messages[-2:]
    slot._pending_rewrite = True
    await asyncio.to_thread(_save_slot_to_history, state, slot, [dict(m) for m in slot.messages])

    assert [m.get("content") for m in state.conversation_log.read_messages(key)] == saved[:-2]


@pytest.mark.asyncio
async def test_a_recount_whose_first_row_reads_differently_on_disk_keeps_the_count(
    tmp_path, monkeypatch
):
    """A tab whose count was read under no recorded generation counts again on its first save.

    Nobody rotated the file since. Its first window row reads differently in memory (no id,
    other text, as a redacted channel row can), so the next window row places the count.
    """
    from kiro_crew.dashboard.chat import _save_slot_to_history

    state, slot, key, path = await _restored(tmp_path, monkeypatch, 400)
    slot._disk_older_generation = 7
    first = slot.messages[0]
    first.get("meta", {}).pop("mid", None)
    first["content"] = "the first row as the tab shows it"
    slot.append("user", "typed in the dashboard")
    await asyncio.to_thread(_save_slot_to_history, state, slot)

    assert slot._disk_older_count == 300
    rows = [m.get("content") for m in state.conversation_log.read_messages(key)]
    assert rows[:2] == ["question 0", "answer 0"]
    assert rows.count("answer 399") == 1
