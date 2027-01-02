"""Whether the pid a run recorded still names the run's own process.

``state.json`` carries, beside ``pid``, the process's identity (``pid_incarnation``) and the
wall-clock instant the pid was written (``pid_recorded_at``). The identity decides: it is
the kernel's start ticks plus the boot UUID, so no wall-clock step changes it and no later
process repeats it. The instant decides only for a record without that field.
"""

from __future__ import annotations

import sys
from collections.abc import Callable

from .. import platform_compat


def pid_incarnation(pid: int) -> str | None:
    """The identity to record with *pid*, or None where it cannot be read.

    Linux only: the restart sweep signals a recorded pid on no other platform, and an
    identity in the record would let it. Where the boot UUID is hidden, the start ticks with
    an empty boot part (``"<ticks>:"``): they confirm no process but can rule one out.
    """
    if sys.platform != "linux":
        return None
    ticks = platform_compat.process_start_time(pid)
    return platform_compat.process_incarnation_id(pid) or (f"{ticks}:" if ticks else None)


def is_recorded_process(
    state: dict, pid: int, started_by_record_time: Callable[[int, float], bool]
) -> bool | None:
    """Whether the live *pid* is the process *state* recorded, not a later one on its pid.

    None when the identity could not be read, at the record or now, so neither answer is
    shown: a caller must not signal the pid, nor treat the run's process as gone.

    *started_by_record_time* is the manager's ``_is_orphan_process``, asked only when the
    record has no ``pid_incarnation`` field (an earlier version wrote it).
    """
    if "pid_incarnation" in state:
        if sys.platform != "linux":
            return False  # No writer records one here, so it vouches for nothing.
        ticks, _, boot = str(state["pid_incarnation"] or "").partition(":")
        ticks_now, _, boot_now = str(pid_incarnation(pid) or "").partition(":")
        if ticks and ticks_now and ticks != ticks_now:
            return False
        # Equal start ticks confirm the process only within one known boot.
        return boot == boot_now if all((ticks, ticks_now, boot, boot_now)) else None
    # ``started`` is the folder's creation, which can precede the process under load.
    recorded_at = state.get("pid_recorded_at", state.get("started", 0))
    if isinstance(recorded_at, bool) or not isinstance(recorded_at, (int, float)):
        recorded_at = 0.0
    return started_by_record_time(pid, recorded_at)
