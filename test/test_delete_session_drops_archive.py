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
import time
from pathlib import Path

import pytest

from kiro_crew import history_files, history_projection, history_search
from kiro_crew._sqlite_compat import fts5_available
from kiro_crew.channel_transcript_migration import migrate_channel_transcripts
from kiro_crew.history import ConversationLog
from kiro_crew.history_files import archive_segments_of
from kiro_crew.testing.links import make_dir_link
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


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


def test_a_failed_transcript_unlink_keeps_the_segments(rotated, monkeypatch, caplog):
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

    # The refusal is logged, as every other delete_session refusal is: a copy left
    # on disk with no line saying why is what made the Windows flake undebuggable.
    assert "could not stage the archive or remove the transcript for key=t1" in caplog.text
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
    held = _held_once(monkeypatch, "t1__")

    assert log.delete_session("t1") is True

    assert held, "the purge must have met the held file"
    assert [p.name for p in adir.iterdir() if p.name.startswith(".deleting-")] == []


def _staged(adir: Path) -> list[Path]:
    return sorted(p for p in adir.iterdir() if p.name.startswith(".deleting-"))


def _exit(*_args, **_kwargs):
    raise SystemExit("the process exits here")


def _backdate(adir: Path) -> None:
    """Set every staged entry two hours back, past the hour the sweep leaves a delete."""
    past = time.time() - 2 * 3600
    for staged in _staged(adir):
        os.utime(staged, (past, past))


def _sweep(monkeypatch, adir: Path) -> None:
    """One pass of the hourly retention sweep, as an archive rotation starts it."""
    monkeypatch.setattr(history_files, "_last_cleanup", 0.0)
    history_files._cleanup_old_archives(retention_days=30, base=adir.parent)


def test_a_delete_cut_off_after_the_unlink_is_finished_by_the_sweep(rotated, monkeypatch):
    log, adir = rotated
    monkeypatch.setattr(history_projection, "purge_staged_archive", _exit)
    with pytest.raises(SystemExit):
        log.delete_session("t1")
    assert not log._path("t1").exists()
    staged = _staged(adir)
    assert staged, "the exit leaves the segments staged"

    _sweep(monkeypatch, adir)
    assert _staged(adir) == staged, "a live delete may still own a fresh folder"

    _backdate(adir)
    _sweep(monkeypatch, adir)

    assert _staged(adir) == []
    assert archive_segments_of(adir, "t1") == []


def _exit_at_the_unlink_of(monkeypatch, transcript: Path) -> None:
    real_unlink = Path.unlink

    def unlink(self, *args, **kwargs):
        if self == transcript:
            raise SystemExit("the process exits here")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)


def test_a_delete_cut_off_before_the_unlink_gets_its_history_back(rotated, monkeypatch):
    log, adir = rotated
    before = sorted(p.name for p in archive_segments_of(adir, "t1"))
    _exit_at_the_unlink_of(monkeypatch, log._path("t1"))
    with pytest.raises(SystemExit):
        log.delete_session("t1")
    assert archive_segments_of(adir, "t1") == []

    _backdate(adir)
    _sweep(monkeypatch, adir)

    assert _staged(adir) == []
    assert sorted(p.name for p in archive_segments_of(adir, "t1")) == before
    assert len(log.read_messages_chained_full("t1")) == 20


@pytest.mark.skipif(not fts5_available(), reason="SQLite built without FTS5")
def test_search_finds_the_history_a_cut_off_delete_gets_back_after_an_index_pass(
    tmp_path, monkeypatch
):
    monkeypatch.setattr("kiro_crew.history._SESSION_MAX_BYTES", 400)
    monkeypatch.setattr("kiro_crew.history._SESSION_KEEP_LINES", 3)
    monkeypatch.setattr(history_search, "_INDEX_QUIET_WINDOW_SECS", 0.0)
    log = ConversationLog(base_dir=tmp_path)
    log.append("t1", "user", "tamarind is the word only the first message holds")
    for i in range(20):
        log.append("t1", "user", f"old message {i:02d} with enough text to exceed the limit")
    adir = tmp_path / "archive"
    assert all("tamarind" not in m.get("content", "") for m in log.read_messages("t1"))
    with monkeypatch.context() as cut_off:
        _exit_at_the_unlink_of(cut_off, log._path("t1"))
        with pytest.raises(SystemExit):
            log.delete_session("t1")
    # The restarted gateway indexes the kept chat while its segments are staged.
    restarted = ConversationLog(base_dir=tmp_path)
    report = restarted._catalog_projection.backfill_index(budget_secs=FALLBACK_TIMEOUT_SECS)
    assert report["indexed"] == 1
    assert restarted.search_sessions("tamarind", 10) == []

    _backdate(adir)
    _sweep(monkeypatch, adir)

    assert _staged(adir) == []
    assert [row["key"] for row in restarted.search_sessions("tamarind", 10)] == ["t1"]


def test_a_cut_off_legacy_thread_delete_gets_its_other_spellings_segments_back(
    tmp_path, monkeypatch
):
    log = ConversationLog(base_dir=tmp_path)
    log.append("1786300000.000400", "user", "a thread logged before the key migration")
    adir = tmp_path / "archive"
    canonical = _compact_segment(adir, "slack_1786300000.000400", "dropped under the new key")
    _exit_at_the_unlink_of(monkeypatch, log._path("slack:1786300000.000400"))
    with pytest.raises(SystemExit):
        log.delete_session("slack:1786300000.000400")
    assert not canonical.exists()

    _backdate(adir)
    _sweep(monkeypatch, adir)

    assert canonical.exists()
    assert _staged(adir) == []


