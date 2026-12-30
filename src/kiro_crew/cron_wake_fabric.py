"""A message cron run and the Runtime Fabric's own queues (switch on only).

On main a message cron's session starts as soon as the job fires, so the run's wake
deadline (``cron_service.service.run_execution``) measures the run. With the fabric on the
same run can first wait in line: for its agent-budget slot, for the start pause, for a
place on a shared engine, or, once running, behind a learned throttle cap. Counted
against the deadline, that wait ended runs that had never started. Two rules keep main's
answer:

* the wait is not run time. :func:`waiting` stops the run's deadline while the run stands
  in one of those queues; :func:`wait_awake` (the deadline), ``_RunClaim.deadline_awake``
  (what a run waiting for background jobs reads) and the reaper (:func:`queued_secs`) all
  measure from it.
* a budget full of other work does not hold a cron run. :func:`take_seat` gives cron runs
  their first :data:`CRON_SEATS` slots whatever the line holds. Those slots count, so other
  work waits for their room. Past them a cron run waits in the ordinary line. Below main's
  memory danger line a run that came due waits like any background work, one someone asked
  for now does not (:func:`asked_for`), and a throttle holds both like any agent turn. Its
  start may found the engine it needs (at most one a budget reading for the host,
  ``FabricRuntimeOwnership._price_founding``) when every engine of its key is full.

Which work is a cron run's: the claim :data:`~kiro_crew.cron_service.claims.RUN_CLAIM`
names in the run's own context, and the session keys that context claimed. Command and
script jobs claim no session, so nothing here reaches them.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import weakref
from collections.abc import Awaitable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING

from kiro_crew import platform_compat
from kiro_crew.cron_service.claims import RUN_CLAIM, _RunClaim
from kiro_crew.messaging.link import canonical_key

if TYPE_CHECKING:
    from kiro_crew.agent_budget import AgentBudget
    from kiro_crew.agent_budget_price import OwnEngine
    from kiro_crew.agent_budget_records import _Waiter
    from kiro_crew.fabric_engine_capacity import ThrottleKey

logger = logging.getLogger("kiro_crew.cron")

#: Slots cron runs hold, all together, before a full budget holds the next one. As many as
#: a person's overdraft (``agent_budget.PERSON_OVERDRAFT``): at ``SESSION_COST_MB`` each the
#: two together are ``RESERVE_MB``, the memory the budget keeps free (pinned by a test).
CRON_SEATS = 8
#: How soon a deadline that came due inside a wait looks again.
_LOOK_AGAIN_SECS = 1.0
#: The shortest wait worth a log line.
_LOG_MIN_SECS = 1.0


@dataclass
class _Queue:
    """One run's time in the fabric's queues, on the awake clock its deadline reads."""

    #: Seconds of the waits that ended.
    waited: float = 0.0
    #: Waits open now (a start's inner wait can nest in, or overlap, another).
    open: int = 0
    #: When the first of the open waits began.
    since: float = 0.0
    #: The run ended: what its context still starts is no part of it.
    over: bool = False


#: The queue time of each run whose deadline :func:`wait_awake` armed; gone with the claim.
_QUEUES: "weakref.WeakKeyDictionary[_RunClaim, _Queue]" = weakref.WeakKeyDictionary()
#: Session key -> the live run that claimed it, from its first claim to the run's end.
_RUN_OF: dict[str, _RunClaim] = {}
#: The run whose deadline this task arms next (:func:`arm`).
_ARMED: "ContextVar[_RunClaim | None]" = ContextVar("cron_wake_armed", default=None)


def _run_of(key: str = "") -> _RunClaim | None:
    """The live cron run this context is in, else the one holding *key*, else ``None``."""
    own = RUN_CLAIM.get()
    if own is not None and own[1] in _QUEUES:
        return None if _QUEUES[own[1]].over else own[1]
    return _RUN_OF.get(canonical_key(key)) if key else None


def running() -> bool:
    """Whether the work asking is a live cron run's own."""
    return _run_of() is not None


def asked_for() -> bool:
    """Whether the work asking is a cron run someone asked for now ("Run now",
    ``kirocrew cron trigger``), not one that came due."""
    run = _run_of()
    return run is not None and run.trigger == "manual"


