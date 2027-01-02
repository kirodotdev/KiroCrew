"""What was parsed from a file, kept while the file is the same one.

A list that shows a field or two of several hundred files would open and parse every one of
them for each answer it builds, although a change touches one. :class:`ParsedFiles` keeps
each file's parsed value under the file's stamp, so a build reads only what changed.

**Why an equal stamp proves the same content.** The stamp is the device, the inode, the size
and both times of the followed file. Every write and every replacement moves the change time
or the inode, and no POSIX call sets a change time back. A second write in the same clock
tick leaves the stamp equal, so a value is kept only when the file had been left alone for
``read_facts.SETTLE_NS`` before it was read. The stamp of the descriptor that was read must
equal the caller's, so a value is never filed under a file it did not come from.

On Windows ``st_ctime_ns`` is the creation time, so a rewrite that restores the size and the
modification time is not seen. So a value has the age of its reading there, which it passes on
to the facts of the build that uses it, and a build reads the file again once the value is
:func:`~kiro_crew.dashboard.read_facts.half_used`.

**Only for a value the file's bytes alone decide.** Whether a caller may read the file is
asked by the caller before every call, so a kept value is never the reason somebody gets one.

Up to *max_bytes* are kept; the least recently used value goes first.
"""

from __future__ import annotations

import os
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any, BinaryIO, Generic, NamedTuple, TypeVar
from weakref import WeakSet

from kiro_crew import platform_compat
from kiro_crew.dashboard import read_facts
from kiro_crew.history_cache import retained_bytes

#: About what one entry holds beside its path and its value.
_ENTRY_BYTES = 400

_T = TypeVar("_T")


def _stamp(st: os.stat_result) -> tuple[int, ...]:
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, platform_compat.change_ns(st))


class _Entry(NamedTuple):
    stamp: tuple[int, ...]
    read_at: float
    weight: int
    value: Any


class ParsedFiles(Generic[_T]):
    """Parsed values by resolved path. Any thread may call it."""

    def __init__(self, *, max_bytes: int) -> None:
        self._max_bytes = max_bytes
        self._kept: OrderedDict[str, _Entry] = OrderedDict()
        self._held = 0
        self._lock = threading.Lock()
        _MADE.add(self)

    def read(
        self,
        path: str,
        seen: os.stat_result,
        parse: Callable[[BinaryIO], _T],
        facts: read_facts.ReadFacts | None = None,
    ) -> _T:
        """``parse`` of the open file *path*, or its value from the last time.

        *seen* is the caller's own ``os.stat`` of the file. *facts* are those of the build
        that uses the value: they become as old as its reading. Raises what opening and
        reading raise, and keeps nothing then; for such a build no stamp shows when the file
        can be read again (``ReadFacts.unprovable``).
        """
        stamp = _stamp(seen)
        with self._lock:
            entry = self._kept.get(path)
            if entry is not None and entry.stamp == stamp:
                if not read_facts.half_used(entry.read_at):
                    self._kept.move_to_end(path)
                    if facts is not None:
                        facts.as_old_as(entry.read_at)
                    return entry.value
        read_at, began_ns = time.monotonic(), time.time_ns()
        with open(path, "rb") as file:
            opened = os.fstat(file.fileno())
            value = parse(file)
        young = max(opened.st_mtime_ns, opened.st_ctime_ns) > began_ns - read_facts.SETTLE_NS
        if _stamp(opened) == stamp and not young:
            weight = _ENTRY_BYTES + retained_bytes(path, value)
            self._keep(path, _Entry(stamp, read_at, weight, value))
        return value

    def _keep(self, path: str, entry: _Entry) -> None:
        with self._lock:
            before = self._kept.pop(path, None)
            if before is not None:
                self._held -= before.weight
            if entry.weight > self._max_bytes:
                return
            self._kept[path] = entry
            self._held += entry.weight
            while self._held > self._max_bytes:
                _path, oldest = self._kept.popitem(last=False)
                self._held -= oldest.weight


#: Every instance made, so a test starts with none of another test's values.
_MADE: WeakSet[ParsedFiles[Any]] = WeakSet()
