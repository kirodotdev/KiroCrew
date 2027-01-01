"""The place of a text in a field of a Mac app (:mod:`kiro_crew.computer_use.spot`)."""

from __future__ import annotations

import time
from typing import Final

from kiro_crew.computer_use import macos_ffi, snapshot_macos, structured, web_text_macos
from kiro_crew.computer_use.spot import Reads
from kiro_crew.computer_use.types import (
    AX_NUMBER_OF_CHARACTERS,
    AX_SELECTED_TEXT,
    AX_SELECTED_TEXT_RANGE,
    AppRef,
)

#: How long a page gets to take the focus: it says where its cursor is only then.
_FOCUS_WAIT_SECS: Final = 1.0
_POLL_SECS: Final = 0.05


def settle(app: AppRef, element: object) -> None:
    """Have the selection of *element*, which was just given the focus of *app*, where the call wants
    its text, or refuse. For a call that wants no place it does nothing."""
    if not structured.wants_spot():
        return
    ends = time.monotonic() + _FOCUS_WAIT_SECS
    while not snapshot_macos.holds_focus(app, element) and time.monotonic() < ends:
        time.sleep(_POLL_SECS)
    with macos_ffi.ax_read_scope():  # an app that hangs costs one wait for all of them
        structured.settle(
            Reads(
                size=lambda: _size(element),
                span=lambda: macos_ffi.ax_range(element, AX_SELECTED_TEXT_RANGE),
                select=lambda at, n: macos_ffi.ax_set_range(element, AX_SELECTED_TEXT_RANGE, at, n),
                picked=lambda: macos_ffi.ax_str(element, AX_SELECTED_TEXT) or None,
                whole=lambda: _whole(element),
                units=_units,
                focused=lambda: snapshot_macos.holds_focus(app, element),
            )
        )


def _whole(element: object) -> "str | None":
    with macos_ffi.ax_read_scope():  # it is read once more after the last letter
        return web_text_macos.whole_text(element)


def _size(element: object) -> "int | None":
    """How many units *element* says it holds, or its text has where it does not say."""
    with macos_ffi.ax_owned_attr(element, AX_NUMBER_OF_CHARACTERS) as (value, err):
        if err == macos_ffi.AX_ERR_SUCCESS and value is not None:
            return macos_ffi.cf_number_int(value)
    text = web_text_macos.whole_text(element)
    return None if text is None else _units(text)


def _units(text: str) -> int:
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


__all__ = ["settle"]
