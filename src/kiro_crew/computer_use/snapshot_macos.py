"""The accessibility walk: one application window into an indexed element list.

Two things here carry real weight.

**The walk is ITERATIVE, with an explicit stack.** Not a style choice. A recursive
walk over a pathological tree raises ``RecursionError``, and Python's recursion
guard is not reliable when the frames in question are interleaved with ctypes
calls into another process's accessibility server — the failure mode there is a C
stack overflow, which is a hard crash rather than an exception. An explicit stack
makes depth a data bound instead of a stack bound.

**``secure`` is derived from BOTH ``AXRole`` and ``AXSubrole``.** A real macOS
password box reports ``AXRole='AXTextField'`` — completely innocuous — with
``AXSubrole='AXSecureTextField'`` and a **readable** ``AXValue``. A role-only
check therefore misses EVERY password field, and three separate protections key
off this one flag: value redaction in the renderer, input refusal in
:mod:`policy`, and whole-window screenshot suppression. Getting it wrong defeats
all three at once, which is why the derivation lives in one function
(:func:`_is_secure`) that a test pins directly.

Electron apps (Slack, VS Code, Obsidian, and Kiro Crew's own desktop app) need
``AXManualAccessibility`` before they expose anything useful, and the symptom has
two shapes — both reproduced live:

* a hard ``kAXErrorCannotComplete`` (-25204) for every attribute read (seen once
  from a cold-started Chrome, which this retry then unlocked);
* a *successful* read that returns a 13-node stub (Obsidian, before the opt-in;
  574 nodes after it).

So the retry triggers on either an error OR an implausibly small tree, which is
the only way to catch the second shape. The small tree counts only for an app whose
bundle carries Electron's framework, so a small native window never waits.

Chromium BROWSERS show a third shape and need a second attribute. On macOS 14+ a
client that merely reads from Chrome gets the browser's own tabs, toolbar and
bookmarks with no page in the tree at all. That window is far above the stub
threshold, so the ``AXManualAccessibility`` retry never runs; the browser opt-in keys
on the missing page root instead and sets ``AXEnhancedUserInterface``, the attribute
Chrome's own ``accessibilitySetValue:forAttribute:`` handles.
"""

from __future__ import annotations

import logging
import math
import os
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Iterator, NamedTuple

from kiro_crew import platform_compat
from kiro_crew.computer_use import (
    apps_macos,
    item_list_macos,
    macos_ffi,
    other_space_macos,
    session_macos,
    stuck_windows,
    walk_stop,
)
from kiro_crew.computer_use.types import (
    AX_CHILD_ATTRIBUTES,
    AX_CHILDREN,
    AX_DESCRIPTION,
    AX_DOCUMENT,
    AX_ENABLED,
    AX_EXPANDED,
    AX_FOCUSED_UI_ELEMENT,
    AX_ROLE,
    AX_ROWS,
    AX_SELECTED,
    AX_SELECTED_TEXT,
    AX_SELECTED_TEXT_RANGE,
    AX_SUBROLE,
    AX_TEXT_ROLES,
    AX_TITLE,
    AX_VALUE,
    AX_VISIBLE_CHILDREN,
    AX_WINDOW,
    AX_WINDOWS,
    ELIDABLE_ROLES,
    MAX_TREE_DEPTH_LIMIT,
    MAX_TREE_NODES_LIMIT,
    ROW_BEARING_ROLES,
    SECURE_SUBROLE,
    TRAIT_EDITABLE,
    TRAIT_EXPANDED,
    TRAIT_SELECTED,
    AppRef,
    ComputerUseError,
    ElementRec,
    ListRows,
    Snapshot,
    SnapshotRequest,
)

logger = logging.getLogger(__name__)

# The window attribute a walk starts from. ``AXWindows`` (all windows) rather than
# ``AXFocusedWindow``: the focused window is often NULL for a background app —
# exactly the case computer use exists for.
WINDOW_ATTRIBUTE = AX_WINDOWS
# ``AXMain``: the app's own notion of its primary window. The tie-breaker when the
# CG window id cannot be correlated.
AX_MAIN = "AXMain"
# How many AX windows are examined while looking for the one the window list
# picked. Bounded so an app with a hundred open windows cannot make the
# correlation scan expensive; the target is almost always in the first few.
MAX_WINDOWS_TO_INSPECT = 16
# Returned by ``_frontmost_window`` in place of an AX error when ``AXWindows``
# listed only the application element itself. Positive, so it can never collide
# with a real ``AXError`` (0 or negative); an EMPTY ``AXWindows`` stays
# ``AX_ERR_SUCCESS`` and keeps the ordinary no-window message.
AX_SELF_REFERENCE_ONLY = 1
# Returned by ``_frontmost_window`` in place of an AX error when the listed windows
# report CoreGraphics ids and none of them is the one the window list named. Positive
# for the same reason as :data:`AX_SELF_REFERENCE_ONLY`.
AX_WINDOW_NOT_LISTED = 2
# The same for a window whose title, read right before its walk, is a refused one.
AX_WINDOW_REFUSED = 3
# The same for one whose title could not be read, so that nobody knows.
AX_WINDOW_UNCONFIRMED = 4
# U+2026, the character CoreGraphics uses when it elides a long window title.
TITLE_ELLIPSIS = "…"
# Shortest title prefix trusted to identify a window. Below this a match is more
# likely to be coincidence than identity, and the ``AXMain`` fallback is better
# than a confident mismatch.
MIN_TITLE_STEM_LEN = 8

# A tree this small from an Electron app with a visible window is its "accessibility
# not yet enabled" signature, not a genuinely simple window: Obsidian reported 13
# nodes before the opt-in and 574 after. Only an app that may be Electron
# (:func:`_may_be_electron`) takes it for one, so a small native window (a bare alert)
# never waits for it.
ELECTRON_STUB_NODE_THRESHOLD = 24
# Where every Electron app carries its runtime, relative to its bundle's ``Contents``.
ELECTRON_FRAMEWORK_PATH = os.path.join("Frameworks", "Electron Framework.framework")
# After an opt-in wait that ended with the tree still under the threshold and no
# larger than before it, how long before that process's small window waits again.
# Every action walks the window twice (the drift check and the refresh), so without
# it a small Electron window that stays small pays the wait three times per action. The write's return
# code decides nothing, as for the Chromium opt-in: what the polls found does, and a
# timed record lets a renderer that reloads answer a later wait.
ELECTRON_STUB_RETRY_SECS = 60.0
# Process (pid plus start identity) -> the ``time.monotonic()`` after which its small
# window may wait for the opt-in again. A wait that grew the tree records nothing.
_ELECTRON_STUB_RETRY_AT: dict[tuple[int, str | None], float] = {}
# Held while the record is swept and written: two dispatch workers can snapshot two apps
# at once, and a sweep that iterates the record while another write resizes it raises.
# A lookup is one ``get`` and takes no lock.
_ELECTRON_STUB_LOCK = threading.Lock()

# The opt-in that exposes a Chromium browser's page: ``accessibilitySetValue:
# forAttribute:`` in Chrome's ``chrome_browser_application_mac.mm`` handles it.
AX_ENHANCED_USER_INTERFACE = "AXEnhancedUserInterface"
# The role of a page's root. A browser window walked without one shows only the
# browser's own UI.
AX_WEB_AREA = "AXWebArea"
# The page's address, on that root.
AX_URL = "AXURL"
# Browsers whose windows have no ``AXDocument`` and whose web area names the page. Measured
# on Safari. Its selection answers to text markers alone, which also read a password
# field, so it is never asked for.
PAGE_ADDRESS_BUNDLE_IDS = frozenset({"com.apple.Safari", "com.apple.SafariTechnologyPreview"})
# Bundle ids that get the browser opt-in: Google Chrome's channels and Chromium,
# which all build that file. It is a screen-reader-level switch, so other Chromium
# browsers stay off the list until someone checks that they handle it the same way.
CHROMIUM_BROWSER_BUNDLE_IDS = frozenset(
    {
        "com.google.Chrome",
        "com.google.Chrome.beta",
        "com.google.Chrome.dev",
        "com.google.Chrome.canary",
        "org.chromium.Chromium",
    }
)
#: Every browser this package knows by name, whichever of them gets the opt-in.
BROWSER_BUNDLE_IDS = CHROMIUM_BROWSER_BUNDLE_IDS | frozenset(
    {
        "com.apple.Safari",
        "com.apple.SafariTechnologyPreview",
        "com.microsoft.edgemac",
        "org.mozilla.firefox",
    }
)
# Chrome turns page content on only once the attribute has held still for two
# seconds (its ``kTwoSecondDelay`` debounce), so a walk any sooner can only see
# the browser UI again.
CHROMIUM_OPT_IN_DEBOUNCE_SECS = 2.0
# After the debounce, how long each renderer gets to send its tree.
CHROMIUM_OPT_IN_WAIT_SECS = 2.0
CHROMIUM_OPT_IN_POLL_SECS = 0.25
# After an opt-in whose write failed and that never showed a page, how long before
# the next snapshot of that browser tries again. A failed write may be transient, and
# retrying on every snapshot would add the wait to every pre-action fingerprint walk.
CHROMIUM_OPT_IN_RETRY_SECS = 60.0
# Browser process -> the ``time.monotonic()`` after which it may be opted in again.
# An accepted write or a page seen pins it at infinity: Chrome keeps the mode on, so a
# window with no page after that (Task Manager, picture-in-picture) really has none.
# Keyed by pid AND start identity, so a new browser that reuses a recorded pid is a
# new key and gets its own opt-in.
_CHROMIUM_OPT_IN_RETRY_AT: dict[tuple[int, str | None], float] = {}


def _browser_process(pid: int) -> tuple[int, str | None]:
    """The opt-in records' key: *pid* plus its start identity (``None`` if unknown)."""
    return (pid, platform_compat.get_process_start_id(pid))


# Per-node child cap. Bounds one pathological container (a table with 100k rows)
# before the global node budget notices, so a single element cannot make one walk
# materialise a huge Python list of CF pointers.
MAX_CHILDREN_PER_NODE = 512
# Cap on advertised action names read per element. Advisory metadata; a handful is
# the norm and the cap keeps a hostile element from making the walk quadratic.
MAX_ACTIONS_PER_NODE = 16
# AGGREGATE wall-clock budget for one walk, and the reason the node/depth budgets
# are not sufficient on their own: ``AX_MESSAGING_TIMEOUT_SECS`` bounds ONE call on
# one element, and a walk makes ~5 AX calls per node across up to
# ``MAX_TREE_NODES_LIMIT`` nodes. The first call that runs out its timeout ends the
# walk (``macos_ffi.ax_read_scope``), so this deadline bounds the other case: an app
# whose every read answers just inside the timeout. Generous relative to reality (measured: Slack 506 nodes in
# 0.025s, Chrome 1475 in 0.07s — three orders of magnitude of headroom), so a
# healthy app can never hit it; it exists purely to cut a pathological one loose.
# Kept here beside the other walk budgets rather than in ``types.py`` because it
# bounds this walk implementation, not the request schema the MCP layer validates.
MAX_WALK_SECS = 10.0
# How many of a container's later children the walk keeps a row for while it lists an
# earlier child's subtree. The hold rolls forward one child at a time, so a deep first
# subtree (a long sidebar, a table) cannot spend every row and leave the toolbar
# buttons after it with none. Every held child within ``max_depth`` takes a row of its
# own or gives one to a descendant (an elided container always has a child), so a tree
# that fits ``max_nodes`` reads exactly as it would with no hold.
SIBLING_ROWS_HELD = 16

