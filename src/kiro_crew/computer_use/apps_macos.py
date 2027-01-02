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

import contextvars
import logging
import os
import plistlib
import threading
import time
from dataclasses import dataclass, replace
from typing import Callable, Iterable, NamedTuple, TypeVar

from kiro_crew.computer_use import enable_state, floors, macos_ffi, other_space_macos, policy

# The real-pointer confinement verdict has its own module; this stays its import path.
from kiro_crew.computer_use.point_guard_macos import (
    PointVerdict,
    no_other_app_at,
    on_screen_windows,
    point_verdict,
    sharing_indicator_ids,
    window_above_target,
)
from kiro_crew.computer_use.types import (
    ERR_APP_NOT_FOUND,
    ERR_APP_REFUSED,
    ERR_APP_REFUSED_OFF_SCREEN,
    ERR_APP_SILENT,
    OFF_HIDDEN,
    TOOL_LIST_APPS,
    AppRef,
    ComputerUseError,
    LaunchIdentity,
    PolicyConfig,
)
from kiro_crew.computer_use.work_interval_macos import working

logger = logging.getLogger(__name__)

# Info.plist keys, in the order :func:`_bundle_metadata` prefers them for a
# display name. ``CFBundleName`` before ``CFBundleDisplayName`` because the former
# is the short canonical name ("Chrome") users and governance patterns type, while
# the latter is often a marketing string.
PLIST_BUNDLE_ID_KEY = "CFBundleIdentifier"
PLIST_BUNDLE_NAME_KEYS: tuple[str, ...] = ("CFBundleName", "CFBundleDisplayName")
BUNDLE_SUFFIX = ".app"
# The copy that Chrome makes of itself at each start, with its program file linked into it:
# ``proc_pidpath`` then gives the running program by either name, and the two hold the same
# ``Info.plist``. So this one kind of ``.bundle`` is the application (:func:`_app_bundle`).
APP_COPY_SUFFIX = ".app.bundle"
# A program can live in a bundle that is not an application: the administrator sign-in
# prompt is drawn by ``SecurityAgent.bundle/Contents/MacOS/SecurityAgent``, with no
# ``.app`` above it. Its id is read for the deny paths only (:func:`_program_bundle_id`).
PROGRAM_BUNDLE_SUFFIX = ".bundle"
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
#: How long all apps on other Spaces together get to say which windows they hand out. A
#: working one takes a few milliseconds.
ASK_SECS = 1.0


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


_T = TypeVar("_T")

_identity_cache: dict[int, tuple[float, AppIdentity]] = {}
_identity_lock = threading.Lock()


class Listing(NamedTuple):
    """The open applications, by what computer use may do with them."""

    apps: "tuple[AppRef, ...]"
    #: On another Space, and it did not say in time which windows it has there.
    silent: "tuple[AppRef, ...]"
    #: On another Space only, each window with a refused title. Named to nobody, and kept so
    #: that a request for one is not met by an app whose name contains its own.
    refused: "tuple[AppRef, ...]"


def list_apps() -> tuple[AppRef, ...]:
    """The applications of :func:`listing` that can be used."""
    return listing().apps


def listing() -> Listing:
    """Applications with at least one layer-0 window on the screen or on another Space.

    **An app is represented by its windows on the screen, and by one on another Space only
    when it has none there** (``AppRef.other_space``), after every app that has. One with a
    denied title there is left out by itself, and the app's other windows stay usable:
    ``other_space_macos.has_keys`` keeps keys out of it. Of several there
    the row is the one that accessibility hands out (:func:`_handed_out`), so that the list,
    the setup check and :func:`resolve_app` mean the same window. Its title there counts too:
    the window list has none without the Screen Recording grant, and it leaves out the middle
    of a long one.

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

    **One exception: an app-modal dialog** (:func:`is_modal_panel`). While an app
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

    **A hidden app and one whose window is minimized come last** (``AppRef.off_screen``,
    :mod:`window_state_macos`), an app with another window to show for itself not among them.
    """
    from kiro_crew.computer_use import window_state_macos  # it reads identities here

    seen = _unasked()
    parked = window_state_macos.parked({app.pid for app in seen.apps})
    drawn = _asked(seen)
    return drawn._replace(apps=(*drawn.apps, *parked.apps))


class _Unasked(NamedTuple):
    """The apps as the window list has them, before any of them is asked for its windows."""

    apps: "tuple[AppRef, ...]"
    #: Those with no window but ones whose title is denied.
    refused: "tuple[AppRef, ...]"
    #: The windows on another Space that may be used.
    elsewhere: "tuple[macos_ffi.WindowInfo, ...]"
    cfg: PolicyConfig
    #: The processes that have a window with a denied title there.
    denied: "frozenset[int]"


