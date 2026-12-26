"""The JSON of an MCP event line, read as its reader reads it.

A Bot's MCP event is one line: a frame (:data:`EVENT_FRAME`), then the event's data as
compact JSON (``channel_host.deliver.mcp_event_text``). An escape in that JSON hides a
credential from the plan: a line break is written ``\\n``, so the token after it follows
an ``n``. :func:`with_event_lines` reads such a line again and moves every hit back onto
it:

* its strings decoded, one per line, and once more where a string holds JSON text of its
  own, so each is read as the same text in a plain row is;
* the line with each escaped quote or backslash as a letter, so the value of a field
  whose name marks it is read to the quote that closes it.

The line stays the JSON it was. A hit, the plan's own included, is written inside the
strings it covers: it takes no quote with it, cuts no escape, and one that runs over
several strings is written once in each. Only the JSON's own marks and its numbers
between those strings stay.

Only a line with the frame is read this way. In any other text a backslash is a
backslash (``C:\\new``).
"""

from __future__ import annotations

import bisect
from collections.abc import Callable, Sequence
from typing import NamedTuple

import kiro_crew.security.redaction as redaction
from kiro_crew.security.redaction_structured import compat

#: How the line of an MCP event starts.
EVENT_FRAME = "[MCP event, untrusted] ["

_Plan = tuple[list[tuple[int, int, str]], list[str], dict[int, tuple[str, str]]]

_ESCAPED = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f"}
_HEX = frozenset("0123456789abcdefABCDEF")
#: The marks of a JSON document, and what else stands between two of its strings.
_MARKS = frozenset('",:[]{} ')
_BETWEEN = _MARKS | frozenset("+-.0123456789eEtrufalsnNaInfinity")
#: What stands before a string that opens in a JSON document.
_BEFORE_STRING = frozenset("{[,: ")
#: How many times an event line is itself written into JSON (a transcript's line is one).
_MAX_WRAPS = 2


def holds_event_line(text: str) -> bool:
    """Whether *text* holds the line of an MCP event."""
    return EVENT_FRAME in text


class _Reading(NamedTuple):
    """A reading of a text: ``view[i]`` was read from ``text[starts[i]:ends[i]]``."""

    view: str
    starts: Sequence[int]
    ends: Sequence[int]


def _escapes(text: str, start: int, stop: int) -> list[tuple[int, int, str]]:
    """``(start, end, character)`` of each JSON escape in ``text[start:stop]``.

    An escape the end cuts short reads as a blank.
    """
    found = []
    at = text.find("\\", start, stop)
    while at != -1:
        end, said = at + 2, text[at + 1 : at + 2]
        if end > stop:
            end, said = stop, " "
        elif said == "u":
            end, said = _unicode_escape(text, at, stop)
        else:
            said = _ESCAPED.get(said, said)
        found.append((at, end, said))
        at = text.find("\\", end, stop)
    return found


def _unicode_escape(text: str, at: int, stop: int) -> tuple[int, str]:
    """``(end, character)`` of the ``\\uXXXX`` at *at*, a surrogate pair read as one."""
    digits = text[at + 2 : min(at + 6, stop)]
    if not _HEX.issuperset(digits):
        return at + 2, "u"
    if len(digits) < 4:
        return stop, " "
    code = int(digits, 16)
    low = text[at + 8 : min(at + 12, stop)]
    if 0xD800 <= code < 0xDC00 and text.startswith("\\u", at + 6) and len(low) == 4:
        if _HEX.issuperset(low) and 0xDC00 <= int(low, 16) < 0xE000:
            return at + 12, chr(0x10000 + ((code - 0xD800) << 10) + int(low, 16) - 0xDC00)
    return at + 6, chr(code)


def _decoded(text: str, stretches: list[tuple[int, int]], *, joiner: str = "") -> _Reading:
    """The *stretches* of *text* with their escapes decoded, *joiner* after each."""
    parts: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    for start, stop in stretches:
        at = start
        for esc, end, said in [*_escapes(text, start, stop), (stop, stop, joiner)]:
            parts += [text[at:esc], said]
            starts.extend(range(at, esc))
            ends.extend(range(at + 1, esc + 1))
            if said:
                starts.append(esc)
                ends.append(end)
            at = end
    return _Reading("".join(parts), starts, ends)


