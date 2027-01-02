"""Window capture: pixels to a persisted, size-bounded JPEG. Fully in-process.

**No subprocess and no image library.** Not ``/usr/sbin/screencapture``, not
Pillow. ``CGWindowListCreateImage`` grabs one window's pixels and ImageIO's
``CGImageDestination`` encodes them, with ImageIO performing the downscale itself
via ``kCGImageDestinationImageMaxPixelSize``. Three liabilities disappear with
that choice: there is no spawn node for the spawn audit to account for, no
optional dependency to degrade around (Pillow is declared in neither
``setup.cfg`` nor ``pyproject.toml``), and no 204ms process launch per capture.

Why the image is a PATH and never bytes. The MCP transport
(``validation.build_tool_response``) emits ``{"content":[{"type":"text",...}]}``
and cannot express an image block, so a relayed screenshot would have to be
base64 in text — measured at ~41,000 tokens for a single raw window PNG. The
compressed file goes to disk and only its path is relayed, which the model reads
with ``fs_read`` if and only if the accessibility tree was insufficient. At
1280px/q0.55 a real window encodes to ~24KB (~8,300 tokens if read at all), and
the image is corroboration rather than the primary channel.

Size reporting comes from :func:`macos_ffi.jpeg_dimensions` — the ENCODED
dimensions, parsed back out of the JPEG. ``CGImageGetWidth`` on the *input* image
would over-report by the downscale factor (verified: a 1676x1320 window encodes to
1280x1008), and a wrong size in the result would make a model reason about a
resolution it is not going to get.

A frame whose pixels show one colour, or nothing at all, is dropped before it is
encoded (:mod:`blank_frame`, the check every driver shares) and omitted as
``OMITTED_BLANK_FRAME``.

The window is re-read around every capture (:mod:`capture_identity`): its owner,
layer and bounds just before and just after, through
:func:`macos_ffi.window_identity`. A frame whose window moved, changed size, closed or
changed owner in between, or could not be read, is not kept; the round is tried once
more and then the frame is omitted as ``OMITTED_WINDOW_CHANGED``, so a window that
changes while it is captured attaches no frame of it. The two reads are compared with
each other, not with the walk, so a change between the walk and the capture is not
seen.

The encoded frame has exactly one other consumer: :mod:`screencast`, called from
``service.snapshot`` through ``floors.emit_live_frame``, relays these
same bytes to the dashboard's floating live view. It is a relay, not a second
capture — no extra ``CGWindowListCreateImage`` call, no timer, no full-screen
grab — and it re-checks ``has_secure`` plus the permitted screenshot channel
before anything leaves the process. The owner's live stream is the one other
caller: :mod:`live_capture_macos` walks the window again and captures it through
:func:`capture_window_frame`, the same floor and re-check without the spool.

The setup desktop check measures a frame through :func:`measure_snapshot_image`:
the same floor, window re-check and encode, with the bytes kept in memory only.
Nothing is spooled, so no file is written and nothing can be relayed.

Accepted residual risk, stated here because a reviewer will find it: the persisted
JPEGs live in a ``0o700`` temp dir the agent can reach with ``fs_read``. That is
the posture the browse module already ships. Computer use widens WHAT can be in
frame (any window, not one browser tab), which is why capture is per-window and
never full-screen, why a window holding any secure field is not captured at all,
and why the directory is ring-trimmed. It is not claimed to be closed.
"""

from __future__ import annotations

import logging
import math
import os
import tempfile
import time
from dataclasses import replace
from typing import Callable

from kiro_crew import platform_compat
from kiro_crew.computer_use import capture_identity, floors, macos_ffi, other_space_macos, spool
from kiro_crew.computer_use.blank_frame import BlankFrame
from kiro_crew.computer_use.capture_identity import WindowIdentity
from kiro_crew.computer_use.types import (
    DEFAULT_SCREENSHOT_JPEG_QUALITY,
    DEFAULT_SCREENSHOT_MAX_PX,
    MAX_SCREENSHOT_MAX_PX,
    MIN_SCREENSHOT_MAX_PX,
    OMITTED_BLANK_FRAME,
    OMITTED_CAPTURE_FAILED,
    OMITTED_NO_GRANT,
    OMITTED_WINDOW_CHANGED,
    SCREENSHOT_FILE_PREFIX,
    SCREENSHOT_FILE_SUFFIX,
    SCREENSHOT_KEEP,
    AppRef,
    ComputerUseError,
    Snapshot,
)
from kiro_crew.computer_use.work_interval_macos import pause, working

