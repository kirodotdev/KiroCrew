"""CPU in the host's advisory warning level (rfc-resource-control.md §3).

A host can be saturated on CPU while memory is fine: one training job on 15 of 16
cores, or ten workers each running a parallel suite. The memory posture cannot
see that, so this module turns the CPU reading into a level of its own, ``ample`` or
``tight``, and words it for three surfaces: the ``[RESOURCES]`` line, the
``resource_status`` tool and the ``system.resources`` bell. The level is NEVER
``critical`` and it is NEVER part of ``ResourceStatus.posture`` or
``decision_posture``: ``admission_check``, the work-ledger create refusal and
the subagent memory floor read the memory posture only, so a busy CPU can slow
the host's work but never refuse, defer or stop any of it (rfc §3.2, §3.4).

The inputs:

* the **5-minute** load average per CPU (``os.getloadavg()[1]``), not the
  1-minute figure ``load_per_cpu`` carries: one ``pytest -n auto`` start spikes
  the 1-minute figure and settles, while the 5-minute one moves only when the
  load holds (rfc §3.3);
* on Linux, ``/proc/pressure/cpu`` ``some avg60``: the share of time some
  runnable task waited for a CPU. Load also counts tasks in IO wait, so PSI is the
  better CPU signal where the kernel has it;
* the gateway's own event-loop lag from the adaptive controller's last sample.
  While CPU is tight, a lag at or over :data:`STARVED_LOOP_LAG_MS` says Kiro Crew
  itself is being starved, which is what a person sees as a stuck dashboard. It
  changes the wording only, never the level.

Enter ``tight`` at load per CPU >= :data:`ENTER_LOAD_PER_CPU` or CPU PSI >=
:data:`ENTER_PSI_PCT`; leave only when both are under their leave lines, so a
reading hovering at the enter line does not flap. A host with neither input
(Windows) has no CPU signal: the level is ``unknown`` and nothing is said.

The level carries the top process trees by CPU (``resource_status_cpu_top``) so
each surface can name the cause. ``agent.resource_cpu_posture: false`` turns the
whole CPU input off.
"""

from __future__ import annotations

import logging
import os
import re
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any

from kiro_crew.resource_status_cpu_top import MIN_CORES, CpuTree

logger = logging.getLogger(__name__)

CPU_AMPLE = "ample"
CPU_TIGHT = "tight"
CPU_UNKNOWN = "unknown"

#: 5-minute load per CPU at or above which CPU reads tight (rfc §3.3).
ENTER_LOAD_PER_CPU = 1.5
#: 5-minute load per CPU under which a tight CPU may leave tight (rfc §3.3).
LEAVE_LOAD_PER_CPU = 1.0
#: ``/proc/pressure/cpu`` ``some avg60`` percent at or above which CPU reads tight.
ENTER_PSI_PCT = 40.0
#: ``some avg60`` percent under which a tight CPU may leave tight.
LEAVE_PSI_PCT = 20.0
#: Gateway event-loop lag (ms) that, with CPU tight, reads as Kiro Crew starved.
#: The adaptive controller's own loop-lag health line (``HealthThresholds``).
STARVED_LOOP_LAG_MS = 250.0

_CPU_PSI_PATH = "/proc/pressure/cpu"
_PSI_AVG60 = re.compile(r"\bavg60=([0-9]+(?:\.[0-9]+)?)")

#: The last level this process computed, for the leave lines. One per process:
#: the gateway's probes share it; a tool server starts from no history.
_state_lock = threading.Lock()
_last_level = CPU_UNKNOWN


