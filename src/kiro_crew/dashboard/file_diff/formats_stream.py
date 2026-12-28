"""The streaming normalizers: ``text``, ``pretty``, ``hex`` and CSV records, plus the sink.

Every normalizer writes through :class:`Sink`, which bounds the text written and
checks the caller's deadline, and stops a walk by raising :class:`NormalizeStop`
with the reason ``formats.normalize_to_file`` reports.
"""

from __future__ import annotations

import codecs
import io
import json
import math
import os
import re
import time
from collections.abc import Callable, Iterator
from json.encoder import encode_basestring  # type: ignore[attr-defined]
from pathlib import Path
from typing import IO, Any, cast

from kiro_crew.bounded_read import bounded_read
from kiro_crew.dashboard.file_diff import safe_open

#: Bytes read per step of a streamed walk.
CHUNK_BYTES = 1 << 20
#: Bytes of a side read to judge it, the one window the summary's kind sniff
#: reads too. Defined here, where the sniff lives, and re-exported by
#: ``media_mime``: importing ``media_mime`` here would cycle through
#: ``formats``. Callers pass ``final=len(head) < HEAD_BYTES`` to
#: :func:`wide_text_encoding`, so a shorter head is the whole file.
HEAD_BYTES = 8192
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


def open_sink_file(dst: Path, *, keep_bytes: bool = False, limit: int | None = None) -> IO[str]:
    """*dst* opened for normalized text: UTF-8, ``\\n`` kept as written.

    ``backslashreplace`` keeps a lone surrogate (a JSON string can carry one)
    visible instead of failing the write. With *keep_bytes*, for a view whose
    reader decodes with ``safe_open.KEEP_BYTES``, each such surrogate is written back
    as the byte it stands for. *limit* bounds the file's bytes (``safe_open.open_write``).
    """
    errors = safe_open.KEEP_BYTES if keep_bytes else "backslashreplace"
    return safe_open.open_write(
        dst, "w", limit=limit, encoding="utf-8", errors=errors, newline="\n"
    )


def wide_text_encoding(head: bytes, *, final: bool) -> str | None:
    """Codec for a UTF-16/UTF-32 byte order mark at the start of *head*, else None.

    The payload must decode cleanly to text with no NUL code point, so a binary
    file that merely starts with ``FF FE`` stays in the binary kind.

    Callers read ``HEAD_BYTES`` bytes, so ``final=len(head) < HEAD_BYTES``
    means *head* is the whole file: with ``final=True`` a cut-off code unit
    or surrogate pair is a truncated file and is rejected, while with
    ``final=False`` the incremental decoder buffers the incomplete tail as a
    window cut. A complete lone surrogate or illegal code point raises
    either way.
    """
    for bom, payload_codec, codec in (
        (b"\xff\xfe\x00\x00", "utf-32-le", "utf-32"),
        (b"\x00\x00\xfe\xff", "utf-32-be", "utf-32"),
        (b"\xff\xfe", "utf-16-le", "utf-16"),
        (b"\xfe\xff", "utf-16-be", "utf-16"),
    ):
        if not head.startswith(bom):
            continue
        decoder = codecs.getincrementaldecoder(payload_codec)()
        try:
            text = decoder.decode(head[len(bom) :], final=final)
            if final:
                decoder.decode(b"", final=True)  # flush: raises on a cut-off unit
        except UnicodeDecodeError:
            return None
        return None if "\x00" in text else codec
    return None


def write_text(src: Path, sink: Sink) -> None:
    """*src* decoded as UTF-8 (or a marked UTF-16/UTF-32), newlines folded, chunked.

    A byte that is not UTF-8 passes through as itself (``safe_open.KEEP_BYTES``).
    A byte that is not valid in a marked wide codec is escaped as its
    backslash form instead of replaced, so two sides that differ only in such
    a byte, or in a truncated final code unit, still read as different text.

    The wrapper's newline decoder holds a trailing ``\\r`` until the next chunk,
    so a ``\\r\\n`` split across two reads still folds to one newline.
    """
    with safe_open.open_read(src) as raw:
        # Judge on the same head detect_kind sees, not just the BOM: a 4-byte
        # peek can end mid-surrogate-pair (an emoji-first UTF-16 file) and
        # misjudge a wide-text file as UTF-8.
        head = raw.read(HEAD_BYTES)
        encoding = wide_text_encoding(head, final=len(head) < HEAD_BYTES)
        raw.seek(0)
        errors = safe_open.KEEP_BYTES if encoding is None else "backslashreplace"
        reader = io.TextIOWrapper(raw, encoding=encoding or "utf-8", errors=errors, newline=None)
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


