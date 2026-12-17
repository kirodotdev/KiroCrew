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
* **macOS**: this user must be at the console (an Aqua session), and a process the
  window server gives no session (one started over SSH) is no desktop either. The
  facts and their sentences belong to :mod:`kiro_crew.computer_use.session_macos`,
  which the native driver reads too.
  A supported one is keyed for the desktop check by the install that runs it and the
  app macOS holds responsible for it (:func:`macos_check_identity`).
"""

from __future__ import annotations

import os
import platform as platform_mod
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from kiro_crew.computer_use import session_macos, windows_desktop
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
    #: value)`` pairs. Empty where the driver runs no desktop check: Windows,
    #: every session a driver cannot use, and a Wayland desktop whose compositor's
    #: name was not read.
    check_identity: tuple[tuple[str, str], ...] = ()
    #: Why a session no driver can use was refused, as one of the platform's
    #: closed cause codes (macOS: the keys of ``session_macos.CAUSE_TEXT``), so the
    #: dialog can say it in the reader's language. Empty everywhere else.
    cause: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "detail": self.detail, "cause": self.cause}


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
    #: The search found no X display, and its /proc scan stopped at a bound first.
    display_search_cut: bool = False
    #: The search found a display but no file holding its cookie, and stopped at a
    #: bound first, so the cookie may be in a file it never read.
    cookie_search_cut: bool = False


class DiscoveredEnv(dict):  # type: ignore[type-arg]
    """An environment a display search left with no display, and why it used none.

    ``x11_discovery.session_env`` returns one when every display it found was refused,
    so the refusal can name that instead of an unset ``DISPLAY``, and when its /proc
    scan stopped at a bound before any X display was found (*search_cut*), beside a
    compositor it found or not. It also returns one holding the display it found
    when the search for that display's cookie stopped at a bound
    (*cookie_search_cut*). Any other mapping is read as one that says nothing more.
    """

    def __init__(
        self,
        env: Mapping[str, str],
        display_refused: str,
        *,
        search_cut: bool = False,
        cookie_search_cut: bool = False,
    ) -> None:
        super().__init__(env)
        self.display_refused = display_refused
        self.search_cut = search_cut
        self.cookie_search_cut = cookie_search_cut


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
        display_search_cut=isinstance(env, DiscoveredEnv) and env.search_cut,
        cookie_search_cut=isinstance(env, DiscoveredEnv) and env.cookie_search_cut,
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
    """The macOS session from ``session_macos``, which owns the facts and their words.

    Either input refuses: the console owner, or a window server that gives this
    process no session. It reads the session of the process that asks, so ``kirocrew
    computer setup`` answers for its own shell.
    """
    cause = session_macos.refusal_cause(console_uid)
    if cause is not None:
        return SessionInfo(
            kind=KIND_NONE,
            detail=session_macos.CAUSE_DETAIL[cause],
            supported=False,
            capabilities=NO_CAPS,
            limitations=(session_macos.CAUSE_TEXT[cause],),
            cause=cause,
        )
    return SessionInfo(
        kind=KIND_AQUA,
        detail="macOS desktop session",
        supported=True,
        capabilities=capability_flags(
            tree=True, shot=True, background=True, foreground=True, window=True
        ),
        check_identity=macos_check_identity(),
    )


def macos_check_identity() -> tuple[tuple[str, str], ...]:
    """What a macOS desktop check is recorded for: the install that runs it, and who
    holds its grants.

    macOS keeps its grants and its screen-capture answers per responsible app, so a
    pass holds only for the process shape that earned it: whether the desktop app
    hosts this gateway (it sets ``KIROCREW_DESKTOP_GATEWAY`` on the gateway it starts),
    the real path of this interpreter, which tells one app copy from another, the macOS
    major, because an upgrade can ask again, and the app macOS holds responsible for
    this process (``permissions.holder_identity``: its kind and its bundle's or
    program's path). The same install under another terminal, an editor's terminal, or
    as a service macOS holds responsible for itself is another holder, which needs a
    check of its own. A holder macOS did not name is ``unknown``, which matches only a
    pass recorded while it named none either, never one under a named holder or
    ``self``. Cheap reads only: two libproc reads, no pass over the process table.
    """
    from kiro_crew.computer_use import permissions
    from kiro_crew.update_boot_apply import hosted_by_desktop

    holder, holder_path = permissions.holder_identity(os.getpid())
    return (
        ("host", "desktop_app" if hosted_by_desktop() else "process"),
        ("python", os.path.realpath(sys.executable)),
        ("macos", platform_mod.mac_ver()[0].split(".")[0]),
        ("holder", holder),
        ("holder_path", holder_path),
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
    "macos_check_identity",
]
