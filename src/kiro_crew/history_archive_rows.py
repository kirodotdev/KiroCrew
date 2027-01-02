"""A range of a chat's size-rotated rows, read without parsing the whole archive.

A Bot keeps one chat for its whole life, so once it rotates most of its history
sits in one or a few ``rotate`` segments. The full reader parses every archived
row and then collapses the whole corpus on each request, too much for one page
deep in that history. :func:`read_rotated_range` reads only
the rows of the page: a published segment is never rewritten, so the byte offset
of each of its message rows is found once (a scan for line ends, no JSON parse)
and held by the segment's stat.

It answers only when the chat's record of its archived rows vouches for every
segment's row count (``history_archive_text.rotated_row_count``); ``None`` sends
the caller to the full reader, as does any row that does not read back as the
full reader would read it.
"""

from __future__ import annotations

import json
import mmap
import os
import threading
from array import array
from bisect import bisect_right
from pathlib import Path
from typing import NamedTuple

from kiro_crew import history_late_results as late
from kiro_crew.history_archive_text import (
    _ENTRY_LENGTHS,
    _load_record,
    _record_file,
    _segment_key,
    rotated_row_count,
    rotated_segment_paths,
)
from kiro_crew.history_cache import _LRUCache
from kiro_crew.history_files import is_rotate_header

#: Start and end offsets of each message row of a segment, 16 bytes a row: a whole
#: Bot history of a few hundred thousand rows fits several times over.
_OFFSETS_MAX_BYTES = 32 * 1024 * 1024
_Offsets = tuple[array, array]
_offsets_memo: _LRUCache[_Offsets] = _LRUCache(
    maxsize=0, max_weight=_OFFSETS_MAX_BYTES, weigh=lambda entry: 512 + 16 * len(entry[0])
)


#: How ``json.dumps`` begins a control record (``{"_type": ...}``).
_CONTROL_HEAD = b'{"_type"'


def _top_level_control(raw: bytes) -> bool | None:
    """Whether the row line *raw* is a ``_type`` control record; ``None`` when it does not parse."""
    try:
        row = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    return isinstance(row, dict) and "_type" in row


def _row_offsets(path: Path) -> _Offsets | None:
    """``(starts, ends)`` of the message rows of the ``rotate`` segment *path*, or ``None``.

    The rows the full reader keeps: lines after the header that are not blank
    and not a top-level ``_type`` record. ``None`` for a segment that is not a
    readable ``rotate`` segment.
    """
    key = _segment_key(path)
    if key is None:
        return None
    hit = _offsets_memo.get(key)
    if hit is not None:
        return hit
    starts, ends = array("q"), array("q")
    try:
        with open(path, "rb") as handle:
            size = os.fstat(handle.fileno()).st_size
            if size == 0:
                return None
            with mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as view:
                newline = view.find(b"\n")
                head_end = size if newline < 0 else newline
                try:
                    header = json.loads(view[:head_end])
                except (ValueError, RecursionError):
                    return None
                if not is_rotate_header(header):
                    return None
                pos = head_end + 1
                find = view.find
                while pos < size:
                    newline = find(b"\n", pos)
                    end = size if newline < 0 else newline
                    # json.dumps writes no leading whitespace, so a line that starts
                    # with whitespace is checked in full (the full reader strips it).
                    if end > pos and (view[pos] not in b" \t\r" or view[pos:end].strip()):
                        # Only the line's head is looked at: searching every row for
                        # ``"_type"`` costs three times the newline scan. A control
                        # record that does not lead with the key is counted as a row,
                        # so the count disagrees with the record and the caller
                        # takes the full reader, and a row read back is checked too.
                        if view[pos : pos + len(_CONTROL_HEAD)] == _CONTROL_HEAD:
                            control = _top_level_control(view[pos:end])
                            if control is None:
                                return None
                            if control:
                                pos = end + 1
                                continue
                        starts.append(pos)
                        ends.append(end)
                    pos = end + 1
    except (OSError, ValueError):
        return None
    if _segment_key(path) == key:
        _offsets_memo[key] = (starts, ends)
    return starts, ends


def warm_row_offsets(path: Path) -> None:
    """Index the rows of the ``rotate`` segment *path* now, ahead of the first page that reads it."""
    _row_offsets(path)


#: How long after a chat's newest page its segment is indexed.
_WARM_DELAY_SECS = 0.25


