"""Windows application enumeration, identity, and the confinement predicate.

The Windows counterpart of :mod:`apps_macos`, and it diverges from it in one
structural way that is worth stating before the code: **on Windows a pid is not
an application identity.**

``apps_macos`` can key everything on the pid because macOS delivers synthesized
input per-process (``CGEventPostToPid``), so "this pid is authorized" and "this
app is authorized" are the same statement. Windows has no per-process input
delivery at all, and worse, one broker process fronts many unrelated
applications: ``ApplicationFrameHost.exe`` was measured here hosting *Settings*
and *HP Audio Control* at the same time under a single pid. Keying identity or
confinement on the pid would therefore let the agent be authorized for one app
and act on another — exactly the failure the confinement check exists to prevent.

So everything here keys on the **top-level HWND**, and the pid is carried only as
a secondary, non-sufficient signal. ``AppRef.window_id`` holds that handle, which
is also what makes ``AppRef.window_key`` (app identity plus pid plus window id)
correctly distinguish two windows of the same application.

Nothing in this module imports ctypes: all native work goes through
:mod:`windows_ffi`.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable

from kiro_crew.computer_use import (
    app_identity,
    enable_state,
    overlay,
    policy,
    windows_ffi,
    windows_program_identity,
)
from kiro_crew.computer_use.app_identity import (
    ANCHOR_HOST_TITLE,
    ANCHOR_IMAGE_PATH,
)
from kiro_crew.computer_use.types import (
    AppRef,
    ComputerUseError,
    WindowRef,
)

logger = logging.getLogger(__name__)

#: Window classes that are shell furniture rather than application windows, even
#: when they carry a title. Dropped for the same reason ``apps_macos`` keeps only
#: layer-0 windows: they are not addressable application surfaces, and their
#: owning process is usually a system agent whose tree is empty.
_SHELL_CLASSES: frozenset[str] = frozenset(
    {
        "Shell_TrayWnd",
        "Progman",
        "WorkerW",
        "Windows.UI.Core.CoreWindow",
        "ThumbnailDeviceHelperWnd",
        "XamlExplorerHostIslandWindow",
        "PseudoConsoleWindow",
        "ForegroundStaging",
        "MultitaskingViewFrame",
        "NarratorHelperWindow",
    }
)

#: Class-name PREFIXES of a modern app's own transient popups — a tooltip, a flyout, a
#: menu surface. Prefixes rather than exact names because WinUI spells them
#: ``Microsoft.UI.Content.PopupWindowSiteBridge`` and the family keeps growing;
#: matching the stem covers a sibling without another edit.
#:
#: These are NOT shell furniture: they belong to the target application, carry its
#: image name, and pass every filter above. MS Paint was measured publishing a 97x52
#: ``PopupHost`` alongside its real 1536x960 document window — and because
#: :func:`resolve_app` returns the FIRST match by name, ``resolve_app("mspaint")``
#: resolved to the popup. Every coordinate gesture aimed at the document was then
#: refused by ``hwnd_owns_point`` (correctly: the point really was not inside the 97x52
#: rect), and the refusal points at bounds that never change — a retry loop with no
#: exit, which is the failure ``_ERR_POINT_NOT_OWNED``'s wording exists to keep the
#: model out of.
_TRANSIENT_CLASS_PREFIXES: tuple[str, ...] = (
    "Microsoft.UI.Content.Popup",
    "Windows.UI.Popups",
)


def _is_transient(class_name: str) -> bool:
    """Whether this window is one of its app's own popups rather than a surface."""
    return any(class_name.startswith(prefix) for prefix in _TRANSIENT_CLASS_PREFIXES)


_ERR_NO_MATCH = (
    "no application matching {query!r} is on screen. Call computer_list_apps to see "
    "what is available"
)


