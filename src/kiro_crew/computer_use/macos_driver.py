"""The macOS :class:`ComputerUseBackend` — thin glue over the Stage-2 modules.

Deliberately thin. Discovery lives in :mod:`apps_macos`, the walk in
:mod:`snapshot_macos`, capture in :mod:`capture_macos`, the FFI in
:mod:`macos_ffi`, and every *policy* decision lives upstream at the dispatch
chokepoint. This class only translates the ABC's method signatures into those
calls and, critically, converts every failure into a :class:`DriverResult`.

**No exception crosses this seam.** Each public method wraps its work in
``_guarded``, the name this module gives :func:`backend.run_guarded`, the one guard
every native driver shares. That is not defensive habit: the MCP loop dispatches
tool calls on a worker thread, and an exception escaping into it takes the call
down, while an un-caught ``ComputerUseUnsupported`` at import time would make the
whole backend look broken rather than the one action.

Two design notes that a reader will otherwise question:

* **``element`` handles are not cached across calls.** A mutating action re-walks
  the tree to find the element at the requested index. Holding a
  ``AXUIElement`` pointer between tool calls would mean acting on a stale handle
  whose widget may have been destroyed — a use-after-free in another process's
  address space, not a Python error. Re-walking costs 25-70ms and is what makes
  the caller's fingerprint check meaningful, since the fingerprint must come from
  the same walk as the element being acted on.
* **Three click paths, and only one of them touches the operator's cursor.**
  ``accessibility`` is ``AXUIElementPerformAction(elem, "AXPress")`` — no pointer
  involved at all, and still the default whenever an element index is available.
  ``app_post`` posts a located mouse event with ``CGEventPostToPid``, so the target
  app sees a click at a point while the physical cursor stays put (verified live).
  ``global`` is the one path that warps the real cursor
  (``CGWarpMouseCursorPosition`` + a global ``CGEventPost``); it exists because
  some UI is only reachable by a physical click, and it is reachable only when the
  model NAMES it — ``policy.resolve_click_method`` never resolves ``auto`` onto it.
  This driver does not evaluate that; it is settled at the dispatch chokepoint
  before ``req.moves_pointer`` can be True here. A driver must therefore never
  upgrade a method on its own.
"""

from __future__ import annotations

import logging
import time
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from functools import partial
from typing import Callable, Final, Iterator, NamedTuple, Sequence

from kiro_crew.computer_use import (
    apps_macos,
    ax_select_macos,
    capture_macos,
    chromium_page_macos,
    credential_fields,
    cursor_motion,
    disabled_target,
    effect,
    floors,
    keymap,
    launch_macos,
    line_breaks,
    live_capture_macos,
    lookup_drift,
    macos_ffi,
    macos_keyboard_layout,
    macos_skylight,
    menu_bar_macos,
    other_space_macos,
    permissions,
    point_click,
    point_hit_macos,
    point_refusals_macos,
    pointer_toolkit_macos,
    render,
    served_call,
    session_macos,
    set_value_macos,
    snapshot_macos,
    structured,
    stuck_windows,
    type_text_macos,
    web_text_macos,
    what_changed,
    window_name_macos,
    window_state_macos,
)
from kiro_crew.computer_use.backend import ComputerUseBackend
from kiro_crew.computer_use.backend import run_guarded as _guarded
from kiro_crew.computer_use.backend import run_launch
from kiro_crew.computer_use.desktop_agent.hold import count_presses
from kiro_crew.computer_use.macos_driver_texts import (  # noqa: F401 - the import path
    _DELIVERY_UNCONFIRMED,
    _POSTED_ANOTHER,
    _POSTED_BEHIND,
    _POSTED_NO_CONTROL,
    _REASON_AX_ERROR,
    _REASON_FOCUS_FAILED,
    _REASON_NO_WINDOW_OPEN,
    _REASON_UNSUPPORTED_TARGET,
    _REFUSAL_PAGE_NEVER_DRAWN,
    _REFUSAL_PAGE_TAKES_NO_PRESS,
    _action_failed,
    _ancestor_pressed_text,
    _ancestor_sent_text,
    _background_shortcut_note,
    _click_text,
    _focus_failed,
    _page_never_drawn,
    _page_takes_no_press,
    _pressed_text,
    _sent_text,
    _shortcut_text,
    _timed_out_press,
)
from kiro_crew.computer_use.point_click import PointHit
from kiro_crew.computer_use.types import (
    AX_ENABLED,
    AX_ENABLED_GOVERNED_ACTIONS,
    AX_MENU_LADDER,
    AX_PRESS_ACTION,
    AX_PRESS_LADDER,
    AX_TEXT_ROLES,
    AX_VALUE,
    CLICK_METHOD_ACCESSIBILITY,
    CLICK_METHOD_APP_POST,
    CLICK_METHOD_AUTO,
    CLICK_METHOD_GLOBAL,
    CLICK_METHOD_SKY_CLICK,
    DEFAULT_DRAG_PATH,
    DEFAULT_DRAG_STEPS,
    ERR_LAUNCH_RUNNING_UNUSABLE,
    ERR_LAUNCHED_UNUSABLE,
    ERR_POINT_REQUIRED,
    ERR_UNKNOWN_CLICK_METHOD,
    MAX_ANCESTOR_AREA_RATIO,
    MAX_ANCESTOR_PRESS_HOPS,
    MOUSE_BUTTON_LEFT,
    MOUSE_BUTTON_RIGHT,
    NOTE_APPS_SILENT,
    OFF_MINIMIZED,
    OFF_NO_WINDOW,
    OMITTED_OFF_SCREEN,
    PERMISSION_UNKNOWN,
    PLATFORM_MACOS,
    READBACK_INCONCLUSIVE,
    READBACK_MATCHED,
    READBACK_UNCHANGED,
    REFUSAL_ACCESSIBILITY_NEEDS_INDEX,
    REFUSAL_UNSUPPORTED,
    SCROLL_DOWN,
    SCROLL_LEFT,
    SCROLL_RIGHT,
    SCROLL_UP,
    SURFACE_DOCUMENT,
    SURFACE_NATIVE,
    SURFACE_WEB,
    AppRef,
    BackendStatus,
    ClickRequest,
    ComputerUseError,
    DragRequest,
    DriverResult,
    EffectFact,
    ElementRec,
    LaunchIdentity,
    PermissionProbe,
    SnapshotRequest,
)

logger = logging.getLogger(__name__)

# The accessibility action tried for each scroll direction BEFORE falling back to
# a synthesized wheel event. Tried first because an AX scroll is scoped to the
# addressed element, while a wheel event goes to whatever the target app decides is
# under its scroll focus.
_SCROLL_ACTIONS: dict[str, str] = {
    SCROLL_UP: "AXScrollUpByPage",
    SCROLL_DOWN: "AXScrollDownByPage",
    SCROLL_LEFT: "AXScrollLeftByPage",
    SCROLL_RIGHT: "AXScrollRightByPage",
}
# Wheel deltas per page for each direction. macOS wheel deltas are inverted
# relative to the reading direction: a NEGATIVE axis-1 delta scrolls the content
# DOWN (the gesture of pushing the wheel away from you).
_SCROLL_DELTAS: dict[str, tuple[int, int]] = {
    SCROLL_UP: (1, 0),
    SCROLL_DOWN: (-1, 0),
    SCROLL_LEFT: (0, 1),
    SCROLL_RIGHT: (0, -1),
}
# Wheel-event page deltas are integers, so a fractional ``pages`` request is
# rounded up to at least one page — asking to scroll and being told "ok" while
# nothing moved is worse than over-scrolling by a fraction.
_MIN_WHEEL_PAGES = 1
# The scroll bar that moves along each direction's axis, and the subrole of its
# page area: the track segment between the thumb and the end, which scrolls one
# page per press like a click on the trough. TextEdit's scroll area refuses
# AXScrollDownByPage with -25205 and ignores a pid-posted wheel event aimed at its
# centre, while its vertical bar exposes both page areas as pressable buttons.
_SCROLL_BAR_ATTRS: dict[str, str] = {
    SCROLL_UP: "AXVerticalScrollBar",
    SCROLL_DOWN: "AXVerticalScrollBar",
    SCROLL_LEFT: "AXHorizontalScrollBar",
    SCROLL_RIGHT: "AXHorizontalScrollBar",
}
_SCROLL_BAR_ORIENTATIONS: dict[str, str] = {
    SCROLL_UP: "AXVerticalOrientation",
    SCROLL_DOWN: "AXVerticalOrientation",
    SCROLL_LEFT: "AXHorizontalOrientation",
    SCROLL_RIGHT: "AXHorizontalOrientation",
}
_PAGE_AREA_SUBROLES: dict[str, str] = {
    SCROLL_UP: "AXDecrementPage",
    SCROLL_DOWN: "AXIncrementPage",
    SCROLL_LEFT: "AXDecrementPage",
    SCROLL_RIGHT: "AXIncrementPage",
}
_SCROLL_ENDS: dict[str, str] = {
    SCROLL_UP: "top",
    SCROLL_DOWN: "bottom",
    SCROLL_LEFT: "left edge",
    SCROLL_RIGHT: "right edge",
}
# How far up from the addressed element to look for its scroll bar: a model that
# addresses the text area rather than the scroll area around it still scrolls.
_SCROLL_BAR_SEARCH_HOPS = 3
# A page-area press ANIMATES the scroll: on TextEdit the position still reads 1.0
# right after the press, 0.85 after 50 ms and 0.0 after 250 ms. So each
# press is followed by polling until the position has moved and then held still,
# for at most _SCROLL_SETTLE_POLLS x _SCROLL_SETTLE_INTERVAL_SECS.
_SCROLL_SETTLE_INTERVAL_SECS = 0.05
_SCROLL_SETTLE_POLLS = 20
# What the page-area route read back, for ``effect`` to word. The page area is part
# of the scroll bar, a press moves the bar, and the bar's position is its own state,
# so each read goes through the handle the press acted on. The AX action and the
# wheel event read nothing back and report no fact.
_SCROLL_BAR_MOVED = EffectFact(readback=READBACK_MATCHED, same_handle=True)
_SCROLL_BAR_AT_END = EffectFact(readback=READBACK_UNCHANGED, same_handle=True)
_SCROLL_BAR_UNREAD = EffectFact(readback=READBACK_INCONCLUSIVE, same_handle=True)

