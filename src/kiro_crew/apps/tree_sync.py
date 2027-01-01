"""Put an installed or updated app's files on disk before its record names them.

A copy lives in the page cache first, and a file system may commit a new file's name
long before its bytes. A power cut in between leaves every file there and empty, the
app's own record included, so the app is gone from the list and no later start repairs it.
"""

from __future__ import annotations

import errno
import os
import stat
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from itertools import islice
from pathlib import Path

from kiro_crew.atomic_write import fsync_dir

#: Files synced at once. A journalling file system commits what is waiting together, so
#: a few hundred small files cost a fraction of one-by-one syncs.
_WORKERS = 8
#: Entries handed to the workers at a time, so a huge tree is never listed in memory.
_BATCH = 256

#: What a file system without ``fsync`` (some network and FUSE mounts) answers, as
#: ``fsync_dir`` allows for folders. A disk that failed answers something else (``EIO``).
_UNSUPPORTED = frozenset(
    getattr(errno, name, errno.EINVAL) for name in ("EINVAL", "ENOTSUP", "EOPNOTSUPP", "ENOSYS")
)

_Job = tuple[Callable[[str], None], str]


def _open_for_sync(path: str) -> int:
    # Windows flushes only a handle opened for writing. Asked of the running system at
    # each call, never of a flag copied when this module was first imported.
    windows = os.name == "nt"
    flags = os.O_RDWR if windows else os.O_RDONLY
    for name in ("O_BINARY", "O_NOFOLLOW", "O_NONBLOCK"):
        flags |= getattr(os, name, 0)
    try:
        return os.open(path, flags)
    except PermissionError:
        mode = os.lstat(path).st_mode
        if not windows or mode & stat.S_IWRITE:
            raise
    # The copy keeps a read-only attribute, which refuses the writing handle.
    os.chmod(path, mode | stat.S_IWRITE)
    try:
        return os.open(path, flags)
    finally:
        os.chmod(path, mode)


def _sync_file(path: str) -> None:
    fd = _open_for_sync(path)
    try:
        os.fsync(fd)
    except OSError as exc:
        if exc.errno not in _UNSUPPORTED:
            raise
    finally:
        os.close(fd)


def _jobs(folder: str) -> Iterator[_Job]:
    """One sync per file and folder under *folder*, itself included; links are skipped."""
    with os.scandir(folder) as entries:
        for entry in entries:
            if entry.is_dir(follow_symlinks=False):
                yield from _jobs(entry.path)
            elif entry.is_file(follow_symlinks=False):
                yield _sync_file, entry.path
    yield fsync_dir, folder


def sync_tree(root: Path, before_batch: Callable[[], None] | None = None) -> None:
    """Sync every file and folder under *root*, and the entry that names *root*.

    Links are left alone: their target is text in the folder entry. Blocking. Raises
    ``OSError`` when the disk refuses a write or no worker can start, before the caller
    records the app. *before_batch* runs before each batch and once at the end; what it
    raises stops the sync.
    """
    jobs = _jobs(str(root))
    try:
        with ThreadPoolExecutor(max_workers=_WORKERS, thread_name_prefix="app-tree-sync") as pool:
            while batch := list(islice(jobs, _BATCH)):
                if before_batch is not None:
                    before_batch()
                for _ in pool.map(lambda job: job[0](job[1]), batch):
                    pass
    except RuntimeError as exc:
        raise OSError(f"cannot sync the app files to disk: {exc}") from exc
    fsync_dir(root.parent)
    if before_batch is not None:
        before_batch()


def sync_record(path: Path) -> None:
    """Sync the record at *path*, its folder, and the entry that names the folder.

    The first record of a kind creates its folder.
    """
    _sync_file(str(path))
    fsync_dir(path.parent)
    fsync_dir(path.parent.parent)
