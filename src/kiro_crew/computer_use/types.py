"""Data types and constants for computer use.

The one import path for EVERY constant and frozen dataclass the computer-use
package uses (docs/system-specs/common/code-style.md: no hardcoded strings/values
in business logic). Two sibling modules define part of it, and this module
re-exports every name they define: ``types_tools`` holds the tool names and the
vocabulary and bounds of a call's arguments, and ``types_cursor_motion`` the
cosmetic cursor's path, spring and sampling numbers. Deliberately
platform-free and dependency-free — this module imports nothing from
``kiro_crew`` but those two, which import nothing, and never touches ctypes, so
it loads identically on macOS, Linux, Windows and in CI.

The exceptions live here too: they are part of the seam contract that
``backend.py`` publishes and the platform drivers raise, and keeping them
beside the dataclasses means a caller needs exactly one import.
"""

from __future__ import annotations

import itertools
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Mapping

from kiro_crew.computer_use.types_cursor_motion import (  # noqa: F401 - re-exported for importers
    CLICK_PULSE_DEPTH,
    CLICK_PULSE_GAP_MS,
    CLICK_PULSE_MAX_STEP,
    CLICK_PULSE_MS,
    CURVE_AMOUNT_MAX,
    CURVE_AMOUNT_MIN,
    CURVE_C1_ACROSS,
    CURVE_C1_ALONG,
    CURVE_C2_ACROSS,
    CURVE_C2_ALONG,
    CURVE_C2_OFFSET_RATIO,
    CURVE_DISTANCE_RATIO,
    DEFAULT_CURVE_SCALE,
    DEFAULT_PATH_SAMPLES,
    FULL_SPEED_DISTANCE,
    MAX_CLICK_COUNT,
    MAX_CURVE_SCALE,
    MAX_MOVE_DURATION_MS,
    MAX_PATH_SAMPLES,
    MIN_MOTION_DISTANCE,
    MIN_MOVE_DURATION_MS,
    MIN_PATH_SAMPLES,
    MOTION_EPSILON,
    SPRING_DAMPING_FRACTION,
    SPRING_DT,
    SPRING_FALLBACK_SETTLE_SECS,
    SPRING_MAX_STEPS,
    SPRING_MAX_STIFFNESS,
    SPRING_RESPONSE,
    SPRING_SETTLE_DISTANCE,
    STRAIGHT_C1_FRACTION,
    STRAIGHT_C2_FRACTION,
    STRAIGHT_MOVE_DISTANCE,
)
from kiro_crew.computer_use.types_screenshot import (  # noqa: F401 - re-exported for importers
    DEFAULT_ATTACH_SCREENSHOT,
    DEFAULT_SCREENSHOT_JPEG_QUALITY,
    DEFAULT_SCREENSHOT_MAX_PX,
    MAX_SCREENSHOT_MAX_PX,
    MIN_SCREENSHOT_MAX_PX,
)
from kiro_crew.computer_use.types_tools import (  # noqa: F401 - re-exported for importers
    ALL_TOOLS,
    CLICK_METHOD_ACCESSIBILITY,
    CLICK_METHOD_APP_POST,
    CLICK_METHOD_AUTO,
    CLICK_METHOD_GLOBAL,
    CLICK_METHOD_SKY_CLICK,
    CLICK_METHODS,
    DEFAULT_CLICK_COUNT,
    DEFAULT_CLICK_METHOD,
    DEFAULT_DRAG_PATH,
    DEFAULT_DRAG_STEPS,
    DEFAULT_MAX_TREE_DEPTH,
    DEFAULT_MAX_TREE_NODES,
    DEFAULT_MOUSE_BUTTON,
    DEFAULT_SCROLL_PAGES,
    DEFAULT_TEXT_LIMIT,
    DRAG_PATH_CURVED,
    DRAG_PATH_STRAIGHT,
    DRAG_PATHS,
    MAX_ACTION_LEN,
    MAX_DRAG_STEPS,
    MAX_ELEMENT_INDEX,
    MAX_KEY_LEN,
    MAX_SCREEN_COORD,
    MAX_SCROLL_PAGES,
    MAX_TEXT_LIMIT,
    MAX_TREE_DEPTH_LIMIT,
    MAX_TREE_NODES_LIMIT,
    MAX_TYPE_TEXT_LEN,
    MIN_CLICK_COUNT,
    MIN_DRAG_STEPS,
    MIN_SCREEN_COORD,
    MIN_SCROLL_PAGES,
    MOUSE_BUTTON_LEFT,
    MOUSE_BUTTON_MIDDLE,
    MOUSE_BUTTON_RIGHT,
    MOUSE_BUTTONS,
    MUTATING_TOOLS,
    POINTER_MOVING_METHODS,
    READ_ONLY_TOOLS,
    SCROLL_DIRECTIONS,
    SCROLL_DOWN,
    SCROLL_LEFT,
    SCROLL_RIGHT,
    SCROLL_UP,
    TOOL_CLICK,
    TOOL_DRAG,
    TOOL_END_TURN,
    TOOL_GET_STATE,
    TOOL_LAUNCH_APP,
    TOOL_LIST_APPS,
    TOOL_PERFORM_ACTION,
    TOOL_PRESS_KEY,
    TOOL_SCROLL,
    TOOL_SET_VALUE,
    TOOL_TYPE_TEXT,
    WINDOWS_ACTION_COLLAPSE,
    WINDOWS_ACTION_EXPAND,
    WINDOWS_ACTION_PRESS,
    WINDOWS_ACTION_SELECT,
    WINDOWS_ACTION_TOGGLE,
    WINDOWS_SUPPORTED_ACTIONS,
)

# ── Platform identifiers ──
# ``ComputerUseBackend.platform_id`` values. Stable strings: they surface in
# refusal text, the dashboard payload and the SEL audit trail, so tests pin
# them and they must not drift with an internal rename.
PLATFORM_MACOS = "macos"
PLATFORM_WINDOWS = "windows"
PLATFORM_LINUX = "linux"
PLATFORM_FAKE = "fake"
PLATFORM_UNSUPPORTED = "unsupported"

# ── Launching an application ──
# ``computer_launch_app`` opens an app that is not running yet, so the rest of the
# tool set has a window to drive. It is the only verb here that starts a PROCESS,
# and that is why its target resolution is the narrowest thing in this package.
#
# **The catalog is the security boundary, not the argument.** A launch resolves the
# caller's string against an OS-owned catalog of installed applications and refuses
# anything it cannot find there — it never accepts a path, an argument vector, or a
# name it resolves through ``PATH``. Two measurements on Windows 11 are why:
#
# * ``HKCU\...\App Paths`` is writable by the same unprivileged user the agent runs
#   as (verified by creating a key and pointing it at another binary);
# * ``%LOCALAPPDATA%\Microsoft\WindowsApps`` is **on PATH** and writable, and it is
#   what ``shutil.which("mspaint")`` resolves to.
#
# So the two obvious "ask the OS what this app is" inputs are both agent-writable.
# Resolving through either would turn this verb into "run an arbitrary binary" —
# and because computer use is deliberately NOT governance-gated, that binary would
# also skip the denied-command rules an owner turned on, which every bash call passes. The catalog
# each driver builds must therefore come from a root the agent cannot write.
MAX_LAUNCH_QUERY_LEN = 128
#: How many application names a refusal lists — for an ambiguous query and for the
#: "did you mean" suggestions on a miss. One owner because BOTH resolvers use it in
#: both places (four call sites across two modules that are required to agree on what
#: a refusal looks like), and because it is a presentation bound rather than a
#: security one: a model handed thirty names cannot act on the list, and the list is
#: what makes the refusal recoverable at all.
MAX_LAUNCH_SUGGESTIONS = 6
#: How long to wait for a launched app to put a window on screen, and how often to
#: look. Measured: a cold packaged-app start (MS Paint, first launch of the session)
#: took 9.9s from spawn to a titled top-level window, and the launcher process itself
#: exits IMMEDIATELY — so a launch cannot be confirmed by the child's exit status and
#: has to be confirmed by finding the window. 30s is triple the measured cold start,
#: which is the margin a loaded machine needs; 250ms keeps the poll cheap. A warm start has
#: its window within some tenths of a second, so in the first second it is looked for each 50ms.
LAUNCH_WINDOW_TIMEOUT_SECS = 30.0
LAUNCH_POLL_INTERVAL_SECS = 0.25
LAUNCH_WARM_SECS = 1.0
LAUNCH_WARM_POLL_INTERVAL_SECS = 0.05
#: Result prose. The window is reported when one appeared, because the model's next
#: call needs the name to address — and the ABSENCE of a window is reported as a
#: SUCCESS with a caveat rather than a failure: the process really did start, and a
#: splash screen that has not finished is not an error the model should retry into a
#: second copy of the application.
LAUNCH_RESULT = "launched {app}; its window '{title}' is on screen after {secs:.1f}s"
LAUNCH_RESULT_NO_WINDOW = (
    "launched {app}, but no window appeared within {secs:.0f}s. The process did "
    "start — it may still be loading, or it may open no window of its own. Call "
    "{tool} to see what is on screen; do NOT launch it again"
)
#: Refusals. The catalog miss NAMES the catalog so the model learns the rule rather
#: than retrying with a path, which is the one shape that can never be served.
ERR_LAUNCH_NOT_INSTALLED = (
    "no installed application matches '{query}'. Launching resolves names against "
    "the operating system's own list of installed applications — a filesystem path "
    "or a command line is never accepted — so try the name as it appears in the "
    "Start menu / Applications folder, or call {tool} if the app is already running"
)
#: The same miss, WITH near misses. Resolution is prefix-only (a substring match on a
#: short query is a coincidence rather than an intent — asking for ``cmd`` matched an
#: unrelated ``IEDIAGCMD`` on a real host and launched it), so a model typing a
#: fragment of a real name would otherwise get a dead end. The suggestions make the
#: refusal recoverable without loosening what may actually be launched.
ERR_LAUNCH_NOT_INSTALLED_NEAR = (
    "no installed application is named '{query}'. Did you mean: {near}? Launching "
    "matches the START of an application's name against the operating system's own "
    "list of installed applications — a filesystem path or a command line is never "
    "accepted"
)
ERR_LAUNCH_AMBIGUOUS = (
    "'{query}' matches {count} installed applications ({names}). Name one exactly — "
    "launching the wrong application is not something you can undo"
)
ERR_LAUNCH_ALREADY_RUNNING = (
    "'{app}' already has a window on screen ('{title}'), so it was NOT launched again."
)
#: ``AppRef.off_screen``: the app is hidden, its window is minimized, or it has none.
OFF_HIDDEN = "hidden"
OFF_MINIMIZED = "minimized"
OFF_NO_WINDOW = "no_window"
#: Refuses a launch of an app whose window is there and off the screen.
ERR_LAUNCH_RUNNING_OFF_SCREEN = (
    "'{app}' already has a window ('{title}'), which is {state}, so it was NOT launched again."
)
#: The two for a window on another macOS desktop, which can be read and driven there.
LAUNCH_RESULT_OTHER_SPACE = (
    "launched {app}; its window '{title}' opened after {secs:.1f}s on another desktop, not on "
    "the user's screen"
)
ERR_LAUNCH_RUNNING_OTHER_SPACE = (
    "'{app}' already has a window ('{title}') on another desktop, so it was NOT launched again."
)
#: On macOS, for one whose windows on another desktop all have a title that is refused, or
#: that did not answer when it was asked for them.
ERR_LAUNCH_RUNNING_UNUSABLE = (
    "'{app}' is already running, but it has no window that computer use can drive now, so it was "
    "NOT launched again. Ask the user to open the window you need"
)
#: The same once it was launched.
ERR_LAUNCHED_UNUSABLE = (
    "'{app}' was launched, and it has no window that computer use can drive now. Do not launch "
    "it again. Ask the user to open the window you need"
)
#: The same refusal for an app whose only window the operator cannot see: minimized, or
#: on another virtual desktop. The window is not named or read, since nothing may read a
#: window that is not on screen, so the reply says how it can become one.
ERR_LAUNCH_RUNNING_PARKED = (
    "'{app}' is already running, but its window is minimized or on another virtual "
    "desktop, so it was NOT launched again. Ask the user to bring that window to the "
    "front, then call {tool}"
)
ERR_LAUNCH_FAILED = "could not launch '{app}': {detail}"
#: macOS: an app on another desktop that did not say in time which windows it has there.
ERR_APP_SILENT = (
    "'{app}' is open on another desktop and did not answer in time, so its windows are not "
    "known. Nothing was done. Try again once it is idle, or ask the user to look at it"
)
ERR_APP_REFUSED = (
    "'{app}' is open on another desktop, and each window it has there has a title that computer "
    "use may not drive. Nothing was done. Ask the user to open the window you need"
)
#: The same for a hidden app, a minimized window and an app that runs without one.
ERR_APP_REFUSED_OFF_SCREEN = (
    "'{app}' is running, and it or the title of its window is one that computer use may not "
    "drive. Nothing was done. Ask the user to do this step"
)
NOTE_APPS_SILENT = (
    "{count} application(s) on another desktop did not answer in time and are left out of this "
    "list. Call the tool again, or ask the user whether one of them is stuck"
)
# A denied launch TARGET deliberately has no string of its own: it reuses
# ``REFUSAL_DENIED_APP`` via ``policy.check_app``, which is the same function and the
# same sentence every other verb's refusal comes from. A separate spelling here would
# only be reachable from a branch calling the built-in floor directly — which is exactly
# the shape that exempts the operator's allow/deny lists from the one verb that starts a
# process, so its absence is what keeps that branch from being written.