# ``sky_click`` routes by window id, so a vanished window is a distinct failure from
# a vanished element: the model must re-snapshot to get a live id, and telling it
# that is what stops it retrying the same dead id. An app-modal dialog has no window
# id to address either (``apps_macos.window_bounds`` reads layer 0 only), and its
# controls take element actions, so the reason names that route.
_REASON_SKY_WINDOW_GONE = (
    "the target window is no longer on screen, no longer belongs to that app, or is a "
    "dialog the app is running modally, so click_method 'sky_click' has no window to "
    "address. Click a dialog's controls by element_index; otherwise call "
    "computer_get_state again"
)


#: Text fields of one line, a search field and a web page's input included.
_ONE_LINE_ROLES: Final = ("AXTextField", "AXComboBox")


class _Keys(NamedTuple):
    """What goes into a field, what the answer says of the rest, and how its line breaks go in."""

    words: str
    said: str
    #: As one write of the whole field: a web page drops a typed one.
    page: bool = False
    #: As Option+Return: the character counts as Return in an app's own text view, which sends in
    #: a chat. A document keeps the character: it sends nothing, and was measured to take it.
    soft: bool = False


def _to_type(app: AppRef, rec: ElementRec, element: object, text: str) -> _Keys:
    if rec.role in _ONE_LINE_ROLES:
        return _Keys(*line_breaks.for_one_line(text, rec.index))
    if not line_breaks.any_in(text):
        return _Keys(text, "")
    if launch_macos.is_terminal(app.name, app.bundle_id):
        words, said = line_breaks.without_edges(text, line_breaks.WHY_TERMINAL)
        return _Keys(words, said + line_breaks.as_characters(words))
    surface, lines = type_text_macos.surface(element), "\n" in text
    if surface is None and lines:  # Option+Return runs a cell in some notebooks on a web page
        raise ComputerUseError(line_breaks.ERR_PAGE_FIELD_UNREAD.format(index=rec.index))
    if surface == SURFACE_WEB and lines:
        return _Keys(text, "", page=True)
    soft = surface == SURFACE_NATIVE
    # The screen of a terminal inside an app is text nobody can write, and it has the role and the
    # window of a text field. So only a field that says its text can be written gets one at an end.
    if surface in (SURFACE_NATIVE, SURFACE_DOCUMENT) and macos_ffi.ax_is_settable(
        element, AX_VALUE
    ):
        return _Keys(text, "", soft=soft)
    words, said = line_breaks.without_edges(text, line_breaks.WHY_MAY_BE_KEY)
    return _Keys(words, said + line_breaks.as_characters(words), soft=soft)


