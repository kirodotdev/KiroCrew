"""Claiming, leasing and reading live sessions through the allocation service.

Key folding, registry reads, the per-key ending fence, ``get_or_create``, turn
admission, the circuit breaker, continuable and resumable conversations, the message
queue behind a busy turn, and the per-session approval policy.

Each function here whose first parameter is ``self`` is a ``SessionManager``
member: the class binds it by name (``kiro_crew.session``), so it reads and writes the
manager's own state on the instance, and a patch of the member on the class or
on an instance reaches every caller.

Instance fields written: ``_allocation``.

Instance fields read: ``_compaction``, ``_session_map``, ``identity_check_before_acquire``,
``parent_turns``.
"""

from __future__ import annotations

import asyncio
import logging
import weakref
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from kiro_crew import cpu_lane, shutdown_event, start_pause
from kiro_crew.agent_budget import AGENT_BUDGET, PRIORITY_PERSON, OwnEngine, priority_of
from kiro_crew.messaging.link import canonical_key
from kiro_crew.session_allocation import SessionAllocationService, _collect_parent_runtime_kwargs
from kiro_crew.session_allocation import parent_work_scratch_dir as _parent_work_scratch_dir
from kiro_crew.session_parts.policy import BACKGROUND_AGENT, BACKGROUND_KEY
from kiro_crew.start_priority import StartPriority

if TYPE_CHECKING:
    from kiro_crew.session import LLMProvider, SessionManager
    from kiro_crew.session_allocation import InboundCallbackReservation
    from kiro_crew.session_parts.record import _Session

logger = logging.getLogger("kiro_crew.session")

#: The task whose ``get_or_create`` or ``open_task_session`` is in progress. An
#: acquire that the same task makes inside it -- a won-race retry, or the fallback
#: from a task session to a dedicated one -- is part of that acquire, which already
#: ran ``identity_check_before_acquire``, so it does not run the check again. A task
#: started meanwhile copies this value but is a different task, so its own acquires
#: still check: keying on the task, not on a flag, is what stops a long-lived task
#: spawned inside one acquire from skipping the check for the rest of its life.
#: The task is held weakly: a task started inside an acquire, such as a provider's
#: stderr reader, keeps its copy of this value for its whole life, and a strong
#: reference there would keep the finished acquiring task and its result alive too.
_ACQUIRING_TASK: "ContextVar[weakref.ref[asyncio.Task[Any]] | None]" = ContextVar(
    "kiro_crew_session_acquiring_task", default=None
)

#: The task whose ``get_or_create`` holds a budget claim, and the keys it holds. A
#: won-race retry re-enters ``get_or_create`` for the same key from the same task;
#: it is part of the claim already counted, so it takes no second one (which
#: ``release`` would never end). Keyed on the task as ``_ACQUIRING_TASK`` is.
_BUDGET_CLAIM: "ContextVar[tuple[weakref.ref[asyncio.Task[Any]], frozenset[str]] | None]" = (
    ContextVar("kiro_crew_session_budget_claim", default=None)
)


#: The budget counts each task took per key and has not given back. A count belongs to
#: the task that took it: only that task's own release, failure or retire ends it.
_TAKEN: "weakref.WeakKeyDictionary[asyncio.Task[Any], dict[str, int]]" = weakref.WeakKeyDictionary()
#: The keys each task last claimed as a person's turn (``PRIORITY_PERSON``), set by every
#: claim the task makes: what a spawn reads of the turn holding its parent's permit
#: (:func:`person_turn_holds`), never a flag on the key.
_PERSON_CLAIMS: "weakref.WeakKeyDictionary[Any, set[str]]" = weakref.WeakKeyDictionary()


def _took(task: "asyncio.Task[Any] | None", key: str, delta: int) -> bool:
    """Add *delta* to *task*'s record on *key*; False when a give-back finds none."""
    if task is None:
        return delta > 0
    taken = _TAKEN.setdefault(task, {})
    if taken.get(key, 0) + delta < 0:
        return False
    taken[key] = taken.get(key, 0) + delta
    if not taken[key]:
        del taken[key]
    return True


def end_turn_claim(task: "asyncio.Task[Any] | None", key: str) -> None:
    """End the count *task* took on *key*, a turn whose permit a reset retired.

    A holder that took none (a compaction or recycle task) ends nothing, so no other
    task's count goes. Its nested retry then finds no count of its own and claims.
    """
    budget_key = canonical_key(key)
    if _took(task, budget_key, -1):
        AGENT_BUDGET.release(budget_key)


#: How long an acquire waits for the Kiro account check before it goes ahead without
#: it, so a slow store read or a long sweep does not hold up a claim of a live or warm
#: session. An acquire that then cold-starts still queues for a start permit, and
#: while the sweep holds every permit it waits for that sweep.
_IDENTITY_CHECK_BEFORE_ACQUIRE_TIMEOUT_SECS = 30.0


def process_shutdown_requested(sessions: SessionManager | None) -> bool:
    if shutdown_event.is_set():
        return True
    return sessions is not None and sessions.final_drain_started is True


def _allocation_boundary(self: SessionManager) -> SessionAllocationService:
    service = self.__dict__.get("_allocation")
    if service is None:
        service = SessionAllocationService(
            cast(Any, self),
            self._allocation_deps(),
            state=self._registry_state(),
        )
        self.__dict__["_allocation"] = service
    return service


def _fold_key(self: SessionManager, key: str) -> str:
    """Resolve exact, canonical, then legacy aliases onto a live key."""
    return self._allocation_boundary()._fold_key(key)