@working()
def _unasked() -> _Unasked:
    windows = on_screen_windows()
    indicators = sharing_indicator_ids(windows)
    cfg = enable_state.load_policy_config()
    everything = other_space_macos.windows()
    elsewhere = tuple(w for w in everything if not policy.title_is_refused(w.title, cfg))
    elsewhere_ids = {w.window_id for w in elsewhere}
    windows += elsewhere
    with_normal = {w.pid for w in windows if w.layer == macos_ffi.CG_WINDOW_LAYER_NORMAL}
    modal_ids: set[int] = set()
    by_pid: dict[int, list[AppRef]] = {}
    for info in windows:
        if info.layer != macos_ffi.CG_WINDOW_LAYER_NORMAL:
            if not (info.pid in with_normal and is_modal_panel(info)):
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
                other_space=info.window_id in elsewhere_ids,
            )
        )
    apps: list[AppRef] = []
    refused = [
        AppRef(name=w.owner_name, pid=w.pid, bundle_id=resolve_identity(w.pid).bundle_id)
        for w in everything
        if w.owner_name and w.pid not in by_pid
    ]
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
                ref.other_space,
                not ref.window_title,
            ),
        )
        chosen = floors.representative_window(ordered, bot_name=cfg.bot_name) or ordered[0]
        apps.append(identified(chosen))
    denied = frozenset(w.pid for w in everything if policy.title_is_refused(w.title, cfg))
    return _Unasked(tuple(apps), tuple(refused), elsewhere, cfg, denied)


def _asked(seen: _Unasked) -> Listing:
    """:func:`listing` for the apps of *seen*: those on another Space are asked, all at once."""
    apps, _, elsewhere, cfg, denied = seen
    silent: list[AppRef] = []
    refused = list(seen.refused)
    answers = _answers([a for a in apps if a.other_space and may_be_asked(a, cfg)], elsewhere)
    kept: list[AppRef] = []
    for app in apps:
        if app.pid in answers:
            handed = answers[app.pid]
            if handed is None:
                silent.append(app)
                continue
            app = _handed_out(app, elsewhere, handed)
            # Without a title it can be a part, such as a popover, of one that is refused.
            unknown = not app.window_title and app.pid in denied
            if unknown or policy.title_is_refused(app.window_title, cfg):
                refused.append(app)
                continue
        kept.append(app)
    # An app the person can see comes before one elsewhere that matches a request as well.
    kept.sort(key=lambda app: app.other_space)
    return Listing(tuple(kept), tuple(silent), tuple(refused))


def identified(app: AppRef) -> AppRef:
    """*app* with the ids the target policy judges it by, as macOS has them for its pid."""
    identity = resolve_identity(app.pid)
    return replace(
        app,
        bundle_id=identity.bundle_id,
        program_bundle_id=_program_bundle_id(identity.executable),
    )


def has_dock_icon(pid: int) -> bool:
    """Is *pid* an application of its own, and no agent or helper? Never raises."""
    bundle = bundle_of(pid)
    if not bundle or _app_bundle(bundle):
        return False  # inside another app: one of its helpers
    info = read_bundle_plist(bundle)
    return bool(info) and not any(
        str(info.get(key, "")).lower() in ("1", "true", "yes")
        for key in ("LSUIElement", "LSBackgroundOnly")
    )


