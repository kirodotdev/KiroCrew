"""Real-pointer confinement on macOS: may a ``global`` gesture post at these points?

``click_method: "global"`` warps the operator's real cursor and posts to the HID event
tap, so the window server delivers each event to whatever is under the pixel; there is
no pid in the call. Every other input path is app-scoped (``CGEventPostToPid``), so the
resolved app identity IS the authorization boundary: ``policy.check_app`` ran the
denylist against THAT app. Without this guard, naming an allowed app and passing
coordinates over a denied one (Kiro Crew's own window) would pass the policy check on
app A and click app B.

:func:`point_verdict` is the one owner of the rule. Its ``label`` is the reason the
refusal text gives (``point_refusals_macos.point_not_owned``), so the text cannot drift from
the decision. ``apps_macos`` re-exports the verdict and its functions, and stays the
import path callers use.

The rule reads the window list and the button state once, checks every point the gesture
posts against them, then reads both again (*Read again after accessibility answers*,
below):

1. **No mouse button is held.** While one is, the window server sends pointer events
   to the window that took the press, not to the window under the point.
   ``macos_ffi.mouse_button_down`` says whose press that read is known to cover.
2. **The display under the point is known, and the point is not in a corner of it.**
   Within :data:`CORNER_GUARD_PT` of two of its edges the pointer can trigger a hot
   corner (Quick Note, Mission Control, a screen lock), which no window in the list
   answers for.
3. **The walk.** Front to back, the first window whose rectangle contains the point
   decides, whatever its layer, and it must be a layer-0 window of the target pid. A
   banner, an open menu or a menu-bar extra above the app really would take the click,
   and a window with no readable bounds could be covering the point, so each refuses.
   The walk looks past two windows only, the Dock's backing window and Notification
   Center's resting window (below). The agent cursor's own window is not in the snapshot at all (:func:`on_screen_windows`).
4. **Accessibility agrees.** ``AXUIElementCopyElementAtPosition`` must name the target
   pid, and the element's window must be one of that pid's layer-0 windows in the same
   snapshot. The walk is a stand-in for the window server's hit test and is wrong in
   the loose direction: a window takes clicks a few points outside its own frame (its
   resize margin), and the magnified Dock strip takes clicks inside the rectangle of
   the app beneath it. Accessibility alone is wrong too, because it names who owns the
   content rather than where the click goes: across the menu bar, which belongs to the
   Window Server, it names the front app. Each check refuses what the other misses.

**Read again after accessibility answers.** Each hit test calls into the app under the
point, which can take seconds, so the window list read before them can be stale when
the last one returns. Once every point is granted, the window list and the button state
are read again, and rules 1 to 3 run once more on them: each point must still be
awarded to the same window, at the same bounds. A window that moved, resized or was
covered while accessibility was asked refuses (:data:`_LABEL_MOVED`); a window elsewhere
that changed does not. This read calls nothing in an app, and the driver posts right
after it.

**The Dock's backing window.** The Dock keeps a window on layer 20 whose rectangle is
the whole display, above every app window, in every state measured, and a walk that
stops on it refuses every ``global`` click. A physical click passes through it
everywhere but the Dock strip, so the walk looks past it when it is the first window
containing the point and :func:`_is_dock_backing` identifies it. Neither its window
number nor its owner name is one of the facts that identify it; the owner name appears
only in a label. The strip itself is refused by step 4, where accessibility names the
Dock. Mission Control, App Exposé and Show Desktop each put a second full-display Dock
window on screen, so the identification fails there and the walk refuses on the backing
window; were it looked past, the second window would refuse.

**Notification Center's resting window.** macOS 26 keeps one window of Notification
Center on layer 21, as large as the display, above the Dock's and every app window, with
no notification and no panel shown. A click passes through it too, so the walk looks past
it on the same terms (:func:`_is_notification_backing`). A banner or an open Notification
Center does take the click: accessibility names it, and step 4 refuses. A second window
of that process ends the look-past.

**The app's own windows.** The walk names the window of the target pid that takes the
point, and with a window id (:func:`point_verdict`'s ``window_id``) that must be the
window the call targets: a popup the app opened over it (a browser's address-bar
dropdown, a popover, a second document window) is a layer-0 window of the same pid,
which the pid alone would accept while the click acts on the popup.
:func:`window_above_target` asks the same question for the routes that deliver to the
pid (``app_post``): the app hands a posted click to its own topmost window at the
point, so a window of the pid stacked above the target at that point refuses, while
another application's window there does not, since the event never reaches it.

**The window-sharing indicator.** While something captures a window of the app, macOS
lists a small window of that app at layer 0 that holds the indicator's control, drawn by
an AppKit service. A point the walk would award it refuses, and
``apps_macos.list_apps`` never lets it stand for the app while the app has another
window. :func:`sharing_indicator_ids` identifies it.

**The agent cursor's window.** With Cursor Motion on, the overlay child draws the cursor
in a click-through window at layer 0, directly above the target and at the very point a
click aims at, so a walk that met it would refuse every ``global`` click it decorates.
:func:`on_screen_windows` leaves exactly that window out of the snapshot: the window
number the live child reported, and only while that child's pid owns it.

Any exception, missing fact or accessibility error refuses, and the refusal names the
point being checked when it happened. A false refusal costs one recoverable error, and
the app-scoped paths (``app_post``, ``sky_click``) still deliver; a wrong grant moves
the operator's real pointer onto a surface they never authorized.
"""