# The attribute naming a control's label element: the static text a form lays out
# beside a field that has no title of its own (``Name:`` before a text field).
AX_TITLE_UI_ELEMENT = "AXTitleUIElement"
#: The grey text an empty field shows, which often is all that names it.
AX_PLACEHOLDER = "AXPlaceholderValue"
#: A field's tooltip, a web page's ``title`` too where a label names the field.
AX_HELP = "AXHelp"
#: The ``id`` a web page gives the field, such as ``user-password``.
AX_DOM_IDENTIFIER = "AXDOMIdentifier"
# The controls a form labels that way. Only these read it, and only when their own
# title is empty, so a walk pays the read per untitled control, not per node.
LABELLED_ROLES: frozenset[str] = frozenset(
    {
        "AXCheckBox",
        "AXColorWell",
        "AXComboBox",
        "AXDateField",
        "AXIncrementor",
        "AXLevelIndicator",
        "AXMenuButton",
        "AXPopUpButton",
        "AXRadioButton",
        "AXSlider",
        "AXTextArea",
        "AXTextField",
    }
)


@dataclass(frozen=True)
class WalkStats:
    """Diagnostics for one walk — visited count and which budget stopped it.

    ``saw_secure`` is deliberately SEPARATE from "a secure record is present in the
    returned elements". Screenshot suppression must not depend on the REPORTING
    budget: a password field sitting past ``max_nodes`` (a login form whose secure
    input is the last child, or any Chromium window — measured at 1431-1475 nodes
    against a 1200 default) would otherwise leave ``has_secure`` False and the
    whole window's pixels would be captured and relayed. Worse, the MCP schema lets
    the model CHOOSE ``max_tree_nodes``, so it could pick a budget that hides the
    field. This flag is set for every node the walk classified, whether or not it
    made the cut.
    """

    visited: int = 0
    truncated: bool = False
    depth_truncated: bool = False
    saw_secure: bool = False
    # The aggregate :data:`MAX_WALK_SECS` deadline stopped this walk. Reported
    # separately from ``truncated`` (which it also sets, because the tree really is
    # incomplete) so a diagnostic can tell "this app is wedged" apart from "the
    # model asked for a small budget".
    time_truncated: bool = False
    # A page root (:data:`AX_WEB_AREA`) was classified somewhere in the window.
    # Like ``saw_secure`` it ignores the reporting budget, so a small
    # ``max_tree_nodes`` cannot make a browser look as if its page were missing.
    saw_web_area: bool = False
    # Why the walk was cut, a ``walk_stop`` code, and for a time cut how many
    # entries were still on the stack: each is a branch of the tree never read.
    stop: str = ""
    pending: int = 0
    # The rows that were read of a list of which no others were, and how many others.
    rows: "ListRows | None" = None
    rows_unread: int = 0


def build_snapshot(app: AppRef, req: SnapshotRequest) -> Snapshot:
    """Walk *app*'s frontmost window into a :class:`Snapshot`.

    Order of operations, and every step is load-bearing:

    1. create the application element, which applies the messaging timeout
       inside :func:`macos_ffi.ax_app_element`, immediately and unconditionally.
       Every element read later gets its own (:func:`macos_ffi.ax_bound`). A timeout
       bounds one accessibility round-trip, NOT this function, which makes
       thousands of them: the first one that fires ends every read in this call
       (:func:`macos_ffi.ax_read_scope`), and :data:`MAX_WALK_SECS` bounds a walk
       whose reads each answer just inside it;
    2. read ``AXWindows``;
    3. on ``-25204`` **or** an implausibly small tree from an app that may be
       Electron, set ``AXManualAccessibility``, poll for up to
       :data:`macos_ffi.ELECTRON_OPT_IN_WAIT_SECS` in
       :data:`macos_ffi.ELECTRON_OPT_IN_POLL_SECS` steps, and retry **once**. A
       small tree whose last wait found nothing skips this for
       :data:`ELECTRON_STUB_RETRY_SECS`;
    4. for a Chromium browser whose walk found no page root, set
       ``AXEnhancedUserInterface``, wait out the browser's debounce, and re-walk
       until the page appears or :data:`CHROMIUM_OPT_IN_WAIT_SECS` runs out;
    5. still nothing usable -> raise :class:`ComputerUseError` naming the RAW AX
       code, because that number is the only thing that makes a support thread
       diagnosable.

    The image is NOT captured here — :mod:`capture_macos` owns that, and the
    caller suppresses it when the tree contains a secure field. Separating them is
    what makes "any secure node -> no pixels at all" enforceable in one place
    rather than as an argument threaded into the walk.

    Every CoreFoundation reference this function creates is released before it
    returns — the application element, the window element, and every element the
    walk touched. ``AXUIElementCreateApplication`` and
    ``AXUIElementCopyAttributeValue`` are both Create-Rule calls, and skipping the
    releases measured at ~400KB of permanent growth per walk.
    """
    # A fresh read decides anew which rows of a list it reads.
    req = replace(req, rows=None)
    shown = other_space_macos.is_shown(app.window_id, app.pid)
    # Monotonic, and before the first read: what the person does during the walk makes it old.
    began = time.monotonic()
    ends = None if req.max_secs is None else began + req.max_secs
    with macos_ffi.ax_read_scope(ends), macos_ffi.ax_application(app.pid) as app_elem:
        if not app_elem:
            raise _no_connection(app)
        in_front = apps_macos.holds_the_front(app_elem, app.pid)

        window, err = _frontmost_window(
            app_elem, window_id=app.window_id, window_title=app.window_title, exact=bool(app.named)
        )
        elements: tuple[ElementRec, ...] = ()
        stats = WalkStats()
        selected_text, selected_from, caret = "", "", None
        # Read ONCE per snapshot, then passed DOWN into the walk. Both answer a
        # question that has one answer for the whole tree, so reading either
        # per-node would add an AX round-trip to every one of up to ~1,400 nodes.
        # The focused element is a +1 reference, hence the context manager.
        with _focused_element(app_elem) as focused:
            bounds = _window_bounds(window)
            try:
                if window is not None:
                    elements, stats, _ = _walk(
                        window, req, window_bounds=bounds, focused=focused, app=app.bundle_id
                    )

                more = _needs_manual_accessibility(app, window, err, stats)
                if req.max_secs is not None:
                    if more or _needs_chromium_web_content(app, window, stats):
                        # A page that is loading is not there yet. To make an app show more
                        # takes seconds, which this read has not.
                        return _unfinished(app)
                elif more:
                    # Zero for the error trigger, so any window its wait finds is growth
                    # and only a stub trigger's wait is recorded.
                    stub_size = stats.visited
                    retried, err, elements, stats = _retry_with_manual_accessibility(
                        app_elem, app, req, err, focused=focused, saw_secure=stats.saw_secure
                    )
                    if retried is not None:
                        _record_stub_wait(app, stub_size, stats)
                    if retried is not window:
                        # The retry selected a different window element; release the
                        # one we are dropping so the +1 from _frontmost_window is not
                        # leaked.
                        macos_ffi.release_all([window] if window is not None else [])
                        window = retried
                    # Re-read even when the SAME element came back: the retry's walk
                    # framed against the bounds IT read, and the reported
                    # ``window_bounds`` has to be the origin those frames are
                    # actually relative to. Electron windows resize as they finish
                    # loading, so this is not hypothetical.
                    bounds = _window_bounds(window)

                if _needs_chromium_web_content(app, window, stats):
                    exposed = _expose_chromium_web_content(
                        app_elem, app, req, focused=focused, saw_secure=stats.saw_secure
                    )
                    if exposed is not None:
                        macos_ffi.release_all([window] if window is not None else [])
                        window, elements, stats = exposed
                        bounds = _window_bounds(window)

                if window is None:
                    raise _no_window(app, err)

                # It can have come to show another tab while it was walked.
                err = _title_error(window)
                if err != macos_ffi.AX_ERR_SUCCESS:
                    raise _no_window(app, err)

                # Of the whole app, so it can be the selection of a window that is off limits.
                if focused is not None and other_space_macos.owner_may_be_read(focused, app):
                    selected_text, caret = _selected_text(focused), _caret(focused, app.window_id)
                    # The element may lie past the walk's budget, so its text is read here.
                    around = _text_around(focused, selected_text)
                    selected_text, selected_from = (
                        ("", "") if around is None else (selected_text, around)
                    )

                snap = Snapshot(
                    app=app,
                    elements=elements,
                    window_title=macos_ffi.ax_str(window, AX_TITLE),
                    captured_at=began,
                    in_front=in_front,
                    truncated=stats.truncated,
                    depth_truncated=stats.depth_truncated,
                    walk_stop=stats.stop,
                    walk_pending=stats.pending,
                    # Independent of the REPORTING budget: ``stats.saw_secure`` covers
                    # every node the walk classified, including those the node budget
                    # dropped and those below ``max_depth``. Without it a password field
                    # past ``max_nodes`` left ``has_secure`` False and the whole
                    # window's pixels were captured — and the model chooses
                    # ``max_tree_nodes`` itself, so it could pick a budget that hid the
                    # field. The ``elements`` term is redundant but kept as a cheap,
                    # obvious local check.
                    has_secure=any(rec.secure for rec in elements) or stats.saw_secure,
                    window_bounds=bounds,
                    selected_text=selected_text,
                    web_page=_holds_page(app, stats),
                    selected_from=selected_from,
                    caret=caret,
                    rows=stats.rows,
                    rows_unread=stats.rows_unread,
                )
                snap = other_space_macos.placed(snap, shown)
                return _unfinished(app) if _out_of_time(req) else snap
            except ComputerUseError:
                if _out_of_time(req):
                    return _unfinished(app)
                raise
            finally:
                macos_ffi.release_all([window] if window is not None else [])


def _out_of_time(req: SnapshotRequest) -> bool:
    """Whether the time *req* gives the read is up, so that its last answers may be none."""
    return req.max_secs is not None and macos_ffi.ax_read_timed_out()


def _unfinished(app: AppRef) -> Snapshot:
    """A read that ran out of its time. Its caller has a whole one and drops this."""
    return Snapshot(app=app, truncated=True, walk_stop=walk_stop.TIME)


