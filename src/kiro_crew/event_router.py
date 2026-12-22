"""The Event Router: one source's ordered, authorized bindings, in process.

A source (the cron callback today) owns one :class:`EventRouter` holding its
bindings in order. :meth:`EventRouter.resolve` picks the first binding whose
``matches`` holds and executes nothing. :meth:`EventRouter.dispatch` awaits that
binding's handler in the caller's own task and hands back its result, its
exception or its cancellation unchanged, so the caller keeps every guarantee it
had when it called the handler itself: it still owns the claim, the timeout and
the cancellation.

A binding's ``authorize`` may refuse an event. A refusal ends the attempt with
:class:`RouteRefused`; no later binding is tried, because a later one could run
the work under another account or with other permissions.

Each dispatch records one :class:`Attempt` with the outcome stages it reached:
``triggered`` (the source handed the event in), ``routed`` (a binding was
selected), ``accepted`` (its handler took the event) and ``completed`` (the
handler returned). The records live in a bounded in-memory ring and the debug
log only; there is no store.

Shadow mode is :meth:`EventRouter.shadow_resolve` plus
:meth:`EventRouter.shadow_settle`: the source's own code path still acts, the
router only says which binding it would have picked, and a disagreement is
counted and logged. Neither call raises, and both are timed, so a shadow can
never throw into or slow down the path it watches unseen.
"""

from __future__ import annotations

import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Generic, TypeVar

import asyncio

logger = logging.getLogger(__name__)

E = TypeVar("E")
R = TypeVar("R")

#: The outcome stages one attempt can reach, in order.
STAGES: tuple[str, ...] = ("triggered", "routed", "accepted", "completed")

#: How an attempt ended.
OUTCOME_COMPLETED = "completed"
OUTCOME_FAILED = "failed"
OUTCOME_CANCELLED = "cancelled"
OUTCOME_REFUSED = "refused"
OUTCOME_UNROUTED = "unrouted"

#: Attempts kept per router, newest last. Enough to read the last few runs of a
#: source in a debugger or a test; older ones are only in the debug log.
ATTEMPT_HISTORY = 64


class RouteRefused(Exception):
    """The selected binding refused the event; the attempt ends here."""

    def __init__(self, binding: str, reason: str) -> None:
        super().__init__(f"{binding}: {reason}")
        self.binding = binding
        self.reason = reason


class NoRoute(LookupError):
    """No binding matched the event."""


@dataclass(frozen=True)
class Binding(Generic[E, R]):
    """One receiver a source may hand an event to.

    ``authorize`` returns a refusal reason, or ``""`` / ``None`` to admit.
    """

    name: str
    matches: Callable[[E], bool]
    handler: Callable[[E], Awaitable[R]]
    authorize: Callable[[E], str | None] | None = None


@dataclass
class Attempt:
    """One dispatch: the stages it reached (monotonic seconds) and how it ended."""

    source: str
    event_id: str
    trigger: str
    stages: dict[str, float] = field(default_factory=dict)
    binding: str = ""
    outcome: str = ""
    detail: str = ""


@dataclass
class ShadowStats:
    """What a source's shadow has seen since its router was built."""

    resolved: int = 0
    mismatches: int = 0
    errors: int = 0
    total_ns: int = 0
    max_ns: int = 0


@dataclass(frozen=True)
class ShadowReading:
    """What :meth:`EventRouter.shadow_resolve` would have picked: a binding name,
    ``""`` for no match, or ``None`` when resolving raised."""

    event_id: str
    picked: str | None


