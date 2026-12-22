"""Which Kiro Crew process started a spawn, read back from the spawn's environment.

Several Kiro Crew processes can share one data home: a gateway, and a ``kirocrew run``
beside it. Each sweeps for leftovers, and none knows the others' agents. The stamp here
travels with everything an agent starts, so any of them can ask the kernel whether the
process that started the agent is still there.
"""

from __future__ import annotations

import os
import re

from kiro_crew import platform_compat
from kiro_crew.constants import KIROCREW_SPAWN_OWNER_ENV

# The start identities ``get_process_start_id`` gives where the sweep runs: clock ticks
# on Linux, seconds.microseconds on macOS.
_STAMP = re.compile(r"([0-9]+):([0-9]+(?:\.[0-9]+)?)")


def stamp_spawn_owner(env: dict[str, str]) -> None:
    """Name this process in *env*, over any name inherited from an outer agent.

    ``<pid>:<start identity>``, or empty when this process's identity cannot be read,
    which a reader takes as no owner known.
    """
    pid = os.getpid()
    try:
        start = platform_compat.get_process_start_id(pid)
    except OSError:  # never a reason to fail the spawn
        start = None
    env[KIROCREW_SPAWN_OWNER_ENV] = f"{pid}:{start}" if start else ""


def spawn_owner_is_gone(stamp: str | None) -> bool:
    """Whether the process *stamp* names has ended. Any doubt answers False."""
    form = _STAMP.fullmatch(stamp or "")
    if form is None or int(form[1]) <= 1:
        return False
    pid = int(form[1])
    if platform_compat.pid_liveness(pid) == platform_compat.PID_DEAD:
        return True
    current = platform_compat.get_process_start_id(pid)
    return current is not None and current != form[2]  # another process has the number now
