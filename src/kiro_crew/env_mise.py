"""Locate the ``mise`` binary and pin its dirs for :func:`kiro_crew.env.activate_mise`.

:mod:`kiro_crew.env` re-exports :func:`_mise_bin`, so ``env._mise_bin`` stays
the name callers and tests patch.
"""

from __future__ import annotations

import functools
import logging
import os
import shutil
import sys
from collections.abc import MutableMapping
from pathlib import Path

from kiro_crew import platform_compat

logger = logging.getLogger(__name__)


@functools.lru_cache(maxsize=1)
def _mise_bin() -> str | None:
    """Locate the ``mise`` binary in a non-login (daemon) context.

    A systemd / launchd gateway does not source the user's shell rc, so
    ``~/.local/bin`` (mise's default install dir) is often absent from the
    inherited ``$PATH``. Try ``$PATH`` first, then the default install dir,
    then macOS Homebrew locations. Discovery must work before mise activation
    adds the user's toolchain directories to the gateway environment.

    A candidate whose probe raises ``OSError`` is skipped like a missing one:
    ``Path.is_file`` swallows only not-found errors, so a ``stat`` refused with
    EACCES (a restricted ``/usr/local/bin`` or a sandboxed gateway) would
    otherwise abort gateway boot from a lookup that is meant to be optional.
    """
    found = shutil.which("mise")
    if found:
        return found
    candidates = [Path.home() / ".local" / "bin" / "mise"]
    if sys.platform == "darwin":
        candidates.extend([Path("/opt/homebrew/bin/mise"), Path("/usr/local/bin/mise")])
    for candidate in candidates:
        try:
            usable = candidate.is_file() and os.access(candidate, os.X_OK)
        except OSError as exc:
            logger.debug("mise candidate %s skipped: %s", candidate, type(exc).__name__)
            continue
        if usable:
            return str(candidate)
    return None


def _pin_mise_dirs(target: MutableMapping[str, str], home: str) -> list[str]:
    """Set mise's data, config and state dirs in *target* to their *home* values.

    mise derives all three from ``HOME``. A child that runs with another ``HOME``
    (a test pinned to a scratch home) then has a mise that does not see the
    shims dir ``env.augmented_path`` put first on ``PATH`` as its own: mise 2025.x
    finds no install, looks up ``node`` on ``PATH``, finds that same shim and
    execs it again, forever, at full CPU. With ``MISE_DATA_DIR`` set the shim
    resolves its install as before; the config and state dirs keep the user's
    global pins and trusted-config list, so no "not trusted" warning is printed.

    Each variable is set only when *target* does not carry it, from mise's
    ``XDG_*`` fallback (an empty or relative ``XDG_*`` value is ignored, so no
    pin is cwd-relative), and only when the data
    dir's ``shims`` dir exists: without it nothing on ``PATH`` can loop. Not on
    Windows, where mise keeps its data under ``%LOCALAPPDATA%``, not ``HOME``.
    Returns the names it set.
    """
    if platform_compat.IS_WINDOWS:
        return []

    def _xdg(var: str, *default: str) -> str:
        value = target.get(var, "")
        return value if os.path.isabs(value) else os.path.join(home, *default)

    dirs = {
        "MISE_DATA_DIR": os.path.join(_xdg("XDG_DATA_HOME", ".local", "share"), "mise"),
        "MISE_CONFIG_DIR": os.path.join(_xdg("XDG_CONFIG_HOME", ".config"), "mise"),
        "MISE_STATE_DIR": os.path.join(_xdg("XDG_STATE_HOME", ".local", "state"), "mise"),
    }
    data = target.get("MISE_DATA_DIR") or dirs["MISE_DATA_DIR"]
    if not os.path.isdir(os.path.join(data, "shims")):
        return []
    pinned: list[str] = []
    for key, value in dirs.items():
        if not target.get(key):
            target[key] = value
            pinned.append(key)
    return sorted(pinned)
