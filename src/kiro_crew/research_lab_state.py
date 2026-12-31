"""Research Lab's campaigns database: core's one-time move out of the place beside ``app.json``.

An earlier Research Lab built-in kept ``campaigns.db`` at
``<data home>/apps/auto-research/campaigns.db``, beside the record's ``app.json``. A later
built-in copied it into ``apps/auto-research/data/`` from a startup hook, and the adoption
swap holds a record whose directory still has anything beside ``app.json``
(``builtin_adoption_apply._nothing_beside_the_manifest``), because the swap retires the
old tree with it. With the built-in gone from the wheel nothing would run that copy, so a
host that never started a release carrying it, or whose copy gave up, would stay
unadopted. This module is that copy, run by core on the record's provenance through the
app's row in :mod:`kiro_crew.apps.legacy_state_moves`.

The copy is the built-in's own: SQLite's online backup, so rows still in the old
``-wal`` come along, into an owner-only staging file beside the target, checked with
``PRAGMA quick_check`` and published with a hard link, which never replaces a database
that is already there. Only once the copy is published are the old file and its
sidecars removed. A database already in ``data/`` is the one the app reads, so an old one
still beside ``app.json`` (a removal that did not finish, say) is kept the same way: the
same verified backup, published in ``data/`` under a ``.superseded-<hex>`` name, then the
old file and its sidecars removed, so it stays one self-contained file and is never
deleted unread. A sidecar left at the old name with no database of its own (a removal
that stopped partway, after its database's copy was published) is moved into ``data/``
under a superseded name. A link at the old name (an operator's redirection) or a copy that
fails leaves everything in place, so the swap keeps holding and nothing is lost.

This module imports no app code and no aiohttp.
"""

from __future__ import annotations

import logging
import os
import secrets
import sqlite3
import time
from pathlib import Path

from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.config.paths import data_home
from kiro_crew.owner_only_files import (
    SQLITE_SIDECAR_SUFFIXES,
    mkdirs_owner_only,
    prepare_owner_only_sqlite,
)

logger = logging.getLogger(__name__)

#: The record directory's name under ``<data home>/apps``: the app the move is for.
APP_DIR_NAME = "auto-research"
DB_FILENAME = "campaigns.db"

#: How long the copy waits for a lock someone else holds on the old file (an operator's
#: ``sqlite3`` shell in exclusive mode, say). Past it the copy gives up, the old file stays
#: and the next boot tries again.
COPY_LOCK_WAIT_SECS = 5.0


def legacy_db_path() -> Path:
    """The database the earlier built-in kept beside ``app.json``."""
    return data_home() / "apps" / APP_DIR_NAME / DB_FILENAME


def data_db_path() -> Path:
    """Where the database belongs: in the record's ``data/``, which an adoption keeps."""
    return data_home() / "apps" / APP_DIR_NAME / "data" / DB_FILENAME


def _sidecars(path: Path) -> tuple[Path, ...]:
    return tuple(Path(f"{path}{suffix}") for suffix in SQLITE_SIDECAR_SUFFIXES)


def sealed_legacy_db() -> bool:
    """Run the move if it is owed; whether nothing is left beside ``app.json``. Never raises.

    True when no database (and no sidecar of one) is left at the old name: after the copy
    into ``data/``, or after a verified copy of an old one is kept under a superseded name
    because ``data/`` already holds the database in use. False, with everything left in
    place and a warning, when the old name is a link or not a regular file or when the
    copy failed; the caller holds the swap and asks again at the next boot.
    """
    legacy = legacy_db_path()
    target = data_db_path()
    try:
        if os.path.lexists(legacy):
            if legacy.is_symlink() or not legacy.is_file():
                logger.warning(
                    "Research Lab's campaigns database at %s is not a regular file; it stays, "
                    "and the app's adoption waits until it is moved into %s",
                    legacy,
                    target.parent,
                )
                return False
            if not os.path.lexists(target):
                _copy_database(legacy, target)
                logger.info(
                    "Research Lab: copied the campaigns database into the app data directory"
                )
            else:
                # The database in data/ is the one the app reads. The old one is kept, as
                # one verified file taken with its -wal rows, out of the swap's way.
                kept = target.with_name(f"{target.name}.superseded-{secrets.token_hex(4)}")
                _copy_database(legacy, kept)
                logger.warning(
                    "Research Lab: a campaigns database was still beside app.json while %s "
                    "is in use; a copy of it is kept as %s",
                    target,
                    kept,
                )
            _remove_files((legacy, *_sidecars(legacy)))
        elif os.path.lexists(target):
            # Sidecars with no database of their own: the copy of that database is already
            # published, and these bytes go into data/ rather than away.
            _set_aside_orphans(_sidecars(legacy), target)
    except Exception:  # noqa: BLE001 - everything stays; the next boot retries
        logger.warning(
            "Research Lab: could not copy the campaigns database into the app data "
            "directory; it stays at %s and the app's adoption waits",
            legacy,
            exc_info=True,
        )
        return False
    left = [p for p in (legacy, *_sidecars(legacy)) if os.path.lexists(p)]
    if left:
        logger.warning(
            "Research Lab: %s is still beside app.json; the app's adoption waits",
            ", ".join(p.name for p in left),
        )
        return False
    return True


