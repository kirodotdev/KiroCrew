"""The built-in driver's desktop check: one permitted window's tree and one measured capture.

The owner's Run check on the built-in Linux and macOS drivers (the setup ``verify``
action) runs :func:`run`, and setup records its outcome in :mod:`check_record`. It goes
through the backend seam only, so it reads the desktop the way an agent's call does:

1. It lists the apps with a window and takes the first :data:`MAX_CHECK_WINDOWS`
   that :func:`policy.check_app` permits, in the listing's order. Kiro Crew's own
   windows (the self-window rule) and every app the operator's lists deny are
   skipped, as a listing the agent sees skips them, and an allowed-apps entry that
   matched by name counts only when the driver's ``verify_anchor`` vouches for the
   window, as on an agent's call.
2. It reads the first of them with one ``snapshot``, which also asks for the
   window's capture at the smallest encode size. The always-on floors run on it
   (``floors.harden_snapshot``), as for an agent's read, so a window holding a
   password field is never captured. A window whose tree cannot be read, or holds
   no controls, says nothing about the desktop (an app with no accessibility bridge
   publishes none: Tk, Java, Wine, ``xeyes``), so the next one is read instead. The
   first window whose tree reads decides the check, and when none does the first
   failure is the outcome. That outcome also says when more windows were listed
   past the ones the check read, and repeats the driver's note when its listing could
   not read every app, so a readable window the check never reached is not hidden.
3. It only measures the capture: the encoded size, and the driver's own blank-frame
   gate, which drops a frame with no distinct pixels before it is encoded. The
   image is never stored or returned, and nothing here writes a file. A driver
   whose snapshot spools its frame (macOS) passes a *measure* callable instead:
   the window is read with no capture asked for, and the callable captures and
   encodes it in memory only, after the floors ran on the tree.

A session that claims no capture route (the built-in Linux driver on Wayland) asks
for none (``capture=False``): the check reads the tree alone and passes on it, so a
window the capture floor would withhold there still passes, and its detail says no
capture was taken. A driver that answers a requested capture with
``no_capture_route`` counts the same. Every other capture that brought no image fails
the check, naming why.

It never clicks, types or moves the pointer. A driver's failure is an outcome whose
detail names it, never an exception. The app's name and the driver's own sentence
pass the egress redaction before a detail repeats them.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from kiro_crew.computer_use import app_identity, check_record, floors, policy
from kiro_crew.computer_use.types import (
    MIN_SCREENSHOT_MAX_PX,
    OMITTED_BLANK_FRAME,
    OMITTED_CAPTURE_FAILED,
    OMITTED_MINIMIZED,
    OMITTED_NO_CAPTURE_ROUTE,
    OMITTED_NO_GRANT,
    OMITTED_OBSCURED,
    OMITTED_OFF_SCREEN,
    OMITTED_TITLE,
    OMITTED_WINDOW_CHANGED,
    AppRef,
    PolicyConfig,
    Snapshot,
    SnapshotRequest,
)

if TYPE_CHECKING:
    from kiro_crew.computer_use.backend import ComputerUseBackend

logger = logging.getLogger(__name__)

#: One walk at the default tree budget, with the capture at its smallest size.
CHECK_REQUEST = SnapshotRequest(want_image=True, image_max_px=MIN_SCREENSHOT_MAX_PX)
#: The same walk on a session that claims no capture route: no capture is asked for.
TREE_REQUEST = replace(CHECK_REQUEST, want_image=False)
#: Longest driver sentence a detail repeats; a longer one ends in ``check_record.CUT_MARK``.
MAX_REASON_CHARS = 160
#: Permitted windows one check reads at most before it settles on the first failure.
#: Each read is one bounded ``snapshot``, so this bounds how long a check can take.
MAX_CHECK_WINDOWS = 4

PASS_CAPTURED = "read {count} controls of '{app}' and measured a {width}x{height} capture"
PASS_NO_CAPTURE_ROUTE = (
    "read {count} controls of '{app}'; this desktop session has no capture route, so "
    "no capture was taken"
)
ERR_NOT_LISTED = "the open windows could not be listed: {reason}"
ERR_NO_TARGET = (
    "no window was found that Kiro Crew may read; open any app that is not blocked for "
    "Computer Use"
)
ERR_NO_TREE = "the accessibility tree of '{app}' could not be read: {reason}"
ERR_EMPTY_TREE = "the accessibility tree of '{app}' holds no controls"
ERR_NOT_CAPTURED = "the capture of '{app}' brought no image: {why}"
NOTE_MORE_WINDOWS = "The check reads at most {count} windows, and more are open"
REASON_UNSAID = "the driver gave no reason"

#: Why a capture brought no image, by the ``OMITTED_*`` code ``x11_capture`` or
#: ``capture_macos`` stamped, or the floor that withheld it. The check runs on the
#: built-in Linux and macOS drivers, so a code only the Windows capture stamps has no
#: entry.
CAPTURE_REASONS: dict[str, str] = {
    OMITTED_BLANK_FRAME: "the picture came back all one colour",
    OMITTED_MINIMIZED: "the window is minimized",
    OMITTED_OBSCURED: "another window, Kiro Crew's own included, covers part of it",
    OMITTED_CAPTURE_FAILED: "the capture failed",
    OMITTED_WINDOW_CHANGED: "the window moved, changed size or closed while it was captured",
    OMITTED_OFF_SCREEN: "the app is hidden or its window is minimized",
    OMITTED_TITLE: "its title is one computer use may not drive, or could not be read",
    OMITTED_NO_GRANT: "macOS does not let Kiro Crew record the screen",
    floors.WITHHELD_SECURE: "the window shows a password field, so it is never captured",
    floors.WITHHELD_INCOMPLETE: "its tree is larger than one check reads",
    floors.WITHHELD_NO_WINDOW: "it has no window to capture",
    floors.WITHHELD_PAGE_OFF_SCREEN: "it is a web page that is not on the screen, so it is not redrawn",
    floors.WITHHELD_PAGE_PLACE_UNKNOWN: "it is a web page, and which desktop it is on is not known",
}


@dataclass(frozen=True)
class CheckOutcome:
    """Whether the check passed, and a short sentence saying what it found."""

    passed: bool
    detail: str


def _said(text: str) -> str:
    """A driver's sentence as a detail repeats it: redacted, one line and short."""
    said = check_record.shortened(" ".join(policy.redact_result(text).split()), MAX_REASON_CHARS)
    return said or REASON_UNSAID


