"""Lightweight, read-only host-resource probe.

Shared by two advisory surfaces:

* the **pressure-gated context line** injected in
  :meth:`kiro_crew.context.ContextManager.build_message` — a compact
  ``[RESOURCES]`` note the gateway adds to a turn ONLY when host memory is
  tight/critical, so the model can pick the lighter path for heavy work. It
  rides the gateway context rail (not an agent tool grant), so it survives
  agent switches, including custom agents.
* the **``resource_status`` pull tool** in ``mcp_core`` — an on-demand probe
  the model can call before a heavy step ("am I clear to run the full suite?").

The advisory surfaces carry no enforcement, no lease, no cross-session
coordination. Two sessions can both read "ample" and both launch heavy work —
the tradeoff of a cheap, zero-tuning guard. One narrow enforcement point sits
on top: :func:`admission_check` gates *background* work admission (scheduled
cron firings, task-runner steps, background helper turns) while the decision
posture is CRITICAL, so the scheduler stops piling work onto a host about to
freeze. When a container limit sits above the visible cgroup, an ample host
reading reports an UNKNOWN posture while real tight and critical host readings
stay visible; ``decision_posture`` keeps admission on that same host figure.
Subagent spawns are not gated here: they admit on their own memory floor
(``agent.spawn_min_memory_gb``), which the pull tool reports on the gate's own
figure (:func:`spawn_floor_reading`) because the posture can read AMPLE while
that floor holds every start. Direct user chat turns and the gateway's own
operation are never gated, and a genuinely unreadable decision posture fails
open. (A hard, cross-session admission lease is a separate, heavier design.)

The memory figure reuses :func:`kiro_crew.subagent._available_memory_gb`, the
same cgroup-clamped, container-aware probe behind the sub-agent cap's
memory-readability check and the TaskRunner's memory-sized auto value, so the
two never disagree. It is imported lazily to keep this module import-cheap
and free of any import cycle (``context`` imports this; ``subagent`` is heavy),
and every sub-agent name here is read through :mod:`kiro_crew.subagent_standalone`,
so a tool server that answers ``resource_status`` never loads the manager.

The tight and critical lines that figure is held against scale with the
machine (:func:`resolve_memory_lines`): at their shipped defaults the GB
settings are floors under ``agent.resource_pressure_pct`` /
``agent.resource_critical_pct`` percent of the memory agents can use, the total
behind that same free figure. Every reader takes its lines from there.

Alongside memory the probe reads one more ceiling: the agent slice's TASK count
against its ``pids.max`` (see :func:`_read_agent_slice_tasks`). The slice's
memory headroom already reaches the posture through the cgroup-clamped memory
probe, while its task headroom reached nothing — a breach there fails ``fork()``
for every agent under that slice at once, yet the count that approaches it was
readable only from ``/sys/fs/cgroup`` by hand. It reaches the pull tool's report,
the injected line, and the diagnostics bundle. It is REPORTED, never gated: the
posture stays a single memory scalar, so :func:`admission_check` and
:func:`prewarm_allowance` behave exactly as before at any task count.

On macOS the probe also reads the kernel's memory-pressure level
(:func:`read_memory_pressure_level`). The level does not change the posture,
which stays figure-based, and gates nothing here: it is reported on the same
surfaces and, with the room swap has left, decides the dashboard's memory pill
(``resource_status_memory_pill``) and the advice given with it (``resource_status_advice``).
The subagent gate's pressure hold reads it fresh through the same
reader (``docs/system-specs/modules/subagent.md``).
"""

from __future__ import annotations

import logging
import math
import os
import shutil
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, MutableMapping
from dataclasses import dataclass, replace
from pathlib import Path

from kiro_crew import platform_compat
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.cpu_affinity import affinity_cpu_count
from kiro_crew.resource_status_advice import (
    CRITICAL_ADVICE,
    PRESSURE_QUEUE_NOTE,
    TIGHT_ADVICE,
    advised_level,
    kernel_pressure_line,
    kernel_pressure_sentence,
)
from kiro_crew.resource_status_agent_ceiling import AgentCeiling, gb_text
from kiro_crew.resource_status_agent_ceiling import read_agent_ceiling as _read_agent_ceiling
from kiro_crew.resource_status_gateway_cap import GatewayCap
from kiro_crew.resource_status_gateway_cap import read_gateway_cap as _read_gateway_cap

logger = logging.getLogger(__name__)

# Posture labels — coarse buckets, not a continuous score.
POSTURE_AMPLE = "ample"
POSTURE_TIGHT = "tight"
POSTURE_CRITICAL = "critical"
POSTURE_UNKNOWN = "unknown"

# Shipped thresholds. Mirror the AgentConfig defaults (``resource_pressure_gb`` /
# ``resource_critical_gb`` and their ``_pct`` pair). A GB value equal to its
# shipped default is the floor of the percentage line; see resolve_memory_lines.
_DEFAULT_PRESSURE_GB = 4.0
_DEFAULT_CRITICAL_GB = 2.0
_DEFAULT_PRESSURE_PCT = 15
_DEFAULT_CRITICAL_PCT = 5
_MAX_PCT = 50


def _read_agent_total_gb() -> float:
    """The memory agents can use in total (GB), or ``-1.0`` when unreadable.

    The total behind :func:`_read_available_gb`'s free figure
    (``subagent_parts.host_memory.agent_memory_total_gb``). Never raises.
    """
    try:
        from kiro_crew.subagent_standalone import agent_memory_total_gb

        return agent_memory_total_gb()
    except Exception:  # pragma: no cover - defensive; probe must never raise
        logger.debug("agent memory total probe failed", exc_info=True)
        return -1.0


def _read_available_gb() -> float:
    """Cgroup-clamped available memory (GB), or ``-1.0`` when unreadable.

    Lazily reuses :func:`kiro_crew.subagent._available_memory_gb` (the same
    probe the dynamic sub-agent cap uses) so the container-aware clamping logic
    lives in exactly one place. Any failure degrades to ``-1.0`` → posture
    ``unknown`` → the caller stays silent (fail-open, never a false alarm).
    """
    try:
        from kiro_crew.subagent_standalone import _available_memory_gb

        return _available_memory_gb()
    except Exception:  # pragma: no cover - defensive; probe must never raise
        logger.debug("available-memory probe failed", exc_info=True)
        return -1.0


def _memory_limit_out_of_view() -> bool:
    """Whether a container memory limit can sit above the visible cgroup mount."""
    try:
        from kiro_crew.subagent_standalone import out_of_view_memory_pressure_file

        return out_of_view_memory_pressure_file() is not None
    except Exception:  # pragma: no cover - defensive; probe must never raise
        logger.debug("memory-cgroup visibility probe failed", exc_info=True)
        return False


def _read_measured_available_gb() -> float:
    """The tightest memory reading that was measured (GB), or ``-1.0``.

    Like :func:`_read_available_gb`, but a cgroup level whose usage cannot be
    read is left out instead of counted as zero headroom, so the host,
    readable ancestor and agents-slice figures remain.
    """
    try:
        from kiro_crew.subagent_standalone import _available_memory_gb

        return _available_memory_gb(measured_only=True)
    except Exception:  # pragma: no cover - defensive; probe must never raise
        logger.debug("measured available-memory probe failed", exc_info=True)
        return -1.0


def _read_posture_available_gb(pressure_gb: float, critical_gb: float) -> float:
    """:func:`_read_available_gb` for the posture, ``-1.0`` when a cgroup usage is unreadable.

    The probe charges a cgroup whose limit is set but whose usage cannot be
    read as zero headroom, so the spawn gate admits nothing it cannot measure.
    The gate words that reading as "unknown"; a posture built from the same
    0.0 GB would instead say memory is critically low. So the posture keeps
    only what was measured: when those readings already classify as tight or
    critical under *pressure_gb* and *critical_gb* that figure stands,
    otherwise the posture is ``unknown``.
    """
    from kiro_crew.subagent_standalone import (
        memory_cause_cgroup_usage_unreadable,
        pop_memory_check_cause,
    )

    pop_memory_check_cause()  # drop a cause left by any earlier reading
    available_gb = _read_available_gb()
    if pop_memory_check_cause() != memory_cause_cgroup_usage_unreadable():
        return available_gb
    measured_gb = _read_measured_available_gb()
    pop_memory_check_cause()  # the second read records the same cause again
    if _classify(measured_gb, pressure_gb, critical_gb) in (POSTURE_TIGHT, POSTURE_CRITICAL):
        return measured_gb
    return -1.0


#: Whether this process has already said the macOS pressure level is unreadable.
_pressure_unreadable_reported = False


def read_memory_pressure_level() -> int | None:
    """The kernel memory-pressure level, saying ONCE when macOS cannot read it.

    ``None`` fails open everywhere it is read, so a sysctl that macOS stopped
    answering (or answers with an unexpected value) would silently turn the
    subagent pressure hold off. One WARNING per process
    makes that visible without repeating on every probe.
    """
    global _pressure_unreadable_reported
    level = platform_compat.memory_pressure_level()
    if level is None and platform_compat.IS_MACOS and not _pressure_unreadable_reported:
        _pressure_unreadable_reported = True
        logger.warning(
            "macOS kernel memory-pressure level is unreadable "
            "(kern.memorystatus_vm_pressure_level); the subagent pressure hold is off"
        )
    return level


def pressure_level_held(level: int | None) -> bool:
    """Whether *level* is a kernel memory-pressure reading of WARN or worse.

    The one definition of "held": the subagent gate and every advisory surface
    read it through this (or the property over it).
    """
    return level is not None and level >= platform_compat.MEMORY_PRESSURE_WARN


def _read_load_per_cpu(cpu_count: int) -> float | None:
    """1-minute load average normalized per CPU, or ``None`` if unavailable.

    ``os.getloadavg`` is Unix-only and raises ``OSError`` if the load cannot be
    obtained; Windows lacks it entirely (``AttributeError``). Either way the
    caller treats ``None`` as "no load signal" and omits it.
    """
    if cpu_count <= 0:
        return None
    try:
        one_min = os.getloadavg()[0]
    except (OSError, AttributeError, ValueError, IndexError):
        return None
    return round(one_min / cpu_count, 2)


#: Fraction of the agent slice's ``pids.max`` at which its task count reads as
#: tight. Deliberately a constant, not a config key: the ceiling it is measured
#: against is already the operator's knob (``resource_limits.max_total_processes``),
#: and a second knob for the reporting ratio would only let a host silence the
#: reading without raising the ceiling it is about to hit.
_SLICE_TASKS_TIGHT_RATIO = 0.90

