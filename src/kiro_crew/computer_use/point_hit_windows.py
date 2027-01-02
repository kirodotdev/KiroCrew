"""The Windows hit test behind a coordinate ``auto`` click: which control is ON TOP at a point.

:mod:`point_click` matches a point to a record of the cached snapshot, and on Windows the
control comes from UI Automation's own hit test, never from the snapshot's rectangles. A
walk carries no z-order, so where two controls of one window overlap (a navigation
flyout over a page, a sticky header over a list) an area rule would press the one
hidden underneath, which on a Settings window is a link that raises an elevation prompt.
The hit test is the provider's answer to "what is here", which names the control on top
where that answer is right. It is not always: in a Chromium page a raw hit test at a point
covered by an overlay was measured answering the element beneath it, so a point there can
resolve to a control hidden under what is drawn. The check at the press asks again and
refuses when the answer differs (:data:`ERR_POINT_NOW_ANOTHER`), and a press names the
control it pressed.

The answer is found the same way twice, once when the point is resolved and once at the
press:

* **``ElementFromPointBuildCache`` at the physical point**, inside the DPI scope the
  snapshot and the ownership check read their coordinates in. One element-scope cache
  request carries what the climb and the match read (:data:`HIT_PROPERTIES`), so neither
  makes a live property read across the process boundary. Read live, and of the control
  that was found alone, are its id, once, and what an icon says of itself.
* **A climb up the control view** (``get_ControlViewWalker`` and
  ``GetParentElementBuildCache``), the view the snapshot walk numbers, to the nearest
  control of a role in ``point_click_windows.POINT_CLICK_ROLES``. The element at the
  point is often not one: Explorer's name cell is an ``Edit`` inside the row's
  ``ListItem``, and a label sits inside its button. An element whose cached
  ``IsControlElement`` is False is passed over, because the control-view walk cannot
  have indexed it; only an explicit False passes, since the property's default is True.
* **The stop set** (:data:`STOP_ROLES`): at a ``Slider``, ``ScrollBar``, ``Thumb``,
  ``Spinner`` or ``Document`` the point itself is the input (a value, a scroll position,
  a place in a page), so the climb refuses there rather than pressing the row or the
  pane around it. ``Edit`` is not in the set, for the name cell above.
* **Bounds.** At most ``MAX_TREE_DEPTH_LIMIT`` levels, under the walk's own
  ``MAX_WALK_SECS`` deadline, read on the monotonic clock. Each call in the climb is
  bounded by the UI Automation client's timeouts where the system's client supports
  them, as every UIA call this driver makes is, and the deadline bounds the climb as a
  whole.
* **A window that does not answer.** :func:`hit` runs inside the checks a walk runs
  first (``snapshot_windows._answering``): a window an earlier call is stuck in, or one
  that does not answer ``WM_NULL``, is refused before the hit test. The hit test, a
  parent read and ``CompareElements`` that time out (``UIA_E_TIMEOUT``) raise
  ``windows_ffi.UiaTimedOut``, which becomes the same not-responding refusal; nothing
  has been sent at either moment. :func:`confirm` runs inside the driver's lookup,
  which holds those checks already.

:func:`hit` turns the control found into a ``point_click.PointHit``, with the name and
frame converted exactly as ``snapshot_windows.build_snapshot`` converts them, so they
compare with a record field by field. :func:`confirm` runs at the press, on the live
element the driver resolved for the record, and refuses unless ``CompareElements`` says
the control on top is that element: UIA itself decides identity, at the moment it
matters. Every failure refuses with nothing sent, and a refusal names
``element_index`` first and ``global`` second.

Called from inside the driver's guarded block, so a native fault here is a refusal.
"""

from __future__ import annotations

import ctypes
import time
from typing import Any

from kiro_crew.computer_use import point_click, windows_ffi
from kiro_crew.computer_use.point_click import ERR_POINT_NOW_ANOTHER
from kiro_crew.computer_use.point_click_windows import POINT_CLICK_ROLES
from kiro_crew.computer_use.snapshot_windows import _answering, _local_frame, _role_for, _text
from kiro_crew.computer_use.types import (
    MAX_TREE_DEPTH_LIMIT,
    AppRef,
    ElementRec,
)

#: Roles where the point a click lands on is itself the input, so no pattern call on the
#: control, or on one around it, reproduces the click.
STOP_ROLES: frozenset[str] = frozenset({"Slider", "ScrollBar", "Thumb", "Spinner", "Document"})

#: Roles where a person writes, which the climb passes.
_FIELDS = frozenset({"Edit", "ComboBox"})