class JsonNumber:
    """A JSON number kept as the token the document spells it with.

    A float parse rounds ``1.00000000000000001`` and ``1.00000000000000002`` to one
    value, and an int parse reads ``-0`` as ``0``: both are changes a re-indented
    view must still show. Not a ``str``, so a number is never read as text.
    """

    __slots__ = ("token",)

    def __init__(self, token: str) -> None:
        self.token = token

    def __str__(self) -> str:
        return self.token

    __repr__ = __str__


#: Digits past which an integer token is kept as written (Python's int parse
#: refuses more than 4,300).
_INT_TOKEN_MAX_DIGITS = 4000
#: Objects and arrays one parsed value may hold. Each costs about 200 bytes once
#: parsed (a one-key object, about 44 times its text), far more than any other
#: value, so this bounds one parse to the order of a few hundred MiB whatever the
#: shape; a value past it answers ``too_large``.
PARSE_MAX_CONTAINERS = 1_000_000
#: Values (every object, array and scalar, counted once: the root, a value after each
#: comma outside strings, and the first value of each non-empty container) one parsed
#: value may hold. A flat array holds one container
#: and millions of scalars, each kept as an object of about 100 bytes (a
#: :class:`JsonNumber` more), so this bounds that shape to a few hundred MiB; a value
#: past it answers ``too_large``.
PARSE_MAX_VALUES = 3_000_000
#: An empty array or object, outside any string: it holds no value of its own.
_EMPTY_CONTAINER = re.compile(r"[\[{]\s*[\]}]")
#: A JSON string, escapes included, so brackets inside one are not counted. An
#: unterminated string (a lone ``\\`` at the end too) runs to the end of the text,
#: so every match succeeds and each character is read once: a failed match would
#: be retried at each later quote, quadratic on ``"`` then many ``\\"``.
_JSON_STRING = re.compile(r'"(?:[^"\\]++|\\.?)*+(?:"|\Z)', re.DOTALL)


def _int_token(token: str) -> Any:
    if token == "-0" or len(token) > _INT_TOKEN_MAX_DIGITS:
        return JsonNumber(token)
    return int(token)


def _float_token(token: str) -> Any:
    """A float when it prints back as *token*, else the token itself (exact, and smaller)."""
    value = float(token)
    return value if float.__repr__(value) == token else JsonNumber(token)


def parse_json(text: str) -> Any:
    """*text* parsed with every number kept exact (:class:`JsonNumber` where a float would round).

    Raises ``ValueError`` or ``RecursionError`` for text that is not one JSON value,
    and ``NormalizeStop("too_large")`` before the parse for a value past
    :data:`PARSE_MAX_CONTAINERS` objects and arrays or :data:`PARSE_MAX_VALUES` values.
    """
    # Each string becomes one scalar mark, so a container holding only strings is not empty.
    bare = _JSON_STRING.sub("0", text)
    containers = bare.count("{") + bare.count("[")
    if containers > PARSE_MAX_CONTAINERS:
        raise NormalizeStop("too_large")
    # The root, plus one value after each comma, plus the first value of each non-empty
    # container. The empty ones are counted as they are found, never kept in a list.
    empty = sum(1 for _ in _EMPTY_CONTAINER.finditer(bare))
    values = 1 + bare.count(",") + containers - empty
    del bare
    if values > PARSE_MAX_VALUES:
        raise NormalizeStop("too_large")
    return json.loads(
        text, parse_int=_int_token, parse_float=_float_token, parse_constant=JsonNumber
    )


_END = object()


def _scalar_json(value: Any) -> str:
    kind = type(value)
    if kind is str:
        return encode_basestring(value)
    if kind is JsonNumber:
        return value.token
    if value is None:
        return "null"
    if kind is bool:
        return "true" if value else "false"
    if kind is int:
        return int.__repr__(value)
    if kind is float:
        if math.isfinite(value):
            return float.__repr__(value)
        if value != value:
            return "NaN"
        return "Infinity" if value > 0 else "-Infinity"
    return encode_basestring(str(value))