def _string_end(text: str, at: int) -> int:
    """Where the string whose content starts at *at* closes: its quote, or the end."""
    quote = text.find('"', at)
    while quote != -1:
        slash = text.find("\\", at, quote)
        if slash == -1:
            return quote
        at = slash + 2
        if at > quote:
            quote = text.find('"', at)
    return len(text)


def _strings(text: str) -> list[tuple[int, int]]:
    """The content of each string of the JSON *text*, the last one maybe cut."""
    found = []
    quote = text.find('"')
    while quote != -1:
        end = _string_end(text, quote + 1)
        found.append((quote + 1, end))
        quote = text.find('"', end + 1)
    return found


def _data_start(text: str, at: int, stop: int) -> int:
    """Where what follows the frame at *at* starts, or -1 when the frame has no end."""
    head = text.find("] [event ", at, stop)
    head = text.find("] ", head + len("] [event "), stop) if head != -1 else -1
    return head + 2 if head != -1 else -1


def _is_json(text: str, start: int) -> bool:
    """Whether what follows a frame is JSON, not plain text."""
    return text[start : start + 4].lstrip("\\")[:1] in ("{", "[", '"')


def _slashes(text: str, at: int) -> int:
    """How many backslashes stand right before *at*."""
    first = at
    while first and text[first - 1] == "\\":
        first -= 1
    return at - first


def _written_end(text: str, quote: int, wraps: int) -> int:
    """Where the string that holds this JSON closes, *wraps* strings deep, looking after
    *quote*. A quote closes the string at depth ``k`` when ``2 ** (k - 1) - 1``
    backslashes stand before it, and any number of pairs of that depth's own."""
    quote = text.find('"', quote + 1)
    while quote != -1:
        slashes = _slashes(text, quote)
        for depth in range(wraps):
            if slashes % (2 << depth) == (1 << depth) - 1:
                return quote - (1 << depth) + 1
        quote = text.find('"', quote + 1)
    return len(text)


def _unwrapped(text: str) -> _Reading:
    """The JSON at the start of *text*, decoded once for each JSON string it is written in.

    It ends where the string that holds it does: another event can follow on the line.
    The first quote tells how deep that is.
    """
    quote = text.find('"')
    slashes = _slashes(text, quote) if quote != -1 else 0
    end, wraps = len(text), min((slashes + 1).bit_length() - 1, _MAX_WRAPS)
    if quote - slashes > 0 and text[quote - slashes - 1] not in _BEFORE_STRING:
        # The JSON holds no string: this quote closes the one it is written in.
        end, wraps = quote - slashes, 0
    elif wraps:
        end = _written_end(text, quote, wraps)
    read = _Reading(text[:end], range(end), range(1, end + 1))
    for _ in range(wraps):
        inner = _decoded(read.view, [(0, len(read.view))])
        read = _Reading(
            inner.view,
            [read.starts[i] for i in inner.starts],
            [read.ends[i - 1] for i in inner.ends],
        )
    return read


class _Data(NamedTuple):
    """The JSON of one event line, whose reading starts at *start* of the text."""

    start: int
    read: _Reading
    strings: list[tuple[int, int]]
    escapes: list[tuple[int, int, str]]


def with_event_lines(text: str, plan: _Plan, read: Callable[[str], _Plan]) -> _Plan:
    """*plan* (of *text*) with what its MCP event lines hold; *read* plans a reading."""
    held: list[_Data] = []
    found: _Plan = ([], [], {})
    at = text.find(EVENT_FRAME)
    while at != -1:
        stop = text.find("\n", at)
        stop = len(text) if stop == -1 else stop
        start = _data_start(text, at, stop)
        # A frame before *start* has the same end, so the search goes on after it.
        end = stop if start == -1 else start
        if start != -1 and _is_json(text, start):
            try:
                data, more = _event_data(text, start, stop, read)
                end = start + data.read.ends[-1]
                held.append(data)
            except Exception as exc:
                end, more = stop, compat._fail_closed(text, exc, start, stop)
            found[0].extend(more[0])
            found[1].extend(more[1])
            found[2].update(more[2])
        at = text.find(EVENT_FRAME, end)
    # One join for all the lines: a tool's output can hold thousands of them.
    plan = redaction._with_view_plan(text, plan, found, lambda offset: offset)
    return _written_inside(plan, held)


