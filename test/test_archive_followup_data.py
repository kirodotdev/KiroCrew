"""What a chat's archive keeps with it, and what its readers do with a damaged part."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

import pytest
from session_storage_helpers import (  # noqa: F401 -- fixtures are requested by name
    _NOW,
    _archive_segment,
    _cli_half,
    _fresh_scan_cache,
    _index,
    _transcript,
    stores_fixture,
)

from kiro_crew import history_archive_text, session_storage
from kiro_crew.dashboard import rotated_edit
from kiro_crew.dashboard.chat_api.agent_switch import _transcript_has_user_message
from kiro_crew.history import ConversationLog
from kiro_crew.history_archive_tail import newest_first

KEY = "dashboard_chat-1"
ROTATE = {"_type": "archive", "reason": "rotate"}


def _row(role: str, content: str) -> str:
    return json.dumps({"role": role, "content": content}) + "\n"


def _live(sessions: Path, *rows: str) -> None:
    sessions.mkdir(parents=True, exist_ok=True)
    head = json.dumps({"_type": "metadata", "rotation_generation": 1}) + "\n"
    (sessions / f"{KEY}.jsonl").write_text(head + "".join(rows))


def _segment(sessions: Path, stamp: str, header: str, *rows: str) -> Path:
    archive = sessions / "archive"
    archive.mkdir(parents=True, exist_ok=True)
    path = archive / f"{KEY}__{stamp}.jsonl"
    path.write_text(header + "\n" + "".join(rows))
    return path


def test_move_to_trash_leaves_the_archive_record_in_place(stores: tuple[Path, Path]) -> None:
    # Moving the record with its chat is deferred to a later change.
    crew_home, kiro_home = stores
    _cli_half(kiro_home, "aaaa1111", log_bytes=32, age_days=40)
    _transcript(crew_home, KEY, size=64, age_days=40)
    _archive_segment(crew_home, KEY, "20260730-211852", size=16, age_days=40)
    record = crew_home / "sessions" / "archive" / ".rotated" / f"{KEY}.json"
    record.parent.mkdir()
    record.write_text("{}")
    os.utime(record, (_NOW - 40 * 86400,) * 2)

    session_storage.move_to_trash(
        ["aaaa1111"], reason="manual", index=_index({"aaaa1111": KEY}), now=_NOW
    )

    assert not (crew_home / "sessions" / f"{KEY}.jsonl").exists()
    assert record.read_text() == "{}"


@pytest.mark.parametrize("damage", ["cut", "unreadable"])
def test_crew_mode_stays_locked_when_archived_rows_may_be_gone(tmp_path: Path, damage: str) -> None:
    _live(tmp_path, _row("assistant", "reply"))
    header = json.dumps({**ROTATE, "count": 2}) if damage == "cut" else "not json"
    _segment(tmp_path, "20260101-000000", header, _row("assistant", "kept"))

    assert _transcript_has_user_message(ConversationLog(base_dir=tmp_path), KEY)


def test_crew_mode_stays_unlocked_with_a_whole_archive_and_no_user_row(tmp_path: Path) -> None:
    _live(tmp_path, _row("assistant", "reply"))
    _segment(tmp_path, "20260101-000000", json.dumps(ROTATE), _row("assistant", "kept"))

    assert not _transcript_has_user_message(ConversationLog(base_dir=tmp_path), KEY)


def _leftover_record(sessions: Path) -> None:
    """A record that counts rows in a segment that is gone, as the trash leaves it."""
    record = sessions / "archive" / ".rotated" / f"{KEY}.json"
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({"live_head": "", "segments": {f"{KEY}__x.jsonl": [0, 0, 1]}}))


def test_crew_mode_stays_locked_when_only_the_archive_remains(tmp_path: Path) -> None:
    _segment(tmp_path, "20260101-000000", json.dumps(ROTATE), _row("assistant", "kept"))

    assert _transcript_has_user_message(ConversationLog(base_dir=tmp_path), KEY)


def test_crew_mode_stays_locked_when_a_rotated_chat_lost_a_segment(tmp_path: Path) -> None:
    _live(tmp_path, _row("assistant", "reply"))
    _leftover_record(tmp_path)

    assert _transcript_has_user_message(ConversationLog(base_dir=tmp_path), KEY)


@pytest.mark.parametrize("live", [False, True])
def test_a_leftover_record_does_not_lock_a_new_chat_on_the_same_key(
    tmp_path: Path, live: bool
) -> None:
    _leftover_record(tmp_path)
    if live:
        # A new chat's own file: never rotated, so no rotation_generation.
        head = json.dumps({"_type": "metadata", "last_consolidated": 0}) + "\n"
        (tmp_path / f"{KEY}.jsonl").write_text(head + _row("assistant", "hello"))

    assert not _transcript_has_user_message(ConversationLog(base_dir=tmp_path), KEY)


def test_crew_mode_stays_unlocked_when_the_record_counts_no_rows(tmp_path: Path) -> None:
    record = tmp_path / "archive" / ".rotated" / f"{KEY}.json"
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({"live_head": "", "segments": {f"{KEY}__x.jsonl": [0, 0, 0]}}))

    assert not _transcript_has_user_message(ConversationLog(base_dir=tmp_path), KEY)


def test_crew_mode_stays_unlocked_for_a_new_chat(tmp_path: Path) -> None:
    assert not _transcript_has_user_message(ConversationLog(base_dir=tmp_path), KEY)


@pytest.mark.skipif(os.name == "nt", reason="Windows reads the segment under the chat's lock")
def test_retention_reads_a_segment_without_the_chat_lock(tmp_path, monkeypatch) -> None:
    _live(tmp_path, _row("user", "now"))
    old = _segment(tmp_path, "20200101-000000", json.dumps(ROTATE), _row("user", "then"))
    os.utime(old, (1_600_000_000, 1_600_000_000))
    judge = history_archive_text._judge_segment
    free: list[bool] = []

    def judged(path: Path, recorded: int):
        took = threading.Event()

        def take() -> None:
            with ConversationLog(base_dir=tmp_path)._locked(KEY):
                took.set()

        other = threading.Thread(target=take, daemon=True)
        other.start()
        free.append(took.wait(5))
        return judge(path, recorded)

    monkeypatch.setattr(history_archive_text, "_judge_segment", judged)
    cutoff = 1_600_001_000.0
    removed = history_archive_text.remove_expired_segments(tmp_path, {KEY: [old]}, cutoff)

    assert (free, removed, old.exists()) == ([True], 1, False)


@pytest.mark.parametrize(
    "first_line",
    ["{}", '{"_type":"metadata"}', '{"role":"user","content":"x"}', "", '{"_type":"archive"}'],
)
def test_an_edit_is_refused_over_a_segment_with_no_header(tmp_path, first_line: str) -> None:
    path = _segment(tmp_path, "20260101-000000", first_line, _row("user", "old"))

    with pytest.raises(ValueError):
        rotated_edit._holds_any(path, frozenset({"m1"}), segment=True)


def test_an_edit_goes_past_an_emptied_segment(tmp_path) -> None:
    path = tmp_path / "empty.jsonl"
    path.write_bytes(b"")

    assert rotated_edit._holds_any(path, frozenset({"m1"}), segment=True) is False


def test_a_bad_old_segment_does_not_hide_the_newer_rows(tmp_path: Path) -> None:
    _live(tmp_path, _row("user", "live"))
    _segment(tmp_path, "20260101-000000", json.dumps(ROTATE), '{"role":"user","con')
    _segment(tmp_path, "20260102-000000", json.dumps(ROTATE), _row("user", "newer"))

    rows, whole = newest_first(
        ConversationLog(base_dir=tmp_path), KEY, lambda found: [r["content"] for r in found]
    )

    assert (rows, whole) == (["live", "newer"], False)


def test_a_full_read_that_fails_before_any_cache_still_gives_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _live(tmp_path, _row("user", "live"))
    _segment(tmp_path, "20260101-000000", json.dumps(ROTATE), _row("user", "old"))
    log = ConversationLog(base_dir=tmp_path)

    def gone(key: str) -> None:
        raise OSError("segment gone")

    monkeypatch.setattr(log._read_projection, "live_and_rotated", gone)

    rows, whole = newest_first(log, KEY, lambda found: [r["content"] for r in found])

    assert (rows, whole) == (["live", "old"], False)