def is_modal_panel(info: "macos_ffi.WindowInfo") -> bool:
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

    An app that runs without a window comes after those with one, but its full name comes
    before a part of another app's. Reading one says that it has no window. The name of one
    window of an app that runs (:mod:`window_name_macos`) comes between the two as well, and
    is never a part of another app's name, so nothing stands in for a window that was closed.
    """
    needle = (query or "").strip().lower()
    if not needle:
        raise ComputerUseError(ERR_APP_NOT_FOUND.format(query=query, tool=TOOL_LIST_APPS))
    from kiro_crew.computer_use import window_name_macos, window_state_macos

    window_state_macos.await_put_back()
    seen = _unasked()
    # Ranked together: a request for one that cannot be used is not met by an app whose name
    # only contains its own.
    drawn = (*seen.apps, *seen.refused)
    matched = _exact(seen.apps, needle)
    parked = bare = window_state_macos.Found()
    if not matched:
        # A hidden app can take seconds to answer, so only one that can be meant is asked.
        owner = window_name_macos.app_part(query)

        def meant(app: AppRef) -> bool:
            return bool(_near((app,), needle)) or window_name_macos.is_app(app, owner)

        parked = window_state_macos.parked({app.pid for app in seen.apps}, meant)
        known = (*drawn, *parked.apps, *parked.refused)
        bare = window_state_macos.without_window({app.pid for app in known}, meant)
        without = (*bare.apps, *bare.refused)
        matched = _exact(known, needle) or _exact(without, needle)
        if not matched:
            named = window_name_macos.resolve(query, (*seen.apps, *parked.apps), (*known, *without))
            if named is not None:
                return named
            matched = _near(known, needle) or _near(without, needle)
    # No answer changes a name, so only the matches are asked, and none of them when one is on
    # the screen: an app that hangs elsewhere delays nobody else.
    pids = {app.pid for app in matched}
    apps = tuple(app for app in seen.apps if app.pid in pids)
    here = next((app for app in apps if not app.other_space), None)
    if here is not None:
        return here
    found = _asked(
        seen._replace(apps=apps, refused=tuple(app for app in seen.refused if app.pid in pids))
    )
    if found.apps:
        app = found.apps[0]
        asks = app.other_space and may_be_asked(app, seen.cfg)
        hidden = asks and window_state_macos.is_hidden(app.pid)
        if hidden is None:
            raise ComputerUseError(ERR_APP_SILENT.format(app=app.name))
        return replace(app, off_screen=OFF_HIDDEN) if hidden else app
    unseen = next((app for app in (*parked.apps, *bare.apps) if app.pid in pids), None)
    if unseen is not None:
        return unseen
    if found.silent:
        raise ComputerUseError(ERR_APP_SILENT.format(app=found.silent[0].name))
    off = next((app for app in (*parked.refused, *bare.refused) if app.pid in pids), None)
    if off is not None:
        raise ComputerUseError(ERR_APP_REFUSED_OFF_SCREEN.format(app=off.name))
    if found.refused:
        raise ComputerUseError(ERR_APP_REFUSED.format(app=found.refused[0].name))
    raise ComputerUseError(ERR_APP_NOT_FOUND.format(query=query, tool=TOOL_LIST_APPS))


def _exact(apps: "tuple[AppRef, ...]", needle: str) -> "list[AppRef]":
    return [app for app in apps if app.bundle_id.lower() == needle] or [
        app for app in apps if app.name.lower() == needle
    ]


def _near(apps: "tuple[AppRef, ...]", needle: str) -> "list[AppRef]":
    return [app for app in apps if needle in app.bundle_id.lower()] or [
        app for app in apps if needle in app.name.lower()
    ]


def may_be_asked(app: AppRef, cfg: PolicyConfig) -> bool:
    """Does the target policy allow *app*, so that its process may be asked for its windows?

    A name on the allow-list is enough here; the dispatcher verifies whose name it is.
    """
    return policy.check_app(app, cfg, verify_anchor=lambda _app: None) is None


def _answers(
    apps: "list[AppRef]", listed: "tuple[macos_ffi.WindowInfo, ...]"
) -> "dict[int, tuple[tuple[int, str], ...] | None]":
    """What accessibility hands out for each of *apps*, by pid; ``None`` for no answer in time.

    All are asked at once and share :data:`ASK_SECS`, so apps that hang do not add up, and one
    that hangs does not use up the time of the others. Each has a copy of the caller's context:
    macOS shows its Accessibility question only for the first request of a process, and the
    click that may cause it (``macos_ffi.ax_setup_click``) is known by the context.
    """

    def ask(app: AppRef) -> "tuple[tuple[int, str], ...] | None":
        ids = tuple(w.window_id for w in listed if w.pid == app.pid)
        return other_space_macos.handed_out(app.pid, ids)

    return ask_at_once(apps, ask)


def ask_at_once(
    apps: "Iterable[AppRef]", ask: "Callable[[AppRef], _T | None]"
) -> "dict[int, _T | None]":
    """What *ask* answers for each of *apps*, by pid: see :func:`_answers`."""
    by_pid = {app.pid: app for app in apps}
    found: "dict[int, _T | None]" = {}

    def keep(pid: int) -> None:
        found[pid] = ask(by_pid[pid])

    asked = {
        pid: threading.Thread(
            target=contextvars.copy_context().run,
            args=(keep, pid),
            name="computer-use-ask-windows",
            daemon=True,
        )
        for pid in by_pid
    }
    for thread in asked.values():
        thread.start()
    ends = time.monotonic() + ASK_SECS
    for thread in asked.values():
        thread.join(max(0.0, ends - time.monotonic()))
    return {pid: found.get(pid) for pid in asked}


def _handed_out(
    app: AppRef,
    listed: "tuple[macos_ffi.WindowInfo, ...]",
    handed: "tuple[tuple[int, str], ...]",
) -> AppRef:
    """*app* with the window *handed* names and the title the app gives it now.

    The title in the window list is used only when the app gives none, and not when it is
    shortened there, since what that leaves out is not known.
    """
    if handed:
        window_id, title = handed[-1]
        titles = {w.window_id: w.title for w in listed if w.pid == app.pid}
        app = replace(app, window_id=window_id, window_title=title or titles[window_id])
        if title:
            return app
    return replace(app, window_title="") if other_space_macos.ELIDED in app.window_title else app


def is_launched(who: LaunchIdentity, name: str, bundle_id: str) -> bool:
    """Is the running app *name*, *bundle_id* the one that a launch resolved to *who*?

    By the bundle id where both have one: the name of a bundle's folder can be translated,
    or changed by its user, while the process keeps its own. By the name otherwise.
    """
    if who.key and bundle_id:
        return who.key.casefold() == bundle_id.casefold()
    wanted = who.display.strip().casefold()
    return bool(wanted) and wanted in (name.casefold(), bundle_id.casefold())


def launched_is_front(who: LaunchIdentity) -> bool:
    """Is *who* already the app in front? Asked before a launch, when there is no window.

    The process is the system-wide ``AXFocusedApplication``, confirmed by
    :func:`is_frontmost`. ``False`` also when either cannot be read, so that a launch
    whose app then reads as in front is still reported.
    """
    try:
        with (
            macos_ffi.ax_system_wide() as everything,
            macos_ffi.ax_owned_attr(everything, "AXFocusedApplication") as (app, _err),
        ):
            pid = macos_ffi.ax_pid(app)
    except Exception:
        logger.debug("the focused application could not be read", exc_info=True)
        return False
    if not pid:
        return False
    identity = resolve_identity(pid)
    return is_launched(who, identity.display_name, identity.bundle_id) and is_frontmost(pid) is True


def runs_unusable(who: LaunchIdentity) -> bool:
    """Does *who* run with a window on another Space, or with a hidden or minimized one? For a
    launch that found none to drive: that tells an app whose windows may not be driven from one
    that has none."""
    from kiro_crew.computer_use import window_state_macos

    if any(
        is_launched(who, w.owner_name, resolve_identity(w.pid).bundle_id)
        for w in other_space_macos.windows()
    ):
        return True
    found = window_state_macos.parked((), lambda app: is_launched(who, app.name, app.bundle_id))
    return bool(found.refused)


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
      enclosing application directory (:func:`_app_bundle`) gives the bundle, and
      its ``Info.plist`` gives ``CFBundleIdentifier`` + ``CFBundleName``. Verified
      correct for every app on screen, sub-millisecond per pid.

    Returns an empty-but-``resolved``-False identity for an unbundled binary or a
    dead pid. That is deliberately NOT patched up with a guess: the gate denies an
    unidentifiable target, which is the right answer, and inventing an identity
    would create a governable name the operator never approved.

    An answer with no id is kept only for a program whose path is in no app. For any other
    a read may have failed, and one failed read must not hold a deny by id off until the
    cache forgets it.
    """
    if pid <= 0:
        return AppIdentity()
    now = time.monotonic()
    with _identity_lock:
        cached = _identity_cache.get(pid)
        if cached is not None and now - cached[0] <= IDENTITY_CACHE_TTL_SECS:
            return cached[1]

    identity = _resolve_identity_uncached(pid)
    if not identity.bundle_id and (not identity.executable or _app_bundle(identity.executable)):
        return identity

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

    Walks UP from the executable looking for the nearest application directory,
    because the binary always sits at ``Foo.app/Contents/MacOS/Foo`` and a helper
    can be nested deeper still. Returns ``("", "")`` for a plain binary.
    """
    bundle = _app_bundle(executable)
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


def _program_bundle_id(executable: str) -> str:
    """The id of the nearest ``*.bundle`` above *executable* when no application encloses it.

    ``""`` for a program inside an application, and when that nearest bundle's
    ``Info.plist`` gives no id: a bundle further out is not read in its place. Never
    part of the application identity (:func:`resolve_identity`): :func:`list_apps` puts
    it in ``AppRef.program_bundle_id``, which only a deny reads.
    """
    if not executable or _app_bundle(executable):
        return ""
    bundle = _enclosing_bundle(executable, PROGRAM_BUNDLE_SUFFIX)
    return bundle_identity_at(bundle)[0] if bundle else ""


def bundle_of(pid: int) -> str:
    """The application directory *pid* runs from, read now and never cached, or ``""``.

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
    return _app_bundle(executable) if executable else ""


