"""Compose the detectors, resolve overlaps and replace Secret spans.

    text --> classify tokens (B) --+
         \\-> armour markers (C) ---+--> resolve --> replace --> spans
          \\-> known-key inputs (A) +
           \\-> structural Identifiers

Resolve keeps one hit per character, in this order:

1. A structural Identifier (ARN, URL scheme/host/path, commit permalink, public
   OAuth parameter, git object name) that fully contains a label or pairing Secret
   hit wins; the Secret hit is dropped. It never overrides a checksum,
   fixed-format, armour, JOSE or URL-parameter hit. Exception (1a): the git
   object-name row does not override an exact AWS label hit (Detector A); it still
   overrides key-ID pairing.
2. Higher tier (Secret over Identifier) for any other overlap.
3. Overlapping Secret hits are replaced as one span (their union), named by the
   longest member, then the more certain detector, then the lower rule id.

Cost: the text is lowered once per scan and shared by every case-insensitive reader.
Each detector first tests its literal anchors (a two-character prefix head for format
rows, a key word for known keys, a row's own literals for Identifier values) and does
no other work when none is present; every lookup derived from the rows is built once
per rows tuple (``charsets.cached``).
"""

from __future__ import annotations

import bisect
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace

from kiro_crew.terminal_safe import holds_control

from .armour import detect_armour
from .charsets import _even_run_before, ascii_lower, cached, open_json_escape
from .encoded import detect_encoded
from .headers import _HOLD_MAX, RAW_OFFSETS, detect_headers, raw_len
from .identifier_values import detect_identifier_values
from .identifiers import (
    ObjectNamePlan,
    detect_arns,
    detect_object_names,
    detect_urls,
    object_name_plan,
)
from .known_key import detect_known_keys, normalise
from .model import (
    CONTAINABLE_DETECTORS,
    IDENTIFIER,
    LABEL_BEATS_RULES,
    PLAN_TAGS,
    SECRET,
    STRING_LINE_TAILS,
    TAG,
    TAIL_LINE,
    TAIL_STRING,
    TAIL_STRING_LINE,
    Hit,
    Span,
)
from .readings import (
    _JSON_LITERALS,
    _WORD_ENDS,
    JSON_READING,
    _decoded_at,
    _past_blanks,
    json_reading,
)
from .table import TABLE, StructureRow, Table
from .tokens import detect_formats, detect_jose, detect_pairs

_NONE: tuple[list[Hit], list[int]] = ([], [])


@dataclass(frozen=True, slots=True)
class ScanResult:
    hits: list[Hit]
    open_from: int | None
    # The earliest undecided unit that can change what is replaced: ``open_from``
    # without the units only an Identifier-value row reads (a data URI payload, a
    # request id), whose hits replace nothing and override no Secret hit.
    replace_open_from: int | None = None
    # ``(BEGIN, END line end)`` of each private-key block that ended in the text.
    armour_blocks: tuple[tuple[int, int], ...] = ()


