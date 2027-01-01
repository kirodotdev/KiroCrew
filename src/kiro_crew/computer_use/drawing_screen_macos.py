"""What is on the Mac's screen, as far as a drawing must know, and the rule it must keep.

:func:`read` makes one pass over the on-screen window list and the displays, and asks macOS
whether secure keyboard entry is on. It reads window numbers, owners, layers and bounds, never
a title or a pixel. Both rules are asked before a mark is drawn and again every 250 ms while one
is kept (:mod:`.desktop_agent.drawing`), and what they say no to is hidden for as long as that
is so. :func:`hides_all` says why nothing at all is shown now, strokes included, so no drawing
stands beside a question of macOS's:

* secure keyboard entry is on: a password field has the focus, in whatever app, or a program
  such as a terminal keeps it on;
* a macOS security or permission window is on the screen. There is no list of those: a window
  of a program under ``/System`` is one unless the program is a known ordinary one
  (:data:`SHELL`, :data:`HELPERS`, an app, an input method). The lock screen is one.

:func:`why_not` says why one mark is not:

* it has text and lies over a System Settings window, wherever that window is in the stack. A
  stroke may lie there: it can show where to look, and it hides nothing;
* it belongs to a window that has another window over a part of the mark or of an element it
  names, on whatever layer. One whose place cannot be read counts as over everything below it;
* it belongs to its display, and a window over the drawing's own layer hides the ghost that says
  whose it is.

A program is named by its file, not by the name in the window list, which macOS translates.
One whose file cannot be read counts as a system prompt. A read that fails raises
:class:`ScreenUnreadable`, and its caller draws nothing and hides what is shown.
"""

from __future__ import annotations

import os
import posixpath
import time
from dataclasses import dataclass, field, replace
from itertools import takewhile
from math import ceil, floor
from typing import Final, Iterable

from kiro_crew.computer_use import macos_ffi, macos_keyboard_layout, point_guard_macos
from kiro_crew.computer_use.annotation_proc import WINDOW_LEVEL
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
#: Where a window is whose place cannot be read: it covers, and nothing is ever placed by it.
EVERYWHERE: Final[Rect] = (-1e6, -1e6, 2e6, 2e6)

WHY_SECURE: Final = (
    "secure keyboard entry is on: a password field has the focus, or an app such as a terminal "
    "keeps it on (its Secure Keyboard Entry menu item)"
)
WHY_PROMPT: Final = "a macOS security or permission window is open"
WHY_SETTINGS: Final = (
    "System Settings is open there, perhaps behind other windows, and no text is written over it "
    "(a ring or an arrow may be drawn); close it, or write in another place"
)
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
    #: The name of its program's file, for the log.
    program: str = field(default="", compare=False)


@dataclass(frozen=True)
class Screen:
    """One reading of the screen. *windows* are all that can cover a mark, front to back."""

    displays: tuple[Rect, ...]
    windows: tuple[WindowAt, ...]
    settings: tuple[Rect, ...] = ()
    prompt: bool = False
    #: The names of the programs that are the prompt, for the log.
    asking: tuple[str, ...] = field(default=(), compare=False)
    secure: bool = False
    #: The displays' ids: another display can have the same place and size.
    ids: tuple[int, ...] = ()
    #: When this reading began, by ``time.monotonic``.
    at: float = field(default=0.0, compare=False)


def read() -> Screen:
    """BLOCKING. The screen now. Raises :class:`ScreenUnreadable`, and nothing else."""
    at = time.monotonic()
    try:
        displays = macos_ffi.active_displays()
        # Without this gateway's own overlays: the drawing never covers itself.
        listed = point_guard_macos.on_screen_windows(titles=False)
        secure = macos_keyboard_layout.secure_entry()
        seen = [w for w in listed if w.alpha != 0.0]
        sharing = point_guard_macos.sharing_indicator_ids(seen)
        programs = {w.pid: macos_ffi.executable_path(w.pid) for w in seen}
        # One that nothing or no text may be drawn beside must say where it is.
        unread = any(
            w.unread and (_is_settings(p) or _is_prompt(p)) for w in seen for p in [programs[w.pid]]
        )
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
        WindowAt(w.window_id, w.pid, bounds, w.layer, _name(programs[w.pid]))
        for w, bounds in placed
        if w.window_id not in (*floating, *sharing) and _name(programs[w.pid]) not in SHELL
    )
    prompts = [
        _name(programs[w.pid]) or "a program whose file cannot be read"
        for w in seen
        if w.bounds is not None and min(w.bounds[2:]) >= PROMPT_PT and _is_prompt(programs[w.pid])
    ]
    return Screen(
        displays=tuple(displays.values()),
        ids=tuple(displays),
        at=at,
        windows=windows,
        settings=tuple(
            w.bounds for w in seen if w.bounds is not None and _is_settings(programs[w.pid])
        ),
        prompt=bool(prompts),
        asking=tuple(sorted(set(prompts))),
        secure=secure,
    )


def hides_all(screen: Screen) -> str:
    """Why nothing is shown on *screen* now, or ``""``."""
    if screen.secure:
        return WHY_SECURE
    return WHY_PROMPT if screen.prompt else ""


def why_not(mark: Mark, window: "WindowAt | None", screen: Screen) -> str:
    """Why *mark*, which belongs to *window* as it is on *screen* or to its display, may not be
    shown, or ``""``."""
    if mark.lines and any(overlap(mark.rect, bounds) for bounds in screen.settings):
        return WHY_SETTINGS
    return WHY_COVERED if covering(mark, window, screen) is not None else ""


def covering(mark: Mark, window: "WindowAt | None", screen: Screen) -> "WindowAt | None":
    """The window that covers *mark*, which belongs to *window* or to its display."""
    if window is None:
        if not mark.lines and mark.kind != KIND_GHOST:
            return None
        mark = replace(mark, lines=())  # the ghost of a text is all its strokes
    return next((w for w in _over(window, screen) if covers(w.bounds, mark)), None)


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
    return tuple(w.bounds for w in _over(window, screen))


def _over(window: "WindowAt | None", screen: Screen) -> Iterable[WindowAt]:
    if window is None:
        return (w for w in screen.windows if w.layer > WINDOW_LEVEL)
    return takewhile(lambda w: w.window_id != window.window_id, screen.windows)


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
