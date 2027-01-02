"""One read of each transcript's first line for a pass that walks every transcript.

The startup restore walks the whole session directory three times: the tab-id chain
index, the session listing and the recent-session candidates each need every
transcript's metadata line. ``ConversationLog._meta_cache`` answers all three, but it is
an LRU of ``_METADATA_CACHE_MAX`` entries, and a cyclic walk over more transcripts than
that evicts each entry before the next walk reaches it, so each walk reads every file.

:func:`hold_first_lines` widens that cache while such a pass runs and puts its bound back
afterwards. It adds no second copy of a line, so nothing new can go stale: a hit still
needs the file's current stamp (mtime, ctime, size, inode) and the key's write
generation, and a chat closed or edited between two walks is read again.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.history import ConversationLog

#: Entries the metadata cache keeps while a hold is open. The cache's byte bound,
#: ``history_cache._METADATA_CACHE_MAX_BYTES``, holds as well and binds first, at about
#: 17,000 to 36,000 ordinary chats. The walks of a larger store read their files again, as they do
#: with no hold.
HELD_FIRST_LINES = 65_536


@contextmanager
def hold_first_lines(log: "ConversationLog | None") -> Iterator[None]:
    """Keep every first line *log* parses until the block ends.

    The bound goes back on every exit, an exception or a cancellation included, and the
    oldest entries past it are dropped then. Holds do not nest. No log holds nothing.
    """
    if log is None:
        yield
        return
    cache = log._meta_cache
    bound = cache.widen(HELD_FIRST_LINES)
    try:
        yield
    finally:
        cache.rebound(bound)
