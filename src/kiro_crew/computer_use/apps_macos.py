"""Application discovery and OS-resolved identity, from the window list ONLY.

Two jobs, and the second is security-critical:

1. :func:`list_apps` / :func:`resolve_app` answer "which applications have a
   visible window, and which pid owns the one the agent named".
2. :func:`resolve_identity` produces the **OS-resolved** bundle id and display
   name that ``computer_use/gate.py`` queries governance on. The gate never
   queries the agent-supplied ``app`` string: if it did, an allow-listed
   ``com.apple.finder`` could be satisfied by a model claiming "finder" while the
   automation actually drove something else. Everything here answers "what did we
   really touch", not "what were we asked for".

It also owns :func:`is_frontmost`, the one question here the window list cannot
answer: the active app is not always the owner of the front window.

**Never a process-name search.** Not ``pgrep``, not ``ps``, not a name scan of
any kind — the string does not appear in this module and a test asserts that.
The reason is a reproduced failure, not a style preference: ``pgrep -n "Google
Chrome"`` returned 47492, a short-lived helper process that answered
``kAXErrorCannotComplete`` to every accessibility read and then exited, while the
real browser was 637. Slack's helper 1614 likewise shadowed the real 942. The pid
that owns a visible, layer-0 window is the one whose accessibility tree is
populated, so the CoreGraphics window list is the only source of truth.

Bundle-id resolution is a **live finding that contradicts the obvious design.**
Neither source you would reach for first works:

* the window-list dictionary carries **no bundle-id key at all** (verified: the
  dict is exactly ``{Alpha, Bounds, IsOnscreen, Layer, MemoryUsage, Name, Number,
  OwnerName, OwnerPID, SharingState, StoreType}``);
* ``AXBundleIdentifier`` on the application element returns
  ``kAXErrorAttributeUnsupported`` (-25205) for **every** app on this macOS —
  Chrome, Slack, Notes, Obsidian, Outlook, System Settings, all of them. It is
  not an Electron quirk and not a permissions artifact.

So the bundle id comes from ``proc_pidpath`` plus the enclosing bundle's
``Info.plist`` — one syscall and one small plist read, measured under 1ms per pid,
verified correct for all eight apps on screen (``com.google.Chrome``,
``com.tinyspeck.slackmacgap``, ``md.obsidian``, ``com.apple.Notes``,
``com.apple.systempreferences``, …). An unbundled binary yields ``""`` and the
process name carries the identity instead; the gate treats a fully unresolved
identity as a DENY, which is the correct posture for a target we cannot name.
"""

from __future__ import annotations

import logging
import os
import plistlib
import threading
import time
from dataclasses import dataclass, replace

from kiro_crew.computer_use import enable_state, floors, macos_ffi, policy

# The real-pointer confinement verdict has its own module; this stays its import path.
from kiro_crew.computer_use.point_guard_macos import (
    PointVerdict,
    on_screen_windows,
    point_verdict,
    sharing_indicator_ids,
    window_above_target,
)
from kiro_crew.computer_use.types import (
    ERR_APP_NOT_FOUND,
    TOOL_LIST_APPS,
    TOOL_LIST_WINDOWS,
    AppRef,
    ComputerUseError,
    WindowRef,
)
from kiro_crew.computer_use.window_pin import (
    ERR_WINDOW_NOT_FOUND,
)

logger = logging.getLogger(__name__)

# Info.plist keys, in the order :func:`_bundle_metadata` prefers them for a
# display name. ``CFBundleName`` before ``CFBundleDisplayName`` because the former
# is the short canonical name ("Chrome") users and governance patterns type, while
# the latter is often a marketing string.
PLIST_BUNDLE_ID_KEY = "CFBundleIdentifier"
PLIST_BUNDLE_NAME_KEYS: tuple[str, ...] = ("CFBundleName", "CFBundleDisplayName")
BUNDLE_SUFFIX = ".app"
BUNDLE_INFO_RELPATH = os.path.join("Contents", "Info.plist")

# Largest Info.plist we will parse. A bundle's Info.plist is a few KB; anything
# far larger is either not what we think it is or a resource-exhaustion attempt
# through a hand-crafted bundle, and the identity is not worth an unbounded read.
MAX_INFO_PLIST_BYTES = 512 * 1024