#: What the hit test caches on each element it reads: the climb decides on the control
#: type and ``IsControlElement``, and the match compares the name and the rectangle. The
#: enabled state picks the disabled refusal, and the focus tells a name that is being
#: written from one that is only shown.
HIT_PROPERTIES: tuple[int, ...] = (
    windows_ffi.UIA_ControlTypePropertyId,
    windows_ffi.UIA_NamePropertyId,
    windows_ffi.UIA_IsEnabledPropertyId,
    windows_ffi.UIA_BoundingRectanglePropertyId,
    windows_ffi.UIA_IsControlElementPropertyId,
    windows_ffi.UIA_HasKeyboardFocusPropertyId,
)

#: What says what a control with no word in its name does, as an icon has none: the first of them
#: with a word. Read live, of the control found alone: a system that does not know one of them gives
#: no answer, where a cache request that names it would fail.
SAYS_PROPERTIES: tuple[int, ...] = (
    windows_ffi.UIA_HelpTextPropertyId,
    windows_ffi.UIA_FullDescriptionPropertyId,
)

ERR_POINT_POSITIONAL = (
    "the point ({x}, {y}) in '{app}' is on a {role}, where the point itself is the input "
    "(a value, a scroll position or a place in the text), so pressing a control cannot "
    "reproduce the click and nothing was sent. Address the control by element_index, or "
    "name click_method 'global' to move the real cursor"
)
ERR_POINT_HIT_FAILED = (
    "could not tell which control of '{app}' is under ({x}, {y}): {why}, so nothing was "
    "sent. Address the control by element_index, or name click_method 'global' to move "
    "the real cursor"
)


def hit(
    app: AppRef,
    point: "tuple[float, float]",
    *,
    origin: "tuple[float, float, float, float]",
) -> "point_click.PointHit | str":
    """The control on top at the screen *point*, in the snapshot's terms, or the refusal.

    *origin* is the window rect the snapshot's frames are relative to. Raises the not-responding refusal when the
    window does not answer (see the module docstring).
    """
    writes: "list[bool | None]" = []
    with windows_ffi.dpi_awareness_scope(), _answering(app):
        found = _climb(app, point, writes)
        if isinstance(found, str):
            return found
        element, role = found
        with windows_ffi.owned(element):
            name = _text(windows_ffi.cached_prop(element, windows_ffi.UIA_NamePropertyId))
            rect = windows_ffi.cached_prop(element, windows_ffi.UIA_BoundingRectanglePropertyId)
            enabled = windows_ffi.cached_prop(element, windows_ffi.UIA_IsEnabledPropertyId)
            # Beside a word for it the next one tells of more than the press: "Look at it before
            # you send it".
            says = name
            for one in SAYS_PROPERTIES:
                if any(map(str.isalnum, says)):
                    break
                says = _text(windows_ffi.prop_value_ex(element, one)[2])
            try:
                itself = windows_ffi.runtime_id(element)
            except windows_ffi.UiaTimedOut:
                itself = None  # what it is called is known, and decides whether a person is asked
    return point_click.PointHit(
        role=role,
        title=name,
        frame=_local_frame(rect, origin),
        enabled=enabled is not False,
        texts=(says,) if says and says != name else (),
        itself=itself,
        writes=True in writes or (None if None in writes else False),
    )


def confirm(
    app: AppRef,
    point: "tuple[float, float]",
    element: Any,
    rec: ElementRec,
    itself: "int | tuple[int, ...] | None" = None,
) -> "str | None":
    """``None`` when the control on top at *point* is *element*, else the refusal.

    *element* is the live element the driver resolved for *rec*, the record about to be
    pressed. The climb runs again, because the window may have changed since the point
    was resolved, and ``CompareElements`` decides whether the two are one control. It also has
    to be *itself*, the one the point was resolved to (``PointHit.itself``): one just like it
    can have taken its place and its number. A
    different control refuses with :data:`ERR_POINT_NOW_ANOTHER`, which names its role
    (``point_click.describe`` says why not its title) and *rec*; no retry turns that into a press, so a
    control hidden under the one on top is never pressed for a hit test that answered
    it once. The reference to *element* stays the caller's.
    """
    x, y = point
    label = app.bundle_id or app.name
    with windows_ffi.dpi_awareness_scope():
        found = _climb(app, point)
        if isinstance(found, str):
            return found
        top, role = found
        with windows_ffi.owned(top), windows_ffi.held_automation() as auto:
            same = ctypes.c_int()
            hr = windows_ffi._answered(
                int(
                    windows_ffi.vcall(auto, "IUIAutomation", "CompareElements")(
                        auto, top, element, ctypes.byref(same)
                    )
                ),
                "comparing the control under the point",
            )
            moved = same.value and itself is not None and windows_ffi.runtime_id(top) != itself
    if hr != windows_ffi.S_OK:
        why = f"comparing it with the control about to be pressed answered {_code(hr)}"
        return ERR_POINT_HIT_FAILED.format(app=label, x=int(x), y=int(y), why=why)
    if moved or not same.value:
        return ERR_POINT_NOW_ANOTHER.format(
            x=int(x),
            y=int(y),
            app=label,
            control=role,
            index=rec.index,
            record=point_click.describe(rec.role, rec.title),
        )
    return None


