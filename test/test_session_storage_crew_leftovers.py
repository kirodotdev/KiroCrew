"""Crew logs a held file kept in the trash: removed by the next empty, if approved.

On Windows a file another program holds open will not be deleted, so an empty can leave
part of a batch's crew-log staging behind. Only staging that carries the mark of a batch
the user had deleted is retried; anything unmarked or unclear stays. On Windows the file
is really held open; elsewhere the Windows removal is forced and refuses the way a held
file does.
"""

from __future__ import annotations

import errno
import os
import shutil
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from session_storage_helpers import (  # noqa: F401 -- fixtures are requested by name
    _DAY,
    _NOW,
    _fresh_scan_cache,
    _index,
    _transcript,
    stores_fixture,
)

from conftest import requires_symlinks
from kiro_crew import platform_compat, session_storage
from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.testing.links import make_dir_link

#: The mark as it is on disk: an installed version must still know it after an update.
_MARK = ".deletion-approved"


def _mark_text(batch_id: str) -> bytes:
    return batch_id.encode()


@pytest.fixture(name="windows_removal")
def _windows_removal(monkeypatch: pytest.MonkeyPatch) -> None:
    """Take the removal Windows takes, on every platform."""
    monkeypatch.setattr(session_storage, "_FD_SAFE_DELETE", False)


@contextmanager
def _held_open(path: Path) -> Iterator[None]:
    """Hold *path* so that it cannot be deleted until the block ends."""
    with pytest.MonkeyPatch.context() as patched, path.open("rb"):
        if os.name != "nt":
            real_unlink = platform_compat.PinnedDirectory.unlink

            def _unlink(pinned: platform_compat.PinnedDirectory, name: str) -> None:
                if Path(pinned.path, name).resolve() == path.resolve():
                    raise PermissionError(errno.EACCES, "held by another process", name)
                real_unlink(pinned, name)

            patched.setattr(platform_compat.PinnedDirectory, "unlink", _unlink)
        yield


def _staging(batch_id: str, name: str = "uid-1") -> Path:
    """A crew-log staging for *batch_id*, holding one file and no mark."""
    base = session_storage._crew_staging(batch_id)
    (base / name / "unit").mkdir(parents=True)
    (base / name / "unit" / "log.jsonl").write_text("history", encoding="utf-8")
    return base


def _mark(base: Path) -> Path:
    mark = base / _MARK
    mark.write_bytes(_mark_text(base.name))
    return mark


def _trashed_batch(crew_home: Path) -> tuple[str, Path]:
    """A real batch with one chat and its crew log: its id and the staged log segment."""
    from crew_log_type_helpers import minimal_data

    from kiro_crew.crew_log import CrewLog
    from kiro_crew.crew_log.schema import KIND_SESSION

    _transcript(crew_home, "dashboard_chat-1", size=50, age_days=40)
    log = CrewLog.create(KIND_SESSION, "acp-1", owner="default", agent="kirocrew", slot="chat-1")
    log.append("session/opened", minimal_data(KIND_SESSION, "session/opened"), src="gateway")
    log.append("session/closed", {"reason": "destroyed"}, src="gateway")
    segment = log.path
    del log
    for child in segment.parent.iterdir():
        os.utime(child, (_NOW - 40 * _DAY, _NOW - 40 * _DAY))
    batch = session_storage.move_to_trash(
        ["dashboard_chat-1"], reason="manual", index=_index(), now=_NOW
    )
    staged = session_storage._crew_staging(batch.batch_id, "dashboard_chat-1")
    return batch.batch_id, staged / segment.parent.name / segment.name


def test_a_leftover_goes_once_the_file_is_released_and_its_unmarked_neighbour_stays(
    stores: tuple[Path, Path], windows_removal: None
) -> None:
    batch_id, held = _trashed_batch(stores[0])
    base = session_storage._crew_staging(batch_id)
    neighbour = _staging("20200101-000000-aaaaaaaa")

    with _held_open(held):
        session_storage.empty_trash()
        assert session_storage.list_trash() == []
        assert held.is_file()
        # Still held at the next empty: it stays approved.
        session_storage.empty_trash()
        assert held.is_file()
        assert (base / _MARK).is_file()

    assert session_storage.empty_trash() == 0

    assert not base.exists()
    assert (neighbour / "uid-1" / "unit" / "log.jsonl").read_text(encoding="utf-8") == "history"


def _no_mark(base: Path) -> None:
    pass


def _another_batchs_mark(base: Path) -> None:
    (base / _MARK).write_bytes(_mark_text("another-batch"))


def _an_empty_mark(base: Path) -> None:
    (base / _MARK).write_bytes(b"")


def _a_mark_with_more_in_it(base: Path) -> None:
    (base / _MARK).write_bytes(_mark_text(base.name) + b"x")


def _a_mark_with_a_carriage_return(base: Path) -> None:
    (base / _MARK).write_bytes(base.name.encode() + b"\r")


def _a_folder_for_a_mark(base: Path) -> None:
    (base / _MARK).mkdir()


def _the_batch_is_in_the_trash(base: Path) -> None:
    _mark(base)
    (session_storage.trash_root() / base.name).mkdir(parents=True)