def set_lifecycle_turn_active(self: SessionManager, key: str, active: bool) -> bool:
    """Record whether a lifecycle holder is taking a turn.

    A holder that keeps its lease across an idle life has to say when it is WORKING,
    because the pre-stream setup runs before the provider registers a turn and a probe
    reading the provider alone would tear the session down mid-setup. Returns whether a
    registered session was updated.
    """
    session = self._allocation_boundary()._sessions.get(self._fold_key(key))
    if session is None:
        return False
    session.lifecycle_turn_active = active
    return True


def mark_lifecycle_lease(self: SessionManager, key: str) -> bool:
    """Declare that this key's lease is held for a LIFETIME, not for one turn.

    A holder that keeps the lease across an idle listening life must say so, because a
    busy probe reading the lease alone would otherwise refuse every teardown on the key
    for as long as the holder exists. Returns whether a registered session was marked.
    """
    session = self._allocation_boundary()._sessions.get(self._fold_key(key))
    if session is None:
        return False
    session.lifecycle_lease = True
    # An idle listening life is not active work: its own agent-budget claim goes back.
    AGENT_BUDGET.give_back(key)
    return True


def has_session(self: SessionManager, key: str) -> bool:
    """Return whether a live session exists for the folded key."""
    return self._allocation_boundary().has_session(key)


def get_provider(self: SessionManager, key: str) -> LLMProvider | None:
    """Return the live provider for a folded key."""
    return self._allocation_boundary().get_provider(key)


def _live_session(manager: Any, key: str) -> bool:
    """Whether *key*'s session process still runs; a claim of a dead one starts anew.

    The re-validate's own rule (``provider_probes._provider_effectively_alive``), so the
    pause skips exactly the claims that start nothing.
    """
    from kiro_crew.session_parts.provider_probes import _provider_effectively_alive

    provider = manager.get_provider(key)
    return provider is not None and _provider_effectively_alive(provider)


def session_generation(self: SessionManager, key: str) -> int:
    """Capture the monotonic logical-key generation for conditional destruction."""
    return self._allocation_boundary().session_generation(key)


def _advance_session_generation(self: SessionManager, key: str) -> int:
    """Advance ownership generation after registry publication/removal.

    Every reset, recycle and removal passes here, so this is also where the
    key's idle-compaction stretch ends: the session it was armed on is gone.
    """
    self.cancel_idle_compaction(key)
    return self._allocation_boundary().advance_ownership_generation(key)


def session_keys(self: SessionManager) -> frozenset[str]:
    """Snapshot current and in-flight registry keys for a same-tick fence."""
    return self._allocation_boundary().session_keys()


def _has_allocation_reservation(self: SessionManager, key: str) -> bool:
    """Return whether allocation/claim ownership is reserved for *key*."""
    return self._allocation_boundary().has_allocation_reservation(key)


def restoring_start_in_flight(self: SessionManager, key: str) -> bool:
    """Whether a start in flight on *key* may register its saved conversation.

    An allocation holds the key, no session is registered under it yet, and
    either a resume prefetch is announced for it or the map still holds its
    ``sid``. The announcement covers a prefetch of a rewind's fork, whose start
    drops the map's pointer before it loads. A new chat's eager start has
    neither, so it does not count. Synchronous and in-memory: read inside the
    registry lock (``discard_conversation``'s ``refuse_if``).
    """
    folded = self._fold_key(key)
    if self.has_session(folded) or not self._has_allocation_reservation(folded):
        return False
    # (event, priority, is a resume prefetch, token, task): ``SpeculativeStart``.
    announced = self._allocation_boundary().state.speculative_starts.get(folded)
    if announced is not None and announced[2]:
        return True
    return self._session_map.has_sid(folded)


def _spawn_in_flight(self: SessionManager, key: str) -> str | None:
    """Why a cold start under *key* is a process an ending caller must name, or None.

    The read a holder of the key's ending fence (:meth:`ending_key`) makes
    after its kill passes. Not every reservation is a process: a claim
    waiting on the live session's turn, or a cold start still ahead of the
    pre-spawn fence check, has started nothing and is held or refused before
    it does. What this names is a start the fence invalidated past that door
    -- its ``provider.start()`` in flight, nothing published that any map
    read could see, refused at registration and hard-killed when the start
    returns -- and a start that already returned during the passes, refused
    and hard-killed by the allocation path with an outcome nothing here reads
    back. Either is a process the holder's own passes did not answer, and the
    phrase is the reason its record carries.
    """
    return self._allocation_boundary().spawn_in_flight(key)


async def try_acquire(self: SessionManager, key: str) -> bool:
    """Try to acquire an exact-key idle session.

    The Kiro account check runs first (:meth:`_acquire_after_identity_check`):
    a channel ``/compact`` or model switch takes this lease and then prompts or
    reconfigures the session, so a session left on a previous account must be
    retired before it can be taken. The check runs before the lease rather than
    after it, because a sweep only flags a session someone holds.
    """
    self.cancel_idle_compaction(key)
    async with self._acquire_after_identity_check(identity_checked=False):
        taken = await self._allocation_boundary().try_acquire(key)
    if taken:
        # Never waits: the lease is already this caller's, so a full budget
        # runs one over rather than refuse it. ``release`` ends it.
        AGENT_BUDGET.take_now(key)
        _took(asyncio.current_task(), canonical_key(key), 1)
    return taken


def is_retiring(self: SessionManager, key: str) -> bool:
    """Return whether ``try_acquire`` refuses the exact-key session for a Kiro account change.

    Such a session stays registered until the next real turn's claim retires it,
    so ``has_session`` still answers True for it; a refused caller asks this
    first, so it does not tell the user a reply is still running.
    """
    return self._allocation_boundary().is_retiring(key)


async def run_identity_check(self: SessionManager) -> None:
    """Run the Kiro account check alone, for a caller that keeps a session's lease.

    A warm workflow worker holds its session from its first task to its last, so it
    never acquires again, and a sweep only flags a session someone holds. The worker
    calls this before each reused task, then asks :meth:`is_retiring`. The rules are
    the ones before an acquire (:meth:`_acquire_after_identity_check`): skipped inside
    an acquire the current task is making and during the final drain, and a check that
    fails is logged.
    """
    async with self._acquire_after_identity_check(identity_checked=False):
        pass


