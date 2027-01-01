"""The Runtime Fabric's half of a session claim: the agent-budget claim, the start
pause, the turn class and the CPU lane around ``get_or_create``, ``try_acquire``,
``release`` and a task-session open (``session_parts.claims``).

Fabric-only: imported only from the switch-on branches of ``claims`` and
``runtimes``. With the runtime fabric off main's claim path runs, which has none of
this. It sits outside ``session_parts`` because main's ``test_session_bindings`` holds
every module that package's owners import to the ``_SESSION_OWNERS`` order.
"""

from __future__ import annotations

import asyncio
import logging
import time
import weakref
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any, TypeVar, cast

from kiro_crew import cpu_lane, cron_wake_fabric, request_limit_level_fabric, start_pause
from kiro_crew.agent_budget import AGENT_BUDGET, PRIORITY_PERSON, OwnEngine, priority_of
from kiro_crew.chat_sandbox_floor import ChatBelowSandboxFloor, refuse_below_floor
from kiro_crew.fabric_engine_capacity import ANYONE, ThrottleKey
from kiro_crew.messaging.link import canonical_key
from kiro_crew.runtime_ownership import table
from kiro_crew.session_allocation import SpeculativeResumeRefused
from kiro_crew.session_parts.policy import BACKGROUND_AGENT, BACKGROUND_KEY
from kiro_crew.start_priority import StartPriority

if TYPE_CHECKING:
    from kiro_crew.runtime_ownership_leases_fabric import FabricRuntimeOwnership
    from kiro_crew.session import LLMProvider, SessionManager

logger = logging.getLogger(__name__)

#: Set on the failure of a start whose shared engine was dead when it gave up its place
#: (``chat_share_fabric.ChatSharePlacement.abandon``). Read by :func:`get_or_create`.
SHARED_ENGINE_DIED = "kirocrew_shared_engine_died"

#: A late start's adopter, handed back with the signature it came with.
_Adopter = TypeVar("_Adopter", bound=Callable[..., Coroutine[Any, Any, bool]])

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


def _is_early_start(task: "asyncio.Task[Any] | None") -> bool:
    """Whether *task* is a chat's early start, made before the chat's first turn.

    Asked of the start, not read off ``speculative``: a compaction's restart and a Run
    click claim with that too, and no turn would open the session in their place."""
    from kiro_crew.dashboard.chat_runner import eager_spawn_is_starting

    return task is not None and eager_spawn_is_starting(task)


def _turn_claims(key: str) -> bool:
    """Whether a running task that is no early start has a claim on *key*: the chat's turn
    opens the session, or has it open."""
    budget_key = canonical_key(key)
    return any(
        taken.get(budget_key) and not task.done() and not _is_early_start(task)
        for task, taken in list(_TAKEN.items())
    )


def _live_session(manager: Any, key: str) -> bool:
    """Whether *key*'s session process still runs; a claim of a dead one starts anew.

    The re-validate's own rule (``provider_probes._provider_effectively_alive``), so the
    pause skips exactly the claims that start nothing.
    """
    from kiro_crew.session_parts.provider_probes import _provider_effectively_alive

    provider = manager.get_provider(key)
    return provider is not None and _provider_effectively_alive(provider)


def _throttle_of_session(manager: Any, key: str) -> ThrottleKey:
    """Whose rate limit *key*'s registered session runs under; unknown without one."""
    from kiro_crew.learned_throttle_cap import throttle_key_of

    lookup = getattr(manager, "get_provider", None)
    provider = lookup(key) if callable(lookup) and key else None
    return ANYONE if provider is None else throttle_key_of(provider)


async def claim_throttle(
    manager: Any, key: str, backend_override: str | None = None, *, live: bool = False
) -> ThrottleKey:
    """Whose rate limit *key*'s next turn runs under, as far as a claim can know.

    The harness its session runs on, else the one its start picks. The sign-in is read
    only while some throttle holds or caps agent work, when it decides whether this claim
    waits (*live*: always): the live one (a session left on another account is retired
    before its turn, so its old stamp says nothing), else the running session's stamp,
    else unknown, which every account's throttle holds."""
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_LEARNED_THROTTLE_CAP
    from kiro_crew.config import live as live_config
    from kiro_crew.kiro_prerequisite import pre_spawn_identity
    from kiro_crew.worker_mcp_selection import runs_on

    known = _throttle_of_session(manager, key)
    backend = known.backend or backend_override
    if not backend:
        try:
            backend = runs_on(live_config.adopted(), key)
        except Exception:  # noqa: BLE001 - an unknown harness meets every throttle
            backend = ""
    account = known.account
    if (live or AGENT_BUDGET.throttling()) and backend in ACP_BACKENDS_LEARNED_THROTTLE_CAP:
        reader = getattr(manager, "spawn_identity_reader", None)
        account = await pre_spawn_identity(reader) or account
    return ThrottleKey(account, backend)


