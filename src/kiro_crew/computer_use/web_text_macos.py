"""Put a text with line breaks into a field of a web page on macOS.

A page drops a typed U+000A: Chrome gets it as a key without a meaning, and the lines run
together. Measured there: writing ``AXSelectedText`` answers success and does nothing, and
writing ``AXValue`` of a ``textarea`` puts the lines in, tells the page with one input event and
sends nothing. Nothing there takes a text at the live caret in one step, so what a person types in
the moment between the last read and the write is written over. So :func:`put` reads the field and its caret, writes the whole value once with the
text in it, reads it back and sets the caret behind the text. Such a write could take away what it
did not know of, so it is made only when all of the field was read, its kind is certain, and the
text and the caret are still the same right before. The page's undo does not take such
a write back, which the answer says.

A field with formatted text (``contenteditable``) is left alone: its value written whole loses
the format, and the page is told of nothing. The two have the same role and the same attributes.
Only the children tell: a ``textarea`` has none, and such a field has its text as children, once
there is text in it. So a line goes into an empty field by keys first, and then it can be told.
"""

from __future__ import annotations

import time
from typing import Final, TypeAlias

from kiro_crew.computer_use import (
    effect,
    line_breaks,
    macos_ffi,
    served_call,
    snapshot_macos,
    structured,
    type_text_macos,
)
from kiro_crew.computer_use.types import (
    AX_CHILDREN,
    AX_SELECTED_TEXT_RANGE,
    AX_VALUE,
    AppRef,
    ComputerUseError,
    ElementRec,
)

#: How long a page gets to take the focus.
_FOCUS_WAIT_SECS: Final = 1.0
_POLL_SECS: Final = 0.05
#: The text of a field and its caret or selection, ``None`` for what it did not say.
_Reading: TypeAlias = "tuple[str | None, tuple[int, int] | None]"