#: Processes that HOST other applications' windows rather than being an application.
#: A window fronted by one of these must not take the host's name, because that name
#: is what ``policy.check_app`` matches an operator's allow/deny patterns against.
#:
#: Measured on this desktop: *Settings* and *HP Audio Control* both report
#: ``ApplicationFrameHost.exe``, so an operator who blocks "Settings" gets no match
#: at all, and the only pattern that DOES match — the host name — blocks every
#: packaged app at once. Neither is what they asked for, and the permissive half is
#: silent.
#:
#: Lowercase file names. A file of one of these names is a host only at its system folder
#: path, and only when this account cannot change it
#: (:func:`windows_program_identity.is_system_window_host`): a program saved under a
#: host's file name anywhere else is an ordinary app, named by its file.
_WINDOW_HOST_PROCESSES: frozenset[str] = windows_program_identity.WINDOW_HOST_PROCESSES


class _Identities:
    """Per-enumeration memo of window-host readings and host answers.

    Only a reported path whose file name is a window host's is resolved while listing,
    because only the host classification needs it here; every other program file is
    resolved by the allowed-apps check, and only when an entry matched. So a listing with
    no allowed-apps list, or no host-named window, reads no file. One listing can hold
    dozens of windows of one host, so each distinct path is resolved and checked once,
    after the window enumeration has returned. Nothing outlives the listing that built it.
    """

    def __init__(self) -> None:
        self._canonical: dict[str, str] = {}
        self._hosts: dict[str, bool] = {}
        self._wow64: "bool | None" = None
        self._wow64_read = False

    def host_canonical(self, reported: str) -> str:
        """The resolved form of *reported* when it is named like a window host, else ``""``."""
        if app_identity.program_file_name(reported) not in _WINDOW_HOST_PROCESSES:
            return ""
        if reported not in self._canonical:
            reading = windows_program_identity.read_image_path(reported)
            self._canonical[reported] = reading.canonical
        return self._canonical[reported]

    def is_host(self, canonical: str) -> bool:
        if not canonical:
            return False
        if app_identity.program_file_name(canonical) not in _WINDOW_HOST_PROCESSES:
            return False
        if not self._wow64_read:
            self._wow64 = windows_program_identity.is_wow64_gateway()
            self._wow64_read = True
        # Under WOW64 the system folder this process sees is not the app's, so no window
        # is classified as hosted; an unknown answer is treated the same way.
        if self._wow64 is not False:
            return False
        if canonical not in self._hosts:
            self._hosts[canonical] = windows_program_identity.is_system_window_host(canonical)
        return self._hosts[canonical]


def _is_hosted(info: windows_ffi.WindowInfo, memo: "_Identities | None" = None) -> bool:
    """Whether this window belongs to an app FRONTED by the system window host.

    Requires the program file the kernel reports to resolve to itself and to be a host
    at its system folder path. A window with a host's file name that fails either is an
    ordinary app.
    """
    memo = memo if memo is not None else _Identities()
    return memo.is_host(memo.host_canonical(info.image_path))


def _display_name(info: windows_ffi.WindowInfo, hosted: "bool | None" = None) -> str:
    """The name the operator would recognise for this window's app.

    The executable name is preferred over the window title because it is stable
    across documents — a title changes with the open file, so a model that
    resolved an app by title once could not address it again after the user
    switched tabs. Falls back to the title when the image name is unreadable,
    which happens for a process the current token cannot open.

    **A HOSTED window uses its title instead**, and that is a policy requirement
    rather than a display preference: the host's name identifies no application, so
    taking it would make an operator's deny rule on the real app match nothing
    while their only working alternative blocked every packaged app. The title is
    the one identity such a window has that the operator would actually write down.
    Its instability across documents is the accepted cost — a wrong answer here is
    an action in an app the operator excluded.
    """
    hosted = _is_hosted(info) if hosted is None else hosted
    if hosted and info.title.strip():
        return info.title
    if info.exe_name:
        # ``chrome.exe`` reads worse than ``chrome`` in a tool result, and the
        # extension carries no information the model can act on.
        return info.exe_name[:-4] if info.exe_name.lower().endswith(".exe") else info.exe_name
    return info.title


