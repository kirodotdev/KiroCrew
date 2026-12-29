"""The ``PATH`` Windows has saved for this user and this machine, read fresh.

A Windows process copies ``PATH`` from the registry once, when it starts, so a
folder an installer saves there later (Node.js, ``npm i -g``'s ``%APPDATA%\\npm``)
never reaches a gateway already running. The Agent Harness panel's Check again reads
the saved values here and appends the new folders with ``env.extend_process_path``.
"""

from __future__ import annotations

import logging
import os
import re
import sys
from pathlib import PureWindowsPath
from typing import List, Optional, Tuple

from kiro_crew.env import _dedup_dirs, _validated_bin_dir

logger = logging.getLogger(__name__)

_MACHINE_KEY = r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"
_USER_KEY = "Environment"


def _read_registry_paths() -> List[str]:
    """The machine's, then the user's saved ``PATH``, as a new process gets it; empty off Windows.

    ``%VAR%`` expands in a REG_EXPAND_SZ value only; a REG_SZ one is literal. The variables
    saved beside ``Path`` win over this process's start-time copies, which still answer for
    those Windows sets at sign-in (``%APPDATA%``). ``os.environ`` itself is not changed.
    """
    if sys.platform != "win32":
        return []
    import winreg

    env = {name.upper(): value for name, value in os.environ.items()}

    def _expand(text: str) -> str:
        return re.sub(r"%([^%;]+)%", lambda m: env.get(m[1].upper(), m[0]), text)

    values: List[str] = []
    for hive, key in (
        (winreg.HKEY_LOCAL_MACHINE, _MACHINE_KEY),
        (winreg.HKEY_CURRENT_USER, _USER_KEY),
    ):
        try:
            with winreg.OpenKey(hive, key) as handle:
                count = winreg.QueryInfoKey(handle)[1]
                saved = [winreg.EnumValue(handle, i) for i in range(count)]
        except FileNotFoundError:
            # No saved key at this level is normal; any other error is a failed read.
            continue
        path = ""
        # Plain values first (REG_SZ sorts before REG_EXPAND_SZ), as Windows loads them,
        # so a value that holds a variable can name a plain one. ``Path`` is last of its kind.
        for name, value, kind in sorted(saved, key=lambda v: (v[2], v[0].upper() == "PATH")):
            if not isinstance(value, str):
                continue
            if kind == winreg.REG_EXPAND_SZ:
                value = _expand(value)
            if name.upper() == "PATH":
                path = value
            elif (hive, name.upper()) != (winreg.HKEY_LOCAL_MACHINE, "USERNAME"):
                # The machine's USERNAME is SYSTEM; the signed-in user's name replaces it.
                env[name.upper()] = value
        if path:
            values.append(path)
    return values


def persisted_path_additions() -> Optional[Tuple[str, ...]]:
    """The saved ``PATH``'s absolute folders, in order, deduped; ``None`` when the read failed.

    Blocking (registry reads); never raises. Each entry passes the same validation a
    ``.env`` ``PATH`` line does, so a relative or unexpanded entry is dropped.
    """
    try:
        values = _read_registry_paths()
    except Exception:  # noqa: BLE001 - a failed read is reported as None
        logger.debug("could not read the saved Windows PATH", exc_info=True)
        return None
    # Windows accepts an entry in double quotes; the folder is the text between them.
    entries = [re.sub(r'^\s*"(.*)"\s*$', r"\1", e) for value in values for e in value.split(";")]
    folders = [d for e in entries if (d := _validated_bin_dir(e))]
    if sys.platform == "win32":
        # Python 3.12's ``os.path.isabs`` accepts ``\Tools``, which names the current drive.
        folders = [d for d in folders if PureWindowsPath(d).is_absolute()]
    return tuple(_dedup_dirs(folders))
