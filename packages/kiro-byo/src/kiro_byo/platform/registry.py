"""Lazy selection of the concrete platform adapter for the running OS.

Only the base ``kiro_byo.platform`` package is imported eagerly. The selected
implementation module is imported on the first :func:`current_platform` call,
so a core process pays nothing for the other platform's code.
"""

from __future__ import annotations

import os

from .contracts import PlatformAdapter


def current_platform() -> PlatformAdapter:
    """Return a fresh stateless adapter for the process's platform.

    macOS and Linux both use :class:`PosixPlatformAdapter`; only Windows needs
    a separate implementation. Selection itself is the single place allowed to
    inspect ``os.name``.
    """
    if os.name == "nt":
        from .windows import WindowsPlatformAdapter

        return WindowsPlatformAdapter()
    from .posix import PosixPlatformAdapter

    return PosixPlatformAdapter()
