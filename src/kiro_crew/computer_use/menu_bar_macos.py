"""Which menu item a Cmd chord would reach in a macOS app, read from its menu bar.

macOS hands a Cmd shortcut to the frontmost app's menu bar and key window. One posted
to a background app's pid can do nothing while the driver reports it sent: Cmd+A to a
background TextEdit left the selection unchanged, and so did pressing Edit > Select All
through ``AXPress``. So before ``macos_driver.press_key`` posts a Cmd chord to an app
that does not read as frontmost, :func:`background_chord_refusal` asks whether the chord
is one of the app's menu shortcuts, and when it is the key is refused, naming the item
and whether it is enabled. No key is posted and no item is pressed in its place: an
item acts on the app's key window, which need not be the window the agent read, and a
press did nothing in the measured case.

Three kinds of target keep the key route, because their Cmd chords reach the page or
the app's own handlers as well as the menu: the frontmost app, a browser in
:data:`BROWSER_BUNDLE_IDS`, and an Electron app (its bundle ships
:data:`ELECTRON_FRAMEWORK`).

What the reader does:

* It walks ``AXMenuBar`` from the application element, skipping the bar's first item,
  the Apple menu, which belongs to the system rather than to the app. Each item's key
  equivalent is ``AXMenuItemCmdChar`` with ``AXMenuItemCmdModifiers``, turned into the
  same ``(keycode, flags)`` pair ``macos_keyboard_layout.parse_key`` returns for a
  chord, through the same table of the current keyboard layout, so a chord and an item
  are compared in one form. An item whose character no key of the layout types (an
  arrow, a function key, Delete) is never matched, and its chord goes as before.
* The first item that matches wins, in menu order, which is the order AppKit searches.
* The walk is bounded by :data:`MAX_MENU_ITEMS` items, :data:`MAX_MENU_DEPTH` levels of
  submenu and :data:`MENU_READ_BUDGET_SECS` of reading. A menu bar that cannot be
  read, or a walk that stops at a bound, names no item, so the key is posted as it was
  before this check, with the background caveat.
* Every reference it reads is released before it returns, and it never raises.

The ``computer_get_state`` tree stays window-scoped: this module is the one reader of
``AXMenuBar``, and a menu item is never an ``element_index`` target.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from typing import Any, Callable

from kiro_crew.computer_use import apps_macos, keymap, macos_ffi, macos_keyboard_layout, render
from kiro_crew.computer_use.macos_keyboard_layout import LayoutTable
from kiro_crew.computer_use.snapshot_macos import CHROMIUM_BROWSER_BUNDLE_IDS
from kiro_crew.computer_use.types import AX_ENABLED, AX_TITLE, AppRef

logger = logging.getLogger(__name__)

AX_MENU_BAR = "AXMenuBar"
AX_MENU_ITEM_CMD_CHAR = "AXMenuItemCmdChar"
AX_MENU_ITEM_CMD_MODIFIERS = "AXMenuItemCmdModifiers"

#: ``AXMenuItemCmdModifiers`` bits. A value of 0 means Cmd alone; the last bit says the
#: shortcut carries no Cmd at all, so it is never a Cmd chord.
MENU_MODIFIER_SHIFT = 1
MENU_MODIFIER_OPTION = 2
MENU_MODIFIER_CONTROL = 4
MENU_MODIFIER_NO_COMMAND = 8

#: The modifiers a menu shortcut can carry, as ``keymap`` flag masks. A chord's other
#: bits (Fn, Caps Lock) are left out of the comparison.
CHORD_MODIFIER_FLAGS = (
    keymap.FLAG_COMMAND | keymap.FLAG_SHIFT | keymap.FLAG_ALTERNATE | keymap.FLAG_CONTROL
)

#: Items read in one walk, submenus included.
MAX_MENU_ITEMS = 2000
#: Menu levels read below a bar item: its menu, then nested submenus.
MAX_MENU_DEPTH = 4
#: Wall-clock seconds one walk may spend reading.
MENU_READ_BUDGET_SECS = 0.5
#: Characters kept of each title in a refusal's menu path.
MENU_TITLE_LIMIT = 60
MENU_PATH_SEPARATOR = " > "
UNTITLED_MENU = "(untitled)"

#: Browsers whose Cmd chords keep the key route: the Chromium builds the snapshot
#: already treats as browsers, plus Safari, Edge and Firefox.
BROWSER_BUNDLE_IDS = CHROMIUM_BROWSER_BUNDLE_IDS | frozenset(
    {
        "com.apple.Safari",
        "com.apple.SafariTechnologyPreview",
        "com.microsoft.edgemac",
        "org.mozilla.firefox",
    }
)
#: Where an Electron app's bundle carries its framework.
ELECTRON_FRAMEWORK = ("Contents", "Frameworks", "Electron Framework.framework")

REFUSAL_BACKGROUND_MENU_CHORD = (
    "refusing {key} in '{app}': it is the shortcut for the menu item \"{item}\" "
    "({state}), and '{app}' {front} the frontmost app, where macOS may ignore the "
    "shortcut or apply it to another window, so nothing was sent. Do it through an "
    "element in the window with computer_click, computer_set_value or "
    "computer_perform_action, or ask the user to bring the app to the front"
)
STATE_ENABLED = "enabled"
STATE_DISABLED = "disabled"


@dataclass(frozen=True)
class MenuItem:
    """One menu item a chord reaches: its title path from the bar, and its state."""

    path: tuple[str, ...]
    enabled: bool

    @property
    def label(self) -> str:
        return MENU_PATH_SEPARATOR.join(self.path)


class _Stop(Exception):
    """A walk reached one of its bounds."""


def item_chord(
    char: str, modifiers: "int | None", table: "LayoutTable | None"
) -> "tuple[int, int] | None":
    """The ``(keycode, flags)`` a menu shortcut is, as a chord is sent on *table*'s layout.

    *char* is ``AXMenuItemCmdChar`` and *modifiers* ``AXMenuItemCmdModifiers`` (absent
    reads as 0, Cmd alone). A letter is folded to lower case first, so Shift comes only
    from the modifier bits; a character that needs Shift on the layout (``?`` on a US
    one) carries it, as it does in a chord. ``None`` for a shortcut without Cmd, for a
    character no key of the layout types, and for any character when *table* is None.
    """
    bits = modifiers or 0
    if bits & MENU_MODIFIER_NO_COMMAND or len(char) != 1:
        return None
    keystroke = macos_keyboard_layout.shortcut_key(char.lower(), table)
    if keystroke is None:
        return None
    keycode, needs_shift = keystroke
    flags = keymap.FLAG_COMMAND | (keymap.FLAG_SHIFT if needs_shift else 0)
    if bits & MENU_MODIFIER_SHIFT:
        flags |= keymap.FLAG_SHIFT
    if bits & MENU_MODIFIER_OPTION:
        flags |= keymap.FLAG_ALTERNATE
    if bits & MENU_MODIFIER_CONTROL:
        flags |= keymap.FLAG_CONTROL
    return keycode, flags


class _Walk:
    """One bounded search of a menu bar for the item a chord reaches."""

    def __init__(
        self, want: "tuple[int, int]", table: "LayoutTable | None", clock: Callable[[], float]
    ) -> None:
        self.want = want
        self.table = table
        self.clock = clock
        self.deadline = clock() + MENU_READ_BUDGET_SECS
        self.read = 0

    def bar(self, app_elem: Any) -> "MenuItem | None":
        with macos_ffi.ax_owned_attr(app_elem, AX_MENU_BAR) as (bar, err):
            if err != macos_ffi.AX_ERR_SUCCESS or not bar:
                return None
            if not macos_ffi.cf_is(bar, macos_ffi.type_ids().ax_element):
                return None
            heads = macos_ffi.ax_children(bar)
            try:
                for head in heads[1:]:
                    found = self.holder(head, (head,), 0)
                    if found is not None:
                        return found
            finally:
                macos_ffi.release_all(heads)
        return None

    def holder(self, holder: Any, trail: "tuple[Any, ...]", depth: int) -> "MenuItem | None":
        """Search the menus *holder* opens: a bar item's menu, or an item's submenu."""
        menus = macos_ffi.ax_children(holder)
        try:
            for menu in menus:
                items = macos_ffi.ax_children(menu, limit=MAX_MENU_ITEMS - self.read + 1)
                try:
                    for item in items:
                        found = self.item(item, trail, depth)
                        if found is not None:
                            return found
                finally:
                    macos_ffi.release_all(items)
        finally:
            macos_ffi.release_all(menus)
        return None

    def item(self, item: Any, trail: "tuple[Any, ...]", depth: int) -> "MenuItem | None":
        self.read += 1
        if self.read > MAX_MENU_ITEMS or self.clock() > self.deadline:
            raise _Stop
        char = macos_ffi.ax_str(item, AX_MENU_ITEM_CMD_CHAR)
        if char:
            if item_chord(char, _modifiers(item), self.table) != self.want:
                return None
            return MenuItem(
                path=tuple(_title(elem) for elem in (*trail, item)),
                enabled=macos_ffi.ax_bool(item, AX_ENABLED, default=True),
            )
        if depth + 1 >= MAX_MENU_DEPTH:
            return None
        return self.holder(item, (*trail, item), depth + 1)


def _modifiers(item: Any) -> "int | None":
    with macos_ffi.ax_owned_attr(item, AX_MENU_ITEM_CMD_MODIFIERS) as (value, err):
        if err != macos_ffi.AX_ERR_SUCCESS or value is None:
            return None
        return macos_ffi.cf_number_int(value)


def _title(elem: Any) -> str:
    return render.clip_alone(macos_ffi.ax_str(elem, AX_TITLE), MENU_TITLE_LIMIT) or UNTITLED_MENU


def find_menu_item(
    pid: int,
    keycode: int,
    flags: int,
    table: "LayoutTable | None",
    *,
    clock: Callable[[], float] = time.monotonic,
) -> "MenuItem | None":
    """The menu item of *pid* whose shortcut is the chord ``(keycode, flags)``, or ``None``.

    *table* is the keyboard layout the chord was resolved on (None for a named key).
    ``None`` for a chord without Cmd, when no item matches, when the menu bar cannot be
    read, when the walk reaches a bound, and on any exception.
    """
    want = (keycode, flags & CHORD_MODIFIER_FLAGS)
    if not want[1] & keymap.FLAG_COMMAND:
        return None
    try:
        with macos_ffi.ax_application(int(pid)) as app_elem:
            if not app_elem:
                return None
            return _Walk(want, table, clock).bar(app_elem)
    except _Stop:
        logger.debug("menu bar walk for pid %s stopped at a bound", pid)
    except Exception:
        logger.debug("menu bar walk for pid %s failed", pid, exc_info=True)
    return None


def keeps_key_route(pid: int) -> bool:
    """Is *pid* a browser in :data:`BROWSER_BUNDLE_IDS` or an Electron app? Never raises."""
    try:
        bundle = apps_macos.bundle_of(pid)
        if not bundle:
            return False
        bundle_id, _name = apps_macos.bundle_identity_at(bundle)
        if bundle_id in BROWSER_BUNDLE_IDS:
            return True
        return os.path.isdir(os.path.join(bundle, *ELECTRON_FRAMEWORK))
    except Exception:
        logger.debug("bundle check for pid %s failed", pid, exc_info=True)
        return False


def background_chord_refusal(
    app: AppRef,
    key: str,
    keycode: int,
    flags: int,
    frontmost: "bool | None",
    table: "LayoutTable | None",
) -> "str | None":
    """The refusal for a Cmd chord that is a menu shortcut of a background native app.

    ``None``, so the key goes as before, for a chord without Cmd, for an app that reads
    as frontmost, for a browser or an Electron app, and when no menu item is found.
    *frontmost* is ``apps_macos.is_frontmost``'s answer; an unreadable one (``None``)
    is not frontmost here, and the refusal says the app may not be. *table* is the
    keyboard layout the chord was resolved on, for the menu items' characters.
    """
    if not flags & keymap.FLAG_COMMAND or frontmost is True:
        return None
    if keeps_key_route(app.pid):
        return None
    item = find_menu_item(app.pid, keycode, flags, table)
    if item is None:
        return None
    return REFUSAL_BACKGROUND_MENU_CHORD.format(
        key=key,
        app=app.bundle_id or app.name,
        item=item.label,
        state=STATE_ENABLED if item.enabled else STATE_DISABLED,
        front="may not be" if frontmost is None else "is not",
    )


__all__ = [
    "AX_MENU_BAR",
    "AX_MENU_ITEM_CMD_CHAR",
    "AX_MENU_ITEM_CMD_MODIFIERS",
    "BROWSER_BUNDLE_IDS",
    "CHORD_MODIFIER_FLAGS",
    "ELECTRON_FRAMEWORK",
    "MAX_MENU_DEPTH",
    "MAX_MENU_ITEMS",
    "MENU_MODIFIER_CONTROL",
    "MENU_MODIFIER_NO_COMMAND",
    "MENU_MODIFIER_OPTION",
    "MENU_MODIFIER_SHIFT",
    "MENU_PATH_SEPARATOR",
    "MENU_READ_BUDGET_SECS",
    "MENU_TITLE_LIMIT",
    "REFUSAL_BACKGROUND_MENU_CHORD",
    "STATE_DISABLED",
    "STATE_ENABLED",
    "UNTITLED_MENU",
    "MenuItem",
    "background_chord_refusal",
    "find_menu_item",
    "item_chord",
    "keeps_key_route",
]