def scan(
    text: str,
    final: bool = True,
    origin: int = 0,
    table: Table = TABLE,
    depth: int = 0,
    armour_from: int = 0,
    quotes: list[int] | None = None,
    nested: int = 0,
) -> ScanResult:
    """Every detector's raw hits, and the earliest undecided unit at or after ``origin``.

    ``depth`` counts the decodes the encoded detector went through to reach ``text``.
    ``armour_from`` is where the private-key scan starts (:func:`.armour.detect_armour`).

    A text holding a backslash is also read as its JSON strings decode
    (:func:`.readings.json_reading`), each hit there moved back onto the text; that
    reading is read without the control codes it decodes too (:func:`_with_control_readings`),
    and a value it holds past the hold bound ends a stream's drop at its decoded line end,
    a level further down for each reading (:func:`_deeper`). A stream
    window (not *final*) that ends in what may still become an escape is read that way
    only up to its backslash, so a value read up to there is held, not ended there.
    Inside :func:`.readings.escapes_as_written` the text is read as written only. That
    reading is read so again, inside the JSON strings its own *quotes* open (the quotes
    it decoded), *nested* counting the readings above it, up to :data:`_NESTED_MAX`: so
    a JSON text, its own escapes included, reads two levels deep as written directly.
    """
    decoded = JSON_READING.get()
    result = _scan(text, final, origin, table, depth, armour_from, decoded and quotes is None)
    if not decoded or "\\" not in text:
        return result
    cut = len(text) if final else open_json_escape(text)
    view, to_text, struck = json_reading(text[:cut], quotes)
    if view == text:
        return result

    def at(offset: int) -> int:
        # The first view offset at or after a text offset.
        return bisect.bisect_left(range(len(view)), offset, key=to_text)

    # The view offset of each escape, read once: asked of each one, ``at`` costs a search
    # of ``to_text``, itself a search.
    escapes = _view_offsets(struck)

    def start(offset: int) -> int:
        offset = to_text(offset)
        return struck.get(offset, offset)

    # The quotes a Secret of the text as written ends at: a value that ends in its own
    # backslash there (``secret="x\\"/>``) ends there in this reading too.
    closes = sorted(
        {h.end for h in result.hits if h.tier == SECRET and text[h.end : h.end + 1] == '"'}
    )

    def end(offset: int, begin: int) -> int:
        # A value read in the view stops at a quote that ends a JSON string or at one of
        # ``closes``.
        # One that runs to the end of a view cut before an open escape runs to the end,
        # but after a lone backslash, which may still end it (``\\"``), only once it is
        # held past twice the hold bound: the quote of a ``\\"`` is one as written, which
        # ends the value there as ``closes`` does. A stream's drop reads any other open
        # escape whole with the next chunk (``stream.discard``).
        stop = to_text(offset - 1) + 1 if offset else 0
        if offset == len(view) and (text[-1] != "\\" or len(text) - begin > 2 * _HOLD_MAX):
            stop = len(text)
        i = bisect.bisect_right(closes, begin)
        stop = min(stop, closes[i]) if i < len(closes) else stop
        i = bisect.bisect_left(string_ends, begin)
        return min(stop, string_ends[i]) if i < len(string_ends) else stop

    outer = RAW_OFFSETS.get()

    def to_raw(offset: int) -> int:
        # A view offset in the raw text: this text's, or the one it is a view of.
        offset = start(offset) if offset < len(view) else cut
        return outer[1](offset) if outer is not None and outer[0] == text else offset

    token = RAW_OFFSETS.set((view, to_raw))
    try:
        args = (view, final, at(origin), table, depth, at(armour_from) if armour_from else 0)
        inner = _quotes(text, view, struck, escapes) if nested < _NESTED_MAX else []
        more = scan(*args, quotes=inner, nested=nested + 1) if inner else _scan(*args)
        # Only the top level's text is read without its own codes and decoded (the
        # credential plan); a deeper level's is read without them only as written.
        if holds_control(view) and (nested or not holds_control(text)):
            more = _with_control_readings(more, view, args)
    finally:
        RAW_OFFSETS.reset(token)
    # Read once for every hit, and only when there is one: most texts hold none.
    found = bool(result.hits or more.hits)
    slashes = _offsets(text, "\\") if found else []
    breaks = _offsets(view, "\n") if more.hits else []
    marks = _offsets(text, '"') if found else []
    # The quotes that end a JSON string.
    string_ends = _unescaped(text, marks) if more.hits else []

    def on_a_quote_only(h: Hit, end: int) -> bool:
        # A hit on a line the reading starts at a quote (a JSON string's), with no escape
        # from that quote to the hit's end: there the reading differs from the text only
        # by that quote, which a stream that has seen no escape yet reads as written.
        i = bisect.bisect_left(breaks, h.start)
        line = breaks[i - 1] if i else -1
        if line == -1 or text[start(line)] != '"':
            return False
        i = bisect.bisect_left(slashes, start(line))
        return i == len(slashes) or slashes[i] >= end

    def lift(h: Hit) -> tuple[str, int]:
        # A hit's quote spelled in the text: escaped once where the reading decoded its
        # first character from an escape (the quote of a JSON string inside a string).
        last = to_text(h.quote_at) if h.quote else -1
        if last in struck:
            return h.quote.replace("\\", "\\\\").replace('"', '\\"'), struck[last]
        return h.quote, last

    moved = [
        replace(
            h,
            start=begin,
            end=stop,
            anchor=start(h.anchor) if h.anchor >= 0 else -1,
            quote=quote,
            quote_at=quote_at,
            tail=_deeper(h.tail),
        )
        for h in more.hits
        for quote, quote_at in (lift(h),)
        for begin in (start(h.start),)
        for stop in (end(h.end, begin),)
        if begin < stop and not (h.tier == SECRET and on_a_quote_only(h, stop))
    ]
    # An Identifier the reading reads (a URL whose ``\\/`` it decodes) drops a Secret of
    # that reading, never one the text as written reads.
    raw = sorted((h.start, h.end) for h in result.hits if h.tier == SECRET)
    starts = [s for s, _ in raw]

    def over_raw(h: Hit) -> bool:
        i = bisect.bisect_left(starts, h.start)
        while i < len(raw) and raw[i][0] < h.end:
            if raw[i][1] <= h.end:
                return True
            i += 1
        return False

    # The backslash of each escape the reading decodes to a JSON blank, and what its
    # Secrets cover.
    blanks = (
        [b for last, b in struck.items() if view[escapes[last]] in _JSON_BLANKS]
        if result.hits
        else []
    )
    # Only Secrets the reading keeps decide a value: one an Identifier of that reading
    # holds (``api_key=arn:aws:...``) is no verdict that the value is a credential.
    held = _union(h for h in resolve(moved) if h.tier == SECRET)
    run = _runs(slashes)
    strings: dict[int, bool] = {}
    hits = [
        h
        for h in result.hits
        if not _read_otherwise(text, h, blanks, held, run, marks, strings, nested > 0)
    ] + [h for h in moved if not (h.tier == IDENTIFIER and h.structural and over_raw(h))]

    def first(a: int | None, b: int | None) -> int | None:
        b = None if b is None else max(start(b), origin)
        return b if a is None else a if b is None else min(a, b)

    blocks = tuple(
        sorted(
            {
                *result.armour_blocks,
                *((start(b), to_text(e - 1) + 1) for b, e in more.armour_blocks),
            }
        )
    )
    return ScanResult(
        hits,
        first(result.open_from, more.open_from),
        first(result.replace_open_from, more.replace_open_from),
        blocks,
    )