def _app_bundle(path: str) -> str:
    """The application directory that *path* is in, or ``""``: the nearest ``.app`` above it.

    With none above it, the nearest ``.bundle`` if that is an application's copy
    (:data:`APP_COPY_SUFFIX`). A bundle inside the copy is nearer, so a deny still reads its id.
    """
    app = _enclosing_bundle(path, BUNDLE_SUFFIX)
    if app:
        return app
    bundle = _enclosing_bundle(path, PROGRAM_BUNDLE_SUFFIX)
    return bundle if bundle.endswith(APP_COPY_SUFFIX) else ""


def _enclosing_bundle(executable: str, suffix: str) -> str:
    """The nearest ancestor directory ending in *suffix*, or ``""``.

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
        if current.endswith(suffix):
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
    """Screen rect of *window_id*, on the screen or on another Space, or ``None`` if it is
    gone, not owned by *pid*, or not a layer-0 window.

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
    elsewhere = other_space_macos.find(window_id, pid)
    return None if elsewhere is None else elsewhere.bounds


#: What :func:`window_changed` answers for a window that is not as it was.
WINDOW_MOVED = "moved"
WINDOW_REFUSED = "refused"
WINDOW_UNCONFIRMED = "unconfirmed"


def window_changed(
    window_id: int, pid: int, rect: "tuple[float, float, float, float] | None"
) -> str:
    """What keeps a gesture at a point off this window now, or ``""``.

    The last look before every gesture that is aimed at one window (``app_post`` click and
    drag, ``sky_click`` under its lock). The title comes first, since accessibility can wait
    and the window can move meanwhile. After this the caller asks only whether its call may
    still act (``served_call.check``).
    """
    may = other_space_macos.target_may_be_driven(window_id, pid)
    if not may:
        return WINDOW_UNCONFIRMED if may is None else WINDOW_REFUSED
    return "" if window_bounds(window_id, pid) == rect else WINDOW_MOVED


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
                return info.pid == int(pid) and is_modal_panel(info)
    except Exception:
        logger.debug("modal dialog lookup failed for %s", window_id, exc_info=True)
    return False