# Pause between a mutating action and the refresh walk that follows it. Not a
# politeness delay: without it the walk can read the PRE-action tree, and a model
# shown an unchanged result retries an action that already landed (a doubled click,
# a second row deleted). 150ms is what the reference implementation settled on after
# live tuning, and it is below the threshold where a turn feels slow. It counts from the
# last event of the call, where a driver notes that (``served_call.still_to_wait``).
POST_ACTION_SETTLE_SECS = 0.15
#: How long an app gets for one click of the real pointer before its point is looked at again for
#: the next one, on Windows and on Linux. Measured on Windows with a button that a click renames or
#: replaces, in a Win32 window and in Edge: the hit test had the new name after 3 to 4 ms, at most
#: 14, in 59 of 60 clicks. In the other one, the first in a new Edge, no new name came within 2 s.
NEXT_CLICK_SETTLE_SECS = 0.05

# ── Observation channels ──
# Was the ``computer_use.observations`` scope's item vocabulary; that scope is gone.
# ``gate.permitted_observation_channels`` returns all of these, less
# ``OBS_SCREENSHOT`` for a desktop agent session while the keystone
# ``desktop_agent_screenshots`` switch is off, and
# ``gate.apply_observation_ceiling`` drops a screenshot only in that case. Nothing
# else is narrowed. Retained as the shared names the renderers and the screenshot
# relay agree on.
OBS_A11Y_TREE = "a11y_tree"
OBS_SCREENSHOT = "screenshot"
OBS_OCR = "ocr"
OBS_WINDOW_TITLES = "window_titles"
OBS_FILE_PATHS = "file_paths"
OBS_ELEMENT_VALUES = "element_values"
# Every channel name; what ``permitted_observation_channels`` returns for every
# session but a desktop agent one with its screenshots off, and what the Settings
# snapshot enumerates.
ALL_OBSERVATION_CHANNELS: tuple[str, ...] = (
    OBS_A11Y_TREE,
    OBS_SCREENSHOT,
    OBS_OCR,
    OBS_WINDOW_TITLES,
    OBS_FILE_PATHS,
    OBS_ELEMENT_VALUES,
)

# The note a ``computer_get_state`` that asked for pixels carries when the
# ``screenshot`` channel is withheld, so the model stops asking (a model that asked
# for pixels and got none retries in a loop unless told why). ``permitted_observation_
# channels`` withholds it for one reason today, the desktop agent's screenshot switch
# being off, which has its own note below; this one is the seam for an edition that
# narrows observations again.
OBS_SUPPRESSED_KEY = "screenshot_suppressed_by"
OBS_SUPPRESSED_BY_POLICY = "policy"
OBS_SUPPRESSED_NOTE = (
    "Screenshot suppressed: your organization's security policy does not permit "
    "screen capture. The accessibility tree above is the full available detail."
)
OBS_SUPPRESSED_DESKTOP_NOTE = (
    "Screenshot not taken: screenshots are off for the desktop agent. The "
    "accessibility tree above is the full available detail."
)
OBS_UNCHECKED_DESKTOP_NOTE = (
    "No picture: run the check in Settings > Computer Use once. The accessibility tree above "
    "is the full available detail. Tell the user at most once in this chat."
)
GOVERNED_VALUE_PLACEHOLDER = "<redacted:policy>"

# ── Keystone primary-enable state file ──
# NOT config.json: a primary enable for full desktop observation plus input
# synthesis is a security ceiling, and ``security.py`` records the governing
# precedent (the denied-command opt-out is kept off config.json for exactly
# this reason). See ``enable_state`` for the full rationale.
STATE_FILE_NAME = "computer_use.json"
STATE_KEY_ENABLED = "enabled"
STATE_KEY_ALLOWED_APPS = "allowed_apps"
STATE_KEY_EXTRA_DENIED_APPS = "extra_denied_apps"
#: Keep the screen awake while Computer Use acts. Owner-only and default off,
#: because on macOS and Windows the hold also keeps the screen saver and the
#: screen lock that follows it from starting.
STATE_KEY_KEEP_SCREEN_AWAKE = "keep_screen_awake"
#: Run a private desktop on a Linux gateway with no desktop session. Owner-only and
#: default off: only the Start and Stop setup actions write it, because the apps
#: Computer Use opens there run outside the agent's sandbox.
STATE_KEY_VIRTUAL_DESKTOP = "virtual_desktop"
#: Let the desktop agent's ``computer_*`` results carry screenshots. Owner-only and
#: default on: an absent leaf is on, any value but a JSON ``true`` off (``enable_state``).
STATE_KEY_DESKTOP_AGENT_SCREENSHOTS = "desktop_agent_screenshots"

# ── Snapshot index lifecycle ──
# Element indices address a LIVE UI, so a cached snapshot is only usable for a
# short window. 90s is long enough for a model to reason between two tool calls
# and short enough that a stale tree is refused rather than acted on. Only a
# handful of apps are ever in play in one turn; the cap bounds sidecar RSS.
SNAPSHOT_TTL_SECS = 90
MAX_INDEXED_APPS = 8
#: Sessions a :class:`TurnFence` remembers, the one whose turn is the oldest dropped first.
MAX_FENCED_SESSIONS = 4096

# ── Screenshot ── (defaults and bounds: ``types_screenshot``, re-exported above)
SCREENSHOT_DIR_NAME = "kirocrew-computer-shots"
SCREENSHOT_FILE_PREFIX = "shot-"
SCREENSHOT_FILE_SUFFIX = ".jpeg"
# Ring-trim: the dir is a cache, not an archive. Bounded so a long session
# cannot fill the temp volume.
SCREENSHOT_KEEP = 200

