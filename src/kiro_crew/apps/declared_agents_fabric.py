"""The Runtime Fabric's memo over ``manager_lookup._declared_agents`` (on only).

``manager_lookup.owning_app_for_agent`` reads each app's declared agents through
``_declared_agents``; with the switch on it reads them through
:func:`remembered_declared_agents` instead, which keeps an answer while every file it
was read from stats the same. The files are those ``_declared_agents`` notes through
``manager_lookup._note_read`` while ``manager_lookup._READS`` is set, which only
this module sets.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

# The facade, not its owner: only the manager family imports an owner module.
from kiro_crew.apps import manager

#: ``str(entry)`` -> (the stamps of every file ``_declared_agents`` read for it,
#: its answer). Each chat start asks who owns its agent, and reading every app's
#: manifest and agent files through the screened reader took 70-90 ms on an idle
#: 20-app home, far more in a burst. An answer is reused only while every file it was
#: read from stats the same; any change, a file gone or a stat that fails reads the
#: app again, through the same screens.
_DECLARED_MEMO: dict[str, tuple[tuple[Any, ...], Any]] = {}
_DECLARED_MEMO_MAX = 512
_RACY_WINDOW_NS = 2_000_000_000


def _stamps(paths: list[Path | None]) -> tuple[Any, ...] | None:
    out = []
    for path in paths:
        if path is None:
            return None
        try:
            st = path.stat()
        except OSError:
            return None
        out.append((str(path), st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size))
    return tuple(out)


def remembered_declared_agents(entry: Path) -> tuple[str, bool, frozenset[str]] | None:
    """``_declared_agents``, reused while the files it read are unchanged.

    Every call on Windows reads the app again, where ``st_ctime_ns`` is creation time:
    an old file edited during the read would pass the racy window below.
    """
    from kiro_crew import platform_compat

    if platform_compat.IS_WINDOWS:
        return manager._declared_agents(entry)
    key = str(entry)
    held = _DECLARED_MEMO.get(key)
    if held is not None:
        paths: list[Path | None] = [Path(row[0]) for row in held[0]]
        if _stamps(paths) == held[0]:
            return held[1]  # type: ignore[no-any-return]
    # Kept only when no file it read changed within the racy window before the read
    # began: a file edited while it was being read stats newer than that, so it is
    # read again next time instead of serving the answer read before the edit.
    # shortcut: compares the file's ctime with this host's wall clock, so a data home
    # on a server whose clock runs more than the window behind could keep such an
    # answer; compare against a stamp taken from the filesystem if that ever matters.
    started_ns = time.time_ns()
    read: list[Path | None] = []
    token = manager._READS.set(read)
    try:
        value = manager._declared_agents(entry)
    finally:
        manager._READS.reset(token)
    stamped = _stamps(read)
    if stamped and all(row[4] < started_ns - _RACY_WINDOW_NS for row in stamped):
        if len(_DECLARED_MEMO) >= _DECLARED_MEMO_MAX:
            _DECLARED_MEMO.clear()
        _DECLARED_MEMO[key] = (stamped, value)
    return value
