"""A dashboard chat's own save rotates an oversized transcript, keeping its window's rows.

A chat written only by its slot saves (a Bot) never meets ``ConversationLog.append``'s
rotation, so the save rotates it, and only rows older than the open window may leave
the file. The segment it cuts outlives archive retention, as live rows do.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from collections import Counter
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew import history_archive_text
from kiro_crew.history import ConversationLog


@pytest.mark.asyncio
async def test_save_rotates_only_the_frozen_prefix(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    import kiro_crew.history as history
    from kiro_crew.dashboard.chat import (
        _history_key_for,
        _save_slot_to_history,
        restore_recent_sessions,
    )

    turns = 400
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    for i in range(turns):
        slot.append("user", f"question {i}")
        slot.append("assistant", f"answer {i}")
    slot.drain()
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    state._slots.clear()
    restore_recent_sessions(state, window_minutes=9999)
    slot = state._slots["s1"]
    key = _history_key_for("s1")
    log = state.conversation_log
    path = log._path(key)
    assert slot._disk_older_count == 2 * turns - 500

    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", path.stat().st_size // 2)
    await asyncio.to_thread(_all_consolidated, log, key)
    slot.append("user", "question new")
    await asyncio.to_thread(_save_slot_to_history, state, slot)

    live = [m.get("content") for m in log.read_messages(key)]
    # The window (500 rows, more than _SESSION_KEEP_LINES) stays whole; the prefix left.
    assert len(live) == 501
    assert live[0] == f"question {turns - 250}" and live[-1] == "question new"
    assert log.rotation_generation(key) == 1
    # The slot's count already describes the rotated file: the live rows are its window.
    # The durable count is the absolute position base (session-control cursors, turn
    # ordinals), so it stays; the rotated-row count says how many of its rows left the file.
    assert slot._disk_older_count == 0
    assert slot._disk_older_durable_count == 2 * turns - 500
    assert slot._disk_older_rotated_rows == 2 * turns - 500
    assert slot._disk_older_generation == 1

    # A second save writes nothing twice.
    slot.append("assistant", "answer new")
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    assert slot._disk_older_count == 0
    full = [m.get("content") for m in log.read_messages_chained_full(key)]
    assert [n for n in Counter(full).values() if n > 1] == []
    want = [t for i in range(turns) for t in (f"question {i}", f"answer {i}")]
    assert full == want + ["question new", "answer new"]


@pytest.mark.asyncio
async def test_save_never_drops_window_rows_over_the_byte_budget(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    import kiro_crew.history as history
    from kiro_crew.dashboard.chat import _history_key_for, _save_slot_to_history

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    for i in range(50):
        slot.append("user", f"question {i} " + "x" * 2000)
    slot.drain()
    key = _history_key_for("s1")
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", 10_000)
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    # Every row is in the window, so nothing may leave even though the file is over budget.
    assert len(state.conversation_log.read_messages(key)) == 50
    assert state.conversation_log.rotation_generation(key) == 0


@pytest.mark.asyncio
async def test_pages_after_the_rotating_save_keep_the_bounded_reader(tmp_path, monkeypatch):
    """Before the next save, a page read is checked against the rotated file and passes."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    import kiro_crew.history as history
    from kiro_crew.dashboard.chat import (
        _history_key_for,
        _save_slot_to_history,
        restore_recent_sessions,
    )

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    for i in range(400):
        slot.append("user", f"question {i}")
        slot.append("assistant", f"answer {i}")
    slot.drain()
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    state._slots.clear()
    restore_recent_sessions(state, window_minutes=9999)
    slot = state._slots["s1"]
    key = _history_key_for("s1")
    log = state.conversation_log
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", log._path(key).stat().st_size // 2)
    await asyncio.to_thread(_all_consolidated, log, key)
    slot.append("user", "question new")
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    assert log.rotation_generation(key) == 1

    full_reads: list[str] = []
    real = log.read_messages_chained_full

    def recording(k: str) -> list[dict]:
        full_reads.append(k)
        return real(k)

    monkeypatch.setattr(log, "read_messages_chained_full", recording)
    want = [m.get("content") for m in real(key)]
    async with TestClient(TestServer(_make_app(state))) as client:
        for query, rows in (("?limit=100", want[-100:]), ("?limit=100&before=200", want[100:200])):
            resp = await client.get(f"/api/chat/slots/s1{query}")
            data = await resp.json()
            assert [m["content"] for m in data["messages"]] == rows, query
            assert data["total"] == len(want)
    assert full_reads == []


@pytest.mark.asyncio
async def test_a_saved_segment_outlives_retention(tmp_path, monkeypatch):
    """Retention expires an append's segment; a save's segment waits for the chat's delete."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    import kiro_crew.history as history
    import kiro_crew.history_files as history_files
    from kiro_crew.dashboard.chat import (
        _history_key_for,
        _save_slot_to_history,
        restore_recent_sessions,
    )

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    for i in range(400):
        slot.append("user", f"question {i}")
        slot.append("assistant", f"answer {i}")
    slot.drain()
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    state._slots.clear()
    restore_recent_sessions(state, window_minutes=9999)
    slot = state._slots["s1"]
    log = state.conversation_log
    key = _history_key_for("s1")
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", log._path(key).stat().st_size // 2)
    await asyncio.to_thread(_all_consolidated, log, key)
    slot.append("user", "question new")
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    archive = log._dir / "archive"
    (saved,) = archive.glob("*.jsonl")
    appended = history_files._archive_lines(
        "other_chat", ['{"role": "user", "content": "x"}\n'], "rotate", base=log._dir
    )
    assert appended is not None
    old = 1_000_000.0
    for p in (saved, appended):
        os.utime(p, (old, old))
    monkeypatch.setattr(history_files, "_last_cleanup", 0.0)
    history_files._cleanup_old_archives(retention_days=1, base=log._dir)
    assert saved.exists() and not appended.exists()
    rows = [m.get("content") for m in log.read_messages_chained_full(key)]
    assert rows[0] == "question 0" and len(rows) == 801


@pytest.mark.asyncio
async def test_a_snapshot_save_leaves_rotation_to_the_next_save(tmp_path, monkeypatch):
    """A rewind's save puts its own count back afterwards, so it must not rotate."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    import kiro_crew.history as history
    from kiro_crew.dashboard.chat import (
        _history_key_for,
        _save_slot_to_history,
        restore_recent_sessions,
    )

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    for i in range(400):
        slot.append("user", f"question {i}")
        slot.append("assistant", f"answer {i}")
    slot.drain()
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    state._slots.clear()
    restore_recent_sessions(state, window_minutes=9999)
    slot = state._slots["s1"]
    log = state.conversation_log
    key = _history_key_for("s1")
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", log._path(key).stat().st_size // 2)
    before = slot._disk_older_count
    await asyncio.to_thread(
        _save_slot_to_history,
        state,
        slot,
        list(slot.messages),
        expected_disk_older_count=slot._disk_older_count,
    )
    # The snapshot save does not cut the frozen prefix itself: the count stays
    # the caller's to put back, and the next ordinary save re-bases it.
    assert slot._disk_older_count == before
    slot.append("user", "question new")
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    full = [m.get("content") for m in log.read_messages_chained_full(key)]
    assert [n for n in Counter(full).values() if n > 1] == []
    assert len(full) == 801


@pytest.mark.asyncio
async def test_a_save_a_turn_waits_for_leaves_rotation_to_the_idle_flush(tmp_path, monkeypatch):
    """No awaited save, and no save during a turn, holds the lock for the rotation."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    import kiro_crew.history as history
    from kiro_crew.dashboard.chat import (
        _history_key_for,
        _save_slot_to_history,
        restore_recent_sessions,
    )
    from kiro_crew.dashboard.chat_persistence import (
        save_all_slots_to_history,
        save_slot_off_loop,
    )

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    for i in range(400):
        slot.append("user", f"question {i}")
        slot.append("assistant", f"answer {i}")
    slot.drain()
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    state._slots.clear()
    restore_recent_sessions(state, window_minutes=9999)
    slot = state._slots["s1"]
    log = state.conversation_log
    key = _history_key_for("s1")
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", log._path(key).stat().st_size // 2)

    # Rows consolidation has not read hold the file back, so nothing is owed.
    slot.append("user", "question new")
    assert await save_slot_off_loop(state, slot)
    assert not slot._rotation_owed
    await asyncio.to_thread(_all_consolidated, log, key)
    slot.append("assistant", "answer new")
    assert await save_slot_off_loop(state, slot)
    assert slot._rotation_owed and log.rotation_generation(key) == 0

    # The periodic flush leaves the file alone while the turn runs.
    slot.task = asyncio.get_running_loop().create_future()
    slot.append("assistant", "answer more")
    await asyncio.to_thread(state._flush_dirty_slots)
    assert not slot._dirty
    assert slot._rotation_owed and log.rotation_generation(key) == 0

    # Nor does the shutdown save rotate: its deadline is for the slots that owe a write.
    slot.task.set_result(None)
    slot.append("assistant", "answer last")
    await asyncio.to_thread(save_all_slots_to_history, state)
    assert slot._rotation_owed and log.rotation_generation(key) == 0

    # The next pass moves the prefix although no row is new.
    slot._dirty = False
    await asyncio.to_thread(state._flush_dirty_slots)
    assert not slot._rotation_owed and log.rotation_generation(key) == 1
    assert (slot._disk_older_count, slot._disk_older_rotated_rows) == (0, 300)
    assert len(log.read_messages(key)) == 504
    full = [m.get("content") for m in log.read_messages_chained_full(key)]
    assert len(full) == len(set(full)) == 804


@pytest.mark.asyncio
async def test_a_prefix_shorter_than_the_kept_rows_waits(tmp_path, monkeypatch):
    """A save does not cut a segment of a few rows, nor read the file to decide that."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    import kiro_crew.history as history
    from kiro_crew.dashboard.chat import (
        _history_key_for,
        _save_slot_to_history,
        restore_recent_sessions,
    )

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    for i in range(300):
        slot.append("user", f"question {i}")
        slot.append("assistant", f"answer {i}")
    slot.drain()
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    state._slots.clear()
    restore_recent_sessions(state, window_minutes=9999)
    slot = state._slots["s1"]
    key = _history_key_for("s1")
    log = state.conversation_log
    assert slot._disk_older_count == 100 < history._SESSION_KEEP_LINES
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", log._path(key).stat().st_size // 2)
    slot.append("user", "question new")
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    assert log.rotation_generation(key) == 0
    assert len(log.read_messages(key)) == 601