def _app_ref(info: windows_ffi.WindowInfo, memo: "_Identities | None" = None) -> AppRef:
    """Build an :class:`AppRef` for one window.

    ``bundle_id`` holds the executable NAME rather than a path or a fabricated
    reverse-DNS string. Windows has no bundle identifier, and the field is what
    ``policy.check_app`` matches its patterns against and what ``render`` prints
    as the app label — so it has to be the thing an operator would actually write
    in an allow/deny list. A path would make those patterns machine-specific and
    an invented identifier would match nothing a user could guess.

    **For a HOSTED window, ``bundle_id`` is the title too.** ``check_app`` matches
    BOTH ``bundle_id`` and ``name``, so a host's file name left in either field would
    make an operator's deny rule on the real app match nothing, and a rule on the host
    would catch every packaged app. Both policy-matched fields therefore carry the only
    identity such a window has, and the ref is anchored as hosted.

    **Every other window is anchored on its program file.** A file NAME is carried by a
    program of that name in any folder, so it cannot say which program an allowed-apps
    entry covers. The ref carries the path the kernel reports (``image_path``; for a
    window named like a host that resolved, its resolved form), and an allowed-apps entry
    covers the window only when that file names itself and is installed where this
    account cannot change it (``WindowsBackend.verify_anchor``, which resolves it).
    The name fields come from the process's module list, for display, resolution and the
    deny lists.
    """
    memo = memo if memo is not None else _Identities()
    canonical = memo.host_canonical(info.image_path)
    hosted = memo.is_host(canonical) and bool(info.title.strip())
    return AppRef(
        name=_display_name(info, hosted),
        pid=info.pid,
        bundle_id=info.title if hosted else info.exe_name,
        window_id=info.root_hwnd,
        window_title=info.title,
        anchor=ANCHOR_HOST_TITLE if hosted else ANCHOR_IMAGE_PATH,
        image_path=canonical or info.image_path,
    )


def _denied_title(title: str, bot_name: str) -> bool:
    """Whether *title* trips the built-in denylist (Kiro Crew's own window)."""
    probe = AppRef(name="", pid=0, window_title=title)
    return policy.denied_rule_for(probe, bot_name) is not None


def list_apps() -> tuple[AppRef, ...]:
    """Applications with at least one visible, titled top-level window.

    One entry per top-level WINDOW rather than per process, which is the opposite
    of ``apps_macos``' choice and follows from the frame-host finding in the module
    docstring: two windows under one broker pid are two different applications, so
    collapsing by pid would merge them into one addressable target and make the
    second unreachable.

    A window whose title trips the built-in denylist is still LISTED — the
    dispatch chokepoint refuses it, and hiding it would leave the model retrying
    a target it cannot see is blocked. But a denied window is never overwritten by
    an innocuous sibling sharing the same handle, so the refusal cannot be dodged.

    Shell furniture is dropped: the tray, the desktop, thumbnail helpers and XAML
    islands all pass ``IsWindowVisible`` and are not application windows.

    **An application's own transient popups are dropped too**, and that one is not
    cosmetic. A WinUI tooltip or flyout carries the app's image name and passes every
    other filter, so it becomes a second entry indistinguishable from the real window
    by name — and :func:`resolve_app` returns the first match. Measured on MS Paint: a
    97x52 ``PopupHost`` was listed beside the real 1536x960 document window, so
    ``resolve_app("mspaint")`` resolved to the popup and every coordinate gesture
    aimed at the document was refused by ``hwnd_owns_point`` for a point that
    genuinely was outside the resolved window. See :data:`_TRANSIENT_CLASS_PREFIXES`.
    """
    # An enumeration failure PROPAGATES: the driver's _guarded seam turns it into
    # DriverResult(ok=False, reason), matching apps_macos. Catching it and
    # returning () would report "no applications on screen" — indistinguishable
    # from an empty desktop — and resolve_app would then name computer_list_apps
    # as the remedy, pointing the model at the call that just lied to it.
    return _apps_of(windows_ffi.window_list())