async def child_throttle(
    manager: Any, key: str, parent_key: str, backend: str | None = None, *, shares: bool = False
) -> ThrottleKey:
    """:func:`claim_throttle` for work under *parent_key*, whose own turn may have ended.

    *shares*: the start opens its session on its parent's process, so the parent's sign-in
    is the answer, unless the parent is marked to restart on the current one. Any other
    start loads the live sign-in; the parent's stands in while nothing is throttled, and
    with neither the live one is read, since a workflow run is never bound to a session."""
    own = ThrottleKey(backend=backend or "")
    retiring = getattr(manager, "is_retiring", None)
    if not (callable(retiring) and retiring(parent_key) is True):
        above = _throttle_of_session(manager, parent_key)
        own = own.filled(above) if backend else ThrottleKey(above.account)
        if shares and own.account:
            return own
    found = await claim_throttle(manager, key, own.backend or None, live=not own.account)
    return found.filled(own)


@asynccontextmanager
async def _budget_claim(
    key: str,
    start_priority: StartPriority,
    backend_override: str | None = None,
    *,
    cold_start: Callable[[], bool] = lambda: True,
    person_placement: bool = False,
    throttle: Callable[[], Awaitable[ThrottleKey]] | None = None,
    or_raise: Exception | None = None,
) -> AsyncIterator[StartPriority]:
    """Hold *key*'s agent-budget claim for a ``get_or_create`` or task-session open.

    Waits in line first, or raises *or_raise* there. A claim that fails gives its count
    back; one that succeeds keeps it until :func:`release`. A retry the same task makes inside
    the claim (``_BUDGET_CLAIM``) is part of it and counts nothing while the task still
    holds a count it took (``_TAKEN``); once a reset ended it (:func:`end_turn_claim`), it
    claims again. Yields the
    start's class: FOREGROUND for a conductor's own start, else *start_priority*.
    *cold_start* answers False for a claim on a session whose process still runs, which
    the start pause never holds; it is asked only then. *person_placement* changes only
    the engine class, which is a person's too for a person's own chat whatever turn
    starts it (``FabricRuntimeOwnership.is_person_chat``). *throttle* answers whose rate
    limit the turn runs under, asked for agent work only. With the runtime fabric off it
    does nothing at all, as main's claim path has none of it: no probe, no pause, no
    budget, no class.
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
        with cron_wake_fabric.waiting():
            await start_pause.wait_clear(start_priority)
    priority = priority_of(start_priority)
    own_class: int | None = None
    share = None
    lean = 0.0
    own_engine: OwnEngine = False
    lane_priority = start_priority
    who = ANYONE
    if priority == PRIORITY_PERSON and AGENT_BUDGET.enabled:
        from kiro_crew import turn_class

        # Charged what its process costs, admitted as one slot: it never waits for the rest.
        own_engine = turn_class.engine_price(budget_key, backend_override, False)
    elif AGENT_BUDGET.enabled:
        # A conductor's own turns before its workers'; workers shared per conductor.
        # Whether the claim is lean (its slot's price) rides the same read.
        from kiro_crew import turn_class
        from kiro_crew.agent_budget_price import lean_weight
        from kiro_crew.worker_mcp_selection import PRICE_OWN_ENGINE

        own_class, share, price = await turn_class.classify_claim(budget_key, backend_override)
        lean, fixed = lean_weight(price), price == PRICE_OWN_ENGINE
        own_engine = turn_class.engine_price(budget_key, backend_override, fixed, price)
        if own_class is not None:
            lean, own_engine = 0.0, False
            priority = min(priority, own_class)
            # And its start goes where a person's does (the people's engines, past
            # the build lane), never behind its workers' connecting starts.
            lane_priority = StartPriority.FOREGROUND
        if throttle is not None:
            who = await throttle()
    with cron_wake_fabric.waiting(budget_key, claims=True):
        await AGENT_BUDGET.acquire(
            budget_key,
            priority=priority,
            share=share,
            lean=lean,
            own_engine=own_engine,
            throttle=who,
            or_raise=or_raise,
        )
    if task is not None and not _TAKEN.get(task):  # a claim inside a turn keeps its level
        person = priority == PRIORITY_PERSON
        request_limit_level_fabric.claimed(task, person, (own_class, share))
    _took(task, budget_key, 1)
    cpu_lane.set_priority(lane_priority)  # the start's builds wait in line at its priority
    token = None
    if task is not None:
        # This claim's class, for a spawn its turn asks for (``person_turn_holds``).
        marks = _PERSON_CLAIMS.setdefault(task, set())
        (marks.add if priority == PRIORITY_PERSON else marks.discard)(budget_key)
        keys = outer[1] if mine and outer is not None else frozenset()
        token = _BUDGET_CLAIM.set((weakref.ref(task), keys | {budget_key}))
    own_chat = cast("FabricRuntimeOwnership", table()).is_person_chat(key)
    # Every claim, as PRIORITY.
    placed = cpu_lane.PERSON_PLACEMENT.set(person_placement or own_chat)
    try:
        yield lane_priority
    except BaseException:
        if _took(task, budget_key, -1):  # not when a reset already ended it
            AGENT_BUDGET.end_claim(budget_key)
        raise
    finally:
        cpu_lane.PERSON_PLACEMENT.reset(placed)
        if token is not None:
            _BUDGET_CLAIM.reset(token)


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
            live = manager._sessions.get(key)
            if live is not None:
                # Marked used before anything here suspends, so an idle sweep about
                # to end it declines instead (``idle_sweep_fabric.expire_idle``), and
                # this claim never cold-starts outside the single-flight start below.
                live.last_used = time.monotonic()
            else:
                # Created on first use on a shared-runtime backend (again after an
                # idle end), and after a failed boot start on any other: through the
                # same path the boot uses, so it keeps its start stamping.
                await manager._ensure_background(start_priority=start_priority)
        # A turn that claims after this look finds the early start announced
        # (``speculative_starts``) and joins it. Not a person's turn on a fresh BACKGROUND
        # start: that turn opens its own session, as with the fabric off.
        if speculative and _is_early_start(asyncio.current_task()) and _turn_claims(key):
            raise SpeculativeResumeRefused(key)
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


def person_turn_holds(sessions: Any, key: str) -> bool:
    """Whether the turn holding *key*'s permit now claimed it as a person's turn: the turn
    a spawn under *key* comes from. A wake or a cron fire that claims while a person's
    turn runs is not that turn until it holds the permit, and then it reads its own class."""
    holder = sessions.turn_holder(key)
    return isinstance(holder, asyncio.Task) and canonical_key(key) in _PERSON_CLAIMS.get(holder, ())


def require_live_engine(client: LLMProvider) -> None:
    """Raise the engine's death when *client* lost its engine before its first prompt.

    A scheduled turn opens its session, then builds its context, which takes a minute
    or more with hundreds of chats busy. An engine that died in between has received
    nothing of the turn, and a death raised before the dispatch is one the schedule
    runs once more on a new engine (``cron_dispatch._cron_turn_reloads``). The process
    is asked, as the claim asks it: an engine that was only quiet for long still runs.
    """
    from kiro_crew.session_parts.provider_probes import _provider_effectively_alive

    if _provider_effectively_alive(client):
        return
    from kiro_crew.agent_sdk.drivers.acp_vocab import AcpProcessDied

    raise AcpProcessDied("the engine died before the prompt was sent")


async def get_or_create(
    manager: SessionManager, key: str, **kwargs: Any
) -> tuple[LLMProvider, bool, bool]:
    """``claims.get_or_create`` with the switch on, after its idle-compaction cancel: the
    key's agent-budget slot first (:func:`_budget_claim`), so a claim waiting in line
    holds no session; ``release`` ends it. A conductor's own start is raised to
    FOREGROUND by its claim, and ``focus_resume`` takes a person's engine.

    A chat's early start leaves the session to the chat's turn (``SpeculativeResumeRefused``)
    where that turn already claims, and where the start would wait in the line with no person
    about to wait on it: let through together, each could open one."""
    start_priority = kwargs.pop("start_priority")
    waits = (
        start_priority is StartPriority.FOREGROUND
        or kwargs["focus_resume"]
        or not (kwargs["speculative"] and _is_early_start(asyncio.current_task()))
    )
    async with _budget_claim(
        key,
        start_priority,
        kwargs.get("backend_override"),
        cold_start=lambda: not _live_session(manager, key),
        person_placement=kwargs["focus_resume"],
        throttle=lambda: claim_throttle(manager, key, kwargs.get("backend_override")),
        or_raise=None if waits else SpeculativeResumeRefused(key),
    ) as start_priority:
        try:
            opened = await _get_or_create_held(
                manager, key, start_priority=start_priority, **kwargs
            )
        except Exception as exc:
            if not getattr(exc, SHARED_ENGINE_DIED, False):
                raise
            # The shared engine died while this session was being built on it. Nothing
            # of the turn was sent, so start once more, as the next message would.
            logger.warning("session %s: its shared engine died during the start; again", key)
            opened = await _get_or_create_held(
                manager, key, start_priority=start_priority, **kwargs
            )
        bind_throttle(key, opened[0])
        return opened


def bind_throttle(key: str, provider: Any) -> None:
    """Count *key*'s turn under the account and harness its session really runs on."""
    from kiro_crew.learned_throttle_cap import note_process_account, throttle_key_of

    note_process_account(provider)
    AGENT_BUDGET.bind_throttle(key, throttle_key_of(provider))