# Identity cache. A pid's bundle identity cannot change while the process lives,
# so caching it turns a per-action plist read into a dict hit. The TTL bounds pid
# reuse: a recycled pid belonging to a different program must not inherit the
# previous occupant's identity, since that identity is what governance is queried
# on. 60s is far shorter than any realistic reuse window on macOS (pids advance
# monotonically through a large space) while still covering a whole turn.
IDENTITY_CACHE_TTL_SECS = 60.0
MAX_CACHED_IDENTITIES = 64

# The application attribute that says whether an app is the active one.
AX_FRONTMOST = "AXFrontmost"
#: A modal-panel window narrower or shorter than this, in points, is not a dialog a
#: person could read: AppKit's helper surfaces on that layer are a few points across.
MIN_MODAL_PANEL_EDGE = 40.0


@dataclass(frozen=True)
class AppIdentity:
    """The OS-resolved identity of one process.

    ``bundle_id`` is the stable OS identity and ``display_name`` is the
    human-facing one. ``policy.check_app`` matches them SEPARATELY (never
    pipe-joined against one pattern), because an app's display name is
    attacker-chooseable and must not be able to satisfy a bundle-id rule.

    ``executable`` is kept for diagnostics: when both identifiers come back empty
    it is the only thing that can tell an operator what the sidecar was looking
    at.
    """

    bundle_id: str = ""
    display_name: str = ""
    executable: str = ""

    @property
    def resolved(self) -> bool:
        """True when at least one governable identifier is known.

        The gate refuses a call with no identity at all: under a deny-mode
        ``apps`` ruleset an empty item matches no pattern and would therefore
        PERMIT, so governance cannot bound a target it cannot name.
        """
        return bool(self.bundle_id or self.display_name)


_identity_cache: dict[int, tuple[float, AppIdentity]] = {}
_identity_lock = threading.Lock()


def list_apps() -> tuple[AppRef, ...]:
    """Applications with at least one on-screen, layer-0 window.

    One :class:`AppRef` per application (not per window), keyed by pid: an app
    with six windows is one entry.

    **The window we keep is the frontmost one that has a TITLE**, not simply the
    first layer-0 entry. Window-list order is CoreGraphics' front-to-back z-order,
    so "first" is usually right — but verified live on Notes, the frontmost layer-0
    window was an untitled ``AXDialog`` exposing 3 accessibility nodes, sitting in
    front of the real 103-node document window. Taking it verbatim would make
    ``computer_get_state`` on Notes return a near-empty tree while the app clearly
    had content, with nothing in the result explaining why. An untitled window is
    still kept when the app has no titled one at all (a splash screen, a bare
    alert) — the app is genuinely showing that.

    The window-sharing indicator macOS lists as a small layer-0 window of a captured
    app goes after every other window (``point_guard_macos.sharing_indicator_ids``):
    its tree holds one control, not the app's content.

    Non-zero layers are dropped: menu bars, the Dock, tooltips, notification
    banners and window shadows all live there, they are not addressable
    application windows, and their owning pid is frequently a system agent whose
    tree is empty. The agent cursor's own window is layer 0 too, and is never
    listed (see ``point_guard_macos.on_screen_windows``).

    **One exception: an app-modal dialog** (:func:`_is_modal_panel`). While an app
    runs an alert or an open panel modally, that window sits on the modal-panel
    layer and the app's other windows take no input, so it is the app's window and
    is kept first, ahead of the titled ones. It counts only for a pid that also owns
    a layer-0 window, which keeps out a modal panel another process draws for the
    app (the open and save panel service of a sandboxed app) and an app that shows
    nothing else. Element actions reach it through its accessibility window, and no
    gesture at a point does: :func:`window_bounds` reports it no rect, which
    :func:`is_modal_dialog` explains in the refusal, and :func:`point_verdict` awards a
    point only to a layer-0 window. The layer holds only while the app is frontmost:
    with the app in the background AppKit shows the dialog as an untitled layer-0
    window, which the titled-first order ranks behind the app's titled window.
    """
    windows = on_screen_windows()
    indicators = sharing_indicator_ids(windows)
    with_normal = {w.pid for w in windows if w.layer == macos_ffi.CG_WINDOW_LAYER_NORMAL}
    modal_ids: set[int] = set()
    by_pid: dict[int, list[AppRef]] = {}
    for info in windows:
        if info.layer != macos_ffi.CG_WINDOW_LAYER_NORMAL:
            if not (info.pid in with_normal and _is_modal_panel(info)):
                continue
            modal_ids.add(info.window_id)
        if info.pid <= 0 or not info.owner_name:
            continue
        by_pid.setdefault(info.pid, []).append(
            AppRef(
                # The window list's owner name is the process name; the bundle's
                # CFBundleName is usually the nicer one ("Chrome" vs "Google
                # Chrome"), but the process name is what the operator sees in
                # Activity Monitor and what the denylist's name substrings match, so
                # it stays authoritative for ``name``.
                name=info.owner_name,
                pid=info.pid,
                window_id=info.window_id,
                window_title=info.title,
            )
        )
    bot_name = enable_state.dashboard_bot_name()
    apps: list[AppRef] = []
    for pid, refs in by_pid.items():
        # A modal panel first, then titled windows, each group still front to back,
        # and the sharing indicator after every other window. A window whose TITLE
        # trips the denylist then stands for the whole process
        # (``floors.representative_window``): input is delivered per pid
        # (``CGEventPostToPid``), so if ANY window of this process is our own
        # dashboard the whole process must refuse, and a second Chrome window
        # hosting it must not slip past the title rule. A denied title is never
        # empty, and every window is still handed over, so the ordering cannot
        # hide one; the indicator going last only changes the fallback.
        ordered = sorted(
            refs,
            key=lambda ref: (
                ref.window_id not in modal_ids,
                ref.window_id in indicators,
                not ref.window_title,
            ),
        )
        chosen = floors.representative_window(ordered, bot_name=bot_name) or ordered[0]
        apps.append(replace(chosen, bundle_id=resolve_identity(pid).bundle_id))
    return tuple(apps)