def _offsets(text: str, char: str) -> list[int]:
    """Where *text* holds *char*, in text order."""
    found, at = [], text.find(char)
    while at != -1:
        found.append(at)
        at = text.find(char, at + 1)
    return found


def _unescaped(text: str, quotes: list[int]) -> list[int]:
    """The *quotes* of *text* that no backslash escapes."""
    return [q for q in quotes if text[q - 1 : q] != "\\" or _even_run_before(text, q)]


def _quotes(text: str, view: str, struck: dict[int, int], escapes: dict[int, int]) -> list[int]:
    """Where *view*, the decoded reading of *text*, has a quote an escape of *text* writes
    (``\\"``, ``\\u0022``) that no backslash of *view* escapes: a quote of a JSON string
    inside a JSON string, in view order. *escapes* is each escape's view offset
    (:func:`_view_offsets`)."""
    found = []
    for last, first in struck.items():
        if text[first + 1 : first + 2] == '"' or text[first + 1 : first + 6].lower() == "u0022":
            q = escapes[last]
            if _even_run_before(view, q):
                found.append(q)
    return found


def _view_offsets(struck: dict[int, int]) -> dict[int, int]:
    """The view offset of each escape :func:`.readings.json_reading` decodes, by the text
    offset of its last character: *struck* maps that offset to the escape's backslash, in
    text order, as the reading goes forward. Every other character of the text is one of
    the view, so an escape sits as far back in the view as the escapes before it are
    longer than one character."""
    escapes: dict[int, int] = {}
    shift = 0
    for last, first in struck.items():
        escapes[last] = first - shift
        shift += last - first
    return escapes


def _deeper(tail: str) -> str:
    """*tail* of a hit a reading finds, read on the text that reading decodes: a value it
    holds past its bound ends at its own decoded line end, one level further down for each
    reading (:data:`~.model.STRING_LINE_TAILS`)."""
    if tail == TAIL_LINE:
        return TAIL_STRING_LINE
    if tail in STRING_LINE_TAILS:
        return STRING_LINE_TAILS[min(STRING_LINE_TAILS.index(tail) + 1, len(STRING_LINE_TAILS) - 1)]
    return tail


def _with_control_readings(
    more: ScanResult, view: str, args: tuple[str, bool, int, Table, int, int]
) -> ScanResult:
    """*more*, the scan of *view* (a decoded reading, scanned with *args*), joined with
    *view* read in each reading of control codes (``redaction._CONTROL_READERS``) as the
    credential plan reads a text without its own codes: each reading's hits, undecided
    units and private-key blocks moved back onto *view*, a hit's start over the pair a
    backspace struck out in front of it (``redaction._with_view_plan``)."""
    import kiro_crew.security.redaction as redaction

    hits, blocks = list(more.hits), list(more.armour_blocks)
    opens: list[int | None] = [more.open_from, more.replace_open_from]
    _, final, origin, table, depth, armour_from = args
    for reader in redaction._CONTROL_READERS:
        reading = redaction._control_reading(reader, view)
        to_view, struck, n = reading.to_text, reading.struck, len(reading.view)
        if reading.view == view:
            continue
        found = _scan(
            reading.view,
            final,
            bisect.bisect_left(range(n), origin, key=to_view),
            table,
            depth,
            bisect.bisect_left(range(n), armour_from, key=to_view) if armour_from else 0,
        )
        for h in found.hits:
            begin = to_view(h.start)
            while begin in struck:
                begin = struck[begin]
            hits.append(
                replace(
                    h,
                    start=begin,
                    end=to_view(h.end - 1) + 1,
                    anchor=to_view(h.anchor) if h.anchor >= 0 else -1,
                    quote_at=to_view(h.quote_at) if h.quote_at >= 0 else -1,
                )
            )
        for k, at in enumerate((found.open_from, found.replace_open_from)):
            if at is not None:
                was = opens[k]
                opens[k] = to_view(at) if was is None else min(was, to_view(at))
        blocks += [(to_view(b), to_view(e - 1) + 1) for b, e in found.armour_blocks]
    return ScanResult(hits, opens[0], opens[1], tuple(sorted(set(blocks))))


#: The run of backslashes a text offset is in, ``(start, end)``; ``(offset, offset)`` where
#: the character there is none (:func:`_runs`).
_Run = Callable[[int], tuple[int, int]]


def _runs(slashes: list[int]) -> _Run:
    """The run of backslashes each offset is in, of a text whose backslashes are
    *slashes* (in text order): each run read once, however many hits ask."""
    runs: list[tuple[int, int]] = []
    for s in slashes:
        if runs and runs[-1][1] == s:
            runs[-1] = (runs[-1][0], s + 1)
        else:
            runs.append((s, s + 1))

    def run(i: int) -> tuple[int, int]:
        k = bisect.bisect_right(runs, i, key=lambda r: r[0]) - 1
        return runs[k] if k >= 0 and runs[k][1] > i else (i, i)

    return run