class EventRouter(Generic[E, R]):
    """Ordered bindings of one source. See the module docstring."""

    def __init__(
        self,
        source: str,
        bindings: Sequence[Binding[E, R]],
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        names = [b.name for b in bindings]
        if len(set(names)) != len(names):
            raise ValueError(f"duplicate binding names for {source}: {names}")
        self.source = source
        self._bindings: tuple[Binding[E, R], ...] = tuple(bindings)
        self._clock = clock
        self._attempts: deque[Attempt] = deque(maxlen=ATTEMPT_HISTORY)
        self.shadow_stats = ShadowStats()

    @property
    def bindings(self) -> tuple[Binding[E, R], ...]:
        return self._bindings

    def resolve(self, event: E) -> Binding[E, R] | None:
        """The first binding whose ``matches`` holds; runs no handler."""
        for binding in self._bindings:
            if binding.matches(event):
                return binding
        return None

    def attempts(self) -> list[Attempt]:
        """The recorded attempts, oldest first."""
        return list(self._attempts)

    async def dispatch(self, event: E, *, event_id: str = "", trigger: str = "") -> R:
        """Await the first matching binding's handler and return what it returns.

        Raises :class:`NoRoute` when nothing matches and :class:`RouteRefused` when
        the selected binding refuses; a handler's own exception or cancellation
        propagates unchanged.
        """
        attempt = Attempt(source=self.source, event_id=event_id, trigger=trigger)
        self._attempts.append(attempt)
        self._stage(attempt, "triggered")
        try:
            binding = self.resolve(event)
        except BaseException as exc:
            self._end(attempt, OUTCOME_FAILED, type(exc).__name__)
            raise
        if binding is None:
            self._end(attempt, OUTCOME_UNROUTED)
            raise NoRoute(f"{self.source}: no binding matched {event_id or 'the event'}")
        attempt.binding = binding.name
        self._stage(attempt, "routed")
        if binding.authorize is not None:
            try:
                reason = binding.authorize(event)
            except BaseException as exc:
                self._end(attempt, OUTCOME_FAILED, type(exc).__name__)
                raise
            if reason:
                self._end(attempt, OUTCOME_REFUSED, reason)
                raise RouteRefused(binding.name, reason)
        # shortcut: an in-process handler accepts by being called; a handler moved
        # out of process must report its own acceptance before this stage means more.
        self._stage(attempt, "accepted")
        try:
            result = await binding.handler(event)
        except asyncio.CancelledError:
            self._end(attempt, OUTCOME_CANCELLED)
            raise
        except BaseException as exc:
            self._end(attempt, OUTCOME_FAILED, type(exc).__name__)
            raise
        self._stage(attempt, "completed")
        self._end(attempt, OUTCOME_COMPLETED)
        return result

    def shadow_resolve(self, event: E, *, event_id: str = "") -> ShadowReading:
        """Which binding :meth:`dispatch` would pick. Never raises; timed."""
        start = time.perf_counter_ns()
        try:
            binding = self.resolve(event)
            picked: str | None = binding.name if binding is not None else ""
        except Exception:
            picked = None
            self.shadow_stats.errors += 1
            logger.warning("%s router: shadow resolve raised", self.source, exc_info=True)
        finally:
            spent = time.perf_counter_ns() - start
            self.shadow_stats.total_ns += spent
            self.shadow_stats.max_ns = max(self.shadow_stats.max_ns, spent)
        self.shadow_stats.resolved += 1
        return ShadowReading(event_id=event_id, picked=picked)

    def shadow_settle(self, reading: ShadowReading, taken: str) -> bool:
        """Compare *reading* with the branch the source's own path *taken*.

        Returns whether they agree. Never raises. A reading whose resolve raised
        is already counted as an error, not again as a mismatch.
        """
        try:
            if reading.picked is None:
                return False
            if reading.picked == taken:
                return True
            self.shadow_stats.mismatches += 1
            logger.warning(
                "%s router: shadow mismatch for %s: router %r, path %r",
                self.source,
                reading.event_id or "an event",
                reading.picked,
                taken,
            )
            return False
        except Exception:
            logger.debug("%s router: shadow settle failed", self.source, exc_info=True)
            return False

    def _stage(self, attempt: Attempt, stage: str) -> None:
        attempt.stages[stage] = self._clock()

    def _end(self, attempt: Attempt, outcome: str, detail: str = "") -> None:
        attempt.outcome = outcome
        attempt.detail = detail
        logger.debug(
            "%s router: %s %s via %s -> %s %s",
            self.source,
            attempt.trigger or "event",
            attempt.event_id,
            attempt.binding or "-",
            outcome,
            detail,
        )
