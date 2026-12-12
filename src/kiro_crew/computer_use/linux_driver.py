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

This module is the import path and the patch surface. It keeps the one
``LinuxBackend`` class body, with the session and AT-SPI client plumbing, ``status``,
``probe_permissions``, ``snapshot``, ``window_bounds`` and ``close``. The other members
live in owners, and the body binds each one by name:

* ``linux_driver_texts``: every result, refusal and note text, and how a failure
  is worded;
* ``linux_driver_apps``: listing, resolving and launching apps;
* ``linux_driver_keys``: typing and key presses, and the focus they take;
* ``linux_driver_pointer``: clicks and drags;
* ``linux_driver_elements``: values, scrolling and named actions.

It installs :mod:`kiro_crew._facade_mirror`, so a patch of ``linux_driver.<name>``
reaches every owner that reads the name. A moved member is not a module name: patch it
on the class. An owner never imports this module at run time, and imports only the
owners listed before it in ``_OWNERS``.
"""

from __future__ import annotations

import contextlib
import importlib as _importlib
import logging
import os
import sys as _sys
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from typing import TYPE_CHECKING, Any

from kiro_crew import _facade_mirror
from kiro_crew._facade_bindings import own_methods as _own_methods
from kiro_crew.computer_use import floors
from kiro_crew.computer_use import linux_driver_apps as _ld_apps
from kiro_crew.computer_use import linux_driver_elements as _ld_elements
from kiro_crew.computer_use import linux_driver_keys as _ld_keys
from kiro_crew.computer_use import linux_driver_pointer as _ld_pointer
from kiro_crew.computer_use.backend import ComputerUseBackend
from kiro_crew.computer_use.backend import run_guarded as _guarded
from kiro_crew.computer_use.linux_driver_apps import (
    DISPATCH_DEADLINE_SECS,
    _bounds,
    exe_is_trusted,
)
from kiro_crew.computer_use.linux_driver_texts import (
    _ERR_ATSPI_BUSY,
    _ERR_CAPS_LOCK,
    _ERR_FLATPAK_NO_FRAME,
    _ERR_HELD,
    _ERR_NO_RECENT_TREE,
    _ERR_NO_WINDOW,
    _ERR_STATUS,
    _label,
    _named,
)
from kiro_crew.computer_use.types import (
    PERMISSION_UNSUPPORTED,
    PLATFORM_LINUX,
    AppRef,
    BackendStatus,
    ComputerUseError,
    DriverResult,
    ElementRec,
    PermissionProbe,
    SnapshotRequest,
)

if TYPE_CHECKING:
    from kiro_crew.computer_use.atspi_tree import AtspiClient, Node, Ref, WalkRefs
    from kiro_crew.computer_use.linux_session import X11Session
    from kiro_crew.computer_use.x11_windows import X11Window
    from kiro_crew.computer_use.x11_wire import X11Connection

logger = logging.getLogger(__name__)

#: How old a walk may be when an action resolves an index against it. The
#: service re-walks right before every element action, so a fresh one is there.
INDEX_MAX_AGE_SECS = 30.0
#: How long a call waits for another call's use of the shared AT-SPI connection.
ATSPI_LOCK_WAIT_SECS = 25.0
STATUS_DEADLINE_SECS = 3.0
BOUNDS_DEADLINE_SECS = 3.0
#: Walks kept per thread; the oldest is dropped past this.
MAX_WALKS_PER_THREAD = 32

#: The owner modules whose functions :class:`LinuxBackend` binds as its members.
_MEMBER_OWNERS = frozenset(
    {
        "kiro_crew.computer_use.linux_driver_apps",
        "kiro_crew.computer_use.linux_driver_elements",
        "kiro_crew.computer_use.linux_driver_keys",
        "kiro_crew.computer_use.linux_driver_pointer",
    }
)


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

    # -- apps (linux_driver_apps) --------------------------------------------------

    _apps = _ld_apps._apps
    list_apps = _ld_apps.list_apps
    resolve_app = _ld_apps.resolve_app
    _find_launched = _ld_apps._find_launched
    launch_app = _ld_apps.launch_app
    _await_tree = _ld_apps._await_tree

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

    # -- pointer (linux_driver_pointer) --------------------------------------------

    click = _ld_pointer.click
    _press = _ld_pointer._press
    _button = _ld_pointer._button
    _posted_click = _ld_pointer._posted_click
    _global_click = _ld_pointer._global_click
    drag = _ld_pointer.drag
    _drag = _ld_pointer._drag

    # -- keyboard (linux_driver_keys) ----------------------------------------------

    _focus_for_keys = _ld_keys._focus_for_keys
    type_text = _ld_keys.type_text
    _type = _ld_keys._type
    press_key = _ld_keys.press_key

    # -- values, scrolling, actions (linux_driver_elements) ------------------------

    set_value = _ld_elements.set_value
    scroll = _ld_elements.scroll
    perform_action = _ld_elements.perform_action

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


_own_methods(LinuxBackend, _MEMBER_OWNERS)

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

#: Owner modules, lowest layer first: the first holder of a name answers its reads.
_OWNERS = (
    "kiro_crew.computer_use.linux_driver_texts",
    "kiro_crew.computer_use.linux_driver_apps",
    "kiro_crew.computer_use.linux_driver_keys",
    "kiro_crew.computer_use.linux_driver_pointer",
    "kiro_crew.computer_use.linux_driver_elements",
)
for _owner in _OWNERS:
    _importlib.import_module(_owner)
#: Name the facade serves but does not bind -> the owner that answers a read of it.
_EXPORTS: dict[str, str] = {}
#: The one-module file's names: everything the family binds except the members the class
#: binds from its owners, which were never module names, so a facade patch of one fails.
_SURFACE = frozenset().union(globals(), *(vars(_sys.modules[o]) for o in _OWNERS)) - {
    n for n, m in vars(LinuxBackend).items() if getattr(m, "__module__", None) in _MEMBER_OWNERS
}
_EXPORTS.update(
    _facade_mirror.install(_sys.modules[__name__], _OWNERS, excluded=(), surface=_SURFACE).served
)
_sys.modules[__name__].__class__ = _facade_mirror.MirroredModule

if TYPE_CHECKING:  # every owner-defined name in _EXPORTS, for type checkers and IDEs
    from kiro_crew.computer_use.linux_driver_apps import (  # noqa: F401
        _MAX_TOOLKIT_CHARS,
        LAUNCH_TREE_POLL_SECS,
        LAUNCH_TREE_WAIT_SECS,
        _app_ref,
        _find_in,
        _per_process,
        _toolkit_label,
        trusted_program_file,
    )
    from kiro_crew.computer_use.linux_driver_elements import (  # noqa: F401
        _MAX_ECHO_CHARS,
    )
    from kiro_crew.computer_use.linux_driver_keys import (  # noqa: F401
        _TAB_AND_BREAKS,
        _Moves,
    )
    from kiro_crew.computer_use.linux_driver_pointer import (  # noqa: F401
        _X_COORD_MAX,
        _X_COORD_MIN,
        _check_point,
    )
    from kiro_crew.computer_use.linux_driver_texts import (  # noqa: F401
        _ACTION_WORDS,
        _ERR_AT_EDGE,
        _ERR_DBUS_LOST,
        _ERR_DBUS_REFUSED,
        _ERR_DBUS_TIMEOUT,
        _ERR_FOCUS_NOT_HELD,
        _ERR_MIDDLE_BUTTON,
        _ERR_NEEDS_INDEX,
        _ERR_NO_KEY_FOCUS,
        _ERR_NO_MENU,
        _ERR_NO_PRESS,
        _ERR_NO_SCROLL,
        _ERR_NO_VALUE,
        _ERR_NOT_A_NUMBER,
        _ERR_NOT_OFFERED,
        _ERR_POINT_RANGE,
        _ERR_READ_ONLY,
        _ERR_READS_DIFFERENTLY,
        _ERR_SCROLL_PAGES,
        _ERR_TAB_OR_BREAK,
        _ERR_UNITS_UNKNOWN,
        _ERR_UNKNOWN_ACTION,
        _ERR_UNKNOWN_DIRECTION,
        _ERR_X11_GONE,
        _ERR_X11_LOST,
        _ERR_X11_REFUSED,
        _ERR_X11_TIMEOUT,
        _REFUSE_DRAG_ACCESSIBILITY,
        _REFUSE_SKY_CLICK,
        _RESULT_ACTION,
        _RESULT_FOCUSED_FIELD,
        _RESULT_GLOBAL_CLICK,
        _RESULT_GLOBAL_DRAG,
        _RESULT_MENU,
        _RESULT_POSTED_CLICK,
        _RESULT_POSTED_DRAG,
        _RESULT_PRESSED,
        _RESULT_SCROLLED,
        _RESULT_SENT,
        _RESULT_SET,
        _RESULT_SET_NUMBER,
        _RESULT_TYPED,
        _VERB_MENU,
        _VERB_PRESS,
        _WHAT_GLOBAL_CLICK,
        _WHAT_GLOBAL_DRAG,
        _WHAT_KEY,
        _WHAT_TYPING,
        _X11_GONE_CODES,
        POSTED_NOTE,
        _fail,
        failure_text,
    )