from __future__ import annotations

import contextlib
import logging
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Sequence

from kiro_crew.computer_use import macos_ffi, overlay

logger = logging.getLogger(__name__)

#: The Dock's executable on the read-only system volume. The window list carries no
#: bundle id, and an owner name or a title is a string any process can choose, while a
#: process running from this path is the system's Dock.
DOCK_EXECUTABLE = "/System/Library/CoreServices/Dock.app/Contents/MacOS/Dock"
#: The title of the Dock's backing window, matched exactly. An empty title refuses
#: (macOS hides other apps' window titles without Screen Recording), and so does a
#: localized one.
DOCK_BACKING_TITLE = "Dock"
#: Notification Center's executable, on the read-only system volume like the Dock's.
NOTIFICATION_CENTER_EXECUTABLE = (
    "/System/Library/CoreServices/NotificationCenter.app/Contents/MacOS/NotificationCenter"
)
#: Distance in points from two edges of a display within which a point refuses.
CORNER_GUARD_PT = 4.0
#: The AppKit service that draws the control inside the window-sharing indicator, a
#: process on the read-only system volume like :data:`DOCK_EXECUTABLE`.
SHARING_INDICATOR_SERVICE = (
    "/System/Library/Frameworks/AppKit.framework/Versions/C/XPCServices/"
    "ThemeWidgetControlViewService.xpc/Contents/MacOS/ThemeWidgetControlViewService"
)
#: The least and the most width, then height, in points, of a window that can be the
#: window-sharing indicator.
SHARING_INDICATOR_WIDTH = (32.0, 200.0)
SHARING_INDICATOR_HEIGHT = (12.0, 40.0)

_LABEL_BUTTON_HELD = "a mouse button is already held down"
_LABEL_NO_DISPLAY = "no display contains that point"
_LABEL_CORNER = f"that point is within {CORNER_GUARD_PT:g} pt of a display corner"
_LABEL_NO_WINDOW = "no on-screen window contains that point"
_LABEL_AX_NO_ELEMENT = "accessibility names no element there"
_LABEL_AX_NO_WINDOW = "accessibility names none of its layer-0 windows there"
_LABEL_AX_OTHER_TARGET = "not the window this call targets"
_LABEL_NO_POINTS = "the gesture posts no points"
_LABEL_UNREADABLE = "what is under that point could not be read"
_LABEL_OWN_WINDOW_ABOVE = "another window of the app above the one this call targets"
_LABEL_TARGET_NOT_LISTED = "the window this call targets is not in the on-screen window list"
_LABEL_SHARING_INDICATOR = "the window-sharing indicator macOS shows while the app is captured"
_LABEL_MOVED = "the window there moved or changed while accessibility was asked"


@dataclass(frozen=True)
class PointVerdict:
    """The guard's answer for one gesture.

    ``granted`` is the decision. ``label`` is a clause the refusal text appends after
    "; ": the window that decided the walk, what accessibility named, a held button, a
    display corner, no points, or a fact that could not be read. On a grant it names
    the window chosen for the first point. ``point`` is the point the decision is about:
    the one refused (the first point, when a fact the whole gesture shares refused it),
    or the first one granted. It is ``None`` only when there is no point to name: no
    points, or points that could not be read.
    """

    granted: bool
    label: str = ""
    point: "tuple[float, float] | None" = None


