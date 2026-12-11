"""Streaming redaction: ``feed(chunk) -> safe output``, ``flush() -> the rest``.

Each feed runs the whole-text detectors over ``context + pending``, where context is
the last ``CONTEXT`` characters already committed (raw, for look-behind only). Output
is committed up to the commit point, the earliest of:

- the start of any unit a detector reports undecided (a token run, header or block,
  known-key value or Identifier still running at the end of the window, or a pairing
  candidate whose 300-character window is not complete yet);
- ``len - TAIL``, so a proper prefix of any anchor literal is never committed;
- the start of any resolved hit crossing that point.

Every hold is bounded by its unit's maximum length, so pending text is bounded. Two
tokens written with nothing between them are one unit, held up to both tokens'
maximum lengths (two JWTs: about 32,000 characters). A unit that is decided while
still running (an unterminated private-key block past ``max_block``; a session-token
run, or an encoded run with a text head, past 4 KiB) is replaced and the stream
discards input to that unit's own end: the end of the text, or the end of the run.
The private-key scan of each window starts where the last committed block's END
line ended, as whole text resumes it, so a BEGIN inside a block whose own BEGIN
has left the look-behind is not read as a new header.
Chunked output and spans therefore equal the whole-text result at every split, with one
exception that only masks more. A header, cookie or command-line value still running
past 4 KiB (``headers._HOLD_MAX``) is replaced from its start and the stream discards
the rest of its line, even text the whole text keeps: a stream past the bound does
not keep the line's start, which the readers of that text read it from. When the
discarded line names a private-key block (a BEGIN line), whose body can run past the
line's end, the stream discards the rest of the text (:func:`line_tail`).

A dropped line can also end in text a value on a later line is read with: an
``Authorization`` scheme, an AWS key ID, a ``.netrc`` entry. The whole text reads that
pair through any run of blanks or line breaks after the scheme and, in the credential
plan, through any run of default-ignorable characters, so the raw look-behind loses it
to a run longer than ``CONTEXT``. From a line drop on, a stream therefore keeps a second
look-behind, the text read that way (:func:`left`), until nothing of the dropped line
is left in it, and reads each window after both (:func:`read_again`). The second read
only adds Secret hits and holds, so past a run it cut short the stream can mask more
than the whole text does, never less. A scheme only the second look-behind holds does
not hold the blanks and line breaks before its value (:func:`open_after_runs`): they
are sent as they come, so every hold stays bounded by its unit.
"""

from __future__ import annotations

from dataclasses import replace

import kiro_crew.security.redaction as redaction
from kiro_crew.default_ignorable import DEFAULT_IGNORABLE

from .charsets import B64STD, run_end
from .encoded import RUN_CHARS
from .engine import render, resolve, scan
from .headers import _BLANKS, cookie_look_behind
from .model import SECRET, TAG, TAIL_ALL, TAIL_B64RUN, TAIL_ENCRUN, TAIL_LINE, Hit, Span
from .table import TABLE

# Look-behind kept from committed text: covers the pairing window (300 + 40 + 21),
# line leads (64), key-token expansion (64) and URL schemes (32) with margin.
CONTEXT = 1024
# Longer than every anchor literal (``github_pat_``, key spellings, ``-----BEGIN ``,
# URL scheme plus ``://``), so a partial anchor is always held.
TAIL = 47
#: The characters each run tail drops.
_RUN_TAILS = {TAIL_B64RUN: B64STD, TAIL_ENCRUN: RUN_CHARS}
#: What :func:`line_tail` reads a dropped line for: the private-key BEGIN markers, and
#: the characters it reads them through.
_BEGINS = tuple({row.begin for row in TABLE.armour})
_IGNORABLE = dict.fromkeys(DEFAULT_IGNORABLE)
#: The longest run of blanks, and of line breaks, :func:`left` keeps. A header is read
#: through five such runs (after its name, its separator and its scheme, the line breaks
#: and the blanks after them), so the name, the scheme and the pairing window all stay inside
#: ``CONTEXT`` whatever the runs' lengths were.
RUN_KEEP = 64
#: Each blank as a space and CR as LF, so a run of either kind is one repeated character.
_RUN_MASK = {**{ord(c): " " for c in _BLANKS}, ord("\r"): "\n"}
_LONG_RUNS = (" " * (RUN_KEEP + 1), "\n" * (RUN_KEEP + 1))
#: What a header reads through between its scheme and a value on a later line.
_SEPARATORS = _BLANKS + "\r\n"


