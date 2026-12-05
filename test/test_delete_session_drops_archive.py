"""Deleting a session removes its archive segments too.

Size rotation moves a transcript's head into ``sessions/archive/``, and a rewind
or regenerate archives the rows it drops there. Those segments are the deleted
conversation's own text. If they stayed, a later session that reuses the key
(``dashboard:<name>``, a cron tab, a channel thread) would read the deleted
conversation's rotated head as its own older history.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from kiro_crew.channel_transcript_migration import migrate_channel_transcripts
from kiro_crew.history import ConversationLog
from kiro_crew.history_files import archive_segments_of
from kiro_crew.testing.links import make_dir_link


def _contents(msgs: list[dict]) -> list[str]:
    return [m.get("content", "") for m in msgs]


@pytest.fixture()
def rotated(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.history._SESSION_MAX_BYTES", 400)
    monkeypatch.setattr("kiro_crew.history._SESSION_KEEP_LINES", 3)
    log = ConversationLog(base_dir=tmp_path)
    for i in range(20):
        log.append("t1", "user", f"old message {i:02d} with enough text to exceed the limit")
    adir = tmp_path / "archive"
    assert archive_segments_of(adir, "t1"), "fixture must rotate"
    return log, adir


def _compact_segment(adir: Path, stem: str, text: str) -> Path:
    adir.mkdir(exist_ok=True)
    seg = adir / f"{stem}__20990101-000000.jsonl"
    seg.write_text(
        json.dumps({"_type": "archive", "reason": "compact", "count": 1})
        + "\n"
        + json.dumps({"role": "user", "content": text})
        + "\n",
        encoding="utf-8",
    )
    return seg


def test_delete_removes_every_archive_segment_of_the_session(rotated):
    log, adir = rotated
    _compact_segment(adir, "t1", "dropped by a rewind")

    assert log.delete_session("t1") is True

    assert archive_segments_of(adir, "t1") == []


def test_a_new_session_under_the_same_key_does_not_read_the_deleted_text(rotated):
    log, _adir = rotated
    assert log.delete_session("t1") is True

    log.append("t1", "user", "a brand new conversation")

    assert _contents(log.read_messages_chained_full("t1")) == ["a brand new conversation"]
    assert log.read_rotated_messages("t1") == []


def test_another_sessions_segments_are_left_alone(rotated, tmp_path):
    log, adir = rotated
    other = _compact_segment(adir, "t1__more", "a different chat")
    log.append("t1__more", "user", "still here")

    assert log.delete_session("t1") is True

    assert other.exists()
    assert archive_segments_of(adir, "t1__more") == [other]


def test_a_failed_transcript_unlink_keeps_the_segments(rotated, monkeypatch):
    log, adir = rotated
    before = sorted(p.name for p in archive_segments_of(adir, "t1"))
    transcript = log._path("t1")
    real_unlink = Path.unlink

    def refuse(self, *args, **kwargs):
        if self == transcript:
            raise PermissionError("refused for the test")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", refuse)

    assert log.delete_session("t1") is False

    assert transcript.exists()
    assert sorted(p.name for p in archive_segments_of(adir, "t1")) == before
    assert len(log.read_messages_chained_full("t1")) == 20


def _held_once(monkeypatch, prefix: str) -> list[str]:
    """Each unlink of a name starting with *prefix* first fails as a Windows sharing
    violation, as a scanner that opened the file and lets go a moment later makes it."""
    import kiro_crew.platform_compat_files as files_mod

    monkeypatch.setattr(files_mod, "_RMTREE_BACKOFF_SECONDS", 0)
    held: list[str] = []
    real_unlink = os.unlink

    def unlink(target, *args, **kwargs):
        name = os.path.basename(os.fspath(target))
        if name.startswith(prefix) and name not in held:
            held.append(name)
            exc = PermissionError(13, "held", os.fspath(target))
            exc.winerror = 32  # type: ignore[attr-defined]
            raise exc
        real_unlink(target, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", unlink)
    return held


def test_a_staged_segment_held_for_a_moment_is_still_removed(rotated, monkeypatch):
    log, adir = rotated
    held = _held_once(monkeypatch, ".deleting-")

    assert log.delete_session("t1") is True

    assert held, "the purge must have met the held file"
    assert [p.name for p in adir.iterdir() if p.name.startswith(".deleting-")] == []


def test_staged_images_held_for_a_moment_are_still_removed(tmp_path, monkeypatch):
    from kiro_crew.chat_attachments import purge_staged_attachments

    staged = tmp_path / ".attachments-staged"
    staged.mkdir()
    (staged / "a.png").write_bytes(b"png")
    held = _held_once(monkeypatch, "a.png")

    assert purge_staged_attachments(staged) is True

    assert held == ["a.png"]
    assert not staged.exists()


def test_a_legacy_slack_file_takes_the_canonical_keys_segments_too(tmp_path):
    log = ConversationLog(base_dir=tmp_path)
    log.append("1786300000.000100", "user", "a thread logged before the key migration")
    assert log._path("slack:1786300000.000100").name == "1786300000.000100.jsonl"
    adir = tmp_path / "archive"
    canonical = _compact_segment(adir, "slack_1786300000.000100", "dropped under the new key")
    bare = _compact_segment(adir, "1786300000.000100", "dropped under the bare key")

    assert log.delete_session("slack:1786300000.000100") is True

    assert not canonical.exists()
    assert not bare.exists()


def test_segments_without_a_transcript_are_left_to_the_retention_sweep(tmp_path):
    log = ConversationLog(base_dir=tmp_path)
    seg = _compact_segment(tmp_path / "archive", "gone", "no transcript owns this")

    assert log.delete_session("gone") is False

    assert seg.exists()


def test_a_bare_key_delete_takes_the_canonical_spellings_segments(tmp_path):
    log = ConversationLog(base_dir=tmp_path)
    log.append("1786300000.000200", "user", "a thread logged before the key migration")
    adir = tmp_path / "archive"
    canonical = _compact_segment(adir, "slack_1786300000.000200", "dropped under the new key")

    assert log.delete_session("1786300000.000200") is True

    assert not canonical.exists()


def test_a_coexisting_transcript_keeps_its_own_segments(tmp_path):
    log = ConversationLog(base_dir=tmp_path)
    log.append("slack:1786300000.000300", "user", "the canonical thread")
    log.append("1786300000.000300", "user", "a leftover bare copy")
    adir = tmp_path / "archive"
    bare = _compact_segment(adir, "1786300000.000300", "the bare copy's text")

    assert log.delete_session("slack:1786300000.000300") is True

    assert bare.exists()


def test_keep_archive_leaves_the_segments_for_a_move(rotated):
    log, adir = rotated
    before = sorted(p.name for p in archive_segments_of(adir, "t1"))

    assert log.delete_session("t1", keep_archive=True) is True

    assert sorted(p.name for p in archive_segments_of(adir, "t1")) == before


def test_a_long_stem_can_still_be_deleted(tmp_path):
    log = ConversationLog(base_dir=tmp_path)
    stem = "k" * 220
    log.append(stem, "user", "a chat with a long key")
    seg = _compact_segment(tmp_path / "archive", stem, "its dropped rows")

    assert log.delete_session(stem) is True

    assert not seg.exists()


def _linked_archive(tmp_path: Path) -> tuple[ConversationLog, Path]:
    sessions = tmp_path / "sessions"
    outside = tmp_path / "outside"
    outside.mkdir()
    log = ConversationLog(base_dir=sessions)
    log.append("linked", "user", "a chat whose archive folder is a link")
    adir = sessions / "archive"
    if adir.exists():
        adir.rmdir()
    # A junction on Windows, which needs no privilege, so the check runs there too.
    make_dir_link(adir, outside)
    return log, outside


def test_a_linked_archive_holding_the_chats_segments_fails_the_delete(tmp_path):
    log, outside = _linked_archive(tmp_path)
    foreign = _compact_segment(outside, "linked", "a file outside the session store")

    assert log.delete_session("linked") is False

    assert log._path("linked").exists()
    assert foreign.exists()


def test_a_linked_archive_without_the_chats_segments_still_deletes(tmp_path):
    log, outside = _linked_archive(tmp_path)
    other = _compact_segment(outside, "another", "another chat's text")

    assert log.delete_session("linked") is True

    assert not log._path("linked").exists()
    assert other.exists()


def test_a_channel_chat_delete_takes_its_merged_copys_segments(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.history._SESSION_MAX_BYTES", 400)
    monkeypatch.setattr("kiro_crew.history._SESSION_KEEP_LINES", 3)
    log = ConversationLog(base_dir=tmp_path)
    copy = "dashboard_slack_1700000000.123456"
    for i in range(20):
        log.append(copy, "user", f"typed in the tab {i:02d} with enough text to exceed the limit")
    log.append("slack:1700000000.123456", "user", "the channel thread")
    adir = tmp_path / "archive"
    assert archive_segments_of(adir, copy), "fixture must rotate"
    assert migrate_channel_transcripts(log, dashboard_slots=frozenset()) == 1

    assert log.delete_session("slack:1700000000.123456") is True

    assert archive_segments_of(adir, copy) == []
    assert log.read_rotated_messages("dashboard:slack_1700000000.123456") == []


def test_a_live_dashboard_copy_keeps_its_segments(tmp_path):
    log = ConversationLog(base_dir=tmp_path)
    log.append("slack:1700000000.654321", "user", "the channel thread")
    log.append("dashboard_slack_1700000000.654321", "user", "a copy not merged yet")
    seg = _compact_segment(tmp_path / "archive", "dashboard_slack_1700000000.654321", "its text")

    assert log.delete_session("slack:1700000000.654321") is True

    assert seg.exists()