class _Gesture:
    """The facts one gesture reads once, shared by every point it checks."""

    def __init__(
        self, pid: int, windows: "Sequence[macos_ffi.WindowInfo]", window_id: int = 0
    ) -> None:
        self.pid = pid
        self.window_id = window_id
        self.windows = list(windows)
        self._paths: dict[int, str] = {}
        self.indicator_ids = sharing_indicator_ids(self.windows, self.executable)
        self.target_window_ids = frozenset(
            info.window_id
            for info in self.windows
            if info.pid == pid and info.layer == macos_ffi.CG_WINDOW_LAYER_NORMAL
        )
        self._system_wide: Any = None

    def executable(self, pid: int) -> str:
        """``macos_ffi.executable_path`` of *pid*, read at most once per gesture."""
        if pid not in self._paths:
            self._paths[pid] = macos_ffi.executable_path(pid)
        return self._paths[pid]

    def hit_test(self, stack: contextlib.ExitStack, x: float, y: float) -> "macos_ffi.AXHit | None":
        """``macos_ffi.ax_element_at`` at ``(x, y)``, on one system-wide element.

        The element is created at the first point that reaches the hit test, so once per
        gesture and only for a point the walk granted, and *stack* releases it.
        """
        if self._system_wide is None:
            self._system_wide = stack.enter_context(macos_ffi.ax_system_wide())
        return macos_ffi.ax_element_at(self._system_wide, x, y, self.pid)


def on_screen_windows(*, titles: bool = True) -> "tuple[macos_ffi.WindowInfo, ...]":
    """The on-screen window list, front to back, without this gateway's own overlays.

    The cursor overlay sits at the normal level directly above the window being
    driven. Read raw, it would be the topmost window at the very point a click aims
    at, and an application of its own in ``apps_macos.list_apps``. Only the exact
    window number the live overlay child reported is left out, and only while that
    child's pid owns it, so a recycled number on another app's window is still seen.

    The windows the desktop agent's drawings are on cover each display whole, so they are
    left out too, by the pid of the live drawing child: a click aimed under a drawing goes
    to the app below, as the click-through window lets it.

    *titles* false reads no window's title.

    A lookup by window id (``apps_macos.window_bounds``) reads the raw list, because
    the overlay's number never names a target.
    """
    windows = macos_ffi.window_list() if titles else macos_ffi.window_list(titles=False)
    drawing = overlay.drawing_pid()
    if drawing:
        windows = [info for info in windows if info.pid != drawing]
    own = overlay.overlay_window()
    if own is None:
        return tuple(windows)
    pid, number = own
    return tuple(info for info in windows if not (info.window_id == number and info.pid == pid))


def point_verdict(
    pid: int, points: "Iterable[tuple[float, float]]", window_id: int = 0
) -> PointVerdict:
    """May a ``global`` gesture aimed at *pid* post at every one of *points*?

    *points* is every point the gesture posts, in order: a click's one point, or the
    list ``macos_ffi.drag_path`` returns for a drag, press and release included. The
    verdict is one decision over all of them, read against one window-list snapshot and
    confirmed against a second one read after the last hit test, and it refuses at the
    first point that fails. No points refuses. Never raises.

    A non-zero *window_id* is the window the call targets, and the walk must award each
    point to that window, not to another window of the same app above it. ``0`` (no
    window was resolved) accepts any layer-0 window of *pid*.
    """
    first: "tuple[float, float] | None" = None
    try:
        targets = [(float(x), float(y)) for x, y in points]
        if not targets:
            return PointVerdict(False, _LABEL_NO_POINTS)
        first = targets[0]
        return _verdict(int(pid), targets, int(window_id))
    except Exception:
        logger.debug("point verdict failed; refusing", exc_info=True)
        return PointVerdict(False, _LABEL_UNREADABLE, first)


