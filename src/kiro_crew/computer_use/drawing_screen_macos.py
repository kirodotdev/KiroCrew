"""What is on the Mac's screen, as far as a drawing must know, and the rule it must keep.

:func:`read` makes one pass over the on-screen window list, the displays and the screen
lock, and asks macOS whether secure keyboard entry is on. It reads window numbers, owners,
layers and bounds, never a title or a pixel.
:func:`why_not` is the one rule, asked before a mark is drawn and again every 250 ms
while it is shown (:mod:`.desktop_agent.drawing`). It answers why the mark may not be there:

* the screen is locked, or macOS did not say that it is not;
* secure keyboard entry is on: a password field has the focus, in whatever app, or a program
  such as a terminal keeps it on;
* a macOS security or permission window is on the screen. Nothing is drawn then, strokes
  included, so no drawing points at a button of one. There is no list of those: a window
  of a program under ``/System`` is one unless the program is a known ordinary one
  (:data:`SHELL`, :data:`HELPERS`, an app, an input method);
* the mark has text and lies over a System Settings window, wherever that window is in the
  stack. A stroke may lie there: it can show where to look, and it hides nothing;
* the mark belongs to a window that is gone, has moved or changed its size, or has another
  window over a part of the mark or of an element it names, on whatever layer. One whose place
  cannot be read counts as over everything below it;
* the mark belongs to its display, and a window over the drawing's own layer hides the ghost that
  says whose it is.

The person's last scroll, click or key press is read too (:data:`TOUCHES`): after one, what a mark
on a window points at may be another thing.

A program is named by its file, not by the name in the window list, which macOS translates.
One whose file cannot be read counts as a system prompt. A read that fails raises
:class:`ScreenUnreadable`, and its caller draws nothing and takes down what is shown.
"""

from __future__ import annotations

import os
import posixpath
import time
from dataclasses import dataclass, replace
from itertools import takewhile
from math import ceil, floor
from typing import Final, Iterable

from kiro_crew.computer_use import macos_ffi, macos_keyboard_layout, point_guard_macos
from kiro_crew.computer_use.annotation_proc import WINDOW_LEVEL
from kiro_crew.computer_use.desktop_agent.hold import TAKEOVER_EVENT_TYPES
from kiro_crew.computer_use.drawing_items import KIND_GHOST, MARGIN, Mark, Rect, covers, overlap
from kiro_crew.computer_use.settings_window_macos import SETTINGS_BUNDLE_PATHS

#: The parts of the desktop itself. Their windows are always there, often as large as a
#: display and clear, so they are no prompt and cover nothing.
SHELL: Final = frozenset(
    {
        "ControlCenter",
        "CursorUIViewService",
        "Dock",
        "NotificationCenter",
        "Spotlight",
        "SystemUIServer",
        "TextInputMenuAgent",
        "TextInputSwitcher",
        "WallpaperAgent",
        "WindowManager",
        "WindowServer",
    }
)
#: Programs under ``/System`` that show ordinary windows of their own or for an app, and
#: never ask for a password or a permission. One that may ask is left out: AirPlay (the
#: receiver's password), Quick Look (a locked document's), Siri and Writing Tools (consent).
HELPERS: Final = frozenset(
    {
        "Assistive Control",
        "Finder",
        "OSDUIHelper",
        "PIPAgent",
        "ThemeWidgetControlViewService",
        "VoiceOver",
        "com.apple.appkit.xpc.openAndSavePanelService",
        "screencaptureui",
    }
)
#: Where macOS keeps its own apps and input methods.
SYSTEM_APPS: Final = ("/System/Applications/", "/System/Library/Input Methods/")
SYSTEM_CRYPTEX_APPS: Final = "/Cryptexes/App/System/Applications/"
#: macOS's apps whose own work is passwords or consent, wherever a macOS keeps them. One that
#: only asks for a password at times is no such app: secure keyboard entry tells of its field.
SECRET_APPS: Final = ("Keychain Access", "Migration Assistant", "Passwords", "Siri")
#: The ordinary ones among macOS's utilities, each by its whole path. Ticket Viewer and
#: Directory Utility handle passwords and are left out.
UTILITIES: Final = tuple(
    f"/System/Library/CoreServices/Applications/{name}.app/"
    for name in (
        "About This Mac",
        "Archive Utility",
        "DVD Player",
        "Desk View",
        "Expansion Slot Utility",
        "Feedback Assistant",
        "Folder Actions Setup",
        "Wireless Diagnostics",
        "iOS App Installer",
    )
)
#: A smaller window has no room for a question and its buttons.
PROMPT_PT: Final = 40.0
#: What the person does that can change what a mark on a window points at: a key press, a scroll
#: or a mouse button, in whatever app.
TOUCHES: Final = TAKEOVER_EVENT_TYPES
#: Where a window is whose place cannot be read: it covers, and nothing is ever placed by it.
EVERYWHERE: Final[Rect] = (-1e6, -1e6, 2e6, 2e6)
#: How far a window's edge may differ between two reads and still be where it was.
SAME_PT: Final = 0.5