logger = logging.getLogger(__name__)

# Owner-only. The directory holds pixels of the operator's own windows, so no
# other local account may list or read it.
_SHOT_DIR_MODE = 0o700
# ImageIO takes quality as 0.0-1.0; the config field is the 0-100 integer users
# and the dashboard understand.
_QUALITY_SCALE = 100.0
# Millisecond timestamp in the filename: two captures inside the same second are
# routine (a get_state followed by a mutating action's re-snapshot) and a
# second-resolution name would collide and silently overwrite.
_TIMESTAMP_SCALE = 1000

#: The most pixels one frame holds on macOS and Windows. A vision model scales a
#: larger image down to about this area before reading it, so a larger frame costs
#: more and its printed scale does not match the image the model reads: a point it
#: takes off the image lands short of the control.
SCREENSHOT_PIXEL_BUDGET = 1_150_000


def budget_long_edge(bounds: "tuple[float, float, float, float] | None", max_px: int) -> int:
    """The long edge to encode a window of *bounds* at: *max_px*, or shorter.

    Shorter when a frame of the window's shape at *max_px* would hold more than
    :data:`SCREENSHOT_PIXEL_BUDGET` pixels. Only the shape counts, so points and
    pixels give the same edge. The capture and the encoder each round the short
    side, so it is allowed two pixels more than the shape gives: the edge ``e`` is
    the largest with ``e * (e * short / long + 2)`` inside the budget. *max_px*
    unchanged for a window with no size.
    """
    if not bounds:
        return max_px
    long_side, short_side = max(bounds[2], bounds[3]), min(bounds[2], bounds[3])
    if short_side <= 0:
        return max_px
    ratio = short_side / long_side
    edge = int((math.sqrt(1.0 + ratio * SCREENSHOT_PIXEL_BUDGET) - 1.0) / ratio)
    return min(max_px, edge)


def shots_dir() -> str:
    """Path to the screenshot directory (no side effects).

    Resolved through :func:`macos_ffi.shots_dir_default`, which builds it from
    ``tempfile.gettempdir()`` rather than a hardcoded ``/tmp`` — the reason a
    Windows port would not need an edit here.
    """
    return macos_ffi.shots_dir_default()


def ensure_shots_dir() -> str:
    """Return a screenshot folder this user owns, created ``0o700``.

    The default name is fixed under the temp folder, which is shared when the gateway
    runs with ``TMPDIR`` unset or ``/tmp``, so another account can hold it first, as a
    folder or a link. A folder this account does not own is never used, as on Linux
    (``service._shot_dir``): the spool moves to the per-user Darwin temp folder, and
    when that fails too the raise degrades the capture to a tree-only result.
    """
    path = shots_dir()
    # A parent other accounts can write into, with no sticky bit, lets one of them swap
    # the folder between this check and the write, so the default is not used there.
    if spool.entries_held(os.path.dirname(path)) and _owned_spool(path):
        return path
    logger.warning(
        "computer-use screenshot folder %s is not a folder this account alone controls;"
        " not using it",
        path,
    )
    user_temp = spool.darwin_user_temp()
    if user_temp and spool.private_dir(user_temp):
        fallback = os.path.join(user_temp, os.path.basename(path))
        if _owned_spool(fallback):
            return fallback
    raise OSError(f"computer-use screenshot folder {path} is not a folder this account owns")


def _owned_spool(path: str) -> bool:
    """Whether *path* is a real folder this user owns (created first, ``0o700``), by the
    rule the Linux spool uses (:func:`spool.owned_real_dir`).

    ``mode=`` on ``makedirs`` is applied by the OS through the umask, and skipped for a
    folder that exists, so the mode is re-asserted with
    :func:`platform_compat.chmod_safe`. A mode that cannot be applied only warns: a
    filesystem with no modes must not disable the feature.
    """
    try:
        os.makedirs(path, mode=_SHOT_DIR_MODE, exist_ok=True)
        st = os.lstat(path)
    except OSError:
        # A file or a dangling link holds the name, or the folder cannot be made or read.
        return False
    if not spool.owned_real_dir(st):
        return False
    try:
        platform_compat.chmod_safe(path, _SHOT_DIR_MODE)
    except OSError:
        logger.warning(
            "SECURITY: could not restrict computer-use screenshot dir %s to owner-only", path
        )
    return True


