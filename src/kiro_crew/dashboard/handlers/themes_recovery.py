"""The per-slug install lock, and resolving what a promotion cut short left behind.

A promotion journals the backup the old pack was renamed to and the old pack
directory's identity; ``_recover_stashed_record_locked`` reads that journal under
the slug's lock and puts the pack and its source record back, or settles them
for the pack that landed. ``_read_record_recovering`` runs it for the readers
that do not hold the lock.

Served through :mod:`kiro_crew.dashboard.handlers.themes`, which callers and
tests import and patch; this module never imports it.
"""

from __future__ import annotations

import logging
import os
import stat
import threading
from pathlib import Path
from typing import Any

from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.dashboard import theme_sources
from kiro_crew.dashboard.theme_validate import _installed_theme_dir, _themes_dir
from kiro_crew.platform_compat import birth_time, lstat_is_name_surrogate, rmtree_force

logger = logging.getLogger("kiro_crew.dashboard.handlers.themes")


# Concurrent installs of the SAME slug must not clobber each other's staging
# or backup trees (_do_install runs in executor threads, so these are
# threading locks, not asyncio locks). Unique per-attempt dir names plus a
# per-slug lock around the stage+swap make re-install safe under races.
_THEME_INSTALL_LOCKS: dict[str, threading.Lock] = {}  # process-cache-ok: per-slug locks
_THEME_INSTALL_LOCKS_GUARD = threading.Lock()


def _theme_install_lock(slug: str) -> threading.Lock:
    with _THEME_INSTALL_LOCKS_GUARD:
        return _THEME_INSTALL_LOCKS.setdefault(slug, threading.Lock())


def _dir_identity(path: Path) -> tuple[str, list[int] | None]:
    """What *path* itself holds, for the promotion journal and its recovery.

    ``("dir", [st_dev, st_ino, birth])`` for a directory of its own: on Windows
    the volume serial and the file id ``os.stat`` reports, and ``birth`` its
    creation time in microseconds (:func:`platform_compat.birth_time`, ``statx``
    on Linux), which a rename keeps and a new directory that reuses a freed inode
    number does not share; ``[st_dev, st_ino]`` alone when no creation time could
    be read. ``("dir", None)`` for a directory whose ``st_ino`` is 0, which names
    nothing; ``("other", None)`` for a link, a Windows junction or anything not a
    directory; ``("missing", None)``; ``("error", None)`` when it could not be
    read, which proves nothing. No link is followed.
    """
    try:
        info = os.stat(path, follow_symlinks=False)
    except FileNotFoundError:
        return "missing", None
    except OSError:
        return "error", None
    if not stat.S_ISDIR(info.st_mode) or lstat_is_name_surrogate(info):
        return "other", None
    if info.st_ino == 0:
        return "dir", None
    born = birth_time(info, path=str(path))
    if born is None:
        return "dir", [info.st_dev, info.st_ino]
    return "dir", [info.st_dev, info.st_ino, round(born * 1_000_000)]


def _same_dir(seen: list[int] | None, recorded: list[int] | None) -> str:
    """Whether identity *seen* is the directory *recorded*: ``"yes"``, ``"no"`` or
    ``"unknown"``.

    Device and inode decide; the creation time is compared only when both sides
    have one. The journal's *recorded* identity is fixed for its life, so only this
    read can be the transient one: *seen* without a creation time the journal has
    (a failed ``statx``) is ``"unknown"``, to try again; a journal written without
    one is compared by device and inode alone, all it could know. No identity on
    either side is ``"unknown"`` too.
    """
    if seen is None or recorded is None:
        return "unknown"
    if seen[:2] != recorded[:2]:
        return "no"
    if len(seen) != len(recorded):
        return "unknown" if len(seen) < len(recorded) else "yes"
    return "yes" if seen == recorded else "no"


