"""The AT-SPI 2 tree of one X11 window, read over D-Bus with :mod:`kiro_crew.dbus_client`.

AT-SPI is a D-Bus protocol on its own bus, and every application that exports a tree
is a connection on it. :mod:`kiro_crew.computer_use.atspi_bus` finds that bus and
opens a client on it. This module lists the applications on its registry, matches an
X window to its AT-SPI frame, and walks the frame breadth-first.

Rules that hold in every call here:

- **Per-property ``Get`` only.** ``org.freedesktop.DBus.Properties.GetAll`` crashes
  Qt5's accessibility bridge, so a node's ``Name`` and ``ChildCount`` are two ``Get``
  calls. ``org.a11y.Status.IsEnabled`` is read, never written: turning accessibility
  on for the whole desktop session is the operator's switch.
- **Action names by position only.** ``Action.GetActions`` makes at-spi2-atk 2.22
  (GTK 3's bridge on Amazon Linux 2) write a fourth string into its ``a(sss)``
  reply, and libdbus aborts the application. Names come from ``NActions`` and
  ``GetName(i)``, which also carries Chromium's real names.
- **Pipelined and bounded.** A level's calls go out together in chunks of
  :data:`PIPELINE_CHUNK`, and each chunk waits at most :data:`CALL_TIMEOUT_SECS`
  inside the caller's deadline. A hung application answers nothing, so a run of
  nodes whose calls all timed out, or the walk deadline, raises
  :class:`AtspiAppUnresponsive` instead of waiting on.
- **Nothing is re-sent.** A timed-out call stays unanswered, and its late reply is
  dropped by serial in the client. A dropped connection raises
  :class:`~kiro_crew.dbus_client.DBusConnectionLost` to the caller, which drops the
  client; this module never reconnects.
- **Fail closed on text.** :func:`secure_verdict` is the one owner of the rule that
  marks a node secure. A secure node's text and value are never read, so a
  password's characters never cross into this process.

The pid that ties an AT-SPI application to an X window comes from the a11y bus
daemon (``GetConnectionUnixProcessID``), which takes it from the kernel. Title and
extents only choose between frames of that one pid.

:class:`AtspiClient` is not thread-safe. Exactly one owner uses it at a time; the
Linux backend serializes every use behind its one lock.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, ClassVar

from kiro_crew import dbus_wire
from kiro_crew.computer_use import atspi_text
from kiro_crew.computer_use.atspi_rects import _match
from kiro_crew.computer_use.atspi_text import clean_text
from kiro_crew.computer_use.types import ComputerUseError
from kiro_crew.dbus_client import (
    BUS_INTERFACE,
    BUS_NAME,
    BUS_PATH,
    PROPERTIES_INTERFACE,
    Call,
    DBusError,
    DBusRemoteError,
    DBusTimeout,
)

# ---------------------------------------------------------------------------
# Names on the buses
# ---------------------------------------------------------------------------

REGISTRY_NAME = "org.a11y.atspi.Registry"
ROOT_PATH = "/org/a11y/atspi/accessible/root"
NULL_PATH = "/org/a11y/atspi/null"

IFACE_ACCESSIBLE = "org.a11y.atspi.Accessible"
IFACE_ACTION = "org.a11y.atspi.Action"
IFACE_TEXT = "org.a11y.atspi.Text"
IFACE_EDITABLE_TEXT = "org.a11y.atspi.EditableText"
IFACE_VALUE = "org.a11y.atspi.Value"
IFACE_COMPONENT = "org.a11y.atspi.Component"
IFACE_APPLICATION = "org.a11y.atspi.Application"
#: The interface names a node keeps: the ones this driver tests for. An app names
#: as many as it likes, and a name no check reads would only take memory.
KNOWN_INTERFACES = frozenset(
    {
        IFACE_ACCESSIBLE,
        IFACE_ACTION,
        IFACE_TEXT,
        IFACE_EDITABLE_TEXT,
        IFACE_VALUE,
        IFACE_COMPONENT,
        IFACE_APPLICATION,
    }
)

#: ``AtspiCoordType``: extents relative to the screen, or to the window.
COORD_SCREEN = 0
COORD_WINDOW = 1
#: Toolkits, by lowercased name, whose extents are read relative to the window, from
#: this major version on. GTK 4 answers a screen-relative request with (0, 0) from
#: 4.10 and with its window coordinates before, so only its window answer is real.
WINDOW_EXTENTS_TOOLKITS: Mapping[str, int] = {"gtk": 4}

# ---------------------------------------------------------------------------
# Bounds
# ---------------------------------------------------------------------------

#: The longest one chunk of calls waits for its replies.
CALL_TIMEOUT_SECS = 3.0
#: The walk bound a caller passes as ``now + WALK_DEADLINE_SECS``.
WALK_DEADLINE_SECS = 20.0
#: Consecutive nodes whose calls all timed out before the app counts as hung.
UNRESPONSIVE_STREAK = 3
#: Children listed with one ``GetChildren``. A node that claims more is read by index.
#: It is also the most top-level children, hidden ones included, read of one
#: application root when its windows are listed or matched (:meth:`AtspiClient.top_levels`).
MAX_CHILDREN_PER_NODE = 400
#: Top-level children of an application root read per round of calls.
TOPLEVEL_PAGE = 32
#: Children read by index from a node that manages its descendants or claims too many.
#: ``GetChildren`` on a spreadsheet asks the app to build every cell, which pins it.
MANAGED_CHILD_LIMIT = 64
#: Calls in flight on the a11y connection at once. A default dbus-daemon config
#: allows only a few pending replies per connection, and an app answers its queue in
#: order, so a larger flood only pushes later replies past the bound.
PIPELINE_CHUNK = 64
#: Applications read off the registry; a desktop with more is not one we drive.
MAX_APPLICATIONS = 512
#: The longest object path a ref is made with. The paths toolkits publish are far
#: shorter, and a ref keeps its path as long as a window id or a remembered walk
#: names it, so a longer one is left out the way a malformed one is.
MAX_REF_PATH_CHARS = 1024
#: How much of the union of a frame's extents and its window both must cover for the
#: frame to be the window's. A dialog over its own main window covers much less of
#: the main frame, and a shadow or a title bar costs well under half.
MIN_FRAME_MATCH = 0.5
#: The longest title compared with an X window's, which is clipped to the same length.
TITLE_COMPARE_LIMIT = 25_000
#: The longest toolkit name or version kept.
TOOLKIT_FIELD_LIMIT = 64
#: The most actions one node's names are read for. A position past it is never sent.
MAX_ACTIONS = 32
#: The ``u`` words of an ``AtspiStateSet``. Every state is below 64, so a longer
#: ``GetState`` reply is unreadable rather than decoded bit by bit.
STATE_WORDS = 2

DEFAULT_APP_LABEL = "the application"

# ---------------------------------------------------------------------------
# Roles (``AtspiRole`` in at-spi2-core ``atspi-constants.h``)
# ---------------------------------------------------------------------------

#: The ``ATSPI_ROLE_*`` suffixes in enum order, so a suffix's position is its role number.
_ROLE_ENUM: tuple[str, ...] = tuple(
    (
        "INVALID ACCELERATOR_LABEL ALERT ANIMATION ARROW CALENDAR CANVAS CHECK_BOX "
        "CHECK_MENU_ITEM COLOR_CHOOSER COLUMN_HEADER COMBO_BOX DATE_EDITOR DESKTOP_ICON "
        "DESKTOP_FRAME DIAL DIALOG DIRECTORY_PANE DRAWING_AREA FILE_CHOOSER FILLER "
        "FOCUS_TRAVERSABLE FONT_CHOOSER FRAME GLASS_PANE HTML_CONTAINER ICON IMAGE "
        "INTERNAL_FRAME LABEL LAYERED_PANE LIST LIST_ITEM MENU MENU_BAR MENU_ITEM "
        "OPTION_PANE PAGE_TAB PAGE_TAB_LIST PANEL PASSWORD_TEXT POPUP_MENU PROGRESS_BAR "
        "PUSH_BUTTON RADIO_BUTTON RADIO_MENU_ITEM ROOT_PANE ROW_HEADER SCROLL_BAR "
        "SCROLL_PANE SEPARATOR SLIDER SPIN_BUTTON SPLIT_PANE STATUS_BAR TABLE TABLE_CELL "
        "TABLE_COLUMN_HEADER TABLE_ROW_HEADER TEAROFF_MENU_ITEM TERMINAL TEXT TOGGLE_BUTTON "
        "TOOL_BAR TOOL_TIP TREE TREE_TABLE UNKNOWN VIEWPORT WINDOW EXTENDED HEADER FOOTER "
        "PARAGRAPH RULER APPLICATION AUTOCOMPLETE EDITBAR EMBEDDED ENTRY CHART CAPTION "
        "DOCUMENT_FRAME HEADING PAGE SECTION REDUNDANT_OBJECT FORM LINK INPUT_METHOD_WINDOW "
        "TABLE_ROW TREE_ITEM DOCUMENT_SPREADSHEET DOCUMENT_PRESENTATION DOCUMENT_TEXT "
        "DOCUMENT_WEB DOCUMENT_EMAIL COMMENT LIST_BOX GROUPING IMAGE_MAP NOTIFICATION "
        "INFO_BAR LEVEL_BAR TITLE_BAR BLOCK_QUOTE AUDIO VIDEO DEFINITION ARTICLE LANDMARK "
        "LOG MARQUEE MATH RATING TIMER STATIC MATH_FRACTION MATH_ROOT SUBSCRIPT SUPERSCRIPT "
        "DESCRIPTION_LIST DESCRIPTION_TERM DESCRIPTION_VALUE FOOTNOTE CONTENT_DELETION "
        "CONTENT_INSERTION MARK SUGGESTION PUSH_BUTTON_MENU SWITCH "
    ).split()
)

#: Role number to display name: the enum suffix, lowercased, ``_`` as a space.
ROLE_NAMES: dict[int, str] = {
    number: suffix.lower().replace("_", " ") for number, suffix in enumerate(_ROLE_ENUM)
}

#: The role of a node whose ``GetRole`` could not be read. Such a node is secure.
ROLE_UNREADABLE = -1

ROLE_INVALID = 0
ROLE_ALERT = 2
ROLE_CHECK_BOX = 7
ROLE_CHECK_MENU_ITEM = 8
ROLE_COLUMN_HEADER = 10
ROLE_COMBO_BOX = 11
ROLE_DIAL = 15
ROLE_DIALOG = 16
ROLE_FILE_CHOOSER = 19
ROLE_FILLER = 20
ROLE_FRAME = 23
ROLE_GLASS_PANE = 24
ROLE_IMAGE = 27
ROLE_LABEL = 29
ROLE_LAYERED_PANE = 30
ROLE_LIST = 31
ROLE_LIST_ITEM = 32
ROLE_MENU = 33
ROLE_MENU_BAR = 34
ROLE_MENU_ITEM = 35
ROLE_PAGE_TAB = 37
ROLE_PAGE_TAB_LIST = 38
ROLE_PANEL = 39
ROLE_PASSWORD_TEXT = 40
ROLE_POPUP_MENU = 41
ROLE_PROGRESS_BAR = 42
ROLE_PUSH_BUTTON = 43
ROLE_RADIO_BUTTON = 44
ROLE_RADIO_MENU_ITEM = 45
ROLE_ROOT_PANE = 46
ROLE_SCROLL_BAR = 48
ROLE_SCROLL_PANE = 49
ROLE_SLIDER = 51
ROLE_SPIN_BUTTON = 52
ROLE_SPLIT_PANE = 53
ROLE_STATUS_BAR = 54
ROLE_TABLE = 55
ROLE_TABLE_CELL = 56
ROLE_TABLE_COLUMN_HEADER = 57
ROLE_TERMINAL = 60
ROLE_TEXT = 61
ROLE_TOGGLE_BUTTON = 62
ROLE_TOOL_BAR = 63
ROLE_TREE = 65
ROLE_TREE_TABLE = 66
ROLE_UNKNOWN = 67
ROLE_VIEWPORT = 68
ROLE_WINDOW = 69
ROLE_PARAGRAPH = 73
ROLE_APPLICATION = 75
ROLE_AUTOCOMPLETE = 76
ROLE_EDITBAR = 77
ROLE_ENTRY = 79
ROLE_DOCUMENT_FRAME = 82
ROLE_HEADING = 83
ROLE_SECTION = 85
ROLE_REDUNDANT_OBJECT = 86
ROLE_LINK = 88
ROLE_TABLE_ROW = 90
ROLE_TREE_ITEM = 91
ROLE_DOCUMENT_TEXT = 94
ROLE_DOCUMENT_WEB = 95
ROLE_LIST_BOX = 98
ROLE_GROUPING = 99
ROLE_LEVEL_BAR = 103
ROLE_STATIC = 116
ROLE_PUSH_BUTTON_MENU = 129
ROLE_SWITCH = 130

#: Roles a window's own accessible can have; a registry root's children are these.
#: Qt reports a top-level widget that is neither a main window nor a dialog (a plain
#: ``QWidget``) as a filler.
TOPLEVEL_ROLES: frozenset[int] = frozenset(
    {ROLE_FRAME, ROLE_WINDOW, ROLE_DIALOG, ROLE_ALERT, ROLE_FILE_CHOOSER, ROLE_FILLER}
)
#: Structural wrappers a snapshot may drop when they carry nothing of their own.
ELIDABLE_ROLES: frozenset[int] = frozenset(
    {
        ROLE_FILLER,
        ROLE_PANEL,
        ROLE_SECTION,
        ROLE_UNKNOWN,
        ROLE_REDUNDANT_OBJECT,
        ROLE_GLASS_PANE,
        ROLE_ROOT_PANE,
        ROLE_LAYERED_PANE,
        ROLE_VIEWPORT,
        ROLE_GROUPING,
        ROLE_INVALID,
        ROLE_STATIC,
    }
)
#: Roles whose Value interface carries a number worth reading.
RANGE_ROLES: frozenset[int] = frozenset(
    {ROLE_SCROLL_BAR, ROLE_SLIDER, ROLE_SPIN_BUTTON, ROLE_PROGRESS_BAR, ROLE_LEVEL_BAR, ROLE_DIAL}
)
#: Roles that always take typed text.
TEXT_INPUT_ROLES: frozenset[int] = frozenset(
    {ROLE_TEXT, ROLE_ENTRY, ROLE_EDITBAR, ROLE_AUTOCOMPLETE, ROLE_PASSWORD_TEXT}
)
#: Roles that take typed text only with EditableText or the EDITABLE state.
CONDITIONAL_TEXT_ROLES: frozenset[int] = frozenset({ROLE_COMBO_BOX, ROLE_SPIN_BUTTON})
#: What a field for typed text can be. A combo box becomes a password field as well as an entry.
FIELD_ROLES = TEXT_INPUT_ROLES | CONDITIONAL_TEXT_ROLES

# ---------------------------------------------------------------------------
# States (``AtspiStateType`` bit numbers)
# ---------------------------------------------------------------------------

STATE_ACTIVE = 1
STATE_CHECKED = 4
STATE_DEFUNCT = 6
STATE_EDITABLE = 7
STATE_ENABLED = 8
STATE_EXPANDABLE = 9
STATE_EXPANDED = 10
STATE_FOCUSABLE = 11
STATE_FOCUSED = 12
STATE_HORIZONTAL = 14
STATE_ICONIFIED = 15
STATE_PRESSED = 20
STATE_SELECTED = 23
STATE_SENSITIVE = 24
STATE_SHOWING = 25
STATE_VERTICAL = 29
STATE_VISIBLE = 30
STATE_MANAGES_DESCENDANTS = 31
STATE_READ_ONLY = 43

# ---------------------------------------------------------------------------
# The secure rule's inputs
# ---------------------------------------------------------------------------

#: Toolkits whose password widgets are known to report ``PASSWORD_TEXT``, so a text
#: role from them that is not 40 is proven ordinary text. Keys are the lowercased
#: ``ToolkitName``; a value is the highest major ``Version`` proven, or ``None`` for
#: every version. GTK 4 is left out: its password entry does not report role 40.
PROVEN_TOOLKITS: Mapping[str, int | None] = {
    "gtk": 3,
    "gail": 3,
    "chromium": None,
    "gecko": None,
}
#: Action names only an ordinary text field offers: no toolkit copies a password out.
COPY_CUT_ACTIONS: frozenset[str] = frozenset({"clipboard.copy", "clipboard.cut", "copy", "cut"})

SECURE_PASSWORD = "password text"
SECURE_UNPROVEN = "unproven text"

# ---------------------------------------------------------------------------
# Texts
# ---------------------------------------------------------------------------

ERR_NO_FRAME = (
    "{app} publishes no accessibility tree for this window, so Kiro Crew cannot read its "
    "controls or prove it has no password field. It cannot be read or captured; coordinate "
    "clicks still work"
)
ERR_FRAME_AMBIGUOUS = (
    "{app} has more than one window that matches this one equally well in its "
    "accessibility tree, so Kiro Crew cannot tell which controls belong to it. Close the "
    "other windows of {app}, then try again"
)
ERR_APP_UNRESPONSIVE = (
    "{app} stopped answering accessibility requests, so its tree could not be read. Try "
    "again when it responds"
)
ERR_ELEMENT_GONE_GENERIC = "the element is no longer in the application's tree"
ERR_FRAMES_CUT = (
    "the window of {app} was not among the windows Kiro Crew read: the desktop has more "
    "apps or windows, hidden ones included, than one read takes in, or some did not "
    "answer in time. Close some windows, then try again"
)

#: What the bus answers for a name nothing owns. The registry's name has no owner
#: until the first accessible application starts it, and this client never starts it.
_NO_OWNER_ERRORS: frozenset[str] = frozenset(
    {"org.freedesktop.DBus.Error.NameHasNoOwner", "org.freedesktop.DBus.Error.ServiceUnknown"}
)
#: Error names that mean the object or its application is gone, not that one call failed.
_GONE_ERRORS: frozenset[str] = frozenset(
    {
        "org.freedesktop.DBus.Error.UnknownObject",
        "org.freedesktop.DBus.Error.UnknownMethod",
        "org.freedesktop.DBus.Error.UnknownInterface",
        "org.freedesktop.DBus.Error.ServiceUnknown",
        "org.freedesktop.DBus.Error.NameHasNoOwner",
    }
)


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class _AppError(ComputerUseError):
    template: ClassVar[str] = ""

    def __init__(self, app: str = "") -> None:
        self.app = app or DEFAULT_APP_LABEL
        super().__init__(self.template.format(app=self.app))


class AtspiNoFrame(_AppError):
    """No AT-SPI frame of the window's pid matches the window."""

    template = ERR_NO_FRAME


