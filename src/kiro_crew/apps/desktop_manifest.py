"""The ``desktop`` block of ``app.json``: windows and shortcuts the desktop shell hosts.

An app may ask the Electron shell for a small, closed set of window shapes and for
global shortcuts. An overlay may span every display with one avatar the shell hands
from display to display as the user drags it (``displays: "all"``), and a
``background`` window is a page that is never shown, which an app uses to own work
that must outlive any one display (a notification socket, a reminder poll). The shell, not the app, owns every window: it creates it with fixed
web preferences, loads the host's own ``/popout/desktop/<app>/<id>`` route from the
gateway, and that route mounts the app's ``entry`` ESM module the way ``AppHost``
mounts a panel tab. No app code runs in the Electron main process.

A shortcut's default may differ per platform (``platformAccelerators``), and the
user may rebind it on their computer: the shell keeps the binding, never the
manifest.

This block is the whole of what an app can ask for. Anything it does not declare
here the shell refuses (``website/electron/app-window-host-rules.js`` re-checks the
same rules, because the shell must not trust an older or newer gateway's parse).

Parsed by :class:`kiro_crew.apps.manifest.AppManifest`; this module never imports it.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

#: Window and shortcut ids: lowercase slugs, short enough for a log line.
_ID_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
#: One relative POSIX path of plain segments ending in a JS module. Traversal and
#: containment are checked again in ``AppManifest.validate`` against the app root.
_ENTRY_RE = re.compile(r"^(?:[A-Za-z0-9_-][A-Za-z0-9._-]*/)*[A-Za-z0-9_-][A-Za-z0-9._-]*\.m?js$")
_MAX_ENTRY_LEN = 200

MAX_DESKTOP_WINDOWS = 5
MAX_DESKTOP_SHORTCUTS = 4

#: The query parameter in which a desktop shell tells ``GET /api/apps`` the level its
#: window host serves. Absent, the base level. A query and not a header: a relayed crew
#: pane's request carries only headers this computer's gateway lists.
WINDOW_LEVEL_PARAM = "window_level"
#: Every shell with a window host serves a block of this level: up to four windows.
BASE_WINDOW_LEVEL = 1
#: The newest level this gateway knows. Level 2 allows a fifth window.
WINDOW_LEVEL = 2
_BASE_LEVEL_WINDOWS = 4
#: The row field that holds a left-out block: ``{needsWindowLevel, desktop}``.
LEFT_OUT_FIELD = "desktopLeftOut"

WINDOW_KINDS = ("overlay", "panel", "background")
#: Where an overlay is: the display under the cursor, or every display at once with
#: the app's avatar on exactly one of them.
OVERLAY_DISPLAYS = ("cursor", "all")
PANEL_POSITIONS = ("bottom-right", "top-right", "center")
PANEL_WIDTH_RANGE = (160, 1600)
PANEL_HEIGHT_RANGE = (120, 1200)
PANEL_DEFAULT_SIZE = (400, 560)
#: The transparent margin inside a panel around the card it draws, left out when
#: the panel is placed beside an anchor. Small enough to leave a card in the
#: smallest panel.
PANEL_GUTTER_RANGE = (0, 48)

_WINDOW_KEYS = frozenset(
    {
        "id",
        "entry",
        "kind",
        "openOnEnable",
        "width",
        "height",
        "position",
        "transparent",
        "gutter",
        "displays",
    }
)
_PANEL_ONLY_KEYS = ("width", "height", "position", "transparent", "gutter")
_OVERLAY_ONLY_KEYS = ("displays",)
_SHORTCUT_KEYS = frozenset({"id", "accelerator", "platformAccelerators", "window"})
_BLOCK_KEYS = frozenset({"windows", "shortcuts"})
#: The platforms a shortcut's ``platformAccelerators`` may name.
SHORTCUT_PLATFORMS = ("macos", "windows", "linux")

#: Electron accelerator modifiers, case-insensitive, mapped to one canonical spelling
#: so two spellings of one chord count as the same chord.
_MODIFIERS = {
    "commandorcontrol": "CommandOrControl",
    "cmdorctrl": "CommandOrControl",
    "command": "Command",
    "cmd": "Command",
    "control": "Control",
    "ctrl": "Control",
    "alt": "Alt",
    "option": "Alt",
    "altgr": "AltGr",
    "shift": "Shift",
    "super": "Super",
    "meta": "Super",
}
#: The modifier each spelling presses on macOS, then on Windows and Linux.
_SAME_KEY = (
    {"CommandOrControl": "Cmd", "Command": "Cmd", "Super": "Cmd", "Control": "Ctrl"},
    {"CommandOrControl": "Ctrl", "Control": "Ctrl", "Command": "Cmd", "Super": "Super"},
)
_NAMED_KEYS = {"space": "Space", "up": "Up", "down": "Down", "left": "Left", "right": "Right"}
_FUNCTION_KEY_RE = re.compile(r"^f([1-9]|1[0-9]|2[0-4])$")


def _str(item: dict[str, Any], key: str) -> str:
    value = item.get(key)
    return value if isinstance(value, str) else ""


def canonical_accelerator(accelerator: str) -> tuple[str, str]:
    """``(canonical chord, "")`` for an accelerator an app may claim, else ``("", reason)``.

    A global shortcut is exclusive: while the shell holds it, the focused program never
    sees the key. So an app may claim only a chord of two different modifier keys on
    every platform (so at least one is not Shift), plus one letter, digit, function,
    arrow or Space key. That keeps every single-modifier chord (copy, paste, save,
    undo) out of reach.
    """
    if not isinstance(accelerator, str) or not accelerator or len(accelerator) > 64:
        return "", "must be a non-empty string of at most 64 characters"
    parts = accelerator.split("+")
    if any(not p.strip() for p in parts):
        return "", "has an empty part"
    *mods_raw, key_raw = (p.strip() for p in parts)
    mods: list[str] = []
    for raw in mods_raw:
        mod = _MODIFIERS.get(raw.lower())
        if mod is None:
            return "", f"has an unknown modifier {raw!r}"
        if mod in mods:
            return "", f"repeats the modifier {raw!r}"
        mods.append(mod)
    # Counted per platform, because spellings overlap there: on macOS
    # CommandOrControl, Command and Super are all Cmd, elsewhere CommandOrControl is
    # Ctrl. Two spellings of one key are one modifier.
    if any(len({table.get(m, m) for m in mods}) < 2 for table in _SAME_KEY):
        return "", "needs at least two different modifier keys on every platform"
    low = key_raw.lower()
    if len(key_raw) == 1 and key_raw.isascii() and key_raw.isalnum():
        key = key_raw.upper()
    elif _FUNCTION_KEY_RE.fullmatch(low):
        key = low.upper()
    elif low in _NAMED_KEYS:
        key = _NAMED_KEYS[low]
    else:
        return "", f"has an unsupported key {key_raw!r}"
    return "+".join([*sorted(mods), key]), ""


@dataclass
class DesktopWindow:
    """One window the shell hosts for the app."""

    id: str = ""
    # ESM module mounted in the window, resolved against the app's ``ui`` directory
    # like ``contributes.panelTabs[].entry`` (``/apps/<name>/ui/<entry>``).
    entry: str = ""
    kind: str = ""
    openOnEnable: bool = False  # noqa: N815
    width: int = 0
    height: int = 0
    position: str = ""
    transparent: bool = False
    gutter: int = 0
    displays: str = OVERLAY_DISPLAYS[0]

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"id": self.id, "entry": self.entry, "kind": self.kind}
        if self.openOnEnable:
            d["openOnEnable"] = True
        if self.kind == "overlay" and self.displays != OVERLAY_DISPLAYS[0]:
            d["displays"] = self.displays
        if self.kind == "panel":
            d["width"] = self.width
            d["height"] = self.height
            d["position"] = self.position
            if self.transparent:
                d["transparent"] = True
            if self.gutter:
                d["gutter"] = self.gutter
        return d


@dataclass
class DesktopShortcut:
    """One global shortcut the shell registers and delivers to one of the app's windows."""

    id: str = ""
    accelerator: str = ""
    window: str = ""
    # Platform name -> its default, overriding ``accelerator`` there.
    platformAccelerators: dict[str, str] = field(default_factory=dict)  # noqa: N815

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"id": self.id, "accelerator": self.accelerator}
        if self.platformAccelerators:
            d["platformAccelerators"] = dict(self.platformAccelerators)
        d["window"] = self.window
        return d

    def default_for(self, platform: str) -> str:
        """The accelerator this shortcut defaults to on *platform* (one of SHORTCUT_PLATFORMS)."""
        return self.platformAccelerators.get(platform, self.accelerator)


