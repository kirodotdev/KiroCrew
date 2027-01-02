"""Always-on computer-use floors, platform-free, applied to EVERY backend.

A rule kept inside one driver's files would bind only that driver, and a new
backend (a remote executor, a test double) could skip it by not re-implementing it. The floors below are enforced here, by :mod:`.service`, on
whatever a backend returns or before a backend is called, so swapping the driver
cannot weaken them.

One rule here is applied by the drivers instead: :func:`representative_window`,
which every driver that keeps one window per process calls (the macOS driver and
the Linux driver). Only the driver knows whether its input goes to a process or to
one window. The Windows driver lists every window, because its input goes to one
window, and keeps a denied title per window handle itself.
The rules:

* **Screenshot suppression** (:func:`screenshot_permitted`,
  :func:`harden_snapshot`): no pixels leave a backend for a window that holds a
  secure element, whose walk was truncated or depth-truncated (``has_secure``
  then means "none seen", not "none present", unless only ``walk_stop.UNSEEN``
  cut it), or whose window id is unknown.
  Whole-window, because a sub-rectangle of an encoded JPEG cannot be reliably
  blanked.
* **Secure values never travel**: a secure element's value is dropped, and the
  snapshot's ``has_secure`` is recomputed from the elements rather than trusted
  from the backend.
* **Live-view mirror** (:func:`emit_live_frame`): only the frame that survived
  the floor and was spooled is offered to the dashboard, once, from one place.
* **Live-stream frames** (:func:`live_hold_reason`, :func:`capture_between_walks`):
  a frame of the owner's live stream is captured between two walks of its window,
  passes the same screenshot floor on both, and is a JPEG.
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
  URLs are refused before any backend or catalog is consulted. Shell syntax is not
  refused: a driver only compares the query with its catalog's names, and an
  installed app's name can hold a character such as ``&``.

The JPEG spool rules (``mkstemp`` 0o600 inside a 0o700 directory, ring trim)
are in ``service._persist_image``, which every backend that returns bytes goes
through.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import replace

from kiro_crew.computer_use import enable_state, live_source, policy, walk_stop
from kiro_crew.computer_use.types import (
    OMITTED_BLANK_FRAME,
    OMITTED_MINIMIZED,
    OMITTED_NO_GRANT,
    OMITTED_WINDOW_CHANGED,
    PAGE_OFF_SCREEN,
    PAGE_PLACE_UNKNOWN,
    AppRef,
    Snapshot,
    SnapshotRequest,
)

logger = logging.getLogger(__name__)

#: Why a screenshot was withheld (diagnostics and tests; never shown raw).
WITHHELD_SECURE = "secure"
WITHHELD_INCOMPLETE = "incomplete"
WITHHELD_NO_WINDOW = "no_window"
WITHHELD_PAGE_OFF_SCREEN = PAGE_OFF_SCREEN
WITHHELD_PAGE_PLACE_UNKNOWN = PAGE_PLACE_UNKNOWN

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


def screenshot_withheld_reason(snap: Snapshot) -> "str | None":
    """Why *snap*'s window must not be captured, or ``None`` when it may be."""
    if snap.has_secure or any(e.secure for e in snap.elements):
        return WITHHELD_SECURE
    if (snap.truncated or snap.depth_truncated) and snap.walk_stop != walk_stop.UNSEEN:
        return WITHHELD_INCOMPLETE
    if snap.app.window_id <= 0:
        return WITHHELD_NO_WINDOW
    return snap.page_unseen or None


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