def backend_start_refusal() -> str | None:
    """Never a reason: the app's own backend reads a database left at the old name itself."""
    return None


def _remove_files(paths: tuple[Path, ...]) -> None:
    """Remove each of *paths* that exists; a failure only logs (the next boot sets it aside)."""
    for path in paths:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            logger.warning(
                "Research Lab: could not remove %s after copying it", path, exc_info=True
            )


def _set_aside_orphans(paths: tuple[Path, ...], target: Path) -> None:
    """Move each sidecar of *paths* that exists into *target*'s directory, never replacing.

    Only for sidecars whose database is gone from the old name: a ``-wal`` cannot be
    applied without its database, so nothing pairs it, and the move only keeps its bytes.
    Raises ``OSError`` when a move fails, which leaves the rest in place.
    """
    for path in paths:
        if not os.path.lexists(path):
            continue
        dest = target.with_name(
            f"{target.name}.superseded-{secrets.token_hex(4)}{path.name[len(DB_FILENAME):]}"
        )
        if os.path.lexists(dest):
            raise FileExistsError(dest)
        replace_with_retry(path, dest)
        logger.warning("Research Lab: %s had no database beside it; it is kept as %s", path, dest)


def _copy_database(source: Path, target: Path) -> None:
    """Back *source* up into a staging file beside *target*, then publish it there.

    Raises ``TimeoutError`` when the old file stays locked past
    :data:`COPY_LOCK_WAIT_SECS`: the source connection has no busy timeout, so each
    backup step that finds it locked returns at once, and the progress callback ends the
    backup once the wait is spent.
    """
    mkdirs_owner_only(target.parent)
    staging = target.with_name(f".{target.name}.{secrets.token_hex(8)}.migrating")
    prepare_owner_only_sqlite(staging)
    deadline = time.monotonic() + COPY_LOCK_WAIT_SECS

    def _give_up_once_late(status: int, _remaining: int, _total: int) -> None:
        if status != sqlite3.SQLITE_DONE and time.monotonic() >= deadline:
            raise TimeoutError(f"{source} stayed locked for {COPY_LOCK_WAIT_SECS:g}s")

    try:
        src = sqlite3.connect(str(source), timeout=0)
        try:
            dst = sqlite3.connect(str(staging), timeout=30.0)
            try:
                src.backup(dst, progress=_give_up_once_late, sleep=0.1)
                verdict = dst.execute("PRAGMA quick_check").fetchone()[0]
                if verdict != "ok":
                    raise sqlite3.DatabaseError(f"copied database failed quick_check: {verdict}")
            finally:
                dst.close()
        finally:
            src.close()
        try:
            os.link(staging, target)
        except OSError as exc:
            # A volume without hard links: a rename onto a name just checked to be free.
            # A name that is taken is never replaced.
            if isinstance(exc, FileExistsError) or os.path.lexists(target):
                raise
            replace_with_retry(staging, target)
    finally:
        for leftover in (staging, *_sidecars(staging)):
            try:
                leftover.unlink()
            except FileNotFoundError:
                pass


__all__ = [
    "APP_DIR_NAME",
    "COPY_LOCK_WAIT_SECS",
    "DB_FILENAME",
    "backend_start_refusal",
    "data_db_path",
    "legacy_db_path",
    "sealed_legacy_db",
]