@asynccontextmanager
async def _acquire_after_identity_check(
    self: SessionManager, *, identity_checked: bool
) -> AsyncIterator[None]:
    """Run ``identity_check_before_acquire`` once per acquire, then the acquire.

    First, so the check's sweep can retire a session that started under a
    previous Kiro account before the acquire could hand that session out, and
    before the acquire holds a cold-start permit: the sweep collects every
    permit, so a check run after taking one would wait on itself. Skipped when
    the caller ran the check itself just now (``identity_checked``, a dashboard
    chat turn, whose check has its own rule), when the current task is already
    inside an acquire (``_ACQUIRING_TASK``), and during the final drain
    (``final_drain_started``: a shutdown or re-exec, when no session outlives
    the process). During an update pause the check still runs, because
    ``try_acquire`` stays open then and must not take a session the check would
    retire. A check that fails, or that has not finished within
    ``_IDENTITY_CHECK_BEFORE_ACQUIRE_TIMEOUT_SECS``, is logged and the acquire goes
    ahead, as it would have before the check existed. The installed check runs its
    sweep in a task of its own, so giving up the wait does not cancel that sweep.
    """
    task = asyncio.current_task()
    acquiring = _ACQUIRING_TASK.get()
    if task is not None and acquiring is not None and acquiring() is task:
        yield
        return
    token = _ACQUIRING_TASK.set(weakref.ref(task) if task is not None else None)
    try:
        check = self.identity_check_before_acquire
        if check is not None and not identity_checked and not self.final_drain_started:
            try:
                async with asyncio.timeout(_IDENTITY_CHECK_BEFORE_ACQUIRE_TIMEOUT_SECS):
                    await check()
            except TimeoutError:
                logger.warning(
                    "The Kiro account check before an acquire took over %.0fs; acquiring without it",
                    _IDENTITY_CHECK_BEFORE_ACQUIRE_TIMEOUT_SECS,
                )
            except Exception:
                logger.warning("The Kiro account check before an acquire failed", exc_info=True)
        yield
    finally:
        _ACQUIRING_TASK.reset(token)


@asynccontextmanager
async def _budget_claim(
    key: str,
    start_priority: StartPriority,
    backend_override: str | None = None,
    *,
    cold_start: Callable[[], bool] = lambda: True,
    person_placement: bool = False,
) -> AsyncIterator[StartPriority]:
    """Hold *key*'s agent-budget claim for a ``get_or_create`` or task-session open.

    Waits in line first. A claim that fails gives its count back; one that
    succeeds keeps it until :func:`release`. A retry the same task makes inside
    the claim (``_BUDGET_CLAIM``) is part of it and counts nothing while the task still
    holds a count it took (``_TAKEN``); once a reset ended it (:func:`end_turn_claim`), it
    claims again. Yields the
    start's class: FOREGROUND for a conductor's own start, else *start_priority*.
    *cold_start* answers False for a claim on a session whose process still runs, which
    the start pause never holds; it is asked only then. *person_placement* changes only
    the engine class. With the runtime fabric off it does nothing at all, as main's
    claim path has none of it: no probe, no pause, no budget, no class.
    """
    from kiro_crew.edition_locks import runtime_fabric_on

    if not runtime_fabric_on():
        yield start_priority
        return
    budget_key = canonical_key(key)
    task = asyncio.current_task()
    outer = _BUDGET_CLAIM.get()
    mine = outer is not None and task is not None and outer[0]() is task
    own = task is not None and _TAKEN.get(task, {}).get(budget_key, 0) > 0
    if mine and outer is not None and budget_key in outer[1] and own:
        yield cpu_lane.PRIORITY.get()
        return
    # A host paging the gateway takes no new session until it stops (start_pause).
    if cold_start():
        await start_pause.wait_clear(start_priority)
    priority = priority_of(start_priority)
    share = None
    lean = False
    own_engine: OwnEngine = False
    lane_priority = start_priority
    if priority != PRIORITY_PERSON and AGENT_BUDGET.enabled:
        # A conductor's own turns before its workers'; workers shared per conductor.
        # Whether the claim is lean (its slot's price) rides the same read.
        from kiro_crew import turn_class
        from kiro_crew.worker_mcp_selection import PRICE_LEAN, PRICE_OWN_ENGINE

        own_class, share, price = await turn_class.classify_claim(budget_key, backend_override)
        lean, fixed = price == PRICE_LEAN, price == PRICE_OWN_ENGINE
        own_engine = turn_class.engine_price(budget_key, backend_override, fixed, price)
        if own_class is not None:
            lean = own_engine = False
            priority = min(priority, own_class)
            # And its start goes where a person's does (the people's engines, past
            # the build lane), never behind its workers' connecting starts.
            lane_priority = StartPriority.FOREGROUND
    await AGENT_BUDGET.acquire(
        budget_key, priority=priority, share=share, lean=lean, own_engine=own_engine
    )
    _took(task, budget_key, 1)
    cpu_lane.set_priority(lane_priority)  # the start's builds wait in line at its priority
    token = None
    if task is not None:
        # This claim's class, for a spawn its turn asks for (``person_turn_holds``).
        marks = _PERSON_CLAIMS.setdefault(task, set())
        (marks.add if priority == PRIORITY_PERSON else marks.discard)(budget_key)
        keys = outer[1] if mine and outer is not None else frozenset()
        token = _BUDGET_CLAIM.set((weakref.ref(task), keys | {budget_key}))
    placed = cpu_lane.PERSON_PLACEMENT.set(person_placement)  # every claim, as PRIORITY
    try:
        yield lane_priority
    except BaseException:
        if _took(task, budget_key, -1):  # not when a reset already ended it
            AGENT_BUDGET.release(budget_key)
        raise
    finally:
        cpu_lane.PERSON_PLACEMENT.reset(placed)
        if token is not None:
            _BUDGET_CLAIM.reset(token)