WHY_LOCKED: Final = "the screen is locked"
WHY_SECURE: Final = (
    "secure keyboard entry is on, so nothing is drawn: a password field has the focus, or an "
    "app such as a terminal keeps it on (its Secure Keyboard Entry menu item)"
)
WHY_PROMPT: Final = "a macOS security or permission window is open, and nothing is drawn beside one"
WHY_SETTINGS: Final = (
    "System Settings is open there, perhaps behind other windows, and no text is written over it "
    "(a ring or an arrow may be drawn); close it, or write in another place"
)
WHY_WINDOW: Final = "its window moved, closed or is hidden"
WHY_COVERED: Final = "another window covers that place"


class ScreenUnreadable(Exception):
    """The windows or the displays could not be read, so nothing may be drawn."""


@dataclass(frozen=True)
class WindowAt:
    """The window a mark belongs to, and where it was when the mark was placed."""

    window_id: int
    pid: int
    bounds: Rect
    layer: int = 0


@dataclass(frozen=True)
class Screen:
    """One reading of the screen. *windows* are all that can cover a mark, front to back."""

    displays: tuple[Rect, ...]
    windows: tuple[WindowAt, ...]
    settings: tuple[Rect, ...] = ()
    prompt: bool = False
    locked: bool = False
    secure: bool = False
    #: When this read began, and when the person last scrolled or pressed a key or a mouse
    #: button, by ``time.monotonic``.
    at: float = 0.0
    touched_at: float = 0.0
    #: The displays' ids: another display can have the same place and size.
    ids: tuple[int, ...] = ()


def read() -> Screen:
    """BLOCKING. The screen now. Raises :class:`ScreenUnreadable`, and nothing else."""
    # Before the first look: a prompt that opens while the rest is read is as old as this.
    at = time.monotonic()
    try:
        displays = macos_ffi.active_displays()
        # Without this gateway's own overlays: the drawing never covers itself.
        listed = point_guard_macos.on_screen_windows(titles=False)
        locked = macos_ffi.session_screen_locked() is not False
        secure = macos_keyboard_layout.secure_entry()
        seen = [w for w in listed if w.alpha != 0.0]
        sharing = point_guard_macos.sharing_indicator_ids(seen)
        programs = {w.pid: macos_ffi.executable_path(w.pid) for w in seen}
        # One that nothing or no text may be drawn beside must say where it is.
        unread = any(
            w.unread and (_is_settings(p) or _is_prompt(p)) for w in seen for p in [programs[w.pid]]
        )
        touched_at = time.monotonic() - min(macos_ffi.seconds_since_input(kind) for kind in TOUCHES)
    except Exception as exc:
        raise ScreenUnreadable(type(exc).__name__) from exc
    if not displays or not listed or unread:
        # A Mac with a desktop always lists windows, its menu bar's for one.
        raise ScreenUnreadable("the window list or the displays could not be read")
    own = (os.getpid(), os.getppid())
    placed = [(w, w.bounds or EVERYWHERE) for w in seen if w.bounds is not None or w.unread]
    # Kiro Crew's own panel and overlays float over everything.
    floating = {w.window_id for w, _b in placed if w.pid in own and w.layer != 0}
    windows = tuple(
        WindowAt(w.window_id, w.pid, bounds, w.layer)
        for w, bounds in placed
        if w.window_id not in (*floating, *sharing) and _name(programs[w.pid]) not in SHELL
    )
    return Screen(
        displays=tuple(displays.values()),
        ids=tuple(displays),
        windows=windows,
        at=at,
        touched_at=touched_at,
        settings=tuple(
            w.bounds for w in seen if w.bounds is not None and _is_settings(programs[w.pid])
        ),
        prompt=any(
            min(w.bounds[2:]) >= PROMPT_PT and _is_prompt(programs[w.pid])
            for w in seen
            if w.bounds is not None
        ),
        locked=locked,
        secure=secure,
    )