def warm_newest_offsets(base_dir: Path, stem: str) -> None:
    """Index *stem*'s newest segment with archived rows in the background, unless it is held.

    The index is memory only, so after a restart the first page of older rows
    would pay for scanning the whole segment. BLOCKING (a directory listing and
    the chat's record); raises ``OSError`` when the archive directory cannot be
    listed, and may raise on a malformed record entry.
    """
    _head, known = _load_record(_record_file(base_dir, stem))
    # A newer segment of another reason is recorded with 0 rows and never indexed.
    newest = next(
        (
            path
            for path in reversed(rotated_segment_paths(base_dir, stem))
            if (entry := known.get(path.name)) and entry[2] > 0
        ),
        None,
    )
    if newest is None:
        return
    key = _segment_key(newest)
    if key is None or _offsets_memo.get(key) is not None:
        return
    # Not at once: the scan would take turns with the page that asked for it.
    worker = threading.Timer(_WARM_DELAY_SECS, warm_row_offsets, (newest,))
    worker.name, worker.daemon = "archive-offsets", True
    worker.start()


class Segment(NamedTuple):
    """A ``rotate`` segment with archived rows, as the chat's record counts them."""

    path: Path
    #: How many of the chat's archived rows come before this segment's.
    first: int
    rows: int


def recorded_segments(base_dir: Path, live: Path) -> list[Segment] | None:
    """The segments that hold the rows archived from the transcript *live*, oldest first.

    ``None`` when the record does not vouch for the archive as it is on disk. BLOCKING.
    Raises ``OSError`` when the archive directory cannot be listed.
    """
    stem = live.stem
    if rotated_row_count(base_dir, stem, live) is None:
        return None
    _head, known = _load_record(_record_file(base_dir, stem))
    segments: list[Segment] = []
    first = 0
    for path in rotated_segment_paths(base_dir, stem):
        entry = known.get(path.name)
        if not isinstance(entry, list) or len(entry) not in _ENTRY_LENGTHS:
            return None
        if entry[2]:
            segments.append(Segment(path, first, entry[2]))
            first += entry[2]
    return segments


def row_at(segment: Segment, place: int) -> tuple[int, int, int] | None:
    """The row of *segment* whose line holds byte *place*: its number there, its start, its end.

    ``None`` when no row does. Raises ``OSError`` when the segment cannot be read, or has
    other rows than its record says.
    """
    offsets = _row_offsets(segment.path)
    if offsets is None or len(offsets[0]) != segment.rows:
        raise OSError(f"{segment.path.name} has other rows than its record says")
    starts, ends = offsets
    row = bisect_right(starts, place) - 1
    return (row, starts[row], ends[row]) if row >= 0 and place < ends[row] else None


def read_rotated_range(base_dir: Path, live: Path, start: int, end: int) -> list[dict] | None:
    """Rows ``[start, end)`` of the rows size rotation archived from the transcript *live*.

    The same rows, in the same order, as ``read_rotated_messages(key)[start:end]``
    for the key whose live file is *live*. ``None`` when the record does not vouch
    for the archive as it is on disk, or a row does not read back. BLOCKING.
    Raises ``OSError`` when the archive directory cannot be listed.
    """
    segments = None if start >= end else recorded_segments(base_dir, live)
    if segments is None:
        return None
    rows: list[dict] = []
    after: list[tuple[Path, int]] = []  # the files that hold the rows after these
    total = 0
    for path, first, count in segments:
        total = first + count
        if first < end and start < total:
            offsets = _row_offsets(path)
            if offsets is None or len(offsets[0]) != count:
                return None
            starts, ends = offsets
            try:
                with open(path, "rb") as handle:
                    for i in range(max(start - first, 0), min(end - first, count)):
                        handle.seek(starts[i])
                        row = json.loads(handle.read(ends[i] - starts[i]))
                        if not isinstance(row, dict) or "_type" in row:
                            return None
                        rows.append(row)
            except (OSError, ValueError, RecursionError):
                return None
            after = [(path, ends[min(end - first, count) - 1])]
        elif first >= end:
            after.append((path, 0))
    if len(rows) != min(end, total) - start:
        return None
    try:
        # An earlier release archived rows without the results that later rows carry for them.
        return late.completed_from(rows, [*after, (live, 0)])
    except OSError:
        return None


__all__ = [
    "Segment",
    "read_rotated_range",
    "recorded_segments",
    "row_at",
    "warm_newest_offsets",
    "warm_row_offsets",
]
