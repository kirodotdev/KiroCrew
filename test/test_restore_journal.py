"""The restore journal: a rerun after success changes nothing (T7), a rerun after a crash
continues (T8/T9), and a file is never left half written (T9)."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from kiro_crew.restore_journal import RestoreJournal, apply_file


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


RUN = "run_000001"
MANIFEST = "m" * 64


def test_a_fresh_journal_has_applied_nothing(tmp_path: Path) -> None:
    journal = RestoreJournal(tmp_path)
    journal.begin(RUN, MANIFEST)
    assert not journal.is_applied("memory.db", _sha(b"x"))
    assert not journal.is_complete(RUN)


def test_the_journal_lives_at_a_fixed_path_and_is_owner_only(tmp_path: Path) -> None:
    journal = RestoreJournal(tmp_path)
    journal.begin(RUN, MANIFEST)
    journal.mark_applied("config.json", _sha(b"c"))
    path = tmp_path / "restore-journal.json"
    assert json.loads(path.read_text())["runId"] == RUN
    if os.name == "posix":
        assert path.stat().st_mode & 0o077 == 0


def test_a_new_object_reads_what_an_earlier_one_wrote(tmp_path: Path) -> None:
    first = RestoreJournal(tmp_path)
    first.begin(RUN, MANIFEST)
    first.mark_applied("config.json", _sha(b"c"))
    second = RestoreJournal(tmp_path)
    second.begin(RUN, MANIFEST)
    assert second.is_applied("config.json", _sha(b"c"))


def test_a_rewritten_file_matches_either_hash(tmp_path: Path) -> None:
    journal = RestoreJournal(tmp_path)
    journal.begin(RUN, MANIFEST)
    journal.mark_applied("crons.json", _sha(b"staged"), post_rewrite_sha256=_sha(b"rewritten"))
    assert journal.is_applied("crons.json", _sha(b"staged"))
    assert journal.is_applied("crons.json", _sha(b"rewritten"))
    assert not journal.is_applied("crons.json", _sha(b"other"))


def test_complete_is_per_run_and_survives_a_new_object(tmp_path: Path) -> None:
    journal = RestoreJournal(tmp_path)
    journal.begin(RUN, MANIFEST)
    journal.mark_complete()
    assert RestoreJournal(tmp_path).is_complete(RUN)
    assert not RestoreJournal(tmp_path).is_complete("run_000002")


def test_a_different_run_starts_a_clean_journal(tmp_path: Path) -> None:
    journal = RestoreJournal(tmp_path)
    journal.begin(RUN, MANIFEST)
    journal.mark_applied("config.json", _sha(b"c"))
    journal.mark_complete()
    journal.begin("run_000002", "n" * 64)
    assert not journal.is_applied("config.json", _sha(b"c"))
    assert not journal.is_complete("run_000002")


def test_the_same_run_with_a_different_manifest_is_not_trusted(tmp_path: Path) -> None:
    journal = RestoreJournal(tmp_path)
    journal.begin(RUN, MANIFEST)
    journal.mark_applied("config.json", _sha(b"c"))
    journal.mark_complete()
    journal.begin(RUN, "z" * 64)
    assert not journal.is_complete(RUN)
    assert not journal.is_applied("config.json", _sha(b"c"))


def test_an_unreadable_journal_starts_clean_rather_than_skipping_files(tmp_path: Path) -> None:
    (tmp_path / "restore-journal.json").write_text("{not json")
    journal = RestoreJournal(tmp_path)
    journal.begin(RUN, MANIFEST)
    assert not journal.is_applied("config.json", _sha(b"c"))


class TestApplyFile:
    def test_a_file_is_written_and_journaled(self, tmp_path: Path) -> None:
        journal = RestoreJournal(tmp_path)
        journal.begin(RUN, MANIFEST)
        assert apply_file(journal, tmp_path, "sessions/a.jsonl", b"rows\n") is True
        assert (tmp_path / "sessions" / "a.jsonl").read_bytes() == b"rows\n"
        assert journal.is_applied("sessions/a.jsonl", _sha(b"rows\n"))

    def test_a_second_apply_of_the_same_file_changes_nothing(self, tmp_path: Path) -> None:
        journal = RestoreJournal(tmp_path)
        journal.begin(RUN, MANIFEST)
        apply_file(journal, tmp_path, "config.json", b"{}")
        (tmp_path / "config.json").write_bytes(b'{"edited": true}')
        assert apply_file(journal, tmp_path, "config.json", b"{}") is False
        assert (tmp_path / "config.json").read_bytes() == b'{"edited": true}'

    def test_a_rewrite_is_journaled_under_both_hashes(self, tmp_path: Path) -> None:
        journal = RestoreJournal(tmp_path)
        journal.begin(RUN, MANIFEST)
        apply_file(journal, tmp_path, "crons.json", b"/old/home", rewrite=lambda b: b"/new/home")
        assert (tmp_path / "crons.json").read_bytes() == b"/new/home"
        assert journal.is_applied("crons.json", _sha(b"/old/home"))
        assert journal.is_applied("crons.json", _sha(b"/new/home"))

    @pytest.mark.parametrize("rel", ["../escape", "/abs/path", "a/../../escape", ""])
    def test_a_path_outside_the_home_is_refused(self, tmp_path: Path, rel: str) -> None:
        journal = RestoreJournal(tmp_path)
        journal.begin(RUN, MANIFEST)
        with pytest.raises(ValueError):
            apply_file(journal, tmp_path, rel, b"x")
        assert not (tmp_path.parent / "escape").exists()

    def test_a_kill_after_the_temp_file_is_written_leaves_the_old_bytes(
        self, tmp_path: Path
    ) -> None:
        """T9: red when the apply writes the target in place instead of temp + rename."""
        target = tmp_path / "memory.db"
        target.write_bytes(b"OLD BYTES")
        journal = RestoreJournal(tmp_path)
        journal.begin(RUN, MANIFEST)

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

    def test_a_kill_before_any_write_leaves_no_target(self, tmp_path: Path) -> None:
        journal = RestoreJournal(tmp_path)
        journal.begin(RUN, MANIFEST)

        def die(_fd: int) -> None:
            raise KeyboardInterrupt

        with pytest.raises(KeyboardInterrupt):
            apply_file(journal, tmp_path, "new.json", b"{}", on_staged=die)
        assert not (tmp_path / "new.json").exists()