@dataclass
class DesktopConfig:
    """The parsed ``desktop`` block, with every refusal found while parsing it."""

    windows: list[DesktopWindow] = field(default_factory=list)
    shortcuts: list[DesktopShortcut] = field(default_factory=list)
    errors: list[str] = field(default_factory=list, repr=False)

    def to_dict(self) -> dict[str, Any]:
        if not self.windows:
            return {}
        d: dict[str, Any] = {"windows": [w.to_dict() for w in self.windows]}
        if self.shortcuts:
            d["shortcuts"] = [s.to_dict() for s in self.shortcuts]
        return d

    def validate(self) -> list[str]:
        return list(self.errors)

    @classmethod
    def from_value(cls, raw: Any) -> DesktopConfig:
        """Parse ``app.json``'s ``desktop`` value; an absent block is an empty config."""
        if raw is None:
            return cls()
        if not isinstance(raw, dict):
            return cls(errors=["desktop must be an object"])
        errors: list[str] = []
        unknown = sorted(str(k) for k in raw if k not in _BLOCK_KEYS)
        if unknown:
            errors.append(f"desktop: unknown keys {unknown}")
        windows = _parse_windows(raw.get("windows"), errors)
        ids = {w.id for w in windows}
        shortcuts = _parse_shortcuts(raw.get("shortcuts", []), ids, errors)
        return cls(windows=windows, shortcuts=shortcuts, errors=errors)