# ── Accessibility attribute / role names ──
AX_ROLE = "AXRole"
#: The role of an element that is of none of the known ones.
AX_UNKNOWN = "AXUnknown"
AX_SUBROLE = "AXSubrole"
AX_TITLE = "AXTitle"
AX_VALUE = "AXValue"
AX_DESCRIPTION = "AXDescription"
# The attribute naming a control's label element: the static text a form lays out
# beside a field that has no title of its own (``Name:`` before a text field).
AX_TITLE_UI_ELEMENT = "AXTitleUIElement"
#: What a person writes a text in on a Mac. One with no value is empty.
AX_TEXT_ROLES = ("AXTextField", "AXTextArea", "AXComboBox")
AX_CHILDREN = "AXChildren"
AX_WINDOWS = "AXWindows"
AX_FOCUSED_WINDOW = "AXFocusedWindow"
AX_MAIN_WINDOW = "AXMainWindow"
# The window an element sits in. Read by the real-pointer guard to tie a hit-tested
# element to a CoreGraphics window id.
AX_WINDOW = "AXWindow"
# Alternate child collections. A table, outline or list frequently exposes its
# rows ONLY here and reports an empty (or scaffolding-only) ``AXChildren`` — so a
# children-only walk renders a spreadsheet or a file list as a container with
# nothing in it, which reads to the model as "this app has no content" rather than
# "you are looking through the wrong attribute".
AX_ROWS = "AXRows"
AX_VISIBLE_CHILDREN = "AXVisibleChildren"
#: The rows of a table that are scrolled into view.
AX_VISIBLE_ROWS = "AXVisibleRows"
#: Child attributes read for every node, in the order they are merged. Duplicates
#: across collections are dropped (a row is commonly in BOTH ``AXRows`` and
#: ``AXVisibleChildren``), so the extra reads add coverage, never duplicate nodes.
AX_CHILD_ATTRIBUTES: tuple[str, ...] = (AX_CHILDREN, AX_ROWS, AX_VISIBLE_CHILDREN)
#: Roles whose real content lives in ``AXRows``/``AXVisibleChildren``. For these,
#: the alternate collections are read FIRST so the rows keep the low indices a
#: model is most likely to address, rather than landing after a wall of
#: scaffolding.
ROW_BEARING_ROLES: frozenset[str] = frozenset({"AXTable", "AXOutline", "AXList", "AXBrowser"})
AX_ENABLED = "AXEnabled"
# Geometry. Both come back as ``AXValue`` boxes (a ``CGPoint`` and a ``CGSize``),
# never as plain numbers — see ``macos_ffi.ax_frame``.
AX_POSITION = "AXPosition"
AX_SIZE = "AXSize"
# Trait attributes: read as a TRI-STATE (``macos_ffi.ax_bool_opt``), because
# absent and False mean different things. ``AXSelected`` absent means "no notion
# of selection here"; ``AXSelected=False`` means "selectable, not selected".
AX_SELECTED = "AXSelected"
AX_EXPANDED = "AXExpanded"
# The focused element of the whole app subtree. Read ONCE per walk off the
# application element (not per node) — it is what turns "there are 40 text fields"
# into "the caret is in this one", which is the difference between typing into the
# right box and guessing.
AX_FOCUSED_UI_ELEMENT = "AXFocusedUIElement"
# The user's current text selection inside the focused element. Read once per
# walk, and NEVER for a secure element (a selected password is still a password).
AX_SELECTED_TEXT = "AXSelectedText"
AX_SELECTED_TEXT_RANGE = "AXSelectedTextRange"
#: A window's document, as a URL string: the file, a Finder folder, or a page's address.
AX_DOCUMENT = "AXDocument"
AX_PRESS_ACTION = "AXPress"
#: Asked of a window, it brings the window and its app to the front.
AX_RAISE_ACTION = "AXRaise"
# The press LADDER, tried in order when an element advertises no usable ``AXPress``.
# ``-25206`` (action unsupported) is the single most common click failure, and it is
# recoverable: a disclosure triangle answers ``AXConfirm``, a Finder row and a link
# answer ``AXOpen``, and a right-click target answers ``AXShowMenu`` and nothing
# else. Trying the siblings costs one AX round-trip each (~1ms) and converts a
# refusal — which the model can only answer by guessing coordinates — into a click.
# A text field is never sent ``AXConfirm`` by a click: there it submits the text.
AX_CONFIRM_ACTION = "AXConfirm"
AX_OPEN_ACTION = "AXOpen"
AX_SHOW_MENU_ACTION = "AXShowMenu"
#: The macOS scroll-into-view action, named here because only a row's listing reads it.
AX_SCROLL_TO_VISIBLE_ACTION = "AXScrollToVisible"
#: Actions a row leaves out, though its record keeps them, so the click ladders and
#: ``computer_perform_action`` are unchanged. A web page in Chromium or WebKit
#: advertises both on nearly every node, which repeated the same 31 characters on most
#: rows of a page; the skill names them once instead.
UNLISTED_ACTIONS: frozenset[str] = frozenset({AX_SHOW_MENU_ACTION, AX_SCROLL_TO_VISIBLE_ACTION})
#: Left-button press ladder, most-specific first.
AX_PRESS_LADDER: tuple[str, ...] = (AX_PRESS_ACTION, AX_CONFIRM_ACTION, AX_OPEN_ACTION)
#: A right click is a DIFFERENT gesture, not a press: only ``AXShowMenu`` expresses
#: it. Never fall back to ``AXPress`` for it — that would silently turn "open the
#: context menu" into "activate the control", which is the wrong action entirely.
AX_MENU_LADDER: tuple[str, ...] = (AX_SHOW_MENU_ACTION,)
AX_PICK_ACTION = "AXPick"
AX_INCREMENT_ACTION = "AXIncrement"
AX_DECREMENT_ACTION = "AXDecrement"
#: The actions that OPERATE a control, which is what its ``AXEnabled`` governs. A
#: disabled control ignores them while AX still answers success (seen on a real Mac
#: for ``AXPress`` on AppKit and WebKit buttons and ``AXIncrement`` on an AppKit
#: slider), so the macOS driver refuses them on a live ``false``. Every other action
#: goes ahead: a disabled WebKit button still scrolls into view on
#: ``AXScrollToVisible``, and ``AXShowMenu`` is a different gesture from a press.
AX_ENABLED_GOVERNED_ACTIONS: frozenset[str] = frozenset(
    {*AX_PRESS_LADDER, AX_PICK_ACTION, AX_INCREMENT_ACTION, AX_DECREMENT_ACTION}
)
AX_PARENT = "AXParent"
#: How many ancestors the click ladder walks up looking for a pressable container.
#: Web content routinely renders a clickable row as a plain unactionable text node
#: inside a pressable ancestor two or three levels up, so the whole row is dead to
#: an element click even though a coordinate click on it works. Bounded low: the
#: ancestor has to plausibly BE the thing the model meant, and by four levels up it
#: is more likely to be the page than the row — pressing that would activate
#: something the model never addressed.
MAX_ANCESTOR_PRESS_HOPS = 3
#: Largest ancestor-to-target area ratio still treated as "the same control".
#: The geometric guard on the ancestor fallback, and the thing that keeps it from
#: becoming a wrong-click generator: a container many times the size of the element
#: addressed is a layout wrapper (a scroll area, the page body), not the row, and
#: pressing it would activate an unrelated widget. A row wrapping a text node is
#: typically 1-6x its area, so this admits the real case and rejects the page.
MAX_ANCESTOR_AREA_RATIO = 8.0

# THE security-critical constant. A real macOS password box reports
# ``AXRole == "AXTextField"`` (innocuous) with ``AXSubrole ==
# "AXSecureTextField"`` and a READABLE ``AXValue`` — so a role-only check
# misses every password field. Both attributes are compared against this.
SECURE_SUBROLE = "AXSecureTextField"

# Structural containers that carry no information of their own. Elided from the
# rendered tree when they have no title/value, WITHOUT consuming an element
# index, so the numbering the model sees stays dense.
ELIDABLE_ROLES: frozenset[str] = frozenset({"AXGroup", "AXUnknown", "AXSplitGroup"})

# Trait words rendered in parentheses after an element's role. Deliberately plain
# English rather than the AX attribute names: ``editable`` is what a model acts on,
# ``AXValue is settable`` is an implementation detail of how we learned it.
TRAIT_SELECTED = "selected"
TRAIT_EXPANDED = "expanded"
TRAIT_EDITABLE = "editable"
#: Inline marker on the focused element's tree line.
FOCUS_MARKER = "<focused>"
#: Trailing summary lines. The focus line names the element the caret is in, which
#: is what a "type this" request means by "here"; the selection line reproduces
#: what the operator has highlighted, which no amount of tree walking recovers.
FOCUS_NOTE = "Focus: element {index} ({label})."
SELECTION_NOTE = "Selected text: [{text}]"
#: Window origin note. Element frames are window-LOCAL, so a coordinate click —
#: which takes SCREEN coordinates — needs this to convert. Without it the two
#: coordinate systems in one response are silently incompatible.
WINDOW_ORIGIN_NOTE = (
    "Window origin on screen: x={x},y={y} ({width}x{height}). "
    "Element frames above are relative to it — add the origin for a screen point."
)