#: cgroup v2 files holding a cgroup's live task count and its task ceiling.
_PIDS_CURRENT = "pids.current"
_PIDS_MAX = "pids.max"

#: cgroup v2 file listing a cgroup's member PROCESS ids (one per line). Unlike
#: ``pids.current`` (tasks, i.e. threads) these are the pids an ownership
#: question can be asked about.
_CGROUP_PROCS = "cgroup.procs"


@dataclass(frozen=True)
class SliceOwnership:
    """Whether every agent process in the slice has a live owner, and vice versa.

    Two independent failures, each an alarm at any value above zero:

    - ``unowned_alive`` — a process is running in the agent slice and NOTHING
      claims it. It is leaked: no teardown path will reach it, it holds its
      memory against the slice's ceiling until the host is rebooted or a sweep
      guesses right about it, and it is invisible to every per-session view.
    - ``owned_dead`` — something claims a pid that is not running. The claim is
      stale, so a reader asking "is my session's process up" gets yes from a
      record rather than from the kernel, and a signal aimed at that pid lands on
      whatever the OS has since given the number to.

    ``owned_alive`` is the healthy population, published so the two faults can be
    read as a rate rather than as bare counts.

    ``readable`` is False where the slice's membership cannot be enumerated (not
    Linux, no cgroup v2 delegation, the slice not materialized). Then every count
    is ``-1``: a host whose slice cannot be read has NOT been shown to be clean,
    and publishing 0 there would be an all-clear nothing measured.
    """

    unowned_alive: int
    owned_dead: int
    owned_alive: int
    readable: bool

    @property
    def healthy(self) -> bool:
        """True only when the slice was readable AND both faults are zero."""
        return self.readable and self.unowned_alive == 0 and self.owned_dead == 0

    def as_dict(self) -> dict[str, object]:
        return {
            "unowned_alive": self.unowned_alive,
            "owned_dead": self.owned_dead,
            "owned_alive": self.owned_alive,
            "readable": self.readable,
            "healthy": self.healthy,
        }


UNREADABLE_SLICE_OWNERSHIP = SliceOwnership(
    unowned_alive=-1, owned_dead=-1, owned_alive=-1, readable=False
)


def _read_agent_slice_pids() -> set[int] | None:
    """Every pid in the agent slice, or None when membership is unreadable.

    Reads ``cgroup.procs`` from the shared slice AND every descendant cgroup:
    each agent runs in its own ``run-*.scope`` under the slice, and a parent
    cgroup's own ``cgroup.procs`` lists only processes attached directly to it,
    which for a slice with children is usually none. Walking the subtree is what
    makes the count the slice's real population rather than zero.

    Reading the SHARED parent is sound here for the reason the task probe gives:
    a count attributes nothing to anyone, where a kill would need an owner.
    """
    try:
        from kiro_crew import sandbox

        slice_dir = sandbox._agents_slice_cgroup_dir()
        if slice_dir is None:
            return None
        pids: set[int] = set()
        seen_any = False
        for procs_file in [slice_dir / _CGROUP_PROCS, *slice_dir.rglob(_CGROUP_PROCS)]:
            try:
                text = procs_file.read_text(encoding="utf-8")
            except OSError:
                # A scope released between the walk and the read is ordinary, not
                # a failure: the pids it held are gone too.
                continue
            seen_any = True
            for line in text.split():
                try:
                    pids.add(int(line))
                except ValueError:
                    continue
        return pids if seen_any else None
    except Exception:  # pragma: no cover - defensive; the probe must never raise
        logger.debug("agent-slice pid enumeration failed", exc_info=True)
        return None


def slice_ownership(
    claimed_pids: Iterable[int],
    *,
    slice_pids: Iterable[int] | None = None,
    pid_alive: Callable[[int], bool] | None = None,
) -> SliceOwnership:
    """Ownership health of the agent slice. Never raises.

    *claimed_pids* is the caller's union of every source that claims a runtime.
    It is injected rather than read because the claim records live in the
    gateway's session manager, not on disk — the same reason
    :func:`kiro_crew.diag.procs.scan` takes its owner map.

    *slice_pids* and *pid_alive* are seams: the defaults are the real probes, and
    a test replaces them to run the whole computation against a fixture with no
    cgroup and no processes.

    The two faults are measured over different populations on purpose.
    ``unowned_alive`` is asked of the SLICE, because a leak is a process nobody
    recorded and only the kernel knows about it. ``owned_dead`` is asked of the
    CLAIMS, because a stale claim can name a pid that was never in the slice, or
    one whose scope is already gone — so intersecting it with the slice first
    would hide exactly the claims that have outlived their process.

    A pid that is claimed and alive but OUTSIDE the slice counts as
    ``owned_alive``: it is owned and running, which is what the field says.
    """
    try:
        claimed = {int(pid) for pid in claimed_pids}
        members = _read_agent_slice_pids() if slice_pids is None else {int(p) for p in slice_pids}
        if members is None:
            return UNREADABLE_SLICE_OWNERSHIP
        alive = pid_alive
        if alive is None:
            from kiro_crew import platform_compat

            alive = platform_compat.pid_exists
        return SliceOwnership(
            unowned_alive=sum(1 for pid in members if pid not in claimed),
            owned_dead=sum(1 for pid in claimed if not alive(pid)),
            owned_alive=sum(1 for pid in claimed if alive(pid)),
            readable=True,
        )
    except Exception:  # pragma: no cover - defensive; the probe must never raise
        logger.debug("slice ownership probe failed", exc_info=True)
        return UNREADABLE_SLICE_OWNERSHIP


def _read_pids_max(path: Path) -> int:
    """A cgroup ``pids.max`` as ``0`` for no ceiling, the value, or ``-1`` unreadable.

    The shared reader (``sandbox.read_cgroup_int``) folds three outcomes into one
    ``None``: the kernel's ``max`` sentinel, an absent file, and unparseable
    content. Every other caller treats all three as "this bound does not
    constrain", which is right for a bound but wrong for a REPORT: a slice torn
    down between the directory check and this read would otherwise be published
    as having no ceiling, which is a reassurance nothing measured. Only the
    literal sentinel earns ``0`` here.
    """
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return -1
    if text == "max":
        return 0
    return int(text) if text.isdigit() else -1


def _read_agent_slice_tasks() -> tuple[int, int, int]:
    """Agent-slice task count, its ceiling, and this instance's share of it.

    cgroup v2 ``pids.current`` counts TASKS — threads, not processes — so this is
    the figure that actually reaches ``pids.max``, and a host can sit at 95% of
    the ceiling while its process count looks unremarkable.

    The aggregate is read from the SHARED ``kirocrew-agents.slice``, because that
    is where the ceiling lives: a per-instance child slice carries no ``pids.max``
    of its own, so a per-instance count alone cannot say how close the host is to
    the wall. Reading the shared parent is sound where operating on it would not
    be — a count attributes nothing to anyone, while a kill needs an owner — and
    the instance's own child is read as a separate figure so an install can tell
    its contribution from a co-resident gateway's.

    Returns ``(current, limit, own)``. A figure that cannot be read is ``-1``
    (not Linux, no cgroup v2 delegation, or the slice not currently
    materialized). ``limit`` is ``0`` when the slice has no ceiling at all
    (``pids.max`` holds the kernel's ``max`` sentinel), and ``own`` is ``-1``
    when this install has no per-instance slice to attribute tasks to.
    """
    try:
        # Imported inside the function, like the memory probe above, and for the
        # same reason this module documents as a property: import cheapness.
        # ``sandbox`` is ~12,600 lines, and several module-scope importers of
        # ``resource_status`` -- ``context`` on the per-turn path, ``cron``,
        # ``mcp_tools.spawn``, ``dashboard.cautious_boot`` -- do not import it at
        # all, so hoisting this would put that cost on every one of them. No
        # cycle forces the choice: ``sandbox`` never reads this module.
        from kiro_crew import sandbox

        slice_dir = sandbox._agents_slice_cgroup_dir()
        if slice_dir is None:
            return -1, -1, -1
        current = sandbox.read_cgroup_int(slice_dir / _PIDS_CURRENT)
        limit = _read_pids_max(slice_dir / _PIDS_MAX)
        child_name = sandbox._agents_slice_name()
        own = -1
        if child_name != sandbox._CGROUP_AGENTS_SLICE:
            child = slice_dir / child_name
            if not child.is_dir():
                # systemd releases an empty slice's directory, so an absent
                # child is a true zero rather than a failed read.
                own = 0
            else:
                own_current = sandbox.read_cgroup_int(child / _PIDS_CURRENT)
                own = -1 if own_current is None else own_current
        return (-1 if current is None else current), limit, own
    except Exception:  # pragma: no cover - defensive; the probe must never raise
        logger.debug("agent-slice task probe failed", exc_info=True)
        return -1, -1, -1


