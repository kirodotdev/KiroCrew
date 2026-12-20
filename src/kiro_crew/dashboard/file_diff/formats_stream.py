"""The streaming normalizers: ``text``, ``pretty``, ``hex`` and CSV records, plus the sink.

Every normalizer writes through :class:`Sink`, which bounds the text written and
checks the caller's deadline, and stops a walk by raising :class:`NormalizeStop`
with the reason ``formats.normalize_to_file`` reports.
"""

from __future__ import annotations

import io
import json
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import IO, Any

from kiro_crew.bounded_read import bounded_read
from kiro_crew.dashboard.file_diff import safe_open

#: Bytes read per step of a streamed walk.
CHUNK_BYTES = 1 << 20
#: Largest side ``pretty`` (and a notebook view) parses as one document: the parse
#: holds the whole value in memory, so a larger side answers ``too_large`` and the
#: viewer offers the ``text`` view. Compact records of small objects become tens of
#: times their size in Python objects (an empty object is about 24 times), so 16 MiB
#: keeps one parse to the order of half a GiB.
STRUCTURED_MAX_BYTES = 16 * 1024 * 1024
#: Largest side ``hex`` dumps. A larger side answers ``too_large`` (the viewer offers
#: the download): a clipped dump would hide every change past the clip.
HEX_MAX_BYTES = 64 * 1024 * 1024
#: Characters any normalizer may write for one side. A sheet or a notebook can
#: expand far past its size on disk (one shared string referenced by every cell),
#: so the output is bounded on its own.
OUTPUT_MAX_CHARS = 2 * 1024 * 1024 * 1024
_HEX_ROW = 16
_HEX_WIDTH = _HEX_ROW * 3 - 1
#: Printable ASCII stays, every other byte shows as ``.`` in a hex row.
_ASCII = bytes(b if 0x20 <= b < 0x7F else 0x2E for b in range(256))


