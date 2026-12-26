"""What a size rotation leaves behind, and what its readers still find."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import patch

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew import history, history_rewrite, session_digest
from kiro_crew.dashboard.handlers import crew_worker_recap
from kiro_crew.dashboard.slot_persistence import transcript_merge
from kiro_crew.history import ConversationLog

KEY = "dashboard_chat-1"
HEADER = json.dumps({"_type": "metadata", "rotation_generation": 1})


def _row(role: str, content: str, mid: str = "") -> str:
    record: dict = {"role": role, "content": content}
    if mid:
        record["meta"] = {"mid": mid}
    return json.dumps(record)


def _segment(sessions: Path, stem: str, *rows: str) -> None:
    archive = sessions / "archive"
    archive.mkdir(parents=True, exist_ok=True)
    head = json.dumps({"_type": "archive", "reason": "rotate"})
    (archive / f"{stem}__20260101-000000.jsonl").write_text("\n".join((head, *rows)) + "\n")


def test_a_first_message_that_names_type_is_not_a_header(tmp_path: Path) -> None:
    path = tmp_path / "t.jsonl"
    for first, is_header in (
        (_row("user", "x") + "\n", False),
        (json.dumps({"role": "user", "content": "x", "meta": {"_type": "y"}}) + "\n", False),
        (HEADER + "\n", True),
        ('{"_type": "metadata", "rot\n', True),
    ):
        path.write_text(first)
        assert (history_rewrite._first_line(path) == first) is is_header, first


def test_the_byte_budget_counts_two_byte_line_ends(tmp_path: Path, monkeypatch) -> None:
    log = ConversationLog(base_dir=tmp_path)
    path = log._path(KEY)
    rows = [_row("user", f"row {i:03}") for i in range(20)]
    path.write_bytes("".join(line + "\r\n" for line in (HEADER, *rows)).encode())
    # Ten rows fit when each line end is one byte, and do not when it is two.
    budget = sum(len(line) + 1 for line in (HEADER, *rows[-10:]))
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", budget)

    with log._locked(path.stem):
        assert log._maybe_rotate(path, KEY) == 11


def test_file_copies_still_in_the_limit_hold_rows_in_the_live_file(monkeypatch) -> None:
    copy = json.dumps({"role": "assistant", "meta": {"file_changes": [{"before": "a"}]}})
    lines = [_row("user", "a"), copy, _row("user", "b"), copy, _row("user", "c")]

    monkeypatch.setattr(transcript_merge, "_file_changes_keep_turns", lambda: 0)
    assert transcript_merge.rows_before_kept_file_changes(lines) == 5
    monkeypatch.setattr(transcript_merge, "_file_changes_keep_turns", lambda: 1)
    assert transcript_merge.rows_before_kept_file_changes(lines) == 3


def test_held_rows_over_the_byte_budget_do_not_stop_a_rotation(tmp_path: Path, monkeypatch) -> None:
    log = ConversationLog(base_dir=tmp_path)
    path = log._path(KEY)
    rows = [_row("user", f"row {i:03}") for i in range(300)]
    path.write_text("".join(line + "\n" for line in (HEADER, *rows)))
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", 2000)

    with log._locked(path.stem):
        assert log._maybe_rotate(path, KEY, may_drop=lambda lines: 0) > 0


async def _a_failed_rotation(tmp_path, monkeypatch):
    """A restored long chat whose save's rotation could not write."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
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
    consolidated = {"last_consolidated": len(log.read_messages(key))}
    await asyncio.to_thread(log.update_metadata, key, consolidated)

    def full(*args, **kwargs):
        raise OSError("disk full")

    with monkeypatch.context() as broken:
        broken.setattr(history_rewrite, "_facade_archive_lines", full)
        slot.append("user", "question new")
        await asyncio.to_thread(_save_slot_to_history, state, slot)

    assert slot._rotation_owed and log.rotation_generation(key) == 0
    return state, slot, log, key


@pytest.mark.asyncio
async def test_a_rotation_that_could_not_write_is_tried_again_later(tmp_path, monkeypatch):
    state, slot, log, key = await _a_failed_rotation(tmp_path, monkeypatch)
    # Not at once: with nothing new to write, the flush waits out the gap.
    slot._dirty = False
    await asyncio.to_thread(state._flush_dirty_slots)
    assert log.rotation_generation(key) == 0
    slot._rotation_retry_at = 0.0
    await asyncio.to_thread(state._flush_dirty_slots)
    assert not slot._rotation_owed and log.rotation_generation(key) == 1