class AtspiNoApplication(AtspiNoFrame):
    """No application on the bus has the window's pid, so its process publishes no tree."""


class AtspiFramesCut(AtspiNoFrame):
    """No frame matched, and some applications or top-level children went unread."""

    template = ERR_FRAMES_CUT


class AtspiFrameAmbiguous(_AppError):
    """Two frames of the window's pid match it equally well, so neither is taken."""

    template = ERR_FRAME_AMBIGUOUS


class AtspiAppUnresponsive(_AppError):
    """The application stopped answering within the walk's bounds."""

    template = ERR_APP_UNRESPONSIVE


class AtspiElementGone(ComputerUseError):
    """A re-read node is defunct, or its object or its application is gone from the bus."""

    def __init__(self) -> None:
        super().__init__(ERR_ELEMENT_GONE_GENERIC)


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Ref:
    """One accessible object: its application's unique bus name and its object path."""

    bus: str
    path: str

    @property
    def is_null(self) -> bool:
        return not self.bus or self.path == NULL_PATH


@dataclass(frozen=True)
class Node:
    """What one read of one accessible returned.

    ``role`` is :data:`ROLE_UNREADABLE` when ``GetRole`` failed. ``parent`` is the
    index of the parent in :attr:`Walk.nodes`, or -1 for the frame. ``extents`` are
    screen coordinates, or the toolkit's window coordinates where
    :func:`extents_are_window_relative` says so. ``action_names`` are lowercased and
    stripped, and index-aligned
    with the Action interface, so a position is a ``DoAction`` argument. ``text`` and
    ``value`` are empty for a secure node, which is never asked for them.
    """

    ref: Ref
    role: int
    role_name: str
    name: str
    states: frozenset[int]
    interfaces: frozenset[str]
    child_count: int
    depth: int
    parent: int
    extents: tuple[int, int, int, int] | None = None
    text: str = ""
    value: float | None = None
    action_names: tuple[str, ...] = ()
    secure_reason: str = ""
    text_unread: bool = False  # it did not answer, or a field's name changed meanwhile

    @property
    def secure(self) -> bool:
        return bool(self.secure_reason)


