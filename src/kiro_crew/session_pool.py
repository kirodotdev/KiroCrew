"""Warm-session pool state and lifecycle service.

The service owns only pre-spawned providers.  Session registration, cold-start
serialization, background-session creation, and task ownership remain on the
``SessionManager`` facade and are exposed through :class:`WarmPoolOwner`.

Dependencies whose defining namespace is intentionally patchable are injected
as callables.  The facade must supply forwarding callables which resolve those
names when invoked; capturing the current function object at construction time
would break ``kiro_crew.session.*`` patch seams.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import Executor
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from kiro_crew import kiro_cli
from kiro_crew.agent_sdk.kas_floor_wait import note_warm_pool_start_failed, warm_pool_start_held
from kiro_crew.agent_sdk.start_tries import one_try
from kiro_crew.config.loader import resolve_agent_identity
from kiro_crew.kiro_prerequisite import pre_spawn_identity, spawn_pid, stamp_spawn_identity
from kiro_crew.mcp_hot_reload import live_sessions_apply_mcp_live, mark_reinjecting_providers
from kiro_crew.ssh_auth_sock_consent import coder_agent_env_kept, coder_env_outdated

if TYPE_CHECKING:
    from kiro_crew.providers.base import LLMProvider
    from kiro_crew.start_priority import PrioritySemaphore
else:
    # The aliases below subscript LLMProvider at module scope, so a name must
    # exist at runtime; a real import would cross the agent-SDK boundary gate.
    LLMProvider = Any


ProviderFactory = Callable[..., LLMProvider]
KillProvider = Callable[[LLMProvider], None]


async def discard_taken(owner: Any, taken: list[Any], context: str) -> None:
    """Discard every provider in *taken*; on an interruption, hard-kill the rest.

    They have left the queue, so no later health sweep, drain or shutdown would
    find them.
    """
    for index, provider in enumerate(taken):
        try:
            await owner._discard_pool_provider(provider, context)
        except BaseException:
            for remaining in taken[index + 1 :]:
                owner._dispatch_hard_kill(remaining)
            raise


def pool_kiro_agent(cfg: Any) -> str:
    """The kiro agent the warm pool prewarms and claims for, as a session names it.

    ``session.pool_agent`` may be blank, a config alias such as ``default``, or a
    kiro agent name, while a session asks the pool for the RESOLVED kiro agent. A
    blank name is what a plain session is: the default custom agent (a template),
    resolved through the same in-memory resolver a session's bindings use with no
    name at all -- never through the alias table, since ``agent.default_agent``
    may spell the same name as a crewmate alias that binds a different template,
    and the pool must prewarm what the session will run. A config alias is
    resolved the same way a crewmate pick is. Any other name is already a kiro
    agent and is kept as written: the resolver would map one it cannot see (a
    project-scoped agent) to the default. A config the resolver cannot read keeps
    the configured name too.
    """
    name = cfg.session.pool_agent
    if name and name not in cfg.agents:
        return name
    try:
        return resolve_agent_identity(cfg, name or None)[1] or name
    except Exception:
        logging.getLogger(__name__).debug("warm pool agent did not resolve", exc_info=True)
        return name


class _SessionMapPort(Protocol):
    def prune(self) -> int: ...

    async def stamp_privacy_headers(self) -> int: ...


class WarmPoolOwner(Protocol):
    """Cross-boundary operations retained by the ``SessionManager`` facade.

    Calls between pool operations deliberately go through this owner instead of
    calling another service method directly.  Tests and integrations replace
    these manager methods on individual instances, so owner lookup at the call
    site is part of the compatibility contract.
    """

    _cfg: Any
    _provider_factory: ProviderFactory | None
    _session_map: _SessionMapPort
    _start_sem: PrioritySemaphore
    _background_tasks: set[asyncio.Task[Any]]
    _starting_pids: set[int]

    async def _ensure_background(self) -> None: ...

    def _bg_backend_supports_runtime(self) -> bool: ...

    async def _fill_warm_pool(self) -> None: ...

    def _dispatch_hard_kill(self, provider: LLMProvider) -> None: ...

    async def _discard_pool_provider(self, provider: LLMProvider, context: str) -> None: ...

    def _claim_from_pool(self, agent: str | None) -> tuple[LLMProvider, float] | None: ...

    def _schedule_replenish(self) -> None: ...

    async def _pool_health_loop(self) -> None: ...

    async def _sweep_warm_pool_once(self) -> None: ...


@dataclass(slots=True)
class WarmPoolState:
    """Mutable state exclusively owned by :class:`WarmSessionPool`."""

    pool_started: bool = False
    size: int = 0
    agent: str = ""
    ttl_secs: int = 0
    cwd: str = ""
    queue: asyncio.Queue[tuple[LLMProvider, float]] = field(default_factory=asyncio.Queue)
    fill_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # True while a ``_fill_warm_pool`` loop is live. The fill lock guards the
    # queue mutations but is released across each start-permit wait, so it does
    # not serialize whole refills; this flag does, so a second refill
    # (a replenish scheduled while startup fill runs) returns at once rather
    # than racing to overfill past the target.
    fill_active: bool = False
    health_task: asyncio.Task[Any] | None = None
    sweep_pids: set[int] = field(default_factory=set)
    # Monotonic instant of the most recent identity sweep. Every queued provider
    # spawned at or before it authenticated as the PREVIOUS account, so it is
    # disqualified from being claimed no matter when the retirement sweep gets
    # around to shutting it down. ``0.0`` means no sweep has run.
    identity_epoch: float = 0.0


@dataclass(frozen=True, slots=True)
class WarmPoolDeps:
    """Patch-aware dependencies for warm-pool policy and process teardown."""

    logger: logging.Logger
    default_project_dir: Callable[[], str]
    get_sync_kill_provider: Callable[[], KillProvider]
    get_subprocess_executor: Callable[[], Executor]
    get_pid_exists: Callable[[], Callable[[int], bool]]
    get_identity_predicate: Callable[[], Callable[[LLMProvider], bool]]
    get_discard_timeout: Callable[[], float]
    get_health_interval: Callable[[], float]
    get_recorder: Callable[[], Any]
    telemetry_channel_of: Callable[[str], str]
    max_pool: int
    pool_decisions: frozenset[str]


class WarmSessionPool:
    """Own and coordinate the pre-spawned provider pool.

    ``owner`` remains the authority for provider construction, cold-start
    permits, and background task ownership.  An optional state is accepted only
    by keyword for focused tests; production construction derives it from the
    owner's current config.
    """

    def __init__(
        self,
        owner: WarmPoolOwner,
        deps: WarmPoolDeps,
        *,
        state: WarmPoolState | None = None,
    ) -> None:
        self._owner = owner
        self._deps = deps
        self.state = state if state is not None else self._state_from_owner()
        # Bumped by ``mark_mcp_config_changed``; a fill compares it across its start.
        self._mcp_config_generation = 0

    def _state_from_owner(self) -> WarmPoolState:
        cfg = self._owner._cfg
        requested_size = cfg.session.pool_size
        size = min(self._deps.max_pool, max(0, requested_size))
        if requested_size > self._deps.max_pool:
            self._deps.logger.warning(
                "pool_size %d exceeds max %d, clamping",
                requested_size,
                self._deps.max_pool,
            )
        return WarmPoolState(
            size=size,
            agent=pool_kiro_agent(cfg),
            ttl_secs=max(0, cfg.session.pool_ttl_secs),
            cwd=self._deps.default_project_dir(),
        )

    # Compatibility-shaped state accessors make facade forwarding explicit and
    # preserve identity for mutable queue/lock/set objects (never return copies).
    @property
    def _pool_started(self) -> bool:
        return self.state.pool_started

    @_pool_started.setter
    def _pool_started(self, value: bool) -> None:
        self.state.pool_started = value

    @property
    def _pool_size(self) -> int:
        return self.state.size

    @_pool_size.setter
    def _pool_size(self, value: int) -> None:
        self.state.size = value

    @property
    def _pool_agent(self) -> str:
        return self.state.agent

    @_pool_agent.setter
    def _pool_agent(self, value: str) -> None:
        self.state.agent = value

    @property
    def _pool_ttl_secs(self) -> int:
        return self.state.ttl_secs

    @_pool_ttl_secs.setter
    def _pool_ttl_secs(self, value: int) -> None:
        self.state.ttl_secs = value

    @property
    def _pool_cwd(self) -> str:
        return self.state.cwd

    @_pool_cwd.setter
    def _pool_cwd(self, value: str) -> None:
        self.state.cwd = value

    @property
    def _warm_pool(self) -> asyncio.Queue[tuple[LLMProvider, float]]:
        return self.state.queue

    @_warm_pool.setter
    def _warm_pool(self, value: asyncio.Queue[tuple[LLMProvider, float]]) -> None:
        self.state.queue = value

    @property
    def _pool_fill_lock(self) -> asyncio.Lock:
        return self.state.fill_lock

    @_pool_fill_lock.setter
    def _pool_fill_lock(self, value: asyncio.Lock) -> None:
        self.state.fill_lock = value

    @property
    def _pool_fill_active(self) -> bool:
        return self.state.fill_active

    @_pool_fill_active.setter
    def _pool_fill_active(self, value: bool) -> None:
        self.state.fill_active = value

    @property
    def _pool_health_task(self) -> asyncio.Task[Any] | None:
        return self.state.health_task

    @_pool_health_task.setter
    def _pool_health_task(self, value: asyncio.Task[Any] | None) -> None:
        self.state.health_task = value

    @property
    def _pool_sweep_pids(self) -> set[int]:
        return self.state.sweep_pids

    @_pool_sweep_pids.setter
    def _pool_sweep_pids(self, value: set[int]) -> None:
        self.state.sweep_pids = value

    @property
    def _pool_identity_epoch(self) -> float:
        return self.state.identity_epoch

    @_pool_identity_epoch.setter
    def _pool_identity_epoch(self, value: float) -> None:
        self.state.identity_epoch = value

    def mark_mcp_config_changed(self) -> None:
        """Note an MCP config write for the fill in flight, if one is.

        The dashboard's live-apply gate marks the providers it can SEE -- the
        registered sessions and the queued pool -- but the fill loop releases
        ``_pool_fill_lock`` across each provider start, so a provider between
        its ``start()`` and its enqueue is in neither snapshot and would join
        the pool projected from the spec as it was before the write. The
        fill loop compares this generation across the start and marks such a
        provider at its enqueue re-check, so its first turn re-sends the
        projection like every other re-injecting session. A provider that
        cannot apply the change live is discarded there and started again.
        """
        self._mcp_config_generation += 1

    def prestart_stamp(self) -> tuple[float, int]:
        """What a session started ahead of its use must still find: another value says that
        the account changed or an MCP config was written since."""
        return self._pool_identity_epoch, self._mcp_config_generation

    def mark_identity_epoch(self) -> None:
        """Disqualify every already-queued provider from future claims.

        Called at the head of an identity sweep, before any session key is
        exposed as claimable. The fill loop (``_fill_warm_pool_loop``) releases
        ``_pool_fill_lock`` across each provider start, so a fill suspended in a
        start can enqueue a pre-sweep provider behind the teardown
        (``_retire_kiro_warm_pool``) after the drain has run. This timestamp is
        the fence that covers that gap: a claim during the window is refused on
        age, so no session can be handed a provider that authenticated as the
        previous account, whatever order the teardown and a racing fill run in.
        """
        self._pool_identity_epoch = time.monotonic()

    def _claimed_under_previous_identity(self, provider: LLMProvider, spawn_time: float) -> bool:
        """Whether this queued provider predates the last identity sweep."""
        epoch = self._pool_identity_epoch
        if not epoch or spawn_time > epoch:
            return False
        return self._deps.get_identity_predicate()(provider)

    async def start_pool(self, *, blocking: bool = True) -> None:
        """Start the background session and configured warm-pool workers.

        Both paths run the same sequence -- ``prune``, the privacy-header sweep
        (:meth:`_stamp_privacy_headers_for_startup`), the background session,
        the pool -- and differ only in what the caller awaits: the blocking
        path awaits all of it; the non-blocking path returns as soon as the
        sequence is scheduled, so the sweep, whose cost scales with the
        retained privacy-flagged rows (a cross-process lock and two header
        reads each, off the loop), never sits between a live-config apply or a
        background-session restart and its return.
        """
        if self._pool_started or not self._owner._provider_factory:
            return

        self._owner._session_map.prune()
        self._pool_started = True

        if not blocking:

            async def _start_bg_and_pool() -> None:
                await self._stamp_privacy_headers_for_startup()
                await self._ensure_background_unless_lazy()
                await self._owner._fill_warm_pool()
                if self._pool_size:
                    self._start_health_loop()

            task = asyncio.create_task(_start_bg_and_pool())
            self._owner._background_tasks.add(task)
            task.add_done_callback(self._owner._background_tasks.discard)
            self._deps.logger.info("Background session starting (non-blocking)")
            return

        await self._stamp_privacy_headers_for_startup()
        await self._ensure_background_unless_lazy()
        self._deps.logger.info("Background session ready")

        # This start runs in its caller's task, which ``close_all`` does not
        # cancel; a close that began during the awaits above has already
        # cancelled the pool's tasks, so a fill or loop made now outlives it.
        if getattr(self._owner, "final_drain_started", False) is True:
            return
        if self._pool_size:
            task = asyncio.create_task(self._owner._fill_warm_pool())
            self._owner._background_tasks.add(task)
            task.add_done_callback(self._owner._background_tasks.discard)
            self._start_health_loop()

    def _start_health_loop(self) -> None:
        """Start the pool's health loop unless the one ``_pool_health_task`` names runs.

        A start that follows a ``_pool_started`` reset with no cancel (the sessions
        restart after its provider reload, or a second config apply that lands while
        the first start is still filling) keeps the running loop, so one loop sweeps
        the queue. A caller that wants a fresh loop cancels the running one and
        clears ``_pool_health_task`` before it starts the pool.
        """
        running = self._pool_health_task
        if running is not None and not running.done():
            return
        task = asyncio.create_task(self._owner._pool_health_loop())
        self._pool_health_task = task
        self._owner._background_tasks.add(task)
        task.add_done_callback(self._owner._background_tasks.discard)

    async def _ensure_background_unless_lazy(self) -> None:
        """Start the persistent background session now, unless it can wait.

        On a backend whose background one-liners run on the shared multiplexed
        runtime, the persistent session serves only the occasional background
        turn (``SessionManager.get_or_create`` creates it on that first turn).
        Starting it at boot held a whole idle agent process -- about 430 MB --
        on every gateway, used or not. Other backends route every background
        call through it, so they keep the boot start.
        """
        if self._owner._bg_backend_supports_runtime():
            self._deps.logger.info("Background session deferred to its first use")
            return
        await self._owner._ensure_background()

    async def _stamp_privacy_headers_for_startup(self) -> None:
        """Stamp the mode into the flagged rows' transcript headers, once per start.

        The privacy-flagged rows ``prune`` kept (it removes none of them):
        whether each one's transcript header already records the mode is a
        disk read, taken on a worker thread rather than on this loop inside
        prune, and the header is written where it does not. Housekeeping: a
        failure leaves the headers for the next startup and must not stop the
        pool from starting.
        """
        try:
            await self._owner._session_map.stamp_privacy_headers()
        except Exception:  # noqa: BLE001 - startup housekeeping never blocks the pool
            self._deps.logger.warning(
                "could not stamp privacy modes into the flagged threads' transcript headers",
                exc_info=True,
            )

    async def _fill_warm_pool(self) -> None:
        """Spawn providers up to the configured size and enqueue them."""
        if not self._pool_size or not self._owner._provider_factory:
            return
        if self._pool_fill_active:
            # A refill is already live. The fill lock guards the queue mutations
            # but is released across each start wait, so this flag is what serializes
            # whole refills: the running loop reaches the target, and a second
            # refill racing it would only risk overshooting the size.
            return
        self._pool_fill_active = True
        try:
            await self._fill_warm_pool_loop()
        finally:
            self._pool_fill_active = False

    async def _fill_warm_pool_loop(self) -> None:
        while True:
            provider: LLMProvider | None = None
            starting_pid: int | None = None
            stale_identity = False
            try:
                # The fill lock guards the shape read and the enqueue, not the
                # per-iteration start-permit wait: a caller waiting on the lock
                # (``refresh_defaults`` / ``reload_provider_factory`` from a
                # config apply, or the identity sweep's ``_retire_kiro_warm_pool``)
                # interleaves between iterations and waits at most one start,
                # not the whole refill. The epoch fence (see
                # ``mark_identity_epoch``) covers the gap the released lock opens
                # around the start: a provider that authenticated before an
                # identity change is discarded at the enqueue re-check below
                # rather than seeded behind the drain, and refused on age at
                # claim time, whatever order it and the teardown run in.
                async with self._pool_fill_lock:
                    factory = self._owner._provider_factory
                    if factory is None or self._warm_pool.qsize() >= self._pool_size:
                        return
                    provider = factory(
                        "",
                        agent=self._pool_agent or None,
                        cwd=self._pool_cwd or None,
                    )
                # A recorded broken kiro-cli KAS extract, or a start that failed
                # because kiro-cli is signed out, fails every retry the same way until
                # it is fixed, so the pool stops here instead of respawning each sweep.
                if await warm_pool_start_held(provider):
                    provider = None  # built, never started: nothing to discard
                    break
                async with self._owner._start_sem:
                    # Age includes startup time. Startup takes seconds, while
                    # the warm-pool TTL is 1800 seconds; more importantly, a
                    # start spanning an identity epoch stays pre-epoch.
                    spawn_time = time.monotonic()
                    # The MCP generation this start projects from; compared at the
                    # enqueue re-check (``mark_mcp_config_changed``).
                    mcp_generation = self._mcp_config_generation
                    pre_spawn = await pre_spawn_identity(
                        getattr(self._owner, "spawn_identity_reader", None)
                    )
                    # The permit wait runs with the fill lock released, so a
                    # config apply can turn the pool off or swap the factory in
                    # it. A provider whose pool was turned off, filled or given a
                    # new factory in that wait is never started; the next
                    # iteration re-reads the installed shape.
                    if (
                        self._owner._provider_factory is not factory
                        or self._warm_pool.qsize() >= self._pool_size
                    ):
                        provider = None  # built, never started: nothing to discard
                        continue
                    await provider.start()
                # Fill-time is authentication time for a pooled provider --
                # a claim months of seconds later must compare against THIS
                # account, not the claim-time one (first-stamp-wins in the
                # helper keeps later starts from relabeling it). The stamp
                # read suspends before the pool queue (the orphan sweep's
                # pool-PID union) can see this provider, so shield its PID
                # for the span.
                starting_pid = spawn_pid(provider)
                if starting_pid is not None:
                    self._owner._starting_pids.add(starting_pid)
                # The stamp read is a multi-second suspension point reached
                # after the child's process already started but before it is
                # registered anywhere a sweep can see; its ``finally`` discards
                # the child if a cancellation (or an enqueue the revalidation
                # refuses) leaves ``provider`` set, so a cancelled stamp never
                # leaks the started process.
                try:
                    await stamp_spawn_identity(
                        getattr(self._owner, "spawn_identity_reader", None),
                        provider,
                        pre_spawn=pre_spawn,
                    )
                    async with self._pool_fill_lock:
                        # Revalidate under the lock before enqueueing: the lock
                        # is released across the start, so a config apply or the
                        # identity sweep can swap the factory, drain the queue, or
                        # mark the identity epoch in that window.
                        factory_ok = (
                            self._owner._provider_factory is factory
                            and self._warm_pool.qsize() < self._pool_size
                        )
                        stale_identity = self._claimed_under_previous_identity(provider, spawn_time)
                        # An MCP write landed while this provider started, after the
                        # gate's snapshots could include it: one that cannot apply
                        # it live is not enqueued, any other is marked.
                        mcp_changed = self._mcp_config_generation != mcp_generation
                        stale_mcp = mcp_changed and not live_sessions_apply_mcp_live([provider])
                        if factory_ok and not stale_identity and not stale_mcp:
                            if mcp_changed:
                                mark_reinjecting_providers([provider])
                            self._warm_pool.put_nowait((provider, spawn_time))
                            provider = None
                    if provider is None:
                        self._deps.logger.info(
                            "Warm pool: spawned process (pool=%d/%d agent=%s)",
                            self._warm_pool.qsize(),
                            self._pool_size,
                            self._pool_agent or "default",
                        )
                finally:
                    if provider is not None:
                        # Enqueue refused (factory swapped, pool full, an MCP
                        # change it cannot apply, or the
                        # provider authenticated before an identity epoch), or
                        # the stamp was cancelled: the child started but is
                        # unusable, so discard it here rather than leak it.
                        await self._owner._discard_pool_provider(provider, "Warm pool fill cleanup")
                        provider = None
                    if starting_pid is not None:
                        self._owner._starting_pids.discard(starting_pid)
                # Re-seeding a drained pool is only safe while the identity is
                # unchanged: a provider refused on the epoch means an identity
                # change is draining the pool, so stop instead of re-spawning
                # against the retired identity. The periodic health sweep
                # refills the pool afterward. A factory swap or a filled pool
                # just re-reads the installed factory next iteration.
                if stale_identity:
                    break
            except Exception as exc:
                self._deps.logger.warning("Warm pool: failed to spawn process", exc_info=True)
                note_warm_pool_start_failed(exc, provider)
                break
            finally:
                if provider is not None:
                    await self._owner._discard_pool_provider(provider, "Warm pool fill cleanup")

    def _dispatch_hard_kill(self, provider: LLMProvider) -> None:
        """Dispatch a blocking provider kill without blocking the event loop."""
        self.dispatch_hard_kill(
            provider,
            get_sync_kill_provider=self._deps.get_sync_kill_provider,
            get_subprocess_executor=self._deps.get_subprocess_executor,
        )

    @staticmethod
    def dispatch_hard_kill(
        provider: LLMProvider,
        *,
        get_sync_kill_provider: Callable[[], KillProvider],
        get_subprocess_executor: Callable[[], Executor],
    ) -> None:
        """Static implementation used by the facade's legacy static seam."""
        try:
            asyncio.get_running_loop().run_in_executor(
                get_subprocess_executor(),
                get_sync_kill_provider(),
                provider,
            )
        except RuntimeError:
            # Executor shutdown is possible during gateway teardown.  Running
            # the kill inline can block on waitpid/taskkill and stall watchdogs.
            threading.Thread(
                target=get_sync_kill_provider(),
                args=(provider,),
                daemon=True,
            ).start()

    async def _discard_pool_provider(self, provider: LLMProvider, context: str) -> None:
        """Bound, verify, and if necessary hard-kill a discarded provider."""
        client = getattr(provider, "_client", None) or getattr(provider, "client", None)
        pid = getattr(client, "_pid", None)
        # A pooled process that is discarded unclaimed never ran a turn; its KAS
        # session's record goes once the shutdown is confirmed. No session key maps
        # it, so there is no resume to stop.
        from kiro_crew.kas_record_retirement import never_prompted_session, retire_never_prompted

        unused_sid = never_prompted_session(provider)
        try:
            await asyncio.wait_for(provider.shutdown(), timeout=self._deps.get_discard_timeout())
            if unused_sid:
                await asyncio.to_thread(retire_never_prompted, provider, unused_sid)
        except asyncio.CancelledError:
            # Awaiting an offload here would immediately re-raise cancellation;
            # synchronous kill blocks the loop, so dispatch before propagating.
            self._owner._dispatch_hard_kill(provider)
            raise
        except Exception:
            self._deps.logger.warning(
                "%s: provider shutdown failed — falling back to hard kill",
                context,
                exc_info=True,
            )
        except BaseException:
            self._owner._dispatch_hard_kill(provider)
            raise

        if isinstance(pid, int):
            still_alive = self._deps.get_pid_exists()(pid)
        else:
            try:
                still_alive = provider.is_process_alive()
            except Exception:
                still_alive = False
        if not still_alive:
            return

        self._deps.logger.warning(
            "%s: provider process (pid=%s) still alive after shutdown — hard-killing",
            context,
            pid,
        )
        try:
            # Shielded: a cancel that lands while the kill waits for a free worker
            # still propagates, but the queued kill stays queued and runs.
            await asyncio.shield(
                asyncio.get_running_loop().run_in_executor(
                    self._deps.get_subprocess_executor(),
                    self._deps.get_sync_kill_provider(),
                    provider,
                )
            )
        except Exception:
            # Batch callers must continue to later providers even if one
            # executor submission or kill fails.
            self._deps.logger.warning(
                "%s: executor hard kill failed (pid=%s) — dispatching to a dedicated thread",
                context,
                pid,
                exc_info=True,
            )
            self._owner._dispatch_hard_kill(provider)

    def _record_pool_decision(self, decision: str, key: str) -> None:
        """Count one bounded-cardinality warm-pool decision."""
        try:
            self._deps.get_recorder().counter(
                "kirocrew.session.pool.decision",
                1,
                attrs={
                    "outcome": decision if decision in self._deps.pool_decisions else "other",
                    "channel": self._deps.telemetry_channel_of(key),
                },
            )
        except Exception:
            self._deps.logger.debug("pool decision metric emit failed", exc_info=True)

    def _claim_from_pool(self, agent: str | None) -> tuple[LLMProvider, float] | None:
        """Claim a provider only when the requested and pooled agents match."""
        if self._warm_pool.empty():
            return None
        requested = agent if agent else (self._pool_agent or "")
        pool_agent = self._pool_agent or ""
        if requested != pool_agent:
            return None
        try:
            return self._warm_pool.get_nowait()
        except asyncio.QueueEmpty:
            return None

    async def _drain_and_claim(self, agent: str | None) -> LLMProvider | None:
        """Claim the first live, non-expired provider available for ``agent``."""
        coder_env_kept = False

        async def claim_next() -> tuple[LLMProvider, float] | None:
            # The grant is read before each provider leaves the queue: a claim that
            # succeeds never suspends while only this frame holds the process.
            nonlocal coder_env_kept
            coder_env_kept = await asyncio.to_thread(coder_agent_env_kept)
            return self._owner._claim_from_pool(agent)

        discarded = False
        claimed = await claim_next()
        while claimed is not None:
            provider, spawn_time = claimed
            if self._claimed_under_previous_identity(provider, spawn_time):
                # Registering this would give the key a live session running as
                # the PREVIOUS account: its native conversation and any
                # extended-thinking signatures are minted under that identity,
                # which is the whole reason the sweep drops the mapped sid.
                # Refuse on age rather than trusting the teardown to have
                # already dequeued it -- claims do not take a cold-start permit,
                # so the sweep's barrier does not hold them back.
                self._deps.logger.warning(
                    "Warm pool: claimed provider predates the identity change, discarding"
                )
                discarded = True
                await self._owner._discard_pool_provider(provider, "Warm pool identity discard")
                claimed = await claim_next()
                continue

            if kiro_cli.spawned_before_tools_list_refusal(spawn_time):
                # It read its never-defer list before a request was refused for a
                # changed tools list, so it may still defer Kiro Crew's own tools
                # and hand its claimant the refusal a rebuild is escaping.
                self._deps.logger.warning(
                    "Warm pool: claimed provider predates a tools-list refusal, discarding"
                )
                discarded = True
                await self._owner._discard_pool_provider(provider, "Warm pool deferral discard")
                claimed = await claim_next()
                continue

            if coder_env_outdated(provider, coder_env_kept):
                self._deps.logger.warning(
                    "Warm pool: the owner changed the Coder variables grant, discarding"
                )
                discarded = True
                await self._owner._discard_pool_provider(provider, "Warm pool grant discard")
                claimed = await claim_next()
                continue

            age = time.monotonic() - spawn_time
            if self._pool_ttl_secs and age > self._pool_ttl_secs:
                try:
                    ttl_alive = provider.is_process_alive()
                except Exception:
                    ttl_alive = False
                ttl_log = self._deps.logger.info if ttl_alive else self._deps.logger.warning
                ttl_log(
                    "Warm pool: %.0fs old provider exceeds TTL %ds, discarding",
                    age,
                    self._pool_ttl_secs,
                )
                discarded = True
                await self._owner._discard_pool_provider(provider, "Warm pool discard")
                claimed = await claim_next()
                continue

            # Pool processes are expected to be idle, so the process-level
            # probe must be used instead of stale-activity responsiveness.
            if not provider.is_process_alive():
                self._deps.logger.warning(
                    "Warm pool: claimed provider is dead (returncode=%s), discarding",
                    provider.exit_code,
                )
                discarded = True
                await self._owner._discard_pool_provider(provider, "Warm pool discard")
                claimed = await claim_next()
                continue
            return provider

        if discarded:
            self._owner._schedule_replenish()
        return None

    def _schedule_replenish(self) -> None:
        """Schedule a refill task owned by the facade."""
        if not self._pool_size:
            return
        # A claim schedules it too. That claim starts its own chat again, never the pool.
        with one_try(None):
            task = asyncio.create_task(self._owner._fill_warm_pool())
        self._owner._background_tasks.add(task)
        task.add_done_callback(self._owner._background_tasks.discard)

    def _pool_pids(self) -> set[int]:
        """Return pooled and temporarily swept PIDs without consuming entries."""
        pids: set[int] = set()
        items: list[tuple[LLMProvider, float]] = []
        while not self._warm_pool.empty():
            try:
                items.append(self._warm_pool.get_nowait())
            except asyncio.QueueEmpty:
                break
        for provider, spawn_time in items:
            pid = getattr(getattr(provider, "client", None), "_pid", None)
            if isinstance(pid, int):
                pids.add(pid)
            self._warm_pool.put_nowait((provider, spawn_time))
        pids.update(self._pool_sweep_pids)
        return pids

    def warm_providers(self) -> list[LLMProvider]:
        """Snapshot the queued warm providers without consuming any entry.

        Drain-and-requeue like :meth:`_pool_pids` (``asyncio.Queue`` exposes no
        peek), so a concurrent claim between the get and the put-back is the
        one race: it sees a momentarily shorter queue, never a lost provider.
        Read by the MCP hot-reload gate, which must treat a pooled process as a
        live session — it already completed its handshake and loaded its MCP
        servers, so it reconciles (or fails to) exactly like a claimed one.
        """
        items: list[tuple[LLMProvider, float]] = []
        while not self._warm_pool.empty():
            try:
                items.append(self._warm_pool.get_nowait())
            except asyncio.QueueEmpty:
                break
        for entry in items:
            self._warm_pool.put_nowait(entry)
        return [provider for provider, _spawn_time in items]

    def _spare_pid_providers(self) -> list[tuple[int, LLMProvider]]:
        """Snapshot the queued spares as ``(pid, provider)``, int pids only.

        Drain-and-requeue with no await, like :meth:`warm_providers`, so a
        concurrent claim between the get and the put-back sees a momentarily
        shorter queue, never a lost provider. The pid is read HERE, inside the
        pool that owns the spare's runtime, so the caller measures and recycles
        without reading a runtime pid of its own. A provider whose pid is not an
        int yet (mid-spawn) is left out.
        """
        pairs: list[tuple[int, LLMProvider]] = []
        items: list[tuple[LLMProvider, float]] = []
        while not self._warm_pool.empty():
            try:
                items.append(self._warm_pool.get_nowait())
            except asyncio.QueueEmpty:
                break
        for entry in items:
            provider = entry[0]
            pid = getattr(  # pid-owner-ok: pool owns the spare runtime
                getattr(provider, "client", None), "_pid", None
            )
            if isinstance(pid, int):
                pairs.append((pid, provider))
            self._warm_pool.put_nowait(entry)
        return pairs

    def _remove_pooled_providers_by_pid(self, pids: set[int]) -> list[tuple[int, LLMProvider]]:
        """Take the queued providers whose runtime pid is in *pids* out of the pool.

        Drain-decide-requeue with no await, like the health sweep's survivor
        return: a provider matching *pids* is dropped (not requeued) and
        returned as ``(pid, provider)``; the rest go back. A pid in *pids*
        absent from the queue was claimed since the caller read it, so nothing
        is returned for it and the caller leaves it to the session pass. The
        dropped pids are added to ``_pool_sweep_pids`` so the periodic orphan
        sweep does not race the caller's own teardown of the same process. The
        caller uses the returned pid, reading none of its own.
        """
        removed: list[tuple[int, LLMProvider]] = []
        items: list[tuple[LLMProvider, float]] = []
        while not self._warm_pool.empty():
            try:
                items.append(self._warm_pool.get_nowait())
            except asyncio.QueueEmpty:
                break
        for provider, spawn_time in items:
            pid = getattr(  # pid-owner-ok: pool owns the spare runtime
                getattr(provider, "client", None), "_pid", None
            )
            if isinstance(pid, int) and pid in pids:
                self._pool_sweep_pids.add(pid)
                removed.append((pid, provider))
            else:
                self._warm_pool.put_nowait((provider, spawn_time))
        return removed

    def _in_flight_pids(self) -> set[int]:
        """Return a copy of the facade's start-to-registration PID guard."""
        return set(self._owner._starting_pids)

    async def _pool_health_loop(self) -> None:
        """Periodically discard dead/expired providers and refill the pool."""
        while True:
            await asyncio.sleep(self._deps.get_health_interval())
            try:
                await self._owner._sweep_warm_pool_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                self._deps.logger.exception("Pool health sweep failed")

    async def _sweep_warm_pool_once(self) -> None:
        """Perform one race-safe health sweep over the current queue snapshot."""
        if not self._pool_size:
            return
        qsize = self._warm_pool.qsize()
        if qsize:
            self._deps.logger.debug(
                "Pool health: sweeping %d providers (target=%d, ttl=%ds)",
                qsize,
                self._pool_size,
                self._pool_ttl_secs,
            )
        healthy: list[tuple[LLMProvider, float]] = []
        to_shutdown: list[LLMProvider] = []
        now = time.monotonic()
        try:
            for _ in range(qsize):
                try:
                    provider, spawn_time = self._warm_pool.get_nowait()
                except asyncio.QueueEmpty:
                    break
                age = now - spawn_time
                pid = getattr(getattr(provider, "client", None), "_pid", None)
                if isinstance(pid, int):
                    self._pool_sweep_pids.add(pid)
                if self._pool_ttl_secs and age > self._pool_ttl_secs:
                    try:
                        ttl_alive = provider.is_process_alive()
                    except Exception:
                        ttl_alive = False
                    ttl_log = self._deps.logger.info if ttl_alive else self._deps.logger.warning
                    ttl_log(
                        "Pool health: %.0fs old provider (pid=%s) exceeds TTL %ds, discarding",
                        age,
                        pid,
                        self._pool_ttl_secs,
                    )
                    to_shutdown.append(provider)
                    continue
                try:
                    alive = provider.is_process_alive()
                except Exception:
                    alive = False
                if not alive:
                    self._deps.logger.warning(
                        "Pool health: dead provider (pid=%s, returncode=%s, age=%.0fs), discarding",
                        pid,
                        provider.exit_code,
                        age,
                    )
                    to_shutdown.append(provider)
                    continue
                self._deps.logger.debug("Pool health: provider pid=%s alive (age=%.0fs)", pid, age)
                healthy.append((provider, spawn_time))
        finally:
            # Survivors return before any await so a claimant never observes an
            # avoidable empty-queue window.  Sweep shields clear even if
            # cancellation interrupts a later provider shutdown.
            try:
                for entry in healthy:
                    self._warm_pool.put_nowait(entry)
                await discard_taken(self._owner, to_shutdown, "Pool health discard")
            finally:
                self._pool_sweep_pids.clear()

        removed = qsize - len(healthy)
        deficit = self._pool_size - len(healthy)
        if removed:
            self._deps.logger.info(
                "Pool health: removed %d dead/expired, %d healthy remain",
                removed,
                len(healthy),
            )
        elif deficit > 0:
            self._deps.logger.debug(
                "Pool health: pool under target (%d healthy, target=%d), replenishing",
                len(healthy),
                self._pool_size,
            )
        else:
            self._deps.logger.debug("Pool health: all %d providers healthy", len(healthy))
        if removed or deficit > 0:
            self._owner._schedule_replenish()

    async def drain_warm_pool(self) -> list[LLMProvider]:
        """Remove and return all queued providers without shutting them down."""
        drained: list[LLMProvider] = []
        while not self._warm_pool.empty():
            try:
                provider, _ = self._warm_pool.get_nowait()
                drained.append(provider)
            except asyncio.QueueEmpty:
                break
        if drained:
            self._deps.logger.info("Drained %d provider(s) from warm pool", len(drained))
        return drained

    async def _retire_kiro_warm_pool(self) -> bool:
        """Discard providers authenticated against the Kiro identity store."""
        keep: list[tuple[LLMProvider, float]] = []
        drop: list[LLMProvider] = []
        complete = True
        # The fill lock serializes this drain against the fill's own queue
        # mutations, so a concurrent iteration cannot enqueue mid-drain. A fill
        # suspended in a start holds no lock, so it can still enqueue a provider
        # that authenticated before an identity change after the drain; the
        # epoch fence (see ``mark_identity_epoch``) disqualifies that provider on
        # age at claim time.
        async with self._pool_fill_lock:
            for _ in range(self._warm_pool.qsize()):
                try:
                    provider, spawn_time = self._warm_pool.get_nowait()
                except asyncio.QueueEmpty:
                    break
                if self._deps.get_identity_predicate()(provider):
                    pid = getattr(getattr(provider, "client", None), "_pid", None)
                    if isinstance(pid, int):
                        self._pool_sweep_pids.add(pid)
                    drop.append(provider)
                else:
                    keep.append((provider, spawn_time))
            for entry in keep:
                self._warm_pool.put_nowait(entry)
            for index, provider in enumerate(drop):
                try:
                    await provider.shutdown()
                except Exception:
                    self._deps.logger.warning(
                        "Failed to discard a pooled provider after an identity change",
                        exc_info=True,
                    )
                    complete = False
                except BaseException:
                    # This provider and the rest have left the queue: no later drain or
                    # shutdown would find them.
                    for abandoned in drop[index:]:
                        self._owner._dispatch_hard_kill(abandoned)
                    raise
        if drop:
            self._deps.logger.info(
                "Discarded %d pooled provider(s) started under the previous account",
                len(drop),
            )
        return complete