def _apps_of(infos: "Iterable[windows_ffi.WindowInfo]") -> tuple[AppRef, ...]:
    """The :func:`list_apps` entries for the windows *infos* names, filtered as it says."""
    seen: dict[int, AppRef] = {}
    bot_name = enable_state.dashboard_bot_name()
    # The window-host readings run here, after the enumeration returned, so the
    # ``EnumWindows`` callback itself does no file I/O.
    memo = _Identities()
    for info in infos:
        if info.class_name in _SHELL_CLASSES:
            continue
        # A popup is dropped UNLESS its title is denied. The exception is not a
        # nicety: dropping a window before it can claim its handle slot lets an
        # innocuous same-handle sibling occupy it, which is exactly the overwrite the
        # ``_denied_title`` guard below forbids ("a denied window is never overwritten
        # by an innocuous sibling"). A denylist rule matching this window's title means
        # this window must be refused, and it cannot be refused if it was never listed.
        if _is_transient(info.class_name) and not _denied_title(info.title, bot_name):
            continue
        if info.pid <= 0:
            continue
        # An app that can be named by neither its image nor its title has nothing
        # to show, the same shape check ``computer_list_apps`` applies on macOS.
        if not info.exe_name and not info.title.strip():
            continue
        existing = seen.get(info.root_hwnd)
        if existing is not None and _denied_title(existing.window_title, bot_name):
            continue
        seen[info.root_hwnd] = _app_ref(info, memo)
    return tuple(seen.values())


def resolve_app(query: str) -> AppRef:
    """Resolve *query* (display name, image name, or a title fragment) to one app.

    Matching is deliberately layered rather than one fuzzy pass, so an exact name
    always beats a partial title: without that ordering, asking for ``chrome``
    could resolve to a File Explorer window whose title happens to contain the
    word.

    Raises :class:`ComputerUseError` naming ``computer_list_apps`` when nothing
    matches, so the model's next move is obvious.
    """
    wanted = (query or "").strip().lower()
    if not wanted:
        raise ComputerUseError(_ERR_NO_MATCH.format(query=query))
    apps = list_apps()

    for app in apps:
        if app.name.lower() == wanted or app.bundle_id.lower() == wanted:
            return app
    # ``chrome`` should find ``chrome.exe``.
    for app in apps:
        stem = app.bundle_id.lower()
        if stem.endswith(".exe") and stem[:-4] == wanted:
            return app
    for app in apps:
        if wanted in app.name.lower() or wanted in app.bundle_id.lower():
            return app
    for app in apps:
        if wanted in app.window_title.lower():
            return app
    raise ComputerUseError(_ERR_NO_MATCH.format(query=query))


def _same_app(candidate: AppRef, app: AppRef) -> bool:
    """Whether *candidate* is another window of the application *app* names.

    The pid AND the published identity, never the pid alone: a broker such as
    ``ApplicationFrameHost.exe`` fronts unrelated packaged apps under one pid, and
    :func:`_app_ref` gives each of those windows its own title as its identity.
    Matching on the pid would list Settings' window as one of HP Audio Control's;
    matching on both keeps each hosted app its own one-window application.
    """
    return (
        candidate.pid == app.pid
        and candidate.bundle_id == app.bundle_id
        and candidate.name == app.name
    )


def _apps_read_in_full() -> "list[AppRef]":
    """The :func:`list_apps` entries, less any window whose title was not read in full.

    A title cut at a NUL (``WindowInfo.title_read``) is judged by the target policy as
    the text before the NUL, so a denied word after it would pass. The window is left
    out by its top-level handle, whichever window under that handle :func:`_apps_of`
    published. :func:`list_apps` itself keeps it, with the title it reads.
    """
    infos = windows_ffi.window_list()
    cut = {info.root_hwnd for info in infos if not info.title_read}
    return [ref for ref in _apps_of(infos) if ref.window_id not in cut]


def list_windows(app: AppRef) -> "tuple[WindowRef, ...]":
    """The on-screen top-level windows of *app*, front to back.

    The same entries :func:`list_apps` publishes (this module already lists one
    entry per window), less those whose title was not read in full
    (:func:`_apps_read_in_full`), narrowed to *app*'s pid and identity (see
    :func:`_same_app`), with each window's screen rect from :func:`window_bounds`, so
    it shares the coordinate space of the element frames.
    """
    return tuple(
        WindowRef(window_id=ref.window_id, title=ref.window_title, bounds=window_bounds(ref))
        for ref in _apps_read_in_full()
        if _same_app(ref, app)
    )


