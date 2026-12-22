"""Credential redaction of one diff side of any size, a chunk at a time.

A side is read in chunks and fed to the streaming redactor
(``security.StreamRedactor``), which holds back the tail of each chunk that
could be the start of a credential (the ``_STREAM_HOLDBACK_*`` bounds, a
private-key block, a key name waiting for its value) and joins it to the next
chunk, so a credential that crosses a chunk boundary is masked whole. Memory
stays bounded by one chunk plus that hold-back, whatever the side's size.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

from kiro_crew.dashboard.file_diff import safe_open

#: Characters read per chunk.
CHUNK_CHARS = 1 << 20


class RedactionTimeout(Exception):
    """The deadline passed before the whole side was redacted."""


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
    changes nothing but what it masks.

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