# ── Rendering ──
# A secure field's value is NEVER rendered; this placeholder takes its place.
SECURE_PLACEHOLDER = "<secure>"
TREE_INDENT = "  "
TRUNCATED_NOTE = "[tree truncated at {count} nodes]"
DEPTH_NOTE = "[subtree elided below depth {depth}]"
#: The screenshot line. ``{scale}`` and ``{conversion}`` are
#: ``SCREENSHOT_SCALE`` and ``SCREENSHOT_SCALE_NOTE`` when the scale is known, else
#: empty. The scale is printed because the window size the origin line prints just
#: above is not the image's: read as window pixels, an image pixel landed 374 to 383
#: px off on a 1938x1158 window. Element frames are the coordinate source, and a
#: canvas, map or chart, with no frame for a point inside it, gets the conversion.
SCREENSHOT_NOTE = (
    "Screenshot: {path}\n"
    "  ({width}x{height} jpeg, {size}{scale}) Open it only if the tree is not enough. "
    "Take coordinates from an element's frame{conversion}."
)
SCREENSHOT_SCALE = ", {scale:.3f}x the window's {win_width}x{win_height}"
#: An arithmetic recipe rather than a bare ratio, so its direction and the added
#: origin are stated; three decimals keep a 1920 px window within a pixel.
SCREENSHOT_SCALE_NOTE = (
    "; on a canvas, map or chart: screen_x = {x} + image_x / {scale:.3f}, "
    "screen_y = {y} + image_y / {scale:.3f}"
)
SECURE_WINDOW_NOTE = (
    "Screenshot suppressed: this window contains a secure (password) field, so "
    "its pixels are not captured."
)
#: A truncated walk cannot prove the window holds no password field, so
#: ``capture_macos`` treats "unknown" as "present" and captures nothing. That
#: silent refusal is the normal state for a browser (Chrome
#: measured 1475 nodes against a 1200 default) — so ``screenshot: true`` on
#: Chrome/Slack/VS Code would return no image and no reason, and the model would
#: retry in exactly the loop the sibling notes exist to prevent. It names the remedy,
#: because raising the budget is something the model can actually do.
TRUNCATED_WINDOW_NOTE = (
    "Screenshot suppressed: the accessibility tree was truncated, so this window "
    "cannot be confirmed free of a secure (password) field. Re-run with a higher "
    "max_tree_nodes / max_tree_depth to capture it."
)
#: Why a capture that RAN attached nothing: the closed set of codes a backend or
#: the spool stamps on ``Snapshot.image_omitted``. Codes, not prose, so the data
#: model never carries model-facing text: ``render`` maps a code to its note from
#: ``IMAGE_OMITTED_NOTES`` after the redaction pass, where every appended line
#: must be package-owned. The two notes above are refusals decided before any
#: capture; these are what happened when one was attempted. On Windows a
#: swapchain window (WindowsTerminal measured) hands ``PrintWindow`` a uniform
#: frame the blank gate drops, a minimized window has no pixels, and a layered
#: window is never asked to paint because the request can crash its app; on every
#: platform a native call, the encoder or the spool can fail, and a capture can
#: run past its deadline. On X11 a window another one overlaps is not captured,
#: because GetImage returns whatever is drawn on top. On macOS a window that moved,
#: changed size, closed or changed owner around its capture, twice, is dropped, and
#: so is a frame in one colour or fully transparent.
OMITTED_BLANK_FRAME = "blank_frame"
OMITTED_MINIMIZED = "minimized"
OMITTED_LAYERED = "layered_window"
OMITTED_CAPTURE_FAILED = "capture_failed"
OMITTED_OBSCURED = "obscured"
OMITTED_WINDOW_CHANGED = "window_changed"
#: macOS: the app is hidden or its window is minimized, and no window is shown for a picture.
OMITTED_OFF_SCREEN = "off_screen"
#: macOS: the title of the window was a refused one, or not read, right before or after.
OMITTED_TITLE = "title"
#: macOS: Screen Recording does not read as granted. A capture would make macOS ask for it,
#: which only the person's own click on a setup step may do.
OMITTED_NO_GRANT = "no_grant"
#: The one code stamped with no capture attempted: the session has no capture route.
#: Stamped on every snapshot there, an image asked for or not.
OMITTED_NO_CAPTURE_ROUTE = "no_capture_route"
#: Each note says the tree is complete, which holds by construction: a truncated
#: walk renders ``TRUNCATED_WINDOW_NOTE``, or on a session with no capture route
#: ``NO_CAPTURE_ROUTE_CUT_NOTE``, instead. The blank-frame note states
#: only what the gate measured (a frame with no distinct pixels): the same frame
#: comes from a swapchain surface, an empty window or a minimized one whose probe
#: failed, so a cause would be a guess. None carries a path or pixel data, so the
#: model has nothing to open and no reason to retry.
#: What a note about a missing screenshot says of the tree, taken out where rows of it
#: were left out to fit the reply.
TREE_COMPLETE_CLAIM = "; the tree above is complete"
BLANK_FRAME_NOTE = (
    "Screenshot unavailable: the capture produced a blank frame (this window drew "
    "no distinct pixels); the tree above is complete."
)
MINIMIZED_WINDOW_NOTE = (
    "Screenshot unavailable: this window is minimized, so it has no pixels to "
    "capture; the tree above is complete."
)
LAYERED_WINDOW_NOTE = (
    "Screenshot unavailable: this is a layered window, and capturing one can crash "
    "the app that owns it, so it is never captured; the tree above is complete."
)
CAPTURE_FAILED_NOTE = "Screenshot capture failed; the tree above is complete."
OBSCURED_WINDOW_NOTE = (
    "Screenshot unavailable: another window covers part of this one, and X11 "
    "would return that window's pixels instead; the tree above is complete."
)
WINDOW_CHANGED_NOTE = (
    "Screenshot unavailable: the window moved, changed size, closed or could not be read "
    "while it was captured, so the frame was dropped; the tree above is complete."
)
OFF_SCREEN_NOTE = (
    "Screenshot not taken: there is no picture of a window that is not on the screen; the "
    "tree above is complete."
)
TITLE_NOTE = (
    "Screenshot not taken: the window shows something else now, with a title that computer use "
    "may not drive, or its title could not be read. Read the window again."
)
NO_GRANT_NOTE = (
    "Screenshot not taken: macOS does not let Kiro Crew record the screen; the tree above is "
    "complete. "
    "The user can turn on Screen Recording in Settings > Computer Use. Tell them at most once "
    "in this chat."
)
#: ``Snapshot.page_unseen``: the window is not on the screen, or that could not be read.
PAGE_OFF_SCREEN = "off_screen"
PAGE_PLACE_UNKNOWN = "place_unknown"
PAGE_UNSEEN_NOTES: dict[str, str] = {
    PAGE_OFF_SCREEN: "Screenshot not taken: the window holds a web page and is not on the user's "
    "screen, where alone the page is redrawn, so a picture could show an old page. Work from the "
    "tree above, or ask the user to bring the window on the screen, and read it again.",
    PAGE_PLACE_UNKNOWN: "Screenshot not taken: the window holds a web page, and macOS did not say "
    "whether it is on the user's screen. A page off the screen is not redrawn, so a picture could "
    "show an old page. Work from the tree above, or read the window again.",
}
NO_CAPTURE_ROUTE_NOTE = (
    "Screenshot unavailable: Kiro Crew has no verified way to capture this window on "
    "this desktop session; the tree above is complete."
)
#: The same note after a walk that was cut off, which the tree's own line says.
NO_CAPTURE_ROUTE_CUT_NOTE = (
    "Screenshot unavailable: Kiro Crew has no verified way to capture this window on "
    "this desktop session."
)
IMAGE_OMITTED_NOTES: dict[str, str] = {
    OMITTED_BLANK_FRAME: BLANK_FRAME_NOTE,
    OMITTED_MINIMIZED: MINIMIZED_WINDOW_NOTE,
    OMITTED_LAYERED: LAYERED_WINDOW_NOTE,
    OMITTED_CAPTURE_FAILED: CAPTURE_FAILED_NOTE,
    OMITTED_OBSCURED: OBSCURED_WINDOW_NOTE,
    OMITTED_WINDOW_CHANGED: WINDOW_CHANGED_NOTE,
    OMITTED_OFF_SCREEN: OFF_SCREEN_NOTE,
    OMITTED_TITLE: TITLE_NOTE,
    OMITTED_NO_GRANT: NO_GRANT_NOTE,
    OMITTED_NO_CAPTURE_ROUTE: NO_CAPTURE_ROUTE_NOTE,
}
#: ``computer_list_apps`` omits a refused app entirely, so a listing that does not
#: say so reads as complete: a model shown an empty list told the user nothing was
#: open while they were looking at a browser on the Kiro Crew dashboard. No hidden
#: app is named or counted, so nothing refused reaches the model.
UNLISTED_APPS_NOTE = (
    "Kiro Crew, apps with a window titled Kiro Crew, and apps blocked in "
    "Computer Use settings are never listed."
)
NO_APPS_NOTE = (
    "No application computer use may drive has an on-screen window. "
    f"{UNLISTED_APPS_NOTE} Other apps can still be open."
)

# ── Permission probe states (ADVISORY ONLY — never a hard gate) ──
# macOS attributes a TCC grant to the RESPONSIBLE PARENT process, so a probe
# can report "missing" while a full-fidelity capture succeeds. The feature must
# never be gated on these; they are a Settings-UI hint.
PERMISSION_GRANTED = "granted"
PERMISSION_MISSING = "missing"
PERMISSION_UNKNOWN = "unknown"
PERMISSION_UNSUPPORTED = "unsupported"

# ── Refusal / error text ──
# Every tool result is TEXT ONLY (``validation.build_tool_response`` cannot
# express an image block), and an error is the literal string ``"Error: ..."``
# — ``mcp_shared.call_tool_with_logging`` classifies that prefix as a failed
# SEL outcome, so the prefix is load-bearing, not cosmetic.
ERROR_PREFIX = "Error: "
REFUSAL_UNSUPPORTED = "computer use is not supported on this platform ({platform}): {reason}"
REFUSAL_DISABLED = (
    "computer use is disabled. Enable it in the KiroCrew dashboard under "
    "Settings -> Computer Use; it cannot be enabled by an agent."
)
REFUSAL_DENIED_APP = "'{app}' is a blocked target for computer use ({reason})."

# ── App identity anchors: the two kinds this module builds; the rest are in ``app_identity`` ──
#: The platform did not anchor this ref: macOS and Linux refs.
ANCHOR_UNSET = ""
#: A launch target before its process exists, named by the catalog.
ANCHOR_LAUNCH_TARGET = "launch_target"
REFUSAL_SECURE_TARGET = (
    "refusing to send input to a secure (password) field: element {index} of "
    "'{app}' has subrole {subrole}."
)
REFUSAL_TEXT_SENSITIVE = "refusing to type this text into '{app}': {reason}"

# ── Refusals ──
# The real-pointer path, refused when an IN-PROCESS caller passed
# ``pointer_enabled=False`` to ``gate.require_pointer_move``. There is no operator
# opt-in behind it any more — one enable covers the feature — so this is reachable
# only from a direct caller that chose to refuse locally, never from the dispatch
# chokepoint. Kept because that local opt-out is still a supported thing to do.
REFUSAL_POINTER_NOT_ENABLED = (
    "Blocked: moving the real mouse pointer is switched off for this caller. Use "
    "click_method 'accessibility' or 'app_post' instead — neither moves the pointer."
)
# ``click_method: accessibility`` with no ``element_index``. AXPress addresses an
# element; there is no coordinate form of it.
# Names the fix that works on EVERY platform and no method beyond it. The earlier
# wording ended "or use click_method 'app_post' to click a point", which Windows
# refuses by name — so one mistake cost two consecutive refusals there, and the second
# one blamed a method the model had been told to use. ``app_post`` is a macOS route;
# the shared string cannot recommend it.
REFUSAL_ACCESSIBILITY_NEEDS_INDEX = (
    "click_method 'accessibility' presses a specific control, so it needs an "
    "element_index — there is no coordinate form of an accessibility action. Pass an "
    "element_index from computer_get_state. To click a POINT instead, omit "
    "click_method and pass x + y, and the platform's own coordinate route is chosen "
    "(on Windows that route moves the real cursor, so it must be named explicitly as "
    "click_method 'global')."
)
# Exactly one of (element_index | x+y). Validated rather than guessed: picking
# one silently would make a model that supplied both act on a target it did not
# unambiguously name, and picking neither has no meaning at all.
REFUSAL_CLICK_TARGET_AMBIGUOUS = (
    "give either element_index or both x and y, not both forms — they name "
    "different targets and there is no rule for which should win"
)
REFUSAL_CLICK_TARGET_MISSING = (
    "give either element_index (from computer_get_state) or both x and y screen coordinates"
)
# The validator's own words for an argument the schema requires and the call left out,
# and what the refusal adds to them, so the model fixes the call instead of sending it
# unchanged. Both name only the tool and the schema's field.
VALIDATION_REQUIRED = "required"
REFUSAL_RESEND_MISSING = "Send {tool} again with {field}, as its input schema describes it."


def with_resend_note(tool: str, field: str, message: str) -> str:
    """*message*, and how to resend the call when it left out a required argument."""
    if not message.startswith(VALIDATION_REQUIRED):
        return message
    return f"{message}. " + REFUSAL_RESEND_MISSING.format(tool=tool, field=field)