@dataclass(frozen=True)
class ResourceStatus:
    """A single advisory snapshot of host resource headroom."""

    available_gb: float  # -1.0 when the memory probe is unavailable
    cpu_count: int
    load_per_cpu: float | None  # 1-min loadavg / cpu_count, None if unavailable
    posture: str  # one of the POSTURE_* constants
    pressure_gb: float  # resolved tight threshold for agent posture
    critical_gb: float  # critical threshold in effect
    # Agent-slice task ceiling (see _read_agent_slice_tasks). Defaulted so every
    # existing construction stays valid and a caller that cannot measure tasks
    # reports "unknown" rather than a fabricated zero.
    slice_tasks: int = -1  # slice pids.current; -1 when unreadable
    slice_tasks_limit: int = -1  # slice pids.max; 0 = no ceiling, -1 unreadable
    slice_tasks_own: int = -1  # this instance's share; -1 when unattributable
    # The macOS kernel's memory-pressure level (platform_compat.MEMORY_PRESSURE_*),
    # None off macOS or when unreadable. Reported beside the posture, never
    # folded into it.
    memory_pressure_level: int | None = None
    # Bytes macOS swap can still grow by (``macos_swap_headroom_bytes``), read only
    # at a CRITICAL level; None otherwise and when it cannot be read.
    swap_headroom_bytes: int | None = None
    # Set when ``available_gb`` is the agent slice's headroom rather than the
    # host's (see AgentCeiling). Read only under pressure, so None on an ample
    # reading whatever binds.
    agent_ceiling: AgentCeiling | None = None
    # True when this process sees a child cgroup without the memory controller:
    # ``available_gb`` is then the host figure, not the container's headroom.
    memory_limit_out_of_view: bool = False
    # A limit on this gateway process alone (resource_status_gateway_cap): it is
    # reported and alerted on, never part of ``available_gb``.
    gateway_cap: GatewayCap | None = None
    # The configured GB line for limits outside the agent memory pool.
    configured_pressure_gb: float | None = None

    @property
    def _unscaled_pressure_gb(self) -> float:
        if self.configured_pressure_gb is None:
            return self.pressure_gb
        return self.configured_pressure_gb

    @property
    def gateway_cap_low(self) -> bool:
        """Whether the gateway's own cap is low under the configured GB line."""
        return self.gateway_cap is not None and self.gateway_cap.low(self._unscaled_pressure_gb)

    def _gateway_clause(self) -> str:
        return self.gateway_cap.clause() if self.gateway_cap and self.gateway_cap_low else ""

    @property
    def decision_posture(self) -> str:
        """The visible-memory classification used by existing admission decisions.

        Reporting turns an ample reading unknown when a container limit is out
        of view. Decisions keep classifying the host figure, so visibility adds
        no hold.
        """
        if self.memory_limit_out_of_view:
            return _classify(self.available_gb, self.pressure_gb, self.critical_gb)
        return self.posture

    @property
    def memory_subject(self) -> str:
        """What the memory figure measures: "Agent memory" or "Host memory"."""
        return "Agent memory" if self.agent_ceiling is not None else "Host memory"

    def memory_reading(self) -> str:
        """The free-memory figure as the advisories print it, naming its ceiling.

        A slice-bound figure is printed with the host's own figure beside it, so
        a reader comparing it with the dashboard's host gauge sees why they differ.
        """
        figure = f"~{self.available_gb:.1f} GB"
        if self.agent_ceiling is None:
            return f"{figure} free"
        return (
            f"{figure} left under the {gb_text(self.agent_ceiling.ceiling_gb)} GB agent memory "
            f"ceiling, ~{gb_text(self.agent_ceiling.host_available_gb)} GB free on the host"
        )

    @property
    def memory_pressure_held(self) -> bool:
        """True while the macOS kernel reports memory pressure of WARN or worse."""
        return pressure_level_held(self.memory_pressure_level)

    @property
    def under_pressure(self) -> bool:
        """True only for tight/critical: the figure-based half of the context line's gate.

        On macOS the kernel's pressure level decides the line's memory half instead,
        and a slice near its task ceiling raises the line too (:meth:`context_line`);
        neither moves this answer.
        """
        return self.posture in (POSTURE_TIGHT, POSTURE_CRITICAL)

    @property
    def slice_tasks_tight(self) -> bool:
        """True when the slice's task count sits in the tight band of its ceiling.

        Requires a real ceiling: a slice with no ``pids.max``, and a host where
        the ceiling cannot be read at all, have no wall to approach. An
        unreadable COUNT needs no branch of its own — it is ``-1``, which cannot
        reach a positive threshold — so the reading it cannot substantiate is
        refused by the comparison itself.

        Independent of ``posture``, which stays a memory-only scalar: a host can
        be tight on tasks and ample on memory, which is the case the memory
        figure cannot express.
        """
        if self.slice_tasks_limit <= 0:
            return False
        return self.slice_tasks >= _SLICE_TASKS_TIGHT_RATIO * self.slice_tasks_limit

    def slice_tasks_text(self) -> str:
        """The task reading both rendered surfaces print, so they cannot disagree.

        Empty when the count is unreadable, which is what keeps the figure out of
        the pull tool's report and off the advisory line on a host with no cgroup
        task ceiling. The diagnostics bundle is separate and carries the ``-1``
        sentinel instead, because a field reader needs the key present to tell
        "not measurable here" from a field this version does not serve.
        """
        if self.slice_tasks < 0:
            return ""
        if self.slice_tasks_limit == 0:
            text = f"{self.slice_tasks} tasks, no ceiling set"
        elif self.slice_tasks_limit < 0:
            text = f"{self.slice_tasks} tasks, ceiling unreadable"
        else:
            pct = round(100 * self.slice_tasks / self.slice_tasks_limit)
            text = f"{self.slice_tasks} of {self.slice_tasks_limit} tasks ({pct}%)"
        if self.slice_tasks_own >= 0:
            text += f", this instance {self.slice_tasks_own}"
        return text

    def _load_suffix(self) -> str:
        return f", load {self.load_per_cpu}/core" if self.load_per_cpu is not None else ""

    def context_line(
        self, *, remote: bool = False, workspace_memory: "tuple[int, int] | None" = None
    ) -> str:
        """The compact ``[RESOURCES]`` advisory injected on a pressured turn.

        ``remote`` is set for a session whose workspace is a remote session
        environment: the line then scopes the reading to the gateway machine and
        says the workspace is not measured, instead of advising lighter builds.
        ``workspace_memory`` (available, total bytes), when a recent reading of
        that remote machine exists, is reported too and judged on its own.

        Returns ``""`` when the line is disabled (``pressure_gb <= 0`` — the
        documented off switch), or when neither ceiling is near: memory is ample
        AND the slice's task count is outside its tight band, so callers can
        append unconditionally. Note this is the OFF switch for the injected line
        only; ``posture`` / ``summary_lines`` still report the true state for the
        pull tool. Kept short on purpose — it costs tokens every pressured turn.

        The task ceiling can raise the line by itself, because a host one fork
        from its ``pids.max`` is not observable in the memory figure at all. On
        macOS the kernel's pressure level decides the memory half, whatever the
        figure reads (:func:`~kiro_crew.resource_status_advice.kernel_pressure_line`);
        the figure decides only when that level cannot be read. Neither touches
        ``posture``, so nothing that gates on the posture tier changes with them.
        """
        if self.pressure_gb <= 0:
            return ""  # off switch: disables the line regardless of critical tier
        if remote:
            return self._remote_line(workspace_memory)
        if self.memory_pressure_level is not None or not self.under_pressure:
            line = kernel_pressure_line(self)
            line = line + self._tasks_clause() if line else self._tasks_only_line()
            gateway = self._gateway_clause()
            if gateway and not line:
                return "[RESOURCES]" + gateway
            return line + gateway
        reading = f"{self.memory_reading()}{self._load_suffix()}"
        suffix = self._tasks_clause() + self._gateway_clause()
        if self.posture == POSTURE_CRITICAL:
            return (
                f"[RESOURCES] {self.memory_subject} is CRITICALLY low ({reading}). "
                f"{CRITICAL_ADVICE}{suffix}"
            )
        return f"[RESOURCES] {self.memory_subject} is tight ({reading}). {TIGHT_ADVICE}{suffix}"

    def _remote_line(self, workspace_memory: "tuple[int, int] | None") -> str:
        """The line for a session whose workspace is a remote machine.

        Two machines, each judged on its own reading: the gateway (engine and
        subagents) and the workspace (builds, tests, shells). Build advice is
        given only when the WORKSPACE is tight, and sub-agent advice only when
        the gateway is; silent when both are clear.
        """
        ws_text, ws_tight = "", False
        if workspace_memory is not None:
            available, total = workspace_memory
            ws_gb = available / 1024**3
            ws_total_gb = total / 1024**3
            # Bound the configured GB line by the workspace's own size so a
            # small idle workspace does not read as tight.
            ws_tight = ws_gb <= min(self._unscaled_pressure_gb, ws_total_gb / 4)
            # One decimal below 10 GB, so a 512 MiB container is not "of 0 GB".
            total_text = f"{ws_total_gb:.0f}" if ws_total_gb >= 10 else f"{ws_total_gb:.1f}"
            ws_text = f"~{ws_gb:.1f} of {total_text} GB free"
        # The macOS kernel pressure level describes the gateway, like the figure.
        advised = advised_level(self)
        kernel = kernel_pressure_sentence(self)
        if advised is None and not kernel and not ws_tight:
            gateway = self._gateway_clause()
            if self.slice_tasks_tight:
                tasks_line = self._tasks_only_line().removeprefix("[RESOURCES] ")
                return "[RESOURCES] (gateway machine) " + tasks_line + gateway
            return "[RESOURCES]" + gateway if gateway else ""
        parts = []
        if advised is not None:
            level = "CRITICALLY low" if advised == POSTURE_CRITICAL else "tight"
            reading = "" if kernel else f" ({self.memory_reading()}{self._load_suffix()})"
            parts.append(
                f"The gateway machine (where this session's engine and subagents run) "
                f"is {level} on memory{reading}, so keep sub-agent waves small."
            )
        if kernel:
            parts.append(f"On the gateway machine, {kernel}")
        if ws_tight:
            parts.append(
                f"Your remote workspace machine is tight on memory ({ws_text}): before "
                "heavy work there, prefer targeted tests and serialize memory-heavy builds."
            )
        elif ws_text:
            parts.append(
                f"Your remote workspace machine is a separate machine with {ws_text}, "
                "so builds, tests and shells there are not limited by the gateway."
            )
        else:
            parts.append(
                "Your workspace is a separate remote machine this does not measure, so "
                "do not narrow builds, tests or shells there for it."
            )
        return (
            "[RESOURCES] "
            + " ".join(parts)
            + self._tasks_clause(name_gateway=True)
            + self._gateway_clause()
        )

    def _tasks_clause(self, *, name_gateway: bool = False) -> str:
        """Sentence appended to a memory advisory when tasks are ALSO near the cap.

        ``name_gateway`` names the machine when the advisory before it is about
        another one (a remote workspace), so the cgroup reading is not read as
        that machine's.
        """
        if not self.slice_tasks_tight:
            return ""
        where = "On the gateway machine, the agent slice" if name_gateway else "The agent slice"
        return (
            f" {where} is also near its task ceiling ({self.slice_tasks_text()}); "
            "past it every agent under that slice fails to fork at once, so close idle "
            "sessions rather than adding more."
        )

    def _tasks_only_line(self) -> str:
        """The advisory for a slice tight on tasks while memory is not the constraint.

        The memory half distinguishes a truly unreadable host figure from an
        ample host figure whose container limit is out of view. Neither is under
        pressure, but calling the measured host figure unreadable would hide the
        actual blind spot.
        """
        if not self.slice_tasks_tight:
            return ""
        if self.memory_limit_out_of_view:
            memory = "The container's memory limit cannot be read from this cgroup view"
        elif self.posture == POSTURE_UNKNOWN:
            memory = "Host memory is unreadable here"
        else:
            memory = "Host memory is fine"
        return (
            f"[RESOURCES] {memory}, but the agent slice is near its task ceiling "
            f"({self.slice_tasks_text()}). Past it every agent under that slice fails to "
            "fork at once. Avoid large parallel sub-agent waves, close idle sessions, and "
            "call the resource_status tool to re-check."
        )

    def summary_lines(self) -> list[str]:
        """Human/agent-readable multi-line report for the pull tool."""
        lines = ["Host resources (advisory — not an enforced limit):"]
        if self.memory_limit_out_of_view:
            figure = (
                f"{self.available_gb:.1f} GB on the host" if self.available_gb >= 0 else "unknown"
            )
            lines.append(
                f"  Available memory: {figure}; the container's memory limit cannot be read "
                "from this cgroup view"
            )
        elif self.available_gb < 0:
            lines.append("  Available memory: unknown (probe unavailable on this host)")
        else:
            lines.append(
                f"  Available memory: {self.available_gb:.1f} GB "
                f"(tight \u2264 {self.pressure_gb:g} GB, critical \u2264 {self.critical_gb:g} GB)"
            )
        wsl_note = wsl_memory_note()
        if wsl_note:
            lines.append(f"  {wsl_note}")
        ceiling = self.agent_ceiling
        if ceiling is not None:
            lines.append(
                f"  Measured against the agent memory ceiling ({gb_text(ceiling.ceiling_gb)} GB); "
                f"the host has {ceiling.host_available_gb:.1f} GB available"
            )
            if ceiling.shmem_notable:
                lines.append(f"  {ceiling.shmem_sentence()}")
        if self.gateway_cap is not None:
            lines.append(self.gateway_cap.summary_line(self._unscaled_pressure_gb))
        load = f"{self.load_per_cpu}/core" if self.load_per_cpu is not None else "unknown"
        lines.append(f"  CPU cores: {self.cpu_count}   1-min load: {load}")
        # Where the macOS level is read it decides the advice, not this figure.
        basis = " (by available memory only)" if self.memory_pressure_level is not None else ""
        lines.append(f"  Posture: {self.posture.upper()}{basis}")
        if self.memory_pressure_level is not None:
            # macOS only: omitted elsewhere, like the slice task line below.
            name = platform_compat.memory_pressure_name(self.memory_pressure_level)
            held = f" — {PRESSURE_QUEUE_NOTE}" if self.memory_pressure_held else ""
            lines.append(f"  Kernel memory pressure: {name}{held}")
        tasks = self.slice_tasks_text()
        if tasks:
            # Omitted, not reported as "unknown", where there is no cgroup task
            # ceiling to approach (macOS, Windows, no cgroup v2 delegation): an
            # unknown figure on those hosts is noise on every call.
            band = " — TIGHT" if self.slice_tasks_tight else ""
            lines.append(f"  Agent slice tasks: {tasks}{band}")
        lines.extend(adaptive_summary_lines())
        # The gateway loaded the gate's module to install it (``service_boot``). A tool
        # server never loads it, so it has no gate, and the resource_status tool reads
        # the gateway's from ``GET /api/spawn/adaptive``.
        request_limit = sys.modules.get("kiro_crew.agent_sdk.request_limit")
        if request_limit is not None:
            lines.extend(request_limit_summary_lines(request_limit.snapshot()))
        return lines