def binding_adopter(adopt: _Adopter, info: Any, key: str) -> _Adopter:
    """A shared sub-agent start's *adopt*, which also binds *key*'s slot
    (:func:`bind_throttle`) when the run took the late session."""

    async def adopt_and_bind(handle: Any) -> bool:
        adopted = await adopt(handle)
        if adopted:
            bind_throttle(key, info._late_start_provider)
        return adopted

    return cast(_Adopter, adopt_and_bind)


async def try_acquire(manager: SessionManager, key: str) -> bool:
    """``claims.try_acquire`` with the switch on: a taken lease also takes its budget
    slot. Never waits: the lease is already this caller's, so a full budget runs one
    over rather than refuse it. ``release`` ends it."""
    async with manager._acquire_after_identity_check(identity_checked=False):
        taken = await manager._allocation_boundary().try_acquire(key)
    if taken:
        from kiro_crew.turn_class import engine_price

        AGENT_BUDGET.take_now(key, engine_price(canonical_key(key), None, False))
        bind_throttle(key, manager.get_provider(key))
        _took(asyncio.current_task(), canonical_key(key), 1)
    return taken


def release(manager: SessionManager, key: str, *, cleanup: bool, wake_queue: bool) -> None:
    """``claims.release`` with the switch on, after ``settle_turn``."""
    # The count it ends is the permit holder's, read before the release clears it.
    held = manager._allocation_boundary()._sessions.get(manager._fold_key(key))
    holder = getattr(held, "turn_owner", None)
    if not isinstance(holder, asyncio.Task):  # anything else counts as no owner
        holder = _current_task()
    # The budget claim follows the permit: a release a reset already settled (the
    # permit died with the popped session, ``retire_turn_permit``) ends no claim.
    if manager._allocation_boundary().release(key, cleanup=cleanup, wake_queue=wake_queue):
        _took(holder, canonical_key(key), -1)
        AGENT_BUDGET.release(key)