@working()
def capture_snapshot_image(
    snap: Snapshot,
    *,
    max_px: int = DEFAULT_SCREENSHOT_MAX_PX,
    quality: int = DEFAULT_SCREENSHOT_JPEG_QUALITY,
    walk_again: "Callable[[], Snapshot] | None" = None,
) -> Snapshot:
    """Capture *snap*'s window, persist the JPEG, and return an updated snapshot.

    *walk_again* reads the window once more after the capture and before anything is
    kept: a password field that appeared since *snap* was read withholds the picture, as
    in the live view (``floors.capture_between_walks``), and that read is returned.

    Returns the snapshot UNCHANGED (no image) when:

    * the snapshot contains any secure element — the always-on floor. A password
      field's rendered glyphs are a credential even though the tree redacted its
      value, and there is no reliable way to blank a sub-rectangle of an
      already-encoded JPEG, so suppression is whole-window. The renderer says so
      explicitly rather than silently omitting the line, because a model that
      asked for pixels and got none retries in a loop unless it is told the
      omission was deliberate;
    * the window id is unknown.

    A capture that is ATTEMPTED and attaches nothing returns the snapshot with
    ``image_omitted`` set instead, so the renderer can say so:
    ``OMITTED_WINDOW_CHANGED`` when the window read before the capture was not the
    snapshot app's, or the read after it differed, in both tries;
    ``OMITTED_BLANK_FRAME`` when the captured pixels showed one colour or nothing at
    all (:mod:`blank_frame`);
    ``OMITTED_CAPTURE_FAILED`` when the capture or encode produced no bytes (a closed
    window yields a NULL image, verified, not a crash), or persisting failed. The
    same retry-loop reasoning as the secure note applies to a failure the model
    cannot see.

    Never raises. The accessibility tree is the primary channel, so a capture
    failure must degrade the result rather than fail the observation.
    """
    captured = capture_window_frame(snap, max_px=max_px, quality=quality)
    if not captured.image_jpeg:
        return captured
    if walk_again is not None:
        try:
            after = walk_again()
        except ComputerUseError:
            return replace(snap, image_omitted=OMITTED_WINDOW_CHANGED)
        if not floors.screenshot_permitted(after):
            return after
    path = persist_jpeg(captured.image_jpeg)
    if not path:
        return replace(snap, image_omitted=OMITTED_CAPTURE_FAILED)
    # The live-view mirror is offered by ``service.snapshot`` once the frame is
    # spooled, from one place for every backend; nothing is relayed from here.
    return replace(captured, image_path=path)


def capture_window_frame(
    snap: Snapshot, *, max_px: int, quality: int, may_ask: bool = False
) -> Snapshot:
    """Capture *snap*'s window into memory: the floor, the window re-check, the encode.

    The half of :func:`capture_snapshot_image` before the spool, and the whole capture
    of the owner's live stream (:mod:`live_capture_macos`), which never writes a file.
    The snapshot comes back unchanged when the floor withholds the window, with
    ``image_omitted`` set when there is no picture for another reason, and otherwise
    with the JPEG and its encoded size. Never raises.

    A capture without the Screen Recording grant makes macOS ask the person for it, and
    only their own click on a setup step may do that. So unless *may_ask*, which is that
    click, nothing is captured while the grant does not read as given
    (``OMITTED_NO_GRANT``).
    """
    # The always-on floor (secure element, truncated walk, unknown window), read
    # from the one predicate every backend shares. ``service.snapshot`` applies it
    # again to whatever any backend returns; checking here as well means a
    # withheld window is never even encoded.
    if not floors.screenshot_permitted(snap):
        return snap
    if not may_ask and not screen_recording_granted():
        return replace(snap, image_omitted=OMITTED_NO_GRANT)
    # The window can show another document or be on another desktop by now, and again once
    # it was captured. Neither changes its id, its owner or its place.
    snap = other_space_macos.picture_checked(snap)
    if snap.image_omitted or not floors.screenshot_permitted(snap):
        return snap

    frame = capture_identity.capture_unchanged(
        lambda: _window_identity(snap.app.window_id),
        lambda: _encode_window(snap.app, max_px=max_px, quality=quality),
        pid=snap.app.pid,
    )
    if frame is None:
        return replace(snap, image_omitted=OMITTED_WINDOW_CHANGED)
    snap = other_space_macos.picture_checked(snap)
    if snap.image_omitted or not floors.screenshot_permitted(snap):
        return snap
    raw, width, height, omitted = frame
    if omitted:
        return replace(snap, image_omitted=omitted)
    # ``dataclasses.replace``, NOT a field-by-field rebuild. Enumerating the fields
    # here made this function silently lossy: every field added to ``Snapshot``
    # afterwards was dropped whenever a screenshot was attached, and the shape of the
    # loss is what made it nasty — the SAME snapshot without a screenshot carried
    # them fine, so it would only misbehave on responses that also carry an image.
    # (Caught with ``window_bounds``/``selected_text``, whose absence would delete the
    # element-frame origin line from exactly those responses.) ``replace`` cannot go
    # stale; ``test_attaching_a_screenshot_preserves_EVERY_other_snapshot_field``
    # pins it field-by-field over the whole dataclass.
    return replace(snap, image_jpeg=raw, image_width=width, image_height=height)


