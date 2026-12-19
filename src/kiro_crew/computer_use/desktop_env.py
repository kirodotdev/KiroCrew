"""What a launched desktop app may inherit from the gateway's environment.

:data:`ALLOWED_NAMES` and :data:`ALLOWED_PREFIXES` name what a desktop client needs
to find the display, the session bus, the user's locale and the system's own
directories. :func:`desktop_env` copies only those, so an application Kiro Crew
launches gets them and never the gateway's secrets: cloud credentials, proxy
settings and tokens are absent by construction, and so is ``NO_AT_BRIDGE``, which
would start the app with its accessibility bridge off. A toolkit switch that can
also turn the bridge off is copied only with the value that keeps it on
(:data:`BRIDGE_ON_VALUES`). The downloaded driver's child environment starts from
the same allowlist (``driver_runtime/env.py``), both Linux launch paths go
through :func:`launch_linux.spawn_env`, and the Windows launch
(:func:`launch_windows.spawn_detached`) calls :func:`desktop_env` on ``os.environ``
and adds :data:`WINDOWS_LAUNCH_NAMES`.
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
        # Beside a KDE name, xdg-open's KDE opener needs the Plasma version; without
        # it, it runs Konqueror's kfmclient, which Plasma does not install.
        "KDE_SESSION_VERSION",
        "XDG_DATA_DIRS",
        "DESKTOP_SESSION",
        "DBUS_SESSION_BUS_ADDRESS",
        "AT_SPI_BUS_ADDRESS",
        # Toolkit switches that keep an app's accessibility bridge on whatever their
        # value. NO_AT_BRIDGE is never copied: it only ever turns the bridge off, and a
        # host built on Chromium sets it for itself, so a gateway such a host starts
        # inherits it. The switches that can turn it off too are in BRIDGE_ON_VALUES.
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

#: Names only the Windows launch (:func:`launch_windows.spawn_detached`) adds to
#: :data:`ALLOWED_NAMES`, so the Linux launch and the driver child are unchanged: the
#: rest of the default Windows process environment, where none holds a secret and a
#: launcher that expands one gets an empty path without it, and the user's own
#: current-directory program lookup switch.
WINDOWS_LAUNCH_NAMES: frozenset[str] = frozenset(
    {
        "NODEFAULTCURRENTDIRECTORYINEXEPATH",
        "ALLUSERSPROFILE",
        "PUBLIC",
        "PROGRAMW6432",
        "COMMONPROGRAMW6432",
        "COMMONPROGRAMFILES(X86)",
        "COMPUTERNAME",
        "OS",
        "PROCESSOR_ARCHITEW6432",
        "PROCESSOR_IDENTIFIER",
        "PROCESSOR_LEVEL",
        "PROCESSOR_REVISION",
        "SESSIONNAME",
        "LOGONSERVER",
        "DRIVERDATA",
    }
)

#: Prefixes copied from the gateway's environment (locale categories).
ALLOWED_PREFIXES: tuple[str, ...] = ("LC_",)

#: Toolkit switches copied only with the one value that keeps an app's accessibility
#: bridge on. Any other value would start the app with no tree for the driver to read:
#: GTK 4 takes ``GTK_A11Y=none`` as no backend and ``test`` as one that reaches no bus,
#: and Firefox takes ``GNOME_ACCESSIBILITY=0`` as accessibility off. Left out, the app
#: keeps its own default: GTK 4 uses AT-SPI, and Firefox asks the accessibility bus.
BRIDGE_ON_VALUES: Mapping[str, str] = {"GTK_A11Y": "atspi", "GNOME_ACCESSIBILITY": "1"}


def _allowed(name: str, value: str, *, case_insensitive: bool) -> bool:
    key = name.upper() if case_insensitive else name
    if key in BRIDGE_ON_VALUES:
        return value == BRIDGE_ON_VALUES[key]
    return key in ALLOWED_NAMES or key.startswith(ALLOWED_PREFIXES)


def desktop_env(
    base: Mapping[str, str], *, case_insensitive: "bool | None" = None
) -> dict[str, str]:
    """The allowlisted desktop basics alone, for an application Kiro Crew launches.

    A launched app gets the display, session bus and locale, never the gateway's
    secrets or a switch that turns its accessibility bridge off. *case_insensitive*
    defaults to the host's convention (Windows environment names are not
    case-sensitive, so ``Path`` must match ``PATH``).
    """
    if case_insensitive is None:
        case_insensitive = os.name == "nt"
    return {k: v for k, v in base.items() if _allowed(k, v, case_insensitive=case_insensitive)}


__all__ = [
    "ALLOWED_NAMES",
    "ALLOWED_PREFIXES",
    "BRIDGE_ON_VALUES",
    "WINDOWS_LAUNCH_NAMES",
    "desktop_env",
]
