"""Kiro Crew's built-in Linux driver: X11 for windows and input, AT-SPI for controls.

Selected only by ``driver: native`` in the keystone; ``auto`` keeps the
open-source driver on Linux. It works on a plain X11 session with the AT-SPI bus
running, and refuses everything else with the reason ``linux_session`` gives.

How each verb is delivered, and what it never does:

* **Controls go through AT-SPI.** Reading the tree, pressing a control, typing
  into a text field and setting a value run inside the target app through its
  accessibility bridge. The operator's pointer and keyboard focus do not move.
* **A coordinate click or drag is posted** to the app's own X window
  (``SendEvent``), so the pointer does not move either. X11 cannot confirm a
  posted event arrived, and some toolkits ignore posted events, so the result
  says to check.
* **The real pointer moves only for ``global``**, the method the model must
  name; ``auto`` never resolves onto it.
* **Keystrokes XTest must deliver take keyboard focus first** and verify it.
  A refused background route never falls back to one that moves focus or the
  pointer.

The driver reports a focus take or a pointer move (``DriverResult.took_focus``,
``DriverResult.moved_pointer``) and never words either: ``service`` adds the one
sentence for each, as it does for every driver.

Every public method returns a :class:`DriverResult` and never raises: each verb
runs in the guard the native drivers share (``backend.run_guarded``), after
:func:`_named` gives an X11 or D-Bus failure its sentence. One X
connection is opened per call and closed before it returns. The AT-SPI
connection is shared behind one lock; a dropped connection fails the call and is
reopened by the next one, and nothing is ever sent twice.

The platform modules are imported inside the methods, so importing this module
on macOS or Windows (the permission probe does) loads no X11 or D-Bus code.
"""

from __future__ import annotations

import contextlib
import logging
import os
import stat
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from kiro_crew.computer_use import cursor_motion, enable_state, floors, keymap
from kiro_crew.computer_use.backend import ComputerUseBackend
from kiro_crew.computer_use.backend import run_guarded as _guarded
from kiro_crew.computer_use.backend import run_launch
from kiro_crew.computer_use.types import (
    CLICK_METHOD_ACCESSIBILITY,
    CLICK_METHOD_APP_POST,
    CLICK_METHOD_AUTO,
    CLICK_METHOD_SKY_CLICK,
    DRAG_SHAPE_NOTE,
    ERR_APP_NOT_FOUND,
    ERR_POINT_NOT_OWNED,
    ERR_POINT_REQUIRED,
    ERR_UNKNOWN_CLICK_METHOD,
    ERR_UNKNOWN_MOUSE_BUTTON,
    LAUNCH_WINDOW_TIMEOUT_SECS,
    MAX_SCROLL_PAGES,
    MIN_SCROLL_PAGES,
    MOUSE_BUTTON_MIDDLE,
    MOUSE_BUTTON_RIGHT,
    PERMISSION_UNSUPPORTED,
    PLATFORM_LINUX,
    REFUSAL_ACCESSIBILITY_NEEDS_INDEX,
    REFUSAL_SECURE_TARGET,
    SCROLL_DIRECTIONS,
    TOOL_LIST_APPS,
    TOOL_PRESS_KEY,
    TOOL_TYPE_TEXT,
    AppRef,
    BackendStatus,
    ClickRequest,
    ComputerUseError,
    DragRequest,
    DriverResult,
    ElementRec,
    LaunchIdentity,
    PermissionProbe,
    SnapshotRequest,
)

if TYPE_CHECKING:
    from kiro_crew.computer_use.atspi_tree import AtspiClient, Node, Ref, WalkRefs
    from kiro_crew.computer_use.linux_session import X11Session
    from kiro_crew.computer_use.x11_windows import X11Window
    from kiro_crew.computer_use.x11_wire import X11Connection

logger = logging.getLogger(__name__)

DISPATCH_DEADLINE_SECS = 30.0
#: How old a walk may be when an action resolves an index against it. The
#: service re-walks right before every element action, so a fresh one is there.
INDEX_MAX_AGE_SECS = 30.0
#: How long a call waits for another call's use of the shared AT-SPI connection.
ATSPI_LOCK_WAIT_SECS = 25.0
STATUS_DEADLINE_SECS = 3.0
BOUNDS_DEADLINE_SECS = 3.0
#: Walks kept per thread; the oldest is dropped past this.
MAX_WALKS_PER_THREAD = 32
#: How long a launch waits for its new window's accessibility tree. A GTK 4 app
#: maps its window before it publishes the tree, and the launch snapshots at once.
LAUNCH_TREE_WAIT_SECS = 5.0
LAUNCH_TREE_POLL_SECS = 0.2

_MAX_TOOLKIT_CHARS = 32
_MAX_ECHO_CHARS = 64
#: Protocol errors that mean the window or a child of it went away mid-call.
_X11_GONE_CODES = frozenset({3, 8, 9})
#: X coordinates are signed 16-bit.
_X_COORD_MIN = -(1 << 15)
_X_COORD_MAX = (1 << 15) - 1
_TAB_AND_BREAKS = frozenset("\t\n\r")

# ---------------------------------------------------------------------------
# Texts
# ---------------------------------------------------------------------------

POSTED_NOTE = (
    "; the pointer did not move. X11 cannot confirm a posted click arrived, and some "
    "apps ignore posted clicks, so check the result with computer_get_state"
)

