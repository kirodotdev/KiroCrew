"""Where the cron store lives, and the one-time move from its old location.

The store sits in its own directory, ``<data home>/cron-store/crons.json``,
not at ``<data home>/crons.json``, because the sandbox can only keep a file
read-only for a whole session when the seal is on the directory: the gateway saves
by renaming a temp file over the store, and that rename detaches a bind mount on
the file itself.

:func:`writable_store_path` is how a writer gets the path; it moves an
old-location file first. :func:`store_path` is for readers and writes nothing.
"""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path

from kiro_crew import platform_compat
from kiro_crew.atomic_write import atomic_write, replace_with_retry
from kiro_crew.cron_service.store import _CRONS_FILE, CronStoreBusy, cron_store_lock

logger = logging.getLogger("kiro_crew.cron")

#: The old location, relative to the data home.
LEGACY_CRONS_FILE = "crons.json"
#: Written in the store directory by the first run of :func:`migrate_legacy_store`.
MARKER = ".layout"


def migrate_legacy_store(store_dir: Path) -> None:
    """Move ``crons.json`` from the data home into the store directory. Never raises.

    The first run adopts an old-location file as the store and writes ``MARKER`` in
    the sealed directory. From then on an old-location file is never adopted: the
    sandbox cannot write the marker, and the data home outside the store directory
    is writable from it, so a file planted there must not become a job store. It is
    moved to ``cron-history/migrated`` instead, with a warning naming the path. The
    same happens when both locations hold a store on the first run: the new one wins.

    Only the gateway or a user's own terminal can do this; inside the sandbox the
    move fails quietly, because the gateway has already done it.

    A build from before this move reads only the old location and finds no jobs.
    To go back, copy ``cron-store/crons.json`` to ``crons.json``. Coming forward again,
    a ``crons.json`` that older build wrote is kept under ``cron-history/migrated`` and
    its jobs are not merged into the store.
    """
    try:
        _move_legacy_store(store_dir)
    except Exception:  # noqa: BLE001 -- a failed move leaves both files where they were
        # Writers find out through ``writable_store_path``, which refuses while the old
        # store is unmoved or the layout is not recorded.
        logger.warning("Could not move the cron store to its new location", exc_info=True)


def _move_legacy_store(store_dir: Path) -> None:
    """The move :func:`migrate_legacy_store` describes. Raises what stopped it.

    :class:`CronStoreBusy` means only the store lock was held, and nothing moved.
    """
    legacy = store_dir / LEGACY_CRONS_FILE
    target = store_dir / _CRONS_FILE
    marker = target.parent / MARKER
    has_legacy = os.path.lexists(legacy)
    if not has_legacy:
        if marker.exists():
            return
        # Nothing to move: record the layout without the store lock, so a first write
        # on a fresh home is not held up by a lock another process holds.
        platform_compat.make_owner_only_dir(target.parent, parents=False)
        atomic_write(marker, "1\n")
        return
    with cron_store_lock(store_dir):
        platform_compat.make_owner_only_dir(target.parent, parents=False)
        has_legacy = os.path.lexists(legacy)
        marked = marker.exists()
        if (
            has_legacy
            and not marked
            and not os.path.lexists(target)
            and _adopt_legacy(legacy, target, store_dir, marker)
        ):
            logger.info("Moved the cron store to %s", target)
            return
        elif has_legacy:
            kept = _retired_name(store_dir)
            replace_with_retry(legacy, kept)
            logger.warning(
                "Ignored a cron store at the old location beside %s; kept it as %s",
                target,
                kept,
            )
        if not marked:
            atomic_write(marker, "1\n")


def _retired_name(store_dir: Path) -> Path:
    """A name under ``cron-history/migrated`` that no earlier retired copy holds.

    Called under the store lock, which every retirement takes, so a name found free here
    stays free until the rename that uses it.
    """
    folder = store_dir / "cron-history" / "migrated"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    kept = folder / f"{LEGACY_CRONS_FILE}.{stamp}"
    suffix = 1
    while os.path.lexists(kept):
        kept = folder / f"{LEGACY_CRONS_FILE}.{stamp}-{suffix}"
        suffix += 1
    return kept


def _adopt_legacy(legacy: Path, target: Path, store_dir: Path, marker: Path) -> bool:
    """Make *legacy* the store at *target* and record the layout; False when refused.

    A regular file is renamed. A link, or anything else that is not a regular file, is
    never moved as a link, because a relative target would then resolve from the new
    directory and point at nothing. Its contents are written as a regular file and the
    link is retired. A link that leaves the data home is refused.

    The adoption counts only once *marker* is published: if that write fails the store
    goes back to the old location (a renamed file is renamed back, a copied link's copy
    is removed and the link kept) and the error propagates, so nothing reports a move
    that left no recorded layout.
    """
    if not legacy.is_symlink() and legacy.is_file():
        replace_with_retry(legacy, target)
        try:
            atomic_write(marker, "1\n")
        except BaseException:
            replace_with_retry(target, legacy)
            raise
        return True
    # A target that cannot be resolved or read RAISES: the caller's handler then leaves the
    # link and the layout as they were, so the jobs come back once the target is readable.
    # Only a target that is positively not a store in the data home is refused.
    resolved = legacy.resolve(strict=True)
    if not resolved.is_relative_to(store_dir.resolve()) or not resolved.is_file():
        logger.warning("Not adopting %s: it does not lead to a file in the data home", legacy)
        return False
    text = resolved.read_text(encoding="utf-8")
    atomic_write(target, text, fsync=True)
    try:
        atomic_write(marker, "1\n")
    except BaseException:
        target.unlink()
        raise
    legacy.unlink()
    return True