def wsl_memory_note() -> str:
    """The sentence saying whose memory the figures are on a WSL gateway, else ``""``.

    Every reading here comes from the Linux side, so Windows can be short of memory while
    they look ample. Nothing gates on this note. It is worded as a condition because
    ``is_wsl`` is true on WSL 1 too, which has no virtual machine.
    """
    from kiro_crew.sandbox_probe import is_wsl

    if not is_wsl():
        return ""
    return (
        "On WSL 2, memory figures are read inside the Linux virtual machine and do not show "
        "what Windows has free; in the Windows .wslconfig file, memory= caps that virtual "
        "machine and autoMemoryReclaim=gradual returns its unused cache."
    )


# ── Temp-directory headroom ───────────────────────────────────────────────────
# A test run or build that fills the temp directory fails with ENOSPC, and on a
# tmpfs ``/tmp`` the inodes usually run out first: every fake HOME a test run
# creates there rebuilds its own bytecode, uv and npm caches, tens of thousands
# of small files each, while the byte count still looks healthy. Both fractions
# are checked, plus an absolute inode floor, with the same thresholds as the
# doctor's Runtime tmpfs row so the two never disagree about one directory.
TEMP_FREE_PCT_WARN = 10.0
TEMP_FREE_INODES_FLOOR = 1000


@dataclass(frozen=True)
class TempHeadroom:
    """Free space and inodes of one temp root, as fractions and a count."""

    root: str
    free_space_pct: float
    free_inode_pct: float
    free_inodes: int
    # False on a filesystem that keeps no inode count; the two inode fields then
    # hold "not a constraint" placeholders and are never printed as a reading.
    counts_inodes: bool = True

    @property
    def low_space(self) -> bool:
        return self.free_space_pct < TEMP_FREE_PCT_WARN

    @property
    def low_inodes(self) -> bool:
        if not self.counts_inodes:
            return False
        return self.free_inode_pct < TEMP_FREE_PCT_WARN or self.free_inodes < TEMP_FREE_INODES_FLOOR

    @property
    def low(self) -> bool:
        return self.low_space or self.low_inodes

    def text(self) -> str:
        inodes = (
            f"{self.free_inode_pct:.0f}% inodes free ({self.free_inodes} inodes)"
            if self.counts_inodes
            else "no inode limit"
        )
        reading = f"{self.free_space_pct:.0f}% space free, {inodes}"
        if not self.low:
            return reading
        if self.low_space and self.low_inodes:
            what = "space and inodes"
        elif self.low_space:
            what = "space"
        else:
            what = "inodes"
        return f"LOW on {what}, {reading}"


def temp_roots() -> list[str]:
    """Temp roots this process uses, with duplicate filesystems listed once.

    ``tempfile.gettempdir()`` skips configured directories that are not
    writable, including a full one. The first existing ``TMPDIR``, ``TEMP`` or
    ``TMP`` directory is therefore included independently so its exhaustion is
    still reported. ``/tmp`` remains first on non-Windows systems because test
    homes and sockets can use it even when the configured root is elsewhere.
    """
    roots: list[str] = []
    seen: set[int] = set()
    candidates = [] if sys.platform == "win32" else ["/tmp"]
    for name in ("TMPDIR", "TEMP", "TMP"):
        configured = os.environ.get(name)
        if configured and os.path.isdir(configured):
            candidates.append(configured)
            break
    try:
        candidates.append(tempfile.gettempdir())
    except OSError:
        # gettempdir() raises when no candidate directory is writable.
        pass
    for root in candidates:
        try:
            dev = os.stat(root).st_dev
        except OSError:
            continue
        if dev in seen:
            continue
        seen.add(dev)
        roots.append(root)
    return roots


