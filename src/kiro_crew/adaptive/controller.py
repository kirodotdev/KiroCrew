"""``AdaptiveController``: samples the host, runs the policy, drives the actuators.

One asyncio task on the gateway event loop. Every ``controller_sample_secs``
(5 s) it

1. measures event-loop lag (how late its own timer fired), reads host memory,
   RSS and open fds off the loop (``asyncio.to_thread``), and asks the MCP
   gateway daemon for its ``stats`` frame (spawn gate + host budget) -- also
   off the loop, over a fresh control connection with the manager's own
   timeout;
2. folds the evidence the hooks below recorded since the last tick (session
   start latencies, attributable timeouts, provider throttles, completions)
   into one :class:`~.signals.Sample`;
3. hands it to :class:`~.policy.AdaptivePolicy` and applies the
   :class:`~.policy.Decision`: the execution cap through
   ``SubagentManager.set_effective_cap`` (natural shrink -- in-flight work
   finishes, nothing is killed) and the spawn-gate capacity through
   ``GatewayManager.set_spawn_capacity`` (the daemon clamps to its own
   floor/ceiling and lets in-flight spawns finish). The execution cap moves on
   work evidence only; loop lag and free memory shape the spawn gate alone.

The controller never blocks the loop and never raises out of its task: a
failed sample is logged and the previous caps stand. Its state is a plain dict
(:meth:`AdaptiveController.state`) that ``resource_status`` renders, and every
decision that changes something is a bounded counter
(:data:`~kiro_crew.metrics.events.ADAPTIVE_DECISIONS`).

Hooks for the evidence the sampler cannot see on its own live on the
controller: ``record_start`` (session/backend start latency and whether it
timed out for a congestion reason), ``record_provider_throttle`` (a typed 429
from the ACP stream, scoped to its provider), ``note_gate_outcome`` (the
``SpawnGate(on_settle=...)`` seam when the gate is in-process). Completions are
observed by diffing the subagent manager's run table each tick, so no hook in
the run loop is required.
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import threading
import time
from collections import deque
from dataclasses import dataclass, field, replace
from typing import Any, Awaitable, Callable, Optional, Protocol

from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.metrics.events import (
    ADAPTIVE_DECISIONS,
    LOOP_LAG_MS,
    NON_MS_HISTOGRAM_UNITS,
    PROCESS_CPU_UTILIZATION,
    PROCESS_RSS_SAMPLED,
    emit_counter,
    emit_histogram,
)
from kiro_crew.metrics.process_gauges import cpu_utilization, read_logical_cores

from .busy import LoopBusySampler
from .policy import (
    ACTION_DECREASE,
    ACTION_FIXED,
    ACTION_HOLD,
    ACTION_PAUSE,
    ACTION_RESUME,
    AdaptivePolicy,
    Decision,
    PolicyParams,
    memory_thresholds_mb,
    params_from_config,
)
from .signals import SIGNAL_LOOP_LAG, HealthThresholds, Sample, SpawnGateStats, health_telemetry

logger = logging.getLogger(__name__)

DEFAULT_SAMPLE_SECS = 5.0
#: Ring of recent samples kept for the state snapshot (RFC §5.1: 60 x 5 s).
SAMPLE_RING = 60
#: Evidence window the per-tick rates are computed over.
WINDOW_SECS = 60.0
#: Cap-changing decisions kept for the state snapshot, newest last.
RECENT_DECISIONS = 32

#: Substrings of a run's ``error`` that mark a CONGESTION failure: a start or
#: turn that timed out, a stall, a backend that never initialised. Anything
#: else -- permission, invalid params, context length, deny rules, turn limits,
#: cancellation -- is non-congestion and never feeds the controller.
ATTRIBUTABLE_MARKERS: tuple[str, ...] = (
    "timed out",
    "timeout",
    "stall",
    "startup",
    "did not start",
    "initialize",
)

OUTCOME_SUCCESS = "success"
OUTCOME_ATTRIBUTABLE = "attributable"
OUTCOME_NON_CONGESTION = "non_congestion"


def classify_run_outcome(info: Any) -> str:
    """Bucket a finished run for the controller. Conservative by default.

    A stopped run (a person's Stop, or its parent's end) is a cancellation. A
    stop leaves ``error`` unset, so the record's own ``outcome`` is what names
    it, and a stop wins over any error text there too."""
    if getattr(info, "outcome", None) == "stopped":
        return OUTCOME_NON_CONGESTION
    error = str(getattr(info, "error", "") or "")
    if not error:
        return OUTCOME_SUCCESS
    lowered = error.lower()
    if lowered.startswith("cancel"):
        return OUTCOME_NON_CONGESTION
    if any(marker in lowered for marker in ATTRIBUTABLE_MARKERS):
        return OUTCOME_ATTRIBUTABLE
    return OUTCOME_NON_CONGESTION


class ExecActuator(Protocol):
    """What the controller needs from ``SubagentManager``."""

    @property
    def user_max_concurrent(self) -> int: ...

    @property
    def running_count(self) -> int: ...

    def set_effective_cap(self, cap: Optional[int]) -> int: ...


GateSetter = Callable[[int], Awaitable[Optional[int]]]
StatsReader = Callable[[], Awaitable[dict[str, Any]]]
#: Reads the runner lane's ``stats()`` frame (running / waiting / settled_ok),
#: or ``None`` when no runner admission is wired. Synchronous and non-blocking:
#: the lane keeps those counts in memory, so no thread hop is needed.
LaneReader = Callable[[], Optional[dict[str, Any]]]

# The ``process`` attribute every sample this controller publishes carries. One
# spelling for all three series (loop lag, resident set, CPU share): a dashboard
# that splits on this attribute would otherwise report them as separate
# processes, and they are readings of the same one.
_PROCESS = "gateway"


@dataclass
class HostSample:
    """Blocking host reads, taken off the loop. ``-1`` = not measured."""

    free_mem_mb: float = -1.0
    rss_mb: float = -1.0
    fd_count: int = -1
    fd_limit: int = 0
    #: Process-lifetime CPU seconds, a monotonic total rather than a rate. Read
    #: here so the share-of-machine figure can be differenced between two ticks
    #: without a second probe on a different cadence.
    cpu_seconds: float = -1.0
    #: The monotonic instant ``cpu_seconds`` was read at, taken in the same probe
    #: so the two travel together. The share divides one difference by the other,
    #: and an instant taken after the worker thread resumes belongs to a later
    #: moment than the total it would be paired with: the resumption delay varies
    #: from tick to tick, so it does not cancel, and at the one-second floor of
    #: ``controller_sample_secs`` a few hundred milliseconds of it is a
    #: double-digit-percent error published as a measured value.
    cpu_clock: float = -1.0
    observed_at: float = -1.0


def _read_memory_total_gb() -> float:
    """The memory agents can use (GB), or -1.0; blocking cgroup reads, so off the loop."""
    from kiro_crew.resource_status import _read_agent_total_gb

    return _read_agent_total_gb()


def probe_host() -> HostSample:
    """Read memory, RSS and open fds.

    Never raises; runs in a worker thread, so the blocking ``/proc`` read (or
    its platform equivalent) stays off the event loop.
    """
    out = HostSample()
    out.observed_at = time.monotonic()
    try:
        from kiro_crew.edition_locks import limit_lifted
        from kiro_crew.resource_status import _read_available_gb

        # Lifted: no memory signal, as for an unreadable probe.
        gb = -1.0 if limit_lifted("host_memory", gateway=True) else _read_available_gb()
        out.free_mem_mb = gb * 1024.0 if gb >= 0 else -1.0
    except Exception:
        logger.debug("adaptive: memory probe failed", exc_info=True)
    try:
        from kiro_crew import platform_compat

        out.rss_mb = platform_compat.proc_rss_bytes() / (1024.0 * 1024.0)
    except Exception:
        logger.debug("adaptive: rss probe failed", exc_info=True)
    try:
        from kiro_crew import platform_compat

        out.cpu_seconds = platform_compat.proc_cpu_seconds()
        out.cpu_clock = time.monotonic()
    except Exception:
        logger.debug("adaptive: cpu seconds probe failed", exc_info=True)
    try:
        from kiro_crew.mcp_gateway.host_budget import _nofile_soft_limit

        out.fd_limit = _nofile_soft_limit()
    except Exception:
        logger.debug("adaptive: fd limit probe failed", exc_info=True)
    for fd_dir in ("/proc/self/fd", "/dev/fd"):
        try:
            out.fd_count = len(os.listdir(fd_dir))
            break
        except OSError:
            continue
    return out


@dataclass
class _StartRecord:
    t: float
    duration_ms: float
    ok: bool
    attributable: bool
    key: str
    #: The id ``record_start`` returned for this start.
    sample_id: int = 0
    #: The run that owned this start failed with it (``_pair_with_own_start``).
    paired: bool = False


@dataclass
class _Evidence:
    """Everything the hooks recorded, windowed at read time."""

    starts: deque[_StartRecord] = field(default_factory=lambda: deque(maxlen=4096))
    throttles: deque[tuple[float, str]] = field(default_factory=lambda: deque(maxlen=4096))
    completions_total: int = 0
    completed_at: deque[tuple[float, str]] = field(default_factory=lambda: deque(maxlen=4096))
    gate_outcomes: dict[str, int] = field(
        default_factory=lambda: {"success": 0, "failure": 0, "neutral": 0}
    )


class AdaptiveController:
    """The gateway-side controller. See the module docstring."""

    #: Live config paths that re-parameterise the policy without a restart.
    LIVE_CONFIG_PATHS: tuple[str, ...] = (
        "agent.adaptive_concurrency",
        "agent.adaptive_concurrency_mode",
        "agent.adaptive_floor",
        "agent.adaptive_slow_start",
        "agent.controller_sample_secs",
        "agent.resource_pressure_gb",
        "agent.resource_critical_gb",
        "agent.resource_pressure_pct",
        "agent.resource_critical_pct",
    )

    def __init__(
        self,
        manager: ExecActuator,
        *,
        cfg: object,
        set_gate_capacity: Optional[GateSetter] = None,
        read_gate_stats: Optional[StatsReader] = None,
        read_runner_lane: Optional[LaneReader] = None,
        read_active_sessions: Optional[Callable[[], int]] = None,
        read_cron_queue: Optional[Callable[[], int]] = None,
        host_probe: Optional[Callable[[], HostSample]] = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        gate_initial: int = 4,
        gate_floor: int = 1,
        gate_ceiling: int = 8,
        on_provider_throttle: Optional[Callable[[str, int], None]] = None,
    ) -> None:
        self._manager = manager
        self._set_gate_capacity = set_gate_capacity
        self._read_gate_stats = read_gate_stats
        self._read_runner_lane = read_runner_lane
        self._read_active_sessions = read_active_sessions
        self._read_cron_queue = read_cron_queue
        self._host_probe = host_probe
        self._clock = clock
        self._sleep = sleep
        self._gate_bounds = (gate_initial, gate_floor, gate_ceiling)
        # The run loops are the SOURCE of provider throttles, not this hook:
        # a typed 429 is reported to ``record_provider_throttle`` by the
        # sub-agent run (``_yield_for_dependency``) and the main chat
        # (``_shared_dependency_delay``) at the same moment they park on the
        # DependencyCoordinator's per-scope schedule, so the coordinator needs
        # no subscription here. The listener stays for an observer (a metrics
        # or notification sink) that wants each throttle as it lands.
        self._on_provider_throttle = on_provider_throttle
        self._enabled = True
        self._sample_secs = DEFAULT_SAMPLE_SECS
        self._cfg = cfg
        #: The memory agents can use, as the last tick read it off the loop; -1.0
        #: (the GB floors) until the first tick, so building the policy reads no file.
        self._memory_total_gb = -1.0
        self._policy = AdaptivePolicy(self._params_for(cfg))
        self._apply_enabled_from(cfg)
        self._evidence = _Evidence()
        #: The last id ``record_start`` handed out.
        self._start_samples = 0
        #: Each run's ``done`` as last read. Seeded from the run table as it
        #: stands, so a run that ended before this controller watched is not a
        #: completion of its first tick (the lane's first reading, below, seeds
        #: its base by the same rule).
        self._seen_done: dict[str, bool] = self._done_by_run()
        self._seen_activity: dict[str, float] = {}
        #: The runner lane's cumulative ``settled_ok`` as of the previous tick.
        #: Lane completions are the delta against this; ``-1`` means no lane has
        #: been read yet, so the first reading seeds the base without crediting
        #: a run that finished before the controller was watching. A counter
        #: that went DOWN is a fresh admission (a re-wire built a new lane): the
        #: base is reset to it, never read as a negative delta.
        self._lane_completions_base: int = -1
        #: Lane completions the controller has credited so far. Added to the
        #: manager's own ``completions_total`` for the one ``Sample.completions``
        #: the policy diffs, so workflow and sub-agent completions earn under
        #: the same rule and neither population is counted in the other's.
        self._lane_completions_total: int = 0
        self._samples: deque[Sample] = deque(maxlen=SAMPLE_RING)
        self._task: Optional[asyncio.Task[None]] = None
        self._applied_exec: Optional[int] = None
        self._applied_gate: Optional[int] = None
        self._gate_pending: Optional[int] = None
        #: Reads the loop thread's frame when a sample's timer is late; built by
        #: :meth:`start`.
        self._busy_sampler: Optional[LoopBusySampler] = None
        #: What the loop was running during this tick's lag, ``""`` if it was on
        #: time or nothing was read.
        self._last_busy = ""
        #: The open throttled period: clock time of its first cut and the caps the
        #: policy held just before it. ``None`` while no cut is outstanding.
        self._cut_since: Optional[float] = None
        self._cut_from: tuple[int, int] = (0, 0)
        #: The caps of the previous applied decision, ``None`` before the first.
        self._decided_caps: Optional[tuple[int, int]] = None
        self._last_error: str = ""
        self._ticks = 0
        # Previous CPU-seconds reading and the clock time it was taken at. A
        # share-of-machine figure is a RATE, and the probe returns a
        # process-lifetime total, so it takes two readings to make one sample --
        # which is why the first tick of a process publishes no utilization.
        # ``-1.0`` distinguishes "no predecessor yet" from a measured 0.0.
        self._prev_cpu_seconds: float = -1.0
        self._prev_cpu_clock: float = -1.0
        # Logical core count, resolved once: it is the denominator of every
        # utilization sample and does not change while the process runs.
        self._cores: Optional[int] = None
        self._counts = {"decrease": 0, "increase": 0, "pause": 0, "probe": 0, "resume": 0}
        self._recent: deque[dict[str, Any]] = deque(maxlen=RECENT_DECISIONS)
        self._config_sub: Any = None
        try:
            from kiro_crew.config import live

            self._config_sub = live.watch_object(
                self, *self.LIVE_CONFIG_PATHS, name="AdaptiveController"
            )
        except Exception:
            logger.debug("AdaptiveController could not subscribe to live config", exc_info=True)
        # Fresh process: the exec cap starts at the user's ceiling (memory is
        # the spawn floor's to bound, not this cap's). Applied synchronously so
        # the first spawn already sees it; the gate capacity follows on the
        # first tick (the daemon may not be up yet).
        self._apply_exec(self._policy.exec_cap if self._enabled else None)

    # -- configuration -------------------------------------------------------

    def _params_for(self, cfg: object) -> PolicyParams:
        gate_initial, gate_floor, gate_ceiling = self._gate_bounds
        return params_from_config(
            cfg,
            exec_ceiling=max(1, int(self._manager.user_max_concurrent)),
            gate_initial=gate_initial,
            gate_floor=gate_floor,
            gate_ceiling=gate_ceiling,
            memory_total_gb=self._memory_total_gb,
        )

    def _apply_enabled_from(self, cfg: object) -> None:
        agent = getattr(cfg, "agent", None)
        enabled = getattr(agent, "adaptive_concurrency", True)
        self._enabled = enabled if isinstance(enabled, bool) else True
        try:
            secs = float(getattr(agent, "controller_sample_secs", DEFAULT_SAMPLE_SECS))
        except (TypeError, ValueError):
            secs = DEFAULT_SAMPLE_SECS
        self._sample_secs = secs if secs > 0 else DEFAULT_SAMPLE_SECS

    def _follow_memory_lines(self, lines_mb: tuple[float, float]) -> None:
        """Adopt the advisory's memory lines when they moved without a config edit.

        The lines are a percentage of the memory agents can use, which moves when
        the agents slice or a container limit appears, so a policy built at boot
        would keep the old lines while ``resource_status.probe`` used the new ones.
        """
        params = self._policy.params
        current = (params.thresholds.mem_pressure_mb, params.thresholds.mem_critical_mb)
        if lines_mb == current:
            return
        thresholds = replace(
            params.thresholds, mem_pressure_mb=lines_mb[0], mem_critical_mb=lines_mb[1]
        )
        self._policy.update_params(replace(params, thresholds=thresholds))

    async def reconfigure(self, cfg: object) -> None:
        """Live-config applier for :attr:`LIVE_CONFIG_PATHS`."""
        self.apply_config(cfg)

    def apply_config(self, cfg: object) -> None:
        was_enabled = self._enabled
        self._cfg = cfg
        self._apply_enabled_from(cfg)
        self._policy.update_params(self._params_for(cfg))
        if not self._enabled:
            # Off: the user's ceiling is the only bound again; the gate goes
            # back to its configured initial on the next tick.
            self._apply_exec(None)
            self._gate_pending = self._gate_bounds[0]
        elif not was_enabled:
            # A disabled tick reads nothing, so what the runs did since the last
            # enabled tick's reading is history: read the table and the lane
            # afresh, as a new controller would.
            self._seen_done = self._done_by_run()
            self._seen_activity = {}
            self._lane_completions_base = -1
            self._apply_exec(self._policy.exec_cap)
            self._gate_pending = self._policy.gate_cap
        logger.info(
            "AdaptiveController reconfigured: enabled=%s mode=%s exec_cap=%d gate_cap=%d",
            self._enabled,
            self._policy.params.mode,
            self._policy.exec_cap,
            self._policy.gate_cap,
        )

    # -- evidence hooks ------------------------------------------------------

    def record_start(
        self, duration_ms: float, *, ok: bool, attributable_timeout: bool = False, key: str = ""
    ) -> int:
        """A session/backend start finished: how long it took and whether it
        timed out for a congestion reason. ``key`` groups starts by PoolKey so
        the classifier can tell one slow server from a slow host. Returns the
        sample's id: a run that owned a timed-out start keeps it, so its failure
        while starting counts once with that start (``_pair_with_own_start``)."""
        self._start_samples += 1
        self._evidence.starts.append(
            _StartRecord(
                self._clock(),
                float(duration_ms),
                ok,
                attributable_timeout,
                key,
                self._start_samples,
            )
        )
        return self._start_samples

    def record_provider_throttle(self, scope: str) -> None:
        """A typed 429 / throttle from provider ``scope``. Never a host signal."""
        scope = str(scope or "unknown")
        self._evidence.throttles.append((self._clock(), scope))
        if self._on_provider_throttle is not None:
            try:
                self._on_provider_throttle(scope, 1)
            except Exception:
                logger.debug("provider throttle listener failed", exc_info=True)

    def note_gate_outcome(self, outcome: str) -> None:
        """``SpawnGate(on_settle=...)`` seam for an in-process gate."""
        if outcome in self._evidence.gate_outcomes:
            self._evidence.gate_outcomes[outcome] += 1

    def record_completion(self, *, ok: bool, attributable_timeout: bool = False) -> None:
        """A run finished. The tick also infers these from the manager's run
        table; call this only for work the manager does not track."""
        if ok:
            kind = OUTCOME_SUCCESS
            self._evidence.completions_total += 1
        elif attributable_timeout:
            kind = OUTCOME_ATTRIBUTABLE
        else:
            kind = OUTCOME_NON_CONGESTION
        self._evidence.completed_at.append((self._clock(), kind))

    # -- lifecycle -----------------------------------------------------------

    def start(self) -> None:
        if not self._enabled:
            return
        if self._busy_sampler is None:
            self._busy_sampler = LoopBusySampler()
        # Called on the loop thread: that is the thread a late timer means is busy.
        self._busy_sampler.start(threading.get_ident())
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self.run(), name="adaptive-controller")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if self._busy_sampler is not None:
            # Off the loop: the stop joins the sampler's thread.
            await asyncio.to_thread(self._busy_sampler.stop)
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    async def run(self) -> None:
        while True:
            await self._sample_and_tick()

    async def _sample_and_tick(self) -> None:
        """One cycle of :meth:`run`: wait, measure how late the timer fired,
        publish that lag, tick. Separate from ``tick`` so tests can drive the
        measured path while ``tick`` keeps taking synthetic lag."""
        t0 = self._clock()
        # Read the period once: a hot-reload of controller_sample_secs that
        # lands during the sleep must not be measured as loop lag.
        secs = self._sample_secs
        if runtime_fabric_on():
            from kiro_crew.poll_clock_fabric import TICK_SECS, next_look  # noqa: PLC0415 -- on only

            if secs >= TICK_SECS:  # never later than it was told to look: it watches the memory
                secs = next_look(secs)
        sampler = self._busy_sampler
        if sampler is not None:
            # Look at the loop only once it is late by as much as counts as
            # pressure, so a punctual tick reads no frame.
            lag_secs = self._policy.params.thresholds.lag_decrease_ms / 1000.0
            sampler.arm(secs + lag_secs)
        try:
            await self._sleep(secs)
        finally:
            busy = sampler.disarm() if sampler is not None else ""
        lag_ms = max(0.0, (self._clock() - t0 - secs) * 1000.0)
        emit_histogram(LOOP_LAG_MS, lag_ms, {"process": _PROCESS}, unit="ms")
        try:
            await self.tick(loop_lag_ms=lag_ms, loop_busy=busy)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # the loop must outlive any one bad sample
            self._last_error = f"{type(exc).__name__}: {exc}"
            logger.debug("adaptive controller tick failed", exc_info=True)

    # -- one cycle -----------------------------------------------------------

    def _emit_process_histograms(self, host: HostSample) -> float | None:
        """Publish this tick's resident-set and CPU-share distributions.

        Recorded from this loop rather than from the instrument module that owns
        the matching gauges, because a histogram is RECORDED and not observed:
        OTEL has no observable histogram, so the two series need a caller on a
        timer, and adding one to a module whose instruments are all callbacks
        would put a second sampler and a second cadence in the process. This loop
        already probes both readings for its own decisions.

        Each unit is read from the same mapping the dashboard resolves, so the
        value published and the unit declared for it cannot drift apart.
        """
        # ``proc_rss_bytes`` answers 0 on failure rather than raising, so the probe's
        # try/except never fires and a failed read arrives as a plain 0.0 -- which a
        # live process never truly has. Admitting it would put a fabricated zero in a
        # CUMULATIVE distribution, where it stays for the process's lifetime and no
        # later sample can correct it. Same gap-over-fake-zero rule the CPU share
        # below follows.
        if host.rss_mb > 0.0:
            emit_histogram(
                PROCESS_RSS_SAMPLED,
                host.rss_mb * 1024.0 * 1024.0,
                {"process": _PROCESS},
                unit=NON_MS_HISTOGRAM_UNITS[PROCESS_RSS_SAMPLED],
            )
        prev_seconds = self._prev_cpu_seconds
        prev_clock = self._prev_cpu_clock
        # Both endpoints come from ``probe_host``, never from this loop's clock:
        # the share divides a CPU-total difference by a time difference, so the
        # two instants have to be the ones the totals were read at.
        #
        # A failed probe reads 0.0, which must not become the next interval's
        # baseline: leaving the old pair in place differences a longer interval
        # against the reading it was actually taken with, which stays correct.
        if host.cpu_seconds > 0.0 and host.cpu_clock >= 0.0:
            self._prev_cpu_seconds = host.cpu_seconds
            self._prev_cpu_clock = host.cpu_clock
        if prev_seconds <= 0.0 or prev_clock < 0.0:
            return None  # first measured tick of this process: no predecessor to difference
        if host.cpu_clock < 0.0:
            return None  # a total with no instant of its own is not a measurement
        if self._cores is None:
            self._cores = read_logical_cores()
        share = cpu_utilization(
            prev_cpu_seconds=prev_seconds,
            cpu_seconds=host.cpu_seconds,
            elapsed_seconds=host.cpu_clock - prev_clock,
            cores=self._cores,
        )
        if share is None:
            return None  # a gap in the series, never a fake zero
        emit_histogram(
            PROCESS_CPU_UTILIZATION,
            share,
            {"process": _PROCESS},
            unit=NON_MS_HISTOGRAM_UNITS[PROCESS_CPU_UTILIZATION],
        )
        return share

    async def tick(self, *, loop_lag_ms: float = 0.0, loop_busy: str = "") -> Decision:
        """Sample, decide, apply. Public so tests drive one cycle at a time.

        ``loop_busy`` is what the loop was running while this sample's timer was
        late (see :class:`LoopBusySampler`); a cut caused by loop lag names it."""
        self._ticks += 1
        self._last_busy = loop_busy
        if not self._enabled:
            return await self.step(Sample(t=self._clock()))
        self._memory_total_gb = await asyncio.to_thread(_read_memory_total_gb)
        # Resolved after the await, against the config in force now, so a config
        # edit that landed while the read ran is not overwritten.
        self._follow_memory_lines(memory_thresholds_mb(self._cfg, self._memory_total_gb))
        if self._host_probe is None:
            host = await asyncio.to_thread(probe_host)
        else:
            host = await asyncio.to_thread(self._host_probe)
        share = self._emit_process_histograms(host)
        cpu_pressure = -1.0
        if share is not None and self._cores:
            cpu_pressure = share * self._cores
        gate_snap: dict[str, Any] = {}
        budget_snap: dict[str, Any] = {}
        if self._read_gate_stats is not None:
            try:
                stats = await self._read_gate_stats()
            except Exception:
                logger.debug("adaptive: gate stats read failed", exc_info=True)
                stats = {}
            admission = stats.get("admission") if isinstance(stats, dict) else None
            if isinstance(admission, dict):
                gate_snap = admission.get("spawn_gate") or {}
                budget_snap = admission.get("host_budget") or {}
        if not self._enabled:
            # Turned off while this tick waited: it reads the runs no more than
            # a disabled tick does.
            return await self.step(Sample(t=self._clock()))
        sample = self.build_sample(
            loop_lag_ms=loop_lag_ms,
            host=host,
            gate_snap=gate_snap,
            budget_snap=budget_snap,
            cpu_pressure=cpu_pressure,
        )
        return await self.step(sample)

    def build_sample(
        self,
        *,
        loop_lag_ms: float,
        host: HostSample,
        gate_snap: dict[str, Any],
        budget_snap: dict[str, Any],
        cpu_pressure: float = -1.0,
    ) -> Sample:
        now = self._clock()
        progressing = self._ingest_manager_runs(now)
        ev = self._evidence
        since = now - WINDOW_SECS

        starts = [s for s in ev.starts if s.t >= since]
        durations = sorted(s.duration_ms for s in starts)
        p50 = _percentile(durations, 0.5)
        p95 = _percentile(durations, 0.95)
        attributable_starts = sum(1 for s in starts if s.attributable)
        slow_ms = self._policy.params.thresholds.start_p95_ms
        slow_keys = {
            s.key
            for s in starts
            if s.key and (s.attributable or (slow_ms > 0 and s.duration_ms >= slow_ms))
        }
        completed = [(t, kind) for t, kind in ev.completed_at if t >= since]
        done_ok = sum(1 for _t, kind in completed if kind == OUTCOME_SUCCESS)
        attributable_runs = sum(1 for _t, kind in completed if kind == OUTCOME_ATTRIBUTABLE)
        finished = len(starts) + len(completed)
        attributable = attributable_starts + attributable_runs
        timeout_rate = attributable / finished if finished else 0.0
        # A run whose session start failed with its own timed-out start
        # (``_pair_with_own_start``): the pair counts once while that start is in
        # the window, and the failure counts on its own after the start has left
        # it. The rate reads both records.
        paired = sum(1 for s in starts if s.paired)
        distinct_timeouts = attributable - paired
        # Non-congestion outcomes (cancels, denials, turn limits) are not the
        # host failing to finish work, so they stay out of the denominator.
        admitted = done_ok + attributable_runs
        completion_rate = (done_ok / admitted) if admitted else 1.0

        throttles: dict[str, int] = {}
        for t, scope in ev.throttles:
            if t >= since:
                throttles[scope] = throttles.get(scope, 0) + 1

        gate = SpawnGateStats.from_snapshot(gate_snap)
        if not gate_snap and any(ev.gate_outcomes.values()):
            gate = SpawnGateStats(
                successes=ev.gate_outcomes["success"],
                failures=ev.gate_outcomes["failure"],
                neutral=ev.gate_outcomes["neutral"],
            )
        mgr_running = int(getattr(self._manager, "running_count", 0) or 0)
        mgr_queued = len(getattr(self._manager, "_queue", ()) or ())
        healthy = max(0, mgr_running - self._stalled_running())
        active_sessions = -1
        if self._read_active_sessions is not None:
            try:
                active_sessions = int(self._read_active_sessions())
            except Exception:
                active_sessions = -1
        cron_queue_depth = -1
        if self._read_cron_queue is not None:
            try:
                cron_queue_depth = int(self._read_cron_queue())
            except Exception:
                cron_queue_depth = -1

        # The runner lane is a second admission point on the same effective
        # cap: its occupancy is demand and its committed completions earn an
        # increase under the exec track's own rules. Lane completions this tick
        # mark the lane's running slots as progressing -- fresh work finishing
        # is the "stream activity" signal a lane with no per-row stream exposes.
        lane_running, lane_waiting, lane_done = self._ingest_runner_lane()
        running = mgr_running + lane_running
        queued = mgr_queued + lane_waiting
        # ``healthy_in_flight`` is the cut floor: a decrease never targets below
        # it. The lane exposes no stall signal, so a stuck lane slot must not
        # count as healthy -- that would prop the floor up and turn a
        # corroborated halving into a one-slot trim. Only stall-detected manager
        # runs are healthy here; lane occupancy still reaches demand above.
        #
        # The at-cap tests are PER admission point, never the sum: each point is
        # bounded by the same effective cap on its own. ``saturating`` is the
        # busiest point's running (the progress probe needs a point whose own
        # slots fill the cap); ``saturating_demand`` is the busiest point's
        # demand (the earn gate's pressure test). Reading the max of the two,
        # not the sum, keeps two manager plus two lane runs at cap 4 from
        # earning -- neither point is saturated -- while a deep queue at one
        # point still carries that point's demand, so a slow-start increase
        # earned by a completion with running below the cap holds.
        saturating = max(mgr_running, lane_running)
        saturating_demand = max(mgr_running + mgr_queued, lane_running + lane_waiting)
        if lane_done > 0:
            progressing += min(lane_running, lane_done) if lane_running else lane_done

        sample = Sample(
            t=now,
            loop_lag_ms=float(loop_lag_ms),
            rss_mb=host.rss_mb,
            free_mem_mb=host.free_mem_mb,
            fd_count=host.fd_count,
            fd_limit=host.fd_limit,
            proc_count=_as_int(budget_snap.get("procs"), -1),
            proc_limit=_as_int(budget_snap.get("max_procs"), 0),
            start_latency_p50_ms=p50,
            start_latency_p95_ms=p95,
            attributable_timeout_rate=timeout_rate,
            attributable_timeouts=distinct_timeouts,
            completion_rate=completion_rate,
            admitted_in_window=admitted,
            completions=ev.completions_total + self._lane_completions_total,
            slow_or_failing_keys=len(slow_keys),
            per_provider_429=throttles,
            spawn_gate=gate,
            running=running,
            queued=queued,
            healthy_in_flight=healthy,
            progressing=progressing,
            saturating=saturating,
            saturating_demand=saturating_demand,
            active_sessions=active_sessions,
            cron_queue_depth=cron_queue_depth,
            cpu_pressure=cpu_pressure,
            observed_at=host.observed_at,
        )
        self._samples.append(sample)
        return sample

    async def step(self, sample: Sample) -> Decision:
        """Decide on ``sample`` and apply the decision. Pure-policy tests use
        :class:`AdaptivePolicy` directly; this is the wiring."""
        if not self._enabled:
            decision = Decision(
                effective_exec_cap=int(self._manager.user_max_concurrent),
                spawn_gate_capacity=self._gate_bounds[0],
                paused=False,
                probing=False,
                action=ACTION_HOLD,
                reason="adaptive concurrency disabled",
            )
            await self._flush_gate()
            return decision
        # The user's ceiling may have moved under us (hot reload of
        # agent.max_subagents); it is read every tick, never cached.
        ceiling = max(1, int(self._manager.user_max_concurrent))
        if ceiling != self._policy.params.exec_ceiling:
            self._policy.update_params(_with_ceiling(self._policy.params, ceiling))
        decision = self._policy.observe(sample)
        await self.apply(decision)
        return decision

    async def apply(self, decision: Decision) -> None:
        prev_exec, prev_gate = self._applied_exec, self._applied_gate
        if decision.effective_exec_cap != self._applied_exec:
            self._apply_exec(decision.effective_exec_cap)
        if decision.spawn_gate_capacity != self._applied_gate:
            self._gate_pending = decision.spawn_gate_capacity
        await self._flush_gate()
        # Movement is judged on what the actuators confirmed, after they ran:
        # a gate update the daemon did not answer stays pending and is not a
        # move. A cap's first application (``None`` before) is not one either.
        moved = (prev_exec is not None and self._applied_exec != prev_exec) or (
            prev_gate is not None and self._applied_gate != prev_gate
        )
        if decision.action in self._counts:
            self._counts[decision.action] += 1
        announced = decision.changed and decision.action not in (ACTION_HOLD, ACTION_FIXED)
        if announced:
            emit_counter(ADAPTIVE_DECISIONS, {"action": decision.action})
            # gateway.log keeps WARNING and above, and a cap reduction, and
            # the resume that closes a pause, are the events an operator later
            # needs to explain; growth stays at INFO.
            log = (
                logger.warning
                if decision.action in (ACTION_DECREASE, ACTION_PAUSE, ACTION_RESUME)
                else logger.info
            )
            # A cut that loop lag caused names what the loop was running during
            # that lag, so the cut's cause can be read back from gateway.log.
            busy = (
                f" busy={self._last_busy}"
                if self._last_busy
                and SIGNAL_LOOP_LAG in decision.signals
                and decision.action in (ACTION_DECREASE, ACTION_PAUSE)
                else ""
            )
            log(
                "adaptive concurrency %s: exec_cap=%d gate_cap=%d paused=%s (%s)%s",
                decision.action,
                decision.effective_exec_cap,
                decision.spawn_gate_capacity,
                decision.paused,
                decision.reason,
                busy,
            )
        self._track_throttled_period(decision)
        if moved or announced:
            # Any confirmed move belongs in the history, whatever the decision
            # said: a hold after a live ``agent.max_subagents`` drop clamps the
            # cap, a fixed-mode hot-reload from a reduced AIMD cap restores it,
            # and a restarted daemon accepting a long-pending gate cap moves it
            # under an unchanged decision. A changed non-hold decision is
            # recorded even when its actuator has not confirmed yet. The first
            # fixed decision pins caps applied at construction: not a move.
            last = self._samples[-1] if self._samples else None
            # Wall-clock, not ``self._clock``: the entry is read from outside
            # the process, to line a cap drop up against gateway.log. The caps
            # are the CONFIRMED ones: what the actuators hold after this
            # decision, not what it asked for (a gate update the daemon did
            # not answer is still pending and shows the previous value).
            self._recent.append(
                {
                    "at": time.time(),
                    "action": decision.action,
                    "reason": decision.reason,
                    "exec_cap": self._applied_exec,
                    "gate_cap": self._applied_gate,
                    "paused": decision.paused,
                    "loop_lag_ms": round(last.loop_lag_ms, 1) if last else None,
                }
            )

    def _track_throttled_period(self, decision: Decision) -> None:
        """Open a throttled period at its first cut, and close it with one
        WARNING once the policy's caps are back where they were before it.

        gateway.log keeps WARNING and above. The cut that opens a period is
        logged there, while each growth step stays at INFO, so without this
        line the end of a throttled period, and so its length, is not in that
        log. A ceiling lowered meanwhile lowers the target with it, and a switch
        to fixed mode, which pins both caps, ends the period too.
        """
        # Before the first decision the policy holds its start caps, so a cut on
        # the very first tick opens a period too.
        params = self._policy.params
        prev = self._decided_caps or (params.exec_start, params.gate_start)
        self._decided_caps = (decision.effective_exec_cap, decision.spawn_gate_capacity)
        if self._cut_since is None:
            if decision.action in (ACTION_DECREASE, ACTION_PAUSE) and (
                decision.paused
                or decision.effective_exec_cap < prev[0]
                or decision.spawn_gate_capacity < prev[1]
            ):
                self._cut_since = self._clock()
                self._cut_from = prev
            return
        if decision.paused:
            return
        from_exec, from_gate = self._cut_from
        ceiling = max(1, int(self._manager.user_max_concurrent))
        # Demand can grow a cap past where the policy starts it, and with no
        # demand left the policy only restores toward that start, so an idle
        # return to it ends the period too; otherwise it would stay open and
        # fold every later episode into one length.
        last = self._samples[-1] if self._samples else None
        idle = last is not None and last.demand == 0
        back = (
            decision.action == ACTION_FIXED
            or (
                decision.effective_exec_cap >= min(from_exec, ceiling)
                and decision.spawn_gate_capacity >= min(from_gate, self._gate_bounds[2])
            )
            or (
                idle
                and decision.effective_exec_cap >= min(from_exec, params.exec_start)
                and decision.spawn_gate_capacity >= min(from_gate, params.gate_start)
            )
        )
        if not back:
            return
        logger.warning(
            "adaptive concurrency restored: exec_cap=%d gate_cap=%d after %ds "
            "(before the cut: exec_cap=%d gate_cap=%d)",
            decision.effective_exec_cap,
            decision.spawn_gate_capacity,
            round(max(0.0, self._clock() - self._cut_since)),
            from_exec,
            from_gate,
        )
        self._cut_since = None

    def _apply_exec(self, cap: Optional[int]) -> None:
        try:
            self._manager.set_effective_cap(cap)
        except Exception:
            logger.debug("adaptive: set_effective_cap failed", exc_info=True)
            return
        self._applied_exec = cap

    async def _flush_gate(self) -> None:
        if self._gate_pending is None or self._set_gate_capacity is None:
            return
        wanted = self._gate_pending
        try:
            applied = await self._set_gate_capacity(wanted)
        except Exception:
            logger.debug("adaptive: set_spawn_capacity failed", exc_info=True)
            return
        if applied is None:
            # Daemon not answering: keep it pending, retry next tick.
            return
        # What the daemon answered, not what was asked: an adopted daemon with
        # narrower bounds clamps the request, and the history and
        # ``applied_gate_cap`` must report the capacity actually in force.
        self._applied_gate = applied
        self._gate_pending = None

    # -- manager observation -------------------------------------------------

    def _done_by_run(self) -> dict[str, bool]:
        """Each run in the manager's table with its ``done`` state."""
        agents = getattr(self._manager, "_agents", None)
        if not isinstance(agents, dict):
            return {}
        return {
            str(agent_id): bool(getattr(info, "done", False))
            for agent_id, info in list(agents.items())
        }

    def _ingest_manager_runs(self, now: float) -> int:
        agents = getattr(self._manager, "_agents", None)
        if not isinstance(agents, dict):
            return 0
        live_ids: set[str] = set()
        progressing = 0
        for agent_id, info in list(agents.items()):
            key = str(agent_id)
            live_ids.add(key)
            done = bool(getattr(info, "done", False))
            stream_started = getattr(info, "_first_stream_started", None)
            activity = float(getattr(info, "last_activity", 0.0) or 0.0)
            previous = self._seen_activity.get(key, activity)
            self._seen_activity[key] = activity
            if (
                not done
                and not getattr(info, "queued", False)
                and not getattr(info, "stalled", False)
                and not getattr(info, "_slot_released", False)
                and stream_started is not None
                and activity > max(previous, float(stream_started))
            ):
                progressing += 1
            was_done = self._seen_done.get(key)
            if done and not was_done:
                kind = classify_run_outcome(info)
                self._evidence.completed_at.append((now, kind))
                if kind == OUTCOME_SUCCESS:
                    self._evidence.completions_total += 1
                elif kind == OUTCOME_ATTRIBUTABLE:
                    self._pair_with_own_start(info, now)
            self._seen_done[key] = done
        for stale in [k for k in self._seen_done if k not in live_ids]:
            del self._seen_done[stale]
            self._seen_activity.pop(stale, None)
        return progressing

    def _pair_with_own_start(self, info: Any, now: float) -> None:
        """Count a run whose session start failed once with its own timed-out start.

        A run keeps the id of the timed-out ``session/new`` its session start failed
        with (``_timed_out_start_sample``, set by ``acquire_session`` and reset for
        every execution); a run that got its session keeps none. Only that record
        pairs, and only while it is in the window; a run without one is a timeout of
        its own.
        """
        own = getattr(info, "_timed_out_start_sample", 0)
        if not isinstance(own, int) or own <= 0:
            return
        since = now - WINDOW_SECS
        for start in reversed(self._evidence.starts):
            if start.t < since:
                return
            if start.sample_id == own:
                start.paired = start.attributable
                return

    def _stalled_running(self) -> int:
        agents = getattr(self._manager, "_agents", None)
        if not isinstance(agents, dict):
            return 0
        return sum(
            1
            for info in agents.values()
            if not getattr(info, "done", False) and getattr(info, "stalled", False)
        )

    def _ingest_runner_lane(self) -> tuple[int, int, int]:
        """Fold the runner lane (workflow ``ctx.agent()`` / TaskRunner steps)
        into the exec track's evidence.

        Returns ``(running, waiting, completions_delta)``: lane occupancy as
        demand and the lane completions since the previous tick. The lane is a
        SEPARATE admission point from the sub-agent manager -- a workflow agent
        holds a lane slot, a sub-agent holds a manager slot, never both -- so
        this evidence adds to the manager's rather than overlapping it, and
        nothing is counted twice.

        A lane completion is a committed ``done`` (``RunnerLane.settled_ok``),
        never a grant; attributable lane failures reach the controller through
        ``record_start`` already, so this never feeds the timeout signal.
        """
        if self._read_runner_lane is None:
            return (0, 0, 0)
        try:
            stats = self._read_runner_lane()
        except Exception:
            logger.debug("adaptive: runner lane read failed", exc_info=True)
            return (0, 0, 0)
        if not isinstance(stats, dict):
            return (0, 0, 0)
        running = max(0, _as_int(stats.get("running"), 0))
        waiting = max(0, _as_int(stats.get("waiting"), 0))
        settled_ok = max(0, _as_int(stats.get("settled_ok"), 0))
        base = self._lane_completions_base
        if base < 0 or settled_ok < base:
            # First reading, or a fresh lane after a re-wire: seed the base and
            # credit nothing this tick -- a completion from before the
            # controller watched is not evidence about the present.
            self._lane_completions_base = settled_ok
            return (running, waiting, 0)
        delta = settled_ok - base
        self._lane_completions_base = settled_ok
        self._lane_completions_total += delta
        return (running, waiting, delta)

    # -- observability -------------------------------------------------------

    @property
    def policy(self) -> AdaptivePolicy:
        return self._policy

    @property
    def enabled(self) -> bool:
        return self._enabled

    def state(self) -> dict[str, Any]:
        """Structured state for ``resource_status`` and the dashboard."""
        now = self._clock()
        last = self._samples[-1] if self._samples else None
        snapshot = self._policy.snapshot()
        if not self._enabled:
            # Off, the user's max is the cap in force, and a disabled tick never
            # refreshes the policy's ceiling: a live agent.max_subagents edit
            # reaches only the manager, so read it there.
            snapshot["exec_ceiling"] = max(1, int(self._manager.user_max_concurrent))
        cut = snapshot.get("last_cut")
        if isinstance(cut, dict):
            # The policy stamps a cut with the SAMPLE clock (this controller's
            # ``_clock``, monotonic); a reader outside the process needs an age.
            try:
                cut["age_secs"] = round(max(0.0, now - float(cut["t"])), 1)
            except (KeyError, TypeError, ValueError):
                pass
        # Pressure at the floor or inside the cooldown cuts nothing, so the cut's
        # age alone would read sustained pressure as past.
        pressure_t = snapshot.pop("last_exec_pressure_t", None)
        snapshot["exec_pressure_age_secs"] = (
            round(max(0.0, now - float(pressure_t)), 1)
            if isinstance(pressure_t, (int, float))
            else None
        )
        health = None
        thresholds = HealthThresholds.for_cadence(self._sample_secs)
        if last is not None:
            health = health_telemetry(last, thresholds, now=now)
        return {
            "enabled": self._enabled,
            "sample_secs": self._sample_secs,
            "ticks": self._ticks,
            "counts": dict(self._counts),
            "applied_exec_cap": self._applied_exec,
            "applied_gate_cap": self._applied_gate,
            "gate_pending": self._gate_pending,
            "last_error": self._last_error,
            "health": (
                {
                    "signals": sorted(health.signals),
                    "stale": health.stale,
                    "age_secs": round(health.age_secs, 1),
                    "max_age_secs": round(thresholds.sample_max_age_secs, 1),
                    "cron_collision_suspected": health.cron_collision_suspected,
                    "renderer_suspected": health.renderer_suspected,
                }
                if health is not None
                else None
            ),
            "last_sample": (
                {
                    "loop_lag_ms": round(last.loop_lag_ms, 1),
                    "free_mem_mb": round(last.free_mem_mb, 1),
                    "rss_mb": round(last.rss_mb, 1),
                    "active_sessions": last.active_sessions,
                    "cron_queue_depth": last.cron_queue_depth,
                    "cpu_pressure": round(last.cpu_pressure, 3),
                    "sample_age_secs": round(health.age_secs, 1) if health is not None else 0.0,
                    "fd_count": last.fd_count,
                    "running": last.running,
                    "saturating": last.saturating,
                    "queued": last.queued,
                    "attributable_timeout_rate": round(last.attributable_timeout_rate, 3),
                    "completion_rate": round(last.completion_rate, 3),
                    "throttled_providers": sorted(last.per_provider_429),
                }
                if last
                else None
            ),
            "recent_decisions": list(self._recent),
            **snapshot,
        }


