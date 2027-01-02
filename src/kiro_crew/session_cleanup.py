"""Periodic cleanup and watchdog policy for session lifecycle management.

The :class:`SessionCleanup` service owns cleanup-loop state while the
``SessionManager`` facade remains the authority for the session registry and
all lifecycle mutations.  Calls back into the manager deliberately use the
facade's legacy method names: tests and integrations replace those methods on
individual manager instances, so late owner lookup is part of the compatibility
contract.

Dependencies whose defining names are patchable in ``kiro_crew.session`` are
injected as forwarding callables.  The facade must resolve those names when a
call is made rather than capture their values during construction.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, MutableMapping
from concurrent.futures import Executor
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from kiro_crew import session_cleanup_idle as _sc_idle
from kiro_crew import session_cleanup_leftovers as _leftovers
from kiro_crew import session_cleanup_reconcile as _sc_reconcile
from kiro_crew import session_cleanup_spare as _spare
from kiro_crew import session_cleanup_sweeps as _sc_sweeps
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.metrics.events import SESSION_RUNTIME_RECONCILE
from kiro_crew.process_identity import (
    audit_kill_decision,
    audit_kill_phase,
    teardown_barriers,
)
from kiro_crew.runtime_ownership import authorize_runtime_kill
from kiro_crew.runtime_reconcile import build_reconciler
from kiro_crew.session_background_hold import background_hold_secs, hold_expired_reason
from kiro_crew.session_idle_clock import SweepTally as _SweepTally
from kiro_crew.session_idle_clock import idle_limit as _idle_limit
from kiro_crew.session_idle_clock import last_activity as _last_activity
from kiro_crew.session_parts.policy import BACKGROUND_KEY
from kiro_crew.session_parts.provider_probes import _watchdog_handle_of
from kiro_crew.session_rss_rebound import (
    RssFootprint,
    RssHold,
    RssRecycle,
    judge_rss_reading,
    last_release_by_pid,
    prune_rss_records,
    reading_settling,
    rss_recycle_reason,
)
from kiro_crew.watchdog import SessionWatchdog

if TYPE_CHECKING:
    from kiro_crew.providers.base import LLMProvider
    from kiro_crew.session_hibernate import Hibernated


#: Caller name on this module's kill-decision audit rows.
_SWEEP = "session_cleanup sweep"

#: Hard ceiling multiplier on ``rss_max_mb`` that the hold cannot override.
#: The hold's clock restarts on every launch, so an agent that keeps launching
#: background work -- possibly steered to by injected content -- renews it
#: forever and the time bound alone does not bound memory. Inside the hold
#: the RSS recycle therefore still proceeds once the tree exceeds this multiple
#: of the configured ceiling, and the notice names the launched work that may
#: have been stopped (only this recycle does: one let through past the hold
#: presumed the work finished, so its notice stays plain).
#: Why 2x: the reported workflow trees read 2398-2641 MB against
#: a 1536 MB ceiling, so the hold must survive an ordinary workflow
#: at ~1.6-1.7x while still cutting off a runaway before it grows unbounded.
HARNESS_BACKGROUND_WORK_HARD_CEILING_FACTOR = 2


class ShutdownSignal(Protocol):
    """The subset of ``asyncio.Event`` used by the cleanup loop."""

    def is_set(self) -> bool: ...

    def wait(self) -> Awaitable[bool]: ...


class SessionEntry(Protocol):
    """Registry entry shape consumed by cleanup policy."""

    provider: LLMProvider
    semaphore: asyncio.BoundedSemaphore
    last_used: float


class StatsPort(Protocol):
    def inc_session_cleaned(self) -> None: ...


class SelPort(Protocol):
    def log_api_access(
        self,
        *,
        caller: str,
        operation: str,
        outcome: str,
        source: str = "",
        resources: str = "",
        error: str = "",
        critical: bool = False,
    ) -> None: ...


class CleanupOwner(Protocol):
    """SessionManager operations and state retained across this boundary."""

    _cfg: Any
    _sessions: MutableMapping[str, SessionEntry]
    _lock: asyncio.Lock
    _draining_bg_runtimes: list[Any]
    _bg_runtime_lock: asyncio.Lock
    _pool_sweep_pids: set[int]
    _watchdog: SessionWatchdog
    on_session_expire: Callable[[str], None] | None
    on_stuck_turn: Callable[[str, float], None] | None
    on_idle_expired: Callable[[str], None] | None
    on_rss_hold: Callable[[str, RssHold], None] | None

    async def _cleanup_loop(self) -> None: ...

    async def _expire_idle(self, timeout_secs: int) -> None: ...

    async def _reap_drained_bg_runtimes_locked(self) -> None: ...

    async def _reap_idle_stale_bg_runtime(self) -> bool: ...

    def get_pid(self, key: str) -> int | None: ...

    async def reset(
        self,
        key: str,
        *,
        expect_session: SessionEntry | None = None,
        skip_if_busy: bool = False,
        skip_if_injecting: bool = False,
        clear_conversation: bool = False,
        ends_conversation: bool = False,
        refuse_if: Callable[[], bool] | None = None,
    ) -> bool: ...

    async def _fire_recycle_callback(self, key: str, *, reason: str) -> None: ...

    def _pool_pids(self) -> set[int]: ...

    def _spare_pid_providers(self) -> list[tuple[int, Any]]: ...
    def _remove_pooled_providers_by_pid(self, pids: set[int]) -> list[tuple[int, Any]]: ...
    async def _discard_pool_provider(self, provider: Any, context: str) -> None: ...
    def _schedule_replenish(self) -> None: ...

    def _in_flight_pids(self) -> set[int]: ...

    def _companion_runtime_pids(self) -> set[int]: ...


ActivePidCollector = Callable[
    [MutableMapping[str, SessionEntry]],
    tuple[set[int], bool],
]
PeriodicPidSweep = Callable[[int, set[int]], tuple[set[str], list[int]]]
PidWriteback = Callable[[int, list[int], set[str]], int]


def _no_attached_subagents(key: str) -> bool:
    """Default sub-agent probe: a manager with no dashboard has no children."""
    return False


def _no_pending_injection(key: str) -> bool:
    """Default injection probe: a manager with no gateway injects nothing."""
    return False


def _no_background_launch(provider: LLMProvider) -> tuple[float, str] | None:
    """Default background-launch probe: no provider reports a launch."""
    return None


@dataclass(slots=True)
class CleanupState:
    """Mutable state exclusively owned by :class:`SessionCleanup`."""

    cleanup_task: asyncio.Task[Any] | None = None
    rss_max_mb: int = 0
    idle_sweep_enabled: bool = False
    idle_timeout: int = 0
    # The (timeout_secs, watchdog_rss_max_mb) pair the policy was last derived
    # from, as configured; transitions are logged only when it moves.
    idle_policy_source: tuple[int, int] | None = None
    # When the work probe last failed loudly. A probe that raises keeps every
    # candidate it is asked about, on the idle sweep and the RSS recycle alike,
    # so a probe raising system-wide holds every reap; that is visible at WARNING
    # at most once per ``PROBE_FAILURE_WARN_INTERVAL_SECS`` across all keys,
    # never once per candidate per tick.
    probe_failure_warned_at: float | None = None
    # Session key -> its last RSS recycle, kept for ``RSS_REBOUND_WINDOW_SECS``
    # and judged by ``session_rss_rebound`` at every later crossing by that key.
    rss_recycled: dict[str, RssRecycle] = field(default_factory=dict)
    #: Hibernated session key -> what its expiry is judged by (``session_hibernate``).
    hibernated: dict[str, Hibernated] = field(default_factory=dict)
    # Runtime pid -> the tree the watchdog found it at (``session_rss_rebound``).
    rss_footprints: dict[int, RssFootprint] = field(default_factory=dict)
    #: Engine pid -> when it was first read over its ceiling, and the size up to which a
    #: running job keeps its chat there, while it still is over
    #: (``session_rss_drain_fabric``; empty with the runtime fabric off).
    rss_over: dict[int, tuple[float, int]] = field(default_factory=dict)
    # Busy session key -> leftover pids last reported this turn (session_cleanup_leftovers).
    leftover_noticed: dict[str, frozenset[int]] = field(default_factory=dict)
    # When the agent-scope reap hook last failed loudly. A failure there stops
    # every scope from being reclaimed, so it surfaces at WARNING at most once
    # per ``PROBE_FAILURE_WARN_INTERVAL_SECS``; a clean pass re-arms it.
    scope_reap_failure_warned_at: float | None = None
    stuck_reported: dict[str, float] = field(default_factory=dict)
    last_pycache_gc: float | None = None
    # When the session-token mapping prune last ran (``SESSION_TOKEN_PRUNE_INTERVAL_SECS``).
    last_session_token_prune: float | None = None
    active_dashboard_slots: set[str] | None = None
    # Every session key a dashboard slot has owned since boot, which is what
    # makes "this session's owner is gone" answerable for a key of ANY shape.
    # ``active_dashboard_slots`` alone cannot answer it: absence from that set
    # is equally true of a session that never had a slot and is legitimately
    # running without one (a cron fire, a task step, a hook), so reaping on
    # absence alone would kill live work. A key recorded here and now absent
    # from the live set had an owner and lost it. Channel-owned keys are
    # deliberately never recorded: a tab viewing a Slack thread does not own it.
    # Pruned every sweep to the keys that still have a live session OR a slot
    # open right now, so it is bounded by the union of those two sets. An open
    # slot's key is kept even with no session yet, because a slot publishes its
    # linked key before the first turn creates that session.
    slot_owned_keys: set[str] = field(default_factory=set)
    watchdog: SessionWatchdog | None = None
    # The runtime reconciler, retained across ticks because its two-pass
    # confirmation IS its state: a process unowned once is remembered, and only
    # one remembered from the previous pass may be killed. Rebuilding it per tick
    # would make every pass a first pass and nothing would ever be reclaimed.
    # Typed loosely so this module need not import the reconciler at load.
    runtime_reconciler: Any = None
    # The pid union for the CURRENT reconcile pass, taken on the event loop and
    # frozen before the pass is dispatched to a worker thread. It is stored rather
    # than passed because the reconciler outlives any one tick: the pass reads
    # whatever this tick put here, so the union is still re-read every pass, but
    # the read that gathers it happens where it is legal. Reading it from the
    # worker would drain the warm pool's asyncio.Queue off-loop.
    runtime_reconcile_active: frozenset[int] = frozenset()
    # When the reconciler last refused a pass at WARNING, and the reason it
    # carried, so a persistent refusal surfaces once instead of once per tick
    # while a NEW reason re-warns at once and a resumed supported pass logs a
    # recovery. A refusal disables reclamation and stops the SLI publishing;
    # reported only at debug (the previous behaviour) it left the reconciler
    # silently inert behind one debug line. ``None`` reason means "not currently
    # refusing"; the two move together.
    reconcile_refusal_warned_at: float | None = None
    reconcile_refusal_reason: str | None = None


@dataclass(frozen=True, slots=True)
class CleanupDeps:
    """Patch-aware dependencies for periodic session cleanup."""

    logger: logging.Logger
    get_shutdown_signal: Callable[[], ShutdownSignal]
    get_maintenance_executor: Callable[[], Executor]
    get_subprocess_executor: Callable[[], Executor]
    cleanup_orphaned_mcp_servers: Callable[[], int]
    cleanup_orphaned_session_roots: Callable[[], int]
    cleanup_stale_sandbox_profiles: Callable[[], int]
    prune_session_pid_mappings: Callable[[], int]
    # Removes ``session_token_*.sig`` identity mappings past their age limit;
    # answers how many. See ``session_pid._prune_stale_session_token_files``.
    prune_session_token_mappings: Callable[[], int]
    prune_member_pid_bindings: Callable[[], int]
    # Removes staging temps a killed writer left in the sessions directory and
    # unheld lock sentinels whose transcript is gone; answers how many. See
    # ``session_staging_sweep``.
    sweep_session_staging_temps: Callable[[], int]
    # Rotates the bundled shell-audit hook's ``audit.log`` once it reaches its
    # cap; answers whether this call moved it aside. See ``shell_audit_log``.
    rotate_shell_audit_log: Callable[[], bool]
    prune_pycache: Callable[[], tuple[int, int]]
    collect_active_pids: ActivePidCollector
    periodic_pid_sweep: PeriodicPidSweep
    kill_confirmed_and_writeback: PidWriteback
    find_orphan_mcp_candidates: Callable[[set[int]], list[int]]
    kill_orphan_mcps: Callable[[list[int]], int]
    # Linux/systemd agent-scope reaper. Takes the live provider PID set and
    # returns a summary object exposing ``.reclaimed`` (int). Typed loosely so
    # this module need not import ``session_scope_reap`` at module load.
    reap_agent_scopes: Callable[[set[int]], Any]
    build_child_map: Callable[[], dict[int, list[int]]]
    rss_mb_from_tree: Callable[[int, dict[int, list[int]]], int]
    get_session_rss_mb: Callable[[int], int]
    is_windows: Callable[[], bool]
    getpid: Callable[[], int]
    monotonic: Callable[[], float]
    stats_factory: Callable[[], StatsPort]
    sel_factory: Callable[[], SelPort]
    provider_has_active_turn: Callable[[LLMProvider], bool]
    emit_counter: Callable[[str, dict[str, str | int | bool | float]], None]
    get_persistent_keys: Callable[[], frozenset[str]]
    idle_kept_keys: Callable[[], frozenset[str]]  # the ones the idle sweep never ends
    get_channel_prefix: Callable[[], str]
    get_stuck_turn_report_secs: Callable[[], float]
    get_pycache_gc_interval_secs: Callable[[], float]
    get_session_idle_expired_event: Callable[[], str]
    # Whether *key* has sub-agent work attached (running, queued, or a
    # completion delivery in flight). With session sharing on, children run on
    # the parent's runtime after the parent's own turn ends, so the busy
    # semaphore alone cannot see them. Defaults to "no children" so a manager
    # without a dashboard keeps its existing behaviour. The answer may be an
    # AWAITABLE: the dashboard's probe reads the task store, and the sweep
    # asking is on the gateway loop.
    has_attached_subagents: Callable[[str], bool | Awaitable[bool]] = _no_attached_subagents
    # Whether a completion injection is in flight for *key*: a turn already
    # committed to that session whose semaphore is NOT held yet, because the
    # store read that precedes ``get_or_create`` is awaited first. The gateway
    # honours this counter at its own three reset sites; the sweep is the fourth
    # resetter and needs the same fact. Synchronous -- it reads one counter --
    # and defaults to "nothing injecting" so a manager without a gateway keeps
    # its existing behaviour.
    has_pending_injection: Callable[[str], bool] = _no_pending_injection
    # ``(seconds since, description)`` of the newest work the session's harness
    # launched to keep running after the prompt returned, or ``None``. A free
    # semaphore only proves Kiro Crew's own prompt returned, and this is the only
    # witness to that work. Synchronous -- it reads one record -- and defaults
    # to "nothing launched" so a manager without ACP providers is unchanged.
    provider_background_launch: Callable[[LLMProvider], tuple[float, str] | None] = (
        _no_background_launch
    )
    idle_held_keys: Callable[[], frozenset[str]] = frozenset  # SessionManager.set_idle_hold
    # SessionManager.set_rss_job_relief: True when a background job was stopped instead.
    rss_job_relief: Callable[[str, int, int, int], bool] = lambda _k, _rss, _lim, _pid: False


class SessionCleanup:
    """Coordinate cleanup hooks, sweeps, and idle-expiry policy."""

    # Upper bound on one sleep of the cleanup loop, so a lowered idle timeout
    # is adopted within this many seconds regardless of the previous interval.
    POLICY_REFRESH_SECS = 60.0
    # Floor between two WARNING lines about a work probe that cannot answer.
    # Fail-closed means a broken probe silently holds every idle, orphan and
    # RSS reap, so it must surface above debug -- but one line per candidate
    # per tick is the noise this bound exists to prevent.
    PROBE_FAILURE_WARN_INTERVAL_SECS = 3600.0

    # Floor between two WARNING lines about a reconcile pass that refuses. A
    # refusal disables both reclamation directions and stops the liveness SLI
    # publishing for as long as the unreadable source stays unreadable, so it
    # must surface above debug -- but the reconciler ticks on the cleanup
    # cadence, so one line per tick for a condition that persists for minutes is
    # the noise this bound exists to prevent. A CHANGE of reason bypasses the
    # floor and re-warns at once, because a new failure is a new event.
    RECONCILE_REFUSAL_WARN_INTERVAL_SECS = 3600.0

    # Ceiling on the tick interval itself.
    #
    # One tick drives the idle-expiry hook AND every housekeeping sweep in
    # ``_run_cleanup_ticks``: orphaned session roots, tracked PIDs, untracked
    # MCP servers, sandbox artifacts. Deriving that interval from
    # ``session.timeout_secs`` alone couples the housekeeping cadence to a
    # setting that is about something else, and couples it the wrong way round:
    # ``timeout_secs=86400`` yields an ``86400 // 6`` = 4-hour tick, while
    # DISABLING idle expiry (``timeout_secs=0``) yields 300 s. Without a ceiling,
    # asking for long-lived sessions buys slower orphan cleanup than switching
    # the idle sweep off entirely.
    #
    # ``session_parts/sweeps.py``'s module map states the intended cadence --
    # "``_expire_idle()`` -- **periodic** (every ~5 min)" -- which is this
    # ceiling. Capping cannot expire a session early: ``_expire_idle_hook``
    # passes ``state.idle_timeout``, so the timeout decides WHEN a session is
    # stale and the interval only decides how often the question is asked.
    MAX_TICK_INTERVAL_SECS = 300.0

    def __init__(
        self,
        owner: CleanupOwner,
        deps: CleanupDeps,
        *,
        state: CleanupState,
    ) -> None:
        self._owner = owner
        self._deps = deps
        if state.watchdog is None:
            raise ValueError("cleanup state requires a watchdog")
        self.state = state

    # Compatibility-shaped accessors preserve the legacy manager state seams.
    # Mutable objects are returned directly rather than copied.
    @property
    def _cleanup_task(self) -> asyncio.Task[Any] | None:
        return self.state.cleanup_task

    @_cleanup_task.setter
    def _cleanup_task(self, value: asyncio.Task[Any] | None) -> None:
        self.state.cleanup_task = value

    @property
    def _rss_max_mb(self) -> int:
        return self.state.rss_max_mb

    @_rss_max_mb.setter
    def _rss_max_mb(self, value: int) -> None:
        self.state.rss_max_mb = value

    @property
    def _idle_sweep_enabled(self) -> bool:
        return self.state.idle_sweep_enabled

    @_idle_sweep_enabled.setter
    def _idle_sweep_enabled(self, value: bool) -> None:
        self.state.idle_sweep_enabled = value

    @property
    def _idle_timeout(self) -> int:
        return self.state.idle_timeout

    @_idle_timeout.setter
    def _idle_timeout(self, value: int) -> None:
        self.state.idle_timeout = value

    @property
    def _stuck_reported(self) -> dict[str, float]:
        return self.state.stuck_reported

    @_stuck_reported.setter
    def _stuck_reported(self, value: dict[str, float]) -> None:
        self.state.stuck_reported = value

    @property
    def _last_pycache_gc(self) -> float | None:
        return self.state.last_pycache_gc

    @_last_pycache_gc.setter
    def _last_pycache_gc(self, value: float | None) -> None:
        self.state.last_pycache_gc = value

    @property
    def _active_dashboard_slots(self) -> set[str] | None:
        return self.state.active_dashboard_slots

    @_active_dashboard_slots.setter
    def _active_dashboard_slots(self, value: set[str] | None) -> None:
        self.state.active_dashboard_slots = value

    @property
    def _watchdog(self) -> SessionWatchdog:
        watchdog = self.state.watchdog
        if watchdog is None:  # pragma: no cover - constructor establishes this invariant
            raise RuntimeError("cleanup watchdog is not initialized")
        return watchdog

    @_watchdog.setter
    def _watchdog(self, value: SessionWatchdog) -> None:
        self.state.watchdog = value

    def start_cleanup(self) -> None:
        """Start the single cleanup task if none is currently live."""
        task = self.state.cleanup_task
        if task is None or task.done():
            self.state.cleanup_task = asyncio.create_task(self._owner._cleanup_loop())

    def cancel_cleanup(self) -> None:
        """Request cleanup-loop cancellation, preserving legacy task ownership."""
        if self.state.cleanup_task:
            self.state.cleanup_task.cancel()

    _expire_idle_hook = _sc_idle._expire_idle_hook

    _bg_drain_reap_hook = _sc_reconcile._bg_drain_reap_hook
    _orphan_mcp_hook = _sc_reconcile._orphan_mcp_hook
    _reap_agent_scopes_hook = _sc_reconcile._reap_agent_scopes_hook

    def _sessions_on_pid(self, pid: int) -> list[str]:
        """The session keys whose provider is running on *pid*.

        Read WITHOUT the registry lock, from the reconciler's worker thread. The
        lock is an ``asyncio`` lock and cannot be taken off-loop at all, and a
        reporting question must not be the thing that queues behind a live turn's
        registration. ``list()`` takes a snapshot so a concurrent registration
        cannot resize the mapping mid-iteration; a key that changes hands inside
        the read costs one misaddressed notification and never a signal.
        """
        keys: list[str] = []
        for key in list(self._owner._sessions):
            try:
                if self._owner.get_pid(key) == pid:
                    keys.append(key)
            except Exception:
                # A key whose pid cannot be read is not matched.
                continue
        return keys

    _reconcile_kill_budget = _sc_reconcile._reconcile_kill_budget

    async def _reconcile_runtimes_hook(self) -> None:
        """Compare the kernel's process list with this gateway's records.

        Every other sweep on this tick asks a record whether a pid is still
        needed. This one asks the kernel what exists and acts on the two
        disagreements: a live process no record claims, and a record naming a
        process that is gone. It publishes both counts whether or not it acted,
        because a leak that is merely counted is still a leak an operator can see.

        The reconciler object is built once and kept on the cleanup state: the
        two-pass confirmation that stops it killing a process whose registration
        is still in flight is that object's memory of the previous pass.

        Blocking work -- ``cgroup.procs`` reads, ``/proc`` reads, the signals --
        runs on the maintenance executor, exactly like the scope reaper and for
        the same reason: these are filesystem reads over same-uid agent-writable
        paths, and doing them on the event loop parks the gateway.

        The pid union is therefore taken HERE, on the loop, and handed to the pass
        as a frozen set. It cannot be read from the worker: ``_pool_pids`` drains
        the warm pool's ``asyncio.Queue`` with ``get_nowait`` and puts every entry
        back, which is safe only on the loop that owns the queue. From a thread it
        races the refill check, and a refill that sees a momentarily empty pool
        spawns runtimes to fill one that was never empty.
        """
        try:
            loop = asyncio.get_running_loop()
            # On the loop, before anything is dispatched to the executor.
            active_now, union_complete = self._active_pids()
            if not union_complete:
                # The same completeness rule the membership read inside the pass
                # imposes on itself: a partial union makes a live runtime look
                # unowned, and that is the one input that turns this reconciler
                # into the leak it exists to report. Housekeeping deferred one
                # tick costs nothing that killing a live runtime would not cost
                # more.
                #
                # This is the SAME silent-inert condition a ``run_once`` refusal
                # is -- the pass produces no reading and publishes no counts -- so
                # it goes through the same warn-once ledger and not a bare debug
                # line. Its reason is distinct, so it is its own transition: a
                # gateway stuck here and a gateway stuck on an unreadable source
                # are two different faults an operator must tell apart, and the
                # next supported pass clears whichever one was standing.
                self._note_reconcile_refusal("the active-pid union is incomplete")
                return
            snapshot = frozenset(active_now)
            self.state.runtime_reconcile_active = snapshot
            reconciler = self.state.runtime_reconciler
            if reconciler is None:
                # Both seams are bound to THIS cleanup service rather than
                # captured values: the union seam reads whatever snapshot this
                # tick stored, and the notification resolves the session keys as
                # they are at the moment a death is found. The loop is captured
                # because the notification is raised from a worker thread and has
                # to be handed back to the loop that owns the callback.
                reconciler = build_reconciler(
                    active_pids=lambda: set(self.state.runtime_reconcile_active),
                    notify_dead=lambda pid: self._note_dead_runtime(pid, loop),
                )
                self.state.runtime_reconciler = reconciler
            # Adopted before every pass, not frozen into the instance that is
            # retained for the gateway's life: the two-pass confirmation is that
            # instance's state, so it cannot be rebuilt to pick up a config write,
            # and arming or disarming the kill arm must not need a restart. Same
            # schedule and same live-config source as ``_adopt_idle_policy``.
            reconciler.set_max_kills(self._reconcile_kill_budget())
            reading = await loop.run_in_executor(
                self._deps.get_maintenance_executor(),
                reconciler.run_once,
            )
            if not reading.supported:
                self._note_reconcile_refusal(reading.reason or "unsupported")
                return
            self._clear_reconcile_refusal()
            # Each field as "nonzero", never the raw count: a series is kept per
            # attribute set for the process's life, and a byte sum or pid count
            # would open a new one on nearly every pass. The leaked counts stay
            # on the reading the dashboard serves; five others are in the summary
            # line below.
            self._deps.emit_counter(
                SESSION_RUNTIME_RECONCILE,
                {k: bool(v) for k, v in reading.as_counter_fields().items()},
            )
            if reading.unowned_alive or reading.owned_dead:
                # ``would_kill`` belongs beside the other four: it is the number an
                # operator reads to decide whether to change the budget, and a
                # summary that published the whole unclaimed population without it
                # cannot tell "nothing to reclaim" from "candidates are sitting
                # here and the budget is withholding them".
                #
                # WARNING only when the pass acted or is withholding an action: a
                # kill, a would-be kill, or a retracted record. A population that is
                # all permanently withheld (long-lived tool work, app backends) or
                # all "not mine to retract" reads the same every tick, and at
                # WARNING it was a line per tick for the gateway's life. The
                # counter above still carries every field, as a nonzero flag, on
                # every supported pass.
                acted = reading.killed or reading.would_kill or reading.forgotten
                self._deps.logger.log(
                    logging.WARNING if acted else logging.DEBUG,
                    "Runtime reconcile: unowned_alive=%d owned_dead=%d "
                    "(killed %d, would_kill %d, retracted %d)",
                    reading.unowned_alive,
                    reading.owned_dead,
                    reading.killed,
                    reading.would_kill,
                    reading.forgotten,
                )
        except Exception:
            # Best-effort, like the sweeps either side of it.
            self._deps.logger.debug("runtime reconcile hook failed", exc_info=True)

    _note_reconcile_refusal = _sc_reconcile._note_reconcile_refusal
    _clear_reconcile_refusal = _sc_reconcile._clear_reconcile_refusal
    _note_dead_runtime = _sc_reconcile._note_dead_runtime

    def session_runtime_pids(self) -> list[tuple[str, int, SessionEntry]]:
        """(key, runtime pid, session) per live session, under owner._lock; RSS tick + memory guard."""
        pairs = ((k, self._owner.get_pid(k), s) for k, s in self._owner._sessions.items())
        return [(k, pid, s) for k, pid, s in pairs if pid is not None]

    async def _rss_threshold_check(self) -> None:
        if not self.state.rss_max_mb:
            return

        now = self._deps.monotonic()

        # A session with a turn in flight is never recycled; it is only reported
        # (``session_cleanup_leftovers.report_busy_sessions``). One whose recorded pid
        # names another process is left out; an unknown one is kept but never measured.
        candidates: list[tuple[str, int, SessionEntry]] = []
        busy: list[tuple[str, int, SessionEntry]] = []
        persistent_keys = self._deps.get_persistent_keys()
        channel_prefix = self._deps.get_channel_prefix()
        async with self._owner._lock:
            for key, pid, session in self.session_runtime_pids():
                if key in persistent_keys or key.startswith(channel_prefix):
                    continue
                if _leftovers.holds_own_runtime(pid, session) is False:
                    continue
                (busy if session.semaphore.locked() else candidates).append((key, pid, session))
        prune_rss_records(self.state, now, {pid for _key, pid, _session in candidates + busy})

        # The warm-pool spare is owned by no session, so its own pass
        # (``session_cleanup_spare``) measures and recycles it off the same snapshot.
        spare_providers = _spare.spare_providers_over_ceiling_eligible(self)
        victims: list[tuple[str, int, int, int, SessionEntry, int]] = []
        loop = asyncio.get_running_loop()
        measure: Callable[[int], int] | None = None
        if candidates or spare_providers or busy:
            measure = await _spare.build_rss_measure(self, loop)
        # A RUNTIME's tree, so measured once per runtime, not per co-tenant session.
        # Cached within the tick only: the next tick re-measures, as the tree grows.
        rss_by_pid: dict[int, int] = {}
        if candidates and measure is not None:
            released = last_release_by_pid((pid, s.last_used) for _k, pid, s in candidates)
            for key, pid, session in candidates:
                rss = await _leftovers.own_tree_mb(self, pid, session, measure, rss_by_pid, loop)
                if rss is None:
                    continue
                ceiling, quiet = _spare.rss_limit_for(self, pid), now - released[pid]
                if runtime_fabric_on():
                    from kiro_crew.session_rss_drain_fabric import settled_quiet  # noqa: PLC0415

                    quiet = settled_quiet(self, pid, rss, quiet, now)
                if reading_settling(key, quiet, rss, ceiling, self._deps.logger):
                    continue
                limit = _spare.rss_limit_for(self, pid, rss)
                # ``None`` leaves the session running: it is under the ceiling, its
                # runtime's own footprint is over it, or recycling it cannot help.
                tell, log = self._owner.on_rss_hold, self._deps.logger
                state, tick = self.state, self.MAX_TICK_INTERVAL_SECS
                start = _leftovers.spawned_start_id(session)
                rebounds = judge_rss_reading(
                    state, key, pid, rss, limit, start, now=now, tick=tick, logger=log, notify=tell
                )
                if rebounds is not None:
                    victims.append((key, pid, rss, limit, session, rebounds))

        # One RECLAIM per runtime per tick. Every session on a process reads the same
        # figure, so recycling all of them would discard N sessions' work for one
        # process, which survives anyway while any tenant remains. Budgeted on a reset
        # that happened, not on an attempt: a declined victim has reclaimed nothing,
        # so a co-tenant is still eligible.
        # With the runtime fabric on an engine over its ceiling takes no chat back,
        # so there the pass moves every idle one (``session_rss_drain_fabric``).
        if runtime_fabric_on():
            from kiro_crew.session_rss_drain_fabric import (  # noqa: PLC0415
                idle_first,
                jobs_cut,
                jobs_of,
                moves_on,
            )

            victims = idle_first(self, victims)  # and none whose job is to end first
        recycled_pids: set[int] = set()
        for key, pid, rss, limit, session, rebounds in victims:
            if pid in recycled_pids and not (runtime_fabric_on() and moves_on(self, key, pid, now)):
                self._deps.logger.debug(
                    "RSS recycle: runtime %d already recycled a session this tick; "
                    "leaving co-tenant %s alone",
                    pid,
                    key,
                )
                continue
            try:
                before = await _leftovers.snapshot(self, pid, session, loop)
                # A free semaphore only proves the parent's OWN turn is over.
                # Sub-agents spawned by that turn keep running on this session's
                # runtime, so a reset here discards their work. reset() only
                # re-checks the semaphore under its lock; this is the sole
                # guard for attached children, so it runs as late as possible.
                if await self._has_attached_subagents(key):
                    self._deps.logger.debug(
                        "RSS recycle: session %s tree rss=%dMB exceeds %dMB "
                        "but has attached sub-agent work; skipping",
                        key,
                        rss,
                        limit,
                    )
                    continue
                # Ask the injection counter AGAIN, here. The wrapper above asks
                # it once before suspending on the sub-agent probe, so an
                # injection that STARTS inside that await is invisible to that
                # read -- the same window the orphan branch closes, and reachable
                # on this path for the same reason: while a completion injection
                # is committed to this session it holds no semaphore and has no
                # running child, so neither ``skip_if_busy`` nor
                # ``expect_session`` can see it. Synchronous by contract, and
                # nothing between here and ``reset`` may suspend.
                if self._injection_pending(key):
                    self._deps.logger.debug(
                        "RSS recycle: session %s began an injection mid-check; skipping",
                        key,
                    )
                    continue
                # The runtime can exit, and its pid be reused, during the awaits above.
                if not _leftovers.holds_own_runtime(pid, session):
                    continue
                # A chat with a running job keeps its session; one job stops instead.
                if self._deps.rss_job_relief(key, rss, limit, pid):
                    recycled_pids.add(pid)  # this runtime's one reclaim for the tick
                    self._deps.logger.warning("RSS recycle: %s stopped a job instead", key)
                    continue
                # The harness's own background work, which neither the semaphore nor the
                # sub-agent probe can see: Claude Code keeps a backgrounded command or
                # Workflow running in this tree after the prompt returned. A launch
                # inside the hold keeps the session; an older one is presumed finished.
                # The hold yields to the hard ceiling: every new launch refreshes its
                # clock, so a session that keeps launching work would otherwise keep
                # this check off while its tree grows without limit.
                # Synchronous, so the no-suspend window to ``reset`` holds.
                launch = self._harness_background_launch(session)
                hold = background_hold_secs(self._owner._cfg)
                if (
                    launch is not None
                    and launch[0] <= hold
                    and rss <= limit * HARNESS_BACKGROUND_WORK_HARD_CEILING_FACTOR
                ):
                    self._deps.logger.info(
                        "RSS recycle: session %s tree rss=%dMB exceeds %dMB but its "
                        "harness launched background work %.0fs ago (%s); skipping",
                        key,
                        rss,
                        limit,
                        launch[0],
                        launch[1],
                    )
                    continue
                jobs = jobs_of(key) if runtime_fabric_on() else []
                # reset revalidates both object identity and the busy semaphore
                # under its own lock after the unlocked RSS measurement, and
                # ``skip_if_injecting`` puts the counter read under that same
                # lock. The read above is a cheap early-out that also names its
                # own reason in the log; this one is the atomic answer, because
                # acquiring the lock suspends and an injection can begin there.
                recycled = await self._owner.reset(
                    key,
                    expect_session=session,
                    skip_if_busy=True,
                    skip_if_injecting=True,
                    refuse_if=lambda: not _leftovers.holds_own_runtime(pid, session),
                )
                if not recycled:
                    continue
                recycled_pids.add(pid)
                await _leftovers.end_after_recycle(self, key, pid, before, loop)
                self.state.rss_recycled[key] = RssRecycle(self._deps.monotonic(), rss, rebounds)
                self._deps.logger.warning(
                    "RSS recycle: session %s tree rss=%dMB exceeds %dMB",
                    key,
                    rss,
                    limit,
                )
                self._deps.stats_factory().inc_session_cleaned()
                reason = rss_recycle_reason(rss, limit, rebounds)
                # Name the launched work only while the launch is still inside
                # the hold — in practice, a hard-ceiling recycle. A recycle let
                # through PAST the hold just presumed that work finished (that
                # is what ending the hold means), and the record is never
                # cleared while the process lives, so warning "may have been
                # stopped" about a launch from hours ago would be permanent
                # noise on every later recycle.
                if launch is not None and launch[0] <= hold:
                    reason += (
                        "; background work its agent started earlier may have been "
                        f"stopped: {launch[1]}"
                    )
                if runtime_fabric_on():
                    reason += jobs_cut(jobs)
                await self._owner._fire_recycle_callback(key, reason=reason)
            except Exception:
                # One victim cannot suppress the rest of this tick.
                self._deps.logger.exception("RSS recycle failed for session %s", key)

        await _leftovers.report_busy_sessions(self, busy, measure, rss_by_pid, loop)
        _spare.note_tick_sizes(candidates + busy, rss_by_pid, self._owner._sessions)
        # The warm-pool spare(s): same ceiling and discard action, on a runtime no session owns.
        if spare_providers and measure is not None:
            await _spare.recycle_over_ceiling_spares(self, spare_providers, measure, loop)

    def _harness_background_launch(self, session: SessionEntry) -> tuple[float, str] | None:
        """*session*'s newest background launch as ``(seconds since, description)``.

        ``None`` means its harness launched nothing, or the provider cannot say.
        Not fail-closed, unlike the two probes below: no launch is the normal
        answer for every session that started no background work, and an
        unreadable one must not hold the memory ceiling off.
        """
        provider = getattr(session, "provider", None)
        if provider is None:
            return None
        try:
            return self._deps.provider_background_launch(provider)
        except Exception:
            self._deps.logger.debug("Background-launch probe failed", exc_info=True)
            return None

    _injection_pending = _sc_idle._injection_pending
    _has_attached_subagents = _sc_idle._has_attached_subagents

    _note_scope_reap_failure = _sc_reconcile._note_scope_reap_failure
    _note_probe_failure = _sc_reconcile._note_probe_failure

    async def _stuck_turn_check(self) -> None:
        try:
            stuck: list[tuple[str, float]] = []
            live_parks: dict[str, float] = {}
            async with self._owner._lock:
                for key, session in self._owner._sessions.items():
                    if not session.semaphore.locked():
                        continue
                    handle = _watchdog_handle_of(session.provider)
                    if handle is None:
                        continue
                    parked_for = getattr(handle, "parked_for_secs", None)
                    if not callable(parked_for):
                        continue
                    parked = float(parked_for())
                    since_attr = "parked_since"
                    if parked <= self._deps.get_stuck_turn_report_secs():  # time the first event
                        parked = float(getattr(handle, "first_event_wait_secs", lambda: 0.0)())
                        since_attr = "first_event_due_since"
                    if parked <= self._deps.get_stuck_turn_report_secs():
                        continue
                    if getattr(handle, "awaiting_permission", False):
                        continue
                    began = getattr(handle, since_attr, None)
                    ident = float(began) if isinstance(began, (int, float)) else parked
                    live_parks[key] = ident
                    if self.state.stuck_reported.get(key) == ident:
                        continue
                    stuck.append((key, parked))

            # The latch tracks park identity and is dropped as soon as a session
            # is no longer parked, allowing a later park to report again.
            self.state.stuck_reported = live_parks
            for key, parked in stuck:
                self._deps.logger.warning(
                    "Turn on session %s has not been pulled for %.0fs — its "
                    "consumer is parked or no first event came, so the in-band watchdog cannot run",
                    key,
                    parked,
                )
                if self._owner.on_stuck_turn:
                    try:
                        self._owner.on_stuck_turn(key, parked)
                    except Exception:
                        self._deps.logger.debug(
                            "on_stuck_turn callback failed",
                            exc_info=True,
                        )
        except Exception:
            self._deps.logger.exception("Cleanup loop: _stuck_turn_check crashed; continuing")

    _adopt_idle_policy = _sc_idle._adopt_idle_policy

    async def _cleanup_loop(self) -> None:
        interval = self._adopt_idle_policy()

        # One reclaim pass at START, and deliberately NOT awaited here. Every
        # other sweep in this loop is housekeeping that can wait an interval, but
        # this one reclaims the runtime-tmpfs entries whose exhaustion makes
        # `systemd-run --scope` fail, and a host in that state cannot spawn an
        # agent AT ALL -- so an update that installs the fix must apply it now,
        # not in 5-10 minutes. Fire-and-forget for two reasons: the loop's other
        # sweeps (idle sessions, PIDs, MCPs) must not queue behind it, and a pass
        # slowed by a pathological pile or a stalled filesystem must not be able
        # to keep this loop from ever starting. The work itself is bounded twice
        # over: it runs in the maintenance executor (never on the event loop) and
        # the sweep enforces its own wall-clock budget per pass, resuming on the
        # next tick. Cancelled on shutdown with the loop.
        boot_reclaim = asyncio.create_task(self._sweep_sandbox_artifacts())
        try:
            await self._run_cleanup_ticks(interval)
        finally:
            boot_reclaim.cancel()

    async def _run_cleanup_ticks(self, interval: float) -> None:
        # The sleep is chopped into short waits so a config write that shortens
        # ``session.timeout_secs`` is felt within one refresh cadence, not after
        # the old (possibly much longer) interval has run out. Each wake re-reads
        # the policy; when the interval moves, the next sweep is re-anchored to
        # the LAST sweep plus the new interval, so a lowered timeout can pull the
        # sweep forward and a raised one pushes it out.
        # Time is accounted from the waits this loop issued (a wait that timed
        # out slept for its timeout), not from the wall clock, so the cadence
        # is a property of the loop alone and a test can collapse the waits.
        remaining = interval
        while not self._deps.get_shutdown_signal().is_set():
            wait = min(max(remaining, 0.0), self.POLICY_REFRESH_SECS)
            try:
                await asyncio.wait_for(self._deps.get_shutdown_signal().wait(), timeout=wait)
                return
            except asyncio.TimeoutError:
                pass
            remaining -= wait

            fresh = self._adopt_idle_policy()
            if fresh != interval:
                remaining, interval = remaining - interval + fresh, fresh
            if remaining > 0:
                if runtime_fabric_on():
                    from kiro_crew.session_rss_drain_fabric import drain_pass  # noqa: PLC0415

                    await drain_pass(self)
                continue
            remaining = interval

            # Resolve through the facade so replacing the manager watchdog after
            # construction continues to affect the live cleanup task.
            await self._owner._watchdog.tick()
            await self._sweep_session_roots()
            await self._sweep_sandbox_artifacts()
            await self._sweep_session_pid_mappings()
            await self._maybe_sweep_session_token_mappings()
            await self._sweep_member_pid_bindings()
            await self._sweep_session_staging_temps()
            await self._sweep_shell_audit_log()
            await self._maybe_prune_pycache()
            await self._sweep_periodic_pids()
            await self._sweep_untracked_mcps()
            # LAST on the tick, deliberately. Every sweep above may retract a
            # record or end a process, so running the comparison after them means
            # it reconciles the state they left rather than the state they were
            # about to change -- and a disagreement it still finds is one no sweep
            # was able to resolve, which is exactly what the two counts are for.
            await self._reconcile_runtimes_hook()

    _sweep_session_roots = _sc_sweeps._sweep_session_roots
    _sweep_sandbox_artifacts = _sc_sweeps._sweep_sandbox_artifacts

    async def _sweep_session_pid_mappings(self) -> None:
        """Retract ``session_pid_<pid>`` mappings whose pid is dead or names no process.

        The pass removes an unsignalable pid's mapping, one absent from the
        thread-group-leaders snapshot whose per-pid re-read confirms it names no
        process, and one whose pid is LIVE but recycled: its recorded start token
        differs from the live one. Both resolvers refuse that last record at read
        time (``session_pid_sig._pid_recycled``), but the lenient client one
        cannot tell it from a planted file, so it counts the record as unusable
        and refuses a caller that has no other identity source. Only the
        publisher can tell the two apart, so this pass retires it, and the
        refusal lasts at most one tick instead of the unrelated process's life.

        ``session_pid._prune_stale_session_pid_files`` is otherwise reached only
        from ``cleanup_orphaned_sessions``, which ``session_parts/sweeps.py``'s module map
        records as startup + shutdown, so a gateway that keeps running holds
        every mapping it publishes until it restarts — one per released session,
        and a recycled pid number goes on carrying a dashboard slot's key. The
        pass itself needs nothing added; it needs a caller on a bounded cadence,
        which is what :data:`MAX_TICK_INTERVAL_SECS` makes this one.

        The cadence lives here rather than on a provider teardown deliberately,
        even though a teardown is the moment a runtime is known dead.
        ``_untrack_session_pid`` is synchronous and ``AcpClient._reset_state``
        calls it on the event loop, so a mapping read or unlink placed on that
        stack is filesystem work on the loop over predictable same-uid
        agent-writable paths — the whole of
        ``no-blocking-call-on-event-loop``, where a planted FIFO or reparse
        point parks the gateway. On the maintenance executor the same pass needs
        no per-syscall bounding at all, and the one case a teardown hook cannot
        reach — a gateway that dies without running one — this pass covers too.
        The cost is latency: a released session's mapping survives at most one
        tick rather than vanishing with its process.
        """
        try:
            removed = await asyncio.get_running_loop().run_in_executor(
                self._deps.get_maintenance_executor(),
                self._deps.prune_session_pid_mappings,
            )
            if removed:
                self._deps.logger.info(
                    "Periodic sweep: retracted %d stale session pid mappings",
                    removed,
                )
        except Exception as exc:
            self._deps.logger.debug(
                "session pid mapping sweep failed: %s",
                type(exc).__name__,
            )

    _maybe_sweep_session_token_mappings = _sc_sweeps._maybe_sweep_session_token_mappings
    _sweep_session_token_mappings = _sc_sweeps._sweep_session_token_mappings
    _sweep_member_pid_bindings = _sc_sweeps._sweep_member_pid_bindings
    _sweep_session_staging_temps = _sc_sweeps._sweep_session_staging_temps
    _sweep_shell_audit_log = _sc_sweeps._sweep_shell_audit_log
    _maybe_prune_pycache = _sc_sweeps._maybe_prune_pycache

    _active_pids = _sc_reconcile._active_pids

    def _kill_authorized(self, pid: int, reason: str) -> bool:
        """Whether the ownership gate permits signalling *pid* on a sweep path.

        The last read before a sweep hands a pid to its killer, and a different
        question from the shield above: that one asks a set gathered an
        event-loop hop ago, this one asks the lease table about one pid at the
        decision point. It is also what writes the attribution line naming the
        sweep as the caller, so a sweep kill stops being an anonymous one.

        BOTH outcomes are audited. The gate itself writes only a log line, so an
        allow that is not audited leaves a signalled process with no record of who
        decided it, and a refusal that is not audited leaves an operator staring at
        a leak reading with nothing saying why nothing was done about it.

        The allow is audited as ``allowed``, NOT as ``killed``, and the difference
        is the whole point: this is the decision point, and the kill phase that
        follows it drops any candidate whose file entry has gone, whose live token
        cannot be read, or whose token proves the number was reused -- "prune,
        never kill". Writing ``killed`` here would put kills of still-running
        processes in the SEL trail, which is the standard this same change states
        for the sub-agent path: never ``killed`` for a process the kill left
        standing. The kill phase owns the ``killed``/``failed`` row, because only it
        knows what the signal did.
        """
        try:
            allowed = authorize_runtime_kill(pid, reason=reason, caller="session_cleanup sweep")
        except Exception:
            # An unanswerable gate is a refusal. A sweep is housekeeping, so
            # deferring one pid to the next tick costs nothing that killing a
            # live runtime would not cost more.
            self._deps.logger.debug(
                "Sweep: ownership gate could not answer for pid %s; not signalling it",
                pid,
                exc_info=True,
            )
            audit_kill_decision(
                pid, "refused", f"{reason}: the ownership gate could not answer", tool_name=_SWEEP
            )
            return False
        audit_kill_decision(pid, "allowed" if allowed else "refused", reason, tool_name=_SWEEP)
        return allowed

    async def _sweep_periodic_pids(self) -> None:
        try:
            active_pids, safe = self._active_pids()
            if not safe:
                return

            gateway_pid = self._deps.getpid()
            # Identification and persistent-file I/O stay off the event loop.
            # Phase one never kills; phase two revalidates against a fresh active
            # set and fails closed if PID extraction is unreliable.
            killed_or_dead, candidates = await asyncio.to_thread(
                self._deps.periodic_pid_sweep,
                gateway_pid,
                active_pids,
            )
            confirmed: list[int] = []
            if candidates:
                current_pids, phase2_safe = self._active_pids()
                if phase2_safe:
                    confirmed = [
                        pid
                        for pid in candidates
                        if pid not in current_pids
                        and self._kill_authorized(pid, "orphan pid sweep")
                    ]
            if confirmed or killed_or_dead:
                # The gate's verdict above is separated from the signal by a thread
                # hop, a pid-file read, token reads and a descendant walk. A shared
                # turn can claim a tenancy anywhere in there, and neither the kill
                # phase's token re-check nor the live-pid set gathered before that
                # claimant registered its shield can see it. The barrier makes the
                # verdict current and shuts the window; a pid it does not grant is
                # left for the next tick.
                with teardown_barriers(confirmed, who="Sweep") as barriered:
                    orphan_killed = await asyncio.to_thread(
                        self._deps.kill_confirmed_and_writeback,
                        gateway_pid,
                        barriered,
                        killed_or_dead,
                    )
                confirmed = barriered
                # What the phase DID, now that the signal's result is known. The
                # decision rows above say only that a signal was permitted; this
                # phase re-judges every candidate against the file as it reads then
                # and prunes rather than kills, so the two counts differ routinely.
                audit_kill_phase(
                    allowed=len(confirmed),
                    killed=orphan_killed,
                    reason="orphan pid sweep kill phase",
                    tool_name=_SWEEP,
                )
                if orphan_killed:
                    self._deps.logger.warning(
                        "Periodic sweep: killed %d orphaned kiro-cli processes",
                        orphan_killed,
                    )
        except Exception:
            self._deps.logger.debug("Orphan PID sweep failed", exc_info=True)

    async def _sweep_untracked_mcps(self) -> None:
        try:
            sweep_pids, sweep_safe = self._active_pids()
            if sweep_safe:
                candidates = await asyncio.get_running_loop().run_in_executor(
                    self._deps.get_maintenance_executor(),
                    self._deps.find_orphan_mcp_candidates,
                    sweep_pids,
                )
                if candidates:
                    fresh_pids, fresh_safe = self._active_pids()
                    if fresh_safe:
                        confirmed = [
                            pid
                            for pid in candidates
                            if pid not in fresh_pids
                            and self._kill_authorized(pid, "orphan MCP sweep")
                        ]
                        if confirmed:
                            # Same window as the periodic sweep: an executor hop and a
                            # cmdline re-read sit between the gate and the signal, and
                            # a tenant claiming in there is invisible to both.
                            with teardown_barriers(confirmed, who="Sweep") as barriered:
                                mcp_killed = await asyncio.get_running_loop().run_in_executor(
                                    self._deps.get_maintenance_executor(),
                                    self._deps.kill_orphan_mcps,
                                    barriered,
                                )
                            confirmed = barriered
                            # As above: this phase re-verifies each cmdline
                            # immediately before the signal and skips any that
                            # fails to match, so the permitted count is an upper
                            # bound on the killed one.
                            audit_kill_phase(
                                allowed=len(confirmed),
                                killed=mcp_killed if isinstance(mcp_killed, int) else 0,
                                reason="orphan MCP sweep kill phase",
                                tool_name=_SWEEP,
                            )
                    else:
                        self._deps.logger.warning(
                            "Orphan MCP sweep skipped kill phase: fresh "
                            "active-PID re-verification unreliable "
                            "(fresh_ok=False)"
                        )
            else:
                self._deps.logger.warning(
                    "Orphan MCP sweep skipped: active-PID enumeration "
                    "unreliable (sweep_ok=False)"
                )
        except Exception:
            self._deps.logger.warning("Orphan MCP sweep failed", exc_info=True)

    set_active_dashboard_slots = _sc_idle.set_active_dashboard_slots

    _owner_is_gone = _sc_reconcile._owner_is_gone

    _idle_exempt_keys = _sc_idle._idle_exempt_keys

    async def _expire_idle(self, timeout_secs: int, tally: _SweepTally) -> None:
        if runtime_fabric_on():
            from kiro_crew.idle_sweep_fabric import expire_idle  # noqa: PLC0415 -- on only

            return await expire_idle(self, timeout_secs, tally)
        now = self._deps.monotonic()
        # The session object travels with its key: every judgement below is about THAT
        # incarnation, never one that took the key while this sweep was suspended.
        expired: list[tuple[str, bool, SessionEntry]] = []
        total_checked = 0
        persistent_keys = self._deps.idle_kept_keys()
        channel_prefix = self._deps.get_channel_prefix()
        idle_exempt_keys = self._idle_exempt_keys()
        automated_timeout_secs = self._owner._cfg.session.automated_idle_timeout_secs
        async with self._owner._lock:
            for key, session in self._owner._sessions.items():
                if key in persistent_keys or key.startswith(channel_prefix):
                    continue
                total_checked += 1
                if session.semaphore.locked():
                    continue
                limit = _idle_limit(session, timeout_secs, automated_timeout_secs)
                idle = key not in idle_exempt_keys and now - _last_activity(session, limit) > limit
                orphaned = self._owner_is_gone(key)
                if idle or orphaned:
                    expired.append((key, orphaned, session))
            # A key is only worth remembering while the thing it describes still
            # exists, which bounds the record by two finite sets rather than by
            # uptime: the live session map, and the open slots themselves.
            #
            # The second half is load-bearing. A slot publishes its linked key
            # as soon as it opens, which can be BEFORE any turn has created that
            # session, so a prune against the session map alone forgets the
            # record while the slot is still open. The session appears on the
            # first turn, the tab then closes, and nothing marks it as ever
            # having had an owner -- it would sit outside this axis and wait out
            # the idle clock. A key kept only because it is in the live set
            # cannot be reaped while it stays there, since _owner_is_gone
            # requires absence from that same set.
            live_now = self.state.active_dashboard_slots or set()
            self.state.slot_owned_keys &= set(self._owner._sessions) | live_now

        # the caller writes the summary, so it counts resets, not candidates
        for key, is_orphan, scanned in tally.walk(expired, total_checked):
            # BOTH axes, before the split. A turn already committed to this
            # session must not be reset under it, and the axis that found the
            # session says nothing about that: the idle clock can elect a
            # never-tabbed ``cron:`` parent whose ``last_used`` went stale during
            # a long sub-agent run, exactly while that sub-agent's completion
            # injection is suspended on its store read. Cheap and synchronous.
            if self._injection_pending(key):
                self._deps.logger.info(
                    "Idle sweep: %s has a completion injection in flight - left running",
                    key,
                )
                continue
            # Also BOTH axes: a free semaphore only proves the parent's OWN turn
            # is over. With session sharing on, sub-agents dispatched by that
            # turn keep running on this session's runtime after it ends, so the
            # semaphore cannot see them and the probe is the only witness. The
            # idle clock reaches this point too, because a long sub-agent run is
            # exactly what lets a parent's ``last_used`` go stale; expiring it
            # here (and firing on_session_expire ahead of the reset) discards
            # the children's work. Fail-closed: a probe that cannot answer keeps
            # the session.
            if await self._has_attached_subagents(key):
                self._deps.logger.info(
                    "Idle sweep: %s looks %s but still has sub-agent work - left running",
                    key,
                    "orphaned" if is_orphan else "idle",
                )
                continue
            # Everything above was concluded BEFORE that await, and the probe
            # reads the task store off-loop, so the loop ran while this sweep
            # was suspended. Re-judge the candidate now, on BOTH axes, before
            # any side effect. ``on_session_expire`` below consolidates the
            # transcript, and a turn that began inside the await has already
            # flushed its user row into it; ``reset`` declining on the busy
            # semaphore afterwards does not undo a consolidation that has
            # already run over an unanswered prompt. Everything from here to
            # ``reset`` is synchronous, so these are the last reads before the
            # act.
            #
            # The counter first: an injection that STARTS inside the await is
            # invisible to the read above, which is the closed-tab case that
            # guard exists for.
            if self._injection_pending(key):
                self._deps.logger.info(
                    "Idle sweep: %s began an injection mid-sweep - left running",
                    key,
                )
                continue
            # Then the incarnation: a different session under the key is not
            # the one this sweep judged, and its transcript is not the one to
            # consolidate. ``reset`` would decline on the mismatch, but only
            # after the callback had already run. When the key is still absent
            # from the live set, its record described only the departed
            # incarnation's slot claim and must go so the newcomer cannot
            # inherit it. A live key was freshly republished by its reopened
            # slot, so that current claim must survive the stale verdict.
            if self._owner._sessions.get(key) is not scanned:
                live = self.state.active_dashboard_slots
                if is_orphan and (live is None or key not in live):
                    self.state.slot_owned_keys.discard(key)
                self._deps.logger.info(
                    "Idle sweep: %s changed hands mid-sweep - left running",
                    key,
                )
                continue
            # Then the turn: the scan skipped a held semaphore, and a turn that
            # took it during the await is exactly as live.
            if scanned.semaphore.locked():
                self._deps.logger.info(
                    "Idle sweep: %s began a turn mid-sweep - left running",
                    key,
                )
                continue
            # Then the harness, on BOTH axes, for the reason the RSS recycle
            # asks it: a free semaphore and no attached sub-agent do not mean
            # the harness stopped working for this session. Work it launched to
            # run after the prompt keeps going with no turn and no tab, which is
            # what makes it look idle to ``last_used`` and abandoned to the
            # orphan axis. Synchronous, like every read from here to ``reset``.
            launch = self._harness_background_launch(scanned)
            hold = background_hold_secs(self._owner._cfg)
            if launch is not None and launch[0] <= hold:
                self._deps.logger.info(
                    "Idle sweep: %s looks %s but its harness launched background "
                    "work %.0fs ago (%s) - left running",
                    key,
                    "orphaned" if is_orphan else "idle",
                    launch[0],
                    launch[1],
                )
                continue
            # Then the clock and the exemption, on the idle axis only. A turn that
            # started AND finished inside the await released the semaphore again but
            # bumped ``last_used`` on its way in, so the session is not idle now, and
            # the idle hold may name the key by now. The orphan axis ignores both and
            # re-asks the live set below.
            limit = _idle_limit(scanned, timeout_secs, automated_timeout_secs)
            if not is_orphan and (
                key in self._idle_exempt_keys()
                or self._deps.monotonic() - _last_activity(scanned, limit) <= limit
            ):
                self._deps.logger.info(
                    "Idle sweep: %s became active mid-sweep - left running",
                    key,
                )
                continue
            if is_orphan:
                # Re-ask against the CURRENT live set, not the one the scan
                # read. Two awaits stand between them: the scan drops the lock,
                # and the probe above reads the task store off-loop. A slot can
                # reopen in either window, and reaping on the stale answer is
                # how a session the user just resumed loses its runtime.
                #
                # Position is the point. This must be the LAST read of the live
                # set before the act, so it sits AFTER the probe and nothing
                # between it and ``reset`` may suspend -- the counter, the
                # turn-active read and the expire callback below are all
                # synchronous. Asking any earlier reopens the window it closes.
                if not self._owner_is_gone(key):
                    self._deps.logger.info(
                        "Idle sweep: %s regained its slot before reset - left running",
                        key,
                    )
                    continue
                self._deps.logger.warning(
                    "Expiring orphaned session (slot gone): %s",
                    key,
                )
            else:
                self._deps.logger.warning("Expiring idle session: %s", key)
            # Past the hold (inside it the session was kept above), so the
            # launched work may still be running and this expiry may stop it.
            hold_reason = (
                None if launch is None else hold_expired_reason(launch, hold, orphaned=is_orphan)
            )
            if hold_reason is not None:
                self._deps.logger.warning("Idle sweep: %s %s", key, hold_reason)

            # The historical attempt counter increments before the race-safe reset;
            # the hang-resilience counter below is gated on the reset succeeding.
            self._deps.stats_factory().inc_session_cleaned()
            try:
                entry = self._owner._sessions.get(key)
                provider = getattr(entry, "provider", None)
                turn_active = provider is not None and self._deps.provider_has_active_turn(provider)
            except Exception:
                turn_active = False

            if self._owner.on_session_expire and key != BACKGROUND_KEY:  # no chat to learn from
                try:
                    self._deps.sel_factory().log_api_access(
                        caller="session_manager",
                        operation="consolidate_session_expire",
                        outcome="allowed",
                        source="idle_sweep",
                        resources=key,
                    )
                    self._owner.on_session_expire(key)
                except Exception:
                    self._deps.logger.debug(
                        "on_session_expire (or SEL) failed for %s",
                        key,
                        exc_info=True,
                    )

            # Release the record together with the incarnation it describes, but
            # ONLY when the owner is gone. The prune above runs during the scan,
            # before any reset pops a key, so a record that survives an orphan
            # reap outlives its session: a cron fire or task step arriving under
            # the SAME key before the next scan is present at prune time,
            # inherits the record, and is then judged orphaned even though this
            # incarnation never had a tab. Keying by string is what makes that
            # inheritance possible.
            #
            # An IDLE reap is the opposite case and must keep the record. There
            # the slot is typically still open -- that is why the owner-gone
            # test said no -- and the record describes the SLOT's claim, which
            # outlives any one session under it. Releasing it here would leave
            # the slot's next session unrecorded, so closing that tab later
            # would not reap it and it would wait out the idle clock instead.
            #
            # Discard BEFORE the reset rather than after it succeeds. A publish
            # landing inside reset's await re-adds the key, which is the right
            # answer when a slot reopens for it; a discard placed after would
            # erase that fresh record instead. set.discard is synchronous, so
            # it does not reopen the window the re-assert above closes.
            if is_orphan:
                self.state.slot_owned_keys.discard(key)

            # Pin the reset to the incarnation this sweep actually judged, on
            # BOTH paths. Every test above -- idle or orphaned, the probe, the
            # live-set re-assert -- was asked about ``scanned``, and the probe
            # suspends on each axis, so the key may by now hold a DIFFERENT
            # session: a fire under the same cron key, or a tab reopened and a
            # turn taken. ``reset`` revalidates identity under its own lock and
            # declines on a mismatch, so a fresh incarnation keeps its runtime
            # instead of inheriting a verdict about its predecessor. A key-only
            # idle reset would shut down exactly that replacement runtime.
            # ``reset`` suspends on the registry lock, so an injection or a claim
            # (``last_used`` moves) can begin before the pop: both are re-read there.
            #
            # Expiry recycles a PROCESS; the conversation survives on disk and
            # resumes through ``session/load``. So this is not a parent end, and
            # the session's in-flight sub-agent runs are left alone -- they have
            # a conversation to deliver into, and their own run timeout bounds
            # them. That is why the call does not pass ``ends_conversation``.
            used_at = scanned.last_used
            reset_done = await self._owner.reset(
                key,
                expect_session=scanned,
                skip_if_busy=True,
                skip_if_injecting=True,
                refuse_if=lambda: scanned.last_used != used_at,
            )
            if not reset_done:
                # The release above ran BEFORE the reset, so a reset that
                # DECLINED leaves the record stripped from a session that is
                # still registered. Put it back. Without this the key leaves
                # the terminated-owner axis for good: while its tab stays
                # closed it is absent from the live set, carries no
                # ``dashboard:`` prefix, and nothing else re-adds it, so it
                # would hold its runtime and its per-session MCP servers until
                # the idle clock -- the cost this axis exists to cut short, for
                # a session that survived only because it was momentarily busy.
                #
                # Conditioned on ``is_orphan`` because only that path released
                # the record: adding a key here on the idle path could CREATE a
                # record for a session no slot ever claimed, which is exactly
                # what puts a cron fire or task step on this axis wrongly. Also
                # conditioned on the SAME session still holding the key, which
                # covers both reasons a reset declines. Busy: the session the
                # release described is still there, so the claim is still its
                # claim and goes back. Replaced: some other incarnation took the
                # key, and handing IT the record would grant a claim it never
                # made -- the inheritance this release exists to prevent. A
                # publish that re-added the key inside the await is unaffected,
                # since set.add is idempotent; that is the reopened-slot case.
                if is_orphan and self._owner._sessions.get(key) is scanned:
                    self.state.slot_owned_keys.add(key)
                self._deps.logger.info(
                    "Idle sweep: %s not reset (busy, or the key changed hands) — left running",
                    key,
                )
            else:
                tally.ended.append(key)
                self._deps.emit_counter(
                    self._deps.get_session_idle_expired_event(),
                    {"turn_active": turn_active, "orphaned": bool(is_orphan)},
                )
                # Tell the chat, which otherwise resets with no explanation.
                # After ``reset``, so nothing here reopens a pre-reset window.
                if not is_orphan and self._owner.on_idle_expired:
                    try:
                        self._owner.on_idle_expired(key)
                    except Exception:
                        self._deps.logger.warning(
                            "on_idle_expired callback failed for %s", key, exc_info=True
                        )
                if hold_reason is not None:
                    await self._owner._fire_recycle_callback(key, reason=hold_reason)
