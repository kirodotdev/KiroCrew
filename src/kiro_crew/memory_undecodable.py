"""The global store's markdown memory files whose bytes are not valid UTF-8.

Every reader of the markdown memory skips such a file and goes on: the context
build leaves the preferences or projects section out, the activity index drops a
history day, and the index rebuild leaves the file unindexed. Each writes only a
log warning. This module answers which files those are, so the Memory page can
name them and say how to fix them (``/api/memory/stats``'s ``undecodable_files``
and ``undecodable_files_more``).

The folder is admitted the way the store admits it before it reads anything:
:meth:`kiro_crew.memory_files.LocalMemoryFiles._read_root_guard`. A folder that
gate refuses (a linked workspace, memory folder or history folder, an untrusted
UNC workspace) has no file the store reads, so none is named. Each file is then
refused when it is a link or junction, before anything follows it, as the store's
guarded read refuses it: a link to a damaged file inside the memory folder stays
unread after its target is re-saved, so naming it would give the wrong fix. The
bytes are read the way the store's own guarded reader reads them:
:func:`kiro_crew.hooks.safe_read_file_bytes_nolink` confined to the memory
folder. A file that reader refuses (a hardlink, a special file, one over its size
cap) is a different problem, which the reader already audits, and is not named
here. Only a file that reads and then fails a strict UTF-8 decode is.

The open Memory page asks for the stats on every refresh, every 30 seconds, so the
verdict of each file whose bytes were read is kept with its ``lstat`` signature
(device, inode, size, modification and change times, link count), for at most
:data:`MAX_KEPT_VERDICTS` files, and a file whose signature has not moved is not
read again. A read that fails keeps no verdict, so the next scan reads the file
again. Only where ``st_ctime`` is the inode change time, which every write moves,
are verdicts kept: on Windows it is the creation time, and an edit that keeps the
length and restores the modification time would leave a stale verdict, so there
every scan reads every file. Timestamps are coarse (HFS+ keeps whole seconds, FAT
2 s), so a write in the same tick as the read leaves the signature as it was: a
file changed less than :data:`_SETTLE_NS` before its read keeps no verdict. A
write the signature still misses (a network share whose clock runs behind, a file
system that moves no change time) is bounded too: a kept verdict answers unread
for at most :data:`MAX_VERDICT_AGE_SECS`. The history folder is listed as a
stream: the scan holds the first :data:`MAX_UNDECODABLE_NAMES` damaged names in
name order and counts the rest, never the whole listing. A memory folder that
cannot be inspected names nothing, and a history folder that cannot be listed
keeps the documents already found: an I/O error never fails the stats answer.
"""

from __future__ import annotations

import bisect
import fnmatch
import logging
import os
import threading
import time
from pathlib import Path
from typing import NamedTuple

from kiro_crew.hooks import FileTooLargeError, safe_read_file_bytes_nolink
from kiro_crew.memory import HISTORY_DIR_NAME, PREFERENCES_FILE, PROJECTS_FILE, memory_dir
from kiro_crew.platform_compat import IS_WINDOWS, is_link_or_junction

logger = logging.getLogger(__name__)

#: How many file names one answer carries. The history folder is agent-writable,
#: so the count of damaged day files has no bound of its own; the answer names the
#: first ones and counts the rest in ``more``.
MAX_UNDECODABLE_NAMES = 20

#: How many files' verdicts a scan keeps for the next one. History is pruned to a
#: year by default, so this covers the two documents and nearly three years of day
#: files; a file past it is read again on each scan rather than held.
MAX_KEPT_VERDICTS = 1024

#: The longest a kept verdict answers unread, in seconds: the bound on a stale notice
#: when a write leaves the signature as it was. The open page asks every 30 s, so
#: each file is read at most once in ten asks.
MAX_VERDICT_AGE_SECS = 300.0

#: Least age, by the wall clock, of a file's last change for its verdict to be kept.
#: A write in the same timestamp tick as the read leaves the signature unchanged. FAT
#: keeps a 2 s tick and HFS+ a 1 s tick; ext4's follows the kernel's coarse clock.
_SETTLE_NS = 2 * 10**9

#: ``(root, path)`` -> (the file's ``lstat`` signature, whether it was not UTF-8, the
#: monotonic time its bytes were read).
_Verdicts = dict[tuple[str, str], tuple[tuple[int, ...], bool, float]]
#: The verdicts of the last scan, rebuilt from the files that scan read, so it holds
#: at most :data:`MAX_KEPT_VERDICTS` entries, each for a memory file there is now.
_verdict_cache: _Verdicts = {}
#: One scan at a time: a second request waits and then reads the kept verdicts.
_SCAN_LOCK = threading.Lock()
#: Whether the signature notices every write. ``st_ctime`` is the inode change
#: time on POSIX, but the creation time on Windows, where no verdict is kept.
_KEEPS_VERDICTS = not IS_WINDOWS


class UndecodableMemoryFiles(NamedTuple):
    """Which memory files are not valid UTF-8, named up to the cap and counted past it."""

    #: Names relative to the memory folder, at most :data:`MAX_UNDECODABLE_NAMES`.
    names: list[str]
    #: How many more files are not valid UTF-8 than ``names`` holds.
    more: int


