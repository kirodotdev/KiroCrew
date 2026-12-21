"""System Settings' window frame on screen, for the permission guide. macOS only.

The macOS app's permission guide is a small window that sits under System Settings'
window while the person turns a Privacy & Security switch on, and follows it.
:func:`settings_window_frame` answers where that window is.

It makes one ``CGWindowListCopyWindowInfo`` pass over the on-screen windows, desktop
elements excluded, and reads each window's owner pid, layer and bounds and nothing
else: never a window name or an owner name, never the accessibility tree, never pixels,
and it sends no input to any window. An owner is System Settings only when the ``.app``
that holds its executable (``proc_pidpath``, which opens no file) is System Settings'
own bundle on the sealed system volume (:data:`SETTINGS_BUNDLE_PATHS`); for that one
bundle its ``Info.plist`` is read, through the hardened reader in
:mod:`kiro_crew.computer_use.apps_macos`, to confirm the bundle id. No other app's bundle
is opened, so a window of an app kept in a folder macOS guards (Documents, Desktop, a
removable volume) raises no prompt. Each distinct pid is matched once per pass, and the
largest layer-0 window of System Settings is the frame.

Answers ``None`` when the list holds no such window. Raises
:class:`WindowListUnreadable`, and nothing else, when the list could not be read: off
macOS, a framework that did not load, a NULL list, a ctypes fault. The route tells that
apart from no window.
"""

from __future__ import annotations

import ctypes
import posixpath
from dataclasses import dataclass
from typing import Callable, Iterable

from kiro_crew.computer_use import apps_macos, macos_ffi

#: System Settings' bundle id (System Preferences before macOS 13 used the same one).
SETTINGS_BUNDLE_ID = "com.apple.systempreferences"

#: Where System Settings runs from, on the sealed system volume: System Settings, and
#: System Preferences before macOS 13.
SETTINGS_BUNDLE_PATHS = (
    "/System/Applications/System Settings.app",
    "/System/Applications/System Preferences.app",
)


class WindowListUnreadable(Exception):
    """The on-screen window list could not be read, which is not "no window"."""


@dataclass(frozen=True)
class WindowRow:
    """One on-screen window as this module reads it: its owner, layer and bounds."""

    pid: int
    layer: int
    bounds: "tuple[float, float, float, float]"


@dataclass(frozen=True)
class Frame:
    """A window's frame in top-left screen points."""

    x: float
    y: float
    width: float
    height: float

    def as_payload(self) -> dict[str, int]:
        return {
            "x": int(round(self.x)),
            "y": int(round(self.y)),
            "width": int(round(self.width)),
            "height": int(round(self.height)),
        }


def pick_frame(rows: Iterable[WindowRow], is_settings: Callable[[int], bool]) -> "Frame | None":
    """The largest layer-0 window whose owner is System Settings, or ``None``.

    *is_settings* is asked once per distinct pid.
    """
    normal = macos_ffi.CG_WINDOW_LAYER_NORMAL
    owners: dict[int, bool] = {}
    best: "WindowRow | None" = None
    for row in rows:
        if row.layer != normal:
            continue
        if row.pid not in owners:
            owners[row.pid] = is_settings(row.pid)
        if not owners[row.pid]:
            continue
        if best is None or _area(row) > _area(best):
            best = row
    if best is None:
        return None
    x, y, width, height = best.bounds
    return Frame(x=x, y=y, width=width, height=height)


def _area(row: WindowRow) -> float:
    return row.bounds[2] * row.bounds[3]


def is_settings(pid: int) -> bool:
    """Whether *pid* is System Settings. Never raises.

    Compares the ``.app`` that holds the executable with :data:`SETTINGS_BUNDLE_PATHS`
    first, which reads no file; every other pid answers ``False`` there. Only for a
    match is that bundle's ``Info.plist`` read, and only its bundle id is used.
    """
    bundle = apps_macos.bundle_of(pid)
    if bundle not in SETTINGS_BUNDLE_PATHS:
        return False
    # A macOS path on every host, joined with posixpath: os.path writes a backslash on
    # Windows, where this module's tests also run.
    plist = posixpath.join(bundle, "Contents", "Info.plist")
    bundle_id = apps_macos._read_info_plist(plist).get(apps_macos.PLIST_BUNDLE_ID_KEY)
    return bundle_id == SETTINGS_BUNDLE_ID


def window_rows() -> list[WindowRow]:
    """BLOCKING. The on-screen windows' owner pid, layer and bounds, in one pass.

    Raises :class:`~kiro_crew.computer_use.types.ComputerUseUnsupported` off macOS, as
    the framework load does, and :class:`WindowListUnreadable` for a NULL list. A
    window whose pid, layer or bounds cannot be read is skipped.
    """
    libs = macos_ffi._frameworks()
    info = ctypes.c_void_p(
        libs.cg.CGWindowListCopyWindowInfo(
            macos_ffi.K_CG_WINDOW_LIST_ON_SCREEN_ONLY | macos_ffi.K_CG_WINDOW_LIST_EXCLUDE_DESKTOP,
            macos_ffi.K_CG_NULL_WINDOW_ID,
        )
    )
    if not info:
        # A list with no windows is an empty array; NULL is a failed call.
        raise WindowListUnreadable("CGWindowListCopyWindowInfo returned NULL")
    try:
        rows: list[WindowRow] = []
        dict_type = macos_ffi.type_ids().dictionary
        for entry in macos_ffi.cf_array_items(info):
            if not macos_ffi.cf_is(entry, dict_type):
                continue
            pid = macos_ffi._dict_int(entry, macos_ffi.CG_WINDOW_OWNER_PID)
            layer = macos_ffi._dict_int(entry, macos_ffi.CG_WINDOW_LAYER)
            bounds = macos_ffi._dict_bounds(entry)
            if pid is None or layer is None or bounds is None:
                continue
            rows.append(WindowRow(pid=pid, layer=layer, bounds=bounds))
        return rows
    finally:
        # A "Copy" API: the array is ours to release, even when an entry raised.
        libs.cf.CFRelease(info)


def settings_window_frame() -> "Frame | None":
    """BLOCKING. System Settings' largest on-screen window, or ``None`` with none.

    Raises :class:`WindowListUnreadable`, and nothing else, when the list could not be
    read.
    """
    try:
        return pick_frame(window_rows(), is_settings)
    except WindowListUnreadable:
        raise
    except Exception as exc:
        raise WindowListUnreadable(f"{type(exc).__name__}: {exc}") from exc
