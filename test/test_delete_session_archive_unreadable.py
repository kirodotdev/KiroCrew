"""A delete that cannot read the archive fails instead of reporting success.

``Path.glob`` yields nothing for a directory it cannot list, and ``Path.exists``
reads an error as "absent" on newer Pythons. Either way a delete that trusted them
would unlink the transcript, report success, and leave the chat's archived text
on disk for a later chat under the same key to read back.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from kiro_crew import history_files
from kiro_crew.history import ConversationLog
from kiro_crew.history_files import archive_segments_of

posix_only = pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs POSIX directory modes enforced for a non-root user",
)


@pytest.fixture()
def rotated(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.history._SESSION_MAX_BYTES", 400)
    monkeypatch.setattr("kiro_crew.history._SESSION_KEEP_LINES", 3)
    log = ConversationLog(base_dir=tmp_path)
    for i in range(20):
        log.append("t1", "user", f"old message {i:02d} with enough text to exceed the limit")
    adir = tmp_path / "archive"
    segments = sorted(p.name for p in archive_segments_of(adir, "t1"))
    assert segments, "fixture must rotate"
    return log, adir, segments


@posix_only
def test_an_archive_folder_that_cannot_be_listed_fails_the_delete(rotated):
    log, adir, segments = rotated
    transcript = log._path("t1")
    adir.chmod(0o300)  # enter, not list
    try:
        assert not log.delete_session("t1")
        assert transcript.exists()
    finally:
        adir.chmod(0o700)
    assert sorted(p.name for p in archive_segments_of(adir, "t1")) == segments
    assert not list(adir.glob(".deleting-*"))


@posix_only
def test_the_deleted_text_is_not_read_back_after_the_folder_is_readable_again(rotated):
    log, adir, _segments = rotated
    adir.chmod(0o300)
    try:
        deleted = log.delete_session("t1")
    finally:
        adir.chmod(0o700)
    assert not deleted
    # The chat is still there, whole: nothing was half-deleted.
    assert log.read_rotated_messages("t1")


def test_a_readable_archive_still_deletes(rotated):
    log, adir, _segments = rotated
    assert log.delete_session("t1") is True
    assert archive_segments_of(adir, "t1") == []
    assert not list(adir.glob(".deleting-*"))


def test_an_absent_archive_folder_is_nothing_to_delete(tmp_path):
    log = ConversationLog(base_dir=tmp_path)
    log.append("t2", "user", "short chat, never rotated")
    assert not (tmp_path / "archive").exists()
    assert log.delete_session("t2") is True


@posix_only
def test_path_present_raises_when_it_cannot_tell(tmp_path):
    folder = tmp_path / "closed"
    folder.mkdir()
    (folder / "inside.jsonl").write_text("x", encoding="utf-8")
    folder.chmod(0o600)  # list, not enter: a child cannot be stat'd
    try:
        with pytest.raises(PermissionError):
            history_files.path_present(folder / "inside.jsonl")
    finally:
        folder.chmod(0o700)


def test_path_present_reads_absence_as_false(tmp_path):
    path_present = history_files.path_present
    assert path_present(tmp_path / "missing.jsonl") is False
    assert path_present(tmp_path / "missing" / "deeper.jsonl") is False
    present = tmp_path / "here.jsonl"
    present.write_text("x", encoding="utf-8")
    assert path_present(present) is True
    assert path_present(Path(present) / "not-a-dir.jsonl") is False


@pytest.mark.parametrize(
    "names",
    [
        [
            "t1__20260101-000000.jsonl",
            "t1__20260101-000000-1.jsonl",
            "t1__.jsonl",
            "t1__x__20260101-000000.jsonl",
            "T1__20260101-000000.jsonl",
            "t1__20260101-000000.JSONL",
            "ſ1__20260101-000000.jsonl",
            "t1-20260101-000000.jsonl",
            "t1__20260101-000000.jsonl.tmp",
            ".deleting-1-abc",
        ]
    ],
)
def test_the_delete_listing_takes_exactly_what_the_reader_glob_takes(tmp_path, names):
    adir = tmp_path / "archive"
    adir.mkdir()
    for name in names:
        try:
            (adir / name).write_text("x", encoding="utf-8")
        except OSError:
            # A case-folding filesystem has the name already under another case.
            continue
    for stem in ("t1", "T1", "s1"):
        listed = sorted(p.name for p in history_files.archive_segments_listed(adir, stem))
        globbed = sorted(p.name for p in archive_segments_of(adir, stem))
        assert listed == globbed, stem


def test_a_failed_stat_of_another_spelling_fails_the_delete(tmp_path, monkeypatch):
    log = ConversationLog(base_dir=tmp_path)
    log.append("1786300000.000400", "user", "a thread logged before the key migration")
    adir = tmp_path / "archive"
    adir.mkdir(exist_ok=True)
    seg = adir / "slack_1786300000.000400__20990101-000000.jsonl"
    seg.write_text('{"role": "user", "content": "dropped"}\n', encoding="utf-8")
    transcript = log._path("slack:1786300000.000400")
    real = history_files.path_present

    def cannot_tell(path):
        if path.name != transcript.name:
            raise PermissionError("stat refused for the test")
        return real(path)

    monkeypatch.setattr("kiro_crew.history_projection.path_present", cannot_tell)

    assert not log.delete_session("slack:1786300000.000400")
    assert transcript.exists()
    assert seg.exists()


def test_the_consolidation_delete_does_not_follow_a_linked_archive(tmp_path):
    from kiro_crew.testing.links import make_dir_link

    sessions = tmp_path / "sessions"
    outside = tmp_path / "outside"
    outside.mkdir()
    log = ConversationLog(base_dir=sessions)
    sessions.mkdir(exist_ok=True)
    adir = sessions / "archive"
    if adir.exists():
        adir.rmdir()
    make_dir_link(adir, outside)
    foreign = outside / "memory-consolidation_store1_run__20260101-000000.jsonl"
    foreign.write_text("x", encoding="utf-8")

    log.delete_memory_consolidation_session("memory-consolidation:store1:run", "store1")

    assert foreign.exists()