def _current_task() -> "asyncio.Task[Any] | None":
    """The running task, or None off the loop, where no task runs."""
    try:
        return asyncio.current_task()
    except RuntimeError:
        return None


async def open_task_session(
    manager: SessionManager,
    parent_session_key: str,
    session_key: str,
    *,
    start_priority: StartPriority,
    **kwargs: Any,
) -> tuple[LLMProvider, bool, bool]:
    """``runtimes.open_task_session`` with the switch on: the step holds a slot in the
    agent budget as its parent's child (``kiro_crew.agent_budget``) until ``release``."""
    link = AGENT_BUDGET._parent_of(canonical_key(session_key))  # a run's, which note_parent keeps
    AGENT_BUDGET.note_parent(session_key, parent_session_key)
    try:
        async with (
            _budget_claim(
                session_key,
                start_priority,
                cold_start=lambda: not _live_session(manager, session_key),
                throttle=lambda: claim_throttle(manager, session_key),
            ),
            manager._acquire_after_identity_check(identity_checked=False),
        ):
            opened = await manager._allocation_boundary().open_task_session(
                parent_session_key, session_key, start_priority=start_priority, **kwargs
            )
            try:
                refuse_below_floor(opened[0], session_key)
            except ChatBelowSandboxFloor:
                manager.release(session_key)
                raise
            bind_throttle(session_key, opened[0])
            return opened
    except Exception:
        if link:  # the failed claim's release dropped it; the fallback start borrows from it
            AGENT_BUDGET.note_parent(session_key, link)
        raise