def _holds_page(app: AppRef, stats: WalkStats) -> bool:
    """Does *app*'s window show a web page? A browser or an Electron app does without a page
    root in the walk too, since its tree can lack the page that its window shows."""
    known = stats.saw_web_area or app.bundle_id in BROWSER_BUNDLE_IDS
    return known or _may_be_electron(app.pid)


def _title_error(window: object) -> int:
    """Why *window* may not be read, by its title now, or ``AX_ERR_SUCCESS``."""
    may = other_space_macos.may_drive(window)
    if may:
        return macos_ffi.AX_ERR_SUCCESS
    return AX_WINDOW_UNCONFIRMED if may is None else AX_WINDOW_REFUSED


def _permitted(window: object) -> "tuple[object | None, int]":
    """:func:`_frontmost_window`'s answer for the window it chose, by its title now."""
    err = _title_error(window)
    if err != macos_ffi.AX_ERR_SUCCESS:
        macos_ffi.release_all([window])
        return None, err
    return window, err


def _frontmost_window(
    app_elem: object, *, window_id: int = 0, window_title: str = "", exact: bool = False
) -> "tuple[object | None, int]":
    """``(window_element_or_None, ax_error)`` for the window we mean to observe.

    ``ax_error`` is :data:`AX_SELF_REFERENCE_ONLY` when ``AXWindows`` listed only
    the application element itself, so callers can tell that apart from an app
    with no windows (an empty list, ``AX_ERR_SUCCESS``),
    :data:`AX_WINDOW_NOT_LISTED` when the window ids correlate and none is
    *window_id*, and :data:`AX_WINDOW_REFUSED` or :data:`AX_WINDOW_UNCONFIRMED` when the
    title of the chosen window is refused now or cannot be read (:func:`_permitted`). Every walk starts here, so none reads such a window.

    The returned window is a **+1 reference the caller must release**
    (:func:`macos_ffi.ax_retained_elements` retains, because the AX children of a
    ``Copy``-returned array die with the array — using one afterwards would be a
    use-after-free in another process's accessibility client, i.e. a crash).

    **Not simply ``AXWindows[0]``.** ``AXWindows`` and the CoreGraphics window list
    are INDEPENDENTLY ordered, and mixing them up is a silent wrong-observation
    bug: verified live on Notes, ``AXWindows[0]`` was an ``AXDialog`` with an empty
    title exposing 3 nodes while the frontmost CG window — the one
    :mod:`capture_macos` would have photographed — was the real 103-node document
    window at ``AXWindows[1]``. The model would have received a 3-node tree
    alongside a screenshot of a completely different window and had no way to tell.

    Selection order:

    0. a *window_id* that ``AXWindows`` does not hold, when the app's focused or main
       window has it. Many apps list only the windows of the current Space and still
       answer those two with one elsewhere (``other_space_macos.by_attribute``);
    1. the AX window whose ``_AXUIElementGetWindow`` id equals *window_id* — the
       authoritative correlation, since the window id is what the capture uses.
       When a listed window reports an id and none equals *window_id*, NOTHING is
       chosen: the window is closing, minimized, on another Space or past
       :data:`MAX_WINDOWS_TO_INSPECT`, and every rule below would walk another
       window and file its tree under *window_id*'s cache key. A title prefix is
       the worst of them: ``"Untitled"`` is a prefix of ``"Untitled 2"``;
    2. only when no listed window reports an id (the private symbol may be absent
       on a future macOS), a PREFIX match against *window_title*. Prefix, not
       equality: the two namespaces report different
       strings for the same window — verified, CoreGraphics truncates with an
       ellipsis (``'fix(ci): keep GHCR package priv…est #621'``) while AX returns
       the full title plus an app-name suffix (``'… - Google Chrome'``), and
       CoreGraphics said ``'All on My Mac'`` where AX said
       ``'All on My Mac – 6 notes'``. An equality test would never match either;
    3. the window the app itself marks ``AXMain``;
    4. ``AXWindows[0]``, as a last resort.

    With *exact*, for a call that names one window of several, only the id counts.
    """
    listed = macos_ffi.ax_retained_elements(
        app_elem, WINDOW_ATTRIBUTE, limit=MAX_WINDOWS_TO_INSPECT
    )
    # A degraded accessibility server can list the APPLICATION element itself in
    # ``AXWindows``. It is not a window, and the last-resort ``windows[0]`` below
    # would otherwise walk the whole app as one. Drop it before any selection rule
    # sees it.
    windows = _drop_self_references(app_elem, listed)
    if window_id > 0 and window_id not in [macos_ffi.ax_window_id(w) for w in windows]:
        with other_space_macos.by_attribute(app_elem, (window_id,)) as (window, _id):
            if window is not None:
                macos_ffi.release_all(windows)
                return _permitted(macos_ffi.retain(window))
        if other_space_macos.is_elsewhere(window_id):
            # Nothing below may stand in for it: that would be a window the person sees. An
            # app that did not answer keeps its error, which says what helps.
            macos_ffi.release_all(windows)
            _, err = macos_ffi.ax_attr_error(app_elem, WINDOW_ATTRIBUTE)
            return None, err if err != macos_ffi.AX_ERR_SUCCESS else AX_WINDOW_NOT_LISTED
    if listed and not windows:
        return None, AX_SELF_REFERENCE_ONLY
    if not windows:
        # ``ax_retained_elements`` returns [] both for an AX error and for an app
        # with no windows; re-read the error only in that case so the caller can
        # distinguish "-25204, needs the Electron opt-in" from "no windows open".
        _, err = macos_ffi.ax_attr_error(app_elem, WINDOW_ATTRIBUTE)
        return None, err

    try:
        chosen = _select_window(windows, window_id, window_title, exact)
    except macos_ffi.TextTooLong:
        macos_ffi.release_all(windows)
        return None, AX_WINDOW_UNCONFIRMED
    # Release every window we did NOT choose: each came back +1.
    macos_ffi.release_all([w for w in windows if w is not chosen])
    if chosen is None:
        return None, AX_WINDOW_NOT_LISTED
    return _permitted(chosen)


def app_windows(app: AppRef) -> "tuple[AppRef, ...] | None":
    """*app*'s windows on screen, front to back, or ``None`` when they cannot be read.

    For ``window_change``. Which windows exist comes from the app's own ``AXWindows``,
    never from the CoreGraphics list, which keeps naming a closed window for about a
    quarter of a second after the app dropped it (measured 255 ms, longer than the
    settle before the read after an action). Each window is identified by its
    ``_AXUIElementGetWindow`` id, the id the cache key and the capture use. The order
    is CoreGraphics' front to back: a listed window the on-screen list does not show
    (minimized, on another Space) is left out, except the window acted on, which is
    kept last, so only a window that left ``AXWindows`` reads as closed.

    ``None`` on an AX error, a read that timed out, a list as long as
    :data:`MAX_WINDOWS_TO_INSPECT` (a window past it could not be told from a closed
    one), or when no window reports an id. An empty tuple is an app with no window.
    Every element read is released.
    """
    with macos_ffi.ax_read_scope(), macos_ffi.ax_application(app.pid) as app_elem:
        if not app_elem:
            return None
        listed = macos_ffi.ax_retained_elements(
            app_elem, WINDOW_ATTRIBUTE, limit=MAX_WINDOWS_TO_INSPECT
        )
        windows = _drop_self_references(app_elem, listed)
        try:
            found = [(macos_ffi.ax_window_id(w), macos_ffi.ax_str(w, AX_TITLE)) for w in windows]
        finally:
            macos_ffi.release_all(windows)
        if app.window_id not in [wid for wid, _title in found]:
            # Off the screen an app may leave out a window that is still open.
            with other_space_macos.by_attribute(app_elem, (app.window_id,)) as (window, wid):
                if wid:
                    found.append((wid, macos_ffi.ax_str(window, AX_TITLE)))
                elif other_space_macos.is_elsewhere(app.window_id):
                    return None  # open there, and another window has the focus now
        if listed and not windows:
            return None
        if not found:
            # ``ax_retained_elements`` answers [] for an AX error too; only a clean
            # read is an app with no window.
            _, err = macos_ffi.ax_attr_error(app_elem, WINDOW_ATTRIBUTE)
            if err != macos_ffi.AX_ERR_SUCCESS:
                return None
        if macos_ffi.ax_read_timed_out() or len(listed) >= MAX_WINDOWS_TO_INSPECT:
            return None
        if not found:
            return ()
    titles = {wid: title for wid, title in found if wid > 0}
    if not titles:
        return None
    on_screen = [w.window_id for w in macos_ffi.window_list() if w.window_id in titles]
    if app.window_id in titles and app.window_id not in on_screen:
        on_screen.append(app.window_id)
    # The names of windows are ``window_name_macos.with_windows``'s to give.
    return tuple(
        replace(app, window_id=wid, window_title=titles[wid], named="") for wid in on_screen
    )


def _select_window(
    windows: list, window_id: int, window_title: str, exact: bool
) -> "object | None":
    """Pick the window matching *window_id* / *window_title*, or ``None``; see the caller."""
    if window_id > 0:
        ids = [macos_ffi.ax_window_id(window) for window in windows]
        if window_id in ids:
            return windows[ids.index(window_id)]
        if exact or any(ids):
            return None
    stem = _title_stem(window_title)
    if stem:
        for window in windows:
            if macos_ffi.ax_str(window, AX_TITLE).startswith(stem):
                return window
    for window in windows:
        if macos_ffi.ax_bool(window, AX_MAIN, default=False):
            return window
    return windows[0]


def _title_stem(window_title: str) -> str:
    """The leading, un-truncated part of a CoreGraphics window title.

    CoreGraphics elides the middle of a long title with U+2026 (verified:
    ``'fix(ci): keep GHCR package priv…est #621 · kirodotdev/KiroCrew'``), so only
    the text BEFORE the ellipsis is a reliable prefix of the AX title. Returns
    ``""`` for a stem too short to identify a window — a 3-character prefix would
    match the wrong window more often than the right one, and the ``AXMain``
    fallback is better than a confident mismatch.
    """
    stem = (window_title or "").split(TITLE_ELLIPSIS, 1)[0].strip()
    return stem if len(stem) >= MIN_TITLE_STEM_LEN else ""


def _child_attribute_order(role: str) -> tuple[str, ...]:
    """The child collections to read for *role*, in merge order.

    For a :data:`ROW_BEARING_ROLES` container (a table, outline, list or browser)
    the row collections come FIRST. Order decides which children get the low
    element indices, and a model addresses the early ones: putting a spreadsheet's
    rows behind its own header/scrollbar scaffolding buries the content the model
    is actually looking for, and on a truncated walk can drop it entirely.

    Every other role keeps ``AXChildren`` first — that is where its content really
    is, and the alternates are then pure additive coverage.
    """
    if role in ROW_BEARING_ROLES:
        return (AX_ROWS, AX_VISIBLE_CHILDREN, AX_CHILDREN)
    return AX_CHILD_ATTRIBUTES


