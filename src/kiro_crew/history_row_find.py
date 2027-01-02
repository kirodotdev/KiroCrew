"""The number of a chat's row that is known by a string it holds, its id or its time.

The string stands in the row's line in JSON. So the bytes of the chat's files are searched for
it, a chunk at a time, and only a line that has it is decoded. It must be: the string can be the
whole text of another message, or name this row in the ``meta`` of another one. Within a longer
text it is not found, since the quotes around it would be escaped there. The writers here spell a
string in one of two ways, with the characters past ASCII escaped or as they are, and both are
searched for.

What a line's place in the file says of the row's number comes from the row index of a live
file (:mod:`kiro_crew.history_indexed_file`), and for the rows that size rotation archived from
the row offsets of their segment (:mod:`kiro_crew.history_archive_rows`).

BLOCKING: a string that is nowhere takes a read of every file. A caller runs this off the event
loop.
"""

from __future__ import annotations

import contextlib
import json
import os
from collections.abc import Callable, Iterator
from io import BufferedReader
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from kiro_crew import history_indexed_file
from kiro_crew.history_archive_rows import Segment, recorded_segments, row_at
from kiro_crew.history_indexed_file import FileMoved, IndexedFile

if TYPE_CHECKING:
    from kiro_crew.history import ConversationLog

#: Bytes searched at a time. Each read hands the interpreter lock to another thread, and the
#: search of one chunk keeps it for about 2 ms.
_CHUNK = 4 << 20


class Wanted(NamedTuple):
    """What is known of the row that is looked for."""

    #: A string that is a value somewhere in the row.
    text: str
    #: Whether a row that has *text* in it is one that is looked for.
    is_it: Callable[[dict], bool]
    #: Which of several such rows: the newest, or else the oldest.
    newest: bool

    def spellings(self) -> tuple[bytes, ...]:
        """*text* as a JSON string, in each spelling that the writers here give it."""
        spelled = {json.dumps(self.text).encode("ascii")}
        with contextlib.suppress(UnicodeEncodeError):  # half a surrogate pair is always escaped
            spelled.add(json.dumps(self.text, ensure_ascii=False).encode("utf-8"))
        return tuple(spelled)


def in_live_files(log: ConversationLog, key: str, wanted: Wanted) -> int | None:
    """The number of the row *wanted* among the chained live rows of *key*. None without one.

    Raises :class:`FileMoved` when a file changed meanwhile in a way that can move its rows.
    """
    _keys, indexed = log._read_projection._indexed_chain(key)
    files = []
    first = 0
    for name, index in indexed:
        if index.row_count:
            files.append((first, name, index))
        first += index.row_count
    for first, name, index in reversed(files) if wanted.newest else files:
        with history_indexed_file.opened(log, name, index) as file:
            row = _in_file(file, wanted)
        if row is not None:
            return first + row
    return None


def in_archive(base_dir: Path, live: Path, wanted: Wanted) -> int | None:
    """The number of the row *wanted* among those archived from the transcript *live*.

    None without one. Raises :class:`FileMoved` when the chat's record does not vouch for the
    archive as it is on disk, and ``OSError`` when that cannot be read.
    """
    segments = recorded_segments(base_dir, live)
    if segments is None:
        raise FileMoved(f"the archived rows of {live.name} are not as their record says")
    for segment in reversed(segments) if wanted.newest else segments:
        row = _in_segment(segment, wanted)
        if row is not None:
            return segment.first + row
    return None


def _in_file(file: IndexedFile, wanted: Wanted) -> int | None:
    spellings = wanted.spellings()
    searched = -1
    for place in _places(file.handle, file.size, spellings, wanted.newest):
        stride = file.stride_at(place)
        if stride < 0 or stride == searched:
            continue  # the metadata line, or one more place in the same stride
        searched = stride
        lines = file.lines(stride, lambda raw: any(text in raw for text in spellings))
        for line in reversed(lines) if wanted.newest else lines:
            row = file.record(line)
            if row is not None and wanted.is_it(row):
                return line.row
    return None


def _in_segment(segment: Segment, wanted: Wanted) -> int | None:
    with open(segment.path, "rb") as handle:
        size = os.fstat(handle.fileno()).st_size
        seen = -1
        for place in _places(handle, size, wanted.spellings(), wanted.newest):
            found = row_at(segment, place)
            if found is None or found[0] == seen:
                continue  # the segment's header, or one more place in the same line
            seen, start, end = found
            handle.seek(start)
            row = json.loads(handle.read(end - start))
            if isinstance(row, dict) and wanted.is_it(row):
                return seen
    return None


def _places(
    handle: BufferedReader, size: int, texts: tuple[bytes, ...], newest: bool
) -> Iterator[int]:
    """Where each of *texts* begins in the first *size* bytes of a file, the last place first if *newest*."""
    # A text that begins in one chunk may end in the next.
    buffer = bytearray(min(size, _CHUNK + max(map(len, texts)) - 1))
    chunks = range(0, size, _CHUNK)
    for start in reversed(chunks) if newest else chunks:
        there = min(len(buffer), size - start)
        handle.seek(start)
        with memoryview(buffer) as view, view[:there] as part:
            if handle.readinto(part) != there:
                raise FileMoved("a file got shorter while it was searched")
        found = []
        for text in texts:
            at = buffer.find(text, 0, there)
            while 0 <= at < _CHUNK:
                found.append(start + at)
                at = buffer.find(text, at + 1, there)
        found.sort(reverse=newest)
        yield from found


__all__ = ["FileMoved", "Wanted", "in_archive", "in_live_files"]
