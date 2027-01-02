"""Resolve a coordinate ``auto`` click to the indexed control drawn under the point.

A backend with no per-process mouse route cannot serve ``auto`` with x/y by a mouse
event: on Windows ``SendInput`` moves the operator's real cursor, and ``auto`` never
resolves onto a pointer-moving method. Such a backend names the roles a point may
press by element in ``ComputerUseBackend.point_click_roles``, and :func:`resolve`
turns the point into that element. The dispatcher then runs the verified element
path it runs for an ``element_index``: the drift check against a fresh walk, then the
backend's press. A backend whose role set is empty (Linux, the fake) is never
asked, so its ``auto`` handling is unchanged.

On macOS an event can be posted to the app, but many apps never act on one, and a press
of the control does arrive. So its driver names roles too, and sets
``ComputerUseBackend.posts_points``: a point with no control to press then goes its own
way instead of a refusal. Where the app itself says that nothing is there to press, that way is
``sky_click`` when the backend has it (``ComputerUseBackend.under_sky_click``) and no window of
Kiro Crew is over the point, and else the posted event.

Platform-free. Four facts decide the answer, and each miss refuses by name with
nothing sent, unless the backend posts points:

* **The tree is the session's CACHED, unexpired snapshot** (``service.cached``), so
  the point is matched against what the model was shown. A fresh walk here would let
  it press a control it never saw; no state, or an expired one, refuses with the
  ordinary "call computer_get_state" text.
* **The window has not moved or resized.** Element frames are window-local, so the
  point is offset by the window's origin, and a live origin that differs from the one
  the walk read puts the point over a different control. Unknown bounds refuse too.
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
  look-alike in the same place cannot be told apart from the record. The live frame is
  what the drift check lacks, so a control that moved since the snapshot refuses
  instead of matching. A disabled hit refuses with the disabled text, and a secure
  record is never pressed from a point.

Nothing here yields a pointer-moving method. A request resolved to a control is always
``accessibility``, with ``point`` cleared and the point kept in
``ClickRequest.resolved_from`` for the backend's own checks at the press.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Callable

from kiro_crew.computer_use import disabled_target, floors, render
from kiro_crew.computer_use.types import (
    CLICK_METHOD_ACCESSIBILITY,
    CLICK_METHOD_AUTO,
    CLICK_METHOD_SKY_CLICK,
    DEFAULT_TEXT_LIMIT,
    MOUSE_BUTTON_LEFT,
    AppRef,
    ClickRequest,
    ComputerUseError,
    DriverResult,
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
ERR_POINT_WINDOW_MOVED = (
    "the window of '{app}' moved or resized since the last computer_get_state, so "
    "({x}, {y}) may no longer be over the control it was. Call computer_get_state "
    "again, then click by element_index or at the new point"
)
ERR_POINT_BOUNDS_UNKNOWN = (
    "the position of the window of '{app}' could not be read, so ({x}, {y}) cannot be "
    "matched to a control from computer_get_state. Address the control by "
    "element_index"
)
#: The control on top is not a record of the last walk where it is now: it appeared,
#: moved or changed since. The check at the press has its own text
#: (:data:`ERR_POINT_NOW_ANOTHER`).
ERR_POINT_NOT_INDEXED = (
    "the control under ({x}, {y}) in '{app}' is not where the last computer_get_state "
    "showed it (it appeared, moved or changed since), so nothing was sent. Call "
    "computer_get_state again, then address it by element_index, or name click_method "
    "'global' to move the real cursor"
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

#: How long an app gets before it is asked a second time. Measured on a Mac with a copy of Chrome
#: 159.0.8154.113 whose accessibility tree was forced on, with another button at the point since the
#: click before: the card of this lookup asked once named it in 0 of 9 tries, and the click found it
#: right after each time. Asked twice, the card named the right one in 9 of 9.
LOOK_AGAIN_SECS = 0.05

#: Something came to the point, or went, while a click that found nothing to press there waited.
ERR_POINT_CHANGED = (
    "what is at ({x}, {y}) in '{app}' changed while the click waited, so it was not pressed. Call "
    "computer_get_state again, then click by element_index or at the new point."
)

#: What a result says of the control a point was resolved to.
POINT_RESULT = "{text}, the control under ({x}, {y})"


class NoControlThere(ComputerUseError):
    """The point names no one control that may be pressed. Nothing was sent."""


class WindowNotThere(NoControlThere):
    """The window is not where the snapshot has it, or its place is not known."""


class DisabledThere(ComputerUseError):
    """The control at the point is disabled now. Nothing was sent."""


class AnotherControlThere(NoControlThere):
    """One that may be pressed is there, but the snapshot has it otherwise, or not at all."""


@dataclass(frozen=True)
class PointHit:
    """The control a backend's live hit test found at a point, in the snapshot's terms.

    ``role`` and ``title`` are spelled and clipped as the walk spells and clips them,
    and ``frame`` is window-local against the snapshot's origin, so each compares with
    an ``ElementRec`` field as it is. ``frame`` is ``None`` when the control reported
    no usable rectangle. ``enabled`` is the control's state now. ``texts`` is all that is
    written at the point in it, its value and its description too, and is never shown.
    ``itself`` is equal for two hits on one control and for no other, also one that is just like
    it and took its place; ``None`` when the app does not say. No snapshot has it. ``text`` is
    what a control without a title shows in its place, where the backend reads it. ``writes`` is
    whether a drag from the point stays in a field of it: in one that has the focus, as the name of
    a file has while it is being changed, or in a list to choose from. ``None`` when the backend
    does not tell.
    """

    role: str
    title: str
    frame: "tuple[float, float, float, float] | None"
    enabled: bool
    texts: "tuple[str, ...]" = ()
    itself: "int | tuple[int, ...] | None" = None
    text: str = ""
    writes: "bool | None" = None


def describe(role: str, title: str) -> str:
    """How a refusal or a result names a control: its role, then its title when it has one.

    *title* is a snapshot's. A title read from the app alone is not shown: it could be a
    credential that only the row before it names, which the window's own read withholds.
    """
    return f"{role} '{render._clip(title, DEFAULT_TEXT_LIMIT)}'" if title else role


def named(result: DriverResult, rec: ElementRec, x: float, y: float) -> DriverResult:
    """*result* naming the control *rec* and the point it was resolved from, when it landed.

    The control's role and title follow its index (``pressed element 48 (ListItem
    'System') via SelectionItem.Select``), because the model gave only a coordinate. A
    refusal is left as it is: it already names the element and why nothing landed.
    """
    if not result.ok:
        return result
    subject = f"element {rec.index}"
    text = result.text.replace(subject, f"{subject} ({describe(rec.role, rec.title)})", 1)
    return replace(result, text=POINT_RESULT.format(text=text, x=int(x), y=int(y)))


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
    svc: "ComputerUseService",
    app: AppRef,
    req: ClickRequest,
    *,
    session_key: str,
    snap: "Snapshot | None" = None,
    again: bool = False,
    ours: "Callable[[AppRef], bool] | None" = None,
) -> "tuple[ElementRec | None, ClickRequest] | None":
    """The control a coordinate ``auto`` click presses, and the request that presses it.

    It is looked for in *snap*, by default in the session's snapshot at this moment, and with
    *again* a second time when the first finds no one control there.
    ``None`` when *req* is not such a click on this backend, so the caller keeps
    its own path: only the caller's own ``auto`` (``requested_method``) qualifies, so a
    named method keeps its route, and only a left single or double click, so any other
    button or count keeps the backend's ``auto`` handling. ``None`` too, on a backend that
    posts points, for a double click and for a miss, but where another control than the
    snapshot's is there: no control then, and a request that says so. With nothing there to
    press the request is a ``sky_click``, when the backend has one and no window over the point
    is one of *ours*; without *ours*, as for a card that only names the control, never. Raises
    :class:`StaleIndex` for no or expired state and :class:`ComputerUseError` for every other
    miss, and for a disabled control; both read as refusals.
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
    posts = svc.backend.posts_points
    if posts and req.count != 1:
        return None  # A press is one click, and the event can carry two.
    snap = snap or svc.cached(app, session_key=session_key)
    try:
        try:
            rec, hit = _control_at(svc, app, point, snap)
        except NoControlThere:
            if not again:
                raise
            time.sleep(LOOK_AGAIN_SECS)
            rec, hit = _control_at(svc, app, point, snap)
    except NoControlThere as miss:
        if not posts:
            raise
        if isinstance(miss, AnotherControlThere):
            return None, replace(req, another_there=True)
        if ours is None or isinstance(miss, WindowNotThere) or _secure_at(snap, point):
            return None
        over = svc.backend.under_sky_click(app, point)
        if over is None or any(ours(ref) for ref in over):
            return None
        return None, replace(req, method=CLICK_METHOD_SKY_CLICK)
    return rec, replace(
        req,
        method=CLICK_METHOD_ACCESSIBILITY,
        point=None,
        resolved_from=point,
        resolved_to=hit.itself,
        resolved_text=hit.text,
    )


