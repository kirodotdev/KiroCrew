"""Credential redaction of one diff side of any size, a chunk at a time.

A side is read in chunks and fed to the streaming redactor
(``security.StreamRedactor``), which holds back the tail of each chunk that
could be the start of a credential (the ``_STREAM_HOLDBACK_*`` bounds, a
private-key block, a key name waiting for its value) and joins it to the next
chunk, so a credential that crosses a chunk boundary is masked whole. Memory
stays bounded by one chunk plus that hold-back, whatever the side's size.

When either side of a diff is longer, in characters, than a whole text that is also
read as its JSON strings decode (``security.redaction._DECODED_TEXT_MAX``), both sides
are read as written only, for every pass (``readings.escapes_as_written``), as a whole
text that long is: one decision per diff, before either side is read (:func:`reading`),
so a line both sides hold reads alike on both. The pass over the view's text of both
sides, which a view can make longer than its source (a hex dump, a workbook's cells),
also reads as written when either of those texts is over the bound: one more decision
for both. The file diff keeps this bound off the event loop too, because a diff runs against a deadline on a pool of two workers, so a
large pair is read as main reads it.
"""

from __future__ import annotations

import contextlib
import os
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import ContextManager

from kiro_crew.bounded_read import bounded_read
from kiro_crew.dashboard.file_diff import safe_open

#: Characters read per chunk.
CHUNK_CHARS = 1 << 20


class RedactionTimeout(Exception):
    """The deadline passed before the whole side was redacted."""


def reading(sides: Iterable[Path | None]) -> ContextManager[None]:
    """The one reading every pass over both *sides* runs in (the module docstring).

    A side is its path (None: no bytes); only one larger than the bound in bytes is
    counted in characters.
    """
    from kiro_crew.security.redaction import _DECODED_TEXT_MAX
    from kiro_crew.security.redaction_structured.readings import escapes_as_written

    def over(path: Path | None) -> bool:
        if path is None:
            return False
        with safe_open.open_read(
            path, "r", encoding="utf-8", errors=safe_open.KEEP_BYTES, newline=""
        ) as fin:
            if os.fstat(fin.fileno()).st_size <= _DECODED_TEXT_MAX:
                return False  # a character is one byte or more
            return len(bounded_read(fin, _DECODED_TEXT_MAX + 1)) > _DECODED_TEXT_MAX

    return escapes_as_written() if any(map(over, sides)) else contextlib.nullcontext()


def redact_file(
    src: Path,
    dst: Path,
    redactor: Callable[[str], str],
    *,
    deadline: float,
    chunk_chars: int = CHUNK_CHARS,
    limit: int | None = None,
) -> None:
    """Write *src* (UTF-8 text) to *dst* with *redactor* applied across chunk boundaries.

    A byte of *src* that is not UTF-8 reaches *redactor* as a lone surrogate and
    is written back as that byte (``safe_open.KEEP_BYTES``), so the pass
    changes nothing but what it masks. It reads *src* in the reading its caller
    opened for the pair (:func:`reading`).

    Raises :class:`RedactionTimeout` once ``time.monotonic()`` passes *deadline*,
    and ``safe_open.WriteCapExceeded`` before *dst* would pass *limit* bytes;
    *dst* is then incomplete and the caller discards it.
    """
    from kiro_crew.security import StreamRedactor

    stream = StreamRedactor(redactor)
    with (
        safe_open.open_read(
            src, "r", encoding="utf-8", errors=safe_open.KEEP_BYTES, newline=""
        ) as fin,
        safe_open.open_write(
            dst, "w", limit=limit, encoding="utf-8", errors=safe_open.KEEP_BYTES, newline=""
        ) as fout,
    ):
        while True:
            if time.monotonic() > deadline:
                raise RedactionTimeout()
            chunk = fin.read(chunk_chars)
            if not chunk:
                break
            fout.write(stream.feed(chunk))
        fout.write(stream.flush())


def redact_bytes_file(
    src: Path,
    dst: Path,
    redactor: Callable[[str], str],
    *,
    deadline: float,
    chunk_chars: int = CHUNK_CHARS,
    limit: int | None = None,
) -> None:
    """Write the bytes of *src* to *dst* with *redactor* applied to them as text.

    For a view that shows bytes (``hex``): each byte is one Latin-1 character,
    so a plaintext credential inside a binary file reads as the same characters
    the text redactor matches, and every other byte passes through unchanged.
    Redacting the rendered dump instead would not work: hex digits never match
    a credential pattern, and the ASCII column splits one across rows. A mask
    character outside Latin-1 is written as ``?``. *limit* bounds *dst* as
    :func:`redact_file`'s does.
    """
    from kiro_crew.security import StreamRedactor

    stream = StreamRedactor(redactor)
    with (
        safe_open.open_read(src, "r", encoding="latin-1", newline="") as fin,
        safe_open.open_write(
            dst, "w", limit=limit, encoding="latin-1", errors="replace", newline=""
        ) as fout,
    ):
        while True:
            if time.monotonic() > deadline:
                raise RedactionTimeout()
            chunk = fin.read(chunk_chars)
            if not chunk:
                break
            fout.write(stream.feed(chunk))
        fout.write(stream.flush())