#: The live stream's reason for each withheld screenshot and each omitted-image code it
#: names; any other code, and a missing image, read as ``window_unavailable``.
_LIVE_WITHHELD_REASONS = {
    WITHHELD_SECURE: live_source.REASON_SECURE_FIELD,
    WITHHELD_INCOMPLETE: live_source.REASON_WALK_INCOMPLETE,
    WITHHELD_NO_WINDOW: live_source.REASON_WINDOW_UNAVAILABLE,
    WITHHELD_PAGE_OFF_SCREEN: live_source.REASON_WINDOW_UNAVAILABLE,
    WITHHELD_PAGE_PLACE_UNKNOWN: live_source.REASON_WINDOW_UNAVAILABLE,
}
_LIVE_OMITTED_REASONS = {
    OMITTED_MINIMIZED: live_source.REASON_MINIMIZED,
    OMITTED_BLANK_FRAME: live_source.REASON_BLANK,
    OMITTED_NO_GRANT: live_source.REASON_NO_SCREEN_RECORDING,
}
#: The JPEG start-of-image marker every frame on the live path begins with.
_JPEG_SOI = b"\xff\xd8\xff"


def live_hold_reason(snap: Snapshot) -> str:
    """Why the live stream must hold *snap*'s frame, or ``""`` when it may leave.

    Read on a hardened snapshot. The screenshot floor comes first, through
    :func:`screenshot_withheld_reason`, so the stream and the model refuse on one
    definition. A frame that is not a JPEG is refused, never relabelled.
    """
    withheld = screenshot_withheld_reason(snap)
    if withheld == WITHHELD_INCOMPLETE and snap.image_omitted == OMITTED_MINIMIZED:
        return live_source.REASON_MINIMIZED  # it has no pixels, whatever its tree holds
    if withheld is not None:
        return _LIVE_WITHHELD_REASONS.get(withheld, live_source.REASON_WINDOW_UNAVAILABLE)
    if not snap.image_jpeg:
        return _LIVE_OMITTED_REASONS.get(snap.image_omitted, live_source.REASON_WINDOW_UNAVAILABLE)
    if not snap.image_jpeg.startswith(_JPEG_SOI):
        return live_source.REASON_WINDOW_UNAVAILABLE
    return ""


#: How long a live walk may serve as the walk before the next frame's capture: the
#: longest gap the duty cap leaves after a tick that has not stalled. A younger walk that
#: permits a screenshot serves even after a pause, and the walk after that capture still
#: decides whether its frame leaves; an older one never serves, so a stream whose turn
#: comes later, behind the other streams, walks its window again.
LIVE_WALK_REUSE_SECS = live_source.LIVE_SLOW_CALL_SECS / live_source.LIVE_TARGET_DUTY

#: A kept walk: the window and budget it read, when it was read, and the walk.
_KeptWalk = tuple[tuple[int, int, SnapshotRequest], float, Snapshot]