@pytest.mark.asyncio
async def test_an_appends_rotation_leaves_the_open_window(tmp_path, monkeypatch):
    """Another writer's append rotates only rows older than the window: no row is there twice."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    import kiro_crew.history as history
    from kiro_crew.dashboard.chat import (
        _history_key_for,
        _save_slot_to_history,
        restore_recent_sessions,
    )

    turns = 400
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    for i in range(turns):
        slot.append("user", f"question {i}")
        slot.append("assistant", f"answer {i}")
    slot.drain()
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    state._slots.clear()
    restore_recent_sessions(state, window_minutes=9999)
    slot = state._slots["s1"]
    key = _history_key_for("s1")
    log = state.conversation_log
    path = log._path(key)
    slot._pending_rewrite = True  # the next save writes the whole file
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    prefix = 2 * turns - 500
    assert log.get_metadata(key)["rows_before_window"] == prefix

    # A workflow result appends to the chat and its append rotates the file. The
    # budget still holds the window, so the stamp bounds the rotation.
    generation = log.rotation_generation(key)
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", path.stat().st_size * 4 // 5)
    # An id keeps the row apart from the next one when both land in one clock tick.
    log.append(key, "assistant", "workflow result", mid="workflow-result")
    assert log.rotation_generation(key) == generation + 1
    slot.append("user", "question new")
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    # The save counts the rotated prefix, so the page check still adds up.
    assert (slot._disk_older_count, slot._disk_older_rotated_rows) == (0, prefix)
    assert slot._disk_older_durable_count == prefix
    assert slot._disk_older_generation == log.rotation_generation(key)

    on_disk = [
        line
        for p in [*sorted((log._dir / "archive").glob("*.jsonl")), path]
        for line in p.read_text(encoding="utf-8").splitlines()[1:]
    ]
    import json

    contents = Counter(json.loads(line).get("content") for line in on_disk)
    assert [c for c, n in contents.items() if n > 1] == []
    assert contents["question 0"] == 1 and contents[f"answer {turns - 1}"] == 1


async def _unstamped_tab(tmp_path, monkeypatch, turns: int):
    """An idle open tab whose file, from before the stamp, an append took over the cap."""
    import json

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    import kiro_crew.history as history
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
    key = _history_key_for("s1")
    log = state.conversation_log
    path = log._path(key)
    # The file as a save before the stamp wrote it: a tab id, no stamp.
    head, rows = path.read_text(encoding="utf-8").split("\n", 1)
    meta = json.loads(head)
    assert meta.pop("rows_before_window") == 0 and meta.get("tab_id")
    path.write_text(json.dumps(meta) + "\n" + rows, encoding="utf-8")
    log._invalidate_cache(key)
    state._slots.clear()
    restore_recent_sessions(state, window_minutes=9999)
    slot = state._slots["s1"]
    assert slot.messages and not slot._dirty

    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", path.stat().st_size * 4 // 5)
    # An id keeps the row apart from the next one when both land in one clock tick.
    # Off the loop, so its lock is let go before the caller's flush, which skips a busy chat.
    await asyncio.to_thread(log.append, key, "assistant", "workflow result", mid="workflow-result")
    assert log.rotation_generation(key) == 0  # the append left the file whole
    return state, slot, key


@pytest.mark.asyncio
@pytest.mark.parametrize("new_message", [True, False], ids=["message", "idle"])
async def test_an_appends_rotation_leaves_an_unstamped_tab_file_whole(
    tmp_path, monkeypatch, new_message
):
    """An append does not rotate a tab's file from before the stamp, so no row is written twice.

    The tab's next save stamps it; for a tab with nothing to save, the periodic flush does.
    """
    import json

    import kiro_crew.history as history
    from kiro_crew.dashboard.chat import _save_slot_to_history

    turns = 400
    state, slot, key = await _unstamped_tab(tmp_path, monkeypatch, turns)
    log = state.conversation_log
    path = log._path(key)
    if new_message:
        slot.append("user", "question new")
        await asyncio.to_thread(_save_slot_to_history, state, slot)
    else:
        await asyncio.to_thread(state._flush_dirty_slots)

    on_disk = [
        json.loads(line).get("content")
        for p in [*sorted((log._dir / "archive").glob("*.jsonl")), path]
        for line in p.read_text(encoding="utf-8").splitlines()[1:]
    ]
    assert [c for c, n in Counter(on_disk).items() if n > 1] == []
    assert len(on_disk) == 2 * turns + 1 + new_message
    # That save stamped the file (and rotated its prefix); an append rotates it again.
    assert log.get_metadata(key)["rows_before_window"] == slot._disk_older_count
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", path.stat().st_size * 4 // 5)
    generation = log.rotation_generation(key)
    log.append(key, "assistant", "x" * (path.stat().st_size // 4))
    assert log.rotation_generation(key) == generation + 1


@pytest.mark.asyncio
async def test_a_failed_first_stamp_is_tried_again_and_a_written_one_is_not(tmp_path, monkeypatch):
    """A busy or failed save stays owed to the next flush; after one save the flush is quiet."""
    from kiro_crew.dashboard import chat
    from kiro_crew.history_locks import HistoryLockBusy

    state, slot, key = await _unstamped_tab(tmp_path, monkeypatch, 400)
    save = chat._save_slot_to_history
    outcomes = [HistoryLockBusy("busy"), OSError("disk full"), None]
    calls = []

    def saver(*args, **kwargs):
        calls.append(outcomes[len(calls)])
        if calls[-1] is not None:
            raise calls[-1]
        return save(*args, **kwargs)

    monkeypatch.setattr(chat, "_save_slot_to_history", saver)
    for owed in (True, True, False, False, False):
        await asyncio.to_thread(state._flush_dirty_slots)
        assert slot._rotation_owed is owed
    assert calls == outcomes
    assert "rows_before_window" in state.conversation_log.get_metadata(key)


def test_an_unstamped_file_no_tab_saves_rotates_at_twice_the_cap(tmp_path, monkeypatch):
    """Only appends reach such a file, so an append bounds it and leaves a restore's rows."""
    import json

    import kiro_crew.history as history
    from kiro_crew.dashboard.chat_persistence import _WINDOW_ROWS

    rows = _rows(3000)
    meta = {"created_at": "x", "tab_id": "t1", "memory_mode": "persistent"}
    log, path = _transcript(tmp_path, meta, rows)
    size = path.stat().st_size
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", size * 2 // 3)
    log.append("chat", "user", "row 3000", mid="m3000")
    assert log.rotation_generation("chat") == 0

    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", size * 2 // 5)
    log.append("chat", "user", "row 3001", mid="m3001")
    assert log.rotation_generation("chat") == 1
    live = [m["content"] for m in log.read_messages("chat")]
    assert live == [f"row {i}" for i in range(2002, 3002)] and len(live) >= 2 * _WINDOW_ROWS
    (segment,) = (tmp_path / "archive").glob("*.jsonl")
    archived = [json.loads(line) for line in segment.read_text(encoding="utf-8").splitlines()[1:]]
    assert [m["content"] for m in archived] == [f"row {i}" for i in range(2002)]
    # The rows it leaves fit the cap, so the next append moves nothing.
    log.append("chat", "user", "row 3002", mid="m3002")
    assert log.rotation_generation("chat") == 1


def _all_consolidated(log, key: str) -> None:
    """Mark every live row of *key* read by memory consolidation, so a save may rotate it."""
    log.update_metadata(key, {"last_consolidated": len(log.read_messages(key))})


def _rows(n: int, start: int = 0) -> list[str]:
    import json

    return [
        json.dumps({"role": "user", "content": f"row {i}", "meta": {"mid": f"m{i}"}}) + "\n"
        for i in range(start, start + n)
    ]