# Every pointer-moving action is audited by METHOD, on the allow path as well as
# the deny path: the whole point of gating this one path separately is that the
# operator can later answer "did the agent ever take control of my mouse?".
AUDIT_POINTER_ITEM = "click_method={method}"
# ``tool_name`` prefix for every computer-use SEL record, so the audit trail can
# be filtered to this feature with one glob.
AUDIT_TOOL_PREFIX = "computer_use:"
ERR_NO_STATE = "no state for '{app}'. Call {tool} first."
ERR_STALE_STATE = "state for '{app}' is {age}s old."
ERR_UNKNOWN_INDEX = "element_index {index} is not in the last state for '{app}' ({count} elements)."
ERR_INDEX_DRIFT = "element_index {index} changed since the last {tool} (was {before}, now {after})."
ERR_APP_NOT_FOUND = (
    "no application with an on-screen window matches '{query}'. Call {tool} to "
    "see what is available."
)
ERR_UNKNOWN_KEY = "unknown key '{key}'."
ERR_ACTION_FAILED = "{action} on element {index} of '{app}' failed ({detail})."
ERR_UNKNOWN_CLICK_METHOD = "unknown click_method '{method}'."
# The real-pointer confinement refusal. A ``global`` click/drag is delivered by
# warping the cursor and posting to the system, which carries no pid — so the
# point must be verified to belong to the app the permits were granted for, or an
# allowed app plus coordinates over a denied one would click the denied one.
# ``{winner}`` is the guard's own reason ("; the topmost window there is ...", a held
# button, a display corner, what accessibility named), or empty. The wording says
# "not confirmed" because several of those reasons refuse a point that IS inside the
# window. Actionable on purpose: naming the app-scoped alternatives is what lets the
# model recover without the operator having to widen anything.
ERR_POINT_NOT_OWNED = (
    "refusing a real-pointer action at ({x}, {y}): a click there is not confirmed "
    "to reach the '{app}' window{winner}, and a pointer-moving click lands on "
    "whatever application is there. Use click_method 'app_post' (or 'accessibility' "
    "with an element_index), which deliver to '{app}' directly."
)
#: After why a click or a drag stopped, when a part of it had gone out. That part stays.
ERR_CLICKS_SENT = "{why}. {sent} of {count} clicks had gone out by then."
ERR_PARTLY_SENT = "{why}. A part of the {gesture} was already sent."
ERR_UNKNOWN_MOUSE_BUTTON = "unknown mouse_button '{button}'."
#: An unknown drag ``path``. Refused rather than defaulted to straight, for the same
#: reason an unknown mouse button is refused: a substituted shape draws a DIFFERENT
#: gesture than the one requested, and on a canvas that is a wrong drawing rather
#: than a slightly worse one.
ERR_UNKNOWN_DRAG_PATH = "unknown drag path '{path}'. Supported: {supported}"
#: The shape annotation on a multi-point drag's confirmation. Owned here because the
#: real driver and the SHIPPED fake both emit it, and the fake exists so a downstream
#: suite can assert on the real result shape — so a second copy of this string would
#: diverge silently, in the one place designed to be depended on. A two-point drag
#: omits it entirely: annotating "via 2 straight points" on every slider sweep would
#: describe the historical gesture as if it were a new one.
DRAG_SHAPE_NOTE = " via {count} {path} points"
#: Added by ``service`` to an ok result whose request moved the real pointer, and to a
#: refusal whose driver set ``DriverResult.moved_pointer``. Nothing puts the pointer
#: back, and the click or the drop may have brought the window under it forward, so
#: the model has to tell the user. Drivers never write this themselves.
NOTE_POINTER_MOVED = (
    "the real pointer moved and stays where the action left it, and the window under "
    "it may now be in front with keyboard focus"
)
#: Added by ``service`` to a result whose driver set ``DriverResult.took_focus``, a
#: refusal included. Nothing gives the focus back, so the user's own typing lands in
#: the target app until they click elsewhere. It names the app, never the element: a
#: key such as Tab, Return or Escape moves focus on by itself.
NOTE_FOCUS_TAKEN = (
    "the user's keyboard focus was moved into this app and stays there, so their next "
    "keystrokes go to it"
)
#: Added by ``service`` when ``DriverResult.took_focus`` is ``None``: a focus write
#: landed, but the driver could not read whether it moved the user's own focus (a
#: macOS app whose active state is unreadable, a Windows element that does not hold
#: the focus it accepted). Said rather than dropped, because a silent reply is the
#: one that misleads the user. It gives no reason, since the reason differs per driver.
NOTE_FOCUS_MAY_HAVE_MOVED = (
    "the user's keyboard focus may have been moved into this app, and if so it stays "
    "there and their next keystrokes go to it"
)
# ``app_post`` / ``global`` need a point. ``auto`` resolving to ``app_post``
# already has one by construction (that branch is only taken when x/y were
# given), so this only fires for an explicitly-named method.
ERR_POINT_REQUIRED = "click_method '{method}' clicks a screen point, so it needs both x and y."
# ``sky_click`` is a LEFT-button recipe. Its private event sequence was
# reverse-engineered for a left click and the button number is one field among nine,
# so there is no evidence the rest of the recipe is button-agnostic — a right-click
# variant would be invented, not observed. Refused rather than downgraded for the
# same reason ``AX_MENU_LADDER`` never falls back to a press: silently turning "open
# the context menu" into "activate the control" performs a DIFFERENT gesture than
# the one requested, can destroy data, and here it happens on a background window
# the operator cannot see. Enforced at the chokepoint by
# ``policy.check_method_button``, re-checked inside ``macos_skylight``.
ERR_SKY_CLICK_BUTTON = (
    "click_method 'sky_click' supports only the left mouse button (got '{button}'). "
    "Use click_method 'app_post' for a '{button}' click — it delivers to the same "
    "application through a public API."
)

# ── Overlay process (``computer_use.overlay`` / ``overlay_proc``) ──
# The overlay MUST be out of process: AppKit needs a main-thread run loop and the
# gateway's main thread is the asyncio loop. See ``overlay_proc``'s docstring.
OVERLAY_MODULE = "kiro_crew.computer_use.overlay_proc"
# NDJSON on stdin, one command per line. Kept minimal on purpose — the overlay is
# a dumb renderer and every decision (which path, how long, whether at all) is
# made in the gateway where it can be tested.
OVERLAY_CMD_KEY = "type"
OVERLAY_CMD_MOVE = "move"
OVERLAY_CMD_CLICK = "click"
OVERLAY_CMD_HIDE = "hide"
OVERLAY_CMD_QUIT = "quit"
OVERLAY_KEY_POINTS = "points"
OVERLAY_KEY_X = "x"
OVERLAY_KEY_Y = "y"
OVERLAY_KEY_MS = "ms"
OVERLAY_KEY_COUNT = "count"
# The number of the window the action addresses. The cursor is drawn only while
# that window is on screen, ordered directly above it.
OVERLAY_KEY_WINDOW = "window"
# Printed on stdout once the window exists, so the supervisor can tell "spawned"
# from "actually rendering" without polling AppKit from another process. It is
# followed by ``1`` and the overlay window's own number, or by ``0`` when there
# is no window to draw with.
OVERLAY_READY_LINE = "KIROCREW_OVERLAY_READY"
# The overlay auto-hides itself this long after the last command, so a crashed
# gateway that never sends ``hide`` cannot leave a cursor parked on the user's
# screen. The stdin-EOF exit is the primary guarantee; this is the backstop for
# the case where the pipe stays open but nobody is writing.
OVERLAY_IDLE_HIDE_SECS = 30.0
# Run-loop slice per pumped frame. ~4ms gives >200fps headroom (measured 270fps)
# while still yielding to AppKit so the window actually composites.
OVERLAY_FRAME_SLICE_SECS = 0.004
# Idle poll slice when there is nothing to animate: long enough that the process
# costs no measurable CPU, short enough that a queued command starts within a
# frame or two.
OVERLAY_IDLE_SLICE_SECS = 0.05
# Bounds on how long the supervisor waits for the child, and how long a single
# animation may hold the overlay. Both exist so a wedged AppKit cannot make a
# cosmetic subsystem hold anything.
OVERLAY_SPAWN_TIMEOUT_SECS = 5.0
OVERLAY_STOP_TIMEOUT_SECS = 2.0
# Supervisor back-off: after this many consecutive spawn/write failures the
# supervisor stops trying for the life of the process. A cursor that cannot be
# drawn is cosmetic; a respawn loop against a broken AppKit is not.
OVERLAY_MAX_FAILURES = 3
# NSWindow / NSApplication ABI constants used by the overlay process. Stable
# published values (mirroring how ``macos_ffi`` keeps its CF/CG constants beside
# the FFI they describe) — but they live HERE because they are configuration of
# the overlay's window, and ``overlay_proc`` must be readable as "policy from
# types, ctypes plumbing local".
NS_WINDOW_STYLE_BORDERLESS = 0
NS_BACKING_STORE_BUFFERED = 2
# NSNormalWindowLevel. The cursor lives among application windows, ordered
# directly above the window the agent acts in, so every window the user keeps
# above that one, their front app included, covers it.
NS_NORMAL_WINDOW_LEVEL = 0
# NSWindowAbove, the ordering mode for ``orderWindow:relativeTo:``.
NS_WINDOW_ABOVE = 1
# NSWindowNumberListAllApplications: ``windowNumbersWithOptions:`` lists the
# visible windows of every application on the active Space, not only this one's.
NS_WINDOW_NUMBER_LIST_ALL_APPLICATIONS = 1
# NSWindowSharingNone. THE load-bearing one: with it the overlay is invisible to
# screencapture, so the fake cursor never pollutes the screenshots the agent
# itself takes (A/B verified live: visible without it, invisible with it). The
# window list still names the window, which is why ``apps_macos`` leaves the
# overlay's own number out of the reads it makes. Never change this to 1 "so the
# user can screen-share the cursor": that would feed the agent's own decoration
# back into its observations.
NS_WINDOW_SHARING_NONE = 0
# NSApplicationActivationPolicyAccessory: no Dock icon, no menu bar, and the
# overlay never steals focus from the app being driven.
NS_ACTIVATION_POLICY_ACCESSORY = 1
# canJoinAllSpaces | stationary | ignoresCycle — the cursor follows the user
# across Spaces, does not slide with a Space switch, and never appears in
# Cmd-Tab.
NS_COLLECTION_BEHAVIOR = 1 | 16 | 64
# The drawn cursor: an arrow outline in TOP-LEFT glyph points, tip first, filled
# with a tint and edged in white. The child draws it rather than taking the system
# arrow, so the agent's cursor never reads as the user's own pointer. The tip is
# the hot spot, so it lands exactly on the point an action names.
CURSOR_GLYPH_WIDTH = 22.0
CURSOR_GLYPH_HEIGHT = 30.0
CURSOR_GLYPH_OUTLINE: tuple[tuple[float, float], ...] = (
    (3.0, 3.0),
    (3.0, 24.0),
    (8.5, 19.0),
    (12.0, 27.0),
    (15.0, 25.8),
    (11.5, 18.0),
    (18.5, 18.0),
)
CURSOR_HOTSPOT_X = CURSOR_GLYPH_OUTLINE[0][0]
CURSOR_HOTSPOT_Y = CURSOR_GLYPH_OUTLINE[0][1]
# The glyph's sRGB fill and the width of its white edge, in points.
CURSOR_TINT_RGB: tuple[float, float, float] = (0.0, 0.48, 1.0)
CURSOR_EDGE_WIDTH = 1.5
# Screen fallback when no display can be measured. Used only to clamp a point
# into something finite; the overlay is cosmetic so an approximate clamp on an
# exotic display setup is strictly better than refusing to draw.
FALLBACK_SCREEN_WIDTH = 1920.0
FALLBACK_SCREEN_HEIGHT = 1080.0


# ── Exceptions ──


class PolicyStateError(ValueError):
    """A present policy field is malformed in a way that would FAIL OPEN.

    Raised only for fields whose empty value means "unrestricted", so a typo cannot
    quietly convert a restriction into a grant. The dispatcher turns this into a
    refusal naming the file, which is actionable for the operator and discloses
    nothing to the model.
    """


class ComputerUseError(Exception):
    """Base class for every computer-use failure.

    Platform drivers raise these; the backend seam converts them into a
    ``DriverResult(ok=False, ...)`` so no exception crosses the MCP dispatch
    boundary and a driver failure can never kill the sidecar's worker thread.
    """