def measure_snapshot_image(snap: Snapshot, *, max_px: int = MIN_SCREENSHOT_MAX_PX) -> Snapshot:
    """Capture and encode *snap*'s window for the desktop check, and keep nothing.

    :func:`capture_window_frame` at the smallest long edge: the same floor, window
    re-check and encode as :func:`capture_snapshot_image`, so a window the floor
    withholds comes back unchanged, and a capture that attaches nothing sets the same
    ``image_omitted`` code. A frame sets ``image_jpeg`` and the encoded size, so the
    caller can measure it, and nothing is spooled: no file is written and no
    ``image_path`` is set, so nothing can relay it. The capture is a direct one, so on
    macOS 15 and later it is what makes macOS ask whether the responsible app may
    capture the screen. It is the owner's click on Run check, so it is the one capture
    that may make macOS ask. Never raises.
    """
    return capture_window_frame(
        snap, max_px=max_px, quality=DEFAULT_SCREENSHOT_JPEG_QUALITY, may_ask=True
    )


def screen_recording_granted() -> bool:
    """Whether macOS says now that this process may capture; a failed read is a no."""
    try:
        return macos_ffi.preflight_screen_capture()
    except Exception:
        logger.debug("could not read the Screen Recording grant", exc_info=True)
        return False


def _window_identity(window_id: int) -> "WindowIdentity | None":
    """The window's owner, layer and bounds now, or ``None`` when they cannot be read."""
    try:
        return macos_ffi.window_identity(window_id)
    except Exception:
        logger.debug("could not re-read window %s around its capture", window_id, exc_info=True)
        return None


def _encode_window(app: AppRef, *, max_px: int, quality: int) -> tuple[bytes, int, int, str]:
    """Capture + encode one window. Returns ``(bytes, width, height, omitted)``.

    *omitted* is the ``OMITTED_*`` code when there are no bytes: a blank frame, or any
    other failure, and ``""`` with an image.

    Clamps *max_px* and *quality* here rather than trusting the caller: the MCP
    schemas validate agent input, but this function is also reachable from config,
    and a zero or negative ``max_px`` handed to ImageIO would produce either a
    degenerate image or an unbounded one.
    """
    clamped_px = max(MIN_SCREENSHOT_MAX_PX, min(int(max_px), MAX_SCREENSHOT_MAX_PX))
    clamped_quality = max(1, min(int(quality), 100)) / _QUALITY_SCALE
    pause()  # macOS can need seconds for this, and an end of the process waits for a thread in one
    try:
        raw, width, height = macos_ffi.capture_window_jpeg(
            app.window_id, max_px=clamped_px, quality=clamped_quality
        )
    except BlankFrame:
        logger.debug("window capture of %s produced a blank frame", app.label)
        return b"", 0, 0, OMITTED_BLANK_FRAME
    except Exception:
        logger.debug("window capture failed for %s", app.label, exc_info=True)
        return b"", 0, 0, OMITTED_CAPTURE_FAILED
    return raw, width, height, "" if raw else OMITTED_CAPTURE_FAILED


