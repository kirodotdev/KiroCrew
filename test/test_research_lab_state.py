"""Core moves Research Lab's campaigns database out of the place beside ``app.json``.

An earlier built-in kept ``campaigns.db`` beside the record's ``app.json``, and the
adoption swap holds a record with anything there, since the swap retires the old tree.
With the wheel copy gone, the startup hook that copied it into ``data/`` is gone too, so
core does the copy (``research_lab_state``) through the app's row in
``legacy_state_moves``: APPLY runs it before the swap and swaps only once nothing is left
beside ``app.json``. These pin the copy (lossless, the old ``-wal`` rows included, never
replacing a database, everything kept on a failure or a link) and the hold-then-adopt
path through the real APPLY on a fixture app. Offline and deterministic.
"""

from __future__ import annotations

import os
import sqlite3
import stat
from pathlib import Path
from types import MappingProxyType

import pytest
from builtin_adoption_helpers import NAME, build_world, requires_git, write_builtin_record

from kiro_crew import research_lab_state as rls
from kiro_crew.apps import builtin_adoption as adoption
from kiro_crew.apps import builtin_adoption_apply as apply_mod
from kiro_crew.apps import legacy_state_moves as moves
from kiro_crew.apps import manager
from kiro_crew.config.loader import _invalidate_config_cache

ROWS = [("c1", "first campaign"), ("c2", "second campaign")]


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    crew = tmp_path / "crew"
    crew.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(crew))
    return crew


def _seed_legacy(path: Path, *, wal_rows: bool = True) -> None:
    """A campaigns database at *path*; with *wal_rows*, its rows left in its ``-wal``.

    Closing the last connection checkpoints a WAL database by default; *wal_rows* turns
    that off, so the ``-wal`` file still holds the rows when the copy runs, as it does on
    a host whose gateway stopped without a checkpoint.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    try:
        if wal_rows:
            conn.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_autocheckpoint=0")
        conn.execute("CREATE TABLE campaigns (id TEXT PRIMARY KEY, name TEXT)")
        conn.executemany("INSERT INTO campaigns VALUES (?, ?)", ROWS)
        conn.commit()
    finally:
        conn.close()
    if wal_rows:
        assert Path(f"{path}-wal").stat().st_size > 0, "the rows are still in the -wal"


def _rows(path: Path) -> list[tuple[str, str]]:
    conn = sqlite3.connect(str(path))
    try:
        return sorted(conn.execute("SELECT id, name FROM campaigns").fetchall())
    finally:
        conn.close()


def _beside(home: Path) -> list[str]:
    root = home / "apps" / rls.APP_DIR_NAME
    return sorted(p.name for p in root.iterdir() if p.name != "data")


# --------------------------------------------------------------------------- #
# The copy
# --------------------------------------------------------------------------- #


def test_nothing_to_move_seals_and_creates_nothing(home):
    assert rls.sealed_legacy_db() is True
    assert not (home / "apps").exists()


def test_the_database_moves_into_data_with_the_rows_still_in_its_wal(home):
    _seed_legacy(rls.legacy_db_path())
    assert rls.sealed_legacy_db() is True
    assert _rows(rls.data_db_path()) == ROWS
    assert _beside(home) == [], "the old file and its sidecars are gone"
    staged = [p.name for p in rls.data_db_path().parent.iterdir() if "migrating" in p.name]
    assert staged == []
    if os.name == "posix":
        assert stat.S_IMODE(rls.data_db_path().stat().st_mode) == 0o600


def _seed_in_use(target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target))
    conn.execute("CREATE TABLE campaigns (id TEXT PRIMARY KEY, name TEXT)")
    conn.execute("INSERT INTO campaigns VALUES ('c9', 'the one in use')")
    conn.commit()
    conn.close()


def _superseded(target: Path) -> list[Path]:
    return [
        p
        for p in target.parent.iterdir()
        if ".superseded-" in p.name and not p.name.endswith(("-wal", "-shm", "-journal"))
    ]


def test_an_old_database_beside_the_one_in_use_is_kept_as_one_verified_copy(home):
    """Its rows still in its -wal included: the kept copy needs no sidecar to be read."""
    _seed_legacy(rls.legacy_db_path())
    target = rls.data_db_path()
    _seed_in_use(target)
    assert rls.sealed_legacy_db() is True
    assert _rows(target) == [("c9", "the one in use")], "the database in use is never replaced"
    assert _beside(home) == []
    kept = _superseded(target)
    assert len(kept) == 1
    assert not [p for p in target.parent.iterdir() if p.name.startswith(kept[0].name + "-")]
    assert _rows(kept[0]) == ROWS


def test_a_removal_stopped_partway_loses_no_row(home, monkeypatch):
    """The copy is published before the old files go, so a stop after any unlink keeps it.

    Closing the copy's own connection, the last one on the old database, checkpoints its
    ``-wal`` into it and removes the sidecars, so a ``-wal`` still there at the removal is
    one another holder kept. The stand-in removes the database and leaves such a ``-wal``.
    """
    legacy = rls.legacy_db_path()
    _seed_legacy(legacy)
    target = rls.data_db_path()
    _seed_in_use(target)
    real = rls._remove_files

    def _stopped_after_the_database(paths):
        real(paths[:1])
        Path(f"{legacy}-wal").write_bytes(b"a -wal another holder kept")

    monkeypatch.setattr(rls, "_remove_files", _stopped_after_the_database)
    assert rls.sealed_legacy_db() is False, "the -wal is still beside app.json"
    monkeypatch.setattr(rls, "_remove_files", real)
    assert rls.sealed_legacy_db() is True
    assert _beside(home) == []
    kept = _superseded(target)
    assert len(kept) == 1 and _rows(kept[0]) == ROWS


def test_a_sidecar_left_without_its_database_is_set_aside_once_the_copy_is_published(home):
    target = rls.data_db_path()
    _seed_legacy(target, wal_rows=False)
    leftover = Path(f"{rls.legacy_db_path()}-wal")
    leftover.write_bytes(b"left by a removal that did not finish")
    assert rls.sealed_legacy_db() is True
    assert _beside(home) == []
    assert any(
        p.name.endswith("-wal") and ".superseded-" in p.name for p in target.parent.iterdir()
    )


def test_a_link_at_the_old_name_is_an_operators_redirection_and_holds(home, tmp_path):
    elsewhere = tmp_path / "elsewhere" / "campaigns.db"
    _seed_legacy(elsewhere, wal_rows=False)
    legacy = rls.legacy_db_path()
    legacy.parent.mkdir(parents=True)
    try:
        legacy.symlink_to(elsewhere)
    except (OSError, NotImplementedError):
        pytest.skip("this host cannot make a symlink")
    assert rls.sealed_legacy_db() is False
    assert legacy.is_symlink() and _rows(elsewhere) == ROWS
    assert not os.path.lexists(rls.data_db_path())


def test_a_copy_that_fails_keeps_the_old_file_and_writes_nothing_in_data(home):
    legacy = rls.legacy_db_path()
    legacy.parent.mkdir(parents=True)
    legacy.write_bytes(b"not a database at all")
    assert rls.sealed_legacy_db() is False
    assert legacy.read_bytes() == b"not a database at all"
    assert not os.path.lexists(rls.data_db_path())
    data = rls.data_db_path().parent
    assert not data.exists() or [p.name for p in data.iterdir()] == []


def test_the_app_backend_is_never_held_by_the_move():
    assert rls.backend_start_refusal() is None


def test_the_row_runs_this_move_for_the_app():
    row = moves.legacy_state_move("auto-research")
    assert row is not None
    assert row.start_refusal() is None


# --------------------------------------------------------------------------- #
# Through APPLY: held without the move, adopted with it
# --------------------------------------------------------------------------- #


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A fixture former built-in whose record directory the move is pointed at."""
    w = build_world(tmp_path, monkeypatch)
    write_builtin_record()
    _invalidate_config_cache()
    monkeypatch.setattr(rls, "APP_DIR_NAME", NAME)
    return w