# -- process-wide registry for resource_status -------------------------------
#
# The gateway owns exactly one controller. ``resource_status`` (and the MCP
# tool behind it) reads it here so the module stays import-cheap and free of a
# gateway import. This is gateway-process state, not per-caller data.

_current: Optional[AdaptiveController] = None


def register(controller: Optional[AdaptiveController]) -> None:
    global _current
    _current = controller


def current() -> Optional[AdaptiveController]:
    return _current


def current_state() -> Optional[dict[str, Any]]:
    ctl = _current
    return ctl.state() if ctl is not None else None


# -- helpers -----------------------------------------------------------------


def _percentile(sorted_values: list[float], q: float) -> float:
    """Nearest-rank percentile of an already sorted list; 0.0 when empty."""
    if not sorted_values:
        return 0.0
    rank = math.ceil(q * len(sorted_values))
    return float(sorted_values[max(0, min(len(sorted_values) - 1, rank - 1))])


def _as_int(value: object, default: int) -> int:
    try:
        return int(value)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return default


def _with_ceiling(params: PolicyParams, ceiling: int) -> PolicyParams:
    return replace(params, exec_ceiling=max(1, ceiling))


__all__ = [
    "ATTRIBUTABLE_MARKERS",
    "AdaptiveController",
    "ExecActuator",
    "HostSample",
    "LaneReader",
    "classify_run_outcome",
    "current",
    "current_state",
    "probe_host",
    "register",
]
