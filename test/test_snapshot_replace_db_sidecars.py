"""Replace installs the bundle's database, not the one the live write-ahead log describes.

The live ``memory.db`` of a WAL-mode install can hold almost nothing in the main file and
every committed row in ``memory.db-wal``. Moving the main file aside and leaving the log
behind hands that log to the bundle's copy: the next open replays it over the bundle's
pages, and what is left is the old database, which passes ``integrity_check``.
"""

from __future__ import annotations

import shutil
import sqlite3
import subprocess
import sys
import tarfile
from contextlib import closing
from pathlib import Path

import pytest
from test_snapshot import _setup_fake_kirocrew, unpinnable_argv

from kiro_crew import snapshot as snap
from kiro_crew import snapshot_restore as snap_restore

pytestmark = pytest.mark.xdist_group(name="snapshot_replace_db_sidecars")

_LIVE_ROWS = 4
_BUNDLE_ROWS = 300

# Commits rows in WAL mode and exits without closing, so the rows stay in `-wal`: what a
# stopped gateway leaves when its last checkpoint did not run.
_WRITE_WAL_AND_DIE = """
import os, sqlite3, sys
c = sqlite3.connect(sys.argv[1])
c.execute("PRAGMA journal_mode=WAL")
c.execute("PRAGMA wal_autocheckpoint=0")
for i in range(int(sys.argv[2])):
    c.execute(
        "INSERT INTO semantic_memory (key, value_json, source, created_at, updated_at)"
        " VALUES (?, '1', 'live', 't', 't')",
        (f"live-{i}",),
    )
c.commit()
os._exit(0)
"""


def _rows(db: Path) -> list[str]:
    with closing(sqlite3.connect(str(db))) as conn:
        return [r[0] for r in conn.execute("SELECT source FROM semantic_memory")]


