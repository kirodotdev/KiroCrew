"""Always-on computer-use floors, platform-free, applied to EVERY backend.

A rule kept inside one driver's files would bind only that driver, and a new
backend (the upstream driver, a remote executor, a test double) could skip it by
not re-implementing it. The floors below are enforced here, by :mod:`.service`, on
whatever a backend returns or before a backend is called, so swapping the driver
cannot weaken them.

One rule here is applied by the drivers instead: :func:`representative_window`,
which every driver that keeps one window per process calls (the macOS driver, the
native Linux driver and the upstream driver). Only the driver knows whether its
input goes to a process or to one window. The Windows driver lists every window,
because its input goes to one window, and keeps a denied title per window handle
itself. The upstream driver's backend runs :func:`check_launch_query` a second
time, with ``shell_syntax=True``.
The rules:

* **Screenshot suppression** (:func:`screenshot_permitted`,
  :func:`harden_snapshot`): no pixels leave a backend for a window that holds a
  secure element, whose walk was truncated or depth-truncated (``has_secure``
  then means "none seen", not "none present"), or whose window id is unknown.
  Whole-window, because a sub-rectangle of an encoded JPEG cannot be reliably
  blanked.
* **Secure values never travel**: a secure element's value is dropped, and the
  snapshot's ``has_secure`` is recomputed from the elements rather than trusted
  from the backend.
* **Live-view mirror** (:func:`emit_live_frame`): only the frame that survived
  the floor and was spooled is offered to the dashboard, once, from one place.
* **Pointer confinement** (:func:`check_point_in_window`): a coordinate gesture
  must land inside the target window, so a click cleared for app A cannot land in
  app B. A backend with an occlusion-aware native hit test, or one that refuses
  every point itself, says so with ``confines_points_natively``; every other backend
  is held to the window bounds, and a backend that cannot report bounds is refused
  (fail closed).
* **The window a point was aimed from** (:func:`check_window_unmoved`, in
  ``service.check_point_frame``): on a backend that sets
  ``binds_points_to_snapshot``, a coordinate gesture is aimed from this session's
  unexpired snapshot of the window, and is refused once the window's live rect differs
  from the rect that snapshot recorded by more than :data:`WINDOW_MOVE_TOLERANCE` on
  any side. A screen point read from a screenshot names a control only while the
  window stays where it was, so a window that moved, resized or was never read refuses
  with nothing sent.
* **Self-window preference** (:func:`representative_window`, in the drivers): when
  one process owns several windows, the one whose title trips the built-in
  denylist (Kiro Crew's own dashboard in a browser tab) represents the process, so
  the deny cannot be dodged by asking about a sibling window.
* **Launch by name only** (:func:`check_launch_query`, in
  ``service.launch_app``): a launch query is an application NAME; paths, flags and
  URLs are refused before any backend or catalog is consulted. Shell syntax is
  refused only on the downloaded driver's backend (``shell_syntax=True``): a native
  driver just compares the query with its catalog's names, and an installed app's
  name can hold a character such as ``&``.

The JPEG spool rules (``mkstemp`` 0o600 inside a 0o700 directory, ring trim)
are in ``service._persist_image``, which every backend that returns bytes goes
through.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Sequence
from dataclasses import replace

from kiro_crew.computer_use import enable_state, policy
from kiro_crew.computer_use.types import AppRef, Snapshot

logger = logging.getLogger(__name__)

#: Why a screenshot was withheld (diagnostics and tests; never shown raw).
WITHHELD_SECURE = "secure"
WITHHELD_INCOMPLETE = "incomplete"
WITHHELD_NO_WINDOW = "no_window"

ERR_POINT_OUTSIDE_WINDOW = (
    "the point ({x}, {y}) is outside {app}'s window, so the click could land in another "
    "application; call computer_get_state and aim inside the window"
)
ERR_POINT_UNCONFINED = (
    "{app}'s window position is unknown, so a coordinate gesture cannot be confined to it; "
    "call computer_get_state again, or address an element by element_index"
)
ERR_WINDOW_MOVED = (
    "{app}'s window has moved or changed size since computer_get_state read it, so the "
    "point ({x}, {y}) may now be over a different control. Nothing was sent; call "
    "computer_get_state again and aim from the new state"
)
ERR_WINDOW_FRAME_UNKNOWN = (
    "{app}'s window position could not be compared with the one computer_get_state read, "
    "so the point ({x}, {y}) cannot be placed in it. Nothing was sent; call "
    "computer_get_state again, or address an element by element_index"
)
#: How far, in screen points, a window's live rect may differ on any side from the rect
#: its snapshot recorded before a coordinate gesture aimed from that snapshot refuses.
#: The two reads can come from two sources (macOS reads the snapshot's rect from
#: accessibility and the live one from the window list), which may round apart; a
#: control is never narrower than this.
WINDOW_MOVE_TOLERANCE = 1.0
ERR_LAUNCH_NOT_A_NAME = (
    "'{query}' is not an application name: give the app's name as the OS shows it "
    "(for example 'Calculator'), never a path, a command line or a URL"
)

#: Characters that make a launch query a path, a URL or more than one line of text.
_LAUNCH_NOT_A_NAME = frozenset("/\\:\n\r\t\0")
#: Characters a shell reads as syntax. An installed app's name may hold one (the
#: macOS bundle "Brother iPrint&Scan"), so only ``shell_syntax=True`` refuses them.
_LAUNCH_SHELL_SYNTAX = frozenset('*?"<>|%$`;&~')


def screenshot_withheld_reason(snap: Snapshot) -> "str | None":
    """Why *snap*'s window must not be captured, or ``None`` when it may be."""
    if snap.has_secure or any(e.secure for e in snap.elements):
        return WITHHELD_SECURE
    if snap.truncated or snap.depth_truncated:
        return WITHHELD_INCOMPLETE
    if snap.app.window_id <= 0:
        return WITHHELD_NO_WINDOW
    return None