def _root_admitted(root: Path) -> bool:
    """True when the store's own root gate admits a read under *root*.

    The default store's roots, built the way ``MemoryStore`` builds them. A store
    served by another file provider has no local files to probe, so it is not
    admitted; nor is one whose gate raises (memory still being restored).
    """
    from kiro_crew.memory_files import LocalMemoryFiles, memory_files_for
    from kiro_crew.platform.interfaces import MemoryRoots

    roots = MemoryRoots(workspace=root.parent, memory_dir=root, history_dir=root / HISTORY_DIR_NAME)
    try:
        files = memory_files_for(roots)
        return isinstance(files, LocalMemoryFiles) and files._read_root_guard()
    except Exception:  # noqa: BLE001 - a folder the store cannot read has nothing to name
        logger.debug("memory folder not admitted for the UTF-8 probe", exc_info=True)
        return False


def _signature(st: os.stat_result) -> tuple[int, ...]:
    """What changes when a file's bytes or link count change."""
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_nlink)


def _wall_ns() -> int:
    """The wall clock :data:`_SETTLE_NS` is measured on.

    Read through the module's ``time`` at each call, so a test that replaces that
    name moves this clock too.
    """
    return time.time_ns()


def _settled(signature: tuple[int, ...], read_at_ns: int) -> bool:
    """True when both times in *signature* lie :data:`_SETTLE_NS` before *read_at_ns*.

    Then any later write lands in a later timestamp tick and moves the signature.
    """
    return max(signature[3], signature[4]) <= read_at_ns - _SETTLE_NS


def _read_undecodable(path: Path, root: Path) -> bool | None:
    """Whether *path*'s bytes, read through the guarded reader, are not UTF-8 text.

    None when no bytes were read: the reader refused the file or the read failed.
    """
    try:
        data = safe_read_file_bytes_nolink(str(path), within_root=str(root))
    except (FileTooLargeError, OSError):
        return None
    if data is None:
        return None
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return True
    return False


def _undecodable(path: Path, root: Path, seen: _Verdicts) -> bool:
    """True when *path* is a lone regular file whose bytes are not UTF-8 text.

    A link or junction is refused first, by ``lstat``, as the store refuses it. A
    file whose signature matches the kept one answers the kept verdict unread, until
    that verdict is :data:`MAX_VERDICT_AGE_SECS` old. *seen* collects this scan's
    verdicts, only those from bytes actually read and at most
    :data:`MAX_KEPT_VERDICTS` of them, and none for a file changed within
    :data:`_SETTLE_NS` of its read or where the signature does not notice every
    write (:data:`_KEEPS_VERDICTS`).
    """
    if is_link_or_junction(path):
        return False
    try:
        signature = _signature(os.lstat(path))
    except OSError:
        return False
    key = (str(root), str(path))
    kept = _verdict_cache.get(key)
    now = time.monotonic()
    if kept is not None and kept[0] == signature and now - kept[2] < MAX_VERDICT_AGE_SECS:
        verdict: bool | None = kept[1]
        read_at, keep = kept[2], True
    else:
        read_at, keep = now, _settled(signature, _wall_ns())
        verdict = _read_undecodable(path, root)
    if verdict is None:
        return False
    if _KEEPS_VERDICTS and keep and len(seen) < MAX_KEPT_VERDICTS:
        seen[key] = (signature, verdict, read_at)
    return verdict


def _damaged_history_days(
    history: Path, root: Path, seen: _Verdicts, room: int
) -> tuple[list[Path], int]:
    """The first *room* damaged ``*.md`` files of *history* in name order, and how
    many damaged files there are in all.

    The folder is listed as a stream, so the scan holds at most *room* paths
    whatever the folder holds. A folder that is missing or cannot be listed answers
    nothing.
    """
    first: list[Path] = []
    damaged = 0
    try:
        if not history.is_dir():
            return [], 0
        with os.scandir(history) as entries:
            for entry in entries:
                if not fnmatch.fnmatch(entry.name, "*.md"):
                    continue
                path = history / entry.name
                if not _undecodable(path, root, seen):
                    continue
                damaged += 1
                bisect.insort(first, path)
                if len(first) > room:
                    first.pop()
    except OSError:
        logger.warning(
            "memory history folder could not be listed for the UTF-8 probe", exc_info=True
        )
        return [], 0
    return first, damaged


def undecodable_memory_files(root: Path | None = None) -> UndecodableMemoryFiles:
    """The files in the memory folder that are not valid UTF-8.

    *root* is the memory folder, the global store's by default. ``names`` lists
    ``preferences.md`` and ``projects.md`` first, then ``history/<day>.md`` in name
    order, with ``/`` as the separator on every platform, and holds at most
    :data:`MAX_UNDECODABLE_NAMES` names; ``more`` counts the ones past that. A
    missing folder or file is not damaged. A folder the store's root gate refuses
    answers nothing: the store reads no file under it. A history folder that cannot
    be listed adds nothing to the documents already found.
    """
    root = memory_dir() if root is None else root
    try:
        usable = _root_admitted(root) and root.is_dir()
    except OSError:
        logger.warning("memory folder could not be inspected for the UTF-8 probe", exc_info=True)
        usable = False
    if not usable:
        return UndecodableMemoryFiles([], 0)
    with _SCAN_LOCK:
        seen: _Verdicts = {}
        found = [
            name
            for name in (PREFERENCES_FILE, PROJECTS_FILE)
            if _undecodable(root / name, root, seen)
        ]
        days, damaged = _damaged_history_days(
            root / HISTORY_DIR_NAME, root, seen, MAX_UNDECODABLE_NAMES - len(found)
        )
        found.extend(f"{HISTORY_DIR_NAME}/{path.name}" for path in days)
        more = damaged - len(days)
        _verdict_cache.clear()
        _verdict_cache.update(seen)
    return UndecodableMemoryFiles(found, more)
