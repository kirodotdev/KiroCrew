"""A size rotation does not archive a row an earlier rotation already archived.

An open dashboard tab saves its whole in-memory window back into the transcript
after another writer's append rotated the older part of that window into the
archive. Each later append then rotates again, and before this fix every rotation
archived those window rows once more: a chat with a once-a-minute cron and an open
tab wrote a new ~13 MB segment every minute until the disk was full.
"""

from __future__ import annotations

import asyncio
import json
from collections import Counter

import pytest
from chat_test_helpers import _make_state

from kiro_crew.history import mint_row_mid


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
    state._slots.clear()
    restore_recent_sessions(state, window_minutes=9999)
    slot = state._slots["s1"]
    assert len(slot.messages) == 500
    key = _history_key_for("s1")
    return state, slot, key, state.conversation_log._path(key)


def _archived_rows(state, path):
    """Every message row in the chat's ``rotate`` segments, oldest segment first."""
    from kiro_crew import history_archive_text

    rows = []
    for seg in history_archive_text.rotated_segment_paths(state.conversation_log._dir, path.stem):
        lines = seg.read_text(encoding="utf-8").splitlines()
        header = json.loads(lines[0])
        assert header["reason"] == "rotate"
        rows.extend(json.loads(line) for line in lines[1:] if line.strip())
    return rows


@pytest.mark.asyncio
async def test_open_tab_save_after_rotation_does_not_archive_its_window_again(
    tmp_path, monkeypatch
):
    import kiro_crew.history as history
    from kiro_crew.dashboard.chat import _save_slot_to_history

    turns, cycles = 400, 4
    state, slot, key, path = await _restored(tmp_path, monkeypatch, turns)
    for cycle in range(cycles):
        # A cron-like writer appends to the chat at the size cap: the append rotates.
        monkeypatch.setattr(history, "_SESSION_MAX_BYTES", path.stat().st_size + 50)
        slot.append("user", f"typed {cycle}")
        await asyncio.to_thread(
            state.conversation_log.append, key, "assistant", f"cron {cycle}", mid=mint_row_mid()
        )
        assert state.conversation_log.rotation_generation(key) == cycle + 1
        # The open tab's next save writes its whole window back.
        await asyncio.to_thread(_save_slot_to_history, state, slot)

    archived = _archived_rows(state, path)
    copies = sorted(t for t, n in Counter(r.get("content") for r in archived).items() if n > 1)
    assert copies == [], f"{len(copies)} rows archived more than once, e.g. {copies[:3]}"
    # Nothing is lost: every row is in the archive or the live file, in order.
    live = state.conversation_log.read_messages(key)
    asked = [
        int(r["content"].split()[1])
        for r in [*archived, *live]
        if str(r.get("content", "")).startswith("question ")
    ]
    assert sorted(set(asked)) == list(range(turns))
    assert [f"cron {c}" for c in range(cycles)] == [
        r["content"] for r in [*archived, *live] if str(r.get("content", "")).startswith("cron ")
    ]


def test_an_edited_or_id_less_row_is_archived_again(tmp_path):
    """Only a leading row with an id and every field equal is taken for its archived copy."""
    from kiro_crew import history_archive_text
    from kiro_crew.history_files import _archive_lines

    row = {"role": "user", "content": "first", "ts": "2026-01-01T00:00:01", "meta": {"mid": "m1"}}
    # Two real id-less rows can be equal in every field (a legacy transcript, a
    # coarse clock); rotation archived one, and the survivor is not its copy.
    twin = {"role": "user", "content": "ok", "ts": "2026-01-01T00:00:02"}
    lines = [json.dumps(row) + "\n", json.dumps(twin) + "\n"]
    _archive_lines("chat", lines, "rotate", base=tmp_path)
    edited = {**row, "content": "first, edited"}
    for dropped in ([edited], [twin, row]):
        lines = [json.dumps(r) + "\n" for r in dropped]
        assert history_archive_text.already_archived(tmp_path, "chat", lines) == set()
    # Only the leading run of archived rows is left out: a gap would break the fold.
    lines = [json.dumps(r) + "\n" for r in (row, edited, row)]
    assert history_archive_text.already_archived(tmp_path, "chat", lines) == {0}
    # Nothing is left out when an id-less row follows the run: the read could not
    # fold a new segment that opens on a row the archive may also hold.
    lines = [json.dumps(r) + "\n" for r in (row, twin)]
    assert history_archive_text.already_archived(tmp_path, "chat", lines) == set()


