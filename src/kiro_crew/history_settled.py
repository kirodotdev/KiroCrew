"""Whether what was read from a file may be kept by the file's stamp.

A file's clock moves in ticks: milliseconds on most file systems, two seconds on FAT. Two
writes in one tick that leave the same size in the same inode leave one stamp, and what was
read between them would pass for what the second one wrote. Once the last write is older than
a tick when the read begins, no write under that stamp can follow it.
"""

from __future__ import annotations

import time
from collections.abc import Iterable

#: Older than the longest tick of a file system Kiro Crew runs on.
SETTLED_NS = 2_000_000_000


def now_ns() -> int:
    """The time a read begins, for :func:`settled`. Taken before the file is looked at."""
    return time.time_ns()


def settled(written: Iterable[int], began: int) -> bool:
    """Whether every time in *written* (a file's mtime and ctime) was over a tick old at *began*."""
    return all(began - at > SETTLED_NS for at in written)
