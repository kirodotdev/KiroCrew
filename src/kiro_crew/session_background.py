"""Background-session runtime boundary for :mod:`kiro_crew.session`.

The session manager has two background execution shapes:

* a persistent ``BACKGROUND_KEY`` provider stored in the owner's live-session
  registry, used by provider backends that cannot share an ``AcpRuntime``; and
* a multiplexed runtime that gives each caller an ephemeral session handle.

This module owns the latter runtime's slot, lock, and draining list while using
the owner facade for registry and lifecycle operations.  It deliberately does
not import ``kiro_crew.session`` at runtime: the facade injects module-level
compatibility seams through :class:`BackgroundRuntimeDeps`.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncGenerator, AsyncIterator, Callable, MutableMapping, Set
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, cast

from kiro_crew.agent_discovery import warm_agent_specs
from kiro_crew.agent_scratch import SharedScratchJoinError
from kiro_crew.agent_sdk.tool_gate import harness_sandbox_mode
from kiro_crew.agent_sdk.tool_search import ToolSearchSettings
from kiro_crew.background_backend import background_backend_for
from kiro_crew.kiro_prerequisite import (
    identity_park_grace_remaining,
    mark_identity_parked,
    pre_spawn_identity,
    spawn_pid,
    stamp_spawn_identity,
)
from kiro_crew.metrics.sessions import (
    END_REASON_RECYCLED,
    discard_session_start,
    record_session_ended,
    record_session_started,
)
from kiro_crew.session_allocation_parts.companions import sandbox_tier_tightened
from kiro_crew.session_cleanup import SessionCleanup
from kiro_crew.session_cleanup_leftovers import spawned_start_id
from kiro_crew.session_rss_rebound import (
    RSS_SETTLE_SECS,
    RssFootprint,
    RssRecycle,
    judge_rss_reading,
    own_footprint,
    prune_rss_records,
)
from kiro_crew.ssh_auth_sock_consent import coder_env_outdated
from kiro_crew.start_priority import PrioritySemaphore, StartPriority

if TYPE_CHECKING:
    from kiro_crew.acp.types import AcpEvent
    from kiro_crew.providers.base import LLMProvider

#: Tree-RSS ceiling (MiB) for the persistent background runtime when
#: ``session.watchdog_rss_max_mb`` is 0 or higher. Its turns are tiny text
#: prompts, so a transcript of oversized records grows the tree long before the
#: context or prompt criteria fire; observed at 1.9 GB. A runtime that starts
#: above it is held at its own footprint (``_rss_recycle_reason``). Recycling it
#: spawns the replacement first, so no user sees it.
BACKGROUND_RSS_FALLBACK_MB = 1536
#: Seconds a parked ``_bg`` runtime may stay parked. Past it the drain reap kills
#: it even while it still reports a session: a probe that keeps answering busy
#: would otherwise keep a multi-GB process alive until the gateway restarts.
#: The kill ends any turn still running there, such as a history consolidation
#: (it has no timeout) past 15 minutes; bounding the process is worth that.
BG_PARK_MAX_SECS = 900.0
#: Most parked ``_bg`` runtimes kept at once; the drain reap kills the oldest
#: beyond it, busy or not, so displacement outpacing the drain stays bounded.
#: Three quick displacements therefore end the oldest runtime's turns.
BG_PARKED_MAX = 2
#: ``_is_stale`` reasons that kill a busy runtime instead of parking it: past the
#: handle ceiling the process itself is the danger. ``"rss"`` is not one: an RSS
#: kill would end the live background turns of a runtime that has merely grown.
#: A busy runtime stale by RSS parks, bounded by ``BG_PARK_MAX_SECS`` and
#: ``BG_PARKED_MAX``.
_BG_KILL_NOW_STALE_REASONS = frozenset({"handles"})
#: When a runtime was parked on the drain list, for ``BG_PARK_MAX_SECS``.
_BG_PARKED_AT_ATTR = "_kc_bg_parked_at"


class _BackgroundSessionEntry(Protocol):
    """The live-registry session shape used by the background boundary."""

    provider: LLMProvider
    semaphore: asyncio.BoundedSemaphore
    #: The task holding ``semaphore``, as ``_Session.turn_owner`` records it.
    turn_owner: Any
    prompt_count: int
    #: The ``backend_override`` the entry was created with (``_Session.backend_override``).
    backend_override: str | None

    def adopt_provider(self, provider: LLMProvider) -> None: ...


class _BackgroundRuntime(Protocol):
    """The subset of ``AcpRuntime`` used by the background boundary."""

    pid: int | None
    acp_backend: str
    #: The session tree's ``$KIROCREW_SCRATCH`` directory; a replacement inherits it.
    work_scratch_dir: Path | None
    sandbox_mode: str

    def is_alive(self) -> bool: ...

    def has_active_or_initializing_sessions(self) -> bool: ...

    async def _is_stale(self) -> str | None: ...

    async def spawn(self) -> None: ...

    async def kill(self, expected: bool = False, reason: str = "") -> None: ...

    async def create_session(
        self,
        *,
        agent: str,
        start_priority: StartPriority = StartPriority.BACKGROUND,
        bg_runtime_start: bool = False,
    ) -> object: ...


class _BackgroundOwner(Protocol):
    """Facade operations and shared state consumed by this service.

    Calls between extracted boundaries deliberately go through this protocol so
    existing ``patch.object(manager, ...)`` seams continue to observe the same
    dispatch points after the facade is wired to the service.
    """

    _cfg: Any
    _provider_factory: Callable[..., LLMProvider] | None
    _sessions: MutableMapping[str, _BackgroundSessionEntry]
    _lock: asyncio.Lock
    _closing: bool
    _start_sem: PrioritySemaphore
    #: The facade's start-to-registration PID guard (see ``spawn_pid``):
    #: freshly-started background providers/runtimes are shielded here while
    #: the spawn-identity stamp read suspends before registration.
    _starting_pids: set[int]
    #: The manager's own tasks; its shutdown cancels and awaits each one.
    _background_tasks: set[asyncio.Task[Any]]

    async def _ensure_background(
        self, *, start_priority: StartPriority = StartPriority.BACKGROUND
    ) -> None: ...

    def _advance_session_generation(self, key: str) -> int: ...

    def session_generation(self, key: str) -> int: ...

    def absorb_orphaned_release(self, key: str) -> bool: ...

    def _dispatch_hard_kill(self, provider: LLMProvider) -> None: ...

    def _configured_bg_backend_raw(self) -> str | None: ...

    def _bg_backend_override(self) -> str | None: ...

    def _configured_bg_backend(self) -> str: ...

    def _bg_backend_supports_runtime(self) -> bool: ...

    async def _reap_drained_bg_runtimes_locked(self) -> None: ...

    async def _displace_bg_runtime_locked(
        self,
        runtime: _BackgroundRuntime,
        cached_backend: str,
        configured_backend: str,
    ) -> None: ...

    async def _retire_stale_backend_bg_runtime(self) -> None: ...

    async def _provider_backed_bg_session(
        self, start_priority: StartPriority = StartPriority.BACKGROUND
    ) -> object: ...

    def get_pid(self, key: str) -> int | None: ...  # pid-owner-ok: _bg runtime owner

    async def _evict_stale_session(self, key: str, session: _BackgroundSessionEntry) -> None: ...

    async def _reacquire_and_validate(
        self,
        key: str,
        session: _BackgroundSessionEntry,
        *,
        refuse_looser_tier: bool = True,
    ) -> bool: ...


@dataclass(slots=True)
class BackgroundRuntimeState:
    """Mutable state exclusively owned by ``BackgroundSessionRuntime``."""

    runtime: _BackgroundRuntime | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    #: Single-flight guards for ``_ensure_background``, one per start priority,
    #: so concurrent first users of ``_bg`` share one cold start.
    ensure_foreground_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    ensure_background_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    draining: list[_BackgroundRuntime] = field(default_factory=list)
    #: The latest start of a new ``_bg`` conversation: one runs at a time, so turns
    #: that end together share it.
    new_conversation: asyncio.Task[None] | None = None
    #: The ``$KIROCREW_SCRATCH`` tree the sessions on the ``_bg`` runtime use,
    #: recorded from every runtime observed in the slot and handed to each
    #: replacement. State, not a call-local: a stale runtime is detached and
    #: the slot cleared BEFORE its replacement spawns, so a replacement that
    #: fails to spawn would otherwise leave the next call with no runtime to
    #: read the tree from, and its replacement would start an empty one.
    inherited_scratch: Path | None = None
    #: Background runtime pid -> the tree its first two readings found it at,
    #: which ``session_rss_rebound.judge_rss_reading`` judges later readings by.
    rss_footprints: dict[int, RssFootprint] = field(default_factory=dict)
    #: Never written. ``judge_rss_reading`` reads it for the rebound rule, which
    #: is for a chat whose fresh process restores its history; a background
    #: replacement starts an empty conversation and takes its own footprint.
    rss_recycled: dict[str, RssRecycle] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class BackgroundRuntimeDeps:
    """Injected leaf dependencies and compatibility seams.

    The facade should supply callables that resolve patchable module globals at
    call time.  In particular, ``runtime_types`` stays lazy to avoid recreating
    the ``session -> acp.runtime -> acp.client -> session`` import cycle.
    """

    logger: logging.Logger
    background_key: str
    background_agent: str
    heartbeat_key: str
    runtime_agent: str
    acp_backend_kiro: str
    bg_recycle_pct: float
    bg_blind_recycle_prompts: int
    bg_new_conversation_prompts: int
    #: ``session.watchdog_rss_max_mb`` read live, off the same state the cleanup
    #: sweep's RSS check reads, so a config change applies on the next
    #: background turn. ``0`` means ``BACKGROUND_RSS_FALLBACK_MB`` here.
    rss_max_mb: Callable[[], int]
    #: Resident MiB of a pid's whole process tree, or ``None`` when unreadable.
    tree_rss_mb: Callable[[int], int | None]
    runtime_backends: Callable[[], Set[str]]
    context_pct_is_unknown: Callable[[LLMProvider], bool]
    runtime_types: Callable[
        [],
        tuple[Callable[..., _BackgroundRuntime], type[BaseException]],
    ]
    session_factory: Callable[..., _BackgroundSessionEntry]
    first_turn_nothing_armed: object
    provider_bg_session_factory: Callable[[_BackgroundSessionEntry], _ProviderBgSession]
    session_closing_error: Callable[[str], BaseException]


def _mark_parked(runtime: object) -> None:
    """Stamp when *runtime* went onto the drain list; a re-park keeps the first stamp."""
    if isinstance(getattr(runtime, _BG_PARKED_AT_ATTR, None), (int, float)):
        return
    try:
        setattr(runtime, _BG_PARKED_AT_ATTR, time.monotonic())
    except Exception:
        # A runtime that refuses the stamp is reaped on the busy probe alone.
        pass


def _session_count(runtime: object) -> int | str:
    """Sessions registered or initializing on *runtime*, for a kill log line.

    Read before the kill, which clears them; ``"unknown"`` when the runtime does
    not expose the counts.
    """
    queues = getattr(runtime, "_session_queues", None)
    inits = getattr(runtime, "_session_inits_in_flight", 0)
    if not isinstance(queues, dict) or type(inits) is not int:
        return "unknown"
    return len(queues) + inits


def _park_expired(runtime: object, now: float) -> bool:
    """Whether *runtime* has been parked longer than ``BG_PARK_MAX_SECS``."""
    parked_at = getattr(runtime, _BG_PARKED_AT_ATTR, None)
    return isinstance(parked_at, (int, float)) and now - parked_at > BG_PARK_MAX_SECS


#: Attribute ``mark_context_overflowed`` leaves on a provider; read only by
#: ``recycle_background`` and gone with the provider it recycles.
_CONTEXT_OVERFLOWED_ATTR = "_kc_bg_context_overflowed"


def mark_context_overflowed(provider: object) -> None:
    """Record that ``provider``'s last turn was refused as too long for its window.

    Best-effort: a provider that refuses the attribute simply keeps the
    threshold criteria. Harmless on a provider that is not the ``_bg`` entry,
    since nothing else reads it.
    """
    try:
        setattr(provider, _CONTEXT_OVERFLOWED_ATTR, True)
    except Exception:
        pass


async def leave_unanswered_prompt(provider: LLMProvider) -> None:
    """Start an empty conversation when *provider*'s last prompt has no answer.

    The agent may still answer it, and nothing tells that text from the next answer.
    Claude Code also hands it to the model in one message with the next prompt. A turn
    on the shared ``_bg`` conversation calls this once it holds the permit. A backend
    without a reset on its live process, or one that fails it, is restarted.
    """
    if getattr(provider, "prompt_unanswered", False) is not True:
        return
    session = cast(Any, provider)
    try:
        await session.new_conversation()
    except Exception as exc:
        logging.getLogger("kiro_crew.session").warning(
            "No new background conversation after an unanswered prompt; restarting it: %s", exc
        )
        await session.restart()


class _ProviderBgSession:
    """``AcpSessionHandle``-compatible handle over the shared background entry.

    All callers share one provider session, so turns are serialized by the
    existing per-session semaphore.  The adapter is plumbing only: event parsing
    remains the provider's responsibility.
    """

    #: Every turn through this handle is appended to the ONE persistent ``_bg``
    #: conversation, so the caller must run ``recycle_background()`` after it or
    #: that conversation grows for the whole gateway uptime. A runtime handle
    #: owns an ephemeral session and carries no such marker.
    shares_background_conversation = True

    def __init__(self, sess: _BackgroundSessionEntry) -> None:
        self._sess = sess
        self._sem_held = False
        #: The provider's billing stats as this handle's latest turn found them on
        #: taking the permit, as a 1-tuple; empty while that turn still waits. The
        #: caller's own snapshot can predate another caller's turn run in between.
        self.stats_at_permit: tuple[Any, ...] = ()
        #: Whether ``sess`` was spawned under a looser ``agent.sandbox`` than is now
        #: configured; ``_provider_backed_bg_session`` supplies the real check.
        self.looser_than_configured: Callable[[], bool] = lambda: False

    @property
    def provider(self) -> LLMProvider:
        """The provider serving this handle, for attribution reads.

        A turn's usage row passes this handle as ``model_source``; the
        ``harness`` metric attribute unwraps it here to name the backend that
        ran the turn. Read-only: turns still go through :meth:`prompt`.
        """
        return self._sess.provider

    @property
    def session_id(self) -> str:
        try:
            return self._sess.provider.session_id
        except Exception:
            return ""

    def _release(self) -> None:
        if self._sem_held:
            self._sem_held = False
            self._sess.semaphore.release()

    async def prompt(
        self,
        message: str,
        timeout: float | None = None,
        *,
        allow_image: bool = True,
        prompt_gate: Callable[[], None] | None = None,
    ) -> AsyncIterator[AcpEvent]:
        # timeout is accepted for AcpSessionHandle signature parity; the
        # underlying provider/client manages its own stale-turn watchdog.
        # Function-local: importing this module does not load the billing helpers.
        from kiro_crew.llm_helpers import _billing_stats

        self.stats_at_permit = ()
        await self._sess.semaphore.acquire()
        self._sem_held = True
        self.stats_at_permit = (_billing_stats(self),)
        try:
            # A handle can outlive a tightening, so each turn checks once it holds the permit.
            if self.looser_than_configured():
                raise RuntimeError(
                    "background session unavailable: spawned under a looser "
                    "agent.sandbox than is now configured"
                )
            stream_kwargs: dict[str, Any] = {"allow_image": allow_image}
            if prompt_gate is not None:
                stream_kwargs["prompt_gate"] = prompt_gate
            await leave_unanswered_prompt(self._sess.provider)
            # aclosing(): a close of this stream closes the provider's, which holds its turn.
            turn = self._sess.provider.stream(message, **stream_kwargs)
            async with contextlib.aclosing(cast("AsyncGenerator[AcpEvent, None]", turn)) as events:
                async for event in events:
                    yield event
        finally:
            self._release()

    async def reject_tool(self, request_id: str | int, reason: str = "") -> None:
        # *reason* only when given: a provider without the keyword takes the bare reject.
        await self._sess.provider.reject_tool(request_id, **({"reason": reason} if reason else {}))

    async def destroy(self) -> None:
        # The background _Session is persistent and shared — never tear it down
        # here. Just release the turn semaphore deterministically so the next
        # caller isn't blocked on generator finalization.
        self._release()


class BackgroundSessionRuntime:
    """Composition service for persistent and multiplexed background sessions."""

    def __init__(self, owner: _BackgroundOwner, deps: BackgroundRuntimeDeps) -> None:
        self._owner = owner
        self._deps = deps
        self.state = BackgroundRuntimeState()

    # Compatibility-shaped properties keep the migrated method bodies close to
    # their source while making BackgroundRuntimeState the sole state owner.
    @property
    def _bg_runtime(self) -> _BackgroundRuntime | None:
        return self.state.runtime

    @_bg_runtime.setter
    def _bg_runtime(self, runtime: _BackgroundRuntime | None) -> None:
        self.state.runtime = runtime

    @property
    def _bg_runtime_lock(self) -> asyncio.Lock:
        return self.state.lock

    @_bg_runtime_lock.setter
    def _bg_runtime_lock(self, lock: asyncio.Lock) -> None:
        self.state.lock = lock

    @property
    def _draining_bg_runtimes(self) -> list[_BackgroundRuntime]:
        return self.state.draining

    @_draining_bg_runtimes.setter
    def _draining_bg_runtimes(self, runtimes: list[_BackgroundRuntime]) -> None:
        self.state.draining = runtimes

    def peek_runtime(self) -> _BackgroundRuntime | None:
        """The multiplexed background runtime when it is up, else ``None``. Never starts one."""
        runtime = self.state.runtime
        if runtime is None or not runtime.is_alive():
            return None
        return runtime

    async def _ensure_background(
        self, *, start_priority: StartPriority = StartPriority.BACKGROUND
    ) -> None:
        """Create the persistent background session if it doesn't exist.

        ``start_priority`` is the cold start's place in the queues: a caller a
        person is waiting on (``get_bg_session``) names its own.

        Single-flight per priority: one cold start of each priority runs at a
        time. A caller arriving while a start it may wait for is in flight
        waits, then returns once the session is registered; it starts its own
        only if that start failed. A ``BACKGROUND`` caller waits for an
        in-flight start of either priority. A ``FOREGROUND`` caller waits only
        for a ``FOREGROUND`` one: waiting behind a background start would queue
        a person at background priority in ``_start_sem``. That is the one case
        where two starts can overlap, and the loser is shut down at
        registration.
        """
        background_key = self._deps.background_key
        async with self._owner._lock:
            if self._owner._closing or background_key in self._owner._sessions:
                return
        foreground = self.state.ensure_foreground_lock
        if start_priority is StartPriority.FOREGROUND:
            async with foreground:
                await self._ensure_background_single(start_priority=start_priority)
            return
        async with self.state.ensure_background_lock:
            if foreground.locked():
                # Wait out the in-flight foreground start without holding its
                # lock across this caller's own start.
                async with foreground:
                    pass
            await self._ensure_background_single(start_priority=start_priority)

    async def _ensure_background_single(self, *, start_priority: StartPriority) -> None:
        """Body of :meth:`_ensure_background`; caller holds its single-flight lock."""
        background_key = self._deps.background_key
        background_agent = self._deps.background_agent
        logger = self._deps.logger
        async with self._owner._lock:
            if self._owner._closing or background_key in self._owner._sessions:
                return
        # Create outside lock
        if not self._owner._provider_factory:
            return
        # Warm the agent-spec snapshot off the loop: the factory reads the model
        # pin from it synchronously, and at gateway start it is still cold (first
        # ``mc-discovery`` refresh in flight), which would put this persistent
        # session on the chat model for the gateway's lifetime. Once, no retry.
        # Before the permit, so the identity-sweep barrier covers only the spawn.
        await warm_agent_specs(operation="ensure_background", source="unknown")
        # Hold the permit through stamping AND registration: the identity sweep
        # drains cold-start permits as its barrier, and a started-but-unregistered
        # (possibly wrong-account) provider would otherwise register unstamped
        # after the sweep. Explicit acquire/release, not ``async with``, so the
        # start-failure return keeps its exception semantics while registration
        # failures still PROPAGATE (see the rollback handler). Lock order matches
        # the sweep's (permit -> owner._lock).
        await self._owner._start_sem.acquire(start_priority)
        try:
            # A reset of the key after this read makes the start below stale.
            generation = self._owner.session_generation(background_key)
            try:
                override = self._owner._bg_backend_override()
                if override is None:
                    provider = self._owner._provider_factory(background_key, agent=background_agent)
                else:
                    provider = self._owner._provider_factory(
                        background_key, agent=background_agent, backend_override=override
                    )
                provider.start_priority = start_priority
                pre_spawn = await pre_spawn_identity(
                    getattr(self._owner, "spawn_identity_reader", None)
                )
                await provider.start()
            except Exception as exc:
                # No kiro-cli is the expected state right after a fresh install,
                # and the dashboard answers it with its Set up Kiro page; the
                # message already names the directories searched and the fix,
                # so a traceback would only bury it.
                if getattr(exc, "kiro_cli_missing", False) is True:
                    logger.warning("Background session not started: %s", exc)
                else:
                    logger.warning("Failed to create background session", exc_info=True)
                return
            # Best-effort spawn-account record; see flag_identity_stamp_mismatches.
            # A cancellation landing in this read would leak the started
            # provider before registration below, so kill it on the way out
            # (the permit's finally releases the barrier either way). The read
            # also suspends before the session map can see this provider, so
            # shield its PID from the orphan sweep for the span.
            starting_pid = spawn_pid(provider)
            if starting_pid is not None:
                self._owner._starting_pids.add(starting_pid)
            try:
                try:
                    await stamp_spawn_identity(
                        getattr(self._owner, "spawn_identity_reader", None),
                        provider,
                        pre_spawn=pre_spawn,
                    )
                except BaseException:
                    self._owner._dispatch_hard_kill(provider)
                    raise
                async with self._owner._lock:
                    # _closing is rechecked because the start above spans the window
                    # in which close_all takes its session snapshot: registering now
                    # would leak this provider past graceful shutdown.
                    if (
                        not self._owner._closing
                        and background_key not in self._owner._sessions
                        and self._owner.session_generation(background_key) == generation
                    ):
                        sess = self._deps.session_factory(
                            provider=provider,
                            first_turn=self._deps.first_turn_nothing_armed,
                            agent=background_agent,
                        )
                        # Recorded as ``get_or_create`` records it, so a recycle and
                        # every successor (``allocation_identity``) keep this backend.
                        sess.backend_override = override
                        self._owner._sessions[background_key] = sess
                        self._owner._advance_session_generation(background_key)
                        try:
                            await record_session_started(background_key, provider)
                        except BaseException:
                            # Cancelled between registering and recording: roll the entry
                            # back so no claimant sees a session the caller is tearing
                            # down, and consume the crumb so it cannot become a false
                            # crash at the next boot.
                            if self._owner._sessions.get(background_key) is sess:
                                del self._owner._sessions[background_key]
                                self._owner._advance_session_generation(background_key)
                            await discard_session_start(background_key)
                            raise
                        logger.info("Background session created")
                        return
            finally:
                if starting_pid is not None:
                    self._owner._starting_pids.discard(starting_pid)
        finally:
            self._owner._start_sem.release(start_priority)
        # Racing registration lost, a reset of the key overtook this start, or
        # shutdown began while we were starting:
        # tear the fresh provider down instead of registering it.
        await provider.shutdown()

    def _unreadable_backend(self) -> str:
        """The backend a background runtime takes when ``agent.acp_backend`` is unreadable.

        Where every unusable choice lands (``fallback_backend``): the floor, KAS,
        unless a deployment policy denied it.
        """
        from kiro_crew.agent_sdk.backends import fallback_backend

        return fallback_backend()

    def _configured_bg_backend_raw(self) -> str | None:
        """Return the background backend, or ``None`` if ``agent.acp_backend`` is unreadable.

        ``agent.acp_backend`` as background turns run it: the same backend, unless a
        registered background backend policy answers another (``background_backend_for``).
        """
        logger = self._deps.logger
        try:
            agent = self._owner._cfg.agent
            backend = getattr(agent, "acp_backend", self._unreadable_backend())
        except Exception:
            logger.warning(
                "agent.acp_backend is unreadable; treating the _bg backend as unknown",
                exc_info=True,
            )
            return None
        return background_backend_for(agent, backend) if isinstance(backend, str) else None

    def _bg_backend_override(self) -> str | None:
        """The ``backend_override`` a factory-built background session carries, or ``None``.

        The background backend where it differs from ``agent.acp_backend`` (a
        registered policy moved it), so the provider factory starts that session
        there; ``None`` otherwise, and when the setting is unreadable, which
        keeps the factory's own selection.
        """
        try:
            agent = self._owner._cfg.agent
            configured = agent.acp_backend
        except Exception:
            return None
        if not isinstance(configured, str):
            return None
        backend = background_backend_for(agent, configured)
        return backend if backend != configured else None

    def _configured_bg_backend(self) -> str:
        """Return the backend background runtimes must spawn under."""
        backend = self._owner._configured_bg_backend_raw()
        return backend if backend is not None else self._unreadable_backend()

    def _configured_bg_tier(self) -> str:
        """The tier a fresh background process starts at: ``agent.sandbox`` raised to its floor.

        The ``agent.harness_sandbox`` floor of the configured background backend, so a
        raised floor detaches a looser background process as a stricter ``agent.sandbox``
        does.
        """
        agent = self._owner._cfg.agent
        return harness_sandbox_mode(
            self._owner._configured_bg_backend(),
            agent.sandbox,
            getattr(agent, "harness_sandbox", {}),
        )

    def _bg_backend_supports_runtime(self) -> bool:
        """Whether the configured backend can use the multiplexed runtime."""
        return self._owner._configured_bg_backend() in self._deps.runtime_backends()

    async def _reap_drained_bg_runtimes_locked(self) -> None:
        """Kill and drop parked runtimes whose last live handle has drained.

        Caller MUST hold ``_bg_runtime_lock``. A runtime that is still busy
        stays parked for the next pass until it has been parked
        ``BG_PARK_MAX_SECS``, then it is killed anyway; past ``BG_PARKED_MAX``
        parked, the oldest out of their identity grace are killed, and one
        still inside it is kept for a later pass. Both kills end any turn still
        running on that runtime and log how many sessions it had. A failed kill stays parked so the
        process is retried rather than orphaned. ``kill()`` is called even on an
        already-dead runtime so it can release PID bookkeeping. A runtime the
        spawn-identity gate or a changed spawn setting parked additionally keeps
        a kill grace on top of the busy probe (see
        ``identity_park_grace_remaining``); backend-switch parks carry no mark
        and keep their original timing.
        """
        logger = self._deps.logger
        now = time.monotonic()
        remaining: list[_BackgroundRuntime] = []
        for runtime in self._draining_bg_runtimes:
            if identity_park_grace_remaining(runtime, now) > 0.0:
                remaining.append(runtime)
                continue
            try:
                busy = runtime.is_alive() and runtime.has_active_or_initializing_sessions()
            except Exception:
                # Fail toward preserving work, not toward recycling — a probe
                # that cannot answer must not kill a runtime whose handles may
                # be live. The runtime stays parked and is probed again next
                # pass, until BG_PARK_MAX_SECS.
                busy = True
            if busy and not _park_expired(runtime, now):
                remaining.append(runtime)
                continue
            if busy:
                logger.warning(
                    "Killing a parked _bg runtime (PID %s) still busy after %.0fs parked;"
                    " ending its %s session(s)",
                    runtime.pid,
                    BG_PARK_MAX_SECS,
                    _session_count(runtime),
                )
            try:
                await runtime.kill(expected=True, reason="drained displacement teardown")
                logger.info("Reaped a drained displaced _bg runtime (PID %s)", runtime.pid)
            except Exception:
                logger.warning("Failed to reap a drained _bg runtime; will retry", exc_info=True)
                remaining.append(runtime)
        self._draining_bg_runtimes = await self._cap_parked_bg_runtimes(remaining, now)

    async def _cap_parked_bg_runtimes(
        self, parked: list[_BackgroundRuntime], now: float
    ) -> list[_BackgroundRuntime]:
        """Kill the oldest of *parked* beyond ``BG_PARKED_MAX``; return the survivors.

        A runtime inside its identity grace is never a candidate, and a failed
        kill keeps that runtime and moves on to the next one, so one stuck
        process cannot hold the cap open. Survivors keep their order. A capped
        runtime is killed busy or not, ending any turn still running on it.
        """
        logger = self._deps.logger
        excess = len(parked) - BG_PARKED_MAX
        killed: set[int] = set()
        for runtime in parked:
            if excess <= 0:
                break
            if identity_park_grace_remaining(runtime, now) > 0.0:
                continue
            sessions = _session_count(runtime)
            try:
                await runtime.kill(expected=True, reason="parked _bg runtime cap")
            except Exception:
                logger.warning(
                    "Failed to kill a parked _bg runtime over the cap; will retry",
                    exc_info=True,
                )
                continue
            logger.warning(
                "Killed a parked _bg runtime (PID %s): more than %d parked; ended its %s session(s)",
                runtime.pid,
                BG_PARKED_MAX,
                sessions,
            )
            killed.add(id(runtime))
            excess -= 1
        return [runtime for runtime in parked if id(runtime) not in killed]

    async def _displace_bg_runtime_locked(
        self,
        runtime: _BackgroundRuntime,
        cached_backend: str,
        configured_backend: str,
    ) -> None:
        """Displace a cached runtime after a configured backend switch.

        Caller MUST hold ``_bg_runtime_lock``. Names the backend-switch cause for
        :meth:`_detach_bg_runtime_locked`, which owns the policy; kept as its own
        entry point because the facade and its callers pass the two backends
        positionally.
        """
        await self._detach_bg_runtime_locked(
            runtime,
            f"backend switched from {cached_backend!r} to {configured_backend!r}",
        )

    async def _detach_bg_runtime_locked(
        self,
        runtime: _BackgroundRuntime,
        cause: str,
        *,
        park_only: bool = False,
        kill_now: bool = False,
    ) -> None:
        """Free the ``_bg`` slot, killing or parking ``runtime`` per its load.

        Caller MUST hold ``_bg_runtime_lock``. An idle runtime is killed; a busy
        one, or one whose kill failed, is parked on ``_draining_bg_runtimes``
        until its handles drain. ``kill_now`` kills a busy runtime too, for a
        cause where the process itself is the danger
        (``_BG_KILL_NOW_STALE_REASONS``). ``cause`` is the operator-facing
        attribution and is logged with every outcome: a staleness recycle and a
        backend flap have different remedies, so the two must never read alike.

        ``park_only`` parks even an idle runtime; the periodic sweep needs it
        because ``get_bg_session`` pins the runtime, RELEASES this lock, and only
        then raises ``_session_inits_in_flight`` in ``create_session``. Killing in
        that window raises ``AcpRuntimeDead`` on an innocent caller; the reaper
        re-probes a parked runtime on a later tick.
        """
        logger = self._deps.logger
        try:
            busy = runtime.has_active_or_initializing_sessions()
        except Exception:
            busy = True
        if (busy and not kill_now) or park_only:
            logger.info(
                "Parking the _bg runtime (PID %s) to drain — %s",
                runtime.pid,
                cause,
            )
            _mark_parked(runtime)
            self._draining_bg_runtimes.append(runtime)
            if len(self._draining_bg_runtimes) > 1:
                # Each entry is a live agent process shielded from the orphan
                # sweep; more than one parked at a time means displacement is
                # outpacing the drain, which should be visible, not silent.
                logger.warning(
                    "%d _bg runtimes are parked draining (most recent: %s)",
                    len(self._draining_bg_runtimes),
                    cause,
                )
        else:
            logger.info(
                "Recycling the %s _bg runtime (PID %s) — %s",
                "busy" if busy else "idle",
                runtime.pid,
                cause,
            )
            try:
                await runtime.kill(expected=True, reason="deliberate displacement teardown")
            except Exception:
                logger.warning(
                    "Displacement kill failed; parking the runtime for the reaper",
                    exc_info=True,
                )
                _mark_parked(runtime)
                self._draining_bg_runtimes.append(runtime)
        self._bg_runtime = None

    async def _retire_stale_backend_bg_runtime(self) -> None:
        """Retire a cached runtime spawned under a different backend."""
        async with self._bg_runtime_lock:
            # close_all's locked detach may already have run; parking into the
            # cleared list after it would strand a shielded process until the
            # next-startup orphan reaper. One gate here covers every park this
            # helper can do.
            if self._owner._closing:
                return
            await self._owner._reap_drained_bg_runtimes_locked()
            runtime = self._bg_runtime
            if runtime is None:
                return
            cached_backend = getattr(runtime, "acp_backend", None)
            if not isinstance(cached_backend, str):
                return
            configured = self._owner._configured_bg_backend_raw()
            if configured is None or cached_backend == configured:
                return
            await self._owner._displace_bg_runtime_locked(runtime, cached_backend, configured)

    async def reap_idle_stale_bg_runtime(self) -> bool:
        """Retire the shared background runtime once it is idle AND stale.

        The staleness ceilings (``_DEFAULT_MAX_AGE_SECS`` 6 h, and the RSS
        ceiling :meth:`_rss_ceiling_mb`) are otherwise checked only on the REUSE
        path in :meth:`get_bg_session`, and the orphan sweep shields this pid, so
        an unused runtime would live until gateway restart. Only a runtime with NO
        active or initializing session is retired, and it is PARKED, not killed
        (``park_only`` on :meth:`_detach_bg_runtime_locked`). Returns True when the
        slot was freed.
        """
        logger = self._deps.logger
        async with self._bg_runtime_lock:
            if self._owner._closing:
                # Same gate as every other park: a shutdown has already swept
                # past, so parking now would strand a shielded process.
                return False
            runtime = self._bg_runtime
            if runtime is None or not runtime.is_alive():
                return False
            try:
                if runtime.has_active_or_initializing_sessions():
                    return False
            except Exception:
                # Fail toward preserving work: a probe that cannot answer must
                # not retire a runtime whose handles may be live.
                logger.debug("idle-stale sweep: session probe failed", exc_info=True)
                return False
            try:
                stale_reason = await runtime._is_stale()
            except Exception:
                logger.debug("idle-stale sweep: staleness probe failed", exc_info=True)
                return False
            if not stale_reason:
                return False
            # Re-read the slot: the awaited staleness probe releases the event
            # loop, and a concurrent displacement may have replaced or cleared it
            # while we were off it. Retiring on the stale reading of a runtime
            # other than the one in the slot would park somebody else's live
            # process.
            if self._bg_runtime is not runtime:
                return False
            # ``_detach_bg_runtime_locked`` clears the slot itself on every path.
            await self._detach_bg_runtime_locked(
                runtime,
                f"idle and stale by {stale_reason} (periodic sweep)",
                park_only=True,
            )
            return True

    async def retire_for_spawn_change(self, cause: str, *, backend: str | None = None) -> bool:
        """Free the shared runtime's slot after a setting it was spawned with changed.

        *cause* names the change in the log. *backend* limits it to a runtime of
        that backend; ``None`` takes any.

        The runtime is one long-lived process that every background and cron
        session demuxes onto, and it carries the environment it was spawned with.
        Left in its slot it would serve the old value until it went
        stale (up to the 6 h age ceiling). Freeing the slot makes the next
        ``get_bg_session`` spawn a replacement that reads the new one.

        The runtime is PARKED, busy or idle, never killed here: its in-flight
        sessions finish on it, and the drain reap kills it once they have. It
        carries the park grace, because ``get_bg_session`` pins the runtime under
        the lock and only opens its init scope after releasing it, so an idle
        reading taken in that window is wrong. Returns True when the slot was
        freed.
        """
        async with self._bg_runtime_lock:
            if self._owner._closing:
                # Same gate as every other park: a shutdown has already swept
                # past, so parking now would strand a shielded process.
                return False
            await self._owner._reap_drained_bg_runtimes_locked()
            runtime = self._bg_runtime
            if runtime is None or (backend is not None and runtime.acp_backend != backend):
                return False
            mark_identity_parked(runtime, time.monotonic())
            await self._detach_bg_runtime_locked(runtime, cause, park_only=True)
            return True

    async def _provider_backed_bg_session(
        self, start_priority: StartPriority = StartPriority.BACKGROUND
    ) -> object:
        """Return the shared provider-backed background-session adapter.

        An entry with a looser sandbox tier or an outdated Coder variables grant is
        replaced first, so no turn streams on it. One the recycle cannot replace (a dead
        process no claim validates, or a failed start) is ended and started afresh; a
        turn through the handle refuses once it holds the permit while the entry is
        still looser (``prompt``).
        """
        if self._owner._closing:
            # Typed for the same reason as get_bg_session's gates: a shutdown
            # racing this path must classify as shutdown, not as the missing-
            # session error below.
            raise self._deps.session_closing_error(
                "session manager is closing; no background session"
            )
        await self._owner._ensure_background(start_priority=start_priority)

        async def needs_recycle() -> bool:
            entry = self._owner._sessions.get(self._deps.background_key)
            return entry is not None and (
                sandbox_tier_tightened(entry.provider.sandbox_mode, self._configured_bg_tier())
                or await asyncio.to_thread(coder_env_outdated, entry.provider)
            )

        if await needs_recycle():
            # The recycle takes the turn permit, so a running turn finishes first.
            await self.recycle_background()
            entry = self._owner._sessions.get(self._deps.background_key)
            if entry is not None and await needs_recycle():
                await self._owner._evict_stale_session(self._deps.background_key, entry)
                await self._owner._ensure_background(start_priority=start_priority)
        sess = self._owner._sessions.get(self._deps.background_key)
        if sess is None:
            raise RuntimeError("background session unavailable for non-kiro _bg provider")
        handle = self._deps.provider_bg_session_factory(sess)
        handle.looser_than_configured = lambda: sandbox_tier_tightened(
            sess.provider.sandbox_mode, self._configured_bg_tier()
        )
        return handle

    async def get_bg_session(
        self, start_priority: StartPriority = StartPriority.BACKGROUND
    ) -> object:
        """Acquire a background handle, dispatching by configured backend.

        Runtime-capable backends receive an ephemeral handle on the shared
        multiplexed runtime. Other backends receive a provider-backed adapter
        over the persistent background registry entry. The caller must destroy
        the returned handle in a ``finally`` block.

        ``start_priority`` reaches this call's own ``session/new`` on the shared
        runtime, that runtime's (re)spawn admission when this call is the one
        that respawns it, and -- on a backend with no shared runtime -- the
        provider-backed entry's cold start. A respawn runs under
        ``_bg_runtime_lock`` at the priority of the caller holding the lock, so a
        FOREGROUND caller that arrives during a BACKGROUND caller's respawn waits
        on the lock for that whole spawn (a known residual, acp-client.md
        § Start priority).
        """
        logger = self._deps.logger
        if self._owner._closing:
            raise self._deps.session_closing_error(
                "session manager is closing; no background session"
            )

        if not self._owner._bg_backend_supports_runtime():
            # A cached runtime spawned under a previous runtime-capable backend
            # is unreachable from the branch below, so finish any deferred
            # retirement before serving the provider path.
            await self._owner._retire_stale_backend_bg_runtime()
            return await self._owner._provider_backed_bg_session(start_priority)

        # Supplied lazily by the facade to preserve the existing import cycle.
        AcpRuntime, AcpRuntimeDead = self._deps.runtime_types()

        max_retries = 1
        for attempt in range(max_retries + 1):
            async with self._bg_runtime_lock:
                # Paired with close_all()'s locked detach: once _closing is
                # set, spawning or parking here would install a runtime the
                # shutdown sweep has already run past.
                if self._owner._closing:
                    raise self._deps.session_closing_error(
                        "session manager is closing; no background session"
                    )
                await self._owner._reap_drained_bg_runtimes_locked()
                runtime = self._bg_runtime
                # The runtime this call may replace, read before any detach
                # clears the slot: its work directory is what every replacement
                # inherits (see the spawn below). Kept on the STATE, not in a
                # local: a detach followed by a failed replacement spawn leaves
                # the slot empty for the next call, which must still hand the
                # tree on. Read the way this block reads ``acp_backend``; a
                # value that is not a path is no inheritance.
                predecessor_scratch = getattr(runtime, "work_scratch_dir", None)
                if isinstance(predecessor_scratch, Path):
                    self.state.inherited_scratch = predecessor_scratch
                configured_backend_raw = self._owner._configured_bg_backend_raw()
                configured_backend = (
                    configured_backend_raw
                    if configured_backend_raw is not None
                    else self._unreadable_backend()
                )
                runtime_capable = configured_backend in self._deps.runtime_backends()
                if runtime_capable and runtime is not None and runtime.is_alive():
                    cached_backend = getattr(runtime, "acp_backend", None)
                    if (
                        configured_backend_raw is not None
                        and isinstance(cached_backend, str)
                        and cached_backend != configured_backend_raw
                    ):
                        await self._owner._displace_bg_runtime_locked(
                            runtime,
                            cached_backend,
                            configured_backend_raw,
                        )
                    elif sandbox_tier_tightened(runtime.sandbox_mode, self._configured_bg_tier()):
                        # Parked, busy or idle: its in-flight sessions finish on it.
                        mark_identity_parked(runtime, time.monotonic())
                        await self._detach_bg_runtime_locked(
                            runtime, "agent.sandbox is stricter than its spawn tier", park_only=True
                        )
                    elif await asyncio.to_thread(coder_env_outdated, runtime):
                        mark_identity_parked(runtime, time.monotonic())
                        await self._detach_bg_runtime_locked(
                            runtime, "the owner changed the Coder variables grant", park_only=True
                        )
                    else:
                        # Age AND RSS are probed whether or not co-tenant
                        # handles are live: a multiplexed runtime that never
                        # reaches a zero-session window would otherwise never
                        # be bounded at all, which is how this process was
                        # observed growing to multi-GB RSS over a day of
                        # uptime. Displacing a busy runtime does not interrupt
                        # it — it is parked to drain (bounded by BG_PARK_MAX_SECS
                        # and BG_PARKED_MAX), and only new callers are moved to
                        # the replacement. Only "handles" kills it at once.
                        stale_reason = await runtime._is_stale()
                        if stale_reason:
                            await self._detach_bg_runtime_locked(
                                runtime,
                                f"stale by {stale_reason}",
                                kill_now=stale_reason in _BG_KILL_NOW_STALE_REASONS,
                            )

                if runtime_capable and (
                    self._bg_runtime is None or not self._bg_runtime.is_alive()
                ):
                    # Reap the dead runtime before replacing it — kill() releases
                    # its PID tracking + sweep-protection shield.
                    if self._bg_runtime is not None:
                        try:
                            await self._bg_runtime.kill(
                                expected=True, reason="background runtime reap"
                            )
                        except Exception:
                            logger.debug(
                                "get_bg_session: dead _bg runtime kill failed",
                                exc_info=True,
                            )
                    agent_cfg = self._owner._cfg.agent

                    # The replacement takes over the sessions the previous
                    # runtime served, so it takes over their work directory
                    # too: without this a recycle (age, RSS, backend flap, a
                    # crash) hands every session on the runtime an EMPTY
                    # ``$KIROCREW_SCRATCH`` mid-task, and the files it staged
                    # for its subagents are masked from the new process.
                    # The successor joins the directory's owner marker beside
                    # the draining predecessor at spawn; a swept directory is
                    # dropped there.
                    def build_runtime(shared_scratch: Path | None) -> Any:
                        return AcpRuntime(
                            agent=self._deps.runtime_agent,
                            # Chosen once with its backend, as the provider factory does.
                            sandbox_mode=harness_sandbox_mode(
                                configured_backend,
                                getattr(agent_cfg, "sandbox", "auto"),
                                getattr(agent_cfg, "harness_sandbox", {}),
                            ),
                            acp_backend=configured_backend,
                            # The same ceiling ``_rss_recycle_reason`` applies
                            # to the provider-backed background tree after a
                            # turn. The ``AcpRuntime`` default (500 MiB) is
                            # under a fresh KAS tree (~670 MB), which parked
                            # every runtime at its first RSS probe, ~325 s
                            # after spawn. Read at spawn: a config change
                            # reaches the runtime's ``_is_stale`` on the next one.
                            max_rss_mb=float(self._rss_ceiling_mb()),
                            expect_mcp_reports=False,
                            shared_scratch=shared_scratch,
                            # Same operator choice the foreground provider threads
                            # in; on a wire-settings host the runtime sends it
                            # explicitly (gated on the background agent's own
                            # loader grant) rather than leaving it to the host's
                            # default.
                            tool_search=ToolSearchSettings.from_config(
                                getattr(agent_cfg, "tool_search", True),
                                getattr(agent_cfg, "tool_search_min_pct", None),
                                getattr(agent_cfg, "tool_search_min_tokens", None),
                            ),
                        )

                    # LTS (RFC D6): a background runtime on a KAS that boot
                    # proved cannot start is refused before any process, as every
                    # factory-built session is. A no-op in an oss build.
                    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
                    from kiro_crew.lts_boot import refuse_unstartable_kas

                    if configured_backend == ACP_BACKEND_KAS:
                        refuse_unstartable_kas()
                    replacement = build_runtime(self.state.inherited_scratch)
                    # Bracket the spawn with identity reads so the runtime
                    # carries a spawn stamp: sessions demuxed onto it inherit
                    # its credential, and the registry pass in
                    # ``flag_identity_stamp_mismatches`` can only compare a
                    # stamp that was recorded. Unstamped would be fail-safe but
                    # silently blind for this runtime's whole lifetime.
                    pre_spawn = await pre_spawn_identity(
                        getattr(self._owner, "spawn_identity_reader", None)
                    )
                    try:
                        await replacement.spawn(start_priority=start_priority)
                    except SharedScratchJoinError:
                        # Only the INHERITED tree's marker: the spawner raises
                        # this subclass at its adopt site alone, so a failure on
                        # the replacement's OWN marker (plain
                        # ScratchBoundaryError) propagates with the inherit kept
                        # -- that tree still holds the sessions' staged work and
                        # says nothing about why the own marker was tampered.
                        abandoned = self.state.inherited_scratch
                        if abandoned is None:
                            raise
                        # The inherited tree is mounted read-write into every
                        # agent process the predecessor served, so its owner
                        # marker can be replaced with a link from inside the
                        # sandbox. The spawn refused to join it (the right
                        # answer for that spawn); keeping the inherit would make
                        # EVERY replacement refuse the same way and leave the
                        # ``_bg`` slot without a runtime for good. Abandon the
                        # inherit instead: the sessions lose their staged files
                        # to the tampering, the tree stays on disk for a human,
                        # and the slot recovers.
                        self.state.inherited_scratch = None
                        logger.warning(
                            "get_bg_session: the inherited work directory %r could not be "
                            "joined; abandoning it so the background runtime can be "
                            "replaced (its files stay on disk, unowned)",
                            abandoned.name,
                            exc_info=True,
                        )
                        replacement = build_runtime(None)
                        # A fresh spawn needs its own bracket: the first
                        # pre-read bounded the FAILED spawn, not this one.
                        pre_spawn = await pre_spawn_identity(
                            getattr(self._owner, "spawn_identity_reader", None)
                        )
                        await replacement.spawn(start_priority=start_priority)
                    # Best-effort spawn-account record on the runtime object
                    # itself (the registry gate reads ``runtime.spawn_identity``
                    # directly); see flag_identity_stamp_mismatches. A
                    # cancellation landing in this read would leak the spawned
                    # replacement before it becomes ``_bg_runtime``, so tear
                    # it down on the way out. The read also suspends before
                    # the ``_bg`` slot (the orphan sweep's companion-PID
                    # union) can see it, so shield its PID for the span.
                    starting_pid = spawn_pid(replacement)
                    if starting_pid is not None:
                        self._owner._starting_pids.add(starting_pid)
                    try:
                        try:
                            await stamp_spawn_identity(
                                getattr(self._owner, "spawn_identity_reader", None),
                                replacement,
                                pre_spawn=pre_spawn,
                            )
                        except BaseException:
                            with contextlib.suppress(Exception):
                                await replacement.kill(
                                    expected=True,
                                    reason="spawn-stamp interrupted before registration",
                                )
                            raise
                        self._bg_runtime = replacement
                    finally:
                        if starting_pid is not None:
                            self._owner._starting_pids.discard(starting_pid)
                    # Recorded NOW, off the live runtime, not at the next
                    # acquisition: a backend switch retires the runtime through
                    # _retire_stale_backend_bg_runtime without another call
                    # reading it as a predecessor, and a tree nobody remembered
                    # is swept an hour after its owner exits -- switching back
                    # would start empty. Also the truth when the inherit was
                    # dropped (swept) or abandoned: the tree this runtime HAS.
                    live_tree = getattr(replacement, "work_scratch_dir", None)
                    if isinstance(live_tree, Path):
                        self.state.inherited_scratch = live_tree
                # Pinned under the lock: use the selected object even if a later
                # displacement changes the shared slot.
                selected = self._bg_runtime if runtime_capable else None
            if selected is None:
                await self._owner._retire_stale_backend_bg_runtime()
                return await self._owner._provider_backed_bg_session(start_priority)
            try:
                # The ``_bg`` gate, not the user one: a one-liner start must never
                # hold a permit a person's own session/new is waiting for.
                return await selected.create_session(
                    agent=self._deps.runtime_agent,
                    start_priority=start_priority,
                    bg_runtime_start=True,
                )
            except AcpRuntimeDead:
                if attempt >= max_retries:
                    raise
                logger.warning(
                    "get_bg_session: _bg runtime died, respawning (attempt %d/%d)",
                    attempt + 1,
                    max_retries,
                )
                async with self._bg_runtime_lock:
                    if self._bg_runtime is not None and not self._bg_runtime.is_alive():
                        try:
                            await self._bg_runtime.kill(
                                expected=True, reason="background runtime reap"
                            )
                        except Exception:
                            logger.debug(
                                "get_bg_session: dead _bg runtime kill failed",
                                exc_info=True,
                            )
                        self._bg_runtime = None
        raise AcpRuntimeDead("get_bg_session exhausted retries")

    def _rss_ceiling_mb(self) -> int:
        """The RSS ceiling (MiB) of the background tree, runtime or provider-backed.

        ``session.watchdog_rss_max_mb`` when positive and below
        ``BACKGROUND_RSS_FALLBACK_MB``, else that fallback.
        """
        ceiling = self._deps.rss_max_mb()
        if ceiling <= 0 or ceiling > BACKGROUND_RSS_FALLBACK_MB:
            ceiling = BACKGROUND_RSS_FALLBACK_MB
        return ceiling

    async def _rss_recycle_reason(self, background_key: str) -> str | None:
        """The recycle reason when the background tree has grown over its ceiling.

        The ceiling is ``session.watchdog_rss_max_mb`` when positive and below
        ``BACKGROUND_RSS_FALLBACK_MB``, else that fallback: oversized transcript
        records grow this tree without bound, so it keeps a lower ceiling than
        chat sessions. The ``session_cleanup`` RSS sweep skips persistent keys
        (this is one), and ``recycle_background`` spawns the replacement before
        retiring the old provider, so the check lives here.

        The reading is judged by the rule that sweep uses
        (``session_rss_rebound.judge_rss_reading``). A harness that launches the
        user's MCP servers starts above the ceiling, and recycling it only buys
        the same tree again with a cold conversation. So the first reading of a
        runtime is only noted and a later one takes its footprint: over the
        ceiling, the runtime is left running until it passes twice that
        footprint; under it, every later crossing recycles.

        These readings come as a turn ends, not on the watchdog's tick, so two
        can be seconds apart while the servers are still starting. The footprint
        therefore waits for a reading at least ``RSS_SETTLE_SECS`` after the
        first; the ones before it are not judged.

        No reading, one that raises, or ``0`` (a host that cannot measure the
        tree) yields ``None``.
        """
        ceiling = self._rss_ceiling_mb()
        # This module owns the background runtime: it spawns the provider, is the
        # one place that retires it, and the background key is a pool of one, so
        # the reading below attributes the tree to the session that alone holds it.
        pid = self._owner.get_pid(background_key)  # pid-owner-ok: owns the _bg runtime
        if pid is None:
            return None
        try:
            # Off-loop: the reading walks ``/proc`` for the whole tree, and this
            # runs after every background turn.
            rss = await asyncio.to_thread(self._deps.tree_rss_mb, pid)
        except Exception:
            self._deps.logger.debug(
                "recycle_background: tree RSS read failed for pid %s",
                pid,
                exc_info=True,
            )
            return None
        if not rss:
            return None
        now = time.monotonic()
        prune_rss_records(self.state, now, {pid})
        start_id = spawned_start_id(self._owner._sessions.get(background_key))
        footprint = own_footprint(self.state, pid, start_id)
        if (
            footprint is not None
            and not footprint.settled
            and now - footprint.seen_at < RSS_SETTLE_SECS
        ):
            return None
        judged = judge_rss_reading(
            self.state,
            background_key,
            pid,
            rss,
            ceiling,
            start_id,
            now=now,
            tick=SessionCleanup.MAX_TICK_INTERVAL_SECS,
            logger=self._deps.logger,
            notify=None,
        )
        if judged is None:
            return None
        return f"tree rss={rss}MB exceeds {ceiling}MB"

    async def _start_new_conversation(self, key: str, session: _BackgroundSessionEntry) -> None:
        """Start an empty conversation on *key*'s live process, where its backend can.

        The turns on one session share its conversation, so each sends the earlier ones
        again. The turn permit is held for the start: a turn that arrives meanwhile waits
        and runs on the new conversation. A backend without this reset raises and keeps
        its conversation. A failed start leaves a client whose next prompt starts its
        process again, so no turn is lost either way.
        """
        try:
            if not await self._owner._reacquire_and_validate(key, session):
                return
            try:
                await cast(Any, session.provider).new_conversation()
            finally:
                if not self._owner.absorb_orphaned_release(key):
                    session.semaphore.release()
                session.turn_owner = None
        except Exception:
            self._deps.logger.debug(
                "No new conversation on the live background process", exc_info=True
            )

    async def recycle_background(
        self,
        session_key: str | None = None,
        *,
        agent: str | None = None,
        context_overflowed: bool = False,
    ) -> None:
        """Recycle the persistent background provider when context is full.

        A provider it keeps starts a new conversation after every few ``_bg`` turns
        (:meth:`_start_new_conversation`).

        ``context_overflowed`` says the turn just taken was refused as too long
        for the model's window (the caller saw it); a turn driven through
        ``stream_and_collect`` leaves the same verdict on the provider instead
        (``mark_context_overflowed``). Either forces the recycle on a
        non-runtime backend: after a refusal the reported percentage is still the
        last successful turn's, so the threshold below can keep a conversation
        every later turn will be refused on, until the gateway restarts.
        """
        background_key = session_key or self._deps.background_key
        background_agent = agent or self._deps.background_agent
        logger = self._deps.logger
        session = self._owner._sessions.get(background_key)
        if not session:
            return

        # Take the same semaphore a turn takes, then re-validate identity and
        # liveness under the owner lock. False means the helper already released
        # the semaphore. A looser sandbox tier is not refused: it is a reason below.
        if not await self._owner._reacquire_and_validate(
            background_key, session, refuse_looser_tier=False
        ):
            return
        try:
            provider = session.provider

            # check_context_usage is a chat-turn hook and never advances the
            # background entry, so count its completed turn here.
            session.prompt_count += 1

            # Scoped to the shared-conversation path: runtime-capable backends
            # keep exactly the criteria they had.
            overflowed = (
                context_overflowed or getattr(provider, _CONTEXT_OVERFLOWED_ATTR, False) is True
            ) and not self._owner._bg_backend_supports_runtime()
            pct = provider.context_usage_pct()
            post_compaction = pct == 0.0 and self._deps.context_pct_is_unknown(provider)
            if sandbox_tier_tightened(provider.sandbox_mode, self._configured_bg_tier()):
                reason = "agent.sandbox is stricter than its spawn tier"
            elif await asyncio.to_thread(coder_env_outdated, provider):
                reason = "the owner changed the Coder variables grant"
            elif overflowed:
                reason = f"prompt too long for the model window (context reported at {pct:.0f}%)"
            elif pct >= self._deps.bg_recycle_pct:
                reason = f"context at {pct:.0f}%"
            elif post_compaction:
                reason = "compacted in place (context size unknown)"
            elif session.prompt_count >= self._deps.bg_blind_recycle_prompts:
                # The prompt backstop is deliberately NOT gated on pct == 0.0.
                # Background turns are tiny text prompts that never approach the
                # percentage threshold, so keying the backstop on "the backend
                # reports nothing" retired it permanently the moment any real
                # percentage was read — leaving this provider with no lifetime
                # bound at all for the rest of the gateway's uptime.
                reason = f"blind ({session.prompt_count} prompts, context at {pct:.0f}%)"
            elif (rss_reason := await self._rss_recycle_reason(background_key)) is not None:
                # Last, so the cheaper criteria keep naming themselves and the
                # tree walk is spent only on a turn that would otherwise keep
                # this provider. A background transcript of oversized records
                # drives the runtime past the ceiling long before either of the
                # criteria above fires, which is the whole gap this closes.
                reason = rss_reason
            else:
                pending = self.state.new_conversation
                if (
                    background_key == self._deps.background_key
                    and session.prompt_count % self._deps.bg_new_conversation_prompts == 0
                    and (pending is None or pending.done())
                ):
                    # In its own task: the caller holds its answer until this method
                    # returns, and a cancelled caller would cut the start, which ends
                    # the process.
                    task = asyncio.create_task(
                        self._start_new_conversation(background_key, session)
                    )
                    self.state.new_conversation = task
                    self._owner._background_tasks.add(task)
                    task.add_done_callback(self._owner._background_tasks.discard)
                return
            logger.info("Recycling background session — %s", reason)

            if not self._owner._provider_factory:
                return
            # Spawn the replacement BEFORE tearing the old one down: a failed
            # spawn leaves the working session in place. As in
            # ``_ensure_background``, the permit is retained through stamping
            # and adoption so the identity sweep's permit barrier covers the
            # whole started-but-not-yet-adopted window (permit -> owner._lock,
            # the sweep's own lock order).
            await self._owner._start_sem.acquire(StartPriority.BACKGROUND)
            try:
                try:
                    # The backend the entry was created with: a background backend
                    # policy's answer must outlive the recycle, as it does a reset.
                    override = getattr(session, "backend_override", None)
                    if isinstance(override, str):
                        replacement = self._owner._provider_factory(
                            background_key,
                            agent=background_agent,
                            backend_override=override,
                        )
                    else:
                        replacement = self._owner._provider_factory(
                            background_key,
                            agent=background_agent,
                        )
                    pre_spawn = await pre_spawn_identity(
                        getattr(self._owner, "spawn_identity_reader", None)
                    )
                    await replacement.start()
                except Exception:
                    logger.warning(
                        "Background session recycle kept the old provider — "
                        "replacement failed to start",
                        exc_info=True,
                    )
                    return
                # Best-effort spawn-account record; see flag_identity_stamp_mismatches.
                # A cancellation landing in this read would leak the started
                # replacement before adoption below, so kill it on the way out.
                # The read also suspends before adoption makes the PID visible
                # through the session map, so shield it for the span.
                starting_pid = spawn_pid(replacement)
                if starting_pid is not None:
                    self._owner._starting_pids.add(starting_pid)
                try:
                    try:
                        await stamp_spawn_identity(
                            getattr(self._owner, "spawn_identity_reader", None),
                            replacement,
                            pre_spawn=pre_spawn,
                        )
                    except BaseException:
                        self._owner._dispatch_hard_kill(replacement)
                        raise

                    async with self._owner._lock:
                        # Lifecycle methods do not take the turn semaphore, so the entry
                        # can still have moved while the replacement was starting.
                        adopted = self._owner._sessions.get(background_key) is session
                        if adopted:
                            session.adopt_provider(replacement)
                finally:
                    if starting_pid is not None:
                        self._owner._starting_pids.discard(starting_pid)
            finally:
                self._owner._start_sem.release(StartPriority.BACKGROUND)

            doomed = provider if adopted else replacement
            try:
                await doomed.shutdown()
            except Exception:
                logger.debug(
                    "Background recycle provider shutdown failed",
                    exc_info=True,
                )
        finally:
            # Release ONLY a permit this task still owns: a teardown that popped
            # the session during the recycle recorded this task as the holder and
            # handed the permit to a woken claimant, so a second release here
            # would over-release it (``retire_turn_permit``).
            if not self._owner.absorb_orphaned_release(background_key):
                session.semaphore.release()
            # ``_reacquire_and_validate`` named this task the holder; the
            # holding ends with this release.
            session.turn_owner = None

    async def recycle_heartbeat(self) -> None:
        """Tear down the heartbeat session at the end of a cycle."""
        heartbeat_key = self._deps.heartbeat_key
        logger = self._deps.logger
        session = self._owner._sessions.get(heartbeat_key)
        if not session:
            return

        pct = session.provider.context_usage_pct()
        logger.info(
            "Recycling heartbeat session — cycle end (context at %.0f%%)",
            pct,
        )

        # Kill old session — the next get_or_create starts a fresh one. This is
        # deliberately cycle-scoped, never per concurrently gathered task.
        async with self._owner._lock:
            old = self._owner._sessions.pop(heartbeat_key, None)
            self._owner._advance_session_generation(heartbeat_key)
            if old:
                # Same tick as the pop, before the shutdown await. An unrecorded
                # removal here does not merely lose a sample: the start crumb
                # survives and the next boot reports this cleanly recycled
                # session as crashed.
                await record_session_ended(heartbeat_key, end_reason=END_REASON_RECYCLED)
        if old:
            await old.provider.shutdown()


__all__ = [
    "BackgroundRuntimeDeps",
    "BackgroundRuntimeState",
    "BackgroundSessionRuntime",
    "_ProviderBgSession",
]