def temp_headroom(root: str) -> TempHeadroom | None:
    """Measure *root*, or ``None`` when it cannot be measured.

    A filesystem without inode accounting (``f_files == 0``: btrfs, some FUSE
    mounts) cannot run out of inodes, so it reads as fully free on that axis
    and never trips the absolute floor. A host without ``os.statvfs`` (native
    Windows) still measures free space through ``shutil.disk_usage`` and reads
    the same way, since NTFS keeps no inode limit to report.
    """
    statvfs = getattr(os, "statvfs", None)
    if statvfs is None:
        try:
            usage = shutil.disk_usage(root)
        except OSError:
            return None
        free_pct = 100.0 * usage.free / usage.total if usage.total else 100.0
        return TempHeadroom(root, free_pct, 100.0, TEMP_FREE_INODES_FLOOR, counts_inodes=False)
    try:
        st = statvfs(root)
    except OSError:
        return None
    free_blocks = st.f_bavail
    volume_free = platform_compat.macos_volume_available_bytes(root)
    if volume_free and st.f_frsize:
        free_blocks = min(st.f_blocks, max(free_blocks, volume_free // st.f_frsize))
    free_space_pct = 100.0 * free_blocks / st.f_blocks if st.f_blocks else 100.0
    if st.f_files:
        return TempHeadroom(
            root, free_space_pct, 100.0 * st.f_favail / st.f_files, int(st.f_favail)
        )
    # The doctor row compares these placeholders directly, so they must read as
    # unconstrained on both axes as well as being flagged as unmeasured.
    return TempHeadroom(root, free_space_pct, 100.0, TEMP_FREE_INODES_FLOOR, counts_inodes=False)


def temp_headroom_lines() -> list[str]:
    """The pull tool's temp-space block, plus a guidance line when one is low.

    Empty when no root can be measured, so an unreadable root prints nothing
    rather than an "unknown" line on every call. Under WSL the Windows drive
    behind the distro is listed too (:func:`wsl_host_drive_lines`).
    """
    readings = [r for r in (temp_headroom(root) for root in temp_roots()) if r is not None]
    drive = wsl_host_drive_lines()
    if not readings and not drive:
        return []
    lines = ["Temp space (advisory):"]
    lines.extend(f"  {r.root}: {r.text()}" for r in readings)
    lines.extend(drive[:1])
    low = [r.root for r in readings if r.low]
    if low:
        lines.append(
            f"\nGuidance: temp space is low on {', '.join(low)}. Writes there fail with "
            "ENOSPC once it fills. Do not start test runs or builds that put a HOME or "
            f"caches there; {_temp_alternative(low)}"
        )
    lines.extend(drive[1:])
    return lines


#: Where WSL mounts Windows drive C, which holds a WSL 2 distro's disk by default.
_WSL_HOST_DRIVE = "/mnt/c"
#: How long one ``resource_status`` call waits for that drive's reading. It is a
#: drvfs mount the Windows side serves, which can stop answering; main never read it.
_WSL_HOST_DRIVE_WAIT_SECS = 1.0
#: The drive read still running from an earlier call, with the box its reading lands
#: in: a later call waits on it again rather than starting another, and takes its
#: reading once it lands.
_wsl_drive_read: tuple[threading.Thread, list[TempHeadroom | None]] | None = None
_wsl_drive_read_lock = threading.Lock()


def _read_wsl_host_drive(box: list[TempHeadroom | None]) -> None:
    """Thread body: drive C's reading into *box*, or None when it is not a mount."""
    try:
        mounted = os.path.ismount(_WSL_HOST_DRIVE)
        box.append(temp_headroom(_WSL_HOST_DRIVE) if mounted else None)
    except Exception:  # a failed read is no reading, never a crash of the report
        box.append(None)


def _wsl_host_drive_reading() -> tuple[bool, TempHeadroom | None]:
    """``(answered, reading)`` for drive C, waiting at most the drive wait."""
    global _wsl_drive_read
    with _wsl_drive_read_lock:
        pending = _wsl_drive_read
        if pending is None:
            box: list[TempHeadroom | None] = []
            thread = threading.Thread(
                target=_read_wsl_host_drive, args=(box,), name="wsl-host-drive", daemon=True
            )
            try:
                thread.start()
            except RuntimeError:  # no thread to spare: report the drive as unread
                return False, None
            pending = _wsl_drive_read = (thread, box)
    thread, box = pending
    thread.join(_WSL_HOST_DRIVE_WAIT_SECS)
    if thread.is_alive():
        return False, None
    with _wsl_drive_read_lock:
        if _wsl_drive_read is pending:
            _wsl_drive_read = None
    return True, (box[0] if box else None)


def wsl_host_drive_lines() -> list[str]:
    """Under WSL, Windows drive C: its row, then guidance when it is low.

    A WSL 2 distro's disk is a sparse VHD that reports its 1 TB virtual size, so the
    guest roots read as free while the Windows drive that stores the VHD fills, and
    then every write inside the distro fails. Empty off WSL or when ``/mnt/c`` is
    not a mount. The read runs in its own thread and is waited on for at most
    :data:`_WSL_HOST_DRIVE_WAIT_SECS`, so a drive that stops answering gives a
    "not answering" row rather than holding the call. shortcut: reads drive C, where
    WSL stores a distro by default; read the VHD's drive through interop if distros
    on other drives need it.
    """
    from kiro_crew.sandbox_probe import is_wsl

    if not is_wsl():
        return []
    answered, reading = _wsl_host_drive_reading()
    if not answered:
        return [f"  {_WSL_HOST_DRIVE} (Windows drive C): not answering"]
    if reading is None:
        return []
    # Space only: NTFS keeps no inode limit, so an inode figure drvfs reports is not one.
    space = replace(reading, counts_inodes=False)
    lines = [f"  {_WSL_HOST_DRIVE} (Windows drive C): {space.text()}"]
    if reading.low_space:
        lines.append(
            "\nGuidance: Windows drive C is low. When this WSL distro's disk is stored "
            "there, as it is by default, every write inside the distro fails once the "
            "drive fills, so free space on drive C from Windows before test runs or builds."
        )
    return lines


def _temp_alternative(low_roots: list[str]) -> str:
    """Where to send the work instead, never a place on a device already low.

    ``$KIROCREW_SCRATCH`` is usually the same directory as ``$TMPDIR``, so it is
    named only when it sits on a device none of *low_roots* shares AND its own
    reading is not low.
    """
    scratch = os.environ.get("KIROCREW_SCRATCH", "")
    if scratch:
        try:
            scratch_dev = os.stat(scratch).st_dev
            low_devs = {os.stat(root).st_dev for root in low_roots}
        except OSError:
            scratch_dev, low_devs = None, set()
        if scratch_dev is not None and scratch_dev not in low_devs:
            reading = temp_headroom(scratch)
            if reading is not None and not reading.low:
                return "use $KIROCREW_SCRATCH instead."
    return "free space there or use a filesystem that is not low."


def adaptive_state() -> dict | None:
    """The adaptive concurrency controller's structured state, or ``None``.

    Read from the gateway-process registry in ``kiro_crew.adaptive.controller``
    (one controller per gateway). ``None`` means no controller is running in
    this process -- the CLI, a subagent process, a test -- and the caller
    omits the section. Never raises.
    """
    try:
        from kiro_crew.adaptive.controller import current_state

        return current_state()
    except Exception:  # pragma: no cover - defensive; the probe must never raise
        logger.debug("adaptive controller state unavailable", exc_info=True)
        return None


def adaptive_exec_cap() -> int:
    """The execution cap IN FORCE in this process, or ``0`` when unknown.

    The number a caller sizing a fan-out needs: ``agent.max_subagents`` is a
    ceiling the adaptive controller may have cut after admitted work kept
    failing. The same registry read as :func:`adaptive_state` -- a dict lookup,
    no request -- so it is safe on every session-assembly path; outside the
    gateway it is 0 and the caller falls back to the configured ceiling,
    LABELLED as one. A disabled controller leaves the user's max as the cap in
    force, so that is what it reports; a cap of 0 (which the controller no
    longer produces) reads as unknown, because "up to 0" is no fan-out guidance
    at all.
    """
    state = adaptive_state()
    if not state:
        return 0
    key = "effective_exec_cap" if state.get("enabled", True) else "exec_ceiling"
    cap = state.get(key)
    return cap if isinstance(cap, int) and cap > 0 else 0


def adaptive_summary_lines(state: dict | None = None) -> list[str]:
    """Effective caps and controller state, for the ``resource_status`` tool.

    Empty when no controller runs here. Otherwise: the live execution cap
    against the user's ceiling, the spawn-gate capacity and whether the gate is
    paused or probing, and the last decision's action and reason -- what the
    dashboard's resources popover and ``kirocrew doctor`` show as "effective
    concurrency vs user max and the current pressure reason". When the state
    carries ``recent_decisions``, the last five cap changes follow, newest
    last, so a low cap can be traced to the samples that cut it.
    """
    if state is None:
        state = adaptive_state()
    if not state:
        return []
    lines = ["Adaptive concurrency (enforced beneath the user cap):"]
    if not state.get("enabled", True):
        lines.append(
            f"  Disabled (agent.adaptive_concurrency=false); execution cap = user max "
            f"{state.get('exec_ceiling')}"
        )
        return lines
    mode = state.get("mode", "aimd")
    exec_cap = state.get("effective_exec_cap")
    ceiling = state.get("exec_ceiling")
    gate_cap = state.get("spawn_gate_capacity")
    gate_ceiling = state.get("gate_ceiling")
    status = "paused" if state.get("paused") else "active"
    if state.get("probing"):
        status = "probing"
    # The pause is the spawn gate's: the execution cap is never paused.
    lines.append(
        f"  Mode: {mode}   Execution cap: {exec_cap}/{ceiling}   "
        f"MCP spawn gate: {gate_cap}/{gate_ceiling} ({status})"
    )
    # The growth regime: without it "4/64" reads as an unexplained throttle.
    # The cap climbs toward the user's ceiling on clean samples; a low one is
    # earned headroom not yet spent, never a static host prediction.
    if state.get("enabled", True) and "slow_start" in state:
        growth = "slow start (x2/window)" if state.get("slow_start") else "+1 per window"
        lines.append(f"  Growth toward ceiling: {growth}")
    # The last cut behind a cap below the ceiling: it outlives both the last
    # decision (usually a hold) and the five-entry history below. Named as the
    # LAST cut, not as the cause: a cap recovered to its fresh-start value is
    # still below the ceiling, and the cut is then history, not the bound.
    cut = state.get("last_cut")
    if isinstance(cut, dict) and isinstance(exec_cap, int) and isinstance(ceiling, int):
        if exec_cap < ceiling:
            age = cut.get("age_secs")
            age_text = f" {age:.0f}s ago" if isinstance(age, (int, float)) else ""
            cut_signals = ",".join(cut.get("signals") or []) or "none"
            lines.append(
                f"  Last pressure cut: {cut.get('action')}{age_text} ({cut.get('reason')}); "
                f"signals: {cut_signals}"
            )
    last = state.get("last") or {}
    if last:
        signals = ",".join(last.get("signals") or []) or "none"
        lines.append(
            f"  Last decision: {last.get('action')} ({last.get('reason')}); signals: {signals}"
        )
        throttled = last.get("throttled_providers") or []
        if throttled:
            lines.append(
                f"  Provider throttling (scoped, not a host signal): {', '.join(throttled)}"
            )
    lines.extend(_health_lines(state.get("health"), state.get("last_sample")))
    recent = state.get("recent_decisions")
    if isinstance(recent, list) and recent:
        lines.append("  Recent cap changes (newest last):")
        for entry in recent[-5:]:
            lag = entry.get("loop_lag_ms")
            lag_text = "-" if lag is None else f"{lag}"
            at = entry.get("at")
            # The same ``%H:%M:%S`` local-time stamp gateway.log carries, so
            # the line can be matched against the log without conversion.
            at_text = (
                time.strftime("%H:%M:%S", time.localtime(at))
                if isinstance(at, (int, float))
                else "--:--:--"
            )
            lines.append(
                f"    {at_text} {entry.get('action')} -> exec {entry.get('exec_cap')} "
                f"gate {entry.get('gate_cap')} lag {lag_text}ms ({entry.get('reason')})"
            )
    counts = state.get("counts") or {}
    if counts:
        lines.append("  Decisions: " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    return lines


def _throttle_lines(state: dict) -> list[str]:
    """How many throttles the gate has seen, which it counts with its switch off too."""
    total = state.get("throttles_total", 0)
    if not total:
        return []
    age = state.get("last_throttle_age_secs")
    last = "" if age is None else f"; the last {age} s ago"
    return [f"  Throttles: {total} since start{last}"]


def request_limit_summary_lines(state: dict | None) -> list[str]:
    """The Kiro request limit gate's ``resource_status`` lines for one snapshot.

    *state* is ``acp.request_limit_gate.snapshot()`` in the gateway, or the
    ``request_limit`` field of ``GET /api/spawn/adaptive`` in a tool server, which has
    no gate of its own. None gives no lines.
    """
    if not state:
        return []
    head = "Kiro request limit (one gate for every Kiro prompt in the gateway):"
    if not state.get("enabled", True):
        off = "  Off (agent.request_limit_gate=false): every prompt is sent at once"
        return [head, off, *_throttle_lines(state)]
    waiting = state.get("waiting") or {}
    queued = sum(int(v) for v in waiting.values() if isinstance(v, int))
    in_flight = state.get("in_flight", 0)
    if state.get("state") == "cooling":
        now = (
            f"  Cooling for {state.get('cool_remaining_secs', 0):.0f} s after a throttle; "
            f"then a soft cap of {state.get('limit')} prompts in flight"
        )
    elif state.get("state") == "capped":
        now = (
            f"  Soft cap of {state.get('limit')} prompts in flight, learned from throttles. "
            "Typed turns and long-held prompts can go over it"
        )
    else:
        now = "  Open: no throttle seen recently, nothing is held"
    lines = [head, now, f"  In flight: {in_flight}   waiting: {queued}"]
    if queued:
        lines[-1] += (
            f" (typed {waiting.get('interactive', 0)}, other {waiting.get('normal', 0)}, "
            f"sub-agents {waiting.get('background', 0)})"
        )
    return lines + _throttle_lines(state)


def _health_reading(value: object, digits: int | None = None) -> str:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or value < 0:
        return "-"
    return f"{value:.{digits}f}" if digits is not None else f"{value}"


def _health_lines(health: object, last_sample: object) -> list[str]:
    if not isinstance(health, dict):
        return []
    sample = last_sample if isinstance(last_sample, dict) else {}
    age = health.get("age_secs")
    age_text = f"{age:.0f}s old" if isinstance(age, (int, float)) else "age unknown"
    if health.get("stale"):
        limit = health.get("max_age_secs")
        limit_text = f", limit {limit:.0f}s" if isinstance(limit, (int, float)) else ""
        return [f"  Health (advisory): sample stale ({age_text}{limit_text}); readings withheld"]
    readings = (
        f"sessions {_health_reading(sample.get('active_sessions'))}   "
        f"cron queue {_health_reading(sample.get('cron_queue_depth'))}   "
        f"cpu/core {_health_reading(sample.get('cpu_pressure'), 2)}   "
        f"loop lag {_health_reading(sample.get('loop_lag_ms'), 0)}ms"
    )
    signals = ",".join(health.get("signals") or []) or "none"
    suspected = [
        name
        for flag, name in (
            (health.get("cron_collision_suspected"), "cron collision"),
            (health.get("renderer_suspected"), "renderer"),
        )
        if flag
    ]
    return [
        f"  Health (advisory, sample {age_text}): {readings}",
        f"  Health signals: {signals}; suspected: {', '.join(suspected) or 'none'}",
    ]


def _gb_setting(agent: object, name: str, default: float) -> float:
    try:
        value = float(getattr(agent, name, default))
    except (TypeError, ValueError):
        return default
    return value if math.isfinite(value) else default


def _pct_setting(agent: object, name: str, default: int) -> int:
    try:
        return min(_MAX_PCT, max(0, int(getattr(agent, name, default))))
    except (TypeError, ValueError):
        return default


def _memory_line(gb: float, default_gb: float, pct: int, total_gb: float) -> float:
    """One memory line: *gb* exactly, unless it is the shipped default and a percentage applies."""
    if gb <= 0 or gb != default_gb or pct <= 0 or total_gb <= 0:
        return gb
    return max(gb, pct / 100 * total_gb)


def resolve_memory_lines(cfg: object | None, total_gb: float | None = None) -> tuple[float, float]:
    """Return the (tight, critical) memory lines in GB, critical NOT clamped to tight.

    Per line: ``0`` stays off; a GB value other than its shipped default
    (4.0 / 2.0) is a hand-set figure, used exactly; the shipped default is a
    floor, raised to ``*_pct`` percent of the memory agents can use
    (*total_gb*, read with :func:`_read_agent_total_gb` when omitted) when that
    is higher. ``*_pct: 0`` or an unreadable total (``<= 0``) leaves the floor.

    Equality with the default stands for "not set by hand" because the config
    file is written as a full copy of every setting: key presence cannot tell
    the two apart. A user who means exactly the default pins it with
    ``*_pct: 0``.

    The adaptive spawn gate and the container-limit warning read this raw form;
    :func:`_resolve_thresholds` adds the clamp the posture needs.
    """
    agent = getattr(cfg, "agent", None)
    pressure = _gb_setting(agent, "resource_pressure_gb", _DEFAULT_PRESSURE_GB)
    critical = _gb_setting(agent, "resource_critical_gb", _DEFAULT_CRITICAL_GB)
    pressure_pct = _pct_setting(agent, "resource_pressure_pct", _DEFAULT_PRESSURE_PCT)
    critical_pct = _pct_setting(agent, "resource_critical_pct", _DEFAULT_CRITICAL_PCT)
    scales = (pressure == _DEFAULT_PRESSURE_GB and pressure_pct > 0) or (
        critical == _DEFAULT_CRITICAL_GB and critical_pct > 0
    )
    if total_gb is None:
        total_gb = _read_agent_total_gb() if scales else -1.0
    return (
        _memory_line(pressure, _DEFAULT_PRESSURE_GB, pressure_pct, total_gb),
        _memory_line(critical, _DEFAULT_CRITICAL_GB, critical_pct, total_gb),
    )


def _resolve_thresholds(cfg: object | None, total_gb: float | None = None) -> tuple[float, float]:
    """Return (pressure_gb, critical_gb): :func:`resolve_memory_lines`, critical clamped."""
    pressure, critical = resolve_memory_lines(cfg, total_gb)
    # Invariant: critical must not exceed pressure. `_classify` tests critical
    # first, so an inverted config (e.g. critical=8, pressure=4) would make the
    # `tight` tier unreachable and report CRITICAL at high free memory. Clamp
    # rather than reject so a misconfig degrades sensibly. Only meaningful when
    # pressure is enabled (pressure<=0 disables the line anyway).
    if pressure > 0 and critical > pressure:
        critical = pressure
    return pressure, critical


def _classify(available_gb: float, pressure_gb: float, critical_gb: float) -> str:
    """Map available memory + thresholds to a posture bucket.

    A threshold of ``0`` disables its bucket: with ``pressure_gb == 0`` no
    positive memory reading can ever be ``<=`` it, so the posture is always
    ``ample`` and the context line never injects (the documented off switch).
    An unreadable probe (``available_gb < 0``) is ``unknown`` → fail-open.
    """
    if available_gb < 0:
        return POSTURE_UNKNOWN
    if critical_gb > 0 and available_gb <= critical_gb:
        return POSTURE_CRITICAL
    if pressure_gb > 0 and available_gb <= pressure_gb:
        return POSTURE_TIGHT
    return POSTURE_AMPLE


#: What a blocked reading means, on the summary line. Scoped to local top-level
#: starts: a running subagent's shared nested start skips its own start charge,
#: and a remote session's children owe no floor at all.
_BLOCKED_NOTE = "new top-level subagents wait in the queue"


@dataclass(frozen=True)
class SpawnFloorReading:
    """The subagent spawn floor checked against the gate's own memory figure.

    The posture reads the reclaimable sum (``_available_memory_gb``) against
    ``resource_pressure_gb``; the spawn gate reads its own, stricter figure
    (``check_memory_available``) against ``agent.spawn_min_memory_gb`` plus the
    price of the start (``subagent_manager/admission/gate.py``). The two can
    disagree, so a posture of AMPLE does not say a subagent can start. This
    reading says it with the gate's own figure and prices.

    The bar assumes nothing is warming and the cheapest start: the live reserve
    for starts still warming lives in the gateway's manager, so it is a lower
    bound.
    """

    floor_gb: float  # agent.spawn_min_memory_gb; <= 0 disables the gate
    available_gb: float  # the gate's figure; -1.0 when unmeasurable (gate fails open)
    min_start_gb: float  # floor plus the lowest price a top-level start can carry
    unknown_note: str = ""  # set when the gate defers on a figure it cannot read
    remote: bool = False  # the caller's workspace is remote: its children owe no floor
    # The gate keeps using the host figure, but the report names the unreadable limit.
    memory_limit_out_of_view: bool = False

    @property
    def enabled(self) -> bool:
        return self.floor_gb > 0

    @property
    def blocked(self) -> bool:
        """True when no local top-level subagent start can be admitted right now."""
        if not self.enabled or self.remote:
            return False
        if self.unknown_note:
            return True
        return 0 <= self.available_gb < self.min_start_gb

    def summary_line(self) -> str:
        """The pull tool's line for the floor, stated against the gate's figure."""
        if not self.enabled:
            return "  Subagent spawn floor: off (agent.spawn_min_memory_gb is 0)"
        head = f"  Subagent spawn floor: {self.floor_gb:g} GB must stay free after a start"
        if self.remote:
            return (
                f"{head}; not applied to this session's subagents, whose workspace is "
                "remote (only their engines start here)"
            )
        if self.unknown_note:
            return f"{head}; {self.unknown_note} — BLOCKED: {_BLOCKED_NOTE}"
        if self.available_gb < 0:
            if self.memory_limit_out_of_view:
                return (
                    f"{head}; the container's memory limit cannot be read from this cgroup "
                    "view, and host memory is unreadable, so starts are not held"
                )
            return f"{head}; the gate's memory figure is unreadable here, so starts are not held"
        figure, bar = self._figure_and_bar_text()
        if self.memory_limit_out_of_view:
            line = (
                f"{head}; the container's memory limit cannot be read from this cgroup view; "
                f"the gate uses {figure} GB of host memory, and a top-level start needs at least "
                f"{bar} GB (more for a dedicated one or while other starts are warming)"
            )
        else:
            line = (
                f"{head}; the gate reads {figure} GB, a top-level start needs at least "
                f"{bar} GB (more for a dedicated one or while other "
                "starts are warming)"
            )
        if self.blocked:
            return line + f" — BLOCKED: {_BLOCKED_NOTE}"
        return line

    def blocked_sentence(self) -> str:
        """One sentence saying spawning is blocked and why, or ``""``."""
        if not self.blocked:
            return ""
        if self.unknown_note:
            return (
                f"new top-level subagents cannot start now ({self.unknown_note}); "
                "they wait in the queue"
            )
        figure, bar = self._figure_and_bar_text()
        return (
            f"new top-level subagents cannot start now — the gate reads "
            f"{figure} GB and one needs at least {bar} GB; "
            "they wait in the queue until memory frees"
        )

    def _figure_and_bar_text(self) -> tuple[str, str]:
        """The gate figure and the start bar at two decimals, ordered as the gate compares them.

        Rounding both to nearest can print a held figure equal to or above its bar,
        so a blocked reading rounds the figure down and the bar up.
        """
        if not self.blocked:
            return f"{self.available_gb:.2f}", f"{self.min_start_gb:.2f}"
        cents_figure = math.floor(round(self.available_gb * 100, 6))
        cents_bar = math.ceil(round(self.min_start_gb * 100, 6))
        if cents_figure >= cents_bar:
            cents_figure = cents_bar - 1
        return f"{cents_figure / 100:.2f}", f"{cents_bar / 100:.2f}"


def _read_spawn_floor_figure(min_gb: float) -> tuple[float, str]:
    """The spawn gate's own memory figure (GB, -1 unmeasurable) and its cause."""
    from kiro_crew.subagent_standalone import check_memory_available, pop_memory_check_cause

    pop_memory_check_cause()  # drop a cause left by any earlier reading
    _ok, avail = check_memory_available(min_gb=min_gb)
    return avail, pop_memory_check_cause()


def _read_learned_settled() -> dict[str, float] | None:
    """The learned settled figures the gate prices dedicated starts from, or
    ``None`` when the cost log cannot be read whole. Same read as the manager's."""
    try:
        from kiro_crew.subagent_cost import SETTLED_SAMPLE_MAX_AGE_SECS, read_learned_costs_checked

        costs, complete = read_learned_costs_checked(
            "settled_gb",
            dedicated_only=True,
            max_age_secs=SETTLED_SAMPLE_MAX_AGE_SECS,
        )
        # A partial read can miss a figure the manager still holds from an
        # earlier read, so only a complete one may raise the bar.
        if not complete:
            return None
        return dict(costs or {})
    except Exception:
        logger.debug("learned settled figures unreadable", exc_info=True)
        return None


def _cheapest_dedicated_price_gb(cost_gb: float) -> float:
    """The lowest price the gate gives a local dedicated start of any bucket.

    A bucket with no learned figure is priced at ``_UNLEARNED_DEDICATED_START_GB``
    at least; a learned one at its figure. When the figures cannot be read, the
    bare ``cost_gb`` is the only bound known, so it is used.
    """
    from kiro_crew.subagent_standalone import _dedicated_start_price_gb, remote_cost_bucket_suffix

    settled = _read_learned_settled()
    if settled is None:
        return cost_gb
    remote = remote_cost_bucket_suffix()
    local = [b for b in settled if not b.endswith(remote)]
    # The empty-string key is never written (it normalizes to the default
    # agent), so it stands for a bucket with nothing learned.
    unlearned = _dedicated_start_price_gb(cost_gb, {}, "")
    return min([unlearned] + [_dedicated_start_price_gb(cost_gb, settled, b) for b in local])


def spawn_floor_reading(cfg: object | None = None, *, remote: bool = False) -> SpawnFloorReading:
    """Check ``agent.spawn_min_memory_gb`` against the gate's figure. Never raises.

    The prices are the gate's helpers (``start_pricing``): the cheapest
    top-level start is a shared one at the lowest dedicated price the gate gives
    any local bucket (:func:`_cheapest_dedicated_price_gb`). *remote* is set when the calling session's workspace
    is remote: the gate prices that session's children without the floor, so no
    reading is taken and nothing is reported as blocked. A failure reads as a
    disabled floor, so the tool says nothing it did not measure.
    """
    try:
        from kiro_crew.subagent_standalone import (
            _shared_start_price_gb,
            _spawn_memory_floor_and_cost,
            memory_cause_cgroup_usage_unreadable,
        )

        agent_cfg = getattr(cfg if cfg is not None else _load_config(), "agent", None)
        floor_gb, cost_gb = _spawn_memory_floor_and_cost(agent_cfg)
        if floor_gb <= 0 or remote:
            return SpawnFloorReading(floor_gb, -1.0, floor_gb, remote=remote)
        min_start = floor_gb + _shared_start_price_gb(_cheapest_dedicated_price_gb(cost_gb))
        avail, cause = _read_spawn_floor_figure(min_start)
        note = (
            "memory headroom unknown: a cgroup memory limit is set but its usage is unreadable"
            if cause == memory_cause_cgroup_usage_unreadable()
            else ""
        )
        return SpawnFloorReading(
            floor_gb,
            avail,
            min_start,
            note,
            memory_limit_out_of_view=_memory_limit_out_of_view(),
        )
    except Exception:  # pragma: no cover - defensive; the probe must never raise
        logger.debug("spawn floor reading failed", exc_info=True)
        return SpawnFloorReading(0.0, -1.0, 0.0)


def _load_config() -> object | None:
    """The ``KiroCrewConfig`` every threshold reader here resolves against.

    Every turn probes, so the object comes from ``config.load_memo`` while the
    config files are unchanged; it is shared across calls and only read. Returns
    ``None`` on any failure so the caller falls back to the shipped defaults.
    """
    try:
        from kiro_crew.config import load_memo

        return load_memo.memoized("resource_status.config", KiroCrewConfig.load, lambda c: c)
    except Exception:  # pragma: no cover - defensive
        return None


def probe(cfg: object | None = None) -> ResourceStatus:
    """Take an advisory resource snapshot.

    *cfg* is an optional pre-loaded ``KiroCrewConfig``; when omitted it is
    loaded (the loader is fingerprint-cached, so this is cheap). An ample host
    reading becomes ``unknown`` when a container limit sits above the visible
    cgroup; tight and critical readings stay visible, and the host figure remains
    available to existing decisions. Never raises — on any failure it returns an
    ``unknown`` posture so callers stay silent.
    """
    if cfg is None:
        cfg = _load_config()
    pressure_gb, critical_gb = _resolve_thresholds(cfg)
    configured_pressure_gb, _ = resolve_memory_lines(cfg, -1.0)
    available_gb = _read_posture_available_gb(pressure_gb, critical_gb)
    cpu_count = os.cpu_count() or 1
    load_per_cpu = _read_load_per_cpu(cpu_count)
    decision_posture = _classify(available_gb, pressure_gb, critical_gb)
    memory_limit_out_of_view = _memory_limit_out_of_view()
    posture = (
        POSTURE_UNKNOWN
        if memory_limit_out_of_view and decision_posture == POSTURE_AMPLE
        else decision_posture
    )
    slice_tasks, slice_tasks_limit, slice_tasks_own = _read_agent_slice_tasks()
    pressure_level = read_memory_pressure_level()
    # Kept in the snapshot, so its ``statvfs`` runs with the probe's other reads and
    # one snapshot gives the pill, the line and the notes one level.
    swap_headroom = (
        platform_compat.macos_swap_headroom_bytes()
        if pressure_level == platform_compat.MEMORY_PRESSURE_CRITICAL
        else None
    )
    # Only a pressured reading is worded, so only a pressured probe pays for the
    # attribution reads.
    agent_ceiling = _read_agent_ceiling() if posture in (POSTURE_TIGHT, POSTURE_CRITICAL) else None
    return ResourceStatus(
        available_gb=available_gb,
        cpu_count=cpu_count,
        load_per_cpu=load_per_cpu,
        posture=posture,
        pressure_gb=pressure_gb,
        critical_gb=critical_gb,
        slice_tasks=slice_tasks,
        slice_tasks_limit=slice_tasks_limit,
        slice_tasks_own=slice_tasks_own,
        memory_pressure_level=pressure_level,
        swap_headroom_bytes=swap_headroom,
        agent_ceiling=agent_ceiling,
        memory_limit_out_of_view=memory_limit_out_of_view,
        gateway_cap=_read_gateway_cap(configured_pressure_gb),
        configured_pressure_gb=configured_pressure_gb,
    )


# ── pytest-xdist auto-worker cap ─────────────────────────────────────────────
#
# The one place resource awareness SHAPES agent work instead of only advising
# on it. pytest-xdist resolves ``-n auto`` / ``-n logical`` to the CPU count,
# ignoring memory entirely — on a many-core host each worker's interpreter +
# fixtures cost ~1 GB, so one full-suite run claims 12-16 GB and two concurrent
# agent runs can exhaust an unswapped host. xdist honors the
# ``PYTEST_XDIST_AUTO_NUM_WORKERS`` environment variable when resolving *auto*
# (https://pytest-xdist.readthedocs.io/en/stable/distribution.html), so seeding
# it into every agent child env caps ONLY auto resolution: explicit ``-n N``,
# non-xdist runs, and venvs without xdist are untouched.

#: Env var pytest-xdist consults when resolving ``-n auto`` / ``-n logical``.
XDIST_AUTO_ENV = "PYTEST_XDIST_AUTO_NUM_WORKERS"

#: Platform-aware assumed steady-state memory of one xdist worker (GB). A
#: Linux worker running a long suite was measured at ~4.5 GB anonymous RSS (a
#: host OOM's process table), a macOS one at 14.9-16.1 GB, so no single fixed
#: number is correct for every host. macOS is sized to that footprint;
#: Linux/Windows to the measured Linux worker plus headroom. Deliberately
#: a constant, not a config key -- ``xdist_auto_cap`` is the single operator
#: knob. Sized identically to the local ``-n auto`` budget (``xdist_budget``)
#: so the two never disagree.
_MACOS_XDIST_PER_WORKER_GB = 16.0
_DEFAULT_XDIST_PER_WORKER_GB = 5.0


def _resolve_xdist_per_worker_gb() -> float:
    """Per-worker reservation (GB): the platform-aware built-in.

    Sized identically to :func:`xdist_budget._gib_per_worker`
    so the local ``-n auto`` hook and this agent-spawn cap size a worker
    identically.
    """
    return _MACOS_XDIST_PER_WORKER_GB if sys.platform == "darwin" else _DEFAULT_XDIST_PER_WORKER_GB


#: Fraction of *currently available* memory one test run may claim. Half, so
#: two concurrent agent sessions sizing themselves at the same instant cannot
#: jointly commit more than what was free.
_XDIST_MEMORY_SHARE = 0.5


def compute_xdist_auto_workers(
    available_gb: float,
    cpu_count: int,
    *,
    per_worker_gb: float | None = None,
    share: float = _XDIST_MEMORY_SHARE,
) -> int:
    """Memory-aware worker count for ``-n auto``: never more than the CPUs,
    never more than ``available_gb * share / per_worker_gb``, never below 1.

    ``per_worker_gb`` defaults to the platform-aware, config-overridable
    reservation (see :func:`_resolve_xdist_per_worker_gb`); pass an explicit
    value only in tests. The floor of 1 keeps a low-memory host running the
    suite serially rather than failing the run; the CPU ceiling means this can
    only tighten xdist's own default, never exceed it.
    """
    if per_worker_gb is None or per_worker_gb <= 0:
        per_worker_gb = _resolve_xdist_per_worker_gb()
    cpus = max(1, cpu_count)
    by_memory = int(max(0.0, available_gb) * share / per_worker_gb)
    return max(1, min(cpus, by_memory))


def _xdist_cap_config() -> int:
    """Resolve ``resource_limits.xdist_auto_cap`` from the raw config.

    Semantics: ``-1`` (default) = auto-compute from available memory;
    ``0`` = disabled, inject nothing (passthrough to xdist's own default);
    ``N > 0`` = fixed cap. Junk values fall back to the default. Reads the
    shared ``resource_limits`` block through ``ResourceLimitsConfig.from_raw``,
    the single validated parse site every other consumer of that block also
    goes through; the import is function-level to avoid an import cycle through
    the config loader.
    """
    try:
        from kiro_crew.config.loader import (
            ResourceLimitsConfig,
            _raw_config,
            config_local_path,
            read_merged_config_files,
        )
        from kiro_crew.config.resolution import _deep_merge

        # config.local.json merged over config.json, as the loader reads them.
        merged = _deep_merge(_raw_config(), read_merged_config_files(config_local_path()))
        rl = ResourceLimitsConfig.from_raw(merged.get("resource_limits"))
        if rl.xdist_auto_cap is not None:
            return rl.xdist_auto_cap
    except Exception:  # pragma: no cover - defensive; config must never break a spawn
        logger.debug("xdist auto cap: config unavailable, using default", exc_info=True)
    return -1


def inject_xdist_auto_cap(env: MutableMapping[str, str]) -> None:
    """Seed ``PYTEST_XDIST_AUTO_NUM_WORKERS`` into an agent child environment.

    Called at the agent spawn boundary (``acp/client.py`` / ``acp/runtime.py``)
    after the child env has been assembled. Only affects how pytest-xdist
    resolves ``-n auto`` — see the section comment above. Never overrides a
    value already present (operator/user wins), never raises, and injects
    nothing when disabled via config or when the memory probe is unavailable.
    """
    if env.get(XDIST_AUTO_ENV):
        return  # already set by the operator/user — respect it
    cap = _xdist_cap_config()
    if cap == 0:
        return  # disabled: leave xdist's own auto resolution untouched
    if cap > 0:
        env[XDIST_AUTO_ENV] = str(cap)
        return
    available_gb = _read_available_gb()
    if available_gb < 0:
        return  # probe unavailable — fail open to xdist's default
    env[XDIST_AUTO_ENV] = str(compute_xdist_auto_workers(available_gb, _agent_cpus()))


def _agent_cpus() -> int:
    """CPUs an agent child may use: the affinity count capped by a container's quota.

    Only the quota on the cgroup namespace root counts: a container's limit binds
    every process in it, while a quota on the gateway's own unit does not reach a
    child the agents slice holds.
    """
    from kiro_crew.session_start_sizing import quota_capped_cpus

    return quota_capped_cpus(affinity_cpu_count(), namespace_root=True) or 1


@dataclass(frozen=True)
class AdmissionDecision:
    """Typed verdict from :func:`admission_check`.

    ``reason`` is a caller-embeddable, human-readable explanation — non-empty
    exactly when ``admitted`` is False, so refusal surfaces (spawn errors, cron
    deferral logs) can relay it verbatim.
    """

    admitted: bool
    posture: str  # POSTURE_* observed at decision time
    available_gb: float  # -1.0 when the memory probe is unavailable
    reason: str = ""


def _gate_enabled(cfg: object | None) -> bool:
    """Whether the admission gate is switched on (``agent.admission_gate``)."""
    agent = getattr(cfg, "agent", None)
    enabled = getattr(agent, "admission_gate", True)
    return enabled if isinstance(enabled, bool) else True


def admission_check(cfg: object | None = None) -> AdmissionDecision:
    """Decide whether new *background* work may start right now.

    The single enforcement point layered on the advisory posture tier: a
    CRITICAL decision posture refuses; every other posture admits. When a
    container limit is out of view, an ample reading reports ``unknown`` while
    the decision posture still classifies the visible host figure, so reporting
    visibility neither adds nor removes a hold. Callers on the gated paths
    (scheduled cron firings, task-runner steps, background helper turns) consult
    this once per admission decision; it reuses the same cheap :func:`probe` the
    advisory surfaces use (fingerprint-cached config, one memory read, and a
    handful of single-value cgroup reads for the slice's task figure) and never
    scans processes. The task figure is reported, not gated: no task count can
    refuse work here.

    Fail-open by construction: an unreadable memory figure classifies as
    ``unknown`` (admitted), a disabled gate (``agent.admission_gate: false``)
    always admits, and any unexpected error admits — the gate must never be
    the thing that strands the scheduler. *cfg* is an optional pre-loaded
    ``KiroCrewConfig``; never raises.
    """
    try:
        if cfg is None:
            try:
                cfg = KiroCrewConfig.load()
            except Exception:  # pragma: no cover - defensive
                # Fail-open, not fall-back: probing with default thresholds
                # (and the gate's default-on) could DEFER work because the
                # config was unreadable — the documented contract is that
                # only a genuine critical posture refuses.
                return AdmissionDecision(admitted=True, posture=POSTURE_UNKNOWN, available_gb=-1.0)
        status = probe(cfg)
        decision_posture = status.decision_posture
        if not _gate_enabled(cfg):
            return AdmissionDecision(
                admitted=True, posture=decision_posture, available_gb=status.available_gb
            )
        if decision_posture == POSTURE_CRITICAL:
            return AdmissionDecision(
                admitted=False,
                posture=decision_posture,
                available_gb=status.available_gb,
                reason=(
                    f"{status.memory_subject.lower()} is critical ({status.memory_reading()}, "
                    f"critical \u2264 {status.critical_gb:g} GB) — retry when memory frees"
                ),
            )
        return AdmissionDecision(
            admitted=True, posture=decision_posture, available_gb=status.available_gb
        )
    except Exception:
        logger.debug("admission check failed — admitting (fail-open)", exc_info=True)
        return AdmissionDecision(admitted=True, posture=POSTURE_UNKNOWN, available_gb=-1.0)


# Pre-warmed (eager spawn) session population, derived from host memory.
#
# Each speculative session is one full kiro-cli process plus its own MCP
# servers, held live and unclaimed until a real turn arrives or the idle
# sweep / prefetch TTL fires. The allowance is the per-host answer to "how
# many of those may sit idle": none when the host is already in the critical
# band, one in the tight band, and the historical fixed cap of three above
# it. The bands ARE the advisory posture: the allowance is keyed by the
# bucket ``_classify`` returns for the same reading and the same
# ``_resolve_thresholds(cfg)`` result the ``[RESOURCES]`` line uses, so a
# host tuned via ``agent.resource_pressure_gb`` / ``agent.resource_critical_gb``
# gets a matching allowance, and the pre-warm population shrinks in step with
# the posture rather than on a second, disagreeing scale. ``unknown`` (an
# unreadable probe) keeps the fixed cap: a host the probe cannot measure is
# never made worse by it.
#
# SESSION = PROCESS is a premise here, not an accident of wording. It holds
# today because every pre-warm spawns its own runtime. Where a session can join
# an existing runtime instead, a pre-warm claim costs a lease rather than a
# process, and this allowance then over-charges: it holds back pre-warms the
# host could afford, so the host is UNDER-used, never over-committed. That is
# the safe direction to be wrong in, which is why the number is left alone and
# the premise is written down instead. The fix when sharing lands is to size on
# the runtimes a pre-warm will actually SPAWN, not on the sessions it will serve.
#
# The macOS kernel memory-pressure hold is NOT applied here: it is the subagent
# gate's rule, and the eager-spawn ADMISSION reads it from the manager
# (``chat_turn.eager_spawn._admit_prefetch``'s caller), never the re-probe after a
# pre-warm registered.
PREWARM_MAX_LIVE = 3
_PREWARM_BY_POSTURE: dict[str, int] = {
    POSTURE_CRITICAL: 0,
    POSTURE_TIGHT: 1,
    POSTURE_AMPLE: PREWARM_MAX_LIVE,
    POSTURE_UNKNOWN: PREWARM_MAX_LIVE,
}


#: Memory one pre-warmed session takes once it is up, in GB: the agent runtime
#: and the MCP servers it starts, before any turn. Measured at about 0.39 GiB
#: PSS on Linux (runtime about 0.18, four Kiro Crew servers about 0.2); rounded
#: up because a Windows process keeps more of its memory private.
PREWARM_START_COST_GB = 0.5


def prewarm_allowance_for_posture(posture: str) -> int:
    """The pre-warm allowance of one posture bucket (``unknown`` keeps the fixed cap)."""
    return _PREWARM_BY_POSTURE.get(posture, PREWARM_MAX_LIVE)


def prewarm_allowance(
    available_gb: float | None = None,
    cfg: object | None = None,
    *,
    start_cost_gb: float = 0.0,
) -> int:
    """How many pre-warmed agent sessions the host can afford to hold idle.

    *available_gb* is the cgroup-clamped available memory; when omitted it is
    read via the same probe every other surface here uses. *cfg* is an
    optional pre-loaded ``KiroCrewConfig``; when omitted it is loaded the way
    :func:`probe` loads it, so the bands follow the configured thresholds. An
    unreadable probe (``< 0``) returns :data:`PREWARM_MAX_LIVE` — the pre-fix
    behaviour, so a host the probe cannot measure is never made worse by it.
    *start_cost_gb* is taken off a real reading first: the allowance the host
    would have once a session that size has started. Never raises.
    """
    try:
        if available_gb is None:
            available_gb = _read_available_gb()
        if available_gb >= 0 and start_cost_gb > 0:
            available_gb = max(0.0, available_gb - start_cost_gb)
        if cfg is None:
            cfg = _load_config()
        pressure_gb, critical_gb = _resolve_thresholds(cfg)
        posture = _classify(available_gb, pressure_gb, critical_gb)
        return prewarm_allowance_for_posture(posture)
    except Exception:  # pragma: no cover - defensive; must never raise
        logger.debug("prewarm allowance probe failed — using the fixed cap", exc_info=True)
        return PREWARM_MAX_LIVE


# Cached-verdict layer for callers that must never block: an admission decided
# on the gateway event loop reads the last off-thread verdict instead of
# probing inline. Freshness window sized to the posture's own rate
# of change (memory exhaustion develops over tens of seconds, not millis).
_CACHED_TTL_SECS = 5.0
_cached_decision: AdmissionDecision | None = None
_cached_at: float = 0.0
_cache_refresh_inflight = threading.Lock()


def _refresh_cached_decision() -> None:
    global _cached_decision, _cached_at
    try:
        _cached_decision = admission_check()
        _cached_at = time.monotonic()
    finally:
        _cache_refresh_inflight.release()


def cached_admission_check() -> AdmissionDecision:
    """Non-blocking admission verdict for event-loop hot paths.

    Returns the last off-thread verdict while it is fresh; when stale, kicks
    one background refresh (non-blocking dedupe) and returns the previous
    verdict — or a fail-open admit before the first refresh completes. The
    caller's thread never performs config or procfs I/O, which is what keeps
    it safe to call from the gateway event loop. The
    trade-off is bounded staleness (:data:`_CACHED_TTL_SECS` plus one refresh
    latency), acceptable because the gate is advisory pressure-shedding, not
    a correctness barrier.
    """
    if _cached_decision is None or time.monotonic() - _cached_at >= _CACHED_TTL_SECS:
        if _cache_refresh_inflight.acquire(blocking=False):
            try:
                threading.Thread(
                    target=_refresh_cached_decision,
                    name="admission-refresh",
                    daemon=True,
                ).start()
            except RuntimeError:
                # Thread exhaustion: this runs on the spawn path, so it must
                # neither raise nor retain the refresh lock. Fail-open below.
                _cache_refresh_inflight.release()
                logger.debug("admission refresh thread could not start", exc_info=True)
    if _cached_decision is not None:
        return _cached_decision
    return AdmissionDecision(
        admitted=True,
        posture=POSTURE_UNKNOWN,
        available_gb=-1.0,
        reason="no cached verdict yet — admitting (fail-open)",
    )