def _event_data(
    text: str, start: int, stop: int, read: Callable[[str], _Plan]
) -> tuple[_Data, _Plan]:
    """The JSON at ``text[start:stop]`` and what it holds."""
    data = _unwrapped(text[start:stop])
    line = data.view
    strings = _strings(line)
    escapes = [esc for s, e in strings for esc in _escapes(line, s, e)]
    spans: list[tuple[int, int, str]] = []
    warnings: list[str] = []
    rules: dict[int, tuple[str, str]] = {}

    def add(view: str, starts: Sequence[int], ends: Sequence[int]) -> None:
        found = read(view)
        for (s, e, tag), warning in zip(found[0], found[1]):
            for x, y in _inside(line, strings, escapes, starts[s], ends[e - 1]):
                x, y = start + data.starts[x], start + data.ends[y - 1]
                spans.append((x, y, tag))
                warnings.append(warning)
                if s in found[2]:
                    rules.setdefault(x, found[2][s])

    if not strings:
        return _Data(start, data, [], []), ([], [], {})
    said = _decoded(line, strings, joiner="\n")
    add(*said)
    if "\\" in said.view:
        again = _decoded(said.view, [(0, len(said.view))])
        add(
            again.view,
            [said.starts[i] for i in again.starts],
            [said.ends[i - 1] for i in again.ends],
        )
    if escapes:
        parts, at = [], 0
        for esc, end, char in escapes:
            parts += [line[at:esc], ("x" if char in '"\\/' else " ") * (end - esc)]
            at = end
        add("".join([*parts, line[at:]]), range(len(line)), range(1, len(line) + 1))
    return _Data(start, data, strings, escapes), (spans, warnings, rules)


def _written_inside(plan: _Plan, held: list[_Data]) -> _Plan:
    """*plan* with each span of an event's JSON, its own and a joined one, written inside
    the strings it covers. *held* is in the order of the text."""
    written: list[tuple[int, int, str]] = []
    named: dict[int, tuple[str, str]] = {}
    begins = [data.start for data in held]
    for s, e, tag in plan[0]:
        pieces = [(s, e)]
        i = bisect.bisect_right(begins, s) - 1
        if i >= 0 and held[i].strings and e <= held[i].start + held[i].read.ends[-1]:
            start, (line, starts, ends), strings, escapes = held[i]
            x = bisect.bisect_right(starts, s - start) - 1
            y = bisect.bisect_left(ends, e - start) + 1
            pieces = [
                (start + starts[x], start + ends[y - 1])
                for x, y in _inside(line, strings, escapes, x, y)
            ]
        for x, y in pieces:
            written.append((x, y, tag))
            if s in plan[2]:
                named[x] = plan[2][s]
    return written, plan[1], named


def _at(strings: list[tuple[int, int]], start: int) -> int:
    """The index of the last of *strings* that starts at or before *start*, or 0."""
    return max(0, bisect.bisect_left(strings, (start + 1,)) - 1)


def _inside(
    line: str,
    strings: list[tuple[int, int]],
    escapes: list[tuple[int, int, str]],
    start: int,
    end: int,
) -> list[tuple[int, int]]:
    """``line[start:end]`` as the stretches of the *strings* it covers, no escape cut.

    A stretch that starts at a number, or covers more than strings and what stands
    between them, is kept whole: nothing it hides is shown for the sake of the JSON. One
    that covers no string's text (a private key's BEGIN line ends its string) is none.
    """
    first = _at(strings, start)
    if not strings[first][0] <= start < strings[first][1] and line[start] not in _MARKS:
        return [(start, end)]
    pieces = []
    at = start
    for i in range(first, len(strings)):
        s, e = strings[i]
        if s >= end:
            break
        x, y = max(s, start), min(e, end)
        if x >= y:
            continue
        if not _BETWEEN.issuperset(line[at:x]):
            return [(start, end)]
        at = y
        n = bisect.bisect_left(escapes, (x,)) - 1
        x = escapes[n][1] if n >= 0 and escapes[n][1] > x else x
        n = bisect.bisect_left(escapes, (y,)) - 1
        y = escapes[n][1] if n >= 0 and escapes[n][1] > y else y
        if x < y:
            pieces.append((x, y))
    if not _BETWEEN.issuperset(line[at:end]):
        return [(start, end)]
    return pieces