def test_rows_no_segment_names_are_new_without_parsing_the_segments(tmp_path, monkeypatch):
    """After a restart no segment is in the memo: a first row none names ends the compare."""
    from kiro_crew import history_archive_text
    from kiro_crew.history_files import _archive_lines

    def rows(first, last):
        at = "2026-01-01T00:{:02d}:00"
        return [
            json.dumps({**_msg(f"q{i}", f"m{i}x"), "ts": at.format(i)}) + "\n"
            for i in range(first, last)
        ]

    _archive_lines("chat", rows(0, 3), "rotate", base=tmp_path)
    _archive_lines("chat", rows(3, 6), "rotate", base=tmp_path)
    parsed = []
    real = history_archive_text._segment_digests
    monkeypatch.setattr(
        history_archive_text, "_segment_digests", lambda path: parsed.append(path) or real(path)
    )
    assert history_archive_text.already_archived(tmp_path, "chat", rows(6, 9)) == set()
    assert parsed == []
    # Rows held across both segments are still found, from the older one on.
    assert history_archive_text.already_archived(tmp_path, "chat", rows(2, 8)) == {0, 1, 2, 3}


def test_a_compaction_segment_does_not_hide_an_older_rotations_rows(tmp_path):
    """A newer ``compact`` segment that starts no later than the dropped rows is passed over."""
    from kiro_crew import history_archive_text
    from kiro_crew.history_files import _archive_lines

    at = "2026-01-01T00:{:02d}:00"
    lines = [json.dumps({**_msg(f"q{i}", f"m{i}x"), "ts": at.format(i)}) + "\n" for i in range(5)]
    summed = json.dumps({**_msg("summed up", "c1x"), "ts": at.format(2)}) + "\n"
    _archive_lines("chat", lines, "rotate", base=tmp_path)
    _archive_lines("chat", [summed], "compact", base=tmp_path)
    segments = history_archive_text.rotated_segment_paths(tmp_path, "chat")
    assert [json.loads(p.open().readline())["reason"] for p in segments] == ["rotate", "compact"]
    # The open tab wrote rows 2 on back; the rotation holds them.
    copies, holders = history_archive_text.archived_copies(tmp_path, "chat", lines[2:])
    assert copies == {0, 1, 2}
    assert holders == segments[:1]


def _msg(content, mid=None):
    row = {"role": "user", "content": content}
    return {**row, "meta": {"mid": mid}} if mid else row


def _rotate(tmp_path, dropped):
    """One rotation of *dropped* rows that crashes before the live rewrite."""
    from kiro_crew import history_archive_text
    from kiro_crew.history_files import _archive_lines

    lines = [json.dumps(r) + "\n" for r in dropped]
    skip = history_archive_text.already_archived(tmp_path, "chat", lines)
    _archive_lines(
        "chat", [ln for i, ln in enumerate(lines) if i not in skip], "rotate", base=tmp_path
    )
    return skip


def _read(tmp_path):
    from kiro_crew.history import ConversationLog

    return [m["content"] for m in ConversationLog(base_dir=tmp_path).read_rotated_messages("chat")]


def test_a_crash_copy_with_an_id_less_row_is_folded_by_the_read(tmp_path):
    """After a crash left a copy holding an id-less row, the next segment still folds."""
    a, b, c, d = _msg("A", "ma"), _msg("B"), _msg("C", "mc"), _msg("D", "md")
    _rotate(tmp_path, [a, b, c])  # crashes: the live file still holds A, B, C
    assert _rotate(tmp_path, [a, b, c, d]) == set()
    assert _read(tmp_path) == ["A", "B", "C", "D"]


def test_a_crash_copy_written_after_a_skip_is_folded_by_the_read(tmp_path):
    """A crash copy that began after skipped rows: the next segment opens on that copy."""
    a, b, c, d, e = _msg("A", "ma"), _msg("B", "mb"), _msg("C", "mc"), _msg("D"), _msg("E", "me")
    _rotate(tmp_path, [a, b])
    assert _rotate(tmp_path, [a, b, c, d]) == {0, 1}  # crashes: the live file holds A to D
    assert _rotate(tmp_path, [a, b, c, d, e]) == {0, 1}
    assert _read(tmp_path) == ["A", "B", "C", "D", "E"]


def test_a_new_id_less_row_after_the_run_keeps_the_skip(tmp_path):
    """An id-less row the newest segment does not hold is new, so the run is still left out."""
    a, b, d, e = _msg("A", "ma"), _msg("B", "mb"), _msg("D"), _msg("E", "me")
    _rotate(tmp_path, [a, b])
    assert _rotate(tmp_path, [a, b, d, e]) == {0, 1}
    assert _read(tmp_path) == ["A", "B", "D", "E"]


def test_a_lone_surrogate_row_is_matched_and_does_not_stop_rotation(tmp_path):
    """A row that persisted an escaped lone surrogate is still digested and matched."""
    from kiro_crew import history_archive_text
    from kiro_crew.history_files import _archive_lines

    row = {"role": "user", "content": "bad \ud800 text", "meta": {"mid": "m1"}}
    after = {"role": "user", "content": "next", "meta": {"mid": "m2"}}
    _archive_lines("chat", [json.dumps(row) + "\n"], "rotate", base=tmp_path)
    lines = [json.dumps(r) + "\n" for r in (row, after)]
    assert history_archive_text.already_archived(tmp_path, "chat", lines) == {0}