def put(app: AppRef, rec: ElementRec, element: object, text: str, borrowed: bool) -> str:
    """Put *text* where the caret of *element* is, or over its selection. The note for the answer.

    *element* has the focus of *app*, so its caret is the one a person would see. *borrowed* is what
    ``type_text_macos.aimed`` did.
    """
    unread = ComputerUseError(line_breaks.ERR_PAGE_FIELD_UNREAD.format(index=rec.index))
    # A page takes a focus that was just written a moment later, and says its caret only then.
    ends = time.monotonic() + _FOCUS_WAIT_SECS
    while not snapshot_macos.holds_focus(app, element) and time.monotonic() < ends:
        time.sleep(_POLL_SECS)
    before, spot = _read(element)
    if before is None or spot is None:
        raise unread
    start, end = 2 * spot[0], 2 * sum(spot)
    old, new = _units(before), _units(text)
    now: _Reading = (before, spot)
    first = ""
    if not before.strip():
        # With no text in it the two kinds look the same. The first line belongs there first.
        first = text.partition("\n")[0]
        if not first.strip():
            raise unread
        # The reading first and the focus last: a person can click another field while it is read.
        seen = type_text_macos.look(app, element, first)
        if not snapshot_macos.holds_focus(app, element):
            raise unread
        # In a borrowed window this ends between two parts when the focus goes elsewhere.
        sent, note = type_text_macos.type_into(app, first, seen, borrowed)
        if sent < len(first):
            cut = line_breaks.ERR_PAGE_LINE_CUT.format(sent=sent, index=rec.index, note=note)
            raise ComputerUseError(cut)
        known = _text(old[:start] + _units(first) + old[end:]), (
            spot[0] + len(_units(first)) // 2,
            0,
        )
        now = effect.reread(lambda: _read(element), lambda read: read[0] is None or read == known)
        if now != known:
            unsure = line_breaks.ERR_PAGE_KEYS_UNCONFIRMED
            raise ComputerUseError(unsure.format(index=rec.index, line=first))
    children = _children(element)
    begun = ComputerUseError(line_breaks.ERR_PAGE_BEGUN.format(index=rec.index, line=first))
    if children is None:
        raise begun if first else unread
    if children:
        refusal = line_breaks.ERR_RICH_PAGE_BEGUN if first else line_breaks.ERR_RICH_PAGE
        raise ComputerUseError(refusal.format(index=rec.index, line=first))
    wanted = _text(old[:start] + new + old[end:])
    if _read(element) != now:
        raise (
            begun
            if first
            else ComputerUseError(line_breaks.ERR_PAGE_CHANGED.format(index=rec.index))
        )
    # Nothing slow after these two.
    try:
        served_call.check()
        if not structured.may_type():
            raise ComputerUseError(structured.OVER)
    except ComputerUseError as stop:
        if not first:
            raise
        ended = line_breaks.ERR_PAGE_BEGUN_ENDED.format(refusal=stop, line=first)
        raise ComputerUseError(ended) from stop
    err = macos_ffi.ax_set_str(element, AX_VALUE, wanted)
    served_call.note_sent()  # the page shows this one last, after the keys of the first line
    after, chosen = effect.reread(lambda: _read(element), lambda read: read[0] in (None, wanted))
    refused = err != macos_ffi.AX_ERR_SUCCESS and after == now[0]
    if after != wanted or refused:
        refusal = line_breaks.ERR_PAGE_READS_DIFFERENTLY
        if refused:
            refusal = line_breaks.ERR_PAGE_REFUSED
        so_far = f", with the line {first!r} typed" if first else ""
        raise ComputerUseError(refusal.format(index=rec.index, begun=so_far))
    # The write leaves the caret at the end of the field, where the next text would go. Any other
    # place than that, or where it was, is a person's.
    behind = (spot[0] + len(new) // 2, 0)
    left = chosen in (now[1], (len(_units(wanted)) // 2, 0))
    if left and not served_call.current().refusal():
        macos_ffi.ax_set_range(element, AX_SELECTED_TEXT_RANGE, *behind)
    at = effect.reread(lambda: _read(element)[1], lambda read: read in (None, behind))
    said = line_breaks.NOTE_LINE_THEN_VALUE if first else line_breaks.NOTE_WHOLE_VALUE
    return said + ("" if at == behind else line_breaks.NOTE_CARET)


def _children(element: object) -> "int | None":
    """How many children *element* has, or ``None`` when it did not say."""
    with macos_ffi.ax_owned_attr(element, AX_CHILDREN) as (raw, err):
        if err != macos_ffi.AX_ERR_SUCCESS or not macos_ffi.cf_is(raw, macos_ffi.type_ids().array):
            return None
        return len(macos_ffi.cf_array_items(raw, limit=1))


def whole_text(element: object) -> "str | None":
    """All the text of *element*, or ``None`` when it did not say it or a part of it cannot be
    read, which a write would lose."""
    with macos_ffi.ax_owned_attr(element, AX_VALUE) as (raw, err):
        if err == macos_ffi.AX_ERR_NO_VALUE:
            return ""
        if err != macos_ffi.AX_ERR_SUCCESS or not macos_ffi.cf_is(raw, macos_ffi.type_ids().string):
            return None
        text = macos_ffi.cf_string_value(raw)
        return text if len(_units(text)) == 2 * macos_ffi.cf_string_units(raw) else None


def _read(element: object) -> _Reading:
    """All the text of *element* and its caret or selection; ``None`` for what it did not say."""
    with macos_ffi.ax_read_scope():  # a browser that hangs costs one wait for both
        text = whole_text(element)
        spot = macos_ffi.ax_range(element, AX_SELECTED_TEXT_RANGE)
    if spot is not None and not 0 <= 2 * spot[0] <= 2 * sum(spot) <= len(_units(text or "")):
        spot = None
    if spot is None and text == "":
        spot = (0, 0)  # the only place there, also in a field nobody has clicked yet
    return text, spot


def _units(text: str) -> bytes:
    """*text* as UTF-16, in which a range counts."""
    return text.encode("utf-16-le", "surrogatepass")


def _text(units: bytes) -> str:
    return units.decode("utf-16-le", "surrogatepass")


__all__ = ["put"]