def _dedup_against(seen: list, found: list) -> list:
    """Entries of *found* not already in *seen*, capped, releasing the rejects.

    Identity comparison via ``CFEqual`` — see ``read_children``. Rejected entries
    are released here rather than returned, because they are +1 references the walk
    owns and nothing downstream will ever see them again.

    Only reached when a node genuinely exposes children in more than one
    collection, which is the uncommon case; the single-collection path skips this
    scan entirely.
    """
    kept: list = []
    for child in found:
        if len(seen) + len(kept) >= MAX_CHILDREN_PER_NODE or any(
            macos_ffi.same_element(child, other) for other in (*seen, *kept)
        ):
            macos_ffi.release_all([child])
            continue
        kept.append(child)
    return kept


def _drop_self_references(parent: object, children: list) -> list:
    """*children* without any entry that IS *parent*, releasing the dropped ones.

    A degraded accessibility server can answer ``AXChildren`` with the element
    itself (measured on macOS 26.5: an ``AXApplication`` listed as its own first
    child). Walking that entry pushes the same element one level deeper on every
    pass, so the walk renders one node repeated to the node budget, reports itself
    truncated, and the fail-closed capture rule then suppresses the screenshot for
    a reason that does not describe the window. The dropped entry is the element
    already being classified, so ``saw_secure`` loses nothing.
    """
    kept: list = []
    for child in children:
        if macos_ffi.same_element(child, parent):
            macos_ffi.release_all([child])
            continue
        kept.append(child)
    return kept


def _window_bounds(
    window: "object | None",
) -> "tuple[float, float, float, float] | None":
    """The window element's own screen rect, or ``None``.

    Read from the AX element rather than correlated back through the CoreGraphics
    window list, for two reasons: it is the SAME source the element frames come
    from (so a subtraction between them cannot mix two coordinate systems that
    disagree by a title-bar height), and it needs no window id — which the
    Electron retry path may not have yet.

    ``None`` is an ordinary answer: some window elements answer ``-25205`` for
    ``AXPosition``. Every frame then reports ``None`` too, which is the correct
    degradation — see :func:`_local_frame`.
    """
    if window is None:
        return None
    return macos_ffi.ax_frame(window)


@contextmanager
def _focused_element(app_elem: object) -> Iterator[object]:
    """Yield the app's ``AXFocusedUIElement`` (+1, released on exit), or ``None``.

    Read off the APPLICATION element, not the system-wide one: the system-wide
    focus follows whatever the operator is actually working in, so using it would
    mark an element of a background app as focused whenever the target app happens
    to be frontmost — and report nothing at all the rest of the time. The
    app-scoped attribute answers "where is this app's caret", which is the question
    the model is asking, and it answers it for a background app too.

    ``None`` when nothing is focused (common — a background app with no key window)
    or when the attribute is unsupported. Callers treat it as "no focus marker".
    """
    ref: object = None
    try:
        with macos_ffi.ax_owned_attr(app_elem, AX_FOCUSED_UI_ELEMENT) as (value, err):
            if err == macos_ffi.AX_ERR_SUCCESS and macos_ffi.cf_is(
                value, macos_ffi.type_ids().ax_element
            ):
                # Retained because ``ax_owned_attr`` releases the value on exit and
                # the walk uses this reference afterwards — without the retain that
                # is a use-after-free in another process's accessibility client.
                # Bounded because its selection is read next.
                ref = macos_ffi.ax_bound(macos_ffi.retain(value))
        yield ref
    finally:
        macos_ffi.release_all([ref] if ref is not None else [])


def _selected_text(focused: object) -> str:
    """The operator's current text selection inside *focused*, or ``""``.

    Worth one AX read per snapshot: a request like "rewrite what I selected" refers to
    it, and no amount of tree walking recovers it.

    **Never read for a secure element.** A selected password is still a password, and a
    secure node discloses only its existence. The check is on the FOCUSED element, not
    the tree's ``has_secure``: a window can hold a password field while the caret sits
    in an ordinary search box.

    Whole, as the app gave it: the renderer takes every credential out of it, clips it at
    ``text_limit`` and puts it on one line, as it does every other text. An element whose
    role does not read, which can be a secure one, gives nothing.
    """
    if not focused:
        return ""
    role = macos_ffi.ax_str(focused, AX_ROLE)
    subrole = macos_ffi.ax_str(focused, AX_SUBROLE)
    if not role or _is_secure(role, subrole):
        return ""
    return macos_ffi.ax_str(focused, AX_SELECTED_TEXT)


def _caret(focused: object, window_id: int) -> "tuple[int, int] | None":
    """:attr:`Snapshot.caret` of *focused*, unless it is secure or in another window."""
    role, subrole = (macos_ffi.ax_str(focused, name) for name in (AX_ROLE, AX_SUBROLE))
    if not role or _is_secure(role, subrole) or macos_ffi._hit_window_id(focused) != window_id:
        return None
    return macos_ffi.ax_range(focused, AX_SELECTED_TEXT_RANGE)


def _text_around(focused: object, selected: str) -> "str | None":
    """The text of *focused* that *selected* lies in, or ``None`` when it is a field's that
    could not be read, so its part is not shown. A web page has none: its rows can tell."""
    around = macos_ffi.ax_str(focused, AX_VALUE) if selected else ""
    if around or not selected:
        return around
    unread = macos_ffi.ax_read_timed_out() or macos_ffi.ax_str(focused, AX_ROLE) in LABELLED_ROLES
    return None if unread else ""


#: The longest selection a desktop request reads. The app hands a selection over whole, so a
#: longer one, a whole log say, is not asked for where the app tells its length.
MAX_SELECTION_UNITS = 50_000
#: The longest text around a selection it reads. A selection in a longer one stays out.
MAX_AROUND_UNITS = 200_000
#: The longest of every other text it reads: titles, labels, a document, an address.
MAX_NAME_UNITS = 4_096


def _names_of(focused: object) -> str:
    """What names the field *focused*, one line each: its title or the label beside it, its
    description, its tooltip, its placeholder and its id on a page. ``""`` for a page, whose title names no field.
    """
    role = macos_ffi.ax_str(focused, AX_ROLE)
    if role == AX_WEB_AREA:
        return ""
    beside = macos_ffi.ax_label_text(focused, AX_TITLE_UI_ELEMENT) if role in LABELLED_ROLES else ""
    names = (AX_TITLE, AX_DESCRIPTION, AX_HELP, AX_PLACEHOLDER, AX_DOM_IDENTIFIER)
    texts = [macos_ffi.ax_str(focused, name) for name in names]
    return "\n".join(text for text in (beside, *texts) if text)


class FrontText(NamedTuple):
    """What a desktop request reads of the front window, each as the app gives it."""

    #: ``None`` for one that is too long, or lies in too long a text.
    selection: "str | None" = ""
    #: The text the selection lies in, and what names its field.
    around: str = ""
    names: str = ""
    document: str = ""
    #: ``None`` for one that is refused, or not known.
    title: "str | None" = ""


def selection_and_document(app: AppRef) -> FrontText:
    """What "this" can mean in *app*: its selected text, the text that lies in, what names that
    field, and its window's ``AXDocument``, or in Safari, whose windows have none, the page's
    address. Then the title that window is judged by (:func:`other_space_macos.title_now`),
    read last.

    Every text is read in a :class:`macos_ffi.TextLimit`. With a title that is refused, or not
    known by now, nothing is given and it is ``None``, and with a label or the
    text around that is too long no selection. No tree is walked, nothing is written, and the
    first read that times out ends the rest (:func:`macos_ffi.ax_read_scope`).
    """
    with (
        macos_ffi.TextLimit(MAX_NAME_UNITS),
        macos_ffi.ax_read_scope(),
        macos_ffi.ax_application(app.pid) as app_elem,
    ):
        if not app_elem:
            return FrontText()
        window, err = _frontmost_window(
            app_elem, window_id=app.window_id, window_title=app.window_title
        )
        if window is None:
            # A title that is refused or not known by now is no missing one.
            unknown = err in (AX_WINDOW_REFUSED, AX_WINDOW_UNCONFIRMED)
            return FrontText(title=None if unknown else "")
        try:
            selection: "str | None" = ""
            around: "str | None" = ""
            names = ""
            page: "str | None" = ""
            safari = app.bundle_id in PAGE_ADDRESS_BUNDLE_IDS
            document = _document(window)
            browser = app.bundle_id in BROWSER_BUNDLE_IDS or document.startswith("http")
            with _focused_element(app_elem) as focused:
                inside = bool(focused) and _is_in_window(focused, window)
                if inside and browser:
                    page = _page_address(focused)
                # Outside a page the focus is the address field, which selects its own text.
                if inside and (page is not None or not browser):
                    selection = _bounded_selection(focused)
                    try:
                        with macos_ffi.TextLimit(MAX_AROUND_UNITS):
                            around = _text_around(focused, selection or "")
                        names = _names_of(focused) if selection else ""
                    except macos_ffi.TextTooLong:
                        selection = None
                title = other_space_macos.title_now(window)
                if title is None:
                    return FrontText(title=None)
                # It can have gone to another tab or file during the reads.
                if _document(window) != document or (page and _page_address(focused) != page):
                    return FrontText(title=title)
            if around is None or (selection and macos_ffi.ax_read_timed_out()):
                selection = around = ""  # what stands around it, or names its field, is not known
            document = document or (page if safari and page else "")
            return FrontText(selection, around, names, document, title)
        except macos_ffi.TextTooLong:
            return FrontText()
        finally:
            macos_ffi.release_all([window])


def _document(window: object) -> str:
    """*window*'s ``AXDocument``, or ``""`` for none and for one too long to go along."""
    try:
        return macos_ffi.ax_str(window, AX_DOCUMENT)
    except macos_ffi.TextTooLong:
        return ""


def _bounded_selection(focused: object) -> "str | None":
    """:func:`_selected_text`, or ``None`` when it is longer than :data:`MAX_SELECTION_UNITS`."""
    units = macos_ffi.ax_range_length(focused, AX_SELECTED_TEXT_RANGE) or 0
    if units > MAX_SELECTION_UNITS:
        return None
    try:
        with macos_ffi.TextLimit(MAX_SELECTION_UNITS):
            return _selected_text(focused)
    except macos_ffi.TextTooLong:
        return None


def _is_in_window(focused: object, window: object) -> bool:
    """Whether *focused* is in *window*: the person can have gone to another window of the
    app since the summon found this one. By the window it names, else by its ancestors."""
    with macos_ffi.ax_owned_attr(focused, AX_WINDOW) as (owner, err):
        if err == macos_ffi.AX_ERR_SUCCESS:
            return macos_ffi.same_element(owner, window)
    owned: list = []
    try:
        while len(owned) < MAX_TREE_DEPTH_LIMIT:
            above = macos_ffi.ax_parent(owned[-1] if owned else focused)
            if not above:
                return False
            owned.append(above)
            if macos_ffi.same_element(above, window):
                return True
        return False
    finally:
        macos_ffi.release_all(owned)


