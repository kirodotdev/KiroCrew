"""The computer-use backend seam: one ABC, one registry, one platform branch.

``ComputerUseBackend`` is what varies by OS; everything above it (policy,
rendering, the index lifecycle, the MCP dispatch) is platform-free. The seam is a
plain ``abc.ABC`` with a runtime-swappable factory — the shape
``embeddings.register_embedding_backend`` already uses — rather than a
``PlatformContext`` extension point, because CPP is the *edition* seam
(standalone vs companion) while computer use varies by *platform*, and because a
registry stays swappable inside a single pytest process.

Two structural guarantees:

* **One platform branch.** :func:`select_default_backend` is the only place in
  the whole package that asks which OS this is, and it asks
  ``platform_compat.IS_MACOS`` / ``IS_WINDOWS`` / ``IS_LINUX`` rather than
  reading ``sys.platform`` itself.
* **No exception crosses the seam.** Every method returns a
  :class:`DriverResult`. The native drivers wrap each verb in
  :func:`run_guarded`, the one place a failure becomes ``ok=False``. A
  ``ComputerUseError`` escaping into the MCP stdio loop's worker thread would take
  the tool call down, and an unhandled ctypes fault would take the sidecar with it.

Nothing in this module imports ctypes, and the native drivers are imported
lazily inside :func:`select_default_backend` — so importing this package on a
Linux CI runner loads no native library at all.
"""

from __future__ import annotations

import abc
import logging
import sys
import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable

from kiro_crew import platform_compat
from kiro_crew.computer_use import index
from kiro_crew.computer_use.types import (
    ANCHOR_LAUNCH_TARGET,
    ANCHOR_UNSET,
    DRIVER_AUTO,
    DRIVER_NATIVE,
    DRIVER_UPSTREAM,
    ERR_LAUNCH_ALREADY_RUNNING,
    ERR_LAUNCH_AMBIGUOUS,
    ERR_LAUNCH_FAILED,
    ERR_LAUNCH_NOT_INSTALLED,
    ERR_LAUNCH_NOT_INSTALLED_NEAR,
    LAUNCH_POLL_INTERVAL_SECS,
    LAUNCH_RESULT,
    LAUNCH_RESULT_NO_WINDOW,
    LAUNCH_WINDOW_TIMEOUT_SECS,
    PERMISSION_UNSUPPORTED,
    PLATFORM_LINUX,
    PLATFORM_MACOS,
    PLATFORM_UNSUPPORTED,
    PLATFORM_WINDOWS,
    REFUSAL_UNSUPPORTED,
    TOOL_GET_STATE,
    TOOL_LIST_APPS,
    AmbiguousLaunchTarget,
    AppRef,
    BackendStatus,
    ClickRequest,
    ComputerUseError,
    DragRequest,
    DriverResult,
    ElementRec,
    LaunchIdentity,
    NoSuchLaunchTarget,
    PartialPointerGesture,
    PermissionProbe,
    Snapshot,
    SnapshotRequest,
)

if TYPE_CHECKING:
    from kiro_crew.computer_use.point_click import PointHit

logger = logging.getLogger(__name__)

# Reasons the non-macOS backends report. Concrete rather than "not supported":
# a user on Windows should learn what is missing, and a maintainer should find
# the next implementation step named here.
#: Kept for the case where a Windows host cannot reach UI Automation at all. The
#: driver reports its OWN reason (``windows_driver.UNAVAILABLE_REASON``) when the
#: client will not build, so this is the fallback for a failed driver IMPORT —
#: a partial install, not a missing implementation.
WINDOWS_REASON = "the Windows UI Automation driver could not be loaded on this host"
MACOS_UPSTREAM_REASON = (
    "the open-source driver is not offered on macOS and will be removed in a coming "
    "release; set the computer-use driver to auto or native to use the built-in macOS "
    "driver"
)
UNKNOWN_PLATFORM_REASON = "this operating system has no computer-use driver"
DRIVER_IMPORT_REASON = "the native computer-use driver could not be loaded ({detail})"
#: The refusal of a driver that does not enumerate an app's windows yet. Named
#: after the tool, unlike ``REFUSAL_UNSUPPORTED``: computer use itself works there.
LIST_WINDOWS_UNSUPPORTED = (
    "computer_list_windows is not supported on this platform ({platform}) yet; "
    "computer_get_state still reads the app's window"
)


