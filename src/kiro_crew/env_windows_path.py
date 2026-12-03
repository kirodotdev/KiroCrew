"""The ``PATH`` Windows has saved for this user and this machine, read fresh.

A Windows process copies ``PATH`` once, when it starts, from the values saved in
the registry (``HKCU\\Environment`` and the machine's ``Session Manager\\Environment``).
An installer that adds a folder there (Node.js, ``npm i -g``'s ``%APPDATA%\\npm``)
reaches every process started AFTER it, never one already running. So a gateway
started before the operator installed a harness keeps searching the old ``PATH``,
and the Agent Harness panel's Check again reports the harness as missing until a
restart.

:func:`persisted_path_additions` reads those two values now. The re-check hands
its answer to ``env.extend_process_path``, which appends only the folders this
process does not hold yet, behind the ones it does: the same rule a data-home
``.env`` ``PATH`` line follows, so a saved entry can add a launcher but never
shadow a folder the gateway already searches.

Off Windows the answer is empty; where the registry cannot be read it is ``None``.
"""

from __future__ import annotations

import logging
import sys
from typing import Callable, List, Optional, Tuple

from kiro_crew import platform_compat
from kiro_crew.env import _dedup_dirs, _validated_bin_dir

logger = logging.getLogger(__name__)

#: Where Windows saves ``PATH``: the user's value, then the machine's. Their order
#: here is only the order new folders are appended in.
_USER_KEY = "Environment"
_MACHINE_KEY = r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"


def _read_registry_paths() -> List[str]:
    """The user's and the machine's saved ``PATH`` values, ``%VAR%`` expanded."""
    if sys.platform != "win32":
        return []
    import winreg

    values: List[str] = []
    for hive, key in (
        (winreg.HKEY_CURRENT_USER, _USER_KEY),
        (winreg.HKEY_LOCAL_MACHINE, _MACHINE_KEY),
    ):
        try:
            with winreg.OpenKey(hive, key) as handle:
                value, _kind = winreg.QueryValueEx(handle, "Path")
        except FileNotFoundError:
            # No saved value at this level is normal; any other error is a failed read.
            continue
        if isinstance(value, str) and value:
            values.append(winreg.ExpandEnvironmentStrings(value))
    return values


def persisted_path_additions(
    read: Callable[[], List[str]] = _read_registry_paths,
) -> Optional[Tuple[str, ...]]:
    """The saved ``PATH``'s absolute folders, in order, deduped; empty off Windows.

    ``None`` when the registry could not be read, so a caller can tell a failed
    refresh from one that found nothing new. Blocking (registry reads); never
    raises. Each entry passes the same validation a ``.env`` ``PATH`` line does
    (one absolute folder, no separator, no NUL), so a relative or unexpanded entry
    is dropped. *read* is the registry reader, a seam for tests on a host that has
    none.
    """
    if not platform_compat.IS_WINDOWS:
        return ()
    try:
        values = read()
    except Exception:  # noqa: BLE001 - a failed read is reported as None
        logger.debug("could not read the saved Windows PATH", exc_info=True)
        return None
    entries = [entry for value in values for entry in value.split(";")]
    return tuple(_dedup_dirs([d for e in entries if (d := _validated_bin_dir(e))]))
