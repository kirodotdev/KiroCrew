"""The Linux source of the owner's live stream: one capture in memory between two walks.

Called by ``LinuxBackend.live_frame`` on the live hub's own thread, once per tick, for
the window the agent drives. Route ``x`` alone streams: a real X11 session, and the
private desktop's Xvfb, which is one. Each tick:

1. refuses routes ``wa`` and ``wx`` with ``unsupported`` before any read. The
   environment the tick reads once shows them first (``linux_session.env_route``, as
   ``LinuxBackend._raw_input_off`` reads it); Xwayland with no Wayland variable shows
   only once its server answers, so the session is opened on that environment and its
   route asked again before the window is read. The model's own snapshot on those
   routes carries no image (``OMITTED_NO_CAPTURE_ROUTE``): Xwayland's pixels are never
   read, and the stream reads none either. :func:`streams_here` reads the same answers
   before a stream opens, so on those routes no stream opens and each watching panel is
   told ``unsupported`` once: from the environment at once, and for Xwayland shown by
   its server after the one tick that found it on that display. That display is asked
   again :data:`LIVE_REFUSED_DISPLAY_SECS` later, so an X11 session that later opens on
   the same ``DISPLAY`` streams with no restart;
2. asks whether the screen is locked (:func:`linux_screen_lock.lock_reason`: the
   screen savers on every session bus, xscreensaver's property on the display and the
   login manager, bounded by :data:`linux_screen_lock.LIVE_LOCK_PROBE_SECS` inside the
   tick's deadline) and refuses with ``screen_locked`` before any read of the window.
   It fails closed: any one of them that says locked is enough, and no session bus, one
   that errs or does not answer in time, and an answer of another shape refuse too, as
   ``lock_unreadable``. A desktop with no screen saver to ask, such as the private
   desktop, reads as unlocked. On the private desktop only its own bus is asked, never the real desktop's
   per-user bus nor the login manager. One answer serves one tick at the highest rate
   (:class:`linux_screen_lock.LiveLockReads`), the one step 6 read included;
3. walks the window with AT-SPI at the session's own budget, through the one walk the
   model's snapshot also takes (``LinuxBackend._walk_window``), so the floor below
   judges what the window holds now, not what it held at the model's last read. The
   walk writes no index and keeps no refs (``_remember`` is never called), so an
   element action of the model resolves against the model's own walks only. The walk
   that followed the previous frame's capture serves instead when it read the same
   window at the same budget less than :data:`floors.LIVE_WALK_REUSE_SECS` ago and
   permits a screenshot (:class:`floors.LiveWalks`), so a running stream walks once
   per frame;
4. captures it through :func:`x11_capture.capture_window`, the model's own capture
   without the spool: the screenshot floor first (a secure element, a truncated or
   depth-truncated walk, or an unknown window means nothing is captured), then the
   window listed again and read with ``GetImage``. That capture refuses a minimized or
   hidden window (``minimized``), a size that differs from the listing, a window
   another one covers or that moved during the read, and a blank frame (``blank``);
5. walks the window again when the capture attached a JPEG, and the frame leaves on
   that walk (:func:`floors.capture_between_walks`): a password box that appeared before
   the capture, a walk the budget cut short, a window that is minimized by then, or
   another one holds the frame rather than sending what the capture saw. That walk is
   kept for the next frame;
6. asks about the lock again, never from the kept answer, when there is a JPEG to send,
   and drops it unless the screen is known to be open: it may have locked during the
   tick.

A locker that maps a window over the screen is also caught by the capture's obscured
check, made before and after ``GetImage``, which refuses the window beneath it
(``window_unavailable``) whether or not a screen saver on the bus said so.

The model and the stream share one AT-SPI connection under one lock. The stream waits
for it :data:`LIVE_ATSPI_LOCK_WAIT_SECS` at most, where a model call waits
``ATSPI_LOCK_WAIT_SECS``: when a model call holds it, the tick yields
(``live_source.TICK_YIELDED``) and sends nothing, the source tells the stream it waits
for another chat's window (``another_window``), and the stream asks again on its next
tick. A tick that yields at its first walk has read nothing from the tree; one
that yields at the walk after its capture drops that capture unsent. Every read of a
tick shares one deadline, :data:`LIVE_TICK_DEADLINE_SECS` from its start, so a slow app
holds the connection about as long as the stream keeps the tick and not for a whole
model walk. The search for the desktop's display that ``LinuxBackend._environ`` runs
when the gateway's environment names none is bounded by that deadline too: the tick
reads its environment once for its route, its session and its lock probe, and a walk
that opens the AT-SPI connection reads it under the same deadline.

The JPEG stays in memory: nothing is spooled, written to the index or relayed from
here. A withheld or dropped frame comes back as the walk's snapshot without an image,
and ``floors.live_hold_reason`` names its reason, as it does for every backend. Nothing
here sends input or moves the pointer.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import TYPE_CHECKING

from kiro_crew import dbus_client, platform_compat
from kiro_crew.computer_use import (
    floors,
    linux_screen_lock,
    linux_session,
    snapshot_linux,
    x11_capture,
)
from kiro_crew.computer_use.live_source import LIVE_SLOW_CALL_SECS, REASON_UNSUPPORTED
from kiro_crew.computer_use.types import (
    OMITTED_MINIMIZED,
    AppRef,
    DriverResult,
    Snapshot,
    SnapshotRequest,
)

if TYPE_CHECKING:
    from kiro_crew.computer_use.linux_driver import LinuxBackend
    from kiro_crew.computer_use.linux_session import X11Session

#: The longest a tick waits for the shared AT-SPI connection before it yields to the
#: model call that holds it: well inside ``LIVE_SLOW_CALL_SECS``, so a waiting tick never
#: reads as a slow one, and the stream never queues behind a model call.
LIVE_ATSPI_LOCK_WAIT_SECS = 0.1
#: The one deadline a tick's session, walks and capture share: the slow-call bound
#: itself (1.5 s). The source stops a stream whose tick runs past it (``stalled``), so a
#: walk cut there loses nothing the stream would use, and a slow app holds the shared
#: AT-SPI connection about 1.5 s per tick instead of a model walk's 20 s.
LIVE_TICK_DEADLINE_SECS = LIVE_SLOW_CALL_SECS
#: How long a ``DISPLAY`` a tick found was not route ``x`` stays refused before a tick
#: asks its server again: an X11 login after a Wayland one keeps the ``DISPLAY``, and
#: streams within this long.
LIVE_REFUSED_DISPLAY_SECS = 60.0


def streams_here(backend: LinuxBackend) -> bool:
    """Whether a tick here can return a frame, read with the live view's start facts.

    False on route ``wa`` or ``wx`` shown by the environment, and on the ``DISPLAY`` a
    tick last found was not route ``x`` (Xwayland with no Wayland variable, which only
    its server shows) for :data:`LIVE_REFUSED_DISPLAY_SECS` after it found it. Reads the
    environment once and opens no session of its own; when the gateway's environment
    names no display server, the search for the desktop's display that reading it runs
    (``x11_discovery``) is bounded by one tick's deadline. Another ``DISPLAY``, such as a
    new desktop session's, and the same one past the bound, are asked again by the next
    tick.
    """
    now = backend._clock()
    env = backend._environ(now + LIVE_TICK_DEADLINE_SECS)
    if linux_session.env_route(env) in (linux_session.ROUTE_WA, linux_session.ROUTE_WX):
        return False
    refused = backend._live_refused_display
    if refused is None:
        return True
    display, found_at = refused
    return display != env.get("DISPLAY", "") or now - found_at >= LIVE_REFUSED_DISPLAY_SECS


def live_frame(
    backend: LinuxBackend,
    app: AppRef,
    req: SnapshotRequest,
    walks: floors.LiveWalks,
    locks: linux_screen_lock.LiveLockReads,
) -> DriverResult:
    """One live frame of *app*'s window, at *req*'s walk budget and picture rung.

    *walks* and *locks* are *backend*'s own :class:`floors.LiveWalks` and
    :class:`linux_screen_lock.LiveLockReads`. Raises what the session or a walk raises,
    ``AtspiBusy`` included when a model call holds the AT-SPI connection; the caller
    turns that into a yielded tick and wraps the rest in ``backend.run_guarded``.
    """
    deadline = backend._clock() + LIVE_TICK_DEADLINE_SECS
    env = backend._environ(deadline)
    if linux_session.env_route(env) in (linux_session.ROUTE_WA, linux_session.ROUTE_WX):
        return DriverResult(ok=False, app=app, text=REASON_UNSUPPORTED)
    with backend._session(deadline, env) as sess:
        if sess.route != linux_session.ROUTE_X:
            backend._live_refused_display = (sess.display, backend._clock())
            return DriverResult(ok=False, app=app, text=REASON_UNSUPPORTED)

        def probe() -> str:
            return _lock_reason(backend, sess, env, deadline)

        locked = locks.reason(probe)
        if locked:
            return DriverResult(ok=False, app=app, text=locked)
        snap = floors.capture_between_walks(
            app,
            req,
            walks,
            lambda: _walk(backend, sess, app, req, deadline),
            lambda walked: _capture(backend, sess, app, walked, req),
        )
        locked = locks.reason(probe, fresh=True) if snap.image_jpeg else ""
        if locked:
            return DriverResult(ok=False, app=app, text=locked)
    return DriverResult(ok=True, app=app, snapshot=snap)


def _lock_reason(
    backend: LinuxBackend, sess: X11Session, env: Mapping[str, str], deadline: float
) -> str:
    """One probe of the screen lock of the desktop *env* names, which *sess* shows."""
    return linux_screen_lock.lock_reason(
        env,
        uid=platform_compat.effective_uid(),
        deadline=min(deadline, backend._clock() + linux_screen_lock.LIVE_LOCK_PROBE_SECS),
        clock=backend._clock,
        connect=backend._open_session_bus or dbus_client.connect,
        own_bus_only=_private_desktop_env(env),
        display=sess.conn,
    )


def _private_desktop_env(env: Mapping[str, str]) -> bool:
    """Whether *env* is the private desktop's: the keystone asks for it, or *env* names
    its running start. Its own bus alone then answers for its screen."""
    # Imported here, as the driver does, so importing this module loads no owner code.
    from kiro_crew.computer_use import private_desktop

    owner = private_desktop.peek_shared()
    return private_desktop.wanted() or (owner is not None and owner.owns(env))


def _walk(
    backend: LinuxBackend, sess: X11Session, app: AppRef, req: SnapshotRequest, deadline: float
) -> Snapshot:
    """A fresh walk of *app*'s window, with no index written and no refs kept."""
    win = backend._window(sess, app)
    snap, _refs = backend._walk_window(
        sess, win, app, req, deadline=deadline, lock_wait=LIVE_ATSPI_LOCK_WAIT_SECS
    )
    win = backend._window(sess, app)  # minimized since, it may have listed none of its parts
    if win.viewable and not win.hidden:
        return snap
    return replace(snap, image_omitted=OMITTED_MINIMIZED)


def _capture(
    backend: LinuxBackend, sess: X11Session, app: AppRef, snap: Snapshot, req: SnapshotRequest
) -> Snapshot:
    """The walk's snapshot with its frame, or with the reason it has none.

    The window is listed again here, so the capture judges its size and position now,
    whichever walk came before it.
    """
    if not floors.screenshot_permitted(snap):
        return snap
    win = backend._window(sess, app)
    capture = x11_capture.capture_window(
        sess.conn, win, max_px=req.image_max_px, quality=req.image_quality
    )
    return snapshot_linux.attach_capture(snap, capture)


__all__ = [
    "LIVE_ATSPI_LOCK_WAIT_SECS",
    "LIVE_TICK_DEADLINE_SECS",
    "live_frame",
    "streams_here",
]