def _transcript(tmp_path, meta: dict, rows: list[str], key: str = "chat"):
    import json

    from kiro_crew.history import ConversationLog

    log = ConversationLog(base_dir=tmp_path)
    path = log._path(key)
    path.write_text(json.dumps({"_type": "metadata", **meta}) + "\n" + "".join(rows))
    return log, path


def test_a_saves_rotation_retains_the_segment_that_holds_its_rows(tmp_path, monkeypatch):
    """A save's rotation writes no second copy of archived rows; their segment outlives expiry."""
    import kiro_crew.history as history
    import kiro_crew.history_files as history_files

    rows = _rows(700)
    # An append archived rows 0-499 while an open tab held them all, and its next save
    # wrote them back.
    log, path = _transcript(tmp_path, {"created_at": "x", "last_consolidated": 500}, rows)
    appended = history_files._archive_lines(path.stem, rows[:500], "rotate", base=tmp_path)
    assert appended is not None and not history_files._retained(appended)
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", path.stat().st_size // 2)
    assert log._maybe_rotate(path, "chat", drop_at_most=500) == 500
    assert list((tmp_path / "archive").glob("*.jsonl")) == [appended]
    assert history_files._retained(appended)
    want = [f"row {i}" for i in range(700)]
    assert [m.get("content") for m in log.read_messages_chained_full("chat")] == want
    old = 1_000_000.0
    os.utime(appended, (old, old))
    monkeypatch.setattr(history_files, "_last_cleanup", 0.0)
    history_files._cleanup_old_archives(retention_days=1, base=tmp_path)
    assert appended.exists()


@pytest.mark.parametrize("ends", ["window_moves_on", "segment_expires"])
def test_a_save_marks_no_segment_that_holds_a_row_it_keeps(tmp_path, monkeypatch, ends):
    """A mark would keep a second copy of a live prompt for good, and refuse its edit."""
    import kiro_crew.history as history
    import kiro_crew.history_archive_text as archive_text
    import kiro_crew.history_files as history_files
    from kiro_crew.dashboard import rotated_edit

    rows = _rows(700)
    log, path = _transcript(tmp_path, {"created_at": "x", "last_consolidated": 600}, rows)
    appended = history_files._archive_lines(path.stem, rows[:500], "rotate", base=tmp_path)
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", path.stat().st_size // 2)
    assert log._maybe_rotate(path, "chat", drop_at_most=400) == 0
    assert not history_files._retained(appended)
    with monkeypatch.context() as m:
        m.setattr(archive_text, "archived_copies", lambda *a: pytest.fail("compared again"))
        assert log._maybe_rotate(path, "chat", drop_at_most=499) == 0
    if ends == "window_moves_on":
        # The save may now drop every row the segment holds: the wait ends here.
        assert log._maybe_rotate(path, "chat", drop_at_most=500) == 500
        assert history_files._retained(appended)
    else:
        os.utime(appended, (1_000_000.0, 1_000_000.0))
        monkeypatch.setattr(history_files, "_last_cleanup", 0.0)
        history_files._cleanup_old_archives(retention_days=1, base=tmp_path)
        assert log._maybe_rotate(path, "chat", drop_at_most=400) == 400
        window = [json.loads(line) for line in rows[400:]]
        assert rotated_edit.read(log, "chat", window[50]["meta"]["mid"], window) is not None
    want = [f"row {i}" for i in range(700)]
    assert [m.get("content") for m in log.read_messages_chained_full("chat")] == want
    assert not log.rotation_waits


def _partly_archived(tmp_path, monkeypatch, retention_days):
    """A chat whose live file starts inside a segment an append wrote, and that segment."""
    from types import SimpleNamespace

    import kiro_crew.history as history
    import kiro_crew.history_files as history_files

    rows = _rows(700)
    log, path = _transcript(tmp_path, {"created_at": "x", "last_consolidated": 500}, rows[200:])
    appended = history_files._archive_lines(path.stem, rows[:500], "rotate", base=tmp_path)
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", path.stat().st_size // 2)
    config = SimpleNamespace(session=SimpleNamespace(archive_retention_days=retention_days))
    monkeypatch.setattr(history_files.KiroCrewConfig, "load", lambda: config)
    return log, path, appended


@pytest.mark.parametrize("new_process", [False, True])
def test_a_save_keeps_no_other_rows_past_retention(tmp_path, monkeypatch, new_process):
    """It waits for the segment that also holds rows only the archive has, then rotates."""
    import kiro_crew.history_archive_text as archive_text
    import kiro_crew.history_files as history_files

    log, path, appended = _partly_archived(tmp_path, monkeypatch, 30)
    before = path.read_bytes()
    assert log._maybe_rotate(path, "chat", drop_at_most=200) == 0
    assert path.read_bytes() == before and not history_files._retained(appended)
    # A later save of the waiting chat does not compare the rows again.
    with monkeypatch.context() as m:
        m.setattr(archive_text, "archived_copies", lambda *a: pytest.fail("compared again"))
        assert log._maybe_rotate(path, "chat", drop_at_most=200) == 0

    # Its expiry changes nothing a save can see, and no other chat archives anything:
    # the save that waits starts the sweep.
    if new_process:
        log = ConversationLog(base_dir=tmp_path)
    os.utime(appended, (1_000_000.0, 1_000_000.0))
    if not new_process:
        log.rotation_waits[path.stem] = (appended, archive_text._segment_key(appended), None, 0)
    monkeypatch.setattr(history_files, "_last_cleanup", 0.0)
    assert log._maybe_rotate(path, "chat", drop_at_most=200) == 0
    history_files._cleanup_thread.join(timeout=60)
    assert not appended.exists()
    assert log._maybe_rotate(path, "chat", drop_at_most=200) == 200
    (own,) = (tmp_path / "archive").glob("*.jsonl")
    assert own != appended and history_files._retained(own)
    assert [m["content"] for m in log.read_messages_chained_full("chat")] == [
        f"row {i}" for i in range(200, 700)
    ]


def test_another_writers_rotation_ends_a_saves_wait(tmp_path, monkeypatch):
    """The rows it waited over left the file, so nothing of the segment is in its way."""
    import kiro_crew.history as history
    import kiro_crew.history_files as history_files
    from kiro_crew.history import ConversationLog

    log, path, appended = _partly_archived(tmp_path, monkeypatch, -1)
    assert log._maybe_rotate(path, "chat", drop_at_most=200) == 0
    assert ConversationLog(base_dir=tmp_path)._maybe_rotate(path, "chat") >= 300
    with path.open("a", encoding="utf-8") as handle:
        handle.writelines(_rows(500, 700))
    log._invalidate_cache("chat")
    log.update_metadata("chat", {"last_consolidated": 300})
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", path.stat().st_size // 2)
    assert log._maybe_rotate(path, "chat", drop_at_most=300) == 300
    assert not history_files._retained(appended)