def no_other_app_at(pid: int, point: "tuple[float, float]") -> PointVerdict:
    """May a later press of a ``global`` click, whose first one went to *pid*, follow at *point*?

    Only a window that is known to be another application's and to hold the point refuses: what
    opened in *pid* itself, as the menu of the button that was pressed, takes the press as it
    does a person's. Reads the window server alone. Never raises.
    """
    try:
        x, y = point
        display = macos_ffi.display_bounds_at(x, y)
        top = _deciding_window(_Gesture(pid, on_screen_windows()), x, y, display)
    except Exception:
        logger.debug("no answer about the window at %s", point, exc_info=True)
        return PointVerdict(True)
    if display is None or top is None or top.bounds is None or top.pid == pid:
        return PointVerdict(True)
    return PointVerdict(False, f"the topmost window there is {_describe(top)}", point)


def window_above_target(
    pid: int, window_id: int, points: "Iterable[tuple[float, float]]"
) -> PointVerdict:
    """May a click posted to *pid* at each of *points* reach its window *window_id*?

    For a route that delivers to the pid (``app_post``): the window server is not asked
    where the event goes, and the app hands it to its own topmost window at the point.
    The walk reads one window-list snapshot front to back down to *window_id*, and a
    window of *pid* above it whose rectangle contains a point, or whose bounds cannot be
    read, refuses at that point, whatever its layer. Another application's window is
    passed over. A target window missing from the list refuses, and so do no points.

    A target on another Space is not in that list. Then every other window of *pid* counts
    as above it, in whatever order and wherever it is, since macOS promises no order for
    windows off the screen (:func:`_own_windows_elsewhere`).
    On a refusal ``label`` is a clause that says why. Never raises.
    """
    first: "tuple[float, float] | None" = None
    try:
        targets = [(float(x), float(y)) for x, y in points]
        if not targets:
            return PointVerdict(False, _LABEL_NO_POINTS)
        first = targets[0]
        shown = on_screen_windows()
        above = _own_windows_above(int(pid), int(window_id), shown)
        if above is None:
            above = _own_windows_elsewhere(int(pid), int(window_id))
        if above is None:
            return PointVerdict(False, _LABEL_TARGET_NOT_LISTED, first)
        for point in targets:
            for info in above:
                if info.bounds is None or _contains(info.bounds, *point):
                    return PointVerdict(
                        False,
                        f"another window of the app is above it there, {_describe(info)}",
                        point,
                    )
        return PointVerdict(True, "", first)
    except Exception:
        logger.debug("own-window check failed; refusing", exc_info=True)
        return PointVerdict(False, _LABEL_UNREADABLE, first)


def windows_over(
    pid: int, window_id: int, point: "tuple[float, float]"
) -> "tuple[macos_ffi.WindowInfo, ...] | None":
    """The windows of other apps drawn over *window_id* at *point*, front to back.

    ``None`` when the list cannot be read. A window on another Space has none over it. One whose
    bounds are not known counts. Never raises.
    """
    over: "list[macos_ffi.WindowInfo]" = []
    try:
        windows = on_screen_windows()
        if not windows:
            return None
        for info in windows:
            if info.window_id == window_id:
                return tuple(over)
            if info.pid != pid and (info.bounds is None or _contains(info.bounds, *point)):
                over.append(info)
        return ()
    except Exception:
        logger.debug("the windows over a point could not be read", exc_info=True)
        return None


def sharing_indicator_ids(
    windows: "Sequence[macos_ffi.WindowInfo]",
    executable: "Callable[[int], str] | None" = None,
) -> "frozenset[int]":
    """The ids of the windows in *windows* that are the window-sharing indicator.

    One is a layer-0 window between :data:`SHARING_INDICATOR_WIDTH` and
    :data:`SHARING_INDICATOR_HEIGHT` whose rectangle encloses the rectangle of a window
    of another process, and that process runs :data:`SHARING_INDICATOR_SERVICE`. The
    path, read through *executable* (``macos_ffi.executable_path`` by default), is read
    last and only for such a window. A fact that cannot be read leaves the window out,
    which keeps the choice made without this check. Never raises.
    """
    read = executable or macos_ffi.executable_path
    try:
        return frozenset(
            info.window_id for info in windows if _is_sharing_indicator(info, windows, read)
        )
    except Exception:
        logger.debug("sharing-indicator lookup failed; none identified", exc_info=True)
        return frozenset()