def capability_runtime_view(
    self: SessionManager, member: str, saved_revision: str
) -> dict[str, Any]:
    """Return capability adoption without exposing mutable allocation state."""
    return self._allocation_boundary().capability_runtime_view(member, saved_revision)


def active_providers(self: SessionManager) -> list[LLMProvider]:
    """Return all currently registered providers."""
    return self._allocation_boundary().active_providers()


def any_active_turn(self: SessionManager) -> bool:
    """Return whether any provider reports an active turn."""
    return self._allocation_boundary().any_active_turn()


def get_pid(self: SessionManager, key: str) -> int | None:
    """Return the host PID for a folded session key."""
    return self._allocation_boundary().get_pid(key)


async def _reacquire_and_validate(
    self: SessionManager,
    key: str,
    sess: "_Session",
    *,
    wait_if_busy: bool = True,
    reservation: object | None = None,
    refuse_looser_tier: bool = True,
) -> bool:
    """Acquire outside the registry lock, revalidate identity and meet the key's ending fence again."""
    return await self._allocation_boundary()._reacquire_and_validate(
        key,
        sess,
        wait_if_busy=wait_if_busy,
        reservation=reservation,
        refuse_looser_tier=refuse_looser_tier,
    )


async def _evict_stale_session(self: SessionManager, key: str, sess: "_Session") -> None:
    """Evict and close the exact stale session."""
    await self._allocation_boundary()._evict_stale_session(key, sess)


async def recycle_if_sandbox_tightened(self: SessionManager, key: str) -> bool:
    """End *key*'s session if ``agent.sandbox`` is now stricter than its spawn tier.

    Every new claim makes this check itself (``_reacquire_and_validate``). A holder
    that keeps one claim, and its permit, for its whole life calls this at each turn
    boundary instead, then re-acquires the key. Returns whether the session was ended.
    """
    allocation = self._allocation_boundary()
    folded = self._fold_key(key)
    session = allocation._sessions.get(folded)
    if session is None or not allocation._sandbox_tightened(session.provider):
        return False
    await allocation._evict_stale_session(folded, session, held_by_caller=True)
    return True


def _get_session_agent(self: SessionManager, session_key: str) -> str:
    """Return the agent recorded on an exact session key."""
    return self._allocation_boundary()._get_session_agent(session_key)


def _parent_runtime_kwargs(self: SessionManager, parent_session_key: str) -> dict:
    """Return the parent runtime security and backend posture."""
    return _collect_parent_runtime_kwargs(cast(Any, self), parent_session_key)


def parent_work_scratch_dir(self: SessionManager, parent_session_key: str) -> Path | None:
    """The ``$KIROCREW_SCRATCH`` directory of the exact parent's session tree, or None."""
    return _parent_work_scratch_dir(cast(Any, self), parent_session_key)


def is_session_sharing_eligible(self: SessionManager, parent_session_key: str) -> bool:
    """Return whether the exact parent can share a runtime."""
    return self._allocation_boundary().is_session_sharing_eligible(parent_session_key)


def session_sharing_refusal(self: SessionManager, parent_session_key: str) -> str:
    """Why the exact parent cannot share a runtime, in a few words, or ``""``."""
    return self._allocation_boundary().session_sharing_refusal(parent_session_key)


def aws_profile_split_possible(self: SessionManager, parent_session_key: str) -> bool:
    """Whether a subagent of the parent could bind another AWS profile; reads no path."""
    return self._allocation_boundary().aws_profile_split_possible(parent_session_key)


def project_aws_profile(self: SessionManager, cwd: str) -> str | None:
    """The profile *cwd* is bound to; resolves paths, so call it off the event loop."""
    return self._allocation_boundary().project_aws_profile(cwd)


def aws_profile_differs_from_parent(
    self: SessionManager, parent_session_key: str, child_profile: str | None
) -> bool:
    """Whether a resolved *child_profile* differs from the parent process's profile."""
    return self._allocation_boundary().aws_profile_differs_from_parent(
        parent_session_key, child_profile
    )


def runtime_pids(self: SessionManager) -> list[dict[str, object]]:
    """Return process-identity snapshots for session runtimes."""
    return self._allocation_boundary().runtime_pids()


def _append_companion_runtime_rows(self: SessionManager, rows: list[dict[str, object]]) -> None:
    """Append background and subagent runtime process rows."""
    self._allocation_boundary()._append_companion_runtime_rows(rows)