def window_level_of(block: Any) -> int:
    """The level a shell's window host needs to serve a manifest's ``desktop`` *block*."""
    windows = block.get("windows") if isinstance(block, dict) else None
    if isinstance(windows, list) and len(windows) > _BASE_LEVEL_WINDOWS:
        return WINDOW_LEVEL
    return BASE_WINDOW_LEVEL


def announced_window_level(values: Sequence[str]) -> int:
    """The level a request's :data:`WINDOW_LEVEL_PARAM` *values* announce.

    Missing, repeated or not a small positive number: the base level. Above the newest one
    this gateway knows: the newest, since a later level serves every earlier block.
    """
    text = values[0].strip() if len(values) == 1 else ""
    if not re.fullmatch(r"[0-9]{1,4}", text):
        return BASE_WINDOW_LEVEL
    return min(max(int(text), BASE_WINDOW_LEVEL), WINDOW_LEVEL)


def leave_out_newer_desktop(rows: list[dict[str, Any]], level: int) -> None:
    """Move the ``desktop`` block out of each row's manifest that needs more than *level*.

    A shell refuses a block it does not know whole, and shell code of an app then stands
    down too, so the user would see nothing. Without the block such a shell keeps what it
    drew before. The block stays in the row under :data:`LEFT_OUT_FIELD`, which the
    dashboard puts back, so what it shows a person about the app is complete.
    """
    for row in rows:
        manifest = row.get("manifest")
        if not isinstance(manifest, dict):
            continue
        needed = window_level_of(manifest.get("desktop"))
        if needed > level:
            row["manifest"] = {k: v for k, v in manifest.items() if k != "desktop"}
            row[LEFT_OUT_FIELD] = {"needsWindowLevel": needed, "desktop": manifest["desktop"]}


