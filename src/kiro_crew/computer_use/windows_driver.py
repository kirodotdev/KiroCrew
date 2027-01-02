"""Windows computer-use backend: UI Automation for reading AND for acting.

Observation and input both work. Reading drives real UIA through
:mod:`windows_ffi`, :mod:`apps_windows`, :mod:`snapshot_windows` and
:mod:`capture_windows`; the input verbs go through UIA control patterns where an
element was addressed, and through ``SendInput`` where the caller asked for the
real pointer or a keystroke.

**The safety story here is different from macOS's, and it drives the whole shape
of this module: on Windows there is no per-process input delivery at all.**
``SendInput`` carries no hwnd and no pid, so unlike ``CGEventPostToPid`` there is
no way to hand one application a mouse event without moving the operator's cursor,
and no way to give it a keystroke without taking the operator's focus. That single
fact produces every asymmetry below:

* **Element-addressed actions are the SAFE form, and the only one ``auto``
  resolves to.** A UIA pattern method needs neither the pointer nor focus: the
  provider performs the action inside the target application, so a press, toggle,
  select, expand or ``SetValue`` moves no pointer, sends no keystroke and writes no
  focus. The app can still act on its own: XAML, WPF and Chromium hosts are known
  to bring their own window forward, and an ``Invoke`` on a background Edge window
  brought it to the front with keyboard focus. The dispatcher reads the foreground
  window before and after the call (:meth:`~WindowsBackend.frontmost`), so the result
  says when the target's window came to the front (``focus_guard``).
  A control whose live ``IsEnabled`` is False is refused before the call, with
  nothing sent, and a provider that answers the call with "disabled" gets a text that
  says the call was sent (:mod:`disabled_windows`).
  :meth:`~WindowsBackend._press_element` walks a ladder by SPECIFICITY: ``Invoke``,
  then ``Toggle`` / ``Select``, then ``LegacyIAccessiblePattern.DoDefaultAction``
  last, because that one performs whatever the provider nominated. A rung is tried
  only when the previous pattern is ABSENT, never when it was present and FAILED —
  falling onward from a failure would perform a different gesture than the one
  requested. A right or middle click by element is not a rung, and is refused.
* **The pointer path is opt-in by name.** The only coordinate route here moves the
  real cursor, and ``auto`` must never resolve onto a pointer-moving method. So a
  left single or double ``auto`` click at a point is resolved by the dispatcher to
  the indexed control UI Automation's own hit test finds on top there
  (``point_click``, with :mod:`point_hit_windows` and this driver's
  :data:`~point_click_windows.POINT_CLICK_ROLES`) and pressed by element, after
  ``hwnd_owns_point`` confirms the point is still this window's and the hit test,
  run again, still names that control; any other ``auto`` click with coordinates is
  REFUSED. ``app_post`` and ``sky_click`` are refused BY
  NAME for the same reason: they are macOS routes, the only Windows approximation is
  the global pointer, and substituting it would hand the model the operator's cursor
  for a call that never asked for it.
* **Every pointer gesture is confined to the authorized window, and the check
  compares HANDLES.** A global mouse event lands on whatever owns the pixel, so
  naming an allowed app while passing coordinates over a denied one would pass
  ``policy.check_app`` on app A and click app B. A pid cannot serve as the key:
  ``ApplicationFrameHost.exe`` was measured fronting two unrelated applications at
  once. A drag confines BOTH endpoints, since the release is where a drop lands.
* **The keyboard verbs take focus and REPORT it** (``DriverResult.took_focus``), and
  the service adds the one sentence that says so. A model told only "typed 12
  characters" would not know the operator's caret moved; the operator is the one who
  finds out. And a focus failure REFUSES rather than typing anyway — the policy
  check cleared the element the model ADDRESSED, so keystrokes delivered to a focus
  that did not move can reach the password field that check just refused.
* **The secure-field floor is re-read LIVE at the driver, not inherited from the
  snapshot.** A field can flip plain to password on the application's own timer
  between the walk the model was shown and the write, and this module is reachable
  without the dispatch chokepoint (``kirocrew computer call`` is a debug harness).
  See ``snapshot_windows.addressed``'s ``for_write``.
* **A window that does not answer is refused before anything is sent, and an action
  that does not answer is reported as unconfirmed.** Every lookup runs inside
  ``snapshot_windows``'s responsiveness checks, so a stuck window is refused as not
  responding with nothing sent. A pattern call that returns ``UIA_E_TIMEOUT`` (the
  client's transaction timeout) may have landed, so it ends the ladder with an ok
  result whose Effect reports ``timed_out``, and the model checks the refreshed state
  before repeating it.
* **``perform_action`` takes a CLOSED vocabulary.** The obvious implementation —
  forward the caller's action name to ``LegacyIAccessiblePattern`` — would be an
  un-gated write path, because that interface also exposes ``SetValue`` and sits on
  nearly every node of a real Win32 tree. Each supported name maps to one specific
  pattern method instead, and the Legacy ``SetValue`` slot is not bound anywhere in
  this package.

**No native library loads when this module is imported.** The driver imports its
native helpers, but every ``WinDLL`` inside them runs behind a function, so this
module is import-safe on macOS and Linux and CI can exercise the whole path by
flipping ``platform_compat.IS_WINDOWS``.

The remaining hazards live with the code that contains them: the COM vtable slot
map, the fail-closed secure read, the bounded walk, the DPI scope and the
``SendInput`` records are all in :mod:`windows_ffi` and its owners (see its docstring
for why a wrong slot index is a process abort rather than an exception), the tree
shape is in :mod:`snapshot_windows`, HWND
confinement is in :mod:`apps_windows`, and the blank-frame gate is in
:mod:`capture_windows`. The measured cross-cutting findings are collected in
``docs/system-specs/modules/computer-use.md`` § The Windows driver.
"""

from __future__ import annotations

import logging
from contextlib import suppress
from dataclasses import replace
from typing import Any, Callable

from kiro_crew.computer_use import (
    apps_windows,
    capture_macos,
    capture_windows,
    cursor_motion,
    disabled_windows,
    effect,
    floors,
    keymap,
    launch_windows,
    line_breaks,
    live_capture_windows,
    point_click,
    point_click_windows,
    point_hit_windows,
    scroll_windows,
    served_call,
    snapshot_windows,
    stuck_windows,
    windows_desktop,
    windows_ffi,
    windows_foreground,
    windows_program_identity,
)
from kiro_crew.computer_use.backend import ComputerUseBackend
from kiro_crew.computer_use.backend import run_guarded as _guarded
from kiro_crew.computer_use.backend import run_launch
from kiro_crew.computer_use.point_click import PointHit, holds
from kiro_crew.computer_use.types import (
    CLICK_METHOD_ACCESSIBILITY,
    CLICK_METHOD_APP_POST,
    CLICK_METHOD_AUTO,
    CLICK_METHOD_GLOBAL,
    CLICK_METHOD_SKY_CLICK,
    DRAG_SHAPE_NOTE,
    ERR_LAUNCH_RUNNING_PARKED,
    ERR_POINT_REQUIRED,
    ERR_UNKNOWN_CLICK_METHOD,
    MAX_TREE_DEPTH_LIMIT,
    MAX_TREE_NODES_LIMIT,
    MOUSE_BUTTON_LEFT,
    MOUSE_BUTTON_RIGHT,
    PERMISSION_GRANTED,
    PERMISSION_UNSUPPORTED,
    PLATFORM_WINDOWS,
    REFUSAL_ACCESSIBILITY_NEEDS_INDEX,
    REFUSAL_UNSUPPORTED,
    TOOL_LIST_APPS,
    WINDOWS_ACTION_COLLAPSE,
    WINDOWS_ACTION_EXPAND,
    WINDOWS_ACTION_PRESS,
    WINDOWS_ACTION_SELECT,
    WINDOWS_ACTION_TOGGLE,
    WINDOWS_SUPPORTED_ACTIONS,
    AppRef,
    BackendStatus,
    ClickRequest,
    ComputerUseError,
    DragRequest,
    DriverResult,
    ElementRec,
    LaunchIdentity,
    NoSuchLaunchTarget,
    PermissionProbe,
    SnapshotRequest,
)

logger = logging.getLogger(__name__)

#: Why the native surface is unavailable, when it is. Reported by ``status()`` so
#: the Settings panel can render a reason instead of a dead toggle.
UNAVAILABLE_REASON = (
    "the Windows UI Automation client could not be created (UIAutomationCore is "
    "unavailable on this host)"
)