async def get_or_create(
    self: SessionManager,
    key: str,
    agent: str | None = None,
    channel_id: str | None = None,
    approval_policy: str = "",
    model: str | None = None,
    cwd: str | None = None,
    extra_env: dict[str, str] | None = None,
    speculative: bool = False,
    speculative_resume: bool = False,
    wait_if_busy: bool = True,
    _won_race_retries: int = 0,
    start_priority: StartPriority = StartPriority.BACKGROUND,
    identity_checked: bool = False,
    focus_resume: bool = False,
    **extra_factory_kwargs: Any,
) -> tuple[LLMProvider, bool, bool]:
    """Claim or allocate a session and return its held lease.

    ``start_priority`` orders a cold start in the start queues; a caller passes
    FOREGROUND only where a person waits on it (rule: ``kiro_crew.start_priority``).
    A conductor's own start is raised to FOREGROUND by its claim (:func:`_budget_claim`).

    ``focus_resume`` marks the dashboard owner's return to a saved chat: the start
    keeps its BACKGROUND place in the queues, takes a person's engine, and is handed
    to the provider as one a person is about to wait on (``mcp_start_wait.person_waits``).

    ``identity_checked`` says the caller ran the Kiro account check itself just
    before this call; every other acquire runs it here first
    (:meth:`_acquire_after_identity_check`).

    A claim is activity, so it ends the key's idle-compaction stretch first. It
    takes the key's slot in the gateway's agent budget before anything else
    (``kiro_crew.agent_budget``), so a claim waiting in line holds no session;
    :meth:`release` ends it.
    """
    self.cancel_idle_compaction(key)
    async with _budget_claim(
        key,
        start_priority,
        extra_factory_kwargs.get("backend_override"),
        cold_start=lambda: not _live_session(self, key),
        person_placement=focus_resume,
    ) as start_priority:
        return await _get_or_create_held(
            self,
            key,
            agent=agent,
            channel_id=channel_id,
            approval_policy=approval_policy,
            model=model,
            cwd=cwd,
            extra_env=extra_env,
            speculative=speculative,
            speculative_resume=speculative_resume,
            wait_if_busy=wait_if_busy,
            _won_race_retries=_won_race_retries,
            start_priority=start_priority,
            identity_checked=identity_checked,
            focus_resume=focus_resume,
            **extra_factory_kwargs,
        )


async def _get_or_create_held(
    manager: SessionManager,
    key: str,
    *,
    agent: str | None,
    channel_id: str | None,
    approval_policy: str,
    model: str | None,
    cwd: str | None,
    extra_env: dict[str, str] | None,
    speculative: bool,
    speculative_resume: bool,
    wait_if_busy: bool,
    _won_race_retries: int,
    start_priority: StartPriority,
    identity_checked: bool,
    focus_resume: bool,
    **extra_factory_kwargs: Any,
) -> tuple[LLMProvider, bool, bool]:
    """:func:`get_or_create` once its budget slot is held."""
    async with manager._acquire_after_identity_check(identity_checked=identity_checked):
        if key == BACKGROUND_KEY:
            # ``_bg`` is one persistent session shared by every background job,
            # so it is always the background agent, whichever caller reaches it
            # first: a caller naming its own agent (the task runner's lesson
            # extraction) gets the shared session, never a session created as
            # that agent. A live ``_bg`` already ignores the requested agent.
            agent = BACKGROUND_AGENT
            if key not in manager._sessions:
                # Created on first use on a shared-runtime backend, and after a
                # failed boot start on any other: through the same path the boot
                # uses, so it keeps its start stamping.
                await manager._ensure_background(start_priority=start_priority)
        provider, is_new, resumed = await manager._allocation_boundary().get_or_create(
            key,
            agent=agent,
            channel_id=channel_id,
            approval_policy=approval_policy,
            model=model,
            cwd=cwd,
            extra_env=extra_env,
            speculative=speculative,
            speculative_resume=speculative_resume,
            wait_if_busy=wait_if_busy,
            _won_race_retries=_won_race_retries,
            start_priority=start_priority,
            focus_resume=focus_resume,
            **extra_factory_kwargs,
        )
    manager.note_session_head(key, provider, is_new=is_new, resumed=resumed)
    return provider, is_new, resumed


@contextmanager
def ending_key(self: SessionManager, key: str, *, refuse_sends: str = "") -> Iterator[None]:
    """Hold the per-key ending fence from a run's kill passes through its terminal record.

    The per-key sibling of the manager-wide closing check. While the fence is
    up, a claim or a new allocation under *key* is HELD at the front door of
    :meth:`get_or_create` -- it waits for the fence to lift, bounded by
    :data:`kiro_crew.session_allocation.ENDING_FENCE_WAIT_SECS`, then
    proceeds -- and every allocation reservation already in flight under the
    key -- a cold start caught inside ``provider.start()``, which has published
    nothing a pass could see -- is invalidated: it is refused at registration
    when it gets there, fence up or lifted, the provider it started is
    hard-killed by the closing manager's own path, and the call then waits for
    the lift and allocates again. Nothing is dropped: a sub-agent completion
    that races the reap of its parent's run lands in the session that follows
    the run's record, never in the run being ended. The cron reaper and
    ``cancel()`` open this before their reset-then-kill passes and hold it
    until the run's terminal record is persisted and audited: a held caller
    wakes to a key whose run is RECORDED, never to one that is neither being
    ended nor recorded -- the record is what the caller's own session follows.
    Synchronous: raised before the holder's first await, lifted however the
    block ends. :class:`SessionEndingError` reaches a caller only when its
    wait outlives the bound, or from ``open_task_session``, which is refused
    while the fence is up rather than held (it reserves only around its create
    on a shared runtime). With *refuse_sends*, a person's send to the key is also
    turned away with that code while the fence holds (:meth:`send_refusal`): the
    chat-launch resume holds it so from its new chat's mint to the create's end.
    """
    boundary = self._allocation_boundary()
    boundary.begin_ending(key, refuse_sends=refuse_sends)
    try:
        yield
    finally:
        boundary.end_ending(key)


def send_refusal(self: SessionManager, key: str) -> str:
    """The code a person's send to *key* is refused with while a fence holds it, or ``""``."""
    return self._allocation_boundary().send_refusal(key)


def allocation_requested_model(self: SessionManager, key: str) -> str:
    """Return the model *key*'s live allocation selected, or ``""``.

    An allocation handed ``model=None`` resolves an id from config and reports
    only ``(provider, is_new, resumed)``; this returns the SAME id the provider
    received, not a second resolution.

    Compose it OVER the caller's own selection (``this or own``): ``is_new``
    cannot tell a fresh prewarmed claim from a cold start, and on a prewarmed
    claim the caller's own resolution reads a config that may have moved since.

    ``""`` for an unknown key or a session with no selection.
    """
    session = self._sessions.get(self._fold_key(key))
    return session.requested_model if session is not None else ""