def discard(tail: str, pad: int, chunk: str) -> tuple[int, int, bool]:
    """``(dropped, pad, done)`` for a replaced unit's continuation in ``chunk``.

    ``tail`` is :data:`~.model.TAIL_ALL` (the unit runs to the end of the text: drop
    everything), :data:`~.model.TAIL_LINE` (drop up to the line's CR or LF, which
    stays) or a run tail (drop the rest of the run and at most two ``=`` after it).
    ``pad`` counts the ``=`` already dropped.
    """
    if tail == TAIL_ALL:
        return len(chunk), pad, False
    if tail == TAIL_LINE:
        i = next((k for k, ch in enumerate(chunk) if ch in "\r\n"), len(chunk))
        return i, pad, i < len(chunk)
    i = 0
    if pad == 0:
        i = len(chunk) - len(chunk.lstrip(_RUN_TAILS[tail]))
    while i < len(chunk) and chunk[i] == "=" and pad < 2:
        pad += 1
        i += 1
    return i, pad, not (i == len(chunk) and pad < 2)


def span_tail(hits: list[Hit], tail_hit: Hit, text: str) -> tuple[str, str]:
    """``(tail, seen)``: how far the drop of *tail_hit* runs, the Secret span a stream
    is about to replace in *text*: the furthest any unit that ends the span runs. A
    unit that runs to the end of the text (an unterminated private-key block)
    outranks a held value's line, and that line outranks a run, which cannot pass a
    line's end. *seen* is :func:`line_tail`'s, for a line drop."""
    tails = {
        h.tail
        for h in hits
        if h.tier == SECRET and h.tail and h.end == tail_hit.end and h.start >= tail_hit.start
    }
    if TAIL_ALL in tails:
        return TAIL_ALL, ""
    if TAIL_LINE in tails:
        return line_tail("", text[tail_hit.start :])
    return tail_hit.tail, ""


def line_tail(seen: str, dropped: str) -> tuple[str, str]:
    """``(tail, seen)`` for a line drop that drops *dropped* next:
    :data:`~.model.TAIL_LINE`, or :data:`~.model.TAIL_ALL` once the dropped text names
    a private-key block. That block's body can run past the line's end, and its BEGIN
    line, which the whole text masks it by, is dropped: the rest of the text goes too.

    The marker is read as the credential plan reads it, with default-ignorable
    characters (``U+200B``) removed, and in each reading of control codes. *seen* is the
    last :data:`CONTEXT` characters of the text dropped so far with those characters
    removed, so a marker split across chunks, however many of them lie inside it, is
    still found while the marker, with the control codes inside it, fits in that length."""
    seen += dropped.translate(_IGNORABLE)
    reads = (seen, *(reader.sub("", seen) for reader in redaction._CONTROL_READERS))
    tail = TAIL_ALL if any(begin in read for read in reads for begin in _BEGINS) else TAIL_LINE
    return tail, seen[-CONTEXT:]


def _cut_runs(text: str) -> str:
    """*text* with each run of blanks, and each run of line breaks, cut to its first
    :data:`RUN_KEEP` characters. One pass: each kind's next long run is looked up again
    only once the scan has passed it."""
    mask = text.translate(_RUN_MASK)
    found = [mask.find(run) for run in _LONG_RUNS]
    out: list[str] = []
    pos = 0
    while max(found) != -1:
        at = min(k for k in found if k != -1)
        out.append(text[pos : at + RUN_KEEP])
        pos = run_end(mask, at, mask[at])
        found = [
            k if k == -1 or k >= pos else mask.find(run, pos)
            for k, run in zip(found, _LONG_RUNS, strict=True)
        ]
    out.append(text[pos:])
    return "".join(out)


