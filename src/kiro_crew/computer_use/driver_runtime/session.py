"""What the downloaded driver claims a Linux desktop session lets it do.

The session's own facts (its kind, the display and the compositor) are read in
:mod:`kiro_crew.computer_use.desktop_session`, which every driver shares, and so
are the macOS and Windows sessions. Nothing here starts the driver. The driver's
own ``check_permissions`` / ``health_report`` (asked by
:mod:`kiro_crew.computer_use.setup` once it runs) are the authority on whether a
session really works; this module decides what to CLAIM before that, and never
claims more than the session can deliver:

* **X11** (or an Xvfb/Xorg display): the full set. Element actions and value
  writes go through AT-SPI with no focus change. Raw background keyboard and
  pointer input (``press_key``, coordinate gestures) need a virtual input
  device, so they are reported unavailable unless ``/dev/uinput`` is writable;
  this driver has no foreground route to fall back on (``global`` is refused).
* **Wayland**: the driver is run on XWayland only (its native Wayland backend is
  not enabled), so only X11 clients are visible and drivable. A Wayland session
  without an X server refuses. Per compositor notes are reported as limitations.

This driver is being retired. A session it supports that Kiro Crew's built-in
driver refuses, or only observes, says so as its last limitation, read from the
environment alone (``linux_session.env_refusal`` and ``env_route``), so a status
read opens no X connection. An Xwayland server started with no Wayland variable is
found only by asking the X server or reading /proc, so it gets no such line.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from kiro_crew.computer_use import desktop_session
from kiro_crew.computer_use.desktop_session import (
    ATSPI_MISSING,
    ATSPI_REACHABLE,
    COMPOSITOR_GNOME,
    COMPOSITOR_HYPRLAND,
    COMPOSITOR_KDE,
    COMPOSITOR_NIRI,
    COMPOSITOR_OTHER,
    COMPOSITOR_SWAY,
    COMPOSITOR_WESTON,
    KIND_NONE,
    KIND_WAYLAND,
    KIND_X11,
    NO_CAPS,
    SessionInfo,
    capability_flags,
)

_COMPOSITOR_LIMITS: dict[str, str] = {
    COMPOSITOR_GNOME: (
        "GNOME on Wayland: only apps running under XWayland are visible; native "
        "Wayland windows are not listed or captured"
    ),
    COMPOSITOR_KDE: (
        "KDE Plasma on Wayland: only apps running under XWayland are visible; native "
        "Wayland windows are not listed or captured"
    ),
    COMPOSITOR_SWAY: (
        "Sway / wlroots: only apps running under XWayland are visible; native Wayland "
        "windows are not listed or captured"
    ),
    COMPOSITOR_HYPRLAND: (
        "Hyprland: only apps running under XWayland are visible; native Wayland "
        "windows are not listed or captured"
    ),
    COMPOSITOR_NIRI: (
        "niri: only apps running under XWayland are visible; native Wayland windows "
        "are not listed or captured"
    ),
    COMPOSITOR_WESTON: (
        "Weston: only apps running under XWayland are visible; native Wayland windows "
        "are not listed or captured"
    ),
    COMPOSITOR_OTHER: (
        "this Wayland compositor: only apps running under XWayland are visible; native "
        "Wayland windows are not listed or captured"
    ),
}

LIMIT_NO_UINPUT = (
    "key presses and coordinate clicks or drags in the background need write access to "
    "/dev/uinput; without it they are refused, and only element actions (click by "
    "element_index, type, set value, scroll) run in the background"
)
LIMIT_XWAYLAND_INPUT = (
    "background key presses into XWayland windows are not verified on this compositor"
)
#: A supported session the built-in driver refuses: its own reason follows.
LIMIT_BUILTIN_REFUSES = (
    "With the driver set to auto, Kiro Crew's built-in Linux driver refuses this session: "
)
#: A supported Wayland session with a ``DISPLAY``: the built-in driver's route ``wx``.
LIMIT_BUILTIN_OBSERVES = (
    "With the driver set to auto, Kiro Crew's built-in Linux driver only observes this "
    "Wayland session: it reads windows and uses their controls, but sends XWayland apps "
    "no key presses or clicks at a point and captures no window. For an X server of its "
    "own, start Kiro Crew without WAYLAND_DISPLAY and XDG_SESSION_TYPE=wayland."
)


def _builtin_limits(env: Mapping[str, str]) -> list[str]:
    """What the built-in driver does not do in the session *env* names, if anything."""
    from kiro_crew.computer_use import linux_session

    refused = linux_session.env_refusal(env)
    if refused:
        return [LIMIT_BUILTIN_REFUSES + refused]
    if linux_session.env_route(env) == linux_session.ROUTE_WX:
        return [LIMIT_BUILTIN_OBSERVES]
    return []


def _atspi(env: Mapping[str, str]) -> str:
    if env.get("AT_SPI_BUS_ADDRESS") or env.get("DBUS_SESSION_BUS_ADDRESS"):
        return ATSPI_REACHABLE
    runtime = env.get("XDG_RUNTIME_DIR")
    if runtime and Path(runtime, "bus").exists():
        return ATSPI_REACHABLE
    return ATSPI_MISSING


def _uinput_writable() -> bool:
    return os.access("/dev/uinput", os.W_OK)


def detect_linux(
    env: "Mapping[str, str] | None" = None, *, uinput: "bool | None" = None
) -> SessionInfo:
    env = os.environ if env is None else env
    has_uinput = _uinput_writable() if uinput is None else uinput
    facts = desktop_session.env_facts(env)
    atspi = _atspi(env)
    limits: list[str] = []
    if atspi != ATSPI_REACHABLE:
        limits.append("no session bus was found, so the accessibility tree (AT-SPI) cannot be read")
    if facts.wayland:
        compositor = facts.compositor
        if not facts.display:
            return SessionInfo(
                kind=KIND_WAYLAND,
                detail=f"Wayland ({compositor}) with no XWayland display",
                supported=False,
                compositor=compositor,
                atspi=atspi,
                capabilities=NO_CAPS,
                limitations=(
                    "this Wayland session has no X server (DISPLAY is unset); the driver "
                    "runs on XWayland only, so nothing can be listed, read or driven",
                ),
            )
        limits.append(_COMPOSITOR_LIMITS.get(compositor, _COMPOSITOR_LIMITS[COMPOSITOR_OTHER]))
        limits.append(LIMIT_XWAYLAND_INPUT)
        if not has_uinput:
            limits.append(LIMIT_NO_UINPUT)
        limits += _builtin_limits(env)
        return SessionInfo(
            kind=KIND_WAYLAND,
            detail=f"Wayland ({compositor}) through XWayland {facts.display}",
            supported=atspi == ATSPI_REACHABLE,
            compositor=compositor,
            atspi=atspi,
            capabilities=capability_flags(
                tree=atspi == ATSPI_REACHABLE,
                shot=True,
                background=has_uinput,
                foreground=True,
                window=True,
            ),
            limitations=tuple(limits),
        )
    if facts.display:
        if not has_uinput:
            limits.append(LIMIT_NO_UINPUT)
        limits += _builtin_limits(env)
        return SessionInfo(
            kind=KIND_X11,
            detail=f"X11 display {facts.display}",
            supported=atspi == ATSPI_REACHABLE,
            atspi=atspi,
            capabilities=capability_flags(
                tree=atspi == ATSPI_REACHABLE,
                shot=True,
                background=has_uinput,
                foreground=True,
                window=True,
            ),
            limitations=tuple(limits),
        )
    return SessionInfo(
        kind=KIND_NONE,
        detail="no graphical session (neither DISPLAY nor WAYLAND_DISPLAY is set)",
        supported=False,
        atspi=atspi,
        capabilities=NO_CAPS,
        limitations=("start Kiro Crew from inside a desktop session to use computer use",),
    )


__all__ = ["detect_linux"]