@pytest.mark.parametrize("stops_at", ["fsync", "_publish_segment"])
def test_a_power_cut_while_a_save_archives_leaves_the_chat_readable(
    tmp_path, monkeypatch, stops_at
):
    """The text gets the segment's name only once it is whole and on disk."""
    import kiro_crew.history as history
    import kiro_crew.history_files as history_files

    log, path = _transcript(tmp_path, {"created_at": "x", "last_consolidated": 600}, _rows(700))
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", path.stat().st_size // 2)

    def power_cut(*_args):
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr(os if stops_at == "fsync" else history_files, stops_at, power_cut)
        m.setattr(os, "unlink", lambda *_a, **_k: None)
        with pytest.raises(KeyboardInterrupt):
            log._maybe_rotate(path, "chat", drop_at_most=400)
    left = list((tmp_path / "archive").iterdir())
    # Nothing under a segment's name, so no sweep takes it for lost rows either.
    assert left and not [file for file in left if file.suffix == ".jsonl"]
    for file in left:
        os.truncate(file, file.stat().st_size * 2 // 3)
    want = [f"row {i}" for i in range(700)]
    log = ConversationLog(base_dir=tmp_path)
    assert [m["content"] for m in log.read_messages_chained_full("chat")] == want
    assert log._maybe_rotate(path, "chat", drop_at_most=400) > 0
    assert [m["content"] for m in log.read_messages_chained_full("chat")] == want


def test_recent_rows_are_whole_after_an_ordinary_expiry(tmp_path, monkeypatch):
    """Retention noted the segment as clear, so no reader is told of a gap."""
    import kiro_crew.history_files as history_files

    rows = _rows(20)
    log, path = _transcript(tmp_path, {"created_at": "x"}, rows[10:])
    segment = history_files._archive_lines(path.stem, rows[:10], "rotate", base=tmp_path)
    assert len(log.derive_recent("chat", 50)) == 20
    os.utime(segment, (1_000_000.0, 1_000_000.0))
    monkeypatch.setattr(history_files, "_last_cleanup", 0.0)
    history_files._cleanup_old_archives(retention_days=1, base=tmp_path)
    assert not segment.exists()
    want = [f"row {i}" for i in range(10, 20)]
    assert [m["content"] for m in log.derive_recent("chat", 50)] == want


@pytest.mark.parametrize("links", [True, False])
def test_a_segment_never_replaces_a_file_of_its_name(tmp_path, monkeypatch, links):
    """Also on a volume without hard links."""
    import errno

    import kiro_crew.history_files as history_files

    def no_links(*_args, **_kwargs):
        raise OSError(errno.ENOTSUP, "no hard links")

    if not links:
        monkeypatch.setattr(os, "link", no_links)
    taken, free, staged = tmp_path / "taken", tmp_path / "free", tmp_path / "staged"
    taken.write_text("old")
    staged.write_text("new")
    assert not history_files._publish_segment(staged, taken)
    assert history_files._publish_segment(staged, free)
    assert (taken.read_text(), free.read_text(), staged.exists()) == ("old", "new", False)


def test_a_save_marks_no_segment_with_a_line_that_does_not_read(tmp_path, monkeypatch):
    """Its reads fail while it is there, so it must stay one that retention removes."""
    import kiro_crew.history as history
    import kiro_crew.history_files as history_files

    rows = _rows(700)
    log, path = _transcript(tmp_path, {"created_at": "x", "last_consolidated": 600}, rows)
    cut = history_files._archive_lines(path.stem, rows[:300], "rotate", base=tmp_path)
    os.truncate(cut, cut.stat().st_size - 20)
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", path.stat().st_size // 2)
    assert log._maybe_rotate(path, "chat", drop_at_most=400) == 0
    assert not history_files._retained(cut)
    os.utime(cut, (1_000_000.0, 1_000_000.0))
    monkeypatch.setattr(history_files, "_last_cleanup", 0.0)
    history_files._cleanup_old_archives(retention_days=1, base=tmp_path)
    assert log._maybe_rotate(path, "chat", drop_at_most=400) > 0
    want = [f"row {i}" for i in range(700)]
    assert [m["content"] for m in log.read_messages_chained_full("chat")] == want


def test_a_mark_set_while_retention_is_off_keeps_no_row_once_it_is_on(tmp_path, monkeypatch):
    import kiro_crew.history_files as history_files

    log, path, appended = _partly_archived(tmp_path, monkeypatch, -1)
    log._maybe_rotate(path, "chat", drop_at_most=200)
    history_files.KiroCrewConfig.load().session.archive_retention_days = 30
    os.utime(appended, (1_000_000.0, 1_000_000.0))
    monkeypatch.setattr(history_files, "_last_cleanup", 0.0)
    history_files._cleanup_old_archives(base=tmp_path)
    assert not appended.exists()
    # The rows the chat held then are all still there.
    log._maybe_rotate(path, "chat", drop_at_most=200)
    assert [m["content"] for m in log.read_messages_chained_full("chat")] == [
        f"row {i}" for i in range(200, 700)
    ]


@pytest.mark.parametrize("stamp", [{}, {"rows_before_window": 50}, {"rows_before_window": 250}])
@pytest.mark.parametrize(("closed", "rotations"), [(False, 0), (True, 1)])
def test_an_appends_rotation_ignores_the_window_of_a_closed_tab(
    tmp_path, monkeypatch, closed, rotations, stamp
):
    """A tab closed for good has no window to write back, so its file rotates as any other."""
    import kiro_crew.history as history

    meta = {"created_at": "x", "tab_id": "t1", "memory_mode": "persistent", **stamp}
    log, path = _transcript(tmp_path, {**meta, **({"closed": True} if closed else {})}, _rows(500))
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", path.stat().st_size * 19 // 20)
    log.append("chat", "assistant", "a channel reply")
    live = len(log.read_messages("chat"))
    if stamp.get("rows_before_window", 0) >= 200 and not closed:
        # The open tab's window stays; only the rows ahead of it leave.
        assert (log.rotation_generation("chat"), live) == (1, 501 - 250)
        return
    assert log.rotation_generation("chat") == rotations
    assert live == (200 if closed else 501)


def test_a_saves_rotation_moves_the_consolidation_marker_down(tmp_path, monkeypatch):
    """The kept rows were consolidated already: the marker drops by the rows that left."""
    import kiro_crew.history as history

    log, path = _transcript(tmp_path, {"created_at": "x", "last_consolidated": 350}, _rows(500))
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", path.stat().st_size // 2)
    assert log._maybe_rotate(path, "chat", drop_at_most=300) == 300
    assert log._read_metadata("chat")["last_consolidated"] == 50


@pytest.mark.parametrize(
    ("drop_at_most", "stamped", "position"),
    [
        (300, 0, (50, 7)),  # a save's rotation: the partly read message stayed
        (300, 5, (50, 0)),  # a position of another generation stays rejected
        (None, 0, (0, 0)),  # an append's rotation starts the live file again
    ],
)
def test_a_saves_rotation_keeps_the_place_in_a_partly_read_message(
    tmp_path, monkeypatch, drop_at_most, stamped, position
):
    """Consolidation goes on inside a long message, so no slice of it is paid for twice."""
    import kiro_crew.history as history

    rows = _rows(500)
    meta = {
        "created_at": "x",
        "last_consolidated": 350,
        "consolidation_sub_offset": 7,
        "consolidation_sub_offset_generation": stamped,
    }
    log, path = _transcript(tmp_path, meta, rows)
    head = log.snapshot_for_consolidation("chat")[0][0]
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", path.stat().st_size // 2)
    assert log._maybe_rotate(path, "chat", drop_at_most=drop_at_most)
    unread, _total, generation, sub_offset = log.snapshot_for_consolidation("chat")
    assert generation == 1
    assert (log._read_metadata("chat")["last_consolidated"], sub_offset) == position
    assert (unread[0] == head) is (drop_at_most is not None)


@pytest.mark.parametrize(
    ("meta", "left"),
    [
        ({"last_consolidated": 250}, 250),  # only the rows consolidation has read
        ({"last_consolidated": 50}, 0),  # too few for a segment: the prefix waits
        ({}, 0),  # consolidation has read nothing yet
        ({"memory_mode": "incognito"}, 300),  # never consolidated: nothing waits
    ],
)
def test_a_saves_rotation_keeps_the_rows_consolidation_has_not_read(
    tmp_path, monkeypatch, meta, left
):
    """Consolidation reads the live file only, so a save's rotation leaves its pending rows."""
    import kiro_crew.history as history

    rows = _rows(500)
    log, path = _transcript(tmp_path, {"created_at": "x", **meta}, rows)
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", path.stat().st_size // 2)
    assert log._maybe_rotate(path, "chat", drop_at_most=300) == left
    live = path.read_text(encoding="utf-8").splitlines(keepends=True)[1:]
    assert live == rows[left:]
    if "last_consolidated" in meta:
        assert log._read_metadata("chat")["last_consolidated"] == meta["last_consolidated"] - left


@pytest.mark.parametrize(("marker", "moved"), [(499, 0), (500, 500)])
def test_a_save_waits_until_a_quarter_of_a_long_prefix_is_read(
    tmp_path, monkeypatch, marker, moved
):
    """Passes that catch up on a long chat do not each make a save rewrite the whole file."""
    import kiro_crew.history as history

    log, path = _transcript(tmp_path, {"created_at": "x", "last_consolidated": marker}, _rows(2100))
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", path.stat().st_size // 2)
    assert log._maybe_rotate(path, "chat", drop_at_most=2000) == moved


def test_a_rotated_file_change_row_still_lists_its_document(tmp_path, monkeypatch):
    """Artifacts reads file-change rows from the rotated segments too; the Files tab lists one."""
    import json

    import kiro_crew.history as history
    from kiro_crew.dashboard import session_files
    from kiro_crew.dashboard.handlers import artifacts as h

    key = "dashboard:s1"  # the file and its segments are named by the key's safe stem
    doc = json.dumps(
        {"role": "assistant", "content": "made it", "meta": {"file_changes": [{"path": "/w/r.md"}]}}
    )
    log, path = _transcript(tmp_path, {"created_at": "x"}, [doc + "\n", *_rows(500)], key)
    assert path.stem != key
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", path.stat().st_size // 2)
    assert log._maybe_rotate(path, key) > 0
    assert "/w/r.md" not in path.read_text(encoding="utf-8")
    assert [e["path"] for e in h._collect_session_docs(log, {})] == ["/w/r.md"]
    assert log.read_file_change_messages(key) == []  # the live projection stays live-only
    files = [
        fc["path"]
        for m in session_files._read_rows(log, key)
        for fc in m["meta"].get("file_changes", [])
    ]
    assert files == ["/w/r.md"]


@pytest.mark.asyncio
async def test_a_resume_of_a_current_window_uses_the_archive_count(monkeypatch):
    """A window re-based on the file's rotation generation needs no full-corpus read."""
    from types import SimpleNamespace

    from kiro_crew.dashboard import archived_prefix

    monkeypatch.setattr(archived_prefix, "count", lambda conv_log, key: 7)

    async def full_read(*args):
        return 3

    monkeypatch.setattr(archived_prefix, "_corpus_offset", full_read)
    log = SimpleNamespace(chained_keys=lambda key: [], rotation_generation=lambda key: 2)

    async def offset(generation):
        return await archived_prefix.live_offset(
            log,
            SimpleNamespace(),
            "k",
            10,
            [],
            window_may_predate_rotation=True,
            generation=generation,
        )

    assert await offset(2) == 7
    assert await offset(1) == 3
    assert await offset(None) == 3


@pytest.mark.asyncio
async def test_a_resume_racing_the_saves_rotation_counts_no_row_twice(tmp_path, monkeypatch):
    """A save that rotates while the resume page is built leaves its cursor where a calm one is."""
    from unittest.mock import MagicMock

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    import kiro_crew.history as history
    from kiro_crew.dashboard import chat_handlers, display_floor
    from kiro_crew.dashboard.chat import (
        _history_key_for,
        _save_slot_to_history,
        restore_recent_sessions,
    )

    state = _make_state(tmp_path)
    state.sessions._session_map.get = MagicMock(return_value="")
    slot = state.get_or_create_slot("s1")
    for i in range(400):
        slot.append("user", f"question {i}")
        slot.append("assistant", f"answer {i}")
    slot.drain()
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    state._slots.clear()
    restore_recent_sessions(state, window_minutes=9999)
    slot = state._slots["s1"]
    key = _history_key_for("s1")
    log = state.conversation_log
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", log._path(key).stat().st_size // 2)
    await asyncio.to_thread(_all_consolidated, log, key)
    slot.append("user", "question new")
    older = slot._disk_older_count
    assert older > 0
    real_clip = display_floor.clip_page_off_loop

    async def clip_then_save(*args):
        page = await real_clip(*args)
        if log.rotation_generation(key) == 0:  # the save lands during the resume's await
            await asyncio.to_thread(_save_slot_to_history, state, slot)
        return page

    monkeypatch.setattr(display_floor, "clip_page_off_loop", clip_then_save)
    raced = await chat_handlers._live_slot_resume_payload(state, slot)
    assert log.rotation_generation(key) == 1 and slot._disk_older_count < older
    calm = await chat_handlers._live_slot_resume_payload(state, slot)
    # The cursor names the same corpus row: none of the rotated rows is counted twice.
    assert raced["next_before"] == calm["next_before"]


async def _chat_whose_save_will_rotate(tmp_path, monkeypatch):
    """An open chat of 400 turns whose next save moves the rows ahead of its window."""
    from unittest.mock import MagicMock

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    import kiro_crew.history as history
    from kiro_crew.dashboard.chat import (
        _history_key_for,
        _save_slot_to_history,
        restore_recent_sessions,
    )

    state = _make_state(tmp_path)
    state.sessions._session_map.get = MagicMock(return_value="")
    slot = state.get_or_create_slot("s1")
    for i in range(400):
        slot.append("user", f"question {i}")
        slot.append("assistant", f"answer {i}")
    slot.drain()
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    state._slots.clear()
    restore_recent_sessions(state, window_minutes=9999)
    slot = state._slots["s1"]
    key = _history_key_for("s1")
    log = state.conversation_log
    path = log._path(key)
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", path.stat().st_size // 2)
    await asyncio.to_thread(_all_consolidated, log, key)
    slot.append("user", "question new")
    return state, slot, key, path


async def _chat_its_save_rotated(tmp_path, monkeypatch):
    """That chat, saved."""
    from kiro_crew.dashboard.chat import _save_slot_to_history

    state, slot, key, path = await _chat_whose_save_will_rotate(tmp_path, monkeypatch)
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    assert slot._disk_older_count == 0 and state.conversation_log.rotation_generation(key) == 1
    return state, slot, key, path


@pytest.mark.asyncio
@pytest.mark.parametrize("lands", ["after_the_live_read", "before_the_archive_read"])
async def test_a_whole_read_the_save_rotates_under_leaves_no_row_out(tmp_path, monkeypatch, lands):
    """Its rows and the pages "load earlier" gets from its cursor are the whole chat, once."""
    from kiro_crew.dashboard.chat import _save_slot_to_history

    state, slot, key, _path = await _chat_whose_save_will_rotate(tmp_path, monkeypatch)
    log, saved = state.conversation_log, []
    # 50 rows stay ahead of the window.
    await asyncio.to_thread(log.update_metadata, key, {"last_consolidated": 250})
    whole = [f"{who} {i}" for i in range(400) for who in ("question", "answer")] + ["question new"]

    def save_once() -> None:
        if not saved:
            saved.append(True)
            _save_slot_to_history(state, slot)

    live, archived = log.read_messages_chained, log.read_rotated_messages_chained

    def read_live(k):
        rows = live(k)
        if lands == "after_the_live_read":
            save_once()
        return rows

    def read_archived(k):
        save_once()
        return archived(k)

    monkeypatch.setattr(log, "read_messages_chained", read_live)
    monkeypatch.setattr(log, "read_rotated_messages_chained", read_archived)
    async with TestClient(TestServer(_make_app(state))) as client:
        body = await (await client.get("/api/chat/slots/s1")).json()
        rows = [m["content"] for m in body["messages"]]
        while body["has_more"]:
            before = body["next_before"]
            body = await (await client.get(f"/api/chat/slots/s1?limit=200&before={before}")).json()
            rows = [m["content"] for m in body["messages"]] + rows
    assert (log.rotation_generation(key), slot._disk_older_count) == (1, 50)
    assert rows == whole


@pytest.mark.asyncio
async def test_a_whole_read_of_a_chat_rotated_before_keeps_its_cursor(tmp_path, monkeypatch):
    """Also when the slot never noted the rotation, as a channel's tab, and when a save that
    rotates nothing lands: only a rotation during the read sends the archive along."""
    from kiro_crew.dashboard.chat import _save_slot_to_history

    state, slot, key, _path = await _chat_whose_save_will_rotate(tmp_path, monkeypatch)
    log = state.conversation_log
    await asyncio.to_thread(log.update_metadata, key, {"last_consolidated": 250})
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    slot._disk_older_generation = 0
    live = log.read_messages_chained

    def read_live(k):
        rows = live(k)
        slot.append("assistant", "answer new")
        _save_slot_to_history(state, slot)
        return rows

    monkeypatch.setattr(log, "read_messages_chained", read_live)
    async with TestClient(TestServer(_make_app(state))) as client:
        body = await (await client.get("/api/chat/slots/s1")).json()
    assert (body["has_more"], body["next_before"]) == (True, 250)
    assert body["messages"][0]["content"] == "question 125"
    assert log.rotation_generation(key) == 1


@pytest.mark.asyncio
async def test_a_rewind_by_index_after_the_saves_rotation_is_refused(tmp_path, monkeypatch):
    """The save's rotation archives the prefix, so a numeric rewind refuses and cuts nothing."""
    from unittest.mock import AsyncMock

    monkeypatch.setattr("kiro_crew.dashboard.chat_rewind._run_chat", AsyncMock(return_value=None))
    state, slot, key, path = await _chat_its_save_rotated(tmp_path, monkeypatch)
    before = [m.get("content") for m in slot.messages]
    lines = path.read_bytes()
    async with TestClient(TestServer(_make_app(state))) as client:
        # An archived prompt (question 10), and a prompt the window holds.
        for index in (20, 2 * 400 - 2):
            resp = await client.post(
                "/api/chat/slots/s1/rewind", json={"at_message_index": index, "content": "edited"}
            )
            assert resp.status == 409, await resp.text()
            assert (await resp.json())["code"] == "rewind_rotated_chat"
    assert [m.get("content") for m in slot.messages] == before
    assert path.read_bytes() == lines


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["rewind", "edit-resend"])
async def test_an_edit_by_id_right_after_the_saves_rotation_lands(tmp_path, monkeypatch, route):
    """The save re-bases the slot on the rotated file, so the next edit needs no other save."""
    from unittest.mock import AsyncMock

    from test_rotated_chat_reads import _corpus, _edit_resend_app

    for module in ("chat_rewind", "chat_regenerate"):
        monkeypatch.setattr(f"kiro_crew.dashboard.{module}._run_chat", AsyncMock(return_value=None))
    state, slot, key, path = await _chat_its_save_rotated(tmp_path, monkeypatch)
    state.sessions.discard_conversation = AsyncMock(return_value=True)
    state.sessions.aflush = AsyncMock()
    row = next(m for m in slot.messages if m.get("content") == "question 399")
    corpus = _corpus(state, key)
    archive = {p.name: p.read_bytes() for p in (path.parent / "archive").glob("*.jsonl")}
    assert archive
    app = _edit_resend_app(state) if route == "edit-resend" else _make_app(state)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            f"/api/chat/slots/s1/{route}",
            json={"ts": row["ts"], "at_message_id": row["meta"]["mid"], "content": "edited"},
        )
        assert resp.status == 200, await resp.text()
    assert _corpus(state, key) == [*corpus[: corpus.index("question 399")], "edited"]
    after = {p.name: p.read_bytes() for p in (path.parent / "archive").glob("*.jsonl")}
    assert {name: after.get(name) for name in archive} == archive