def fresh_start_unclaimed(self: SessionManager, key: str) -> bool:
    """Whether *key*'s live session started fresh and no real turn has claimed it yet.

    The state an eager prewarm leaves: registered, first turn still armed ``FRESH``.
    The next real claim takes that observation and builds a session-start context.
    A read only; it consumes nothing. A resumed prewarm and a used session answer no.
    """
    from kiro_crew.session_parts.record import FirstTurnState

    session = self._sessions.get(self._fold_key(key))
    return session is not None and session.first_turn is FirstTurnState.FRESH


def rearm_first_turn(self: SessionManager, key: str, provider: Any, *, resumed: bool) -> None:
    """Hand back the first-turn observation a claim took, when no prompt reached *provider*.

    A turn that claimed a new session and then gave up before its prompt went out
    (the memory pool never admitted its build) leaves the session's first turn
    still to come, so the next claim must read it as new, as ``_respawn_as`` re-arms
    a reset successor. Only while *provider* is still the live session's and no
    other claim has armed or taken an observation since.
    """
    from kiro_crew.session_parts.record import FirstTurnState

    session = self._sessions.get(self._fold_key(key))
    if (
        session is not None
        and session.provider is provider
        and session.first_turn is FirstTurnState.NOTHING_ARMED
    ):
        session.first_turn = FirstTurnState.RESUMED if resumed else FirstTurnState.FRESH


def record_effort_override(self: SessionManager, key: str, level: str) -> None:
    """Record *level*, picked on *key*'s live session, as its effort override.

    The pick supersedes the level the allocation recorded, so a restart or
    reset successor (``allocation_identity``) starts on the level the session
    runs. This record is the pick's only carrier there: only kiro-cli also
    reads a level back from the workspace ``cli.json``, and KAS and the adapter
    harnesses take theirs from the allocation alone. ``""`` (back to the
    default) drops the record. No-op if *key* is unknown.
    """
    session = self._sessions.get(self._fold_key(key))
    if session is not None:
        session.reasoning_effort_override = level or None


# ── Circuit breaker ──


def record_success(self: SessionManager, key: str) -> None:
    """Clear the folded session failure count."""
    self._allocation_boundary().record_success(key)


async def record_failure(self: SessionManager, key: str) -> bool:
    """Record a failure and apply the circuit breaker."""
    return await self._allocation_boundary().record_failure(key)


def reserve_inbound_callback(self: SessionManager) -> InboundCallbackReservation | None:
    """Claim one callback before any pre-turn command or card handling."""
    return self._allocation_boundary().reserve_inbound_callback()


def begin_turn(self: SessionManager, key: str) -> None:
    """Apply the yield-free pre-dispatch closing gate."""
    self._allocation_boundary().begin_turn(key)


async def pause_turn_admission_for_update(self: SessionManager) -> bool:
    """Block new turns for update apply without overriding real shutdown.

    Refused once a gateway stop is signalled: an apply admitted then would
    be stopped mid-write by the shutdown that follows. Checked under the
    lock, so a stop landing while the lock is contended is still seen.
    """
    async with self._lock:
        if shutdown_event.is_set():
            return False
        if self._closing and not self._update_pause_owned:
            return False
        self._closing = True
        self._update_pause_owned = True
        self.update_restart_fenced = False
        return True


def fence_update_restart(self: SessionManager) -> bool:
    """Commit inline refusal persistence before the final restart drain."""
    if not self._closing or not self._update_pause_owned:
        return False
    self.update_restart_fenced = True
    return True


async def resume_turn_admission_after_update(self: SessionManager) -> bool:
    """Release this caller's temporary update pause, if it still owns it.

    Returns True only when admission actually reopened. Kept once a gateway
    stop is signalled: the shutdown stops the update first, so this runs at
    its start, and a paused admission keeps refusing (and spooling) inbound
    turns that reopened admission would admit only for the teardown to
    cancel. Checked under the same lock as the release, so a stop landing
    while the lock is contended is still seen.
    """
    async with self._lock:
        if not self._update_pause_owned or shutdown_event.is_set():
            return False
        self.update_restart_fenced = False
        self._update_pause_owned = False
        self._closing = False
        return True


# ── Continuable and resumable conversations ──


def mark_continuable(self: SessionManager, key: str) -> None:
    """Mark a folded conversation as continuable."""
    self._allocation_boundary().mark_continuable(key)


def unmark_continuable(self: SessionManager, key: str) -> None:
    """Remove a folded continuable mark."""
    self._allocation_boundary().unmark_continuable(key)


def set_continuable_fallback(self: SessionManager, fn: Callable[[str], bool] | None) -> None:
    """Set the disk-truth continuable fallback."""
    self._allocation_boundary().set_continuable_fallback(fn)


def _is_continuable_key(self: SessionManager, folded: str) -> bool:
    """Resolve a folded continuable key through cache and fallback."""
    return self._allocation_boundary()._is_continuable_key(folded)


def is_continuable(self: SessionManager, key: str) -> bool:
    """Return whether a folded conversation is continuable."""
    return self._allocation_boundary().is_continuable(key)


def resumable_sid(self: SessionManager, key: str) -> str | None:
    """Return the persisted resume SID for a folded key."""
    return self._allocation_boundary().resumable_sid(key)


def resumable_hint(self: SessionManager, key: str) -> bool:
    """Return whether a folded key has resumable state."""
    return self._allocation_boundary().resumable_hint(key)


def mapped_sid(self: SessionManager, key: str) -> str:
    """The session ID a folded key maps to, in memory, without pruning.

    For a caller recording HISTORY rather than deciding a resume. Use
    :meth:`resumable_sid` for the latter: its file check is what makes the
    answer a resumable session, and this one deliberately omits it.
    """
    return self._allocation_boundary().mapped_sid(key)


