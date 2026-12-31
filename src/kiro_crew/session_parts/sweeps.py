"""The periodic cleanup loop's wiring and its watchdog hooks.

Process Sweep Architecture
--------------------------
Four mechanisms clean up processes. They are complementary — not redundant.

1. ``cleanup_orphaned_sessions()`` — **startup + shutdown only**.
   Reads ``kiro_session_pids.txt`` (bare sandbox root PIDs from the previous
   gateway run). Validates each with ``_is_managed_agent_process``, kills descendants
   bottom-up, then kills the root. Truncates the file afterward.
   *Cannot be replaced by the periodic sweep* because sandbox roots are
   independent processes with no idle timeout — they survive indefinitely
   unless explicitly killed.

2. ``_cleanup_orphaned_mcp_servers()`` — **periodic** (every ~5 min).
   Reads ``kiro_pids.txt`` (child:parent[:start-id] entries). Kills children whose parent
   is confirmed dead. PPid-based reuse guard prevents killing recycled PIDs on POSIX;
   on Windows a child is ended only by an exact handle matching its recorded token.
   Also prunes dead bare PIDs. *Depends on (1)* — children are only orphaned
   after their sandbox root is killed (on Windows ``cleanup_orphaned_sessions`` runs
   it first, for the recorded children of a root that already exited).

3. ``_expire_idle()`` — **periodic** (every ~5 min).
   Kills sessions idle for >``timeout_secs`` (default 60 min) via
   ``reset()`` → ``provider.shutdown()`` → SIGKILL process tree.
   Protected keys: ``_idle_kept_keys`` (``_hb``, and ``_bg`` on a backend whose
   one-liners run on it).
   Also expires on a second, clock-independent axis: the session's owning
   dashboard slot is gone (``_owner_is_gone``). A ``dashboard:`` key is
   slot-owned by construction; a key of any other shape counts as slot-owned
   only if a published live set once carried it, which is what keeps a
   ``cron:`` fire or a ``taskrunner:{id}:task{n}`` step that never had a tab
   from being read as finished. BOTH axes ask the sub-agent probe and refuse a
   session with attached sub-agent work; only the orphan axis then re-asserts
   against the live set as the last read before the reset, with no await in
   between. BOTH axes also refuse a session with a completion injection in
   flight: a turn already committed to a session is not finished work,
   whichever test elected it. *Cannot be replaced by the idle clock* — a finished session holds its
   runtime and its per-session MCP servers for the whole timeout, so the live
   process count is the number of unreaped sessions times the servers each one
   spawns.
   Both axes also refuse a session whose turn permit is held: ``_expire_idle``
   tests ``session.semaphore.locked()`` and skips before it reads the clock at
   all, and each reset it does elect is asked to skip a busy session again. That
   guard is what bounds how coarse ``last_used`` is allowed to be. The clock is
   advanced by the allocation paths and by ``touch()``, not on every LLM
   round-trip, so a task runner step working continuously for longer than
   ``timeout_secs`` does carry a stale timestamp; it survives regardless,
   because it holds its permit for the whole step. The clock therefore measures
   one thing: how long a session with no turn in flight has been quiet.

Each function here whose first parameter is ``self`` is a ``SessionManager``
member: the class binds it by name (``kiro_crew.session``), so it reads and writes the
manager's own state on the instance, and a patch of the member on the class or
on an instance reaches every caller.

Instance fields written: ``_cleanup``, ``_idle_compaction_probe``, ``_idle_hold``,
``_idle_holds``, ``_injection_probe``, ``_rss_job_relief``, ``_subagent_probe``.

Instance fields read: none.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Awaitable, Callable, Iterable
from typing import TYPE_CHECKING, Any, cast

from kiro_crew import platform_compat, released_sessions, shutdown_event
from kiro_crew.config.paths import config_dir
from kiro_crew.executors import maintenance_executor, subprocess_executor
from kiro_crew.member_memory_auth import prune_legacy_member_pid_bindings
from kiro_crew.messaging.link import is_channel_session_key
from kiro_crew.metrics.events import SESSION_IDLE_EXPIRED, emit_counter
from kiro_crew.pycache_gc import PYCACHE_GC_INTERVAL_SECS, prune_pycache
from kiro_crew.sandbox import cleanup_stale_sandbox_profiles
from kiro_crew.sel import sel
from kiro_crew.session_cleanup import CleanupDeps, SessionCleanup
from kiro_crew.session_idle_clock import SweepTally
from kiro_crew.session_parts.policy import (
    _CHANNEL_PREFIX,
    _PERSISTENT_KEYS,
    _STUCK_TURN_REPORT_SECS,
    BACKGROUND_KEY,
)
from kiro_crew.session_parts.provider_probes import (
    _provider_background_launch,
    _provider_has_active_turn,
)
from kiro_crew.session_pid import (
    _build_child_map,
    _cleanup_orphaned_mcp_servers,
    _collect_active_pids,
    _kill_confirmed_and_writeback,
    _periodic_pid_sweep,
    _prune_stale_session_pid_files,
    _prune_stale_session_token_files,
    _rss_mb_from_tree,
    cleanup_orphaned_session_roots,
    find_orphan_mcp_candidates,
    get_session_rss_mb,
    kill_orphan_mcps,
)
from kiro_crew.session_scope_reap import reap_abandoned_agent_scopes
from kiro_crew.session_staging_sweep import sweep_session_staging_temps
from kiro_crew.shell_audit_log import rotate_shell_audit_log
from kiro_crew.stats import Stats
from kiro_crew.watchdog import CleanupHook, SessionWatchdog

if TYPE_CHECKING:
    from kiro_crew.session import SessionManager

#: The session manager's own logger: this code logged under that name before the split.
logger = logging.getLogger("kiro_crew.session")


def runtime_reconciler(self: SessionManager) -> Any:
    """The retained runtime reconciler, or ``None`` before the first cleanup tick."""
    return self._cleanup_state_boundary().runtime_reconciler


def _idle_kept_keys(bg_has_shared_runtime: bool) -> frozenset[str]:
    """The persistent sessions the idle sweep never ends.

    ``_bg`` is not one of them on a backend with the shared background runtime: it
    starts on first use there and no person waits on it. On any other backend every
    one-liner runs on it, through a handle that holds the session object itself
    (``_ProviderBgSession``), and a person can wait on one.
    """
    if bg_has_shared_runtime:
        return _PERSISTENT_KEYS - {BACKGROUND_KEY}
    return _PERSISTENT_KEYS


def _cleanup_deps(self: SessionManager) -> CleanupDeps:
    # Resolved HERE, on the thread that builds the deps, and carried into the
    # sandbox sweep. That sweep runs on the maintenance pool, and a path a pool
    # thread resolves for itself is resolved whenever the thread gets scheduled:
    # under the test suite that is routinely after the test that queued it has
    # dropped its KIROCREW_HOME pin, so the sweep walked the operator's real
    # ~/.kiro/crew. The data home does not move during a gateway's life, so
    # resolving it once at construction loses nothing.
    data_home = config_dir()
    return CleanupDeps(
        logger=logger,
        get_shutdown_signal=lambda: shutdown_event,
        get_maintenance_executor=lambda: maintenance_executor(),
        get_subprocess_executor=lambda: subprocess_executor(),
        cleanup_orphaned_mcp_servers=lambda: _cleanup_orphaned_mcp_servers(),
        cleanup_orphaned_session_roots=lambda: cleanup_orphaned_session_roots(),
        cleanup_stale_sandbox_profiles=lambda: cleanup_stale_sandbox_profiles(data_home=data_home),
        prune_session_pid_mappings=lambda: _prune_stale_session_pid_files(),
        prune_session_token_mappings=lambda: _prune_stale_session_token_files(),
        prune_member_pid_bindings=lambda: prune_legacy_member_pid_bindings(),
        sweep_session_staging_temps=lambda: sweep_session_staging_temps(),
        # Same resolved home as the sandbox sweep, for the same reason: the
        # step runs on the maintenance pool, and the hook's own expansion of
        # ``${KIROCREW_HOME:-$HOME/.kiro/crew}`` is this path.
        rotate_shell_audit_log=lambda: rotate_shell_audit_log(data_home),
        prune_pycache=lambda: prune_pycache(),
        collect_active_pids=lambda sessions: _collect_active_pids(cast(dict[Any, Any], sessions)),
        periodic_pid_sweep=lambda gateway_pid, active_pids: _periodic_pid_sweep(
            gateway_pid,
            active_pids,
        ),
        kill_confirmed_and_writeback=lambda gateway_pid, candidates, dead: (
            _kill_confirmed_and_writeback(gateway_pid, candidates, dead)
        ),
        find_orphan_mcp_candidates=lambda active_pids: find_orphan_mcp_candidates(active_pids),
        kill_orphan_mcps=lambda candidates: kill_orphan_mcps(candidates),
        reap_agent_scopes=lambda active_pids: reap_abandoned_agent_scopes(active_pids),
        # Session members too: a timed-out shell job reparented to init still
        # counts against its runtime's ceiling. Measurement only.
        build_child_map=lambda: _build_child_map(session_members=True),
        rss_mb_from_tree=lambda pid, child_map: _rss_mb_from_tree(pid, child_map),
        # The Windows tick's reading, with the same session members: the job's
        # members outside the runtime's lineage tree.
        get_session_rss_mb=lambda pid: get_session_rss_mb(pid, session_members=True),
        is_windows=lambda: platform_compat.IS_WINDOWS,
        getpid=lambda: os.getpid(),
        monotonic=lambda: time.monotonic(),
        stats_factory=lambda: Stats(),
        sel_factory=lambda: sel(),
        provider_has_active_turn=lambda provider: _provider_has_active_turn(provider),
        emit_counter=lambda event, dimensions: emit_counter(event, dimensions),
        get_persistent_keys=lambda: _PERSISTENT_KEYS,
        idle_kept_keys=lambda: _idle_kept_keys(self._bg_backend_supports_runtime()),
        provider_background_launch=lambda provider: _provider_background_launch(provider),
        get_channel_prefix=lambda: _CHANNEL_PREFIX,
        get_stuck_turn_report_secs=lambda: _STUCK_TURN_REPORT_SECS,
        get_pycache_gc_interval_secs=lambda: PYCACHE_GC_INTERVAL_SECS,
        get_session_idle_expired_event=lambda: SESSION_IDLE_EXPIRED,
        # Resolved per call, not captured: the dashboard installs the probe
        # after this manager (and possibly its cleanup boundary) exists.
        has_attached_subagents=lambda key: self._has_attached_subagents(key),
        # Same reason, different owner: the gateway installs this one.
        has_pending_injection=lambda key: self._has_pending_injection(key),
        # And again: the dashboard installs the idle hold.
        idle_held_keys=lambda: self._idle_held_keys(),
        # And again: the dashboard installs the background-job relief.
        rss_job_relief=lambda key, rss, limit, pid: self._rss_job_relief_for(key, rss, limit, pid),
    )


def _cleanup_boundary(self: SessionManager) -> SessionCleanup:
    service = self.__dict__.get("_cleanup")
    if service is None:
        state = self._cleanup_state_boundary()
        if state.watchdog is None:
            # Construct through this module's patchable names and bind the
            # facade methods so instance monkeypatches remain observable.
            state.watchdog = SessionWatchdog(
                [
                    CleanupHook("idle_expiry", self._expire_idle_hook),
                    CleanupHook("orphan_mcp", self._orphan_mcp_hook),
                    CleanupHook("reap_agent_scopes", self._reap_agent_scopes_hook),
                    CleanupHook("rss_threshold", self._rss_threshold_check),
                    CleanupHook("stuck_turn", self._stuck_turn_check),
                    CleanupHook("bg_drain_reap", self._bg_drain_reap_hook),
                    CleanupHook("released_sessions", self._released_sessions_hook),
                ]
            )
        service = SessionCleanup(
            cast(Any, self),
            self._cleanup_deps(),
            state=state,
        )
        self.__dict__["_cleanup"] = service
    return service


def _ensure_cleanup_task(self: SessionManager) -> None:
    """Start the one cleanup loop, at boot and again at each allocation; idempotent."""
    self._cleanup_boundary().start_cleanup()


def set_subagent_probe(
    self: SessionManager, fn: "Callable[[str], bool | Awaitable[bool]] | None"
) -> None:
    """Install the "does *key* have sub-agent work attached?" predicate.

    The RSS ceiling consults it before recycling an idle session: with
    session sharing on, a parent's sub-agents run on the parent's runtime
    after its own turn ends, so the busy semaphore alone cannot see them.
    ``None`` uninstalls the probe (no dashboard, no children).
    """
    self._subagent_probe = fn


def _has_attached_subagents(self: SessionManager, key: str) -> bool | Awaitable[bool]:
    """Answer the installed sub-agent probe, or False when none is installed.

    The probe's answer is handed back UNCOERCED: the dashboard installs a
    coroutine probe (its queued half reads the task store, and the sweep
    that asks is on the gateway loop), and ``bool()`` of a coroutine is True
    for every session while never running the probe at all. The cleanup
    boundary awaits an awaitable answer and coerces there.

    A raising probe propagates: the cleanup boundary treats that as
    "attached" so the session is kept.
    """
    probe = self._subagent_probe
    if probe is None:
        return False
    return probe(key)


def set_injection_probe(self: SessionManager, fn: "Callable[[str], bool] | None") -> None:
    """Install the "is a completion injection in flight for *key*?" predicate.

    Cleanup consults it before expiring a session: the gateway commits a
    turn to a parent session, then awaits that turn's store read before
    acquiring the session, so for the length of that await the session looks
    idle to every other signal. ``None`` uninstalls it (no gateway, nothing
    injecting). Synchronous by contract -- the gateway answers from a
    counter, and cleanup asks it in the last breath before ``reset``.
    """
    self._injection_probe = fn


def _has_pending_injection(self: SessionManager, key: str) -> bool:
    """Answer the installed injection probe, or False when none is installed.

    Coerced to ``bool`` here, unlike the sub-agent probe: this predicate is
    synchronous by contract, so there is no awaitable to hand onward.

    A raising probe propagates: the cleanup boundary treats that as
    "attached" so the session is kept.
    """
    probe = self._injection_probe
    if probe is None:
        return False
    return bool(probe(key))


def set_idle_hold(
    self: SessionManager,
    fn: "Callable[[], Iterable[str]] | None",
    *,
    name: str = "kas_workflows",
) -> None:
    """Install one "which session keys must the idle clock not expire right now?" source.

    The idle sweep adds what they name to ``session.idle_exempt_keys`` for that
    sweep only, and asks again just before each idle reset; nothing is written to
    the config. ``remove_if_unclaimed`` (the pre-warm limit and eviction) keeps a
    key one names too. A ``soft`` rotation (``session_compaction_rotation.rotate``)
    is the third reader: it restarts nothing while one names the key. If one names it
    before the rotation commits, ``native`` compacts instead; if later, the rotation
    answers ``busy``. Nothing else asks: a held session whose slot has closed is
    still reaped as orphaned, and the RSS recycle never asks. Each source has a
    *name*, and the hold is the union of every installed source: the dashboard
    installs one for chats whose Kiro Workflows run is working or waiting on a
    person in the chat's own process (``kas_workflows``) and one for chats with a
    background job running (``background_jobs``), and installing one never drops
    the other. Synchronous and must not raise: a raising source stops that sweep,
    which then expires nothing. ``None`` uninstalls the source of that *name*.
    """
    holds = self.__dict__.get("_idle_holds")
    if not isinstance(holds, dict):
        holds = {}
        self._idle_holds = holds
    if fn is None:
        holds.pop(name, None)
    else:
        holds[name] = fn
    self._idle_hold = _union_hold(holds) if holds else None


def _union_hold(holds: "dict[str, Callable[[], Iterable[str]]]") -> "Callable[[], Iterable[str]]":
    def held() -> set[str]:
        keys: set[str] = set()
        for source in list(holds.values()):
            keys.update(source())
        return keys

    return held


def _idle_held_keys(self: SessionManager) -> frozenset[str]:
    """The keys the installed idle holds name, folded onto the live sessions; none without one."""
    hold = getattr(self, "_idle_hold", None)
    if hold is None:
        return frozenset()
    return frozenset(self._fold_key(key) for key in hold())


def set_rss_job_relief(
    self: SessionManager, fn: "Callable[[str, int, int, int], bool] | None"
) -> None:
    """Install what the RSS recycle asks before it recycles a session over its ceiling.

    Called with the session key, the measured tree RSS, the limit (MB) and the
    pid of the engine process the tree was measured from. True
    means the source freed memory another way (it stopped one of the session's
    background jobs), so this tick leaves the session running; the next tick
    measures again. The dashboard installs it for chats with background jobs
    (``dashboard.background_tasks``). Synchronous and must not raise. ``None``
    uninstalls it, and the recycle then runs as before.
    """
    self._rss_job_relief = fn


def _rss_job_relief_for(self: SessionManager, key: str, rss: int, limit: int, pid: int = 0) -> bool:
    fn = getattr(self, "_rss_job_relief", None)
    if fn is None:
        return False
    return bool(fn(key, rss, limit, pid))


def set_idle_compaction_probe(
    self: SessionManager, fn: "Callable[[str, float | None], str | None] | None"
) -> None:
    """Install the "what keeps *key*'s chat from being idle?" predicate.

    ``session.idle_compaction`` consults it in the step it commits an idle
    compaction: the dashboard owns the signals the manager cannot see -- the
    slot's running or reserved turn and its queue, an open question card, a
    pending approval, an auto-nudge or monitor loop due before the prompt cache
    expires. It is called with the key and the seconds the cache has left
    (``None`` when unknown), and answers a short reason, or ``None`` when
    nothing is live. Synchronous by contract, so
    it can be read with no await before the commit. ``None`` uninstalls it.
    """
    self._idle_compaction_probe = fn


def _idle_compaction_blocker(
    self: SessionManager, key: str, cache_left_secs: float | None = None
) -> str | None:
    """Answer the installed idle probe; with none installed, refuse.

    Fails closed, unlike the two probes above: an idle compaction is optional
    work, so a manager with no dashboard to ask has no evidence the chat is idle.
    A raising probe propagates; the coordinator reads that as busy too.
    """
    probe = getattr(self, "_idle_compaction_probe", None)
    if probe is None:
        return "no_activity_probe"
    return probe(key, cache_left_secs)


# ── Idle cleanup ──

# ── Watchdog hooks ──
# Each hook is the execution half of a CleanupHook (see watchdog.py). Each
# one reproduces the exact try/except of the inline cleanup-loop block it
# was lifted from, so SessionWatchdog.tick() can stay a dumb dispatcher and
# the move is behaviour-preserving (no severity promotion of swallowed
# errors). The orphan-PID sweep is deliberately NOT a hook in CR 1.


async def _expire_idle_hook(self: SessionManager) -> None:
    """Run the configured idle-expiry cleanup hook."""
    await self._cleanup_boundary()._expire_idle_hook()


async def _bg_drain_reap_hook(self: SessionManager) -> None:
    """Reap drained background runtimes during a cleanup tick."""
    await self._cleanup_boundary()._bg_drain_reap_hook()


async def _released_sessions_hook(self: SessionManager) -> None:
    """Delete the released sessions' records that are due.

    The body is ``released_sessions.sweep_on_tick``, in the module that owns the
    entries, not in ``SessionCleanup``.
    """
    await released_sessions.sweep_on_tick(self)


async def _orphan_mcp_hook(self: SessionManager) -> None:
    """Run the legacy orphan-MCP cleanup hook."""
    await self._cleanup_boundary()._orphan_mcp_hook()


async def _reap_agent_scopes_hook(self: SessionManager) -> None:
    """Reclaim abandoned agent cgroup scopes during a cleanup tick."""
    await self._cleanup_boundary()._reap_agent_scopes_hook()


async def _rss_threshold_check(self: SessionManager) -> None:
    """Recycle idle sessions whose process trees exceed the RSS policy."""
    await self._cleanup_boundary()._rss_threshold_check()


async def _stuck_turn_check(self: SessionManager) -> None:
    """Report newly observed parked turn consumers."""
    await self._cleanup_boundary()._stuck_turn_check()


async def _cleanup_loop(self: SessionManager) -> None:
    """Run periodic watchdog and process-cleanup policy until shutdown."""
    await self._cleanup_boundary()._cleanup_loop()


def set_active_dashboard_slots(self: SessionManager, slot_keys: set[str]) -> None:
    """Publish the live dashboard slot set for orphan-session expiry."""
    self._cleanup_boundary().set_active_dashboard_slots(slot_keys)


def add_active_dashboard_slot(self: SessionManager, slot_key: str) -> None:
    """Publish one more live dashboard slot, beside the set already published.

    The slot is recorded as an owner exactly as :func:`set_active_dashboard_slots`
    records each of its keys. Nothing is pruned here: the caller publishes the whole
    set once its bulk work is done.
    """
    state = self._cleanup_state_boundary()
    state.active_dashboard_slots = {*(state.active_dashboard_slots or ()), slot_key}
    if not is_channel_session_key(slot_key):
        state.slot_owned_keys.add(slot_key)


async def _expire_idle(self: SessionManager, timeout_secs: int) -> None:
    """Expire idle and orphaned sessions, then write the sweep's one summary line.

    The line is written here, in a ``finally``, so a sweep that raises or is
    cancelled part way still reports what it ended and where it stopped.
    """
    tally = SweepTally()
    try:
        await self._cleanup_boundary()._expire_idle(timeout_secs, tally)
    finally:
        tally.log(logger)