def _page_address(focused: object) -> "str | None":
    """The address of the page *focused* is in: the ``AXURL`` of its outermost web area,
    past those of frames, ``""`` when that one names none, or ``None`` while the focus is
    outside a page. No text is read."""
    address: "str | None" = None
    owned: list = []
    current: object = focused
    try:
        while current and len(owned) < MAX_TREE_DEPTH_LIMIT:
            if macos_ffi.ax_str(current, AX_ROLE) == AX_WEB_AREA:
                try:
                    address = macos_ffi.ax_url(current, AX_URL)
                except macos_ffi.TextTooLong:
                    address = ""
            current = macos_ffi.ax_parent(current)
            if current:
                owned.append(current)
        return address
    finally:
        macos_ffi.release_all(owned)


def _needs_manual_accessibility(
    app: AppRef, window: "object | None", err: int, stats: WalkStats
) -> bool:
    """True when the Electron opt-in should be attempted.

    Two triggers, because the symptom has two shapes:

    * ``window is None`` with ``-25204`` — a hard error on every attribute read,
      seen from a cold-started Chrome;
    * a window that walked to fewer than :data:`ELECTRON_STUB_NODE_THRESHOLD`
      nodes — Obsidian's behaviour, a *successful* read of a 13-node stub. An
      error-only check misses this one entirely, which is how an Electron app ends
      up looking like a working application with no controls.

    A walk its time limit cut is not a stub: the app was too slow to answer, and the
    opt-in's wait and second walk would cost another limit and replace the time cut
    the model is told about with whatever the app answers once it recovers.

    The stub trigger fires only for an app that may be Electron
    (:func:`_may_be_electron`): a small native window has no opt-in to wait for. A
    process whose last stub wait found nothing (:func:`_record_stub_wait`) skips
    the stub trigger until :data:`ELECTRON_STUB_RETRY_SECS` has passed. The error
    trigger always waits: it has no tree to show instead. Neither runs once a read in
    this snapshot timed out (:func:`macos_ffi.ax_read_timed_out`): the app is not
    answering, and the wait would only re-read nothing.
    """
    if macos_ffi.ax_read_timed_out():
        return False
    if window is None:
        if err > macos_ffi.AX_ERR_SUCCESS:
            # A malformed AX server, a window AX does not list, or a refused one: the
            # opt-in cannot fix it.
            return False
        return err == macos_ffi.AX_ERR_CANNOT_COMPLETE or err != macos_ffi.AX_ERR_SUCCESS
    return (
        stats.visited < ELECTRON_STUB_NODE_THRESHOLD
        and not stats.time_truncated
        and time.monotonic() >= _ELECTRON_STUB_RETRY_AT.get(_browser_process(app.pid), 0.0)
        and _may_be_electron(app.pid)
    )


def _may_be_electron(pid: int) -> bool:
    """False when *pid*'s executable is known and its bundle does not carry Electron.

    The executable sits at ``<name>.app/Contents/MacOS/<name>`` and Electron's runtime
    at ``<name>.app/Contents/`` :data:`ELECTRON_FRAMEWORK_PATH`, so one directory check
    names an Electron app by what it is built from. An executable path the OS does not
    give (a process that exited, one this user cannot inspect) is no answer, so that
    app keeps the opt-in it had before this check.
    """
    executable = macos_ffi.executable_path(pid)
    if not executable:
        return True
    contents = os.path.dirname(os.path.dirname(executable))
    return os.path.isdir(os.path.join(contents, ELECTRON_FRAMEWORK_PATH))


def _record_stub_wait(app: AppRef, stub_size: int, stats: WalkStats) -> None:
    """After a stub trigger's wait, skip the next ones if it found nothing.

    Found nothing means the kept walk is no larger than the *stub_size* walk before
    the wait, which was under the threshold. A wait that grew the tree is an app
    still building it, so the next snapshot waits again. Expired entries are dropped
    on each write, so the record holds only processes inside their skip window.
    """
    if stats.visited > stub_size:
        return
    now = time.monotonic()
    process = _browser_process(app.pid)
    with _ELECTRON_STUB_LOCK:
        for key in [key for key, until in _ELECTRON_STUB_RETRY_AT.items() if until <= now]:
            _ELECTRON_STUB_RETRY_AT.pop(key, None)
        _ELECTRON_STUB_RETRY_AT[process] = now + ELECTRON_STUB_RETRY_SECS


def _retry_with_manual_accessibility(
    app_elem: object,
    app: AppRef,
    req: SnapshotRequest,
    previous_err: int,
    *,
    focused: object = None,
    saw_secure: bool = False,
) -> "tuple[object | None, int, tuple[ElementRec, ...], WalkStats]":
    """Set ``AXManualAccessibility``, poll, and re-walk ONCE.

    Bounded on both axes: at most
    ``ELECTRON_OPT_IN_WAIT_SECS / ELECTRON_OPT_IN_POLL_SECS`` polls, and exactly
    one retry — never a loop that could hold a worker thread on an app that will
    never answer. The best result seen across the polls is kept, so a partially
    populated tree is better than nothing if the app is still warming up.

    The returned ``saw_secure`` covers every walk, not only the kept one: a
    password field that a dropped walk saw, or that the caller's walk before the
    retry saw (*saw_secure*), must still suppress the screenshot.

    Failure to SET the attribute is not fatal and not even a warning: a native app
    that has no such attribute answers with an error, which simply means "this was
    not an Electron app" and the original result stands.

    The returned window is a +1 reference the caller releases; every window this
    function looked at and did not return is released here, so a slow-warming app
    that takes all eight polls does not leak seven window references.

    Each candidate window's bounds are re-read for ITS walk rather than inherited
    from the caller: a poll can select a different window (the app finished opening
    its real one), and frames measured against the previous window's origin would be
    offset by the distance between the two — plausible-looking numbers pointing at
    the wrong place.
    """
    set_err = macos_ffi.ax_set_true(app_elem, macos_ffi.AX_MANUAL_ACCESSIBILITY)
    if set_err != macos_ffi.AX_ERR_SUCCESS:
        logger.debug("AXManualAccessibility not settable (AX error %s)", set_err)

    deadline = time.monotonic() + macos_ffi.ELECTRON_OPT_IN_WAIT_SECS
    best_window: "object | None" = None
    best_elements: tuple[ElementRec, ...] = ()
    best_stats = WalkStats()
    err = previous_err
    while True:
        time.sleep(macos_ffi.ELECTRON_OPT_IN_POLL_SECS)
        window, err = _frontmost_window(
            app_elem, window_id=app.window_id, window_title=app.window_title, exact=bool(app.named)
        )
        if window is not None:
            elements, stats, _ = _walk(
                window,
                req,
                window_bounds=_window_bounds(window),
                focused=focused,
                app=app.bundle_id,
            )
            saw_secure = saw_secure or stats.saw_secure
            if stats.visited >= ELECTRON_STUB_NODE_THRESHOLD:
                macos_ffi.release_all([best_window] if best_window is not None else [])
                return (
                    window,
                    macos_ffi.AX_ERR_SUCCESS,
                    elements,
                    replace(stats, saw_secure=saw_secure),
                )
            if stats.visited > best_stats.visited:
                macos_ffi.release_all([best_window] if best_window is not None else [])
                best_window, best_elements, best_stats = window, elements, stats
            else:
                macos_ffi.release_all([window])
        if time.monotonic() >= deadline:
            break
    return best_window, err, best_elements, replace(best_stats, saw_secure=saw_secure)


def _needs_chromium_web_content(app: AppRef, window: "object | None", stats: WalkStats) -> bool:
    """True when a Chromium browser's window walked without its page.

    The browser UI alone is hundreds of nodes, so :func:`_needs_manual_accessibility`
    sees a healthy tree. Only the missing :data:`AX_WEB_AREA` tells the two apart,
    and only for a known browser: a native app has no page root to miss. A walk cut
    short by its time budget may simply not have reached the page, and re-walking an
    app that slow would only cost another budget.
    """
    return (
        window is not None
        and app.bundle_id in CHROMIUM_BROWSER_BUNDLE_IDS
        and time.monotonic() >= _CHROMIUM_OPT_IN_RETRY_AT.get(_browser_process(app.pid), 0.0)
        and not stats.saw_web_area
        and not stats.time_truncated
    )


def _expose_chromium_web_content(
    app_elem: object,
    app: AppRef,
    req: SnapshotRequest,
    *,
    focused: object = None,
    saw_secure: bool = False,
) -> "tuple[object, tuple[ElementRec, ...], WalkStats] | None":
    """Set ``AXEnhancedUserInterface``, then re-walk until the page is in the tree.

    Returns ``(window, elements, stats)`` from the first walk that saw a page root,
    with *window* a +1 reference the caller releases. When the page never appeared it
    returns the last re-walk instead, so a secure field that showed up during the wait
    still reaches ``has_secure`` and suppresses the screenshot; the browser UI is a
    correct answer about that window. ``None`` means no re-walk found the window, and
    the caller keeps the walk it already had.

    The returned ``saw_secure`` covers every walk, not only the returned one: a
    password field that the caller's first walk (*saw_secure*) or an earlier re-walk
    saw must still suppress the screenshot.

    Runs once per browser process when the write is accepted or the page appears
    (:data:`_CHROMIUM_OPT_IN_RETRY_AT`). Chrome keeps the mode on until the attribute
    is set back to false or VoiceOver is toggled, so only the first snapshot of a
    running browser pays the wait; after a VoiceOver toggle the page stays out of the
    tree until the browser restarts. The cost is that the browser keeps building page
    trees for as long as it runs.

    A failed set is not fatal: the attribute is undocumented, so its return code is
    not a reliable signal, and the re-walk is what decides. A failed set that never
    shows a page is retried after :data:`CHROMIUM_OPT_IN_RETRY_SECS`.
    """
    browser = _browser_process(app.pid)
    set_err = macos_ffi.ax_set_true(app_elem, AX_ENHANCED_USER_INTERFACE)
    if set_err == macos_ffi.AX_ERR_SUCCESS:
        _CHROMIUM_OPT_IN_RETRY_AT[browser] = math.inf
    else:
        logger.debug("AXEnhancedUserInterface not settable (AX error %s)", set_err)
        _CHROMIUM_OPT_IN_RETRY_AT[browser] = time.monotonic() + CHROMIUM_OPT_IN_RETRY_SECS

    time.sleep(CHROMIUM_OPT_IN_DEBOUNCE_SECS)
    deadline = time.monotonic() + CHROMIUM_OPT_IN_WAIT_SECS
    latest: "tuple[object, tuple[ElementRec, ...], WalkStats] | None" = None
    while True:
        window, _ = _frontmost_window(
            app_elem, window_id=app.window_id, window_title=app.window_title, exact=bool(app.named)
        )
        if window is not None:
            elements, stats, _ = _walk(
                window,
                req,
                window_bounds=_window_bounds(window),
                focused=focused,
                app=app.bundle_id,
            )
            saw_secure = saw_secure or stats.saw_secure
            if latest is not None:
                macos_ffi.release_all([latest[0]])
            latest = (window, elements, replace(stats, saw_secure=saw_secure))
            if stats.saw_web_area:
                _CHROMIUM_OPT_IN_RETRY_AT[browser] = math.inf
                return latest
        if time.monotonic() >= deadline:
            return latest
        time.sleep(CHROMIUM_OPT_IN_POLL_SECS)