@dataclass(frozen=True)
class Walk:
    """One walk of one frame. ``nodes`` is pre-order with the frame first.

    ``saw_secure`` says that a password field was found after the walk, listed here or not, and
    ``stop`` that parts left out may be in view or not all were checked (``atspi_unseen.check``).
    """

    frame: Ref
    nodes: tuple[Node, ...]
    truncated: bool
    depth_truncated: bool
    toolkit: tuple[str, str]
    selected_text: str
    selected_from: str = ""
    saw_secure: bool = False
    stop: str = ""


@dataclass(frozen=True)
class Registry:
    """The applications on the registry, and how many entries went unread.

    ``cut`` counts the entries past :data:`MAX_APPLICATIONS`, the malformed ones,
    and those whose pid read went unanswered: each may be an application with a
    window, so a caller says that some were not read instead of dropping them.
    """

    apps: tuple[tuple[Ref, int], ...]
    cut: int


@dataclass(frozen=True)
class TopLevels:
    """An application root and its showing top-level children.

    ``cut`` is set when children went unread that may be windows: past
    :data:`MAX_CHILDREN_PER_NODE`, past the windows asked for, or with a role or a
    read of a window left unanswered.
    """

    root: Node
    windows: tuple[Node, ...]
    cut: bool


@dataclass(frozen=True)
class WalkRefs:
    """What a later action needs to find and re-check an element, indexed by element."""

    window_key: str
    refs: tuple[Ref, ...]
    roles: tuple[int, ...]
    names: tuple[str, ...]
    surfaces: tuple[str, ...]
    toolkit: tuple[str, str]
    captured_at: float


# ---------------------------------------------------------------------------
# Decoding replies (every reply is untrusted input)
# ---------------------------------------------------------------------------


def _body(result: Any) -> tuple[Any, ...] | None:
    return None if isinstance(result, DBusError) else result


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _first_int(result: Any) -> int | None:
    body = _body(result)
    return _int(body[0]) if body and len(body) == 1 else None


def _first_bool(result: Any) -> bool | None:
    body = _body(result)
    return body[0] if body and len(body) == 1 and isinstance(body[0], bool) else None


def _first_str(result: Any) -> str | None:
    body = _body(result)
    return body[0] if body and len(body) == 1 and isinstance(body[0], str) else None


def _prop(result: Any, kind: type) -> Any:
    """The value of a ``Properties.Get`` reply when it has type ``kind``, else ``None``."""
    body = _body(result)
    if not body or len(body) != 1 or not isinstance(body[0], dbus_wire.Variant):
        return None
    value = body[0].value
    if kind is int:
        return _int(value)
    if kind is float:
        if isinstance(value, bool):
            return None
        return float(value) if isinstance(value, (int, float)) else None
    return value if isinstance(value, kind) else None


def _states(result: Any) -> frozenset[int] | None:
    body = _body(result)
    if not body or len(body) != 1 or not isinstance(body[0], list):
        return None
    if len(body[0]) > STATE_WORDS:
        return None
    out: set[int] = set()
    for word_index, word in enumerate(body[0]):
        if _int(word) is None:
            return None
        for bit in range(32):
            if word & (1 << bit):
                out.add(word_index * 32 + bit)
    return frozenset(out)