class LiveWalks:
    """The last walk of each live stream's window, kept so its next frame is captured after it.

    The walk after one frame's capture serves as the walk before the next frame's, so a
    stream that keeps running walks once per frame. One walk is kept per window, with the
    budget it read and when it was read, for at most ``live_source.MAX_LIVE_STREAMS``
    windows (the oldest kept is dropped first), and each serves one capture at most.
    Thread-safe; each backend holds its own.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        #: (pid, window id) -> the walk kept for that window, the oldest first.
        self._kept: dict[tuple[int, int], _KeptWalk] = {}

    def take(self, app: AppRef, req: SnapshotRequest) -> "Snapshot | None":
        """The walk kept for *app*'s window, once, when it read that window at *req*'s
        budget less than :data:`LIVE_WALK_REUSE_SECS` ago and permits a screenshot;
        otherwise ``None``."""
        with self._lock:
            kept = self._kept.pop((app.pid, app.window_id), None)
        if kept is None:
            return None
        key, read_at, snap = kept
        if key != _walk_key(app, req) or not 0 <= self._clock() - read_at <= LIVE_WALK_REUSE_SECS:
            return None
        if snap.app.window_id != app.window_id or not screenshot_permitted(snap):
            return None
        return snap

    def keep(self, app: AppRef, req: SnapshotRequest, snap: Snapshot) -> None:
        """Keep *snap*, a walk of *app*'s window at *req*'s budget read just now."""
        with self._lock:
            window = (app.pid, app.window_id)
            self._kept.pop(window, None)
            self._kept[window] = (_walk_key(app, req), self._clock(), snap)
            while len(self._kept) > live_source.MAX_LIVE_STREAMS:
                del self._kept[next(iter(self._kept))]


def _walk_key(app: AppRef, req: SnapshotRequest) -> "tuple[int, int, SnapshotRequest]":
    """The window and the walk budget a walk read, without the picture rung."""
    return (app.pid, app.window_id, replace(req, image_max_px=0, image_quality=0))


def capture_between_walks(
    app: AppRef,
    req: SnapshotRequest,
    walks: LiveWalks,
    walk: Callable[[], Snapshot],
    capture: Callable[[Snapshot], Snapshot],
) -> Snapshot:
    """One live frame of *app*'s window, captured between two walks of it.

    The walk before is the one *walks* kept from the previous frame when
    :meth:`LiveWalks.take` gives it, otherwise a fresh *walk*. *capture* applies the
    screenshot floor to it first, so a window that walk withholds is never captured.
    When the capture attached a JPEG, a fresh walk follows it, is kept for the next
    frame, and decides: a secure element, a walk the budget cut short, a window that has
    no pixels by then, or another window in it holds the frame (that walk comes back
    without an image, so :func:`live_hold_reason` names it); otherwise the JPEG leaves on
    that walk. A password field that appeared before the capture therefore holds the frame
    whenever the walk after it still shows the field. Raises what a walk raises; the
    backend's guard holds the frame.
    """
    before = walks.take(app, req)
    if before is None:
        before = walk()
    captured = capture(before)
    if not captured.image_jpeg:
        return captured
    after = walk()
    walks.keep(app, req, after)
    if after.image_omitted or not screenshot_permitted(after):
        return after
    if after.app.window_id != captured.app.window_id:
        return replace(after, image_omitted=OMITTED_WINDOW_CHANGED)
    return replace(
        after,
        image_jpeg=captured.image_jpeg,
        image_width=captured.image_width,
        image_height=captured.image_height,
    )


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


def same_frame(recorded: "tuple[float, ...]", live: "tuple[float, ...]") -> bool:
    """Whether two readings of a window's rect agree within :data:`WINDOW_MOVE_TOLERANCE`."""
    return all(abs(a - b) <= WINDOW_MOVE_TOLERANCE for a, b in zip(recorded, live))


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
    if not same_frame(recorded, live):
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


def check_launch_query(query: str) -> "str | None":
    """Refuse a launch query that is not a plain application name.

    A query that is empty, starts with ``-`` or ``.``, or holds a path separator, a
    colon or a control character is refused.
    """
    text = query.strip()
    if not text or text.startswith(("-", ".")) or any(ch in _LAUNCH_NOT_A_NAME for ch in text):
        return ERR_LAUNCH_NOT_A_NAME.format(query=query[:64])
    return None


__all__ = [
    "ERR_LAUNCH_NOT_A_NAME",
    "ERR_POINT_OUTSIDE_WINDOW",
    "ERR_POINT_UNCONFINED",
    "WITHHELD_INCOMPLETE",
    "WITHHELD_NO_WINDOW",
    "WITHHELD_PAGE_OFF_SCREEN",
    "WITHHELD_PAGE_PLACE_UNKNOWN",
    "WITHHELD_SECURE",
    "LIVE_WALK_REUSE_SECS",
    "LiveWalks",
    "capture_between_walks",
    "check_launch_query",
    "check_point_in_window",
    "check_window_unmoved",
    "emit_live_frame",
    "harden_snapshot",
    "live_hold_reason",
    "point_in_bounds",
    "representative_window",
    "screenshot_permitted",
    "screenshot_withheld_reason",
]
