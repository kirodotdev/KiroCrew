"""The byte-offset indexes one diff is paged from, without re-parsing it.

- ``hunks.bin``: one record per hunk SEGMENT of ``patch``. A git hunk is cut into
  segments of at most :data:`SEGMENT_MAX_LINES` lines and :data:`SEGMENT_MAX_BYTES`
  bytes of patch text, so one page entry is bounded whatever the hunk's size. Each
  record is ten little-endian int64s: the body's byte offset and length (the lines
  after the ``@@`` line), the offset and length of the original header's trailing
  text (git's function context, first segment of a hunk only), the four header
  numbers of the lines the segment holds, the full byte length of a cut line, and
  flags (:data:`FLAG_LINE_CUT`, :data:`FLAG_HAS_ADDED`). Segment *i* is one seek
  away.
- ``<side>.lines.bin``: the byte offset of every ``LINE_STRIDE``-th line start of
  ``<side>.txt`` (lines 1, 1 + stride, ...), so line *n* is one seek and fewer
  than ``LINE_STRIDE`` line reads away.

A line is never read whole: every walk reads at most :data:`_READ_PIECE` bytes at a
time, so a single line of any length costs bounded memory. A patch line longer than
:data:`LINE_CUT_BYTES` sits alone in its segment and is served cut at that length;
:func:`read_line_part` serves the rest of such a line from a side's text, one part of
at most that length per call, from the byte offset the part before it ended at.

Lines end at ``\\n`` only, as git reads them; the texts were normalized to
``\\n`` endings before they were diffed.

The writers take the engine's deadline as *check*, a call that raises once it has
passed; a walk calls it every :data:`_CHECK_EVERY_READS` reads, so indexing a
large text stops with the rest of the computation.
"""

from __future__ import annotations

import bisect
import codecs
import json
import re
import struct
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import IO

from kiro_crew.dashboard.file_diff import safe_open