def _is_modal_panel(info: "macos_ffi.WindowInfo") -> bool:
    """True for a window on the modal-panel layer that a person can see and read.

    Drawn (an alpha read and above 0) and at least :data:`MIN_MODAL_PANEL_EDGE` on
    each edge. An entry whose alpha or bounds cannot be read is not one.
    """
    if info.layer != macos_ffi.CG_WINDOW_LAYER_MODAL_PANEL:
        return False
    if info.alpha is None or info.alpha <= 0 or info.bounds is None:
        return False
    _left, _top, width, height = info.bounds
    return width >= MIN_MODAL_PANEL_EDGE and height >= MIN_MODAL_PANEL_EDGE


def resolve_app(query: str) -> AppRef:
    """Resolve *query* (process name, bundle id, or a fragment) to one app.

    Raises :class:`ComputerUseError` when nothing matches, naming
    ``computer_list_apps`` so the model's next move is obvious.

    Match order, most specific first, so a precise query is never captured by a
    loose one:

    1. exact bundle id;
    2. exact process name (case-insensitive);
    3. bundle-id substring;
    4. process-name substring.

    Within a tier the frontmost window wins (window-list order). The tiers matter
    for a real ambiguity: a query of ``"notes"`` should reach ``com.apple.Notes``
    rather than an app whose window title happens to contain the word.
    """
    needle = (query or "").strip().lower()
    if not needle:
        raise ComputerUseError(ERR_APP_NOT_FOUND.format(query=query, tool=TOOL_LIST_APPS))
    apps = list_apps()

    for app in apps:
        if app.bundle_id and app.bundle_id.lower() == needle:
            return app
    for app in apps:
        if app.name and app.name.lower() == needle:
            return app
    for app in apps:
        if app.bundle_id and needle in app.bundle_id.lower():
            return app
    for app in apps:
        if app.name and needle in app.name.lower():
            return app
    raise ComputerUseError(ERR_APP_NOT_FOUND.format(query=query, tool=TOOL_LIST_APPS))


def _windows_of(pid: int) -> "list[macos_ffi.WindowInfo]":
    """Every on-screen window *pid* owns that :func:`list_apps` picks from, front to back.

    The window list and the filter :func:`list_apps` applies before it collapses an
    app to one window: the layer-0 windows, and an app-modal dialog
    (:func:`_is_modal_panel`) of a pid that also owns one, first, as it is above them
    and the app's other windows take no input while it shows.
    """
    if pid <= 0:
        return []
    own = [info for info in on_screen_windows() if info.pid == pid]
    normal = [info for info in own if info.layer == macos_ffi.CG_WINDOW_LAYER_NORMAL]
    if not normal:
        return []
    return [info for info in own if _is_modal_panel(info)] + normal