def _noted(detail: str, notes: Sequence[str]) -> str:
    """*detail*, then *notes*, with *detail* shortened so the notes fit the record."""
    tail = ". ".join(note.rstrip(".") for note in notes if note)
    if not tail:
        return detail
    # The longer join is ". " and the closing ".", three characters beside the two parts.
    room = max(0, check_record.MAX_DETAIL_CHARS - len(tail) - 3)
    head = check_record.shortened(detail, room)
    if head.endswith(check_record.CUT_MARK):
        return f"{head} {tail}."
    return f"{head.rstrip('.')}. {tail}."


def _name(app: AppRef) -> str:
    """The app as a detail names it: its desktop-supplied name, redacted."""
    return policy.redact_result(app.bundle_id or app.name)


def pick_targets(
    apps: Sequence[AppRef],
    cfg: PolicyConfig,
    *,
    verify_anchor: app_identity.AnchorVerifier | None = None,
    limit: int = MAX_CHECK_WINDOWS,
) -> list[AppRef]:
    """The first *limit* listed apps with a window that :func:`policy.check_app` permits.

    *verify_anchor* is the identity check an allowed-apps entry that matched by name
    must also pass (:func:`run` builds it from the backend, as a tool call does). It
    is asked of no app past the last one picked.
    """
    picked: list[AppRef] = []
    for app in apps:
        if len(picked) >= limit:
            break
        if app.window_id > 0 and policy.check_app(app, cfg, verify_anchor=verify_anchor) is None:
            picked.append(app)
    return picked


def pick_target(
    apps: Sequence[AppRef],
    cfg: PolicyConfig,
    *,
    verify_anchor: app_identity.AnchorVerifier | None = None,
) -> AppRef | None:
    """The first listed app with a window that :func:`policy.check_app` permits."""
    picked = pick_targets(apps, cfg, verify_anchor=verify_anchor, limit=1)
    return picked[0] if picked else None


#: Captures a hardened snapshot's window and returns it with the frame in memory
#: (``image_jpeg`` and its size) or ``image_omitted`` set; it keeps nothing.
Measure = Callable[[Snapshot], Snapshot]


