"""Which desktop session this process is in: the facts every driver shares.

Read from the environment and a few cheap OS queries; nothing here connects to a
display or starts a driver.

* **Linux**: :func:`env_facts` reads the session's kind from the environment (the
  X display, whether the session is Wayland, and which compositor runs it). What
  a driver can do on that session is the driver's own claim, so :func:`detect`
  asks the reader of the driver in use.
* **Windows**: an interactive desktop session is required; Session 0 (a service,
  or a process started over SSH) cannot see or drive the desktop, and an id that
  cannot be read is no desktop either. The fact and its sentences belong to
  :mod:`kiro_crew.computer_use.windows_desktop`, which the native driver reads too.
* **macOS**: an Aqua (logged-in console) session is required.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from kiro_crew.computer_use import windows_desktop
from kiro_crew.computer_use.types import PLATFORM_LINUX, PLATFORM_MACOS, PLATFORM_WINDOWS

KIND_X11 = "x11"
KIND_WAYLAND = "wayland"
KIND_WINDOWS_INTERACTIVE = "windows_interactive"
KIND_SESSION0 = "session0"
KIND_AQUA = "aqua"
KIND_NONE = "none"

COMPOSITOR_GNOME = "gnome"
COMPOSITOR_KDE = "kde"
COMPOSITOR_SWAY = "sway"
COMPOSITOR_HYPRLAND = "hyprland"
COMPOSITOR_NIRI = "niri"
COMPOSITOR_WESTON = "weston"
COMPOSITOR_OTHER = "other"

ATSPI_REACHABLE = "reachable"
ATSPI_MISSING = "missing"
ATSPI_NOT_APPLICABLE = "not_applicable"


@dataclass(frozen=True)
class SessionInfo:
    kind: str
    detail: str
    supported: bool
    compositor: str = ""
    atspi: str = ATSPI_NOT_APPLICABLE
    capabilities: Mapping[str, bool] = field(default_factory=dict)
    limitations: tuple[str, ...] = ()
    #: What a recorded desktop check is keyed by (``check_record``), as ``(name,
    #: value)`` pairs. Empty where the driver runs no desktop check: macOS, Windows
    #: and every session a driver cannot use.
    check_identity: tuple[tuple[str, str], ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "detail": self.detail}


def capability_flags(
    *, tree: bool, shot: bool, background: bool, foreground: bool, window: bool
) -> dict[str, bool]:
    """The five capabilities a session claims, each named, as the setup document shows them."""
    return {
        "observe_tree": tree,
        "screenshot": shot,
        "background_input": background,
        "foreground_input": foreground,
        "window_capture": window,
    }


NO_CAPS = capability_flags(tree=False, shot=False, background=False, foreground=False, window=False)


@dataclass(frozen=True)
class EnvFacts:
    """What the environment alone says about a Linux desktop session."""

    #: ``DISPLAY`` as set, or ``""``.
    display: str
    #: ``WAYLAND_DISPLAY`` is set, or ``XDG_SESSION_TYPE`` is ``wayland``.
    wayland: bool
    #: The ``COMPOSITOR_*`` of a Wayland session, or ``""`` outside one.
    compositor: str
    #: Why the display a search found for an environment with none was not used
    #: (:class:`DiscoveredEnv`), or ``""``.
    display_refused: str = ""


class DiscoveredEnv(dict):  # type: ignore[type-arg]
    """An environment a display search left with no display, and why it used none.

    ``x11_discovery.session_env`` returns one when every display it found was refused,
    so the refusal can name that instead of an unset ``DISPLAY``. Any other mapping is
    read as one that says nothing more.
    """

    def __init__(self, env: Mapping[str, str], display_refused: str) -> None:
        super().__init__(env)
        self.display_refused = display_refused


def _compositor(env: Mapping[str, str]) -> str:
    if env.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return COMPOSITOR_HYPRLAND
    if env.get("SWAYSOCK"):
        return COMPOSITOR_SWAY
    if env.get("NIRI_SOCKET"):
        return COMPOSITOR_NIRI
    desktop = (env.get("XDG_CURRENT_DESKTOP") or env.get("XDG_SESSION_DESKTOP") or "").lower()
    if "gnome" in desktop or "ubuntu" in desktop:
        return COMPOSITOR_GNOME
    if "kde" in desktop or "plasma" in desktop:
        return COMPOSITOR_KDE
    if "sway" in desktop or "wlroots" in desktop:
        return COMPOSITOR_SWAY
    if "hyprland" in desktop:
        return COMPOSITOR_HYPRLAND
    if "niri" in desktop:
        return COMPOSITOR_NIRI
    if "weston" in desktop or (env.get("WAYLAND_DISPLAY") or "").startswith("weston"):
        return COMPOSITOR_WESTON
    return COMPOSITOR_OTHER


def env_facts(env: Mapping[str, str]) -> EnvFacts:
    """The Linux session's kind as *env* states it. Only reads *env*."""
    wayland = bool(env.get("WAYLAND_DISPLAY", "")) or (
        env.get("XDG_SESSION_TYPE", "").lower() == "wayland"
    )
    return EnvFacts(
        display=env.get("DISPLAY", ""),
        wayland=wayland,
        compositor=_compositor(env) if wayland else "",
        display_refused=env.display_refused if isinstance(env, DiscoveredEnv) else "",
    )