def _walk(
    window: object,
    req: SnapshotRequest,
    *,
    keep_index: "int | None" = None,
    window_bounds: "tuple[float, float, float, float] | None" = None,
    focused: object = None,
    app: str = "",
) -> "tuple[tuple[ElementRec, ...], WalkStats, object | None]":
    """Flatten a window's accessibility subtree into indexed records.

    **The single numbering authority.** Both the snapshot path and the driver's
    element-addressing re-walk call this one function, because two
    implementations of "which node is index 7" that drifted apart would be a
    silent wrong-target bug — the worst class this feature can produce.

    **Iterative** — an explicit ``(element, depth)`` stack, never recursion. A
    recursive walk of a deep tree overflows the C stack from inside a ctypes call
    chain, and that is a process abort rather than a ``RecursionError`` something
    could catch.

    Pre-order with children pushed in reverse, so pop order is left-to-right and
    the indices the model sees match the order the renderer prints them.

    Three budgets, reported separately because they mean different things to a
    model: ``truncated`` says "there is more of this tree", ``depth_truncated``
    says "there is more BELOW what you can see", and ``time_truncated`` says "this
    app was too slow to finish".

    **The time budget is not redundant with the node budget.**
    ``AX_MESSAGING_TIMEOUT_SECS`` bounds ONE accessibility call, not a walk: this
    loop makes ~5 AX calls per node over up to :data:`MAX_TREE_NODES_LIMIT` nodes.
    The first call that runs out its timeout ends the walk: the caller's
    :func:`macos_ffi.ax_read_scope` answers every later read as unreadable, and the
    node being read when it fired is left unrecorded and counted as unread
    (:func:`_unread`), so a half-read row never names a password field as an
    ordinary one. An app whose reads each answer just inside the timeout is bounded
    by the aggregate :data:`MAX_WALK_SECS` deadline checked at the top of the loop.
    Both cuts set ``time_truncated``. The node and depth budgets do not help: they bound work,
    not time.

    That deadline is checked BEFORE the pop, so the ``finally`` drain still owns
    every reference on the stack. Like the ``MAX_TREE_NODES_LIMIT`` cutoff above
    it, stopping early means the unvisited remainder was never classified, so
    ``saw_secure`` covers only what was reached — the same accepted bound as the
    node cutoff, and the reason the deadline is set three orders of magnitude
    above a measured healthy walk.

    **Rows are held for later siblings.** While it lists one child's subtree the walk
    keeps a row for each of that container's next :data:`SIBLING_ROWS_HELD` children,
    so a deep first child cannot spend the whole node budget and leave the controls
    after it unlisted. A node the held rows leave no room for takes the cheap branch
    the full budget does. A table's rows are not held for one another, so each row is
    listed with its cells. The lookup walks the same way, so an index names the same
    element in both.

    Structural containers with no text of their own are ELIDED — they consume
    neither an index nor a rendered line — but their children are still visited at
    the parent's depth. A real Finder tree is mostly ``AXGroup`` scaffolding, and
    spending indices on it both wastes the node budget and makes the numbering the
    model reasons about sparse and confusing.

    *keep_index* additionally returns the live ``AXUIElement`` for that ONE index
    (the addressing path needs it) and ends the walk there, so addressing element 3
    does not walk 1,400 nodes. That element is returned as a **+1 reference the
    caller must release**; every other element the walk touched is released here.

    *window_bounds* is the target window's screen rect. When present, each record's
    geometry is stored WINDOW-RELATIVE; when absent, no frame is stored at all
    rather than a screen-absolute one, because a consumer cannot tell the two apart
    and the two mean different things.

    *focused* is the app's ``AXFocusedUIElement``, read ONCE by the caller — the
    walk only compares pointers against it. Reading it per node would be one extra
    AX round-trip on every node of every walk (~1,400 on Chrome) to answer a
    question with a single answer.

    **Reference ownership is tracked per stack entry.** ``ax_children`` returns +1
    references (they must be retained, because the AX children of a
    ``Copy``-returned array die with the array), so each one is released once the
    walk is done with it — including the entries still on the stack when a budget
    cuts the walk short, which the ``finally`` drains. The root *window* is NOT
    owned here; the caller that obtained it releases it.

    The one path the ``finally`` drain cannot cover is *keep_index*: the addressed
    node's children have already been read (and retained) by the time the index
    matches, and they are never pushed, so they are released explicitly there. That
    is not a cosmetic leak — every mutating action runs an addressing re-walk, so it
    would be a per-action leak of one node's whole child list.
    """
    records: list[ElementRec] = []
    kept: "object | None" = None
    truncated = False
    depth_truncated = False
    time_truncated = False
    full = False
    capped = False
    pending = 0
    saw_secure = False
    saw_web_area = False
    visited = 0

    def read_children(element: object, role: str = "") -> list:
        """Children of *element* across every child collection, deduplicated.

        **``AXChildren`` alone is not the whole tree.** A table, outline or list
        routinely exposes its rows ONLY through ``AXRows`` (and a scrolled list only
        the on-screen ones through ``AXVisibleChildren``), reporting an empty or
        scaffolding-only ``AXChildren``. A children-only walk therefore renders a
        spreadsheet, a Finder list or a mail inbox as an empty container — which the
        model reads as "this app has no content" and answers by guessing
        coordinates. Reading all three and merging is what makes those apps
        addressable at all.

        For a :data:`ROW_BEARING_ROLES` container the alternate collections are read
        FIRST, so the rows take the low indices rather than landing behind the
        container's own scaffolding — the indices a model addresses are the early
        ones.

        **Deduplicated by element IDENTITY** (``CFEqual``, not handle equality): a
        row is commonly present in both ``AXRows`` and ``AXVisibleChildren``, and
        each read mints a distinct reference for it. Comparing addresses would let
        the same row through twice, and a duplicated row is worse than a missing
        one — the model would address index 7 and index 9 believing they are two
        different rows. Duplicates are released immediately so the dedup is not a
        leak.

        Reaching ``MAX_CHILDREN_PER_NODE`` sets ``truncated`` rather than silently
        dropping the tail. A container with more children than the cap would
        otherwise leave ``saw_secure`` reflecting only the first 512 while
        ``truncated`` stayed False — so the walk would report itself COMPLETE and
        non-secure, and ``capture_snapshot_image``'s fail-closed check (which
        refuses to capture a truncated walk) would have nothing to refuse on,
        leaving a password field as child 513 to keep the window's pixels
        capturable.

        ``truncated`` is exactly the right signal: it already means "there is more of
        this tree than you were shown", which is precisely true here, and the capture
        gate already reads it as "unknown ⇒ present".

        The cap bounds the MERGED list, so three collections cannot together exceed
        what one was allowed to — otherwise the memory bound the cap exists for would
        be silently tripled.

        Detected as ``len(children) >= limit`` rather than by asking for the real
        count: the cap exists so one pathological container cannot materialise 100k CF
        pointers, and re-reading the array to count it would reintroduce that cost. A
        node with EXACTLY the cap many children is therefore treated as truncated too
        — a false positive costs one suppressed screenshot, a false negative is the
        disclosure.
        """
        nonlocal truncated, capped
        merged: list = []
        for name in _child_attribute_order(role):
            if len(merged) >= MAX_CHILDREN_PER_NODE:
                # The merged cap is already reached; do not even read the remaining
                # collections. ``truncated`` is set below.
                break
            found = macos_ffi.ax_retained_elements(element, name, limit=MAX_CHILDREN_PER_NODE)
            if not merged:
                # FIRST non-empty collection: nothing to compare against, so the
                # dedup scan is skipped entirely. This is the overwhelmingly common
                # shape — almost every node has children in exactly one collection —
                # and it keeps the pairwise comparison below off the hot path.
                merged = found[:MAX_CHILDREN_PER_NODE]
                macos_ffi.release_all(found[MAX_CHILDREN_PER_NODE:])
                continue
            merged.extend(_dedup_against(merged, found))
        if len(merged) >= MAX_CHILDREN_PER_NODE:
            truncated = True
            capped = True
        return _drop_self_references(element, merged)

    # Rows held for later siblings (:data:`SIBLING_ROWS_HELD`), not yet spent.
    held = 0

    def hold(run: "_Siblings", position: int) -> None:
        """Hold a row for each of *run*'s next children after *position*, while room lasts."""
        nonlocal held
        last = min(run.count - 1, position + SIBLING_ROWS_HELD)
        while run.held_upto < last and len(records) + held < req.max_nodes:
            run.held_upto += 1
            held += 1

    def push(children: list, depth: int, role: str) -> None:
        """Push *children* at *depth* as one sibling group, the first on top.

        The rows for the later ones are held once the first is listed, so the first
        child is never left without a row for its siblings' sake.
        """
        # A table's rows are listed with their cells, so no row is held for a later row.
        run = None if role in ROW_BEARING_ROLES else _Siblings(len(children))
        for position in range(len(children) - 1, -1, -1):
            stack.append((children[position], depth, True, run, position))

    items = item_list_macos.ItemList(app, req.rows)

    # (element, depth, owned, run, position): ``owned`` is False only for the caller's
    # root, and ``run`` is the sibling group the element is child ``position`` of when
    # the walk holds rows for it.
    stack: list[tuple[object, int, bool, "_Siblings | None", int]] = [(window, 0, False, None, 0)]
    # monotonic, never wall clock: a clock adjustment mid-walk must not be able to
    # expire the budget instantly (or postpone it forever).
    deadline = time.monotonic() + MAX_WALK_SECS

    try:
        while stack:
            if time.monotonic() >= deadline or macos_ffi.ax_read_timed_out():
                # Checked before the pop so the ``finally`` drain still owns every
                # queued reference. ``truncated`` is set too: whatever the reason,
                # the tree the model is shown is incomplete and must say so.
                time_truncated = True
                truncated = True
                pending = len(stack)
                break
            element, depth, owned, run, position = stack.pop()
            release_me = owned
            if run is not None:
                if 0 < position <= run.held_upto:
                    held -= 1
                run.held_upto = max(run.held_upto, position)
            try:
                # Classify BEFORE the budget checks. ``saw_secure`` must reflect the
                # whole window, not just the part that fit in the report — see
                # WalkStats. Reading role+subrole is two cheap AX reads; the
                # expensive parts (value, actions, children) still happen only for
                # nodes that make the cut.
                role = macos_ffi.ax_str(element, AX_ROLE)
                subrole = macos_ffi.ax_str(element, AX_SUBROLE)
                secure = _is_secure(role, subrole)
                if secure:
                    saw_secure = True
                if role == AX_WEB_AREA:
                    saw_web_area = True

                if depth > req.max_depth:
                    # Same reasoning as the node-budget branch below, and the same
                    # bug if it is not applied here: a bare ``continue`` stops
                    # DESCENDING, so a secure field below ``max_depth`` is never
                    # classified and ``saw_secure`` stays False — and the model
                    # chooses ``max_tree_depth``, so ``max_tree_depth=1`` would hide
                    # a password field and leave the window's pixels capturable.
                    # Keep walking cheaply (role+subrole only, no record) so the
                    # secure scan still covers the whole window.
                    depth_truncated = True
                    if visited >= MAX_TREE_NODES_LIMIT:
                        continue
                    visited += 1
                    for child in reversed(read_children(element, role)):
                        stack.append((child, depth + 1, True, None, 0))
                    continue
                if len(records) + held >= req.max_nodes:
                    # The REPORT is full, but do not stop walking: keep descending
                    # (cheaply — role+subrole only, no value/actions read and no
                    # record built) so ``saw_secure`` still covers the part of the
                    # window that did not fit. Stopping here is what let a password
                    # field past ``max_nodes`` leave the window's pixels capturable.
                    # Bounded by ``MAX_TREE_NODES_LIMIT`` so a hostile tree cannot
                    # make this scan unbounded.
                    truncated = True
                    full = True
                    if visited >= MAX_TREE_NODES_LIMIT:
                        break
                    visited += 1
                    for child in reversed(read_children(element, role)):
                        stack.append((child, depth + 1, True, None, 0))
                    continue
                visited += 1
                # The lookup walks through here too, so its record carries the
                # same title and the drift check compares like with like.
                title = _title(element, role, secure=secure)
                # A secure field's value is not read AT ALL. Not
                # read-then-redacted: the bytes never enter the process, so no
                # later bug — a debug log, an exception message, a serialization —
                # can leak what was never fetched.
                value, described, number = _NO_TEXT if secure else _first_text(element, role, title)
                actions = (
                    () if secure else macos_ffi.ax_actions(element, limit=MAX_ACTIONS_PER_NODE)
                )

                children = None
                if role in ROW_BEARING_ROLES:
                    children = items.in_view(element, role, f"{subrole}|{title}")
                if children is None:
                    children = read_children(element, role)
                if _is_elidable(role, title, value, actions, children):
                    # Elided: children inherit the parent's depth so the visible
                    # tree does not gain a level of indentation for a node nobody
                    # can see.
                    if run is not None:
                        hold(run, position)
                    push(children, depth, role)
                    continue

                index = len(records)
                records.append(
                    ElementRec(
                        index=index,
                        role=role,
                        subrole=subrole,
                        title=title,
                        value=value,
                        described=described,
                        number=number,
                        actions=actions,
                        depth=depth,
                        secure=secure,
                        # AXEnabled is unsupported on many elements (a window
                        # answers -25205), so absent must read as enabled —
                        # rendering every such node "(disabled)" would be both
                        # wrong and noisy.
                        enabled=macos_ffi.ax_bool(element, AX_ENABLED, default=True),
                        frame=_local_frame(element, window_bounds),
                        traits=_traits(element, secure=secure),
                        # Pointer identity against the ONE focused element the
                        # caller read. ``macos_ffi.same_element`` compares the
                        # underlying CF pointers rather than the Python wrappers,
                        # which are distinct objects for the same element.
                        focused=focused is not None and macos_ffi.same_element(element, focused),
                    )
                )
                if records[-1].toggles and not secure:
                    on, mixed = macos_ffi.ax_switch_opt(element, AX_VALUE)
                    records[-1] = replace(records[-1], on=on, mixed=mixed)
                if macos_ffi.ax_read_timed_out():
                    # A read of this record's own fields timed out: drop the row. A
                    # node whose reads timed out has no children to show, so it is
                    # never elided and always reaches this check.
                    records.pop()
                    pending = _unread(stack, (element, depth, owned, run, position), children)
                    release_me = False
                    time_truncated = truncated = True
                    break
                if keep_index is not None and index == keep_index:
                    # Ownership transfers to the caller; do not release it here.
                    kept = macos_ffi.retain(element) if not owned else element
                    release_me = False
                    # ``children`` was read (and therefore retained, +1 each) BEFORE
                    # the elidable check, so this node's children exist even though
                    # they were never pushed. Draining the stack alone would leak
                    # every one of them — on EVERY mutating action, since each one
                    # runs an addressing re-walk. Release them explicitly.
                    macos_ffi.release_all(children)
                    macos_ffi.release_all(_drain(stack))
                    break
                if run is not None:
                    hold(run, position)
                push(children, depth + 1, role)
            finally:
                if release_me:
                    macos_ffi.release_all([element])
    except item_list_macos.ListChanged:
        # An index from before names nothing here, as when no element is at it.
        truncated = True
    finally:
        # Whatever a break or an exception left behind.
        macos_ffi.release_all(_drain(stack))

    return (
        tuple(records),
        WalkStats(
            visited=visited,
            truncated=truncated or bool(items.unread),
            depth_truncated=depth_truncated,
            saw_secure=saw_secure,
            time_truncated=time_truncated,
            saw_web_area=saw_web_area,
            stop=walk_stop.reason(
                full=full, timed_out=time_truncated, capped=capped, rows=bool(items.unread)
            ),
            pending=pending,
            rows=items.rows,
            rows_unread=items.unread,
        ),
        kept,
    )