def left(context: str, kept: str, room: int, text: str, tail: str = "") -> tuple[str, str, int]:
    """``(context, kept, room)`` once *text* has left a stream: sent, or dropped as *tail*.

    *context* is the look-behind as written, its last ``CONTEXT`` characters. *kept* is
    the look-behind as the whole text is read, kept from a line drop
    (:data:`~.model.TAIL_LINE`) on. The readers that pair a value with text on an
    earlier line skip a run however long it is: ``headers._header`` the blanks and line
    breaks after a scheme, the credential plan's second read every default-ignorable
    character. So the raw suffix loses the scheme, key ID or ``.netrc`` entry a dropped
    line ended in to a run longer than ``CONTEXT``. A line drop starts *kept* from
    *context*; from then on every text that leaves is added to it with those characters
    removed and each run of blanks or of line breaks cut to :data:`RUN_KEEP`. *room* is
    how many more characters *kept* takes: once ``CONTEXT`` have been added since the
    last line drop nothing of a dropped line is left in it, and it is empty again.
    """
    if tail == TAIL_LINE:
        kept, room = (kept or context) + text, CONTEXT
        kept = _cut_runs(kept.translate(_IGNORABLE))[-CONTEXT:]
    elif kept:
        read = _cut_runs(kept + text.translate(_IGNORABLE))
        room -= len(read) - len(kept)
        kept = read[-CONTEXT:] if room > 0 else ""
    # The raw look-behind keeps a running Cookie line's name in front of its tail
    # (:func:`.headers.cookie_look_behind`).
    return cookie_look_behind(context + text, CONTEXT), kept, room


def open_after_runs(window: str, base: int, open_from: int | None) -> int | None:
    """*open_from* of a read after *kept* (:func:`left`), where the read's text starts
    at *base* in *window*: a unit that began before *base* holds the text only from its
    first character that is neither a blank nor a line break, and not at all while
    there is none. Such a unit is a scheme waiting for its value, and the stream sends
    the run between them: *kept* carries the scheme through a run of any length, so
    holding the run would hold, and read again on every feed, text without bound.
    """
    if open_from is None or open_from > base:
        return open_from
    at = run_end(window, base, _SEPARATORS)
    return None if at == len(window) else at


def read_again(
    kept: str, text: str, final: bool, armour_from: int, base: int
) -> tuple[list[Hit], int | None]:
    """``(hits, open_from)`` of *text* read after *kept* (:func:`left`), in the offsets
    of a window where *text* starts at *base*: the hits that start in *text*, and the
    earliest undecided unit (:func:`open_after_runs`). ``armour_from`` is an offset in
    *text*, negative before it.
    """
    origin, window = len(kept), kept + text
    result = scan(window, final=final, origin=origin, armour_from=max(0, origin + armour_from))
    shift = base - origin
    hits = [
        replace(
            h,
            start=h.start + shift,
            end=h.end + shift,
            anchor=h.anchor if h.anchor < 0 else max(0, h.anchor + shift),
        )
        for h in result.hits
        if h.start >= origin
    ]
    opened = open_after_runs(window, origin, result.open_from)
    return hits, None if opened is None else opened + shift


def with_again(resolved: list[Hit], again: list[Hit]) -> list[Hit]:
    """*resolved* joined with the Secret hits a second read resolved to (*again*):
    every Secret span of *resolved* stays, since only Secret hits are added."""
    return resolve(resolved + [h for h in resolve(again) if h.tier == SECRET])