#: The upstream driver's Windows limit: it delivers input in the background, which
#: some surfaces refuse. It says nothing about the native driver, so setup drops it
#: there.
LIMIT_WINDOWS_BACKGROUND_SURFACES = (
    "background clicks on some surfaces (browsers, GTK, WPF text) are refused; "
    "the model must address the control by element instead"
)


def detect_windows(session_id: "int | None" = None) -> SessionInfo:
    """The session for a Windows process: *session_id*, or this process's when omitted.

    Session 0 is ``KIND_SESSION0`` and an id that cannot be read is ``KIND_NONE``,
    both unsupported with the reason as their one limitation, so setup reports no
    desktop session and the upstream backend refuses every call.
    """
    sid = windows_desktop.session_id() if session_id is None else session_id
    reason = windows_desktop.refusal_reason(sid)
    if reason is None:
        return SessionInfo(
            kind=KIND_WINDOWS_INTERACTIVE,
            detail=f"interactive Windows session {sid}",
            supported=True,
            capabilities=capability_flags(
                tree=True, shot=True, background=True, foreground=True, window=True
            ),
            limitations=(LIMIT_WINDOWS_BACKGROUND_SURFACES,),
        )
    if sid == 0:
        kind, detail = KIND_SESSION0, "Windows Session 0 (a service or a remote shell)"
    else:
        kind, detail = KIND_NONE, "Windows session id could not be read"
    return SessionInfo(
        kind=kind, detail=detail, supported=False, capabilities=NO_CAPS, limitations=(reason,)
    )


def detect_macos(console_uid: "int | None" = None) -> SessionInfo:
    try:
        owner = os.stat("/dev/console").st_uid if console_uid is None else console_uid
    except OSError:
        owner = -1
    getuid = getattr(os, "getuid", None)
    # root owns /dev/console only at the login window: no user is signed in.
    mine = owner > 0 and owner == (getuid() if getuid is not None else -2)
    if not mine:
        return SessionInfo(
            kind=KIND_NONE,
            detail="no logged-in macOS desktop session for this user",
            supported=False,
            capabilities=NO_CAPS,
            limitations=("sign in at the Mac's login window, then start Kiro Crew there",),
        )
    return SessionInfo(
        kind=KIND_AQUA,
        detail="macOS desktop session",
        supported=True,
        capabilities=capability_flags(
            tree=True, shot=True, background=True, foreground=True, window=True
        ),
    )


def detect(platform: str, *, linux: Callable[[], SessionInfo]) -> SessionInfo:
    """The session of THIS process on *platform* (a ``PLATFORM_*`` id).

    macOS and Windows read the same for every driver. What a Linux session
    supports is the driver's own claim, so *linux* is the reader of the driver
    in use.
    """
    if platform == PLATFORM_WINDOWS:
        return detect_windows()
    if platform == PLATFORM_MACOS:
        return detect_macos()
    if platform == PLATFORM_LINUX:
        return linux()
    return SessionInfo(kind=KIND_NONE, detail="unsupported operating system", supported=False)


__all__ = [
    "ATSPI_MISSING",
    "ATSPI_NOT_APPLICABLE",
    "ATSPI_REACHABLE",
    "COMPOSITOR_GNOME",
    "COMPOSITOR_HYPRLAND",
    "COMPOSITOR_KDE",
    "COMPOSITOR_NIRI",
    "COMPOSITOR_OTHER",
    "COMPOSITOR_SWAY",
    "COMPOSITOR_WESTON",
    "KIND_AQUA",
    "KIND_NONE",
    "KIND_SESSION0",
    "KIND_WAYLAND",
    "KIND_WINDOWS_INTERACTIVE",
    "KIND_X11",
    "LIMIT_WINDOWS_BACKGROUND_SURFACES",
    "NO_CAPS",
    "DiscoveredEnv",
    "EnvFacts",
    "SessionInfo",
    "capability_flags",
    "detect",
    "detect_macos",
    "detect_windows",
    "env_facts",
]