class _Siblings:
    """One container's children on the walk's stack, for the rows held for them.

    ``held_upto`` is the last child position a row is held for or already reached; the
    children are popped in position order, so a held row is spent when its child is
    popped.
    """

    __slots__ = ("count", "held_upto")

    def __init__(self, count: int) -> None:
        self.count = count
        self.held_upto = 0


def _unread(
    stack: list, entry: "tuple[object, int, bool, _Siblings | None, int]", children: list
) -> int:
    """Put the node a timeout cut back on *stack* unrecorded; return the unread count.

    The ``finally`` drain then owns it, and its already retained *children* are
    released here, since they were never pushed.
    """
    macos_ffi.release_all(children)
    stack.append(entry)
    return len(stack)


def _drain(stack: list) -> list:
    """Pop every OWNED element off *stack* and return it, emptying the stack."""
    owned = [entry[0] for entry in stack if entry[2]]
    stack.clear()
    return owned


def _no_connection(app: AppRef) -> ComputerUseError:
    """The refusal for an app whose accessibility element could not be created."""
    return ComputerUseError(
        f"could not open an accessibility connection to '{app.name}' (pid {app.pid}); "
        "the process may have exited"
    )


#: A window that came to show something else, for one a tab, after the call named it.
ERR_WINDOW_NOW_REFUSED = (
    "the window of '{app}' now has a title that computer use may not drive, so it was not read. "
    "Ask the user to show another tab or document in it"
)
ERR_WINDOW_UNCONFIRMED = (
    "the title of the '{app}' window could not be read, so it is not known whether computer use "
    "may read it, and it was not read. Try again once the app is idle"
)
#: An app that hands out no window of its own while it is on another Space.
ERR_OTHER_SPACE_UNREADABLE = (
    "'{app}' is open on another desktop, and it gives its window there to nobody, so it can "
    "be neither read nor driven from here. Nothing was done, and nothing on the desktop the "
    "user has now was touched. Ask the user to switch to '{app}' or to move its window to "
    "this desktop"
)


def _no_window(app: AppRef, err: int) -> ComputerUseError:
    """The refusal for a window that could not be read, by why (*err*).

    Shared by the snapshot and the element lookup, so an action on a window that
    closed since the snapshot is refused as a snapshot of it would be. Called inside
    the call's :func:`macos_ffi.ax_read_scope`, so a timeout is named as one.
    """
    if macos_ffi.ax_read_timed_out():
        return ComputerUseError(
            f"'{app.name}' (pid {app.pid}) did not answer accessibility within "
            f"{macos_ffi.AX_MESSAGING_TIMEOUT_SECS:g} seconds, so no window could be "
            "read. Read it again once the app is idle"
        )
    if err == AX_WINDOW_REFUSED:
        return ComputerUseError(ERR_WINDOW_NOW_REFUSED.format(app=app.name))
    if err == AX_WINDOW_UNCONFIRMED:
        return ComputerUseError(ERR_WINDOW_UNCONFIRMED.format(app=app.name))
    if err == AX_WINDOW_NOT_LISTED:
        # Any other window would be filed under this one's cache key.
        if app.other_space and other_space_macos.is_elsewhere(app.window_id):
            return ComputerUseError(ERR_OTHER_SPACE_UNREADABLE.format(app=app.name))
        return ComputerUseError(
            f"the window computer use resolved for '{app.name}' (pid "
            f"{app.pid}) is not among the windows accessibility lists for "
            "it, so it may be closing, minimized or on another Space. "
            "Call computer_list_apps again"
        )
    if err == AX_SELF_REFERENCE_ONLY:
        if session_macos.screen_locked():
            # Measured on macOS 26.7.5: an app started while the screen is locked
            # answers ``AXWindows`` this way, so the lock is the cause and restarting
            # the app would not help. The sentinel is not an AX code, so the sentence
            # carries what was listed in its place.
            return ComputerUseError(
                f"'{app.name}' (pid {app.pid}) exposed no accessible window "
                "(macOS listed the application itself as its only window): "
                f"{session_macos.SCREEN_LOCKED_TEXT}."
            )
        # ``AXWindows`` answered, but every entry was the application
        # element itself: the OS accessibility state is malformed.
        return ComputerUseError(
            f"'{app.name}' (pid {app.pid}) exposed no accessible window: "
            "macOS listed the application itself as its only window, which "
            "means the system accessibility state is malformed. Restarting "
            "the app, or logging out, usually clears it."
        )
    if session_macos.screen_locked():
        # A locked screen hides every app's windows, so the launch hint
        # below would send the agent after a cause that is not there.
        return ComputerUseError(
            f"'{app.name}' (pid {app.pid}) exposed no accessible window "
            f"(AX error {err}): {session_macos.SCREEN_LOCKED_TEXT}."
        )
    if err == macos_ffi.AX_ERR_API_DISABLED:
        # macOS answers this only to a process without the grant, so waiting cannot help.
        return ComputerUseError(
            f"'{app.name}' (pid {app.pid}) exposed no accessible window "
            f"(AX error {err}): the app macOS holds responsible for this process "
            "has no Accessibility permission, so waiting will not help. Turn it on "
            "for that app in System Settings > Privacy & Security > Accessibility. "
            "When macOS holds Kiro Crew's own program responsible, no switch helps: "
            "start Kiro Crew from the desktop app or a terminal you keep open."
        )
    return ComputerUseError(
        f"'{app.name}' (pid {app.pid}) exposed no accessible window "
        f"(AX error {err}). Electron apps may need a moment after launch."
    )