@dataclass(frozen=True)
class CpuReading:
    """The CPU half of a resource snapshot. Advisory only; gates nothing."""

    level: str  # CPU_AMPLE | CPU_TIGHT | CPU_UNKNOWN
    load5_per_cpu: float | None = None
    psi_some_avg60: float | None = None
    loop_lag_ms: float | None = None
    # The busy trees: None when no scan has measured them yet, ``()`` when one
    # ran and found no tree this host lets Kiro Crew read at MIN_CORES or more.
    top: tuple[CpuTree, ...] | None = None

    @property
    def tight(self) -> bool:
        return self.level == CPU_TIGHT

    @property
    def starved(self) -> bool:
        """CPU tight AND the gateway's loop lagging: Kiro Crew itself is slowing."""
        lag = self.loop_lag_ms
        return self.tight and lag is not None and lag >= STARVED_LOOP_LAG_MS

    def reading(self) -> str:
        """``load 1.8/core over 5 min, CPU pressure 45%``; empty when nothing was read."""
        parts = []
        if self.load5_per_cpu is not None:
            parts.append(f"load {self.load5_per_cpu:.2f}/core over 5 min")
        if self.psi_some_avg60 is not None:
            parts.append(f"CPU pressure {self.psi_some_avg60:.0f}%")
        return ", ".join(parts)

    def top_text(self, *, name_chat: bool = True) -> str:
        """``Top CPU users: python3 (pid 4242, ~14.8 cores, ...); ...`` or ``""``.

        *name_chat* False keeps each tree's chat key out: the ``[RESOURCES]`` line
        reaches every chat, channel chats other people read included.
        """
        if not self.top:
            return ""
        trees = "; ".join(t.describe(name_chat=name_chat) for t in self.top)
        return f" Top CPU users: {trees}."

    def starved_text(self) -> str:
        if not self.starved:
            return ""
        return (
            f" Kiro Crew itself is slowing down (its event loop lags "
            f"~{self.loop_lag_ms:.0f} ms)."
        )

    def line(self) -> str:
        """The whole ``[RESOURCES]`` line for a CPU-tight host with memory fine."""
        return f"[RESOURCES] Host CPU is busy ({self.reading()})." + self._tail()

    def clause(self) -> str:
        """The sentence appended to a memory line while CPU is ALSO tight."""
        return f" CPU is busy too ({self.reading()})." + self._tail()

    def remote_clause(self) -> str:
        """The sentence for a remote-workspace session: only the gateway is measured."""
        return (
            " The gateway machine (where this session's engine and subagents run) is "
            f"busy on CPU ({self.reading()}), so keep sub-agent waves small."
            + self.starved_text()
            + self.top_text(name_chat=False)
        )

    def _jobs(self, named: str) -> str:
        """*named* when trees were just listed, else words that stand on their own."""
        return named if self.top else "the busy jobs"

    def _tail(self) -> str:
        return (
            self.starved_text()
            + self.top_text(name_chat=False)
            + f" Do not kill {self._jobs('them')}: run fewer parallel jobs, serialize or "
            "defer heavy builds and test runs, start long jobs with `nice -n 10`, and call "
            "resource_status to re-check."
        )

    def summary_lines(self) -> list[str]:
        """The ``resource_status`` tool's CPU lines."""
        if self.level == CPU_UNKNOWN:
            return ["  CPU level: unknown (no load average or CPU pressure on this host)"]
        reading = self.reading() or "no reading"
        band = "TIGHT" if self.tight else "ample"
        lines = [
            f"  CPU level: {band} ({reading}; tight at >= {ENTER_LOAD_PER_CPU:g}/core or "
            f">= {ENTER_PSI_PCT:g}% pressure; advisory, never refuses or stops work)"
        ]
        # The lag figure itself is on the adaptive block's Health line; only the
        # verdict it supports is said here.
        if self.starved:
            lines.append("  Kiro Crew itself is being starved (its event loop lags).")
        if not self.tight:
            return lines
        if self.top is None:
            lines.append("  Top CPU users: not measured yet (re-check in a few seconds)")
        elif not self.top:
            lines.append(
                f"  Top CPU users: no process tree Kiro Crew can read uses {MIN_CORES:g} "
                "cores or more (the load may come from other users' processes or IO wait)"
            )
        else:
            lines.append("  Top CPU users (process trees):")
            lines.extend(f"    {t.describe()}" for t in self.top)
        return lines

    def guidance(self) -> str:
        """The tool's guidance sentence for a CPU-tight host; empty otherwise."""
        if not self.tight:
            return ""
        starved = " Kiro Crew itself is slowing down." if self.starved else ""
        return (
            f"CPU is busy ({self.reading()}).{starved} Do not kill "
            f"{self._jobs('the jobs above')}: run "
            "fewer parallel jobs, serialize or defer heavy builds and test runs, and start "
            "long jobs with `nice -n 10`."
        )


def next_level(load5_per_cpu: float | None, psi: float | None, previous: str) -> str:
    """The CPU level for one reading, given the *previous* level. Pure."""
    if load5_per_cpu is None and psi is None:
        return CPU_UNKNOWN
    if (load5_per_cpu is not None and load5_per_cpu >= ENTER_LOAD_PER_CPU) or (
        psi is not None and psi >= ENTER_PSI_PCT
    ):
        return CPU_TIGHT
    if previous == CPU_TIGHT and (
        (load5_per_cpu is not None and load5_per_cpu >= LEAVE_LOAD_PER_CPU)
        or (psi is not None and psi >= LEAVE_PSI_PCT)
    ):
        return CPU_TIGHT
    return CPU_AMPLE


def _read_load5_per_cpu(cpu_count: int) -> float | None:
    """5-minute load average per CPU, or None (Windows, or the kernel would not say)."""
    if cpu_count <= 0:
        return None
    try:
        return os.getloadavg()[1] / cpu_count
    except (OSError, AttributeError, ValueError, IndexError):
        return None


def _read_cpu_psi() -> float | None:
    """``/proc/pressure/cpu`` ``some avg60`` in percent, or None where it is absent."""
    try:
        with open(_CPU_PSI_PATH, encoding="ascii") as fh:
            text = fh.read()
    except (OSError, ValueError):
        return None
    for line in text.splitlines():
        if line.startswith("some "):
            match = _PSI_AVG60.search(line)
            return float(match.group(1)) if match else None
    return None