def find_window_for(name: str) -> "AppRef | None":
    """The on-screen window of the app *name* identifies, or ``None``.

    A NON-raising counterpart to :func:`resolve_app`, for the launch verb's two
    questions — "is it already running?" before spawning, and "has it appeared yet?"
    while polling. Both are ordinary-negative: not-running is the case a launch
    exists to fix, so an exception would make the normal path the error path.

    Matched on the executable STEM first, and that is what makes it usable for a
    launch: the catalog names an executable (``mspaint.exe``) while a freshly-launched
    window's title is whatever document it opened (``Untitled - Paint``), so a
    title-only match would miss the window we just started.

    **A HOSTED window needs the title too**, and the reason is a deliberate decision
    made elsewhere in this module: :func:`_app_ref` replaces BOTH ``name`` and
    ``bundle_id`` with the window title for a window fronted by
    ``ApplicationFrameHost``, because the host's image name identifies no application
    (see :data:`_WINDOW_HOST_PROCESSES`). So for a packaged app the executable stem the
    catalog resolved and the identity this module publishes never agree, and a stem-only
    lookup answers ``None`` for a window that is plainly on screen. Both of the launch
    verb's questions then answer wrongly: the already-running pre-check does not fire,
    so the model gets a SECOND copy, and the post-launch poll burns its whole timeout
    and reports "no window appeared" for an app that opened one.

    The title match is a SUBSTRING and is tried only after the exact forms, so an exact
    stem still wins — the ordering :func:`resolve_app` uses, for the reason it gives
    there: without it, asking for ``chrome`` could resolve to a window whose title merely
    contains the word.

    An enumeration failure resolves to ``None`` rather than propagating: during a
    launch poll a transient failure is indistinguishable from "not there yet", and
    the poll's own timeout is the bound.
    """
    wanted = (name or "").strip().lower()
    if not wanted:
        return None
    try:
        apps = list_apps()
    except Exception:
        logger.debug("window lookup failed while matching %r", name, exc_info=True)
        return None
    for app in apps:
        if _is_named(app, wanted):
            return app
    # Only now the title, and only as a substring: a hosted window's identity IS its
    # title, so this is the sole form that can match a packaged app.
    for app in apps:
        if wanted in app.window_title.lower():
            return app
    return None


def find_parked_window_for(name: str) -> "AppRef | None":
    """A minimized or cloaked window of the app *name* identifies, or ``None``.

    The launch verb's "is it already running?" check, for the windows
    :func:`find_window_for` cannot see. Its list holds on-screen windows only, so without
    this check an app whose only window is minimized, or on another virtual desktop (which
    DWM reports as cloaked), reads as not running, and the launch starts a second copy of
    it: for an editor a second unsaved document, which the model then drives instead of
    the user's window. A refusal costs the model one turn; a second copy is a process
    that cannot be taken back. :func:`list_apps` keeps leaving these windows out, since
    nothing may read or drive a window the operator cannot see.

    Matched on the exact names only (display name, executable, its stem), never on the
    title, and a HOSTED window is passed over. A title substring is there for a packaged
    app's window, whose identity is its title (:func:`find_window_for`), and a packaged
    app is the one case this check must leave alone: DWM cloaks a SUSPENDED packaged app
    too, although nothing of it is open, and a launch of a running packaged app
    activates its own instance unless the app opts in to several, so a spawn makes no
    second copy of it.

    An enumeration failure answers ``None``, as :func:`find_window_for` does, so the
    launch goes on as it would have without this check.
    """
    wanted = (name or "").strip().lower()
    if not wanted:
        return None
    try:
        parked = _apps_of(
            info for info in windows_ffi.window_list(include_parked=True) if info.parked
        )
    except Exception:
        logger.debug("parked window lookup failed while matching %r", name, exc_info=True)
        return None
    for app in parked:
        if app.anchor != ANCHOR_HOST_TITLE and _is_named(app, wanted):
            return app
    return None


