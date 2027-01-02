"""An open transcript and its row index: which message row a line of the file is.

The row index (:mod:`kiro_crew.history_projection_index`) says where every stride-th row
begins, for a reader that knows the numbers of the rows it wants. A reader that looks for a
row by what it holds (the newest prompt, a row with some id) finds a line by its bytes and has
to number it. :class:`IndexedFile` does that from the one stride the line is in, and decodes no
other line of it: where a stride has as many lines as the index counted rows there, every line
is a row. A stride with a line that is none, a blank or torn one, is decoded to be numbered.

:func:`opened` gives the file only while it is the one its index describes: before the first
read, and again after the last one. A file that got longer because this process appended to it
still is (:func:`kiro_crew.history_line_writes.follow`), since its rows stay where they are.
Anything else is a :class:`FileMoved`: what was found goes for nothing, and the caller asks
again or reads the chat another way.
"""

from __future__ import annotations

import os
from bisect import bisect_right
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from io import BufferedReader
from pathlib import Path
from typing import IO, TYPE_CHECKING, NamedTuple, cast

from kiro_crew import history_line_writes
from kiro_crew.history_projection import _EndsAt, _row_of
from kiro_crew.jsonl_util import strict_raw_records_with_offsets

if TYPE_CHECKING:
    from kiro_crew.history import ConversationLog
    from kiro_crew.history_cache import _TranscriptRowIndexEntry


class FileMoved(Exception):
    """The file is not, or did not stay, the one the row index describes."""


class Line(NamedTuple):
    """A message row: its number in its file, and the bytes of the file that hold it."""

    row: int
    start: int
    end: int


class IndexedFile:
    """One transcript, open, at the revision *index* describes. Built by :func:`opened`."""

    __slots__ = ("_decode", "_index", "handle", "mark", "path", "size")

    def __init__(
        self,
        path: Path,
        handle: BufferedReader,
        index: _TranscriptRowIndexEntry,
        mark: history_line_writes.Mark | None,
        decode: Callable[[bytes], dict | None],
    ) -> None:
        if index.stamp is None:
            raise FileMoved("no file to read")
        self.path = path
        #: The bytes the index covers. What this process appended since comes after them.
        self.size = index.stamp[2]
        #: The place of this revision in the chain of this process's own writes, None when
        #: another writer may have been there. What a reader keeps for the next read of the
        #: file holds as long as that chain.
        self.mark = mark
        #: The file itself, for a reader that looks for bytes in it. No call here keeps a
        #: place in it.
        self.handle = handle
        self._index = index
        self._decode = decode

    def check(self) -> None:
        """Raise :class:`FileMoved` unless the open file is still the one of the index."""
        now = history_line_writes.file_stamp(os.fstat(self.handle.fileno()))
        if now == self._index.stamp:
            return
        if self.mark is None or history_line_writes.follow(self.path, now, self.mark) != self.mark:
            raise FileMoved(f"{self.path.name} changed while it was read")

    @property
    def stride_rows(self) -> int:
        """Rows in a whole stride. The last one can hold fewer, and may yet grow."""
        points = self._index.checkpoints
        return points[1][0] - points[0][0] if len(points) > 1 else 0

    def stride_of(self, row: int) -> int:
        """The stride that holds *row*."""
        return bisect_right(self._index.checkpoints, row, key=_row_of) - 1

    def stride_at(self, offset: int) -> int:
        """The stride that holds byte *offset*, -1 when it comes before the first row."""
        return bisect_right(self._index.checkpoints, offset, key=_offset_of) - 1

    def rows(self, stride: int) -> range:
        """The numbers of the rows of *stride*."""
        points = self._index.checkpoints
        behind = points[stride + 1][0] if stride + 1 < len(points) else self._index.row_count
        return range(points[stride][0], behind)

    def lines(self, stride: int, wanted: Callable[[bytes], bool]) -> list[Line]:
        """The rows of *stride* whose line *wanted* takes, oldest first."""
        rows = self.rows(stride)
        found: list[Line] = []
        row = rows.start
        for start, end, raw in self._records(stride):
            if wanted(raw):
                found.append(Line(row, start, end))
            row += 1
        if row == rows.stop:
            return found
        found = []
        row = rows.start
        for start, end, raw in self._records(stride):
            if self._decode(raw) is None:
                continue
            if wanted(raw):
                found.append(Line(row, start, end))
            row += 1
        if row != rows.stop:
            raise FileMoved(f"{self.path.name} holds other rows than its index")
        return found

    def record(self, line: Line) -> dict | None:
        """The row *line* holds, None when it holds none."""
        self.handle.seek(line.start)
        return self._decode(self.handle.read(line.end - line.start))

    def _records(self, stride: int) -> Iterator[tuple[int, int, bytes]]:
        points = self._index.checkpoints
        start = points[stride][1]
        end = points[stride + 1][1] if stride + 1 < len(points) else self.size
        self.handle.seek(start)
        source = cast("IO[bytes]", _EndsAt(self.handle, start, end))
        return strict_raw_records_with_offsets(source, self.path)


def _offset_of(checkpoint: tuple[int, int]) -> int:
    return checkpoint[1]


@contextmanager
def opened(
    log: ConversationLog, key: str, index: _TranscriptRowIndexEntry
) -> Iterator[IndexedFile]:
    """*key*'s file as *index*, which its row index just gave, describes it. BLOCKING.

    :class:`FileMoved` when it is another file by now, or became one before the body was
    through with it.
    """
    path = log._path(key)
    kept = log._page_index_kept.get(key)
    mark = None
    # A file without a metadata line has row 0 in the place a first-line write goes.
    in_place = bool(index.checkpoints) and index.checkpoints[0][1] > 0
    if index.stamp is not None and kept is not None and kept.mark is not None and in_place:
        mark = history_line_writes.follow(path, index.stamp, kept.mark)
    with open(path, "rb") as handle:
        file = IndexedFile(path, handle, index, mark, log._read_projection._message_record)
        file.check()
        yield file
        file.check()