class ComputerUseUnsupported(ComputerUseError):
    """The current platform (or process) cannot drive computer use at all."""


class PartialPointerGesture(ComputerUseUnsupported):
    """A pointer gesture of which only a part went out, which the message says.

    ``pointer_moved`` says whether that part moved the operator's real pointer. The
    driver reports it as ``DriverResult.moved_pointer``, so the refusal still tells the
    model the pointer stays where that part left it.
    """

    def __init__(self, message: str, *, pointer_moved: bool) -> None:
        super().__init__(message)
        self.pointer_moved = pointer_moved


class ComputerUseDenied(ComputerUseError):
    """A policy, governance ceiling, or the primary enable refused the call."""


class KeyParseError(ComputerUseError):
    """A ``press_key`` spec named an unknown key or modifier."""


class StaleIndex(ComputerUseError):
    """A cached snapshot is missing, expired, or its element indices drifted."""


class NoSuchLaunchTarget(ComputerUseError):
    """No installed application matched a ``computer_launch_app`` query.

    Its own type so a driver can distinguish "not installed" — where naming the
    catalog rule is the useful reply — from "installed but refused", where the
    specific rule is, without matching on prose.

    ``near`` carries substring matches as SUGGESTIONS. They are never launch targets
    (resolution is prefix-only, because a short fragment matching inside a long name is
    a coincidence rather than an intent), but a model that typed ``paint`` against an
    installed ``mspaint`` needs the real name to recover — and inventing one is the
    retry that cannot work.

    Lives HERE rather than in either resolver because both need it and the two must
    agree: the drivers branch on the TYPE to choose between two refusal strings, so a
    per-module copy would make a Windows driver blind to a macOS resolver's raise (and
    vice versa) the moment either module were reused.
    """

    def __init__(self, near: str = "") -> None:
        super().__init__(near)
        self.near = near


class AmbiguousLaunchTarget(ComputerUseError):
    """Several installed applications matched one ``computer_launch_app`` query.

    Raised rather than resolved to the first match: launching the wrong application is
    not something the model can undo. Shares :class:`NoSuchLaunchTarget`'s home for the
    same reason.
    """

    def __init__(self, names: str, count: int) -> None:
        super().__init__(names)
        self.names = names
        self.count = count


class TurnFence:
    """The latest turn each session used or released one thing in: an earlier one is late.

    A turn's number only rises (``live_source.DrivingRegistry``). Not thread-safe: its owner
    asks under the lock that guards the thing itself.
    """

    def __init__(self) -> None:
        self._latest: dict[str, int] = {}

    def late(self, session_key: str, turn: int | None) -> bool:
        """Whether a later turn than *turn* was here; else *turn* is the latest now.

        A call with no number (``kirocrew computer call``) is never late.
        """
        latest = self._latest.get(session_key, 0)
        if turn is None or turn == latest:
            return False
        if turn < latest:
            return True
        # Last in the dict, so the first one is the session whose turn is the oldest.
        self._latest.pop(session_key, None)
        self._latest[session_key] = turn
        if len(self._latest) > MAX_FENCED_SESSIONS:
            del self._latest[next(iter(self._latest))]
        return False


# ── Frozen data containers ──


@dataclass(frozen=True)
class AppRef:
    """An application resolved from the on-screen window list.

    Resolution is ALWAYS via the window list, never ``pgrep``: a ``pgrep -n``
    match returns short-lived helper processes (a Chrome/Slack helper answered
    ``kAXErrorCannotComplete`` to every attribute read while the real browser
    had a different pid). The pid that owns a visible, layer-0 window is the
    one whose accessibility tree is populated.

    ``anchor`` says what the identity rests on (an ``ANCHOR_*`` kind) and
    ``image_path`` is the program file a Windows window's process was created from,
    as the kernel reports it. An ``allowed_apps`` entry matches an anchored ref only
    when the driver vouches for that anchor (see ``app_identity``); ``key``,
    ``window_key`` and ``label`` do not read either field.

    ``program_bundle_id`` is the id of a macOS ``.bundle`` that is not an application,
    for a program with no ``.app`` above it. Only the deny paths of ``policy`` read it.
    It is no part of ``bundle_id``, ``key`` or ``label``, so name resolution and the
    allow-list answer as they do for a program with no id. A listing shows such a
    program by its name, and leaves it out when a deny refuses it by that id.
    """

    name: str
    pid: int
    bundle_id: str = ""
    window_id: int = 0
    window_title: str = ""
    anchor: str = ANCHOR_UNSET
    image_path: str = ""
    program_bundle_id: str = ""
    #: Its window is on another macOS Space: a desktop the person does not have on screen.
    other_space: bool = False
    #: Why its window is on no desktop at all: an ``OFF_*`` value, or ``""``. macOS only.
    off_screen: str = ""
    #: What names this one window of its app in ``app`` (``TextEdit#4312``), or ``""``.
    named: str = ""
    #: How many more windows its app has on another desktop that cannot be named from this one.
    more_away: int = 0
    #: Not all of its windows could be looked at, so some may have no name in the list.
    windows_cut: bool = False

    @property
    def key(self) -> str:
        """Stable APP-IDENTITY key: bundle id when known, else process name.

        Deliberately window-agnostic — it answers "which application is this?", which
        is the right granularity for the denylist and the operator's allow/deny
        patterns (an operator who blocks Terminal means every Terminal window). It is
        NOT the snapshot cache key: see :attr:`window_key`.
        """
        return (self.bundle_id or self.name).strip().lower()

    @property
    def window_key(self) -> str:
        """Snapshot cache key: the app identity PLUS the specific window.

        Element indices address one WINDOW's accessibility tree, so keying the cache
        by application alone aliased distinct windows of the same app: snapshot
        document A, focus document B, and the follow-up action —
        which re-resolves to B — retrieved A's cached tree. The fingerprint check
        cannot catch that, because two documents of the same app routinely have
        identically-shaped toolbars, so ``role|subrole|title`` at a given index
        matches and the action mutates the wrong document.

        ``pid`` is included as well as ``window_id``: the window id is only unique
        within a session, and a relaunched app can reuse one. Together they cannot
        alias two live windows.
        """
        return f"{self.key}#{self.pid}#{self.window_id}"

    @property
    def label(self) -> str:
        """Human/model-facing identity, e.g. ``com.apple.finder (pid 1041)``."""
        return f"{self.bundle_id or self.name} (pid {self.pid})"


@dataclass(frozen=True)
class LaunchScript:
    """The script a Linux launch runs, as ``/proc`` reports only its interpreter's name."""

    #: The absolute paths its command line may name it by; empty when none identifies it.
    words: frozenset[str]
    #: The names ``/proc/<pid>/exe`` may give the interpreter.
    interpreters: frozenset[str]
    #: The entry itself starts the interpreter (``Exec=python3 app.py``), so
    #: ``LaunchIdentity.key`` is the interpreter's name and identifies no app.
    interpreter_led: bool = False


@dataclass(frozen=True)
class LaunchIdentity:
    """What a launch target is called, BEFORE any process exists.

    The pre-spawn counterpart of :class:`AppRef`, and it exists because a launch and a
    running application are not named the same way. A launch is requested by DISPLAY
    name (``notepad``), while the identity the OS reports once the process exists —
    ``notepad.exe`` on Windows, ``com.apple.TextEdit`` on macOS — is what every other
    computer-use refusal shows an operator, and therefore the spelling their
    ``extra_denied_apps`` entry naturally carries.

    So a pre-spawn check that knows only the display name silently fails to match the
    operator's own rule, and the deny takes effect one step too late: after the process
    is running. The resolver already knows the other spelling (the catalog key is what
    it matched), so it is carried here rather than rediscovered.

    ``key`` is that OS identity, empty when the platform has no second spelling.
    :meth:`as_app_ref` is how it reaches the policy. ``script`` only finds the
    launched app's window; the policy never reads it.
    """

    display: str
    key: str = ""
    script: "LaunchScript | None" = None

    def as_app_ref(self) -> "AppRef":
        """The :class:`AppRef` ``policy.check_app`` should be asked about.

        Both names are carried, in the fields the policy reads them from: ``name`` is
        the display name and ``bundle_id`` the OS identity, exactly as a RUNNING
        application presents them. That is what makes one ``check_app`` call give the
        right answer on both halves of the policy, and it is why this is one ref rather
        than a check per name:

        * a DENY matches either field, so denying either spelling refuses the launch —
          the union, which is the bug this type exists to fix;
        * an ALLOW-list passes when either field matches, so an operator who
          allow-listed one spelling is not defeated by the other failing the same list.
          Checking each name separately and refusing on any refusal would have made a
          non-empty ``allowed_apps`` naming ``mspaint.exe`` refuse ``mspaint``.

        ``window_title`` carries the display name so the self-target title rule (which
        is a substring test, and the only reason the field is consulted) can still fire
        on a launch. ``pid`` is 0 because there is no process yet, and the anchor is
        ``ANCHOR_LAUNCH_TARGET``, so an allowed-apps match also asks the driver.
        """
        return AppRef(
            name=self.display,
            pid=0,
            bundle_id=self.key or self.display,
            window_title=self.display,
            anchor=ANCHOR_LAUNCH_TARGET,
        )


def is_word(text: str) -> bool:
    """Whether *text* can say what a control does. An arrow, a number, an "X" or a "[X]" does not;
    one letter of Chinese, a wide one, does. Only its letters count, and the vowel signs that
    Hindi, for one, writes after them."""
    letters = [one for one in text if one.isalpha() or unicodedata.category(one) == "Mc"]
    return len(letters) > 1 or any(unicodedata.east_asian_width(one) == "W" for one in letters)


def is_sign(role: str, text: str) -> bool:
    """Whether *text* is no word for what a Mac's button, by its *role*, does. Blanks alone are
    none: a button that has them is read as anything else is."""
    return role == "AXButton" and not is_word(text) and not text.isspace()


#: The elements that a press turns on or off.
TOGGLE_ROLES: frozenset[str] = frozenset({"AXCheckBox", "AXRadioButton"})
TOGGLE_SUBROLES: frozenset[str] = frozenset({"AXSwitch", "AXToggle"})
#: The subrole of a tab, whose role is a radio button's.
TAB_SUBROLE = "AXTabButton"