def settle_layout(store_dir: Path) -> None:
    """Record the new layout on a home that has no old-location store.

    Run from the trusted side when the sandbox's store directory is made, so the layout is
    decided before any sandboxed process runs. From then on an old-location file is set
    aside by the move and never taken as the store. A home that still holds an old-location
    store is left alone: its move adopts it.

    Raises :class:`OSError` when the marker cannot be written on a home with no old store:
    the caller refuses the launch rather than run a sandbox with the layout undecided.
    """
    marker = (store_dir / _CRONS_FILE).parent / MARKER
    if os.path.lexists(store_dir / LEGACY_CRONS_FILE) or marker.exists():
        return
    if marker.parent.is_dir():
        atomic_write(marker, "1\n")


def sandbox_store_refusal(command: str, remedy: str) -> str | None:
    """The refusal a CLI command prints before it changes anything, or ``None``.

    The store directory is read-only to every sandboxed process, so a command that
    writes it from inside the sandbox cannot succeed. Naming that up front, before any
    other state moves, beats a read-only error raised halfway through.
    """
    from kiro_crew import sandbox_launch_mark

    if not sandbox_launch_mark.launched_in_sandbox():
        return None
    return (
        f"Error: `{command}` cannot run inside the agent sandbox, where the cron store "
        f"is read-only. {remedy}"
    )


def store_path(store_dir: Path) -> Path:
    """The file a READER of the cron store under *store_dir* opens. Writes nothing.

    The old location only while the move has not run yet (no marker) and the new
    one holds nothing, so ``kirocrew doctor`` and the other readers still see the
    jobs of a home the gateway has not started on since the move.
    """
    target = store_dir / _CRONS_FILE
    legacy = store_dir / LEGACY_CRONS_FILE
    if not target.parent.joinpath(MARKER).exists() and not os.path.lexists(target):
        if os.path.lexists(legacy):
            return legacy
    return target


class CronStoreMigrationError(RuntimeError):
    """The old-location store could not be moved, so the new path must not be written."""


def store_unmoved(store_dir: Path) -> bool:
    """Whether an old-location store still waits to be moved, so the new path is not yet the store."""
    legacy = store_dir / LEGACY_CRONS_FILE
    return (
        os.path.lexists(legacy) and not (store_dir / _CRONS_FILE).parent.joinpath(MARKER).exists()
    )


def unmoved_store_refusal(store_dir: Path) -> str | None:
    """Why a restore or import must not install a cron store here, or ``None``.

    A store installed beside an unmoved old-location one would be kept by the next move
    and the original jobs set aside.
    """
    if not store_unmoved(store_dir):
        return None
    return (
        f"the cron store at {store_dir / LEGACY_CRONS_FILE} could not be moved to "
        f"{store_dir / _CRONS_FILE} (the store lock may be held), so nothing was changed. "
        "Retry once the store is not in use."
    )


def component_source(home: Path, name: str) -> str:
    """The data-home-relative name to READ for the component file *name*.

    The cron store's component name is its new path, but a home whose move failed
    still holds the jobs at the old one, and a backup must carry them from there.
    """
    if name == _CRONS_FILE:
        return store_path(home).relative_to(home).as_posix()
    return name


def writable_store_path(store_dir: Path) -> Path:
    """The cron store file under *store_dir* for a WRITER, after the one-time move.

    Raises :class:`CronStoreMigrationError` when an old-location store is still waiting
    to be moved. A writer handed the new path then would save an empty store beside the
    real jobs, and the next move would keep that one and set the real jobs aside.
    Readers use :func:`store_path`, which still finds the jobs in that state.

    Raises :class:`CronStoreBusy` instead when the move waited on a held store lock and
    nothing else stopped it, so a caller treats it like any other busy store and retries.
    """
    try:
        _move_legacy_store(store_dir)
    except CronStoreBusy:
        raise
    except Exception:  # noqa: BLE001 -- refused below, after the state is re-read
        logger.warning("Could not move the cron store to its new location", exc_info=True)
    legacy = store_dir / LEGACY_CRONS_FILE
    if store_unmoved(store_dir):
        raise CronStoreMigrationError(
            f"the cron store at {legacy} could not be moved to {store_dir / _CRONS_FILE} "
            "(see the log); nothing was written. Retry once the store is not in use."
        )
    if not (store_dir / _CRONS_FILE).parent.joinpath(MARKER).exists():
        raise CronStoreMigrationError(
            f"the cron store layout could not be recorded in {store_dir / _CRONS_FILE} "
            "(see the log); nothing was written. Retry once the data home is writable."
        )
    return store_dir / _CRONS_FILE