def why_not(mark: Mark, window: "WindowAt | None", screen: Screen) -> str:
    """Why *mark*, which belongs to *window* or to its display, may not be shown, or ``""``."""
    if screen.locked:
        return WHY_LOCKED
    if screen.secure:
        return WHY_SECURE
    if screen.prompt:
        return WHY_PROMPT
    if mark.lines and any(overlap(mark.rect, bounds) for bounds in screen.settings):
        return WHY_SETTINGS
    if window is None:
        if not mark.lines and mark.kind != KIND_GHOST:
            return ""
        mark = replace(mark, lines=())  # the ghost of a text is all its strokes
    else:
        now = next((w for w in screen.windows if w.window_id == window.window_id), None)
        if now is None or now.pid != window.pid or not _same(now.bounds, window.bounds):
            return WHY_WINDOW
    return WHY_COVERED if any(covers(b, mark) for b in above(window, screen)) else ""


def free_of_settings(text: Rect, display: Rect, screen: Screen) -> str:
    """Where a text of *text*'s size can stand on *display* clear of System Settings, in the
    arguments of the draw tool, or ``""``: any point in the largest side it fits in."""
    x, y, width, height = display
    there = [b for b in screen.settings if overlap(b, display)]
    if not there:
        return ""
    left, top = min(b[0] for b in there) - x, min(b[1] for b in there) - y
    right, foot = max(b[0] + b[2] for b in there) - x, max(b[1] + b[3] for b in there) - y
    sides = ((0, 0, left, height), (right, 0, width, height), (0, 0, width, top))
    places: list[tuple[float, Rect]] = []
    for a, b, c, d in (*sides, (0, foot, width, height)):
        # Rounded inward, with a margin on each side of the text.
        x0, y0 = ceil((a + MARGIN) / width * 100), ceil((b + MARGIN) / height * 100)
        x1 = floor((c - MARGIN - text[2]) / width * 100)
        y1 = floor((d - MARGIN - text[3]) / height * 100)
        if x0 <= x1 and y0 <= y1:
            places.append(((c - a) * (d - b), (x0 / 100, x1 / 100, y0 / 100, y1 / 100)))
    if not places:
        return ""
    _size, (left, right, top, foot) = max(places)
    number = screen.displays.index(display) + 1
    return (
        f'; it fits with display {number}, in "display" and its point at x {left:g} to {right:g} '
        f"and y {top:g} to {foot:g}"
    )


def above(window: "WindowAt | None", screen: Screen) -> tuple[Rect, ...]:
    """Where the windows are that lie over *window*, or for ``None`` over the drawing itself."""
    if window is None:
        return tuple(w.bounds for w in screen.windows if w.layer > WINDOW_LEVEL)
    over = takewhile(lambda w: w.window_id != window.window_id, screen.windows)
    return tuple(w.bounds for w in over)


def display_of(rect: Rect, displays: Iterable[Rect]) -> "Rect | None":
    """The display that holds the middle of *rect*, else one it touches, else ``None``."""
    displays = tuple(displays)
    middle = (rect[0] + rect[2] / 2, rect[1] + rect[3] / 2, 0.001, 0.001)
    return next((d for area in (middle, rect) for d in displays if overlap(d, area)), None)


def _name(program: str) -> str:
    return posixpath.basename(program)


def _is_prompt(program: str) -> bool:
    """Whether a window of *program* counts as a macOS security or permission window."""
    if any(_name(program) == app or f"/{app}.app/" in program for app in SECRET_APPS):
        return True
    if not program.startswith("/System/"):
        return not program
    known = _name(program) in SHELL or _name(program) in HELPERS
    return not (
        known or program.startswith(SYSTEM_APPS + UTILITIES) or SYSTEM_CRYPTEX_APPS in program
    )


def _is_settings(program: str) -> bool:
    return any(program.startswith(bundle + "/") for bundle in SETTINGS_BUNDLE_PATHS)


def _same(a: Rect, b: Rect) -> bool:
    return all(abs(x - y) <= SAME_PT for x, y in zip(a, b))