def persist_jpeg(raw: bytes) -> str:
    """Write *raw* into the screenshot dir and return its path, or ``""``.

    Owner-only on the file as well as the directory
    (:func:`platform_compat.restrict_to_owner`, which is fail-loud): defence in
    depth for the case where the directory mode could not be applied.

    Ring-trims after writing so the directory is bounded whatever happens next —
    trimming first would leave the cap violated by exactly one file for the
    lifetime of a session that then crashed.
    """
    if not raw:
        return ""
    try:
        directory = ensure_shots_dir()
        # ATOMIC unique allocation, not a millisecond timestamp. The gateway
        # offloads snapshots to a thread pool, so two captures of DIFFERENT apps can
        # land in the same millisecond; a timestamp-only name then resolves to one
        # path and both writers open it — the second overwrites the first and one
        # caller is handed a screenshot of an application it never asked about
        # (a cross-app pixel leak, not merely a lost file).
        #
        # ``mkstemp`` also creates the file 0o600 from the outset, so there is no
        # window in which it exists world-readable before ``restrict_to_owner``
        # runs. The timestamp stays in the prefix because the ring trim orders by
        # mtime and a human reading the spool wants it.
        prefix = f"{SCREENSHOT_FILE_PREFIX}{int(time.time() * _TIMESTAMP_SCALE)}-"
        handle_fd, path = tempfile.mkstemp(
            prefix=prefix, suffix=SCREENSHOT_FILE_SUFFIX, dir=directory
        )
    except OSError:
        # Allocation itself failed — ``mkstemp`` raised, so no file exists and
        # there is nothing to remove.
        logger.warning("could not persist computer-use screenshot", exc_info=True)
        return ""
    try:
        handle = os.fdopen(handle_fd, "wb")
    except OSError:
        logger.warning(
            "could not write computer-use screenshot; removing the partial frame",
            exc_info=True,
        )
        # ``fdopen`` raised before adopting the descriptor (fd pressure), so
        # nothing will ever close it — close it here, or the unlink below fails
        # on Windows, which refuses to remove a file with an open handle. This
        # is the ONLY branch that may close the raw fd: once ``fdopen`` returns,
        # the file object owns it, and a second ``os.close`` on the number could
        # hit an unrelated descriptor another executor thread was just handed.
        try:
            os.close(handle_fd)
        except OSError:
            pass
        try:
            os.unlink(path)
        except OSError:
            pass
        return ""
    try:
        with handle:
            handle.write(raw)
    except OSError:
        logger.warning(
            "could not write computer-use screenshot; removing the partial frame",
            exc_info=True,
        )
        # The ``mkstemp`` above succeeded, so this invocation owns *path* and no
        # caller will ever receive it — without the unlink the partially-written
        # frame (which can hold sensitive screen pixels) sits in the spool as an
        # orphan until the ring trim happens to reach it. Best-effort: cleanup
        # must never mask the original failure. The ``with`` has already closed
        # the descriptor; do NOT close the fd number again (see above).
        try:
            os.unlink(path)
        except OSError:
            pass
        return ""
    try:
        platform_compat.restrict_to_owner(path)
    except OSError:
        # Warn and continue — the same posture every other secret-bearing writer
        # in this repo takes. The file is already inside a 0o700 directory.
        logger.warning(
            "SECURITY: could not restrict computer-use screenshot %s to owner-only", path
        )
    trim_shots_dir(directory=directory)
    return path


def trim_shots_dir(keep: int = SCREENSHOT_KEEP, *, directory: str | None = None) -> int:
    """Delete all but the newest *keep* screenshots. Returns the number removed.

    The directory is a cache, not an archive: a long session must not be able to
    fill the temp volume. Ordered by filename rather than by mtime — the names
    carry a millisecond timestamp, so a lexical sort IS chronological and needs no
    ``stat`` per file.

    Never raises: a file another process removed concurrently, or one we cannot
    delete, is skipped. *directory* is the folder :func:`ensure_shots_dir` chose,
    default :func:`shots_dir`.
    """
    if keep <= 0:
        return 0
    directory = directory or shots_dir()
    try:
        names = sorted(
            name
            for name in os.listdir(directory)
            if name.startswith(SCREENSHOT_FILE_PREFIX) and name.endswith(SCREENSHOT_FILE_SUFFIX)
        )
    except OSError:
        return 0
    removed = 0
    for name in names[: max(0, len(names) - keep)]:
        try:
            os.unlink(os.path.join(directory, name))
            removed += 1
        except OSError:
            logger.debug("could not trim screenshot %s", name, exc_info=True)
    return removed


__all__ = [
    "SCREENSHOT_PIXEL_BUDGET",
    "budget_long_edge",
    "capture_snapshot_image",
    "capture_window_frame",
    "ensure_shots_dir",
    "measure_snapshot_image",
    "persist_jpeg",
    "shots_dir",
    "trim_shots_dir",
]
