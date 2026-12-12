"""What a launched desktop app may inherit from the gateway's environment.

:data:`ALLOWED_NAMES` and :data:`ALLOWED_PREFIXES` name what a desktop client needs
to find the display, the session bus, the user's locale and the system's own
directories. :func:`desktop_env` copies only those, so an application Kiro Crew
launches gets them and never the gateway's secrets: cloud credentials, proxy
settings and tokens are absent by construction. The downloaded driver's child
environment starts from the same allowlist (``driver_runtime/env.py``).
"""

from __future__ import annotations

import os
from collections.abc import Mapping

#: Names copied from the gateway's environment when present.
ALLOWED_NAMES: frozenset[str] = frozenset(
    {
        # Process basics.
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        "LANG",
        "LANGUAGE",
        "TZ",
        "TMPDIR",
        # The X11 / Wayland display and the session bus the driver talks AT-SPI on.
        "DISPLAY",
        "XAUTHORITY",
        "WAYLAND_DISPLAY",
        "XDG_RUNTIME_DIR",
        "XDG_SESSION_TYPE",
        "XDG_SESSION_DESKTOP",
        "XDG_CURRENT_DESKTOP",
        "XDG_DATA_DIRS",
        "DESKTOP_SESSION",
        "DBUS_SESSION_BUS_ADDRESS",
        "AT_SPI_BUS_ADDRESS",
        # Toolkit switches that keep an app's accessibility bridge on.
        "GTK_A11Y",
        "NO_AT_BRIDGE",
        "GNOME_ACCESSIBILITY",
        "QT_ACCESSIBILITY",
        "QT_LINUX_ACCESSIBILITY_ALWAYS_ON",
        # The GTK 4 renderer the session chose. Where OpenGL is missing (Xvfb with no
        # GLES library) a GTK 4 app started without it aborts before its window maps.
        "GSK_RENDERER",
        # Compositor IPC endpoints the Linux driver discovers windows through.
        "SWAYSOCK",
        "HYPRLAND_INSTANCE_SIGNATURE",
        "NIRI_SOCKET",
        # Windows: the directories every Win32 process expects.
        "SYSTEMROOT",
        "WINDIR",
        "SYSTEMDRIVE",
        "USERPROFILE",
        "USERNAME",
        "USERDOMAIN",
        "LOCALAPPDATA",
        "APPDATA",
        "PROGRAMDATA",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "COMMONPROGRAMFILES",
        "TEMP",
        "TMP",
        "COMSPEC",
        "PATHEXT",
        "PROCESSOR_ARCHITECTURE",
        "NUMBER_OF_PROCESSORS",
        "HOMEDRIVE",
        "HOMEPATH",
    }
)

#: Prefixes copied from the gateway's environment (locale categories).
ALLOWED_PREFIXES: tuple[str, ...] = ("LC_",)


def _allowed(name: str, *, case_insensitive: bool) -> bool:
    key = name.upper() if case_insensitive else name
    return key in ALLOWED_NAMES or key.startswith(ALLOWED_PREFIXES)


def desktop_env(
    base: Mapping[str, str], *, case_insensitive: "bool | None" = None
) -> dict[str, str]:
    """The allowlisted desktop basics alone, for an application Kiro Crew launches.

    A launched app gets the display, session bus and locale, never the gateway's
    secrets. *case_insensitive* defaults to the host's convention (Windows
    environment names are not case-sensitive, so ``Path`` must match ``PATH``).
    """
    if case_insensitive is None:
        case_insensitive = os.name == "nt"
    return {k: v for k, v in base.items() if _allowed(k, case_insensitive=case_insensitive)}


__all__ = [
    "ALLOWED_NAMES",
    "ALLOWED_PREFIXES",
    "desktop_env",
]
