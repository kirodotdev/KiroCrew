"""The computer-use tool names, and the vocabulary and bounds of a call's arguments.

``types`` re-exports every name defined here and stays the import path callers use.
This module imports nothing of the package when it runs, and of the standard library
only ``dataclasses``, for :class:`WindowRef`, and ``typing``, so it loads the same way on
every platform. Only the type checker reads ``types.AppRef``, the identity a window
reference can carry.

It holds the MCP tool names and their read and mutate classes, the click methods and
which of them move the real pointer, the Windows named actions, the mouse buttons, the
screen-coordinate and click-count bounds, the drag path shapes and step bounds, the
tree-walk budgets and argument length caps the tool schemas validate, the scroll
directions and page bounds, and the window reference a window listing returns.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.computer_use.types import AppRef

# ── MCP tool names (server ``kirocrew-computer``) ──
# All prefixed ``computer_`` so a browser tool can never collide with one of
# these in a shared allowlist.
TOOL_LIST_APPS = "computer_list_apps"
TOOL_LIST_WINDOWS = "computer_list_windows"
TOOL_LAUNCH_APP = "computer_launch_app"
TOOL_GET_STATE = "computer_get_state"
TOOL_CLICK = "computer_click"
TOOL_DRAG = "computer_drag"
TOOL_TYPE_TEXT = "computer_type_text"
TOOL_PRESS_KEY = "computer_press_key"
TOOL_SET_VALUE = "computer_set_value"
TOOL_SCROLL = "computer_scroll"
TOOL_PERFORM_ACTION = "computer_perform_action"
TOOL_END_TURN = "computer_end_turn"

# Read-only tools: observation only, no input synthesis. ``computer_end_turn``
# is control-plane (it drops cached snapshots) and is neither read nor mutate.
#
# ``computer_launch_app`` is deliberately NOT here: it starts a process, which is
# the most consequential thing in this tool set and the opposite of read-only.
# ``computer_list_windows`` only reads but is not here either: see
# ``MUTATING_TOOLS``.
READ_ONLY_TOOLS: frozenset[str] = frozenset({TOOL_LIST_APPS, TOOL_GET_STATE})
# The tools the desktop agent's hold refuses in a paused, stopped or other-chat
# run (``desktop_agent.hold``): every tool that synthesizes input into another
# application's window, plus the two below, which synthesize none. The approval
# gate does not read this set. It reads the class table
# (``governance._CU_ACTION_CLASSES``) through ``_cu_read_only_auto_approve``,
# which passes a host-trusted ``kirocrew-computer`` call of a tool classed
# ``observe`` while Computer Use is on.
#
# ``computer_launch_app`` is here because starting a process is the largest change
# to the world outside Kiro Crew the tool set can make. Leaving it out would have
# put the one verb that creates a process on the same footing as reading a tree.
#
# ``computer_list_windows`` only reads and changes nothing outside Kiro Crew. It is
# here so that the hold refuses it as it refuses the input tools. It has no row in
# the class table, so its class is the default, ``mutate``, and
# ``_cu_read_only_auto_approve`` does not pass it: a listing call gets no
# auto-approval where ``computer_list_apps`` and ``computer_get_state`` get one
# from that helper. The gate's kind check comes before the helper and auto-approves
# a call of ACP kind ``read`` or ``fetch`` whichever tool it names, the listing
# included. It acts on no app, so the dispatcher never takes the listed app as the
# run's target (``tools._dispatch``).
MUTATING_TOOLS: frozenset[str] = frozenset(
    {
        TOOL_LAUNCH_APP,
        TOOL_LIST_WINDOWS,
        TOOL_CLICK,
        TOOL_DRAG,
        TOOL_TYPE_TEXT,
        TOOL_PRESS_KEY,
        TOOL_SET_VALUE,
        TOOL_SCROLL,
        TOOL_PERFORM_ACTION,
    }
)
ALL_TOOLS: tuple[str, ...] = (
    TOOL_LIST_APPS,
    TOOL_LIST_WINDOWS,
    TOOL_LAUNCH_APP,
    TOOL_GET_STATE,
    TOOL_CLICK,
    TOOL_DRAG,
    TOOL_TYPE_TEXT,
    TOOL_PRESS_KEY,
    TOOL_SET_VALUE,
    TOOL_SCROLL,
    TOOL_PERFORM_ACTION,
    TOOL_END_TURN,
)

# ── Click methods (the ``click_method`` argument vocabulary) ──
# How a click reaches the target. All five of the reference implementation's
# methods. Four are built on PUBLIC APIs; ``sky_click`` alone needs the private
# SkyLight framework and is quarantined in ``macos_skylight`` — see that module for
# why the trade is made and how it degrades when Apple removes a symbol.
CLICK_METHOD_AUTO = "auto"
CLICK_METHOD_ACCESSIBILITY = "accessibility"
CLICK_METHOD_APP_POST = "app_post"
# The PRIVATE SkyLight path: clicks a window that is BEHIND other windows, without
# raising it and without moving the pointer. The one method whose implementation
# touches undocumented ABI, quarantined in ``macos_skylight``. Like ``global`` it
# must be NAMED — ``auto`` never resolves onto it, because a click has a public path to
# fall back on. The keyboard verbs have no method to name and none that does not damage
# text, so they borrow a window through the same module unasked
# (``macos_skylight.key_window``).
CLICK_METHOD_SKY_CLICK = "sky_click"
CLICK_METHOD_GLOBAL = "global"
CLICK_METHODS: tuple[str, ...] = (
    CLICK_METHOD_AUTO,
    CLICK_METHOD_ACCESSIBILITY,
    CLICK_METHOD_APP_POST,
    CLICK_METHOD_SKY_CLICK,
    CLICK_METHOD_GLOBAL,
)
DEFAULT_CLICK_METHOD = CLICK_METHOD_AUTO
# Methods that MOVE THE OPERATOR'S REAL POINTER (``CGWarpMouseCursorPosition``
# plus a global ``CGEventPost``). ``auto`` is deliberately absent and must NEVER
# be added: the model has to NAME a pointer-warping method for the cursor to move
# at all, and an implicit resolution onto one would let it take the mouse without
# ever asking. That naming requirement is what the Settings copy discloses.
POINTER_MOVING_METHODS: frozenset[str] = frozenset({CLICK_METHOD_GLOBAL})

# ── Windows named actions ──
# The vocabulary ``computer_perform_action`` accepts on the Windows driver, and the
# vocabulary ``ElementRec.actions`` publishes there. It lives HERE rather than in
# ``windows_driver`` because both ends need it: ``snapshot_windows`` advertises the
# names and the driver serves them, and the driver already imports the snapshot
# module, so the constants cannot live on the driver without a cycle. Two modules
# agreeing on one spelling is the whole point — a name published but not served is a
# refusal the model was invited to trigger.
#
# Deliberately a CLOSED set rather than a free-form provider string: the
# LegacyIAccessible pattern exposes ``SetValue``, so a free-form action name over that
# interface would be an un-gated write path around ``ValuePattern`` and the
# secure-field check that guards it.
WINDOWS_ACTION_PRESS = "press"
WINDOWS_ACTION_TOGGLE = "toggle"
WINDOWS_ACTION_SELECT = "select"
WINDOWS_ACTION_EXPAND = "expand"
WINDOWS_ACTION_COLLAPSE = "collapse"
WINDOWS_SUPPORTED_ACTIONS: tuple[str, ...] = (
    WINDOWS_ACTION_PRESS,
    WINDOWS_ACTION_TOGGLE,
    WINDOWS_ACTION_SELECT,
    WINDOWS_ACTION_EXPAND,
    WINDOWS_ACTION_COLLAPSE,
)

# ── Mouse buttons ──
# Values are the ``CGMouseButton`` enum; the mapping to the six per-button event
# types lives beside the FFI in ``macos_ffi``, because those are ABI facts.
MOUSE_BUTTON_LEFT = "left"
MOUSE_BUTTON_RIGHT = "right"
MOUSE_BUTTON_MIDDLE = "middle"
MOUSE_BUTTONS: tuple[str, ...] = (
    MOUSE_BUTTON_LEFT,
    MOUSE_BUTTON_RIGHT,
    MOUSE_BUTTON_MIDDLE,
)
DEFAULT_MOUSE_BUTTON = MOUSE_BUTTON_LEFT

# ── Coordinate click / drag bounds ──
# Coordinates are SCREEN points in the top-left convention every other part of
# this package uses. The ceiling is generous rather than display-derived: a
# multi-display desktop legitimately extends far past one screen's width, and the
# OS clamps a delivered event anyway — this bound only exists so a nonsense value
# cannot be handed to the FFI.
MAX_SCREEN_COORD = 32767.0
MIN_SCREEN_COORD = -32768.0
# Click count, matching the reference's double/triple-click support. The cap is
# 3 because macOS itself only reports up to a triple click as a distinct gesture.
DEFAULT_CLICK_COUNT = 1
MIN_CLICK_COUNT = 1

# ── Drag path shape ──
# A drag is the only gesture whose MEANING is the path rather than the endpoints, so
# how many intermediate points it visits decides whether it can draw at all.
#
# ``straight`` interpolates the chord; ``curved`` bows it with the same Bezier +
# perpendicular arc ``cursor_motion`` already computes for the overlay, because a
# hand-drawn stroke is not a line segment and reusing that geometry means the shape
# is defined in exactly one tested place.
DRAG_PATH_STRAIGHT = "straight"
DRAG_PATH_CURVED = "curved"
DRAG_PATHS: tuple[str, ...] = (DRAG_PATH_STRAIGHT, DRAG_PATH_CURVED)
DEFAULT_DRAG_PATH = DRAG_PATH_STRAIGHT
#: Intermediate points a drag visits between its endpoints.
#:
#: The default is 1 — the endpoints and nothing between them — because that is what
#: a slider sweep, a range selection and a reorder need, and every one of those is
#: a straight gesture whose intermediate points would only cost wall-clock. A model
#: drawing a stroke asks for more.
#:
#: The ceiling is a wall-clock bound rather than a fidelity one, and the two platforms
#: pay very different rates for it:
#:
#: * Windows submits each point as its own ``SendInput`` call (see
#:   ``windows_ffi.post_mouse_drag`` for why one batch cannot work), measured at ~1.6ms
#:   per point — so 512 points is ~0.8s of held mouse button;
#: * macOS additionally sleeps ``macos_ffi.DRAG_STEP_DELAY_SECS`` (20ms) after EVERY
#:   event, because without it AppKit's recognizer coalesces the whole sequence into one
#:   motion — so the same 512 points is ~10s there, and that sleep is not removable.
#:
#: The bound is therefore set by the cheaper platform and is generous on the more
#: expensive one. It is left shared rather than split per platform because a model
#: asking for a drawn stroke wants a shape, not a step count: a realistic stroke is
#: 24-64 points (~0.1s on Windows, ~1s on macOS), and the ceiling exists to stop a
#: pathological request rather than to tune the common one. ``dispatch_tool`` is
#: blocking on a bounded executor, so a caller that genuinely wants 512 points on macOS
#: should know it will hold a worker for about ten seconds.
DEFAULT_DRAG_STEPS = 1
MIN_DRAG_STEPS = 1
MAX_DRAG_STEPS = 512
# ``MAX_CLICK_COUNT`` is defined with the Cursor Motion numbers in ``types_cursor_motion``
# and is the same number for the same reason; a separate constant here would let the
# two drift so that the overlay drew fewer pulses than the driver posted clicks.

# ── Snapshot / tree budgets ──
# Defaults are the shipped config.json values; the ``*_LIMIT`` ceilings are the
# hard caps the MCP schemas validate against, so an agent cannot ask for an
# unbounded walk.
DEFAULT_MAX_TREE_NODES = 1200
MAX_TREE_NODES_LIMIT = 5000
DEFAULT_MAX_TREE_DEPTH = 64
MAX_TREE_DEPTH_LIMIT = 128
DEFAULT_TEXT_LIMIT = 500
MAX_TEXT_LIMIT = 20000
MAX_ELEMENT_INDEX = 5000
MAX_TYPE_TEXT_LEN = 10000
MAX_KEY_LEN = 64
MAX_ACTION_LEN = 64

# ── Scroll ──
SCROLL_UP = "up"
SCROLL_DOWN = "down"
SCROLL_LEFT = "left"
SCROLL_RIGHT = "right"
SCROLL_DIRECTIONS: tuple[str, ...] = (SCROLL_UP, SCROLL_DOWN, SCROLL_LEFT, SCROLL_RIGHT)
DEFAULT_SCROLL_PAGES = 1.0
MIN_SCROLL_PAGES = 0.1
MAX_SCROLL_PAGES = 20.0


# ── Window listing ──
@dataclass(frozen=True)
class WindowRef:
    """One on-screen window of an application, for ``computer_list_windows``.

    ``window_id`` is an opaque handle: the CoreGraphics window number on macOS, the
    top-level HWND on Windows, and the X11 window id on Linux. It is only meaningful
    together with the app it was listed for, because the numbers are recycled.

    ``bounds`` is the screen rect in the package's top-left convention, or ``None``
    when the window server did not report one. A small rect is worth showing: a
    66x20 helper window is told apart from the document window by its size.

    ``app`` is the window's own identity where the driver reads one per window: on
    Linux each window carries its own ``WM_CLASS``, so one process can show windows of
    different apps. ``None`` means the identity of the app it was listed for. The
    target policy judges each window by it (``tools._permitted_windows``).
    """

    window_id: int
    title: str = ""
    bounds: "tuple[float, float, float, float] | None" = None
    app: "AppRef | None" = None