def list_windows(app: AppRef) -> "tuple[WindowRef, ...]":
    """The on-screen windows of *app*'s process, front to back.

    An app-modal dialog first, then every layer-0 window, titled or not and however
    small: a helper window in front of an app's main window can be 66x20, and a
    legitimate dialog can be as small.
    Choosing among them is the caller's job, which is why this returns them all with
    their size rather than guessing which one is "real".
    """
    return tuple(
        WindowRef(window_id=info.window_id, title=info.title, bounds=info.bounds)
        for info in _windows_of(app.pid)
    )


def resolve_window(app: AppRef, window_id: int) -> AppRef:
    """*app*, narrowed to the window *window_id* names.

    Raises :class:`ComputerUseError` naming ``computer_list_windows`` when the id is
    not a live window of *app*'s process: closed, never existed, or recycled by
    another process (CoreGraphics reuses window numbers, so the pid is part of the
    check, not just the id).

    **A denied title anywhere in the process still wins.** Input on macOS is
    delivered per pid, so if any window of this process is Kiro Crew's own
    dashboard the whole process must refuse — the rule :func:`list_apps` already
    follows when it collapses an app. Selecting an innocuous sibling must not be a
    way around it, so the denied window is returned instead and the dispatcher's
    target policy refuses it.
    """
    windows = _windows_of(app.pid)
    # Read once for the whole check. A renamed dashboard ("Settings — Atlas - Google
    # Chrome") trips only the bot-name rule, so a title tested without it would pass.
    bot_name = enable_state.dashboard_bot_name()
    for info in windows:
        if policy.title_is_denied(info.title, bot_name):
            return replace(app, window_id=info.window_id, window_title=info.title)
    for info in windows:
        if info.window_id == int(window_id):
            return replace(
                app, window_id=info.window_id, window_title=info.title, pinned_window=True
            )
    raise ComputerUseError(
        ERR_WINDOW_NOT_FOUND.format(window_id=window_id, app=app.name, tool=TOOL_LIST_WINDOWS)
    )


def resolve_identity(pid: int) -> AppIdentity:
    """The OS-resolved identity of *pid*. Never raises.

    This is the function ``gate.require_computer_use`` is fed from, so it must
    answer "what is this process, according to the OS" and nothing else — no
    agent-supplied string reaches it.

    Resolution path and why it is not the obvious one:

    * ``AXBundleIdentifier`` is **not** consulted. Verified to return
      ``kAXErrorAttributeUnsupported`` for every application on this macOS, so a
      code path built on it would resolve nothing while looking correct.
    * The window-list dictionary carries no bundle-id key either.
    * So: ``proc_pidpath(pid)`` gives the absolute executable path, the nearest
      enclosing ``*.app`` directory gives the bundle, and its ``Info.plist``
      gives ``CFBundleIdentifier`` + ``CFBundleName``. Verified correct for every
      app on screen, sub-millisecond per pid.

    Returns an empty-but-``resolved``-False identity for an unbundled binary or a
    dead pid. That is deliberately NOT patched up with a guess: the gate denies an
    unidentifiable target, which is the right answer, and inventing an identity
    would create a governable name the operator never approved.
    """
    if pid <= 0:
        return AppIdentity()
    now = time.monotonic()
    with _identity_lock:
        cached = _identity_cache.get(pid)
        if cached is not None and now - cached[0] <= IDENTITY_CACHE_TTL_SECS:
            return cached[1]

    identity = _resolve_identity_uncached(pid)

    with _identity_lock:
        # Evict expired entries opportunistically, then bound the map. Only a
        # handful of apps are in play per turn; the cap exists so a long-lived
        # sidecar cannot accumulate an entry per pid it ever saw.
        for key, (stamp, _) in list(_identity_cache.items()):
            if now - stamp > IDENTITY_CACHE_TTL_SECS:
                _identity_cache.pop(key, None)
        while len(_identity_cache) >= MAX_CACHED_IDENTITIES:
            _identity_cache.pop(next(iter(_identity_cache)), None)
        _identity_cache[pid] = (now, identity)
    return identity


def reset_identity_cache() -> None:
    """Drop the identity cache (driver close, tests)."""
    with _identity_lock:
        _identity_cache.clear()