def _is_named(app: AppRef, wanted: str) -> bool:
    """Whether *wanted*, lower-cased, is *app*'s display name, executable or its stem."""
    stem = app.bundle_id.lower()
    if stem.endswith(".exe"):
        stem = stem[:-4]
    return wanted in (app.name.lower(), app.bundle_id.lower(), stem)


def windows_of(app: AppRef) -> tuple[AppRef, ...]:
    """The on-screen top-level windows of *app*'s program, front to back.

    For ``window_change``. The same program, never the same pid: the system window host
    fronts unrelated apps under one pid (module docstring), so a pid match would name
    another app's window as this one's. A window anchored on its program file matches
    another anchored on the same reported file. A hosted window, whose only identity is
    its title, matches only a hosted window of that title in the same process. The
    window acted on is listed whenever it is on screen, whatever its title says now.
    An enumeration failure propagates, as in :func:`list_apps`.
    """
    return tuple(
        ref for ref in list_apps() if ref.window_id == app.window_id or _same_program(ref, app)
    )


def blocking_window(app: AppRef) -> "AppRef | None":
    """The dialog of *app*'s own process that holds its input while *app*'s window is disabled.

    A modal dialog (Save As, a message box) disables the window that owns it until it
    closes, so a click on that window is refused. The dialog named
    here is a window :func:`list_apps` lists (on screen, titled, not shell furniture) of
    the same pid, whose owner chain ends at *app*'s window, and that is enabled itself:
    in a chain of dialogs, the front one holds the input. ``None`` when *app*'s window is
    enabled or no listed window holds its input. Names only, for ``window_change``: the
    dialog is not read, and *app* stays the target. An enumeration failure propagates,
    as in :func:`list_apps`.
    """
    if app.window_id <= 0 or not windows_ffi.window_is_disabled(app.window_id):
        return None
    # The window itself is disabled, so the last test below passes it over.
    for ref in list_apps():
        if ref.pid != app.pid:
            continue
        if windows_ffi.window_root_owner(ref.window_id) != app.window_id:
            continue
        if not windows_ffi.window_is_disabled(ref.window_id):
            return ref
    return None


def _same_program(ref: AppRef, app: AppRef) -> bool:
    """Whether the window *ref* belongs to the program *app* identifies."""
    if ref.anchor != app.anchor:
        return False
    if app.anchor == ANCHOR_IMAGE_PATH:
        return bool(app.image_path) and ref.image_path == app.image_path
    if app.anchor == ANCHOR_HOST_TITLE:
        return ref.pid == app.pid and bool(app.bundle_id) and ref.bundle_id == app.bundle_id
    return False


def window_bounds(app: AppRef) -> "tuple[float, float, float, float] | None":
    """Screen rect of *app*'s window, or ``None`` if it is gone.

    Read inside the DPI scope, so the origin published to the model is in the same
    coordinate space as the element frames measured against it.
    """
    try:
        with windows_ffi.dpi_awareness_scope():
            if not windows_ffi.window_is_live(app.window_id):
                return None
            return windows_ffi.window_bounds(app.window_id)
    except Exception:
        logger.debug("window bounds lookup failed for 0x%X", app.window_id, exc_info=True)
        return None