@dataclass(frozen=True)
class ElementRec:
    """One node of a rendered accessibility tree, addressed by ``index``.

    ``subrole`` and ``secure`` are MANDATORY fields, not conveniences: macOS
    reports a password box as ``role='AXTextField'`` with
    ``subrole='AXSecureTextField'`` and a readable value, so ``secure`` is the
    only reliable signal that a value must never be rendered and that input
    must be refused. ``secure`` is set by the driver from BOTH attributes.
    """

    index: int
    role: str
    subrole: str = ""
    title: str = ""
    value: str = ""
    actions: tuple[str, ...] = ()
    depth: int = 0
    secure: bool = False
    enabled: bool = True
    #: ``(x, y, width, height)`` in WINDOW-LOCAL coordinates, or ``None`` when the
    #: element exposes no geometry (ordinary — an off-screen row, a background app's
    #: menu item) or the window's own rect was unavailable.
    #:
    #: Window-LOCAL, not screen: the screenshot the model may also be looking at is
    #: a crop of this window, so a screen-absolute rect could not be related to
    #: anything the model can see. It also makes the number stable when the user
    #: drags the window between two turns.
    frame: "tuple[float, float, float, float] | None" = None
    #: Rendered trait words (``selected``, ``expanded``, ``editable``). Derived at
    #: walk time from tri-state AX reads; an empty tuple means "no traits observed",
    #: never "traits unknown".
    traits: tuple[str, ...] = ()
    #: True when this record is the app's focused element (``AXFocusedUIElement``).
    #: At most one record per snapshot carries it.
    focused: bool = False
    #: macOS: whether a switch (:attr:`toggles`) is on. ``None`` for every other element, and
    #: for a switch that did not say or is in between. Windows: the same for one that shows
    #: another value; else, and on Linux, the value is ``1`` or ``0``.
    on: "bool | None" = None
    #: A switch that is in between, as a box over a list that is ticked in part.
    mixed: bool = False
    #: macOS: :attr:`value` is the element's description, which it has instead of a value. No
    #: tool's text shows this.
    described: bool = False
    #: macOS: a button shows only a sign, as "\u27a4" or "1", and :attr:`value` is the text beside it.
    beside_sign: bool = False
    #: Linux: the title can be what a person typed, since some fields give their text as their
    #: name. So it is for a field whose text did not answer, or whose name changed while the
    #: two were read, and for what says that it can be edited and offers no text to edit.
    unread: bool = False
    #: macOS: the number that the app gave as the value, as a cell of a sheet can. :attr:`value`
    #: is no such number, so no tool's text shows it.
    number: "float | None" = None
    #: Windows: where the breadth-first walk reached this element, wrappers counted.
    #: The element lookup walks to it. -1 for a record no Windows walk made.
    walk_position: int = -1
    #: Windows: which child it is at every level below the window, in the app's own order.
    #: A scrolled long list reads other rows at the same ``walk_position``.
    walk_place: tuple[int, ...] = ()
    #: Windows: the indices of the listed containers above this element, nearest first.
    containers: tuple[int, ...] = ()
    #: Keys of the title and the value the app gave (``render.known_by``), when those here
    #: are not they.
    identity: "tuple[str, str] | None" = None

    @property
    def short_role(self) -> str:
        """Compact role for rendering: ``AXButton`` -> ``button``."""
        role = self.role[2:] if self.role.startswith("AX") else self.role
        return role.lower() if role else "?"

    @property
    def iconic(self) -> bool:
        """macOS: the title of a button does not say what it does, and its :attr:`value` does: its
        description, or a word that it shows."""
        return is_sign(self.role, self.title) and is_word(self.value)

    @property
    def toggles(self) -> bool:
        """A press turns it on or off, so what a press does depends on how it is now."""
        return self.role in TOGGLE_ROLES or self.subrole in TOGGLE_SUBROLES

    @property
    def on_state(self) -> str:
        """:attr:`on` and :attr:`mixed` in a word, ``""`` when it did not say. A tab, which
        macOS has as a radio button, is selected or not."""
        if self.mixed or self.on is None:
            return "mixed" if self.mixed else ""
        if self.subrole == TAB_SUBROLE:
            return TRAIT_SELECTED if self.on else f"not {TRAIT_SELECTED}"
        return "on" if self.on else "off"


@dataclass(frozen=True)
class ListRows:
    """The rows in view of a list that a macOS walk read no others of (``item_list_macos``)."""

    #: The app's bundle id, and what the list is known by.
    app: str
    who: str
    #: Which rows, counted from 0, and how many there were.
    start: int
    stop: int
    total: int


@dataclass(frozen=True)
class Snapshot:
    """One accessibility walk of one application window, plus optional pixels.

    ``captured_at`` is a ``time.monotonic()`` reading — never wall clock, so a
    clock adjustment cannot make a stale snapshot look fresh (or a fresh one
    look expired).

    ``image_jpeg`` holds the encoded bytes exactly as the backend produced
    them; ``image_path`` is set once those bytes have been persisted to the
    screenshot dir. A backend MAY return bytes without a path (the persisting
    layer then fills it in via ``dataclasses.replace``), and only ``image_path``
    is ever relayed to the model — the bytes themselves never reach a result.
    """

    app: AppRef
    elements: tuple[ElementRec, ...] = ()
    window_title: str = ""
    #: The title that the window had before its rows were read, from a driver that reads it then
    #: and once more at the end, for ``window_title``. Only the target policy is asked about it.
    walked_title: str = ""
    captured_at: float = 0.0
    truncated: bool = False
    depth_truncated: bool = False
    #: Why a truncated walk stopped: a ``walk_stop`` code, or ``""`` when unknown.
    walk_stop: str = ""
    #: Branches of the tree a walk stopped by its time limit had not read.
    walk_pending: int = 0
    has_secure: bool = False
    image_jpeg: bytes = b""
    image_path: str = ""
    image_width: int = 0
    image_height: int = 0
    #: Why a REQUESTED capture attached no image: an ``OMITTED_*`` code stamped by
    #: the backend's capture step or the service spool, or ``""`` when an image is
    #: present or no capture ran. A code, never the note itself, so nothing a
    #: backend writes here reaches the model verbatim: ``render._render_image_note``
    #: maps it through ``IMAGE_OMITTED_NOTES`` after the secure and truncated
    #: refusals, which keep precedence, and only when ``walk_budget`` says an image
    #: was wanted.
    image_omitted: str = ""
    #: The target window's screen rect ``(x, y, width, height)``, top-left origin —
    #: the origin every :attr:`ElementRec.frame` is expressed relative to. ``None``
    #: when the window list carried no usable bounds, in which case element frames
    #: are ``None`` too rather than silently screen-absolute.
    window_bounds: "tuple[float, float, float, float] | None" = None
    #: The user's current text selection inside the focused element. Empty when there is no selection, when the focused
    #: element is secure, or when nothing is focused.
    selected_text: str = ""
    #: The text the selection lies in, when the walk could read it: read with the rest for
    #: credentials (``render.cleaned``), and not kept.
    selected_from: str = ""
    #: Where the selection starts in the focused element and its length, 0 for a caret alone.
    #: ``None`` where the walk did not read it, as in a password field. Only compared.
    caret: "tuple[int, int] | None" = None
    #: The tree budget this snapshot was actually WALKED at, stamped by
    #: ``service.snapshot``. The drift-verification re-walk reads it so it re-walks
    #: the same tree the model was shown: verifying a snapshot taken at
    #: ``max_tree_nodes=2001`` against the 1200 config default made every element
    #: above 1200 permanently un-actionable ("changed since the last
    #: computer_get_state … now no element at that index"), and re-snapshotting
    #: reproduced the same refusal — a loop with no way out on a documented happy
    #: path (the schema advertises up to 5000 and the Settings copy says to raise it
    #: for dense apps). ``None`` for a snapshot a backend built directly, in which
    #: case the caller's own request is used.
    walk_budget: "SnapshotRequest | None" = None
    #: macOS: whether the app was in front as this read began; ``None`` when that is not known.
    in_front: "bool | None" = None
    #: macOS: how often each kind of press had been made as this read began
    #: (``desktop_agent.hold.count_presses``). ``()`` when that could not be told, ``None`` from
    #: a driver that does not count.
    presses: "tuple[int, ...] | None" = None
    #: macOS: the window shows a web page, which is redrawn only on the desktop the person sees.
    web_page: bool = False
    #: Such a window is not known to be there: :data:`PAGE_OFF_SCREEN` or
    #: :data:`PAGE_PLACE_UNKNOWN`. No picture is taken then: it can show what the page, and so
    #: this tree, holds no more.
    page_unseen: str = ""
    #: ``elements`` are fewer than the walk read: the reply had no room for the rest.
    narrowed: bool = False
    #: The whole walk of a ``narrowed`` snapshot: what tells two elements apart is read
    #: here. Only an index in ``elements`` can be named.
    walked: tuple[ElementRec, ...] = ()
    #: The numbers that the items of a menu had which was open in the state before this one, or
    #: before the reads since. The next Return on one means that item, not what has it now.
    menu_was: "frozenset[int]" = frozenset()
    #: macOS: the rows of a list of which this walk read no others, for ``walk_budget``, and
    #: how many others there were.
    rows: "ListRows | None" = None
    rows_unread: int = 0
    #: Which walk this is. What is left of one, cleaned or cut to a reply, keeps its number; the
    #: time does not tell two apart where the clock moves in steps.
    walk: int = field(default_factory=itertools.count(1).__next__, repr=False, compare=False)
    #: The app's name, its bundle id and the window title as a reply shows them, once no
    #: credential is left in them, the rows and the selection (``render.cleaned``).
    heading: "tuple[str, str, str] | None" = None

    @property
    def key(self) -> str:
        """Index key — the WINDOW this snapshot's element indices belong to.

        ``AppRef.window_key``, not ``AppRef.key``: the indices are meaningless
        against a different window of the same application.
        """
        return self.app.window_key


#: ``EffectFact.readback``: the element read back the state the action wrote.
READBACK_MATCHED = "matched"
#: The element read back the state it had before the action.
READBACK_UNCHANGED = "unchanged"
#: A read failed or ran past its budget, or read back neither of those states.
READBACK_INCONCLUSIVE = "inconclusive"
#: The action itself got no answer before its timeout, so nothing was read back and
#: the action may still have landed.
READBACK_TIMED_OUT = "timed_out"
#: ``EffectFact.surface``: a native control, whose readback is its own state.
SURFACE_NATIVE = "native"
#: Web content, whose readback echoes a write whether or not the page took it.
SURFACE_WEB = "web"
#: A document window, where an accessibility write leaves the edit unregistered.
SURFACE_DOCUMENT = "document"


@dataclass(frozen=True)
class EffectFact:
    """What a driver read back after a mutation: evidence, never words.

    ``readback`` is a ``READBACK_*`` code and ``surface`` a ``SURFACE_*`` one, and
    ``same_handle`` is True only when the read went through the element the driver
    wrote. ``effect.py`` alone words a fact, and never above what it carries.
    """

    readback: str
    same_handle: bool
    surface: str = SURFACE_NATIVE