def _verdict(pid: int, targets: "list[tuple[float, float]]", window_id: int) -> PointVerdict:
    """:func:`point_verdict` once the points are read.

    Raises only for a fact the whole gesture shares (the window list, the button
    state, releasing the system-wide element), which :func:`point_verdict` refuses at
    the first point. A fact that raises at one point refuses at that point.
    """
    gesture = _Gesture(pid, on_screen_windows(), window_id)
    if macos_ffi.mouse_button_down():
        return PointVerdict(False, _LABEL_BUTTON_HELD, targets[0])
    granted_label = ""
    chosen: "list[macos_ffi.WindowInfo]" = []
    with contextlib.ExitStack() as stack:
        for point in targets:
            try:
                window, label = _check_point(gesture, stack, point)
            except Exception:
                logger.debug("point check failed at %s; refusing", point, exc_info=True)
                return PointVerdict(False, _LABEL_UNREADABLE, point)
            if window is None:
                return PointVerdict(False, label, point)
            chosen.append(window)
            granted_label = granted_label or label
    return _read_again(pid, targets, window_id, chosen) or PointVerdict(
        True, granted_label, targets[0]
    )


def _read_again(
    pid: int,
    targets: "list[tuple[float, float]]",
    window_id: int,
    chosen: "list[macos_ffi.WindowInfo]",
) -> "PointVerdict | None":
    """Rules 1 to 3 on a fresh window list, once accessibility granted every point.

    *chosen* is the window the first walk awarded each of *targets* to. Each point must
    be awarded to that window again, at the same bounds, so a window that moved,
    resized or was covered while the hit tests ran refuses there. ``None`` grants the
    gesture. Calls nothing in an app. Raises like :func:`_verdict`.
    """
    gesture = _Gesture(pid, on_screen_windows(), window_id)
    if macos_ffi.mouse_button_down():
        return PointVerdict(False, _LABEL_BUTTON_HELD, targets[0])
    for point, before in zip(targets, chosen):
        try:
            window, label = _place(gesture, point)
        except Exception:
            logger.debug("point re-check failed at %s; refusing", point, exc_info=True)
            return PointVerdict(False, _LABEL_UNREADABLE, point)
        if window is None:
            return PointVerdict(False, label, point)
        if (window.window_id, window.pid, window.bounds) != (
            before.window_id,
            before.pid,
            before.bounds,
        ):
            return PointVerdict(False, _LABEL_MOVED, point)
    return None


def _check_point(
    gesture: _Gesture, stack: contextlib.ExitStack, point: "tuple[float, float]"
) -> "tuple[macos_ffi.WindowInfo | None, str]":
    """Rules 2 to 4 at one point: the window the walk chose, or ``None``, and a label.

    On a grant the label names that window; on a refusal it says why. May raise.
    """
    chosen, label = _place(gesture, point)
    if chosen is None:
        return None, label
    refusal = _accessibility_refusal(gesture, gesture.hit_test(stack, *point))
    if refusal:
        return None, refusal
    return chosen, label


def _place(
    gesture: _Gesture, point: "tuple[float, float]"
) -> "tuple[macos_ffi.WindowInfo | None, str]":
    """Rules 2 and 3 at one point, which read the window server and no app. May raise."""
    x, y = point
    display = macos_ffi.display_bounds_at(x, y)
    if display is None:
        return None, _LABEL_NO_DISPLAY
    if _in_corner(display, x, y):
        return None, _LABEL_CORNER
    return _walk(gesture, x, y, display)


def _walk(
    gesture: _Gesture, x: float, y: float, display: "tuple[float, float, float, float]"
) -> "tuple[macos_ffi.WindowInfo | None, str]":
    """The target's window the walk awards ``(x, y)`` to, and the label naming the decider.

    ``(window, label)`` when the deciding window is a layer-0 window of the target pid,
    and the target window itself when the gesture names one, else ``(None, label)``:
    the label names the window that refused, or says that no window contains the point.
    """
    deciding = _deciding_window(gesture, x, y, display)
    if deciding is None:
        return None, _LABEL_NO_WINDOW
    label = f"the topmost window there is {_describe(deciding)}"
    if (
        deciding.bounds is None
        or deciding.pid != gesture.pid
        or deciding.layer != macos_ffi.CG_WINDOW_LAYER_NORMAL
    ):
        return None, label
    if deciding.window_id in gesture.indicator_ids:
        return None, f"{label}, {_LABEL_SHARING_INDICATOR}"
    if gesture.window_id and deciding.window_id != gesture.window_id:
        return None, f"{label}, {_LABEL_OWN_WINDOW_ABOVE}"
    return deciding, label