@contextmanager
def resolve_element(
    app: AppRef, rec: ElementRec, budget: "SnapshotRequest | None" = None
) -> Iterator["tuple[object | None, ElementRec | None]"]:
    """Yield ``(live_element, its_record)`` for ``rec.index`` in *app*, or ``(None, None)``.

    ``(None, None)`` means the window was read and no element is at that index. A
    window that cannot be read raises the snapshot's own refusal for it
    (:func:`_no_window`), so the caller's ``run_guarded`` returns that text. A walk
    cut by a read the app did not answer, or ended by :data:`MAX_WALK_SECS` before the
    index, raises ``stuck_windows.not_responding``: it stopped short of the index, or
    left the row there half read, so it says nothing about which element is there, and
    a "no element at that index" would send the model to read again a window it cannot
    read either.

    The driver's addressing primitive, and a context manager so that **no CF
    reference ever escapes this module**. Every reference the re-walk creates — the
    application element, the window, every element visited, and the one addressed —
    is released when the block exits, whatever happens inside it.

    Numbering comes from the SAME :func:`_walk` that produced the snapshot the model
    was shown, not a private copy: two implementations of "which node is index 7"
    that drifted apart would be a silent wrong-target bug.

    **It also walks at the SAME budget**, *budget*, the one the model's snapshot was
    walked at. The walk is depth-first and records nothing below ``max_depth``, so a
    deeper budget gives every node past that depth a record and moves every index
    after it. Index 7 would then name whatever follows the deep branch, and when
    that is a twin of the shown control (a list of identical "Delete" buttons) the
    caller's role, subrole and title check passes and the wrong one is acted on.
    With no *budget*, the lookup walks at :data:`ADDRESSING_REQUEST`.

    The record is yielded alongside the element so the caller can confirm the
    control at that index is still the one the model addressed.
    """
    with macos_ffi.ax_read_scope(), macos_ffi.ax_application(app.pid) as app_elem:
        if not app_elem:
            raise _no_connection(app)
        window, err = _frontmost_window(
            app_elem, window_id=app.window_id, window_title=app.window_title, exact=bool(app.named)
        )
        if window is None:
            raise _no_window(app, err)
        element: "object | None" = None
        try:
            lookup = ADDRESSING_REQUEST if budget is None else budget
            records, stats, element = _walk(window, lookup, keep_index=rec.index)
            found = next((r for r in records if r.index == rec.index), None)
            if macos_ffi.ax_read_timed_out() or (found is None and stats.time_truncated):
                raise stuck_windows.not_responding(app.bundle_id or app.name)
            yield element, found
        finally:
            macos_ffi.release_all([element] if element is not None else [])
            macos_ffi.release_all([window])


# Budgets for an addressing re-walk whose caller has no cached budget: the widest
# node/depth caps the MCP schemas allow, so the index is at least reachable. Its
# numbering matches the model's only when no node ahead of the index sat deeper than
# the model's depth. ``_walk``'s ``keep_index`` ends the walk as soon as that index is
# recorded, and no image is captured, because this walk exists to locate one element.
ADDRESSING_REQUEST = SnapshotRequest(
    max_nodes=MAX_TREE_NODES_LIMIT,
    max_depth=MAX_TREE_DEPTH_LIMIT,
    want_image=False,
)


def _is_secure(role: str, subrole: str) -> bool:
    """THE security-critical predicate: is this element a secure text field?

    Checks **both** attributes against :data:`SECURE_SUBROLE`. A live probe of a
    real macOS password box reported::

        AXRole    = 'AXTextField'          <- innocuous
        AXSubrole = 'AXSecureTextField'    <- the only reliable signal
        AXValue   = readable

    so the intuitive ``role == "AXSecureTextField"`` check misses every password
    field on the platform. The role side is still checked because some toolkits do
    report it there, and either one being enough is strictly safer than requiring
    a specific placement.

    Deliberately its own function despite being one expression: value redaction,
    input refusal and screenshot suppression all key off this result, so it gets a
    name a test can pin and a comment explaining the non-obvious asymmetry.
    """
    return SECURE_SUBROLE in (role, subrole)


def _local_frame(
    element: object,
    window_bounds: "tuple[float, float, float, float] | None",
) -> "tuple[float, float, float, float] | None":
    """*element*'s rect expressed relative to *window_bounds*, or ``None``.

    Two independent reasons this returns ``None`` rather than a screen rect when
    *window_bounds* is unavailable:

    * an unlabelled coordinate is worse than no coordinate — a consumer cannot tell
      a window-local ``(12, 40)`` from a screen-absolute one, and the difference is
      the whole position of the window;
    * the screenshot the model may also be reading is a CROP of this window, so a
      screen-absolute number could not be related to any pixel it can see.

    Window-relative also makes the value stable across a window drag, which matters
    because the model may reason about a frame it was shown one turn earlier.
    """
    if window_bounds is None:
        return None
    frame = macos_ffi.ax_frame(element)
    if frame is None:
        return None
    x, y, width, height = frame
    return (x - window_bounds[0], y - window_bounds[1], width, height)


def _traits(element: object, *, secure: bool) -> tuple[str, ...]:
    """Observed trait words for *element* (``selected``, ``expanded``, ``editable``).

    Each source attribute is read as a TRI-STATE and only a definite ``True``
    produces a word: ``AXSelected`` is absent on the great majority of elements,
    and turning absent into ``not selected`` would attach a trait to every node in
    the tree.

    ``editable`` comes from ``AXUIElementIsAttributeSettable(AXValue)`` rather than
    from ``AXEnabled``, because those answer different questions: a read-only text
    field (a disabled form input, a log pane) reports ``AXEnabled=true`` with a
    readable value, and typing into it silently does nothing. This is the trait that
    turns that dead end into something the model can see before it acts.

    A *secure* element gets NO traits. Not for tidiness: ``editable`` would confirm
    the password box accepts input, and the established rule for a secure node is
    that only its existence is disclosed — same reason its title and value are
    withheld.
    """
    if secure:
        return ()
    words: list[str] = []
    if macos_ffi.ax_bool_opt(element, AX_SELECTED) is True:
        words.append(TRAIT_SELECTED)
    if macos_ffi.ax_bool_opt(element, AX_EXPANDED) is True:
        words.append(TRAIT_EXPANDED)
    if macos_ffi.ax_is_settable(element, AX_VALUE):
        words.append(TRAIT_EDITABLE)
    return tuple(words)


def _title(element: object, role: str, *, secure: bool) -> str:
    """*element*'s title, or the text of the label beside it, or a field's description."""
    title = macos_ffi.ax_str(element, AX_TITLE)
    if not title and not secure and role in LABELLED_ROLES:
        title = macos_ffi.ax_label_text(element, AX_TITLE_UI_ELEMENT)
        title = title or (
            macos_ffi.ax_str(element, AX_DESCRIPTION) if role in AX_TEXT_ROLES else ""
        )
    return title


def read_again(element: object, rec: ElementRec) -> ElementRec:
    """*rec* with what names *element* read once more, as :func:`_walk` reads it."""
    role, subrole = macos_ffi.ax_str(element, AX_ROLE), macos_ffi.ax_str(element, AX_SUBROLE)
    secure = _is_secure(role, subrole)
    title = _title(element, role, secure=secure)
    value, described, number = _NO_TEXT if secure else _first_text(element, role, title)
    now = replace(rec, role=role, subrole=subrole, secure=secure, title=title)
    now = replace(now, value=value, described=described, number=number, on=None, mixed=False)
    if now.toggles and not secure:
        on, mixed = macos_ffi.ax_switch_opt(element, AX_VALUE)
        now = replace(now, on=on, mixed=mixed)
    return now


def holds_focus(app: AppRef, element: object) -> bool:
    """Whether *app*'s own focus is on *element*, or in the text field of the combo box it is.
    An app that does not say reads as no, and so does a password field: one that shows its text
    can hide it again and stay the same element."""
    with macos_ffi.ax_read_scope(), macos_ffi.ax_application(app.pid) as app_elem:
        if not app_elem:
            return False
        with _focused_element(app_elem) as focused:
            if focused is None:
                return False
            role, subrole = (macos_ffi.ax_str(focused, name) for name in (AX_ROLE, AX_SUBROLE))
            if not role or _is_secure(role, subrole):
                return False
            if macos_ffi.same_element(focused, element):
                return True
            if role != "AXTextField" or macos_ffi.ax_str(element, AX_ROLE) != "AXComboBox":
                return False
            parent = macos_ffi.ax_parent(focused)
            try:
                return macos_ffi.same_element(parent, element)
            finally:
                macos_ffi.release_all([parent] if parent else [])


def _first_text(element: object, role: str, title: str) -> "tuple[str, bool, float | None]":
    """First non-empty text attribute of *element* (value, then description), whether it is the
    description, and the number that the value is instead of a text. ``AXDescription`` is the
    last resort: icon-only buttons carry their meaning ONLY there, and without it the model sees
    an unlabelled button. The one that is the *title* of a field (:func:`_title`) is left out."""
    text, number = macos_ffi.ax_text_or_number(element, AX_VALUE)
    if text:
        return text, False, None
    text = macos_ffi.ax_str(element, AX_DESCRIPTION)
    if text == title and role in AX_TEXT_ROLES:
        return "", False, number
    return text, bool(text), number


#: The same of what is not read, as a password.
_NO_TEXT: "tuple[str, bool, float | None]" = ("", False, None)


def _is_elidable(
    role: str,
    title: str,
    value: str,
    actions: tuple[str, ...],
    children: list,
) -> bool:
    """True when this node is pure structure and should not consume an index.

    Elided only when ALL of these hold: the role is one of
    :data:`ELIDABLE_ROLES`, there is no text, no advertised action, and at least
    one child. The "has children" condition matters — an empty group is a genuine
    leaf and dropping it silently would make the tree claim a container had
    nothing in it when in fact nothing was reported. The "no actions" condition
    matters too: a clickable ``AXGroup`` is a real target, however structural its
    role looks.
    """
    if role not in ELIDABLE_ROLES:
        return False
    if title or value or actions:
        return False
    return bool(children)


def refresh_fingerprints(app: AppRef, req: SnapshotRequest) -> Snapshot:
    """Re-walk *app* for the pre-action drift check.

    A full walk rather than a targeted single-element read: an index only means
    anything relative to a complete walk, so verifying "index 7 is still the Save
    button" requires reproducing the numbering that produced index 7. Measured at
    25-70ms (Slack 506 nodes / 0.025s, Chrome 1475 / 0.07s), which is an
    acceptable cost per mutating action.

    ``want_image`` is ignored: the verification walk never captures pixels.
    """
    return build_snapshot(app, req)


__all__ = [
    "ADDRESSING_REQUEST",
    "ELECTRON_STUB_NODE_THRESHOLD",
    "MAX_ACTIONS_PER_NODE",
    "MAX_CHILDREN_PER_NODE",
    "MAX_WALK_SECS",
    "WalkStats",
    "build_snapshot",
    "refresh_fingerprints",
    "resolve_element",
    "selection_and_document",
]
