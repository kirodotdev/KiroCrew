"""The Runtime Fabric's half of ``kiro_crew.sandbox_slice``: the pressure sampler
putting this gateway's own slice pair back after a process with the fabric off
wrote main's, and a clean stop giving main's pair back (:func:`give_back_main_pair`).

Fabric-only: imported only from the switch-on branches of
``sandbox_slice.check_agents_slice_pressure`` and
``session_lifecycle_parts.fleet.close_all``. It reads and writes the slice
module's own state there, so the caches stay in one place.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import subprocess
from pathlib import Path

from kiro_crew import platform_compat
from kiro_crew import sandbox_slice as s

_MIB = 1024 * 1024
#: How long a stop waits for the slice's values to be written; it takes about 20 ms.
_STOP_WAIT_SECS = 2.0


def _main_pair_mb() -> tuple[int, int]:
    """The slice's ``MemoryHigh`` and ``MemoryMax`` in MB as main sizes them: plain shares
    of the host's RAM, the second as configured when it is."""
    high, most = s._SLICE_FALLBACK_MEMORY_HIGH_MB, s._CGROUP_FALLBACK_MAX_TOTAL_MEMORY_MB
    try:
        total = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
        high = int(total * s._SLICE_MEMORY_HIGH_FRACTION) // _MIB or high
        most = int(total * s._CGROUP_TOTAL_MEMORY_FRACTION) // _MIB or most
    except (ValueError, OSError, AttributeError):
        pass
    limits = s._read_resource_limits()
    configured = limits.max_total_memory_mb if limits is not None else None
    return high, configured if configured is not None and configured >= 1 else most


def _slice_reads(systemctl: str) -> dict[str, str]:
    """What the unit holds, not its cgroup files: a slice whose last scope ended has none
    and still keeps its ``--runtime`` values."""
    shown = subprocess.run(
        [
            systemctl,
            "--user",
            "show",
            "--property=MemoryHigh",
            "--property=MemoryMax",
            s._CGROUP_AGENTS_SLICE,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
    )
    if shown.returncode != 0:
        raise subprocess.SubprocessError((shown.stderr or "").strip() or "systemctl show failed")
    return dict(row.split("=", 1) for row in shown.stdout.splitlines() if "=" in row)


async def give_back_at_stop() -> None:
    """:func:`give_back_main_pair` in a worker thread, waited for at most
    :data:`_STOP_WAIT_SECS`: a user manager that does not answer must not take the time a
    stop has for ending its engines. The write goes on without the wait."""
    with contextlib.suppress(asyncio.TimeoutError):
        await asyncio.wait_for(asyncio.to_thread(give_back_main_pair), _STOP_WAIT_SECS)


def give_back_main_pair() -> None:
    """At a clean stop, write main's ``MemoryHigh`` and ``MemoryMax`` over this gateway's own.

    The slice is one per user and keeps its values until the login session ends, so a
    gateway with the fabric off beside this one, or started later without it, would run
    its agents with no soft ceiling. Each half is written only where the slice still reads
    what this process wrote and main's differs, so a value someone else set stays. Another
    gateway with the fabric on puts its own back at its next sampler tick. Then this
    process counts as having applied nothing: the sampler leaves the slice alone, and a
    spawn after a stop that did not happen applies both again. Blocking; never raises.
    """
    with s._SLICE_MEMHIGH_MUTEX:
        applied_high, applied_max = s._SLICE_MEMHIGH_APPLIED, s._SLICE_LIMITS_APPLIED
        if applied_high is None and not applied_max:
            return
        s._SLICE_MEMHIGH_APPLIED = None
        s._SLICE_LIMITS_APPLIED, s._SLICE_LIMITS_EPOCH = False, None
        systemctl = platform_compat.trusted_system_bin("systemctl")
        if systemctl is None:
            return
        high, most = _main_pair_mb()
        own_max = s._slice_limits_from_config()[0]
        props: list[str] = []
        try:
            reads = _slice_reads(systemctl)
            if applied_high is not None and applied_high != f"{high}M":
                own = applied_high
                own = own if own == "infinity" else str(int(own[:-1]) * _MIB)
                if reads.get("MemoryHigh") == own:
                    props.append(f"MemoryHigh={high}M")
            # A pod's MemoryMax is on its own child slice, which nobody else uses.
            shared = s._slice_limits_unit() == s._CGROUP_AGENTS_SLICE
            if applied_max and shared and most != own_max:
                if reads.get("MemoryMax") == str(own_max * _MIB):
                    props.append(f"MemoryMax={most}M")
            if not props:
                return
            command = [systemctl, "--user", "set-property", "--runtime", s._CGROUP_AGENTS_SLICE]
            wrote = subprocess.run(
                [*command, *props],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            s.logger.warning("agent slice: main's memory lines were not given back: %s", exc)
            return
        if wrote.returncode != 0:
            why = (wrote.stderr or "").strip()
            s.logger.warning("agent slice: main's memory lines were not given back: %s", why)
            return
        s.logger.info("agent slice: gave main's %s back at stop", " ".join(props))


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
