"""Restore the core files of one data-home directory through pinned descriptors.

Split from :mod:`kiro_crew.snapshot_restore`, which imports every name here back:
``_backup_and_copy`` calls :func:`_restore_files_at` once per directory that holds
core files (the data home itself, and ``cron-store`` for the cron store).
"""

from __future__ import annotations

import functools
import os
import stat as _stat
from pathlib import Path
from typing import Callable

from kiro_crew import pinned_fs
from kiro_crew.config import loosening_provenance
from kiro_crew.settings_swap import NEVER_ABSENT, install_settings_file

#: Settings documents whose own writers create them owner-only. The config overlay can
#: hold channel tokens and an MCP server's ``env`` and ``headers`` in ``mcp.json`` hold
#: credentials, so a restored copy must not inherit a looser directory ACL on Windows,
#: or the umask default on POSIX, from the copy that installed it.
_OWNER_ONLY_SETTINGS_FILES = frozenset(
    {"config.json", "config.local.json", "ui-prefs.json", "mcp.json"}
)


def _endorse_restored(live: Path, read: Callable[[], bytes]) -> None:
    """Endorse the archive bytes just installed at *live* when it is a sealed keystone file.

    A restore is the owner's own write, so the restored ``config.json`` /
    ``config.local.json`` takes effect instead of being held as pending behind the
    endorsed copy of the file it replaced (``config.loosening_provenance``). *read* reads
    the SOURCE, never the installed destination. Anything else is left alone, unread.
    """
    if loosening_provenance.leaf_for(live) is not None:
        loosening_provenance.endorse_installed(live, read())


def _read_at(dir_fd: int | None, name: str) -> bytes:
    """The bytes of regular file *name* under the pinned *dir_fd*, never following a link.

    A file with a second name is refused, as the copy of every other core file refuses it.
    """
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(name, flags | getattr(os, "O_BINARY", 0), dir_fd=dir_fd)
    with os.fdopen(fd, "rb") as handle:
        found = os.fstat(fd)
        if not _stat.S_ISREG(found.st_mode) or found.st_nlink != 1:
            raise pinned_fs.PinnedPathRefusal(
                f"refusing to restore {os.path.basename(name)!r}: the backup's copy is not a "
                "plain file of its own."
            )
        return handle.read()


def _restore_files_at(
    mc: Path,
    snap: Path,
    component: str,
    fds: tuple[int, int, int],
    names: list[tuple[str, str]],
    installed: set[str] | None,
    sidecars: Callable[[str], tuple[str, ...]],
    fill_only: frozenset[str] = frozenset(),
) -> None:
    """The pinned half of :func:`_backup_and_copy` for the files of one directory.

    *fds* are the snapshot, data-home and backup descriptors of that directory; each
    entry of *names* is ``(path relative to the data home, name in that directory)``.
    *sidecars* names the files that move aside with one (a database's ``-wal``); the
    caller passes its own, so a patch of it there reaches this loop too. A name in
    *fill_only* is only created: a file found there is left alone, never moved aside.
    """
    src_fd, dst_fd, backup_fd = fds
    for f, name in names:
        live = mc / f
        # Checked BEFORE the live file is touched: the archive is untrusted, and
        # finding a FIFO or directory only after the move would leave nothing
        # restored, reported as success. Asked through src_fd so a snapshot
        # root swapped after pinning cannot redirect the check.
        if not pinned_fs.is_regular_at(src_fd, name):
            continue
        fill = f in fill_only
        if fill and pinned_fs.stat_at(dst_fd, name) is not None:
            continue  # saved since the keep check: kept, not moved aside, not in the ledger
        if f in NEVER_ABSENT:
            install_settings_file(
                live,
                Path(name),
                _read_at(src_fd, name),
                fds=(dst_fd, backup_fd),
                fill=fill,
                reached=functools.partial((set() if installed is None else installed).add, f),
            )
            continue
        # Same point as the fallback branch: past the skip, so this file is
        # about to be mutated and is recorded BEFORE the move. A file the
        # bundle does not carry never reaches here, so recovery correctly reads
        # it as never touched and leaves it alone.
        if installed is not None:
            installed.add(f)
        # A symlink at a core file's name is MOVED aside (the link, never its
        # target), not skipped: skipping would let the copy write through it,
        # or leave the archive's file unrestored. os.rename through both pinned
        # descriptors cannot be redirected by a swapped ancestor, and is atomic.
        live_st = None if fill else pinned_fs.stat_at(dst_fd, name)
        try:
            if live_st is not None and _stat.S_ISLNK(live_st.st_mode):
                print(f"⚠️  Moving symlinked core file aside during backup: {live}")
                os.rename(name, name, src_dir_fd=dst_fd, dst_dir_fd=backup_fd)
            elif live_st is not None and _stat.S_ISREG(live_st.st_mode):
                os.rename(name, name, src_dir_fd=dst_fd, dst_dir_fd=backup_fd)
        except OSError:
            # As in the by-name branch: nothing moved, so the name is not reached.
            if installed is not None:
                installed.discard(f)
            raise
        for side in sidecars(name):
            if pinned_fs.stat_at(dst_fd, side) is not None:
                os.rename(side, side, src_dir_fd=dst_fd, dst_dir_fd=backup_fd)
        try:
            copied = pinned_fs.copy_file_pinned(
                str(snap / f),
                dir_fd=src_fd,
                name=name,
                dst_dir_fd=dst_fd,
                dst_name=name,
                # Owner-only applied through the destination DESCRIPTOR in the
                # same call: a by-name lockdown could chmod a swapped-in link's
                # target, and the archive's own mode is untrusted (a tarball
                # can record 0o777 on telemetry_salt).
                force_mode=(
                    0o600 if component == "security" or f in _OWNER_ONLY_SETTINGS_FILES else None
                ),
                # The live file is already moved aside, so a skip here would
                # lose it AND never write the archive's version.
                on_skip=pinned_fs.fatal_skip_reporter(f"restore of {f!r}"),
            )
        except FileExistsError as exc:
            if fill:
                # Created by someone else after the check above: theirs stays, nothing of
                # ours was written, so recovery must not treat the name as reached.
                if installed is not None:
                    installed.discard(f)
                continue
            raise pinned_fs.PinnedPathRefusal(
                f"refusing to restore {f!r}: something still occupies that "
                "name in the data home after the backup pass, so it is a "
                "hardlink alias or a name this restore could not move "
                "aside. Writing to it could follow whatever it points at. "
                "Remove it and re-run."
            ) from exc
        if copied and component == "security":
            # Nothing to re-apply: force_mode above already set owner-only
            # through the descriptor. On Windows the by-name branch still
            # needs restrict_to_owner for its DACL, which is why that call
            # survives there and not here.
            pass
        if copied:
            _endorse_restored(live, functools.partial(_read_at, src_fd, name))