def _recover_stashed_record_locked(slug: str) -> str:
    """Resolve what a promotion of *slug* left behind (the caller holds its lock).

    ``"restored"``, ``"discarded"``, ``"none"`` or ``"inconclusive"``. The
    promotion journal names the backup the old pack was renamed to and the old
    pack directory's identity:

    - nothing is at the slug and the journal's backup is a directory: the swap
      stopped between its two renames, so the backup is renamed back by its name
      (only the swap's own ``.<slug>.old-<12 hex>`` can be named), whatever its
      identity, and the theme is listed again;
    - the directory at the slug has the journal's identity: the set-aside record
      is renamed back;
    - another directory is at the slug: a new pack landed, so the set-aside
      record is removed, and so is the backup (the displaced old pack, which the
      swap would have deleted) once the journal's identity proves it that
      directory.

    Identity decides only the record. A journal with no identity, an unproven
    journal, or none at all, proves no directory, so the set-aside record is
    removed and the pack stays unrecorded, never mis-recorded.
    ``"inconclusive"``, with every file left for a later attempt: something could
    not be read, moved or removed just now, an identity read gave less than the
    journal holds, or something other than a directory stands at the slug while
    the backup is still there.
    """
    journal_state, journal = theme_sources.read_swap_journal(slug)
    if journal_state == "unreadable":
        return "inconclusive"
    dest = _installed_theme_dir(slug)
    dest_state, dest_id = _dir_identity(dest)
    if dest_state == "error":
        return "inconclusive"
    original = False
    if journal is not None:
        want = journal["identity"]
        backup = _themes_dir() / journal["backup"]
        backup_state, backup_id = _dir_identity(backup)
        if backup_state == "error":
            return "inconclusive"
        if dest_state == "missing" and backup_state == "dir":
            try:
                rename_with_retry(backup, dest)
            except OSError as exc:
                logger.warning("could not put back theme %r from %s: %s", slug, backup, exc)
                return "inconclusive"
            dest_state, dest_id, backup_state = "dir", backup_id, "missing"
        if dest_state == "other" and backup_state == "dir":
            return "inconclusive"
        match = _same_dir(dest_id, want) if dest_state == "dir" else "no"
        if match == "unknown" and want is not None:
            return "inconclusive"
        if match == "no" and dest_state == "dir" and backup_state == "dir":
            # Both are directories only once a promotion has landed, so the
            # backup is its displaced old pack, which the swap deletes. Recovery
            # deletes it only once the journal proves it that directory, bound to
            # the identity just read: a directory the journal proves another (a
            # snapshot restored since) stays, and a read that proves neither
            # keeps everything for a later attempt. A removal that fails keeps
            # the journal, so a later attempt finishes it.
            backup_match = _same_dir(backup_id, want)
            if backup_match == "unknown" and want is not None:
                return "inconclusive"
            if (
                backup_match == "yes"
                and backup_id
                and not rmtree_force(backup, expect=(backup_id[0], backup_id[1]))
            ):
                return "inconclusive"
        original = match == "yes"
    outcome = theme_sources.settle_stashed_record(slug, restore=original)
    if outcome == "inconclusive":
        return outcome
    if journal_state != "none" and not theme_sources.remove_swap_journal(slug):
        return "inconclusive"
    return outcome


def _settle_leftovers_locked(slug: str) -> bool:
    """Resolve what a cut-short promotion of *slug* left, before a writer claims the slug.

    The caller holds the slug's lock. A promotion stopped between its two renames
    leaves the slug empty and its pack in the backup, so a writer that judged the
    slug free first would claim it, and recovery would later put the pack back
    beside it. ``False`` when recovery is inconclusive: the slug stays reserved for
    that recovery, and the writer refuses instead of claiming it.
    """
    if not theme_sources.has_promotion_leftovers(slug):
        return True
    return _recover_stashed_record_locked(slug) != "inconclusive"


def _read_record_recovering(slug: str, leftovers: set[str] | None = None) -> dict[str, Any] | None:
    """:func:`theme_sources.read_record`, first resolving what a crash left for *slug*.

    For the list and refresh, which do not hold the per-slug lock. Recovery runs
    only when a set-aside record or a promotion journal exists (*leftovers*, one
    listing of ``.sources/`` the list takes once, or a check of this slug), and
    takes the lock without waiting: if a promotion holds it, those files are its
    own, not a crash's, so this reads the record as it stands and leaves them.
    """
    has = (
        slug in leftovers if leftovers is not None else theme_sources.has_promotion_leftovers(slug)
    )
    if not has:
        return theme_sources.read_record(slug)
    lock = _theme_install_lock(slug)
    if not lock.acquire(blocking=False):
        return theme_sources.read_record(slug)
    try:
        _recover_stashed_record_locked(slug)
    finally:
        lock.release()
    return theme_sources.read_record(slug)