class MacOSBackend(live_capture_macos.MacOSLiveFrame, ComputerUseBackend):
    """Accessibility + CoreGraphics driver for macOS.

    Constructing this class does NOT load a framework: the FFI layer binds lazily
    on first real use, so a ``MacOSBackend()`` on a machine where
    ApplicationServices will not load still constructs, and the first call returns
    a typed refusal instead of exploding at import time.
    """

    #: Coordinate gestures are refused by an OS hit test (``apps_macos.point_verdict``),
    #: and the pid-routed ones by the window's rect
    #: (``point_refusals_macos.outside_target_window``).
    confines_points_natively = True
    #: A coordinate gesture is aimed from this session's snapshot of the window and
    #: refused once :meth:`window_bounds` differs from the rect it recorded.
    binds_points_to_snapshot = True
    #: ``auto`` at a point presses the control there, and posts the click when there is none.
    point_click_roles = point_hit_macos.POINT_CLICK_ROLES
    posts_points = True
    #: A ``global`` click or drag holds the process's pointer lane from the
    #: ``point_verdict`` window-list read to its last posted event, so the guard's one
    #: snapshot is the screen the gesture is posted to and two sessions never
    #: interleave on the one cursor.
    serializes_real_pointer = True
    #: Every element verb's lookup compares the record it finds first (``_addressed``).
    lookup_checks_drift = True
    #: No read of a walk is sent after its end (``macos_ffi.ax_read_scope``).
    ends_walk_in_time = True
    #: Rows keep their index across walks of an unchanged window (``refresh_diff``).
    diffs_refresh = True

    def __init__(self) -> None:
        # Cached because ``status()`` is called for every dashboard render and each
        # miss would otherwise re-run ``find_library`` five times.
        self._available: "bool | None" = None

    @property
    def platform_id(self) -> str:
        return PLATFORM_MACOS

    def frontmost(self, app: AppRef) -> "bool | None":
        """The app's own ``AXFrontmost``, through the package's one frontmost probe."""
        return apps_macos.is_frontmost(app.pid)

    def keys_elsewhere(self, app: AppRef) -> bool:
        """By the app's own focused window (``other_space_macos``)."""
        return other_space_macos.keys_elsewhere(app)

    def status(self) -> BackendStatus:
        """Whether the native frameworks load here."""
        if self._available is None:
            self._available = macos_ffi.available()
        if self._available:
            return BackendStatus(supported=True, platform_id=PLATFORM_MACOS, reason="")
        return BackendStatus(
            supported=False,
            platform_id=PLATFORM_MACOS,
            reason=(
                "the macOS accessibility frameworks could not be loaded "
                "(ApplicationServices / CoreGraphics / ImageIO)"
            ),
        )

    def may_capture(self) -> bool:
        return capture_macos.screen_recording_granted()

    def session_refusal(self) -> "str | None":
        """Refuse every desktop tool when the window server gives this process no session.

        A gateway started over SSH lists no window and reaches none, so every call
        would fail with no named cause. ``session_macos.dispatch_cause`` reads that
        fresh on every call, and a session it cannot read refuses nothing.
        """
        cause = session_macos.dispatch_cause()
        if cause is None:
            return None
        return REFUSAL_UNSUPPORTED.format(
            platform=PLATFORM_MACOS, reason=session_macos.CAUSE_TEXT[cause]
        )

    def probe_permissions(self) -> PermissionProbe:
        """ADVISORY permission hints — never a gate. See :mod:`permissions`."""
        try:
            return permissions.probe()
        except Exception:
            logger.debug("permission probe failed", exc_info=True)
            return PermissionProbe(
                accessibility=PERMISSION_UNKNOWN, screen_recording=PERMISSION_UNKNOWN
            )

    # ── observation ──

    def list_apps(self) -> DriverResult:
        def run() -> DriverResult:
            found = apps_macos.listing()
            known = {app.pid for app in (*found.apps, *found.silent, *found.refused)}
            bare = window_state_macos.without_window(known)
            note = NOTE_APPS_SILENT.format(count=len(found.silent)) if found.silent else ""
            return DriverResult(ok=True, apps=(*found.apps, *bare.apps), text=note)

        return _guarded("list_apps", run)

    def with_windows(self, apps: "tuple[AppRef, ...]") -> "tuple[AppRef, ...]":
        return window_name_macos.with_windows(apps)

    def resolve_app(self, query: str) -> DriverResult:
        def run() -> DriverResult:
            return DriverResult(ok=True, app=apps_macos.resolve_app(query))

        return _guarded("resolve_app", run)

    def window_bounds(self, app: AppRef) -> "tuple[float, float, float, float] | None":
        """*app*'s window rect from the window list, read by window id against its pid.

        ``service.check_point_frame`` compares it with the rect the snapshot recorded
        from accessibility, within ``floors.WINDOW_MOVE_TOLERANCE``. ``None`` when the
        window is gone, belongs to another pid now, or the read fails
        (:func:`apps_macos.window_bounds`, which never raises). A hidden or minimized
        window is measured through accessibility, where the snapshot has its rect from.
        """
        if app.off_screen:
            return window_state_macos.frame(app)
        return apps_macos.window_bounds(app.window_id, app.pid)

    def point_target(
        self,
        app: AppRef,
        point: "tuple[float, float]",
        *,
        origin: "tuple[float, float, float, float]",
    ) -> "PointHit | str":
        """The control of *app*'s window at *point* (:mod:`point_hit_macos`), or why not."""
        found: "list[PointHit]" = []

        def run() -> DriverResult:
            control = point_hit_macos.hit(app, point, origin=origin)
            if control is None:
                text = point_click.ERR_NO_CONTROL_AT_POINT
                x, y = point
                text = text.format(app=app.bundle_id or app.name, x=int(x), y=int(y))
                return DriverResult(ok=False, text=text)
            found.append(control)
            return DriverResult(ok=True)

        result = _guarded("click", run)
        return found[0] if found else result.text

    def window_bounds_refusal(self, app: AppRef) -> "str | None":
        """The dialog's refusal when *app* names an app-modal dialog, which has no rect."""
        return point_refusals_macos.modal_dialog(app)

    def launch_app(
        self,
        query: str,
        *,
        permit: "Callable[[LaunchIdentity], str | None] | None" = None,
        refuse_launched: "Callable[[AppRef], str | None] | None" = None,
    ) -> DriverResult:
        """Start an installed application through ``open -g -a``, then await its window.

        The flow is :func:`backend.run_launch`, shared with the Windows driver so the
        refusals cannot drift between platforms. macOS supplies only its own three
        pieces: :mod:`launch_macos` resolves a ``.app`` bundle under the conventional
        roots, ``_running_app`` answers from the on-screen window list, and the launcher
        is a pinned ``/usr/bin/open -g -a``, which does not bring the app forward.
        """

        def run() -> DriverResult:
            return run_launch(
                query,
                resolve=launch_macos.resolve_target,
                find=lambda name: _running_app(LaunchIdentity(display=name)),
                find_launched=_running_app,
                spawn=launch_macos.spawn_detached,
                permit=permit,
                identity=launch_macos.target_identity,
                refuse_launched=refuse_launched,
                running_unread=lambda who: _unusable(who, ERR_LAUNCH_RUNNING_UNUSABLE),
                launched_unread=lambda who: _unusable(who, ERR_LAUNCHED_UNUSABLE),
            )

        return _guarded("launch_app", run)

    def snapshot(self, app: AppRef, req: SnapshotRequest) -> DriverResult:
        def run() -> DriverResult:
            if app.off_screen == OFF_NO_WINDOW:
                return DriverResult(ok=False, text=_REASON_NO_WINDOW_OPEN.format(app=app.name))
            presses = count_presses()  # before the first read, as ``captured_at``
            snap = snapshot_macos.build_snapshot(app, req)
            if req.want_image and app.off_screen:
                # The window is not shown for a picture: that would put it over what the
                # person works in, and most reads ask for one.
                if floors.screenshot_permitted(snap):
                    snap = replace(snap, image_omitted=OMITTED_OFF_SCREEN)
            elif req.want_image:
                # Capture is a separate step so the secure-field suppression rule
                # lives in exactly one place (``capture_snapshot_image`` refuses on
                # ``has_secure``) instead of being an argument threaded into the
                # walk. A capture failure degrades to a tree-only snapshot.
                snap = capture_macos.capture_snapshot_image(
                    snap,
                    max_px=capture_macos.budget_long_edge(snap.window_bounds, req.image_max_px),
                    quality=req.image_quality,
                    walk_again=lambda: snapshot_macos.build_snapshot(app, req),
                )
            return DriverResult(ok=True, app=app, snapshot=replace(snap, presses=presses))

        return _guarded("snapshot", run)

    def app_windows(self, app: AppRef, *, max_secs: "float | None" = None) -> DriverResult:
        """The pid's windows from its own ``AXWindows`` (:func:`snapshot_macos.app_windows`).

        Panels another process draws for the app (the system open and save panels) are
        not the pid's windows, so they are not named.
        """

        def run() -> DriverResult:
            ends = None if max_secs is None else time.monotonic() + max_secs
            with macos_ffi.ax_read_scope(ends):
                windows = snapshot_macos.app_windows(app)
            return DriverResult(ok=windows is not None, apps=windows or ())

        return _guarded("app_windows", run)

    # ── input ──

    def click(
        self,
        app: AppRef,
        rec: "ElementRec | None",
        req: ClickRequest,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> DriverResult:
        """Dispatch one click onto the method *req* already resolved to.

        ``req.method`` is CONCRETE here — ``auto`` was resolved at the dispatch
        chokepoint (``policy.resolve_click_method``), so this method never chooses
        one and in particular can never select the pointer-warping path on its own.
        An unrecognised method is REFUSED rather than falling back to
        accessibility: a fallback would silently perform a different gesture than
        the caller asked for.
        """

        def run() -> DriverResult:
            if req.method == CLICK_METHOD_ACCESSIBILITY:
                at = req.resolved_from
                result = self._click_accessibility(
                    app,
                    rec,
                    req.button,
                    count=req.count,
                    budget=budget,
                    at=at,
                    alone=req.for_it_alone,
                )
                if rec is None or at is None:
                    return result
                return point_click.named(result, rec, *at)
            if req.point is None:
                return DriverResult(ok=False, text=ERR_POINT_REQUIRED.format(method=req.method))
            if req.method == CLICK_METHOD_APP_POST:
                # App-scoped: the target app sees a click at the point and the
                # operator's physical cursor does NOT move. Held to the window the
                # call names, because the pid alone would take a point anywhere, and
                # to a point no other window of the app covers, since the app hands
                # the click to its topmost window there. Refused for an app whose
                # toolkit cannot take a point posted to it in the background
                # (``pointer_toolkit_macos``). That read can take a quarter second and the
                # call's own check can wait for the app, so the window's rect is read again
                # after both and the app's own windows last. For a call that asked nobody they
                # are read again right before each press (``owned``): its look at the control
                # waits for the app too, and the first of two clicks can open a window there.
                # ``sky_click`` takes the left button and two clicks at most, so only for
                # those is it asked whether the app is in front.
                sky = req.button == MOUSE_BUTTON_LEFT and req.count <= 2
                behind = sky and apps_macos.is_frontmost(app.pid) is not True
                bounds = apps_macos.window_bounds(app.window_id, app.pid)
                points = (req.point,)
                owned = partial(point_refusals_macos.under_own_window, app, points, req.method)
                refused = point_refusals_macos.outside_target_window(
                    app, bounds, points, req.method
                ) or pointer_toolkit_macos.refusal(app.name, app.pid, req.method, "click")
                if not refused:
                    served_call.check()
                    refused = point_refusals_macos.window_changed(app, bounds, req.point) or owned()
                if refused:
                    return DriverResult(ok=False, text=refused)
                served_call.check_over()
                with served_call.asking_last(owned):
                    macos_ffi.post_mouse_click(
                        app.pid,
                        req.point[0],
                        req.point[1],
                        button=req.button,
                        count=req.count,
                    )
                note = _POSTED_BEHIND if behind else ""
                if sky and req.count == 1 and req.requested_method == CLICK_METHOD_AUTO:
                    # ``point_click`` looked for one
                    note = _POSTED_ANOTHER if req.another_there else _POSTED_NO_CONTROL
                return DriverResult(ok=True, text=_click_text(req, app) + note, app=app)
            if req.method == CLICK_METHOD_SKY_CLICK:
                # The PRIVATE background-window path. Reached only when the model
                # NAMED it (``auto`` never resolves here), and implemented entirely
                # in the quarantined ``macos_skylight`` module.
                #
                # No ``point_verdict`` check, and that is correct rather than an
                # omission: this path carries the TARGET pid and window id in the
                # event itself, so the window server routes to that window whatever
                # is on top. The confinement ``global`` needs — "the pixel must
                # belong to the authorized app" — exists because a global event has
                # no pid to route by. Here the routing IS the confinement, and
                # ``policy.check_app`` already authorized this pid. What the routing
                # cannot say is whether the point is inside that window, so a point
                # outside its live rect is refused like an ``app_post`` one, and so is
                # an app whose toolkit cannot take a point in the background. The
                # window-local point is derived from this rect, and ``sky_click`` reads
                # the rect again under its lock, once the focus has settled, right
                # before it posts: the toolkit read and the wait for another session's
                # click both sit before that read.
                bounds = apps_macos.window_bounds(app.window_id, app.pid)
                if bounds is None:
                    return DriverResult(ok=False, text=_REASON_SKY_WINDOW_GONE)
                refused = point_refusals_macos.outside_target_window(
                    app, bounds, (req.point,), req.method
                ) or pointer_toolkit_macos.refusal(app.name, app.pid, req.method, "click")
                if refused:
                    return DriverResult(ok=False, text=refused)
                macos_skylight.click_at(app, req.point, bounds, count=req.count, button=req.button)
                return DriverResult(ok=True, text=_click_text(req, app), app=app)
            if req.method == CLICK_METHOD_GLOBAL:
                # THE pointer-moving path. Both permits were checked upstream; this
                # driver must not re-derive or relax them.
                #
                # It MUST, however, confine the click to the app those permits were
                # granted for. A global event carries no pid and lands on whatever
                # owns the pixel, so naming an allowed app while passing coordinates
                # over a denied one (a terminal, a password manager) would pass the
                # policy check on app A and click app B. Every other input path is
                # app-scoped and needs no such check.
                owned = partial(point_refusals_macos.not_ours, app, (req.point,))
                if refused := point_refusals_macos.on_other_space(app):
                    return DriverResult(ok=False, text=refused)
                # It can wait for the app's answer, so whose pixel it is is read after it, and
                # again right before each press of a call that asked nobody: its look at the
                # control waits for the app too, and the first of two clicks can open a window
                # there. In every mode another app's window gets no second one.
                served_call.check()
                if refused := owned():
                    return DriverResult(ok=False, text=refused)
                served_call.check_over()
                others = partial(point_refusals_macos.under_another_app, app, req.point)
                with served_call.asking_last(owned, later=others):
                    macos_ffi.post_mouse_global(
                        req.point[0],
                        req.point[1],
                        button=req.button,
                        count=req.count,
                    )
                return DriverResult(ok=True, text=_click_text(req, app), app=app)
            return DriverResult(ok=False, text=ERR_UNKNOWN_CLICK_METHOD.format(method=req.method))

        if req.method in (CLICK_METHOD_APP_POST, CLICK_METHOD_SKY_CLICK):
            points = () if req.point is None else (req.point,)
            return _at_point(app, req.method, "click", run, points)
        act = partial(_in_place, "click", app, run)
        if req.method == CLICK_METHOD_ACCESSIBILITY and _in_a_field(rec, req.button):
            # It can move the focus, so it has the keyboard's turn: the rest of a text that
            # another call is typing would go on in this field. Taken before the window's
            # lock, as the keyboard verbs do.
            return _guarded("click", lambda: type_text_macos.in_turn(act))
        return act()

    def drag(self, app: AppRef, req: DragRequest) -> DriverResult:
        """Drag between two screen points, app-scoped unless *req* moves the pointer.

        ``req.steps`` / ``req.path`` shape the motion — a straight sweep for a slider
        or a range selection, a bowed one for a hand-drawn stroke. Both paths confine
        every point they post, each to its own question. The pointer-moving path can
        leave the target application, so each point must belong to it
        (``apps_macos.point_verdict``). ``app_post`` delivers to ``app.pid`` by
        construction, so it cannot reach another process, but a point outside the
        window the call names would reach the app somewhere no snapshot shows, so each
        point must lie inside that window, under no other window of the app.

        **The FFI's own interpolation is the FLOOR, and a caller's path only replaces
        it when it is denser.** macOS synthesizes ``macos_ffi.DRAG_STEPS`` intermediate
        ``MouseDragged`` events, tuned live against TextEdit — which registered no
        selection at all without them — so a path with FEWER points than that is not a
        refinement, it is a downgrade that stops the gesture being recognised as a drag.

        Two shapes make that concrete, and both are things a model will send:
        ``path: "curved"`` with no ``steps`` is a 2-point path (``steps`` defaults to 1),
        and ``steps: 3`` is a 4-point one. Passing either straight through would deliver
        0 and 2 dragged events where the platform has always sent 5. So the caller's
        ``steps`` is raised to the FFI's floor before the path is built: a model asking
        for a shape gets at least the fidelity it would have got by asking for nothing.
        """

        # ``max`` rather than a boolean "did the caller ask for a shape": the
        # question is whether the caller's path is at least as dense as the
        # platform's own, and only ``steps`` answers that.
        steps = max(req.steps, macos_ffi.DRAG_STEPS)
        shaped = steps > DEFAULT_DRAG_STEPS or req.path != DEFAULT_DRAG_PATH
        points = (
            cursor_motion.drag_points(req.start, req.end, steps=steps, path=req.path)
            if shaped
            else None
        )
        # What is checked before a window is shown, checked again, and posted.
        posted = macos_ffi.drag_path(req.start, req.end, points=points)

        def run() -> DriverResult:
            if req.method == CLICK_METHOD_GLOBAL:
                # EVERY point the FFI posts, in one verdict over one window snapshot
                # that is read again after the hit tests, right before the post: the
                # press, each motion point (the default straight interpolation
                # included) and the release. Two authorized endpoints do not authorize
                # the motion between them. The dragged events go to the window that
                # took the press, but the pointer crosses whatever is under each point
                # with the button down, and a drag-and-drop session the gesture starts
                # shows itself to each destination it crosses: a window above the
                # middle of the chord, or the Dock strip inside the app's own
                # rectangle, which magnifies and spring-loads under a drag. A
                # ``curved`` path also bows up to 110px off the chord. ``drag_path`` is
                # the one owner of that list, and the same list is what gets posted.
                # It is read once more right before the press where a click's point is.
                owned = partial(point_refusals_macos.not_ours, app, posted)
                if refused := point_refusals_macos.on_other_space(app):
                    return DriverResult(ok=False, text=refused)
                served_call.check()  # before that look, as for a click
                if refused := owned():
                    return DriverResult(ok=False, text=refused)
                served_call.check_over()
                with served_call.asking_last(owned):
                    macos_ffi.post_mouse_drag_global(
                        req.start, req.end, button=req.button, points=posted
                    )
            elif req.method == CLICK_METHOD_APP_POST:
                # Every posted point stays inside the window the call names, the
                # interpolated motion included, from the same list that is posted, no
                # other window of the app covers one, and the toolkit must take a
                # point posted to it in the background. Ordered as the click's checks
                # are: the rect again and the app's own windows after what can take a moment,
                # and those once more right before the press where a click's are.
                bounds = apps_macos.window_bounds(app.window_id, app.pid)
                owned = partial(point_refusals_macos.under_own_window, app, posted, req.method)
                refused = point_refusals_macos.outside_target_window(
                    app, bounds, posted, req.method
                ) or pointer_toolkit_macos.refusal(app.name, app.pid, req.method, "drag")
                if not refused:
                    served_call.check()
                    refused = point_refusals_macos.window_changed(app, bounds, req.start) or owned()
                if refused:
                    return DriverResult(ok=False, text=refused)
                served_call.check_over()
                with served_call.asking_last(owned):
                    macos_ffi.post_mouse_drag(
                        app.pid, req.start, req.end, button=req.button, points=posted
                    )
            else:
                # ``accessibility`` has no drag form at all — no AX action expresses
                # a sweep between two points — so an unusable method is refused
                # rather than approximated.
                return DriverResult(
                    ok=False, text=ERR_UNKNOWN_CLICK_METHOD.format(method=req.method)
                )
            return DriverResult(
                ok=True,
                text=(
                    f"dragged with the {req.button} button from "
                    f"({req.start[0]:.0f}, {req.start[1]:.0f}) to "
                    f"({req.end[0]:.0f}, {req.end[1]:.0f}) in '{app.name}' "
                    f"({req.method})"
                ),
                app=app,
            )

        if req.method == CLICK_METHOD_APP_POST:
            return _at_point(app, req.method, "drag", run, posted)
        return _guarded("drag", run)

    def _click_accessibility(
        self,
        app: AppRef,
        rec: "ElementRec | None",
        button: str = MOUSE_BUTTON_LEFT,
        *,
        count: int = 1,
        budget: "SnapshotRequest | None",
        press_only: bool = False,
        at: "tuple[float, float] | None" = None,
        alone: bool = False,
    ) -> DriverResult:
        """Activate the addressed element through accessibility — no pointer at all.

        *press_only*: one ``AXPress`` of this very element and nothing in its place.
        *at*: the point the element was found at. Nothing is sent when another control is
        there by now. *alone*: nothing is pressed in its place.

        Tries a LADDER of actions rather than ``AXPress`` alone. A single press was
        the biggest avoidable refusal in the driver: ``AXPress`` returns
        ``-25206`` (action unsupported) on a disclosure triangle, a Finder row and
        many web controls, all of which answer ``AXConfirm`` or ``AXOpen`` — so the
        model was told "the click failed" for elements that were perfectly
        clickable, and its only remaining move was to guess coordinates.

        A RIGHT button takes a different ladder (``AXShowMenu`` only) and never
        falls back to a press: quietly turning "open the context menu" into
        "activate the control" would perform a different action than the model
        asked for, which is the same class of defect as
        :func:`keymap.parse_key` refusing an unknown modifier.

        The winning action is NAMED in the result, so a model that sees ``AXOpen``
        learns what this element responds to instead of re-deriving it next turn.

        A left click on a control that reports disabled right now is refused before
        any verb is tried (see :func:`_refuses_while_disabled`), and the refusal
        names the verb that would have gone first. When the last rung stops at a
        disabled enclosing control, the click returns the same refusal, naming the
        ``AXPress`` it held back. A right click is not refused, because
        ``AXShowMenu`` does not operate the control.

        Every action of the ladder, the enclosing-control press included, goes out
        under the pressed element's own messaging timeout
        (``macos_ffi.ax_perform_bounded``). One the classifier calls timed out was
        sent and may have landed (a press that opens a modal alert is answered only
        once the alert closes), so the ladder ends there with an ok result whose
        Effect reports ``timed_out``: no later rung, no enclosing control and no
        other route is tried, since each would send a second action to an app that
        may have taken the first. A ``-25204`` that came back sooner is the app's own
        refusal and keeps the failure.

        A single left click on a row or cell that offers no ``AXPress`` selects it
        instead, as a pointer click does, when :func:`ax_select_macos.routes` says so:
        the ladder's ``AXOpen`` would open a Finder row. :func:`ax_select_macos.select`
        hands it back to the ladder only when accessibility says the row cannot be
        selected or it is on a web page; it refuses a row that reports disabled right
        now through :func:`_reports_disabled`, as the ladder does. A double click still
        runs the ladder, which is how it opens the item.

        In a text or password field these clicks send ``AXPress`` or no action: most list
        ``AXConfirm`` in its place, which submits their text, as Return does. A left click
        gives a field that takes no press the app's focus (:func:`type_text_macos.click`),
        which refuses a password field.
        """
        if rec is None:
            return DriverResult(ok=False, text=REFUSAL_ACCESSIBILITY_NEEDS_INDEX)
        ladder = AX_MENU_LADDER if button == MOUSE_BUTTON_RIGHT else AX_PRESS_LADDER
        field = _in_a_field(rec, button)
        if field:
            ladder = (AX_PRESS_ACTION,)
        # What was judged for a fast run is one press of this very element.
        press_only = press_only or structured.guarded()
        if press_only:
            ladder = (AX_PRESS_ACTION,)
        with _for_a_press(app, rec, budget, button != MOUSE_BUTTON_RIGHT) as (
            element,
            page,
            unsure,
        ):
            if isinstance(element, DriverResult):
                return element
            if not press_only and ax_select_macos.routes(rec, button, count):
                selected = ax_select_macos.select(app, rec, element, disabled=_reports_disabled)
                if selected is not None:
                    return selected
            # ``advertised`` is what the element SAYS it supports. Preferred over
            # blind attempts so an unsupported action is skipped without a
            # round-trip — but an advertised action can still fail, so the result
            # code is what decides, not the advertisement.
            advertised = set(rec.actions or ())
            if page:
                # Chromium answers success for a press it drops, so only one the live
                # element lists is sent.
                advertised = chromium_page_macos.live_actions(app, element)
            first = _first_ladder_action(ladder, advertised)
            if _refuses_while_disabled(element, first):
                return disabled_target.refusal(app, rec, first)
            if at is not None and (another := point_hit_macos.confirm(app, at, element, rec)):
                return DriverResult(ok=False, text=another)
            last_action, last_err = ladder[0], macos_ffi.AX_ERR_ACTION_UNSUPPORTED
            for action in ladder:
                if (page or advertised) and action not in advertised:
                    continue
                served_call.check()
                structured.gate()  # asks the same again last, where a yes counts as sent
                err, timed_out = macos_ffi.ax_perform_bounded(element, action)
                if timed_out:
                    return _timed_out_press(app, _sent_text(rec.index, action))
                if err == macos_ffi.AX_ERR_SUCCESS:
                    text = _pressed_text(rec.index, action) + (
                        _DELIVERY_UNCONFIRMED if unsure else ""
                    )
                    return DriverResult(ok=True, text=text, app=app)
                last_action, last_err = action, err
                if err != macos_ffi.AX_ERR_ACTION_UNSUPPORTED:
                    # A REAL failure (a wedged app, a destroyed widget), not "wrong
                    # verb" — trying the next verb would report the wrong cause.
                    break
            else:
                # Nothing in the ladder was advertised at all: attempt the primary
                # verb anyway. Advertisement is unreliable on web content, where a
                # node can perform a press it never listed.
                if not page and not field and not any(a in advertised for a in ladder):
                    last_action = ladder[0]
                    served_call.check()
                    structured.gate()  # asks the same again last, where a yes counts as sent
                    last_err, timed_out = macos_ffi.ax_perform_bounded(element, last_action)
                    if timed_out:
                        return _timed_out_press(app, _sent_text(rec.index, last_action))
                    if last_err == macos_ffi.AX_ERR_SUCCESS:
                        return DriverResult(
                            ok=True, text=_pressed_text(rec.index, last_action), app=app
                        )
            # LAST rung: the element itself is unpressable, so try the container
            # that visually IS it. Web content renders a clickable row as a plain
            # text node inside a pressable ancestor, which leaves the whole row
            # dead to an element click while a coordinate click on it works fine —
            # and coordinates are exactly what this path exists to avoid.
            #
            # Only for a LEFT click, and only when the element carries a frame to
            # compare against: without geometry there is no way to tell the row
            # from the page, and pressing the page would activate something the
            # model never addressed. See :func:`_ancestor_press`.
            #
            # Not for a control that was judged alone: what is around it was not.
            unsupported = last_err in (
                macos_ffi.AX_ERR_ACTION_UNSUPPORTED,
                macos_ffi.AX_ERR_ATTRIBUTE_UNSUPPORTED,
            )
            focuses = field and (rec.secure or button == MOUSE_BUTTON_LEFT)
            if focuses and unsupported and not press_only:
                if (clicked := type_text_macos.click(app, rec, element)) is not None:
                    return clicked
            if press_only and unsupported:
                structured.not_known()
            elif button != MOUSE_BUTTON_RIGHT and unsupported and not alone:
                outcome = _ancestor_press(element, rec, page_of=app if page else None)
                if outcome == _ANCESTOR_PRESSED:
                    text = _ancestor_pressed_text(rec.index) + (
                        _DELIVERY_UNCONFIRMED if unsure else ""
                    )
                    return DriverResult(ok=True, text=text, app=app)
                if outcome == _ANCESTOR_TIMED_OUT:
                    return _timed_out_press(app, _ancestor_sent_text(rec.index))
                if outcome == _ANCESTOR_DISABLED:
                    # Not the generic failure: that reads as "wrong element" and
                    # sends the model on to a parent or to coordinates, while the
                    # control it meant is disabled and needs enabling first. Every
                    # verb tried on the element itself was unsupported, so nothing
                    # reached a control.
                    return disabled_target.refusal(app, rec, AX_PRESS_ACTION)
        if page and last_err == macos_ffi.AX_ERR_ACTION_UNSUPPORTED:
            return _page_takes_no_press(app, rec)
        return _action_failed(app, rec, last_action, last_err)

    def type_text(
        self,
        app: AppRef,
        rec: "ElementRec | None",
        text: str,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> DriverResult:
        focused = False
        shown = window_state_macos.Shown()

        def run() -> DriverResult:
            nonlocal focused
            # Unicode key events rather than a per-character keycode lookup: this
            # is layout-independent and can emit characters the US layout cannot
            # reach in one keystroke. Verified byte-identical round-trip.
            if rec is None:
                words, left_out = line_breaks.without_edges(
                    line_breaks.typed(text), line_breaks.WHY_LINES_UNKNOWN
                )
                type_text_macos.type_unaddressed(app, words)
                return DriverResult(
                    ok=True,
                    text=f"typed {len(words)} character(s) into the focused element"
                    f"{left_out}{line_breaks.as_characters(words)}",
                    app=app,
                )
            with (
                _addressed(app, rec, budget) as element,
                # Once the live element is known to be the one that was named, and before a
                # window is shown: this can refuse.
                nullcontext(
                    _Keys("", "")
                    if isinstance(element, DriverResult)
                    else _to_type(app, rec, element, line_breaks.typed(text))
                ) as keys,
                window_state_macos.as_it_was(app, shown, show=_keys_need_screen(app, rec, element)),
            ):
                if isinstance(element, DriverResult):
                    return element
                words = keys.words
                counted = line_breaks.counted(text, words)
                # A web page is typed into without the window, unless another window of its
                # app has the keys, or its window just came out of the Dock and takes no
                # keys before it is the key window (measured).
                borrow = (
                    type_text_macos.is_native(element)
                    or _keys_need_screen(app, rec, element)
                    or not other_space_macos.has_keys(app)
                )
                seen = type_text_macos.look(app, element, words, budget) if borrow else None
                # Focus the addressed element first, so the keystrokes land
                # where the model aimed rather than wherever the target app
                # last had focus.
                structured.gate(acts=False)
                with type_text_macos.aimed(app, element, borrow=borrow) as aim:
                    # REFUSE on a focus failure — do not fall through to app-scoped
                    # input. ``policy.check_input_target`` cleared the element the model
                    # ADDRESSED (that is where ``ElementRec.secure`` comes from), so if
                    # focus did not move, ``post_text`` delivers to whatever the app
                    # already had focused — which can be the password field the check
                    # just refused to write into. Typing blind past a failed aim is the
                    # one case where "best effort" defeats the secure-field floor.
                    if aim.err != macos_ffi.AX_ERR_SUCCESS:
                        return _focus_failed(app, rec, aim.err)
                    focused = aim.wrote
                    # Inside both blocks: the element stays live for the reading.
                    try:
                        if keys.page:
                            note = web_text_macos.put(app, rec, element, words, aim.borrowed)
                            sent = len(words)
                        else:
                            sent, note = type_text_macos.type_into(
                                app, words, seen, aim.borrowed, soft_breaks=keys.soft
                            )
                    except ComputerUseError as cut:
                        if counted:
                            raise ComputerUseError(f"{cut} {counted}.") from cut
                        raise
            if counted and sent < len(words):
                note += f". {counted}"
            return DriverResult(
                ok=True,
                text=f"typed {sent} character(s) into element {rec.index}{keys.said}{note}",
                app=app,
            )

        result = _noted(_guarded("type_text", lambda: type_text_macos.in_turn(run)), shown)
        # ``AXFocused`` in a background app moves only that app's own focus. In the
        # frontmost app it moves the operator's caret, and nothing moves it back. Read
        # after the post, so an app that came forward meanwhile counts, and for a
        # refusal that came after the focus write as well as for a success. An
        # unreadable answer stays ``None``, a possible take the service says as one.
        return replace(result, took_focus=focused and apps_macos.is_frontmost(app.pid))

    def press_key(
        self,
        app: AppRef,
        rec: "ElementRec | None",
        key: str,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> DriverResult:
        focused = False
        command = False
        probed = False
        front: "bool | None" = None
        shown = window_state_macos.Shown()

        def shortcut(keycode: int, flags: int, item: menu_bar_macos.MenuItem) -> DriverResult:
            nonlocal focused, probed

            def refused(why: str) -> DriverResult:
                return DriverResult(False, menu_bar_macos.refusal(app, key, item, front, why))

            if why := menu_bar_macos.why_not(item, key, flags):
                return refused(why)
            at = _addressed(app, rec, budget) if rec is not None else nullcontext(None)
            # A minimized window takes no keys, and none can be borrowed for it.
            up = app.off_screen == OFF_MINIMIZED
            with (
                at as element,
                window_state_macos.as_it_was(
                    app, shown, show=up and not isinstance(element, DriverResult)
                ),
            ):
                if isinstance(element, DriverResult):
                    return element
                with type_text_macos.aimed(app, element, borrow=True, or_nothing=True) as aim:
                    if not aim.borrowed:
                        return refused(menu_bar_macos.WHY_NO_WINDOW)
                    if rec is not None and aim.err != macos_ffi.AX_ERR_SUCCESS:
                        return _focus_failed(app, rec, aim.err)
                    focused = aim.wrote
                    # That probe chose the route. Whose focus was written is asked again below.
                    probed = not focused
                    type_text_macos.press(app, keycode, flags, key, borrowed=True)
            return DriverResult(ok=True, text=_shortcut_text(app, key, item.label), app=app)

        if rec is not None and what_changed.picks(key, rec):
            # What the key is for, and a press reaches the item whichever app is in front.
            press = partial(self._click_accessibility, app, rec, budget=budget, press_only=True)
            act = partial(_in_place, "press_key", app, press)
            picked = _guarded("press_key", lambda: type_text_macos.in_turn(act))
            if picked.ok:
                return replace(picked, text=f"{picked.text}, as {key} does in an open menu")
            if not picked.unsupported:
                return picked
            # It takes no press, so nothing was done, and it gets the key.

        def run() -> DriverResult:
            nonlocal focused, command, probed, front
            # An unknown key or modifier raises KeyParseError, which ``_guarded`` turns
            # into a refusal: dropping it would send a DIFFERENT keystroke. A character
            # key goes on the key that types it on the current layout, and refuses here,
            # before anything is read or sent, when the layout cannot say which key.
            table = macos_keyboard_layout.table_for(key)
            keycode, flags = macos_keyboard_layout.parse_key(key, table)
            if flags & keymap.FLAG_COMMAND:
                # A Cmd chord reads the frontmost probe before anything is sent, since
                # the answer chooses its route: one that is a menu shortcut of a
                # background native app goes into the window the call names.
                front, probed = apps_macos.is_frontmost(app.pid), True
                item = menu_bar_macos.background_item(app, keycode, flags, front, table)
                if item is not None:
                    return shortcut(keycode, flags, item)
            if rec is not None:
                # Focus the addressed element first, same as ``type_text``, and
                # best-effort for the same reason.
                with (
                    _addressed(app, rec, budget) as element,
                    window_state_macos.as_it_was(
                        app, shown, show=_keys_need_screen(app, rec, element)
                    ),
                ):
                    if isinstance(element, DriverResult):
                        return element
                    borrow = (
                        (type_text_macos.borrows(key, flags) and type_text_macos.is_native(element))
                        or _keys_need_screen(app, rec, element)
                        or not other_space_macos.has_keys(app)
                    )
                    with type_text_macos.aimed(app, element, borrow=borrow) as aim:
                        # Same hole, same fix, the other keyboard verb — a keystroke
                        # delivered to a focus the model did not address can reach the
                        # secure field the policy check just cleared us away from.
                        if aim.err != macos_ffi.AX_ERR_SUCCESS:
                            return _focus_failed(app, rec, aim.err)
                        focused = aim.wrote
                        type_text_macos.press(app, keycode, flags, key, aim.borrowed)
            else:
                type_text_macos.press(app, keycode, flags, key, borrowed=False)
            command = bool(flags & keymap.FLAG_COMMAND)
            return DriverResult(ok=True, text=f"sent {key}", app=app)

        result = _noted(_guarded("press_key", lambda: type_text_macos.in_turn(run)), shown)
        # One probe answers both questions below, so a reply can never say the app is
        # in the background and that the key took the user's focus. A Cmd chord asked
        # it before the post; any other key, and a menu shortcut that wrote the
        # focus of an app behind, asks it after the post, as in
        # ``type_text``, and a refusal after the focus write asks it too. A plain key
        # with no element asks neither, so the app it just reached is not read while it
        # may still be busy with that key.
        if not probed and focused:
            front = apps_macos.is_frontmost(app.pid)
        frontmost = (command or focused) and front
        # macOS hands a Cmd shortcut to the frontmost app's menu bar and key window,
        # so one posted to a background app may do nothing. A chord that is none of the
        # app's menu shortcuts, or one to a browser or an Electron app, is still sent,
        # since some apps do act on it, and the reply says so, for an unreadable
        # answer (``None``) too. ``command`` is set only once the key was posted, so a
        # refusal never carries the caveat.
        if command and not frontmost:
            result = replace(result, text=result.text + _background_shortcut_note(app, frontmost))
        return replace(result, took_focus=focused and frontmost)

    def set_value(
        self,
        app: AppRef,
        rec: ElementRec,
        value: str,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> DriverResult:
        def run() -> DriverResult:
            with _addressed(app, rec, budget) as element:
                if isinstance(element, DriverResult):
                    return element
                # Written and read back through the same live element, inside this
                # scope; see ``set_value_macos`` for what is read and when.
                written = set_value_macos.write(
                    element, value, unchanged=lambda: _holds_what_was_read(element, rec)
                )
            if written is None:
                return lookup_drift.refused(rec.index, rec)
            err, fact = written
            if err != macos_ffi.AX_ERR_SUCCESS:
                return _action_failed(app, rec, f"set {AX_VALUE}", err)
            if effect.write_not_applied(fact):
                # Still the old value after the rereads: the write did nothing, and an
                # ok here would have the model build on a value that is not there.
                return DriverResult(
                    ok=False, text=effect.ERR_WRITE_NOT_APPLIED.format(index=rec.index), app=app
                )
            return DriverResult(ok=True, text=f"set element {rec.index}", app=app, effect=fact)

        return _in_place("set_value", app, run)

    def scroll(
        self,
        app: AppRef,
        rec: ElementRec,
        direction: str,
        pages: float,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> DriverResult:
        def run() -> DriverResult:
            action = _SCROLL_ACTIONS.get(direction)
            if action is None:
                return DriverResult(ok=False, text=f"unknown scroll direction '{direction}'")
            whole_pages = max(_MIN_WHEEL_PAGES, int(round(pages)))
            with _addressed(app, rec, budget) as element:
                if isinstance(element, DriverResult):
                    return element
                # The scroll bar is found and read before anything is sent: an AX
                # scroll action the app refuses can still move the view (a real
                # AXScrollArea answered AXScrollDownByPage with -25205 and reset
                # itself to the top), so the page-area route compares against where
                # this call started, not where the refusal left the bar.
                bar = _scroll_bar_for(element, direction)
                try:
                    start = None if bar is None else _scroll_bar_position(bar)
                    # Try the AX action first: it is element-scoped. But NEVER trust
                    # the advertised action list: a real AXScrollArea listed
                    # ``AXScrollDownByPage`` and then returned
                    # ``kAXErrorActionUnsupported`` when asked to perform it. So the
                    # advertised list is not even consulted; we just try and check.
                    err = macos_ffi.AX_ERR_SUCCESS
                    accepted = 0
                    for _ in range(whole_pages):
                        if served_call.ends_after(accepted):
                            break
                        err = macos_ffi.ax_perform(element, action)
                        if err != macos_ffi.AX_ERR_SUCCESS:
                            break
                        accepted += 1
                    if accepted:
                        # No fact: the app accepted the action, and nothing is read
                        # back to show whether the view moved. A page it refused after
                        # taking one ends the scroll here: the scroll bar would be read
                        # from wherever the accepted pages left it, so its readback
                        # could not say what this call did, and pressing on would
                        # scroll more pages than were asked for.
                        count = (
                            str(whole_pages)
                            if accepted == whole_pages
                            else f"{accepted} of {whole_pages}"
                        )
                        return DriverResult(
                            ok=True,
                            text=f"scrolled element {rec.index} {direction} {count} page(s)",
                            app=app,
                        )
                    paged = (
                        None
                        if bar is None
                        else _scroll_by_page_area(app, rec, bar, direction, whole_pages, start)
                    )
                finally:
                    macos_ffi.release_all([bar])
                if paged is not None:
                    return paged
                # Read while the element is still live: the wheel fallback needs a
                # point to aim at, and the element is released when this scope ends.
                frame = None if app.off_screen else macos_ffi.ax_frame(element)

            # Last resort: a synthesized wheel event, posted to the target pid with
            # the private event source and aimed at the element's centre. The app
            # routes a wheel event to the view under its location, and an unaimed
            # event carries the operator's pointer position, so it would land on
            # whatever the pointer is over. With no on-screen frame there is nothing
            # to aim at, so refuse instead of posting a scroll that cannot reach the
            # element. Even aimed, an app may drop the event (TextEdit does while
            # its window is not under the pointer), and nothing reads back whether
            # it did, so this route reports no fact.
            if frame is None:
                return DriverResult(
                    ok=False,
                    text=(
                        f"could not scroll element {rec.index}: the accessibility action "
                        f"was refused with error {err}, and the element has no on-screen "
                        "position to aim a wheel event at. Try computer_press_key with "
                        "pagedown or end on an element of that window."
                    ),
                    app=app,
                )
            # The wheel event is in LINE units — ``CGScrollEventUnit`` has only
            # ``Pixel`` and ``Line``, no page unit — so a requested PAGE has to be
            # expressed as a line count. Sending the raw page number scrolled one
            # single line and reported "scrolled 1 page(s)", which is the kind of
            # silent no-op that makes an agent loop.
            left, top, width, height = frame
            served_call.check()
            if app.named:
                # The app gives the event to its own topmost window there.
                at = [(left + width / 2, top + height / 2)]
                if point_refusals_macos.outside_target_window(
                    app, self.window_bounds(app), at, "wheel"
                ) or point_refusals_macos.under_own_window(app, at, "wheel"):
                    return DriverResult(
                        ok=False,
                        text=(
                            f"could not scroll element {rec.index}: the accessibility action was "
                            f"refused with error {err}, and it is not certain that a wheel event "
                            f"reaches '{app.named}' there and no other window, so it was not sent. "
                            "Try computer_press_key with pagedown or end on an element of it."
                        ),
                        app=app,
                    )
            delta_y, delta_x = _SCROLL_DELTAS[direction]
            lines = whole_pages * macos_ffi.CG_SCROLL_LINES_PER_PAGE
            served_call.check_over()
            macos_ffi.post_scroll(
                app.pid, delta_y * lines, delta_x * lines, at=(left + width / 2, top + height / 2)
            )
            # Not "scrolled": nothing reports whether the app acted on the event, and
            # a model told it scrolled will describe a view it never checked.
            return DriverResult(
                ok=True,
                text=(
                    f"sent a {direction} wheel scroll of {whole_pages} page(s) to element "
                    f"{rec.index} of '{app.name}' (the accessibility action was refused "
                    f"with error {err})"
                ),
                app=app,
            )

        return _in_place("scroll", app, run)

    def perform_action(
        self,
        app: AppRef,
        rec: ElementRec,
        action: str,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> DriverResult:
        def run() -> DriverResult:
            press = action == AX_PRESS_ACTION
            with _for_a_press(app, rec, budget, press) as (element, page, unsure):
                if isinstance(element, DriverResult):
                    return element
                if _refuses_while_disabled(element, action):
                    return disabled_target.refusal(app, rec, action)
                if page and not chromium_page_macos.lists_press(app, element):
                    return _page_takes_no_press(app, rec)
                served_call.check()
                err = macos_ffi.ax_perform(element, action)
            if err != macos_ffi.AX_ERR_SUCCESS:
                return _action_failed(app, rec, action, err)
            text = f"performed {action} on element {rec.index}"
            return DriverResult(
                ok=True, text=text + (_DELIVERY_UNCONFIRMED if unsure else ""), app=app
            )

        return _in_place("perform_action", app, run)

    def close(self) -> None:
        """Release the FFI handles, the event source and the identity cache.

        Safe to call repeatedly. Called by ``reset_shared_backend``, which is also
        what drops the snapshot index — element indices from one driver's walk are
        meaningless against another's.
        """
        try:
            apps_macos.reset_identity_cache()
        except Exception:
            logger.debug("identity cache reset failed", exc_info=True)
        try:
            macos_ffi.reset_frameworks()
        except Exception:
            logger.debug("framework reset failed", exc_info=True)


def _in_a_field(rec: "ElementRec | None", button: str) -> bool:
    """Is it a left or middle click in a text or password field?"""
    if rec is None or button == MOUSE_BUTTON_RIGHT:
        return False
    return rec.secure or rec.role in AX_TEXT_ROLES


def _keys_need_screen(app: AppRef, rec: ElementRec, element: object) -> bool:
    """Would keys for *element* be lost while *app*'s window is off the screen?

    To a minimized window they always are. A hidden app takes them into a text field and
    into a page, and not into something it draws itself, a slide say. Never for an element
    that was not found, so that a refused call shows nothing.
    """
    if not app.off_screen or isinstance(element, DriverResult):
        return False
    drawn = rec.role not in AX_TEXT_ROLES and type_text_macos.is_native(element)
    return app.off_screen == OFF_MINIMIZED or drawn


def _noted(result: DriverResult, shown: "window_state_macos.Shown") -> DriverResult:
    return replace(result, text=result.text + shown.note) if shown.note else result


def _in_place(
    label: str, app: AppRef, act: "Callable[[], DriverResult]", *, at_point: bool = False
) -> DriverResult:
    """Run *act* and leave a hidden or minimized window as it was, saying what was done.

    A gesture *at_point* arrives only on the screen, so the window is shown for it.
    """
    shown = window_state_macos.Shown()

    def run() -> DriverResult:
        with window_state_macos.as_it_was(app, shown, show=at_point, at_point=at_point):
            return act()

    return _noted(_guarded(label, run), shown)


def _at_point(
    app: AppRef,
    method: str,
    verb: str,
    act: "Callable[[], DriverResult]",
    points: "Sequence[tuple[float, float]]",
) -> DriverResult:
    """:func:`_in_place` for a gesture at *points*.

    An app that takes no such gesture, and a point outside its window, are refused before
    the window is shown for one. *act* asks again once it is.
    """
    if app.off_screen:
        refused = pointer_toolkit_macos.refusal(app.name, app.pid, method, verb)
        refused = refused or point_refusals_macos.outside_target_window(
            app, window_state_macos.frame(app), points, method
        )
        if refused:
            return DriverResult(ok=False, text=refused)
    return _in_place(verb, app, act, at_point=True)


@contextmanager
def _addressed(
    app: AppRef, rec: ElementRec, budget: "SnapshotRequest | None"
) -> "Iterator[object | DriverResult]":
    """Yield the live element at ``rec.index``, or the drift refusal; always releases it.

    Re-resolves on every call rather than caching a handle across tool calls: a
    stored ``AXUIElement`` may point at a widget the target app has since
    destroyed, and acting on it is a use-after-free in another process's address
    space rather than a Python error.

    A context manager because the resolution creates several CoreFoundation
    references (the application element, the window, the element itself) and every
    one is a Create-Rule +1 that must be released — skipping them measured at
    ~400KB of permanent growth per walk. ``snapshot_macos.resolve_element`` owns
    that bookkeeping; this wrapper adds the drift check.

    *budget* is the walk the model's snapshot used, so the lookup numbers the tree
    the way the model was shown it (see ``snapshot_macos.resolve_element``).

    **This is the drift check** for this backend (``lookup_checks_drift``): the
    service makes no walk of its own. Before the caller acts, ``render.fingerprint``
    of the record found at the index must equal the addressed one's. When it does
    not, or no element is found there, the caller gets ``lookup_drift.refused``
    (``isinstance(element, DriverResult)``) and returns it, having performed
    nothing; the service turns it into the drift refusal and drops the snapshot. A
    lookup that met a read the app did not answer raises the not-responding refusal
    instead (``snapshot_macos.resolve_element``), and the snapshot is kept. The
    fingerprint cannot tell two identical controls apart, which is why the
    numbering has to match in the first place.
    """
    with snapshot_macos.resolve_element(app, rec, budget) as (element, found):
        if element is None or found is None:
            yield lookup_drift.refused(rec.index, None)
            return
        same = render.fingerprint(found) == render.fingerprint(rec)
        if same and not rec.title.strip() and (rec.described or what_changed.is_menu_item(rec)):
            # An icon button is known by its description alone, so that is its title, and an
            # item of a page's list by its value. It is read for itself: a field that was
            # filled in shows its text instead.
            attribute = snapshot_macos.AX_DESCRIPTION if rec.described else AX_VALUE
            text = macos_ffi.ax_str(element, attribute)
            if macos_ffi.ax_read_timed_out():
                raise stuck_windows.not_responding(app.bundle_id or app.name)
            same = credential_fields.text_key(text) == render.known_by(rec)[1]
        if not same:
            yield lookup_drift.refused(rec.index, found)
            return
        # A fast run tells it itself (:func:`structured.gate`).
        flipped = rec.on is not found.on  # to and from "in between" too
        if flipped and served_call.current().waits and not structured.guarded():
            yield lookup_drift.refused(rec.index, found)
            return
        aim = structured.Aimed(
            rec,
            lambda: snapshot_macos.read_again(element, found),
            lambda: snapshot_macos.holds_focus(app, element),
        )
        with structured.aimed(aim):
            yield element


def _holds_what_was_read(element: object, rec: ElementRec) -> bool:
    """Whether *element*, a text field or the cell of a sheet, still holds the text of *rec*,
    which a write replaces as a whole. Asked for a call that can have waited for the person: they
    can have typed there since. A description in the place of a value is no text of theirs, and
    neither is the number of a slider. Any other number, as of a cell, must be the one that was
    read, and what is neither text nor number cannot be told."""
    if not served_call.current().waits:
        return True
    now = snapshot_macos.read_again(element, rec)
    if now.secure or (now.role, now.subrole) != (rec.role, rec.subrole):
        return False  # one that shows a password can hide it again
    held = web_text_macos.whole_text(element)  # last, and no answer is not an empty field
    if held is None:
        if rec.value and not rec.described:
            return False
        with macos_ffi.ax_owned_attr(element, AX_VALUE) as (raw, err):
            if err == macos_ffi.AX_ERR_ATTRIBUTE_UNSUPPORTED:  # the write says that it cannot
                return rec.short_role not in structured.FIELD_ROLES
            if err != macos_ffi.AX_ERR_SUCCESS:
                return False
            if what_changed.holds_no_text(rec):
                return not macos_ffi.cf_is(raw, macos_ffi.type_ids().string)
            number = macos_ffi.cf_number_double(raw)
            return number is not None and number == rec.number
    read = "" if rec.described else render.known_by(rec)[1]
    return rec.number is None and credential_fields.text_key(held) == read


@contextmanager
def _for_a_press(
    app: AppRef, rec: ElementRec, budget: "SnapshotRequest | None", press: bool
) -> "Iterator[tuple[object | DriverResult, bool, bool]]":
    """:func:`_addressed` for a press: the element, is it on a Chromium page, is it unsure.

    A page that takes no press yet is made to take one (:mod:`chromium_page_macos`), which
    lasts seconds. Then the element is looked up again, and it must be the same one: rows
    of a list look alike, and the page can take one out meanwhile. Unsure means that the
    app never confirmed it. Without *press* both answers are False.
    """
    held: list[object] = []
    try:
        if press:
            with _addressed(app, rec, budget) as element:
                state = _page_state(app, rec, element)
                if not state.asleep:
                    yield state.element, state.page, state.unsure
                    return
                held.append(macos_ffi.retain(element))
                if app.off_screen:
                    # The switch takes hold of a page only while it is drawn.
                    window_state_macos.show_now(app)
                chromium_page_macos.ready(app, element)
        with _addressed(app, rec, budget) as element:
            if not press:
                yield element, False, False
                return
            state = _page_state(app, rec, element)
            if isinstance(state.element, DriverResult) or macos_ffi.same_element(
                state.element, held[0]
            ):
                yield state.element, state.page, state.unsure
            else:
                yield lookup_drift.refused(rec.index, None), False, False
    finally:
        if held:
            macos_ffi.release_all(held)


class _PageState(NamedTuple):
    """An element looked up for a press, or the refusal in its place."""

    element: "object | DriverResult"
    #: It is on a page that Chromium draws.
    page: bool = False
    #: That page does not confirm that it takes a press.
    unsure: bool = False
    #: It would take one after a switch. Never for a disabled control, which is refused.
    asleep: bool = False


def _page_state(app: AppRef, rec: ElementRec, element: "object | DriverResult") -> _PageState:
    """What a press on *element* has to know of its page."""
    if isinstance(element, DriverResult):
        return _PageState(element)
    page = chromium_page_macos.is_page_element(app, element)
    if page is None:
        return _PageState(lookup_drift.refused(rec.index, None))
    if not page:
        return _PageState(element)
    disabled = _reports_disabled(element)
    if app.other_space and not disabled and not chromium_page_macos.takes_presses(app, element):
        if chromium_page_macos.needs_switch(app, element):
            chromium_page_macos.switch_on(app)
        return _PageState(_page_never_drawn(app, rec))
    if disabled or not chromium_page_macos.needs_switch(app, element):
        unsure = not chromium_page_macos.takes_presses(app, element)
        return _PageState(element, page=True, unsure=unsure)
    return _PageState(element, page=True, unsure=True, asleep=True)


#: What :func:`_ancestor_press` did: pressed an enclosing control, sent the press and
#: got no answer before its timeout, or stopped at one that reports disabled. ``None``
#: means it found nothing it could press.
_ANCESTOR_PRESSED = "pressed"
_ANCESTOR_TIMED_OUT = "timed_out"
_ANCESTOR_DISABLED = "disabled"


def _ancestor_press(
    element: object, rec: ElementRec, *, page_of: "AppRef | None" = None
) -> "str | None":
    """Press the nearest ancestor that plausibly IS the control *rec* names.

    The last rung of the click ladder, and the one that recovers web content. A
    clickable row in a WebArea is frequently a plain ``AXStaticText`` inside a
    pressable wrapper: the text node advertises no actions and refuses every verb,
    so an element click reports failure for a row a human clicks without thinking —
    and the model's only remaining move is to guess coordinates, which is what this
    whole path exists to avoid.

    **Two guards, because an unguarded version is a wrong-click generator.**

    * *Bounded hops* (:data:`MAX_ANCESTOR_PRESS_HOPS`). Walking to the top would
      eventually find something pressable — the page, the window — and press it.
    * *Bounded area* (:data:`MAX_ANCESTOR_AREA_RATIO`). The real signal that an
      ancestor is "the same control" is that it is roughly the same SIZE. A row
      wrapping a text node is a small multiple of its area; a scroll area or page
      body is orders of magnitude larger. Without the target's own frame there is
      nothing to compare against, so the fallback declines rather than guessing.

    It also stops at any ancestor it climbs through that reports disabled
    (:func:`_refuses_while_disabled`), including one with no frame that it would
    otherwise climb past: that ancestor encloses the control the model meant, a press
    on it would be ignored, and a press further up would act past it. That stop
    returns :data:`_ANCESTOR_DISABLED`, which is distinct from ``None`` (nothing
    pressable), so the caller can tell the model the control is disabled.

    A press that runs out its messaging timeout stops the climb too, with
    :data:`_ANCESTOR_TIMED_OUT`: that ancestor may have taken it, so pressing the next
    one up could act twice.

    Only ``AXPress`` is attempted, not the full ladder: ``AXOpen`` on a container
    can mean something quite different from activating the row inside it
    (open the folder vs. select the file), and this rung is already a heuristic —
    stacking a second one on top of it widens the blast radius for no clear gain.

    With *page_of* an ancestor that does not list the press is climbed past: a Chromium
    page answers success for one it drops (:mod:`chromium_page_macos`).

    Every ancestor reference is released, including on the success path.
    """
    if rec.frame is None:
        return None
    target_area = _area(rec.frame)
    if target_area <= 0:
        # A zero-area target makes the ratio test meaningless (everything is
        # infinitely larger), so there is no way to bound the walk. Decline.
        return None
    current = element
    owned: list = []
    try:
        for _ in range(MAX_ANCESTOR_PRESS_HOPS):
            parent = macos_ffi.ax_parent(current)
            if parent is None:
                return None
            owned.append(parent)
            current = parent
            frame = macos_ffi.ax_frame(parent)
            if frame is not None and _area(frame) > target_area * MAX_ANCESTOR_AREA_RATIO:
                # Too big to be the control the model addressed, and every further
                # ancestor is bigger still: stop, do not keep climbing.
                return None
            if _refuses_while_disabled(parent, AX_PRESS_ACTION):
                # Checked on every ancestor the rung climbs through, framed or not:
                # a disabled one encloses the control the model meant, so neither it
                # nor a larger container further up is pressed.
                return _ANCESTOR_DISABLED
            if frame is None:
                # No geometry to judge by: keep climbing rather than pressing
                # blind. A wrapper with no frame is common in web content and its
                # own parent may well have one.
                continue
            if page_of is not None and not chromium_page_macos.lists_press(page_of, parent):
                continue
            served_call.check()
            err, timed_out = macos_ffi.ax_perform_bounded(parent, AX_PRESS_ACTION)
            if timed_out:
                return _ANCESTOR_TIMED_OUT
            if err == macos_ffi.AX_ERR_SUCCESS:
                return _ANCESTOR_PRESSED
        return None
    finally:
        macos_ffi.release_all(owned)


def _first_ladder_action(ladder: "tuple[str, ...]", advertised: "set[str]") -> str:
    """The verb the click ladder sends first: the first one *advertised*, else the primary.

    Mirrors the ladder's own order in :meth:`MacOSBackend._click_accessibility`, where
    an empty advertisement, or one that lists no verb of the ladder, sends the primary
    verb blind. The disabled refusal names this verb, so it says what was held back.
    """
    return next((a for a in ladder if not advertised or a in advertised), ladder[0])


def _refuses_while_disabled(element: object, action: str) -> bool:
    """True when *action* operates the control and the live *element* reports disabled.

    Only the actions in :data:`AX_ENABLED_GOVERNED_ACTIONS` are refused: a disabled
    control ignores those while AX answers success. Any other action is performed,
    because the control's enabled state does not govern it (a disabled web button
    still scrolls into view), and the membership test comes first so such an action
    costs no extra AX read.
    """
    return action in AX_ENABLED_GOVERNED_ACTIONS and _reports_disabled(element)


def _reports_disabled(element: object) -> bool:
    """True only when the live *element* answers ``AXEnabled`` with an explicit false.

    Read on the live element right before the action, never taken from
    ``ElementRec.enabled``: the walk's value can be stale either way, and a stale false
    would refuse a control that has since turned enabled. Missing and unreadable both
    read as enabled, as the walk renders them. Many elements carry no ``AXEnabled``
    (a window answers -25205), so refusing on anything but a false would refuse
    controls that work.
    """
    return macos_ffi.ax_bool_opt(element, AX_ENABLED) is False


def _area(frame: tuple[float, float, float, float]) -> float:
    """Area of a ``(x, y, width, height)`` rect, clamped at 0.

    Clamped because AX occasionally reports a negative dimension for an off-screen
    or collapsed element, and a negative area would compare as "smaller than
    everything" and wave the ancestor guard through.
    """
    return max(0.0, frame[2]) * max(0.0, frame[3])


def _unusable(who: LaunchIdentity, said: str) -> "str | None":
    return said.format(app=who.display) if apps_macos.runs_unusable(who) else None


def _running_app(who: LaunchIdentity) -> "AppRef | None":
    """The app with a window, here or on another Space, that a launch resolved to *who*.

    A NON-raising counterpart to ``apps_macos.resolve_app`` for the launch verb's two
    questions — "is it already running?" before launching, and "has it appeared yet?"
    while polling. Both are ordinary-negative: not-running is the case a launch exists
    to fix, so an exception would make the normal path the error path. An enumeration
    failure is a miss too, and the poll's timeout bounds it.

    A miss is looked for once more: the list reads the windows on the screen and those
    elsewhere one after the other, and one that changes its desktop between the two is in
    neither. Without that an app that runs would be launched again.
    """
    for _ in range(2):
        try:
            for app in apps_macos.list_apps():
                if apps_macos.is_launched(who, app.name, app.bundle_id):
                    return app
        except Exception:
            logger.debug("app lookup failed while matching %r", who.display, exc_info=True)
    return None


def _scroll_by_page_area(
    app: AppRef,
    rec: ElementRec,
    bar: object,
    direction: str,
    pages: int,
    start: "float | None",
) -> "DriverResult | None":
    """Scroll by pressing *bar*'s page area, or ``None`` to fall through.

    Pressing a page area is the accessibility form of clicking the scroll bar's
    track, so it is scoped to this scroll bar and needs no pointer position. The
    bar's own position (``AXValue``, 0.0 to 1.0) is read before and after, which
    makes this the one scroll route with evidence, carried as its ``EffectFact``: a
    position that moved toward the requested end is matched, one already at that end
    is unchanged (nothing is pressed), and a bar that reports no position, or one that
    moved the other way (no further page is pressed then), is inconclusive. A press
    that leaves a readable position where it was falls through to the wheel event
    instead of reporting success. ``None`` means this route does not apply
    (no page area, no press accepted, or nothing moved).

    *start* is the position the caller read before it tried the accessibility scroll
    action. When the bar reads something else here, the refused action moved the view
    itself, so the presses start from wherever it left the bar: the fact is then
    inconclusive whatever the presses do, the text gives all three positions, and the
    bar is not called already at its end. *bar* is the caller's, which releases it.
    """
    end = _SCROLL_ENDS[direction]
    if _reports_disabled(bar):
        return DriverResult(
            ok=False,
            text=(
                f"element {rec.index} cannot scroll {direction}: its scroll bar is "
                "disabled, which means the content already fits."
            ),
            app=app,
        )
    before = _scroll_bar_position(bar)
    shifted = before != start
    if not shifted and before is not None and _at_scroll_end(before, direction):
        return DriverResult(
            ok=True,
            text=f"element {rec.index} is already at the {end}",
            app=app,
            effect=_SCROLL_BAR_AT_END,
        )
    area = _page_area(bar, direction)
    if area is None:
        return None
    pressed = 0
    position = before
    try:
        for _ in range(pages):
            if served_call.ends_after(pressed):
                break
            if macos_ffi.ax_perform(area, AX_PRESS_ACTION) != macos_ffi.AX_ERR_SUCCESS:
                break
            previous = position
            position = _settled_scroll_bar_position(bar, previous)
            if position is None:
                # Unreadable after the press: it may have moved, so it counts,
                # and the fact says the position could not be read.
                pressed += 1
                break
            if position == previous:
                break
            pressed += 1
            if _at_scroll_end(position, direction):
                break
            if previous is not None and not _toward_end(previous, position, direction):
                break
    finally:
        macos_ffi.release_all([area])
    if pressed == 0:
        return None
    if shifted:
        return DriverResult(
            ok=True,
            text=(
                f"pressed the {direction} page area of element {rec.index}'s scroll bar "
                f"{pressed} time(s) after the refused accessibility action had changed its "
                f"scroll position ({_percent(start)} before that action, "
                f"{_percent(before)} after it, {_percent(position)} after the presses)"
            ),
            app=app,
            effect=_SCROLL_BAR_UNREAD,
        )
    if before is None or position is None:
        return DriverResult(
            ok=True,
            text=(
                f"pressed the {direction} page area of element {rec.index}'s scroll bar "
                f"{pressed} time(s)"
            ),
            app=app,
            effect=_SCROLL_BAR_UNREAD,
        )
    if position == before:
        return None
    if not _toward_end(before, position, direction):
        return DriverResult(
            ok=True,
            text=(
                f"pressed the {direction} page area of element {rec.index}'s scroll bar "
                f"{pressed} time(s), and its scroll position went the other way "
                f"({before:.0%} -> {position:.0%})"
            ),
            app=app,
            effect=_SCROLL_BAR_UNREAD,
        )
    reached = f", reaching the {end}" if _at_scroll_end(position, direction) else ""
    return DriverResult(
        ok=True,
        text=(
            f"scrolled element {rec.index} {direction} {pressed} of {pages} page(s) with "
            f"its scroll bar{reached} (scroll position {before:.0%} -> {position:.0%})"
        ),
        app=app,
        effect=_SCROLL_BAR_MOVED,
    )


def _percent(position: "float | None") -> str:
    """*position* as the scroll text gives it: a whole percentage, or ``unknown``."""
    return "unknown" if position is None else f"{position:.0%}"


def _scroll_bar_for(element: object, direction: str) -> object:
    """The scroll bar for *direction*'s axis as a RETAINED reference, or ``None``.

    The addressed element itself when it is that scroll bar, otherwise the bar its
    nearest scroll area (itself or up to :data:`_SCROLL_BAR_SEARCH_HOPS` ancestors)
    names. The caller releases the result. A bar read from a scroll area gets its
    messaging timeout before its first read (:func:`macos_ffi.ax_bound`); the addressed
    element came out of the walk and already has one.
    """
    if macos_ffi.ax_str(element, "AXRole") == "AXScrollBar":
        if macos_ffi.ax_str(element, "AXOrientation") == _SCROLL_BAR_ORIENTATIONS[direction]:
            return macos_ffi.retain(element)
        return None
    attr = _SCROLL_BAR_ATTRS[direction]
    current = macos_ffi.retain(element)
    try:
        for _ in range(_SCROLL_BAR_SEARCH_HOPS + 1):
            with macos_ffi.ax_owned_attr(current, attr) as (value, err):
                if (
                    err == macos_ffi.AX_ERR_SUCCESS
                    and value is not None
                    and macos_ffi.cf_is(value, macos_ffi.type_ids().ax_element)
                ):
                    return macos_ffi.ax_bound(macos_ffi.retain(value))
            parent = macos_ffi.ax_parent(current)
            macos_ffi.release_all([current])
            current = parent
            if current is None:
                return None
        return None
    finally:
        macos_ffi.release_all([current])


def _scroll_bar_position(bar: object) -> "float | None":
    """The scroll bar's position, 0.0 (start) to 1.0 (end), or ``None`` if unread."""
    with macos_ffi.ax_owned_attr(bar, AX_VALUE) as (value, err):
        if err != macos_ffi.AX_ERR_SUCCESS or value is None:
            return None
        return macos_ffi.cf_number_double(value)


def _settled_scroll_bar_position(bar: object, previous: "float | None") -> "float | None":
    """The bar's position once a press has finished moving it.

    Polls until the position differs from *previous* and two reads agree, so an
    animated scroll is read at its end rather than mid-flight or before it starts.
    Returns *previous* unchanged when nothing moved within the poll budget, and
    ``None`` when the position cannot be read.
    """
    last = _scroll_bar_position(bar)
    moved = last is not None and last != previous
    for _ in range(_SCROLL_SETTLE_POLLS):
        time.sleep(_SCROLL_SETTLE_INTERVAL_SECS)
        current = _scroll_bar_position(bar)
        if current is None:
            return last
        if moved and current == last:
            return current
        moved = moved or current != previous
        last = current
    return last


def _page_area(bar: object, direction: str) -> object:
    """The bar's page area toward *direction* as a RETAINED reference, or ``None``."""
    subrole = _PAGE_AREA_SUBROLES[direction]
    parts = macos_ffi.ax_children(bar)
    try:
        for part in parts:
            if macos_ffi.ax_str(part, "AXSubrole") == subrole:
                return macos_ffi.retain(part)
        return None
    finally:
        macos_ffi.release_all(parts)


def _at_scroll_end(position: float, direction: str) -> bool:
    """True when *position* is at the exact end *direction* scrolls toward."""
    if direction in (SCROLL_DOWN, SCROLL_RIGHT):
        return position == 1.0
    return position == 0.0


def _toward_end(before: float, after: float, direction: str) -> bool:
    """True when the move from *before* to *after* went toward the end *direction* names."""
    end = 1.0 if direction in (SCROLL_DOWN, SCROLL_RIGHT) else 0.0
    return (after - before) * (end - before) > 0


__all__ = ["MacOSBackend"]
