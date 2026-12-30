"""Write a macOS ``set_value`` and read it back through the element it wrote.

:meth:`MacOSBackend.set_value <kiro_crew.computer_use.macos_driver.MacOSBackend.set_value>`
calls :func:`write` inside its ``_addressed`` scope, so the element is live for every
read. The answer is evidence only, an :class:`~kiro_crew.computer_use.types.EffectFact`;
:mod:`~kiro_crew.computer_use.effect` words it, and decides whether it proves the
write did not apply.

The order is chosen so a read never runs where its answer cannot count:

1. **The surface**, from the element up through its ancestors to its window. An
   ``AXWebArea`` on the way makes it web content, whose readback echoes a write the
   page may not have taken, so no value is read at all. A window holding an
   ``AXDocument`` makes it a document, whose edit an accessibility write leaves
   unregistered: the readback still shows whether the write applied, but it never
   confirms.
2. **The value before the write**, through the same element.
3. **The write.**
4. **The value after it**, through the same element, with :func:`effect.reread`'s
   bounded rereads for an app that applies a write a moment after answering.

Every read stops at the first unreadable answer and at :data:`READBACK_BUDGET_SECS`
on this module's monotonic clock, and either stop leaves the fact inconclusive: a
hung app answers each read only after the messaging timeout, so one unreadable answer
ends the readback instead of starting a chain of them. The write itself is never
skipped. No value is logged or returned: the fact carries codes, not text.
"""

from __future__ import annotations

import time
from typing import Callable

from kiro_crew.computer_use import effect, macos_ffi, served_call
from kiro_crew.computer_use.snapshot_macos import AX_WEB_AREA
from kiro_crew.computer_use.types import (
    AX_DOCUMENT,
    AX_ROLE,
    AX_VALUE,
    MAX_TREE_DEPTH_LIMIT,
    READBACK_INCONCLUSIVE,
    READBACK_MATCHED,
    READBACK_UNCHANGED,
    SURFACE_DOCUMENT,
    SURFACE_NATIVE,
    SURFACE_WEB,
    EffectFact,
)

#: Every read of one readback, the surface walk included, ends by this long after the
#: readback started. The rereads alone take up to 0.3 s; a healthy app answers each
#: read in milliseconds.
READBACK_BUDGET_SECS = 1.0
#: The ancestor walk climbs at most as far as a walk can number an element below its
#: window, so any element the model was shown reaches its window inside the bound.
SURFACE_HOPS = MAX_TREE_DEPTH_LIMIT
_AX_WINDOW_ROLE = "AXWindow"
#: Surfaces whose readback is the control's own state.
_OWN_STATE_SURFACES = (SURFACE_NATIVE, SURFACE_DOCUMENT)
_INCONCLUSIVE = EffectFact(readback=READBACK_INCONCLUSIVE, same_handle=True)


def write(
    element: object, value: str, *, unchanged: "Callable[[], bool]" = lambda: True
) -> "tuple[int, EffectFact] | None":
    """Set *element*'s ``AXValue`` to *value* and read it back: ``(ax_error, fact)``.

    The fact means something only when the error is success; the caller refuses on
    any other error as before. ``None``, with nothing written, when the field is not
    *unchanged*, which is asked last.
    """
    deadline = time.monotonic() + READBACK_BUDGET_SECS
    surface = surface_of(element, deadline)
    before = _value(element, deadline) if surface in _OWN_STATE_SURFACES else None
    served_call.check()
    if not unchanged():
        return None
    served_call.check_over()
    err = macos_ffi.ax_set_str(element, AX_VALUE, value)
    if surface == SURFACE_WEB:
        return err, EffectFact(readback=READBACK_INCONCLUSIVE, same_handle=True, surface=surface)
    if surface is None or before is None or err != macos_ffi.AX_ERR_SUCCESS:
        return err, _INCONCLUSIVE
    after = effect.reread(
        lambda: _value(element, deadline), lambda read: read is None or read == value
    )
    if after == value:
        readback = READBACK_MATCHED
    elif after is not None and after == before:
        readback = READBACK_UNCHANGED
    else:
        readback = READBACK_INCONCLUSIVE
    return err, EffectFact(readback=readback, same_handle=True, surface=surface)


def _value(element: object, deadline: float) -> "str | None":
    """*element*'s ``AXValue`` as text, or ``None`` when it cannot be read as text.

    An attribute that answers "no value" reads as empty, which is what an emptied
    field reports. Past *deadline* nothing is read.
    """
    if time.monotonic() >= deadline:
        return None
    with macos_ffi.ax_owned_attr(element, AX_VALUE) as (raw, err):
        if err == macos_ffi.AX_ERR_NO_VALUE:
            return ""
        if err != macos_ffi.AX_ERR_SUCCESS or raw is None:
            return None
        if not macos_ffi.cf_is(raw, macos_ffi.type_ids().string):
            return None
        return macos_ffi.cf_string_value(raw)


def surface_of(element: object, deadline: float) -> "str | None":
    """The ``SURFACE_*`` *element* sits on, or ``None`` when the walk could not tell.

    Climbs from the element itself to the first ``AXWindow``: at most
    :data:`SURFACE_HOPS` parents, the role of each one read, the last included, and
    every parent released. An unreadable role, a missing parent before a window, the
    hop bound and the deadline all answer ``None``. :mod:`ax_select_macos` asks it too,
    to keep a selection on a web page out of its route.
    """
    current = element
    owned: list = []
    try:
        while time.monotonic() < deadline:
            role = macos_ffi.ax_str(current, AX_ROLE)
            if role == AX_WEB_AREA:
                return SURFACE_WEB
            if role == _AX_WINDOW_ROLE:
                return _window_surface(current, deadline)
            if not role or len(owned) == SURFACE_HOPS:
                return None
            parent = macos_ffi.ax_parent(current)
            if parent is None:
                return None
            owned.append(parent)
            current = parent
        return None
    finally:
        macos_ffi.release_all(owned)


def _window_surface(window: object, deadline: float) -> "str | None":
    """:data:`SURFACE_DOCUMENT` for a window holding an ``AXDocument``, else native.

    A window that does not support the attribute, or holds no value or an empty one,
    is native. Any other error is unreadable, and a value that is not text counts as a
    document, so neither can lead to a confirm.
    """
    if time.monotonic() >= deadline:
        return None
    with macos_ffi.ax_owned_attr(window, AX_DOCUMENT) as (raw, err):
        if err in (macos_ffi.AX_ERR_ATTRIBUTE_UNSUPPORTED, macos_ffi.AX_ERR_NO_VALUE):
            return SURFACE_NATIVE
        if err != macos_ffi.AX_ERR_SUCCESS:
            return None
        if raw is None:
            return SURFACE_NATIVE
        if macos_ffi.cf_is(raw, macos_ffi.type_ids().string) and not macos_ffi.cf_string_value(raw):
            return SURFACE_NATIVE
        return SURFACE_DOCUMENT


__all__ = ["READBACK_BUDGET_SECS", "SURFACE_HOPS", "surface_of", "write"]
