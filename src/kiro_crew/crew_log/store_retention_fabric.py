"""The Runtime Fabric's spawn window (``store_retention``). Loads only on.

Main's read keeps the newest *limit* ``session/spawned`` entries of every child. With
the fabric on, a spawn that is a child's only edge is held past *limit*, up to
``TREE_UNIT_CAP``, so a conductor that dispatched more workers than *limit* before they
ran keeps its oldest ones at a restart.
"""

from __future__ import annotations

from collections.abc import Container
from pathlib import Path

from kiro_crew.crew_log.schema import MAX_ENTRY_BYTES, Entry
from kiro_crew.crew_log.store_paths import _segment_first_seq
from kiro_crew.crew_log.store_retention import (
    _SPAWNED_NEEDLE,
    _SPAWNED_TYPE,
    SpawnWindow,
    _parses_to_object,
)
from kiro_crew.jsonl_util import UnreadableRecord, strict_raw_records


def find_spawned_entries_on(
    directory: Path, limit: int, self_parented: "Container[str]" = frozenset()
) -> "tuple[list[Entry], bool, bool]":
    """``store_retention.find_spawned_entries`` with the fabric on: the held set is
    :class:`SpawnWindow`'s, so a spawn that is a child's only edge is not cut by *limit*."""
    found = [
        (first, child)
        for child in directory.iterdir()
        if (first := _segment_first_seq(child)) is not None
    ]
    found.sort(key=lambda pair: pair[0])
    window = SpawnWindow(limit, self_parented)
    for _first, segment in found:
        if segment.stat().st_size == 0:
            continue
        with open(segment, "rb") as handle:
            try:
                for raw in strict_raw_records(handle, segment, cap=MAX_ENTRY_BYTES):
                    if _SPAWNED_NEEDLE not in raw:
                        continue
                    parsed = _parses_to_object(raw.strip())
                    if parsed is None:
                        continue
                    entry = Entry.from_dict(parsed)
                    if entry is not None and entry.type == _SPAWNED_TYPE:
                        window.add(entry)
            except UnreadableRecord as exc:
                # Same conversion :func:`_scan_whole_for_types` makes, so every caller
                # guards one pair of exception types.
                raise ValueError(
                    f"crew log segment {segment.name} holds an unreadable record"
                ) from exc
    return window.entries(), window.cut, window.hit_cap