def held_to(
    decide: "Callable[[], tuple[ElementRec | None, ClickRequest] | None]",
    picked: "tuple[ElementRec | None, ClickRequest]",
    app: AppRef,
    held: "Callable[[], str | None]",
) -> "Callable[[], str | None]":
    """Whether *decide* still says *picked*, and then *held*: why a second step may not be sent.

    A driver asks it right before it sends (``served_call.check``). It waited for another call by
    then, so a control can be at the point now, or a window of ours over it. *held* comes last,
    since the person can press Stop while the app is asked.
    """

    def refusal() -> "str | None":
        if decide() == picked:
            return held()
        x, y = picked[1].point or (0, 0)
        label = app.bundle_id or app.name
        return ERR_POINT_CHANGED.format(app=label, x=int(x), y=int(y))

    return refusal


def _secure_at(snap: Snapshot, point: "tuple[float, float]") -> bool:
    """Whether *snap* has a password field at *point*, also one it had no room to show. One whose
    place is not known counts as there: the reading saw it and kept no record of it, as one that
    was cut can, it has no frame, or the window has no place."""
    fields = [rec for rec in snap.walked or snap.elements if rec.secure]
    cut = snap.truncated or snap.depth_truncated
    if snap.window_bounds is None or (snap.has_secure and (cut or not fields)):
        return True
    at = (point[0] - snap.window_bounds[0], point[1] - snap.window_bounds[1])
    return any(rec.frame is None or holds(rec.frame, at) for rec in fields)