LINE_STRIDE = 256
#: Lines of one hunk segment, at most.
SEGMENT_MAX_LINES = 2000
#: Bytes of patch text one hunk segment holds, at most (a cut line excepted).
SEGMENT_MAX_BYTES = 4 * 1024 * 1024
#: A line longer than this is served cut here, with its full length beside it.
LINE_CUT_BYTES = 4 * 1024 * 1024
FLAG_LINE_CUT = 1
FLAG_HAS_ADDED = 2
#: The header line of a worksheet in a sheet's ``cells`` text.
SHEET_HEADER = b"### Sheet: "
_HUNK = struct.Struct("<10q")
_OFFSET = struct.Struct("<q")
_HUNK_HEADER_RE = re.compile(rb"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
#: Bytes one read of a walk takes; also the most of a line kept to classify it.
_READ_PIECE = 64 * 1024
#: Reads (each at most :data:`_READ_PIECE` bytes) between two deadline checks.
_CHECK_EVERY_READS = 1024


def _iter_lines(
    fh: IO[bytes], check: Callable[[], object] | None = None
) -> Iterator[tuple[int, int, bytes, bool]]:
    """``(offset, length, head, newline)`` of each line of *fh*.

    *length* counts the newline, *newline* says whether the line has one, and
    *head* holds its first bytes, at most :data:`_READ_PIECE` of them. *check*
    is called every :data:`_CHECK_EVERY_READS` reads.
    """
    offset = 0
    reads = 0
    while True:
        reads += 1
        if check is not None and reads % _CHECK_EVERY_READS == 0:
            check()
        piece = fh.readline(_READ_PIECE)
        if not piece:
            return
        head, length = piece, len(piece)
        while not piece.endswith(b"\n"):
            reads += 1
            if check is not None and reads % _CHECK_EVERY_READS == 0:
                check()
            piece = fh.readline(_READ_PIECE)
            if not piece:
                break
            length += len(piece)
        yield offset, length, head, piece.endswith(b"\n")
        offset += length


@dataclass(frozen=True)
class PatchStats:
    hunks: int
    additions: int
    deletions: int


class _Segmenter:
    """Cuts the hunks of one patch into bounded segments, writing their records."""

    def __init__(self, out: IO[bytes]) -> None:
        self._out = out
        self.segments = 0
        self._open = False

    def start_hunk(self, old_start: int, old_lines: int, new_start: int, new_lines: int) -> None:
        # git names the line BEFORE an empty side's range, so the next line is one on.
        self._cur_old = old_start + (1 if old_lines == 0 else 0)
        self._cur_new = new_start + (1 if new_lines == 0 else 0)
        self._open = False

    def begin(self, body_off: int, suffix: tuple[int, int]) -> None:
        self._open = True
        self._body_off = body_off
        self._body_len = 0
        self._suffix = suffix
        self._first_old, self._first_new = self._cur_old, self._cur_new
        self._olds = self._news = self._lines = 0
        self._line_bytes = 0
        self._flags = 0
        self._full = False

    def fits(self, length: int) -> bool:
        if not self._open:
            return False
        if self._full or self._lines >= SEGMENT_MAX_LINES:
            return False
        return self._body_len + length <= SEGMENT_MAX_BYTES

    def add(self, marker: bytes, length: int, newline: bool) -> None:
        """One body line: *marker* is its first byte, *length* its bytes with the newline."""
        self._body_len += length
        if marker == b"\\":  # "\ No newline at end of file": belongs to the line before
            return
        self._lines += 1
        if marker in (b" ", b"-"):
            self._olds += 1
            self._cur_old += 1
        if marker in (b" ", b"+"):
            self._news += 1
            self._cur_new += 1
        if marker == b"+":
            self._flags |= FLAG_HAS_ADDED
        content = length - 1 - (1 if newline else 0)  # the marker and newline are not the line's
        if content > LINE_CUT_BYTES:
            self._flags |= FLAG_LINE_CUT
            self._line_bytes = content
            self._full = True

    def close(self) -> None:
        if not self._open:
            return
        self._open = False
        old_start = self._first_old if self._olds else self._first_old - 1
        new_start = self._first_new if self._news else self._first_new - 1
        self._out.write(
            _HUNK.pack(
                self._body_off,
                self._body_len,
                self._suffix[0],
                self._suffix[1],
                old_start,
                self._olds,
                new_start,
                self._news,
                self._line_bytes,
                self._flags,
            )
        )
        self.segments += 1


def index_patch(patch: Path, out: Path, check: Callable[[], object] | None = None) -> PatchStats:
    """Write ``hunks.bin`` for *patch* to *out*; the patch's counts (whole hunks)."""
    hunks = additions = deletions = 0
    in_hunk = False
    suffix = (0, 0)
    with safe_open.open_read(patch) as fin, safe_open.open_write(out) as fout:
        seg = _Segmenter(fout)
        for offset, length, head, newline in _iter_lines(fin, check):
            if head.startswith(b"@@"):
                m = _HUNK_HEADER_RE.match(head)
                if m:
                    seg.close()
                    old_start, old_lines, new_start, new_lines = (
                        int(v) if v is not None else 1 for v in m.groups()
                    )
                    seg.start_hunk(old_start, old_lines, new_start, new_lines)
                    text_end = len(head.rstrip(b"\n"))
                    suffix = (offset + m.end(), max(0, text_end - m.end()))
                    in_hunk = True
                    hunks += 1
                    continue
            if not in_hunk:
                continue
            marker = head[:1]
            if marker == b"+":
                additions += 1
            elif marker == b"-":
                deletions += 1
            if marker != b"\\" and not seg.fits(length):
                seg.close()
                seg.begin(offset, suffix)
                suffix = (0, 0)  # only the hunk's first segment carries git's context
            seg.add(marker, length, newline)
        seg.close()
    return PatchStats(hunks=hunks, additions=additions, deletions=deletions)


@dataclass(frozen=True)
class Hunk:
    index: int
    old_start: int
    old_lines: int
    new_start: int
    new_lines: int
    header: str
    patch: str
    line_cut: bool = False
    line_bytes: int = 0
    has_added: bool = False
    #: For a cut line, the bytes of it ``patch`` holds: where the next part starts.
    line_next_offset: int = 0


def hunk_count(hunks_bin: Path) -> int:
    """The number of segments ``hunks.bin`` holds."""
    return hunks_bin.stat().st_size // _HUNK.size


#: A run of literal backslashes that leads into what the viewer draws as an escape:
#: the text ``xHH``, or an undecodable byte (a lone surrogate once decoded with
#: ``surrogateescape``). Anchored at the start of the run, so a long run that leads
#: nowhere is passed over once.
_ESCAPE_LEAD = re.compile(r"(?<!\\)\\+(?=x[0-9A-Fa-f]{2}|[\udc80-\udcff])")


def _shown(data: bytes, escape: bool | None = None) -> str:
    """*data* as the viewer draws it.

    Text that is UTF-8 is drawn as it is. Where a byte is not UTF-8 it is drawn as its
    own escape (``\\xe9``), and a run of literal backslashes that leads into such an
    escape, or into a byte that is drawn as one, is doubled, so a file that holds the
    four characters ``\\xe9`` is not drawn like the byte ``E9``, and two different bytes
    read as two different texts. Any other backslash (``C:\\temp``, ``C:\\\u00e9``) is
    left as it is.

    *escape* is the diff's one policy (:func:`holds_non_utf8` of either side): True
    doubles such a run in every piece, valid UTF-8 or not, so a byte in one hunk and
    the text of its escape in another still read apart. None decides per piece.
    """
    if escape is not True:
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            pass
    text = data.decode("utf-8", errors="surrogateescape")
    text = _ESCAPE_LEAD.sub(lambda match: match.group(0) * 2, text)
    # Back to bytes and out again: the decoder writes each undecodable byte as its
    # escape without a Python string per byte.
    return text.encode("utf-8", errors="surrogateescape").decode("utf-8", errors="backslashreplace")


def holds_non_utf8(text: Path) -> bool:
    """Whether *text* holds a byte sequence that is not UTF-8, read in bounded pieces."""
    decoder = codecs.getincrementaldecoder("utf-8")()
    with safe_open.open_read(text) as fin:
        while True:
            piece = fin.read(_READ_PIECE * 16)
            try:
                decoder.decode(piece, final=not piece)
            except UnicodeDecodeError:
                return True
            if not piece:
                return False


def _range(count: int, start: int) -> str:
    # git's spelling: a count of one is left out.
    return f"{start}" if count == 1 else f"{start},{count}"


def _cut_utf8(data: bytes) -> bytes:
    """*data* without a UTF-8 sequence the cut split at its end."""
    end = len(data)
    back = 0
    while back < 3 and back < end and (data[end - 1 - back] & 0xC0) == 0x80:
        back += 1
    if back < end:
        lead = data[end - 1 - back]
        if lead >= 0xF0:
            need = 4
        elif lead >= 0xE0:
            need = 3
        elif lead >= 0xC0:
            need = 2
        else:
            need = 1
        if need > back + 1:
            return data[: end - 1 - back]
    return data


def read_hunks(
    patch: Path,
    hunks_bin: Path,
    start: int,
    count: int,
    *,
    max_bytes: int | None = None,
    escape: bool | None = None,
) -> list[Hunk]:
    """Segments ``start .. start + count - 1`` (0-based), clipped to those that exist.

    With *max_bytes*, the page stops before the segment that would take its patch
    text past it; the first segment is always returned. *escape* is the diff's
    drawing policy for :func:`_shown`.
    """
    total = hunk_count(hunks_bin)
    start = max(0, start)
    end = min(total, start + max(0, count))
    out: list[Hunk] = []
    if start >= end:
        return out
    used = 0
    with safe_open.open_read(hunks_bin) as idx, safe_open.open_read(patch) as fp:
        idx.seek(start * _HUNK.size)
        for i in range(start, end):
            (
                body_off,
                body_len,
                suffix_off,
                suffix_len,
                old_start,
                old_lines,
                new_start,
                new_lines,
                line_bytes,
                flags,
            ) = _HUNK.unpack(idx.read(_HUNK.size))
            cut = bool(flags & FLAG_LINE_CUT)
            # A cut segment holds one line: its marker and the first LINE_CUT_BYTES.
            size = min(body_len, 1 + LINE_CUT_BYTES) if cut else body_len
            suffix = b""
            if suffix_len:
                fp.seek(suffix_off)
                suffix = fp.read(suffix_len)
            fp.seek(body_off)
            body = fp.read(size)
            if cut:
                body = _cut_utf8(body)
            shown_bytes = max(0, len(body) - 1) if cut else 0  # the marker is not the line's
            header = (
                f"@@ -{_range(old_lines, old_start)} +{_range(new_lines, new_start)} @@"
                + suffix.decode("utf-8", errors="replace")
            )
            text = _shown(body, escape).removesuffix("\n")
            # The page is charged what it carries: a byte that is not UTF-8 is drawn as a
            # four-character escape, so the source size is not the size of the answer.
            rendered = len(header.encode("utf-8")) + 1 + len(text.encode("utf-8"))
            if max_bytes is not None and out and used + rendered > max_bytes:
                break
            used += rendered
            out.append(
                Hunk(
                    index=i,
                    old_start=old_start,
                    old_lines=old_lines,
                    new_start=new_start,
                    new_lines=new_lines,
                    header=header,
                    patch=f"{header}\n{text}" if text else header,
                    line_cut=cut,
                    line_bytes=line_bytes,
                    has_added=bool(flags & FLAG_HAS_ADDED),
                    line_next_offset=shown_bytes,
                )
            )
    return out


def index_lines(text: Path, out: Path, check: Callable[[], object] | None = None) -> int:
    """Write ``<side>.lines.bin`` for *text* to *out*; the text's line count."""
    lines = 0
    with safe_open.open_read(text) as fin, safe_open.open_write(out) as fout:
        # A final line with no newline is still a line: the walk yields it too.
        for offset, _length, _head, _newline in _iter_lines(fin, check):
            if lines % LINE_STRIDE == 0:
                fout.write(_OFFSET.pack(offset))
            lines += 1
    return lines


def index_sheets(text: Path, out: Path, check: Callable[[], object] | None = None) -> None:
    """Write ``<side>.sheets.json``: ``[[line, name], ...]`` of each ``### Sheet:`` line."""
    found: list[list[int | str]] = []
    with safe_open.open_read(text) as fin:
        for number, (_offset, _length, head, _newline) in enumerate(_iter_lines(fin, check), 1):
            if head.startswith(SHEET_HEADER):
                name = head[len(SHEET_HEADER) :].rstrip(b"\n")
                found.append([number, name.decode("utf-8", errors="replace")])
    safe_open.write_text(out, json.dumps(found))


@dataclass(frozen=True)
class SheetHeaders:
    """The ``### Sheet:`` lines of one side's text, in line order."""

    lines: list[int]
    names: list[str]

    def sheet_at(self, line: int) -> str | None:
        """The sheet line *line* belongs to: the last header at or before it."""
        at = bisect.bisect_right(self.lines, line) - 1
        return self.names[at] if at >= 0 else None


def load_sheets(sheets_json: Path) -> SheetHeaders:
    """What :func:`index_sheets` wrote; no headers when it is missing or malformed."""
    try:
        found = json.loads(safe_open.read_text(sheets_json))
    except (OSError, ValueError):
        found = None
    rows = [
        (row[0], str(row[1]))
        for row in (found if isinstance(found, list) else [])
        if isinstance(row, list) and len(row) == 2 and isinstance(row[0], int)
    ]
    return SheetHeaders(lines=[r[0] for r in rows], names=[r[1] for r in rows])


def read_lines(
    text: Path,
    lines_bin: Path,
    start: int,
    count: int,
    *,
    max_bytes: int | None = None,
    cuts: list[tuple[int, int, int]] | None = None,
    escape: bool | None = None,
) -> list[str]:
    """Lines ``start .. start + count - 1`` (1-based) of *text*, without their newline.

    A line longer than :data:`LINE_CUT_BYTES` is returned cut there, and with
    *cuts* its line number, its full byte length (without the newline) and the
    bytes of it returned (where :func:`read_line_part` goes on) are appended to it,
    so a caller can say the line is not whole. With
    *max_bytes*, the page stops before the line that would take its text past
    that many bytes, so it may hold fewer than *count*; it always holds at
    least one line when one is there. *escape* is the diff's drawing policy for
    :func:`_shown`.
    """
    if start < 1 or count <= 0:
        return []
    checkpoint = (start - 1) // LINE_STRIDE
    with safe_open.open_read(lines_bin) as idx:
        idx.seek(checkpoint * _OFFSET.size)
        raw = idx.read(_OFFSET.size)
    if len(raw) < _OFFSET.size:
        return []
    (offset,) = _OFFSET.unpack(raw)
    out: list[str] = []
    used = 0
    with safe_open.open_read(text) as fin:
        fin.seek(offset)
        skip = (start - 1) - checkpoint * LINE_STRIDE
        while len(out) < count:
            piece = fin.readline(LINE_CUT_BYTES)
            if not piece:
                break
            line = piece
            full = len(piece)
            while not piece.endswith(b"\n"):
                piece = fin.readline(_READ_PIECE)  # the rest of a cut line, skipped
                if not piece:
                    break
                full += len(piece)
            if skip:
                skip -= 1
                continue
            data = line.rstrip(b"\n")
            whole = full - (1 if piece.endswith(b"\n") else 0)
            # Cut only when bytes of the line were left unread: a line of exactly
            # LINE_CUT_BYTES is whole.
            cut = whole > len(data)
            if cut:
                data = _cut_utf8(data)
            shown = _shown(data, escape)
            # Charged as drawn (a byte that is not UTF-8 becomes a four-character escape).
            rendered = len(shown.encode("utf-8"))
            if max_bytes is not None and out and used + rendered > max_bytes:
                break
            used += rendered
            if cut and cuts is not None:
                cuts.append((start + len(out), whole, len(data)))
            out.append(shown)
    return out


@dataclass(frozen=True)
class LinePart:
    """One part of a line: its text as drawn, and where the next part starts (None: the end)."""

    text: str
    next_offset: int | None


def _seek_line(fin: IO[bytes], lines_bin: Path, line: int) -> bool:
    """Leave *fin* at the start of 1-based *line*; False when the text has no such line."""
    checkpoint = (line - 1) // LINE_STRIDE
    with safe_open.open_read(lines_bin) as idx:
        idx.seek(checkpoint * _OFFSET.size)
        raw = idx.read(_OFFSET.size)
    if len(raw) < _OFFSET.size:
        return False
    fin.seek(_OFFSET.unpack(raw)[0])
    for _ in range((line - 1) - checkpoint * LINE_STRIDE):
        while True:  # one line skipped in bounded reads, however long it is
            piece = fin.readline(_READ_PIECE)
            if not piece:
                return False
            if piece.endswith(b"\n"):
                break
    return True


def _line_reaches(fin: IO[bytes], offset: int) -> bool:
    """True when the line *fin* is at holds *offset* bytes, read in bounded pieces.

    The one test of an offset: a newline or the end of the text inside the first
    *offset* bytes means the offset lies past this line (in another line, or beyond).
    """
    left = offset
    while left:
        piece = fin.readline(min(left, _READ_PIECE))
        if not piece or piece.endswith(b"\n"):
            return False
        left -= len(piece)
    return True


def read_line_part(
    text: Path, lines_bin: Path, line: int, offset: int, *, escape: bool | None = None
) -> LinePart | None:
    """Bytes *offset* onward of 1-based *line* of *text*, at most :data:`LINE_CUT_BYTES`.

    A part is cut on a UTF-8 boundary like the first, and *next_offset* is the byte
    of the line the following part starts at. None when the text has no such line
    or *offset* is not inside it. *escape* is the diff's drawing policy for
    :func:`_shown`, so every part draws a byte the way the hunk did.
    """
    if line < 1 or offset < 0:
        return None
    with safe_open.open_read(text) as fin:
        if not _seek_line(fin, lines_bin, line):
            return None
        if not _line_reaches(fin, offset):
            return None
        # One byte past a part: a part that ends right before the newline is the last.
        piece = fin.readline(LINE_CUT_BYTES + 1)
    if not piece:
        return None  # past the last line: no bytes, whatever the offset
    if piece.endswith(b"\n") or len(piece) <= LINE_CUT_BYTES:
        return LinePart(text=_shown(piece.removesuffix(b"\n"), escape), next_offset=None)
    data = _cut_utf8(piece[:LINE_CUT_BYTES])
    return LinePart(text=_shown(data, escape), next_offset=offset + len(data))
