"""A save whose older rows are copied from the transcript as bytes, not held as text.

``transcript_merge`` decides that a range of the file holds the rows the save keeps
(:class:`PrefixSource`); :func:`write_payload` copies it between the new metadata line and
the window's rows.
"""

from __future__ import annotations

import os
import zlib
from collections.abc import Callable, Iterator
from pathlib import Path

from kiro_crew import history_state_line, history_state_places
from kiro_crew.history_line_writes import file_identity

#: Chunk size for reading a frozen prefix that is checked or copied in Python.
PREFIX_CHUNK = 1 << 20


def written_size(text: str) -> int:
    """How many bytes ``atomic_write(path, text)`` puts on disk for *text*.

    UTF-8, with each ``\\n`` written as ``os.linesep`` (its ``newline=None``).
    """
    size = len(text.encode("utf-8"))
    return size + text.count("\n") if os.linesep == "\r\n" else size


class PrefixSource:
    """The frozen prefix as a byte range of the transcript, copied when the save writes.

    *crc* is the CRC-32 of those bytes and *msgs* the number of message rows in
    them, when known. A copy that has to read the bytes fills *crc* in, so the
    next save can recognise the same prefix in a file another writer touched.
    *identity* is the file's identity when the range was checked; the copy
    refuses a file that changed since. *skip* is how many bytes of state lines
    (``history_state_line``) sit between the rows; the copy leaves them out, and
    *size* and *crc* are those of the copy.
    """

    __slots__ = ("path", "offset", "size", "crc", "msgs", "identity", "skip")

    def __init__(
        self,
        path: Path,
        offset: int,
        size: int,
        crc: int | None,
        msgs: int | None,
        skip: int = 0,
    ):
        self.path, self.offset, self.size, self.crc, self.msgs = path, offset, size, crc, msgs
        self.identity = file_identity(path)
        self.skip = skip

    @property
    def end(self) -> int:
        """Where in the file the rows after the prefix begin."""
        return self.offset + self.size + self.skip

    def span(self) -> tuple[int, int, int | None, int | None] | None:
        """Where these bytes sit in the file as it is now, None when not in one piece."""
        return None if self.skip else (self.offset, self.size, self.crc, self.msgs)

    def _chunks(self) -> Iterator[bytes]:
        """The range's bytes in pieces, without the state lines in it."""

        def read() -> Iterator[bytes]:
            left = self.size + self.skip
            with open(self.path, "rb") as src:
                src.seek(self.offset)
                while left:
                    chunk = src.read(min(PREFIX_CHUNK, left))
                    if not chunk:
                        raise OSError("transcript ended inside its frozen prefix")
                    left -= len(chunk)
                    yield chunk

        return history_state_line.rows_only(read()) if self.skip else read()

    def text(self) -> str:
        return b"".join(self._chunks()).decode("utf-8")

    def span_after(self, meta_str: str) -> tuple[int, int, int | None, int | None]:
        """Where these bytes sit in a file that starts with *meta_str*."""
        return (written_size(meta_str), self.size, self.crc, self.msgs)

    def copy_to(self, fd: int) -> None:
        """Append the range to *fd* in chunks, checking it against its CRC when known.

        Plain reads and writes, not ``os.copy_file_range``: measured on ext4,
        the kernel copy made the save's fsync grow from about 60 ms to 340 ms
        over five saves.
        """
        crc = 0
        for chunk in self._chunks():
            crc = zlib.crc32(chunk, crc)
            view = memoryview(chunk)
            while view:
                view = view[os.write(fd, view) :]
        if self.crc is not None and crc != self.crc:
            raise OSError("frozen prefix changed under the save")
        self.crc = crc
        if file_identity(self.path) != self.identity:
            raise OSError("transcript changed while the save copied its frozen prefix")


class StreamedPayload:
    """``head + prefix bytes + tail``: a save whose frozen prefix is copied, not held."""

    __slots__ = ("head", "prefix", "tail")

    def __init__(self, head: str, prefix: PrefixSource, tail: str):
        self.head, self.prefix, self.tail = head, prefix, tail


def streaming_supported() -> bool:
    """Whether a save may copy its prefix: text-mode writes add no ``\\r`` here."""
    return os.linesep == "\n"


def write_payload(
    path: Path,
    payload: str | StreamedPayload,
    write: Callable[..., None],
    *,
    replace_budget_s: float | None,
) -> None:
    """Replace *path* with *payload* through *write* (``atomic_write``), synced."""
    if isinstance(payload, str):
        write(
            path,
            payload,
            fsync=True,
            replace_budget_s=replace_budget_s,
            on_staged=lambda fd: history_state_places.replaced(path, fd, payload),
        )
        return

    def finish(fd: int) -> None:
        payload.prefix.copy_to(fd)
        tail = memoryview(payload.tail.encode("utf-8"))
        while tail:
            tail = tail[os.write(fd, tail) :]
        # The copied range holds no state line: it was checked, or is left out in the copy.
        history_state_places.replaced(path, fd, "\n" + payload.tail)
        os.fsync(fd)

    write(
        path,
        payload.head.encode("utf-8"),
        replace_budget_s=replace_budget_s,
        on_staged=finish,
    )
