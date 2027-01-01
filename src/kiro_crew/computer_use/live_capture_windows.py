"""The Windows source of the owner's live stream: one capture in memory between two walks.

Called by ``WindowsBackend.live_frame`` on the live hub's own thread, once per tick, for
the window the agent drives. Each tick:

1. asks whether the desktop taking input is this session's own
   (:func:`windows_desktop.input_desktop_reachable`). A definite no, the measured
   answer while the session is locked or disconnected, refuses with ``screen_locked``
   before any read of the window: UI Automation and ``PrintWindow`` keep working behind
   the lock screen, so without it the stream would go on sending the window. An
   unreadable answer refuses nothing. The service has already refused a process outside
   a signed-in desktop session with ``no_desktop_session``;
2. asks :func:`windows_ffi.window_responds`, the probe the walk and the capture also
   ask, with this stream's own bound, :data:`LIVE_RESPONSE_TIMEOUT_MS`. A thread that
   does not take the ``WM_NULL`` within it, or one Windows already counts as hung (the
   send then returns at once), refuses with ``not_responding`` before any walk, from
   the first tick of the hang. The walk's own check waits
   ``windows_ffi.RESPONSE_PROBE_MS``, past the stream's slow-call bound, and its
   refusal names no reason the stream knows. A send that fails any other way refuses
   nothing;
3. walks the window at the session's own budget
   (:func:`snapshot_windows.build_snapshot`), so the floor below judges what the window
   holds now, not what it held at the model's last read. The walk that followed the
   previous frame's capture serves instead when it read the same window at the same
   budget less than :data:`floors.LIVE_WALK_REUSE_SECS` ago and permits a screenshot
   (:class:`floors.LiveWalks`), so a running stream walks once per frame;
4. captures it through :func:`capture_windows.capture_window_frame`, the model's own
   capture without the spool: the screenshot floor first (a secure element, a truncated
   or depth-truncated walk, or an unknown window means nothing is captured), then
   ``PrintWindow`` into a DIB, never ``BitBlt``, DXGI or the display, with a minimized
   window and a blank frame named as such. The capture runs between two reads of the
   window's owner and bounds (:mod:`capture_identity`), so a window that moved, resized,
   closed or changed owner in between drops the frame;
5. walks the window again when the capture attached a JPEG, and the frame leaves on
   that walk (:func:`floors.capture_between_walks`): a password box that appeared before
   the capture, a walk the budget cut short, or another window holds the frame rather
   than sending what the capture saw. That walk is kept for the next frame;
6. asks for the desktop taking input again, as in step 1, when there is a JPEG to send,
   and drops it on a definite no: the session was locked or disconnected during the tick.

The JPEG stays in memory: nothing is spooled, written to the index or relayed from
here. A withheld or dropped frame comes back as the walk's snapshot without an image,
and ``floors.live_hold_reason`` names its reason, as it does for every backend. Nothing
here sends input or moves the pointer.

The walk runs on the hub's thread, so it uses that thread's own COM apartment and UI
Automation client (``windows_ffi``), as every dispatch thread does. The hub's thread
ends once nobody watches, and :func:`release_thread_clients` frees what it built.
"""

from __future__ import annotations

import logging
from dataclasses import replace

from kiro_crew.computer_use import (
    capture_identity,
    capture_windows,
    floors,
    snapshot_windows,
    windows_desktop,
    windows_ffi,
)
from kiro_crew.computer_use.capture_identity import WindowIdentity
from kiro_crew.computer_use.live_source import REASON_NOT_RESPONDING, REASON_SCREEN_LOCKED
from kiro_crew.computer_use.types import (
    OMITTED_WINDOW_CHANGED,
    AppRef,
    DriverResult,
    Snapshot,
    SnapshotRequest,
)

logger = logging.getLogger(__name__)

#: Windows has no window layer to compare; every read names the same one.
_LAYER = 0
#: The longest the check before a frame waits for the window's thread to take the
#: ``WM_NULL``: well inside ``live_source.LIVE_SLOW_CALL_SECS``, where the walk's and the
#: capture's own checks wait ``windows_ffi.RESPONSE_PROBE_MS``.
LIVE_RESPONSE_TIMEOUT_MS = 250


def live_frame(app: AppRef, req: SnapshotRequest, walks: floors.LiveWalks) -> DriverResult:
    """One live frame of *app*'s window, at *req*'s walk budget and picture rung.

    *walks* is the backend's own :class:`floors.LiveWalks`. Raises what the probe or
    the walk raises; the caller wraps it in ``backend.run_guarded``.
    """
    if windows_desktop.input_desktop_reachable() is False:
        return DriverResult(ok=False, app=app, text=REASON_SCREEN_LOCKED)
    if not windows_ffi.window_responds(app.window_id, timeout_ms=LIVE_RESPONSE_TIMEOUT_MS):
        return DriverResult(ok=False, app=app, text=REASON_NOT_RESPONDING)
    snap = floors.capture_between_walks(
        app,
        req,
        walks,
        lambda: snapshot_windows.build_snapshot(app, req),
        lambda walked: _capture(walked, req),
    )
    if snap.image_jpeg and windows_desktop.input_desktop_reachable() is False:
        return DriverResult(ok=False, app=app, text=REASON_SCREEN_LOCKED)
    return DriverResult(ok=True, app=app, snapshot=snap)


def release_thread_clients() -> None:
    """Free the UI Automation clients once the hub's thread ends. Never raises.

    ``release_all_clients`` is the release that is safe from any thread at any moment:
    a call still running on a dispatch thread holds its own reference, and each
    dispatch thread builds a fresh client on its next call.
    """
    try:
        windows_ffi.release_all_clients()
    except Exception:
        logger.debug("releasing the live stream's UI Automation client failed", exc_info=True)


def _capture(snap: Snapshot, req: SnapshotRequest) -> Snapshot:
    """The walk's snapshot with its frame, or with the reason it has none."""
    if not floors.screenshot_permitted(snap):
        return snap
    frame = capture_identity.capture_unchanged(
        lambda: _window_identity(snap.app.window_id),
        lambda: capture_windows.capture_window_frame(
            snap, max_px=req.image_max_px, quality=req.image_quality
        ),
        pid=snap.app.pid,
    )
    if frame is None:
        return replace(snap, image_omitted=OMITTED_WINDOW_CHANGED)
    return frame


def _window_identity(hwnd: int) -> "WindowIdentity | None":
    """The window's owner and bounds now, or ``None`` when it is gone or unreadable."""
    try:
        if not windows_ffi.window_is_live(hwnd):
            return None
        bounds = windows_ffi.window_bounds(hwnd)
        pid = windows_ffi.window_pid(hwnd)
    except Exception:
        logger.debug("could not re-read window %s around its capture", hwnd, exc_info=True)
        return None
    if bounds is None or pid <= 0:
        return None
    return WindowIdentity(pid=pid, layer=_LAYER, bounds=bounds)


__all__ = ["live_frame", "release_thread_clients"]
