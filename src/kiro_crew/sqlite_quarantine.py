"""Move a damaged SQLite file aside so its store can start empty.

One rule for "is this file damaged" and one mover, shared by every store that
recovers from a damaged file at open (the task store and the knowledge store).
"""

from __future__ import annotations

import contextlib
import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from kiro_crew import platform_compat
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.owner_only_files import SQLITE_SIDECAR_SUFFIXES

#: Whether ``os.link`` can be told not to follow a symlink at its source.
_LINK_NOFOLLOW = os.link in os.supports_follow_symlinks

# SQLite's own verdicts that the FILE is damaged. Exact phrases: a bare substring
# such as ``corrupt`` could match a path or a wrapped message.
_DAMAGE_MARKERS = (
    "file is not a database",
    "database disk image is malformed",
    "malformed database schema",
)
# Another writer or the host, never the file: a store must keep refusing on these.
_NOT_DAMAGE_MARKERS = ("locked", "busy", "disk is full", "database or disk is full", "readonly")


def is_damaged_database_error(exc: BaseException) -> bool:
    """True only when SQLite says the database file itself is damaged.

    A lock, a full disk or a read-only file is not damage, and neither is any
    other error (a schema newer than this build, a permission error): moving a
    VALID file aside would lose data. Accepts errors from either driver this
    tree binds.
    """
    # The stdlib driver only when imported: its errors exist only then, and
    # importing it here would map a second SQLite into a pysqlite3 process.
    std = sys.modules.get("sqlite3")
    kinds = (sqlite3.DatabaseError,) if std is None else (std.DatabaseError, sqlite3.DatabaseError)
    if not isinstance(exc, kinds):
        return False
    text = str(exc).lower()
    if any(marker in text for marker in _NOT_DAMAGE_MARKERS):
        return False
    return any(marker in text for marker in _DAMAGE_MARKERS)


def move_without_overwrite(src: Path, dst: Path, *, restoring: bool = False) -> None:
    """Rename that FAILS on an existing destination on every platform.

    Windows ``rename`` refuses an existing destination and leaves a held file
    where it was. POSIX ``rename`` replaces, so there a hard link comes first and
    the source is unlinked after; a source that will not unlink takes the link
    back. Without links: a rename behind an existence check. *restoring* (a
    put-back, any platform) keeps the link even when the old name will not unlink.
    """
    if platform_compat.IS_WINDOWS and not restoring:
        # Sharing is per file, not per name: a link to a held file would stay.
        os.rename(src, dst)  # rename-ok: no-overwrite; a refused move changes nothing
        return
    try:
        # A symlink at the source is moved as one.
        os.link(src, dst, follow_symlinks=not _LINK_NOFOLLOW)
    except FileExistsError:
        raise
    except OSError:
        if dst.exists():
            raise FileExistsError(str(dst))
        src.rename(dst)
        return
    try:
        src.unlink()
    except FileNotFoundError:
        # Something else removed the old name: the file is at dst alone, moved.
        return
    except OSError:
        if not restoring:
            with contextlib.suppress(OSError):
                dst.unlink()
        raise


def reserve_quarantine_name(path: Path) -> Path:
    """Create ``<name>.corrupt-<utc>`` beside *path* exclusively and return it.

    ``O_EXCL`` is the collision check: an existing name -- an earlier boot in
    the same microsecond, another process, an operator's copy -- fails the
    create, and the counter suffix moves on to the next name.
    """
    now = time.time()
    stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime(now))
    base = f"{path.name}.corrupt-{stamp}.{int((now % 1) * 1_000_000):06d}Z-{os.getpid()}"
    for n in range(10_000):
        candidate = path.with_name(base if n == 0 else f"{base}-{n}")
        try:
            fd = os.open(candidate, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue
        os.close(fd)
        return candidate
    raise FileExistsError(f"no free quarantine name beside {path}")


# Sidecars that hold committed or rolled-back pages. One left beside a
# recreated database is overwritten by the new file's own journal, so those
# pages would exist nowhere: such a file must move with the database or the
# database stays where it is. ``-shm`` is only an index SQLite rebuilds.
_DATA_SIDECAR_SUFFIXES = ("-wal", "-journal")


class SidecarNotMovable(OSError):
    """A ``-wal``/``-journal`` would not move, so the database was kept in place."""


@dataclass
class Quarantine:
    """Where a damaged file went, and any sidecar that could not follow it."""

    target: Path
    moved: list[str] = field(default_factory=list)
    left: list[str] = field(default_factory=list)


def _put_back(moves: list[tuple[Path, Path]]) -> None:
    """Undo sidecar moves, newest first, so a refused quarantine changes nothing."""
    for src, dst in reversed(moves):
        try:
            move_without_overwrite(dst, src, restoring=True)
        except OSError:
            pass


def quarantine_sqlite_file(path: Path, *, data_sidecars_must_move: bool = False) -> Quarantine:
    """Move *path* and its sidecars aside under a name nothing else holds.

    Never overwrites: each copy is recovery evidence. A hot ``-journal`` left
    beside a recreated database would be rolled into it, so it moves too. The
    base name is RESERVED before anything moves, so two boots -- or two
    processes -- cannot pick the same one. Sidecars move first and the
    database LAST, because the database's absence is what the reopen keys on:
    a sidecar that will not move is reported in ``left``, never a reason to
    keep the damaged database in place. With ``data_sidecars_must_move`` a
    ``-wal`` or ``-journal`` that will not move instead raises
    :class:`SidecarNotMovable` with every file back where it was: left beside
    a recreated database it would be overwritten, and its pages kept nowhere.
    Raises ``OSError`` also when the database itself cannot move (or no free
    name exists); the reserved placeholder is removed first. On Windows that
    move retries a short hold by another program before it gives up.
    """
    target = reserve_quarantine_name(path)
    result = Quarantine(target=target)
    data_moved: list[tuple[Path, Path]] = []
    ordered = _DATA_SIDECAR_SUFFIXES + tuple(
        s for s in SQLITE_SIDECAR_SUFFIXES if s not in _DATA_SIDECAR_SUFFIXES
    )
    for suffix in ordered:
        src = path.with_name(path.name + suffix)
        if not src.exists():
            continue
        dst = target.with_name(target.name + suffix)
        try:
            move_without_overwrite(src, dst)
        except OSError as exc:
            if not (data_sidecars_must_move and suffix in _DATA_SIDECAR_SUFFIXES):
                result.left.append(f"{src.name} ({exc})")
                continue
            _put_back(data_moved)
            try:
                target.unlink()
            except OSError:
                pass
            raise SidecarNotMovable(
                f"{src.name} could not be moved ({exc}); {path.name} was kept in place"
            ) from exc
        if suffix in _DATA_SIDECAR_SUFFIXES:
            data_moved.append((src, dst))
        result.moved.append(dst.name)
    try:
        # Onto the placeholder this call created: the one replace that is ours
        # to make.
        replace_with_retry(path, target)
    except OSError:
        _put_back(data_moved)
        try:
            target.unlink()
        except OSError:
            pass
        raise
    result.moved.append(target.name)
    return result
