"""Shared transcript contract for rows that must never reach memory.

A webhook message is written by a program outside the chat, so nothing it says, and
nothing the turn it starts writes, may become something Crew remembers. The mark is on
the row itself: it is saved with the row, so a consolidation that runs days later, or
after a restart, still skips it.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

#: Row and queue-entry meta key. ``True`` keeps the row out of every memory pass; on the
#: row that opens a turn it also makes that whole turn one that saves nothing.
OUT_OF_MEMORY_META_KEY = "outOfMemory"


def is_out_of_memory(row: Mapping[str, Any] | None) -> bool:
    """Whether *row* is marked as one no memory pass may read."""
    meta = row.get("meta") if isinstance(row, Mapping) else None
    return isinstance(meta, Mapping) and meta.get(OUT_OF_MEMORY_META_KEY) is True


def with_out_of_memory(meta: Mapping[str, Any] | None) -> dict[str, Any]:
    """A copy of *meta* carrying the mark."""
    return {**(meta or {}), OUT_OF_MEMORY_META_KEY: True}
