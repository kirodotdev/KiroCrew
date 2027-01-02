"""What the gate's scrub reads of one decision request, and the reading redactors share.

A string can itself be JSON text: a tool call's arguments are stored that way
(``acp/_dispatch_parts/session_update_parser.py``), and an argument can hold JSON text
again. JSON writes a newline as a backslash and a letter, and a letter right before a
key hides it from every pattern that starts at a word boundary. So a string is read as
it is and again with its escapes undone, one level at a time until none is left
(:func:`readings`). The escapes are undone as text, not by parsing: text a point cut
short does not parse and still holds them.

A string can hold more levels than the scan undoes, in a hundred characters. It is never
sent unread, and it costs only itself: :func:`sendable` puts :data:`UNREAD` in place of the
run of text that holds it, and the rest of the request is scanned and sent.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import replace
from typing import Any

from kiro_crew.decisions.types import Choice, Question, question_texts

#: Between two strings the scan reads side by side. A pattern may run over a newline
#: (``Authorization: Bearer``, then the token), so without a character none matches,
#: one string's end and the next one's start could read as a key neither holds.
SCAN_BREAK = "\n\x00\n"

#: Levels of escaping :func:`readings` undoes before it gives up. Writing JSON text inside
#: JSON text doubles the backslashes at each level, so what programs store ends long before
#: this. A backslash spelled as ``\\u005c`` adds five characters a level instead, so a short
#: string can go past it: that string is left out, never read in part.
MAX_LEVELS = 16

#: What stands in a request for a run of text escaped deeper than :data:`MAX_LEVELS`.
UNREAD = "[escaped too deep to read]"

#: Longest *unclipped* text the scrub reads (see ``gate.decide``). A point clips its
#: excerpt at a few thousand characters; this leaves room past that clip for a
#: credential that starts inside it, a PEM block included. Longer text refuses:
#: any cut of the scan can leave a credential's anchor past the cut.
MAX_UNCLIPPED_SCAN_CHARS = 8192


class UnreadDepthError(ValueError):
    """A string still held escapes after the levels its reader undoes, so it is not cleared."""


def escape_layers(text: str, decode: Callable[[str], str], passes: int) -> Iterator[str]:
    """*text* after each pass of *decode*, until a pass changes nothing.

    Raises :class:`UnreadDepthError` when pass number *passes* still changes it, without
    yielding what that pass read: a caller must then refuse the text, not clear the layers
    it was given. The last pass only proves that nothing is left, so *passes* clears one
    level less. *decode* runs as the caller asks for the next layer, never ahead of it.
    """
    for left in range(passes, 0, -1):
        inner = decode(text)
        if inner == text:
            return
        if left > 1:
            yield inner
        text = inner
    raise UnreadDepthError("escaped deeper than the scan reads")


def _inner(text: str) -> str:
    """*text* with one level of JSON's string escapes undone, for a scanner to read.

    Half of a surrogate pair is no character and breaks a scanner that encodes the text.
    It reads as U+FFFD, which no key holds; a whole pair reads as its character.
    """
    if "\\" not in text:
        return text
    # Imported here: a gate that never meets an escape does not load the memory module.
    from kiro_crew.memory_v2 import decode_json_escapes

    inner = decode_json_escapes(text)
    if inner == text:
        return text
    return inner.encode("utf-16", "surrogatepass").decode("utf-16", "replace")


def readings(text: str) -> Iterator[str]:
    """*text* with its escapes undone once, twice and so on, until none is left.

    Raises :class:`UnreadDepthError` past :data:`MAX_LEVELS`.
    """
    return escape_layers(text, _inner, MAX_LEVELS + 1)


def _too_deep(text: str) -> bool:
    try:
        for _reading in readings(text):
            pass
    except UnreadDepthError:
        return True
    return False


def without_unread(text: str) -> str:
    """*text* with :data:`UNREAD` for each run between spaces that is escaped too deep.

    No escape holds a space or reaches over one, so each run is undone on its own at every
    level and the runs beside it lose nothing. The whole run goes, not the escapes alone: a
    key can stand partly in them, and the part beside them would match no pattern.
    """
    if "\\" not in text or not _too_deep(text):
        return text
    out, at = [], 0
    for run in text.split():
        start = text.index(run, at)
        out.append(text[at:start])
        out.append(UNREAD if "\\" in run and _too_deep(run) else run)
        at = start + len(run)
    return "".join([*out, text[at:]])


def readable(text: str) -> str:
    """*text* with each run escaped too deep to read left out, for a caller that cuts it
    next: a cut that ended inside such a run could keep a piece that reads as plain text.
    Text past :data:`MAX_UNCLIPPED_SCAN_CHARS` is returned as it is, since the gate refuses
    its request unread.
    """
    return text if len(text) > MAX_UNCLIPPED_SCAN_CHARS else without_unread(text)


def clip(text: str, limit: int) -> str:
    """The first *limit* characters of *text*, cut after :func:`readable`."""
    return readable(text)[:limit]


def redact_readings(text: str, redact: Callable[[str], str]) -> str:
    """*text* after *redact*, applied to it and to each of its :func:`readings`.

    A key only a deeper reading shows cannot be cut out of the text as written, so the
    result is then that reading, with the key replaced. Otherwise it is ``redact(text)``.
    A run escaped too deep to read is left out first (:func:`without_unread`), after one
    pass over the text as written. Run it on the whole text, before any clip. Raises what
    *redact* raises, and the caller then drops the text. *redact* reads each level as
    written only (``redaction_structured.readings.escapes_as_written``), as the gate does.
    """
    from kiro_crew.security.redaction_structured.readings import escapes_as_written

    with escapes_as_written():
        result = current = without_unread(redact(text))
        # Not ``escape_layers``: each level is redacted before the next is undone.
        for _level in range(MAX_LEVELS + 1):
            inner = _inner(current)
            if inner == current:
                return result
            current = redact(inner)
            if current != inner:
                result = current
    raise UnreadDepthError("escaped deeper than the scan reads")


def _rendered(value: Any, strings: list[str]) -> str:
    """*value* laid out as JSON with every string as the provider decodes it.

    A key name stands beside its value, as it does on the wire. Each string, key names
    included, is also added to *strings*.
    """
    if isinstance(value, Mapping):
        items = (
            f"{_rendered(str(key), strings)}: {_rendered(item, strings)}"
            for key, item in value.items()
        )
        return "{" + ", ".join(items) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_rendered(item, strings) for item in value) + "]"
    if value is None or isinstance(value, (bool, int, float)):
        return str(value)
    text = value if isinstance(value, str) else str(value)
    strings.append(text)
    return f'"{text}"'


def _state_without_unread(value: Any) -> Any:
    """*value* with :func:`without_unread` over every string it sends, itself when none changes."""
    if isinstance(value, Mapping):
        items = {name: _state_without_unread(item) for name, item in value.items()}
        return items if any(items[name] is not item for name, item in value.items()) else value
    if isinstance(value, (list, tuple)):
        parts = [_state_without_unread(item) for item in value]
        return parts if any(a is not b for a, b in zip(parts, value)) else value
    if value is None or isinstance(value, (bool, int, float)):
        return value
    text = value if isinstance(value, str) else str(value)
    cleaned = without_unread(text)
    return value if cleaned == text else cleaned


def sendable(
    state: dict | str, questions: list[Question], unclipped: str = ""
) -> tuple[dict | str, list[Question], str]:
    """The request without the runs that are escaped too deep to read.

    :data:`UNREAD` can stand in what a question is asked ABOUT: a value of the state, or
    the description of an option. It cannot stand in what makes the question: a prompt, an
    option's own id, what yes and no mean, a level, or a name in the state that a question
    points at. A request is worth nothing without one of those, so they stay as they are and
    the scan refuses it (:class:`UnreadDepthError`).

    *unclipped* is only scanned. A point clips it into the state with :func:`clip`.
    """
    asked: list[Question] = []
    for question in questions:
        if isinstance(question, Choice) and question.criteria:
            told = {name: without_unread(str(text)) for name, text in question.criteria.items()}
            if told != question.criteria:
                question = replace(question, criteria=told)
        asked.append(question)
    kept = questions if all(a is b for a, b in zip(asked, questions)) else asked
    return _state_without_unread(state), kept, without_unread(unclipped)


def scan_texts(
    state: dict | str, questions: list[Question], model: str = "", unclipped: str = ""
) -> Iterator[str]:
    """Everything the scrub must clear, as texts to scan one by one.

    The questions and the provider model id are scanned alongside the state
    because they leave the machine in the same request: "the state was clean" says
    nothing about the rubric sent with it, and ``provider.model`` comes from the
    agent-writable config. *unclipped* is what a point cut to build the state.

    The first text is all of it as the provider reads it. Each one after it holds the
    strings that still had escapes, undone one level more. They are separate texts
    because the scanner's decode allowance (``redaction_structured.encoded``) is spent
    per text: one long encoded run read at two levels in one text would use it twice.
    """
    strings: list[str] = []
    if isinstance(state, str):
        strings.append(state)
        parts = [state]
    else:
        parts = [_rendered(state, strings)]
    beside = [model]
    for question in questions:
        beside.extend(question_texts(question))
    beside.append(unclipped)
    whole = SCAN_BREAK.join(parts + beside)
    yield whole
    waiting = [readings(text) for text in strings + beside if "\\" in text]
    while waiting:
        level = [
            (text, reading) for reading in waiting if (text := next(reading, None)) is not None
        ]
        if not level:
            break
        yield SCAN_BREAK.join(text for text, _reading in level)
        # Each text on its own: the break between them holds a NUL, which would make
        # every request look like wide text.
        for text, _reading in level:
            yield from wide_readings(text)
        waiting = [reading for _text, reading in level]
    for text in dict.fromkeys(parts + strings + beside):
        yield from wide_readings(text)


#: Four printable ASCII characters at UTF-16 or UTF-32 spacing: the cheap test that
#: bytes hold wide text at all.
_WIDE_SHAPE = re.compile(
    rb"(?:[\x20-\x7e]\x00){4}|(?:\x00[\x20-\x7e]){4}|(?:[\x20-\x7e]\x00\x00\x00){4}"
)


def wide_readings(text: str) -> Iterator[str]:
    """*text* read as UTF-16/UTF-32, where it holds such text.

    A key written as wide text sits one NUL apart, so no pattern matches it as written.
    Only text whose bytes hold printable ASCII at a wide spacing (:data:`_WIDE_SHAPE`) is
    read, so ordinary text never builds the wide readers' tables. Hex or base64 of wide
    text is the redaction engine's encoded-run detector's to read, not this scan's.
    """
    from kiro_crew.dashboard.file_diff.wide_text import readings as wide

    if "\x00" in text:
        raw = text.encode("utf-8", "surrogatepass")
        if _WIDE_SHAPE.search(raw):
            for decoded in wide(raw):
                yield decoded
                # Escapes written inside the wide text (a JSON log's ``\n``) are read
                # like any other: each level, with the same depth refusal.
                if "\\" in decoded:
                    yield from readings(decoded)