def _deciding_window(
    gesture: _Gesture,
    x: float,
    y: float,
    display: "tuple[float, float, float, float] | None",
) -> "macos_ffi.WindowInfo | None":
    """The window, front to back, that decides ``(x, y)``, or ``None`` when none does.

    The first window with no readable bounds, since it could be covering the point, or
    the first whose rectangle contains the point, whatever its layer. Two windows are
    looked past, each at most once: Notification Center's resting window
    (:func:`_is_notification_backing`) and the Dock's backing window
    (:func:`_is_dock_backing`). Any other window met first decides.
    """
    rules = [_is_notification_backing, _is_dock_backing]
    for info in gesture.windows:
        if info.bounds is None:
            return info
        if not _contains(info.bounds, x, y):
            continue
        rule = next((r for r in rules if r(gesture, info, display)), None)
        if rule is None:
            return info
        rules.remove(rule)
    return None


def _is_dock_backing(
    gesture: _Gesture,
    info: "macos_ffi.WindowInfo",
    display: "tuple[float, float, float, float] | None",
) -> bool:
    """Is *info* the Dock's full-display backing window? Only when all five facts hold.

    * its layer is ``CG_WINDOW_LAYER_DOCK``;
    * its title is :data:`DOCK_BACKING_TITLE`, exactly;
    * its pid runs :data:`DOCK_EXECUTABLE`;
    * its rectangle is the rectangle of the display under the point, so it is the
      full-display window and not the strip, a label or a panel;
    * it is the only window of its pid in the snapshot. Mission Control, App Exposé,
      Show Desktop and a hover label each put another Dock window on screen, and a Dock
      showing anything besides its backing window may be the thing taking the click.

    The executable path is read last, since it is the only fact that costs a call.
    """
    return (
        info.layer == macos_ffi.CG_WINDOW_LAYER_DOCK
        and info.title == DOCK_BACKING_TITLE
        and info.bounds == display
        and sum(1 for other in gesture.windows if other.pid == info.pid) == 1
        and gesture.executable(info.pid) == DOCK_EXECUTABLE
    )


def _is_notification_backing(
    gesture: _Gesture,
    info: "macos_ffi.WindowInfo",
    display: "tuple[float, float, float, float] | None",
) -> bool:
    """Is *info* Notification Center's resting full-display window?

    :func:`_is_dock_backing`'s facts, but for the title, which macOS translates here: the
    layer, the rectangle of the display under the point, the only window of its pid, and
    :data:`NOTIFICATION_CENTER_EXECUTABLE`, read last.
    """
    return (
        info.layer == macos_ffi.CG_WINDOW_LAYER_NOTIFICATION_CENTER
        and info.bounds == display
        and sum(1 for other in gesture.windows if other.pid == info.pid) == 1
        and gesture.executable(info.pid) == NOTIFICATION_CENTER_EXECUTABLE
    )


def _own_windows_above(
    pid: int, window_id: int, windows: "Sequence[macos_ffi.WindowInfo]"
) -> "list[macos_ffi.WindowInfo] | None":
    """The windows of *pid* above *window_id*, front to back; ``None`` when it is not listed."""
    above: "list[macos_ffi.WindowInfo]" = []
    for info in windows:
        if info.window_id == window_id and info.pid == pid:
            return above
        if info.pid == pid:
            above.append(info)
    return None


def _own_windows_elsewhere(pid: int, window_id: int) -> "list[macos_ffi.WindowInfo] | None":
    """The other windows of *pid* that can take a click on *window_id*, a window on another
    Space; ``None`` when it is not on one.

    Those on the screen and those on another Space, of every layer. A helper on no Space is
    drawn nowhere and takes none.
    """
    from kiro_crew.computer_use import macos_skylight  # it reads us through ``apps_macos``

    listed = [w for w in macos_ffi.all_windows() if w.pid == pid]
    shown = on_screen_windows()  # last, so that a popup that just opened is in it
    known = {info.window_id for info in shown}
    rest = [w for w in listed if w.window_id not in known]
    elsewhere = macos_skylight.on_other_spaces(info.window_id for info in rest)
    if window_id not in elsewhere:
        return None
    return [w for w in shown if w.pid == pid] + [
        w for w in rest if w.window_id in elsewhere and w.window_id != window_id
    ]