@pytest.mark.parametrize(
    "prepare",
    [
        _no_mark,
        _another_batchs_mark,
        _an_empty_mark,
        _a_mark_with_more_in_it,
        _a_mark_with_a_carriage_return,
        _a_folder_for_a_mark,
        _the_batch_is_in_the_trash,
    ],
)
def test_staging_that_is_not_clearly_approved_is_kept(
    stores: tuple[Path, Path], windows_removal: None, prepare: Callable[[Path], None]
) -> None:
    base = _staging("batch-1")
    prepare(base)

    session_storage.empty_trash()

    assert (base / "uid-1" / "unit" / "log.jsonl").is_file()


@pytest.mark.parametrize("unreadable", ["mark", "trash"])
def test_an_approval_that_cannot_be_read_keeps_the_files(
    stores: tuple[Path, Path],
    windows_removal: None,
    monkeypatch: pytest.MonkeyPatch,
    unreadable: str,
) -> None:
    """The mark itself, or whether the batch is still in the trash, cannot be read."""
    base = _staging("batch-1")
    mark = _mark(base)
    real_read, real_lstat = platform_compat.PinnedDirectory.read_text, Path.lstat

    def _read(pinned: platform_compat.PinnedDirectory, name: str, **kwargs):
        if unreadable == "mark" and name == mark.name:
            raise PermissionError(errno.EACCES, "access is denied", name)
        return real_read(pinned, name, **kwargs)

    def _lstat(path: Path):
        if unreadable == "trash" and path == session_storage.trash_root() / "batch-1":
            raise PermissionError(errno.EACCES, "access is denied", str(path))
        return real_lstat(path)

    with monkeypatch.context() as patched:
        patched.setattr(platform_compat.PinnedDirectory, "read_text", _read)
        patched.setattr(Path, "lstat", _lstat)
        session_storage.empty_trash()
    assert (base / "uid-1" / "unit" / "log.jsonl").is_file()

    # The control: the same mark, readable, is acted on.
    session_storage.empty_trash()
    assert not base.exists()


@requires_symlinks
def test_a_mark_that_is_a_link_keeps_the_files(
    stores: tuple[Path, Path], windows_removal: None, tmp_path: Path
) -> None:
    base = _staging("batch-1")
    elsewhere = tmp_path / "mark"
    elsewhere.write_bytes(_mark_text("batch-1"))
    (base / _MARK).symlink_to(elsewhere)

    session_storage.empty_trash()

    assert (base / "uid-1" / "unit" / "log.jsonl").is_file()


def test_a_retry_never_leaves_the_staging_through_a_link(
    stores: tuple[Path, Path], windows_removal: None, tmp_path: Path
) -> None:
    """A link inside goes as a link; a link in place of the staging is not entered.

    On Windows both are junctions, which a directory scan reports as directories.
    """
    inside = tmp_path / "inside"
    inside.mkdir()
    (inside / "kept.txt").write_text("mine", encoding="utf-8")
    base = _staging("batch-1")
    _mark(base)
    make_dir_link(base / "uid-1" / "link", inside)
    instead = tmp_path / "instead"
    instead.mkdir()
    (instead / "kept.txt").write_text("mine", encoding="utf-8")
    (instead / _MARK).write_bytes(_mark_text("batch-2"))
    make_dir_link(base.parent / "batch-2", instead)

    session_storage.empty_trash()

    assert not base.exists()
    assert (inside / "kept.txt").is_file()
    assert sorted(child.name for child in instead.iterdir()) == [_MARK, "kept.txt"]


def test_a_trash_folder_that_is_a_link_is_not_retried(
    stores: tuple[Path, Path], windows_removal: None, tmp_path: Path
) -> None:
    """On Windows a junction, as to a backup: staging refuses it, so the retry does too."""
    base = _staging("batch-1")
    _mark(base)
    backup = tmp_path / "backup"
    rename_with_retry(base.parent, backup)
    make_dir_link(base.parent, backup)

    session_storage.empty_trash()

    assert (backup / "batch-1" / "uid-1" / "unit" / "log.jsonl").is_file()


