"""Modeled computer-use windows, for pinning the size of what a model reads.

Each :class:`WindowModel` stands in for one real window: the records a walk of it
returns before an action, the records after it, and the one action in between. The
records follow what the native walkers emit (roles, action names, traits, values and
window-local frames), so the renderer and the dispatcher treat them like a real walk.
They are models, not recordings: no screen was read to build them, and every title
and value is invented.

The windows are TextEdit, both Calculators, Notepad, both Settings apps, a window on
each platform whose content is drawn (only its frame is listed), and two
Chromium-like pages, each at 508 nodes and at the 1200-node default budget: one
whose rows run near 86 chars and one whose rows run near 42, the two ends of what
a web row might cost. Windows records come out in containment order, with a depth
that counts only the containers listed, because that is what ``snapshot_windows``
emits.

:class:`ModeledWindowBackend` serves one model through the backend seam, so a test
measures the text ``tools.dispatch_tool`` really returns. It applies the request's
node and depth budget the way a walker does, and attaches a screenshot only where
``floors.screenshot_permitted`` allows one.

Plain module, never collected.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field, replace
from typing import Any, Mapping

from kiro_crew.computer_use import capture_macos, floors, walk_stop
from kiro_crew.computer_use.types import (
    AX_PRESS_ACTION,
    AX_SHOW_MENU_ACTION,
    DEFAULT_MAX_TREE_NODES,
    SCREENSHOT_DIR_NAME,
    SCREENSHOT_FILE_PREFIX,
    SCREENSHOT_FILE_SUFFIX,
    TOOL_CLICK,
    TOOL_PRESS_KEY,
    TOOL_TYPE_TEXT,
    TRAIT_EDITABLE,
    TRAIT_SELECTED,
    WINDOWS_ACTION_COLLAPSE,
    WINDOWS_ACTION_EXPAND,
    WINDOWS_ACTION_PRESS,
    WINDOWS_ACTION_SELECT,
    WINDOWS_ACTION_TOGGLE,
    AppRef,
    ClickRequest,
    DriverResult,
    ElementRec,
    Snapshot,
    SnapshotRequest,
)
from kiro_crew.testing.fake_computer_use import FakeComputerUseBackend

Frame = tuple[float, float, float, float]

# macOS action names as the Accessibility API reports them. The renderer prints
# them verbatim, all but AXShowMenu and AXScrollToVisible, so their length is part
# of what the pin measures.
_RAISE = "AXRaise"
_CONFIRM = "AXConfirm"
_CANCEL = "AXCancel"
_SCROLL_TO = "AXScrollToVisible"
_PRESS = (AX_PRESS_ACTION,)
_PRESS_MENU = (AX_PRESS_ACTION, AX_SHOW_MENU_ACTION)
#: What a Chromium page advertises on every node, and on a link before them.
_WEB_ANY = (AX_SHOW_MENU_ACTION, _SCROLL_TO)
_WEB_LINK = (AX_PRESS_ACTION, AX_SHOW_MENU_ACTION, _SCROLL_TO)

_WIN_PRESS = (WINDOWS_ACTION_PRESS,)
_WIN_MENU = (WINDOWS_ACTION_EXPAND, WINDOWS_ACTION_COLLAPSE)

#: Size of the encoded frame a 1280px q55 capture produced on the window the spec
#: measured (``computer-use.md``, Screenshot pipeline). Only its length is read.
_JPEG_BYTES = 24_766
#: Spool directories with the length the real ones have on each platform. The
#: path is printed byte-exact in the screenshot note, so its length counts.
_MAC_SPOOL = "/var/folders/7x/3k2v9q1d5n8b6m4c0zr2wy1h0000gn/T"
_WIN_SPOOL = "C:\\Users\\crew\\AppData\\Local\\Temp"
#: A fixed spool name, shaped like ``service._persist_image``'s, so the note
#: is the same on every run.
_SHOT_NAME = f"{SCREENSHOT_FILE_PREFIX}1769472013411-k3v9q2xa{SCREENSHOT_FILE_SUFFIX}"

#: A memo, typed into the text editors. Long enough that a refresh repeats a
#: real document's worth of text, and short of the default per-field limit.
_MEMO = (
    "Notes for Friday\n"
    "The quarterly report is ready for review.\n"
    "Send comments to the team before noon so we can close it out."
)


@dataclass(frozen=True)
class WindowModel:
    """One modeled window, the action a test drives in it, and its result.

    *before* and *after* are walk orders: indices are dense and assigned in the
    order the records appear. *args* are the action's tool arguments without
    ``app``; *detail* is the confirmation the driver returns for it, in the
    drivers' own wording.
    """

    name: str
    app: AppRef
    bounds: Frame
    #: Image pixels per frame unit: 2 on a Retina Mac, where frames are points.
    density: float
    before: tuple[ElementRec, ...]
    after: tuple[ElementRec, ...]
    tool: str
    args: Mapping[str, Any]
    detail: str
    spool: str = field(default=_MAC_SPOOL)

    def image_size(self, max_px: int) -> tuple[int, int]:
        """The capture's pixel size at a *max_px* long edge, as the driver and encoder size it.

        The macOS and Windows drivers shorten the edge to keep the frame inside the
        pixel budget, and every model is one of their windows.
        """
        width = self.bounds[2] * self.density
        height = self.bounds[3] * self.density
        edge = capture_macos.budget_long_edge(self.bounds, max_px)
        scale = min(1.0, edge / max(width, height))
        return round(width * scale), round(height * scale)

    @property
    def shot_path(self) -> str:
        sep = "\\" if "\\" in self.spool else "/"
        return sep.join((self.spool, SCREENSHOT_DIR_NAME, _SHOT_NAME))


class _Rows:
    """Numbers records in the order they are added, as a walk does."""

    def __init__(self) -> None:
        self._recs: list[ElementRec] = []

    def add(
        self,
        depth: int,
        role: str,
        title: str = "",
        frame: "Frame | None" = None,
        *,
        value: str = "",
        actions: tuple[str, ...] = (),
        traits: tuple[str, ...] = (),
        subrole: str = "",
        enabled: bool = True,
        focused: bool = False,
    ) -> int:
        index = len(self._recs)
        self._recs.append(
            ElementRec(
                index=index,
                role=role,
                subrole=subrole,
                title=title,
                value=value,
                actions=actions,
                depth=depth,
                enabled=enabled,
                frame=frame,
                traits=traits,
                focused=focused,
            )
        )
        return index

    def __len__(self) -> int:
        return len(self._recs)

    def done(self) -> tuple[ElementRec, ...]:
        return tuple(self._recs)


def _listed(recs: tuple[ElementRec, ...]) -> tuple[ElementRec, ...]:
    """Give each row the depth the Windows listing does: one below its container.

    The models give a row the depth of the walk, which also counts the levels of the
    wrappers the snapshot elides. The rows are in containment order, so a row's
    container is the nearest earlier row that is shallower.
    """
    listed: list[ElementRec] = []
    above: list[tuple[int, int]] = []
    for rec in recs:
        while above and above[-1][0] >= rec.depth:
            above.pop()
        depth = above[-1][1] + 1 if above else rec.depth
        listed.append(replace(rec, depth=depth))
        above.append((rec.depth, depth))
    return tuple(listed)


def _index_of(recs: tuple[ElementRec, ...], role: str, label: "str | None" = None) -> int:
    """The index of the one record with *role*, and *label* as its title or value."""
    found = [
        r.index for r in recs if r.role == role and (label is None or label in (r.title, r.value))
    ]
    assert len(found) == 1, f"expected one {role} {label!r}, found {found}"
    return found[0]


# ── macOS ──


def _mac_window_buttons(rows: _Rows) -> None:
    rows.add(1, "AXButton", value="close button", frame=(12, 9, 14, 16), actions=_PRESS)
    rows.add(1, "AXButton", value="full screen button", frame=(52, 9, 14, 16), actions=_PRESS)
    rows.add(1, "AXButton", value="minimize button", frame=(32, 9, 14, 16), actions=_PRESS)


def _textedit_rows(document: str) -> tuple[ElementRec, ...]:
    rows = _Rows()
    rows.add(0, "AXWindow", "Untitled", (0, 0, 838, 660), actions=(_RAISE,))
    _mac_window_buttons(rows)
    rows.add(1, "AXStaticText", value="Untitled", frame=(380, 7, 78, 16))
    rows.add(1, "AXPopUpButton", value="Body", frame=(10, 36, 92, 22), actions=_PRESS_MENU)
    rows.add(1, "AXPopUpButton", value="Helvetica", frame=(108, 36, 118, 22), actions=_PRESS_MENU)
    rows.add(1, "AXPopUpButton", value="Regular", frame=(232, 36, 86, 22), actions=_PRESS_MENU)
    rows.add(
        1,
        "AXComboBox",
        "Font size",
        (324, 36, 48, 22),
        value="12",
        actions=(AX_SHOW_MENU_ACTION, _CONFIRM),
        traits=(TRAIT_EDITABLE,),
    )
    rows.add(1, "AXColorWell", value="Text color", frame=(378, 36, 40, 22), actions=_PRESS)
    rows.add(1, "AXColorWell", value="Background color", frame=(424, 36, 40, 22), actions=_PRESS)
    for i, name in enumerate(("Bold", "Italic", "Underline")):
        rows.add(1, "AXCheckBox", name, (470 + 30 * i, 36, 28, 22), value="0", actions=_PRESS)
    rows.add(1, "AXRadioGroup", value="Text alignment", frame=(566, 36, 120, 22))
    for i, name in enumerate(("Align Left", "Center", "Justify", "Align Right")):
        rows.add(
            2,
            "AXRadioButton",
            name,
            (566 + 30 * i, 36, 30, 22),
            value="1" if i == 0 else "0",
            actions=_PRESS,
            traits=(TRAIT_SELECTED,) if i == 0 else (),
        )
    rows.add(1, "AXPopUpButton", value="1.0", frame=(692, 36, 58, 22), actions=_PRESS_MENU)
    rows.add(1, "AXPopUpButton", value="None", frame=(756, 36, 70, 22), actions=_PRESS_MENU)
    rows.add(1, "AXRuler", value="Ruler", frame=(0, 64, 838, 32))
    for name, x in (("Left margin", 12), ("First line indent", 12), ("Right margin", 810)):
        rows.add(2, "AXRulerMarker", name, (x, 80, 9, 12), value=str(x))
    for stop in range(1, 15):
        x = 12 + 56 * stop
        rows.add(2, "AXRulerMarker", "Left tab stop", (x, 80, 9, 12), value=str(x))
    rows.add(1, "AXScrollArea", frame=(0, 96, 838, 564))
    rows.add(
        2,
        "AXTextArea",
        frame=(0, 96, 823, 564),
        value=document,
        actions=(AX_SHOW_MENU_ACTION,),
        traits=(TRAIT_EDITABLE,),
        focused=True,
    )
    rows.add(2, "AXScrollBar", frame=(823, 96, 15, 564), value="0")
    rows.add(3, "AXValueIndicator", frame=(823, 96, 15, 120), value="0")
    return rows.done()


def _textedit() -> WindowModel:
    before = _textedit_rows("")
    editor = _index_of(before, "AXTextArea")
    return WindowModel(
        name="mac-textedit",
        app=AppRef(
            name="TextEdit",
            pid=4121,
            bundle_id="com.apple.TextEdit",
            window_id=311,
            window_title="Untitled",
        ),
        bounds=(412, 188, 838, 660),
        density=2.0,
        before=before,
        after=_textedit_rows(_MEMO),
        tool=TOOL_TYPE_TEXT,
        args={"element_index": editor, "text": _MEMO},
        detail=f"typed {len(_MEMO)} character(s) into element {editor}",
    )


_MAC_CALC_KEYS = (
    ("All Clear", "Change sign", "Percent", "Divide"),
    ("7", "8", "9", "Multiply"),
    ("4", "5", "6", "Subtract"),
    ("1", "2", "3", "Add"),
    ("Convert", "0", "Decimal", "Equals"),
)


def _mac_calculator_rows(display: str) -> tuple[ElementRec, ...]:
    rows = _Rows()
    rows.add(0, "AXWindow", "Calculator", (0, 0, 232, 408), actions=(_RAISE,))
    _mac_window_buttons(rows)
    rows.add(1, "AXPopUpButton", value="Basic", frame=(176, 6, 44, 22), actions=_PRESS_MENU)
    rows.add(1, "AXStaticText", value=display, frame=(16, 72, 200, 58))
    for r, line in enumerate(_MAC_CALC_KEYS):
        for c, key in enumerate(line):
            rows.add(1, "AXButton", key, (12 + 54 * c, 146 + 52 * r, 48, 48), actions=_PRESS)
    return rows.done()


def _mac_calculator() -> WindowModel:
    before = _mac_calculator_rows("1")
    two = _index_of(before, "AXButton", "2")
    return WindowModel(
        name="mac-calculator",
        app=AppRef(
            name="Calculator",
            pid=4133,
            bundle_id="com.apple.calculator",
            window_id=318,
            window_title="Calculator",
        ),
        bounds=(980, 240, 232, 408),
        density=2.0,
        before=before,
        after=_mac_calculator_rows("12"),
        tool=TOOL_CLICK,
        args={"element_index": two},
        detail=f"pressed element {two}",
    )


_MAC_SIDEBAR = (
    "Wi-Fi",
    "Bluetooth",
    "Network",
    "Battery",
    "General",
    "Accessibility",
    "Appearance",
    "Apple Intelligence & Siri",
    "Control Center",
    "Desktop & Dock",
    "Displays",
    "Spotlight",
    "Wallpaper",
    "Notifications",
    "Sound",
    "Focus",
    "Screen Time",
    "Lock Screen",
    "Privacy & Security",
    "Touch ID & Password",
    "Users & Groups",
    "Internet Accounts",
    "Game Center",
    "iCloud",
    "Wallet & Apple Pay",
    "Keyboard",
    "Mouse",
    "Trackpad",
    "Printers & Scanners",
    "Screen Saver",
    "Energy",
)

#: Lock Screen settings: label, control role, value.
_MAC_LOCK_SCREEN = (
    ("Start Screen Saver when inactive", "AXPopUpButton", "For 20 minutes"),
    ("Turn display off on battery when inactive", "AXPopUpButton", "For 2 minutes"),
    ("Turn display off on power adapter when inactive", "AXPopUpButton", "For 10 minutes"),
    (
        "Require password after screen saver begins or display is turned off",
        "AXPopUpButton",
        "Immediately",
    ),
    ("Show large clock", "AXPopUpButton", "On Lock Screen"),
    ("Show password hints", "AXCheckBox", "0"),
    ("Show message when locked", "AXCheckBox", "0"),
    ("Login window shows", "AXPopUpButton", "List of users"),
    ("Show the Sleep, Restart, and Shut Down buttons", "AXCheckBox", "1"),
    ("Show Input menu in login window", "AXCheckBox", "0"),
)

_MAC_SCREEN_SAVER_MENU = (
    "Never",
    "For 1 minute",
    "For 2 minutes",
    "For 5 minutes",
    "For 10 minutes",
    "For 20 minutes",
    "For 30 minutes",
    "For 1 hour",
    "For 2 hours",
    "For 3 hours",
)


def _mac_settings_rows(menu_open: bool) -> tuple[ElementRec, ...]:
    rows = _Rows()
    rows.add(0, "AXWindow", "Lock Screen", (0, 0, 715, 640), actions=(_RAISE,))
    _mac_window_buttons(rows)
    rows.add(1, "AXTextField", frame=(10, 40, 200, 28), value="Search", traits=(TRAIT_EDITABLE,))
    rows.add(1, "AXScrollArea", frame=(0, 76, 220, 564))
    rows.add(2, "AXOutline", value="Sidebar", frame=(0, 76, 220, 564))
    rows.add(3, "AXRow", frame=(8, 80, 204, 48))
    rows.add(4, "AXCell", frame=(8, 80, 204, 48))
    rows.add(5, "AXImage", value="Apple Account", frame=(14, 86, 36, 36))
    rows.add(5, "AXStaticText", value="Sign in with your Apple Account", frame=(56, 92, 150, 26))
    for i, item in enumerate(_MAC_SIDEBAR):
        y = 136 + 28 * i
        selected = (TRAIT_SELECTED,) if item == "Lock Screen" else ()
        rows.add(3, "AXRow", frame=(8, y, 204, 28), traits=selected)
        rows.add(4, "AXCell", frame=(8, y, 204, 28))
        rows.add(5, "AXImage", value=item, frame=(14, y + 4, 20, 20))
        rows.add(5, "AXStaticText", value=item, frame=(40, y + 6, 160, 16))
    rows.add(2, "AXScrollBar", frame=(212, 76, 8, 564), value="0")
    rows.add(3, "AXValueIndicator", frame=(212, 76, 8, 240), value="0")
    rows.add(1, "AXButton", value="Back", frame=(232, 12, 28, 24), actions=_PRESS, enabled=False)
    rows.add(1, "AXButton", value="Forward", frame=(262, 12, 28, 24), actions=_PRESS)
    rows.add(1, "AXStaticText", value="Lock Screen", frame=(298, 14, 120, 20))
    rows.add(1, "AXScrollArea", frame=(220, 52, 495, 588))
    rows.add(2, "AXHeading", value="Lock Screen", frame=(240, 60, 455, 22))
    for i, (label, role, value) in enumerate(_MAC_LOCK_SCREEN):
        y = 96 + 44 * i
        rows.add(2, "AXStaticText", value=label, frame=(240, y + 12, 290, 16))
        actions = _PRESS_MENU if role == "AXPopUpButton" else _PRESS
        rows.add(2, role, label, (540, y + 8, 155, 24), value=value, actions=actions)
        if menu_open and i == 0:
            rows.add(3, "AXMenu", frame=(540, y + 34, 160, 22 * len(_MAC_SCREEN_SAVER_MENU)))
            for j, entry in enumerate(_MAC_SCREEN_SAVER_MENU):
                rows.add(
                    4,
                    "AXMenuItem",
                    entry,
                    (540, y + 34 + 22 * j, 160, 22),
                    actions=(AX_PRESS_ACTION, _CANCEL),
                )
    rows.add(2, "AXButton", "Accessibility Options…", (420, 556, 170, 24), actions=_PRESS)
    rows.add(2, "AXButton", "Help", (667, 600, 28, 24), actions=_PRESS)
    rows.add(2, "AXScrollBar", frame=(707, 52, 8, 588), value="0")
    rows.add(3, "AXValueIndicator", frame=(707, 52, 8, 400), value="0")
    return rows.done()


def _mac_settings() -> WindowModel:
    before = _mac_settings_rows(menu_open=False)
    popup = _index_of(before, "AXPopUpButton", _MAC_LOCK_SCREEN[0][0])
    return WindowModel(
        name="mac-settings",
        app=AppRef(
            name="System Settings",
            pid=4140,
            bundle_id="com.apple.systempreferences",
            window_id=325,
            window_title="Lock Screen",
        ),
        bounds=(360, 140, 715, 640),
        density=2.0,
        before=before,
        after=_mac_settings_rows(menu_open=True),
        tool=TOOL_CLICK,
        args={"element_index": popup},
        detail=f"pressed element {popup}",
    )


# ── Windows ──


def _win_caption(rows: _Rows, depth: int, width: float) -> None:
    for i, name in enumerate(("Minimize", "Maximize", "Close")):
        rows.add(depth, "Button", name, (width - 138 + 46 * i, 0, 46, 32), actions=_WIN_PRESS)


def _notepad_rows(document: str) -> tuple[ElementRec, ...]:
    flat = document.replace("\n", "\r\n")
    lines = document.split("\n")
    rows = _Rows()
    rows.add(0, "Window", "Untitled - Notepad", (0, 0, 1200, 800))
    rows.add(1, "TitleBar", "Untitled - Notepad", (0, 0, 1200, 32))
    rows.add(2, "MenuBar", "System Menu Bar", (0, 0, 32, 32))
    rows.add(3, "MenuItem", "System", (0, 0, 32, 32), actions=_WIN_MENU)
    _win_caption(rows, 2, 1200)
    rows.add(2, "Tab", "Tabs", (0, 0, 900, 40))
    rows.add(3, "TabItem", "Untitled", (8, 4, 220, 36), actions=(WINDOWS_ACTION_SELECT,))
    rows.add(4, "Button", "Close Tab", (196, 12, 24, 24), actions=_WIN_PRESS)
    rows.add(3, "Button", "Add New Tab", (232, 8, 32, 28), actions=_WIN_PRESS)
    rows.add(3, "MenuBar", "Menu", (0, 40, 240, 32))
    for i, name in enumerate(("File", "Edit", "View")):
        rows.add(4, "MenuItem", name, (8 + 52 * i, 40, 48, 32), actions=_WIN_MENU)
    rows.add(3, "Button", "Copilot", (1110, 44, 36, 28), actions=_WIN_PRESS)
    rows.add(3, "Button", "Settings", (1150, 44, 36, 28), actions=_WIN_PRESS)
    rows.add(
        3,
        "Document",
        "Text editor",
        (0, 76, 1184, 692),
        value=flat,
        traits=(TRAIT_EDITABLE,),
        focused=True,
    )
    rows.add(4, "ScrollBar", "Vertical", (1184, 76, 16, 692))
    for i, name in enumerate(("Line up", "Page up", "Page down", "Line down")):
        rows.add(5, "Button", name, (1184, 76 + 172 * i, 16, 16), actions=_WIN_PRESS)
    rows.add(2, "StatusBar", "Status bar", (0, 768, 1200, 32))
    status = (
        f"Ln {len(lines)}, Col {len(lines[-1]) + 1}",
        f"{len(document)} characters",
        "Plain text",
        "100%",
        "Windows (CRLF)",
        "UTF-8",
    )
    for i, text in enumerate(status):
        rows.add(4, "Text", text, (12 + 150 * i, 774, 140, 20))
    return _listed(rows.done())


def _notepad() -> WindowModel:
    before = _notepad_rows("")
    doc = _index_of(before, "Document", "Text editor")
    return WindowModel(
        name="win-notepad",
        app=AppRef(
            name="Notepad",
            pid=7312,
            bundle_id="Notepad.exe",
            window_id=0x2A0B4C,
            window_title="Untitled - Notepad",
        ),
        bounds=(240, 120, 1200, 800),
        density=1.0,
        before=before,
        after=_notepad_rows(_MEMO),
        tool=TOOL_TYPE_TEXT,
        args={"element_index": doc, "text": _MEMO},
        detail=f"typed {len(_MEMO)} character(s) into element {doc}",
        spool=_WIN_SPOOL,
    )


_WIN_CALC_GROUPS = (
    (
        "Memory controls",
        (
            ("Clear all memory", False),
            ("Memory recall", False),
            ("Memory add", True),
            ("Memory subtract", True),
            ("Memory store", True),
            ("Open memory flyout", False),
        ),
    ),
    (
        "Display controls",
        (("Percent", True), ("Clear entry", True), ("Clear", True), ("Backspace", True)),
    ),
    ("Standard functions", (("Reciprocal", True), ("Square", True), ("Square root", True))),
    (
        "Standard operators",
        (
            ("Divide by", True),
            ("Multiply by", True),
            ("Minus", True),
            ("Plus", True),
            ("Equals", True),
        ),
    ),
    (
        "Number pad",
        tuple(
            (name, True)
            for name in (
                "Zero",
                "One",
                "Two",
                "Three",
                "Four",
                "Five",
                "Six",
                "Seven",
                "Eight",
                "Nine",
                "Decimal separator",
                "Positive negative",
            )
        ),
    ),
)


def _win_calculator_rows(display: str) -> tuple[ElementRec, ...]:
    rows = _Rows()
    rows.add(0, "Window", "Calculator", (0, 0, 322, 501))
    rows.add(1, "TitleBar", "Calculator", (0, 0, 322, 32))
    _win_caption(rows, 2, 322)
    rows.add(2, "Button", "Open Navigation", (4, 36, 40, 36), actions=_WIN_PRESS)
    rows.add(2, "Text", "Standard Calculator mode", (48, 40, 120, 28))
    rows.add(2, "Button", "Keep on top", (172, 40, 32, 28), actions=_WIN_PRESS)
    rows.add(2, "Button", "Open history flyout", (282, 40, 36, 28), actions=_WIN_PRESS)
    rows.add(2, "Text", "Expression is ", (8, 80, 306, 20))
    rows.add(2, "Text", f"Display is {display}", (8, 100, 306, 60))
    for g, (group, keys) in enumerate(_WIN_CALC_GROUPS):
        rows.add(2, "Group", group, (2, 164 + 40 * g, 318, 40))
        for k, (key, enabled) in enumerate(keys):
            rows.add(
                3,
                "Button",
                key,
                (2 + 80 * (k % 4), 168 + 40 * g + 54 * (k // 4), 78, 52),
                actions=_WIN_PRESS,
                enabled=enabled,
            )
    rows.add(2, "Button", "History", (4, 470, 60, 28), actions=_WIN_PRESS)
    rows.add(2, "Button", "Memory", (68, 470, 60, 28), actions=_WIN_PRESS)
    return _listed(rows.done())


def _win_calculator() -> WindowModel:
    before = _win_calculator_rows("1")
    two = _index_of(before, "Button", "Two")
    return WindowModel(
        name="win-calculator",
        app=AppRef(
            name="Calculator",
            pid=8820,
            bundle_id="Calculator",
            window_id=0x1C0D12,
            window_title="Calculator",
        ),
        bounds=(860, 200, 322, 501),
        density=1.0,
        before=before,
        after=_win_calculator_rows("12"),
        tool=TOOL_CLICK,
        args={"element_index": two},
        detail=f"pressed element {two}",
        spool=_WIN_SPOOL,
    )


_WIN_NAV = (
    "Home",
    "System",
    "Bluetooth & devices",
    "Network & internet",
    "Personalization",
    "Apps",
    "Accounts",
    "Time & language",
    "Gaming",
    "Accessibility",
    "Privacy & security",
    "Windows Update",
)


def _win_settings_rows(night_light: str) -> tuple[ElementRec, ...]:
    rows = _Rows()
    rows.add(0, "Window", "Settings", (0, 0, 1100, 760))
    rows.add(1, "TitleBar", "Settings", (0, 0, 1100, 48))
    rows.add(2, "Button", "Back", (8, 8, 40, 32), actions=_WIN_PRESS)
    rows.add(2, "Text", "Settings", (56, 14, 60, 20))
    _win_caption(rows, 2, 1100)
    rows.add(3, "Button", "Local Account", (16, 60, 280, 72), actions=_WIN_PRESS)
    rows.add(3, "Edit", "Find a setting", (16, 144, 280, 32), traits=(TRAIT_EDITABLE,))
    rows.add(3, "List", "Navigation", (8, 188, 296, 560))
    for i, item in enumerate(_WIN_NAV):
        rows.add(
            4,
            "ListItem",
            item,
            (8, 188 + 36 * i, 296, 36),
            actions=(WINDOWS_ACTION_SELECT,),
            traits=(TRAIT_SELECTED,) if item == "System" else (),
        )
    rows.add(3, "Text", "System", (328, 60, 90, 40))
    rows.add(3, "Text", "Display", (436, 60, 120, 40))
    rows.add(4, "Text", "Brightness & color", (328, 120, 300, 20))
    rows.add(4, "Text", "Brightness", (344, 156, 200, 20))
    rows.add(4, "Slider", "Brightness", (760, 152, 280, 28), value="70")
    rows.add(
        4,
        "CheckBox",
        "Change brightness automatically when lighting changes",
        (344, 196, 500, 24),
        actions=(WINDOWS_ACTION_TOGGLE,),
    )
    rows.add(4, "Text", "Night light", (344, 244, 200, 20))
    rows.add(4, "Text", "Use warmer colors to help block blue light", (344, 264, 360, 18))
    rows.add(4, "Text", night_light, (920, 252, 30, 20))
    rows.add(4, "Button", "Night light", (960, 248, 40, 24), actions=(WINDOWS_ACTION_TOGGLE,))
    rows.add(4, "Button", "Night light settings", (1010, 244, 32, 32), actions=_WIN_PRESS)
    rows.add(4, "Button", "HDR", (328, 300, 728, 64), actions=_WIN_PRESS)
    rows.add(4, "Text", "Scale & layout", (328, 388, 300, 20))
    for i, (name, value) in enumerate(
        (
            ("Scale", "150% (Recommended)"),
            ("Display resolution", "2560 × 1600 (Recommended)"),
            ("Display orientation", "Landscape"),
        )
    ):
        y = 420 + 56 * i
        rows.add(4, "Text", name, (344, y + 16, 240, 20))
        rows.add(4, "ComboBox", name, (800, y + 10, 240, 32), value=value, actions=_WIN_MENU)
    rows.add(4, "Button", "Multiple displays", (328, 600, 728, 56), actions=_WIN_MENU)
    rows.add(4, "Text", "Related settings", (328, 676, 300, 20))
    for i, name in enumerate(("Advanced display", "Graphics")):
        rows.add(4, "Button", name, (328, 704 + 64 * i, 728, 56), actions=_WIN_PRESS)
    for i, name in enumerate(("Get help", "Give feedback")):
        rows.add(4, "Hyperlink", name, (344, 840 + 32 * i, 120, 20), actions=_WIN_PRESS)
    rows.add(3, "ScrollBar", "Vertical", (1088, 48, 12, 712))
    for i, name in enumerate(("Line up", "Page up", "Page down", "Line down")):
        rows.add(4, "Button", name, (1088, 48 + 178 * i, 12, 12), actions=_WIN_PRESS)
    return _listed(rows.done())


def _win_settings() -> WindowModel:
    before = _win_settings_rows("Off")
    toggle = _index_of(before, "Button", "Night light")
    return WindowModel(
        name="win-settings",
        app=AppRef(
            name="Settings",
            pid=9104,
            bundle_id="Settings",
            window_id=0x3E0A16,
            window_title="Settings",
        ),
        bounds=(300, 100, 1100, 760),
        density=1.0,
        before=before,
        after=_win_settings_rows("On"),
        tool=TOOL_PRESS_KEY,
        args={"element_index": toggle, "key": "space"},
        detail="sent space",
        spool=_WIN_SPOOL,
    )


# ── Chromium-like pages ──

#: Link texts on the documentation page, and the headings its sections take.
_DOC_TOPICS = (
    "Create a project",
    "Run your first task",
    "Schedule a job",
    "Connect a channel",
    "Review the audit trail",
    "Pricing and plans",
    "Release notes",
)
_DOC_PARAGRAPH = "Install the tools and sign in once before you start."

#: The schedule page's columns, and the values its rows cycle through.
_JOB_COLUMNS = ("Job", "Runs", "Next", "Last", "Owner")
_JOB_CYCLES = (
    ("backup", "sync", "report", "cleanup", "export"),
    ("hourly", "daily", "weekly"),
    ("02:00", "06:30", "12:15", "18:45"),
    ("ok", "ok", "failed"),
    ("ops", "data", "web"),
)


def _chrome_toolbar(rows: _Rows, page: str, url: str) -> None:
    """The window and the toolbar a page sits under."""
    rows.add(0, "AXWindow", page, (0, 0, 1440, 900), actions=(_RAISE,))
    rows.add(1, "AXButton", "Back", (78, 44, 28, 28), actions=_PRESS)
    rows.add(1, "AXButton", "Reload", (142, 44, 28, 28), actions=_PRESS)
    rows.add(
        1,
        "AXTextField",
        "Address and search bar",
        (180, 44, 980, 28),
        value=url,
        traits=(TRAIT_EDITABLE,),
    )


def _docs_rows(nodes: int, query: str) -> tuple[ElementRec, ...]:
    """A documentation page on macOS: rows near 56 chars, 86 with both web actions.

    Every node advertises AXShowMenu and AXScrollToVisible, and a link AXPress
    before them, so no wrapper group is elided and each one costs a row; the rows
    leave the two names out. Whether a real Chromium page does this is unverified,
    which is why this page has a short-row partner in :func:`_schedule_rows`.
    """
    rows = _Rows()
    _chrome_toolbar(rows, "Docs - Example", "example.com/docs/getting-started")
    rows.add(1, "AXWebArea", "Getting started - Docs", (0, 84, 1440, 816), actions=_WEB_ANY)
    rows.add(2, "AXGroup", frame=(0, 84, 1440, 64), actions=_WEB_ANY)
    rows.add(
        3,
        "AXTextField",
        "Search the docs",
        (980, 100, 320, 32),
        value=query,
        traits=(TRAIT_EDITABLE,),
        actions=_WEB_ANY,
    )
    y = 160
    section = 0
    while len(rows) < nodes:
        topic = _DOC_TOPICS[section % len(_DOC_TOPICS)]
        rows.add(2, "AXGroup", frame=(240, y, 960, 400), actions=_WEB_ANY)
        rows.add(3, "AXGroup", frame=(240, y, 960, 32), actions=_WEB_ANY)
        rows.add(4, "AXHeading", topic, (240, y, 960, 32), actions=_WEB_ANY)
        rows.add(5, "AXStaticText", topic, (240, y, 8 * len(topic), 32), actions=_WEB_ANY)
        rows.add(3, "AXGroup", frame=(240, y + 44, 960, 40), actions=_WEB_ANY)
        rows.add(4, "AXStaticText", _DOC_PARAGRAPH, (240, y + 44, 960, 40), actions=_WEB_ANY)
        rows.add(3, "AXList", frame=(260, y + 96, 940, 168), actions=_WEB_ANY)
        for item in range(4):
            name = _DOC_TOPICS[(section + item + 1) % len(_DOC_TOPICS)]
            iy = y + 96 + 42 * item
            width = 8 * len(name)
            rows.add(4, "AXGroup", frame=(260, iy, 940, 42), actions=_WEB_ANY)
            rows.add(5, "AXGroup", frame=(280, iy + 10, width, 20), actions=_WEB_ANY)
            rows.add(6, "AXLink", name, (280, iy + 10, width, 20), actions=_WEB_LINK)
            rows.add(7, "AXStaticText", name, (280, iy + 10, width, 20), actions=_WEB_ANY)
        y += 280
        section += 1
    return rows.done()[:nodes]


def _schedule_rows(nodes: int, query: str) -> tuple[ElementRec, ...]:
    """A table of scheduled jobs on macOS: the row style near 42 chars a row.

    Only the controls advertise an action, so the walker elides the page's
    unnamed wrapper groups and none of them is listed here. What is left is
    short rows of short cells, about as long as the rows of a small native
    window.
    """
    rows = _Rows()
    _chrome_toolbar(rows, "Jobs - Example", "example.com/jobs")
    rows.add(1, "AXWebArea", "Scheduled jobs", (0, 84, 1440, 816))
    rows.add(2, "AXHeading", "Scheduled jobs", (24, 100, 240, 32))
    rows.add(3, "AXStaticText", "Scheduled jobs", (24, 100, 240, 32))
    rows.add(
        2,
        "AXTextField",
        "Filter jobs",
        (980, 100, 320, 32),
        value=query,
        traits=(TRAIT_EDITABLE,),
    )
    rows.add(2, "AXTable", "Scheduled jobs", (24, 148, 1392, 28 * (nodes // 11 + 1)))
    line = 0
    while len(rows) < nodes:
        y = 148 + 28 * line
        rows.add(3, "AXRow", frame=(24, y, 1392, 28))
        for col, header in enumerate(_JOB_COLUMNS):
            if line == 0:
                text = header
            else:
                cycle = _JOB_CYCLES[col]
                text = cycle[line % len(cycle)]
                if col == 0:
                    text = f"{text}-{line:02d}"
            x = 24 + 160 * col
            rows.add(4, "AXCell", frame=(x, y, 160, 28))
            rows.add(5, "AXStaticText", text, (x + 8, y + 4, 8 * len(text), 20))
        line += 1
    return rows.done()[:nodes]


#: Each row style's page: its builder, the field typed into, the text, and the tab title.
_WEB_PAGES = {
    "r86": (_docs_rows, "Search the docs", "schedule a job", "Getting started - Docs"),
    "r42": (_schedule_rows, "Filter jobs", "backup", "Scheduled jobs"),
}


def _web(nodes: int, style: str) -> WindowModel:
    """The *style* page at *nodes* rendered rows.

    A 1200-node model is a 1475-node page, the size a Chrome walk counted
    (``snapshot_macos.refresh_fingerprints``), cut at the default node budget the
    way the walker cuts it. So it is truncated and gets no screenshot.
    """
    page = 1475 if nodes == DEFAULT_MAX_TREE_NODES else nodes
    build, field_label, query, title = _WEB_PAGES[style]
    before = build(page, "")
    field_index = _index_of(before, "AXTextField", field_label)
    return WindowModel(
        name=f"web-{nodes}-{style}",
        app=AppRef(
            name="Google Chrome",
            pid=5210 + nodes,
            bundle_id="com.google.Chrome",
            window_id=400 + nodes,
            window_title=title,
        ),
        bounds=(0, 25, 1440, 900),
        density=2.0,
        before=before,
        after=build(page, query),
        tool=TOOL_TYPE_TEXT,
        args={"element_index": field_index, "text": query},
        detail=f"typed {len(query)} character(s) into element {field_index}",
    )


def _mac_canvas_rows() -> tuple[ElementRec, ...]:
    """A window whose content is one drawn view: the macOS walk lists only its frame."""
    rows = _Rows()
    rows.add(0, "AXWindow", "Canvas", (0, 0, 320, 232), actions=(_RAISE,))
    rows.add(1, "AXButton", frame=(8, 8, 16, 16), actions=_PRESS, subrole="AXCloseButton")
    rows.add(1, "AXButton", frame=(54, 8, 16, 16), actions=_PRESS, subrole="AXZoomButton")
    rows.add(2, "AXGroup", frame=(55, 9, 14, 14))
    rows.add(1, "AXButton", frame=(31, 8, 16, 16), actions=_PRESS, subrole="AXMinimizeButton")
    rows.add(1, "AXStaticText", value="Canvas", frame=(82, 8, 96, 16))
    return rows.done()


def _mac_canvas() -> WindowModel:
    rows = _mac_canvas_rows()
    return WindowModel(
        name="mac-canvas",
        app=AppRef(
            name="Canvas",
            pid=4190,
            bundle_id="dev.example.canvas",
            window_id=402,
            window_title="Canvas",
        ),
        bounds=(200, 485, 320, 232),
        density=2.0,
        before=rows,
        after=rows,
        tool=TOOL_CLICK,
        args={"x": 300, "y": 590},
        detail="left click at (300, 590) in 'Canvas' (app_post)",
    )


def _win_canvas_rows() -> tuple[ElementRec, ...]:
    """A Win32 window that paints its own client area: the walk lists its title bar."""
    rows = _Rows()
    rows.add(1, "TitleBar", "Canvas", (24, 3, 600, 28))
    rows.add(2, "MenuBar", "System", (8, 8, 22, 22))
    rows.add(3, "MenuItem", "System", (8, 8, 22, 22), actions=_WIN_MENU)
    _win_caption(rows, 2, 640)
    return _listed(rows.done())


def _win_canvas() -> WindowModel:
    rows = _win_canvas_rows()
    return WindowModel(
        name="win-canvas",
        app=AppRef(
            name="canvas",
            pid=6120,
            bundle_id="canvas.exe",
            window_id=0x3C0A12,
            window_title="Canvas",
        ),
        bounds=(320, 140, 640, 480),
        density=1.0,
        before=rows,
        after=rows,
        tool=TOOL_CLICK,
        args={"x": 600, "y": 380},
        detail="left-clicked (600, 380) in canvas.exe 1x",
        spool=_WIN_SPOOL,
    )


def _all() -> dict[str, WindowModel]:
    models = (
        _textedit(),
        _mac_calculator(),
        _mac_settings(),
        _mac_canvas(),
        _notepad(),
        _win_calculator(),
        _win_settings(),
        _win_canvas(),
        _web(508, "r42"),
        _web(508, "r86"),
        _web(DEFAULT_MAX_TREE_NODES, "r42"),
        _web(DEFAULT_MAX_TREE_NODES, "r86"),
    )
    return {model.name: model for model in models}


#: Every model, by the name its pin row carries.
WINDOWS: dict[str, WindowModel] = _all()


class ModeledWindowBackend(FakeComputerUseBackend):
    """Serves one :class:`WindowModel` through the backend seam.

    The shipped fake supplies status, permissions and the journal. This class
    replaces what a walk returns, and makes the model's one action switch the
    window to its *after* records, the way the real window changes under a click.
    """

    def __init__(self) -> None:
        super().__init__()
        self.model: "WindowModel | None" = None
        self.acted = False

    def serve(self, model: WindowModel) -> None:
        self.model = model
        self.apps = (model.app,)
        self.acted = False

    def _current(self) -> WindowModel:
        assert self.model is not None, "serve() a model before dispatching to it"
        return self.model

    def snapshot(self, app: AppRef, req: SnapshotRequest) -> DriverResult:
        model = self._current()
        walked = model.after if self.acted else model.before
        # The walk's own budgets: a node past max_depth is not read, and the walk
        # stops at max_nodes with the truncation flag set.
        kept = tuple(rec for rec in walked if rec.depth <= req.max_depth)
        depth_truncated = len(kept) < len(walked)
        truncated = len(kept) > req.max_nodes
        kept = tuple(replace(rec, index=i) for i, rec in enumerate(kept[: req.max_nodes]))
        snap = Snapshot(
            app=app,
            elements=kept,
            window_title=app.window_title,
            # The index ages a snapshot from this stamp; a model is always fresh.
            captured_at=time.monotonic(),
            truncated=truncated,
            depth_truncated=depth_truncated,
            # The macOS and Windows walks say a full budget stopped them.
            walk_stop=walk_stop.NODES if truncated else "",
            window_bounds=model.bounds,
        )
        if req.want_image and floors.screenshot_permitted(snap):
            width, height = model.image_size(req.image_max_px)
            snap = replace(
                snap,
                image_jpeg=bytes(_JPEG_BYTES),
                image_path=model.shot_path,
                image_width=width,
                image_height=height,
            )
        return DriverResult(ok=True, app=app, snapshot=snap)

    def _act(self) -> DriverResult:
        model = self._current()
        self.acted = True
        return DriverResult(ok=True, app=model.app, text=model.detail)

    def click(
        self,
        app: AppRef,
        rec: "ElementRec | None",
        req: ClickRequest,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> DriverResult:
        return self._act()

    def type_text(
        self,
        app: AppRef,
        rec: "ElementRec | None",
        text: str,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> DriverResult:
        return self._act()

    def press_key(
        self,
        app: AppRef,
        rec: "ElementRec | None",
        key: str,
        *,
        budget: "SnapshotRequest | None" = None,
    ) -> DriverResult:
        return self._act()