def _strings(result: Any) -> list[str] | None:
    body = _body(result)
    if not body or len(body) != 1 or not isinstance(body[0], list):
        return None
    if not all(isinstance(item, str) for item in body[0]):
        return None
    return list(body[0])


def _valid_ref(bus: Any, path: Any) -> Ref | None:
    """A :class:`Ref` from untrusted ``(so)`` values, or ``None`` when either is malformed.

    A malformed name would make the next batch fail to encode, which raises before
    anything is sent and would end the whole walk, so it is left out here instead.
    So is a path longer than :data:`MAX_REF_PATH_CHARS`. The null object is null
    whatever bus it names: Qt's bridge sends it with an empty one.
    """
    if not isinstance(bus, str) or not isinstance(path, str):
        return None
    if path == NULL_PATH:
        return Ref("", NULL_PATH)
    if len(path) > MAX_REF_PATH_CHARS:
        return None
    try:
        dbus_wire.validate_bus_name(bus)
        dbus_wire.validate_object_path(path)
    except dbus_wire.DBusWireError:
        return None
    return Ref(bus, path)


def _ref_list(result: Any) -> list[Ref | None] | None:
    """An ``a(so)`` reply as refs; a malformed entry is ``None``. ``None`` when unreadable."""
    body = _body(result)
    if not body or len(body) != 1 or not isinstance(body[0], list):
        return None
    out: list[Ref | None] = []
    for item in body[0]:
        if isinstance(item, tuple) and len(item) == 2:
            out.append(_valid_ref(item[0], item[1]))
        else:
            out.append(None)
    return out


def _one_ref(result: Any) -> Ref | None:
    body = _body(result)
    if not body or len(body) != 1 or not isinstance(body[0], tuple) or len(body[0]) != 2:
        return None
    return _valid_ref(body[0][0], body[0][1])


def _extents(result: Any) -> tuple[int, int, int, int] | None:
    body = _body(result)
    if not body or len(body) != 1 or not isinstance(body[0], tuple) or len(body[0]) != 4:
        return None
    values = [_int(v) for v in body[0]]
    if any(v is None for v in values):
        return None
    x, y, width, height = (int(v) for v in values)  # type: ignore[arg-type]
    return (x, y, width, height)


def _timed_out(results: Sequence[Any]) -> bool:
    return bool(results) and all(isinstance(r, DBusTimeout) for r in results)


def _frame_missing(cut: bool, app_label: str) -> AtspiNoFrame:
    """A frame not found: :class:`AtspiFramesCut` when a read that may hold it was cut."""
    return AtspiFramesCut(app_label) if cut else AtspiNoFrame(app_label)


def _may_be_window(role: int | None, states: frozenset[int] | None) -> bool:
    """Whether a top-level child with this role and these states is a showing window.

    Unread *states* (``None``) keep it, as the walk keeps a node it cannot judge.
    """
    if role not in TOPLEVEL_ROLES:
        return False
    if states is None:
        return True
    return STATE_DEFUNCT not in states and STATE_SHOWING in states


# ---------------------------------------------------------------------------
# Calls
# ---------------------------------------------------------------------------


def _call(ref: Ref, interface: str, member: str, signature: str = "", args: tuple = ()) -> Call:
    return Call(ref.bus, ref.path, interface, member, signature, args)


def _get(ref: Ref, interface: str, name: str) -> Call:
    return Call(ref.bus, ref.path, PROPERTIES_INTERFACE, "Get", "ss", (interface, name))


def _kind_calls(ref: Ref) -> list[Call]:
    """The two reads that say whether a top-level child may be a window: role and state."""
    return [_call(ref, IFACE_ACCESSIBLE, "GetRole"), _call(ref, IFACE_ACCESSIBLE, "GetState")]


def _basic_calls(ref: Ref) -> list[Call]:
    """The five reads every node gets: role, state, interfaces, Name and ChildCount."""
    return [
        *_kind_calls(ref),
        _call(ref, IFACE_ACCESSIBLE, "GetInterfaces"),
        _get(ref, IFACE_ACCESSIBLE, "Name"),
        _get(ref, IFACE_ACCESSIBLE, "ChildCount"),
    ]


_BASIC_COUNT = 5


# ---------------------------------------------------------------------------
# The secure rule
# ---------------------------------------------------------------------------


def extents_are_window_relative(toolkit: tuple[str, str]) -> bool:
    """Whether this toolkit's extents are read in window coordinates, not screen ones."""
    name, version = toolkit
    floor = WINDOW_EXTENTS_TOOLKITS.get(name.strip().lower())
    if floor is None:
        return False
    major = version.strip().split(".", 1)[0]
    return major.isdigit() and major.isascii() and int(major) >= floor


def _coord_type(toolkit: tuple[str, str]) -> int:
    return COORD_WINDOW if extents_are_window_relative(toolkit) else COORD_SCREEN


def toolkit_proven(toolkit: tuple[str, str]) -> bool:
    """Whether this toolkit's password widgets are known to report ``PASSWORD_TEXT``."""
    name, version = toolkit
    key = name.strip().lower()
    if key not in PROVEN_TOOLKITS:
        return False
    ceiling = PROVEN_TOOLKITS[key]
    if ceiling is None:
        return True
    major = version.strip().split(".", 1)[0]
    return major.isdigit() and major.isascii() and int(major) <= ceiling


def secure_verdict(
    role: int,
    interfaces: frozenset[str],
    states: frozenset[int],
    action_names: Sequence[str],
    toolkit: tuple[str, str],
    *,
    complete: bool = True,
) -> str:
    """Why a node must be treated as a password field, or ``""`` when it need not be.

    The one owner of the rule. ``complete`` is False when the node's states or
    interfaces could not be read, which makes a role that is text only with them
    count as text.

    1. Role ``PASSWORD_TEXT`` is a password.
    2. An unreadable role cannot be proven otherwise.
    3. A text-bearing node is unproven unless its toolkit is in
       :data:`PROVEN_TOOLKITS` or it offers a copy or cut action.
    """
    if role == ROLE_PASSWORD_TEXT:
        return SECURE_PASSWORD
    if role == ROLE_UNREADABLE:
        return SECURE_UNPROVEN
    editable = IFACE_EDITABLE_TEXT in interfaces or STATE_EDITABLE in states
    maybe_text = role in CONDITIONAL_TEXT_ROLES or role not in ROLE_NAMES
    text_bearing = role in TEXT_INPUT_ROLES or (maybe_text and (editable or not complete))
    if not text_bearing:
        return ""
    if toolkit_proven(toolkit) or any(name in COPY_CUT_ACTIONS for name in action_names):
        return ""
    return SECURE_UNPROVEN


# ---------------------------------------------------------------------------
# The client
# ---------------------------------------------------------------------------


def takes_typing(node: "Node | _Draft") -> bool:
    """Whether *node* is a field: what is typed into it is its text."""
    return node.role in FIELD_ROLES or IFACE_EDITABLE_TEXT in node.interfaces


@dataclass
class _Draft:
    """A node while the walk reads it. ``kids`` index kept children in the draft list."""

    ref: Ref
    depth: int
    parent: int
    at: int = -1
    role: int = ROLE_UNREADABLE
    role_name: str = ""
    name: str = ""
    states: frozenset[int] = frozenset()
    interfaces: frozenset[str] = frozenset()
    states_known: bool = False
    complete: bool = False
    child_count: int = 0
    count_known: bool = False
    kids: list[int] = field(default_factory=list)
    extents: tuple[int, int, int, int] | None = None
    text: str = ""
    value: float | None = None
    action_names: tuple[str, ...] = ()
    secure_reason: str = ""
    length: int = 0  # how many characters its text has
    text_unread: bool = False

    def freeze(self, parent: int) -> Node:
        return Node(
            ref=self.ref,
            role=self.role,
            role_name=self.role_name,
            name=self.name,
            states=self.states,
            interfaces=self.interfaces,
            child_count=self.child_count,
            depth=self.depth,
            parent=parent,
            extents=self.extents,
            text=self.text,
            value=self.value,
            action_names=self.action_names,
            secure_reason=self.secure_reason,
            text_unread=self.text_unread or not self.complete,
        )