# Refusals. Each NAMES the working alternative, because a refusal a model cannot
# act on costs it a turn and teaches it nothing.
_REFUSE_APP_POST = (
    "click_method 'app_post' is macOS-only: it delivers a mouse event to one "
    "process, and Windows has no per-process mouse route at all. Use an "
    "element_index (no pointer is moved), or name click_method 'global' to move the "
    "real cursor"
)
_REFUSE_SKY_CLICK = (
    "click_method 'sky_click' is macOS-only (a private window-server path with no "
    "Windows equivalent). Use an element_index, or name click_method 'global'"
)
#: What still reaches the driver as ``auto`` with coordinates: a non-left button or
#: a click count above 2, which ``point_click`` leaves alone because no pattern call
#: reproduces either. The only route for those is the real cursor.
_REFUSE_AUTO_POINT = (
    "click_method 'auto' with coordinates presses the control under the point only "
    "for a left single or double click on Windows. Any other button or click count "
    "needs the coordinate route, which moves the operator's real cursor, and 'auto' "
    "never resolves onto a pointer-moving method. Name click_method 'global' "
    "explicitly to accept the cursor move"
)

#: A drag whose method is not ``global``. Windows has only the real-cursor route, and
#: ``DragRequest.method`` defaults to the macOS ``app_post`` — for which
#: ``moves_pointer`` is False, so the SEL audit and the cursor overlay both skip the
#: call. Serving it would move the operator's pointer on a gesture nothing recorded as
#: pointer-moving.
_REFUSE_DRAG_METHOD = (
    "dragging on Windows moves the operator's real cursor, so it must be requested "
    "explicitly: pass click_method 'global'. The default '{method}' is the macOS "
    "app-scoped route, which has no Windows equivalent"
)
#: A non-LEFT button on the element path: the pattern ladder can only activate, so the
#: only route is the real cursor, which the caller must name.
#: ``IUIAutomationElement3::ShowContextMenu`` (Windows 8.1 and later) opens an
#: element's context menu and leaves the pointer alone, but it is not used: on each
#: framework a Windows host saw it open a menu on (Win32, DirectUI, Chrome), a key-up
#: no code here sends reached the window in front, and WinForms and WPF opened none.
_REFUSE_ELEMENT_BUTTON = (
    "a {button}-button click (click_count {count}) cannot be delivered to element "
    "{index} in {app} without the operator's pointer: by element, Windows serves only "
    "a left click. Name click_method 'global' with coordinates to accept the cursor "
    "move{menu}"
)
#: Ends the refusal for a single right click only, the one click whose purpose is to
#: open a context menu. A middle click or a repeated right click is not a request for
#: a menu, so its text names no menu command.
_ELEMENT_BUTTON_MENU = (
    ", or address the command you want directly if computer_get_state already lists it"
)
_ERR_NO_PATTERN = (
    "element {index} in {app} advertises no action this platform can perform "
    "(tried invoke, toggle, select and the legacy default action). Try a parent or "
    "child element from computer_get_state"
)
#: A single-pattern ``perform_action`` whose pattern is absent: no other rung was
#: tried, so naming the press ladder would send the model after a press it did not ask
#: for. Its ``{index}`` and ``{app}`` are left for ``_element_action`` to fill.
_ERR_NO_ACTION_PATTERN = (
    "element {{index}} in {{app}} does not offer {action}: it has no {pattern} pattern, "
    "so nothing was sent. Use an action computer_get_state lists in brackets for it, or "
    "try a parent or child element"
)
#: The UI Automation pattern each single-pattern action calls.
_ACTION_PATTERN = {
    WINDOWS_ACTION_TOGGLE: "Toggle",
    WINDOWS_ACTION_SELECT: "SelectionItem",
    WINDOWS_ACTION_EXPAND: "ExpandCollapse",
    WINDOWS_ACTION_COLLAPSE: "ExpandCollapse",
}
_ERR_ACTION_FAILED = "{verb} on element {index} in {app} failed (0x{hr:08X})"
#: What a disabled refusal before the press ladder names: no rung was chosen yet.
_ACTION_PRESS = "a press"
#: Names an ELEMENT as the next move rather than a re-read. "Re-read the bounds"
#: could not terminate: the check compares the window that OWNS the pixel, so a point
#: inside the rect but under another window (or belonging to an off-screen window)
#: refuses while ``computer_get_state`` keeps returning the same bounds — the model
#: retries the identical call forever. An element-addressed action needs no
#: coordinate at all, so it is the move that can actually succeed. Shared by the
#: ``global`` click and drag and a point resolved to a control, so it names the
#: gesture, not a cursor.
_ERR_POINT_NOT_OWNED = (
    "the point ({x}, {y}) is not owned by {app}'s own window (another window is on "
    "top of it, or the window is not on screen), so a click or drag there would land "
    "on a different application. Address the control by element_index from "
    "computer_get_state instead (no pointer is moved), or bring the window to the "
    "front first; the same coordinates will keep being refused while another window "
    "owns them"
)
#: The point is inside a popup (a menu, a drop-down) the app's own window owns. Still
#: refused, as ``hwnd_owns_point`` refuses it, but "another window is on top" would be
#: false and send the model looking for a window that is not there. The index is offered
#: only for a LEFT click on a listed item: UI Automation lists a native menu under the
#: desktop, not the app's window, and another button or a drag has no element form.
_ERR_POINT_IN_OWNED_POPUP = (
    "the point ({x}, {y}) is inside a popup or menu that {app}'s window owns, so a "
    "click or drag there is not accepted. To left-click an item in it, use its "
    "element_index if computer_get_state lists that item. If it does not, or for another "
    "button or a drag, close the popup or use points outside it before trying again"
)
#: A point inside the window refused as not the window's while Windows takes no input
#: for this session: locked, disconnected or behind a secure prompt, such a point can
#: read as not the window's, where bringing the window to the front cannot help. One
#: was measured doing so, and another read as the window's, and its press returned
#: success, locked, disconnected and behind the prompt. A point off both the window's
#: frame and the screen got the ownership text in each state measured, locked
#: included, so only a point the window could own gets this one. An element click was
#: measured still pressing a control there.
_REFUSE_POINT_NO_INPUT = (
    "nothing was sent to the point ({x}, {y}) in {app}: {reason}. Until then, a control "
    "addressed by element_index can still be pressed, because that sends no pointer "
    "input"
)
_ERR_NO_VALUE_PATTERN = (
    "element {index} in {app} has no settable value. Use computer_type_text to "
    "send keystrokes to it instead"
)
_ERR_READ_ONLY = "element {index} in {app} is read-only"
#: A drop-down that answered success and kept its choice, as the ``<select>`` of a web page does.
_ERR_LIST_KEPT = (
    "element {index} in {app} still shows its old value, so the new one was not taken. Open "
    "the list with computer_perform_action and the action expand, then press the choice"
)
#: Ends the reply when a drop-down took another choice than the one sent.
_NOTE_LIST_OTHER = ", and it shows another value than the one sent"
#: Ends the reply to a click by number on a row of a list. Its ``Invoke`` is commonly its open
#: action, and some rows, as those of Settings, have no other, so the click stays what it is.
_NOTE_ROW_INVOKED = (
    ", which can open a row of a list. To only select it, use computer_perform_action with "
    "the action select"
)
#: Neither the addressed element nor any container on its path scrolls on that axis,
#: so there is nothing to retry: the next move is another element or the keyboard.
_ERR_NO_SCROLL = (
    "neither element {index} in {app} nor any container around it can scroll "
    "{direction}: none of them scrolls on that axis, so nothing was sent. Address an "
    "element inside the part of the window that scrolls, or use computer_press_key "
    "with pagedown or pageup, which takes keyboard focus"
)
#: Focus was REQUESTED successfully but the element does not hold it. Distinct from
#: the request failing: the provider accepted and redirected, so retrying the same
#: call will not help — the model needs a different target.
_ERR_FOCUS_NOT_HELD = (
    "element {index} in {app} did not take keyboard focus (the request succeeded but "
    "the element does not hold it), so no keystrokes were sent. Address the control "
    "that actually accepts typing, or use computer_set_value which needs no focus"
)
_ERR_FOCUS_FAILED = (
    "could not move keyboard focus to element {index} in {app} (0x{hr:08X}), so no "
    "keystrokes were sent. Sending them anyway would deliver them to whatever the "
    "application already had focused"
)
_ERR_UNKNOWN_ACTION = "unknown action {action!r} for element {index}. Supported: {supported}"
#: The scroll lookup found the element, and the containers listed above it are not the
#: ones the model's walk listed, so an index read off that path would name another
#: control (``snapshot_windows.addressed_chain``).
_ERR_PATH_CHANGED = (
    "the controls around element {index} in {app} changed since computer_get_state, "
    "so nothing was scrolled. Call computer_get_state to re-read it"
)
_ERR_UNKNOWN_DIRECTION = "unknown scroll direction {direction!r}. Supported: {supported}"