def allocation_predecessor(self: SessionManager, key: str) -> str:
    """The store *key*'s current cold-started session superseded, or ``""``.

    Captured inside the registration's critical section (see
    :meth:`SessionAllocationService.allocation_predecessor`); read it AFTER
    ``get_or_create`` returns, because a read around the call can be staled by a
    concurrent allocate-and-recycle. The ``previous_sid`` source for
    ``crew_log_emit.on_session_opened``.
    """
    return self._allocation_boundary().allocation_predecessor(key)


def mapped_session_keys(self: SessionManager) -> frozenset[str]:
    """Every folded key this gateway holds a session ID for, in memory.

    A caller that then WRITES through this manager needs this, not a detached
    ``SessionMap``: the file lags the map by whatever is unflushed. Pair it with
    :meth:`session_keys` to cover an allocation still in flight.
    """
    return self._allocation_boundary().mapped_session_keys()


def seed_conversation(
    self: SessionManager, key: str, sid: str, *, provider: str = "", cwd: str = ""
) -> None:
    """Seed a persisted conversation mapping."""
    self._allocation_boundary().seed_conversation(key, sid, provider=provider, cwd=cwd)


def forget_conversation(self: SessionManager, key: str) -> str | None:
    """Delete a persisted conversation and continuable mark."""
    return self._allocation_boundary().forget_conversation(key)


def forget_conversation_if_sid(
    self: SessionManager, key: str, expected_sid: str
) -> tuple[bool, str | None]:
    """Delete a persisted conversation only if its SID still matches."""
    return self._allocation_boundary().forget_conversation_if_sid(key, expected_sid)


def conversation_provider(self: SessionManager, key: str) -> str:
    """Return the persisted provider label for a folded key."""
    return self._allocation_boundary().conversation_provider(key)


def release(
    self: SessionManager, key: str, *, cleanup: bool = False, wake_queue: bool = False
) -> None:
    """Release the key-based session lease.

    First the attempt this release ends is settled in the parent-turn ledger
    (``kiro_crew.parent_turns``): its inline marks are confirmed if its engine
    noted that the turn landed, revoked otherwise. That runs before the
    allocation release, ahead of its orphaned-release early return, because a
    turn whose session a reaper or a reset already popped ends exactly there.

    ``wake_queue`` wakes the queued entries' channel drains once the lease is free;
    see ``SessionAllocationService.release``.
    """
    settle_turn(self, key)
    # The count it ends is the permit holder's, read before the release clears it.
    held = self._allocation_boundary()._sessions.get(self._fold_key(key))
    holder = getattr(held, "turn_owner", None)
    if not isinstance(holder, asyncio.Task):  # anything else counts as no owner
        holder = _current_task()
    # The budget claim follows the permit: a release a reset already settled (the
    # permit died with the popped session, ``retire_turn_permit``) ends no claim.
    if self._allocation_boundary().release(key, cleanup=cleanup, wake_queue=wake_queue):
        _took(holder, canonical_key(key), -1)
        AGENT_BUDGET.release(key)


def settle_turn(self: SessionManager, key: str) -> None:
    """End the calling task's open attempt on ``key`` without releasing the permit.

    Settles that attempt in the parent-turn ledger as :func:`release` does first:
    its inline marks are confirmed if its engine noted that the turn landed,
    revoked otherwise. For an engine that runs a second turn inside one claim (an
    injection's in-claim retry): the first turn's marks are settled by its own
    end, and the second turn opens a new attempt with a new epoch, so a mark the
    first turn's tool stamped and sent late is never held under the second.
    """
    ledger = getattr(self, "parent_turns", None)
    if ledger is not None:
        ledger.end_attempt(canonical_key(key), _holding_task(self, key))


def _holding_task(sessions: SessionManager, key: str) -> Any:
    """The task whose holding of ``key``'s permit a note or release names.

    The calling task: engines claim, note and release a session in one task. Off
    the loop, where no task runs, the live session's ``turn_owner`` stands in.
    """
    task = _current_task()
    return task if task is not None else sessions.turn_holder(key)


def _current_task() -> "asyncio.Task[Any] | None":
    """The running task, or None off the loop, where no task runs."""
    try:
        return asyncio.current_task()
    except RuntimeError:
        return None


def turn_holder(self: SessionManager, key: str) -> Any:
    """The task holding ``key``'s turn permit right now, or None when no turn holds it.

    The live session's ``turn_owner``, which the claim sets when it takes the
    permit and the release clears.
    """
    session = self._sessions.get(self._fold_key(key))
    if session is None or not session.semaphore.locked():
        return None
    return getattr(session, "turn_owner", None)


def person_turn_holds(sessions: Any, key: str) -> bool:
    """Whether the turn holding *key*'s permit now claimed it as a person's turn: the turn
    a spawn under *key* comes from. A wake or a cron fire that claims while a person's
    turn runs is not that turn until it holds the permit, and then it reads its own class."""
    holder = sessions.turn_holder(key)
    return isinstance(holder, asyncio.Task) and canonical_key(key) in _PERSON_CLAIMS.get(holder, ())


def turn_token(
    self: SessionManager, key: str, *, open_attempt: bool = True
) -> tuple[str, Any, int] | None:
    """The attempt holding ``key``'s turn permit right now, or None when no turn holds it.

    The token a done read stamps and a mark-collected holds its marks under, so
    that this attempt's end settles them (``kiro_crew.parent_turns``). The done
    read opens the attempt when none is open; the mark passes
    ``open_attempt=False`` and only names one already open, since an attempt that
    opened nothing read no child done.
    """
    owner = self.turn_holder(key)
    ledger = getattr(self, "parent_turns", None)
    if owner is None or ledger is None:
        return None
    canonical = canonical_key(key)
    if open_attempt:
        return ledger.open_attempt(canonical, owner)
    return ledger.open_token(canonical, owner)


