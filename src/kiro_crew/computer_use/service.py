"""Snapshot, index and screenshot orchestration — the BLOCKING half of computer use.

Every method here is **synchronous and may block**: it calls into a
:class:`~kiro_crew.computer_use.backend.ComputerUseBackend`, which on macOS means
accessibility round-trips to another process and an in-process CoreGraphics
capture. Measured walks run 40-70ms on a healthy app and are bounded by the
driver's messaging timeout, but a genuinely hung target app can park the calling
thread for the whole timeout.

That is why this module is deliberately **sync with no asyncio anywhere**: it runs
in the gateway, and the gateway's rule is that no blocking syscall touches the
event loop. :mod:`kiro_crew.computer_use.tools` is the async half. It offloads
every call here onto computer use's own pool
(:mod:`kiro_crew.computer_use.dispatch_pool`). Keeping the
split at the module boundary means a future caller cannot accidentally await a
blocking body, and this module stays trivially unit-testable against the fake
backend with no event loop at all.

Responsibilities, and only these:

* resolve an app query to an :class:`AppRef` (always from the on-screen window
  list — never a process-name search);
* refuse a launch query that is not an application name, before any driver sees it;
* walk a window into a :class:`Snapshot`, persist any captured pixels, and cache
  the result in the shared :class:`~kiro_crew.computer_use.index.SnapshotIndex`;
* walk the window again before a mutating action and find in it what the model was shown
  (``recognise``), or map the drift a backend's own lookup found (``lookup_drift``);
* forward the mutating verbs to the driver, and say in their result when the real
  pointer moved or keyboard focus was taken and what the action did, as one Effect
  line from the driver's evidence (``_act``, for every driver);
* let one real-pointer gesture at a time reach a driver that sets
  ``serializes_real_pointer``, across every session in the process (the pointer
  lane, ``_pointer_lane``), and check a coordinate gesture's points once it holds
  the lane, right before the driver sends it (``_aimed``).

Deliberately NOT here: the primary-enable check, governance, the target policy and
the response shaping. Those all live at the one dispatch chokepoint in
``tools.py`` so there is exactly one place to read to know what is enforced.
"""

from __future__ import annotations

import logging
import os
import stat
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import replace
from functools import partial
from typing import Callable, Iterator

from kiro_crew import platform_compat
from kiro_crew.computer_use import (
    app_identity,
    effect,
    floors,
    focus_guard,
)
from kiro_crew.computer_use import index as snapshot_index
from kiro_crew.computer_use import (
    live_source,
    lookup_drift,
    policy,
    recognise,
    render,
    stuck_windows,
    walk_stop,
)
from kiro_crew.computer_use.backend import AlreadyOpen, ComputerUseBackend, get_shared_backend
from kiro_crew.computer_use.point_click import PointHit
from kiro_crew.computer_use.screencast import active_turn
from kiro_crew.computer_use.types import (
    CHECK_MAX_DEPTH,
    CHECK_MAX_NODES,
    DEFAULT_ATTACH_SCREENSHOT,
    DEFAULT_MAX_TREE_DEPTH,
    DEFAULT_MAX_TREE_NODES,
    DEFAULT_SCREENSHOT_JPEG_QUALITY,
    DEFAULT_SCREENSHOT_MAX_PX,
    DEFAULT_TEXT_LIMIT,
    ERR_NOT_RECOGNISED,
    MAX_SCREENSHOT_MAX_PX,
    MAX_TEXT_LIMIT,
    MAX_TREE_DEPTH_LIMIT,
    MAX_TREE_NODES_LIMIT,
    MIN_SCREENSHOT_MAX_PX,
    NOTE_FOCUS_MAY_HAVE_MOVED,
    NOTE_FOCUS_TAKEN,
    NOTE_POINTER_MOVED,
    OBS_SCREENSHOT,
    OMITTED_CAPTURE_FAILED,
    OMITTED_NO_CAPTURE_ROUTE,
    POST_ACTION_SETTLE_SECS,
    SCREENSHOT_DIR_NAME,
    SCREENSHOT_FILE_PREFIX,
    SCREENSHOT_FILE_SUFFIX,
    SCREENSHOT_KEEP,
    TOOL_GET_STATE,
    AppRef,
    BackendStatus,
    ClickRequest,
    ComputerUseError,
    DragRequest,
    DriverResult,
    ElementRec,
    LaunchIdentity,
    PermissionProbe,
    Snapshot,
    SnapshotRequest,
)

logger = logging.getLogger(__name__)

# Screenshot spool. ``tempfile.gettempdir()`` (never a hardcoded ``/tmp`` or a
# raw ``TMPDIR`` read) is the idiom the repo pins by source text: it honors the
# platform's real temp location, including the per-user private dir macOS hands a
# sandboxed process.
_SHOT_DIR_MODE = 0o700
# Millisecond resolution in the spooled filename: two captures inside the same
# second are routine (a get_state followed by a mutating action's re-snapshot), and
# a second-resolution name would make the ring trim's name ordering ambiguous. The
# name's UNIQUENESS comes from ``mkstemp``, not from this — see ``_persist_image``.
_TIMESTAMP_SCALE = 1000
# A driver refusal that came back with no text of its own.
_DRIVER_REFUSED = "the computer-use driver refused the call"
#: Joins the other notes of a reply when what was named is somewhere else now.
_NOTE_ELEMENT_NOW = "element {was} is element {now} now"
_NOTE_POINT_NOW = "what was at ({x}, {y}) is at ({now_x}, {now_y}) now"

#: The one real pointer, shared by every session in the process: a gesture that moves
#: it holds this lane from the service's point checks (``_aimed``) to its last posted
#: event, so two sessions never interleave their events on the same cursor and a
#: gesture is checked against the screen it is posted to. Only the gesture is
#: held, which reads the window list and posts input, so a wedged app cannot keep it:
#: the routes that call into an app never enter, and the one app call inside, the
#: macOS guard's accessibility hit test, runs under the process's default
#: accessibility messaging timeout (``macos_ffi_ax.ax_system_wide`` sets none) and
#: ends the gesture at its first error.
_POINTER_LANE = threading.Lock()
#: How long a gesture waits for the lane before it refuses with nothing sent. Well past
#: the slowest gesture a driver holds it for, a drag of ``MAX_DRAG_STEPS`` points.
POINTER_LANE_WAIT_SECS = 15.0
ERR_POINTER_LANE_BUSY = (
    "another computer-use call was still moving the real pointer after {secs:g} "
    "seconds, and the pointer takes one gesture at a time, so this {verb} was not "
    "sent. Nothing was sent; try again once that gesture finishes, or address the "
    "control by element_index, which moves no pointer"
)


