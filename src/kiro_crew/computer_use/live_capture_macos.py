"""The macOS source of the owner's live stream: one capture in memory between two walks.

:class:`MacOSLiveFrame` is ``MacOSBackend``'s live-stream half, kept here so the driver
module holds no stream code: its ``live_frame`` runs on the live hub's own thread, once
per tick, for the window the agent drives. Each tick:

1. reads whether the Mac's screen is locked (:func:`session_macos.screen_locked`,
   fresh, a definite yes only) and refuses with ``screen_locked`` before any read of
   the window. The service has already refused a process outside the desktop session
   with ``no_desktop_session``;
2. walks the window at the session's own budget (:func:`snapshot_macos.build_snapshot`),
   so the floor below judges what the window holds now, not what it held at the
   model's last read. The walk that followed the previous frame's capture serves
   instead when it read the same window at the same budget less than
   :data:`floors.LIVE_WALK_REUSE_SECS` ago and permits a screenshot
   (:class:`floors.LiveWalks`), so a running stream walks once per frame;
3. captures it through :func:`capture_macos.capture_window_frame`: the screenshot
   floor first (a secure element, a truncated or depth-truncated walk, or an unknown
   window means nothing is encoded), then the window's owner, layer and bounds read
   before and after the capture (:mod:`capture_identity`), so a window that moved,
   resized, closed or changed owner in between drops the frame;
4. walks the window again when the capture attached a JPEG, and the frame leaves on
   that walk (:func:`floors.capture_between_walks`): a password field that appeared
   before the capture, a walk the budget cut short, or another window holds the frame
   rather than sending what the capture saw. That walk is kept for the next frame;
5. reads the lock again, the same way, when there is a JPEG to send, and drops it when
   the screen locked during the tick.

The JPEG stays in memory: nothing is spooled, written to the index or relayed from
here. A withheld or dropped frame comes back as the walk's snapshot without an image,
and ``floors.live_hold_reason`` names its reason, as it does for every backend. Nothing
here sends input or moves the pointer.
"""

from __future__ import annotations

from kiro_crew.computer_use import capture_macos, floors, session_macos, snapshot_macos
from kiro_crew.computer_use.backend import run_guarded
from kiro_crew.computer_use.live_source import REASON_SCREEN_LOCKED
from kiro_crew.computer_use.types import AppRef, DriverResult, SnapshotRequest
from kiro_crew.computer_use.work_interval_macos import working


class MacOSLiveFrame:
    """``MacOSBackend``'s live-stream verb and the flag the live hub reads before it.

    Listed before ``ComputerUseBackend`` in ``MacOSBackend``'s bases, so both override
    that class's defaults.
    """

    #: A window capture can be the first that raises the screen-capture question.
    live_capture_needs_consent = True

    #: The walk that followed the last live frame's capture, built on the first frame.
    _live_walks: "floors.LiveWalks | None" = None

    def live_frame(self, app: AppRef, req: SnapshotRequest) -> DriverResult:
        """One frame of the owner's live stream, under ``run_guarded``; see :func:`live_frame`."""
        walks = self._live_walks
        if walks is None:
            walks = self._live_walks = floors.LiveWalks()
        with working(False):  # nobody waits for a frame
            return run_guarded("live_frame", lambda: live_frame(app, req, walks))


def live_frame(app: AppRef, req: SnapshotRequest, walks: floors.LiveWalks) -> DriverResult:
    """One live frame of *app*'s window, at *req*'s walk budget and picture rung.

    *walks* is the backend's own :class:`floors.LiveWalks`. Raises what the walk
    raises; the caller wraps it in ``backend.run_guarded``.
    """
    if session_macos.screen_locked():
        return DriverResult(ok=False, app=app, text=REASON_SCREEN_LOCKED)
    snap = floors.capture_between_walks(
        app,
        req,
        walks,
        lambda: snapshot_macos.build_snapshot(app, req),
        lambda walked: capture_macos.capture_window_frame(
            walked, max_px=req.image_max_px, quality=req.image_quality
        ),
    )
    if snap.image_jpeg and session_macos.screen_locked():
        return DriverResult(ok=False, app=app, text=REASON_SCREEN_LOCKED)
    return DriverResult(ok=True, app=app, snapshot=snap)


__all__ = ["MacOSLiveFrame", "live_frame"]