@contextlib.contextmanager
def waiting(key: str = "", *, claims: bool = False) -> Iterator[None]:
    """Around a wait in one of the fabric's queues: no run time for the cron run that waits.

    *claims*: the wait is for the claim of session *key*, which is the run's from now on, so
    a wait another task makes for that session (its engine's hook answer) is found by its
    key. For any other work this does nothing.
    """
    run = _run_of(key)
    if run is None:
        yield
        return
    if claims and key and RUN_CLAIM.get() is not None:
        _RUN_OF[canonical_key(key)] = run
    queue = _QUEUES[run]
    if not queue.open:
        queue.since = platform_compat.awake_now()
    queue.open += 1
    try:
        yield
    finally:
        queue.open -= 1
        if not queue.open:
            waited = platform_compat.awake_now() - queue.since
            queue.waited += waited
            if run.deadline_awake is not None:
                run.deadline_awake += waited
            if waited >= _LOG_MIN_SECS:
                logger.info(
                    "Cron: run of '%s' waited %.0fs in line; its deadline moved by that",
                    run.job.name if run.job is not None else "?",
                    waited,
                )


def queued_secs(claim: _RunClaim) -> float:
    """Seconds *claim*'s run has stood in the fabric's queues, the wait it is in included."""
    queue = _QUEUES.get(claim)
    if queue is None:
        return 0.0
    return queue.waited + (platform_compat.awake_now() - queue.since if queue.open else 0.0)


def arm(claim: _RunClaim) -> None:
    """Name the run whose deadline this task's next :func:`wait_awake` is."""
    _ARMED.set(claim)


async def wait_awake(aw: Awaitable[None], timeout: int) -> None:
    """``run_execution._wait_awake`` with the switch on: at most *timeout* seconds of awake
    time outside the fabric's queues for the run :func:`arm` named, and main's own wait for
    any other caller. A deadline that comes due inside a wait is looked at again until the
    wait ends, and then has what was left."""
    own = _ARMED.get() or _RunClaim(trigger="", claimed_at=0.0)
    _ARMED.set(None)
    queue = _QUEUES.setdefault(own, _Queue())
    loop = asyncio.get_running_loop()
    end = platform_compat.awake_now() + timeout
    timers: list[asyncio.TimerHandle] = []
    async with asyncio.timeout(None) as scope:

        def due() -> None:
            left = end + queued_secs(own) - platform_compat.awake_now()
            if queue.open:
                timers[0] = loop.call_later(max(left, _LOOK_AGAIN_SECS), due)
            elif left > 0:
                timers[0] = loop.call_later(left, due)
            else:
                scope.reschedule(loop.time())

        timers.append(loop.call_later(timeout, due))
        try:
            await aw
        finally:
            timers[0].cancel()
            queue.over = True
            for key in [key for key, run in _RUN_OF.items() if run is own]:
                del _RUN_OF[key]


def take_seat(
    budget: AgentBudget,
    key: str,
    priority: int,
    throttle: ThrottleKey,
    own_engine: OwnEngine,
    since: float | None = None,
) -> bool:
    """Grant *key* one of the cron runs' :data:`CRON_SEATS`; False when it is no live cron
    run's or they are taken.

    *since*: when the claim joined the line, ``None`` for a new one. At or below main's danger
    line no seat is given until the claim has waited out ``LOW_HOLD_SECS``, the hold of
    every background claim there. A run someone asked for now is not held: somebody waits
    for it, and on main it starts at once."""
    from kiro_crew.fabric_engine_capacity import LOW_HOLD_SECS, PRIORITY_PERSON, _is_agent

    if key not in _RUN_OF or priority == PRIORITY_PERSON:  # a person's message in its tab
        return False
    from kiro_crew.agent_budget_price import _priced
    from kiro_crew.agent_budget_records import _Held

    budget.limit()  # the reading ``floor_lost`` answers from
    if budget.floor_lost and _RUN_OF[key].trigger != "manual":
        if since is None or budget._clock() - since < LOW_HOLD_SECS:
            return False
    weight = budget._weight(0.0, own_engine)
    runs = (budget._held[run] for run in _RUN_OF if run in budget._held)
    if sum(held.slots * held.weight for held in runs) + weight > CRON_SEATS:
        return False
    seat = _Held(1, weight=weight, agent=_is_agent(priority), throttle=throttle)
    budget._grant(key, _priced(seat, own_engine))
    return True


def take_waiters_seat(budget: AgentBudget, waiter: _Waiter) -> bool:
    """:func:`take_seat` for a claim already in the line; its caller ends the wait."""
    return take_seat(
        budget, waiter.key, waiter.priority, waiter.throttle, waiter.own_engine, waiter.queued_at
    )
