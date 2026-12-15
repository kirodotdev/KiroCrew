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
  request carries what the climb and the match read (:data:`HIT_PROPERTIES`), so no
  live property read crosses the process boundary.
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
from kiro_crew.computer_use.point_click_windows import POINT_CLICK_ROLES
from kiro_crew.computer_use.snapshot_windows import _answering, _local_frame, _role_for, _text
from kiro_crew.computer_use.types import (
    DEFAULT_TEXT_LIMIT,
    MAX_TREE_DEPTH_LIMIT,
    AppRef,
    ElementRec,
)

#: Roles where the point a click lands on is itself the input, so no pattern call on the
#: control, or on one around it, reproduces the click.
STOP_ROLES: frozenset[str] = frozenset({"Slider", "ScrollBar", "Thumb", "Spinner", "Document"})

#: What the hit test caches on each element it reads: the climb decides on the control
#: type and ``IsControlElement``, and the match compares the name and the rectangle. The
#: enabled state picks the disabled refusal.
HIT_PROPERTIES: tuple[int, ...] = (
    windows_ffi.UIA_ControlTypePropertyId,
    windows_ffi.UIA_NamePropertyId,
    windows_ffi.UIA_IsEnabledPropertyId,
    windows_ffi.UIA_BoundingRectanglePropertyId,
    windows_ffi.UIA_IsControlElementPropertyId,
)

ERR_POINT_POSITIONAL = (
    "the point ({x}, {y}) in '{app}' is on a {role}, where the point itself is the input "
    "(a value, a scroll position or a place in the text), so pressing a control cannot "
    "reproduce the click and nothing was sent. Address the control by element_index, or "
    "name click_method 'global' to move the real cursor"
)
#: At the press, the control on top is not the element the point matched when it was
#: resolved. Either the window changed in between, or the app's hit test answered
#: another control the first time: on a fresh Edge window the first point click at an
#: overlay button was refused here on 10 of 10 windows, and the same click again pressed
#: the button.
ERR_POINT_NOW_ANOTHER = (
    "the control under ({x}, {y}) in '{app}' is now {control}, not element {index} "
    "({record}) that the point matched a moment ago: the window changed, or the app's "
    "hit test first answered another control, so nothing was sent. Click the same point "
    "again, or address the control by element_index"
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
    text_limit: int,
) -> "point_click.PointHit | str":
    """The control on top at the screen *point*, in the snapshot's terms, or the refusal.

    *origin* is the window rect the snapshot's frames are relative to, and *text_limit*
    the length its titles were clipped at. Raises the not-responding refusal when the
    window does not answer (see the module docstring).
    """
    with windows_ffi.dpi_awareness_scope(), _answering(app):
        found = _climb(app, point)
        if isinstance(found, str):
            return found
        element, role = found
        with windows_ffi.owned(element):
            name = windows_ffi.cached_prop(element, windows_ffi.UIA_NamePropertyId)
            rect = windows_ffi.cached_prop(element, windows_ffi.UIA_BoundingRectanglePropertyId)
            enabled = windows_ffi.cached_prop(element, windows_ffi.UIA_IsEnabledPropertyId)
    return point_click.PointHit(
        role=role,
        title=_text(name, text_limit),
        frame=_local_frame(rect, origin),
        enabled=enabled is not False,
    )


def confirm(
    app: AppRef, point: "tuple[float, float]", element: Any, rec: ElementRec
) -> "str | None":
    """``None`` when the control on top at *point* is *element*, else the refusal.

    *element* is the live element the driver resolved for *rec*, the record about to be
    pressed. The climb runs again, because the window may have changed since the point
    was resolved, and ``CompareElements`` decides whether the two are one control. A
    different control refuses with :data:`ERR_POINT_NOW_ANOTHER`, which names it (role
    and name as the climb cached them) and *rec*; no retry turns that into a press, so a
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
            name = windows_ffi.cached_prop(top, windows_ffi.UIA_NamePropertyId)
            same = ctypes.c_int()
            hr = windows_ffi._answered(
                int(
                    windows_ffi.vcall(auto, "IUIAutomation", "CompareElements")(
                        auto, top, element, ctypes.byref(same)
                    )
                ),
                "comparing the control under the point",
            )
    if hr != windows_ffi.S_OK:
        why = f"comparing it with the control about to be pressed answered {_code(hr)}"
        return ERR_POINT_HIT_FAILED.format(app=label, x=int(x), y=int(y), why=why)
    if not same.value:
        return ERR_POINT_NOW_ANOTHER.format(
            x=int(x),
            y=int(y),
            app=label,
            control=point_click.describe(role, _text(name, DEFAULT_TEXT_LIMIT)),
            index=rec.index,
            record=point_click.describe(rec.role, rec.title),
        )
    return None


def _climb(app: AppRef, point: "tuple[float, float]") -> "tuple[Any, str] | str":
    """The nearest control of a point-click role at *point* and its role, or the refusal.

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
    "STOP_ROLES",
    "confirm",
    "hit",
]