#: Scroll direction -> ``(horizontal, vertical)`` ScrollAmount pair. The axis NOT
#: being moved must be ``NoAmount``: a zero there is ``LargeDecrement``, so passing
#: zero for the idle axis would scroll it backwards on every call.
_SCROLL_AXES: "dict[str, tuple[int, int]]" = {
    "up": (windows_ffi.ScrollAmount_NoAmount, windows_ffi.ScrollAmount_LargeDecrement),
    "down": (windows_ffi.ScrollAmount_NoAmount, windows_ffi.ScrollAmount_LargeIncrement),
    "left": (windows_ffi.ScrollAmount_LargeDecrement, windows_ffi.ScrollAmount_NoAmount),
    "right": (windows_ffi.ScrollAmount_LargeIncrement, windows_ffi.ScrollAmount_NoAmount),
}
#: Some of the text's records went out, so the field may hold a partial value. That
#: includes a count of 0 whole characters: the first key-down alone may still type its
#: character. A batch none of whose records went out is ``windows_ffi.send_text``'s own
#: refusal, decided on the record count.
_ERR_TEXT_SHORT = (
    "only {sent} of {total} characters were accepted by the system input queue; the "
    "field may hold a partial value"
)
#: The element routes of ``type_text`` and ``press_key``, refused before their focus
#: write while Windows takes no input for this session. Measured locked, disconnected
#: and behind a secure prompt without this check: ``SetFocus`` was accepted or failed,
#: and after about 2 s the call was refused as the element not taking keyboard focus,
#: which names the wrong cause. ``{instead}`` is the verb's own alternative, or empty.
_REFUSE_NO_INPUT_DESKTOP = (
    "no keystrokes were sent and keyboard focus was not moved: {reason}{instead}"
)
#: ``type_text``'s alternative: ``computer_set_value`` was measured still writing a field
#: while the session was locked.
_SET_VALUE_STILL_WRITES = (
    ". Until then, computer_set_value can still write the field, because it sends no keystrokes"
)
#: A focus refusal past the check, once Windows has stopped taking input for this
#: session: the session is the cause, not the element. Whether focus moved is the
#: refusal's ``took_focus``, which the service reports.
_REFUSE_INPUT_DESKTOP_LOST = "no keystrokes were sent: {reason}"

#: Named actions ``computer_perform_action`` accepts, mapped to the pattern each uses.
#: Defined in :mod:`types` because ``snapshot_windows`` publishes the same names in
#: ``ElementRec.actions`` and this module already imports it, so one shared spelling
#: cannot live here. Re-exported under the local names the driver reads.
ACTION_PRESS = WINDOWS_ACTION_PRESS
ACTION_TOGGLE = WINDOWS_ACTION_TOGGLE
ACTION_SELECT = WINDOWS_ACTION_SELECT
ACTION_EXPAND = WINDOWS_ACTION_EXPAND
ACTION_COLLAPSE = WINDOWS_ACTION_COLLAPSE
SUPPORTED_ACTIONS: tuple[str, ...] = WINDOWS_SUPPORTED_ACTIONS


def _no_pattern(action: str) -> str:
    """The *absent* template for the single-pattern *action*, still keyed on index and app."""
    return _ERR_NO_ACTION_PATTERN.format(action=action, pattern=_ACTION_PATTERN[action])


def _list_shows(rec: ElementRec, element: Any) -> "str | None":
    """What the drop-down *rec* shows now; ``None`` for another role, or when it does not say.

    The one exception it raises is ``windows_ffi.UiaTimedOut``, for a read without an answer.
    """
    if rec.role != "ComboBox":
        return None
    try:
        hr, _vt, value = windows_ffi.prop_value_ex(element, windows_ffi.UIA_ValueValuePropertyId)
    except windows_ffi.UiaTimedOut:
        raise
    except Exception:
        logger.debug("a drop-down's value read raised; nothing is said of it", exc_info=True)
        return None
    return value if hr == windows_ffi.S_OK and isinstance(value, str) else None


def _element_button_refusal(app: AppRef, rec: ElementRec, req: ClickRequest) -> str:
    """The refusal for a non-left click by element, naming the menu command only for a
    single right click."""
    menu = req.button == MOUSE_BUTTON_RIGHT and req.count == 1
    return _REFUSE_ELEMENT_BUTTON.format(
        button=req.button,
        count=req.count,
        index=rec.index,
        app=app.bundle_id or app.name,
        menu=_ELEMENT_BUTTON_MENU if menu else "",
    )


def _point_refusal(app: AppRef, x: float, y: float) -> str:
    """The refusal for a point ``hwnd_owns_point`` refused: the session's cause, or the window's.

    Asked only once the point was refused, so no point the window owns waits on it. The
    session is named only while Windows takes no input for this session
    (``windows_desktop.input_desktop_reachable`` reads False) AND the point is one the
    window could own (:func:`_could_own`): another window on top is not what stands in
    the way then, and bringing the window to the front cannot help. A point off the
    window's frame or off the screen keeps the ownership text: points off both were
    refused as not owned in each session state measured, so the session text would have
    promised a recovery that never came. A point inside the frame but off the screen was
    not measured. Otherwise the point is in a popup the window owns, which gets its own
    text, or belongs to another window, or to none on screen. Never raises.

    A point inside the frame but under another window still gets the session text while
    locked, and the ownership text once the session takes input again: one extra turn.
    A point inside the frame and the virtual screen's bounding rectangle that no monitor
    covers, where monitors differ in size or are offset, gets the session text while
    locked too, and then whatever the ownership check answers once input is back.
    """
    label = app.bundle_id or app.name
    if windows_desktop.input_desktop_reachable() is False and _could_own(app, x, y):
        return _REFUSE_POINT_NO_INPUT.format(
            x=int(x), y=int(y), app=label, reason=windows_desktop.INPUT_DESKTOP_REASON
        )
    if apps_windows.point_in_owned_popup(app, x, y):
        return _ERR_POINT_IN_OWNED_POPUP.format(app=label, x=int(x), y=int(y))
    return _ERR_POINT_NOT_OWNED.format(app=label, x=int(x), y=int(y))


def _could_own(app: AppRef, x: float, y: float) -> bool:
    """Whether (*x*, *y*) is inside *app*'s window frame and on the virtual screen.

    Both are read live: the frame through ``apps_windows.window_bounds``, which opens its
    own DPI scope, and the screen in a scope opened here, because a caller may ask after
    leaving its own. Both, because a maximized window's frame runs past the screen edge.
    Any failed read is False, so the answer falls to the ownership text.
    """
    try:
        frame = apps_windows.window_bounds(app)
        if frame is None:
            return False
        with windows_ffi.dpi_awareness_scope():
            screen = windows_ffi.virtual_screen()
    except Exception:
        logger.debug("reading the window frame or the screen failed", exc_info=True)
        return False
    return holds(frame, (x, y)) and holds(screen, (x, y))


def _unless_input_lost(refusal: str) -> str:
    """*refusal*, a focus write refused, or the session's cause when it is the cause.

    Asked only after the write was refused, past the check before it: a session that
    stopped taking input meanwhile (``windows_desktop.input_desktop_reachable`` reads
    False) is why focus did not land, not the element.
    """
    if windows_desktop.input_desktop_reachable() is False:
        return _REFUSE_INPUT_DESKTOP_LOST.format(reason=windows_desktop.INPUT_DESKTOP_REASON)
    return refusal