def _read_otherwise(
    text: str,
    h: Hit,
    blanks: list[int],
    held: list[tuple[int, int]],
    run: _Run,
    quotes: list[int],
    strings: dict[int, bool],
    nested: bool,
) -> bool:
    """Whether the decoded reading decides the value Secret *h* of the text as written
    reads, which then masks only what that reading's Secrets mask: the one place a mask
    of the text as written is dropped. It is dropped only where that reading has decided
    the same value: Secrets of that reading (*held*, apart and in text order) cover all of
    it but the JSON around them (:func:`_decided`). Every other mask stays, as on main.

    And only in three shapes, where the text as written reads JSON a text written
    directly does not: *h* ends inside the run of backslashes that writes a quote
    (:func:`_splits_an_escape`), so it read a part of that escape as its value; *h* lies
    inside a string of a JSON text inside a JSON string (:func:`_escaped_string`, with
    *quotes* and *strings*); or *h* is a JSON literal or number (:func:`_json_scalar`)
    that is the value of a member whose name closes in an escaped quote
    (``{\\"api-key\\": false\\n  }``), read as written on through an escape the decoded
    reading reads as a blank or a line break (*blanks*, in text order). In the last two
    a Secret of that reading that holds *h* whole keeps it too.

    In a *nested* reading, *text* is itself a decoded one, whose masks are none of
    main's: they give way in those shapes to the reading below them, unless one of its
    Secrets holds *h* whole, or *h* ends inside an escape of a string that is no JSON
    string of a JSON text inside a JSON string (:func:`_json_string`)."""
    if h.tier != SECRET or h.detector == "member":
        return False
    closing = _splits_an_escape(text, h, run, quotes)
    string = 0
    if closing:
        string = closing if _json_string(text, closing, run, quotes, strings) else 0
    elif _escaped_string(text, h, run, quotes, strings):
        string = bisect.bisect_left(quotes, h.start)
    elif (
        text[h.start : h.start + 1] in "\"'"
        or (i := bisect.bisect_left(blanks, h.start)) == len(blanks)
        or blanks[i] >= h.end
        or not _after_escaped_name(text, h.start)
        or not _json_scalar(text, h.start)
    ):
        return False
    k = bisect.bisect_right(held, h.start, key=lambda s: s[0]) - 1
    if not closing and k >= 0 and held[k][1] >= h.end:
        return False
    k = bisect.bisect_left(held, h.end, key=lambda s: s[0]) - 1
    if k >= 0 and held[k][1] > h.start and (nested or _decided(text, h, held, k)):
        return True
    return nested and (not closing or bool(string))


def _decided(text: str, h: Hit, held: list[tuple[int, int]], k: int) -> bool:
    """Whether the Secrets of the decoded reading that overlap *h* (*held*, apart and in
    text order, up to *held[k]*) leave of it only quotes, JSON blanks and escapes, so they
    decided its value. What else they leave is a value they did not decide, which the
    text as written read on into (a literal on the line before theirs, or a name and its
    value after a blank)."""
    at, i = h.start, k
    while i > 0 and held[i - 1][1] > h.start:
        i -= 1
    for begin, stop in held[i : k + 1]:
        if not _only_json_around(text, at, begin):
            return False
        at = max(at, stop)
    return _only_json_around(text, at, h.end)


def _only_json_around(text: str, begin: int, stop: int) -> bool:
    """Whether ``text[begin:stop]`` is only quotes, JSON blanks and escapes that stand
    for one: a run of backslashes and then the escape it starts, as :func:`json_reading`
    decodes it (``\\"``, ``\\n``, ``\\u0022``), whatever level of the text the escape
    is of. Any other escape (``\\/``, ``\\u0041``, ``\\uzzzz``, ``\\z``) writes a
    character of a value."""
    at = begin
    while at < stop:
        if text[at] == "\\":
            while at < stop and text[at] == "\\":
                at += 1
            if at < stop:
                decoded, at = _decoded_at(text, at - 1)
                if not decoded or decoded not in _QUOTE_OR_BLANK:
                    return False
        elif text[at] in _QUOTE_OR_BLANK:
            at += 1
        else:
            return False
    return True


def _escaped_string(
    text: str, h: Hit, run: _Run, quotes: list[int], strings: dict[int, bool]
) -> bool:
    """Whether *h* lies inside a string of a JSON text inside a JSON string, written in
    quotes escaped by a run of backslashes as long as the quotes around it are: a
    member's value after its name (``{\\"pw\\": \\"\\u00e9\\"}``), or an array's element.
    Decoded, that is the same JSON written directly.
    *quotes* is where the text's quotes are; *strings* keeps each string's answer, so a
    string is read once however many hits it holds."""
    k = bisect.bisect_left(quotes, h.start)
    if k < 1 or k == len(quotes) or quotes[k] - _quote_run(quotes[k], run) < h.end:
        return False
    return _json_string(text, k, run, quotes, strings)