def hwnd_owns_point(app: AppRef, x: float, y: float) -> bool:
    """Does *app*'s own top-level window sit under the screen point?

    THE confinement check for any pointer-moving gesture, and the Windows
    replacement for ``apps_macos.point_verdict``. It compares HANDLES, not pids,
    and that is the whole point of the function:

    * a pid does not identify an application here. ``ApplicationFrameHost.exe``
      was measured fronting *Settings* and *HP Audio Control* simultaneously, so a
      pid check would pass for a click that lands on a different app than the one
      ``policy.check_app`` authorized — the app-A-authorized/app-B-clicked hole
      this function exists to close;
    * ``WindowFromPoint`` returns the deepest child at the pixel, so the result is
      lifted with ``GA_ROOT`` before comparison. A window's direct pid and its
      root's pid legitimately differ (a Chromium child surface is hosted by
      another process), which is a second reason the pid is not the key.

    Runs inside the DPI awareness scope, and that is load-bearing rather than
    tidy: a physical coordinate interpreted by an unaware thread resolved to a
    DIFFERENT APPLICATION in testing, so a mismatch here does not fail closed —
    it authorizes and clicks the wrong window while both halves agree with each
    other.

    The agent cursor's own window is passed over. It is drawn directly above the
    target, at the very point a click aims at; it is click-through, so a hit test
    should not name it, and if one does, the window beneath it at the point is the
    answer (``root_window_beneath``). Only the window the live overlay child
    reported is passed over, and only while that child's pid owns it
    (:func:`_is_agent_cursor`).

    Fails CLOSED (``False``) on a zero handle, a mismatched root, a window that is
    not live, or any error. Refusing a legitimate click costs the model one
    clear refusal; permitting a mis-aimed one is an irreversible action in an app
    the operator never authorized.
    """
    if not app.window_id:
        return False
    try:
        with windows_ffi.dpi_awareness_scope():
            if not windows_ffi.window_is_live(app.window_id):
                return False
            root = windows_ffi.root_window_at_point(x, y)
            if root and _is_agent_cursor(int(root)):
                root = windows_ffi.root_window_beneath(int(root), x, y)
            if not root:
                # The point belongs to nobody we can name, so we cannot prove it
                # belongs to the authorized window.
                return False
            return int(root) == int(app.window_id)
    except Exception:
        logger.debug("point ownership check failed", exc_info=True)
        return False


def point_in_owned_popup(app: AppRef, x: float, y: float) -> bool:
    """Is the window under the point a popup (a menu, a drop-down) *app*'s window owns?

    Chooses the WORDING of a refusal only, never whether to refuse:
    :func:`hwnd_owns_point` still refuses such a point, because ``GA_ROOT`` stops at
    the popup. Telling the model "another window is on top" there is false and sends
    it looking for a window that does not exist. A native menu's window has no owner, so
    its thread's menu owner is asked instead (``windows_ffi.window_menu_owner``). Nor has
    a drop-down control's list, so its thread's active window is asked
    (``windows_ffi.window_thread_active``).
    ``False`` on any error, so a failed lookup keeps the existing wording.
    """
    if not app.window_id:
        return False
    try:
        with windows_ffi.dpi_awareness_scope():
            root = windows_ffi.root_window_at_point(x, y)
            if root and _is_agent_cursor(int(root)):
                root = windows_ffi.root_window_beneath(int(root), x, y)
            if not root or int(root) == int(app.window_id):
                return False
            window_class = windows_ffi.window_class(root)
            if window_class == windows_ffi.MENU_WINDOW_CLASS:
                opener = int(windows_ffi.window_menu_owner(root))
            elif window_class == windows_ffi.DROPDOWN_LIST_WINDOW_CLASS:
                opener = int(windows_ffi.window_thread_active(root))
            elif int(windows_ffi.window_root_owner(root)) == int(app.window_id):
                return True
            else:
                opener = int(root)
            if not opener or opener == int(app.window_id):
                return bool(opener)
            # A dialog may stand between: it opened the popup, or it is *app*'s window.
            return windows_ffi.window_is_owned_by(opener, app.window_id)
    except Exception:
        logger.debug("owned popup lookup failed", exc_info=True)
        return False


def _is_agent_cursor(hwnd: int) -> bool:
    """Whether *hwnd* is the agent cursor's window, owned by its live child.

    The handle alone is not enough: once the child is gone, Windows may give the same
    handle to another app's window, which must be seen again.
    """
    own = overlay.overlay_window()
    if own is None:
        return False
    pid, handle = own
    return hwnd == handle and windows_ffi.window_pid(hwnd) == pid


__all__ = [
    "find_parked_window_for",
    "find_window_for",
    "hwnd_owns_point",
    "point_in_owned_popup",
    "list_apps",
    "list_windows",
    "resolve_app",
    "window_bounds",
]