@pytest.fixture(autouse=True, params=["pinned", "by-name"])
def _copy_branch(request: pytest.FixtureRequest, _floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """Run each test through both of `_backup_and_copy`'s branches.

    The by-name branch is what a host without directory descriptors takes.
    """
    if request.param == "by-name":
        _floor_monkeypatch.setattr(snap, "_staging_is_pinned", lambda **_k: False)


@pytest.fixture(scope="module")
def wal_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Create one live WAL, then copy its files without opening the template again."""
    template = tmp_path_factory.mktemp("wal-template")
    _setup_fake_kirocrew(template)
    subprocess.run(
        [sys.executable, "-c", _WRITE_WAL_AND_DIE, str(template / "memory.db"), str(_LIVE_ROWS)],
        check=True,
    )
    return template


def _home_with_uncheckpointed_wal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wal_template: Path
) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    _setup_fake_kirocrew(home)
    for name in ("memory.db", "memory.db-wal", "memory.db-shm"):
        source = wal_template / name
        if source.exists():
            shutil.copy(source, home / name)
    assert (home / "memory.db-wal").stat().st_size > 0, "premise: the live rows are in -wal"
    return home


def _bundle(tmp_path: Path) -> Path:
    source = tmp_path / "source"
    source.mkdir()
    _setup_fake_kirocrew(source)
    with closing(sqlite3.connect(str(source / "memory.db"))) as conn:
        conn.executemany(
            "INSERT INTO semantic_memory (key, value_json, source, created_at, updated_at)"
            " VALUES (?, ?, 'bundle', 't', 't')",
            [(f"b-{i}", "x" * 400) for i in range(_BUNDLE_ROWS)],
        )
        conn.commit()
    payload = tmp_path / "kirocrew-snapshot-20260101T000000Z"
    payload.mkdir()
    shutil.copy(source / "memory.db", payload / "memory.db")
    (payload / "MANIFEST.json").write_text(
        '{"version": 3, "components": {"memory": "unresolved"}}', encoding="utf-8"
    )
    bundle = tmp_path / "b.tar.gz"
    with tarfile.open(bundle, "w:gz") as tf:
        tf.add(str(payload), arcname=payload.name)
    return bundle


def _restore(bundle: Path) -> int:
    return snap.restore_main(
        [str(bundle), "--mode", "replace", "--force", "--components", "memory"] + unpinnable_argv()
    )


def test_replace_installs_the_bundles_rows_over_a_live_wal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wal_template: Path
) -> None:
    home = _home_with_uncheckpointed_wal(tmp_path, monkeypatch, wal_template)
    bundle = _bundle(tmp_path)

    assert _restore(bundle) == 0

    rows = _rows(home / "memory.db")
    assert rows.count("bundle") == _BUNDLE_ROWS, "the live -wal was replayed over the bundle"
    assert "live" not in rows


def test_the_saved_copy_keeps_the_live_rows_held_in_its_wal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wal_template: Path
) -> None:
    home = _home_with_uncheckpointed_wal(tmp_path, monkeypatch, wal_template)
    bundle = _bundle(tmp_path)

    assert _restore(bundle) == 0

    (saved,) = home.glob("pre-restore-*/memory.db")
    assert _rows(saved).count("live") == _LIVE_ROWS, "the rollback copy lost its -wal rows"


def test_a_failed_replace_puts_the_live_database_back_with_its_wal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wal_template: Path
) -> None:
    home = _home_with_uncheckpointed_wal(tmp_path, monkeypatch, wal_template)
    bundle = _bundle(tmp_path)
    md = home / "workspace" / "memory"
    # The replace clears a tree through `_rmtree_or_raise`, which calls `shutil.rmtree`
    # only on POSIX, so the fault goes in there to fire on every platform.
    real_rmtree = snap_restore._rmtree_or_raise

    def boom(path: Path) -> None:
        if Path(path) == md:
            raise OSError("disk full partway through the replace")
        real_rmtree(path)

    monkeypatch.setattr(snap_restore, "_rmtree_or_raise", boom)
    # The payload carries no workspace/memory, but replace clears memory's trees anyway.
    rc = _restore(bundle)
    monkeypatch.setattr(snap_restore, "_rmtree_or_raise", real_rmtree)

    assert rc != 0
    assert _rows(home / "memory.db").count("live") == _LIVE_ROWS


def test_a_replace_stopped_before_the_log_moved_keeps_the_live_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wal_template: Path
) -> None:
    """The database is moved aside, then the run dies before its -wal follows."""
    home = _home_with_uncheckpointed_wal(tmp_path, monkeypatch, wal_template)
    bundle = _bundle(tmp_path)
    real = snap_restore._db_sidecars
    calls = {"n": 0}

    def dies_once(name: str) -> tuple[str, ...]:
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("interrupted between the database and its log")
        return real(name)

    monkeypatch.setattr(snap_restore, "_db_sidecars", dies_once)
    rc = _restore(bundle)

    assert rc != 0
    assert _rows(home / "memory.db").count("live") == _LIVE_ROWS, "rollback deleted the live -wal"


def test_a_rollback_that_cannot_reinstall_the_database_keeps_its_saved_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wal_template: Path
) -> None:
    """A second failure in recovery must leave the saved database and its log together."""
    home = _home_with_uncheckpointed_wal(tmp_path, monkeypatch, wal_template)
    bundle = _bundle(tmp_path)
    md = home / "workspace" / "memory"
    # The replace clears a tree through `_rmtree_or_raise`, which calls `shutil.rmtree`
    # only on POSIX, so the fault goes in there to fire on every platform.
    real_rmtree = snap_restore._rmtree_or_raise
    real_copy = snap_restore.pinned_fs.copy_file_pinned

    def boom(path: Path) -> None:
        if Path(path) == md:
            raise OSError("disk full partway through the replace")
        real_rmtree(path)

    def full_disk_on_rollback(src, *a, **k):
        if "pre-restore-" in str(src) and str(src).endswith("memory.db"):
            raise OSError("disk full during recovery")
        return real_copy(src, *a, **k)

    with monkeypatch.context() as mp:
        mp.setattr(snap_restore, "_rmtree_or_raise", boom)
        mp.setattr(snap_restore.pinned_fs, "copy_file_pinned", full_disk_on_rollback)
        rc = _restore(bundle)

    assert rc != 0
    (saved,) = home.glob("pre-restore-*/memory.db")
    assert (saved.parent / "memory.db-wal").is_file(), "recovery took the log out of the backup"
    assert _rows(saved).count("live") == _LIVE_ROWS


def test_a_dropped_index_takes_its_log_with_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wal_template: Path
) -> None:
    """A bundle without memory_index.db: the live index moves aside, sidecars included."""
    home = _home_with_uncheckpointed_wal(tmp_path, monkeypatch, wal_template)
    with closing(sqlite3.connect(str(home / "memory_index.db"))) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS idx(x)")
        conn.commit()
    (home / "memory_index.db-wal").write_bytes(b"stale log")
    bundle = _bundle(tmp_path)

    assert _restore(bundle) == 0

    assert not (home / "memory_index.db-wal").exists(), "a rebuilt index would replay it"
