"""A failed restore reports the state it left behind, and holds no handle open.

Two defects with one shape: the operator is told less than they need. A traceback out of
the mutation phase does not say whether the home is on the old generation or a half-applied
new one, and a leaked database handle makes the next restore fail on Windows for a reason
that has nothing to do with the bundle.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import tarfile
from pathlib import Path

import pytest
from test_snapshot import snapshot_family_source, unpinnable_argv

from kiro_crew import snapshot as snap
from kiro_crew.cron_service.store import _CRONS_FILE


def _real_db(path: Path) -> bytes:
    conn = snap.sqlite3.connect(str(path))
    conn.execute("CREATE TABLE t (a INTEGER)")
    conn.commit()
    conn.close()
    return path.read_bytes()


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setattr(snap, "_mc_dir", lambda: h)
    monkeypatch.setattr(snap, "_is_gateway_running", lambda: False)
    return h


def _bundle(tmp_path: Path) -> Path:
    payload = tmp_path / "kirocrew-snapshot-20260101T000000Z"
    payload.mkdir(parents=True)
    (payload / "memory.db").write_bytes(_real_db(tmp_path / "in.db"))
    (payload / "MANIFEST.json").write_text(
        '{"version": 3, "components": {"memory": "unresolved"}}', encoding="utf-8"
    )
    bundle = tmp_path / "b.tar.gz"
    with tarfile.open(bundle, "w:gz") as tf:
        tf.add(str(payload), arcname=payload.name)
    return bundle


class TestAMidMutationIoFailureIsReportedNotRaised:
    def test_an_os_error_becomes_a_refusal_that_names_the_state(
        self, home, tmp_path, monkeypatch, capsys
    ):
        (home / "memory.db").write_bytes(_real_db(tmp_path / "live.db"))
        bundle = _bundle(tmp_path)

        def boom(*_a, **_k):
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(snap, "_do_replace_mutations", boom)

        rc = snap.restore_main(
            [str(bundle), "--mode", "replace", "--force", "--components", "memory"]
        )
        out = capsys.readouterr().out
        assert rc == 1, out
        assert "failed partway through" in out, out
        assert "previous state was put back" in out.lower(), out
        assert "Traceback" not in out

    def test_an_untouched_target_survives_a_failure_in_an_earlier_one(
        self, home, tmp_path, monkeypatch, capsys
    ):
        """Recovery must not delete what the phase never reached.

        A file is moved aside only at its own mutation, so a later target has no saved copy
        AND still holds the original. The copy of `memory.db`, the first core file mutated,
        fails, so `crons` is never reached.
        """
        original = _real_db(tmp_path / "live.db")
        (home / "memory.db").write_bytes(original)
        (home / _CRONS_FILE).parent.mkdir(parents=True, exist_ok=True)
        (home / _CRONS_FILE).write_text('{"jobs": [{"id": "mine"}]}', encoding="utf-8")

        payload = tmp_path / "kirocrew-snapshot-20260101T000000Z"
        payload.mkdir(parents=True)
        (payload / "memory.db").write_bytes(_real_db(tmp_path / "in.db"))
        (payload / _CRONS_FILE).parent.mkdir(parents=True, exist_ok=True)
        (payload / _CRONS_FILE).write_text('{"jobs": []}', encoding="utf-8")
        (payload / "MANIFEST.json").write_text(
            '{"version": 3, "components": {"memory": "unresolved",' ' "crons": "unresolved"}}',
            encoding="utf-8",
        )
        bundle = tmp_path / "two.tar.gz"
        with tarfile.open(bundle, "w:gz") as tf:
            tf.add(str(payload), arcname=payload.name)

        # copy_file_pinned is the copy step on both the pinned and by-name paths. Scoped to
        # copies out of the bundle: recovery uses the same primitive, and a source under
        # `pre-restore-` is the put-back leg, which must pass through.
        real_copy = snap.pinned_fs.copy_file_pinned

        def fail_on_memory_db(src, *a, **k):
            if "pre-restore-" not in str(src) and (
                "memory.db" in str(src) or k.get("name") == "memory.db"
            ):
                raise OSError(30, "Read-only file system")
            return real_copy(src, *a, **k)

        monkeypatch.setattr(snap.pinned_fs, "copy_file_pinned", fail_on_memory_db)

        rc = snap.restore_main(
            [str(bundle), "--mode", "replace", "--force", "--components", "memory,crons"]
        )
        out = capsys.readouterr().out
        assert rc == 1, out
        assert (home / _CRONS_FILE).is_file(), "recovery deleted a file the restore never touched"
        assert "mine" in (home / _CRONS_FILE).read_text(
            encoding="utf-8"
        ), "the operator's own crons were replaced or lost"
        assert (home / "memory.db").read_bytes() == original

    @pytest.mark.parametrize("pinned", [True, False], ids=["pinned", "by_name"])
    def test_a_core_file_whose_move_aside_fails_is_left_in_place(
        self, home, tmp_path, monkeypatch, capsys, pinned
    ):
        """A move that raised saved nothing, so recovery must not delete the live file.

        A program holding the file (a scanner, a sync client) makes the move raise; the
        live file is then the only copy of the operator's crons.
        """
        if pinned and unpinnable_argv():
            pytest.skip("no pinned staging on this platform")
        live = b'{"jobs": [{"id": "LIVE"}]}'
        (home / _CRONS_FILE).parent.mkdir(parents=True, exist_ok=True)
        (home / _CRONS_FILE).write_bytes(live)
        payload = tmp_path / "kirocrew-snapshot-20260101T000000Z"
        payload.mkdir(parents=True)
        (payload / _CRONS_FILE).parent.mkdir(parents=True, exist_ok=True)
        (payload / _CRONS_FILE).write_text('{"jobs": [{"id": "ARCHIVE"}]}', encoding="utf-8")
        (payload / "MANIFEST.json").write_text(
            '{"version": 3, "components": {"crons": "unresolved"}}', encoding="utf-8"
        )
        bundle = tmp_path / "held.tar.gz"
        with tarfile.open(bundle, "w:gz") as tf:
            tf.add(str(payload), arcname=payload.name)

        if pinned:
            real_rename = os.rename

            def rename(src, dst, *a, **k):
                if src == "crons.json" and k.get("dst_dir_fd") is not None:
                    raise PermissionError(13, "The process cannot access the file")
                return real_rename(src, dst, *a, **k)

            monkeypatch.setattr(os, "rename", rename)
        else:
            monkeypatch.setattr(snap, "_staging_is_pinned", lambda **_k: False)
            real_move = shutil.move

            def move(src, dst, *a, **k):
                if Path(src) == home / _CRONS_FILE:
                    raise PermissionError(13, "The process cannot access the file")
                return real_move(src, dst, *a, **k)

            monkeypatch.setattr(shutil, "move", move)

        rc = snap.restore_main(
            [str(bundle), "--mode", "replace", "--force", "--components", "crons"]
            + unpinnable_argv()
        )
        out = capsys.readouterr().out
        assert rc == 1, out
        assert (home / _CRONS_FILE).is_file(), "recovery deleted a live file it never saved"
        assert (home / _CRONS_FILE).read_bytes() == live, out

    def test_a_derived_index_whose_move_aside_fails_is_left_in_place(
        self, home, tmp_path, monkeypatch, capsys
    ):
        """The same rule for the live index a bundle lacks, which is moved aside too."""
        (home / "memory.db").write_bytes(_real_db(tmp_path / "live.db"))
        index = _real_db(tmp_path / "index.db")
        (home / "memory_index.db").write_bytes(index)
        real_move = shutil.move

        def move(src, dst, *a, **k):
            if Path(src) == home / "memory_index.db":
                raise PermissionError(13, "The process cannot access the file")
            return real_move(src, dst, *a, **k)

        monkeypatch.setattr(shutil, "move", move)

        rc = snap.restore_main(
            [str(_bundle(tmp_path)), "--mode", "replace", "--force", "--components", "memory"]
            + unpinnable_argv()
        )
        out = capsys.readouterr().out
        assert rc == 1, out
        assert (home / "memory_index.db").is_file(), "recovery deleted an index it never saved"
        assert (home / "memory_index.db").read_bytes() == index, out


class TestTheIntegrityCheckLeavesNoOpenHandle:
    def test_the_restored_database_can_be_replaced_afterwards(self, home, tmp_path, capsys):
        """A held handle is invisible on POSIX and fatal on Windows -- assert the close.

        Replacing the file is the portable way to observe it: Windows raises
        PermissionError while a handle is open, and on POSIX the assertion below still
        pins that the connection was closed.
        """
        (home / "memory.db").write_bytes(_real_db(tmp_path / "live.db"))
        rc = snap.restore_main(
            [str(_bundle(tmp_path)), "--mode", "replace", "--force", "--components", "memory"]
            + unpinnable_argv()
        )
        out = capsys.readouterr().out
        assert rc == 0, out
        assert "integrity: OK" in out, out

        # Would raise PermissionError on Windows if the check leaked its connection.
        moved = tmp_path / "moved.db"
        (home / "memory.db").replace(moved)
        assert moved.is_file()

    def test_a_core_file_the_restore_created_is_removed_by_recovery(
        self, home, tmp_path, monkeypatch, capsys
    ):
        """The other half of the same rule: a creation IS undone.

        `crons.json` does not exist before the restore, so the copy this run installed has
        no pre-restore state to return to and must go. Distinguishing this from the
        untouched case above is the whole point of tracking what the phase installed.
        """
        (home / "config.json").write_text('{"mine": true}', encoding="utf-8")
        assert not (home / _CRONS_FILE).exists(), "premise: no pre-restore crons"

        payload = tmp_path / "kirocrew-snapshot-20260101T000000Z"
        payload.mkdir(parents=True)
        (payload / _CRONS_FILE).parent.mkdir(parents=True, exist_ok=True)
        (payload / _CRONS_FILE).write_text('{"jobs": []}', encoding="utf-8")
        (payload / "config.json").write_text('{"incoming": true}', encoding="utf-8")
        (payload / "MANIFEST.json").write_text(
            '{"version": 3, "components": {"crons": "unresolved",' ' "config": "unresolved"}}',
            encoding="utf-8",
        )
        bundle = tmp_path / "created.tar.gz"
        with tarfile.open(bundle, "w:gz") as tf:
            tf.add(str(payload), arcname=payload.name)

        # crons installs first and is a creation; the copy of config.json then fails.
        # Scoped to copies out of the bundle: a source under `pre-restore-` is the
        # put-back leg and must succeed.
        real_copy = snap.pinned_fs.copy_file_pinned

        def fail_on_config(src, *a, **k):
            if "pre-restore-" not in str(src) and (
                "config.json" in str(src) or k.get("name") == "config.json"
            ):
                raise OSError(30, "Read-only file system")
            return real_copy(src, *a, **k)

        monkeypatch.setattr(snap.pinned_fs, "copy_file_pinned", fail_on_config)

        rc = snap.restore_main(
            [
                str(bundle),
                "--mode",
                "replace",
                "--force",
                "--include-config",
                "--components",
                "crons,config",
            ]
        )
        out = capsys.readouterr().out
        assert rc == 1, out
        assert not (
            home / _CRONS_FILE
        ).exists(), "a file this restore created was left standing after recovery"
        assert (home / "config.json").read_text(
            encoding="utf-8"
        ) == '{"mine": true}', "the untouched file was replaced or removed"

    def test_the_integrity_check_uses_closing(self):
        """The connection's own context manager ends the transaction, not the handle."""
        import inspect

        src = inspect.getsource(snap.restore_main)
        i = src.index("PRAGMA integrity_check")
        window = src[max(0, i - 400) : i]
        assert (
            "closing(sqlite3.connect" in window
        ), "the integrity check must close its connection, not just its transaction"

    def test_no_bare_connection_context_manager_remains(self):
        """`with sqlite3.connect(...)` anywhere in this module leaks a handle."""
        import re

        source = snapshot_family_source()
        code = [ln for ln in source.splitlines() if not ln.lstrip().startswith("#")]
        bare = [
            ln.strip()
            for ln in code
            if re.search(r"with\s+(?:_facade\(\)\.|facade\.)?sqlite3\.connect\(", ln)
        ]
        assert bare == [], f"bare connection context managers leak handles: {bare}"
        assert sqlite3  # the fixtures build real databases