class ActionDetail(str):
    """A mutation's confirmation text, and the keyboard focus take it reports.

    The text is ``head``, the driver's detail with its notes, then ``effect_line``, the
    one Effect line ``_act`` adds, on its own line (``""`` for a text without one, such
    as a launch's). The two are kept apart so a note added later
    (:meth:`with_note`) joins the other notes and the Effect line stays last.

    ``focus_take`` is the driver's ``DriverResult.took_focus``: ``True`` when the
    call moved the user's keyboard focus, ``None`` when it may have, ``False``
    otherwise. It is also ``True`` when the target came to the front during the
    call (:meth:`ComputerUseService.front_take`). ``cause`` is the ``focus_guard``
    word for what the call was doing. A ``str``, so a reader of the text sees the
    same confirmation; the dispatcher reads the take with :func:`reported_focus_take`
    for the operator's audit record.
    """

    head: str
    effect_line: str
    focus_take: "bool | None"
    cause: str

    def __new__(
        cls,
        head: str,
        *,
        effect_line: str = "",
        focus_take: "bool | None" = False,
        cause: str = focus_guard.CAUSE_ACTION,
    ) -> "ActionDetail":
        detail = super().__new__(cls, "\n".join(part for part in (head, effect_line) if part))
        detail.head = head
        detail.effect_line = effect_line
        detail.focus_take = focus_take
        detail.cause = cause
        return detail

    def with_note(self, note: str, *, focus_take: "bool | None" = None) -> "ActionDetail":
        """This text with *note* ahead of its Effect line, and *focus_take* when it is given."""
        return ActionDetail(
            _with_note(self.head, note),
            effect_line=self.effect_line,
            focus_take=self.focus_take if focus_take is None else focus_take,
            cause=self.cause,
        )


class ActionRefused(ComputerUseError):
    """A mutation's refusal, and the keyboard focus take it reports.

    A keyboard verb can refuse after its focus write already moved the user's
    focus, so a refusal carries the take as :class:`ActionDetail` does.
    """

    def __init__(self, message: str, *, focus_take: "bool | None" = False) -> None:
        super().__init__(message)
        self.focus_take = focus_take


def reported_focus_take(outcome: object) -> "bool | None":
    """The focus take a mutation's text or refusal reports; ``False`` for anything else."""
    if isinstance(outcome, (ActionDetail, ActionRefused)):
        return outcome.focus_take
    return False


def _with_note(text: str, note: str) -> str:
    return "; ".join(part for part in (text, note) if part)


def reported_focus_cause(outcome: object) -> str:
    """What the call was doing when the take it reports happened."""
    if isinstance(outcome, ActionDetail):
        return outcome.cause
    return focus_guard.CAUSE_ACTION