def screenshot_permitted(snap: Snapshot) -> bool:
    """True when *snap*'s window may be captured. The one predicate every capture reads."""
    return screenshot_withheld_reason(snap) is None


def harden_snapshot(snap: Snapshot) -> Snapshot:
    """Apply the secure and capture floors to a snapshot a backend returned.

    * ``has_secure`` becomes true when ANY element is secure, whatever the
      backend claimed;
    * a secure element's value is dropped;
    * pixels (bytes, a path the backend spooled, dimensions) are dropped when the
      window may not be captured.
    """
    elements = snap.elements
    if any(e.secure and e.value for e in elements):
        elements = tuple(replace(e, value="") if e.secure and e.value else e for e in elements)
    has_secure = snap.has_secure or any(e.secure for e in elements)
    hardened = replace(snap, elements=elements, has_secure=has_secure)
    if hardened.selected_text and any(e.secure and e.focused for e in elements):
        hardened = replace(hardened, selected_text="")
    if (hardened.image_jpeg or hardened.image_path) and not screenshot_permitted(hardened):
        if hardened.image_path:
            # A frame a backend already spooled for a window it should not have
            # captured: remove it, not just the reference to it.
            try:
                os.unlink(hardened.image_path)
            except OSError:
                logger.debug("could not remove a withheld frame", exc_info=True)
        hardened = replace(hardened, image_jpeg=b"", image_path="", image_width=0, image_height=0)
    return hardened


def emit_live_frame(snap: Snapshot) -> bool:
    """Offer *snap*'s spooled frame to the dashboard live view. Never raises."""
    if not snap.image_jpeg or not snap.image_path or not screenshot_permitted(snap):
        return False
    try:
        from kiro_crew.computer_use import screencast

        return bool(screencast.emit_snapshot_frame(snap))
    except Exception:
        logger.debug("computer-use live-view relay failed", exc_info=True)
        return False


def point_in_bounds(
    bounds: "tuple[float, float, float, float] | None", point: "tuple[float, float]"
) -> bool:
    """Whether the screen *point* lies inside *bounds* ``(x, y, w, h)``."""
    if bounds is None:
        return False
    x, y, w, h = bounds
    if w <= 0 or h <= 0:
        return False
    px, py = point
    return x <= px < x + w and y <= py < y + h


def check_point_in_window(
    app: AppRef,
    bounds: "tuple[float, float, float, float] | None",
    points: "Sequence[tuple[float, float]]",
) -> "str | None":
    """Refuse a gesture whose points are not all inside *app*'s window."""
    if bounds is None:
        return ERR_POINT_UNCONFINED.format(app=app.name)
    for point in points:
        if not point_in_bounds(bounds, point):
            return ERR_POINT_OUTSIDE_WINDOW.format(x=int(point[0]), y=int(point[1]), app=app.name)
    return None


def check_window_unmoved(
    app: AppRef,
    recorded: "tuple[float, float, float, float] | None",
    live: "tuple[float, float, float, float] | None",
    point: "tuple[float, float]",
) -> "str | None":
    """Refuse a gesture at *point* once *app*'s window left the rect it was read at.

    *recorded* is the rect the session's snapshot recorded and *live* the backend's
    read now. Either one unknown refuses (fail closed); so does any side that moved
    by more than :data:`WINDOW_MOVE_TOLERANCE`.
    """
    x, y = int(point[0]), int(point[1])
    if recorded is None or live is None:
        return ERR_WINDOW_FRAME_UNKNOWN.format(app=app.name, x=x, y=y)
    if any(abs(a - b) > WINDOW_MOVE_TOLERANCE for a, b in zip(recorded, live)):
        return ERR_WINDOW_MOVED.format(app=app.name, x=x, y=y)
    return None


def representative_window(
    windows: Sequence[AppRef], *, bot_name: "str | None" = None
) -> "AppRef | None":
    """The window that stands for its process: a denied title wins, else the first.

    *bot_name* is the dashboard's configured name. A caller choosing for many
    processes in one pass reads it once and passes it, so the config is not read
    again for each process; ``None`` reads it here.
    """
    if not windows:
        return None
    if bot_name is None:
        bot_name = enable_state.dashboard_bot_name()
    for window in windows:
        if policy.title_is_denied(window.window_title, bot_name):
            return window
    return windows[0]


def check_launch_query(query: str, *, shell_syntax: bool = False) -> "str | None":
    """Refuse a launch query that is not a plain application name.

    A query that is empty, starts with ``-`` or ``.``, or holds a path separator, a
    colon or a control character is refused. With *shell_syntax*, so is one that holds
    a character a shell reads as syntax.
    """
    text = query.strip()
    forbidden = _LAUNCH_NOT_A_NAME | _LAUNCH_SHELL_SYNTAX if shell_syntax else _LAUNCH_NOT_A_NAME
    if not text or text.startswith(("-", ".")) or any(ch in forbidden for ch in text):
        return ERR_LAUNCH_NOT_A_NAME.format(query=query[:64])
    return None


__all__ = [
    "ERR_LAUNCH_NOT_A_NAME",
    "ERR_POINT_OUTSIDE_WINDOW",
    "ERR_POINT_UNCONFINED",
    "WITHHELD_INCOMPLETE",
    "WITHHELD_NO_WINDOW",
    "WITHHELD_SECURE",
    "check_launch_query",
    "check_point_in_window",
    "check_window_unmoved",
    "emit_live_frame",
    "harden_snapshot",
    "point_in_bounds",
    "representative_window",
    "screenshot_permitted",
    "screenshot_withheld_reason",
]
