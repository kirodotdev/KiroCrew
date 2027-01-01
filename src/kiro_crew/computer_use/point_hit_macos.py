"""The macOS hit test behind a coordinate ``auto`` click: which control is at a point.

:mod:`point_click` matches a point to a record of the cached snapshot. The control comes
from the app's own hit test (``AXUIElementCopyElementAtPosition`` asked of the application
element), because a snapshot's rectangles do not say which of two controls is on top.

The element at the point is often a label or an image inside the control, so
:func:`_control_at` climbs from it, through roles that only hold or show something, to the
nearest control of :data:`POINT_CLICK_ROLES`. Any other role on the way ends the climb: in a
slider, a list row or a text the point itself says what the click means, and a press of a
control around it would do something else.

:func:`hit` answers in the snapshot's terms, read as the walk reads them. :func:`confirm`
asks again right before the press and compares the elements themselves. A page can answer the
first question from what it had drawn before, so the two answers can differ, and then nothing
is pressed.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

from kiro_crew.computer_use import macos_ffi, point_click, snapshot_macos
from kiro_crew.computer_use.point_click import PointHit
from kiro_crew.computer_use.types import (
    AX_ENABLED,
    AX_ROLE,
    AX_SUBROLE,
    ELIDABLE_ROLES,
    AppRef,
    ElementRec,
)

#: The roles where a click anywhere on the control means the same one thing.
POINT_CLICK_ROLES: frozenset[str] = frozenset(
    {
        "AXButton",
        "AXCheckBox",
        "AXDisclosureTriangle",
        "AXLink",
        "AXMenuButton",
        "AXMenuItem",
        "AXPopUpButton",
        "AXRadioButton",
    }
)

#: What a control is made of. The climb passes these and no other role.
CONTENT_ROLES: frozenset[str] = ELIDABLE_ROLES | {"AXHeading", "AXImage", "AXStaticText"}

#: How many elements the climb reads. The label of a web button sits a few groups deep.
MAX_LEVELS = 12

#: What :data:`point_click.ERR_POINT_NOW_ANOTHER` says when no control is there any more.
NO_CONTROL = "none that can be pressed"


def hit(
    app: AppRef,
    point: "tuple[float, float]",
    *,
    origin: "tuple[float, float, float, float]",
) -> "PointHit | None":
    """The control of *app*'s window at the screen *point*, or ``None``.

    *origin* is the window rect the snapshot's frames are relative to.
    """
    with _control_at(app, point) as (element, role):
        if element is None:
            return None
        return PointHit(
            role=role,
            title=snapshot_macos._title(element, role, secure=False),
            frame=snapshot_macos._local_frame(element, origin),
            enabled=macos_ffi.ax_bool(element, AX_ENABLED),
        )


def confirm(
    app: AppRef, point: "tuple[float, float]", element: object, rec: ElementRec
) -> "str | None":
    """``None`` when the control at *point* is *element* now, else the refusal.

    *element* is the live element looked up for *rec*, about to be pressed.
    """
    with _control_at(app, point) as (top, role):
        if macos_ffi.same_element(top, element):
            return None
    return point_click.ERR_POINT_NOW_ANOTHER.format(
        x=int(point[0]),
        y=int(point[1]),
        app=app.bundle_id or app.name,
        control=role or NO_CONTROL,
        index=rec.index,
        record=point_click.describe(rec.role, rec.title),
    )


@contextmanager
def _control_at(app: AppRef, point: "tuple[float, float]") -> "Iterator[tuple[object | None, str]]":
    """The live control at *point* and its role, or ``(None, "")``. Released on exit."""
    held: list[object] = []
    found: "tuple[object | None, str]" = (None, "")
    with macos_ffi.ax_read_scope(), macos_ffi.ax_application(app.pid) as app_elem:
        try:
            element = macos_ffi.ax_app_element_at(app_elem, *point, app.window_id)
            while element is not None:
                held.append(element)
                role = macos_ffi.ax_str(element, AX_ROLE)
                subrole = macos_ffi.ax_str(element, AX_SUBROLE)
                if snapshot_macos._is_secure(role, subrole):
                    break
                if role in POINT_CLICK_ROLES:
                    found = element, role
                    break
                if role not in CONTENT_ROLES or len(held) == MAX_LEVELS:
                    break
                element = macos_ffi.ax_parent(element)
            yield found
        finally:
            macos_ffi.release_all(held)


__all__ = ["CONTENT_ROLES", "MAX_LEVELS", "NO_CONTROL", "POINT_CLICK_ROLES", "confirm", "hit"]