class StreamRedactor:
    def __init__(self) -> None:
        self._ctx = ""
        # The look-behind as the whole text is read, and its room (:func:`left`).
        self._kept = ""
        self._room = 0
        self._pending = ""
        self._pos = 0  # input offset of the start of ``_pending``
        self._spans: list[Span] = []
        self._mode = ""
        self._pad = 0
        self._open_span: tuple[int, str, str] | None = None
        self._closed = False
        # Input offset where the last committed private-key block's END line ends.
        self._armour_from = 0
        # The end of the line a line drop has dropped so far (:func:`line_tail`).
        self._seen = ""

    @property
    def spans(self) -> list[Span]:
        """Spans committed so far, over input offsets, in text order."""
        return list(self._spans)

    def feed(self, chunk: str) -> str:
        if self._closed:
            raise ValueError("feed after flush")
        if self._mode:
            chunk = self._discard(chunk)
            if self._mode:
                return ""
        if not chunk:
            return ""
        self._pending += chunk
        return self._commit(final=False)

    def flush(self) -> str:
        if self._closed:
            return ""
        self._closed = True
        if self._mode:
            self._close_open_span(self._pos)
            self._mode = ""
            return ""
        return self._commit(final=True)

    # ── internals ──

    def _discard(self, chunk: str) -> str:
        """Drop input belonging to a unit already replaced; return what follows it."""
        i, self._pad, done = discard(self._mode, self._pad, chunk)
        if self._mode == TAIL_LINE:
            self._mode, self._seen = line_tail(self._seen, chunk[:i])
            if self._mode == TAIL_ALL:
                i, done = len(chunk), False
        self._pos += i
        if self._mode != TAIL_ALL:
            self._left(chunk[:i], self._mode)
        if not done:
            return ""
        self._close_open_span(self._pos)
        self._mode = ""
        self._pad = 0
        return chunk[i:]

    def _left(self, text: str, tail: str = "") -> None:
        self._ctx, self._kept, self._room = left(self._ctx, self._kept, self._room, text, tail)

    def _close_open_span(self, end: int) -> None:
        if self._open_span is not None:
            start, rule_id, tier = self._open_span
            self._spans.append((start, end, rule_id, tier))
            self._open_span = None

    def _record(self, resolved: list[Hit], lo: int, hi: int, offset: int) -> None:
        for h in resolved:
            if h.start >= lo and h.end <= hi:
                self._spans.append((h.start + offset, h.end + offset, h.rule_id, h.tier))

    def _note_blocks(self, blocks: tuple[tuple[int, int], ...], cut: int, offset: int) -> None:
        """Keep where whole text resumes its private-key scan after a committed BEGIN."""
        for begin, end in blocks:
            if begin < cut:
                self._armour_from = max(self._armour_from, end + offset)

    def _commit(self, final: bool) -> str:
        window = self._ctx + self._pending
        base = len(self._ctx)
        offset = self._pos - base
        result = scan(
            window, final=final, origin=base, armour_from=max(0, self._armour_from - offset)
        )
        hits, open_from = [h for h in result.hits if h.start >= base], result.open_from
        resolved = resolve(hits)
        if self._kept and self._kept != self._ctx:
            again, opened = read_again(
                self._kept, self._pending, final, self._armour_from - self._pos, base
            )
            hits, resolved = hits + again, with_again(resolved, again)
            if opened is not None:
                open_from = opened if open_from is None else min(open_from, opened)
        n = len(window)
        if final:
            cut = n
        else:
            tail_hit = next(
                (h for h in resolved if h.tier == SECRET and h.tail and h.end == n), None
            )
            if tail_hit is not None and (open_from is None or open_from >= tail_hit.start):
                self._note_blocks(result.armour_blocks, tail_hit.start, offset)
                tail, self._seen = span_tail(hits, tail_hit, window)
                return self._start_discard(window, base, offset, resolved, tail_hit, tail)
            cut = n - TAIL
            if open_from is not None:
                cut = min(cut, open_from)
            cut = max(cut, base)
            moved = True
            while moved:
                moved = False
                for h in resolved:
                    # A hit not yet committed keeps the text it was decided from
                    # (its anchor) in the window, so a later feed decides it alike.
                    first = h.start if h.anchor < 0 else min(h.start, h.anchor)
                    # Retreat only while the cut moves back; a hit decided from
                    # committed text (anchor below base) holds the window whole.
                    if first < cut < h.end and max(base, first) < cut:
                        cut = max(base, first)
                        moved = True
        out = render(window, resolved, base, cut)
        self._record(resolved, base, cut, offset)
        self._note_blocks(result.armour_blocks, cut, offset)
        self._left(window[base:cut])
        self._pending = window[cut:]
        self._pos += cut - base
        return out

    def _start_discard(
        self, window: str, base: int, offset: int, resolved: list[Hit], tail_hit: Hit, tail: str
    ) -> str:
        out = render(window, resolved, base, tail_hit.start) + TAG
        self._record(resolved, base, tail_hit.start, offset)
        self._open_span = (tail_hit.start + offset, tail_hit.rule_id, tail_hit.tier)
        self._mode = tail
        self._pad = 0
        if self._mode != TAIL_ALL:
            # The window ends inside the run: no padding has been read yet.
            self._left(window[base : tail_hit.start])
            self._left(window[tail_hit.start :], tail)
        self._pos += len(window) - base
        self._pending = ""
        return out
