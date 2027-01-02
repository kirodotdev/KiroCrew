"""What this process itself wrote to a transcript, for the readers that must tell it from
another writer's work.

Two of them ask, and both would otherwise go through the whole file again:

* The chat's next save compares the file with the one it wrote itself (:func:`since`). A
  memory pass that claims, renews or drops its lease, or marks how far it read, writes the
  first line alone and copies the rows unchanged into a new file. Without this record the
  save takes that file for another writer's and writes the whole conversation again.
* The row index knows where the rows of the file it scanned begin (:func:`follow`). After an
  append or a first-line write of this process those rows are all still there, moved by the
  first line's change in length, and only what follows them has to be read.

The second reader follows a *chain*. :func:`begin` starts one at the stamp of a file that is
about to be scanned. Each write this process reports (:func:`appending`, :func:`line_changed`)
takes it from the stamp right before the write to the stamp right after it, and it is worth
something only while it ends at the stamp the file has now. Every other write leaves the file
with a stamp the chain does not know:

* Another process of Kiro Crew writes under the transcript's lock, so never in the middle of
  a write of ours. Its append changes the size; all it does besides puts a new file in place,
  which has another inode.
* An editor changes the size, the mtime or the inode, and on POSIX the ctime each time.
* A write of this process that reports nothing (a rotation, a compaction, a full save, a
  repair) puts a new file in place too. It also invalidates the caches, and an invalidation
  that follows no report ends the chain (:func:`invalidated`), for a file system where a stamp
  can come back: one whose clock is coarse, or Windows, where the ctime is the creation time.

What is left is a program without the lock that changes bytes and not the size between the
two looks at the file around one write of ours, and on Windows, at any time, one that writes in
place and puts the mtime back. The row index checks the file's content again each time it has
grown by ``history_page_index.PERSIST_BYTES``, and so does a new process with its first page.

Writers and the first reader hold the transcript's lock; a page is read without it. A record
that is missing or does not match the file only costs the read it would have saved.
"""

from __future__ import annotations

import contextlib
import itertools
import os
import threading
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from kiro_crew.platform_compat import change_ns

if TYPE_CHECKING:
    from kiro_crew.history_cache import FileStamp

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


class Mark(NamedTuple):
    """A place in one chain: the file as a reader scanned it."""

    chain: int
    #: First-line writes of the chain so far, and by how many bytes they moved the rows.
    lines: int = 0
    moved: int = 0


class _Chain:
    """The reported writes to one file since a reader began to scan it."""

    __slots__ = ("appending", "mark", "reported", "stamp")

    def __init__(self, mark: Mark, stamp: FileStamp) -> None:
        self.mark = mark
        #: The file the last write left, or the one the reader began with.
        self.stamp = stamp
        #: An append is being written: the file grows before its new stamp can be told.
        self.appending = False
        #: The last write was reported, and the caches have yet to be told of it.
        self.reported = False


#: Per path, the chain of the last reader that scanned the file, least recently used first.
#: At most :data:`_MAX_FILES`; a reader whose chain went looks at the whole file once.
_chains: dict[str, _Chain] = {}
_numbers = itertools.count(1)


def file_stat(path: Path) -> os.stat_result | None:
    """What *path* is now, or None when it cannot be read: a writer's look around its write."""
    try:
        return os.stat(path)
    except OSError:
        return None


def file_stamp(st: os.stat_result) -> FileStamp:
    """The ``FileStamp`` of a file that was looked at by its path or by an open handle. Both
    give the same one while the file stays as it is."""
    return (st.st_mtime_ns, change_ns(st), st.st_size, st.st_ino, st.st_dev)


def _identity(st: os.stat_result | None) -> FileIdentity | None:
    return None if st is None else (st.st_ino, st.st_dev, st.st_mtime_ns, st.st_size)


def file_identity(path: Path) -> FileIdentity | None:
    """What tells *path*'s current file from any other, or None when it cannot be read."""
    return _identity(file_stat(path))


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