def test_a_saves_rotation_with_memory_writes_off_keeps_unread_rows(tmp_path, monkeypatch):
    """With memory writes off the marker still holds unread rows in the live file."""
    import kiro_crew.history as history
    from kiro_crew import history_consolidation

    monkeypatch.setattr(history_consolidation, "_persistence_disabled", lambda: True)
    rows = _rows(500)
    log, path = _transcript(tmp_path, {"created_at": "x", "last_consolidated": 250}, rows)
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", path.stat().st_size // 2)
    assert log._maybe_rotate(path, "chat", drop_at_most=300) == 250


def test_a_save_held_for_consolidation_reads_only_the_metadata_line(tmp_path, monkeypatch):
    """A save the marker holds back returns before it reads the transcript under the lock."""
    import kiro_crew.history as history

    log, path = _transcript(tmp_path, {"created_at": "x", "last_consolidated": 50}, _rows(500))
    # A last line no read can decode: a whole-file read raises, the first line reads.
    with open(path, "ab") as handle:
        handle.write(b"\xff\n")
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", path.stat().st_size // 2)
    assert log._maybe_rotate(path, "chat", drop_at_most=300) == 0


@pytest.mark.parametrize("stamp", [{}, {"rows_before_window": 50}])
def test_an_append_that_leaves_an_open_tabs_file_whole_reads_only_its_head(
    tmp_path, monkeypatch, stamp
):
    """No stamp, or too few rows ahead of the window: judged without reading the transcript."""
    import kiro_crew.history as history

    meta = {"created_at": "x", "tab_id": "t1", "memory_mode": "persistent", **stamp}
    log, path = _transcript(tmp_path, meta, _rows(500))
    # A last line no read can decode: a whole-file read raises, the first lines read.
    with open(path, "ab") as handle:
        handle.write(b"\xff\n")
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", path.stat().st_size * 19 // 20)
    assert log._maybe_rotate(path, "chat") == 0