class NormalizeStop(Exception):
    """A normalizer stopped before its end; ``reason`` is the result's reason."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class Sink:
    """The text output of one side: counts what is written and owns the deadline.

    *redact*, when given, is the audience's credential pass for a writer that
    builds a value whole and then escapes it (a workbook cell, an archive
    member's name): the escaped text does not read as the credential, so the
    writer masks the value first, through :meth:`masked`. *checksum_key* keys
    the checksums a writer shows that audience (``fingerprint.shown``).
    """

    def __init__(
        self,
        out: IO[str],
        deadline: float,
        max_chars: int = OUTPUT_MAX_CHARS,
        *,
        redact: Callable[[str], str] | None = None,
        checksum_key: bytes | None = None,
    ):
        self._out = out
        self._deadline = deadline
        self._left = max_chars
        self.redact = redact
        self.checksum_key = checksum_key

    def masked(self, value: str, escaped: tuple[str, ...]) -> str:
        """*value* through the credential pass when the writer will escape one of *escaped* in it."""
        if self.redact is None or not any(ch in value for ch in escaped):
            return value
        return self.redact(value)

    def write(self, text: str) -> int:
        self._left -= len(text)
        if self._left < 0:
            raise NormalizeStop("too_large")
        return self._out.write(text)

    def room(self) -> int:
        """Characters still allowed, for a writer that must size its text first."""
        return max(0, self._left)

    def check(self) -> None:
        """Raise ``timeout`` once the deadline has passed."""
        if time.monotonic() >= self._deadline:
            raise NormalizeStop("timeout")


def open_sink_file(dst: Path, *, keep_bytes: bool = False) -> IO[str]:
    """*dst* opened for normalized text: UTF-8, ``\\n`` kept as written.

    ``backslashreplace`` keeps a lone surrogate (a JSON string can carry one)
    visible instead of failing the write. With *keep_bytes*, for a view whose
    reader decodes with ``safe_open.KEEP_BYTES``, each such surrogate is written back
    as the byte it stands for.
    """
    errors = safe_open.KEEP_BYTES if keep_bytes else "backslashreplace"
    return safe_open.open_write(dst, "w", encoding="utf-8", errors=errors, newline="\n")


def write_text(src: Path, sink: Sink) -> None:
    """*src* decoded as UTF-8, newlines folded to ``\\n``, chunked.

    A byte that is not UTF-8 passes through as itself (``safe_open.KEEP_BYTES``).

    The wrapper's newline decoder holds a trailing ``\\r`` until the next chunk,
    so a ``\\r\\n`` split across two reads still folds to one newline.
    """
    with safe_open.open_read(src) as raw:
        reader = io.TextIOWrapper(raw, encoding="utf-8", errors=safe_open.KEEP_BYTES, newline=None)
        while True:
            sink.check()
            chunk = reader.read(CHUNK_BYTES)
            if not chunk:
                return
            sink.write(chunk)


class RecordEscaper:
    """Writes CSV text so that every record is one physical line.

    Inside a quoted field a newline is written as the two characters ``\\n`` and a
    backslash as ``\\\\``; everything else passes through unchanged. A ``"``
    outside a quoted field opens one, ``""`` inside it is an escaped quote and any
    other ``"`` closes it, the grammar the viewer's table parser reads. The state
    carries across :meth:`write` calls, so text may arrive in any chunks; call
    :meth:`flush` after the last one.
    """

    def __init__(self, out: Sink) -> None:
        self._out = out
        self._in_quote = False
        self._quote_pending = False  # a ``"`` ended the last chunk inside a field

    def write(self, text: str) -> int:
        out: list[str] = []
        i, n = 0, len(text)
        if self._quote_pending and n:
            self._quote_pending = False
            if text[0] == '"':
                out.append('""')
                i = 1
            else:
                out.append('"')
                self._in_quote = False
        while i < n:
            j = text.find('"', i)
            if not self._in_quote:
                if j < 0:
                    out.append(text[i:])
                    break
                out.append(text[i : j + 1])
                self._in_quote = True
                i = j + 1
                continue
            body = text[i:] if j < 0 else text[i:j]
            out.append(body.replace("\\", "\\\\").replace("\n", "\\n"))
            if j < 0:
                break
            if j + 1 == n:
                self._quote_pending = True
                break
            if text[j + 1] == '"':
                out.append('""')
                i = j + 2
            else:
                out.append('"')
                self._in_quote = False
                i = j + 1
        self._out.write("".join(out))
        return n

    def flush(self) -> None:
        if self._quote_pending:
            self._quote_pending = False
            self._in_quote = False
            self._out.write('"')


def write_csv_records(src: Path, sink: Sink) -> None:
    """A CSV side's ``cells`` text: :func:`write_text` with one record per line."""
    escaper = RecordEscaper(sink)
    with safe_open.open_read(src) as raw:
        reader = io.TextIOWrapper(raw, encoding="utf-8", errors=safe_open.KEEP_BYTES, newline=None)
        while True:
            sink.check()
            chunk = reader.read(CHUNK_BYTES)
            if not chunk:
                break
            escaper.write(chunk)
    escaper.flush()


def load_structured(src: Path) -> str:
    """The whole of *src* as text, refused with ``too_large`` past the parse ceiling."""
    with safe_open.open_read(src) as fh:
        data = bounded_read(fh, STRUCTURED_MAX_BYTES + 1)
    if len(data) > STRUCTURED_MAX_BYTES:
        raise NormalizeStop("too_large")
    return data.decode("utf-8", errors="replace").lstrip("\ufeff")


def _dump(value: Any, sink: Sink) -> None:
    encoder = json.JSONEncoder(indent=2, ensure_ascii=False)
    for count, piece in enumerate(encoder.iterencode(value)):
        if count % 4096 == 0:
            sink.check()
        sink.write(piece)
    sink.write("\n")


def write_pretty(src: Path, sink: Sink) -> None:
    """*src* as one JSON document re-indented, or else as JSON Lines re-indented.

    A side that is not one JSON document is read line by line: each line that
    parses is re-indented, any other line is written as it is, so a JSONL log
    with one broken record still diffs record by record.
    """
    text = load_structured(src)
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        value = None
        whole = False
    else:
        whole = True
    del text
    if whole:
        _dump(value, sink)
        return
    with safe_open.open_read(src) as raw:
        reader = io.TextIOWrapper(raw, encoding="utf-8-sig", errors="replace", newline=None)
        for count, line in enumerate(reader):
            if count % 256 == 0:
                sink.check()
            stripped = line.strip()
            if not stripped:
                sink.write("\n")
                continue
            try:
                record = json.loads(stripped)
            except (ValueError, RecursionError):
                sink.write(line if line.endswith("\n") else line + "\n")
                continue
            _dump(record, sink)


def write_hex(src: Path, sink: Sink) -> None:
    """``offset  hex bytes  |ascii|``, 16 bytes a line.

    A side larger than :data:`HEX_MAX_BYTES` stops with ``too_large`` before any
    row is written.
    """
    with safe_open.open_read(src) as fh:
        if os.fstat(fh.fileno()).st_size > HEX_MAX_BYTES:
            raise NormalizeStop("too_large")
        offset = 0
        while offset <= HEX_MAX_BYTES:
            sink.check()
            block = fh.read(CHUNK_BYTES)
            if not block:
                return
            if offset + len(block) > HEX_MAX_BYTES:
                raise NormalizeStop("too_large")  # it grew after the size check
            rows = []
            for start in range(0, len(block), _HEX_ROW):
                row = block[start : start + _HEX_ROW]
                rows.append(
                    f"{offset + start:08x}  {row.hex(' '):<{_HEX_WIDTH}}  "
                    f"|{row.translate(_ASCII).decode('ascii')}|\n"
                )
            sink.write("".join(rows))
            offset += len(block)