def turn_prompt_in_flight(self: SessionManager, key: str) -> bool:
    """True while a turn holds ``key``'s permit AND its prompt is in flight on the provider.

    Between a claim and the prompt's write the permit is held but no tool call can
    belong to the turn. Read through the provider's ``has_active_turn``; a provider
    that cannot report it answers False, so a completion is delivered (a duplicate
    at worst).
    """
    session = self._sessions.get(self._fold_key(key))
    if session is None or not session.semaphore.locked():
        return False
    has_active_turn = getattr(getattr(session, "provider", None), "has_active_turn", None)
    if not callable(has_active_turn):
        return False
    try:
        return has_active_turn() is True
    except Exception:
        return False


def note_turn_landed(self: SessionManager, key: str) -> None:
    """The engine holding ``key``'s permit decided that its turn landed.

    Called where each engine already decides it (its stop reason succeeded), so
    the end of this attempt confirms the inline marks it received. An attempt
    that ends with no note revokes them. A landed turn also settles the
    persisted post-compaction mark the turn consumed.
    """
    ledger = getattr(self, "parent_turns", None)
    if ledger is not None:
        ledger.note_landed(ledger.open_attempt(canonical_key(key), _holding_task(self, key)))
    compaction = getattr(self, "_compaction", None)
    if compaction is not None:
        compaction.note_reinjection_landed(key)


async def _safe_cleanup(self: SessionManager, provider: LLMProvider, session_id: str) -> None:
    """Best-effort cleanup of provider session files."""
    await self._allocation_boundary()._safe_cleanup(provider, session_id)


# ── Message queue (Slack thread serialization) ──


def is_busy(self: SessionManager, key: str) -> bool:
    """Return whether a folded session lease is held."""
    return self._allocation_boundary().is_busy(key)


def touch(self: SessionManager, key: str) -> bool:
    """Refresh a folded live session timestamp."""
    return self._allocation_boundary().touch(key)


def enqueue(
    self: SessionManager, key: str, msg_ts: str, text: str, *, force: bool = False, **kwargs: object
) -> bool:
    """Queue a message behind a folded session turn."""
    return self._allocation_boundary().enqueue(key, msg_ts, text, force=force, **kwargs)


def has_queued(self: SessionManager, key: str) -> bool:
    """Read whether a folded session has queued entries without consuming them."""
    return self._allocation_boundary().has_queued(key)


def dequeue(self: SessionManager, key: str) -> tuple[str, str, dict] | None:
    """Pop the next non-cancelled queued message."""
    return self._allocation_boundary().dequeue(key)


def cancel_queued(self: SessionManager, key: str, msg_ts: str) -> bool:
    """Remove or mark one queued message as cancelled."""
    return self._allocation_boundary().cancel_queued(key, msg_ts)


def is_cancelled(self: SessionManager, key: str, msg_ts: str) -> bool:
    """Consume a queued-message cancellation marker."""
    return self._allocation_boundary().is_cancelled(key, msg_ts)


def detach_queue(self: SessionManager, key: str) -> tuple[Any, ...]:
    """Take the queued entries out of the live queue, keeping their files."""
    return self._allocation_boundary().detach_queue(key)


def restore_queue(self: SessionManager, key: str, entries: tuple[Any, ...]) -> None:
    """Put ``detach_queue``'s entries back at the head of the queue."""
    self._allocation_boundary().restore_queue(key, entries)


def clear_queue(
    self: SessionManager,
    key: str,
    owned_by: Callable[[dict], bool] | None = None,
    *,
    only: tuple[Any, ...] | None = None,
) -> None:
    """Clear queued messages and their temporary paths.

    *only* narrows the clear to the handles ``detach_queue`` returned, so a
    Stop drops what was queued when it was pressed and nothing admitted since.

    *owned_by* narrows the clear to the entries it selects, for a caller acting for
    ONE principal rather than for the whole session: under
    ``messaging.dm_scope = "unified"`` every allow-listed person's direct messages
    share one key and therefore one queue, so clearing all of it on one person's
    ``/stop`` discards messages other people are still waiting for an answer to. The
    predicate reads a queue entry's keyword arguments and nothing here interprets
    them, so which fields name a principal stays with the channels that wrote them
    (``messaging/queue_drain.py``).

    Omitted, the whole queue goes, which is what a whole-session request means:
    teardown, a generation bump, a fresh conversation.
    """
    self._allocation_boundary().clear_queue(key, owned_by, only=only)


async def is_provider_alive(self: SessionManager, key: str) -> bool | None:
    """Probe a folded session provider outside the registry lock."""
    return await self._allocation_boundary().is_provider_alive(key)


def get_approval_policy(self: SessionManager, key: str) -> str:
    """Return a folded session approval policy."""
    return self._allocation_boundary().get_approval_policy(key)


def approval_revocation(self: SessionManager, key: str) -> int:
    """Return the stamp of a session key's outstanding approval revocation, else 0."""
    return self._allocation_boundary().approval_revocation(key)


def get_agent(self: SessionManager, key: str) -> str:
    """Return a folded session agent name."""
    return self._allocation_boundary().get_agent(key)


def starting_agent(self: SessionManager, key: str) -> str:
    """The agent a cold start in flight will register *key* as, or ``""``."""
    return self._allocation_boundary().starting_agent(key)


def get_agent_selection(self: SessionManager, key: str) -> tuple[str, str]:
    """Snapshot the allocation-owned namespace and name for inheritance."""
    return self._allocation_boundary().get_agent_selection(key)


def set_approval_policy(self: SessionManager, key: str, policy: str) -> None:
    """Update a folded session approval policy with audit logging."""
    self._allocation_boundary().set_approval_policy(key, policy)