def test_the_approval_is_read_from_the_directory_that_is_swept(
    stores: tuple[Path, Path], windows_removal: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unmarked files that take an approved staging's place just before the sweep stay."""
    base = _staging("batch-1")
    _mark(base)
    real_sweep = session_storage._sweep_staged

    def _swap_then_sweep(target: Path, **kwargs) -> bool:
        rename_with_retry(target, target.parent / "moved")
        _staging("batch-1", "other")
        return real_sweep(target, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(session_storage, "_sweep_staged", _swap_then_sweep)
        session_storage.empty_trash()

    assert (base / "other" / "unit" / "log.jsonl").is_file()


@pytest.mark.parametrize("link_at", ["batch", "trash"])
def test_restore_never_revokes_approval_through_a_link(
    stores: tuple[Path, Path], windows_removal: None, tmp_path: Path, link_at: str
) -> None:
    batch_id, held = _trashed_batch(stores[0])
    base = session_storage._crew_staging(batch_id)
    mark = _mark(base)
    target = base if link_at == "batch" else base.parent
    backup = tmp_path / "backup"
    rename_with_retry(target, backup)
    make_dir_link(target, backup)

    assert session_storage.restore(batch_id) == 0
    assert (backup / mark.relative_to(target)).read_bytes() == _mark_text(batch_id)
    assert (backup / held.relative_to(target)).is_file()


def test_a_file_that_only_has_the_marks_name_keeps_its_batch(
    stores: tuple[Path, Path], windows_removal: None
) -> None:
    """It is data no manifest lists, so neither an empty nor a restore may remove it."""
    batch_id, held = _trashed_batch(stores[0])
    unknown = session_storage._crew_staging(batch_id) / _MARK
    unknown.write_text("not written by the trash", encoding="utf-8")

    session_storage.empty_trash([batch_id])
    assert held.is_file()

    assert session_storage.restore(batch_id) == 1
    assert unknown.is_file()


def test_without_a_mark_on_disk_nothing_is_retried(
    stores: tuple[Path, Path], windows_removal: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A full disk: the empty still frees what it can, and the rest is kept for good."""
    batch_id, held = _trashed_batch(stores[0])

    def _full(*_args, **_kwargs) -> None:
        raise OSError(errno.ENOSPC, "no space left on device")

    with _held_open(held), monkeypatch.context() as patched:
        patched.setattr(session_storage, "atomic_write", _full)
        session_storage.empty_trash([batch_id])
    assert [path for path in held.parent.iterdir()] == [held]

    session_storage.empty_trash()

    assert held.is_file()


def test_a_marked_staging_has_no_hold_left_to_release(
    stores: tuple[Path, Path], windows_removal: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A retry releases no holds, so they are gone before the mark is written."""
    base = _staging("batch-1")
    session_storage._record_crew_holds("batch-1", "uid-1", ["acp-1"])
    listed: list[bool] = []
    real_write = session_storage.atomic_write

    def _write(path: Path, *args, **kwargs) -> None:
        listed.append(session_storage._crew_holds_path("batch-1", "uid-1").exists())
        real_write(path, *args, **kwargs)

    monkeypatch.setattr(session_storage, "atomic_write", _write)
    session_storage._discard_crew_staging("batch-1")

    assert listed == [False]
    assert not base.exists()


def test_a_deleted_batch_put_back_by_hand_empties_for_the_size_shown(
    stores: tuple[Path, Path], windows_removal: None, tmp_path: Path
) -> None:
    batch_id, held = _trashed_batch(stores[0])
    batch = session_storage.trash_root() / batch_id
    shutil.copytree(batch, tmp_path / "backup")
    with _held_open(held):
        session_storage.empty_trash([batch_id])
    shutil.copytree(tmp_path / "backup", batch)

    ids, total, identities = session_storage.staged_targets()
    mark = session_storage._crew_staging(batch_id) / _MARK
    left = held.stat().st_size + mark.stat().st_size
    with _held_open(held):
        assert session_storage.empty_trash(ids, expect=identities) == total - left
    shutil.copytree(tmp_path / "backup", batch)
    ids, total, identities = session_storage.staged_targets()

    assert ids == [batch_id]
    assert session_storage.empty_trash(ids, expect=identities) == total
    assert not session_storage._crew_staging(batch_id).exists()


def test_a_deleted_batch_put_back_by_hand_restores_and_loses_its_approval(
    stores: tuple[Path, Path], windows_removal: None, tmp_path: Path
) -> None:
    from kiro_crew.crew_log import CrewLog
    from kiro_crew.crew_log.schema import KIND_SESSION

    batch_id, held = _trashed_batch(stores[0])
    base = session_storage._crew_staging(batch_id)
    batch = session_storage.trash_root() / batch_id
    shutil.copytree(batch, tmp_path / "backup")
    with _held_open(held):
        session_storage.empty_trash([batch_id])
    assert (base / _MARK).is_file()
    shutil.copytree(tmp_path / "backup", batch)

    assert session_storage.restore(batch_id) == 1

    assert CrewLog.exists(KIND_SESSION, "acp-1")
    assert (stores[0] / "sessions" / "dashboard_chat-1.jsonl").is_file()
    assert not base.exists()
    assert not batch.exists()


@pytest.mark.skipif(
    not session_storage._FD_SAFE_DELETE, reason="Windows has no delete by descriptor"
)
def test_other_systems_write_no_mark_and_retry_nothing(
    stores: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    batch_id, held = _trashed_batch(stores[0])
    marked = _staging("batch-1")
    _mark(marked)
    mark = _mark(session_storage._crew_staging(batch_id))
    session_storage.empty_trash([batch_id])
    assert mark.is_file(), "a file no manifest lists was deleted with its batch"
    mark.unlink()
    monkeypatch.setattr(shutil, "rmtree", lambda *_args, **_kwargs: None)

    session_storage.empty_trash([batch_id])

    assert held.is_file()
    assert not (session_storage._crew_staging(batch_id) / _MARK).exists()
    assert (marked / "uid-1" / "unit" / "log.jsonl").is_file()