def _control_at(
    svc: "ComputerUseService", app: AppRef, point: "tuple[float, float]", snap: Snapshot
) -> "tuple[ElementRec, PointHit]":
    """The one record of *snap* that is the control at *point* now, and the app's answer."""
    x, y = point
    label = app.bundle_id or app.name
    live = svc.window_bounds(app)
    if live is None or snap.window_bounds is None:
        raise WindowNotThere(ERR_POINT_BOUNDS_UNKNOWN.format(app=label, x=int(x), y=int(y)))
    if not floors.same_frame(snap.window_bounds, live):
        raise WindowNotThere(ERR_POINT_WINDOW_MOVED.format(app=label, x=int(x), y=int(y)))
    hit = svc.point_target(app, point, origin=snap.window_bounds)
    if isinstance(hit, str):
        raise NoControlThere(hit)
    at = (x - snap.window_bounds[0], y - snap.window_bounds[1])
    if hit.role not in svc.point_click_roles() or not holds(hit.frame, at):
        raise NoControlThere(ERR_NO_CONTROL_AT_POINT.format(app=label, x=int(x), y=int(y)))
    found = matches(snap.elements, hit)
    if not hit.enabled:
        # Refused also where the snapshot does not have it: no way presses it now.
        target = f"the {hit.role} at ({int(x)}, {int(y)})"
        if len(found) == 1:
            target = f"element {found[0].index}"
        raise DisabledThere(
            disabled_target.ERR_TARGET_DISABLED.format(action="a click", target=target, app=label)
        )
    if not found:
        # The walk had one of its role at the point, so a cut elsewhere does not explain the miss.
        seen = any(rec.role == hit.role and holds(rec.frame, at) for rec in snap.elements)
        if (snap.truncated or snap.depth_truncated) and not seen:
            raise NoControlThere(
                ERR_POINT_TRUNCATED.format(app=label, x=int(x), y=int(y), control=hit.role)
            )
        raise AnotherControlThere(ERR_POINT_NOT_INDEXED.format(app=label, x=int(x), y=int(y)))
    if len(found) > 1:
        control = describe(hit.role, found[0].title)
        indices = ", ".join(str(rec.index) for rec in found)
        raise NoControlThere(
            ERR_POINT_AMBIGUOUS.format(
                app=label, x=int(x), y=int(y), control=control, indices=indices
            )
        )
    rec = found[0]
    if rec.secure:
        raise NoControlThere(ERR_NO_CONTROL_AT_POINT.format(app=label, x=int(x), y=int(y)))
    return rec, hit


__all__ = [
    "AnotherControlThere",
    "DisabledThere",
    "ERR_NO_CONTROL_AT_POINT",
    "ERR_POINT_AMBIGUOUS",
    "ERR_POINT_BOUNDS_UNKNOWN",
    "ERR_POINT_CHANGED",
    "ERR_POINT_NOT_INDEXED",
    "ERR_POINT_NOW_ANOTHER",
    "ERR_POINT_TRUNCATED",
    "ERR_POINT_WINDOW_MOVED",
    "NoControlThere",
    "POINT_CLICK_COUNTS",
    "POINT_RESULT",
    "PointHit",
    "WindowNotThere",
    "describe",
    "held_to",
    "holds",
    "matches",
    "named",
    "resolve",
]