@dataclass
class _Scan:
    drafts: list[_Draft]
    truncated: bool = False
    depth_truncated: bool = False


class AtspiClient:
    """One connection to the a11y bus. Not thread-safe: one owner uses it at a time.

    ``conn`` is any object with the :class:`~kiro_crew.dbus_client.DBusConnection`
    surface (``call``, ``call_many``, ``get_property``, ``close``, ``closed``).
    """

    def __init__(self, conn: Any, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._conn = conn
        self._clock = clock

    @property
    def clock(self) -> Callable[[], float]:
        return self._clock

    @property
    def closed(self) -> bool:
        return bool(self._conn.closed)

    def close(self) -> None:
        self._conn.close()

    # -- single calls, each bounded by CALL_TIMEOUT_SECS inside the deadline ---------

    def _bound(self, deadline: float) -> float:
        return min(deadline, self._clock() + CALL_TIMEOUT_SECS)

    def call(
        self,
        ref: Ref,
        interface: str,
        member: str,
        signature: str = "",
        args: tuple = (),
        *,
        deadline: float,
    ) -> tuple[Any, ...]:
        """One method call on ``ref``. Raises the client's D-Bus errors."""
        return tuple(
            self._conn.call(
                ref.bus,
                ref.path,
                interface,
                member,
                signature,
                args,
                deadline=self._bound(deadline),
            )
        )

    def get_property(self, ref: Ref, interface: str, name: str, *, deadline: float) -> Any:
        """``Properties.Get(interface, name)`` on ``ref``; the value inside the variant."""
        return self._conn.get_property(
            ref.bus, ref.path, interface, name, deadline=self._bound(deadline)
        )

    def set_property(
        self, ref: Ref, interface: str, name: str, value: dbus_wire.Variant, *, deadline: float
    ) -> None:
        """``Properties.Set(interface, name, value)`` on ``ref``."""
        self.call(
            ref, PROPERTIES_INTERFACE, "Set", "ssv", (interface, name, value), deadline=deadline
        )

    def batch(self, calls: Sequence[Call], *, deadline: float) -> list[Any]:
        """Pipeline ``calls`` in chunks of :data:`PIPELINE_CHUNK`; results keep input order.

        Each result is a reply body or a :class:`DBusError` instance. Only
        :class:`~kiro_crew.dbus_client.DBusConnectionLost` raises. Once a whole chunk
        goes unanswered, the chunks after it are not sent and count as timed out: the
        peer has stopped reading its queue, and more calls would only wait behind it.
        """
        return self._chunks(calls, deadline, None)

    def _chunks(self, calls: Sequence[Call], deadline: float, app_label: str | None) -> list[Any]:
        """:meth:`batch`, raising :class:`AtspiAppUnresponsive` for a passed deadline.

        ``app_label`` ``None`` means the deadline is not checked here, so a passed one
        answers every call with a timeout and sends nothing.
        """
        out: list[Any] = []
        for start in range(0, len(calls), PIPELINE_CHUNK):
            if app_label is not None and self._clock() >= deadline:
                raise AtspiAppUnresponsive(app_label)
            chunk = calls[start : start + PIPELINE_CHUNK]
            results = list(self._conn.call_many(chunk, deadline=self._bound(deadline)))
            out.extend(results)
            if _timed_out(results):
                left = len(calls) - start - len(chunk)
                out.extend(DBusTimeout("not sent: the peer stopped answering") for _ in range(left))
                break
        return out

    # -- the registry ----------------------------------------------------------

    def applications(self, *, deadline: float) -> tuple[tuple[Ref, int], ...]:
        """``(app root, pid)`` for every application :meth:`registry` read."""
        return self.registry(deadline=deadline).apps

    def registry(self, *, deadline: float) -> Registry:
        """``(app root, pid)`` for every application on the registry, and what went unread.

        The pid is the a11y bus daemon's ``GetConnectionUnixProcessID``, which comes
        from the kernel. An application whose pid cannot be read is left out, so it can
        never be matched to a window. A registry nothing has started yet means no
        application has registered, so there are none.
        """
        try:
            reply = self.call(
                Ref(REGISTRY_NAME, ROOT_PATH), IFACE_ACCESSIBLE, "GetChildren", deadline=deadline
            )
        except DBusRemoteError as exc:
            if exc.name in _NO_OWNER_ERRORS:
                return Registry(apps=(), cut=0)
            raise
        listed = _ref_list(reply)
        if listed is None:
            return Registry(apps=(), cut=1)
        cut = max(0, len(listed) - MAX_APPLICATIONS)
        roots: list[Ref] = []
        for ref in listed[:MAX_APPLICATIONS]:
            if ref is None:
                cut += 1
            elif not ref.is_null and ref not in roots:
                roots.append(ref)
        calls = [
            Call(BUS_NAME, BUS_PATH, BUS_INTERFACE, "GetConnectionUnixProcessID", "s", (r.bus,))
            for r in roots
        ]
        out: list[tuple[Ref, int]] = []
        for ref, result in zip(roots, self.batch(calls, deadline=deadline)):
            pid = _first_int(result)
            if pid is not None and pid > 0:
                out.append((ref, pid))
            elif isinstance(result, DBusTimeout):
                cut += 1
        return Registry(apps=tuple(out), cut=cut)

    def top_levels(
        self, root: Ref, *, max_windows: int, deadline: float, app_label: str = ""
    ) -> TopLevels:
        """*root* and up to *max_windows* of its showing top-level children.

        The children are read by index in rounds of :data:`TOPLEVEL_PAGE`, at most
        :data:`MAX_CHILDREN_PER_NODE` of them, so hidden and defunct ones never use
        up the windows asked for: a window listed after many hidden ones is still
        found. Each child's role and state are read first, and only one that may be
        a showing window gets the other basic reads, so a hidden child costs two
        calls. A child whose states could not be read is kept when its role is a
        window's, as :meth:`walk` keeps it; one whose role went unanswered, in
        either round, is a cut. Raises :class:`AtspiAppUnresponsive` for a hung
        app or a passed deadline and :class:`AtspiNoFrame` for a defunct root.
        """
        results = self._walk_batch(_basic_calls(root), deadline, app_label)
        if _timed_out(results):
            raise AtspiAppUnresponsive(app_label)
        head = _Draft(ref=root, depth=0, parent=-1)
        self._apply_basic(head, results)
        if STATE_DEFUNCT in head.states:
            raise AtspiNoFrame(app_label)
        total = min(head.child_count, MAX_CHILDREN_PER_NODE)
        cut = not head.count_known or head.child_count > total
        windows: list[Node] = []
        seen = {root}
        streak = 0
        for start in range(0, total, TOPLEVEL_PAGE):
            if len(windows) >= max_windows:
                cut = True
                break
            positions = range(start, min(start + TOPLEVEL_PAGE, total))
            listed = self._walk_batch(
                [_call(root, IFACE_ACCESSIBLE, "GetChildAtIndex", "i", (p,)) for p in positions],
                deadline,
                app_label,
            )
            if _timed_out(listed):
                raise AtspiAppUnresponsive(app_label)
            refs: list[Ref] = []
            for result in listed:
                ref = None if isinstance(result, DBusError) else _one_ref(result)
                if ref is None:
                    cut = True
                elif not ref.is_null and ref not in seen and ref.bus == root.bus:
                    seen.add(ref)
                    refs.append(ref)
            kinds = self._walk_batch([c for r in refs for c in _kind_calls(r)], deadline, app_label)
            maybe: list[Ref] = []
            for ref, role_r, state_r in zip(refs, kinds[0::2], kinds[1::2]):
                streak = streak + 1 if _timed_out((role_r, state_r)) else 0
                if streak >= UNRESPONSIVE_STREAK:
                    raise AtspiAppUnresponsive(app_label)
                if isinstance(role_r, DBusTimeout):
                    cut = True
                elif _may_be_window(_first_int(role_r), _states(state_r)):
                    maybe.append(ref)
            reads = self._walk_batch(
                [c for r in maybe for c in _basic_calls(r)], deadline, app_label
            )
            for at, ref in enumerate(maybe):
                mine = reads[at * _BASIC_COUNT : (at + 1) * _BASIC_COUNT]
                if isinstance(mine[0], DBusTimeout):
                    cut = True
                    continue
                child = _Draft(ref=ref, depth=1, parent=0)
                self._apply_basic(child, mine)
                if _may_be_window(child.role, child.states if child.states_known else None):
                    windows.append(child.freeze(0))
        if len(windows) > max_windows:
            cut = True
        return TopLevels(root=head.freeze(-1), windows=tuple(windows[:max_windows]), cut=cut)

    def toolkit(self, app_bus: str, *, deadline: float) -> tuple[str, str]:
        """``(ToolkitName, Version)`` of an application; ``("", "")`` when unreadable."""
        return self._read_toolkit(app_bus, deadline)[0]

    def _read_toolkit(self, app_bus: str, deadline: float) -> tuple[tuple[str, str], bool]:
        """The toolkit, and whether both reads went unanswered."""
        root = Ref(app_bus, ROOT_PATH)
        results = self.batch(
            [
                _get(root, IFACE_APPLICATION, "ToolkitName"),
                _get(root, IFACE_APPLICATION, "Version"),
            ],
            deadline=deadline,
        )
        name = _prop(results[0], str)
        if name is None:
            return ("", ""), _timed_out(results)
        version = _prop(results[1], str) or ""
        return (name[:TOOLKIT_FIELD_LIMIT], version[:TOOLKIT_FIELD_LIMIT]), False

    def find_frame(
        self,
        pid: int,
        title: str,
        bounds: tuple[int, int, int, int],
        *,
        deadline: float,
        app_label: str = "",
        drawn: tuple[int, int, int, int] | None = None,
    ) -> Ref:
        """The AT-SPI frame of the X window owned by ``pid`` with this title and bounds.

        Candidates are the non-defunct top-level children of every application root
        with this pid. Exactly one whose Name equals the title wins. Otherwise the
        frame whose extents match the window best wins, among the titled ones when
        several share the title, and only when they cover at least
        :data:`MIN_FRAME_MATCH` of the union of the two rectangles: a frame that only
        overlaps is another window of the app, such as the main window under a
        dialog. ``drawn`` is the window less the shadow a client-side decorated
        window draws round itself, and the better of the two matches counts. A
        toolkit that reads extents in window coordinates (GTK 4) reports no screen
        position, so only the sizes are compared there. Two equal best matches raise
        :class:`AtspiFrameAmbiguous`. A lone frame with unreadable extents is taken.
        Anything else raises :class:`AtspiNoFrame`, as its subclass
        :class:`AtspiNoApplication` when no application has ``pid``, or as
        :class:`AtspiFramesCut` when registry entries or an application's children
        went unread, or a candidate's role, name or extents or an application's
        toolkit went unanswered, since the window may be among them.
        """
        registry = self.registry(deadline=deadline)
        apps = [ref for ref, owner in registry.apps if owner == pid]
        if not apps:
            raise AtspiFramesCut(app_label) if registry.cut else AtspiNoApplication(app_label)
        listings = self.batch(
            [_call(app, IFACE_ACCESSIBLE, "GetChildren") for app in apps], deadline=deadline
        )
        if _timed_out(listings):
            raise AtspiAppUnresponsive(app_label)
        candidates: list[Ref] = []
        cut = bool(registry.cut)
        for app, listing in zip(apps, listings):
            refs = _ref_list(listing)
            cut = cut or refs is None or len(refs) > MAX_CHILDREN_PER_NODE
            for ref in (refs or [])[:MAX_CHILDREN_PER_NODE]:
                if ref is not None and not ref.is_null and ref.bus == app.bus:
                    if ref not in candidates:
                        candidates.append(ref)
        if not candidates:
            raise _frame_missing(cut, app_label)
        reads = self.batch(
            [
                call
                for ref in candidates
                for call in (
                    _call(ref, IFACE_ACCESSIBLE, "GetRole"),
                    _call(ref, IFACE_ACCESSIBLE, "GetState"),
                    _get(ref, IFACE_ACCESSIBLE, "Name"),
                )
            ],
            deadline=deadline,
        )
        if _timed_out(reads):
            raise AtspiAppUnresponsive(app_label)
        frames: list[tuple[Ref, str]] = []
        for at, ref in enumerate(candidates):
            role_r, state_r, name_r = reads[at * 3 : at * 3 + 3]
            if isinstance(role_r, DBusTimeout):
                cut = True
                continue
            states = _states(state_r) or frozenset()
            if _first_int(role_r) in TOPLEVEL_ROLES and STATE_DEFUNCT not in states:
                cut = cut or isinstance(name_r, DBusTimeout)
                frames.append((ref, clean_text(_prop(name_r, str) or "")))
        if not frames:
            raise _frame_missing(cut, app_label)
        wanted = title.strip()
        titled = [f for f in frames if wanted and f[1][:TITLE_COMPARE_LIMIT].strip() == wanted]
        if len(titled) == 1:
            return titled[0][0]
        pool = titled or frames
        relative: dict[str, bool] = {}
        for bus in dict.fromkeys(ref.bus for ref, _name in pool):
            toolkit, silent = self._read_toolkit(bus, deadline)
            cut = cut or silent
            relative[bus] = extents_are_window_relative(toolkit)
        extents = self.batch(
            [_call(ref, IFACE_COMPONENT, "GetExtents", "u", (COORD_SCREEN,)) for ref, _ in pool],
            deadline=deadline,
        )
        targets = [bounds] if drawn is None else [bounds, drawn]
        scored: list[tuple[float, Ref]] = []
        for (ref, _name), result in zip(pool, extents):
            cut = cut or isinstance(result, DBusTimeout)
            rect = _extents(result)
            if rect is None:
                continue
            share = max(_match(rect, target, sizes_only=relative[ref.bus]) for target in targets)
            if share >= MIN_FRAME_MATCH:
                scored.append((share, ref))
        scored.sort(key=lambda item: item[0], reverse=True)
        if len(scored) > 1 and scored[0][0] == scored[1][0]:
            raise AtspiFrameAmbiguous(app_label)
        if scored:
            return scored[0][1]
        if len(frames) == 1 and _extents(extents[0]) is None:
            return frames[0][0]
        raise _frame_missing(cut, app_label)

    # -- reading nodes ---------------------------------------------------------

    def _apply_basic(self, draft: _Draft, results: Sequence[Any]) -> None:
        role_r, state_r, iface_r, name_r, count_r = results
        role = _first_int(role_r)
        draft.role = role if role is not None else ROLE_UNREADABLE
        states = _states(state_r)
        interfaces = _strings(iface_r)
        draft.states_known = states is not None
        draft.complete = states is not None and interfaces is not None
        draft.states = states or frozenset()
        draft.interfaces = frozenset(name for name in interfaces or () if name in KNOWN_INTERFACES)
        draft.name = atspi_text.name(_prop(name_r, str))
        count = _prop(count_r, int)
        draft.count_known = isinstance(count, int) and count >= 0
        draft.child_count = count if isinstance(count, int) and count >= 0 else 0
        if draft.role == ROLE_UNREADABLE:
            draft.role_name = "unknown"
        else:
            draft.role_name = ROLE_NAMES.get(draft.role, "")

    def _scan(
        self,
        root: Ref,
        *,
        max_nodes: int,
        max_depth: int,
        max_children: int,
        deadline: float,
        app_label: str,
        left_out: list[_Draft] | None = None,
    ) -> _Scan:
        """Breadth-first basic reads of ``root`` and its showing descendants.

        A node below the root that reports itself not SHOWING is left out with its
        subtree. That is no proof that it is out of view: given *left_out*, it is added
        there, but for a VISIBLE viewport, which is kept (:mod:`~.atspi_unseen`). A node whose
        states could not be read is kept, so the secure rule
        sees it. A DEFUNCT node is left out too. A child on another bus belongs to
        another process and is never followed, which marks the scan truncated.
        """
        scan = _Scan(drafts=[])
        frontier: list[_Draft] = [_Draft(ref=root, depth=0, parent=-1)]
        seen: set[Ref] = {root}
        visited = 0
        streak = 0
        while frontier:
            room = max_nodes - visited
            if len(frontier) > room:
                scan.truncated = True
                frontier = frontier[: max(room, 0)]
                if not frontier:
                    break
            visited += len(frontier)
            results = self._walk_batch(
                [c for d in frontier for c in _basic_calls(d.ref)], deadline, app_label
            )
            kept: list[_Draft] = []
            for at, draft in enumerate(frontier):
                mine = results[at * _BASIC_COUNT : (at + 1) * _BASIC_COUNT]
                streak = streak + 1 if _timed_out(mine) else 0
                if streak >= UNRESPONSIVE_STREAK or (draft.depth == 0 and _timed_out(mine)):
                    raise AtspiAppUnresponsive(app_label)
                self._apply_basic(draft, mine)
                if STATE_DEFUNCT in draft.states:
                    if draft.depth == 0:
                        raise AtspiNoFrame(app_label)
                    continue
                if draft.depth > 0 and draft.states_known and STATE_SHOWING not in draft.states:
                    if left_out is None:
                        continue
                    if draft.role != ROLE_VIEWPORT or STATE_VISIBLE not in draft.states:
                        left_out.append(draft)
                        continue
                draft.at = len(scan.drafts)
                if draft.depth > 0:
                    scan.drafts[draft.parent].kids.append(draft.at)
                scan.drafts.append(draft)
                kept.append(draft)
            frontier = self._children(
                kept, scan, seen, max_depth, max_children, deadline, app_label
            )
        return scan

    def _children(
        self,
        kept: list[_Draft],
        scan: _Scan,
        seen: set[Ref],
        max_depth: int,
        max_children: int,
        deadline: float,
        app_label: str,
    ) -> list[_Draft]:
        """List the children of this level's kept nodes; return the next frontier."""
        plan: list[tuple[_Draft, int, bool]] = []
        calls: list[Call] = []
        for draft in kept:
            if not draft.count_known:
                scan.truncated = True
                continue
            if draft.child_count <= 0:
                continue
            if draft.depth >= max_depth:
                scan.depth_truncated = True
                continue
            index = draft.at
            managed = STATE_MANAGES_DESCENDANTS in draft.states
            if managed or draft.child_count > max_children:
                limit = min(MANAGED_CHILD_LIMIT, max_children)
                bound = min(draft.child_count, limit)
                if draft.child_count > bound and not managed:
                    # A cut ordinary container may hide a password field past the cut.
                    # A container that manages its descendants builds them on demand
                    # as rows and cells, so its bounded read is not a truncation.
                    scan.truncated = True
                for position in range(bound):
                    plan.append((draft, index, True))
                    calls.append(
                        _call(draft.ref, IFACE_ACCESSIBLE, "GetChildAtIndex", "i", (position,))
                    )
            else:
                plan.append((draft, index, False))
                calls.append(_call(draft.ref, IFACE_ACCESSIBLE, "GetChildren"))
        results = self._walk_batch(calls, deadline, app_label) if calls else []
        frontier: list[_Draft] = []
        for (draft, index, by_index), result in zip(plan, results):
            if by_index:
                listed: list[Ref | None] | None = (
                    None if isinstance(result, DBusError) else [_one_ref(result)]
                )
            else:
                listed = _ref_list(result)
                if listed is not None and len(listed) > max_children:
                    scan.truncated = True
                    listed = listed[:max_children]
            if listed is None:
                scan.truncated = True
                continue
            for ref in listed:
                if ref is None:
                    scan.truncated = True
                    continue
                if ref.is_null or ref in seen:
                    continue
                if ref.bus != draft.ref.bus:
                    scan.truncated = True
                    continue
                seen.add(ref)
                frontier.append(_Draft(ref=ref, depth=draft.depth + 1, parent=index))
        return frontier

    def _walk_batch(self, calls: Sequence[Call], deadline: float, app_label: str) -> list[Any]:
        return self._chunks(calls, deadline, app_label)

    def _check_streak(self, groups: Sequence[Sequence[Any]], app_label: str) -> None:
        """Raise when :data:`UNRESPONSIVE_STREAK` nodes in a row got only timeouts."""
        streak = 0
        for results in groups:
            if not results:
                continue
            streak = streak + 1 if _timed_out(results) else 0
            if streak >= UNRESPONSIVE_STREAK:
                raise AtspiAppUnresponsive(app_label)

    def _read_actions_and_extents(
        self, drafts: Sequence[_Draft], deadline: float, app_label: str, *, coord: int
    ) -> None:
        """Extents in *coord*, action names by position, and role names for display."""
        plan: list[tuple[int, str]] = []
        calls: list[Call] = []
        for at, draft in enumerate(drafts):
            if IFACE_COMPONENT in draft.interfaces:
                plan.append((at, "extents"))
                calls.append(_call(draft.ref, IFACE_COMPONENT, "GetExtents", "u", (coord,)))
            if IFACE_ACTION in draft.interfaces:
                plan.append((at, "actions"))
                calls.append(_get(draft.ref, IFACE_ACTION, "NActions"))
            if draft.role != ROLE_UNREADABLE and draft.role not in ROLE_NAMES:
                plan.append((at, "role_name"))
                calls.append(_call(draft.ref, IFACE_ACCESSIBLE, "GetRoleName"))
        results = self._walk_batch(calls, deadline, app_label) if calls else []
        self._check_streak(_grouped(plan, results, len(drafts)), app_label)
        positions: list[tuple[int, int]] = []
        for (at, kind), result in zip(plan, results):
            draft = drafts[at]
            if kind == "extents":
                draft.extents = _extents(result)
            elif kind == "actions":
                count = _prop(result, int)
                if count is not None and count > 0:
                    positions.extend((at, i) for i in range(min(count, MAX_ACTIONS)))
            else:
                draft.role_name = clean_text(_first_str(result) or "")[:TOOLKIT_FIELD_LIMIT]
        if not positions:
            return
        names_r = self._walk_batch(
            [_call(drafts[at].ref, IFACE_ACTION, "GetName", "i", (i,)) for at, i in positions],
            deadline,
            app_label,
        )
        self._check_streak(
            _grouped([(at, "name") for at, _ in positions], names_r, len(drafts)), app_label
        )
        # A name that cannot be read becomes action<i>, so the names stay index-aligned
        # with DoAction and no position shifts onto another action.
        names: dict[int, list[str]] = {}
        for (at, i), result in zip(positions, names_r):
            name = (_first_str(result) or "").strip().lower()[:TOOLKIT_FIELD_LIMIT]
            names.setdefault(at, []).append(name or f"action{i}")
        for at, current in names.items():
            drafts[at].action_names = tuple(current)

    def _read_text_and_values(
        self, drafts: Sequence[_Draft], text_limit: int, deadline: float, app_label: str
    ) -> None:
        """Text and range values of the nodes that are not secure; a long text's two ends."""
        plan: list[tuple[int, str]] = []
        calls: list[Call] = []
        for at, draft in enumerate(drafts):
            if draft.secure_reason:
                continue
            draft.text_unread = IFACE_TEXT in draft.interfaces or draft.role in TEXT_INPUT_ROLES
            if IFACE_TEXT in draft.interfaces and text_limit > 0:
                plan.append((at, "count"))
                calls.append(_get(draft.ref, IFACE_TEXT, "CharacterCount"))
            if IFACE_VALUE in draft.interfaces and draft.role in RANGE_ROLES:
                plan.append((at, "value"))
                calls.append(_get(draft.ref, IFACE_VALUE, "CurrentValue"))
        results = self._walk_batch(calls, deadline, app_label) if calls else []
        self._check_streak(_grouped(plan, results, len(drafts)), app_label)
        reads: list[tuple[int, int, int]] = []
        for (at, kind), result in zip(plan, results):
            if kind == "count":
                count = _prop(result, int)
                drafts[at].text_unread = count is None
                drafts[at].length = max(count or 0, 0)
                reads += [(at, *part) for part in atspi_text.ranges(drafts[at].length, text_limit)]
            else:
                drafts[at].value = _prop(result, float)
        fields = [d for d in drafts if d.name and not d.secure_reason and takes_typing(d)]
        calls = [_call(drafts[at].ref, IFACE_TEXT, "GetText", "ii", (s, e)) for at, s, e in reads]
        calls += [_get(d.ref, IFACE_ACCESSIBLE, "Name") for d in fields]  # some give their text
        results = self._walk_batch(calls, deadline, app_label) if calls else []
        for draft, result in zip(fields, results[len(reads) :]):
            draft.text_unread |= atspi_text.name(_prop(result, str)) != draft.name
        for (at, start, end), result in zip(reads, results):
            text = clean_text(_first_str(result) or "")[: end - start]
            drafts[at].text_unread |= not text  # it failed, or was cleared since the count
            drafts[at].text = atspi_text.joined(drafts[at].text, start, text, text_limit)

    def _selected_text(
        self, drafts: Sequence[_Draft], text_limit: int, deadline: float
    ) -> tuple[str, str]:
        """The selection in the focused node: the last focused in pre-order, which is the
        deepest, as the snapshot marks it; a container above it may report FOCUSED too.
        And the text around it, which can say that a part of a credential is selected."""
        order = [drafts[at] for at in _pre_order_indices(drafts)]
        focused = next((d for d in reversed(order) if STATE_FOCUSED in d.states), None)
        if focused is None or focused.secure_reason or IFACE_TEXT not in focused.interfaces:
            return "", ""
        if text_limit <= 0 or self._clock() >= deadline:
            return "", ""
        try:
            count = self.call(focused.ref, IFACE_TEXT, "GetNSelections", deadline=deadline)
            if not count or _int(count[0]) is None or count[0] <= 0:
                return "", ""
            span = self.call(focused.ref, IFACE_TEXT, "GetSelection", "i", (0,), deadline=deadline)
            if len(span) != 2 or _int(span[0]) is None or _int(span[1]) is None:
                return "", ""
            start, end = int(span[0]), int(span[1])
            if start < 0 or end <= start:
                return "", ""
            end = min(end, start + text_limit + atspi_text.READ_PAST_LIMIT)
            text = self.call(
                focused.ref, IFACE_TEXT, "GetText", "ii", (start, end), deadline=deadline
            )
            # Read apart: a toolkit can count in units that are not Python's characters.
            wide = atspi_text.READ_END
            span = (max(0, start - wide), max(end, min(focused.length, end + wide)))
            around = self.call(focused.ref, IFACE_TEXT, "GetText", "ii", span, deadline=deadline)
        except (DBusTimeout, DBusRemoteError):
            return "", ""
        picked, near = _first_str(text), _first_str(around)
        return (clean_text(picked), clean_text(near)) if picked and near else ("", "")

    def _verdicts(self, drafts: Sequence[_Draft], toolkit: tuple[str, str]) -> None:
        for draft in drafts:
            draft.secure_reason = secure_verdict(
                draft.role,
                draft.interfaces,
                draft.states,
                draft.action_names,
                toolkit,
                complete=draft.complete,
            )

    def walk(
        self,
        frame: Ref,
        *,
        max_nodes: int,
        max_depth: int,
        text_limit: int,
        deadline: float,
        app_label: str = "",
    ) -> Walk:
        """Read ``frame`` and its showing descendants within the budgets and the deadline.

        ``max_nodes`` counts nodes visited, and nodes left over set ``truncated``. A
        node at ``max_depth`` with children sets ``depth_truncated``. A node whose
        children could not be listed sets ``truncated``. Raises
        :class:`AtspiAppUnresponsive` on a hung app or a passed deadline,
        :class:`AtspiNoFrame` when the frame is defunct, and lets
        :class:`DBusConnectionLost` through.
        """
        from kiro_crew.computer_use import atspi_unseen

        if self._clock() >= deadline:
            raise AtspiAppUnresponsive(app_label)
        toolkit, silent = self._read_toolkit(frame.bus, deadline)
        if silent:
            raise AtspiAppUnresponsive(app_label)
        left_out: list[_Draft] = []
        scan = self._scan(
            frame,
            max_nodes=max(1, max_nodes),
            max_depth=max(0, max_depth),
            max_children=MAX_CHILDREN_PER_NODE,
            deadline=deadline,
            app_label=app_label,
            left_out=left_out,
        )
        drafts = scan.drafts
        self._read_actions_and_extents(drafts, deadline, app_label, coord=_coord_type(toolkit))
        self._verdicts(drafts, toolkit)
        self._read_text_and_values(drafts, text_limit, deadline, app_label)
        selected, around = self._selected_text(drafts, text_limit, deadline)
        saw_secure, stop = atspi_unseen.check(self, scan, left_out, toolkit, deadline)
        return Walk(
            frame=frame,
            nodes=_pre_order(drafts),
            truncated=scan.truncated,
            depth_truncated=scan.depth_truncated,
            toolkit=toolkit,
            selected_text=selected,
            selected_from=around,
            saw_secure=saw_secure,
            stop=stop,
        )

    def scan(
        self,
        root: Ref,
        *,
        max_nodes: int,
        max_depth: int,
        max_children: int,
        toolkit: tuple[str, str],
        deadline: float,
    ) -> tuple[Node, ...]:
        """Basic reads of ``root`` and its showing descendants, without text or actions.

        Pre-order, ``root`` first, with the same bounds and refusals as :meth:`walk`.
        For a search near one element, such as its scroll bars.
        """
        found = self._scan(
            root,
            max_nodes=max(1, max_nodes),
            max_depth=max(0, max_depth),
            max_children=max(1, max_children),
            deadline=deadline,
            app_label="",
        )
        self._verdicts(found.drafts, toolkit)
        return _pre_order(found.drafts)

    def read_node(self, ref: Ref, *, toolkit: tuple[str, str], deadline: float) -> Node:
        """A fresh read of one node: the basic reads, its actions and its extents.

        Its text and value are not read. Raises :class:`AtspiElementGone` when the
        object or its application is gone from the bus or the node is DEFUNCT, and
        :class:`DBusTimeout` when the application answered none of the reads.
        """
        results = self.batch(_basic_calls(ref), deadline=deadline)
        role_r = results[0]
        if isinstance(role_r, DBusRemoteError) and role_r.name in _GONE_ERRORS:
            raise AtspiElementGone()
        if _timed_out(results):
            raise DBusTimeout("the application did not answer the accessibility read in time")
        draft = _Draft(ref=ref, depth=0, parent=-1)
        self._apply_basic(draft, results)
        if STATE_DEFUNCT in draft.states:
            raise AtspiElementGone()
        self._read_actions_and_extents([draft], deadline, "", coord=_coord_type(toolkit))
        self._verdicts([draft], toolkit)
        return draft.freeze(-1)


def _grouped(plan: Sequence[tuple[int, str]], results: Sequence[Any], size: int) -> list[list[Any]]:
    """The results of one phase grouped by node, in node order."""
    groups: list[list[Any]] = [[] for _ in range(size)]
    for (at, _kind), result in zip(plan, results):
        groups[at].append(result)
    return groups


def _pre_order_indices(drafts: Sequence[_Draft]) -> list[int]:
    """Draft positions in pre-order, frame first."""
    order: list[int] = []
    stack = [0] if drafts else []
    while stack:
        at = stack.pop()
        order.append(at)
        stack.extend(reversed(drafts[at].kids))
    return order


def _pre_order(drafts: Sequence[_Draft]) -> tuple[Node, ...]:
    """The drafts in pre-order, frame first, with parents re-indexed to match."""
    if not drafts:
        return ()
    order = _pre_order_indices(drafts)
    where = {old: new for new, old in enumerate(order)}
    return tuple(
        drafts[old].freeze(where[drafts[old].parent] if drafts[old].parent >= 0 else -1)
        for old in order
    )
