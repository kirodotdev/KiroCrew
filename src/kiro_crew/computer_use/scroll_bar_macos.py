"""The scroll bar of an element on macOS: which one it is, where it stands, and its page areas.

``macos_driver`` presses the page area and words the reply. What the reply rests on is read here.
"""

from __future__ import annotations

import time

from kiro_crew.computer_use import macos_ffi
from kiro_crew.computer_use.types import (
    AX_VALUE,
    SCROLL_DOWN,
    SCROLL_LEFT,
    SCROLL_RIGHT,
    SCROLL_UP,
)

# The scroll bar that moves along each direction's axis, and the subrole of its
# page area: the track segment between the thumb and the end, which scrolls one
# page per press like a click on the trough. TextEdit's scroll area refuses
# AXScrollDownByPage with -25205 and ignores a pid-posted wheel event aimed at its
# centre, while its vertical bar exposes both page areas as pressable buttons.
_BAR_ATTRS: dict[str, str] = {
    SCROLL_UP: "AXVerticalScrollBar",
    SCROLL_DOWN: "AXVerticalScrollBar",
    SCROLL_LEFT: "AXHorizontalScrollBar",
    SCROLL_RIGHT: "AXHorizontalScrollBar",
}
_ORIENTATIONS: dict[str, str] = {
    SCROLL_UP: "AXVerticalOrientation",
    SCROLL_DOWN: "AXVerticalOrientation",
    SCROLL_LEFT: "AXHorizontalOrientation",
    SCROLL_RIGHT: "AXHorizontalOrientation",
}
_PAGE_AREA_SUBROLES: dict[str, str] = {
    SCROLL_UP: "AXDecrementPage",
    SCROLL_DOWN: "AXIncrementPage",
    SCROLL_LEFT: "AXDecrementPage",
    SCROLL_RIGHT: "AXIncrementPage",
}
# How far up from the addressed element to look for its scroll bar: a model that
# addresses the text area rather than the scroll area around it still scrolls.
_SEARCH_HOPS = 3
# A page-area press ANIMATES the scroll: on TextEdit the position still reads 1.0
# right after the press, 0.85 after 50 ms and 0.0 after 250 ms. So each
# press is followed by polling until the position has moved and then held still,
# for at most _SETTLE_POLLS x SETTLE_INTERVAL_SECS.
SETTLE_INTERVAL_SECS = 0.05
_SETTLE_POLLS = 20


def bar_for(element: object, direction: str) -> object:
    """The scroll bar for *direction*'s axis as a RETAINED reference, or ``None``.

    The addressed element itself when it is that scroll bar, otherwise the bar its
    nearest scroll area (itself or up to :data:`_SEARCH_HOPS` ancestors)
    names. The caller releases the result. A bar read from a scroll area gets its
    messaging timeout before its first read (:func:`macos_ffi.ax_bound`); the addressed
    element came out of the walk and already has one.
    """
    if macos_ffi.ax_str(element, "AXRole") == "AXScrollBar":
        if macos_ffi.ax_str(element, "AXOrientation") == _ORIENTATIONS[direction]:
            return macos_ffi.retain(element)
        return None
    attr = _BAR_ATTRS[direction]
    current = macos_ffi.retain(element)
    try:
        for _ in range(_SEARCH_HOPS + 1):
            with macos_ffi.ax_owned_attr(current, attr) as (value, err):
                if (
                    err == macos_ffi.AX_ERR_SUCCESS
                    and value is not None
                    and macos_ffi.cf_is(value, macos_ffi.type_ids().ax_element)
                ):
                    return macos_ffi.ax_bound(macos_ffi.retain(value))
            parent = macos_ffi.ax_parent(current)
            macos_ffi.release_all([current])
            current = parent
            if current is None:
                return None
        return None
    finally:
        macos_ffi.release_all([current])


def position_of(bar: object) -> "float | None":
    """The scroll bar's position, 0.0 (start) to 1.0 (end), or ``None`` if unread."""
    with macos_ffi.ax_owned_attr(bar, AX_VALUE) as (value, err):
        if err != macos_ffi.AX_ERR_SUCCESS or value is None:
            return None
        return macos_ffi.cf_number_double(value)


def settled_position(bar: object, previous: "float | None") -> "float | None":
    """The bar's position once a press has finished moving it.

    Polls until the position differs from *previous* and two reads agree, so an
    animated scroll is read at its end rather than mid-flight or before it starts.
    Returns *previous* unchanged when nothing moved within the poll budget, and
    ``None`` when the position cannot be read.
    """
    last = position_of(bar)
    moved = last is not None and last != previous
    for _ in range(_SETTLE_POLLS):
        time.sleep(SETTLE_INTERVAL_SECS)
        current = position_of(bar)
        if current is None:
            return last
        if moved and current == last:
            return current
        moved = moved or current != previous
        last = current
    return last


def page_area(bar: object, direction: str) -> object:
    """The bar's page area toward *direction* as a RETAINED reference, or ``None``."""
    subrole = _PAGE_AREA_SUBROLES[direction]
    parts = macos_ffi.ax_children(bar)
    try:
        for part in parts:
            if macos_ffi.ax_str(part, "AXSubrole") == subrole:
                return macos_ffi.retain(part)
        return None
    finally:
        macos_ffi.release_all(parts)


def at_end(position: float, direction: str) -> bool:
    """True when *position* is at the exact end *direction* scrolls toward."""
    if direction in (SCROLL_DOWN, SCROLL_RIGHT):
        return position == 1.0
    return position == 0.0


def toward_end(before: float, after: float, direction: str) -> bool:
    """True when the move from *before* to *after* went toward the end *direction* names."""
    end = 1.0 if direction in (SCROLL_DOWN, SCROLL_RIGHT) else 0.0
    return (after - before) * (end - before) > 0


__all__ = [
    "SETTLE_INTERVAL_SECS",
    "at_end",
    "bar_for",
    "page_area",
    "position_of",
    "settled_position",
    "toward_end",
]
