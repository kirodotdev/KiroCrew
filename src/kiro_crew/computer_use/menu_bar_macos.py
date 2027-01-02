"""Which menu item a Cmd chord would reach in a macOS app, read from its menu bar.

An app looks a Cmd chord up in its menus while it has a key window, and without one a
chord posted to a background app can do nothing while the driver reports it sent. So
before ``macos_driver.press_key`` posts one to an app that does not read as frontmost,
:func:`background_item` asks whether it is one of the app's menu shortcuts. When it is,
the driver borrows the window the call names (``macos_skylight.key_window``) and posts the
chord into it, so it acts there and not in another window of the app. The menu item is
never pressed in its place: an ``AXPress`` answered success and did nothing in TextEdit
and Preview, whose items stay as they were when the menu was last open. For the same
reason an item that reads as disabled is no reason to refuse.

:func:`why_not` refuses the items that end the app or take its window away, and so is any
other whose window cannot be borrowed. An item is known by its ``AXIdentifier``, which is its
action and so the same in every language and on every shortcut a person gives it. One whose
identifier says nothing goes through on the standard editing chords only: on any other it
could be a Close that was moved there.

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
from kiro_crew.computer_use.snapshot_macos import BROWSER_BUNDLE_IDS
from kiro_crew.computer_use.types import AX_TITLE, AppRef
from kiro_crew.computer_use.work_interval_macos import working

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

#: Where an Electron app's bundle carries its framework.
ELECTRON_FRAMEWORK = ("Contents", "Frameworks", "Electron Framework.framework")

REFUSAL_BACKGROUND_MENU_CHORD = (
    "refusing {key} in '{app}': it is the shortcut for the menu item \"{item}\", and "
    "'{app}' {front} the frontmost app, where {why}, so nothing was sent. Do it through an "
    "element in the window with computer_click, computer_set_value or "
    "computer_perform_action, or ask the user to bring the app to the front"
)
WHY_LEAVES = "a shortcut that quits the app or takes its window away is never sent"
WHY_UNNAMED = (
    "only the usual editing shortcuts are sent, because the app does not name what this item "
    "does and it could close the window"
)
WHY_NO_WINDOW = "macOS may ignore the shortcut or apply it to another window"
AX_IDENTIFIER = "AXIdentifier"
#: The items that quit the app or close, hide or minimize its windows, by AppKit's action
#: names and by those that Word and Excel give.
LEAVING_ITEMS = frozenset(
    {
        "NSAlternateQuitMenuItem",
        "close:",
        "closeAll:",
        "hide:",
        "hideOtherApplications:",
        "miniaturize:",
        "miniaturizeAll:",
        "orderOut:",
        "performClose:",
        "performMiniaturize:",
        "terminate:",
        "HideApplication_MenuItem",
        "HideOthers_MenuItem",
        "Minimize_MenuItem",
        "QuitApplication_MenuItem",
    }
)
#: How the identifier of an item starts that has no name: Finder and TextEdit number theirs.
_NUMBERED = "_NS:"
#: What an unnamed item may be sent for, as the character and the modifiers beside Cmd: New,
#: Save, Undo, Redo, Select All, Copy, Cut, Paste, Find, Bold, Italic and Underline. A Close that
#: a person put on one of these is sent too, since nothing in the menu tells it apart.
_EDITING_CHORDS = frozenset({(key, 0) for key in "nszacxvfbiu"} | {("z", keymap.FLAG_SHIFT)})


@dataclass(frozen=True)
class MenuItem:
    """One menu item a chord reaches: its title path from the bar, and its action's name."""

    path: tuple[str, ...]
    identifier: str = ""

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
            path = tuple(_title(elem) for elem in (*trail, item))
            return MenuItem(path=path, identifier=macos_ffi.ax_str(item, AX_IDENTIFIER))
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


@working()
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


def background_item(
    app: AppRef,
    keycode: int,
    flags: int,
    frontmost: "bool | None",
    table: "LayoutTable | None",
) -> "MenuItem | None":
    """The menu item a Cmd chord is the shortcut of, in a native app that is not in front.

    ``None``, so the key goes as before, for a chord without Cmd, for an app that reads
    as frontmost, for a browser or an Electron app, and when no menu item is found.
    *frontmost* is ``apps_macos.is_frontmost``'s answer; an unreadable one (``None``)
    is not frontmost here. *table* is the keyboard layout the chord was resolved on, for
    the menu items' characters.
    """
    if not flags & keymap.FLAG_COMMAND or frontmost is True:
        return None
    if keeps_key_route(app.pid):
        return None
    return find_menu_item(app.pid, keycode, flags, table)


def why_not(item: MenuItem, key: str, flags: int) -> str:
    """Why *item*'s chord *key* with *flags* is not sent to an app behind, or ``""``."""
    if item.identifier in LEAVING_ITEMS:
        return WHY_LEAVES
    if item.identifier and not item.identifier.startswith(_NUMBERED):
        return ""
    others = flags & CHORD_MODIFIER_FLAGS & ~keymap.FLAG_COMMAND
    char = (keymap.key_character(key) or "").lower()
    return "" if (char, others) in _EDITING_CHORDS else WHY_UNNAMED


def refusal(app: AppRef, key: str, item: MenuItem, frontmost: "bool | None", why: str) -> str:
    """The refusal for *item*'s chord, by *why*, one of the ``WHY_*`` texts."""
    return REFUSAL_BACKGROUND_MENU_CHORD.format(
        key=key,
        app=app.bundle_id or app.name,
        item=item.label,
        front="may not be" if frontmost is None else "is not",
        why=why,
    )


__all__ = [
    "AX_IDENTIFIER",
    "AX_MENU_BAR",
    "AX_MENU_ITEM_CMD_CHAR",
    "AX_MENU_ITEM_CMD_MODIFIERS",
    "BROWSER_BUNDLE_IDS",
    "CHORD_MODIFIER_FLAGS",
    "ELECTRON_FRAMEWORK",
    "LEAVING_ITEMS",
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
    "UNTITLED_MENU",
    "WHY_LEAVES",
    "WHY_NO_WINDOW",
    "WHY_UNNAMED",
    "MenuItem",
    "background_item",
    "find_menu_item",
    "item_chord",
    "keeps_key_route",
    "refusal",
    "why_not",
]