_ERR_NO_WINDOW = (
    "the {app} window this call addresses is no longer on screen. Call computer_list_apps "
    "to see what is running"
)
_ERR_ATSPI_BUSY = (
    "another computer-use call is still reading the accessibility tree; try again in a moment"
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


def _bounds(win: X11Window) -> tuple[float, float, float, float]:
    x, y, w, h = win.bounds
    return (float(x), float(y), float(w), float(h))


def _app_ref(win: X11Window) -> AppRef:
    return AppRef(
        name=win.wm_class or win.wm_instance or win.comm,
        pid=win.pid,
        bundle_id=win.flatpak_id or win.exe_name,
        window_id=win.xid,
        window_title=win.title,
    )


def _per_process(windows: Sequence[X11Window]) -> list[AppRef]:
    """One app per pid, in stacking order, each through ``floors.representative_window``.

    The dashboard's name is read once for the whole listing, not once per process.
    """
    grouped: dict[int, list[AppRef]] = {}
    for win in windows:
        grouped.setdefault(win.pid, []).append(_app_ref(win))
    if not grouped:
        return []
    bot_name = enable_state.dashboard_bot_name()
    out: list[AppRef] = []
    for refs in grouped.values():
        chosen = floors.representative_window(refs, bot_name=bot_name)
        if chosen is not None:
            out.append(chosen)
    return out


def _find_in(apps: Sequence[AppRef], query: str) -> AppRef | None:
    """The name ladder every driver resolves an app query with."""
    wanted = query.strip().casefold()
    if not wanted:
        return None
    for match in (
        lambda a: a.name.casefold() == wanted or a.bundle_id.casefold() == wanted,
        lambda a: a.window_title.casefold() == wanted,
        lambda a: a.name.casefold().startswith(wanted),
    ):
        hits = [a for a in apps if match(a)]
        if len(hits) == 1:
            return hits[0]
        if hits:
            # Several apps answer: a denied title wins, so the refusal cannot be dodged.
            return floors.representative_window(hits)
    return None


def _toolkit_label(toolkit: tuple[str, str]) -> str:
    text = " ".join(part.strip() for part in toolkit if part.strip())
    shown = "".join(ch for ch in text if ch.isascii() and ch.isprintable())
    return shown[:_MAX_TOOLKIT_CHARS] or "unknown"


def trusted_program_file(st: os.stat_result) -> bool:
    """Whether a file with this status can only have been written by root."""
    return st.st_uid == 0 and not st.st_mode & (stat.S_IWGRP | stat.S_IWOTH)


def exe_is_trusted(exe_link: str) -> bool:
    """Whether the program behind a ``/proc/<pid>/exe`` link is a root-owned file.

    ``os.stat`` follows the link to the file the process runs, also inside a
    sandbox's own mount namespace, so this judges the program, not a name.
    """
    try:
        return trusted_program_file(os.stat(exe_link))
    except OSError:
        return False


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


class _Moves:
    """What one call moved of the operator's keyboard focus and real pointer.

    The driver records it here and reports it on the call's result, a refusal
    included; ``service`` words it. Focus is ``None`` (it may have moved) from
    just before it is asked for, and ``True`` once it is seen to hold. The pointer
    counts as moved once XTest's first motion of a ``global`` gesture is out.
    """

    __slots__ = ("held", "maybe", "pointer")

    def __init__(self) -> None:
        self.held = False
        self.maybe = False
        self.pointer = False

    def asked(self) -> None:
        """Called just before focus is asked for: from then on it may have moved."""
        self.maybe = True

    def aimed(self) -> None:
        """Called once the real pointer's first motion is out."""
        self.pointer = True

    def report(self, result: DriverResult) -> DriverResult:
        """*result* carrying what this call moved; an ok result needs no pointer flag."""
        took_focus: bool | None = False
        if self.held:
            took_focus = True
        elif self.maybe:
            took_focus = None
        moved_pointer = result.moved_pointer or (self.pointer and not result.ok)
        return replace(result, took_focus=took_focus, moved_pointer=moved_pointer)


def _check_point(point: tuple[float, float]) -> tuple[int, int]:
    """*point* as X coordinates, or a refusal for one X cannot address."""
    x, y = point
    if not (_X_COORD_MIN <= x <= _X_COORD_MAX and _X_COORD_MIN <= y <= _X_COORD_MAX):
        raise ComputerUseError(_ERR_POINT_RANGE.format(x=x, y=y))
    return int(x), int(y)


# ---------------------------------------------------------------------------
# The backend
# ---------------------------------------------------------------------------


class LinuxBackend(ComputerUseBackend):
    """The X11 and AT-SPI driver behind ``driver: native`` on Linux."""

    confines_points_natively = False

    def __init__(
        self,
        *,
        env: Mapping[str, str] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        proc_root: str = "/proc",
        open_session: Callable[..., X11Session] | None = None,
        open_atspi: Callable[..., AtspiClient] | None = None,
        classify: Callable[..., Any] | None = None,
        exe_trusted: Callable[[str], bool] | None = None,
    ) -> None:
        # No I/O and no platform import here: the backend is built on every OS.
        self._env = env
        self._clock = clock
        self._sleep = sleep
        self._proc_root = proc_root
        self._open_session = open_session
        self._open_atspi = open_atspi
        self._classify = classify
        self._exe_trusted = exe_trusted or exe_is_trusted
        self._atspi_lock = threading.Lock()
        self._atspi: AtspiClient | None = None
        #: Set by a close() that could not wait for the call holding the lock, so
        #: that call closes the connection when it lets the lock go.
        self._close_pending = False
        self._local = threading.local()

    # -- plumbing ----------------------------------------------------------------

    @property
    def platform_id(self) -> str:
        return PLATFORM_LINUX

    def _environ(self) -> Mapping[str, str]:
        return os.environ if self._env is None else self._env

    def _deadline(self) -> float:
        return self._clock() + DISPATCH_DEADLINE_SECS

    def _session(self, deadline: float) -> X11Session:
        """One proven X connection; a refused session raises its own refusal."""
        opener = self._open_session
        if opener is None:
            from kiro_crew.computer_use import linux_session

            opener = linux_session.connect
        return opener(
            self._environ(), deadline=deadline, clock=self._clock, proc_root=self._proc_root
        )

    def _list(self, sess: X11Session) -> tuple[X11Window, ...]:
        from kiro_crew.computer_use import x11_windows

        return x11_windows.list_windows(
            sess.conn, xres_opcode=sess.xres_opcode, proc_root=self._proc_root
        )

    def _window(self, sess: X11Session, app: AppRef) -> X11Window:
        """The window *app* names, by its xid and its owner's pid, or a refusal.

        Never another window of the same app: the policy cleared the window it was
        shown, and a dialog that took its place was never checked.
        """
        for win in self._list(sess):
            if win.xid == app.window_id and win.pid == app.pid:
                return win
        raise ComputerUseError(_ERR_NO_WINDOW.format(app=_label(app)))

    def _frame(
        self, client: AtspiClient, sess: X11Session, win: X11Window, *, deadline: float, label: str
    ) -> Ref:
        """*win*'s AT-SPI frame; a Flatpak app's missing frame says why it is missing."""
        from kiro_crew.computer_use import x11_windows
        from kiro_crew.computer_use.atspi_tree import AtspiNoFrame

        try:
            return client.find_frame(
                win.pid,
                win.title,
                win.bounds,
                deadline=deadline,
                app_label=label,
                drawn=x11_windows.drawn_bounds(sess.conn, win),
            )
        except AtspiNoFrame:
            if win.flatpak_id:
                raise ComputerUseError(_ERR_FLATPAK_NO_FRAME.format(app=label)) from None
            raise

    @contextlib.contextmanager
    def _client(self, deadline: float) -> Iterator[AtspiClient]:
        """The shared AT-SPI client, held under the one lock for the whole block."""
        wait = min(ATSPI_LOCK_WAIT_SECS, max(0.0, deadline - self._clock()))
        if not self._atspi_lock.acquire(timeout=wait):
            raise ComputerUseError(_ERR_ATSPI_BUSY)
        try:
            from kiro_crew.dbus_client import DBusConnectionLost

            if self._atspi is None or self._atspi.closed:
                self._atspi = self._open_client(deadline)
            try:
                yield self._atspi
            except DBusConnectionLost:
                self._drop_client()
                raise
        finally:
            if self._close_pending:
                self._close_pending = False
                self._drop_client()
            self._atspi_lock.release()

    def _open_client(self, deadline: float) -> AtspiClient:
        from kiro_crew import platform_compat

        opener = self._open_atspi
        if opener is None:
            from kiro_crew.computer_use.atspi_tree import AtspiClient

            opener = AtspiClient.open
        return opener(
            self._environ(),
            uid=platform_compat.effective_uid(),
            deadline=deadline,
            clock=self._clock,
        )

    def _drop_client(self) -> None:
        """Close and forget the shared client. The caller holds the lock."""
        client, self._atspi = self._atspi, None
        if client is not None:
            try:
                client.close()
            except Exception as exc:  # noqa: BLE001 - closing must not fail a call
                logger.debug("closing the AT-SPI connection failed (%s)", type(exc).__name__)

    def _walks(self) -> dict[str, WalkRefs]:
        walks = getattr(self._local, "walks", None)
        if walks is None:
            walks = {}
            self._local.walks = walks
        return walks

    def _remember(self, refs: WalkRefs) -> None:
        walks = self._walks()
        walks.pop(refs.window_key, None)
        walks[refs.window_key] = refs
        while len(walks) > MAX_WALKS_PER_THREAD:
            del walks[next(iter(walks))]

    def _resolve(
        self,
        app: AppRef,
        rec: ElementRec,
        client: AtspiClient,
        *,
        for_write: bool,
        deadline: float,
    ) -> tuple[WalkRefs, Ref, Node]:
        """This thread's latest walk of *app*'s window, and *rec*'s element re-read live.

        The index is looked up in the walk the snapshot stored, which that snapshot
        took at its own budget, so no verb re-walks and the ``budget`` every verb
        takes is not needed to number anything.
        """
        from kiro_crew.computer_use import atspi_actions

        refs = self._walks().get(app.window_key)
        if refs is None or self._clock() - refs.captured_at > INDEX_MAX_AGE_SECS:
            raise ComputerUseError(_ERR_NO_RECENT_TREE.format(app=_label(app), index=rec.index))
        ref, node = atspi_actions.live_check(
            client,
            refs,
            rec.index,
            app_label=_label(app),
            for_write=for_write,
            deadline=deadline,
        )
        return refs, ref, node

    def _check_held(self, conn: X11Connection, *, allow_lock: bool) -> None:
        """Refuse keystrokes that a held key, or Caps Lock for typing, would change."""
        from kiro_crew.computer_use import x11_input

        mask = x11_input.held_modifiers(conn)
        if not allow_lock and mask & x11_input.STATE_LOCK:
            raise ComputerUseError(_ERR_CAPS_LOCK)
        if mask & x11_input.HELD_MODIFIER_MASK:
            names = ", ".join(x11_input.held_names(mask))
            raise ComputerUseError(_ERR_HELD.format(names=names))

    def _focus_for_keys(
        self,
        sess: X11Session,
        app: AppRef,
        client: AtspiClient,
        ref: Ref,
        node: Node,
        refs: WalkRefs,
        *,
        index: int,
        deadline: float,
        moves: _Moves,
        allow_lock: bool,
    ) -> bool:
        """Give *app*'s window X focus and the element AT-SPI focus; True once both hold.

        No key may be held, and no other client may hold the keyboard: a grab takes
        every XTest key whatever the focus says. *moves* records how far the X focus
        got, so the call's result reports it, a later refusal included. The element
        keeps its caret and selection across the grab, or the call refuses before any
        key (:func:`atspi_actions.grab_focus`).
        """
        from kiro_crew.computer_use import atspi_actions, x11_input, x11_windows

        label = _label(app)
        win = self._window(sess, app)
        self._check_held(sess.conn, allow_lock=allow_lock)
        x11_input.require_keyboard_free(sess.conn, app_label=label)
        x11_input.focus_window(sess.conn, win, app_label=label, asking=moves.asked)
        moves.held = True
        held = atspi_actions.grab_focus(
            client,
            ref,
            node,
            toolkit=refs.toolkit,
            index=index,
            app_label=label,
            deadline=deadline,
            clock=self._clock,
            sleep=self._sleep,
            refuse_secure=True,
        )
        if not held:
            return False
        # GrabFocus may take until the deadline to answer and the AT-SPI focus a
        # moment more to show. Meanwhile a key can go down, another client can grab
        # the keyboard, take the focus or embed a window in the app's, and the keys
        # would then go there or mean something else, so all of it is read again.
        self._check_held(sess.conn, allow_lock=allow_lock)
        x11_input.require_keyboard_free(sess.conn, app_label=label)
        x11_input.require_focus(sess.conn, win, app_label=label)
        if x11_windows.has_foreign_child(sess.conn, win):
            raise x11_input.InputRefused(x11_input.ERR_EMBEDDED_WINDOW.format(app=label))
        return True

    # -- status --------------------------------------------------------------------

    def status(self) -> BackendStatus:
        try:
            classify = self._classify
            if classify is None:
                from kiro_crew.computer_use import linux_session

                classify = linux_session.classify
            verdict = classify(
                self._environ(),
                deadline=self._clock() + STATUS_DEADLINE_SECS,
                clock=self._clock,
                proc_root=self._proc_root,
            )
            return BackendStatus(
                supported=verdict.supported, platform_id=PLATFORM_LINUX, reason=verdict.reason
            )
        except Exception as exc:  # noqa: BLE001 - status never raises
            return BackendStatus(
                supported=False,
                platform_id=PLATFORM_LINUX,
                reason=_ERR_STATUS.format(error=type(exc).__name__),
            )

    def probe_permissions(self) -> PermissionProbe:
        # X11 and AT-SPI have no per-app permission a user grants.
        return PermissionProbe(
            accessibility=PERMISSION_UNSUPPORTED,
            screen_recording=PERMISSION_UNSUPPORTED,
            responsible_hint="",
        )

    # -- apps ----------------------------------------------------------------------

    def _apps(self, deadline: float) -> list[AppRef]:
        with self._session(deadline) as sess:
            return _per_process(self._list(sess))

    def list_apps(self) -> DriverResult:
        def run() -> DriverResult:
            return DriverResult(ok=True, apps=tuple(self._apps(self._deadline())))

        return _guarded("list_apps", _named("list_apps", run))

    def resolve_app(self, query: str) -> DriverResult:
        def run() -> DriverResult:
            found = _find_in(self._apps(self._deadline()), query)
            if found is None:
                return _fail(ERR_APP_NOT_FOUND.format(query=query, tool=TOOL_LIST_APPS))
            return DriverResult(ok=True, app=found)

        return _guarded("resolve_app", _named("resolve_app", run))

    def _find_launched(self, sess: X11Session, who: LaunchIdentity, target: str) -> AppRef | None:
        """The window of the app a launch resolved to, by its executable or Flatpak id.

        The executable may carry either name: the one the entry calls it by
        (``who.key``), or, for a program started directly, the vetted file's own
        name, which is what ``/proc`` reports when the entry's name is a link.

        Never by WM_CLASS or title: any process can set those, so a decoy that
        copies them is not taken for the launched app, and ``refuse_launched``
        judges the real one. The name alone is not enough either: a copy of any
        program saved as ``gnome-calculator`` in the user's home has that name, so
        the process must also run a file only root can have written, as the
        catalog requires of the program it launches.
        """
        from kiro_crew.computer_use.driver_runtime import linux_apps

        keys = {k.strip().casefold() for k in (who.key, linux_apps.executed_name(target))}
        keys.discard("")
        if not keys:
            return None
        hits = [
            win
            for win in self._list(sess)
            if keys & {win.exe_name.casefold(), win.flatpak_id.casefold()}
            and self._exe_trusted(os.path.join(self._proc_root, str(win.pid), "exe"))
        ]
        apps = _per_process(hits)
        if not apps:
            return None
        return apps[0] if len(apps) == 1 else floors.representative_window(apps)

    def launch_app(
        self,
        query: str,
        *,
        permit: Callable[[LaunchIdentity], str | None] | None = None,
        refuse_launched: Callable[[AppRef], str | None] | None = None,
    ) -> DriverResult:
        # ``service.launch_app`` has already refused a query that is not a name.
        def run() -> DriverResult:
            from kiro_crew.computer_use.driver_runtime import env as env_mod
            from kiro_crew.computer_use.driver_runtime import linux_apps

            env = self._environ()
            # A fixed system PATH, never the gateway's: a bare name inside a
            # root-owned launcher must not resolve to a file the agent wrote.
            spawn_env = {**env_mod.desktop_env(env), "PATH": linux_apps.SYSTEM_PATH}
            deadline = self._clock() + LAUNCH_WINDOW_TIMEOUT_SECS + DISPATCH_DEADLINE_SECS
            with self._session(deadline) as sess:
                vetted: list[str] = []

                def identity(target: str, display: str) -> LaunchIdentity:
                    vetted.append(target)
                    return linux_apps.target_identity(target, display)

                result = run_launch(
                    query,
                    resolve=linux_apps.resolve_target,
                    identity=identity,
                    find=lambda name: _find_in(_per_process(self._list(sess)), name),
                    find_launched=lambda who: self._find_launched(sess, who, vetted[-1]),
                    spawn=lambda target: linux_apps.spawn_detached(target, spawn_env),
                    permit=permit,
                    refuse_launched=refuse_launched,
                )
                if result.ok and result.app is not None:
                    self._await_tree(sess, result.app, deadline)
                return result

        return _guarded("launch_app", _named("launch_app", run))

    def _await_tree(self, sess: X11Session, app: AppRef, deadline: float) -> None:
        """Wait a bounded time for a just-launched window's accessibility frame.

        The launch result is the same either way. An app that never publishes a
        tree costs this wait once, at launch, and its snapshot then says so.
        """
        from kiro_crew.computer_use.atspi_tree import AtspiNoFrame

        until = min(deadline, self._clock() + LAUNCH_TREE_WAIT_SECS)
        label = _label(app)
        try:
            win = self._window(sess, app)
            while True:
                try:
                    with self._client(until) as client:
                        self._frame(client, sess, win, deadline=until, label=label)
                    return
                except AtspiNoFrame:
                    if self._clock() + LAUNCH_TREE_POLL_SECS >= until:
                        return
                    self._sleep(LAUNCH_TREE_POLL_SECS)
        except Exception as exc:  # noqa: BLE001 - the launch already succeeded
            logger.debug("launch tree wait ended early (%s)", type(exc).__name__)

    # -- observation ---------------------------------------------------------------

    def snapshot(self, app: AppRef, req: SnapshotRequest) -> DriverResult:
        def run() -> DriverResult:
            from kiro_crew.computer_use import snapshot_linux, x11_capture, x11_windows
            from kiro_crew.computer_use.atspi_tree import (
                WALK_DEADLINE_SECS,
                extents_are_window_relative,
            )

            deadline = self._deadline()
            label = _label(app)
            with self._session(deadline) as sess:
                win = self._window(sess, app)
                with self._client(deadline) as client:
                    frame = self._frame(client, sess, win, deadline=deadline, label=label)
                    walk = client.walk(
                        frame,
                        max_nodes=req.max_nodes,
                        max_depth=req.max_depth,
                        text_limit=req.text_limit,
                        deadline=min(deadline, self._clock() + WALK_DEADLINE_SECS),
                        app_label=label,
                    )
                frame_extents = None
                if extents_are_window_relative(walk.toolkit):
                    frame_extents = x11_windows.gtk_frame_extents(sess.conn, win.xid)
                snap, refs = snapshot_linux.build_snapshot(
                    app, win, walk, req, captured_at=self._clock(), frame_extents=frame_extents
                )
                if req.want_image and floors.screenshot_permitted(snap):
                    capture = x11_capture.capture_window(
                        sess.conn, win, max_px=req.image_max_px, quality=req.image_quality
                    )
                    snap = snapshot_linux.attach_capture(snap, capture)
            self._remember(refs)
            return DriverResult(ok=True, snapshot=snap)

        return _guarded("snapshot", _named("snapshot", run))

    def window_bounds(self, app: AppRef) -> tuple[float, float, float, float] | None:
        try:
            with self._session(self._clock() + BOUNDS_DEADLINE_SECS) as sess:
                return _bounds(self._window(sess, app))
        except Exception as exc:  # noqa: BLE001 - unknown bounds refuse the gesture
            logger.debug("window bounds of %s unavailable (%s)", _label(app), type(exc).__name__)
            return None

    # -- pointer -------------------------------------------------------------------

    def click(
        self,
        app: AppRef,
        rec: ElementRec | None,
        req: ClickRequest,
        *,
        budget: SnapshotRequest | None = None,
    ) -> DriverResult:
        moves = _Moves()

        def run() -> DriverResult:
            if req.moves_pointer:
                return self._global_click(app, req, moves)
            method = req.method
            if method == CLICK_METHOD_AUTO:
                # Never onto the pointer-moving route: an element is pressed, a point posted.
                method = CLICK_METHOD_ACCESSIBILITY if rec is not None else CLICK_METHOD_APP_POST
            if method == CLICK_METHOD_ACCESSIBILITY:
                return self._press(app, rec, req, moves)
            if method == CLICK_METHOD_APP_POST:
                return self._posted_click(app, req)
            if method == CLICK_METHOD_SKY_CLICK:
                return _fail(_REFUSE_SKY_CLICK)
            return _fail(ERR_UNKNOWN_CLICK_METHOD.format(method=req.method))

        return moves.report(_guarded("click", _named("click", run)))

    def _press(
        self, app: AppRef, rec: ElementRec | None, req: ClickRequest, moves: _Moves
    ) -> DriverResult:
        from kiro_crew.computer_use import atspi_actions
        from kiro_crew.computer_use.atspi_tree import (
            CONDITIONAL_TEXT_ROLES,
            IFACE_EDITABLE_TEXT,
            STATE_EDITABLE,
            TEXT_INPUT_ROLES,
        )

        if rec is None:
            return _fail(REFUSAL_ACCESSIBILITY_NEEDS_INDEX)
        label = _label(app)
        if req.button == MOUSE_BUTTON_MIDDLE:
            return _fail(_ERR_MIDDLE_BUTTON.format(index=rec.index, app=label))
        deadline = self._deadline()
        with self._client(deadline) as client:
            refs, ref, node = self._resolve(app, rec, client, for_write=False, deadline=deadline)
            if node.secure:
                # Focus is what makes the next keystrokes land, and a context menu
                # offers Paste, so a field that hides its value is refused here for
                # either button, as it is for typing.
                return _fail(
                    REFUSAL_SECURE_TARGET.format(
                        index=rec.index, app=label, subrole=node.secure_reason
                    )
                )
            if req.button == MOUSE_BUTTON_RIGHT:
                name = atspi_actions.do_ladder(
                    client,
                    ref,
                    node,
                    atspi_actions.MENU_LADDER,
                    verb=_VERB_MENU,
                    index=rec.index,
                    app_label=label,
                    deadline=deadline,
                )
                if name is None:
                    return _fail(_ERR_NO_MENU.format(index=rec.index, app=label))
                return DriverResult(ok=True, text=_RESULT_MENU.format(index=rec.index, name=name))
            editable = IFACE_EDITABLE_TEXT in node.interfaces or STATE_EDITABLE in node.states
            takes_text = node.role in TEXT_INPUT_ROLES or (
                node.role in CONDITIONAL_TEXT_ROLES and editable
            )
            if takes_text:
                # A press on a text field means "put the caret here"; AT-SPI has no
                # press for it, and focusing it is what a real click would do. A real
                # click never selects the field's text, and the grab keeps it so too.
                moves.asked()
                held = atspi_actions.grab_focus(
                    client,
                    ref,
                    node,
                    toolkit=refs.toolkit,
                    index=rec.index,
                    app_label=label,
                    deadline=deadline,
                    clock=self._clock,
                    sleep=self._sleep,
                    refuse_secure=True,
                )
                if held:
                    moves.held = True
                    return DriverResult(ok=True, text=_RESULT_FOCUSED_FIELD.format(index=rec.index))
                return _fail(_ERR_FOCUS_NOT_HELD.format(index=rec.index, app=label))
            name = atspi_actions.do_ladder(
                client,
                ref,
                node,
                atspi_actions.PRESS_LADDER,
                verb=_VERB_PRESS,
                index=rec.index,
                app_label=label,
                deadline=deadline,
            )
        if name is None:
            tried = ", ".join(atspi_actions.PRESS_LADDER)
            return _fail(_ERR_NO_PRESS.format(index=rec.index, app=label, tried=tried))
        return DriverResult(ok=True, text=_RESULT_PRESSED.format(index=rec.index, name=name))

    def _button(self, name: str) -> int:
        from kiro_crew.computer_use import x11_input

        button = x11_input.BUTTONS.get(name)
        if button is None:
            raise ComputerUseError(ERR_UNKNOWN_MOUSE_BUTTON.format(button=name))
        return button

    def _posted_click(self, app: AppRef, req: ClickRequest) -> DriverResult:
        from kiro_crew.computer_use import x11_input

        if req.point is None:
            return _fail(ERR_POINT_REQUIRED.format(method=CLICK_METHOD_APP_POST))
        button = self._button(req.button)
        x, y = _check_point(req.point)
        with self._session(self._deadline()) as sess:
            win = self._window(sess, app)
            refusal = floors.check_point_in_window(app, _bounds(win), [req.point])
            if refusal:
                return _fail(refusal)
            x11_input.post_click(sess.conn, win, x, y, button=button, count=req.count)
        text = _RESULT_POSTED_CLICK.format(
            button=req.button, x=x, y=y, app=_label(app), count=req.count
        )
        return DriverResult(ok=True, text=text + POSTED_NOTE)

    def _global_click(self, app: AppRef, req: ClickRequest, moves: _Moves) -> DriverResult:
        from kiro_crew.computer_use import x11_input, x11_windows

        if req.point is None:
            return _fail(ERR_POINT_REQUIRED.format(method=req.method))
        button = self._button(req.button)
        x, y = _check_point(req.point)
        with self._session(self._deadline()) as sess:
            opcode = x11_input.require_xtest(sess.conn, what=_WHAT_GLOBAL_CLICK)
            win = self._window(sess, app)
            if not x11_windows.owns_point(sess.conn, win, x, y):
                return _fail(ERR_POINT_NOT_OWNED.format(x=x, y=y, app=app.label, winner=""))
            # A pointer grab sends every XTest button to the grabbing client.
            x11_input.require_pointer_free(sess.conn, app_label=_label(app))
            x11_input.xtest_click(
                sess.conn,
                opcode,
                x,
                y,
                button=button,
                count=req.count,
                clock=self._clock,
                sleep=self._sleep,
                moved=moves.aimed,
            )
        text = _RESULT_GLOBAL_CLICK.format(
            button=req.button, x=x, y=y, app=_label(app), count=req.count
        )
        return DriverResult(ok=True, text=text)

    def drag(self, app: AppRef, req: DragRequest) -> DriverResult:
        moves = _Moves()

        def run() -> DriverResult:
            if req.moves_pointer:
                return self._drag(app, req, moves, moves_pointer=True)
            if req.method in (CLICK_METHOD_APP_POST, CLICK_METHOD_AUTO):
                return self._drag(app, req, moves, moves_pointer=False)
            if req.method == CLICK_METHOD_SKY_CLICK:
                return _fail(_REFUSE_SKY_CLICK)
            if req.method == CLICK_METHOD_ACCESSIBILITY:
                return _fail(_REFUSE_DRAG_ACCESSIBILITY)
            return _fail(ERR_UNKNOWN_CLICK_METHOD.format(method=req.method))

        return moves.report(_guarded("drag", _named("drag", run)))

    def _drag(
        self, app: AppRef, req: DragRequest, moves: _Moves, *, moves_pointer: bool
    ) -> DriverResult:
        from kiro_crew.computer_use import x11_input, x11_windows

        button = self._button(req.button)
        points = cursor_motion.drag_points(req.start, req.end, steps=req.steps, path=req.path)
        ints = [_check_point(p) for p in points]
        shape = "" if len(points) <= 2 else DRAG_SHAPE_NOTE.format(count=len(points), path=req.path)
        (x0, y0), (x1, y1) = ints[0], ints[-1]
        with self._session(self._deadline()) as sess:
            if moves_pointer:
                opcode = x11_input.require_xtest(sess.conn, what=_WHAT_GLOBAL_DRAG)
                win = self._window(sess, app)
                for x, y in ints:
                    if not x11_windows.owns_point(sess.conn, win, x, y):
                        return _fail(ERR_POINT_NOT_OWNED.format(x=x, y=y, app=app.label, winner=""))
                x11_input.require_pointer_free(sess.conn, app_label=_label(app))
                x11_input.xtest_drag(
                    sess.conn,
                    opcode,
                    ints,
                    button=button,
                    clock=self._clock,
                    sleep=self._sleep,
                    moved=moves.aimed,
                )
                text = _RESULT_GLOBAL_DRAG.format(x0=x0, y0=y0, x1=x1, y1=y1, shape=shape)
                return DriverResult(ok=True, text=text)
            win = self._window(sess, app)
            refusal = floors.check_point_in_window(app, _bounds(win), points)
            if refusal:
                return _fail(refusal)
            x11_input.post_drag(sess.conn, win, ints, button=button)
        text = _RESULT_POSTED_DRAG.format(x0=x0, y0=y0, x1=x1, y1=y1, shape=shape)
        return DriverResult(ok=True, text=text + POSTED_NOTE)

    # -- keyboard ------------------------------------------------------------------

    def type_text(
        self,
        app: AppRef,
        rec: ElementRec | None,
        text: str,
        *,
        budget: SnapshotRequest | None = None,
    ) -> DriverResult:
        moves = _Moves()

        def run() -> DriverResult:
            from kiro_crew.computer_use import x11_input

            if rec is None:
                return _fail(_ERR_NEEDS_INDEX.format(tool=TOOL_TYPE_TEXT))
            if any(ord(ch) in x11_input.CONTROL_CHARS for ch in text):
                return _fail(x11_input.ERR_CONTROL_CHAR)
            return self._type(app, rec, text, moves)

        return moves.report(_guarded("type_text", _named("type_text", run)))

    def _type(self, app: AppRef, rec: ElementRec, text: str, moves: _Moves) -> DriverResult:
        from kiro_crew.computer_use import atspi_actions, x11_input
        from kiro_crew.computer_use.atspi_tree import (
            IFACE_EDITABLE_TEXT,
            STATE_EDITABLE,
            STATE_READ_ONLY,
        )

        label = _label(app)
        deadline = self._deadline()
        with self._client(deadline) as client:
            refs, ref, node = self._resolve(app, rec, client, for_write=True, deadline=deadline)
            if IFACE_EDITABLE_TEXT in node.interfaces:
                if STATE_READ_ONLY in node.states:
                    return _fail(_ERR_READ_ONLY.format(index=rec.index, app=label))
                if STATE_EDITABLE in node.states:
                    if atspi_actions.insert_length(text, refs.toolkit[0]) is None:
                        return _fail(
                            _ERR_UNITS_UNKNOWN.format(
                                app=label, toolkit=_toolkit_label(refs.toolkit)
                            )
                        )
                    # One insert, never retyped and never sent again by XTest: a
                    # partial insert is reported, not repaired, and a removed
                    # selection is named in the refusal.
                    result = atspi_actions.insert_text(
                        client,
                        ref,
                        node,
                        text,
                        toolkit=refs.toolkit,
                        index=rec.index,
                        app_label=label,
                        deadline=deadline,
                    )
                    if result.inserted == result.expected:
                        return DriverResult(
                            ok=True, text=_RESULT_TYPED.format(n=len(text), index=rec.index)
                        )
                    raise atspi_actions.short_insert_refusal(
                        result, index=rec.index, app_label=label
                    )
            if any(ch in _TAB_AND_BREAKS for ch in text):
                return _fail(_ERR_TAB_OR_BREAK.format(index=rec.index))
            with self._session(deadline) as sess:
                opcode = x11_input.require_xtest(sess.conn, what=_WHAT_TYPING)
                if not self._focus_for_keys(
                    sess,
                    app,
                    client,
                    ref,
                    node,
                    refs,
                    index=rec.index,
                    deadline=deadline,
                    moves=moves,
                    allow_lock=False,
                ):
                    return _fail(_ERR_NO_KEY_FOCUS.format(index=rec.index, app=label))
                keys = x11_input.Keymap.load(sess.conn)
                count = x11_input.type_chars(
                    sess.conn, opcode, keys, text, clock=self._clock, sleep=self._sleep
                )
        return DriverResult(ok=True, text=_RESULT_TYPED.format(n=count, index=rec.index))

    def press_key(
        self,
        app: AppRef,
        rec: ElementRec | None,
        key: str,
        *,
        budget: SnapshotRequest | None = None,
    ) -> DriverResult:
        moves = _Moves()

        def run() -> DriverResult:
            from kiro_crew.computer_use import x11_input

            spec = keymap.parse_spec(key)
            if rec is None:
                return _fail(_ERR_NEEDS_INDEX.format(tool=TOOL_PRESS_KEY))
            label = _label(app)
            deadline = self._deadline()
            with self._client(deadline) as client:
                refs, ref, node = self._resolve(app, rec, client, for_write=True, deadline=deadline)
                with self._session(deadline) as sess:
                    opcode = x11_input.require_xtest(sess.conn, what=_WHAT_KEY)
                    if not self._focus_for_keys(
                        sess,
                        app,
                        client,
                        ref,
                        node,
                        refs,
                        index=rec.index,
                        deadline=deadline,
                        moves=moves,
                        allow_lock=True,
                    ):
                        return _fail(_ERR_FOCUS_NOT_HELD.format(index=rec.index, app=label))
                    keys = x11_input.Keymap.load(sess.conn)
                    x11_input.send_chord(
                        sess.conn,
                        opcode,
                        keys,
                        spec,
                        glyph=keymap.shifted_glyph(key),
                        clock=self._clock,
                        sleep=self._sleep,
                    )
            return DriverResult(ok=True, text=_RESULT_SENT.format(key=key))

        return moves.report(_guarded("press_key", _named("press_key", run)))

    # -- values, scrolling, actions -------------------------------------------------

    def set_value(
        self,
        app: AppRef,
        rec: ElementRec,
        value: str,
        *,
        budget: SnapshotRequest | None = None,
    ) -> DriverResult:
        def run() -> DriverResult:
            from kiro_crew.computer_use import atspi_actions
            from kiro_crew.computer_use.atspi_tree import (
                IFACE_EDITABLE_TEXT,
                IFACE_VALUE,
                STATE_EDITABLE,
                STATE_READ_ONLY,
            )

            label = _label(app)
            deadline = self._deadline()
            with self._client(deadline) as client:
                _refs, ref, node = self._resolve(
                    app, rec, client, for_write=True, deadline=deadline
                )
                if IFACE_EDITABLE_TEXT in node.interfaces and STATE_EDITABLE in node.states:
                    if STATE_READ_ONLY in node.states:
                        return _fail(_ERR_READ_ONLY.format(index=rec.index, app=label))
                    if atspi_actions.set_text(
                        client, ref, value, index=rec.index, app_label=label, deadline=deadline
                    ):
                        return DriverResult(ok=True, text=_RESULT_SET.format(index=rec.index))
                    return _fail(_ERR_READS_DIFFERENTLY.format(index=rec.index, app=label))
                if IFACE_VALUE in node.interfaces:
                    try:
                        number = float(value)
                    except ValueError:
                        return _fail(
                            _ERR_NOT_A_NUMBER.format(
                                index=rec.index, app=label, value=value[:_MAX_ECHO_CHARS]
                            )
                        )
                    actual = atspi_actions.set_number(
                        client, ref, number, index=rec.index, app_label=label, deadline=deadline
                    )
                    return DriverResult(
                        ok=True, text=_RESULT_SET_NUMBER.format(index=rec.index, actual=actual)
                    )
            return _fail(_ERR_NO_VALUE.format(index=rec.index, app=label))

        return _guarded("set_value", _named("set_value", run))

    def scroll(
        self,
        app: AppRef,
        rec: ElementRec,
        direction: str,
        pages: float,
        *,
        budget: SnapshotRequest | None = None,
    ) -> DriverResult:
        def run() -> DriverResult:
            from kiro_crew.computer_use import atspi_actions

            if direction not in SCROLL_DIRECTIONS:
                return _fail(
                    _ERR_UNKNOWN_DIRECTION.format(
                        direction=direction, supported=", ".join(SCROLL_DIRECTIONS)
                    )
                )
            # A NaN passes the schema's range check, since every comparison with it is
            # false, and on a scroll bar it works out to the bar's start either way.
            if not MIN_SCROLL_PAGES <= pages <= MAX_SCROLL_PAGES:
                return _fail(_ERR_SCROLL_PAGES.format(low=MIN_SCROLL_PAGES, high=MAX_SCROLL_PAGES))
            label = _label(app)
            deadline = self._deadline()
            with self._client(deadline) as client:
                refs, ref, node = self._resolve(app, rec, client, for_write=True, deadline=deadline)
                result = atspi_actions.scroll(
                    client,
                    ref,
                    node,
                    direction,
                    pages,
                    toolkit=refs.toolkit,
                    deadline=deadline,
                    index=rec.index,
                    app_label=label,
                )
            if result is None:
                return _fail(_ERR_NO_SCROLL.format(index=rec.index, app=label))
            if not result.moved:
                return _fail(_ERR_AT_EDGE.format(index=rec.index, app=label, edge=result.edge))
            return DriverResult(
                ok=True,
                text=_RESULT_SCROLLED.format(index=rec.index, direction=direction, pages=pages),
            )

        return _guarded("scroll", _named("scroll", run))

    def perform_action(
        self,
        app: AppRef,
        rec: ElementRec,
        action: str,
        *,
        budget: SnapshotRequest | None = None,
    ) -> DriverResult:
        def run() -> DriverResult:
            from kiro_crew.computer_use import atspi_actions

            wanted = action.strip().lower()
            if wanted not in atspi_actions.LINUX_ACTIONS:
                return _fail(
                    _ERR_UNKNOWN_ACTION.format(
                        action=action,
                        index=rec.index,
                        supported=", ".join(atspi_actions.LINUX_ACTIONS),
                    )
                )
            label = _label(app)
            noun, past = _ACTION_WORDS[wanted]
            deadline = self._deadline()
            with self._client(deadline) as client:
                _refs, ref, node = self._resolve(
                    app, rec, client, for_write=True, deadline=deadline
                )
                ladder = atspi_actions.ladder_for(wanted, node)
                name = (
                    atspi_actions.do_ladder(
                        client,
                        ref,
                        node,
                        ladder,
                        verb=noun,
                        index=rec.index,
                        app_label=label,
                        deadline=deadline,
                    )
                    if ladder
                    else None
                )
                offered = ", ".join(atspi_actions.vocabulary(node)) or "nothing"
            if name is None:
                return _fail(
                    _ERR_NOT_OFFERED.format(
                        index=rec.index, app=label, action=wanted, offered=offered
                    )
                )
            return DriverResult(
                ok=True, text=_RESULT_ACTION.format(verb=past, index=rec.index, name=name)
            )

        return _guarded("perform_action", _named("perform_action", run))

    # -- lifecycle -----------------------------------------------------------------

    def close(self) -> None:
        try:
            # Set before the wait: a call that lets the lock go after it closes the
            # connection itself, so a wait that times out leaves nothing open.
            self._close_pending = True
            if not self._atspi_lock.acquire(timeout=ATSPI_LOCK_WAIT_SECS):
                logger.debug("the AT-SPI connection is still in use; it closes with its call")
                return
            try:
                self._close_pending = False
                self._drop_client()
            finally:
                self._atspi_lock.release()
        except Exception as exc:  # noqa: BLE001 - close never raises
            logger.debug("closing the Linux driver failed (%s)", type(exc).__name__)


__all__ = [
    "ATSPI_LOCK_WAIT_SECS",
    "BOUNDS_DEADLINE_SECS",
    "DISPATCH_DEADLINE_SECS",
    "INDEX_MAX_AGE_SECS",
    "LAUNCH_TREE_POLL_SECS",
    "LAUNCH_TREE_WAIT_SECS",
    "MAX_WALKS_PER_THREAD",
    "POSTED_NOTE",
    "STATUS_DEADLINE_SECS",
    "LinuxBackend",
    "exe_is_trusted",
    "failure_text",
    "trusted_program_file",
]