def _parse_windows(raw: Any, errors: list[str]) -> list[DesktopWindow]:
    if not isinstance(raw, list) or not raw:
        errors.append("desktop.windows must be a non-empty list")
        return []
    if len(raw) > MAX_DESKTOP_WINDOWS:
        errors.append(f"desktop.windows: at most {MAX_DESKTOP_WINDOWS} windows ({len(raw)})")
    windows: list[DesktopWindow] = []
    seen: set[str] = set()
    for index, item in enumerate(raw[:MAX_DESKTOP_WINDOWS]):
        where = f"desktop.windows[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{where} must be an object")
            continue
        unknown = sorted(str(k) for k in item if k not in _WINDOW_KEYS)
        if unknown:
            errors.append(f"{where}: unknown keys {unknown}")
        win = DesktopWindow(
            id=_str(item, "id"),
            entry=_str(item, "entry"),
            kind=_str(item, "kind"),
        )
        if not _ID_RE.fullmatch(win.id):
            errors.append(f"{where}: id must match {_ID_RE.pattern}")
        elif win.id in seen:
            errors.append(f"{where}: duplicate id {win.id!r}")
        seen.add(win.id)
        if len(win.entry) > _MAX_ENTRY_LEN or not _ENTRY_RE.fullmatch(win.entry):
            errors.append(f"{where}: entry must be a relative .js or .mjs path under ui/")
        if win.kind not in WINDOW_KINDS:
            errors.append(f"{where}: kind must be one of {list(WINDOW_KINDS)}")
        open_raw = item.get("openOnEnable", False)
        if not isinstance(open_raw, bool):
            errors.append(f"{where}: openOnEnable must be a boolean")
        win.openOnEnable = open_raw is True
        if win.kind == "panel":
            _parse_panel_fields(item, win, where, errors)
        else:
            present = [k for k in _PANEL_ONLY_KEYS if k in item]
            if present:
                errors.append(f"{where}: {present} apply to a panel only")
        if win.kind == "overlay":
            _parse_overlay_fields(item, win, where, errors)
        else:
            present = [k for k in _OVERLAY_ONLY_KEYS if k in item]
            if present:
                errors.append(f"{where}: {present} apply to an overlay only")
        windows.append(win)
    # One of each, because each is one piece of shell state per app: the display
    # the avatar is on, and the page that outlives every display.
    if sum(1 for w in windows if w.kind == "overlay" and w.displays == "all") > 1:
        errors.append("desktop.windows: at most one overlay may span all displays")
    if sum(1 for w in windows if w.kind == "background") > 1:
        errors.append("desktop.windows: at most one background window")
    return windows


def _parse_overlay_fields(
    item: dict[str, Any], win: DesktopWindow, where: str, errors: list[str]
) -> None:
    displays = item.get("displays", OVERLAY_DISPLAYS[0])
    if displays not in OVERLAY_DISPLAYS:
        errors.append(f"{where}: displays must be one of {list(OVERLAY_DISPLAYS)}")
        displays = OVERLAY_DISPLAYS[0]
    win.displays = displays