class ComputerUseService:
    """Blocking orchestration over one backend and one snapshot cache.

    Thread-safe by composition: the backend contract requires thread safety and
    :class:`SnapshotIndex` locks internally. The one piece of state this class
    adds — the screenshot ring — is guarded by :attr:`_shot_lock`, because two
    concurrent snapshots would otherwise race the trim and could unlink a file
    the other just reported to the model.
    """

    def __init__(
        self,
        *,
        backend: "ComputerUseBackend | None" = None,
        idx: "snapshot_index.SnapshotIndex | None" = None,
        wait: "Callable[[float], None]" = time.sleep,
    ) -> None:
        self._backend = backend
        self._index = idx
        self._shot_lock = threading.Lock()
        # The launch settle's pause between frontmost reads; injected by a test.
        self._wait = wait

    # ── wiring ──

    @property
    def backend(self) -> ComputerUseBackend:
        """The active driver.

        Resolved lazily through :func:`get_shared_backend` rather than captured
        in ``__init__`` so a test (or the runtime swap seam) that re-registers a
        backend after this service was built is honored on the next call instead
        of being pinned to a stale instance.
        """
        return self._backend if self._backend is not None else get_shared_backend()

    @property
    def index(self) -> snapshot_index.SnapshotIndex:
        """The active snapshot cache (shared unless one was injected)."""
        return self._index if self._index is not None else snapshot_index.get_shared_index()

    # ── status / diagnostics ──

    def status(self) -> BackendStatus:
        """Whether computer use can run here, and why not if it can't."""
        return self.backend.status()

    def session_refusal(self, state: "dict | None" = None) -> "str | None":
        """Why no call can run in this desktop session, or ``None`` when nothing refuses.

        A read that starts no desktop and takes no notice a call is owed; the live view
        asks :meth:`live_block`, which makes no owner either. On a Linux gateway with no
        desktop session the native driver can use, while the keystone *state* (read here
        when omitted) leaves the private desktop off, that is the offer to start one
        (``private_desktop.offer_refusal``). Otherwise it is the backend's own read
        (``backend.session_refusal``).
        """
        from kiro_crew.computer_use import private_desktop

        offer = private_desktop.offer_refusal(state, self.backend)
        if offer is not None:
            return offer
        return self.backend.session_refusal()

    def session_refusal_for_call(self, state: "dict | None" = None) -> "str | None":
        """:meth:`session_refusal` for the tool call about to run; only dispatch asks it.

        The same offer first, then the backend's answer for a call
        (``backend.session_refusal_for_call``), which may start the private desktop.
        """
        from kiro_crew.computer_use import private_desktop

        offer = private_desktop.offer_refusal(state, self.backend)
        if offer is not None:
            return offer
        return self.backend.session_refusal_for_call()

    def point_click_roles(self) -> frozenset[str]:
        """The roles the backend lets a coordinate ``auto`` click press by element."""
        return self.backend.point_click_roles

    def window_bounds(self, app: AppRef) -> "tuple[float, float, float, float] | None":
        """*app*'s live window rect from the backend, or ``None`` when it cannot say."""
        return self.backend.window_bounds(app)

    def check_point_frame(
        self,
        app: AppRef,
        request: "ClickRequest | DragRequest",
        aimed_in: "tuple[float, float, float, float] | None",
    ) -> None:
        """Refuse a coordinate gesture whose window is not at *aimed_in*, where it was aimed.

        Only for a request aimed at a screen point: a click at x/y, a point ``point_click``
        resolved to a control (``ClickRequest.resolved_from``), and every drag. A live rect
        the backend cannot report refuses with its ``window_bounds_refusal`` when it names
        one. Raises :class:`ComputerUseError`; nothing is sent.

        :meth:`aim` asks it when it has carried the points, and :meth:`_aimed` once more
        inside the pointer lane, right before the driver call.
        """
        point = _aim_point(request)
        if point is None:
            return
        live = self.backend.window_bounds(app)
        refusal = floors.check_window_unmoved(app, aimed_in, live, point)
        if live is None:
            refusal = self.backend.window_bounds_refusal(app) or refusal
        if refusal:
            raise ComputerUseError(refusal)

    def app_windows(self, app: AppRef) -> "tuple[AppRef, ...] | None":
        """*app*'s windows on screen from the backend, front to back, or ``None`` if unknown."""
        result = self.backend.app_windows(app)
        return result.apps if result.ok else None

    def window_names(self, app: AppRef) -> "dict[int, str]":
        """What names each window of *app* in ``app``, by window id, as in the list."""
        windows = self.backend.with_windows((replace(app, named=""),))
        return {ref.window_id: ref.named for ref in windows if ref.named}

    def blocking_window(self, app: AppRef) -> "AppRef | None":
        """The dialog holding *app*'s input from the backend, or ``None`` if none or unknown."""
        result = self.backend.blocking_window(app)
        return result.app if result.ok else None

    def point_target(
        self,
        app: AppRef,
        point: "tuple[float, float]",
        *,
        origin: "tuple[float, float, float, float]",
    ) -> "PointHit | str":
        """The control the backend's live hit test finds at *point*, or its refusal."""
        return self.backend.point_target(app, point, origin=origin)

    def probe_permissions(self) -> PermissionProbe:
        """ADVISORY permission hints. Never a gate — see :class:`PermissionProbe`."""
        return self.backend.probe_permissions()

    def anchor_verifier(self) -> app_identity.AnchorVerifier:
        """The identity check one tool call hands every ``policy.check_app`` it makes.

        Built once per dispatch. It asks the driver's ``verify_anchor`` lazily, only
        when an ``allowed_apps`` entry matched, memoizes the answer per program file for
        this call alone, and turns any failure into a refusal
        (:func:`app_identity.dispatch_verifier`).
        """
        return app_identity.dispatch_verifier(lambda app: self.backend.verify_anchor(app))

    # ── observation ──

    def list_apps(self) -> tuple[AppRef, ...]:
        """Applications with an on-screen window.

        Raises :class:`ComputerUseError` when the driver refuses, so the caller
        has exactly one failure shape to render regardless of whether the driver
        returned ``ok=False`` or the platform has no driver at all.
        """
        result = self.backend.list_apps()
        self._require_ok(result)
        return result.apps

    def list_apps_noted(self) -> tuple[tuple[AppRef, ...], str]:
        """:meth:`list_apps` for the tool: each app followed by its windows where it has
        several (:meth:`ComputerUseBackend.with_windows`), and the note the driver gave.

        The note says the listing could not read every app in full, so an app it
        leaves out may still be open; it is empty otherwise.
        """
        result = self.backend.list_apps()
        self._require_ok(result)
        return self.backend.with_windows(result.apps), result.text

    def resolve_app(self, query: str) -> AppRef:
        """Resolve *query* (display name or bundle id) to one application."""
        result = self.backend.resolve_app(query)
        self._require_ok(result)
        if result.app is None:
            # A driver that reports success without an app is a contract
            # violation; refuse rather than fabricate an AppRef whose pid would
            # later address the wrong process.
            raise ComputerUseError(f"the driver resolved '{query}' to no application")
        return result.app

    def launch_app(
        self,
        query: str,
        *,
        permit: "Callable[[LaunchIdentity], str | None] | None" = None,
        refuse_launched: "Callable[[AppRef], str | None] | None" = None,
    ) -> "tuple[str, AppRef | None]":
        """Start the installed application *query* names. Returns ``(text, app)``, the text an
        :class:`ActionDetail` when this call is what opened *app*.

        Both halves are returned rather than just the confirmation text, because a
        successful launch has TWO outcomes the caller must distinguish: an app whose
        window is on screen (so the dispatcher can snapshot it in the same turn) and
        one whose process started but showed nothing yet. ``None`` is the second case
        and is NOT an error — see the seam contract on
        :meth:`~backend.ComputerUseBackend.launch_app`.

        No snapshot is cached here. An element index only means something relative to
        the walk that produced it, and this method produces none. An app that is already
        open is answered with its window, once *refuse_launched* has nothing against it.

        The query must be a plain application name (:func:`floors.check_launch_query`)
        before any backend sees it. The check runs here so it holds for every driver:
        a native resolver refuses a path only because no catalog name matches one, and
        a driver that reads its catalog another way would otherwise have no such floor.
        """
        refusal = floors.check_launch_query(query)
        if refusal:
            raise ComputerUseError(refusal)
        result = self.backend.launch_app(query, permit=permit, refuse_launched=refuse_launched)
        self._require_ok(result)
        launched = result.app
        if launched is None or isinstance(result, AlreadyOpen):
            return result.text, launched
        if focus_guard.watch_launch(lambda: self.frontmost(launched), self._wait):
            # The app came to the front as it finished starting, which a background
            # launch does not prevent: said here, and recorded by the dispatcher as a
            # launch take.
            text = _with_note(result.text, focus_guard.NOTE_CAME_TO_FRONT)
            return ActionDetail(text, focus_take=True, cause=focus_guard.CAUSE_LAUNCH), launched
        return ActionDetail(result.text), launched

    def snapshot(self, app: AppRef, req: SnapshotRequest, *, session_key: str) -> Snapshot:
        """Walk *app*'s focused window, persist any pixels, and cache the result.

        The cache write is what makes element indices usable by a subsequent
        action call, so it happens here rather than at the call site — a walk the
        model was shown but that was never cached would refuse every follow-up.

        *session_key* namespaces that cache write. It is REQUIRED rather than
        defaulted: an omitted key would silently pool one surface's indices with
        every other's, which is the cross-session mix-up this parameter exists to
        prevent, and a default would make that omission invisible at the call site.
        """
        result = self.backend.snapshot(app, req)
        self._require_ok(result)
        snap = result.snapshot
        if snap is None:
            raise ComputerUseError(f"the driver returned no state for '{app.label}'")
        # The always-on floors, whatever backend produced the walk: secure values
        # dropped, ``has_secure`` recomputed, and pixels withheld from a window
        # holding a secure field or walked incompletely. Before the spool, so a
        # withheld frame never reaches the disk.
        snap = floors.harden_snapshot(snap)
        if req.want_image:
            snap = self._checked_whole(app, req, snap)
        snap = self._persist_image(snap)
        if req.want_image and not snap.image_path and not snap.image_omitted:
            if floors.screenshot_permitted(snap):
                # A requested, PERMITTED capture came back with no image and no
                # reason. The backends that know why stamp a specific code; this is
                # the seam every backend passes, so the generic reason is filled in
                # here and no backend can hand the model a permitted capture with
                # no screenshot and no explanation. A withheld frame is left alone:
                # the renderer announces the secure and truncated refusals from the
                # flags, and the no-window refusal stays unannounced as before.
                snap = replace(snap, image_omitted=OMITTED_CAPTURE_FAILED)
        # The dashboard live view mirrors the spooled frame from here, once, for
        # every backend. The owner's live stream learns the target window and its
        # budget here too, and captures on its own only while someone watches.
        floors.emit_live_frame(snap)
        live_source.publish_target(snap, req)
        # Stamp the budget this walk actually used, so the walk before an action
        # can reproduce the SAME tree rather than the config default. See
        # ``Snapshot.walk_budget`` and :meth:`look_again`.
        # With the rows this walk read of a list, or none: *req* can be that of a walk before.
        snap = render.cleaned(replace(snap, walk_budget=replace(req, rows=snap.rows)))
        turn = active_turn()
        put = partial(self.index.put, snap, session_key=session_key, turn=turn)
        if turn:
            # The model never saw a walk its turn did not live to get: no later index names it.
            live_source.driving().keep_in_turn(session_key, turn, put)
        else:
            put()
        return snap

    def _checked_whole(self, app: AppRef, req: SnapshotRequest, snap: Snapshot) -> Snapshot:
        """*snap* with its picture, when only *req*'s budget kept that back.

        A tree that was cut does not say that the window holds no password field. So the
        window is walked once more to its end, for that alone, and the driver takes the
        picture on that walk (``SnapshotRequest.check_only``). One that finds such a field,
        or does not reach the end either, gives no picture. The tree is read once more after
        it and is the one that is answered: when its controls are elsewhere by then, the
        picture may show another place for one, and is dropped.
        """
        if floors.screenshot_withheld_reason(snap) != floors.WITHHELD_INCOMPLETE:
            return snap
        if snap.page_unseen or snap.image_omitted == OMITTED_NO_CAPTURE_ROUTE:
            return snap
        whole = replace(req, max_nodes=CHECK_MAX_NODES, max_depth=CHECK_MAX_DEPTH, check_only=True)
        result = self.backend.snapshot(app, whole)
        if not result.ok or result.snapshot is None:
            return snap
        seen = floors.harden_snapshot(result.snapshot)
        if seen.image_jpeg or seen.image_path:
            first, after = snap, self.backend.snapshot(app, replace(req, want_image=False)).snapshot
            if after is not None:
                snap = floors.harden_snapshot(after)
            if (
                after is None
                or snap.has_secure
                or recognise.layout(snap.elements) != recognise.layout(first.elements)
            ):
                seen = replace(floors.without_frame(seen), image_omitted=OMITTED_CAPTURE_FAILED)
        return replace(
            snap,
            has_secure=snap.has_secure or seen.has_secure,
            checked_whole=not (seen.truncated or seen.depth_truncated),
            page_unseen=seen.page_unseen,
            image_jpeg=seen.image_jpeg,
            image_path=seen.image_path,
            image_width=seen.image_width,
            image_height=seen.image_height,
            image_omitted=seen.image_omitted,
            window_bounds=seen.window_bounds,
        )

    def cached(self, app: AppRef, *, session_key: str) -> Snapshot:
        """This session's last cached snapshot for *app*, or raise :class:`StaleIndex`.

        Never lazily re-snapshots. A lazy re-walk here would silently let the
        model act on a tree it was never shown, which is precisely the failure
        element indices exist to make impossible.
        """
        return self.index.require(
            app.window_key,
            app.bundle_id or app.name,
            session_key=session_key,
            turn=active_turn(),
        )

    def element(self, snap: Snapshot, element_index: int) -> ElementRec:
        """The record at *element_index* within *snap* (raises :class:`StaleIndex`)."""
        return self.index.resolve(snap, element_index)

    # ── what the model was shown, in the window as it is now ──

    def look_again(self, app: AppRef, req: SnapshotRequest) -> Snapshot:
        """*app*'s window walked now, for :meth:`recognise` and :meth:`aim`. Not cached.

        Made before every mutating action (40-70ms measured; 145 nodes for a native window,
        1431 for a Chromium one). *req* carries the budget the CACHED snapshot was walked
        at, never the config default: a tree walked at ``max_tree_nodes=2001`` has elements
        that a walk at 1200 does not reach. It takes no picture.
        """
        result = self.backend.snapshot(app, replace(req, want_image=False))
        self._require_ok(result)
        if result.snapshot is None:
            raise ComputerUseError(f"the driver returned no state for '{app.label}'")
        return render.cleaned(result.snapshot)

    def recognise(
        self, app: AppRef, shown: Snapshot, rec: ElementRec, now: Snapshot, *, session_key: str
    ) -> "tuple[ElementRec, str]":
        """The element of *now* that is *rec* of *shown*, and the note saying where it is.

        The guard behind element addressing (:mod:`recognise`): the action runs on what is
        recognised, at whatever index, and :class:`~kiro_crew.computer_use.index.ReadAgain`
        is raised when it cannot be told. That drops the cached snapshot, so a second try
        does not name the same index again; *now* is not cached in its place, since the model
        has not seen it. The refusal's reply reads the window again and shows it
        (``tools._refusal_with_state``), and only that shown read is cached.

        Honest limit, stated in the spec too: this narrows the race, it does not eliminate
        it. The tree can still change between this walk and the action a moment later, which
        the driver's own lookup sees when the role or the title is another one
        (:meth:`drift_refusal`).
        """
        passed = now.captured_at - shown.captured_at
        found = recognise.element(shown.walked or shown.elements, rec, now.elements, passed)
        if found is None:
            _require_read(app, now)
            raise self._unrecognised(app, f"element_index {rec.index}", rec, session_key)
        same = found.index == rec.index
        return found, "" if same else _NOTE_ELEMENT_NOW.format(was=rec.index, now=found.index)

    def aim(
        self,
        app: AppRef,
        shown: Snapshot,
        request: "ClickRequest | DragRequest",
        now: Snapshot,
        *,
        session_key: str,
    ) -> "tuple[ClickRequest | DragRequest, str]":
        """*request* with its points on what they were on in *shown*, the window as read.

        A point goes with the window, and with the element under it (:mod:`recognise`). It
        is refused as :meth:`recognise` refuses when that element cannot be told, has
        another size, or has something else over it. A window with no element there has to
        keep its size.
        """
        records, origin, live = (
            shown.walked or shown.elements,
            shown.window_bounds,
            now.window_bounds,
        )
        points, carried = _posted_points(request), []
        for x, y in points:
            if origin is None or live is None:
                raise ComputerUseError(
                    floors.ERR_WINDOW_FRAME_UNKNOWN.format(app=app.name, x=int(x), y=int(y))
                )
            local = x - origin[0], y - origin[1]
            passed = now.captured_at - shown.captured_at
            under, there = recognise.point(records, now.elements, local, passed)
            # What is under the point can be past the end of a tree that was cut.
            cut = any(one.truncated or one.depth_truncated for one in (shown, now))
            if under is None:
                kept = there is not None and floors.same_frame(
                    *((origin, live) if cut else (origin[2:], live[2:]))
                )
            else:
                kept = recognise.is_control(under) or not cut or floors.same_frame(origin, live)
            if not kept:
                raise ComputerUseError(
                    floors.ERR_WINDOW_MOVED.format(app=app.name, x=int(x), y=int(y))
                )
            if there is None:
                assert under is not None
                _require_read(app, now)
                raise self._unrecognised(app, f"({int(x)}, {int(y)})", under, session_key)
            dx, dy = there[0] - local[0], there[1] - local[1]
            carried.append((x + live[0] - origin[0] + dx, y + live[1] - origin[1] + dy))
        note = ""
        for (x, y), (now_x, now_y) in zip(points, carried):
            if (int(x), int(y)) != (int(now_x), int(now_y)):
                said = _NOTE_POINT_NOW.format(
                    x=int(x), y=int(y), now_x=int(now_x), now_y=int(now_y)
                )
                note = _with_note(note, said)
        if isinstance(request, DragRequest):
            request = replace(request, start=carried[0], end=carried[1])
        else:
            request = replace(request, point=carried[0])
        self.check_point_frame(app, request, live)
        return request, note

    @contextmanager
    def drift_refusal(
        self, app: AppRef, rec: "ElementRec | None", *, session_key: str
    ) -> Iterator[None]:
        """Run a mutating verb, turning its lookup's drift refusal into :meth:`recognise`'s.

        For a backend whose element lookup refused the action because the record at the
        index is not *rec* any more (``lookup_drift``): the window changed since the walk
        that recognised it. Every other refusal passes through unchanged.
        """
        try:
            yield
        except lookup_drift.Drifted:
            if rec is None:
                raise
            raise self._unrecognised(app, f"element_index {rec.index}", rec, session_key) from None

    def _unrecognised(
        self, app: AppRef, what: str, rec: ElementRec, session_key: str
    ) -> snapshot_index.ReadAgain:
        """Drop this session's snapshot of *app* and say that *what*, shown as *rec*, is not
        recognised.

        The refusal carries the dropped snapshot's walk budget, so the read of the
        window that follows it (``tools._refusal_with_state``) reproduces that walk.
        """
        turn = active_turn()
        held = self.index.get(app.window_key, session_key=session_key, turn=turn)
        self.index.invalidate(app.window_key, session_key=session_key, turn=turn)
        before = render.describe_record(rec)
        return snapshot_index.ReadAgain(
            ERR_NOT_RECOGNISED.format(what=what, before=before, tool=TOOL_GET_STATE),
            budget=None if held is None else held.walk_budget,
        )

    # ── mutation ──

    def frontmost(self, app: AppRef) -> "bool | None":
        """The backend's frontmost probe for *app*; ``None`` when it is unknown or fails."""
        try:
            return self.backend.frontmost(app)
        except Exception:
            logger.debug("frontmost probe failed", exc_info=True)
            return None

    def front_take(self, app: AppRef, before: "bool | None", detail: ActionDetail) -> ActionDetail:
        """*detail*, with the take said and carried when *app* came to the front.

        The dispatcher reads *before* (:meth:`frontmost`) ahead of a mutating call, and
        calls this after the settle and before the refresh walk. The probe is read
        again only when *app* was behind at the start, and only when the driver did
        not already report the take, so one take is said once. The note joins the
        detail's other notes, ahead of its Effect line, which stays last.
        """
        if before is not False or reported_focus_take(detail) is True:
            return detail
        if not focus_guard.took_front(before, self.frontmost(app)):
            return detail
        return detail.with_note(focus_guard.NOTE_CAME_TO_FRONT, focus_take=True)

    def refused_take(
        self, app: AppRef, before: "bool | None", exc: ComputerUseError, *, note: str = ""
    ) -> ComputerUseError:
        """*exc*, or the same refusal with *note* and with the take, when *app* came to the front.

        Only a refusal the driver gave (:class:`ActionRefused`, so it ran) is read
        again, after the settle a result gets, and only as :meth:`front_take` would. A
        refusal from before the driver ran sent nothing, so it is returned unread.
        """
        if not isinstance(exc, ActionRefused):
            return exc
        if note:
            exc = ActionRefused(_with_note(str(exc), note), focus_take=exc.focus_take)
        if before is not False or exc.focus_take is True:
            return exc
        self._wait(POST_ACTION_SETTLE_SECS)
        if not focus_guard.took_front(before, self.frontmost(app)):
            return exc
        return ActionRefused(_with_note(str(exc), focus_guard.NOTE_CAME_TO_FRONT), focus_take=True)

    def click(
        self,
        app: AppRef,
        rec: "ElementRec | None",
        req: ClickRequest,
        *,
        budget: "SnapshotRequest | None" = None,
        aimed_in: "tuple[float, float, float, float] | None" = None,
    ) -> ActionDetail:
        """Click *rec* or *req*'s point, by the method *req* already resolved to.

        *req* carries a CONCRETE method: ``auto`` is resolved upstream at the
        dispatch chokepoint, and the pointer-moving method has already cleared both
        of its permits there. This layer only forwards.

        *budget* is the walk budget of the snapshot *rec* came from, forwarded so the
        backend looks the index up in the same numbering the drift check verified.
        Every element verb below takes it for the same reason.

        *aimed_in* is the window's rect that :meth:`aim` placed a point in: the window has
        to be there still once the call holds the pointer lane (:meth:`_aimed`). ``None``
        keeps only the bounds floor and the driver's own point checks.
        """
        with self._aimed(app, req, "click", aimed_in):
            result = self.backend.click(app, rec, req, budget=budget)
        return self._act(result, moves_pointer=req.moves_pointer)

    def drag(
        self,
        app: AppRef,
        req: DragRequest,
        *,
        aimed_in: "tuple[float, float, float, float] | None" = None,
    ) -> ActionDetail:
        """Drag between *req*'s two screen points inside *app*, checked as :meth:`click` is."""
        with self._aimed(app, req, "drag", aimed_in):
            result = self.backend.drag(app, req)
        return self._act(result, moves_pointer=req.moves_pointer)

    def type_text(
        self,
        app: AppRef,
        rec: "ElementRec | None",
        text: str,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> ActionDetail:
        """Type *text* into *rec* (``tools`` refuses an indexless call before this)."""
        return self._act(self.backend.type_text(app, rec, text, budget=budget))

    def press_key(
        self,
        app: AppRef,
        rec: "ElementRec | None",
        key: str,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> ActionDetail:
        """Send one key spec (``"cmd+shift+a"``) to *rec* in *app*.

        A Windows chord whose effect is on the user's whole desktop refuses first, with
        nothing sent (:func:`policy.check_session_chord`), on every driver.
        """
        refusal = policy.check_session_chord(key, self.backend.platform_id, app)
        if refusal:
            raise ComputerUseError(refusal)
        return self._act(self.backend.press_key(app, rec, key, budget=budget))

    def set_value(
        self,
        app: AppRef,
        rec: ElementRec,
        value: str,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> ActionDetail:
        """Set *rec*'s value directly, with no keystrokes."""
        return self._act(self.backend.set_value(app, rec, value, budget=budget))

    def scroll(
        self,
        app: AppRef,
        rec: ElementRec,
        direction: str,
        pages: float,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> ActionDetail:
        """Scroll *rec* by *pages* in *direction*."""
        return self._act(self.backend.scroll(app, rec, direction, pages, budget=budget))

    def perform_action(
        self,
        app: AppRef,
        rec: ElementRec,
        action: str,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> ActionDetail:
        """Perform a named accessibility action on *rec*."""
        return self._act(self.backend.perform_action(app, rec, action, budget=budget))

    def end_turn(self, *, session_key: str) -> None:
        """Drop THIS session's cached snapshots (the explicit early release).

        Those of the calling turn: each owner compares its number under its own lock, so a
        call that the next turn overtook takes nothing of that turn.
        """
        turn = active_turn()
        # The turn first: a walk that is still running then stores nothing after the drop.
        live_source.driving().turn_ended(session_key, turn=turn)
        self.index.end_turn(session_key=session_key, turn=turn)

    # ── the owner's live stream ──

    def live_block(self, *, session_key: str, agent: str = "", scope_app: str = "") -> str:
        """What keeps every frame of this session back, whatever window it drives, or ``""``.

        One of ``live_source.BLOCK_REASONS``: no desktop session here until the person
        acts, or a caller whose screenshots are withheld. Two reads that start and capture
        nothing, which the live source also asks with no stream.
        """
        from kiro_crew.computer_use import gate, private_desktop

        none_here = private_desktop.no_desktop_here(self.backend)
        if none_here is None:
            none_here = self.backend.session_refusal() is not None
        if none_here:
            return live_source.REASON_NO_DESKTOP_SESSION
        channels = gate.permitted_observation_channels(
            session_key=session_key, agent=agent, app=scope_app
        )
        return "" if OBS_SCREENSHOT in channels else live_source.REASON_OBSERVATION_WITHHELD

    def live_frame(
        self,
        app: AppRef,
        req: SnapshotRequest,
        *,
        session_key: str,
        agent: str = "",
        scope_app: str = "",
    ) -> live_source.LiveFrame:
        """One live-stream frame of *app*, under the model's own screenshot floors.

        The keystone is read first, on every frame: Computer Use off holds it
        ``disabled``, or ``not_allowed`` when a policy keeps it off. Then the desktop
        session and the screenshot channel are asked (:meth:`live_block`), then the
        backend walks and captures once, and the result is hardened and checked as the
        model's capture is: :func:`floors.harden_snapshot`, then
        :func:`floors.live_hold_reason`, then the target policy on the title that walk
        read. Nothing here writes the index, spools a file or relays a frame: the JPEG
        goes back to the hub in memory and nowhere else. Never raises; a failure
        holds the frame.
        """
        from kiro_crew.computer_use import enable_state, policy

        try:
            state = enable_state.load_state()
            if not enable_state.is_enabled(state):
                return live_source.held(
                    live_source.REASON_NOT_ALLOWED
                    if enable_state.locked_by_policy()
                    else live_source.REASON_DISABLED
                )
            block = self.live_block(session_key=session_key, agent=agent, scope_app=scope_app)
            if block:
                return live_source.held(block)
            cfg = enable_state.load_policy_config(state)
            verify_anchor = self.anchor_verifier()
            if policy.check_app(app, cfg, verify_anchor=verify_anchor) is not None:
                return live_source.held(live_source.REASON_DENIED_APP)
            result = self.backend.live_frame(app, req)
            if not result.ok and result.text == live_source.TICK_YIELDED:
                return live_source.LiveFrame(yielded=True)
            if not result.ok or result.snapshot is None:
                return live_source.held(result.text if not result.ok else "")
            snap = floors.harden_snapshot(result.snapshot)
            fingerprint = live_source.walk_fingerprint(snap)
            reason = floors.live_hold_reason(snap)
            if reason:
                return live_source.held(reason, fingerprint=fingerprint)
            # The title this walk read, not the one the model's walk saw: a browser tab
            # that became the dashboard since must stop the stream.
            walked = replace(snap.app, window_title=snap.window_title or snap.app.window_title)
            if policy.check_app(walked, cfg, verify_anchor=verify_anchor) is not None:
                return live_source.held(live_source.REASON_DENIED_APP, fingerprint=fingerprint)
            return live_source.LiveFrame(
                jpeg=snap.image_jpeg,
                width=snap.image_width,
                height=snap.image_height,
                fingerprint=fingerprint,
            )
        except Exception:
            logger.debug("computer-use live frame failed", exc_info=True)
            return live_source.held(live_source.REASON_WINDOW_UNAVAILABLE)

    # ── internals ──

    @contextmanager
    def _aimed(
        self,
        app: AppRef,
        req: "ClickRequest | DragRequest",
        verb: str,
        aimed_in: "tuple[float, float, float, float] | None",
    ) -> Iterator[None]:
        """Hold the pointer lane *req* needs, then check its points, then let the driver send.

        The one place a coordinate gesture is checked against the screen before the
        driver call, for every verb and route: the rect *aimed_in* it was aimed in
        (:meth:`check_point_frame`), and the window's live rect on a backend
        that does not confine points natively (:meth:`_confine`). Both run after the
        lane is acquired, so a gesture that waited for another session's is checked
        against the screen as it is when it is sent, and nothing waits between them and
        the driver call. A route that never enters the lane is checked at the same
        place. Raises :class:`ComputerUseError` with nothing sent.
        """
        with self._pointer_lane(req, verb):
            if aimed_in is not None:
                self.check_point_frame(app, req, aimed_in)
            self._confine(app, _posted_points(req))
            yield

    @contextmanager
    def _pointer_lane(self, req: "ClickRequest | DragRequest", verb: str) -> Iterator[None]:
        """Hold the process's pointer lane around one pointer-moving gesture.

        Only a request that moves the real pointer, on a driver that sets
        ``serializes_real_pointer``, enters: every other route (an element action, a
        posted ``app_post`` point, a window-addressed ``sky_click``) runs as before and
        is never delayed. A gesture that waits :data:`POINTER_LANE_WAIT_SECS` without
        the lane raises :class:`ComputerUseError` with nothing sent. The lane is
        released when the driver returns or raises.
        """
        if not (req.moves_pointer and self.backend.serializes_real_pointer):
            yield
            return
        if not _POINTER_LANE.acquire(timeout=POINTER_LANE_WAIT_SECS):
            raise ComputerUseError(
                ERR_POINTER_LANE_BUSY.format(secs=POINTER_LANE_WAIT_SECS, verb=verb)
            )
        try:
            yield
        finally:
            _POINTER_LANE.release()

    def _confine(self, app: AppRef, points: "tuple[tuple[float, float], ...]") -> None:
        """Pointer confinement for a backend without a native hit test (fail closed).

        A request with no screen point (an element click) has nothing to confine.
        """
        backend = self.backend
        if backend.confines_points_natively or not points:
            return
        refusal = floors.check_point_in_window(app, backend.window_bounds(app), points)
        if refusal:
            raise ComputerUseError(refusal)

    @staticmethod
    def _require_ok(result: DriverResult) -> None:
        """Convert a driver refusal into :class:`ComputerUseError`.

        Drivers never raise (the seam contract), so failures arrive as
        ``ok=False``. Raising here gives the dispatcher one ``except`` to write
        instead of a success check after every call — a check that is easy to
        forget and whose omission would silently act on an empty result.
        """
        if not result.ok:
            raise ComputerUseError(result.text or _DRIVER_REFUSED)

    @staticmethod
    def _act(result: DriverResult, *, moves_pointer: bool = False) -> ActionDetail:
        """Return a mutating call's confirmation text, or raise its refusal.

        The one place, for every driver, that says the real pointer moved or keyboard
        focus was taken. Neither is given back, so the model must pass it on. It is
        also the one place that adds the Effect line: an ok result gets exactly one,
        on its own line after the detail and the notes, worded by :mod:`effect` from
        ``DriverResult.effect``; a refusal gets none.

        The pointer half follows the REQUEST on an ok result: a driver serves a
        pointer-moving method only by moving the pointer. On a refusal it follows
        ``moved_pointer``, which a driver sets only when it can count that the part of
        the gesture the system accepted moved the pointer (a ``SendInput`` batch cut
        after its aiming move); a gesture refused before it was sent moved nothing.

        The focus half follows ``took_focus`` on a refusal too, because a keyboard verb
        can refuse after its focus write already moved the operator's focus (Windows
        typing whose input queue took only part of the text), and only the driver
        knows whether it did. ``None`` there is a focus write the driver could not
        attribute, said as a possible take.

        Both carry ``took_focus`` (:class:`ActionDetail`, :class:`ActionRefused`), so
        the dispatcher can record the take in the audit trail from the same flag.
        """
        drift = lookup_drift.fact_of(result)
        if drift is not None:
            raise lookup_drift.Drifted(drift)
        moved = result.moved_pointer or (result.ok and moves_pointer)
        pointer = NOTE_POINTER_MOVED if moved else ""
        focus = ""
        if result.took_focus is None:
            focus = NOTE_FOCUS_MAY_HAVE_MOVED
        elif result.took_focus:
            focus = NOTE_FOCUS_TAKEN
        if not result.ok:
            reason = result.text or _DRIVER_REFUSED
            raise ActionRefused(
                "; ".join(part for part in (reason, pointer, focus) if part),
                focus_take=result.took_focus,
            )
        return ActionDetail(
            "; ".join(part for part in (result.text, pointer, focus) if part),
            effect_line=effect.line(result.effect),
            focus_take=result.took_focus,
        )

    def _persist_image(self, snap: Snapshot) -> Snapshot:
        """Spool *snap*'s JPEG bytes to an owner-only file and record the path.

        Only the PATH is ever relayed to the model; the bytes never enter a tool
        result (the MCP transport cannot express an image block, so this is a
        property of the transport rather than a policy that can regress).

        Fail-soft: a spool failure degrades to a tree-only result. Refusing the
        whole call because a temp write failed would turn a cosmetic problem into
        an outage, and the accessibility tree is the primary channel anyway.
        """
        if not snap.image_jpeg or snap.image_path:
            return snap
        try:
            with self._shot_lock:
                shot_dir = _shot_dir()
                # ATOMIC unique allocation, not a millisecond timestamp.
                # ``self._shot_lock`` serializes writers within ONE service
                # instance, but it cannot serialize a second process — the gateway,
                # the CLI and the permission-probe child all spool into the same
                # ``tempfile.gettempdir()`` directory — so two captures inside the
                # same millisecond resolved to one path and the second truncated the
                # first. The caller of the first is then handed a path holding a
                # screenshot of an application it never asked about, which is a
                # cross-capture pixel leak rather than merely a lost file.
                #
                # ``mkstemp`` also creates the file 0o600 from the outset, so there is
                # no window in which it exists world-readable before
                # ``restrict_to_owner`` runs. The timestamp stays in the PREFIX
                # because the ring trim orders by name and a human reading the spool
                # wants it. Mirrors ``capture_macos.persist_jpeg``.
                prefix = f"{SCREENSHOT_FILE_PREFIX}{int(time.time() * _TIMESTAMP_SCALE)}-"
                handle_fd, path = tempfile.mkstemp(
                    prefix=prefix, suffix=SCREENSHOT_FILE_SUFFIX, dir=shot_dir
                )
                try:
                    with os.fdopen(handle_fd, "wb") as handle:
                        handle.write(snap.image_jpeg)
                    # Owner-only, fail-loud on POSIX and a real DACL on Windows. The
                    # frame can contain anything that was on screen, so a
                    # world-readable temp file would be a disclosure even though the
                    # directory is 0o700.
                    platform_compat.restrict_to_owner(path)
                    _trim_ring(shot_dir)
                except Exception:
                    # ``mkstemp`` already created the file, so a failure ANYWHERE
                    # after it — the write, the permission tighten, the ring trim —
                    # would orphan a frame in the spool with no reference and no
                    # owner. Unlink it before degrading; best-effort only, because
                    # this method is fail-soft by design and a cleanup error must
                    # not turn a cosmetic spool failure into a call failure.
                    try:
                        os.unlink(path)
                    except Exception:
                        pass
                    raise
            return replace(snap, image_path=path)
        except Exception:
            logger.debug("computer-use screenshot spool failed", exc_info=True)
            # Drop the bytes as well as the path: keeping them would make
            # ``render`` report a size for an image that exists nowhere. Stamp the
            # reason, so the result says the capture failed instead of showing the
            # tree with no image and no explanation.
            return replace(
                snap,
                image_jpeg=b"",
                image_width=0,
                image_height=0,
                image_omitted=OMITTED_CAPTURE_FAILED,
            )


def _require_read(app: AppRef, now: Snapshot) -> None:
    """Refuse what was not found in *now* as an app that did not answer, when its time limit
    ended that walk: it says nothing about the part it did not reach."""
    if now.walk_stop == walk_stop.TIME:
        raise stuck_windows.not_responding(app.bundle_id or app.name)


def _aim_point(req: "ClickRequest | DragRequest") -> "tuple[float, float] | None":
    """The screen point *req* was aimed at from a snapshot, or ``None`` for an element click.

    A drag's start, a click's x/y, or the point ``point_click`` resolved to a control.
    """
    if isinstance(req, DragRequest):
        return req.start
    return req.point if req.point is not None else req.resolved_from


def _posted_points(req: "ClickRequest | DragRequest") -> "tuple[tuple[float, float], ...]":
    """The screen points *req* posts input at: a drag's two ends, a click's x/y, or none."""
    if isinstance(req, DragRequest):
        return (req.start, req.end)
    return () if req.point is None else (req.point,)


def _shot_dir() -> str:
    """The screenshot spool directory: a folder this user owns, created ``0o700``.

    The name is fixed and the temp folder is shared on Linux, so another account
    can hold it first. A folder this account does not own is never used, since its
    owner controls the entries: the spool moves to the session's own runtime folder
    when there is one, and otherwise the raise degrades the capture to a tree-only
    result.
    """
    shot_dir = os.path.join(tempfile.gettempdir(), SCREENSHOT_DIR_NAME)
    if _own_spool(shot_dir):
        return shot_dir
    logger.warning(
        "computer-use screenshot folder %s is not a folder this account owns; not using it",
        shot_dir,
    )
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    if runtime and _private_dir(runtime):
        fallback = os.path.join(runtime, SCREENSHOT_DIR_NAME)
        if _own_spool(fallback):
            return fallback
    raise OSError(f"computer-use screenshot folder {shot_dir} is not a folder this account owns")


def _own_spool(shot_dir: str) -> bool:
    """Create *shot_dir* ``0o700`` and say whether it is a real folder this user owns."""
    try:
        os.makedirs(shot_dir, mode=_SHOT_DIR_MODE, exist_ok=True)
    except FileExistsError:
        # A file or a dangling link holds the name.
        return False
    st = os.lstat(shot_dir)
    if not stat.S_ISDIR(st.st_mode) or not platform_compat.stat_owned_by_current_user(st):
        return False
    # ``makedirs`` honors the umask, and ``exist_ok=True`` skips the mode
    # entirely for a directory that already exists (including one a previous
    # laxer build created), so re-assert the mode every time.
    platform_compat.chmod_safe(shot_dir, _SHOT_DIR_MODE)
    return True


def _private_dir(path: str) -> bool:
    """Whether *path* is a directory this user owns that no other account can write into."""
    try:
        st = os.stat(path)
    except OSError:
        return False
    return (
        stat.S_ISDIR(st.st_mode)
        and platform_compat.stat_owned_by_current_user(st)
        and not st.st_mode & 0o022
    )


def _trim_ring(shot_dir: str) -> None:
    """Keep at most :data:`SCREENSHOT_KEEP` spooled frames, oldest first.

    The spool is a cache, not an archive: a long session must not be able to
    fill the temp volume. Best-effort — a file another process removed under us
    is not an error worth failing a snapshot over.
    """
    try:
        names = [
            name
            for name in os.listdir(shot_dir)
            if name.startswith(SCREENSHOT_FILE_PREFIX) and name.endswith(SCREENSHOT_FILE_SUFFIX)
        ]
    except OSError:
        return
    if len(names) <= SCREENSHOT_KEEP:
        return
    # Filename-sorted rather than mtime-sorted: the name carries a millisecond
    # timestamp, so lexical order IS chronological order and no stat() per file
    # is needed (the mtime of a file being written is also racier than its name).
    for name in sorted(names)[: len(names) - SCREENSHOT_KEEP]:
        try:
            os.unlink(os.path.join(shot_dir, name))
        except OSError:
            logger.debug("computer-use screenshot trim skipped %s", name, exc_info=True)


def snapshot_request(
    *,
    max_nodes: "int | None" = None,
    max_depth: "int | None" = None,
    text_limit: "int | None" = None,
    want_image: "bool | None" = None,
) -> SnapshotRequest:
    """Build a :class:`SnapshotRequest` from config, overridden per call.

    Precedence is caller argument, then the operator's ``config.json``
    ``computer_use`` section, then the shipped defaults in ``types``. Every value
    is clamped to the hard ceiling in ``types`` so a hand-edited config cannot
    ask for an unbounded walk or a 40-megapixel capture; the MCP schemas clamp
    the agent-supplied side independently.
    """
    cfg = _config_section()
    return SnapshotRequest(
        max_nodes=_clamped(
            max_nodes,
            getattr(cfg, "max_tree_nodes", None),
            DEFAULT_MAX_TREE_NODES,
            1,
            MAX_TREE_NODES_LIMIT,
        ),
        max_depth=_clamped(
            max_depth,
            getattr(cfg, "max_tree_depth", None),
            DEFAULT_MAX_TREE_DEPTH,
            1,
            MAX_TREE_DEPTH_LIMIT,
        ),
        text_limit=_clamped(
            text_limit,
            getattr(cfg, "text_limit", None),
            DEFAULT_TEXT_LIMIT,
            1,
            MAX_TEXT_LIMIT,
        ),
        want_image=_first_bool(
            want_image,
            getattr(cfg, "attach_screenshot", None),
            DEFAULT_ATTACH_SCREENSHOT,
        ),
        image_max_px=_clamped(
            None,
            getattr(cfg, "screenshot_max_px", None),
            DEFAULT_SCREENSHOT_MAX_PX,
            MIN_SCREENSHOT_MAX_PX,
            MAX_SCREENSHOT_MAX_PX,
        ),
        image_quality=_clamped(
            None,
            getattr(cfg, "screenshot_jpeg_quality", None),
            DEFAULT_SCREENSHOT_JPEG_QUALITY,
            1,
            100,
        ),
    )


def _config_section() -> object:
    """The ``computer_use`` config section, or a stand-in with no attributes.

    Resolved defensively through ``getattr`` rather than imported as a type: the
    display/limit section is optional-by-construction (the primary enable lives on
    the keystone, not in ``config.json``), so a config build without the section
    must fall back to the shipped defaults instead of raising inside a tool call.
    """
    try:
        from kiro_crew.config.loader import KiroCrewConfig

        return getattr(KiroCrewConfig.load(), "computer_use", object())
    except Exception:
        logger.debug("computer-use config section unavailable; using defaults", exc_info=True)
        return object()


def _clamped(override: "int | None", configured: object, default: int, low: int, high: int) -> int:
    """First usable int of (*override*, *configured*, *default*), clamped to range."""
    for candidate in (override, configured):
        # ``bool`` is an ``int`` subclass; a stray ``true`` in a hand-edited
        # config must not become the number 1.
        if isinstance(candidate, int) and not isinstance(candidate, bool):
            return max(low, min(high, candidate))
    return max(low, min(high, default))


def _first_bool(override: "bool | None", configured: object, default: bool) -> bool:
    """First real bool of (*override*, *configured*, *default*)."""
    for candidate in (override, configured):
        if isinstance(candidate, bool):
            return candidate
    return default


# ── Process-wide shared service ──
# One per process, matching the single shared backend and the single shared
# snapshot cache it composes. Threading a service through every call site would
# be state for no benefit, and a second instance would give a second screenshot
# ring racing the first one's trim.

_shared_service: "ComputerUseService | None" = None
_shared_service_lock = threading.Lock()


def get_shared_service() -> ComputerUseService:
    """Process-wide :class:`ComputerUseService` singleton."""
    global _shared_service
    with _shared_service_lock:
        if _shared_service is None:
            _shared_service = ComputerUseService()
        return _shared_service


def reset_shared_service() -> None:
    """Drop the shared service (tests, backend swap, data-home change).

    Does NOT close the backend — that is ``reset_shared_backend``'s job, and
    doing it here too would close a driver another holder is still using.
    """
    global _shared_service
    with _shared_service_lock:
        _shared_service = None


__all__ = [
    "ERR_POINTER_LANE_BUSY",
    "POINTER_LANE_WAIT_SECS",
    "ActionDetail",
    "ActionRefused",
    "ComputerUseService",
    "get_shared_service",
    "reported_focus_cause",
    "reported_focus_take",
    "reset_shared_service",
    "snapshot_request",
]