def test_the_leading_rows_are_sized_without_reading_the_row_after_them(tmp_path):
    """Every append of a large open chat asks, so a multi-megabyte next row is not read."""
    import tracemalloc

    from kiro_crew.history_rewrite import _leading_row_bytes

    path = tmp_path / "chat.jsonl"
    path.write_bytes(b"{}\n" + b"ab\n" * 3 + b"x" * 4_000_000 + b"\n")
    tracemalloc.start()
    try:
        assert _leading_row_bytes(path, 3) == 9
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 1_000_000
    assert _leading_row_bytes(path, 4) is None


def test_an_appends_rotation_measures_the_window_as_it_is_on_disk(tmp_path, monkeypatch):
    """A file in CRLF (a Windows text-mode write) is measured in its bytes on disk."""
    import kiro_crew.history as history

    rows = _rows(500)
    meta = {"created_at": "x", "tab_id": "t", "memory_mode": "persistent", "rows_before_window": 0}
    log, path = _transcript(tmp_path, meta, rows)
    path.write_bytes(path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    # The budget sits between the rows' LF size and their size on disk: the stamped
    # window alone is over it on disk, so it does not stop the file shrinking.
    lf_size = len(path.read_bytes().replace(b"\r\n", b"\n"))
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", lf_size + 10)
    assert log._maybe_rotate(path, "chat") == 300
    assert path.read_text(encoding="utf-8").splitlines(keepends=True)[1:] == rows[300:]
    assert b"\r\r" not in path.read_bytes()


@pytest.mark.asyncio
async def test_a_resume_reading_a_torn_rebase_places_the_page_by_the_corpus(tmp_path, monkeypatch):
    """A count read while a save re-bases it is not paired with the file's generation."""
    from unittest.mock import MagicMock

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    from kiro_crew.dashboard import archived_prefix, chat_handlers
    from kiro_crew.dashboard.chat import _save_slot_to_history

    state = _make_state(tmp_path)
    state.sessions._session_map.get = MagicMock(return_value="")
    slot = state.get_or_create_slot("s1")
    slot.append("user", "question 0")
    slot.drain()
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    seen: list[object] = []

    async def spy(*args, generation=None, **kwargs):
        seen.append(generation)
        return 0

    monkeypatch.setattr(archived_prefix, "live_offset", spy)
    slot._disk_older_rebases = 1  # a save's worker is between its two writes
    await chat_handlers._live_slot_resume_payload(state, slot)
    slot._disk_older_rebases = 2
    await chat_handlers._live_slot_resume_payload(state, slot)
    assert seen == [None, slot._disk_older_generation]


@pytest.mark.asyncio
async def test_a_session_read_after_the_saves_rotation_returns_the_whole_chat(
    tmp_path, monkeypatch
):
    """GET /api/sessions/{key} leads with the rows the save's rotation archived."""
    import json
    from types import SimpleNamespace

    from aiohttp import web

    import kiro_crew.history as history
    from kiro_crew.dashboard.handlers import api_session_detail

    rows = _rows(500)
    meta = {"created_at": "x", "memory_mode": "persistent", "last_consolidated": 500}
    log, path = _transcript(tmp_path, meta, rows)
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", path.stat().st_size // 2)
    assert log._maybe_rotate(path, "chat", drop_at_most=300) == 300
    want = [json.loads(row)["content"] for row in rows]
    app = web.Application()
    app["state"] = SimpleNamespace(conversation_log=log, _slots={})
    app.router.add_get("/api/sessions/{key}", api_session_detail)
    async with TestClient(TestServer(app)) as client:
        for query in ("", "?exclude_incognito=1"):
            resp = await client.get(f"/api/sessions/chat{query}")
            assert resp.status == 200, await resp.text()
            assert [m.get("content") for m in await resp.json()] == want, query
        before = sorted(p.name for p in tmp_path.rglob("*"))
        resp = await client.get("/api/sessions/never-was")
        assert (resp.status, await resp.json()) == (200, [])
        assert sorted(p.name for p in tmp_path.rglob("*")) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("during_the_read", [False, True])
async def test_a_session_read_of_a_retired_transcript_serves_no_part_of_it(
    tmp_path, monkeypatch, during_the_read
):
    """A merge retires a copy and keeps its archive: those rows alone are not the chat."""
    from types import SimpleNamespace

    from aiohttp import web

    import kiro_crew.history as history
    from kiro_crew.dashboard.handlers import api_session_detail
    from kiro_crew.history_archive_text import rotated_segment_paths

    meta = {"created_at": "x", "memory_mode": "persistent", "last_consolidated": 500}
    log, path = _transcript(tmp_path, meta, _rows(500))
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", path.stat().st_size // 2)
    assert log._maybe_rotate(path, "chat", drop_at_most=300) == 300

    def retire():
        assert log.delete_session("chat", keep_archive=True)

    if during_the_read:
        locked = log.locked_stems

        def retired_first(stems):
            monkeypatch.setattr(log, "locked_stems", locked)
            retire()
            return locked(stems)

        monkeypatch.setattr(log, "locked_stems", retired_first)
    else:
        retire()
    app = web.Application()
    app["state"] = SimpleNamespace(conversation_log=log, _slots={})
    app.router.add_get("/api/sessions/{key}", api_session_detail)
    async with TestClient(TestServer(app)) as client:
        resp = await client.get("/api/sessions/chat")
        assert (resp.status, await resp.json()) == (200, [])
    assert not path.exists() and rotated_segment_paths(log._dir, path.stem)


def test_the_artifacts_scan_lists_the_archive_once(tmp_path, monkeypatch):
    """Every session's archived file-change rows come from one listing of the archive."""
    import kiro_crew.history as history
    from kiro_crew import history_archive_text
    from kiro_crew.dashboard.handlers import artifacts as h

    log = None
    for n in range(3):
        log, path = _transcript(tmp_path, {"created_at": "x"}, _rows(500), f"chat{n}")
        monkeypatch.setattr(history, "_SESSION_MAX_BYTES", path.stat().st_size // 2)
        assert log._maybe_rotate(path, f"chat{n}") > 0
    archive = history._archive_dir(tmp_path)
    listings: list[str] = []
    real = os.listdir

    def counting(target=None):
        if target is not None and os.path.samefile(target, archive):
            listings.append(str(target))
        return real(target) if target is not None else real()

    monkeypatch.setattr(history_archive_text.os, "listdir", counting)
    h._collect_session_docs(log, {})
    assert len(listings) == 1


def test_a_rotation_during_the_document_scan_hides_no_document(tmp_path, monkeypatch):
    """A chat that rotates after the scan read another chat still lists its document."""
    import json

    import kiro_crew.history as history
    from kiro_crew.dashboard.handlers import artifacts as h

    for n in range(2):
        doc = {
            "role": "assistant",
            "content": "x",
            "meta": {"file_changes": [{"path": f"/{n}.md"}]},
        }
        rows = [json.dumps(doc) + "\n", *_rows(500)]
        log, path = _transcript(tmp_path, {"created_at": "x"}, rows, f"chat{n}")
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", path.stat().st_size // 2)
    real, read = log.read_file_change_messages, []

    def rotates_first(key, **kwargs):
        read.append(key)
        if len(read) == 2:
            assert log._maybe_rotate(log._path(key), key) > 0
        return real(key, **kwargs)

    monkeypatch.setattr(log, "read_file_change_messages", rotates_first)

    assert sorted(e["path"] for e in h._collect_session_docs(log, {})) == ["/0.md", "/1.md"]


# A fresh ``-I -S`` interpreter with one thread and no tracer of its own: the traced
# delta holds only what the parse keeps, never another thread's allocations or the
# frame depth an outer tracer set.
_FILE_CHANGE_WEIGHT_PROBE = (
    "import json, sys, threading, tracemalloc\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "from kiro_crew.history_projection_reads import _file_change_row, _segment_file_changes\n"
    "raws = [\n"
    "    json.dumps(\n"
    "        {\n"
    "            'ts': f'2026-12-22T00:00:{n % 60:02d}',\n"
    "            'role': 'assistant',\n"
    "            'meta': {'file_changes': [{'path': f'a{i}'} for i in range(40)]},\n"
    "        }\n"
    "    ).encode()\n"
    "    for n in range(50)\n"
    "]\n"
    "assert threading.active_count() == 1, threading.enumerate()\n"
    "tracemalloc.start()\n"
    "before = tracemalloc.get_traced_memory()[0]\n"
    "rows = [_file_change_row(raw) for raw in raws]\n"
    "kept = tracemalloc.get_traced_memory()[0] - before\n"
    "tracemalloc.stop()\n"
    "assert all(rows)\n"
    "print(json.dumps([_segment_file_changes._weigh(((1, 1), rows)), kept]))\n"
)


def test_the_archive_file_change_cache_charges_what_it_keeps(tmp_path):
    """An entry's weight covers the memory its rows hold, short paths included."""
    import subprocess
    import sys

    from kiro_crew import history_projection_reads
    from kiro_crew.subprocess_utf8 import UTF8_TEXT
    from kiro_crew.testing.wait import default_timeout

    import_root = Path(history_projection_reads.__file__).resolve().parents[1]
    done = subprocess.run(
        [sys.executable, "-I", "-S", "-B", "-c", _FILE_CHANGE_WEIGHT_PROBE, str(import_root)],
        cwd=tmp_path,
        capture_output=True,
        timeout=default_timeout(),
        check=False,
        **UTF8_TEXT,
    )
    assert done.returncode == 0, done.stderr[-4000:]
    weight, kept = json.loads(done.stdout)
    assert kept > 0
    assert weight >= kept


def test_an_apps_saved_transcript_after_a_rotation_returns_every_row(tmp_path, monkeypatch):
    """With no live slot, an app reads its saved chat with the rotated rows first."""
    from types import SimpleNamespace

    import kiro_crew.history as history
    from kiro_crew.apps.chat_slot_sdk import ChatSlotSDK
    from kiro_crew.dashboard.chat_utils import _history_key_for

    app = "slot-probe"
    key = f"{app}-job-1"
    saved = _history_key_for(key)
    log, path = _transcript(tmp_path, {"created_at": "x", "app": app}, _rows(500), saved)
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", path.stat().st_size // 2)
    assert log._maybe_rotate(path, saved) > 0
    state = SimpleNamespace(get_slot=lambda _key: None, conversation_log=log)
    rows = asyncio.run(ChatSlotSDK(app).transcript(state, key))
    assert len(rows) == 500


def test_a_retried_send_finds_its_message_after_a_rotation(tmp_path, monkeypatch):
    """The Crew API answers a retry from the saved chat, whose rows a rotation may archive."""
    from types import SimpleNamespace

    import kiro_crew.history as history
    from kiro_crew.dashboard import crew_api_chat_send

    sent, never_sent = f"msg_{1:032x}", f"msg_{2:032x}"
    first = json.dumps({"role": "user", "content": "hi", "meta": {"sendId": sent}}) + "\n"
    log, path = _transcript(tmp_path, {"created_at": "x"}, [first, *_rows(500)])
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", path.stat().st_size // 2)
    assert log._maybe_rotate(path, "chat") > 0
    assert sent not in path.read_text(encoding="utf-8")
    state = SimpleNamespace(conversation_log=log)
    assert crew_api_chat_send._in_file(state, "chat", sent)
    assert not crew_api_chat_send._in_file(state, "chat", never_sent)


def test_a_resume_of_a_chained_chat_does_not_trust_one_members_generation():
    """The archive count comes from the first member, so a later member's generation is no proof."""
    from kiro_crew.dashboard import archived_prefix

    class _Log:
        def __init__(self, keys):
            self.keys = keys

        def chained_keys(self, key):
            return self.keys

        def rotation_generation(self, key):
            return 7

    assert archived_prefix._window_current(_Log(["chat"]), "chat", 7, True)
    assert not archived_prefix._window_current(_Log(["chat-1", "chat"]), "chat", 7, True)


# A slot-detail page wholly in the archived rows reads only those rows, by byte offset
# (``archived_prefix.archive_page``). Each test compares with the full reader's answer.

SLOT = "bot"
KEY = f"dashboard:{SLOT}"


def _rows_module() -> Any:
    """``kiro_crew.history_archive_rows``, imported per test so a tree without it fails each test."""
    from kiro_crew import history_archive_rows

    return history_archive_rows


@pytest.fixture()
def rotating(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Transcripts under *tmp_path* rotate at about 125 rows and keep 30."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.history._SESSION_MAX_BYTES", 20_000)
    monkeypatch.setattr("kiro_crew.history._SESSION_KEEP_LINES", 30)
    return tmp_path  # the suite conftest resets the row-offset memo


def _append(log: ConversationLog, start: int, stop: int, prompts: int = 7) -> None:
    for i in range(start, stop):
        # A prompt every *prompts* rows, so a prompt-above scan has something to find.
        role = "user" if i % prompts == 0 else "assistant"
        log.append(KEY, role, f"row {i:04d} " + "x" * 60, mid=f"mid-{i}")


def _resident_slot(state: Any) -> Any:
    slot = state.get_or_create_slot(SLOT)
    for row in state.conversation_log.read_messages_chained(KEY):
        slot.append(
            row["role"],
            row["content"],
            ts=row["ts"],
            broadcast=False,
            meta=row.get("meta"),
            mint_mid=False,
        )
    slot.drain()
    slot._resumed_count = slot._disk_window_len = len(slot.messages)
    slot._dirty = False
    return slot


def _live(root: Path) -> Path:
    return root / "dashboard_bot.jsonl"


def _record(root: Path) -> Path:
    return root / "archive" / ".rotated" / "dashboard_bot.json"


def _archived(root: Path) -> int:
    count = history_archive_text.rotated_row_count(root, KEY, _live(root))
    assert count
    return count


def _full_reads(state: Any, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []
    real = state.conversation_log.read_messages_chained_full

    def recording(key: str) -> list[dict]:
        calls.append(key)
        return real(key)

    monkeypatch.setattr(state.conversation_log, "read_messages_chained_full", recording)
    return calls


async def _get(state: Any, query: str) -> dict:
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.get(f"/api/chat/slots/{SLOT}{query}")
        assert resp.status == 200, await resp.text()
        return await resp.json()


async def _full_reader_answer(state: Any, query: str, monkeypatch: pytest.MonkeyPatch) -> dict:
    with monkeypatch.context() as forced:
        forced.setattr("kiro_crew.dashboard.archived_prefix.count", lambda *_a: None)
        return await _get(state, query)


@pytest.mark.asyncio
@pytest.mark.parametrize("prompt", [False, True])
async def test_a_deep_page_reads_no_full_corpus(
    rotating: Path, monkeypatch: pytest.MonkeyPatch, prompt: bool
) -> None:
    """Pages across segment boundaries, at the first row and at the last archived row."""
    state = _make_state(rotating)
    await asyncio.to_thread(_append, state.conversation_log, 0, 600)
    assert len(list((rotating / "archive").glob("dashboard_bot__*.jsonl"))) >= 4
    archived = _archived(rotating)
    _resident_slot(state)
    extra = "&page_bytes=1&prompt_above=1" if prompt else ""

    full_reads = _full_reads(state, monkeypatch)
    for before in (1, 7, 40, 125, 126, 250, archived - 1, archived):
        query = f"?limit=20&before={before}{extra}"
        full_reads.clear()
        data = await _get(state, query)
        assert full_reads == [], before
        assert data == await _full_reader_answer(state, query, monkeypatch), before
        assert data["total"] == 600
        if prompt and before > 20:
            assert data["prompt_above"] is not None


@pytest.mark.asyncio
async def test_a_prompt_many_chunks_up_is_found(
    rotating: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scan reads up chunk by chunk until it meets the prompt, as the full reader finds it."""
    state = _make_state(rotating)
    await asyncio.to_thread(_append, state.conversation_log, 0, 600, 1000)
    archived = _archived(rotating)
    assert archived > 2 * 200 + 20
    _resident_slot(state)
    query = f"?limit=20&before={archived}&page_bytes=1&prompt_above=1"
    full_reads = _full_reads(state, monkeypatch)
    data = await _get(state, query)
    assert full_reads == []
    assert data["prompt_above"]["index"] == 0
    assert data == await _full_reader_answer(state, query, monkeypatch)


@pytest.mark.asyncio
async def test_a_page_reaching_the_live_rows_keeps_its_reader(
    rotating: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A page that ends past the archived rows is not an archive page."""
    state = _make_state(rotating)
    await asyncio.to_thread(_append, state.conversation_log, 0, 600)
    archived = _archived(rotating)
    _resident_slot(state)
    full_reads = _full_reads(state, monkeypatch)
    ends = [f"20&before={archived + n}" for n in (-archived, 1, 5, 19, 20)]
    for page in ("200", *ends):
        query = f"?limit={page}&page_bytes=1&prompt_above=1"
        full_reads.clear()
        data = await _get(state, query)
        assert full_reads == [], page
        assert data == await _full_reader_answer(state, query, monkeypatch), page


@pytest.mark.asyncio
async def test_a_deep_page_beside_one_live_row_reads_no_full_corpus(
    rotating: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A last row over the budget is the whole live file; a deep page still reads its rows."""
    state = _make_state(rotating)
    log = state.conversation_log
    await asyncio.to_thread(_append, log, 0, 100)
    await asyncio.to_thread(log.append, KEY, "assistant", "row 0100 " + "x" * 30_000, mid="m-100")
    assert len(log._read_messages(KEY)) == 1
    _resident_slot(state)
    query = "?limit=20&before=60"
    want = await _full_reader_answer(state, query, monkeypatch)
    full_reads = _full_reads(state, monkeypatch)
    assert await _get(state, query) == want
    assert full_reads == []
    assert want["total"] == 101


def test_a_range_equals_the_full_archive_read(rotating: Path) -> None:
    log = ConversationLog(base_dir=rotating)
    _append(log, 0, 600)
    every = log.read_rotated_messages(KEY)
    assert len(every) == _archived(rotating)
    for start, end in [
        (0, 1),
        (0, len(every)),
        (100, 140),
        (120, 260),
        (len(every) - 3, len(every)),
    ]:
        assert _rows_module().read_rotated_range(rotating, _live(rotating), start, end) == (
            every[start:end]
        )
    # A range past the archived rows ends with them, as a slice does.
    assert _rows_module().read_rotated_range(rotating, _live(rotating), 0, len(every) + 1) == every


@pytest.mark.parametrize("damage", ["count", "missing"])
def test_a_record_that_disagrees_answers_none(rotating: Path, damage: str) -> None:
    log = ConversationLog(base_dir=rotating)
    _append(log, 0, 600)
    stored = json.loads(_record(rotating).read_text(encoding="utf-8"))
    name = sorted(stored["segments"])[1]
    if damage == "count":
        stored["segments"][name][2] += 1
    else:
        del stored["segments"][name]
    _record(rotating).write_text(json.dumps(stored), encoding="utf-8")
    assert _rows_module().read_rotated_range(rotating, _live(rotating), 0, 300) is None


@pytest.mark.parametrize(
    "written, stands_for",
    [(b'{"role"', b'x"role"'), (b'"content"', b'"_type"  ')],
    ids=["not-json", "control-record"],
)
def test_a_row_that_does_not_read_back_answers_none(
    rotating: Path, written: bytes, stands_for: bytes
) -> None:
    """A row changed under an unchanged size and time stamp is not served."""
    log = ConversationLog(base_dir=rotating)
    _append(log, 0, 600)
    segment = history_archive_text.rotated_segment_paths(rotating, KEY)[0]
    stat = segment.stat()
    header, first, rest = segment.read_bytes().split(b"\n", 2)
    assert written in first
    segment.write_bytes(b"\n".join([header, first.replace(written, stands_for, 1), rest]))
    os.utime(segment, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert segment.stat().st_size == stat.st_size
    assert _rows_module().read_rotated_range(rotating, _live(rotating), 0, 5) is None
    assert _rows_module().read_rotated_range(rotating, _live(rotating), 5, 10) is not None


def test_a_segments_index_holds_only_its_message_rows(tmp_path: Path) -> None:
    """Blank lines and control records are passed over, as the full reader passes them."""
    rows = [b'{"role": "user"}', b' {"role": "assistant"}', b'{"role": "user", "content": "last"}']
    segment = tmp_path / "seg.jsonl"
    segment.write_bytes(
        b"\n".join(
            [b'{"reason": "rotate"}', rows[0], b"", b"  ", b'{"_type": "note"}', rows[1], rows[2]]
        )
    )
    starts, ends = _rows_module()._row_offsets(segment)
    data = segment.read_bytes()
    assert [data[start:end] for start, end in zip(starts, ends)] == rows


@pytest.mark.parametrize(
    "data",
    [None, b"", b"{broken\n", b'{"reason": "compact"}\n', b'{"reason": "rotate"}\n{"_type" oops\n'],
    ids=["missing", "empty", "broken-header", "other-reason", "broken-control-record"],
)
def test_a_segment_that_is_not_a_readable_rotation_has_no_index(
    tmp_path: Path, data: bytes | None
) -> None:
    segment = tmp_path / "seg.jsonl"
    if data is not None:
        segment.write_bytes(data)
    assert _rows_module()._row_offsets(segment) is None


@pytest.mark.asyncio
async def test_a_segment_that_does_not_index_takes_the_full_reader(
    rotating: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _make_state(rotating)
    await asyncio.to_thread(_append, state.conversation_log, 0, 600)
    _resident_slot(state)
    monkeypatch.setattr(_rows_module(), "_row_offsets", lambda _path: None)
    full_reads = _full_reads(state, monkeypatch)
    data = await _get(state, "?limit=20&before=50")
    assert full_reads
    assert [m["content"][:8] for m in data["messages"]] == [f"row {i:04d}" for i in range(30, 50)]


@pytest.mark.asyncio
async def test_the_newest_page_indexes_the_archive_for_load_earlier(
    rotating: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _make_state(rotating)
    await asyncio.to_thread(_append, state.conversation_log, 0, 600)
    _resident_slot(state)
    # As after a restart: the index is memory only.
    _rows_module()._offsets_memo.clear()
    full_reads = _full_reads(state, monkeypatch)
    await _get(state, "?limit=5")
    assert not full_reads
    for worker in threading.enumerate():
        if worker.name == "archive-offsets":
            worker.join(10)
    newest = history_archive_text.rotated_segment_paths(rotating, "dashboard_bot")[-1]
    assert _rows_module()._offsets_memo.get(history_archive_text._segment_key(newest))


@pytest.mark.asyncio
async def test_a_later_segment_of_another_reason_does_not_repeat_the_indexing(
    rotating: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import history_files

    state = _make_state(rotating)
    await asyncio.to_thread(_append, state.conversation_log, 0, 600)
    _resident_slot(state)
    newest = history_archive_text.rotated_segment_paths(rotating, "dashboard_bot")[-1]
    compacted = await asyncio.to_thread(
        history_files._archive_lines,
        "dashboard_bot",
        ['{"role": "user", "content": "rewound"}\n'],
        "compact",
        base=rotating,
    )
    assert history_archive_text.rotated_segment_paths(rotating, "dashboard_bot")[-1] == compacted
    _rows_module().warm_row_offsets(newest)
    threads = Mock()
    monkeypatch.setattr(_rows_module(), "threading", threads)
    full_reads = _full_reads(state, monkeypatch)
    await _get(state, "?limit=5")
    threads.Timer.assert_not_called()
    # The same open does start it when the rotated rows are not indexed.
    _rows_module()._offsets_memo.clear()
    await _get(state, "?limit=5")
    threads.Timer.assert_called_once()
    assert not full_reads


def test_a_large_segment_is_digested_off_the_rotation(
    rotating: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The digests land after the rotation returns; until then a rotation reads the segment."""
    inline_rows = history_archive_text._REMEMBER_INLINE_ROWS
    monkeypatch.setattr(history_archive_text, "_REMEMBER_INLINE_ROWS", 0)
    history_archive_text._digest_memo.clear()
    gate = threading.Event()
    entered = threading.Event()
    started: list[threading.Thread] = []
    real_digest = history_archive_text._digest_lines

    def held(lines: Any, **kwargs: Any) -> Any:
        started.append(threading.current_thread())
        entered.set()
        if not gate.wait(10):
            raise AssertionError("the test never released the digest")
        return real_digest(lines, **kwargs)

    monkeypatch.setattr(history_archive_text, "_digest_lines", held)
    log = ConversationLog(base_dir=rotating)
    try:
        _append(log, 0, 130)
        assert _archived(rotating) > 0
        assert entered.wait(10), "the background digest never started"
        assert started[0] is not threading.main_thread()
        assert len(history_archive_text._digest_memo) == 0
    finally:
        # Released and joined even when an assertion above fails, so no worker
        # fills the process-wide memos after the fixture resets them.
        gate.set()
        for worker in started:
            worker.join(10)
    assert not any(worker.is_alive() for worker in started)
    assert len(history_archive_text._digest_memo) == 1
    # The same thread indexed the segment's rows for "load earlier".
    (segment,) = (rotating / "archive").glob("dashboard_bot__*.jsonl")
    assert _rows_module()._offsets_memo.get(history_archive_text._segment_key(segment))
    # The rest digests inline, so no worker outlives the test.
    monkeypatch.setattr(history_archive_text, "_digest_lines", real_digest)
    monkeypatch.setattr(history_archive_text, "_REMEMBER_INLINE_ROWS", inline_rows)
    _append(log, 130, 600)
    rows = log.read_messages_chained_full(KEY)
    assert [r["content"][:8] for r in rows] == [f"row {i:04d}" for i in range(600)]
