"""Line breaks and tabs in a text that goes into a field of another app.

In a field of one line they mean nothing, and an app can take one as "send" or "search": a typed
U+000A in the middle of a text sent the first half of it (measured in a macOS text field). So none
is ever sent there. One at the start or the end stays out, one inside goes in as a space, and the
result says so and names the key to press. A field of more lines gets every one of them. A terminal
runs what stands there, so one at the start or the end stays out of it and of any field that could
be one (:func:`without_edges`).
"""

from __future__ import annotations

from typing import Final

from kiro_crew.computer_use.types import ComputerUseError
from kiro_crew.computer_use.types_tools import TOOL_PRESS_KEY, TOOL_SET_VALUE

#: AT-SPI's ``SINGLE_LINE`` state: a Linux field that takes one line has it.
ATSPI_SINGLE_LINE: Final = 26
_BREAKS: Final = "\r\n\t"

_PRESS: Final = (
    f"To press Enter or Tab there, use {TOOL_PRESS_KEY} with 'return' or 'tab', or click the "
    "control for it where keys are refused"
)
NOTE_LEFT_OUT: Final = (
    ", without the line break or tab at its start or end, because this field takes one line. "
    f"{_PRESS}"
)
NOTE_SPACES: Final = (
    ". This field takes one line, so each line break or tab inside the text became a space"
)
NOTE_AS_CHARACTERS: Final = (
    ". A line break or tab inside it may not have gone in, since not every field takes one, and a "
    "terminal can take a line break as Enter: check it, and to press Enter or Tab use "
    f"{TOOL_PRESS_KEY} with 'return' or 'tab'"
)
#: A page keeps the format of such a field in elements of its own, and its value written whole is
#: plain text. ``shift+return`` is not pressed unasked: in a code cell it runs the cell.
ERR_RICH_PAGE: Final = (
    "nothing was sent: element {index} is a field with formatted text on a web page, which drops a "
    f"typed line break. Type each line by itself and press {TOOL_PRESS_KEY} 'shift+return' between "
    "them: that is a new line in most such fields, but in a code cell it runs the cell"
)
ERR_RICH_PAGE_BEGUN: Final = (
    "only the line {line!r} was typed: element {index} is a field with formatted text on a web page, "
    f"which drops a typed line break. Go on from there: press {TOOL_PRESS_KEY} 'shift+return' for "
    "each new line and type the next one. In a code cell that key runs the cell"
)
ERR_PAGE_FIELD_UNREAD: Final = (
    "nothing was sent: the text, the caret or the kind of element {index} could not be told, and a "
    "web page drops a typed line break. Click where the text belongs and try again, or give the field its "
    f"whole text with {TOOL_SET_VALUE}"
)
NOTE_WHOLE_VALUE: Final = (
    ". It went in as one change of the whole field, so the page's undo does not take it back"
)
NOTE_LINE_THEN_VALUE: Final = (
    ". The first line went in by keys, and then the whole text as one change of the field, which "
    "the page's undo does not take back"
)
NOTE_CARET: Final = (
    ". The caret could not be confirmed behind the text, so click where the next text belongs"
)
ERR_PAGE_KEYS_UNCONFIRMED: Final = (
    "the keys of the line {line!r} were sent to element {index}, but the field does not show the "
    "line as it was given, and the rest was not sent. Read the field and go on from there"
)
ERR_PAGE_LINE_CUT: Final = "only {sent} character(s) were typed into element {index}{note}"
ERR_PAGE_BEGUN: Final = (
    "only the line {line!r} was typed into element {index}, and the rest was not sent: the text or "
    "the kind of the field could not be confirmed then. Read the field and go on from there"
)
ERR_PAGE_BEGUN_ENDED: Final = "{refusal} Only the line {line!r} had been typed"
ERR_PAGE_REFUSED: Final = (
    "the page did not take the text for element {index}, and the field is as it was before this "
    "write{begun}. It may be read-only"
)
ERR_PAGE_CHANGED: Final = (
    "nothing was sent: the text or the caret of element {index} changed while this call read it, "
    "so another write may be going on there. Read the field and try again"
)
ERR_PAGE_READS_DIFFERENTLY: Final = (
    "the text was written to element {index} as one change of the whole field, but the field could "
    "not be read back with it. Read the field before you go on, and do not type it again unread"
)
NOTE_COUNTED: Final = (
    "A line break or tab at the start or end was left out, or \\r\\n was typed as one, and "
    "characters are counted in what was to be typed"
)
NOTE_UNITS: Final = " This field counts a character such as an emoji as two."
NOTE_EDGE: Final = f", without the line break or tab at its start or end: {{why}}. {_PRESS}"
#: Why :func:`without_edges` leaves one out.
WHY_LINES_UNKNOWN: Final = (
    "the field does not say how many lines it takes, and one can take that as Enter"
)
WHY_TERMINAL: Final = "a terminal takes a line break as Enter"
WHY_MAY_BE_KEY: Final = (
    "this field may take one as a key, as a terminal inside an app takes a line break as Enter"
)
WHY_KEYS_ALONE: Final = "this field takes keys alone, and the key for one could leave it or send"
ERR_ONLY_BREAKS_UNKNOWN: Final = (
    f"nothing was sent: the text is only a line break or a tab, which can count as Enter. {_PRESS}"
)
ERR_ONLY_BREAKS: Final = (
    "nothing was sent: the text is only a line break or a tab, and element {index} takes one "
    f"line. {_PRESS}"
)