def identity_for(app: AppRef) -> AppIdentity:
    """Identity for an already-resolved :class:`AppRef`.

    Re-resolves from the pid rather than trusting the ``AppRef``'s own fields:
    the ref may have been built from a cached snapshot, and the gate must be fed
    a freshly observed identity. Falls back to the ref's process name for
    ``display_name`` so an unbundled app is still governable by name.
    """
    identity = resolve_identity(app.pid)
    if identity.display_name or not app.name:
        return identity
    return AppIdentity(
        bundle_id=identity.bundle_id,
        display_name=app.name,
        executable=identity.executable,
    )


def _resolve_identity_uncached(pid: int) -> AppIdentity:
    """Do the real resolution work for one pid. Never raises."""
    try:
        executable = macos_ffi.executable_path(pid)
    except Exception:
        # A dead pid, a sandbox refusal, or an FFI problem: identity unknown is a
        # valid answer here and the gate handles it (by denying).
        logger.debug("proc_pidpath failed for pid %s", pid, exc_info=True)
        return AppIdentity()
    if not executable:
        return AppIdentity()
    bundle_id, bundle_name = _bundle_metadata(executable)
    return AppIdentity(bundle_id=bundle_id, display_name=bundle_name, executable=executable)


def _bundle_metadata(executable: str) -> tuple[str, str]:
    """``(bundle_id, display_name)`` from the bundle enclosing *executable*.

    Walks UP from the executable looking for the nearest ``*.app`` directory,
    because the binary always sits at ``Foo.app/Contents/MacOS/Foo`` and a helper
    can be nested deeper still. Returns ``("", "")`` for a plain binary.
    """
    bundle = _enclosing_bundle(executable)
    if not bundle:
        return "", ""
    return bundle_identity_at(bundle)


def read_bundle_plist(bundle: str) -> dict:
    """*bundle*'s parsed ``Info.plist``, or ``{}``. Never raises.

    The bundle-path entry point to :func:`_read_info_plist`, so a caller holding a
    ``.app`` path does not have to know the ``Contents/Info.plist`` layout — and, more
    to the point, cannot accidentally reach the plist through a plain ``open`` that skips
    the hardened, size-capped, ``O_NOFOLLOW`` read this one performs.

    Exists because :mod:`launch_macos` needs ``CFBundleExecutable`` from a bundle that is
    not running yet, to decide whether the binary it is about to launch sits in a
    directory this user could rewrite.
    """
    return _read_info_plist(os.path.join(bundle, BUNDLE_INFO_RELPATH))


def bundle_identity_at(bundle: str) -> tuple[str, str]:
    """``(bundle_id, display_name)`` read from *bundle*'s own ``Info.plist``.

    The bundle-path entry point, where :func:`_bundle_metadata` is the executable-path
    one. Shared so the identity of an application about to be LAUNCHED
    (:func:`launch_macos.target_identity`, which has the bundle and no pid) is read the
    same way as that of one already running — including the hardened, size-capped,
    ``O_NOFOLLOW`` read. A pre-spawn policy check is only meaningful if it sees the
    string the post-launch check will see, and two readers would be two chances to
    disagree.

    Returns ``("", "")`` for anything unreadable or not a bundle. Never raises.
    """
    info = read_bundle_plist(bundle)
    if not info:
        return "", ""
    bundle_id = info.get(PLIST_BUNDLE_ID_KEY)
    bundle_id = bundle_id.strip() if isinstance(bundle_id, str) else ""
    display = ""
    for key in PLIST_BUNDLE_NAME_KEYS:
        value = info.get(key)
        if isinstance(value, str) and value.strip():
            display = value.strip()
            break
    return bundle_id, display


def bundle_of(pid: int) -> str:
    """The ``.app`` directory *pid* runs from, read now and never cached, or ``""``.

    For a caller that needs the bundle's own files rather than the identity the gate
    reads: :mod:`menu_bar_macos` asks whether the app ships the Electron framework and
    which bundle id its ``Info.plist`` names. ``""`` for a plain binary, a dead pid or
    any exception. Never raises.
    """
    try:
        executable = macos_ffi.executable_path(int(pid))
    except Exception:
        logger.debug("proc_pidpath failed for pid %s", pid, exc_info=True)
        return ""
    return _enclosing_bundle(executable) if executable else ""


