"""The restore journal: a rerun after success changes nothing (T7), a rerun after a crash
continues (T8/T9), and a file is never left half written (T9).

F16 fix: All tests now use try/finally or fixtures to ensure journal locks are released.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
from pathlib import Path

import pytest

from kiro_crew import platform_compat, restore_journal
from kiro_crew.pinned_fs import PinnedPathRefusal
from kiro_crew.restore_journal import (
    RestoreInProgress,
    RestoreJournal,
    apply_file,
    preflight_manifest,
)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


RUN = "run_000001"
MANIFEST = "m" * 64


@pytest.fixture
def journal_factory(tmp_path: Path):
    """Factory fixture that tracks journals and ensures they are cancelled on cleanup (F16 fix)."""
    journals: list[RestoreJournal] = []

    def make_journal(home: Path | None = None) -> RestoreJournal:
        j = RestoreJournal(home or tmp_path)
        journals.append(j)
        return j

    yield make_journal

    # F16 fix: Cancel all journals to release locks
    for j in journals:
        j.cancel()


def test_a_fresh_journal_has_applied_nothing(tmp_path: Path, journal_factory) -> None:
    journal = journal_factory(tmp_path)
    journal.begin(RUN, MANIFEST, names=[])
    assert not journal.is_applied("memory.db", _sha(b"x"))
    assert not journal.is_complete(RUN)


def test_the_journal_lives_at_a_fixed_path_and_is_owner_only(
    tmp_path: Path, journal_factory
) -> None:
    journal = journal_factory(tmp_path)
    journal.begin(RUN, MANIFEST, names=[])
    journal.mark_applied("config.json", _sha(b"c"))
    path = tmp_path / "restore-journal.json"
    assert json.loads(path.read_text())["runId"] == RUN
    if os.name == "posix":
        assert path.stat().st_mode & 0o077 == 0


def test_a_new_object_reads_what_an_earlier_one_wrote(tmp_path: Path, journal_factory) -> None:
    first = journal_factory(tmp_path)
    first.begin(RUN, MANIFEST, names=[])
    first.mark_applied("config.json", _sha(b"c"))
    first.cancel()
    second = journal_factory(tmp_path)
    second.begin(RUN, MANIFEST, names=[])
    assert second.is_applied("config.json", _sha(b"c"))


def test_a_rewritten_file_matches_either_hash(tmp_path: Path, journal_factory) -> None:
    journal = journal_factory(tmp_path)
    journal.begin(RUN, MANIFEST, names=[])
    journal.mark_applied("crons.json", _sha(b"staged"), post_rewrite_sha256=_sha(b"rewritten"))
    assert journal.is_applied("crons.json", _sha(b"staged"))
    assert journal.is_applied("crons.json", _sha(b"rewritten"))
    assert not journal.is_applied("crons.json", _sha(b"other"))


def test_complete_is_per_run_and_survives_a_new_object(tmp_path: Path, journal_factory) -> None:
    journal = journal_factory(tmp_path)
    journal.begin(RUN, MANIFEST, names=[])
    # F13 fix: mark_complete requires all preflighted files to be applied
    # Since we passed no names, we can mark complete immediately
    journal.mark_complete()
    # is_complete is a read-only check, doesn't acquire lock
    assert RestoreJournal(tmp_path).is_complete(RUN)
    assert not RestoreJournal(tmp_path).is_complete("run_000002")


def test_a_different_run_starts_a_clean_journal(tmp_path: Path, journal_factory) -> None:
    journal = journal_factory(tmp_path)
    journal.begin(RUN, MANIFEST, names=[])
    journal.mark_applied("config.json", _sha(b"c"))
    journal.mark_complete()
    journal.begin("run_000002", "n" * 64, names=[])
    assert not journal.is_applied("config.json", _sha(b"c"))
    assert not journal.is_complete("run_000002")


def test_the_same_run_with_a_different_manifest_is_not_trusted(
    tmp_path: Path, journal_factory
) -> None:
    journal = journal_factory(tmp_path)
    journal.begin(RUN, MANIFEST, names=[])
    journal.mark_applied("config.json", _sha(b"c"))
    journal.mark_complete()
    journal.begin(RUN, "z" * 64, names=[])
    assert not journal.is_complete(RUN)
    assert not journal.is_applied("config.json", _sha(b"c"))


def test_an_unreadable_journal_starts_clean_rather_than_skipping_files(
    tmp_path: Path, journal_factory
) -> None:
    (tmp_path / "restore-journal.json").write_text("{not json")
    journal = journal_factory(tmp_path)
    journal.begin(RUN, MANIFEST, names=[])
    assert not journal.is_applied("config.json", _sha(b"c"))


class TestApplyFile:
    def test_a_file_is_written_and_journaled(self, tmp_path: Path, journal_factory) -> None:
        journal = journal_factory(tmp_path)
        journal.begin(RUN, MANIFEST, names=["sessions/a.jsonl"])
        assert apply_file(journal, tmp_path, "sessions/a.jsonl", b"rows\n") is True
        assert (tmp_path / "sessions" / "a.jsonl").read_bytes() == b"rows\n"
        assert journal.is_applied("sessions/a.jsonl", _sha(b"rows\n"))

    def test_a_second_apply_of_the_same_file_changes_nothing(
        self, tmp_path: Path, journal_factory
    ) -> None:
        journal = journal_factory(tmp_path)
        journal.begin(RUN, MANIFEST, names=["config.json"])
        apply_file(journal, tmp_path, "config.json", b"{}")
        (tmp_path / "config.json").write_bytes(b'{"edited": true}')
        assert apply_file(journal, tmp_path, "config.json", b"{}") is False
        assert (tmp_path / "config.json").read_bytes() == b'{"edited": true}'

    def test_a_rewrite_is_journaled_under_both_hashes(
        self, tmp_path: Path, journal_factory
    ) -> None:
        journal = journal_factory(tmp_path)
        journal.begin(RUN, MANIFEST, names=["crons.json"])
        apply_file(journal, tmp_path, "crons.json", b"/old/home", rewrite=lambda b: b"/new/home")
        assert (tmp_path / "crons.json").read_bytes() == b"/new/home"
        assert journal.is_applied("crons.json", _sha(b"/old/home"))
        assert journal.is_applied("crons.json", _sha(b"/new/home"))

    @pytest.mark.parametrize("rel", ["../escape", "/abs/path", "a/../../escape", ""])
    def test_a_path_outside_the_home_is_refused(
        self, tmp_path: Path, rel: str, journal_factory
    ) -> None:
        journal = journal_factory(tmp_path)
        # F4 fix: paths outside home are refused at begin() by preflight_manifest,
        # or at apply_file() if rel is empty string (begin accepts it but apply rejects).
        if rel in ("../escape", "/abs/path", "a/../../escape"):
            with pytest.raises(ValueError):
                journal.begin(RUN, MANIFEST, names=[rel])
        else:
            # Empty string is accepted by begin but rejected by apply_file
            journal.begin(RUN, MANIFEST, names=[rel] if rel else [])
            with pytest.raises(ValueError):
                apply_file(journal, tmp_path, rel, b"x")
        assert not (tmp_path.parent / "escape").exists()

    def test_a_kill_after_the_temp_file_is_written_leaves_the_old_bytes(
        self, tmp_path: Path, journal_factory
    ) -> None:
        """T9: red when the apply writes the target in place instead of temp + rename."""
        target = tmp_path / "memory.db"
        target.write_bytes(b"OLD BYTES")
        journal = journal_factory(tmp_path)
        journal.begin(RUN, MANIFEST, names=["memory.db"])

        class Killed(BaseException):
            pass

        def die(_fd: int) -> None:
            assert target.read_bytes() == b"OLD BYTES"
            raise Killed

        with pytest.raises(Killed):
            apply_file(journal, tmp_path, "memory.db", b"NEW BYTES" * 1000, on_staged=die)
        assert target.read_bytes() == b"OLD BYTES"
        assert not journal.is_applied("memory.db", _sha(b"NEW BYTES" * 1000))
        # The rerun completes.
        assert apply_file(journal, tmp_path, "memory.db", b"NEW BYTES" * 1000) is True
        assert target.read_bytes() == b"NEW BYTES" * 1000

    def test_a_kill_before_any_write_leaves_no_target(
        self, tmp_path: Path, journal_factory
    ) -> None:
        journal = journal_factory(tmp_path)
        journal.begin(RUN, MANIFEST, names=["new.json"])

        def die(_fd: int) -> None:
            raise KeyboardInterrupt

        with pytest.raises(KeyboardInterrupt):
            apply_file(journal, tmp_path, "new.json", b"{}", on_staged=die)
        assert not (tmp_path / "new.json").exists()


posix_only = pytest.mark.skipif(os.name != "posix", reason="POSIX modes and links")


class TestContainment:
    @posix_only
    def test_a_linked_directory_in_the_path_is_refused(
        self, tmp_path: Path, journal_factory
    ) -> None:
        home, outside = tmp_path / "home", tmp_path / "outside"
        home.mkdir()
        outside.mkdir()
        (home / "sessions").symlink_to(outside, target_is_directory=True)
        journal = journal_factory(home)
        journal.begin(RUN, MANIFEST, names=["sessions/a.jsonl"])
        with pytest.raises(PinnedPathRefusal):
            apply_file(journal, home, "sessions/a.jsonl", b"x")
        assert list(outside.iterdir()) == []
        assert not journal.is_applied("sessions/a.jsonl", _sha(b"x"))

    @posix_only
    def test_a_linked_leaf_is_replaced_not_followed(self, tmp_path: Path, journal_factory) -> None:
        victim = tmp_path / "victim"
        victim.write_bytes(b"keep")
        (tmp_path / "config.json").symlink_to(victim)
        journal = journal_factory(tmp_path)
        journal.begin(RUN, MANIFEST, names=["config.json"])
        apply_file(journal, tmp_path, "config.json", b"new")
        assert victim.read_bytes() == b"keep"
        assert (tmp_path / "config.json").read_bytes() == b"new"

    @pytest.mark.parametrize("rel", ["C:evil.txt", "C:/evil.txt", "//host/share/x"])
    def test_a_drive_qualified_name_is_refused_on_windows(
        self, tmp_path: Path, rel: str, journal_factory
    ) -> None:
        """F12 fix: Only refuse drive-qualified paths on Windows."""
        journal = journal_factory(tmp_path)
        # F4 fix: paths with drive letters are refused at begin() by preflight_manifest on Windows.
        # On POSIX, C: prefixed paths are valid filenames, but // paths look absolute.
        if platform_compat.IS_WINDOWS or rel.startswith("//"):
            # On Windows all three are invalid; on POSIX //host/share/x is absolute
            with pytest.raises(ValueError):
                journal.begin(RUN, MANIFEST, names=[rel])
        else:
            # On POSIX, C:evil.txt and C:/evil.txt are valid relative paths
            journal.begin(RUN, MANIFEST, names=[rel])
            apply_file(journal, tmp_path, rel, b"x")

    @posix_only
    def test_backslash_filename_allowed_on_posix(self, tmp_path: Path, journal_factory) -> None:
        """F12 fix: Backslash in filename is allowed on POSIX."""
        journal = journal_factory(tmp_path)
        journal.begin(RUN, MANIFEST, names=["a\\b"])
        # On POSIX, backslash is a valid character in filenames
        apply_file(journal, tmp_path, "a\\b", b"content")
        assert (tmp_path / "a\\b").read_bytes() == b"content"

    @posix_only
    def test_every_missing_directory_is_owner_only(self, tmp_path: Path, journal_factory) -> None:
        old = os.umask(0)
        try:
            journal = journal_factory(tmp_path)
            journal.begin(RUN, MANIFEST, names=["a/b/c/file.txt"])
            apply_file(journal, tmp_path, "a/b/c/file.txt", b"x")
        finally:
            os.umask(old)
        for rel in ("a", "a/b", "a/b/c"):
            assert (tmp_path / rel).stat().st_mode & 0o777 == 0o700

    @posix_only
    def test_a_skill_script_keeps_its_owner_execute_bit(
        self, tmp_path: Path, journal_factory
    ) -> None:
        journal = journal_factory(tmp_path)
        journal.begin(RUN, MANIFEST, names=["skills/s/run.sh", "skills/s/SKILL.md"])
        apply_file(journal, tmp_path, "skills/s/run.sh", b"#!/bin/sh\n", executable=True)
        apply_file(journal, tmp_path, "skills/s/SKILL.md", b"doc")
        assert (tmp_path / "skills/s/run.sh").stat().st_mode & 0o777 == 0o700
        assert (tmp_path / "skills/s/SKILL.md").stat().st_mode & 0o777 == 0o600


class TestWindowsPreflight:
    def test_a_name_windows_cannot_write_refuses_the_whole_manifest(self) -> None:
        for bad in ("notes:v2.md", "dir/aux.md", "trailing.", "q?.md"):
            with pytest.raises(ValueError, match="Windows cannot write"):
                preflight_manifest(["ok.md", bad], windows=True)

    def test_two_paths_differing_only_in_case_are_refused(self) -> None:
        with pytest.raises(ValueError, match="Windows cannot write"):
            preflight_manifest(["Report.md", "report.md"], windows=True)

    def test_the_same_names_pass_elsewhere(self) -> None:
        preflight_manifest(["notes:v2.md", "Report.md", "report.md", "aux.md"], windows=False)

    def test_begin_checks_the_names_before_it_writes_anything(
        self, tmp_path: Path, journal_factory
    ) -> None:
        journal = journal_factory(tmp_path)
        with pytest.raises(ValueError):
            journal.begin(RUN, MANIFEST, names=["../escape"])
        assert not (tmp_path / "restore-journal.json").exists()


class TestDurabilityAndRetry:
    def test_a_failed_journal_write_leaves_the_entry_unrecorded_so_a_retry_runs(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, journal_factory
    ) -> None:
        """F5 fix: Inject failure into the entries writer, not the header writer."""
        journal = journal_factory(tmp_path)
        journal.begin(RUN, MANIFEST, names=["a.txt"])
        entries_path = tmp_path / "restore-journal-entries.jsonl"
        calls = {"n": 0}
        real_open = os.open

        def flaky_open(path: str, *args: object, **kwargs: object) -> int:
            if str(path) == str(entries_path):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise OSError(errno.ENOSPC, "full")
            return real_open(path, *args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(os, "open", flaky_open)
        with pytest.raises(OSError):
            apply_file(journal, tmp_path, "a.txt", b"x")
        assert not journal.is_applied("a.txt", _sha(b"x"))
        assert apply_file(journal, tmp_path, "a.txt", b"x") is True
        assert journal.is_applied("a.txt", _sha(b"x"))

    def test_a_failed_begin_write_does_not_pose_as_a_started_run(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, journal_factory
    ) -> None:
        def boom(*_a: object, **_k: object) -> None:
            raise OSError(errno.ENOSPC, "full")

        journal = journal_factory(tmp_path)
        with monkeypatch.context() as mp:
            mp.setattr(restore_journal, "atomic_write", boom)
            with pytest.raises(OSError):
                journal.begin(RUN, MANIFEST, names=[])
        journal.begin(RUN, MANIFEST, names=[])  # lock was released; a retry starts the run
        assert json.loads((tmp_path / "restore-journal.json").read_text())["runId"] == RUN

    def test_no_entry_is_written_when_the_new_name_cannot_be_synced(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, journal_factory
    ) -> None:
        if not platform_compat.IS_POSIX:
            pytest.skip("pinned walk only available on POSIX")
        journal = journal_factory(tmp_path)
        journal.begin(RUN, MANIFEST, names=["d/a.txt"])

        def eio(*_a: object, **_k: object) -> None:
            raise OSError(errno.EIO, "io")

        monkeypatch.setattr(restore_journal, "fsync_open_dir", eio)
        with pytest.raises(OSError):
            apply_file(journal, tmp_path, "d/a.txt", b"x")
        assert not journal.is_applied("d/a.txt", _sha(b"x"))
        assert "d/a.txt" not in json.loads((tmp_path / "restore-journal.json").read_text())["files"]

    def test_a_journal_that_cannot_be_read_is_not_replaced(
        self, tmp_path: Path, journal_factory
    ) -> None:
        (tmp_path / "restore-journal.json").mkdir()  # reading it raises IsADirectoryError
        journal = journal_factory(tmp_path)
        with pytest.raises(OSError):
            journal.begin(RUN, MANIFEST, names=[])
        assert (tmp_path / "restore-journal.json").is_dir()
        second = journal_factory(tmp_path)  # lock released: no RestoreInProgress on the next try
        with pytest.raises(OSError):
            second.begin(RUN, MANIFEST, names=[])


class TestOneRestorePerHome:
    def test_a_second_restore_is_refused_until_the_first_completes(
        self, tmp_path: Path, journal_factory
    ) -> None:
        first = journal_factory(tmp_path)
        first.begin(RUN, MANIFEST, names=[])
        first.mark_applied("config.json", _sha(b"c"))
        second = journal_factory(tmp_path)
        with pytest.raises(RestoreInProgress):
            second.begin("run_000002", "n" * 64, names=[])
        # The refused begin erased nothing.
        assert json.loads((tmp_path / "restore-journal.json").read_text())["runId"] == RUN
        first.mark_complete()
        second.begin("run_000002", "n" * 64, names=[])

    def test_cancel_releases_the_lock(self, tmp_path: Path, journal_factory) -> None:
        first = journal_factory(tmp_path)
        first.begin(RUN, MANIFEST, names=[])
        first.cancel()
        second = journal_factory(tmp_path)
        second.begin(RUN, MANIFEST, names=[])