def read_cpu_inputs(cpu_count: int) -> tuple[float | None, float | None]:
    """``(load5_per_cpu, psi_some_avg60)``; the seam tests pin (``conftest_host_pins``)."""
    return _read_load5_per_cpu(cpu_count), _read_cpu_psi()


def loop_lag_from_state(state: Any) -> float | None:
    """The loop lag (ms) of an adaptive controller state's last fresh sample, or None."""
    if not isinstance(state, dict):
        return None
    health = state.get("health")
    if isinstance(health, dict) and health.get("stale"):
        return None
    sample = state.get("last_sample")
    lag = sample.get("loop_lag_ms") if isinstance(sample, dict) else None
    if isinstance(lag, bool) or not isinstance(lag, (int, float)) or lag < 0:
        return None
    return float(lag)


def _local_loop_lag() -> float | None:
    """The loop lag this process's adaptive controller last sampled (gateway only)."""
    try:
        from kiro_crew.adaptive.controller import current_state

        return loop_lag_from_state(current_state())
    except Exception:  # pragma: no cover - defensive; the probe must never raise
        logger.debug("adaptive loop-lag sample unavailable", exc_info=True)
        return None


def cpu_posture_enabled(cfg: object | None) -> bool:
    """``agent.resource_cpu_posture`` (default on): the off switch for the CPU input."""
    value = getattr(getattr(cfg, "agent", None), "resource_cpu_posture", True)
    return value if isinstance(value, bool) else True


def read_cpu_reading(cpu_count: int, cfg: object | None = None) -> CpuReading | None:
    """The CPU reading for one probe, or None when the CPU input is switched off.

    Cheap: two small reads and a dict lookup. The process-tree scan behind
    ``top`` never runs here; a tight reading carries the scan's cached result
    (``resource_status_cpu_top.cached_top``), which the gateway's bell sampler and
    the ``resource_status`` tool refresh off the event loop. Never raises.
    """
    global _last_level
    if not cpu_posture_enabled(cfg):
        # Off forgets the level, so switching back on starts from no history.
        with _state_lock:
            _last_level = CPU_UNKNOWN
        return None
    try:
        load5, psi = read_cpu_inputs(cpu_count)
        with _state_lock:
            level = next_level(load5, psi, _last_level)
            if level != CPU_UNKNOWN:
                _last_level = level
        if level != CPU_TIGHT:
            return CpuReading(level=level, load5_per_cpu=load5, psi_some_avg60=psi)
        from kiro_crew.resource_status_cpu_top import cached_top

        return CpuReading(
            level=level,
            load5_per_cpu=load5,
            psi_some_avg60=psi,
            loop_lag_ms=_local_loop_lag(),
            top=cached_top(),
        )
    except Exception:  # pragma: no cover - defensive; the probe must never raise
        logger.debug("CPU reading failed", exc_info=True)
        return CpuReading(level=CPU_UNKNOWN)


def detailed(
    reading: CpuReading,
    live_state: Callable[[], Any] | None = None,
    *,
    owners: Mapping[int, str] | None = None,
    wait_secs: float = 1.0,
) -> CpuReading:
    """*reading* with its cause filled in, for a caller that may block (the pull tool).

    A tight reading with no cached trees scans now (``wait_secs`` for the rate
    window), and one with no loop lag takes it from *live_state* (the gateway's
    adaptive state, which a tool server fetches over the loopback API). Any other
    reading is returned as it is. Never raises.
    """
    if not reading.tight:
        return reading
    try:
        top = reading.top
        if top is None:
            from kiro_crew.resource_status_cpu_top import scan_top

            # Still None when the host has no table to read or no rate window.
            top = scan_top(owners, wait_secs=wait_secs)
        lag = reading.loop_lag_ms
        if lag is None and live_state is not None:
            lag = loop_lag_from_state(live_state())
        return replace(reading, top=top, loop_lag_ms=lag)
    except Exception:  # pragma: no cover - defensive
        logger.debug("CPU detail read failed", exc_info=True)
        return reading


def bell_title(sustained_secs: float) -> str:
    return f"Host CPU busy for {int(sustained_secs // 60)} minutes"


def bell_body(reading: CpuReading) -> str:
    """The ``system.resources`` note for a CPU tight long enough to say so."""
    return (
        f"The host's CPU is saturated ({reading.reading()})."
        + reading.starved_text()
        + reading.top_text()
        + " Kiro Crew does not stop or slow these jobs. To keep the host responsive, "
        "lower a heavy job's priority (renice) or run it on another machine rather "
        "than killing it."
    )


def reset_level() -> None:
    """Forget the last level (tests)."""
    global _last_level
    with _state_lock:
        _last_level = CPU_UNKNOWN