def typed(text: str) -> str:
    """*text* with each line break as one ``\\n``: a typed ``\\r`` can count as Enter."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def counted(given: str, kept: str) -> str:
    """What a typing that ended early says when *kept*, what was to be typed, has another length
    than *given*, so that a count of the one is no place in the other."""
    return "" if len(given) == len(kept) else NOTE_COUNTED


def any_in(text: str) -> bool:
    """Is there a line break or a tab in *text*?"""
    return any(ch in text for ch in _BREAKS)


def _edges_out(text: str) -> str:
    """*text* with no break or tab in the white space at its start and end. The spaces stay."""
    body = text.strip()
    lead, _, tail = text.partition(body) if body else (text, "", "")
    lead, tail = ("".join(ch for ch in run if ch not in _BREAKS) for run in (lead, tail))
    return f"{lead}{body}{tail}"


def for_one_line(text: str, index: int) -> "tuple[str, str]":
    """What of *text* goes into element *index*, a field of one line, and a note or ``""``."""
    kept = _edges_out(text)
    if text and not kept:
        raise ComputerUseError(ERR_ONLY_BREAKS.format(index=index))
    one = " ".join(kept.replace("\r\n", "\n").replace("\t", "\n").replace("\r", "\n").split("\n"))
    return one, (NOTE_LEFT_OUT if kept != text else "") + (NOTE_SPACES if one != kept else "")


def without_edges(text: str, why: str) -> "tuple[str, str]":
    """*text* without a break or tab at an end, and the note, where one could count as Enter."""
    kept = _edges_out(text)
    if text and not kept:
        raise ComputerUseError(ERR_ONLY_BREAKS_UNKNOWN)
    return kept, NOTE_EDGE.format(why=why) if kept != text else ""


def as_characters(text: str) -> str:
    """The note for a break or tab inside *text* where the field may not take it as one, or ``""``."""
    return NOTE_AS_CHARACTERS if any_in(text) else ""


__all__ = [
    "ATSPI_SINGLE_LINE",
    "ERR_ONLY_BREAKS",
    "ERR_ONLY_BREAKS_UNKNOWN",
    "ERR_PAGE_BEGUN",
    "ERR_PAGE_BEGUN_ENDED",
    "ERR_PAGE_CHANGED",
    "ERR_PAGE_FIELD_UNREAD",
    "ERR_PAGE_KEYS_UNCONFIRMED",
    "ERR_PAGE_LINE_CUT",
    "ERR_PAGE_READS_DIFFERENTLY",
    "ERR_PAGE_REFUSED",
    "ERR_RICH_PAGE",
    "ERR_RICH_PAGE_BEGUN",
    "NOTE_AS_CHARACTERS",
    "NOTE_CARET",
    "NOTE_COUNTED",
    "NOTE_EDGE",
    "NOTE_LEFT_OUT",
    "NOTE_LINE_THEN_VALUE",
    "NOTE_SPACES",
    "NOTE_UNITS",
    "NOTE_WHOLE_VALUE",
    "WHY_KEYS_ALONE",
    "WHY_LINES_UNKNOWN",
    "WHY_MAY_BE_KEY",
    "WHY_TERMINAL",
    "any_in",
    "as_characters",
    "counted",
    "for_one_line",
    "typed",
    "without_edges",
]