class ComputerUseBackend(abc.ABC):
    """Abstract desktop-automation driver for one platform.

    Contract every implementation must honor:

    * **Never raise.** Convert every failure — a missing app, an accessibility
      error, a permission denial — into ``DriverResult(ok=False, text=<reason>)``
      with the reason WITHOUT an ``Error: `` prefix (the dispatch layer adds it
      exactly once).
    * **Never move the pointer unless the request says to.** Every method is
      app-scoped by default: an element click is an accessibility action and a
      coordinate click/drag posts to the target process, so the operator's cursor
      does not move. The ONE exception is a :class:`ClickRequest` /
      :class:`DragRequest` whose ``moves_pointer`` is True (the ``global``
      method), which the model must have NAMED explicitly — ``auto`` never resolves
      to it. A driver MUST NOT warp the cursor for any other method, and MUST NOT
      silently upgrade a refused app-scoped click into a pointer-moving one.
    * **Report a focus take or a pointer move, never phrase it.** Set
      ``DriverResult.took_focus`` when a keyboard verb moved the operator's own
      keyboard focus, on a refusal that came after the focus write too (``None``
      when the focus write landed but whether it moved the operator's focus cannot
      be read, a refusal that follows it included). Set
      ``DriverResult.moved_pointer`` on a refused pointer gesture whose delivered
      part still moved the real pointer. The service adds the one sentence for each,
      and for a pointer-moving request that succeeded, so a driver's ``text`` says
      neither.
    * **Set ``ElementRec.secure`` from BOTH ``AXRole`` and ``AXSubrole``** (or
      the platform equivalent). A password box reports an innocuous role with a
      secure *subrole* and a readable value; a role-only check misses every one.
      Every downstream protection — value redaction, input refusal, screenshot
      suppression — keys off this flag, so a driver that gets it wrong defeats
      all three at once.
    * **Set ``Snapshot.captured_at`` from ``time.monotonic()``**, never wall
      clock, so the TTL cannot be defeated by a clock adjustment.
    * **Be thread-safe.** The MCP loop dispatches on a worker thread while the
      main thread reads stdin.
    * **Look an index up at the budget it was numbered at.** Every verb that takes
      an :class:`ElementRec` also takes ``budget``, the :class:`SnapshotRequest` the
      cached snapshot was walked at. A driver whose numbering depends on the budget
      must re-walk at it, or index N can name a node the model was never shown.
      ``None`` means the caller has no cached budget and the driver picks its own.
    """

    #: True on a platform where a capture can be the first one that raises the
    #: system's screen-capture question. The live stream then waits until a model
    #: capture in this gateway run returned an image (``consent_pending``), so the
    #: stream is never the first capture that asks it.
    live_capture_needs_consent: bool = False

    @property
    @abc.abstractmethod
    def platform_id(self) -> str:
        """Stable platform identifier (``macos``/``windows``/``linux``/``fake``)."""

    @abc.abstractmethod
    def status(self) -> BackendStatus:
        """Whether this backend can drive computer use here, and why not if it can't."""

    @abc.abstractmethod
    def probe_permissions(self) -> PermissionProbe:
        """ADVISORY permission hints for the Settings UI — never a gate.

        macOS attributes a TCC grant to the responsible parent of the process
        tree, so a probe can report ``missing`` while a full-fidelity capture
        succeeds. Callers must not refuse an action based on this.
        """

    @abc.abstractmethod
    def list_apps(self) -> DriverResult:
        """Applications with an on-screen window, resolved from the window list."""

    @abc.abstractmethod
    def resolve_app(self, query: str) -> DriverResult:
        """Resolve *query* (name or bundle id) to one :class:`AppRef`.

        MUST resolve from the on-screen window list, never from a process-name
        search: a ``pgrep``-style match returns short-lived helper processes
        whose accessibility trees are empty.
        """

    def list_windows(self, app: AppRef) -> DriverResult:
        """The on-screen windows of *app*, in ``DriverResult.windows``.

        Front to back where the driver reads the stacking order. ``DriverResult.text``
        is empty, or the note that the driver could not read them all.

        The default refuses with :data:`LIST_WINDOWS_UNSUPPORTED`, so a driver that
        does not enumerate windows yet refuses by inheritance, as :meth:`live_frame`
        does for a driver that does not stream.
        """
        return DriverResult(
            ok=False, text=LIST_WINDOWS_UNSUPPORTED.format(platform=self.platform_id)
        )

    @abc.abstractmethod
    def launch_app(
        self,
        query: str,
        *,
        permit: "Callable[[LaunchIdentity], str | None] | None" = None,
        refuse_launched: "Callable[[AppRef], str | None] | None" = None,
    ) -> DriverResult:
        """Start the installed application *query* names, so it HAS a window.

        *permit* is the caller's policy predicate, and an implementation MUST apply it
        to the RESOLVED :class:`LaunchIdentity` before spawning — with every identifier
        the resolution produced, not only the display name. The caller cannot do this
        itself: it has only the raw query, which a prefix resolves away from, and which
        carries none of the spellings (executable key, bundle id) an operator's deny
        rule is written against.

        The one method here that creates a process rather than observing or driving
        one, which puts three requirements on every implementation:

        * **Resolve through an OS-owned catalog, and refuse a path.** *query* is a
          NAME, never a filesystem path, argument vector or URL. Accepting any of
          those would make this "run an arbitrary program with attacker-chosen
          input" rather than "open an application" — and because computer use is
          deliberately not governance-gated, that program would also bypass the
          denied-command rules every ``bash`` call passes. The service
          refuses a path, a flag or a URL (:func:`floors.check_launch_query`) before
          calling this, so an implementation never sees one. Any other text still
          resolves only through its catalog and is never run as a command line: an
          installed app's name may hold shell syntax such as ``&``.
        * **Verify what the catalog returned.** A catalog can be agent-writable (on
          Windows, ``HKCU``'s ``App Paths`` and the per-user Start Menu both are), so
          the implementation must bound the RESOLVED executable rather than trusting
          the lookup. See :mod:`launch_windows` for the measurements and the
          protected-root check they produced.
        * **Confirm by finding the WINDOW, not by the launcher's exit status.** A
          packaged-app launcher exits immediately and hands off; a launch that
          reported the launcher's own result would call a successful start a failure.

        Returns ``ok=True`` with the resolved :class:`AppRef` once a window exists,
        and ``ok=True`` WITHOUT one when the process started but showed nothing
        within the timeout — the process really did start, so reporting failure would
        invite the model to launch a second copy. An app that already has a window is
        not launched: the result is :func:`running_refusal`'s, carrying that window.
        """

    @abc.abstractmethod
    def snapshot(self, app: AppRef, req: SnapshotRequest) -> DriverResult:
        """Walk *app*'s focused window into a :class:`Snapshot`.

        Honors every budget in *req*. When ``req.want_image`` is set the
        snapshot MAY carry encoded JPEG bytes; a driver that cannot capture
        returns the tree alone rather than failing the call.
        """

    @abc.abstractmethod
    def click(
        self,
        app: AppRef,
        rec: "ElementRec | None",
        req: ClickRequest,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> DriverResult:
        """Click *rec* (accessibility press) or *req*'s point (mouse event).

        *req* arrives with a CONCRETE method — ``auto`` is resolved at the dispatch
        chokepoint, so a driver never re-decides it and cannot accidentally pick the
        pointer-warping path. ``rec`` is ``None`` for a coordinate click, and
        ``req.point`` is ``None`` for the element form; exactly one is set (validated
        upstream by ``policy.check_click_target``).

        Honour ``req.button`` and ``req.count`` for a mouse-event click, and warp the
        pointer ONLY when ``req.moves_pointer`` is True.
        """

    @abc.abstractmethod
    def drag(self, app: AppRef, req: DragRequest) -> DriverResult:
        """Drag from *req*'s start point to its end point inside *app*.

        Coordinate-only by construction: a drag's meaning IS the path between two
        points, and no accessibility action expresses it. App-scoped unless
        ``req.moves_pointer`` is True, in which case the two upstream permits have
        already been checked.
        """

    @abc.abstractmethod
    def type_text(
        self,
        app: AppRef,
        rec: "ElementRec | None",
        text: str,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> DriverResult:
        """Type *text* into *rec*, or into the focused element when *rec* is None."""

    @abc.abstractmethod
    def press_key(
        self,
        app: AppRef,
        rec: "ElementRec | None",
        key: str,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> DriverResult:
        """Send one key spec (``"cmd+shift+a"``) to *app*."""

    @abc.abstractmethod
    def set_value(
        self,
        app: AppRef,
        rec: ElementRec,
        value: str,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> DriverResult:
        """Set *rec*'s value directly (no keystrokes)."""

    @abc.abstractmethod
    def scroll(
        self,
        app: AppRef,
        rec: ElementRec,
        direction: str,
        pages: float,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> DriverResult:
        """Scroll *rec* by *pages* in *direction*."""

    @abc.abstractmethod
    def perform_action(
        self,
        app: AppRef,
        rec: ElementRec,
        action: str,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> DriverResult:
        """Perform a named accessibility action on *rec*."""

    @abc.abstractmethod
    def close(self) -> None:
        """Release resources. Safe to call repeatedly."""

    def live_frame(self, app: AppRef, req: SnapshotRequest) -> DriverResult:
        """One frame of the owner's live stream: a fresh walk of *app*'s window, then a capture.

        The walk comes first, at *req*'s budget, and the backend refuses before it
        encodes when the walk holds a secure element, was truncated or depth-truncated,
        or names an unknown window: the same check as the model's capture. A success
        carries that walk's :class:`Snapshot` with the JPEG in ``image_jpeg``, encoded
        at ``req.image_max_px`` and ``req.image_quality`` and never spooled. A refusal's
        ``text`` is one of ``live_source``'s reason codes, never prose: the result never
        reaches the model, and the service reads any other text as
        ``window_unavailable``. Called by the live hub's own thread only. It must never
        raise and never move the pointer.

        The default refuses with ``unsupported``, so a backend that does not stream
        (the upstream driver, a remote executor) refuses by inheritance and the stream
        ends for it.
        """
        # Imported here: the MCP servers load this module before their tool list, under a
        # fixed module budget (test_mcp_listing_import_budget), and only the stream asks.
        from kiro_crew.computer_use.live_source import REASON_UNSUPPORTED

        return DriverResult(ok=False, text=REASON_UNSUPPORTED)

    def live_thread_done(self) -> None:
        """The live hub's thread is ending: free what :meth:`live_frame` built on it.

        Called once, on that thread, as it ends. It must never raise. The default holds
        nothing; the Windows driver frees the thread's UI Automation client.
        """
        return None

    def live_streams_here(self) -> bool:
        """Whether :meth:`live_frame` can return a frame in this session.

        Read with the live view's start facts, before any stream opens: it opens and
        sends nothing, and it must never raise. ``False`` means no stream opens and each
        watching panel is told ``unsupported`` once, where every tick would only refuse.
        The default is True; a backend that keeps the inherited :meth:`live_frame` is
        found by that instead. The native Linux driver answers False on routes other
        than ``x``.
        """
        return True

    def session_refusal(self) -> "str | None":
        """Why no call can run in this process's desktop session, or ``None``.

        A read: it never starts or changes anything, so a caller that only observes,
        such as the live view, may ask it. It must never raise. A non-``None`` answer
        is the whole refusal, returned to the model as final prose, so it names no
        desktop content. The default is no refusal. The native Windows and macOS
        drivers answer it, and so does the native Linux driver while the keystone asks
        for the private desktop. The upstream driver answers it for the live view only.
        Otherwise the native Linux driver and the upstream driver refuse a session they
        cannot drive inside each of their own calls, before they list a window; ``service.session_refusal`` adds the private desktop's offer
        before either.
        """
        return None

    def session_refusal_for_call(self) -> "str | None":
        """:meth:`session_refusal` for the tool call about to run; it may start a desktop.

        Only the dispatch chokepoint asks it, of every backend, for every tool but
        ``computer_end_turn``, right after the keystone enable and before the app is
        resolved, so a refusal here comes before any window list, tree walk, capture
        or input. It must never raise. The default is :meth:`session_refusal`; the
        native Linux driver starts the private desktop here while the keystone asks for
        it, and tells the first call after a stop that it stopped.
        """
        return self.session_refusal()

    def frontmost(self, app: AppRef) -> "bool | None":
        """Whether *app* is the app the user's keystrokes go to, or ``None`` when unknown.

        The probe ``focus_guard`` reads before and after a mutating call, and through a
        launch's settle, to see the target come to the front by itself. Must never
        raise. The default is unknown, which turns that guard off: the result then
        claims nothing.
        """
        return None

    #: True when the driver itself refuses a point another window owns, with an
    #: occlusion-aware OS hit test (the native macOS and Windows drivers), or by
    #: refusing every point (the native Linux driver on a Wayland session with no
    #: X server). Every other backend is held by the service to
    #: :meth:`window_bounds`, and refused when it reports none: the default is the
    #: fail-closed one.
    confines_points_natively: bool = False

    #: True when a coordinate gesture must be aimed from this session's unexpired
    #: snapshot of the window: it is refused with no snapshot, and once
    #: :meth:`window_bounds` differs from the rect the snapshot recorded
    #: (``service.check_point_frame``, run again inside the pointer lane right before
    #: the driver call). Set by the native macOS and Windows drivers.
    binds_points_to_snapshot: bool = False

    #: True when a gesture that moves the real pointer must hold the process's one
    #: pointer lane while this driver checks and posts it, so two sessions never
    #: interleave events on the same cursor (``service._pointer_lane``). Set by the
    #: native macOS and Windows drivers.
    serializes_real_pointer: bool = False

    #: True when every element verb's own lookup compares ``render.fingerprint`` of the
    #: record it finds at the index with the addressed one before it acts, and on a
    #: mismatch or a missing index performs nothing and returns
    #: ``lookup_drift.refused`` (the native macOS and Windows drivers). The service
    #: then skips its drift walk. The default keeps that walk, so a backend that makes no such check
    #: is still checked.
    lookup_checks_drift: bool = False

    #: True when two walks of a window that did not change give each row the same
    #: index, role, subrole and depth: the walk reads the window the snapshot names and
    #: numbers rows in containment order (the native macOS and Windows drivers). With
    #: ``computer_use.refresh_diff`` on, an action's refresh may then list only the rows
    #: that changed (``refresh_diff``). The default always sends the whole tree.
    diffs_refresh: bool = False

    #: The roles a coordinate ``auto`` click may press BY ELEMENT: the dispatcher
    #: resolves a left single or double click at a point to the indexed control of one
    #: of these roles that :meth:`point_target` finds under it (``point_click``), and
    #: the call then runs as an ``accessibility`` click with
    #: ``ClickRequest.resolved_from`` set. Empty keeps the backend's own ``auto``
    #: handling, and :meth:`point_target` is never asked. A backend that sets it must
    #: check in ``click`` that its window still owns ``resolved_from``, and that the
    #: control there is still the one resolved, before it acts: another window or
    #: control may have come on top since.
    point_click_roles: frozenset[str] = frozenset()

    def point_target(
        self,
        app: AppRef,
        point: "tuple[float, float]",
        *,
        origin: "tuple[float, float, float, float]",
        text_limit: int,
    ) -> "PointHit | str":
        """The control a click at the screen *point* reaches in *app*, read LIVE, or a refusal.

        Asked by ``point_click`` for a backend with :attr:`point_click_roles`, so it
        answers in the snapshot's terms: the control of one of those roles the OS's own
        hit test finds on top at the point, its title clipped at *text_limit* and its
        frame window-local against *origin*. A string is the whole refusal, as final
        model prose. Must never raise. The default refuses every point as having no
        control under it, so a backend that names roles without answering this fails
        closed.
        """
        # Imported here: the MCP servers load this module before their tool list, under a
        # fixed module budget (test_mcp_listing_import_budget), and only a point click
        # needs this.
        from kiro_crew.computer_use.point_click import ERR_NO_CONTROL_AT_POINT

        x, y = point
        return ERR_NO_CONTROL_AT_POINT.format(app=app.bundle_id or app.name, x=int(x), y=int(y))

    def window_bounds(self, app: AppRef) -> "tuple[float, float, float, float] | None":
        """*app*'s window rect ``(x, y, w, h)`` in top-left screen coordinates, or ``None``.

        Read by ``floors.check_point_in_window`` for a backend that does not confine
        points natively, and by ``point_click`` and ``service.check_point_frame`` to
        refuse a point on a window that moved since its snapshot. ``None`` means
        "unknown", which refuses the gesture.
        """
        return None

    def window_bounds_refusal(self, app: AppRef) -> "str | None":
        """Why a point on *app*'s window is refused once :meth:`window_bounds` reports no rect.

        Asked by ``service.check_point_frame`` only after that ``None``, for a backend
        that knows a window which never reports a rect and the route that reaches it (the
        macOS driver: an app-modal dialog, reached by ``element_index``). A string is the
        whole refusal, as final model prose. ``None``, the default, keeps the generic
        ``floors.ERR_WINDOW_FRAME_UNKNOWN``. Must never raise.
        """
        return None

    def app_windows(self, app: AppRef) -> DriverResult:
        """*app*'s top-level windows on screen, front to back, as ``apps``.

        Read before and after every mutating action by ``window_change``, which says
        when the action closed the window it acted on or opened another one. Whose
        windows they are is the platform's answer: on Windows the same program's, never
        the same pid's, and on macOS the pid's. Each entry carries its ``window_id`` and
        title, and the window acted on is listed while it is on screen. ``ok=False`` is
        "unknown" and reports nothing. Must never raise. The default answers unknown, so
        a backend that does not list its windows keeps its replies as they are.
        """
        return DriverResult(ok=False)

    def blocking_window(self, app: AppRef) -> DriverResult:
        """The dialog holding *app*'s input while *app*'s own window is disabled, as ``app``.

        A modal dialog of the app (Save As, a message box) disables the window it belongs
        to until it closes, so a click on that window is refused.
        ``window_change.blocker`` names it on ``computer_get_state`` and after an action;
        it is never read or acted on through *app*. ``ok=True`` with no ``app`` is "nothing
        holds it"; ``ok=False`` is unknown. Must never raise. The default answers unknown,
        so a backend that cannot tell keeps its replies as they are.
        """
        return DriverResult(ok=False)

    def verify_anchor(self, app: AppRef) -> "str | None":
        """Whether *app* may satisfy a non-empty ``allowed_apps`` it matched by name.

        ``None`` allows; any string is the refusal's reason. Asked only after an entry
        matched, through ``service.anchor_verifier``, which turns an exception here into
        a refusal.

        The default names the platforms that keep the plain name match, rather than
        letting every platform it does not recognise keep it. A ref the driver did not
        anchor, or a launch target, keeps the name match on macOS and Linux until their
        drivers read a program's identity. On Windows the same ref comes from a driver
        that reports names only, which cannot tell two programs of one file name apart,
        so it is refused with the built-in driver named as the remedy. Any other
        platform, and any anchor kind this default does not know, is refused: a driver
        that anchors a ref says how by overriding this method.
        """
        # Imported here: the MCP servers load this module before their tool list, under a
        # fixed module budget (test_mcp_listing_import_budget), and only a check needs these.
        from kiro_crew.computer_use.app_identity import (
            REASON_DOWNLOADED_DRIVER,
            REASON_DRIVER_CANNOT_CHECK,
        )

        if app.anchor in (ANCHOR_UNSET, ANCHOR_LAUNCH_TARGET):
            platform = self.platform_id
            if platform in (PLATFORM_MACOS, PLATFORM_LINUX):
                return None
            if platform == PLATFORM_WINDOWS:
                return REASON_DOWNLOADED_DRIVER
        return REASON_DRIVER_CANNOT_CHECK


class UnsupportedBackend(ComputerUseBackend):
    """Shared base for platforms with no driver: every method refuses identically.

    Concrete on purpose — a subclass supplies only ``platform_id`` and a reason,
    so a new unsupported platform is ~10 lines and CANNOT accidentally implement
    half a driver. Nothing here raises: the model gets a coherent refusal naming
    the platform instead of a broken capability, which is the same posture
    ``dashboard/handlers/terminal.py`` takes for the Windows PTY.
    """

    def __init__(self, platform_id: str, reason: str) -> None:
        self._platform_id = platform_id
        self._reason = reason

    @property
    def platform_id(self) -> str:
        return self._platform_id

    @property
    def reason(self) -> str:
        return self._reason

    def status(self) -> BackendStatus:
        return BackendStatus(supported=False, platform_id=self._platform_id, reason=self._reason)

    def probe_permissions(self) -> PermissionProbe:
        return PermissionProbe(
            accessibility=PERMISSION_UNSUPPORTED, screen_recording=PERMISSION_UNSUPPORTED
        )

    def _refuse(self) -> DriverResult:
        """The one refusal every method returns."""
        return DriverResult(
            ok=False,
            text=REFUSAL_UNSUPPORTED.format(platform=self._platform_id, reason=self._reason),
        )

    def verify_anchor(self, app: AppRef) -> "str | None":
        """The default's answer, with any refusal replaced by this backend's own.

        The launch probe asks this before the launch verb refuses, so it is the one
        answer an operator with a non-empty ``allowed_apps`` sees. On Windows this backend
        is what a built-in driver that failed to load leaves behind, and the default's
        downloaded-driver reason would name that same driver as the remedy. Where the
        default keeps the name match, the verb that follows refuses with this text anyway.
        """
        if super().verify_anchor(app) is None:
            return None
        return self._refuse().text

    def list_apps(self) -> DriverResult:
        return self._refuse()

    def resolve_app(self, query: str) -> DriverResult:
        return self._refuse()

    def list_windows(self, app: AppRef) -> DriverResult:
        return self._refuse()

    def launch_app(
        self,
        query: str,
        *,
        permit: "Callable[[LaunchIdentity], str | None] | None" = None,
        refuse_launched: "Callable[[AppRef], str | None] | None" = None,
    ) -> DriverResult:
        return self._refuse()

    def snapshot(self, app: AppRef, req: SnapshotRequest) -> DriverResult:
        return self._refuse()

    def click(
        self,
        app: AppRef,
        rec: "ElementRec | None",
        req: ClickRequest,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> DriverResult:
        return self._refuse()

    def drag(self, app: AppRef, req: DragRequest) -> DriverResult:
        return self._refuse()

    def type_text(
        self,
        app: AppRef,
        rec: "ElementRec | None",
        text: str,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> DriverResult:
        return self._refuse()

    def press_key(
        self,
        app: AppRef,
        rec: "ElementRec | None",
        key: str,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> DriverResult:
        return self._refuse()

    def set_value(
        self,
        app: AppRef,
        rec: ElementRec,
        value: str,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> DriverResult:
        return self._refuse()

    def scroll(
        self,
        app: AppRef,
        rec: ElementRec,
        direction: str,
        pages: float,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> DriverResult:
        return self._refuse()

    def perform_action(
        self,
        app: AppRef,
        rec: ElementRec,
        action: str,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> DriverResult:
        return self._refuse()

    def close(self) -> None:
        """Nothing to release."""


def await_launched_window(
    find: "Callable[[], AppRef | None]",
    *,
    timeout: float = LAUNCH_WINDOW_TIMEOUT_SECS,
    interval: float = LAUNCH_POLL_INTERVAL_SECS,
) -> "tuple[AppRef | None, float]":
    """Poll *find* until it reports a window. Returns ``(app_or_None, secs_waited)``.

    Lives at the seam rather than in either ``apps_*`` module because it is the
    ``launch_app`` contract's third requirement — *confirm by finding the window, not
    by the launcher's exit status* — and that requirement is identical on both
    platforms while the finder is not. Written twice it would drift; a driver would
    end up with a different timeout from the one the contract documents.

    Why polling at all, rather than reading the spawned process's result: a launcher
    exits before the application it started has a window. Measured on Windows,
    ``explorer.exe`` returned ``rc=1`` after 2.9s while MS Paint's window appeared at
    9.9s; ``/usr/bin/open`` on macOS returns as soon as LaunchServices accepts the
    request. Either exit status read as the outcome would report a successful cold
    start as a failure.

    ``time.monotonic``, never wall clock, so a clock adjustment during a slow cold
    start can neither end the wait early nor extend it indefinitely.

    The elapsed time is RETURNED rather than logged because it belongs in the result
    the model reads: a 10s launch and a 0.3s one are the same outcome but very
    different information about what the machine is doing.
    """
    started = time.monotonic()
    deadline = started + timeout
    while True:
        found = find()
        if found is not None:
            return found, time.monotonic() - started
        if time.monotonic() >= deadline:
            return None, time.monotonic() - started
        time.sleep(interval)


#: Ends the already-running refusal when no read of that window follows it.
READ_RUNNING = "Call {tool} to read it"


@dataclass(frozen=True)
class RunningResult(DriverResult):
    """A launch not made because the app already has a window on screen.

    ``running`` is that window, as the launch's own window lookup found it, and
    ``fact`` is ``text`` without :data:`READ_RUNNING`, for the reply that reads the
    window itself (``tools``). A subclass rather than fields on ``DriverResult``, as
    ``lookup_drift.DriftResult`` is, so the shared result type stays as it is.
    """

    running: AppRef | None = None
    fact: str = ""


def running_refusal(name: str, running: AppRef) -> RunningResult:
    """The refusal for a launch of *name* while *running* is already on screen."""
    fact = ERR_LAUNCH_ALREADY_RUNNING.format(app=name, title=running.window_title)
    return RunningResult(
        ok=False,
        text=f"{fact} {READ_RUNNING.format(tool=TOOL_GET_STATE)}",
        running=running,
        fact=fact,
    )


class AlreadyRunning(ComputerUseError):
    """Raised by ``service.launch_app`` for a :class:`RunningResult`.

    ``str()`` is the plain refusal. ``budget`` is ``None``: no snapshot of the window
    was refused, so a read of it takes the configured budgets.
    """

    budget: "SnapshotRequest | None" = None

    def __init__(self, text: str, *, fact: str, running: AppRef) -> None:
        super().__init__(text)
        self.fact = fact
        self.running = running


def run_launch(
    query: str,
    *,
    resolve: "Callable[[str], tuple[str, str]]",
    find: "Callable[[str], AppRef | None]",
    spawn: "Callable[[str], None]",
    permit: "Callable[[LaunchIdentity], str | None] | None" = None,
    identity: "Callable[[str, str], LaunchIdentity] | None" = None,
    refuse_launched: "Callable[[AppRef], str | None] | None" = None,
    find_launched: "Callable[[LaunchIdentity], AppRef | None] | None" = None,
    running_unread: "Callable[[LaunchIdentity], str | None] | None" = None,
    window_timeout: float = LAUNCH_WINDOW_TIMEOUT_SECS,
    window_poll_interval: float = LAUNCH_POLL_INTERVAL_SECS,
) -> DriverResult:
    """The whole ``launch_app`` flow, once, for every platform to reuse.

    The flow — resolve, refuse, check already-running, spawn, await the window — is
    identical on both platforms; only the three injected functions differ (which catalog
    resolves a name, which enumeration finds a window, which launcher starts a process).
    Written per driver it was ~45 duplicated lines, and the drift that invites is not
    hypothetical: each of the four refusals below encodes a decision (near-miss
    suggestions, already-running rather than a second copy, no-window as a SUCCESS) that
    has to hold on both platforms or the model learns a different contract depending on
    the OS it is running under. That is the same reason
    :func:`await_launched_window` lives here rather than in either ``apps_*`` module.

    *resolve* raises :class:`NoSuchLaunchTarget` or :class:`AmbiguousLaunchTarget`; both
    are caught here so the refusal prose is composed in exactly one place. Every other
    exception propagates to the guard the calling driver wraps its ``launch_app`` in
    (:func:`run_guarded` for the native drivers), so this function never has to
    re-implement the "no exception crosses the seam" contract.

    *identity* names the resolved target for *permit*, given the resolved
    ``(target, display_name)``. A platform supplies it to add the identifiers the OS
    will report once the process exists — the executable key, the bundle id — because
    those are what an operator's deny rule is written against and the display name
    alone matches neither. Omitting it checks the display name only, which is what a
    platform with no second spelling should do.

    *refuse_launched* is the same policy applied to the ``AppRef`` the window list reports
    once a window exists, and it is a SEPARATE parameter from *permit* because it takes a
    different argument: a real ``AppRef``, whose ``window_title`` is the only place a
    packaged app's name appears. See the comment at the call site for why that cannot be
    folded into the pre-spawn check.

    *running_unread* is asked, when no window of the resolved identity was found
    before the spawn, whether that identity runs in an app the window list could not
    read in full, or in a window the list leaves out (on Windows, a minimized window or
    one on another virtual desktop). Its answer is the refusal: such an app may hold the
    window, so a spawn would make the second copy the already-running check exists to
    prevent.

    *window_timeout* and *window_poll_interval* bound the post-spawn window wait; they
    default to the production values and exist so tests can shrink the no-window wait.
    """
    try:
        target, name = resolve(query)
    except AmbiguousLaunchTarget as exc:
        return DriverResult(
            ok=False,
            text=ERR_LAUNCH_AMBIGUOUS.format(query=query, count=exc.count, names=exc.names),
        )
    except NoSuchLaunchTarget as exc:
        # Near misses turn a dead end into a recoverable refusal: resolution is
        # prefix-only, so a model that typed a fragment of a real name needs to be told
        # the real one rather than left to invent a path — the one retry that can never
        # be served.
        if exc.near:
            return DriverResult(
                ok=False, text=ERR_LAUNCH_NOT_INSTALLED_NEAR.format(query=query, near=exc.near)
            )
        return DriverResult(
            ok=False, text=ERR_LAUNCH_NOT_INSTALLED.format(query=query, tool=TOOL_LIST_APPS)
        )

    # THE POLICY RE-CHECK, on EVERY resolved identity and before any process exists.
    #
    # The dispatcher already checked the caller's raw string, and that is not enough for
    # two independent reasons — both measured, both ending with a denied application
    # running:
    #
    # * a prefix resolves, so an operator who denied ``notepad`` is bypassed by a request
    #   for ``note``: the raw-name check sees a string no rule matches, and the resolver
    #   then returns the denied application;
    # * the identifiers differ. A launch is requested by DISPLAY name (``notepad``) while
    #   every other computer-use refusal names the OS identity (``notepad.exe``), so that
    #   is the spelling an operator's ``extra_denied_apps`` entry naturally carries — and
    #   a check that knows only the display name matches neither it nor a bundle-id rule.
    #
    # Re-checking here rather than tightening the resolver is deliberate: prefix matching
    # is what makes the verb usable ("paint" for "mspaint"), and the defect is not that
    # a prefix resolves — it is that the policy was evaluated against a different string
    # from the one that got launched. So the check moves to where the resolved identity is
    # known, and is applied to ALL of its spellings, which is also the last point before
    # ``spawn``. A detached spawn cannot be undone, so this must precede it.
    who = identity(target, name) if identity is not None else LaunchIdentity(display=name)
    if permit is not None:
        refusal = permit(who)
        if refusal:
            return DriverResult(ok=False, text=refusal)

    # *find_launched* matches a window on the RESOLVED identity the policy just
    # cleared (``who.key``: the executable, bundle id or desktop program), so a
    # window of another app that shares the display name is never taken for it.
    # Without it (the native drivers) the display-name lookup is kept.
    def lookup() -> "AppRef | None":
        return find_launched(who) if find_launched is not None else find(name)

    existing = lookup()
    if existing is not None:
        # Refused rather than re-launched: a second copy of an editor is a second
        # unsaved document, and the model's actual goal — a window to drive — is
        # already met, so the reply names the window and carries it, for the
        # dispatcher to read.
        return running_refusal(name, existing)
    if running_unread is not None:
        refusal = running_unread(who)
        if refusal:
            return DriverResult(ok=False, text=refusal)

    try:
        spawn(target)
    except OSError as exc:
        return DriverResult(
            ok=False, text=ERR_LAUNCH_FAILED.format(app=name, detail=exc.strerror or exc)
        )

    appeared, waited = await_launched_window(
        lookup, timeout=window_timeout, interval=window_poll_interval
    )
    if appeared is None:
        # A SUCCESS with a caveat, not a failure. The process did start; reporting
        # failure is what makes a model launch again, and the second attempt is what
        # produces two copies of the application.
        return DriverResult(
            ok=True, text=LAUNCH_RESULT_NO_WINDOW.format(app=name, secs=waited, tool=TOOL_LIST_APPS)
        )
    # The THIRD check, on the identity the OS actually published, and the one that covers
    # what the pre-spawn check structurally cannot: the WINDOW TITLE.
    #
    # A packaged app is named by its title and by nothing the catalog knows. Sometimes the
    # title IS the identity — ``apps_windows`` publishes it as both name and bundle id for a
    # window fronted by ``ApplicationFrameHost``, because the broker's image name identifies
    # no application — and sometimes it is only ``window_title`` (measured: Snipping Tool
    # reports its own ``SnippingTool.exe`` and carries "Snipping Tool" as the title alone).
    # Either way the title does not exist until a window does: before the spawn the catalog
    # offers ``SnippingTool.exe`` and nothing else, so an operator's ``Snipping Tool`` rule
    # matches no pre-spawn identity.
    #
    # ``appeared`` is passed WHOLE rather than rebuilt from two of its fields, so the title
    # rule — which is a substring test on ``window_title``, and the reason
    # ``policy.denied_rule_for`` reads that field at all — sees what it needs. Rebuilding
    # dropped it and the refusal did not fire on a real host.
    #
    # This cannot prevent the process starting, and does not claim to. What it prevents is
    # the launch REPORTING success: the driver returns a refusal instead of an ``AppRef``, so
    # nothing downstream snapshots or drives the window, and every later verb re-resolves the
    # same title and refuses too. The residual — a denied packaged app can be made to start
    # once, then does nothing — is stated in the spec.
    if refuse_launched is not None:
        refusal = refuse_launched(appeared)
        if refusal:
            return DriverResult(ok=False, text=refusal)
    return DriverResult(
        ok=True,
        app=appeared,
        text=LAUNCH_RESULT.format(app=name, title=appeared.window_title, secs=waited),
    )


def run_guarded(label: str, run: "Callable[[], DriverResult]") -> DriverResult:
    """Run *run*, converting every failure into ``DriverResult(ok=False, ...)``.

    The one exception-to-refusal seam every native driver wraps each verb in, so the
    "never raise" contract has one owner and the refusal wording cannot drift between
    platforms. The gateway dispatches driver calls on a pooled worker thread, and an
    exception escaping into it takes the tool call down rather than returning a
    result the model can reason about.

    A ``ComputerUseError`` message is written for a model, so it passes through
    verbatim, WITHOUT the ``Error: `` prefix (the dispatch layer adds that exactly
    once). A :class:`PartialPointerGesture` also carries whether its delivered part
    moved the real pointer, which becomes ``moved_pointer`` so the service can say
    so. Anything else is logged with a traceback and reported generically by *label*
    and exception type only: an unexpected exception's ``str`` can carry internal
    paths, and a model does not benefit from a stack-shaped message.

    Stateless, so it is safe on any number of worker threads at once. A ctypes
    fault (a segfault or an access violation) is NOT catchable here. The
    ``argtypes`` discipline of the FFI modules exists to prevent that; this function
    handles the failures that are representable.
    """
    try:
        return run()
    except ComputerUseError as exc:
        moved = isinstance(exc, PartialPointerGesture) and exc.pointer_moved
        return DriverResult(ok=False, text=str(exc), moved_pointer=moved)
    except Exception as exc:
        logger.warning("computer-use %s failed: %s", label, exc, exc_info=True)
        return DriverResult(ok=False, text=f"{label} failed unexpectedly ({type(exc).__name__})")


def unsupported_snapshot(app: AppRef) -> Snapshot:
    """An empty snapshot for *app* — the shape an unsupported platform reports.

    Kept beside the refusal so a caller that needs a ``Snapshot`` object (rather
    than a ``DriverResult``) never has to hand-build one and accidentally leave
    ``has_secure`` unset.
    """
    return Snapshot(app=app, elements=(), captured_at=0.0)


# ── Registry: one process-wide backend, swappable at runtime ──

_shared_backend: ComputerUseBackend | None = None
#: The ``driver`` choice ``_shared_backend`` was selected for; ``None`` when a registered
#: factory built it.
_shared_backend_choice: str | None = None  # process-cache-ok: set and cleared with the backend
_shared_backend_lock = threading.Lock()
_backend_factory: "Callable[[], ComputerUseBackend] | None" = None


def register_computer_use_backend(factory: "Callable[[], ComputerUseBackend] | None") -> None:
    """Override the backend (the swap seam for tests and future platforms).

    Pass a factory returning a :class:`ComputerUseBackend`; the next
    :func:`get_shared_backend` constructs through it. Pass ``None`` to restore
    the platform default. Call :func:`reset_shared_backend` afterwards so an
    already-built singleton — and the snapshot cache it filled — is replaced.

    The suite registers ``FakeComputerUseBackend`` process-wide so CI never
    loads a native framework, never captures a real window, and never touches a
    real application.
    """
    global _backend_factory
    with _shared_backend_lock:
        _backend_factory = factory


def get_shared_backend() -> ComputerUseBackend:
    """Process-wide backend singleton.

    One instance per process: a driver holds cached framework handles and an
    event source, and building a second would double both for no benefit.

    A backend selected for this platform follows the keystone's ``driver``: one
    built for an earlier choice is dropped as :func:`reset_shared_backend` drops it
    and the current choice's is built, so a hand edit applies without a restart.
    """
    global _shared_backend, _shared_backend_choice
    # ``None`` while a factory is registered or the keystone cannot be read: either
    # way the backend already built is kept.
    choice = _driver_choice() if _backend_factory is None else None
    with _shared_backend_lock:
        stale = choice is not None and _shared_backend_choice not in (None, choice)
        dropped = _drop_locked() if stale else None
    if stale:
        _release(dropped)
    with _shared_backend_lock:
        if _shared_backend is None:
            if _backend_factory is not None:
                _shared_backend = _backend_factory()
            else:
                built_for = choice or DRIVER_AUTO
                _shared_backend = select_default_backend(built_for)
                _shared_backend_choice = built_for
        return _shared_backend


def reset_shared_backend() -> None:
    """Drop the singleton AND the snapshot cache, and stop the driver child it ran.

    Dropping the cache is not housekeeping — it is required for correctness.
    Element indices are only meaningful against the walk that produced them, so
    a new backend inheriting the previous one's snapshots could resolve an index
    to a completely different element.
    """
    with _shared_backend_lock:
        dropped = _drop_locked()
    _release(dropped)


def _drop_locked() -> "ComputerUseBackend | None":
    """Close and forget the singleton; the caller holds ``_shared_backend_lock``."""
    global _shared_backend, _shared_backend_choice
    dropped, _shared_backend, _shared_backend_choice = _shared_backend, None, None
    if dropped is not None:
        try:
            dropped.close()
        except Exception:
            # A driver that fails to release its handles must not prevent the
            # swap: leaving the old instance installed would be worse than
            # leaking whatever it held.
            logger.debug("computer-use backend close() failed", exc_info=True)
    return dropped


def _release(dropped: "ComputerUseBackend | None") -> None:
    """Forget the snapshots and, for the open-source driver, stop its shared child."""
    index.reset_shared_index()
    upstream = sys.modules.get("kiro_crew.computer_use.driver_runtime.backend")
    if upstream is not None and isinstance(dropped, upstream.CuaBackend):
        from kiro_crew.computer_use.driver_runtime import supervisor

        supervisor.stop_shared()


#: Platform ids with a real driver. Kept beside :func:`select_default_backend`, whose
#: branches are what make it true, so adding a driver is one edit rather than two that
#: can disagree. ``test_computer_use_backend.py`` pins the two together.
_SUPPORTED_PLATFORM_IDS: frozenset[str] = frozenset(
    {PLATFORM_MACOS, PLATFORM_WINDOWS, PLATFORM_LINUX}
)


def _driver_choice() -> "str | None":
    """The owner's ``driver`` choice from the keystone; ``None`` when it is unusable."""
    try:
        from kiro_crew.computer_use import enable_state

        state, problem = enable_state.load_state_for_report()
        return None if problem else enable_state.driver_choice(state)
    except Exception:
        logger.debug("computer-use driver choice unreadable", exc_info=True)
        return None


def _upstream_backend(platform_id: str) -> ComputerUseBackend:
    try:
        # Deferred + circular: the upstream backend subclasses ComputerUseBackend.
        from kiro_crew.computer_use.driver_runtime.backend import CuaBackend

        return CuaBackend()
    except Exception as exc:
        logger.warning("upstream computer-use driver unavailable: %s", exc)
        return UnsupportedBackend(platform_id, DRIVER_IMPORT_REASON.format(detail=exc))


def select_default_backend(choice: "str | None" = None) -> ComputerUseBackend:
    """Build the backend for THIS platform. The only platform branch in the package.

    *choice* is the keystone's ``driver``, read here when omitted; an unusable
    keystone reads as ``auto``.

    Branches on ``platform_compat.IS_MACOS`` / ``IS_WINDOWS`` / ``IS_LINUX``
    (never a raw ``sys.platform`` read), which is also what lets a test flip a
    single flag and exercise the Windows/Linux degradation path on a Linux
    runner.

    The native driver import is deferred into this function for two reasons: it
    would be a circular import at module scope (the drivers subclass the classes
    defined above), and a module-scope import would load ApplicationServices on
    every machine that merely imports the package — including the Linux CI fleet,
    where it would break collection of every test that transitively touches
    ``kiro_crew``.

    A driver module that fails to import degrades to a typed refusal rather than
    propagating: a partial install or a framework that will not load should
    disable one capability, not crash the process that asked about it.
    """
    choice = choice or _driver_choice() or DRIVER_AUTO
    if platform_compat.IS_MACOS:
        if choice == DRIVER_UPSTREAM:
            return UnsupportedBackend(PLATFORM_MACOS, MACOS_UPSTREAM_REASON)
        try:
            # Deferred + circular: macos_driver subclasses ComputerUseBackend.
            from kiro_crew.computer_use.macos_driver import MacOSBackend

            return MacOSBackend()
        except Exception as exc:
            logger.warning("macOS computer-use driver unavailable: %s", exc)
            return UnsupportedBackend(PLATFORM_MACOS, DRIVER_IMPORT_REASON.format(detail=exc))
    if platform_compat.IS_WINDOWS:
        if choice == DRIVER_UPSTREAM:
            return _upstream_backend(PLATFORM_WINDOWS)
        try:
            # Deferred + circular: windows_driver subclasses ComputerUseBackend.
            from kiro_crew.computer_use.windows_driver import WindowsBackend

            return WindowsBackend()
        except Exception as exc:
            # Same degradation as macOS: a driver module that will not import
            # disables one capability rather than crashing the process that asked
            # about it.
            logger.warning("Windows computer-use driver unavailable: %s", exc)
            return UnsupportedBackend(PLATFORM_WINDOWS, WINDOWS_REASON)
    if platform_compat.IS_LINUX:
        if choice == DRIVER_UPSTREAM:
            return _upstream_backend(PLATFORM_LINUX)
        try:
            # Deferred + circular: linux_driver subclasses ComputerUseBackend.
            from kiro_crew.computer_use.linux_driver import LinuxBackend

            return LinuxBackend()
        except Exception as exc:
            logger.warning("Linux computer-use driver unavailable: %s", exc)
            return UnsupportedBackend(PLATFORM_LINUX, DRIVER_IMPORT_REASON.format(detail=exc))
    return UnsupportedBackend(PLATFORM_UNSUPPORTED, UNKNOWN_PLATFORM_REASON)


def platform_could_be_supported() -> bool:
    """Whether THIS OS has a driver at all, WITHOUT loading one.

    The cheap half of the support question, for callers on a hot or boot path. It
    reads only ``platform_compat`` flags, so it loads no native library and imports no
    driver module — where ``get_shared_backend().status()`` costs a driver import plus
    five ``WinDLL`` loads (measured at 31ms and 32 modules on Windows).

    Deliberately OPTIMISTIC: it answers "a driver exists for this platform", not "it
    works on this host". A macOS box with broken frameworks or a Windows box without
    ``UIAutomationCore`` still answers True here, and the real ``status()`` says
    otherwise. That is the correct split for the one caller that needs it — the agent
    spec gate, whose job is to avoid PAYING for a backend process on a platform that
    has none. The in-process checks the shim already runs (``enable_state`` in
    ``_list_tools`` and again in the dispatcher) are what refuse when the driver turns
    out not to work, and they run in the process that would have done the work.

    Never use this to decide whether an ACTION may proceed: for that, ``status()`` is
    the only honest answer.
    """
    return platform_id_for_current_os() in _SUPPORTED_PLATFORM_IDS


def platform_id_for_current_os() -> str:
    """The platform id this OS would select, WITHOUT building a backend.

    For the dashboard payload and diagnostics: it answers "which platform is
    this" without loading a native framework, which is why the Settings row can
    render on any OS without a driver import.
    """
    if platform_compat.IS_MACOS:
        return PLATFORM_MACOS
    if platform_compat.IS_WINDOWS:
        return PLATFORM_WINDOWS
    if platform_compat.IS_LINUX:
        return PLATFORM_LINUX
    return PLATFORM_UNSUPPORTED


#: The (platform, driver choice) pairs whose driver overrides ``list_windows``, so
#: ``computer_list_windows`` answers there instead of refusing. Each pair is the
#: choice :func:`select_default_backend` builds that driver for. Read without
#: building a driver, like :func:`platform_could_be_supported`, because the computer
#: MCP server lists its tools before any call and runs no driver of its own.
#: ``test_the_window_listing_drivers_are_the_ones_that_override_list_windows`` pins
#: it to the driver classes.
WINDOW_LISTING_DRIVERS: "frozenset[tuple[str, str]]" = frozenset(
    {
        (PLATFORM_MACOS, DRIVER_AUTO),
        (PLATFORM_MACOS, DRIVER_NATIVE),
        (PLATFORM_WINDOWS, DRIVER_AUTO),
        (PLATFORM_WINDOWS, DRIVER_NATIVE),
    }
)


def driver_lists_windows(choice: "str | None" = None) -> bool:
    """Whether the driver for this OS and *choice* lists an app's windows.

    *choice* is the keystone's ``driver``, read here when omitted; an unusable
    keystone reads as ``auto``, as :func:`select_default_backend` reads it. A driver
    that failed to load still refuses the call in band, so this decides only what the
    model is offered.
    """
    choice = choice or _driver_choice() or DRIVER_AUTO
    return (platform_id_for_current_os(), choice) in WINDOW_LISTING_DRIVERS
