"""Every result, refusal and note text of the built-in Linux driver, and how a failure is worded.

``linux_driver`` is the import path: it serves each name here as ``linux_driver.<name>``
(see :mod:`kiro_crew._facade_mirror`). The other owners of the driver import their texts
from here, so one sentence has one home. No text repeats an exception's own message,
which may carry a reply from an app.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from kiro_crew.computer_use.types import AppRef, ComputerUseError, DriverResult

logger = logging.getLogger("kiro_crew.computer_use.linux_driver")

#: Protocol errors that mean the window or a child of it went away mid-call.
_X11_GONE_CODES = frozenset({3, 8, 9})

# ---------------------------------------------------------------------------
# Texts
# ---------------------------------------------------------------------------

#: The Effect line says a posted event cannot be confirmed, so this note does not.
POSTED_NOTE = "; the pointer did not move, and some apps ignore posted clicks"

_ERR_NO_WINDOW = (
    "the {app} window this call addresses is no longer on screen. Call computer_list_apps "
    "to see what is running"
)
#: Said with a listing that could not read every app in full (``Listing.cut``), and
#: after a failed app lookup on that listing, so a missing app never reads as closed.
_NOTE_WINDOWS_CUT = (
    "Some windows may be missing: {count} app(s) could not be read in full. Close "
    "windows you do not need, then list again."
)
#: ``computer_list_windows`` on a Wayland desktop (routes ``wa`` and ``wx``): the desktop
#: tells an app nothing about which of its windows are on the screen, and every listing
#: says that a window off the screen is not listed. Given before any window is read.
_ERR_LIST_WINDOWS_WAYLAND = (
    "computer_list_windows does not work on a Wayland desktop: the desktop does not "
    "report which of an app's windows are on the screen, so they cannot be listed. "
    "computer_list_apps and computer_get_state on the app still work"
)
#: A launch refused because an app running the resolved program could not be read in
#: full: its window may be among the ones left out, and a launch never makes a second copy.
_ERR_LAUNCH_UNREAD = (
    "'{app}' is already running, but its windows could not all be read, so it was NOT "
    "launched again."
)
_ERR_ATSPI_BUSY = (
    "another computer-use call is still reading the accessibility tree; try again in a moment"
)
#: The one refusal routes ``wa`` and ``wx`` give every verb that needs raw input. It
#: names element_index and never computer_get_state: the snapshot the model holds
#: already has the indices, and another one would only lead back to this refusal.
_ERR_NO_RAW_INPUT = (
    "on this Wayland desktop Kiro Crew sends no raw input, so coordinate clicks, drags, "
    "key presses and typing outside a text field are not available. Address a control "
    "by its element_index instead: computer_click presses it, computer_type_text and "
    "computer_set_value write into a text field, and computer_scroll and "
    "computer_perform_action act on it"
)
_ERR_NO_RECENT_TREE = (
    "there is no recent tree of {app} to resolve element {index} against. Call "
    "computer_get_state first"
)
_ERR_STATUS = "the Linux driver could not check this desktop session ({error})"
_ERR_X11_TIMEOUT = "the X server did not answer in time during {label}; nothing more was sent"
_ERR_X11_LOST = "the connection to the X server was lost during {label}; nothing was re-sent"
_ERR_X11_GONE = (
    "the window changed, closed or was minimized during {label}. Call computer_get_state "
    "again, and restore the window if it is minimized"
)
_ERR_X11_REFUSED = "the X server refused a request during {label} ({name})"
_ERR_DBUS_TIMEOUT = (
    "an application did not answer an accessibility request in time during {label}; "
    "nothing was re-sent"
)
_ERR_DBUS_LOST = "the accessibility bus connection was lost during {label}; nothing was re-sent"
_ERR_DBUS_REFUSED = "the accessibility bus refused a request during {label} ({name})"

_ERR_MIDDLE_BUTTON = (
    "a middle-button click cannot be delivered to element {index} in {app}: AT-SPI has no "
    "action for it. Use click_method 'app_post' with coordinates"
)
#: AT-SPI focus on a text field is what a click there does, and GTK 3 also raises and
#: activates the field's window to give it. The focus take itself is the service's
#: note; the raise is said here.
_RESULT_FOCUSED_FIELD = (
    "focused element {index} (a text field takes focus rather than a press), and its "
    "window may have come to the front"
)
_ERR_FOCUS_NOT_HELD = (
    "element {index} in {app} did not take keyboard focus (the request succeeded but the "
    "element does not hold it), so no keystrokes were sent. Address the control that "
    "actually accepts typing, or use computer_set_value which needs no focus"
)
_RESULT_PRESSED = "pressed element {index} via '{name}'"
_ERR_NO_PRESS = (
    "element {index} in {app} advertises no action this driver can perform (tried "
    "{tried}). Try a parent or child element from computer_get_state"
)
_RESULT_MENU = "opened the context menu of element {index} via '{name}'"
_ERR_NO_MENU = (
    "element {index} in {app} advertises no context-menu action, so a right-click on it "
    "cannot be delivered without the pointer. Use click_method 'app_post' with "
    "coordinates, or address the command directly"
)
_REFUSE_SKY_CLICK = (
    "click_method 'sky_click' is macOS-only (a private window-server path with no X11 "
    "equivalent). Use an element_index, click_method 'app_post', or name click_method "
    "'global'"
)
_RESULT_POSTED_CLICK = "{button}-clicked ({x}, {y}) in {app} {count}x by a posted X event"
_ERR_POINT_RANGE = "the point ({x:g}, {y:g}) is outside the range of X screen coordinates"
_RESULT_GLOBAL_CLICK = "{button}-clicked ({x}, {y}) in {app} {count}x"
_REFUSE_DRAG_ACCESSIBILITY = (
    "a drag moves through screen points, and accessibility has no action for that, so "
    "click_method 'accessibility' cannot drag. Use click_method 'app_post', or name "
    "click_method 'global'"
)
_ERR_FLATPAK_NO_FRAME = (
    "{app} runs in a Flatpak sandbox, which reaches the accessibility bus through a proxy "
    "process, so Kiro Crew cannot tie its accessibility tree to its window. It cannot be "
    "read or captured; coordinate clicks still work"
)
#: Route ``wx``: an X window whose tree cannot be read. Nothing else reaches it there,
#: since the route captures nothing and sends no raw input.
_ERR_NO_TREE_OBSERVED = (
    "{app} publishes no accessibility tree for this window, so Kiro Crew cannot read its "
    "controls or prove it has no password field. On this Wayland desktop Kiro Crew "
    "captures no window and sends no raw input, so it cannot use this window"
)
_ERR_FLATPAK_OBSERVED = (
    "{app} runs in a Flatpak sandbox, which reaches the accessibility bus through a proxy "
    "process, so Kiro Crew cannot tie its accessibility tree to its window. On this "
    "Wayland desktop Kiro Crew captures no window and sends no raw input, so it cannot "
    "use this window"
)
#: A route's no-tree ``reason`` with the switch named: no application on the bus has
#: the window's pid, and that process was started with ``NO_AT_BRIDGE`` set. It says
#: what the switch does and never claims it is the cause.
_ERR_BRIDGE_OFF = (
    "{reason}. {app} was started with NO_AT_BRIDGE set in its environment, which "
    "turns an app's accessibility bridge off. To read it, close it, then start it "
    "with computer_launch_app or with NO_AT_BRIDGE unset"
)
_RESULT_POSTED_DRAG = "dragged from ({x0}, {y0}) to ({x1}, {y1}){shape} by posted X events"
_RESULT_GLOBAL_DRAG = "dragged from ({x0}, {y0}) to ({x1}, {y1}){shape}"

_ERR_NEEDS_INDEX = (
    "{tool} needs an element_index from computer_get_state on Linux, so the keys go to a "
    "control Kiro Crew has checked"
)
_ERR_READ_ONLY = "element {index} in {app} is read-only"
_ERR_UNITS_UNKNOWN = (
    "typing non-ASCII text into {app} needs to know how its toolkit ({toolkit}) counts "
    "characters, and Kiro Crew does not. Use computer_set_value instead"
)
_RESULT_TYPED = "typed {n} character(s) into element {index}"
_ERR_TAB_OR_BREAK = (
    "the text contains a Tab or a line break, which would move keyboard focus out of "
    "element {index} part way through. Send the text in parts, with computer_press_key "
    "for 'tab' or 'return'"
)
_ERR_CAPS_LOCK = (
    "Caps Lock is on, so typed letters would arrive in the wrong case. Turn Caps Lock off, "
    "or use computer_set_value"
)
_ERR_HELD = (
    "a modifier key ({names}) is held down on this keyboard right now, so keystrokes sent "
    "now would combine with it. Try again when no key is held"
)
_ERR_NO_KEY_FOCUS = (
    "element {index} in {app} did not take keyboard focus, so no keystrokes were sent. "
    "Address the control that accepts typing, or use computer_set_value, which needs no "
    "focus"
)
_RESULT_SENT = "sent {key}"
_RESULT_SET = "set element {index}"
_ERR_READS_DIFFERENTLY = (
    "element {index} in {app} now reads differently than requested; check it with "
    "computer_get_state"
)
_ERR_NOT_A_NUMBER = "element {index} in {app} takes a number, and '{value}' is not one"
_RESULT_SET_NUMBER = "set element {index} to {actual:g}"
_ERR_NO_VALUE = (
    "element {index} in {app} has no settable value. Use computer_type_text to send "
    "keystrokes to it instead"
)
_ERR_UNKNOWN_DIRECTION = "unknown scroll direction {direction!r}. Supported: {supported}"
_ERR_SCROLL_PAGES = "pages must be a number from {low:g} to {high:g}"
_ERR_NO_SCROLL = (
    "element {index} in {app} does not scroll on that axis. Scroll a parent container, or "
    "check the element list for one with a scrollbar"
)
_ERR_AT_EDGE = "element {index} in {app} is already at its {edge} edge"
_RESULT_SCROLLED = "scrolled element {index} {direction} {pages:g} page(s)"
_ERR_UNKNOWN_ACTION = "unknown action {action!r} for element {index}. Supported: {supported}"
_ERR_NOT_OFFERED = "element {index} in {app} does not offer '{action}'. It offers: {offered}"
_RESULT_ACTION = "{verb} element {index} via '{name}'"

#: Each vocabulary action: the noun a refusal names it by, and the verb its result uses.
_ACTION_WORDS: dict[str, tuple[str, str]] = {
    "press": ("press", "pressed"),
    "toggle": ("toggle", "toggled"),
    "select": ("selection", "selected"),
    "expand": ("expansion", "expanded"),
    "collapse": ("collapse", "collapsed"),
    "showmenu": ("menu opening", "opened the menu of"),
}
_VERB_PRESS = "press"
_VERB_MENU = "context menu"

_WHAT_GLOBAL_CLICK = "a click that moves the real cursor"
_WHAT_GLOBAL_DRAG = "a drag that moves the real cursor"
_WHAT_TYPING = "typing into a control that cannot take text directly"
_WHAT_KEY = "a key press"


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _label(app: AppRef) -> str:
    return app.bundle_id or app.name


def _fail(text: str) -> DriverResult:
    return DriverResult(ok=False, text=text)


def failure_text(label: str, exc: BaseException) -> str | None:
    """The model-facing sentence for an X11 or D-Bus failure that ended *label*.

    Texts name what failed and that nothing was re-sent; none repeats an
    exception's own message, which may carry a reply from an app. ``None`` for
    any other exception: a ``ComputerUseError`` already carries its sentence, and
    the shared guard reports the rest by the verb and the exception's type.
    """
    try:
        from kiro_crew import dbus_client
        from kiro_crew.computer_use import x11_wire as xw
    except Exception:  # noqa: BLE001 - a broken install keeps the failure it had
        return None
    if isinstance(exc, xw.X11Timeout):
        return _ERR_X11_TIMEOUT.format(label=label)
    if isinstance(exc, xw.X11ConnectionLost):
        return _ERR_X11_LOST.format(label=label)
    if isinstance(exc, xw.X11RequestError):
        if exc.code in _X11_GONE_CODES:
            return _ERR_X11_GONE.format(label=label)
        return _ERR_X11_REFUSED.format(label=label, name=exc.name)
    if isinstance(exc, dbus_client.DBusTimeout):
        return _ERR_DBUS_TIMEOUT.format(label=label)
    if isinstance(exc, dbus_client.DBusConnectionLost):
        return _ERR_DBUS_LOST.format(label=label)
    if isinstance(exc, dbus_client.DBusError):
        return _ERR_DBUS_REFUSED.format(label=label, name=exc.name)
    return None


def _named(label: str, run: Callable[[], DriverResult]) -> Callable[[], DriverResult]:
    """*run*, with an X11 or D-Bus failure raised as the refusal :func:`failure_text` words.

    The shared guard keeps a ``ComputerUseError``'s own sentence and reports any
    other exception by its type, so this is where a transport failure gets its
    sentence, once per verb. Any other exception reaches the guard as it was.
    """

    def named() -> DriverResult:
        try:
            return run()
        except Exception as exc:
            text = failure_text(label, exc)
            if text is None:
                raise
            raise ComputerUseError(text) from exc

    return named