def test_a_refused_delete_that_kept_a_segment_aside_gets_it_back(rotated, monkeypatch):
    log, adir = rotated
    before = sorted(p.name for p in archive_segments_of(adir, "t1"))
    transcript = log._path("t1")
    real_unlink = Path.unlink
    real_rename = history_files.rename_with_retry

    def refuse(self, *args, **kwargs):
        if self == transcript:
            raise PermissionError("refused for the test")
        return real_unlink(self, *args, **kwargs)

    def held_on_the_way_back(src, dst):
        if Path(src).parent.name.startswith(".deleting-"):
            raise PermissionError("held for the test")
        real_rename(src, dst)

    monkeypatch.setattr(Path, "unlink", refuse)
    monkeypatch.setattr(history_files, "rename_with_retry", held_on_the_way_back)
    assert log.delete_session("t1") is False
    assert archive_segments_of(adir, "t1") == []
    log.append("t1", "user", "the kept chat goes on")

    _backdate(adir)
    _sweep(monkeypatch, adir)

    assert _staged(adir) == []
    assert set(before) <= {p.name for p in archive_segments_of(adir, "t1")}


def test_a_new_chat_under_the_key_never_reads_the_staged_text(rotated, monkeypatch):
    log, adir = rotated
    monkeypatch.setattr(history_projection, "purge_staged_archive", _exit)
    with pytest.raises(SystemExit):
        log.delete_session("t1")
    assert _staged(adir), "the exit leaves the segments staged"
    _backdate(adir)
    log.append("t1", "user", "a brand new conversation")

    _sweep(monkeypatch, adir)

    assert _staged(adir) == []
    assert _contents(log.read_messages_chained_full("t1")) == ["a brand new conversation"]


def test_a_delete_cut_off_and_run_again_never_hands_its_text_to_a_new_chat(rotated, monkeypatch):
    log, adir = rotated
    with monkeypatch.context() as cut_off:
        _exit_at_the_unlink_of(cut_off, log._path("t1"))
        with pytest.raises(SystemExit):
            log.delete_session("t1")
    assert log.delete_session("t1") is True
    assert _staged(adir), "the second delete never sees the first one's folder"
    _backdate(adir)
    log.append("t1", "user", "a brand new conversation")

    _sweep(monkeypatch, adir)

    assert _staged(adir) == []
    assert _contents(log.read_messages_chained_full("t1")) == ["a brand new conversation"]


def test_a_purge_that_cannot_remove_a_segment_is_finished_after_a_new_chat(rotated, monkeypatch):
    log, adir = rotated
    real_unlink = os.unlink
    refusing = [True]

    def unlink(target, *args, **kwargs):
        if refusing[0] and os.path.basename(os.fspath(target)).startswith("t1__"):
            raise PermissionError(13, "refused for the test", os.fspath(target))
        real_unlink(target, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", unlink)
    assert log.delete_session("t1") is True
    assert len(_staged(adir)) == 1
    refusing[0] = False
    _backdate(adir)
    log.append("t1", "user", "a brand new conversation")

    _sweep(monkeypatch, adir)

    assert _staged(adir) == []
    assert _contents(log.read_messages_chained_full("t1")) == ["a brand new conversation"]


def _legacy_chat(tmp_path: Path) -> tuple[ConversationLog, Path, Path]:
    """A transcript written before the metadata line existed, with one archive segment."""
    log = ConversationLog(base_dir=tmp_path)
    transcript = log._path("legacy")
    row = json.dumps({"role": "user", "content": "a chat from before the metadata line"})
    transcript.write_text(row + "\n", encoding="utf-8")
    return log, transcript, _compact_segment(tmp_path / "archive", "legacy", "its older text")


def test_a_cut_off_delete_of_a_chat_with_no_created_at_gets_its_history_back(tmp_path, monkeypatch):
    log, transcript, seg = _legacy_chat(tmp_path)
    adir = seg.parent
    _exit_at_the_unlink_of(monkeypatch, transcript)
    with pytest.raises(SystemExit):
        log.delete_session("legacy")
    assert not seg.exists()

    _backdate(adir)
    _sweep(monkeypatch, adir)

    assert seg.exists()
    assert _staged(adir) == []


def test_a_kept_chat_given_a_created_at_since_keeps_its_staged_history(tmp_path, monkeypatch):
    log, transcript, seg = _legacy_chat(tmp_path)
    adir = seg.parent
    with monkeypatch.context() as cut_off:
        _exit_at_the_unlink_of(cut_off, transcript)
        with pytest.raises(SystemExit):
            log.delete_session("legacy")
    meta = json.dumps({"_type": "metadata", "created_at": "2026-01-01T00:00:00"})
    transcript.write_text(meta + "\n" + transcript.read_text(encoding="utf-8"), encoding="utf-8")
    _backdate(adir)

    _sweep(monkeypatch, adir)

    staged = _staged(adir)
    assert [p.is_dir() for p in staged] == [True]
    assert sorted(p.name for p in staged[0].iterdir()) == [".transcript", seg.name]


def test_a_bare_staged_file_is_removed_once_its_delete_is_old(tmp_path, monkeypatch):
    adir = tmp_path / "archive"
    adir.mkdir()
    bare = adir / ".deleting-4242-0123456789abcdef"
    bare.write_text("a staged segment\n", encoding="utf-8")

    _sweep(monkeypatch, adir)
    assert bare.exists()

    _backdate(adir)
    _sweep(monkeypatch, adir)
    assert not bare.exists()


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