def write_json(
    value: Any,
    write: Callable[[str], Any],
    *,
    indent: int | None = 2,
    sort_keys: bool = False,
    check: Callable[[], None] = lambda: None,
) -> None:
    """*value* as ``json.dumps`` writes it (``ensure_ascii=False``), with :class:`JsonNumber` tokens.

    One loop over an explicit stack, so a value nested as deep as the parser allows
    is written without recursion; strings go through ``json``'s own C escaper. The
    text goes to *write* in pieces, and *check* runs before each one.
    """
    item_sep = "," if indent is not None else ", "
    pieces: list[str] = []
    emit = pieces.append
    stack: list[list[Any]] = []
    # The line break and indent before an item at each depth, made once per depth.
    breaks: list[str] = []

    def start(item: Any) -> None:
        if isinstance(item, dict) and item:
            items = sorted(item.items(), key=lambda pair: pair[0]) if sort_keys else item.items()
            emit("{")
            stack.append([iter(items), True, True])
        elif isinstance(item, list) and item:
            emit("[")
            stack.append([iter(item), False, True])
        elif isinstance(item, dict):
            emit("{}")
        elif isinstance(item, list):
            emit("[]")
        else:
            emit(_scalar_json(item))

    def line_break(depth: int) -> str:
        while len(breaks) <= depth:
            breaks.append("\n" + " " * (cast(int, indent) * len(breaks)))
        return breaks[depth]

    start(value)
    while stack:
        if len(pieces) >= 8192:
            check()
            write("".join(pieces))
            pieces.clear()
        frame = stack[-1]
        item: Any = next(frame[0], _END)
        if item is _END:
            stack.pop()
            if indent is not None:
                emit(line_break(len(stack)))
            emit("}" if frame[1] else "]")
            continue
        if frame[2]:
            frame[2] = False
        else:
            emit(item_sep)
        if indent is not None:
            emit(line_break(len(stack)))
        if frame[1]:
            key, item = item
            emit(encode_basestring(key if type(key) is str else str(key)))
            emit(": ")
        start(item)
    check()
    write("".join(pieces))


def _dump(value: Any, sink: Sink) -> None:
    write_json(value, sink.write, check=sink.check)
    sink.write("\n")


def _record_lines(src: Path) -> Iterator[str]:
    """*src*'s lines decoded one at a time, each read with a byte bound before it is decoded.

    A line past :data:`STRUCTURED_MAX_BYTES` stops with ``too_large``; ``\\r\\n``
    reads as ``\\n`` and a leading UTF-8 byte order mark is dropped.
    """
    with safe_open.open_read(src) as raw:
        first = True
        while True:
            data = raw.readline(STRUCTURED_MAX_BYTES + 1)
            if not data:
                return
            if len(data) > STRUCTURED_MAX_BYTES:
                raise NormalizeStop("too_large")
            line = data.decode("utf-8", errors="replace")
            del data
            if first:
                line, first = line.lstrip("\ufeff"), False
            yield line[:-2] + "\n" if line.endswith("\r\n") else line


def _opens_with_record(src: Path, sink: Sink) -> bool:
    """Whether *src*'s first non-blank line is one JSON value of its own: a JSON Lines side."""
    try:
        for count, line in enumerate(_record_lines(src)):
            if count % 256 == 0:
                sink.check()
            if line.strip():
                parse_json(line)
                return True
    except (ValueError, RecursionError):
        return False
    except NormalizeStop as stop:
        if stop.reason != "too_large":
            raise  # the deadline passed: the answer is ``timeout``
        return False
    return False


def write_pretty(src: Path, sink: Sink) -> None:
    """*src* as one JSON document re-indented, or else as JSON Lines re-indented.

    A side that is not one JSON document is read line by line: each line that
    parses is re-indented, any other line is written as it is, so a JSONL log
    with one broken record still diffs record by record. A side past the parse
    ceiling, or a document past the parse budget, is read that way only when its
    first record is one JSON value on its own line; any other answers ``too_large``.
    Every number is written as the document spells it (:func:`parse_json`).
    """
    with safe_open.open_read(src) as fh:
        data = bounded_read(fh, STRUCTURED_MAX_BYTES + 1)
    if len(data) <= STRUCTURED_MAX_BYTES:
        text = data.decode("utf-8", errors="replace").lstrip("\ufeff")
        del data
        over_budget = False
        try:
            value = parse_json(text)
        except (ValueError, RecursionError):
            value = _END
        except NormalizeStop:
            value, over_budget = _END, True
        del text
        if value is not _END:
            _dump(value, sink)
            return
        if over_budget and not _opens_with_record(src, sink):
            raise NormalizeStop("too_large")
    else:
        del data
        if not _opens_with_record(src, sink):
            raise NormalizeStop("too_large")
    for count, line in enumerate(_record_lines(src)):
        if count % 256 == 0:
            sink.check()
        stripped = line.strip()
        if not stripped:
            sink.write("\n")
            continue
        try:
            record = parse_json(stripped)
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
