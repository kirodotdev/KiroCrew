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
    AX_DESCRIPTION,
    AX_ENABLED,
    AX_PRESS_ACTION,
    AX_ROLE,
    AX_SUBROLE,
    AX_VALUE,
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

#: Stands for the role of a password field, whatever it is: of one nothing is read.
_SECURE = "AXSecureTextField"
#: Where the climb ends with a press still possible: at a page, which can list none before the first
#: one in it, or in the middle.
_OPEN_END = CONTENT_ROLES | {"AXWebArea"}
#: The subroles of a group that does not say what it is. Any other one is a region, a dialog, an
#: article or the like: its name is a title, and a press of it does nothing.
_PLAIN = ("", "AXEmptyGroup")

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

    *origin* is the window rect the snapshot's frames are relative to. Where there is none of the
    roles, a part of a page that lists a press counts too, and one with something written in it,
    since a page can list none at first. What the climb did not come to the end of counts as one.
    """
    passed: "list[tuple[object, str, str]]" = []
    with _control_at(app, point, passed) as (element, role):
        # Of a field around it nothing is read: that is what the person wrote.
        content = [one for one in passed if one[1] in CONTENT_ROLES | POINT_CLICK_ROLES]
        if element is None:
            lists = (one[:2] for one in content if AX_PRESS_ACTION in macos_ffi.ax_actions(one[0]))
            element, role = next(lists, (None, ""))
            if element is None and not _OPEN_END.issuperset(one[1] for one in passed[-1:]):
                return None
            if element is None:
                content = [
                    one for one in content if one[1] not in ELIDABLE_ROLES or one[2] in _PLAIN
                ]
        # All that is written in it there, and with none known in each part that can be it. Of one
        # with nothing, what is written nearest around it.
        texts: "list[str]" = []
        inside = True
        for one, kind, _subrole in content:
            if inside or not texts:
                texts += _texts(one, kind)
            inside = inside and one is not element
        if element is None:
            if not texts:
                return None
            element, role, _subrole = content[0]
        title = snapshot_macos._title(element, role, secure=False)
        return PointHit(
            role=role,
            title=title,
            frame=snapshot_macos._local_frame(element, origin),
            enabled=macos_ffi.ax_bool(element, AX_ENABLED),
            texts=tuple(texts),
            itself=macos_ffi.element_number(element),
            text="" if title.strip() else snapshot_macos._first_text(element, role, title)[0],
        )


def nothing_at(app: AppRef, point: "tuple[float, float]") -> bool:
    """Whether *app* says that neither a control nor a password field is at the screen *point*.

    A part of a page that lists a press is no control. ``False`` also when the app does not say: no
    element of this window, no answer in time, a climb that did not come to its end, since a
    control can be further up.
    """
    passed: "list[tuple[object, str, str]]" = []
    with _control_at(app, point, passed) as (element, _role):
        end = passed[-1][1] if passed else ""
        if element is not None or end in ("", _SECURE) or end in CONTENT_ROLES:
            return False
        return not macos_ffi.ax_read_timed_out()


def _texts(element: object, role: str) -> "list[str]":
    """*element*'s title, value and description. A walk keeps one of the last two alone, and a
    button that shows a sign can say what it does in the other."""
    title = snapshot_macos._title(element, role, secure=False)
    more = (macos_ffi.ax_str(element, name) for name in (AX_VALUE, AX_DESCRIPTION))
    return [text for text in (title, *more) if text]


def confirm(
    app: AppRef,
    point: "tuple[float, float]",
    element: object,
    rec: ElementRec,
    itself: "int | tuple[int, ...] | None" = None,
) -> "str | None":
    """``None`` when the control at *point* is *element* now, else the refusal.

    *element* is the live element looked up for *rec*, about to be pressed. It also has to be
    *itself*, the :class:`PointHit`'s own: one just like it can have taken its place and number.
    """
    with _control_at(app, point) as (top, role):
        if macos_ffi.same_element(top, element):
            if itself is None or macos_ffi.element_number(element) == itself:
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
def _control_at(
    app: AppRef,
    point: "tuple[float, float]",
    passed: "list[tuple[object, str, str]] | None" = None,
) -> "Iterator[tuple[object | None, str]]":
    """The live control at *point* and its role, or ``(None, "")``, and in *passed* each element
    on the way to it with its role and subrole, or a password field alone. Released on exit."""
    held: list[object] = []
    found: "tuple[object | None, str]" = (None, "")
    with macos_ffi.ax_read_scope(), macos_ffi.ax_application(app.pid) as app_elem:
        try:
            element = macos_ffi.ax_app_element_at(app_elem, *point, app.window_id)
            while element is not None:
                held.append(element)
                role = macos_ffi.ax_str(element, AX_ROLE)
                subrole = macos_ffi.ax_str(element, AX_SUBROLE)
                secure = snapshot_macos._is_secure(role, subrole)
                if passed is not None:
                    here = (element, _SECURE if secure else role, subrole)
                    passed[:] = [here] if secure else [*passed, here]
                if secure:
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


__all__ = [
    "CONTENT_ROLES",
    "MAX_LEVELS",
    "NO_CONTROL",
    "POINT_CLICK_ROLES",
    "confirm",
    "hit",
    "nothing_at",
]
