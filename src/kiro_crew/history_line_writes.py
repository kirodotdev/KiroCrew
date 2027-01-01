"""The writes this process made to a transcript's first line alone.

Such a write (a memory pass claiming, renewing or dropping its lease, or marking how far
it read) copies the rows unchanged into a new file. The chat's next save compares the file
with the one it wrote itself, and without this record it takes the new one for another
writer's and writes the whole conversation again.

Both sides hold the transcript's lock. A record that is missing or does not match
the file only costs that whole write.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path

#: ``(st_ino, st_dev, st_mtime_ns, st_size)``.
FileIdentity = tuple[int, int, int, int]

#: Files remembered, and writes in a row to one of them. Proposal: a pass writes the line
#: twice and once more every five minutes; past either count a save writes the whole file.
_MAX_FILES = 256
_MAX_STEPS = 64

#: Per path: the files that held these same rows, oldest first, and the file that holds
#: them now. Not its first line, which can carry a long queue of prompts: a save reads it.
_writes: dict[str, tuple[tuple[FileIdentity, ...], FileIdentity]] = {}
_lock = threading.Lock()


def file_identity(path: Path) -> FileIdentity | None:
    """What tells *path*'s current file from any other, or None when it cannot be read."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_ino, st.st_dev, st.st_mtime_ns, st.st_size)


def note(path: Path, before: FileIdentity | None, after: FileIdentity | None) -> None:
    """Record that *after* holds the rows of *before* under another first line."""
    with _lock:  # the transcript's lock covers one path, not the others
        known = _writes.pop(str(path), None)
        if before is None or after is None:
            return
        earlier = known[0] if known is not None and known[1] == before else ()
        _writes[str(path)] = ((*earlier, before)[-_MAX_STEPS:], after)
        while len(_writes) > _MAX_FILES:
            del _writes[next(iter(_writes))]


def forget(path: Path) -> None:
    """Drop what is remembered of *path*, a transcript that was deleted."""
    with _lock:
        _writes.pop(str(path), None)


def since(path: Path, identity: FileIdentity) -> tuple[FileIdentity, str] | None:
    """The file and first line *path* has now, if only its line changed since *identity*."""
    known = _writes.get(str(path))
    if known is None or identity not in known[0] or file_identity(path) != known[1]:
        return None
    try:
        with open(path, "rb") as handle:
            line = handle.readline().decode("utf-8")
    except (OSError, ValueError):
        return None
    return known[1], line