def _install_row(monkeypatch) -> None:
    table = {
        **moves.LEGACY_STATE_MOVES,
        NAME: moves.LegacyStateMove(
            seal=lambda: rls.sealed_legacy_db(), start_refusal=lambda: None
        ),
    }
    monkeypatch.setattr(moves, "LEGACY_STATE_MOVES", MappingProxyType(table))


async def _stage():
    return await adoption.run_staging_pass(now=lambda: apply_mod._utcnow())


async def _boot():
    return await adoption.apply_builtin_adoptions()


@requires_git
@pytest.mark.asyncio
async def test_without_the_move_a_database_beside_app_json_holds_the_adoption(world):
    """APPLY reports nothing for a record it skips; the record stays the built-in's."""
    legacy = manager.app_dir(NAME) / rls.DB_FILENAME
    _seed_legacy(legacy)
    assert await _stage() == {NAME: "staged"}
    for _ in range(2):
        assert await _boot() == {}, "skipped, which APPLY leaves out of its answer"
        assert manager.builtin_owns_installed(NAME), "nothing else would ever move it"
        assert legacy.is_file()


@requires_git
@pytest.mark.asyncio
async def test_with_the_move_the_database_is_carried_into_the_adopted_record(world, monkeypatch):
    _install_row(monkeypatch)
    _seed_legacy(manager.app_dir(NAME) / rls.DB_FILENAME)
    assert await _stage() == {NAME: "staged"}
    assert await _boot() == {NAME: "applied"}
    record = manager._read_installed(NAME)
    assert record is not None and record.origin == "registry"
    assert _rows(manager.app_dir(NAME) / "data" / rls.DB_FILENAME) == ROWS
    assert not os.path.lexists(manager.app_dir(NAME) / rls.DB_FILENAME)


@requires_git
@pytest.mark.asyncio
async def test_a_move_that_fails_holds_the_swap_and_keeps_the_database(world, monkeypatch):
    _install_row(monkeypatch)
    legacy = manager.app_dir(NAME) / rls.DB_FILENAME
    legacy.write_bytes(b"not a database at all")
    assert await _stage() == {NAME: "staged"}
    assert await _boot() == {NAME: "state_move_pending"}
    assert manager.builtin_owns_installed(NAME)
    assert legacy.read_bytes() == b"not a database at all"
