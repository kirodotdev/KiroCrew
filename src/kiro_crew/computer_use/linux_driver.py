"""Kiro Crew's built-in Linux driver: X11 for windows and input, AT-SPI for controls.

The one Linux driver (``backend.select_default_backend``). It works on a plain X11
session with the AT-SPI bus running, and on a Wayland session in observe-only mode: with
no X server (route ``wa``) ``linux_wayland`` reads each window as an AT-SPI frame, and
with Xwayland or a ``DISPLAY`` (route ``wx``) it lists X clients through the X server
beside those frames. There it reads trees and acts on elements only, captures nothing,
and gives every verb that needs raw input one refusal. It refuses every other session
with the reason ``linux_session`` gives. A gateway started as a service, whose
environment names no display server, finds this user's own display and cookie through
``x11_discovery``, and ``atspi_bus`` finds the accessibility bus when the environment
names none that answers. Each member picks its lane by route, so
``backend.select_default_backend`` stays the one platform branch.

How each verb is delivered, and what it never does:

* **Controls go through AT-SPI.** Reading the tree, pressing a control, typing
  into a text field and setting a value run inside the target app through its
  accessibility bridge, so the operator's pointer does not move. Keyboard focus
  stays put too, except on a left click on a text field by its element, on every
  route: AT-SPI has no press for one, so the click takes focus instead
  (``GrabFocus``, which GTK 3 answers by raising the field's window) and reports
  it (``DriverResult.took_focus``).
* **A coordinate click or drag is posted** to the app's own X window
  (``SendEvent``), so the pointer does not move either. Some toolkits ignore
  posted events, which the result says, and X11 cannot confirm one arrived,
  which its Effect line says.
* **The real pointer moves only for ``global``**, the method the model must
  name; ``auto`` never resolves onto it.
* **Keystrokes XTest must deliver take keyboard focus first** and verify it.
  A refused background route never falls back to one that moves focus or the
  pointer.
* **Raw input runs on route ``x`` alone.** A verb about to send it opens its X
  connection through :meth:`LinuxBackend._input_session`, which refuses every
  other route before anything is sent.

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
from dataclasses import replace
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
    _app_ref,
    _bounds,
    exe_is_trusted,
)
from kiro_crew.computer_use.linux_driver_texts import (
    _ERR_ATSPI_BUSY,
    _ERR_BRIDGE_OFF,
    _ERR_CAPS_LOCK,
    _ERR_FLATPAK_NO_FRAME,
    _ERR_FLATPAK_OBSERVED,
    _ERR_HELD,
    _ERR_NO_RAW_INPUT,
    _ERR_NO_RECENT_TREE,
    _ERR_NO_TREE_OBSERVED,
    _ERR_NO_WINDOW,
    _ERR_STATUS,
    _label,
    _named,
)
from kiro_crew.computer_use.types import (
    OMITTED_NO_CAPTURE_ROUTE,
    PERMISSION_UNSUPPORTED,
    PLATFORM_LINUX,
    AppRef,
    BackendStatus,
    ComputerUseError,
    DriverResult,
    ElementRec,
    PermissionProbe,
    Snapshot,
    SnapshotRequest,
)

if TYPE_CHECKING:
    from kiro_crew.computer_use.atspi_tree import AtspiClient, Node, Ref, WalkRefs
    from kiro_crew.computer_use.linux_screen_lock import LiveLockReads
    from kiro_crew.computer_use.linux_session import Route, X11Session
    from kiro_crew.computer_use.linux_wayland import Listing, WindowIds
    from kiro_crew.computer_use.x11_windows import X11Window
    from kiro_crew.computer_use.x11_wire import X11Connection
    from kiro_crew.dbus_client import DBusConnection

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


class AtspiBusy(ComputerUseError):
    """Another call held the shared AT-SPI connection past the wait this call allows."""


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
    """The X11 and AT-SPI driver behind ``driver: auto`` and ``native`` on Linux."""

    def __init__(
        self,
        *,
        env: Mapping[str, str] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        proc_root: str = "/proc",
        open_session: Callable[..., X11Session] | None = None,
        open_atspi: Callable[..., AtspiClient] | None = None,
        open_session_bus: Callable[..., DBusConnection] | None = None,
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
        #: Connects to the session bus the live stream's lock probe asks; None: dbus_client's.
        self._open_session_bus = open_session_bus
        self._classify = classify
        self._exe_trusted = exe_trusted or exe_is_trusted
        self._atspi_lock = threading.Lock()
        self._atspi: AtspiClient | None = None
        #: The private desktop's start the shared client was opened on (-1: none).
        self._atspi_start = -1
        #: Set by a close() that could not wait for the call holding the lock, so
        #: that call closes the connection when it lets the lock go.
        self._close_pending = False
        self._local = threading.local()
        #: Routes ``wa`` and ``wx``'s window ids, made on first use under their own lock.
        self._ids_lock = threading.Lock()
        self._window_ids: WindowIds | None = None

    # -- plumbing ----------------------------------------------------------------

    @property
    def platform_id(self) -> str:
        return PLATFORM_LINUX

    def _environ(self, deadline: float | None = None) -> Mapping[str, str]:
        """The environment the session checks, the buses and launched apps read.

        An injected one as it is. While the keystone asks for the private desktop,
        ``os.environ`` without its own session plus the private desktop's while it runs,
        and nothing is discovered. Otherwise ``os.environ``, which is only read; when it
        names no display server, as in a gateway started as a service,
        ``x11_discovery`` puts the display and cookie of this user's desktop on top,
        searching for ``CLASSIFY_DEADLINE_SECS`` at most and never past *deadline*.
        """
        if self._env is not None:
            return self._env
        from kiro_crew.computer_use import linux_session, private_desktop, x11_discovery

        if private_desktop.wanted():
            return private_desktop.get_shared().session_env(os.environ)
        bound = self._clock() + linux_session.CLASSIFY_DEADLINE_SECS
        return x11_discovery.session_env(
            os.environ,
            deadline=bound if deadline is None else min(bound, deadline),
            clock=self._clock,
            proc_root=self._proc_root,
        )

    def _deadline(self) -> float:
        return self._clock() + DISPATCH_DEADLINE_SECS

    # A read-only property where the seam declares a class attribute: the answer is the
    # session's route, and nothing ever assigns it on a driver.
    @property
    def confines_points_natively(self) -> bool:  # type: ignore[override]
        """True where the environment alone shows a route with no raw input.

        That is route ``wa``, and ``wx`` under a Wayland variable: every coordinate
        gesture gets the raw-input refusal before a window is looked up, and a
        frame has no screen position to hold a point to. Elsewhere, Xwayland found
        by its server included, the service holds points to :meth:`window_bounds`.
        """
        try:
            return self._raw_input_off()
        except Exception:  # noqa: BLE001 - the service reads this outside every guard
            return False

    def _env_route(self) -> Route | None:
        from kiro_crew.computer_use import linux_session

        return linux_session.env_route(self._environ())

    def _frames_lane(self) -> bool:
        """Whether this is route ``wa``: windows are AT-SPI frames and there is no X server."""
        from kiro_crew.computer_use import linux_session

        return self._env_route() == linux_session.ROUTE_WA

    def _raw_input_off(self) -> bool:
        """Whether the environment alone shows a route with no raw input: ``wa``, or ``wx``.

        Xwayland with no Wayland variable shows only once its server answers, so a
        verb about to send input also opens its connection through
        :meth:`_input_session`.
        """
        from kiro_crew.computer_use import linux_session

        return self._env_route() in (linux_session.ROUTE_WA, linux_session.ROUTE_WX)

    def _session(self, deadline: float, env: Mapping[str, str] | None = None) -> X11Session:
        """One proven X connection to the display *env* names (by default
        :meth:`_environ`'s, read under *deadline*); a refused session raises its own refusal.
        """
        opener = self._open_session
        if opener is None:
            from kiro_crew.computer_use import linux_session

            opener = linux_session.connect
        return opener(
            self._environ(deadline) if env is None else env,
            deadline=deadline,
            clock=self._clock,
            proc_root=self._proc_root,
        )

    def _input_session(self, deadline: float) -> X11Session:
        """:meth:`_session` for a verb about to send raw input, which route ``x`` alone takes.

        Any other route gets the one raw-input refusal, with the connection closed
        and nothing sent on it.
        """
        from kiro_crew.computer_use import linux_session

        sess = self._session(deadline)
        if sess.route != linux_session.ROUTE_X:
            sess.close()
            raise ComputerUseError(_ERR_NO_RAW_INPUT)
        return sess

    def _list(self, sess: X11Session) -> tuple[X11Window, ...]:
        from kiro_crew.computer_use import x11_windows

        return x11_windows.list_windows(
            sess.conn, xres_opcode=sess.xres_opcode, proc_root=self._proc_root
        )

    def _window(self, sess: X11Session, app: AppRef) -> X11Window:
        """The X window *app* names, by its xid and its owner's pid, or a refusal.

        On route ``x`` the window id is the xid; on ``wx`` it is the one id table's,
        which names the xid. Never another window of the same app: the policy
        cleared the window it was shown, and a dialog that took its place was never
        checked.
        """
        from kiro_crew.computer_use import linux_session, linux_wayland

        xid = app.window_id
        if sess.route != linux_session.ROUTE_X:
            xid = linux_wayland.x_window_of(self._ids(), app)
        for win in self._list(sess):
            if win.xid == xid and win.pid == app.pid:
                return win
        raise ComputerUseError(_ERR_NO_WINDOW.format(app=_label(app)))

    def _find_frame(
        self, client: AtspiClient, sess: X11Session, win: X11Window, *, deadline: float, label: str
    ) -> Ref:
        """*win*'s AT-SPI frame, or ``AtspiNoFrame``."""
        from kiro_crew.computer_use import x11_windows

        return client.find_frame(
            win.pid,
            win.title,
            win.bounds,
            deadline=deadline,
            app_label=label,
            drawn=x11_windows.drawn_bounds(sess.conn, win),
        )

    def _frame(
        self, client: AtspiClient, sess: X11Session, win: X11Window, *, deadline: float, label: str
    ) -> Ref:
        """*win*'s AT-SPI frame; a missing one is refused in the words of its route.

        A Flatpak app's says why it is missing. On route ``wx`` nothing else reaches
        the window, so every missing frame says that instead of offering the
        coordinate clicks route ``x`` posts. When no application on the bus has the
        window's pid and that process was started with ``NO_AT_BRIDGE`` set, the
        reason names the switch; only that variable of that one process of this user
        is read (``atspi_bus.bridge_switched_off``).
        """
        from kiro_crew import platform_compat
        from kiro_crew.computer_use import atspi_bus, linux_session
        from kiro_crew.computer_use.atspi_tree import (
            AtspiFramesCut,
            AtspiNoApplication,
            AtspiNoFrame,
        )

        try:
            return self._find_frame(client, sess, win, deadline=deadline, label=label)
        except AtspiFramesCut as exc:
            # The window may be among the ones not read, so no other reason is given.
            raise ComputerUseError(str(exc)) from None
        except AtspiNoFrame as exc:
            plain = sess.route == linux_session.ROUTE_X
            if win.flatpak_id:
                text = _ERR_FLATPAK_NO_FRAME if plain else _ERR_FLATPAK_OBSERVED
                raise ComputerUseError(text.format(app=label)) from None
            reason = str(exc) if plain else _ERR_NO_TREE_OBSERVED.format(app=label)
            if isinstance(exc, AtspiNoApplication) and atspi_bus.bridge_switched_off(
                win.pid,
                uid=platform_compat.effective_uid(),
                deadline=deadline,
                clock=self._clock,
                proc_root=self._proc_root,
            ):
                reason = _ERR_BRIDGE_OFF.format(reason=reason, app=label)
            raise ComputerUseError(reason) from None

    @contextlib.contextmanager
    def _client(
        self,
        deadline: float,
        x_conn: X11Connection | None = None,
        *,
        lock_wait: float = ATSPI_LOCK_WAIT_SECS,
    ) -> Iterator[AtspiClient]:
        """The shared AT-SPI client, held under the one lock for the whole block.

        *x_conn* is the call's own X connection, when it opened one: a client opened
        here may find the bus through that server's root window. The lock is waited
        for at most *lock_wait*, inside *deadline*; a call that does not get it in time
        raises :class:`AtspiBusy` with nothing sent.
        """
        wait = min(lock_wait, max(0.0, deadline - self._clock()))
        if not self._atspi_lock.acquire(timeout=wait):
            raise AtspiBusy(_ERR_ATSPI_BUSY)
        try:
            from kiro_crew.dbus_client import DBusConnectionLost

            start = self._private_start()
            if self._atspi is not None and self._atspi_start != start:
                # A client of an earlier private desktop start talks to a bus that ended.
                self._drop_client()
            if self._atspi is None or self._atspi.closed:
                self._atspi = self._open_client(deadline, x_conn)
                self._atspi_start = start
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

    def _open_client(self, deadline: float, x_conn: X11Connection | None) -> AtspiClient:
        from kiro_crew import platform_compat

        opener = self._open_atspi
        if opener is None:
            from kiro_crew.computer_use import atspi_bus

            opener = atspi_bus.open_client
        return opener(
            self._environ(deadline),
            uid=platform_compat.effective_uid(),
            deadline=deadline,
            clock=self._clock,
            proc_root=self._proc_root,
            x_conn=x_conn,
        )

    def _private_start(self) -> int:
        """Which start of the private desktop this process is on; -1 when it has none."""
        if self._env is not None:
            return -1
        from kiro_crew.computer_use import private_desktop

        return private_desktop.current_start()

    def _drop_client(self) -> None:
        """Close and forget the shared client. The caller holds the lock."""
        client, self._atspi = self._atspi, None
        if client is not None:
            try:
                client.close()
            except Exception as exc:  # noqa: BLE001 - closing must not fail a call
                logger.debug("closing the AT-SPI connection failed (%s)", type(exc).__name__)

    def _ids(self) -> WindowIds:
        """This backend's one window-id table for routes ``wa`` and ``wx``."""
        with self._ids_lock:
            if self._window_ids is None:
                from kiro_crew.computer_use import linux_wayland

                self._window_ids = linux_wayland.WindowIds()
            return self._window_ids

    def _listed_frames(self, deadline: float) -> Listing:
        """Route ``wa``'s windows: every application's showing top-level frames."""
        from kiro_crew.computer_use import linux_wayland

        with self._client(deadline) as client:
            return linux_wayland.list_frames(
                client,
                self._ids(),
                deadline=deadline,
                clock=self._clock,
                proc_root=self._proc_root,
            )

    def _observed(self, sess: X11Session, deadline: float) -> Listing:
        """Route ``wx``'s windows: the X clients *sess* lists, then the frames of the rest."""
        from kiro_crew.computer_use import linux_wayland

        x_windows = [
            linux_wayland.Listed(_app_ref(win), win.exe_name, win.flatpak_id)
            for win in self._list(sess)
        ]
        with self._client(deadline, sess.conn) as client:
            return linux_wayland.list_observed(
                client,
                self._ids(),
                x_windows,
                deadline=deadline,
                clock=self._clock,
                proc_root=self._proc_root,
            )

    def _live_frame(self, client: AtspiClient, app: AppRef, *, deadline: float) -> Ref:
        """The frame *app*'s window id names on route ``wa`` or ``wx``, or a refusal once gone."""
        from kiro_crew.computer_use import linux_wayland

        frame = linux_wayland.live_frame(
            client, self._ids(), app, deadline=deadline, app_label=_label(app)
        )
        if frame is None:
            raise ComputerUseError(_ERR_NO_WINDOW.format(app=_label(app)))
        return frame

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
        """The session's verdict; with no desktop, the private desktop's answer first.

        Never starts anything and never raises.
        """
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
            if not verdict.supported and self._env is None:
                from kiro_crew.computer_use import private_desktop

                answer = private_desktop.status_answer()
                if answer is not None:
                    return BackendStatus(
                        supported=answer[0], platform_id=PLATFORM_LINUX, reason=answer[1]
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

    def session_refusal(self) -> "str | None":
        """Why no call can run on the private desktop the keystone asks for, read only.

        ``None`` while it runs; otherwise why it does not run now. It never starts the
        desktop and never takes the stop notice the next call is owed, so the live view
        may ask it. With the key off there is no refusal here, and each call refuses a
        session it cannot drive. An injected environment is used as it is. Never raises.
        """
        if self._env is not None:
            return None
        from kiro_crew.computer_use import private_desktop as pd

        try:
            if not pd.wanted():
                return None
            snapshot = pd.get_shared().status()
        except Exception:  # noqa: BLE001 -- a desktop that cannot be read is not running
            logger.debug("private desktop read failed", exc_info=True)
            return pd.TEXT_NOT_RUNNING
        if snapshot.state == pd.STATE_RUNNING:
            return None
        return snapshot.reason or pd.TEXT_NOT_STARTED

    def session_refusal_for_call(self) -> "str | None":
        """While the keystone asks for the private desktop, start it for this call.

        ``None`` once it runs; otherwise why no call can run on it yet. With the key off
        there is no refusal here, and each call refuses a session it cannot drive. An
        injected environment is used as it is. Never raises.
        """
        if self._env is not None:
            return None
        from kiro_crew.computer_use import private_desktop

        return private_desktop.dispatch_refusal()

    def probe_permissions(self) -> PermissionProbe:
        # X11 and AT-SPI have no per-app permission a user grants.
        return PermissionProbe(
            accessibility=PERMISSION_UNSUPPORTED, screen_recording=PERMISSION_UNSUPPORTED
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
            if self._frames_lane():
                return self._frame_snapshot(app, req)
            from kiro_crew.computer_use import (
                linux_session,
                linux_wayland,
                snapshot_linux,
                x11_capture,
                x11_windows,
            )

            deadline = self._deadline()
            with self._session(deadline) as sess:
                plain = sess.route == linux_session.ROUTE_X
                if not plain and not linux_wayland.x_window_of(self._ids(), app):
                    # A frame's id, or one that names nothing, which the frame lane refuses.
                    return self._frame_snapshot(app, req)
                win = self._window(sess, app)
                snap, refs = self._walk_window(sess, win, app, req, deadline=deadline)
                if not plain:
                    # No real machine has shown that an X client's pixels on
                    # Xwayland hold only its own window, so none are read, whatever
                    # the window holds and whatever was asked.
                    snap = replace(snap, image_omitted=OMITTED_NO_CAPTURE_ROUTE)
                elif req.want_image and floors.screenshot_permitted(snap):
                    capture = x11_capture.capture_window(
                        sess.conn, win, max_px=req.image_max_px, quality=req.image_quality
                    )
                    snap = snapshot_linux.attach_capture(snap, capture)
                # Read last: the target policy is asked about it, for these rows and this picture.
                title = x11_windows.title_of(sess.conn, win.xid) or snap.window_title
                snap = replace(snap, window_title=title, walked_title=snap.window_title)
            self._remember(refs)
            return DriverResult(ok=True, snapshot=snap)

        result = _guarded("snapshot", _named("snapshot", run))
        if result.ok:
            from kiro_crew.computer_use import private_desktop

            private_desktop.window_seen()
        return result

    def _walk_window(
        self,
        sess: X11Session,
        win: X11Window,
        app: AppRef,
        req: SnapshotRequest,
        *,
        deadline: float,
        lock_wait: float = ATSPI_LOCK_WAIT_SECS,
    ) -> tuple[Snapshot, WalkRefs]:
        """One AT-SPI walk of *win* at *req*'s budget, as a snapshot without pixels.

        The one walk of an X window: :meth:`snapshot` and the live stream
        (``live_capture_linux``) both read the tree through it. It writes no index;
        the caller decides whether to :meth:`_remember` the refs. The shared client is
        waited for at most *lock_wait* (:class:`AtspiBusy` past it).
        """
        from kiro_crew.computer_use import snapshot_linux, x11_windows
        from kiro_crew.computer_use.atspi_tree import (
            WALK_DEADLINE_SECS,
            extents_are_window_relative,
        )

        label = _label(app)
        with self._client(deadline, sess.conn, lock_wait=lock_wait) as client:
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
        return snapshot_linux.build_snapshot(
            app, win, walk, req, captured_at=self._clock(), frame_extents=frame_extents
        )

    def _frame_snapshot(self, app: AppRef, req: SnapshotRequest) -> DriverResult:
        """:meth:`snapshot` of a frame on route ``wa`` or ``wx``: its tree, and no pixels."""
        from kiro_crew.computer_use import linux_wayland

        deadline = self._deadline()
        with self._client(deadline) as client:
            frame = self._live_frame(client, app, deadline=deadline)
            snap, refs = linux_wayland.snapshot(
                client,
                frame,
                app,
                req,
                deadline=deadline,
                clock=self._clock,
                app_label=_label(app),
            )
        self._remember(refs)
        return DriverResult(ok=True, snapshot=snap)

    # -- the owner's live stream (live_capture_linux) ------------------------------

    #: The walk that followed the last live frame's capture, built on the first frame.
    _live_walks: "floors.LiveWalks | None" = None
    #: The live stream's screen lock answers, built on the first frame.
    _live_locks: "LiveLockReads | None" = None
    #: The ``DISPLAY`` a live tick last found was not route ``x``, and when; or None.
    _live_refused_display: "tuple[str, float] | None" = None

    def live_streams_here(self) -> bool:
        """Route ``x`` only, as far as the environment and the last live tick show it.

        See :func:`kiro_crew.computer_use.live_capture_linux.streams_here`.
        """
        from kiro_crew.computer_use import live_capture_linux

        try:
            return live_capture_linux.streams_here(self)
        except Exception:  # noqa: BLE001 - read with the live facts, outside every guard
            return False

    def live_frame(self, app: AppRef, req: SnapshotRequest) -> DriverResult:
        """One frame of the owner's live stream, under the shared guard.

        Route ``x`` only, and never while the screen is locked; see
        :mod:`kiro_crew.computer_use.live_capture_linux`. A model call that holds the
        shared AT-SPI connection past the stream's short wait makes the tick yield
        (``live_source.TICK_YIELDED``), with no frame sent: a capture taken before the
        walk that yielded is dropped.
        """
        from kiro_crew.computer_use import live_capture_linux, live_source
        from kiro_crew.computer_use.linux_screen_lock import LiveLockReads

        walks = self._live_walks
        if walks is None:
            walks = self._live_walks = floors.LiveWalks(self._clock)
        locks = self._live_locks
        if locks is None:
            locks = self._live_locks = LiveLockReads(self._clock)

        def run() -> DriverResult:
            try:
                return live_capture_linux.live_frame(self, app, req, walks, locks)
            except AtspiBusy:
                return DriverResult(ok=False, app=app, text=live_source.TICK_YIELDED)

        return _guarded("live_frame", _named("live_frame", run))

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
        _find_in,
        _launch_keys,
        _per_process,
        _place,
        _runs_launched,
        _toolkit_label,
        _unread_launched,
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
        _ERR_LAUNCH_UNREAD,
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
        _NOTE_WINDOWS_CUT,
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