#: Each pid whose window is borrowed, and how to ask whether it is really in front. Written
#: by ``macos_skylight.key_window`` alone, and kept until the app itself says that it is not
#: in front any more.
borrowed_fronts: "dict[int, Callable[[], bool | None]]" = {}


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

    An app whose window this process has borrowed (``macos_skylight.key_window``) calls
    itself frontmost while another one is, so the window server answers for it instead.
    """
    window_server = borrowed_fronts.get(int(pid))
    return reads_as_frontmost(pid) if window_server is None else window_server()


def holds_the_front(app_elem: object, pid: int) -> "bool | None":
    """:func:`is_frontmost` for a caller that has *pid*'s application element already. Asked in
    a read scope of its own: with no answer to it the window is still read."""
    window_server = borrowed_fronts.get(int(pid))
    if window_server is not None:
        return window_server()
    try:
        with macos_ffi.ax_read_scope():
            return macos_ffi.ax_bool_opt(app_elem, AX_FRONTMOST)
    except Exception:
        logger.debug("frontmost probe failed", exc_info=True)
        return None


def reads_as_frontmost(pid: int) -> "bool | None":
    """What *pid* says of itself, a borrowed window's app included. See :func:`is_frontmost`."""
    try:
        with macos_ffi.ax_application(int(pid)) as app_elem:
            return macos_ffi.ax_bool_opt(app_elem, AX_FRONTMOST)
    except Exception:
        logger.debug("frontmost probe failed", exc_info=True)
    return None


__all__ = [
    "ASK_SECS",
    "AppIdentity",
    "IDENTITY_CACHE_TTL_SECS",
    "Listing",
    "MAX_INFO_PLIST_BYTES",
    "PointVerdict",
    "WINDOW_MOVED",
    "WINDOW_REFUSED",
    "WINDOW_UNCONFIRMED",
    "ask_at_once",
    "bundle_identity_at",
    "bundle_of",
    "has_dock_icon",
    "holds_the_front",
    "identified",
    "identity_for",
    "is_frontmost",
    "is_launched",
    "is_modal_dialog",
    "is_modal_panel",
    "launched_is_front",
    "list_apps",
    "listing",
    "may_be_asked",
    "no_other_app_at",
    "on_screen_windows",
    "point_verdict",
    "read_bundle_plist",
    "reads_as_frontmost",
    "reset_identity_cache",
    "resolve_app",
    "resolve_identity",
    "runs_unusable",
    "sharing_indicator_ids",
    "window_above_target",
    "window_changed",
]