def _accessibility_refusal(gesture: _Gesture, hit: "macos_ffi.AXHit | None") -> str:
    """Why accessibility's answer at a point refuses it, or ``""`` when it agrees."""
    if hit is None:
        return _LABEL_AX_NO_ELEMENT
    if hit.pid != gesture.pid:
        return f"accessibility names {_owner_of(gesture, hit.pid)} there"
    window = next((w for w in gesture.windows if w.window_id == hit.window_id), None)
    if hit.window_id in gesture.target_window_ids:
        # The walk awards the point to the window the call targets; another of the
        # app's windows named here (a resize margin past its frame) would take it.
        if gesture.window_id and hit.window_id != gesture.window_id and window is not None:
            return f"accessibility names {_describe(window)} there, {_LABEL_AX_OTHER_TARGET}"
        return ""
    if not hit.window_id or window is None:
        return _LABEL_AX_NO_WINDOW
    return f"accessibility names {_describe(window)} there, not one of its layer-0 windows"


def _owner_of(gesture: _Gesture, pid: int) -> str:
    """``'<owner>' (pid N)`` from the snapshot, or ``pid N`` when no window names it."""
    name = next((w.owner_name for w in gesture.windows if w.pid == pid and w.owner_name), "")
    return f"'{name}' (pid {pid})" if name else f"pid {pid}"


def _describe(info: "macos_ffi.WindowInfo") -> str:
    """``'<owner>' (layer N, WxH)``, the label shape every refusal uses for a window."""
    name = info.owner_name or "?"
    if info.bounds is None:
        return f"'{name}' (layer {info.layer}, no readable bounds)"
    _left, _top, width, height = info.bounds
    return f"'{name}' (layer {info.layer}, {int(width)}x{int(height)})"


def _is_sharing_indicator(
    info: "macos_ffi.WindowInfo",
    windows: "Sequence[macos_ffi.WindowInfo]",
    read: "Callable[[int], str]",
) -> bool:
    """Is *info* the window-sharing indicator? See :func:`sharing_indicator_ids`. May raise."""
    bounds = info.bounds
    if info.layer != macos_ffi.CG_WINDOW_LAYER_NORMAL or bounds is None:
        return False
    _left, _top, width, height = bounds
    low_w, high_w = SHARING_INDICATOR_WIDTH
    low_h, high_h = SHARING_INDICATOR_HEIGHT
    if not (low_w <= width <= high_w and low_h <= height <= high_h):
        return False
    return any(
        other.pid != info.pid
        and other.bounds is not None
        and _encloses(bounds, other.bounds)
        and read(other.pid) == SHARING_INDICATOR_SERVICE
        for other in windows
    )


def _encloses(
    outer: "tuple[float, float, float, float]", inner: "tuple[float, float, float, float]"
) -> bool:
    """Does the rectangle *outer* hold the whole of *inner*, edges included?"""
    left, top, width, height = outer
    in_left, in_top, in_width, in_height = inner
    return (
        left <= in_left
        and top <= in_top
        and in_left + in_width <= left + width
        and in_top + in_height <= top + height
    )


def _contains(bounds: "tuple[float, float, float, float]", x: float, y: float) -> bool:
    """Is ``(x, y)`` inside *bounds*, left and top edges included?"""
    left, top, width, height = bounds
    return left <= x < left + width and top <= y < top + height


def _in_corner(display: "tuple[float, float, float, float]", x: float, y: float) -> bool:
    """Is ``(x, y)`` within :data:`CORNER_GUARD_PT` of two edges of *display*?"""
    left, top, width, height = display
    near_x = x < left + CORNER_GUARD_PT or x >= left + width - CORNER_GUARD_PT
    near_y = y < top + CORNER_GUARD_PT or y >= top + height - CORNER_GUARD_PT
    return near_x and near_y


__all__ = [
    "CORNER_GUARD_PT",
    "DOCK_BACKING_TITLE",
    "DOCK_EXECUTABLE",
    "NOTIFICATION_CENTER_EXECUTABLE",
    "SHARING_INDICATOR_HEIGHT",
    "SHARING_INDICATOR_SERVICE",
    "SHARING_INDICATOR_WIDTH",
    "PointVerdict",
    "no_other_app_at",
    "point_verdict",
    "sharing_indicator_ids",
    "window_above_target",
]