def _enclosing_bundle(executable: str) -> str:
    """The nearest ancestor directory ending in ``.app``, or ``""``.

    Bounded by the path's own depth: the loop terminates when ``dirname`` stops
    changing, so a malformed or relative path cannot spin. ``proc_pidpath`` reports an
    absolute path, and :func:`os.path.dirname` keeps its spelling, so a ``/`` path stays
    one on any host.
    """
    current = executable
    while True:
        parent = os.path.dirname(current)
        if parent == current:
            return ""
        current = parent
        if current.endswith(BUNDLE_SUFFIX):
            return current


def _read_info_plist(path: str) -> dict:
    """Parse a bundle ``Info.plist``, or return ``{}``. Never raises.

    Size-capped and fully defensive. This reads a file path derived from a
    process the AGENT chose to target, so it must tolerate a hand-crafted bundle
    with a malformed, enormous, or hostile plist — and the consequence of failing
    is only "identity unknown", which the gate already handles by denying.

    ``plistlib`` is stdlib and parses both the binary and XML formats macOS uses.

    Read through ``hooks.safe_read_prefix``, which is the repo's hardened path for
    any read of an agent-influenced location: it canonicalizes with ``realpath``,
    re-checks the RESOLVED target against ``is_sensitive_path``, and opens with
    ``O_NOFOLLOW``.

    All three matter here. The path comes from the OS (the target process's
    executable, walked up to its ``.app`` ancestor) rather than from the agent, but
    the agent DOES choose which process to target — and therefore can arrange the
    bundle. So a bundle planted under a protected directory (``~/.ssh/evil.app``)
    must not have its ``Info.plist`` read, and — the part an earlier revision got
    wrong — checking the path and then opening it separately is check-then-open: a
    final-component symlink swapped in between would read a protected file on a path
    that never consulted the floor. ``O_NOFOLLOW`` on the canonical path is what
    closes that window.

    The floor is about the file being opened, not about who computed the string, and
    the cost of honouring it is only "identity unknown" for a bundle in a place no
    application belongs — which the gate already handles by denying.
    """
    try:
        from kiro_crew.hooks import safe_read_prefix
    except ImportError:
        # Not an unreadable plist: without the hardened reader EVERY bundle id
        # resolves empty, so every bundle-id rule stops matching. Still return {}
        # (the gate denies an unidentified target), but say why above DEBUG.
        logger.warning(
            "cannot read any app bundle identity: the hardened file reader "
            "(kiro_crew.hooks) failed to import, so every bundle id resolves empty",
            exc_info=True,
        )
        return {}
    try:
        # Through ``safe_read_prefix``, not a bare ``open``. A bare
        # check-then-open (``is_sensitive_path`` then a separate open) is a
        # TOCTOU hole: the agent chooses which process to target, so it can also
        # arrange the bundle, and a final-component symlink swapped between the
        # check and the open would read a protected file's bytes on a path that
        # never touched the hardened gate. The helper canonicalizes with
        # ``realpath``, re-checks the RESOLVED target, and opens with
        # ``O_NOFOLLOW`` — the TOCTOU defence required for any read of an
        # agent-influenced path.
        #
        # Reading ``MAX_INFO_PLIST_BYTES + 1`` rather than the cap: the extra byte is
        # what distinguishes "exactly at the limit" from "larger than the limit"
        # without a second ``getsize`` call, and the size check has to be on the bytes
        # actually READ rather than on a stat of a path that may not still be the same
        # file — the same race, one step further along.
        raw = safe_read_prefix(path, MAX_INFO_PLIST_BYTES + 1)
        if raw is None:
            logger.debug("refusing to read an Info.plist on the sensitive-path floor")
            return {}
        if len(raw) > MAX_INFO_PLIST_BYTES:
            logger.debug("Info.plist too large to parse: %s", path)
            return {}
        parsed = plistlib.loads(raw)
    except Exception:
        logger.debug("Info.plist unreadable: %s", path, exc_info=True)
        return {}
    return parsed if isinstance(parsed, dict) else {}


