"""The Runtime Fabric's half of ``kiro_crew.sandbox_slice``: the pressure sampler
putting this gateway's own slice pair back after a process with the fabric off
wrote main's.

Fabric-only: imported only from the switch-on branch of
``sandbox_slice.check_agents_slice_pressure``. It reads and writes the slice
module's own state there, so the caches stay in one place.
"""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path

from kiro_crew import platform_compat
from kiro_crew import sandbox_slice as s


def restore_own_slice_pair(slice_dir: Path) -> None:
    """Put this process's own ``MemoryHigh`` and ``MemoryMax`` back where they are past.

    Only with the runtime fabric on. A process with it off writes main's pair once
    per login session (a higher ``MemoryMax`` under 15 GiB, a finite ``MemoryHigh``
    where this one lifts it), which this process's start and caches would keep.
    Each half is written only one way, so a restore never raises ``MemoryMax`` and
    two gateways never take turns: ``MemoryHigh`` when the slice reads it finite
    where this process lifts it, or above its own finite line; ``MemoryMax`` (with
    ``MemorySwapMax=0``, which only tightens) when the slice reads it above its own
    line. A restore does not write ``TasksMax``, and it writes no other slice: a pod, whose
    ceiling is on a child of its own, restores that ``MemoryMax`` alone and leaves the
    shared parent, ``MemoryHigh`` included, to the host's gateway. A failed ``MemoryMax`` write leaves
    ``_SLICE_LIMITS_APPLIED`` set, so the next tick tries again. ``MemoryHigh`` goes first, under the
    reconcile mutex. It writes neither when the result would hold ``memory.high``
    above ``memory.max``, while its ``MemoryHigh`` is disarmed, or when the high write
    fails: then the pair it read stays. A process whose configured
    ``max_total_memory_mb`` is below its own finite ``MemoryHigh`` has that inverted
    pair as its own, so after an off write of main's pair it writes neither half:
    main, which has no restore, ends the same.
    """
    limits_dir = s._slice_limits_dir(slice_dir)
    own_slice = limits_dir == slice_dir
    if (own_slice and s._SLICE_MEMHIGH_DISABLED) or not s._SLICE_LIMITS_APPLIED:
        return
    own = s._desired_slice_memory_high()
    own_high = None if own == "infinity" else int(own[:-1]) * 1024 * 1024
    own_max = s._slice_limits_from_config()[0] * 1024 * 1024
    high = s.read_cgroup_int(slice_dir / "memory.high") if own_slice else None
    mem_max = s.read_cgroup_int(limits_dir / "memory.max")
    high_off = high is not None and (own_high is None or high > own_high)
    max_off = mem_max is not None and mem_max > own_max
    after_high, after_max = (own_high if high_off else high), (own_max if max_off else mem_max)
    inverted = after_high is not None and after_max is not None and after_high > after_max
    if not (high_off or max_off) or inverted:
        return
    past = [f"memory.high {high}"] * high_off + [f"memory.max {mem_max}"] * max_off
    level = logging.INFO if s._SLICE_MEMHIGH_RESTORED else logging.WARNING
    s.logger.log(
        level, "agent slice %s set elsewhere: re-applying this gateway's line", " and ".join(past)
    )
    s._SLICE_MEMHIGH_RESTORED = True
    with s._SLICE_MEMHIGH_MUTEX:
        if high_off:
            s._SLICE_MEMHIGH_APPLIED = None
            s._ensure_agent_slice_memory_high()
            if s._SLICE_MEMHIGH_DISABLED:
                return
        if max_off:
            _write_memory_max(own_max // (1024 * 1024), mem_max, level)


def _write_memory_max(own_mb: int, was: int | None, level: int) -> None:
    """Set *own_mb* on the slice this gateway's hard ceiling is on, and nothing else.

    *level* is what a failure logs at: a manager that keeps failing is tried every tick.
    """
    unit = s._slice_limits_unit()
    systemctl = platform_compat.trusted_system_bin("systemctl")
    props = [f"MemoryMax={own_mb}M", "MemorySwapMax=0"]
    why = "no trusted systemctl binary"
    if systemctl is not None:
        try:
            proc = subprocess.run(
                [systemctl, "--user", "set-property", "--runtime", unit, *props],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            why = str(exc)
        else:
            if proc.returncode == 0:
                s.logger.warning(
                    "aggregate cgroup ceiling on %s: %s, was memory.max=%s",
                    unit,
                    " ".join(props),
                    was,
                )
                return
            why = f"rc={proc.returncode}: {(proc.stderr or '').strip()}"
    s.logger.log(level, "could not put MemoryMax=%dM back on %s: %s", own_mb, unit, why)
