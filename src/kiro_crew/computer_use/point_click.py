"""Resolve a coordinate ``auto`` click to the indexed control drawn under the point.

A backend with no per-process mouse route cannot serve ``auto`` with x/y by a mouse
event: on Windows ``SendInput`` moves the operator's real cursor, and ``auto`` never
resolves onto a pointer-moving method. Such a backend names the roles a point may
press by element in ``ComputerUseBackend.point_click_roles``, and :func:`resolve`
turns the point into that element. The dispatcher then runs the verified element
path it runs for an ``element_index``: the drift check against a fresh walk, then the
backend's press. A backend whose role set is empty (macOS, Linux, the fake) is never
asked, so its ``auto`` handling is unchanged.

Platform-free. Three facts decide the answer, and each miss refuses by name with
nothing sent:

* **The point is on what the model saw there** (``service.aim``), and the tree is the
  walk that says so, made just now.
* **The control is the one the backend's LIVE hit test finds at the point**
  (``ComputerUseBackend.point_target``), never one chosen from the snapshot's
  rectangles: only the hit test knows which of two overlapping controls is drawn on
  top, and an area rule would press a control hidden under a flyout.
* **The control's live frame holds the point, and the snapshot confirms it by role,
  title and that frame.** A hit test climbs from the element at the point to the
  nearest control of a pressable role, and that control's rect need not hold the point
  (a tab item around the content panel the point is on), so such a hit refuses as no
  control there. Exactly one record has to match: none refuses as not indexed (or as
  cut off, when the walk was truncated), and several refuse as ambiguous, because a
  look-alike in the same place cannot be told apart from the record. A disabled hit refuses with the disabled text, and a secure
  record is never pressed from a point.

Nothing here yields a pointer-moving method: a resolved request is always
``accessibility``, with ``point`` cleared and the point kept in
``ClickRequest.resolved_from`` for the backend's own checks at the press.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from kiro_crew.computer_use import disabled_target, render
from kiro_crew.computer_use.types import (
    CLICK_METHOD_ACCESSIBILITY,
    CLICK_METHOD_AUTO,
    DEFAULT_TEXT_LIMIT,
    MOUSE_BUTTON_LEFT,
    AppRef,
    ClickRequest,
    ComputerUseError,
    ElementRec,
    Snapshot,
)

if TYPE_CHECKING:
    from kiro_crew.computer_use.service import ComputerUseService

#: The click counts a point resolves for: one press is a single or a double click.
#: A triple click selects a line or a paragraph, which no pattern call reproduces.
POINT_CLICK_COUNTS: frozenset[int] = frozenset({1, 2})

ERR_NO_CONTROL_AT_POINT = (
    "no control under ({x}, {y}) in the last computer_get_state of '{app}': "
    "address it by element_index, or name click_method 'global' to move the real cursor"
)
#: The control on top is not a record of the walk: it appeared or moved since. The Windows check at the press has its own text
#: (``point_hit_windows.ERR_POINT_NOW_ANOTHER``).
ERR_POINT_NOT_INDEXED = (
    "the control under ({x}, {y}) in '{app}' appeared or moved just now, so nothing was "
    "sent. Call computer_get_state again, then address it by element_index, or name "
    "click_method 'global' to move the real cursor"
)
#: The walk was cut off, so the control on top may be past the cut. A larger budget
#: may not reach it either, which is why the text ends on ``global``.
ERR_POINT_TRUNCATED = (
    "the control under ({x}, {y}) in '{app}' ({control}) is not in the last "
    "computer_get_state, whose tree was cut off, so nothing was sent. Call "
    "computer_get_state with a larger max_tree_nodes or max_tree_depth, then address "
    "it by element_index; if the tree is still cut off, name click_method 'global' to "
    "move the real cursor"
)
ERR_POINT_AMBIGUOUS = (
    "the control under ({x}, {y}) in '{app}' ({control}) matches elements {indices} of "
    "the last computer_get_state by role, name and frame, so which one is under the "
    "point cannot be told and nothing was sent. Address the one you mean by "
    "element_index, or name click_method 'global' to move the real cursor"
)


@dataclass(frozen=True)
class PointHit:
    """The control a backend's live hit test found at a point, in the snapshot's terms.

    ``role`` and ``title`` are spelled and clipped as the walk spells and clips them,
    and ``frame`` is window-local against the snapshot's origin, so each compares with
    an ``ElementRec`` field as it is. ``frame`` is ``None`` when the control reported
    no usable rectangle. ``enabled`` is the control's state now.
    """

    role: str
    title: str
    frame: "tuple[float, float, float, float] | None"
    enabled: bool


def describe(role: str, title: str) -> str:
    """How a refusal or a result names a control: its role, then its title when it has one.

    *title* is a snapshot's. A title read from the app alone is not shown: it could be a
    credential that only the row before it names, which the window's own read withholds.
    """
    return f"{role} '{render._clip(title, DEFAULT_TEXT_LIMIT)}'" if title else role


def holds(frame: "tuple[float, float, float, float] | None", point: "tuple[float, float]") -> bool:
    """Whether the window-local *frame* holds the window-local *point*.

    The rect is half-open, so a point on the shared edge of two neighbours belongs to
    one of them only. No frame holds nothing.
    """
    if frame is None:
        return False
    fx, fy, fw, fh = frame
    px, py = point
    return fx <= px < fx + fw and fy <= py < fy + fh


def matches(elements: "tuple[ElementRec, ...]", hit: PointHit) -> "tuple[ElementRec, ...]":
    """The records of *elements* that are *hit*, in index order.

    A record matches when its role, title and frame equal the hit's, the title as the app
    gave it. A frameless
    record never matches, and neither does any record when the hit has no frame.
    """
    return tuple(
        rec
        for rec in elements
        if rec.frame is not None
        and render.fingerprint(rec)
        == render.fingerprint(ElementRec(0, hit.role, rec.subrole, hit.title))
        and rec.frame == hit.frame
    )


def resolve(
    svc: "ComputerUseService", app: AppRef, req: ClickRequest, snap: Snapshot
) -> "tuple[ElementRec, ClickRequest] | None":
    """The control a coordinate ``auto`` click presses, and the request that presses it.

    *snap* is the walk that placed *req*'s point (``service.aim``). ``None`` when *req* is
    not such a click on this backend, so the caller keeps its own path: only the caller's own ``auto`` (``requested_method``) qualifies, so a
    named method keeps its route, and only a left single or double click, so any other
    button or count keeps the backend's ``auto`` handling. Raises
    :class:`ComputerUseError` for every miss.
    """
    roles = svc.point_click_roles()
    point = req.point
    if (
        point is None
        or not roles
        or req.requested_method != CLICK_METHOD_AUTO
        or req.button != MOUSE_BUTTON_LEFT
        or req.count not in POINT_CLICK_COUNTS
    ):
        return None
    x, y = point
    label = app.bundle_id or app.name
    origin = snap.window_bounds
    assert origin is not None  # the point was placed in it
    hit = svc.point_target(app, point, origin=origin)
    if isinstance(hit, str):
        raise ComputerUseError(hit)
    if not holds(hit.frame, (x - origin[0], y - origin[1])):
        raise ComputerUseError(ERR_NO_CONTROL_AT_POINT.format(app=label, x=int(x), y=int(y)))
    found = matches(snap.elements, hit)
    if not found:
        if snap.truncated or snap.depth_truncated:
            raise ComputerUseError(
                ERR_POINT_TRUNCATED.format(app=label, x=int(x), y=int(y), control=hit.role)
            )
        raise ComputerUseError(ERR_POINT_NOT_INDEXED.format(app=label, x=int(x), y=int(y)))
    if len(found) > 1:
        control = describe(hit.role, found[0].title)
        indices = ", ".join(str(rec.index) for rec in found)
        raise ComputerUseError(
            ERR_POINT_AMBIGUOUS.format(
                app=label, x=int(x), y=int(y), control=control, indices=indices
            )
        )
    rec = found[0]
    if not hit.enabled:
        raise ComputerUseError(disabled_target.refusal(app, rec, "a click").text)
    if rec.secure:
        raise ComputerUseError(ERR_NO_CONTROL_AT_POINT.format(app=label, x=int(x), y=int(y)))
    return rec, replace(req, method=CLICK_METHOD_ACCESSIBILITY, point=None, resolved_from=point)


__all__ = [
    "ERR_NO_CONTROL_AT_POINT",
    "ERR_POINT_AMBIGUOUS",
    "ERR_POINT_NOT_INDEXED",
    "ERR_POINT_TRUNCATED",
    "POINT_CLICK_COUNTS",
    "PointHit",
    "describe",
    "holds",
    "matches",
    "resolve",
]