def _parse_panel_fields(
    item: dict[str, Any], win: DesktopWindow, where: str, errors: list[str]
) -> None:
    for name, (low, high), default in (
        ("width", PANEL_WIDTH_RANGE, PANEL_DEFAULT_SIZE[0]),
        ("height", PANEL_HEIGHT_RANGE, PANEL_DEFAULT_SIZE[1]),
    ):
        value = item.get(name, default)
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            errors.append(f"{where}: {name} must be an integer from {low} to {high}")
            value = default
        setattr(win, name, value)
    position = item.get("position", PANEL_POSITIONS[0])
    if position not in PANEL_POSITIONS:
        errors.append(f"{where}: position must be one of {list(PANEL_POSITIONS)}")
        position = PANEL_POSITIONS[0]
    win.position = position
    transparent = item.get("transparent", False)
    if not isinstance(transparent, bool):
        errors.append(f"{where}: transparent must be a boolean")
    win.transparent = transparent is True
    low, high = PANEL_GUTTER_RANGE
    gutter = item.get("gutter", 0)
    if isinstance(gutter, bool) or not isinstance(gutter, int) or not low <= gutter <= high:
        errors.append(f"{where}: gutter must be an integer from {low} to {high}")
        gutter = 0
    win.gutter = gutter


def _parse_shortcuts(raw: Any, window_ids: set[str], errors: list[str]) -> list[DesktopShortcut]:
    if not isinstance(raw, list):
        errors.append("desktop.shortcuts must be a list")
        return []
    if len(raw) > MAX_DESKTOP_SHORTCUTS:
        errors.append(f"desktop.shortcuts: at most {MAX_DESKTOP_SHORTCUTS} shortcuts ({len(raw)})")
    shortcuts: list[DesktopShortcut] = []
    seen_ids: set[str] = set()
    seen_chords: dict[str, set[str]] = {platform: set() for platform in SHORTCUT_PLATFORMS}
    for index, item in enumerate(raw[:MAX_DESKTOP_SHORTCUTS]):
        where = f"desktop.shortcuts[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{where} must be an object")
            continue
        unknown = sorted(str(k) for k in item if k not in _SHORTCUT_KEYS)
        if unknown:
            errors.append(f"{where}: unknown keys {unknown}")
        shortcut = DesktopShortcut(
            id=_str(item, "id"),
            accelerator=_str(item, "accelerator"),
            window=_str(item, "window"),
        )
        if not _ID_RE.fullmatch(shortcut.id):
            errors.append(f"{where}: id must match {_ID_RE.pattern}")
        elif shortcut.id in seen_ids:
            errors.append(f"{where}: duplicate id {shortcut.id!r}")
        seen_ids.add(shortcut.id)
        _, reason = canonical_accelerator(shortcut.accelerator)
        if reason:
            errors.append(f"{where}: accelerator {reason}")
        shortcut.platformAccelerators = _parse_platform_accelerators(
            item.get("platformAccelerators", {}), where, errors
        )
        # Each platform's default is one chord, never another shortcut's there. One
        # refusal per shortcut, naming the platforms only when not every one repeats.
        repeats: list[str] = []
        for platform in SHORTCUT_PLATFORMS:
            chord, reason = canonical_accelerator(shortcut.default_for(platform))
            if reason:
                continue
            if chord in seen_chords[platform]:
                repeats.append(platform)
            seen_chords[platform].add(chord)
        if repeats:
            on = "" if len(repeats) == len(SHORTCUT_PLATFORMS) else f" on {', '.join(repeats)}"
            errors.append(f"{where}: accelerator repeats another shortcut's chord{on}")
        if shortcut.window not in window_ids:
            errors.append(f"{where}: window must name one of the app's desktop.windows")
        shortcuts.append(shortcut)
    return shortcuts


def _parse_platform_accelerators(raw: Any, where: str, errors: list[str]) -> dict[str, str]:
    if not isinstance(raw, dict):
        errors.append(f"{where}: platformAccelerators must be an object")
        return {}
    out: dict[str, str] = {}
    for platform, accelerator in raw.items():
        if platform not in SHORTCUT_PLATFORMS:
            errors.append(f"{where}: platformAccelerators may name only {list(SHORTCUT_PLATFORMS)}")
            continue
        _, reason = canonical_accelerator(accelerator)
        if reason:
            errors.append(f"{where}: platformAccelerators.{platform} {reason}")
            continue
        out[platform] = accelerator
    return out