@dataclass(frozen=True)
class DriverResult:
    """The uniform return of every :class:`~backend.ComputerUseBackend` method.

    A single result type (rather than per-method returns plus exceptions) is
    what lets ``UnsupportedBackend`` answer every method with the same typed
    refusal, and what keeps driver failures from propagating as exceptions into
    the MCP stdio loop. ``text`` is already-final prose: on ``ok=False`` it is
    the refusal/error reason WITHOUT the ``Error: `` prefix (the dispatch layer
    adds it once, so the prefix can never be doubled or forgotten).

    ``took_focus`` is True when a keyboard verb moved the operator's own keyboard
    focus to the addressed element, on a refusal that came after the focus write as
    well as on a success. ``None`` means the focus write landed but the driver could
    not read whether it moved the operator's own focus (a macOS app whose frontmost
    state is unreadable, or a Windows element that accepted ``SetFocus`` and does not
    hold the focus afterwards), which is said as a possible take rather than dropped.

    ``moved_pointer`` is True on a REFUSED pointer gesture whose delivered part still
    moved the real pointer (a ``SendInput`` batch cut after its aiming move, or a
    travel point or release refused after one). An ok result needs no flag: the
    service reads a pointer move from the request.

    The driver only reports both: ``service`` adds the one sentence for each, so
    ``text`` never says either itself. ``effect`` is the same: what an ok mutation
    read back, or ``None`` when it read nothing back, for ``service`` to word.

    ``unsupported`` is True on a refusal of an action that the element does not take, so
    nothing was done and another way to the same end can be tried.
    """

    ok: bool
    text: str = ""
    apps: tuple[AppRef, ...] = ()
    app: AppRef | None = None
    snapshot: Snapshot | None = None
    took_focus: "bool | None" = False
    moved_pointer: bool = False
    effect: "EffectFact | None" = None
    unsupported: bool = False
    #: A launch's result: the app read as in front before it was launched (a running
    #: app with no window), so its being in front afterwards is not a focus take.
    was_front: bool = False


@dataclass(frozen=True)
class BackendStatus:
    """Whether this backend can drive computer use here, and why not if it can't."""

    supported: bool
    platform_id: str
    reason: str = ""


@dataclass(frozen=True)
class PermissionProbe:
    """ADVISORY macOS permission hints for the Settings UI.

    Never a gate. The app a user should actually grant is not part of a driver's
    answer: macOS attributes a TCC grant to the process it holds responsible for the
    tree (the packaged app, or the terminal that launched a dev gateway) rather than
    to the sidecar that asks, and
    :func:`~kiro_crew.computer_use.permissions.responsible_app` reads that.
    """

    accessibility: str = PERMISSION_UNKNOWN
    screen_recording: str = PERMISSION_UNKNOWN


@dataclass(frozen=True)
class PolicyConfig:
    """The operator-controlled target policy, read from the keystone state file.

    ``allowed_apps`` is an optional allow-list (empty = every app that is not
    denied). An entry matches a name, and on Windows it covers a window only when the
    program file Windows reports for it is installed where this account cannot change
    it (``app_identity``). ``extra_denied_apps`` can only ADD to the built-in denylist;
    there is deliberately no mechanism to remove a built-in entry, so the
    floor in ``policy.py`` cannot be edited away from the dashboard.

    ``bot_name`` is the one field that does not come from the keystone: it is
    ``dashboard.bot_name`` from ``config.json``, the name the dashboard puts in its
    browser tab title. It can only ADD the self-dashboard refusal, never remove one.
    """

    allowed_apps: tuple[str, ...] = ()
    extra_denied_apps: tuple[str, ...] = ()
    bot_name: str = ""

    @classmethod
    def from_state(cls, state: Mapping[str, Any]) -> "PolicyConfig":
        """Build from a (possibly hand-edited) state mapping — never raises."""
        return cls(
            allowed_apps=_str_tuple(state.get(STATE_KEY_ALLOWED_APPS), strict=True),
            extra_denied_apps=_str_tuple(state.get(STATE_KEY_EXTRA_DENIED_APPS)),
        )


@dataclass(frozen=True)
class SnapshotRequest:
    """The budgets one ``computer_get_state`` walk must respect."""

    max_nodes: int = DEFAULT_MAX_TREE_NODES
    max_depth: int = DEFAULT_MAX_TREE_DEPTH
    text_limit: int = DEFAULT_TEXT_LIMIT
    want_image: bool = DEFAULT_ATTACH_SCREENSHOT
    image_max_px: int = DEFAULT_SCREENSHOT_MAX_PX
    image_quality: int = DEFAULT_SCREENSHOT_JPEG_QUALITY
    #: macOS: the most seconds the whole read may take, when that is less than its own limit.
    #: One that ran out of it is not whole, and its caller drops it.
    max_secs: "float | None" = None
    #: macOS: the rows of a list that an earlier walk of the window read alone. ``None`` for a
    #: walk that decides itself, which every fresh read is.
    rows: "ListRows | None" = None


@dataclass(frozen=True)
class ClickRequest:
    """One resolved click: HOW, WHERE, which button, how many times.

    A single frozen record rather than five positional driver arguments, for two
    reasons that both bit during design:

    * the method is RESOLVED before the driver is called (``auto`` never reaches
      a backend — :func:`resolve_click_method` turns it into a concrete method at
      the dispatch chokepoint), so the driver cannot accidentally re-decide it and
      pick the pointer-warping path;
    * ``point`` is ``None`` for the element-addressed form, which is what makes
      "exactly one of (element_index | x+y)" a shape the type system carries
      rather than a convention every backend re-checks.

    ``point`` is in TOP-LEFT screen coordinates, the convention the whole package
    uses. The bottom-left flip AppKit needs happens only in ``overlay_proc``.

    ``requested_method`` is the ``click_method`` the CALLER passed (``auto`` when it
    was omitted), kept only so a refusal can name the method the model chose rather
    than the one it was resolved to (the Windows driver refuses ``auto`` + coordinates
    in its own words). ``method`` stays what every gate, audit and delivery reads.
    Empty for a hand-built request.
    """

    method: str = CLICK_METHOD_ACCESSIBILITY
    point: "tuple[float, float] | None" = None
    button: str = DEFAULT_MOUSE_BUTTON
    count: int = DEFAULT_CLICK_COUNT
    requested_method: str = ""
    #: The screen point of a coordinate ``auto`` click the dispatcher resolved to the
    #: indexed control under it (``point_click``), so ``method`` is ``accessibility``
    #: and ``point`` is ``None``. The backend re-checks its window owns it before acting.
    resolved_from: "tuple[float, float] | None" = None
    #: A control is at the point of this coordinate ``auto`` click, but not as the session's last
    #: state has it, so it is sent as an event and the result says to read the window again.
    another_there: bool = False
    #: That control itself (``point_click.PointHit.itself``), for a yes that is for it alone, and
    #: its ``PointHit.text``.
    resolved_to: "int | tuple[int, ...] | None" = None
    resolved_text: str = ""
    #: Only this control was judged, or allowed by a person, so no other one is pressed in its
    #: place.
    for_it_alone: bool = False

    @property
    def moves_pointer(self) -> bool:
        """True when this click warps the operator's physical cursor.

        The single predicate every gate, audit and refusal site reads, so "which
        method moves the pointer" is decided in exactly one place.
        """
        return self.method in POINTER_MOVING_METHODS


@dataclass(frozen=True)
class DragRequest:
    """One drag: two endpoints, a button, and the SHAPE of the path between them.

    Coordinate-only by construction — there is no element form of a drag, because
    a drag's meaning IS the path between two points (a canvas stroke, a slider
    sweep, a range selection) and no accessibility action expresses it.

    ``steps`` and ``path`` are what make a STROKE expressible rather than only a
    line: an application samples the pointer as it moves, so a drag that visits one
    intermediate point can only ever draw a straight segment no matter what the
    caller meant. They default to the straight single-step form, which is what a
    slider sweep and a range selection want and what every existing caller gets.

    Both points are TOP-LEFT screen coordinates. ``moves_pointer`` mirrors
    :attr:`ClickRequest.moves_pointer` so the gate can treat the two uniformly.
    """

    start: tuple[float, float]
    end: tuple[float, float]
    method: str = CLICK_METHOD_APP_POST
    button: str = DEFAULT_MOUSE_BUTTON
    #: How many segments the path is divided into. ``1`` means the endpoints only.
    steps: int = DEFAULT_DRAG_STEPS
    #: ``straight`` (interpolate the chord) or ``curved`` (bow it, see
    #: ``cursor_motion.build_path``).
    path: str = DEFAULT_DRAG_PATH

    @property
    def moves_pointer(self) -> bool:
        """True when this drag warps the operator's physical cursor."""
        return self.method in POINTER_MOVING_METHODS


@dataclass(frozen=True)
class DeniedApp:
    """One entry of the built-in target denylist, with its category + rationale.

    The rationale travels with the rule so the Settings panel and the refusal
    text can both explain WHY a target is blocked without duplicating prose.
    """

    category: str
    reason: str
    bundle_prefixes: tuple[str, ...] = field(default_factory=tuple)
    name_substrings: tuple[str, ...] = field(default_factory=tuple)
    # Matched against the resolved WINDOW TITLE, not the app identity. Needed
    # because a host application can display someone else's UI: KiroCrew's own
    # dashboard served in a browser tab has Chrome's bundle id and Chrome's process
    # name, so a bundle/name rule cannot see it. Only ever used
    # to ADD a refusal — a title match can never lift a bundle match.
    title_substrings: tuple[str, ...] = field(default_factory=tuple)


def _str_tuple(raw: Any, *, strict: bool = False) -> tuple[str, ...]:
    """Coerce hand-edited JSON into a tuple of non-empty lowercase strings.

    Defensive on purpose: the state file is operator-edited, so a scalar, a
    ``null``, or a list containing dicts must degrade to a usable value rather
    than raise inside a security check.

    ``strict`` inverts the disposition for a field where the empty tuple MEANS
    "unrestricted". Returning ``()`` for a malformed ``allowed_apps`` (say the
    operator wrote ``"Preview"`` instead of ``["Preview"]``) silently converts a
    restriction into no restriction at all — a typo that widens the ceiling. In
    strict mode a present-but-malformed value raises :class:`PolicyStateError`
    instead, which the caller turns into a refusal: an operator who tried to
    restrict something gets an error, never an accidental grant. An ABSENT value is
    still fine in both modes — that is the documented "no allow-list" case.
    """
    if raw is None:
        return ()
    if not isinstance(raw, list):
        if strict:
            raise PolicyStateError(
                "allowed_apps must be a JSON list of strings; a malformed value "
                "would silently remove the restriction it was meant to express"
            )
        return ()
    out: list[str] = []
    for item in raw:
        if isinstance(item, str) and item.strip():
            out.append(item.strip().lower())
        elif strict:
            # A LIST whose items are malformed is the same widening bug as a
            # non-list, and the list check above does not catch it:
            # ``[{"name": "Preview"}]`` is a list, every item is dropped, and the
            # result is the empty tuple that MEANS "unrestricted". So strict mode
            # has to refuse per ITEM, not just per container.
            raise PolicyStateError(
                "every allowed_apps entry must be a non-empty string; a malformed "
                "entry would silently remove the restriction it was meant to express"
            )
    return tuple(out)