@pytest.mark.asyncio
async def test_an_edit_saved_inside_the_gap_does_not_retry_the_rotation(tmp_path, monkeypatch):
    state, slot, log, key = await _a_failed_rotation(tmp_path, monkeypatch)
    slot.append("user", "question newer")
    await asyncio.to_thread(state._flush_dirty_slots)

    assert log.read_messages(key)[-1]["content"] == "question newer"
    assert log.rotation_generation(key) == 0
    assert slot._rotation_owed and log._path(key).stem in log.rotation_failed


@pytest.mark.asyncio
async def test_resume_pages_on_the_generation_its_total_was_counted_on(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    from kiro_crew.dashboard import archived_prefix, display_floor
    from kiro_crew.dashboard.chat import _save_slot_to_history

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    slot.append("user", "hello")
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    state._slots.clear()
    clip = display_floor.clip_page_off_loop
    seen: list[int] = []

    async def saved_between(*args, **kwargs):
        state._slots["s1"]._disk_older_generation = 7
        return await clip(*args, **kwargs)

    async def offset(*args, generation, **kwargs):
        seen.append(generation)
        return 0

    monkeypatch.setattr(display_floor, "clip_page_off_loop", saved_between)
    monkeypatch.setattr(archived_prefix, "live_offset", offset)
    async with TestClient(TestServer(_make_app(state))) as client:
        response = await client.post("/api/chat/slots/s1/resume", json={})
        assert response.status == 200, await response.text()

    assert seen == [0]


def test_a_digest_sees_rows_a_rotation_moved_while_it_read(tmp_path: Path, monkeypatch) -> None:
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    live = sessions / f"{KEY}.jsonl"
    live.write_text("\n".join((HEADER, _row("user", "first"), _row("user", "second"))) + "\n")
    scan = session_digest._scan_transcript

    def rotate_first(path, **kwargs):
        if path == live and not (sessions / "archive").exists():
            _segment(sessions, KEY, _row("user", "first"))
            live.write_text("\n".join((HEADER, _row("user", "second"))) + "\n")
        return scan(path, **kwargs)

    monkeypatch.setattr(session_digest, "_scan_transcript", rotate_first)
    with (
        patch.object(session_digest, "data_home", return_value=tmp_path),
        patch.object(session_digest, "kiro_sessions_dir", return_value=tmp_path / "cli"),
    ):
        found = session_digest.digest("uid", (KEY,), "")

    assert (found.first_message, found.turns) == ("first", 2)


def test_a_digest_counts_rows_once_while_a_rotation_is_half_done(tmp_path: Path) -> None:
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    # The segment is written and the live file not yet replaced; a row repeated
    # within the live file still counts twice.
    _segment(sessions, KEY, _row("user", "first"))
    rows = (_row("user", "first"), _row("user", "again"), _row("user", "again"))
    (sessions / f"{KEY}.jsonl").write_text("\n".join((HEADER, *rows)) + "\n")
    with (
        patch.object(session_digest, "data_home", return_value=tmp_path),
        patch.object(session_digest, "kiro_sessions_dir", return_value=tmp_path / "cli"),
    ):
        found = session_digest.digest("uid", (KEY,), "")

    assert (found.first_message, found.turns) == ("first", 3)


def test_a_rewind_after_a_half_done_rotation_still_counts_each_row_once(tmp_path: Path) -> None:
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    _segment(sessions, KEY, _row("user", "first"))
    # A newer segment of another reason does not hide the rotation's copy.
    head = json.dumps({"_type": "archive", "reason": "rewind"})
    rewound = sessions / "archive" / f"{KEY}__20260101-000001.jsonl"
    rewound.write_text("\n".join((head, _row("user", "dropped"))) + "\n")
    rows = (_row("user", "first"), _row("user", "second"))
    (sessions / f"{KEY}.jsonl").write_text("\n".join((HEADER, *rows)) + "\n")
    with (
        patch.object(session_digest, "data_home", return_value=tmp_path),
        patch.object(session_digest, "kiro_sessions_dir", return_value=tmp_path / "cli"),
    ):
        found = session_digest.digest("uid", (KEY,), "")

    assert (found.first_message, found.turns) == ("first", 2)


def test_the_parent_lookup_reads_rotated_rows(tmp_path: Path) -> None:
    log = _make_state(tmp_path).conversation_log
    parent = "dashboard:parent"
    path = log._path(parent)
    path.write_text(HEADER + "\n" + _row("user", "live", "new") + "\n")
    _segment(path.parent, path.stem, _row("user", "moved", "old"))
    log.read_messages_chained_page(parent, limit=0)

    assert crew_worker_recap._parent_row_ids(log, parent, None, "worker") == {"new", "old"}
