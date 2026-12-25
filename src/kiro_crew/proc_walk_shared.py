"""One ``/proc`` child walk shared by the callers that only measure.

The RSS watchdog, the memory guard, the MCP footprint and the dashboard's session
memory each walked every ``/proc/<pid>/stat`` on their own
(``platform_compat.proc_child_map``), one full walk per caller per tick; on a host
with 1161 processes, in a 2000-session run, that walk was on a busy thread in
5 of 13 event-loop stalls. A measuring caller asks here and takes a copy of a walk
made under *max_age_s* seconds ago. A path that signals anything calls
``proc_child_map`` itself and always walks.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

#: How old a walk a measuring caller takes, by default.
MEASURE_MAX_AGE_S = 2.0

#: ``(walker, proc root, session members) -> (when, map)``. Guarded by :data:`_LOCK`.
#: The walker is in the key so a replaced ``proc_child_map`` never reads another's walk.
_RECENT: "dict[tuple[Any, str, bool], tuple[float, dict[int, list[int]]]]" = {}
_LOCK = threading.Lock()
_clock = time.monotonic


def _copy(walked: "dict[int, list[int]]") -> "dict[int, list[int]]":
    return {parent: list(kids) for parent, kids in walked.items()}


def measured_child_map(
    *,
    proc_root: "Path | None" = None,
    session_members: bool = False,
    max_age_s: float = MEASURE_MAX_AGE_S,
    walk: "Any" = None,
) -> "dict[int, list[int]] | None":
    """``proc_child_map``'s answer, from a walk at most *max_age_s* seconds old.

    *walk* is the walker a caller binds (``platform_compat.proc_child_map`` when
    ``None``). Blocking when it walks: executor thread, never the loop.
    """
    if walk is None:
        from kiro_crew import platform_compat

        walk = platform_compat.proc_child_map
    key = (walk, str(proc_root), session_members)
    with _LOCK:
        held = _RECENT.get(key)
    if held is not None and 0 <= _clock() - held[0] < max_age_s:
        return _copy(held[1])
    if proc_root is None and not session_members:
        walked = walk()
    else:
        walked = walk(proc_root=proc_root, session_members=session_members)
    if walked is None:
        return None
    with _LOCK:
        _RECENT[key] = (_clock(), _copy(walked))
    return walked
