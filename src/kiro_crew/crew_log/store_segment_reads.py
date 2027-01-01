"""Reading one segment's bytes: the bounded tail window, entry iteration, the header line.

``_scan_tail`` reads the file's end (``_TAIL_WINDOW``) and reports the newest seq, torn
bytes and emptiness as a ``_Tail``. ``_iter_entries`` and ``_iter_entries_located`` stream
every parseable entry, the latter with the byte offset each record begins at (bounded by
``_Bounded``); ``_read_header_line``, ``_read_first_entry_seq`` and ``read_head`` read the
top of a segment; and ``_anchor_exists`` proves a ``thread`` anchor parses. Nothing here
writes. A new read of a segment's raw records goes here.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kiro_crew.crew_log.errors import CODE_BAD_SEGMENT, CrewLogError
from kiro_crew.crew_log.schema import MAX_ENTRY_BYTES, Entry, parse_header
from kiro_crew.crew_log.store_paths import _segment_first_seq
from kiro_crew.jsonl_util import (
    UnreadableRecord,
    bounded_raw_records_with_offsets,
    strict_raw_records,
)

#: How much of the file's end a tail read covers. One maximum-size entry plus
#: slack, so the newest complete line is inside the window even when it is the
#: largest line the format allows.
_TAIL_WINDOW = 64 * 1024 + 8 * 1024


def read_head(path: Path) -> "tuple[dict[str, Any] | None, Entry | None, bool]":
    """Line 1 of *path* parsed as its header object, line 2 as its first entry,
    and whether a line 2 EXISTS at all.

    Header and entry are ``None`` when absent or when they cannot be delivered
    intact -- the abort posture of :func:`_read_header_line`, for the same
    reason: skipping a damaged line 1 would hand back an ENTRY as the header, a
    wrong answer rather than a missing one. The third value is what lets a
    caller tell two ``None`` entries apart: a header with NO line behind it is a
    normal transient (the emitter creates the file and appends
    ``session/opened`` in two writes, and a read can land between them), while
    a line that is there and does not parse is damage, and a caller that cached
    nothing for it would read it again forever.

    A line 2 with no terminator that does not parse is the transient, not the
    damage: the read landed inside the append, and the same bytes complete on
    the same inode a moment later. Reporting it as "no line behind the header
    yet" keeps a caller from caching a refusal it would otherwise hold for as
    long as the file exists. A terminated line that does not parse, and an
    unterminated one that does parse (the write landed short of its newline),
    are both final and reported as such.

    A file that cannot be opened or read raises the :class:`OSError` as is.
    Every ``None`` above is a verdict on bytes this function saw; a read that
    failed saw none, and reporting it as damage would let a caller cache a
    permanent refusal for a moment's I/O fault (or for a unit retention removed
    between the caller's ``stat`` and this open). The caller decides whether
    that is a retry next pass or a unit that is gone.
    """
    from kiro_crew.edition_locks import runtime_fabric_on

    with open(path, "rb") as source:
        if runtime_fabric_on():
            from kiro_crew.crew_log import segment_head_fabric  # noqa: PLC0415 -- on only

            source = segment_head_fabric.head_lines(source)
        records = iter(strict_raw_records(source, path, cap=MAX_ENTRY_BYTES))
        try:
            raw_header = next(records, b"").strip()
        except UnreadableRecord:
            return None, None, False
        header = _parses_to_object(raw_header) if raw_header else None
        if not header:
            return None, None, False
        try:
            raw_entry = next(records, None)
        except UnreadableRecord:
            return header, None, True
    if raw_entry is None:
        return header, None, False
    parsed = _parses_to_object(raw_entry.strip())
    if parsed is None and not raw_entry.endswith((b"\n", b"\r")):
        # Mid-append: nothing final to report yet.
        return header, None, False
    entry = None if parsed is None else Entry.from_dict(parsed)
    return header, entry, True


@dataclass(frozen=True)
class _Tail:
    """What a bounded read of the file's end says about its state.

    ``torn_offset`` and ``needs_newline`` are mutually exclusive: the trailing
    unterminated bytes either parse (the newline was lost, keep the record) or
    they do not (a crash artifact, drop it).

    ``window`` is the bytes that were read, already stripped of any torn tail,
    and ``at_start`` says whether they reach the beginning of the file. Both are
    carried so a caller that needs a SECOND answer about the tail -- does this
    seq exist -- can have it without a second read, and without this function
    parsing the whole window for a caller that does not ask.
    """

    last_seq: int
    torn_offset: int | None
    needs_newline: bool
    empty: bool
    window: bytes = b""
    at_start: bool = True


def _parses_to_object(blob: bytes) -> dict[str, Any] | None:
    """*blob* as a JSON object, or ``None``. Never raises."""
    try:
        parsed = json.loads(blob.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        # RecursionError: a record nested past the stack limit fits well under
        # MAX_ENTRY_BYTES, and it is a RuntimeError, so ValueError misses it.
        return None
    return parsed if isinstance(parsed, dict) else None


def _seq_of(blob: bytes) -> int | None:
    """The ``seq`` of the entry *blob* encodes, or ``None`` when it has none."""
    parsed = _parses_to_object(blob)
    if parsed is None:
        return None
    entry = Entry.from_dict(parsed)
    return None if entry is None else entry.seq


def _scan_tail(path: Path) -> _Tail:
    """Read the end of *path* and report seq, torn bytes, and emptiness."""
    size = path.stat().st_size
    if size == 0:
        return _Tail(last_seq=0, torn_offset=None, needs_newline=False, empty=True)
    window = min(size, _TAIL_WINDOW)
    with open(path, "rb") as handle:
        handle.seek(size - window)
        blob = handle.read(window)
    at_start = window == size

    torn_offset: int | None = None
    needs_newline = False
    if not blob.endswith(b"\n"):
        cut = blob.rfind(b"\n")
        trailing = blob[cut + 1 :]
        if _parses_to_object(trailing) is not None:
            needs_newline = True
        else:
            torn_offset = size - len(trailing)
            blob = blob[: cut + 1]

    segments = blob.split(b"\n")
    if not at_start:
        # The window may begin mid-line; that first fragment is not a record.
        segments = segments[1:]
    last_seq = 0
    for segment in reversed(segments):
        stripped = segment.strip()
        if not stripped:
            continue
        seq = _seq_of(stripped)
        if seq is not None:
            last_seq = seq
            break
    if last_seq == 0 and not at_start:
        # Every line in the window was the header-less kind or damaged; only a
        # full scan can answer, and it is the rare path by construction.
        last_seq = _full_scan_last_seq(path)
    return _Tail(
        last_seq=last_seq,
        torn_offset=torn_offset,
        needs_newline=needs_newline,
        empty=False,
        window=blob,
        at_start=at_start,
    )


def _anchor_exists(path: Path, seq: int, tail: _Tail) -> bool:
    """Whether *seq* names a PARSEABLE entry in *path*.

    A thread pointing at a line no reader can parse is a pointer to nothing, so
    the range check ``1 <= seq <= last_seq`` is not enough on its own: a damaged
    interior line at exactly that seq is skipped by every reader, and the group
    would hang off an anchor that never appears.

    Bounded, in three steps, so proving this costs an ordinary append nothing:

    1. The window is already in memory, so an anchor inside it is free. A thread
       anchor is normally recent, which is exactly where that lands.
    2. If the window reached the start of the file, its answer is complete -- the
       whole file was examined.
    3. Only an anchor OLDER than the window falls back to a scan, and that scan
       stops AT the anchor instead of reading to the end.

    An append that passes no ``thread`` never calls this, so the bounded-tail
    cost of the ordinary write path is unchanged.

    An anchor BELOW *path*'s first seq is in an earlier segment of a rolled log: the
    segment holding it is the newest one that starts at or below it, and is scanned
    up to the anchor the same way.
    """
    first = _segment_first_seq(path)
    if first is not None and seq < first:
        holders = [
            (start, child)
            for child in path.parent.iterdir()
            if (start := _segment_first_seq(child)) is not None
            and start <= seq
            and _has_content(child)
        ]
        if not holders:
            return False
        older = max(holders, key=lambda pair: pair[0])[1]
        for entry in _iter_entries(older):
            if entry.seq == seq:
                return True
            if entry.seq > seq:
                return False
        return False
    segments = tail.window.split(b"\n")
    if not tail.at_start:
        segments = segments[1:]
    for segment in segments:
        stripped = segment.strip()
        if stripped and _seq_of(stripped) == seq:
            return True
    if tail.at_start:
        return False
    for entry in _iter_entries(path):
        if entry.seq == seq:
            return True
        if entry.seq > seq:
            return False
    return False


def _full_scan_last_seq(path: Path) -> int:
    """The highest seq any parseable line carries. The fallback path only."""
    highest = 0
    for entry in _iter_entries(path):
        if entry.seq > highest:
            highest = entry.seq
    return highest


#: The span a seq bisect stops narrowing at; the walk then reads at most this much
#: below the wanted seq: about 36 records at the busy host's mean of 450 bytes, and
#: under ``read_budget.K`` for records down to 64 bytes.
_SEEK_SPAN = 16 * 1024


def _offset_below(path: Path, seq: int, end: int) -> int:
    """A record start in *path* below its first entry at or above *seq*, or 0.

    Bisects the bytes: a probe skips to the next newline and decodes that one record,
    so a seek costs about log2(size / ``_SEEK_SPAN``) decodes instead of every record
    below *seq*. Only a COMPLETE record whose seq is below *seq* moves the low end, so
    a damaged, torn or over-cap probe only makes the walk start earlier. 0 means "read
    from the top", which is also the answer to any read error.

    shortcut: assumes seq rises through the file, which the append-only writer
    guarantees; a file damaged out of order can lose an entry to a seek. Only the
    rendering reads (``strict_seq=False``, ``get``, ``page``) use it.
    """
    try:
        with open(path, "rb") as source:
            if not source.readline(MAX_ENTRY_BYTES + 1).endswith(b"\n"):
                return 0  # an over-cap or torn header: no boundary to start from
            first = low = source.tell()
            high = end
            while high - low > _SEEK_SPAN:
                mid = (low + high) // 2
                source.seek(mid)
                # The record *mid* falls inside. A capped read that stops short of its
                # newline is inside an over-cap line, so ``at`` is no record start.
                skipped = source.readline(MAX_ENTRY_BYTES + 1)
                at = source.tell()
                raw = source.readline(MAX_ENTRY_BYTES + 1)
                found = None
                if skipped.endswith(b"\n") and raw.endswith(b"\n") and at + len(raw) <= high:
                    found = _seq_of(raw.strip())
                if found is not None and found < seq:
                    low = at
                else:
                    high = mid
    except OSError:
        return 0
    return 0 if low == first else low


def _has_content(path: Path) -> bool:
    """Whether *path* holds any bytes. A zero-byte file reads as absent.

    ``create`` and ``open`` need the same answer: an empty file is not a crew log
    and never was one, so treating it as existing would strand a unit on a file
    that carries nothing to protect.
    """
    try:
        return path.stat().st_size > 0
    except FileNotFoundError:
        return False


class _Bounded:
    """A binary reader that stops at byte *end* of *source*.

    What :func:`_iter_entries` reads through when a caller fixed the end under the
    append lock: bytes past it may be an append whose fsync has not returned, and a
    line read from them can be truncated away a moment later. Only the two calls the
    record framer makes are offered, so a new one fails loudly rather than reading
    past the end.
    """

    def __init__(self, source: Any, end: int) -> None:
        self._source = source
        self._end = end

    def tell(self) -> int:
        return int(self._source.tell())

    def readline(self, size: int = -1) -> bytes:
        left = self._end - self.tell()
        if left <= 0:
            return b""
        return bytes(self._source.readline(left if size < 0 else min(size, left)))


def _frame_digest_update(digest: Any, start: int, end: int, frame: "bytes | None") -> None:
    digest.update(start.to_bytes(8, "big") + end.to_bytes(8, "big"))
    digest.update(b"\0" if frame is None else b"\1" + frame)


class ConsumedSpan:
    """A digest of exactly the records a walk framed, per segment, to re-check later.

    The savepoint write's (size, mtime) fingerprint cannot see a same-size rewrite
    that lands inside one mtime tick, and the extent's fixed tail digest cannot see
    one further back than its tail. This covers the whole range the pass consumed
    and nothing else: each framed record's offsets and bytes are hashed as the walk
    reads them, so nothing is read twice on the way in, and :meth:`holds` frames the
    same range from disk again and compares. Bytes below the first framed record or
    past the last one are outside the range and never change the answer.
    """

    def __init__(self) -> None:
        self._spans: "dict[str, list[Any]]" = {}
        self._spoiled = False

    def spoil(self) -> None:
        """Make :meth:`holds` refuse: the state was not folded from the recorded walk."""
        self._spoiled = True

    def tap(self, segment: str, start: int, end: int, frame: "bytes | None") -> None:
        """Record one framed record of *segment*."""
        span = self._spans.get(segment)
        if span is None:
            span = self._spans[segment] = [start, end, hashlib.sha256()]
        span[1] = end
        _frame_digest_update(span[2], start, end, frame)

    @property
    def consumed_bytes(self) -> int:
        """How many bytes :meth:`holds` re-reads: the framed range of every segment."""
        return sum(end - start for start, end, _digest in self._spans.values())

    def holds(self, directory: Path, unit_id: str) -> bool:
        """Whether every recorded range under *directory* still frames to the same digest.

        Counted in the read budget under *unit_id*, as the same records the pass folded:
        they are its own delta, read a second time, never a walk of the prefix.
        """
        from kiro_crew.crew_log import read_budget

        if self._spoiled:
            return False
        framed = [0]
        try:
            return self._holds(directory, framed)
        finally:
            read_budget.count_read(unit_id, "span", framed[0], framed[0])

    def _holds(self, directory: Path, framed: "list[int]") -> bool:
        for segment, (start, end, digest) in self._spans.items():
            again = hashlib.sha256()
            try:
                with open(directory / segment, "rb") as raw_source:
                    raw_source.seek(start)
                    bounded: Any = _Bounded(raw_source, end)
                    for at, stop, frame in bounded_raw_records_with_offsets(
                        bounded,
                        directory / segment,
                        cap=MAX_ENTRY_BYTES,
                        label="crew log",
                    ):
                        framed[0] += 1
                        _frame_digest_update(again, at, stop, frame)
            except OSError:
                return False
            if again.digest() != digest.digest():
                return False
        return True


def _iter_entries(path: Path, end: int | None = None) -> Iterator[Entry]:
    """Every parseable entry in *path*, oldest first, header excluded.

    A projection of :func:`_iter_entries_located`, which owns the framing, the skip
    posture and the strict per-record decode. One implementation rather than two, so
    a reader that wants byte offsets and one that does not cannot come to disagree
    about where a record begins or whether it counts.
    """
    for entry, _at in _iter_entries_located(path, end):
        yield entry


def _iter_entries_located(
    path: Path,
    end: int | None = None,
    *,
    start: int = 0,
    contains: bytes | None = None,
    span: "ConsumedSpan | None" = None,
    missing_ok: bool = True,
) -> "Iterator[tuple[Entry, int]]":
    """Every parseable entry in *path* and the byte offset its record begins at.

    A *path* that is gone reads as no entries, or raises ``FileNotFoundError`` when
    *missing_ok* is false (a read under a held listing, which must not fold it empty).

    *end*, when given, is the byte offset the read stops at (see :class:`_Bounded`).

    *span*, when given, is told every framed record, skipped ones included (see
    :class:`ConsumedSpan`).

    *start* is where the read BEGINS, and it is how a reader resumes at a record it
    has already located instead of walking to it. Zero reads the file from the top,
    where record 1 is the header and is skipped; any other value is already past the
    header, so nothing is skipped there -- a resumed read that dropped its first
    record would silently lose the entry the caller seeked to.

    The offset is the record's OWN start, taken from the framing layer rather than
    accumulated here, so an over-cap record -- which the framer discards in full,
    terminator included -- cannot leave every later offset short by its length.

    A malformed interior line is SKIPPED, not raised on: the log is append-only
    and one damaged line must not hide the history in front of it. The file is
    streamed line by line, so a large crew log costs one line of memory, not its
    size.

    Decoding is STRICT and per line. Replacement-decoding would be the wrong
    kind of tolerance here: invalid bytes inside a JSON string can decode into
    still-valid JSON, so a damaged line would be yielded with silently altered
    values instead of skipped -- handing a consumer corrupted data as authority,
    which is precisely what a record that calls itself the authority must never
    do. Byte damage is this machinery's expected adversary, so an undecodable
    line is damage and is skipped exactly like unparseable JSON.

    The file is read in BINARY mode and framed by
    :func:`jsonl_util.bounded_raw_records_with_offsets`, so no universal-newline
    translation can rewrite the bytes on the way in, and one planted line cannot
    cost more than :data:`MAX_ENTRY_BYTES` of memory however long it is. That cap is
    the format's own write limit, so a longer line is not something this writer
    produced: it is damage, and the skip posture already applies to damage.
    """
    try:
        with open(path, "rb") as raw_source:
            if start:
                raw_source.seek(start)
            source: Any = raw_source if end is None else _Bounded(raw_source, end)
            for index, (at, stop, raw) in enumerate(
                bounded_raw_records_with_offsets(
                    source, path, cap=MAX_ENTRY_BYTES, label="crew log"
                )
            ):
                if span is not None:
                    span.tap(path.name, at, stop, raw)
                if index == 0 and not start:
                    continue  # the header
                if raw is None:
                    continue  # an over-cap record, reported so a resumer can step past it
                stripped = raw.strip()
                if not stripped:
                    continue
                if contains is not None and contains not in stripped:
                    continue  # the caller's prefilter: never decoded (``CrewLog.iter_from``)
                parsed = _parses_to_object(stripped)
                if parsed is None:
                    continue
                entry = Entry.from_dict(parsed)
                if entry is not None:
                    yield entry, at
    except FileNotFoundError:
        if not missing_ok:
            raise
        return


def _read_header_line(path: Path) -> bytes | None:
    """Line 1 of *path* as raw bytes, or ``None`` when there is no usable one.

    Bytes, not text: the caller decodes strictly and reports a header it cannot
    decode as ``bad_header`` rather than accepting a replacement-decoded one.

    Framed with the ABORT posture (:func:`jsonl_util.strict_raw_records`) where
    the entry read below uses the skip posture, and the difference is the point.
    Skipping an over-cap line 1 would hand back line 2 -- an ENTRY -- as though it
    were the header, which is a wrong answer rather than a missing one. Raising
    instead becomes ``None`` here, and ``None`` is what the caller reports as a
    bad header, so an unreadable line 1 fails closed on the identity of the unit.
    """
    from kiro_crew.edition_locks import runtime_fabric_on

    try:
        with open(path, "rb") as source:
            if runtime_fabric_on():
                from kiro_crew.crew_log import segment_head_fabric  # noqa: PLC0415 -- on only

                source = segment_head_fabric.head_lines(source)
            for raw in strict_raw_records(source, path, cap=MAX_ENTRY_BYTES):
                return raw.strip()
    except FileNotFoundError:
        return None
    except UnreadableRecord:
        return None
    return None


def _read_first_entry_seq(path: Path) -> int | None:
    """Seq on the physical first entry line, or ``None`` when unreadable.

    Filename provenance applies only when that line carries a usable entry. A
    damaged first record has no sequence claim to compare and remains subject to
    the same per-record skip posture as any later damaged record.
    """
    from kiro_crew.edition_locks import runtime_fabric_on

    try:
        with open(path, "rb") as source:
            if runtime_fabric_on():
                from kiro_crew.crew_log import segment_head_fabric  # noqa: PLC0415 -- on only

                source = segment_head_fabric.head_lines(source)
            records = iter(strict_raw_records(source, path, cap=MAX_ENTRY_BYTES))
            next(records, None)  # header
            raw = next(records, b"").strip()
    except FileNotFoundError:
        return None
    except UnreadableRecord:
        return None
    parsed = _parses_to_object(raw)
    entry = None if parsed is None else Entry.from_dict(parsed)
    return None if entry is None else entry.seq


def _check_segment_provenance(path: Path, *, kind: str, unit_id: str, version: int) -> None:
    """Check the segment header and its filename against the first entry."""
    raw_header = _read_header_line(path)
    parsed_header = None if not raw_header else _parses_to_object(raw_header)
    try:
        segment_header = parse_header(
            parsed_header,
            kind=kind,
            unit_id=unit_id,
        )
    except CrewLogError as exc:
        raise CrewLogError(
            f"segment {path.name} has an invalid header: {exc}",
            code=CODE_BAD_SEGMENT,
            field=exc.field,
        ) from exc
    if segment_header.version != version:
        raise CrewLogError(
            f"segment {path.name} has schema version {segment_header.version}, "
            f"but this crew log uses {version}",
            code=CODE_BAD_SEGMENT,
            field="version",
        )

    declared_first = _segment_first_seq(path)
    actual_first = _read_first_entry_seq(path)
    if actual_first is not None and actual_first != declared_first:
        raise CrewLogError(
            f"segment {path.name} declares first seq {declared_first} in its filename, "
            f"but its first entry is seq {actual_first}",
            code=CODE_BAD_SEGMENT,
            field="seq",
        )