def _json_string(text: str, k: int, run: _Run, quotes: list[int], strings: dict[int, bool]) -> bool:
    """Whether the quotes at *quotes[k - 1]* and *quotes[k]* open and close a string of a
    JSON text inside a JSON string: both escaped by one odd run of backslashes, after a
    name in such quotes and a colon, a ``[``, or a comma after another value. *strings*
    keeps each string's answer."""
    if k not in strings:
        n = _quote_run(quotes[k - 1], run)
        strings[k] = (
            n % 2 == 1 and _quote_run(quotes[k], run) == n and _in_json(text, k, n, run, quotes)
        )
    return strings[k]


def _in_json(text: str, k: int, n: int, run: _Run, quotes: list[int]) -> bool:
    # What comes before the string that *quotes[k - 1]* opens, written with *n*
    # backslashes: a name in such quotes and a colon, ``[``, or a comma after such a
    # string or after a value that is not a string (``[1, \\"pw\\"]``). A blank of that
    # JSON text is written as it is or as the escape that text writes for it, ``(n + 1)
    # // 2`` backslashes and a letter (``\\n`` where its quotes are ``\\\"``).
    gap = text[quotes[k - 2] + 1 if k >= 2 else 0 : quotes[k - 1] - n]
    for blank in "ntr":
        gap = gap.replace("\\" * ((n + 1) // 2) + blank, " ")
    gap = gap.strip(_JSON_BLANKS)
    if gap in (":", ","):
        return (
            k >= 2
            and _quote_run(quotes[k - 2], run) == n
            and (gap == "," or k >= 3 and _quote_run(quotes[k - 3], run) == n)
        )
    if gap.endswith(","):
        return gap[:-1].rstrip(_JSON_BLANKS).endswith(_VALUE_ENDS)
    return gap.endswith("[")


# How a JSON value that is not a string ends: a number's last digit, a literal, ``]``, ``}``.
_VALUE_ENDS = (*"0123456789", "true", "false", "null", "]", "}")


def _quote_run(quote: int, run: _Run) -> int:
    """How many backslashes come right before the quote at *quote*."""
    begin, end = run(quote - 1)
    return end - begin if end == quote else 0


def _splits_an_escape(text: str, h: Hit, run: _Run, quotes: list[int]) -> int:
    """Where in *quotes* the quote is when *h* ends between two backslashes of a run that
    goes on to it, inside the string that quote closes (0 otherwise): masked with a part
    of that run, the quote would be escaped fewer times than it is written."""
    if text[h.end - 1 : h.end + 1] != "\\\\":
        return 0
    _begin, end = run(h.end)
    if text[end : end + 1] != '"':
        return 0
    k = bisect.bisect_left(quotes, end)
    return k if k >= 1 and quotes[k - 1] < h.start else 0


def _json_scalar(text: str, at: int) -> bool:
    """Whether the value from ``text[at]`` on, past blanks, read as it decodes, is a whole
    JSON literal (``true``, ``false``, ``null``) or a number by JSON's grammar."""
    ch, after = _past_blanks(text, at)
    word = []
    while ch and ch not in _WORD_ENDS:
        word.append(ch)
        ch, after = _decoded_at(text, after)
    value = "".join(word)
    return value in _JSON_LITERALS or _json_number(value, 0, len(value))


def _after_escaped_name(text: str, at: int) -> bool:
    """Whether ``text[at]`` starts a member's value whose name closes in an escaped quote
    (``\\"`` after an odd run of backslashes, or ``\\u0022``): blanks, ``:``, blanks."""
    at -= 1
    while at >= 0 and text[at] in _JSON_BLANKS:
        at -= 1
    if at < 0 or text[at] != ":":
        return False
    at -= 1
    while at >= 0 and text[at] in _JSON_BLANKS:
        at -= 1
    if at >= 0 and text[at] == '"' and not _even_run_before(text, at):
        return True
    return at >= 5 and text[at - 5 : at + 1].lower() == "\\u0022" and _even_run_before(text, at - 5)


def _union(hits: Iterable[Hit]) -> list[tuple[int, int]]:
    """The spans *hits* cover, joined where they overlap or touch, in text order."""
    spans: list[tuple[int, int]] = []
    for start, end in sorted((h.start, h.end) for h in hits):
        if spans and start <= spans[-1][1]:
            spans[-1] = (spans[-1][0], max(spans[-1][1], end))
        else:
            spans.append((start, end))
    return spans


#: How many times a decoded reading is read again inside the JSON strings its own quotes
#: open: a JSON text two levels deep, each level one, and once more for the escapes the
#: text holds itself, which the text written directly is read decoded for.
_NESTED_MAX = 2

#: The digits of a JSON number, the blanks JSON allows, and the characters a number or
#: literal is written in.
_DIGITS = frozenset("0123456789")
_JSON_BLANKS = " \t\r\n"
_QUOTE_OR_BLANK = '"' + _JSON_BLANKS
_SCALAR_CHARS = frozenset("0123456789+-.abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ")


def _digits_end(text: str, at: int, stop: int) -> int:
    while at < stop and text[at] in _DIGITS:
        at += 1
    return at


def _json_number(text: str, begin: int, stop: int) -> bool:
    """Whether ``text[begin:stop]`` is a number by JSON's grammar: an optional ``-``,
    ``0`` or digits not led by ``0``, an optional fraction and an optional exponent."""
    at = begin + (begin < stop and text[begin] == "-")
    if at >= stop or text[at] not in _DIGITS:
        return False
    at = at + 1 if text[at] == "0" else _digits_end(text, at, stop)
    if at < stop and text[at] == ".":
        at, start = _digits_end(text, at + 1, stop), at + 1
        if at == start:
            return False
    if at < stop and text[at] in "eE":
        at += 1 + (at + 1 < stop and text[at + 1] in "+-")
        start = at
        at = _digits_end(text, at, stop)
        if at == start:
            return False
    return at == stop


def _member_scalar(text: str, begin: int, stop: int) -> int:
    """Where the name's closing quote is when ``text[begin:stop]`` is a whole unquoted JSON
    scalar (a literal, or a number by JSON's grammar) that is a member's value, else -1:
    before the end of the text, a blank or one of ``,}]``; after a ``:`` that follows a
    quote ending a JSON string; that name opening, at a quote or at the line break a
    decoded reading writes for one, after ``{``, or after ``,`` right after a JSON value
    (:func:`_ends_value`). A YAML line has no such brace, and a ``,`` in prose or in a
    header's value follows a word, not a value."""
    if text[begin:stop] not in _JSON_LITERALS and not _json_number(text, begin, stop):
        return -1
    if stop < len(text) and text[stop] not in ",}]" + _JSON_BLANKS:
        return -1
    at = begin - 1
    while at >= 0 and text[at] in _JSON_BLANKS:
        at -= 1
    if at < 0 or text[at] != ":":
        return -1
    name = at - 1
    while name >= 0 and text[name] in _JSON_BLANKS:
        name -= 1
    if name < 0 or text[name] != '"' or not _even_run_before(text, name):
        return -1
    at = text.rfind('"', 0, name)
    while at != -1 and not _even_run_before(text, at):
        at = text.rfind('"', 0, at)
    at = max(at, text.rfind("\n", at + 1, name)) - 1
    while at >= 0 and text[at] in _JSON_BLANKS:
        at -= 1
    if at >= 0 and text[at] == ",":
        at -= 1
        while at >= 0 and text[at] in _JSON_BLANKS:
            at -= 1
        return name if at >= 0 and _ends_value(text, at) else -1
    return name if at >= 0 and text[at] == "{" else -1


def _ends_value(text: str, at: int) -> bool:
    """Whether ``text[at]`` ends a JSON value: a closing bracket, a quote no backslash
    escapes, or the last character of a whole JSON literal or number."""
    if text[at] in "}]":
        return True
    if text[at] == '"':
        return _even_run_before(text, at)
    begin = at
    while begin > 0 and text[begin - 1] in _SCALAR_CHARS:
        begin -= 1
    return text[begin : at + 1] in _JSON_LITERALS or _json_number(text, begin, at + 1)


def _escaped_members(
    text: str, final: bool, table: Table, depth: int, written: list[Hit]
) -> tuple[list[Hit], list[int]]:
    """A Secret over the string value of each member whose name holds an escape and decodes
    to a credential's label (:func:`_labels`), up to its closing quote as written, when that
    member with its name written plainly holds a Secret the text as written does not mask;
    named by the strongest such Secret (:meth:`.model.Hit.rank_key`). It covers the value
    outside each Secret the text as written masks (what :func:`resolve` keeps of *written*),
    which keeps its own span and rule; its detector, ``member``, is not one an Identifier
    holding a part of it drops. A value of ``_HOLD_MAX`` or more is masked so without
    asking, as ``labelled.secret``. A stream holds the value up to ``_HOLD_MAX``, then drops
    it to its closing quote (:data:`~.model.TAIL_STRING`)."""
    quotes = _unescaped(text, _offsets(text, '"'))
    hits: list[Hit] = []
    # The Secrets the text as written masks, apart and in text order, read once a member
    # needs them: a raw hit ``resolve`` drops (one an ARN holds) masks nothing.
    kept: list[list[tuple[int, int]]] = []

    def masked() -> list[tuple[int, int]]:
        if not kept:
            kept.append([(h.start, h.end) for h in resolve(written) if h.tier == SECRET])
        return kept[0]

    def covered(start: int, end: int) -> bool:
        # Whether one Secret the text as written masks holds ``text[start:end]``.
        spans = masked()
        i = bisect.bisect_right(spans, start, key=lambda s: s[0]) - 1
        return i >= 0 and spans[i][1] >= end

    for i, (a, b, v) in enumerate(zip(quotes, quotes[1:], quotes[2:])):
        if text.find("\\", a, b) == -1 or text[b + 1 : v].strip(_JSON_BLANKS) != ":":
            continue
        end = quotes[i + 3] if i + 3 < len(quotes) else len(text)
        name = json_reading(text[a + 1 : b])[0]
        if normalise(name) not in cached(table, _labels) or end == v + 1:
            continue
        held = not final and end == len(text)
        rule = "labelled.secret"
        if raw_len(text, v + 1, end) < _HOLD_MAX:
            if held:
                return hits, [v + 1]
            member = scan('"' + name + text[b : end + 1], final=True, table=table, depth=depth)
            shift = b - 1 - len(name)
            found = [
                h
                for h in resolve(member.hits)
                if h.tier == SECRET and not covered(h.start + shift, h.end + shift)
            ]
            if not found:
                continue
            rule = min(found, key=Hit.rank_key).rule_id
        spans = masked()
        at, k = v + 1, bisect.bisect_right(spans, v + 1, key=lambda s: s[1])
        while not held and k < len(spans) and spans[k][0] < end:
            if spans[k][0] > at:
                hits.append(Hit(at, spans[k][0], rule, SECRET, "member", "known_key"))
            at, k = spans[k][1], k + 1
        if at < end:
            hits.append(Hit(at, end, rule, SECRET, "member", "known_key", tail=TAIL_STRING * held))
    return hits, []


def _labels(table: Table) -> frozenset[str]:
    """Each known key and API-key, Authorization or Cookie header name, normalised. It only
    names a candidate: the member's rule is what its plain name reads (:func:`_escaped_members`)."""
    names = [r.names for r in table.headers if r.reader in ("header", "cookie")]
    names += [r.keys for r in table.known_keys]
    return frozenset(normalise(n) for row in names for n in row)


def _scan(
    text: str,
    final: bool,
    origin: int,
    table: Table,
    depth: int,
    armour_from: int,
    members: bool = False,
) -> ScanResult:
    """:func:`scan` of *text* as written, with its escaped *members* (:func:`_escaped_members`)."""
    hits: list[Hit] = []
    opens: list[int] = []
    # One lowered copy, shared by every case-insensitive reader.
    low = ascii_lower(text)
    value_hits, value_opens = detect_identifier_values(text, table.structures, final, low)
    hits += value_hits

    found, op = detect_formats(text, table.formats, final, origin, table.jose)
    hits += found
    opens += op
    key_ids = [(h.start, h.end) for h in found if h.rule_id == "aws.access_key_id"]
    armour_hits, armour_opens, blocks = detect_armour(text, table.armour, final, armour_from)

    for detected in (
        (
            detect_pairs(text, table.pairs, key_ids, final, table.formats)
            if key_ids or not final
            else _NONE
        ),
        detect_jose(text, table.jose, final, origin, table.formats),
        (armour_hits, armour_opens),
        detect_known_keys(text, table.known_keys, final, low),
        detect_urls(
            text, table.structures, final, table.url_params, table.userinfo, table.path_secrets
        ),
        detect_headers(text, table.headers, final, low),
        detect_encoded(text, table.encoded, final, depth, _holds_secret(table), origin),
    ):
        if detected[0]:
            hits += detected[0]
        if detected[1]:
            opens += detected[1]
    for row in cached(table.structures, _arn_rows):
        found, op = detect_arns(text, row, final)
        hits += found
        opens += op
    for plan in cached(table.structures, _object_name_plans):
        found, op = detect_object_names(text, plan, final)
        hits += found
        opens += op
    if members and "\\" in text:
        found, op = _escaped_members(text, final, table, depth, hits)
        hits += found
        opens += op

    # An open unit runs to the end of the text, so one that started before
    # ``origin`` (its label already streamed) still holds the text after it.
    live = [max(o, origin) for o in opens]
    replace_from = min(live) if live else None
    live += [max(o, origin) for o in value_opens]
    hits = [
        (
            replace(h, quote='"', quote_at=at)
            if h.tier == SECRET and (at := _member_scalar(text, h.start, h.end)) >= 0
            else h
        )
        for h in _outside_tags(text, hits)
    ]
    return ScanResult(hits, min(live) if live else None, replace_from, tuple(blocks))


def _outside_tags(text: str, hits: list[Hit]) -> list[Hit]:
    """*hits* without each Secret hit that reads only the text of a placeholder.

    A placeholder holds no value, so a hit inside one is a reader taking the tag
    for a value; replacing it would write a second tag into the first. Dropping it
    keeps masked text a fixed point: redacting it again is a byte-for-byte no-op.
    """
    if "[REDACTED" not in text or not hits:
        return hits
    tags: list[tuple[int, int]] = []
    for tag in PLAN_TAGS:
        at = text.find(tag)
        while at != -1:
            tags.append((at, at + len(tag)))
            at = text.find(tag, at + len(tag))
    if not tags:
        return hits
    tags.sort()
    starts = [start for start, _end in tags]

    def inside(h: Hit) -> bool:
        k = bisect.bisect_right(starts, h.start) - 1
        return k >= 0 and h.end <= tags[k][1]

    return [h for h in hits if h.tier != SECRET or not inside(h)]


def _holds_secret(table: Table) -> Callable[[str, int], bool]:
    """A reader for the encoded detector: does *decoded*, read at *depth*, hold a Secret?

    It reads the decoded text with the table, as the plan reads plain text, so an
    encoded copy of any credential a row reads is masked as its plain form is.
    """

    def holds(decoded: str, depth: int) -> bool:
        hits = scan(decoded, final=True, table=table, depth=depth).hits
        return any(h.tier == SECRET for h in resolve(hits))

    return holds


def _arn_rows(rows: tuple[StructureRow, ...]) -> tuple[StructureRow, ...]:
    return tuple(row for row in rows if row.kind == "arn")


def _object_name_plans(rows: tuple[StructureRow, ...]) -> tuple[ObjectNamePlan, ...]:
    return tuple(object_name_plan(row) for row in rows if row.kind == "object_name")


def resolve(hits: list[Hit]) -> list[Hit]:
    """Resolve overlaps; returns the kept hits in text order."""
    if len(hits) < 2:
        return list(hits)
    structural = sorted(
        (h for h in hits if h.tier == IDENTIFIER and h.structural), key=lambda h: h.start
    )
    # Rule 1a: an exact AWS label (Detector A) beats the git object-name row; only the
    # other structural rows contain a label hit. Pairing still loses to every row.
    container = _containment(structural)
    label_container: list[Callable[[Hit], bool]] = []  # built on the first label hit

    def dropped(h: Hit) -> bool:
        if h.detector not in CONTAINABLE_DETECTORS:
            return False
        if h.detector != "known_key":
            return container(h)
        if not label_container:
            others = [s for s in structural if s.rule_id not in LABEL_BEATS_RULES]
            label_container.append(
                container if len(others) == len(structural) else _containment(others)
            )
        return label_container[0](h)

    secrets = sorted(
        (h for h in hits if h.tier == SECRET and not dropped(h)),
        key=lambda h: (h.start, -h.end),
    )
    merged: list[Hit] = []
    cluster: list[Hit] = []
    end = -1
    for h in secrets:
        if cluster and h.start < end:
            cluster.append(h)
            end = max(end, h.end)
            continue
        if cluster:
            merged.append(_merge(cluster, end))
        cluster, end = [h], h.end
    if cluster:
        merged.append(_merge(cluster, end))

    covered_starts = [h.start for h in merged]

    def overlaps_secret(h: Hit) -> bool:
        i = bisect.bisect_right(covered_starts, h.end - 1) - 1
        return i >= 0 and merged[i].end > h.start

    kept_ids: list[Hit] = []
    last_end = -1
    for h in sorted((h for h in hits if h.tier == IDENTIFIER), key=lambda h: (h.start, -h.end)):
        if h.start < last_end or overlaps_secret(h):
            continue
        kept_ids.append(h)
        last_end = h.end
    return sorted(merged + kept_ids, key=lambda h: (h.start, h.end))


def _containment(structural: list[Hit]) -> Callable[[Hit], bool]:
    """A test: is a hit fully inside one of ``structural`` (sorted by start)?"""
    if not structural:
        return lambda h: False
    starts = [h.start for h in structural]
    reach: list[int] = []
    for h in structural:
        reach.append(max(reach[-1], h.end) if reach else h.end)

    def contained(h: Hit) -> bool:
        i = bisect.bisect_right(starts, h.start) - 1
        return i >= 0 and reach[i] >= h.end

    return contained


def _merge(cluster: list[Hit], end: int) -> Hit:
    if len(cluster) == 1:
        return cluster[0]
    # The member covering the most characters names the span; on a tie the more
    # certain detector, then the lower rule id.
    best = min(cluster, key=lambda h: (-(h.end - h.start), h.rank_key()))
    start = min(h.start for h in cluster)
    tail = next((h.tail for h in cluster if h.tail and h.end == end), "")
    anchors = [h.anchor for h in cluster if h.anchor >= 0]
    # The one quote its spelled members carry, each over the whole span; a member no
    # reading spells (it reads no JSON scalar there) does not decide it.
    spelled = {(h.quote, h.start, h.end) for h in cluster if h.quote}
    one = spelled.pop() if len(spelled) == 1 else ("", start, -1)
    quote = one[0] if one[1:] == (start, end) else ""
    at = next((h.quote_at for h in cluster if quote and h.quote == quote), -1)
    return replace(
        best,
        start=start,
        end=end,
        tail=tail,
        anchor=min(anchors, default=-1),
        quote=quote,
        quote_at=at,
    )


def render(text: str, resolved: list[Hit], lo: int, hi: int) -> str:
    """``text[lo:hi]`` with every Secret hit inside it replaced by the tag, written
    between its quote (:attr:`.model.Hit.quote`)."""
    out: list[str] = []
    pos = lo
    for h in resolved:
        if h.tier != SECRET or h.start < lo or h.end > hi:
            continue
        out.append(text[pos : h.start])
        out.append(h.quote + TAG + h.quote)
        pos = h.end
    out.append(text[pos:hi])
    return "".join(out)


def to_spans(resolved: list[Hit], offset: int = 0) -> list[Span]:
    return [(h.start + offset, h.end + offset, h.rule_id, h.tier) for h in resolved]


def redact_hits(text: str) -> tuple[str, list[Hit]]:
    """Whole-text redaction, returning the resolved hits (with detector)."""
    hits = scan(text, final=True).hits
    if not hits:
        return text, []
    resolved = resolve(hits)
    return render(text, resolved, 0, len(text)), resolved


def redact(text: str) -> tuple[str, list[Span]]:
    """Redact ``text``; spans are ``(start, end, rule_id, tier)`` over the INPUT text.

    Only ``tier == "secret"`` spans are replaced; Identifier spans are reported so a
    caller can check what was kept on purpose.
    """
    out, resolved = redact_hits(text)
    return out, to_spans(resolved)