def window_bounds(window_id: int, pid: int) -> "tuple[float, float, float, float] | None":
    """Screen rect of *window_id*, or ``None`` if it is gone, not owned by *pid*, or
    not a layer-0 window.

    ``(left, top, width, height)`` in the package's top-left convention. Needed by
    ``sky_click``, which routes by a WINDOW-LOCAL point and therefore has to convert
    the caller's screen coordinate — the window server ignores the screen point on
    that path and reads the local one.

    The *pid* is verified rather than trusted: window ids are recycled, so a stale
    id can name a different app's window, and sky_click's whole purpose is clicking
    something the operator cannot see (a mis-aimed click there is invisible).
    Returns ``None`` on any error so the caller refuses rather than guessing a rect.

    Layer 0 only, the rule :func:`point_verdict` applies to the ``global`` path: an
    app-modal dialog that :func:`list_apps` hands over is reached by element actions,
    and no pointer path addresses it by its window id.
    """
    try:
        for info in macos_ffi.window_list():
            if info.window_id != int(window_id):
                continue
            if (
                info.pid != int(pid)
                or info.bounds is None
                or info.layer != macos_ffi.CG_WINDOW_LAYER_NORMAL
            ):
                return None
            return info.bounds
    except Exception:
        logger.debug("window_bounds lookup failed for %s", window_id, exc_info=True)
    return None


def is_modal_dialog(window_id: int, pid: int) -> bool:
    """Is *window_id* an app-modal dialog of *pid*, by the rule :func:`list_apps` admits one?

    The question :func:`window_bounds` leaves open when it answers ``None``, so a coordinate
    gesture on the dialog is refused with the element route named, rather than as a
    window that is gone. ``False`` for a window that is gone, owned by another pid or on
    another layer, and on any error. Never raises.
    """
    try:
        for info in macos_ffi.window_list():
            if info.window_id == int(window_id):
                return info.pid == int(pid) and _is_modal_panel(info)
    except Exception:
        logger.debug("modal dialog lookup failed for %s", window_id, exc_info=True)
    return False


def is_frontmost(pid: int) -> "bool | None":
    """Is *pid* the active app, the one the operator's keystrokes go to?

    The one frontmost probe in the package. The keyboard verbs ask it whether their
    focus write took the operator's own focus, the Cmd shortcut caveat asks whether
    macOS will route the shortcut, and ``sky_click`` asks whether the target already
    has focus. One probe means the three can never disagree in one reply.

    Read from the app's own ``AXFrontmost``, a public Accessibility answer that needs
    no AppKit. Never from the window order: the owner of the front normal window is
    not the active app when the active app shows no normal window (the desktop was
    clicked, so Finder is active) or when its front window belongs to another process
    (a sandboxed open panel).

    ``None`` when the answer cannot be read: any AX error (a busy app past the
    messaging timeout answers ``kAXErrorCannotComplete``), a missing or non-boolean
    value, or an exception. It is never folded into either answer, because the safe
    side differs per reader: ``sky_click`` must not flip the focus of an app that may
    be in front, the keyboard verbs must not deny a focus take that may have happened,
    and the Cmd caveat must not claim a shortcut was routed.

    ``None`` too while this process does not hold the Accessibility grant: the
    application element is then ``macos_ffi.AX_NOT_GRANTED``, which sends nothing and
    answers the read ``kAXErrorAPIDisabled``, as macOS would.
    """
    try:
        with macos_ffi.ax_application(int(pid)) as app_elem:
            return macos_ffi.ax_bool_opt(app_elem, AX_FRONTMOST)
    except Exception:
        logger.debug("frontmost probe failed", exc_info=True)
    return None


def pinned_window_is_front(pid: int, window_id: int) -> bool:
    """Is *window_id* the front-most normal-layer window of *pid*?

    ``CGEventPostToPid`` keyboard events reach the application, which hands them to
    its key window, the front-most of its own windows. A keystroke aimed at a pinned
    background window therefore lands in that front sibling, which may be a window
    the operator's title patterns deny. Fails closed: an error, or no normal-layer
    window of *pid*, answers ``False``.
    """
    try:
        for info in macos_ffi.window_list():
            if info.pid == pid and info.layer == macos_ffi.CG_WINDOW_LAYER_NORMAL:
                return info.window_id == window_id
        return False
    except Exception:
        logger.debug("pinned window front check failed; refusing", exc_info=True)
        return False


__all__ = [
    "AppIdentity",
    "IDENTITY_CACHE_TTL_SECS",
    "MAX_INFO_PLIST_BYTES",
    "PointVerdict",
    "bundle_identity_at",
    "bundle_of",
    "identity_for",
    "is_frontmost",
    "is_modal_dialog",
    "list_apps",
    "list_windows",
    "on_screen_windows",
    "pinned_window_is_front",
    "point_verdict",
    "read_bundle_plist",
    "reset_identity_cache",
    "resolve_app",
    "resolve_identity",
    "resolve_window",
    "sharing_indicator_ids",
    "window_above_target",
]