class WindowsBackend(ComputerUseBackend):
    """UI Automation driver for Windows: observation implemented, input refused."""

    #: Coordinate gestures are refused by ``apps_windows.hwnd_owns_point``.
    confines_points_natively = True
    #: A coordinate gesture is aimed from this session's snapshot of the window and
    #: refused once :meth:`window_bounds` differs from the rect it recorded.
    binds_points_to_snapshot = True
    #: A ``global`` click or drag holds the process's pointer lane from the
    #: ``hwnd_owns_point`` check to its last ``SendInput`` call, so two sessions never
    #: interleave on the one cursor.
    serializes_real_pointer = True
    #: Every element verb's lookup compares the record it finds first (``_addressed``).
    lookup_checks_drift = True
    #: Rows keep their index across walks of an unchanged window (``refresh_diff``).
    diffs_refresh = True
    #: A left single or double ``auto`` click at a point presses the indexed control of
    #: one of these roles that :meth:`point_target` finds on top there; :meth:`click`
    #: re-checks the point is this window's and the control there is still that one.
    point_click_roles = point_click_windows.POINT_CLICK_ROLES

    def __init__(self) -> None:
        # Cached because ``status()`` is called for every dashboard render, and a
        # miss would re-run the library load each time.
        self._available: "bool | None" = None
        # The walk that followed the last live frame's capture, for the next frame.
        self._live_walks = floors.LiveWalks()

    @property
    def platform_id(self) -> str:
        return PLATFORM_WINDOWS

    def frontmost(self, app: AppRef) -> "bool | None":
        """Whether the foreground window's root is *app*'s window, or ``None`` when unknown.

        A window, never a pid: ``AppRef.window_id`` is the target's root handle, and one
        broker process fronts many packaged apps. ``None`` for a ref with no handle and
        when no foreground window can be read (:func:`windows_foreground.foreground_root`).
        """
        if not app.window_id:
            return None
        root = windows_foreground.foreground_root()
        return None if root is None else root == int(app.window_id)

    def status(self) -> BackendStatus:
        """Whether UI Automation can be reached here, and why no call runs if none can.

        Supported whenever the client loads. A session with no desktop is a setup
        state, so it stays supported and ``reason`` names what :meth:`session_refusal`
        refuses every call with.
        """
        if self._available is None:
            self._available = windows_ffi.available()
        if self._available:
            reason = self._session_reason() or ""
            return BackendStatus(supported=True, platform_id=PLATFORM_WINDOWS, reason=reason)
        return BackendStatus(
            supported=False, platform_id=PLATFORM_WINDOWS, reason=UNAVAILABLE_REASON
        )

    def session_refusal(self) -> "str | None":
        """Refuse every desktop tool outside a signed-in desktop session.

        Session 0 (a service, or a process started over SSH) has no desktop, and an
        id that cannot be read is treated the same way, so neither reaches a UIA,
        capture or ``SendInput`` call.
        """
        reason = self._session_reason()
        if reason is None:
            return None
        return REFUSAL_UNSUPPORTED.format(platform=PLATFORM_WINDOWS, reason=reason)

    @staticmethod
    def _session_reason() -> "str | None":
        """This process's ``windows_desktop.refusal_reason``, guarded.

        Neither half is expected to raise. If one ever does, the answer is the
        unreadable-id reason, so a fault refuses the call instead of letting it in.
        """
        try:
            return windows_desktop.refusal_reason(windows_desktop.session_id())
        except Exception:
            logger.debug("reading the Windows session failed", exc_info=True)
            return windows_desktop.UNREADABLE_REASON

    def probe_permissions(self) -> PermissionProbe:
        """ADVISORY only, and structurally different from macOS.

        There is no TCC on Windows: a process needs no grant to read another
        window's UI Automation tree, so there is nothing for an operator to enable
        and nothing that could be "missing". Reporting ``granted`` for
        accessibility when the client actually loads is therefore honest rather
        than optimistic, and ``screen_recording`` is ``unsupported`` because the
        concept does not exist — ``PrintWindow`` needs no permission.

        The real Windows boundary is UIPI: a non-elevated process cannot read or
        drive an ELEVATED window, and the secure desktop (the UAC prompt, the logon
        screen) is unreachable to any application. That is a security property
        worth having, and it is not something a permission row can express, so it
        is documented rather than reported as a grant the operator could change.
        """
        accessibility = PERMISSION_GRANTED if windows_ffi.available() else PERMISSION_UNSUPPORTED
        return PermissionProbe(accessibility=accessibility, screen_recording=PERMISSION_UNSUPPORTED)

    def verify_anchor(self, app: AppRef) -> "str | None":
        """Whether *app* may satisfy an ``allowed_apps`` entry it matched by name.

        The gateway facts come first (:func:`windows_program_identity.gateway_refusal`):
        an elevated or 32-bit gateway refuses before any file is examined. Then the
        ref's own anchor (:func:`windows_program_identity.anchor_refusal`): an image-path
        ref is judged on the program file the kernel reports and a hosted ref on its
        host's, folders included, and a launch target was bounded by the launch resolver.
        A ref this driver did not anchor is refused there too, because every window it
        lists is anchored.
        """
        gateway = windows_program_identity.gateway_refusal()
        if gateway is not None:
            return gateway
        return windows_program_identity.anchor_refusal(app)

    def window_bounds(self, app: AppRef) -> "tuple[float, float, float, float] | None":
        """*app*'s window rect, read live in the DPI scope the snapshot read its own in.

        ``point_click`` and ``service.check_point_frame`` compare it with
        ``Snapshot.window_bounds`` and refuse a point on a window that moved. The
        service's bounds floor never reads it, because this
        driver confines points natively. ``None`` when the window is gone or the read
        fails (:func:`apps_windows.window_bounds`).
        """
        return apps_windows.window_bounds(app)

    def point_target(
        self,
        app: AppRef,
        point: "tuple[float, float]",
        *,
        origin: "tuple[float, float, float, float]",
    ) -> "PointHit | str":
        """The control UI Automation's hit test finds on top at *point*, or the refusal.

        The point must be this window's first (``hwnd_owns_point``, in the DPI scope the
        hit test reads it in): another window on top refuses, with the text
        :func:`_point_refusal` picks. Then :func:`point_hit_windows.hit` climbs to the
        nearest point-click control, inside the checks a walk runs first, so a window
        that does not answer is refused as not responding. Guarded, so a native fault is
        a refusal.
        """
        found: list[PointHit] = []

        def run() -> DriverResult:
            x, y = point
            with windows_ffi.dpi_awareness_scope():
                if not apps_windows.hwnd_owns_point(app, x, y):
                    return DriverResult(ok=False, text=_point_refusal(app, x, y))
                answer = point_hit_windows.hit(app, point, origin=origin)
            if isinstance(answer, str):
                return DriverResult(ok=False, text=answer)
            found.append(answer)
            return DriverResult(ok=True)

        result = _guarded("click", run)
        return found[0] if found else result.text

    # ── observation ──

    def list_apps(self) -> DriverResult:
        def run() -> DriverResult:
            return DriverResult(ok=True, apps=apps_windows.list_apps())

        return _guarded("list_apps", run)

    def resolve_app(self, query: str) -> DriverResult:
        def run() -> DriverResult:
            return DriverResult(ok=True, app=apps_windows.resolve_app(query))

        return _guarded("resolve_app", run)

    def launch_app(
        self,
        query: str,
        *,
        permit: "Callable[[LaunchIdentity], str | None] | None" = None,
        refuse_launched: "Callable[[AppRef], str | None] | None" = None,
    ) -> DriverResult:
        """Start an installed application, then wait for its window to appear.

        The flow is :func:`backend.run_launch` — shared with macOS, because the four
        refusals it encodes (near-miss suggestions, already-running rather than a second
        copy, no-window as a success) have to hold identically or the model learns a
        different contract per OS. What is Windows-specific is only WHICH functions it
        is handed: :mod:`launch_windows` resolves the catalog and verifies the target
        (see that module for the measurements), and ``find_window_for`` answers from the
        same on-screen window list every other verb resolves through.

        That list leaves out a minimized window and one on another virtual desktop, so
        ``running_unread`` asks :func:`apps_windows.find_parked_window_for` about those
        before the spawn: the app is running, and a launch would start a second copy.

        The catalog does not name every program: Notepad has no ``App Paths`` entry. A
        query it cannot resolve gets the same answer when a parked window's app has that
        name and none of its windows is on screen, so the reply does not say that a
        minimized Notepad is not there. The policy is asked about the program and about
        the window, whose title a deny rule can name.
        """

        def running_parked(who: LaunchIdentity) -> "str | None":
            if apps_windows.find_parked_window_for(who.display) is None:
                return None
            return ERR_LAUNCH_RUNNING_PARKED.format(app=who.display, tool=TOOL_LIST_APPS)

        def resolve(name: str) -> "tuple[str, str]":
            try:
                return launch_windows.resolve_target(name)
            except NoSuchLaunchTarget:
                parked = apps_windows.find_parked_window_for(name)
                shown = apps_windows.find_window_for(name)
                if parked is None or (shown and shown.bundle_id == parked.bundle_id):
                    raise
                who = LaunchIdentity(display=parked.name, key=parked.bundle_id)
                refusal = permit(who) if permit is not None else None
                if not refusal and refuse_launched is not None:
                    refusal = refuse_launched(parked)
                raise ComputerUseError(
                    refusal
                    or ERR_LAUNCH_RUNNING_PARKED.format(app=parked.name, tool=TOOL_LIST_APPS)
                ) from None

        def run() -> DriverResult:
            return run_launch(
                query,
                resolve=resolve,
                find=apps_windows.find_window_for,
                spawn=launch_windows.spawn_detached,
                permit=permit,
                identity=launch_windows.target_identity,
                refuse_launched=refuse_launched,
                running_unread=running_parked,
            )

        return _guarded("launch_app", run)

    def snapshot(self, app: AppRef, req: SnapshotRequest) -> DriverResult:
        def run() -> DriverResult:
            snap = snapshot_windows.build_snapshot(app, req)
            if req.want_image:
                # A separate step so the secure-field and truncated-walk
                # suppressions live in exactly one place rather than being
                # arguments threaded into the walk. A capture failure degrades to a
                # tree-only snapshot.
                snap = capture_windows.capture_snapshot_image(
                    snap,
                    max_px=capture_macos.budget_long_edge(snap.window_bounds, req.image_max_px),
                    quality=req.image_quality,
                )
            return DriverResult(ok=True, app=app, snapshot=snap)

        return _guarded("snapshot", run)

    def app_windows(self, app: AppRef, *, max_secs: "float | None" = None) -> DriverResult:
        """The windows of *app*'s program (:func:`apps_windows.windows_of`), never its pid's."""

        def run() -> DriverResult:
            return DriverResult(ok=True, apps=apps_windows.windows_of(app))

        return _guarded("app_windows", run)

    def blocking_window(self, app: AppRef) -> DriverResult:
        """The dialog holding *app*'s input (:func:`apps_windows.blocking_window`)."""

        def run() -> DriverResult:
            return DriverResult(ok=True, app=apps_windows.blocking_window(app))

        return _guarded("blocking_window", run)

    def live_frame(self, app: AppRef, req: SnapshotRequest) -> DriverResult:
        """One frame of the owner's live stream; see :mod:`live_capture_windows`."""
        return _guarded(
            "live_frame", lambda: live_capture_windows.live_frame(app, req, self._live_walks)
        )

    def live_thread_done(self) -> None:
        """Free the UI Automation client the live hub's ending thread built."""
        live_capture_windows.release_thread_clients()

    # ── input ──

    def _addressed(
        self,
        app: AppRef,
        rec: ElementRec,
        budget: "SnapshotRequest | None",
        *,
        for_write: bool = False,
    ) -> Any:
        """The element-resolution context manager, with this driver's walk budget.

        Wrapped so every verb resolves an index the SAME way — the numbering only
        means something relative to the walk that produced it, so a verb using a
        different budget would address a different control. *budget* is the walk the
        model's snapshot used (see :meth:`_action_budget` for what is taken from it).

        It yields the live element, or the drift refusal (a ``DriverResult``), which
        the verb returns with nothing performed: this lookup is the drift check
        (``lookup_checks_drift``, see ``snapshot_windows.addressed``).

        ``for_write`` asks for the LIVE secure re-read (see
        ``snapshot_windows.addressed``). Every verb that writes text or moves
        keyboard focus passes it. A press, toggle or select does not, because
        those neither read nor set a value and refusing them on a masked field would
        block ordinary interaction with a login form. A scroll resolves through
        ``snapshot_windows.addressed_chain`` at the same budget (see :meth:`scroll`).
        """
        return snapshot_windows.addressed(
            app, rec, self._action_budget(budget), for_write=for_write
        )

    @staticmethod
    def _action_budget(budget: "SnapshotRequest | None" = None) -> SnapshotRequest:
        """The walk budget an action's element lookup uses, given the model's *budget*.

        The node cap is the ceiling rather than the model's, because a model may
        legitimately address an element the full tree exposes: a narrower budget here
        would stop short of an element the model was shown and refuse it as "not
        present" while the model was looking right at it. The lookup walks to the
        position the model's walk reached the element at (``ElementRec.walk_position``),
        and the walk is breadth-first, so a wider node cap only appends nodes after every
        position a narrower one reached.

        The depth cap is the model's. An unnamed wrapper spends no level
        (``snapshot_windows._WalkReads.spends_depth``), so one breadth-first round can hold
        elements at different levels, and a deeper cap reads children the model's walk
        left out in the middle of a round, moving every later position. At the model's
        cap each position holds the element the model's walk put there. With no *budget*
        the cap is the ceiling. ``want_image`` is off, since a lookup never captures
        pixels.
        """
        return SnapshotRequest(
            max_nodes=MAX_TREE_NODES_LIMIT,
            max_depth=MAX_TREE_DEPTH_LIMIT if budget is None else budget.max_depth,
            want_image=False,
        )

    def _element_action(
        self,
        app: AppRef,
        rec: ElementRec,
        verb: str,
        run: "Callable[[Any], int | None]",
        *,
        budget: "SnapshotRequest | None",
        won: "list[str] | None" = None,
        action: str = "",
        absent: str,
        confirm: "Callable[[Any], str | None] | None" = None,
        for_write: bool = False,
        failure: "Callable[[int], str | None] | None" = None,
        done: "DriverResult | None" = None,
    ) -> DriverResult:
        """Resolve *rec*, apply *run* to the live element, and report the HRESULT.

        One place where "the element is gone", "the pattern is unsupported", "the
        control answered that it is disabled" and "the call failed" become DIFFERENT
        refusals. Collapsing them would tell a model to retry a call that can never
        work, or to give up on one that would have worked from a sibling element.

        A disabled control is refused BEFORE *run* (:func:`disabled_windows.before`, the
        live ``IsEnabled`` read before *confirm*), in the shared text that says nothing
        was sent. The provider's own disabled answer
        after *run* is read by :func:`disabled_windows.refusal`, before *failure*, in a
        text that says the call was sent. Both name the call: the rung *won* recorded,
        else *action*, the method a single-pattern *run* calls (``Toggle``,
        ``Value.SetValue``), or the gesture a ladder stands for (``a press``) before a
        rung was chosen.

        *won* lets a multi-rung *run* record WHICH pattern answered, so the result
        names it. A model that learns this element answers ``DoDefaultAction`` does
        not have to re-derive that next turn, and the same information tells it a
        ``press`` landed as a toggle — which the bare word "pressed" hides. It stays
        optional because a single-pattern verb has nothing to disambiguate; one that
        still wants its pattern named passes it in already.

        *absent* is the refusal when *run* finds no pattern, formatted with the index
        and the app. It has no default, because what was tried differs: the press
        ladder names every rung (``_ERR_NO_PATTERN``), a single pattern names itself
        (:func:`_no_pattern`).

        *confirm*, when given, is asked about the live element right before *run*, after
        every other read, and a refusal it returns is the result, with no pattern called.

        *for_write* asks the lookup for the live secure re-read (see
        :meth:`_addressed`), so a masked field refuses before *confirm* or *run*.
        *failure*, when given, names a failed HRESULT: the text it returns is the
        refusal, and ``None`` keeps the generic one. *done*, when given, is the result
        on ``S_OK``, in place of the one naming *verb*.

        ``UIA_E_TIMEOUT`` is the one failed HRESULT that is not a refusal: the call
        got no answer before the client's timeout and may have landed, so the result
        is ok and its Effect says so (``effect.TIMED_OUT``), *done* included.
        """

        def guarded() -> DriverResult:
            with self._addressed(app, rec, budget, for_write=for_write) as element:
                if isinstance(element, DriverResult):
                    return element
                disabled = disabled_windows.before(app, rec, element, won[0] if won else action)
                if disabled is not None:
                    return disabled
                refusal = None if confirm is None else confirm(element)
                if refusal is not None:
                    return DriverResult(ok=False, text=refusal)
                hr = run(element)
            if hr is None:
                return DriverResult(
                    ok=False,
                    text=absent.format(index=rec.index, app=app.bundle_id or app.name),
                )
            if hr not in (windows_ffi.S_OK, windows_ffi.UIA_E_TIMEOUT):
                answered = disabled_windows.refusal(app, rec, won[0] if won else action, hr)
                if answered is not None:
                    return answered
                failed = None if failure is None else failure(hr)
                if failed is not None:
                    return DriverResult(ok=False, text=failed)
                return DriverResult(
                    ok=False,
                    text=_ERR_ACTION_FAILED.format(
                        verb=verb,
                        index=rec.index,
                        app=app.bundle_id or app.name,
                        hr=hr & 0xFFFFFFFF,
                    ),
                )
            fact = effect.TIMED_OUT if hr == windows_ffi.UIA_E_TIMEOUT else None
            if done is not None:
                return done if fact is None else replace(done, effect=fact)
            text = f"{verb} element {rec.index}"
            if won:
                text += f" via {won[0]}"
            return DriverResult(ok=True, text=text, app=app, effect=fact)

        return _guarded(verb, guarded)

    def click(
        self,
        app: AppRef,
        rec: "ElementRec | None",
        req: ClickRequest,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> DriverResult:
        """Press an element through UIA, or move the real cursor for ``global``.

        ``req.method`` is CONCRETE here (``policy.resolve_click_method`` ran at the
        dispatch chokepoint), so this method never chooses one — and in particular
        can never select the pointer-warping path on its own.

        Two methods are REFUSED BY NAME rather than downgraded. ``app_post`` and
        ``sky_click`` are macOS routes with no Windows equivalent, and the only
        approximation available for either is the global pointer — substituting it
        would hand the model the operator's cursor for a call that never asked for
        it. ``auto`` + coordinates arrives here as an ``accessibility`` click with
        ``resolved_from`` set when the dispatcher matched the control the hit test
        found on top at the point (:meth:`point_target`) to a record, and is pressed
        by :meth:`_press_point`; it is refused otherwise for the same reason: ``auto``
        must never resolve onto a pointer-moving method, and on Windows that is the
        only coordinate route there is.

        A non-LEFT button on the ELEMENT path is refused on the same principle. The
        pattern ladder would activate the control instead, a different action than
        the model asked for, which is exactly what macOS's ``AXShowMenu``-only
        right-button ladder exists to avoid; why ``ShowContextMenu`` does not serve it
        is at :data:`_REFUSE_ELEMENT_BUTTON`. Every button is honoured on the
        coordinate path, where a real click with it is what ``global`` means.
        """

        def run() -> DriverResult:
            if req.method == CLICK_METHOD_ACCESSIBILITY:
                if rec is None:
                    return DriverResult(ok=False, text=REFUSAL_ACCESSIBILITY_NEEDS_INDEX)
                if req.button != MOUSE_BUTTON_LEFT:
                    return DriverResult(ok=False, text=_element_button_refusal(app, rec, req))
                if req.resolved_from is not None:
                    return self._press_point(app, rec, req, budget)
                result = self._press_element(app, rec, budget)
                row = point_click_windows.selects(rec, req.count) and ACTION_SELECT in rec.actions
                if row and result.ok and result.text.endswith(" via Invoke"):
                    return replace(result, text=result.text + _NOTE_ROW_INVOKED)
                return result
            if req.method == CLICK_METHOD_AUTO or (
                req.requested_method == CLICK_METHOD_AUTO and req.method == CLICK_METHOD_APP_POST
            ):
                # Only reachable with coordinates the dispatcher did not resolve to a
                # control (a non-left button or more than 2 clicks): ``auto`` +
                # element_index and a resolved point are ``accessibility``, served
                # above. Tested before ``app_post`` because that is what the
                # dispatcher resolves ``auto`` + coordinates onto, and the model never
                # named it.
                return DriverResult(ok=False, text=_REFUSE_AUTO_POINT)
            if req.method == CLICK_METHOD_APP_POST:
                return DriverResult(ok=False, text=_REFUSE_APP_POST)
            if req.method == CLICK_METHOD_SKY_CLICK:
                return DriverResult(ok=False, text=_REFUSE_SKY_CLICK)
            if req.method == CLICK_METHOD_GLOBAL:
                if req.point is None:
                    return DriverResult(ok=False, text=ERR_POINT_REQUIRED.format(method=req.method))
                return self._click_global(app, req)
            return DriverResult(ok=False, text=ERR_UNKNOWN_CLICK_METHOD.format(method=req.method))

        return _guarded("click", run)

    def _press_element(
        self,
        app: AppRef,
        rec: ElementRec,
        budget: "SnapshotRequest | None",
        *,
        confirm: "Callable[[Any], str | None] | None" = None,
    ) -> DriverResult:
        """The pattern ladder: Invoke, then Toggle / Select, then the legacy default.

        No rung moves the pointer, sends a keystroke or writes focus: the provider
        performs the action inside the target application. This is why an
        element-addressed click is the SAFE form on Windows and the one ``auto``
        resolves to. The app may still bring itself forward with focus in response
        (an ``Invoke`` on a background Edge window did), which no rung can prevent.
        A control that reads disabled live is refused before any rung, as ``a press``,
        and a rung the provider answers with "disabled" is named in the text that says
        the call was sent (:mod:`disabled_windows`).

        Every rung here is a LEFT-button activation; :meth:`click` refuses any other
        button before reaching this method, because activating the control instead
        would be a different gesture than the one requested.

        The order is by SPECIFICITY, not by likelihood. ``Invoke`` means "activate
        this control" and is unambiguous; ``DoDefaultAction`` performs whatever the
        provider nominated and sits last for exactly that reason. A rung is tried
        only when the previous pattern is ABSENT — never when it was present and
        FAILED, because a failure means the right action was attempted and rejected,
        and falling onward would perform a different gesture than the one requested.

        The winning rung is NAMED in the result, matching the macOS driver: a press
        that landed as ``Toggle`` flipped a checkbox, and "pressed element 3" alone
        does not say so — the model would have to re-read the tree to find out what
        its own call did.
        """
        won: list[str] = []

        def ladder(element: Any) -> "int | None":
            for name, attempt in (
                ("Invoke", windows_ffi.invoke_element),
                ("Toggle", windows_ffi.toggle_element),
                (point_click_windows.RUNG_SELECT, windows_ffi.select_element),
                ("LegacyIAccessible.DoDefaultAction", windows_ffi.do_default_action),
            ):
                hr = attempt(element)
                # ``None`` is "this element does not implement that pattern" and is
                # the ONLY condition that advances; an int means the method RAN and
                # its HRESULT is the verdict, success or not.
                if hr is not None:
                    won.append(name)
                    return hr
            return None

        return self._element_action(
            app,
            rec,
            "pressed",
            ladder,
            budget=budget,
            won=won,
            action=_ACTION_PRESS,
            absent=_ERR_NO_PATTERN,
            confirm=confirm,
        )

    def _press_point(
        self,
        app: AppRef,
        rec: ElementRec,
        req: ClickRequest,
        budget: "SnapshotRequest | None",
    ) -> DriverResult:
        """Press *rec*, the control the dispatcher found under ``req.resolved_from``.

        The point is checked FIRST, and nothing is sent when it fails: another window
        may have come on top of it since it was resolved, so a press now would act on a
        control the operator cannot see. ``hwnd_owns_point`` runs in the DPI scope the
        coordinate was taken in. Then, on the live element resolved for *rec* and once
        its ``IsEnabled`` read passed, :func:`point_hit_windows.confirm` runs the hit
        test again, the last read before the pattern, and refuses unless
        ``CompareElements`` says the control on top is that element, so no pattern
        runs on a control other than the one under the point. Then
        :mod:`point_click_windows` picks the rung (a single click on a list or tree
        item selects it, everything else runs :meth:`_press_element`'s ladder), and
        the result names the control and the point. No pointer moves on any branch.
        """
        assert req.resolved_from is not None  # checked by the caller
        x, y = req.resolved_from
        with windows_ffi.dpi_awareness_scope():
            owned = apps_windows.hwnd_owns_point(app, x, y)
        if not owned:
            return DriverResult(ok=False, text=_point_refusal(app, x, y))

        def confirm(element: Any) -> "str | None":
            return point_hit_windows.confirm(app, (x, y), element, rec, req.resolved_to)

        if point_click_windows.selects(rec, req.count):
            result = self._element_action(
                app,
                rec,
                "pressed",
                windows_ffi.select_element,
                budget=budget,
                won=[point_click_windows.RUNG_SELECT],
                absent=point_click_windows.ERR_NO_SELECT,
                confirm=confirm,
            )
        else:
            result = self._press_element(app, rec, budget, confirm=confirm)
        return point_click.named(result, rec, x, y)

    def _click_global(self, app: AppRef, req: ClickRequest) -> DriverResult:
        """THE pointer-moving path: warp the operator's real cursor and click.

        Confined to the authorized window FIRST. A ``SendInput`` mouse event carries
        no hwnd and lands on whatever owns the pixel, so naming an allowed app while
        passing coordinates over a denied one (a terminal, a password manager) would
        pass ``policy.check_app`` on app A and click app B. ``hwnd_owns_point``
        compares top-level HANDLES rather than pids, because one broker process
        fronts many packaged apps here.

        Both the check and the click run inside ONE DPI awareness scope, and that is
        load-bearing: the virtual-screen metrics a coordinate is normalized against
        are themselves virtualized, measured as (1536, 960) unaware against
        (1920, 1200) aware on a 125% display. Normalizing in the wrong state puts
        the click ~25% off — far enough to land in another window, which the
        confinement check cannot catch because it agreed with the click.
        """
        assert req.point is not None  # checked by the caller
        x, y = req.point

        def elsewhere() -> "str | None":
            return None if apps_windows.hwnd_owns_point(app, x, y) else _point_refusal(app, x, y)

        def run() -> DriverResult:
            with windows_ffi.dpi_awareness_scope():
                if refused := elsewhere():
                    return DriverResult(ok=False, text=refused)
                # Again right before each press of a call that asked nobody: its look at the
                # control waits for the app. And before each further click of any call, since the
                # one before can close the window over another app's.
                with served_call.asking_last(elsewhere, later=elsewhere):
                    windows_ffi.post_mouse_click(x, y, button=req.button, count=req.count)
            return DriverResult(
                ok=True,
                text=(
                    f"{req.button}-clicked ({int(x)}, {int(y)}) in "
                    f"{app.bundle_id or app.name} {req.count}x"
                ),
                app=app,
            )

        return _guarded("click", run)

    def drag(self, app: AppRef, req: DragRequest) -> DriverResult:
        """Drag between two screen points with the REAL cursor.

        Coordinate-only by construction — a drag's meaning IS the path between two
        points, and no UIA pattern expresses that. So unlike a click there is no
        safe element form to prefer, and every drag here moves the pointer.

        **Which is why the method must be ``global`` EXPLICITLY.**
        ``DragRequest.method`` defaults to ``app_post``, the macOS app-scoped route
        that moves no pointer — and ``moves_pointer`` is ``False`` for it, so the
        upstream SEL audit and the cursor-motion overlay both skip a call carrying
        that default. On macOS that is honest; here the only drag route available is
        the real cursor, so accepting the default would warp the operator's pointer
        on a call that was never audited as doing so. Refusing keeps
        ``moves_pointer`` a true statement about what actually happens, which is what
        every gate upstream reads.

        **EVERY point of the path is confined, not just the endpoints.** The endpoints
        alone were sufficient while a drag was a straight two-point gesture, because a
        chord between two points inside one rectangle stays inside it. A ``curved``
        path does not: its arc bows AWAY from the chord (up to 110px, see
        ``types.CURVE_AMOUNT_MAX``), so a stroke between two authorized points near an
        edge can bow out over the window beside it — and a pointer travelling with the
        button held across another application is a drag through that application.
        Confining the whole path is what keeps "a drag stays inside the authorized
        window" true for the shape that made it false.
        """

        def run() -> DriverResult:
            if req.method != CLICK_METHOD_GLOBAL:
                return DriverResult(ok=False, text=_REFUSE_DRAG_METHOD.format(method=req.method))
            points = cursor_motion.drag_points(req.start, req.end, steps=req.steps, path=req.path)

            def elsewhere() -> "str | None":
                outside = (at for at in points if not apps_windows.hwnd_owns_point(app, *at))
                return next((_point_refusal(app, *at) for at in outside), None)

            with windows_ffi.dpi_awareness_scope():
                if refused := elsewhere():
                    return DriverResult(ok=False, text=refused)
                # Again right before the press of a call that asked nobody: its look at what is at
                # both ends waits for the app.
                with served_call.asking_last(elsewhere):
                    windows_ffi.post_mouse_drag(
                        req.start, req.end, button=req.button, points=points
                    )
            shape = (
                "" if len(points) <= 2 else DRAG_SHAPE_NOTE.format(count=len(points), path=req.path)
            )
            return DriverResult(
                ok=True,
                text=(
                    f"dragged from ({int(req.start[0])}, {int(req.start[1])}) to "
                    f"({int(req.end[0])}, {int(req.end[1])}){shape}"
                ),
                app=app,
            )

        return _guarded("drag", run)

    def _focus(
        self,
        app: AppRef,
        rec: ElementRec,
        budget: "SnapshotRequest | None",
        *,
        instead: str = "",
    ) -> "tuple[DriverResult | None, bool | None]":
        """Move keyboard focus to *rec*. Returns the refusal or ``None``, and the
        ``took_focus`` that outcome reports.

        **Windows is asked first whether it takes input for this session**
        (``windows_desktop.input_desktop_reachable``), because the keystrokes that follow
        this write cannot be sent while the screen is locked, the session is
        disconnected or a secure prompt is showing. Measured there without the check,
        the write took about 2 s and the call was then refused as the element not taking
        focus, which names the wrong cause. A False answer refuses at once with focus
        untouched (``took_focus`` False), followed by *instead*, the verb's own
        alternative; True or an unreadable answer writes focus as before. A focus
        refusal past the check asks again, so a session that stopped taking input
        meanwhile is named instead of the element. Only the two focus-first routes come
        here (``type_text`` and ``press_key`` by element): no other route asks before
        sending.

        **Refusing on a focus failure is a security requirement, not robustness.**
        ``policy.check_input_target`` cleared the element the model ADDRESSED — that
        is where ``ElementRec.secure`` comes from — so if focus did not move,
        ``SendInput`` delivers to whatever the application already had focused, which
        can be the password field the check just refused to write into. Typing blind
        past a failed aim is the one case where "best effort" defeats the
        secure-field floor.

        The flag is ``True`` once focus is held, ``False`` for a refusal before the
        request or one the provider failed, and ``None`` for a request it accepted on
        an element that does not hold focus afterwards. That focus may have gone to a
        child or a dialog of the app, and Windows keyboard focus is the operator's, so
        the refusal says it may have moved rather than nothing. A request that got no
        answer before the client's timeout (``UIA_E_TIMEOUT``) reports ``None`` for
        the same reason: the provider may have moved focus before it stopped answering.
        """
        if windows_desktop.input_desktop_reachable() is False:
            reason = windows_desktop.INPUT_DESKTOP_REASON
            text = _REFUSE_NO_INPUT_DESKTOP.format(reason=reason, instead=instead)
            return DriverResult(ok=False, text=text), False
        # for_write: focus is what makes the following keystrokes land here, so a
        # field that masks its value must refuse the focus rather than the typing.
        with self._addressed(app, rec, budget, for_write=True) as element:
            if isinstance(element, DriverResult):
                return element, False
            hr = windows_ffi.set_element_focus(element)
            if hr != windows_ffi.S_OK:
                failed = _ERR_FOCUS_FAILED.format(
                    index=rec.index, app=app.bundle_id or app.name, hr=hr & 0xFFFFFFFF
                )
                return DriverResult(ok=False, text=_unless_input_lost(failed)), (
                    None if hr == windows_ffi.UIA_E_TIMEOUT else False
                )

            # ``S_OK`` means the REQUEST was accepted, not that focus moved. A provider
            # may redirect it (a container handing focus to a child, a dialog pulling it
            # back) and still answer success — measured on a real window whose focus
            # stayed put across an S_OK ``SetFocus``. So the flag is read back LIVE off
            # the element we aimed at, and anything but an explicit True refuses. A web page
            # moves the focus after it said yes, so it is asked again for a moment.
            #
            # Fails CLOSED, and that is the point: ``SendInput`` follows whatever holds
            # focus, so an unverified aim delivers the keystrokes to a control the
            # policy check never saw — which can be the password field it just refused.
            def held() -> bool:
                return windows_ffi.element_has_focus(element)

            if effect.reread_late(held, bool):
                # While that was waited for, the field can have started to mask its value. The
                # focus is read last: the keys follow it, once the send has asked for a Stop.
                try:
                    why = snapshot_windows.secure_refusal(app, rec, element)
                except windows_ffi.UiaTimedOut:
                    why = str(stuck_windows.not_responding(app.bundle_id or app.name))
                if why:
                    return DriverResult(ok=False, text=why), True
                if held():
                    return None, True
            unheld = _ERR_FOCUS_NOT_HELD.format(index=rec.index, app=app.bundle_id or app.name)
            return DriverResult(ok=False, text=_unless_input_lost(unheld)), None

    def type_text(
        self,
        app: AppRef,
        rec: "ElementRec | None",
        text: str,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> DriverResult:
        """Type *text* as Unicode key events, taking keyboard focus.

        The result REPORTS the focus take (``took_focus``). A model told only "typed
        12 characters" would not know the operator's caret is now somewhere else,
        and the operator is the one who finds out.

        Unicode events rather than a per-character VK lookup: layout-independent, and
        able to emit characters no single US keystroke reaches. A VK table would type
        the wrong character on a non-US layout, silently.

        **The element route asks Windows first whether it takes input at all**, because
        it writes focus before it sends (:meth:`_focus`). A False answer refuses at once
        with focus untouched, and names ``computer_set_value``, which was measured still
        writing a field while the screen was locked.
        """
        focused: "bool | None" = False

        def run() -> DriverResult:
            nonlocal focused
            words, left_out = line_breaks.without_edges(
                line_breaks.typed(text), line_breaks.WHY_LINES_UNKNOWN
            )
            if rec is not None:
                refusal, focused = self._focus(app, rec, budget, instead=_SET_VALUE_STILL_WRITES)
                if refusal is not None:
                    return refusal
            with windows_ffi.dpi_awareness_scope():
                # Raises when Windows accepted none of the records: nothing was typed.
                sent = windows_ffi.send_text(words)
            target = "the focused element" if rec is None else f"element {rec.index}"
            if sent < len(words):
                # A short accept means the system input queue rejected the tail, so
                # the field may hold a PARTIAL value, even at 0 whole characters.
                # Reporting success would leave the model believing it typed something
                # it did not.
                short = _ERR_TEXT_SHORT.format(sent=sent, total=len(words))
                counted = line_breaks.counted(text, words)
                return DriverResult(ok=False, text=f"{short}. {counted}" if counted else short)
            return DriverResult(
                ok=True,
                text=f"typed {len(words)} character(s) into {target}"
                f"{left_out}{line_breaks.as_characters(words)}",
                app=app,
            )

        result = _guarded("type_text", run)
        # Reported on a refusal too: one that came after the focus write (a short
        # accept, a failed send) left the operator's caret there as surely as a
        # success, and the service says so on both. A focus request accepted on an
        # element that does not hold focus reports ``None`` (see ``_focus``).
        return replace(result, took_focus=focused)

    def press_key(
        self,
        app: AppRef,
        rec: "ElementRec | None",
        key: str,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> DriverResult:
        """Send one key chord, taking keyboard focus.

        The spec is re-parsed through ``keymap.parse_spec`` rather than trusted: the
        dispatch chokepoint already validated it, but this driver is reachable from
        the CLI harness and from tests, and a keystroke is the one thing that must
        never be synthesized from an unvalidated string.

        The element route asks Windows first whether it takes input at all, as
        ``type_text``'s does (:meth:`_focus`): measured while the screen was locked, the
        session disconnected and a secure prompt showing, it otherwise waited about 2 s
        and then blamed the element for not taking focus.
        """
        focused: "bool | None" = False

        def run() -> DriverResult:
            nonlocal focused
            spec = keymap.parse_spec(key)
            if rec is not None:
                refusal, focused = self._focus(app, rec, budget)
                if refusal is not None:
                    return refusal
            with windows_ffi.dpi_awareness_scope():
                windows_ffi.send_key_chord(spec.key, sorted(spec.modifiers))
            return DriverResult(ok=True, text=f"sent {key}", app=app)

        result = _guarded("press_key", run)
        # On a refusal too, as in ``type_text``: a chord refused after the focus write
        # (one holding ``fn``, which has no virtual-key code) still moved the caret.
        return replace(result, took_focus=focused)

    def set_value(
        self,
        app: AppRef,
        rec: ElementRec,
        value: str,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> DriverResult:
        """Write a field through ``ValuePattern``: no focus write, no pointer.

        THE preferred way to enter text on Windows, and the reason it is preferred is
        structural rather than stylistic: it neither writes the operator's focus nor
        moves their cursor, and it sends no keystroke, so it is the text route with the
        least reach outside the target control. It is not free of side effects: WPF,
        XAML and Chromium hosts can bring their own window forward while they handle
        ``SetValue``.

        It runs through :meth:`_element_action`, so the element-gone, disabled and
        generic refusals are the other pattern verbs'. ``for_write`` asks for the live
        secure re-read, because this is the verb that writes a value and the field may
        have started masking since the model saw it. ``E_ACCESSDENIED`` is the field
        saying it is read-only, its own refusal because the next move differs. A
        ``SetValue`` that returns ``UIA_E_TIMEOUT`` may have landed, so it reports ok with
        the timed-out Effect. A drop-down can answer success and keep its choice, so what
        it shows is read before and after: one that still shows the old value refuses, and
        one that shows another one than the one sent says so.
        """
        old: "str | None" = None
        shows: "str | None" = None

        def read_only(hr: int) -> "str | None":
            if hr != windows_ffi.E_ACCESSDENIED:
                return None
            return _ERR_READ_ONLY.format(index=rec.index, app=app.bundle_id or app.name)

        def write(element: Any) -> "int | None":
            nonlocal old, shows
            old = _list_shows(rec, element)
            hr = windows_ffi.set_element_value(element, value)
            if hr == windows_ffi.S_OK and old not in (None, value):
                # The value was sent, so a read without an answer now is no refusal.
                with suppress(windows_ffi.UiaTimedOut):
                    shows = effect.reread_late(
                        lambda: _list_shows(rec, element), lambda now: now in (None, value)
                    )
            return hr

        result = self._element_action(
            app,
            rec,
            "set value",
            write,
            budget=budget,
            action="Value.SetValue",
            absent=_ERR_NO_VALUE_PATTERN,
            for_write=True,
            failure=read_only,
            done=DriverResult(ok=True, text=f"set element {rec.index}", app=app),
        )
        if shows in (None, value):
            return result
        if shows == old:
            unchanged = _ERR_LIST_KEPT.format(index=rec.index, app=app.bundle_id or app.name)
            return DriverResult(ok=False, text=unchanged)
        return replace(result, text=result.text + _NOTE_LIST_OTHER)

    def scroll(
        self,
        app: AppRef,
        rec: ElementRec,
        direction: str,
        pages: float,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> DriverResult:
        """Scroll through ``ScrollPattern``: no pointer move, no keystroke, no focus write.

        *rec* itself scrolls when it can on the requested axis, otherwise its nearest
        container that does: :mod:`scroll_windows` holds that rule, the one
        ``LargeIncrement`` or ``LargeDecrement`` page it sends per whole unit of
        *pages*, and the wording. The lookup walks at :meth:`_action_budget`, as every
        verb's does, and returns the element's containers from the same walk.
        """

        def run() -> DriverResult:
            wanted = direction.strip().lower()
            amounts = _SCROLL_AXES.get(wanted)
            if amounts is None:
                return DriverResult(
                    ok=False,
                    text=_ERR_UNKNOWN_DIRECTION.format(
                        direction=direction, supported=", ".join(sorted(_SCROLL_AXES))
                    ),
                )
            name = app.bundle_id or app.name
            lookup = self._action_budget(budget)
            with snapshot_windows.addressed_chain(app, rec, lookup) as chain:
                if isinstance(chain, DriverResult):
                    return chain
                if not chain:
                    return DriverResult(
                        ok=False, text=_ERR_PATH_CHANGED.format(index=rec.index, app=name)
                    )
                result = scroll_windows.scroll(app, rec, chain, wanted, amounts, pages)
            if result is None:
                return DriverResult(
                    ok=False,
                    text=_ERR_NO_SCROLL.format(index=rec.index, app=name, direction=wanted),
                )
            return result

        return _guarded("scroll", run)

    def perform_action(
        self,
        app: AppRef,
        rec: ElementRec,
        action: str,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> DriverResult:
        """Perform one NAMED action from :data:`SUPPORTED_ACTIONS`.

        A closed vocabulary, deliberately. The obvious implementation — pass the
        caller's string to ``LegacyIAccessiblePattern`` — would be an un-gated write
        path: that interface also exposes ``SetValue``, and it sits on nearly every
        node of a real Win32 tree, so a free-form action could write the password
        field ``set_value`` is refused on. Each name below maps to ONE specific
        pattern method instead, and the Legacy interface's ``SetValue`` slot is not
        bound anywhere in this package.
        """

        def run() -> DriverResult:
            wanted = action.strip().lower()
            if wanted not in SUPPORTED_ACTIONS:
                return DriverResult(
                    ok=False,
                    text=_ERR_UNKNOWN_ACTION.format(
                        action=action,
                        index=rec.index,
                        supported=", ".join(SUPPORTED_ACTIONS),
                    ),
                )
            if wanted == ACTION_PRESS:
                return self._press_element(app, rec, budget)
            if wanted == ACTION_TOGGLE:
                return self._element_action(
                    app,
                    rec,
                    "toggled",
                    windows_ffi.toggle_element,
                    budget=budget,
                    action="Toggle",
                    absent=_no_pattern(wanted),
                )
            if wanted == ACTION_SELECT:
                return self._element_action(
                    app,
                    rec,
                    "selected",
                    windows_ffi.select_element,
                    budget=budget,
                    action=point_click_windows.RUNG_SELECT,
                    absent=_no_pattern(wanted),
                )
            expand = wanted == ACTION_EXPAND
            return self._element_action(
                app,
                rec,
                "expanded" if expand else "collapsed",
                lambda element: windows_ffi.expand_element(element, expand=expand),
                budget=budget,
                action="ExpandCollapse.Expand" if expand else "ExpandCollapse.Collapse",
                absent=_no_pattern(wanted),
            )

        return _guarded("perform_action", run)

    def close(self) -> None:
        """Release every worker thread's COM client. Safe to call repeatedly.

        ``release_all_clients`` rather than ``reset_thread_state``: ``close`` runs
        on the caller's thread (the event loop) during a backend swap, while the
        clients were created on pooled worker threads whose thread-local state it
        cannot reach. A thread-local-only reset would release none of them, and
        the swap would leave the old driver's clients live.
        """
        try:
            windows_ffi.release_all_clients()
        except Exception:
            logger.debug("releasing the UI Automation clients failed", exc_info=True)