def run(
    backend: ComputerUseBackend,
    cfg: PolicyConfig,
    *,
    capture: bool = True,
    measure: "Measure | None" = None,
    no_target: str = ERR_NO_TARGET,
) -> CheckOutcome:
    """List, pick the permitted windows, read their trees and measure one capture.

    *capture* is whether the session claims a capture route; without one only the
    tree is read. *measure*, when given, takes the capture instead of the driver's
    snapshot. The first window whose tree reads decides the outcome. *no_target* is
    the detail when no window may be read (the private desktop says its own).
    """
    listed = backend.list_apps()
    if not listed.ok:
        return CheckOutcome(False, ERR_NOT_LISTED.format(reason=_said(listed.text)))
    # The check a tool call hands every ``check_app`` (``service.anchor_verifier``),
    # built once for this run and asked only after an allowed-apps entry matched.
    verify_anchor = app_identity.dispatch_verifier(lambda app: backend.verify_anchor(app))
    targets = pick_targets(listed.apps, cfg, verify_anchor=verify_anchor)
    cut_note = _said(listed.text) if listed.text else ""
    if not targets:
        return CheckOutcome(False, _noted(no_target, [cut_note]))
    unread: list[CheckOutcome] = []
    for target in targets:
        outcome, tree_read = _check_window(backend, target, capture=capture, measure=measure)
        if tree_read:
            return outcome
        unread.append(outcome)
    # Nothing past the last window read is asked about, so "more" is any later window.
    rest = listed.apps[listed.apps.index(targets[-1]) + 1 :]
    capped = len(targets) >= MAX_CHECK_WINDOWS and any(app.window_id > 0 for app in rest)
    more = NOTE_MORE_WINDOWS.format(count=MAX_CHECK_WINDOWS) if capped else ""
    return CheckOutcome(False, _noted(unread[0].detail, [more, cut_note]))


def _check_window(
    backend: ComputerUseBackend,
    target: AppRef,
    *,
    capture: bool,
    measure: "Measure | None",
) -> tuple[CheckOutcome, bool]:
    """*target*'s outcome, and whether its tree read: only then does it decide the check."""
    app = _name(target)
    driver_captures = capture and measure is None
    read = backend.snapshot(target, CHECK_REQUEST if driver_captures else TREE_REQUEST)
    if not read.ok or read.snapshot is None:
        return CheckOutcome(False, ERR_NO_TREE.format(app=app, reason=_said(read.text))), False
    snap = floors.harden_snapshot(read.snapshot)
    count = len(snap.elements)
    if count == 0:
        return CheckOutcome(False, ERR_EMPTY_TREE.format(app=app)), False
    if capture and measure is not None:
        snap = _measure(measure, snap)
    return _measured(snap, app, count, capture=capture), True


def _measure(measure: Measure, snap: Snapshot) -> Snapshot:
    """*snap* with *measure*'s frame, or marked as a failed capture when it raised."""
    try:
        return measure(snap)
    except Exception:
        logger.debug("the desktop check's capture failed", exc_info=True)
        return replace(snap, image_jpeg=b"", image_omitted=OMITTED_CAPTURE_FAILED)


def _measured(snap: Snapshot, app: str, count: int, *, capture: bool) -> CheckOutcome:
    """The outcome of a window whose tree read: a pass, or the capture's failure."""
    if not capture or snap.image_omitted == OMITTED_NO_CAPTURE_ROUTE:
        return CheckOutcome(True, PASS_NO_CAPTURE_ROUTE.format(count=count, app=app))
    if snap.image_jpeg and snap.image_width > 0 and snap.image_height > 0:
        return CheckOutcome(
            True,
            PASS_CAPTURED.format(
                count=count, app=app, width=snap.image_width, height=snap.image_height
            ),
        )
    code = snap.image_omitted or floors.screenshot_withheld_reason(snap) or ""
    why = CAPTURE_REASONS.get(code, REASON_UNSAID)
    return CheckOutcome(False, ERR_NOT_CAPTURED.format(app=app, why=why))


__all__ = [
    "CAPTURE_REASONS",
    "CHECK_REQUEST",
    "TREE_REQUEST",
    "MAX_CHECK_WINDOWS",
    "CheckOutcome",
    "Measure",
    "pick_target",
    "pick_targets",
    "run",
]