def line_changed(
    path: Path, before: os.stat_result | None, after: os.stat_result | None, moved: int
) -> None:
    """Report a write of the first line alone, which got *moved* bytes longer.

    *before* and *after* are the file right before and right after it, under the lock.
    """
    note(path, _identity(before), _identity(after))
    _report(path, before, after, grew=moved, line=True)


class Append:
    """One append: the file before it, the bytes it wrote, and the file after it."""

    __slots__ = ("after", "before", "wrote")

    def __init__(self, before: os.stat_result | None) -> None:
        self.before = before
        self.after: os.stat_result | None = None
        #: Set by the writer. None says that nobody knows, and ends the chain.
        self.wrote: int | None = None


@contextlib.contextmanager
def appending(path: Path) -> Iterator[Append]:
    """Around an append of whole lines to *path* under its lock, to report it.

    A reader may meet the new rows before the append is over, so the chain says beforehand
    that what follows the file it knows is ours. A failed append is taken back
    (``atomic_write.append_line``), so a reader that has seen it must look again.
    """
    append = Append(file_stat(path))
    with _lock:
        chain = _chains.get(str(path))
        if chain is not None:
            if append.before is not None and chain.stamp == file_stamp(append.before):
                chain.appending = True
            else:
                del _chains[str(path)]
    try:
        yield append
    except BaseException:
        with _lock:
            _chains.pop(str(path), None)
        raise
    append.after = file_stat(path)
    _report(path, append.before, append.after, grew=append.wrote, line=False)


def _report(
    path: Path,
    before: os.stat_result | None,
    after: os.stat_result | None,
    *,
    grew: int | None,
    line: bool,
) -> None:
    """Take *path*'s chain from *before* to *after*. Ends it when the write does not explain
    what is different between them: it left more out than it says, or somebody else wrote."""
    with _lock:
        chain = _chains.pop(str(path), None)
        if chain is None or before is None or after is None or grew is None:
            return
        now = file_stamp(after)
        if (
            chain.stamp == file_stamp(before)
            and after.st_size == before.st_size + grew
            and (line or (after.st_ino, after.st_dev) == (before.st_ino, before.st_dev))
        ):
            chain.stamp = now
            if line:
                number, lines, moved = chain.mark
                chain.mark = Mark(number, lines + 1, moved + grew)
        elif chain.stamp != now:  # equal: a reader has begun with the file this write left
            return
        chain.appending = False
        chain.reported = True
        _chains[str(path)] = chain


def begin(path: Path, stamp: FileStamp) -> Mark:
    """A mark for the file *path* is at *stamp*. Ask before the file is opened to be scanned:
    what is written meanwhile then comes after the mark."""
    with _lock:
        chain = _chains.pop(str(path), None)
        if chain is None or chain.stamp != stamp:
            chain = _Chain(Mark(next(_numbers)), stamp)
        _chains[str(path)] = chain
        while len(_chains) > _MAX_FILES:
            del _chains[next(iter(_chains))]
        return chain.mark


def follow(path: Path, stamp: FileStamp, mark: Mark) -> Mark | None:
    """The mark of the same scan for the file *path* is at *stamp* now.

    The rows seen at *mark* are then all in that file, moved by the difference of the two
    ``moved``, and this process appended what follows them. None when another writer may
    have been there since.
    """
    with _lock:
        chain = _chains.get(str(path))
        if chain is None or chain.mark.chain != mark.chain:
            return None
        if chain.stamp != stamp and not (
            chain.appending and chain.stamp[3:] == stamp[3:] and chain.stamp[2] <= stamp[2]
        ):
            return None
        _chains[str(path)] = _chains.pop(str(path))
        return chain.mark


def invalidated(paths: Iterable[Path]) -> None:
    """The caches over *paths* were told of a write. One that nobody reported before ends the
    chain: what it did to the rows is not known."""
    with _lock:
        for path in paths:
            chain = _chains.get(str(path))
            if chain is None:
                continue
            if chain.reported:
                chain.reported = False
            else:
                del _chains[str(path)]


def forget(path: Path) -> None:
    """Drop what is remembered of *path*, a transcript that was deleted."""
    with _lock:
        _writes.pop(str(path), None)
        _chains.pop(str(path), None)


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
