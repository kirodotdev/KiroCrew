"""A chat's archive record belongs to the chat that wrote it, not to its key.

The trash leaves ``archive/.rotated/<stem>.json`` behind, so a new chat on the same
key must neither read it as its own nor overwrite it; a restore puts it back.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from session_storage_helpers import (  # noqa: F401 -- fixtures are requested by name
    _NOW,
    _cli_half,
    _fresh_scan_cache,
    _index,
    stores_fixture,
)

from kiro_crew import channel_transcript_migration
from kiro_crew import history_archive_text as text
from kiro_crew import session_storage
from kiro_crew.history_files import _next_segment
from kiro_crew.history_metadata_line import METADATA_LINE_TRANSIENT

KEY = "dashboard_chat-1"
OLD = "2026-01-01T00:00:00.000000-08:00"
NEW = "2026-06-01T00:00:00.000000-07:00"
GONE = f"{KEY}__20260101-000000.jsonl"


def _live(sessions: Path, created_at: str | None) -> None:
    sessions.mkdir(parents=True, exist_ok=True)
    head: dict[str, object] = {"_type": "metadata", "rotation_generation": 1}
    if created_at is not None:
        head["created_at"] = created_at
    row = json.dumps({"role": "assistant", "content": "hi"})
    (sessions / f"{KEY}.jsonl").write_text(json.dumps(head) + "\n" + row + "\n")


def _record(sessions: Path, created_at: str | None) -> Path:
    """A record that counts rows in a segment that is gone, as the trash leaves it."""
    path = sessions / "archive" / ".rotated" / f"{KEY}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    body: dict[str, object] = {"live_head": "", "segments": {GONE: [0, 0, 3, 0]}}
    if created_at is not None:
        body["created_at"] = created_at
    path.write_text(json.dumps(body))
    return path


def _segment(sessions: Path, stamp: str) -> dict[str, list[int]]:
    """A rotate segment on disk, and the entry a record gives it."""
    segment = sessions / "archive" / f"{KEY}__{stamp}.jsonl"
    segment.write_text(json.dumps({"_type": "archive", "reason": "rotate"}) + "\n")
    st = os.stat(segment)
    return {segment.name: [st.st_size, st.st_mtime_ns, 0, 0]}


def _aside(sessions: Path, created_at: str) -> Path:
    return text._aside_file(sessions / "archive" / ".rotated" / f"{KEY}.json", created_at)


def test_a_new_chat_does_not_read_another_chats_record(tmp_path: Path) -> None:
    _record(tmp_path, OLD)
    _live(tmp_path, NEW)

    assert text.lost_segment_paths(tmp_path, KEY) == []
    assert text.recorded_rows(tmp_path, KEY) == {}


def test_the_chat_that_wrote_it_still_reads_it(tmp_path: Path) -> None:
    _record(tmp_path, OLD)
    _live(tmp_path, OLD)

    assert [p.name for p in text.lost_segment_paths(tmp_path, KEY)] == [GONE]


def test_a_record_or_live_file_without_identity_is_trusted(tmp_path: Path) -> None:
    _record(tmp_path, None)
    _live(tmp_path, NEW)
    assert [p.name for p in text.lost_segment_paths(tmp_path, KEY)] == [GONE]

    _record(tmp_path, OLD)
    _live(tmp_path, None)
    assert [p.name for p in text.lost_segment_paths(tmp_path, KEY)] == [GONE]

    # No live file at all (a merged copy's stem): the record still speaks.
    (tmp_path / f"{KEY}.jsonl").unlink()
    assert [p.name for p in text.lost_segment_paths(tmp_path, KEY)] == [GONE]


def test_a_write_stamps_the_live_chat(tmp_path: Path) -> None:
    _live(tmp_path, NEW)
    (tmp_path / "archive").mkdir()
    record = tmp_path / "archive" / ".rotated" / f"{KEY}.json"

    text._save_record(record, "h", _segment(tmp_path, "20260601-000000"), sync=True)

    assert json.loads(record.read_text())["created_at"] == NEW


def test_a_write_sets_another_chats_record_aside(tmp_path: Path) -> None:
    record = _record(tmp_path, OLD)
    kept = record.read_text()
    _live(tmp_path, NEW)

    text._save_record(record, "h", _segment(tmp_path, "20260601-000000"), sync=True)

    written = json.loads(record.read_text())
    assert written["created_at"] == NEW
    assert GONE not in written["segments"]
    assert _aside(tmp_path, OLD).read_text() == kept
    assert GONE in text.recorded_rows(tmp_path, KEY, every_chat=True)


def test_a_new_segment_is_not_named_as_another_chats(tmp_path: Path) -> None:
    record = _record(tmp_path, OLD)
    _live(tmp_path, NEW)
    text._save_record(record, "", {}, sync=True)
    assert not record.exists() and _aside(tmp_path, OLD).exists()

    # The old chat's segment is in the trash and comes back under its own name.
    assert _next_segment(tmp_path / "archive", KEY, "20251231-000000") == ("20260101-000000", 1)


def test_retention_notes_set_another_chats_record_aside(tmp_path: Path) -> None:
    _record(tmp_path, OLD)
    _live(tmp_path, NEW)
    segment = tmp_path / "archive" / f"{KEY}__20260601-000000.jsonl"
    segment.write_text("x")

    with text._record_lock(tmp_path / "archive"):
        assert text._note_verdicts(tmp_path, KEY, {segment: (2, True)})

    record = json.loads((tmp_path / "archive" / ".rotated" / f"{KEY}.json").read_text())
    assert record["created_at"] == NEW and GONE not in record["segments"]
    assert _aside(tmp_path, OLD).exists()


def test_a_restore_puts_its_own_record_back(tmp_path: Path) -> None:
    _record(tmp_path, OLD)
    old = (tmp_path / "archive" / ".rotated" / f"{KEY}.json").read_text()
    _live(tmp_path, NEW)
    record = tmp_path / "archive" / ".rotated" / f"{KEY}.json"
    text._save_record(record, "", _segment(tmp_path, "20260601-000000"), sync=True)
    new = (tmp_path / "archive" / ".rotated" / f"{KEY}.json").read_text()
    assert _aside(tmp_path, OLD).read_text() == old

    _live(tmp_path, OLD)  # the old chat is back from the trash
    text.restore_rotated_record(tmp_path, KEY)

    assert (tmp_path / "archive" / ".rotated" / f"{KEY}.json").read_text() == old
    assert _aside(tmp_path, NEW).read_text() == new
    assert not _aside(tmp_path, OLD).exists()
    assert [p.name for p in text.lost_segment_paths(tmp_path, KEY)] == [GONE]


def test_a_restore_leaves_a_record_without_identity(tmp_path: Path) -> None:
    _aside(tmp_path, OLD).parent.mkdir(parents=True)
    _aside(tmp_path, OLD).write_text(json.dumps({"live_head": "", "segments": {}}))
    record = _record(tmp_path, None)
    _live(tmp_path, OLD)

    text.restore_rotated_record(tmp_path, KEY)

    assert "created_at" not in json.loads(record.read_text())
    assert _aside(tmp_path, OLD).exists()


def test_a_delete_removes_only_the_deleted_chats_records(tmp_path: Path) -> None:
    record = _record(tmp_path, NEW)
    _aside(tmp_path, NEW).write_text("{}")
    _aside(tmp_path, OLD).write_text("{}")  # a chat in the trash
    other = tmp_path / "archive" / ".rotated" / "dashboard_chat-10.json"
    other.write_text("{}")

    text.forget_rotated_record(tmp_path / "archive", KEY, NEW)

    left = sorted(p.name for p in other.parent.glob("*.json"))
    assert left == sorted([other.name, _aside(tmp_path, OLD).name])
    assert not record.exists()


def test_a_delete_keeps_the_record_of_a_chat_in_the_trash(tmp_path: Path) -> None:
    # The old chat went to the trash; a new one on the key never wrote a record.
    record = _record(tmp_path, OLD)
    kept = record.read_text()

    text.forget_rotated_record(tmp_path / "archive", KEY, NEW)
    assert record.read_text() == kept
    text.forget_rotated_record(tmp_path / "archive", KEY)  # a chat with no created_at
    assert record.read_text() == kept

    text.forget_rotated_record(tmp_path / "archive", KEY, OLD)
    assert not record.exists()


def test_records_set_aside_for_close_identities_stay_apart(tmp_path: Path) -> None:
    west, east = "2026-01-01T00:00:00-08:00", "2026-01-01T00:00:00+08:00"
    assert _aside(tmp_path, west) != _aside(tmp_path, east)


def test_a_record_not_put_back_is_read_and_reclaimed(tmp_path: Path) -> None:
    # The new chat set the old one's aside; the restore did not put it back.
    _record(tmp_path, OLD)
    _live(tmp_path, NEW)
    record = tmp_path / "archive" / ".rotated" / f"{KEY}.json"
    text._save_record(record, "", _segment(tmp_path, "20260601-000000"), sync=True)
    new = record.read_text()
    _live(tmp_path, OLD)

    assert [p.name for p in text.lost_segment_paths(tmp_path, KEY)] == [GONE]

    with text._record_lock(tmp_path / "archive"):
        claimed = text._claim_record(record)
    assert claimed is not None and GONE in claimed[1] and claimed[2] == OLD
    assert json.loads(record.read_text())["created_at"] == OLD
    assert _aside(tmp_path, NEW).read_text() == new
    assert not _aside(tmp_path, OLD).exists()


def test_restore_from_trash_brings_the_record_back(stores: tuple[Path, Path]) -> None:
    crew_home, kiro_home = stores
    sessions = crew_home / "sessions"
    _cli_half(kiro_home, "aaaa1111", log_bytes=32, age_days=40)
    _live(sessions, OLD)
    old = _record(sessions, OLD).read_text()
    for written in sessions.rglob("*.json*"):
        os.utime(written, (_NOW - 40 * 86400,) * 2)

    batch = session_storage.move_to_trash(
        ["aaaa1111"], reason="manual", index=_index({"aaaa1111": KEY}), now=_NOW
    )
    # A new chat on the key writes its record, then goes away again.
    _live(sessions, NEW)
    text._save_record(sessions / "archive" / ".rotated" / f"{KEY}.json", "", {}, sync=True)
    assert _aside(sessions, OLD).read_text() == old
    (sessions / f"{KEY}.jsonl").unlink()

    assert session_storage.restore(batch.batch_id) == 1

    assert (sessions / "archive" / ".rotated" / f"{KEY}.json").read_text() == old


UNLISTED = f"{KEY}__20260601-000000.jsonl"


def _note(sessions: Path, name: str = UNLISTED) -> bool:
    segment = sessions / "archive" / name
    segment.write_text("x")
    with text._record_lock(sessions / "archive"):
        return bool(text._note_verdicts(sessions, KEY, {segment: (2, True)}))


def test_a_write_over_a_record_without_identity_does_not_claim_it(tmp_path: Path) -> None:
    record = _record(tmp_path, None)
    _live(tmp_path, NEW)

    assert _note(tmp_path)

    written = json.loads(record.read_text())
    assert "created_at" not in written and GONE in written["segments"]


def test_a_write_waits_when_the_live_chat_cannot_be_told(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = _record(tmp_path, OLD)
    kept = record.read_text()
    _live(tmp_path, NEW)
    monkeypatch.setattr(text, "read_metadata_state", lambda *_a: ({}, METADATA_LINE_TRANSIENT))

    assert not _note(tmp_path)  # so retention keeps the segment
    assert record.read_text() == kept
    assert [p.name for p in text.lost_segment_paths(tmp_path, KEY)] == [GONE]


def test_a_write_waits_when_the_transcript_is_gone_or_damaged(tmp_path: Path) -> None:
    record = _record(tmp_path, OLD)
    kept = record.read_text()
    assert not _note(tmp_path)  # no transcript, not listed: it may be another chat's

    (tmp_path / f"{KEY}.jsonl").write_bytes(b"\xff\xfe not utf-8\n")
    assert not _note(tmp_path)
    assert record.read_text() == kept


def test_a_retired_copys_segments_are_noted_under_its_own_record(tmp_path: Path) -> None:
    record = _record(tmp_path, OLD)  # a channel merge removed the copy's transcript

    assert _note(tmp_path, GONE)

    written = json.loads(record.read_text())
    assert written["created_at"] == OLD and written["segments"][GONE] == [0, 0, 3, 0, 1]


def test_a_read_with_no_transcript_adds_no_segment(tmp_path: Path) -> None:
    record = _record(tmp_path, OLD)
    added = _segment(tmp_path, "20260601-000000")

    text._save_record(record, "", added)

    assert list(json.loads(record.read_text())["segments"]) == [GONE]


def test_an_unlisted_segment_does_not_hold_back_the_listed_ones(tmp_path: Path) -> None:
    _record(tmp_path, OLD)
    listed, unlisted = tmp_path / "archive" / GONE, tmp_path / "archive" / UNLISTED
    listed.write_text("x")
    unlisted.write_text("x")

    with text._record_lock(tmp_path / "archive"):
        removable = text._note_verdicts(tmp_path, KEY, {unlisted: (2, True), listed: (3, True)})

    assert removable == [listed]


def test_deleting_the_channel_chat_takes_a_retired_copys_record(tmp_path: Path) -> None:
    _live(tmp_path, OLD)
    record = _record(tmp_path, NEW)
    channel_transcript_migration._unname_record(tmp_path, KEY, OLD)  # another chat's: left
    assert json.loads(record.read_text())["created_at"] == NEW

    record = _record(tmp_path, OLD)
    channel_transcript_migration._unname_record(tmp_path, KEY, OLD)

    assert "created_at" not in json.loads(record.read_text())
    text.forget_rotated_record(tmp_path / "archive", KEY, NEW)  # the channel chat's identity
    assert not record.exists()


def test_a_restore_not_yet_published_keeps_its_segments(tmp_path: Path) -> None:
    _aside(tmp_path, OLD).parent.mkdir(parents=True)
    _aside(tmp_path, OLD).write_text("{}")  # no key record, and no transcript yet

    assert not _note(tmp_path)


def test_a_legacy_transcript_still_writes_the_record_it_has(tmp_path: Path) -> None:
    record = _record(tmp_path, OLD)
    _live(tmp_path, None)

    assert _note(tmp_path)

    written = json.loads(record.read_text())
    assert written["created_at"] == OLD and GONE in written["segments"]


def test_a_missing_record_reads_the_chats_own_set_aside_one(tmp_path: Path) -> None:
    record = _record(tmp_path, OLD)
    record.rename(_aside(tmp_path, OLD))  # rename-ok: fresh tmp dir, no open handle
    _live(tmp_path, OLD)

    assert [p.name for p in text.lost_segment_paths(tmp_path, KEY)] == [GONE]
    assert text.recorded_rows(tmp_path, KEY) == {GONE: 3}


def test_a_delete_keeps_a_record_it_cannot_read(tmp_path: Path) -> None:
    record = _record(tmp_path, OLD)
    record.write_text("{not json")

    text.forget_rotated_record(tmp_path / "archive", KEY, NEW)

    assert record.read_text() == "{not json"


def test_a_restore_never_raises_on_a_first_line_it_cannot_parse(tmp_path: Path) -> None:
    _record(tmp_path, OLD)
    _aside(tmp_path, NEW).write_text("{}")
    (tmp_path / f"{KEY}.jsonl").write_text("[" * 100_000 + "\n")

    text.restore_rotated_record(tmp_path, KEY)  # RecursionError inside, not out

    assert _aside(tmp_path, NEW).exists()


def test_a_restore_puts_back_a_record_named_by_a_lone_surrogate(tmp_path: Path) -> None:
    odd = "2026-01-01\ud800"
    record = _record(tmp_path, odd)
    kept = record.read_text()
    record.rename(_aside(tmp_path, odd))  # rename-ok: fresh tmp dir, no open handle
    _live(tmp_path, odd)

    text.restore_rotated_record(tmp_path, KEY)

    assert record.read_text() == kept