def _climb(
    app: AppRef, point: "tuple[float, float]", writes: "list[bool | None] | None" = None
) -> "tuple[Any, str] | str":
    """The nearest control of a point-click role at *point* and its role, or the refusal. In
    *writes*, of each field on the way to it whether a drag stays in it, as
    ``point_click.PointHit`` has it.

    The element is AddRef'd for the caller, who releases it. Runs inside the caller's
    DPI scope. A call that times out raises ``windows_ffi.UiaTimedOut``, with every
    element it read released.
    """
    x, y = point
    label = app.bundle_id or app.name

    def failed(why: str) -> str:
        return ERR_POINT_HIT_FAILED.format(app=label, x=int(x), y=int(y), why=why)

    cache = windows_ffi.create_cache_request(HIT_PROPERTIES, scope=windows_ffi.TreeScope_Element)
    with windows_ffi.owned(cache), windows_ffi.held_automation() as auto:
        walker = ctypes.c_void_p()
        hr = int(
            windows_ffi.vcall(auto, "IUIAutomation", "get_ControlViewWalker")(
                auto, ctypes.byref(walker)
            )
        )
        with windows_ffi.owned(walker):
            if hr != windows_ffi.S_OK or not walker:
                return failed(f"the control view could not be read ({_code(hr)})")
            px, py = windows_ffi.quantize_point(x, y)
            current = ctypes.c_void_p()
            hr = int(
                windows_ffi.vcall(auto, "IUIAutomation", "ElementFromPointBuildCache")(
                    auto, windows_ffi.POINT(px, py), cache, ctypes.byref(current)
                )
            )
            try:
                windows_ffi._answered(hr, "the hit test")
                if hr != windows_ffi.S_OK:
                    return failed(f"the hit test answered {_code(hr)}")
                if not current:
                    return failed("the hit test found no element there")
                # ``monotonic``, never wall clock: a clock step must not end or extend
                # the climb.
                deadline = time.monotonic() + windows_ffi.MAX_WALK_SECS
                for _level in range(MAX_TREE_DEPTH_LIMIT):
                    control = windows_ffi.cached_prop(
                        current, windows_ffi.UIA_IsControlElementPropertyId
                    )
                    if control is not False:
                        role = _role_for(
                            windows_ffi.cached_prop(current, windows_ffi.UIA_ControlTypePropertyId)
                        )
                        if role in STOP_ROLES:
                            return ERR_POINT_POSITIONAL.format(
                                app=label, x=int(x), y=int(y), role=role
                            )
                        if role in POINT_CLICK_ROLES:
                            found, current = current, ctypes.c_void_p()
                            return found, role
                        if writes is not None and role in _FIELDS:
                            focus = windows_ffi.UIA_HasKeyboardFocusPropertyId
                            writes.append(
                                role == "ComboBox" or windows_ffi.cached_prop(current, focus)
                            )
                    if time.monotonic() >= deadline:
                        return failed(
                            "the controls around it did not answer within "
                            f"{windows_ffi.MAX_WALK_SECS:g} s"
                        )
                    parent = ctypes.c_void_p()
                    hr = int(
                        windows_ffi.vcall(
                            walker, "IUIAutomationTreeWalker", "GetParentElementBuildCache"
                        )(walker, current, cache, ctypes.byref(parent))
                    )
                    windows_ffi.release(current)
                    current = parent
                    windows_ffi._answered(hr, "reading the control around the point")
                    if hr != windows_ffi.S_OK:
                        return failed(f"reading the control around it answered {_code(hr)}")
                    if not current:
                        return point_click.ERR_NO_CONTROL_AT_POINT.format(
                            app=label, x=int(x), y=int(y)
                        )
                return failed(
                    f"no control it can press lies within {MAX_TREE_DEPTH_LIMIT} levels of it"
                )
            finally:
                windows_ffi.release(current)


def _code(hr: int) -> str:
    """An HRESULT as a refusal prints it."""
    return f"0x{hr & 0xFFFFFFFF:08X}"


__all__ = [
    "ERR_POINT_HIT_FAILED",
    "ERR_POINT_NOW_ANOTHER",
    "ERR_POINT_POSITIONAL",
    "HIT_PROPERTIES",
    "SAYS_PROPERTIES",
    "STOP_ROLES",
    "confirm",
    "hit",
]
