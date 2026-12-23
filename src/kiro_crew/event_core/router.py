"""The Event Router: resolve an event to its bindings and await their handlers.

The router owns no source and no handler. It is built at boot with a source's
:class:`~kiro_crew.event_core.registry.BindingRegistry`, the recorder to write attempts to,
the runtime port handlers receive, and a dispatch policy (``ports.DispatchPolicy``).

:meth:`EventRouter.dispatch` hands the policy the matching bindings, in order, and
a ``run`` that awaits one binding's ``handler.handle(event, runtime)`` in the
caller's own task; the policy's :class:`Outcome` is the dispatch's. The default
policy, :class:`~kiro_crew.event_core.policies.FirstMatch`, runs the first match
only, and a refusal (no binding, or the handler's own) ends the attempt: no later
binding is tried, because a later one could run the work under another account.
First match is the current default policy, not a system constraint: a fan-out
policy (one event, many handlers) can be added later with no interface change.
Cancellation propagates unchanged, so the caller keeps owning it.

Each dispatch records one :class:`Attempt` with the outcome stages it reached:
``triggered``, ``routed`` (a binding was selected), ``accepted`` (its handler
took the event) and ``completed`` (the dispatch's outcome is accepted). The
attempt carries a bounded copy of the event and resource ids
(:func:`diagnostic_id`); the event handed to the handler is the event itself.

:meth:`EventRouter.shadow_resolve` and :meth:`EventRouter.shadow_settle` are the
shadow mode: the source's own path acts, the router only says which binding it
would have picked. The reading is the first match whatever the policy (today's
sources take one branch per event). Neither raises and both are timed.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

from kiro_crew.event_core.envelope import Event
from kiro_crew.event_core.outcome import Outcome
from kiro_crew.event_core.policies import FirstMatch
from kiro_crew.event_core.ports import DispatchPolicy, OutcomeRecorder, RuntimePort
from kiro_crew.event_core.recorder import FanoutRecorder, LogRecorder, MemoryRecorder
from kiro_crew.event_core.registry import Binding, BindingRegistry

logger = logging.getLogger(__name__)

#: The outcome stages one attempt can reach, in order.
STAGES: tuple[str, ...] = ("triggered", "routed", "accepted", "completed")

OUTCOME_COMPLETED = "completed"
OUTCOME_FAILED = "failed"
OUTCOME_CANCELLED = "cancelled"
OUTCOME_REFUSED = "refused"
OUTCOME_UNROUTED = "unrouted"

#: ``Outcome.reason`` when no binding matched.
NO_ROUTE = "no_route"

#: The longest id an attempt or shadow reading keeps; a server may send any length.
DIAGNOSTIC_ID_MAX = 200


def _escaped(value: str) -> str:
    """*value* with every non-printable character (control characters, line and
    paragraph separators, format characters) written as its ``\\x``/``\\u`` escape,
    so a server-chosen id cannot start a new log line or hide text."""
    if value.isprintable():
        return value
    return "".join(
        ch if ch.isprintable() else ch.encode("unicode_escape").decode("ascii") for ch in value
    )


def diagnostic_id(value: str) -> str:
    """*value* escaped (:func:`_escaped`) and cut at :data:`DIAGNOSTIC_ID_MAX`
    characters for records and logs.

    A longer id keeps its first :data:`DIAGNOSTIC_ID_MAX` characters followed by
    ``...(+N)``, N the characters cut.
    Only the diagnostic copy is changed; the event keeps its id for delivery and dedup.
    """
    value = _escaped(str(value))
    if len(value) <= DIAGNOSTIC_ID_MAX:
        return value
    return f"{value[:DIAGNOSTIC_ID_MAX]}...(+{len(value) - DIAGNOSTIC_ID_MAX})"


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
    resource_id: str = ""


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
    """What :meth:`EventRouter.dispatch` would have done: the binding it would pick
    (a name, ``""`` for none, ``None`` when resolving raised)."""

    event_id: str
    picked: str | None


class NullRuntime:
    """A runtime port that reports no loop, open admission and wall time."""

    def loop_drives(self, session_key: str) -> bool:
        return False

    def admission_open(self) -> bool:
        return True

    def now(self) -> float:
        return time.time()


class EventRouter:
    """One source's router. See the module docstring."""

    def __init__(
        self,
        registry: BindingRegistry,
        *,
        recorder: OutcomeRecorder | None = None,
        runtime: RuntimePort | None = None,
        clock: Callable[[], float] = time.monotonic,
        policy: DispatchPolicy | None = None,
    ) -> None:
        self.registry = registry
        self.source = registry.source
        self.memory = MemoryRecorder()
        self._recorder: OutcomeRecorder = FanoutRecorder(
            [self.memory, LogRecorder()] + ([recorder] if recorder is not None else [])
        )
        self._runtime: RuntimePort = runtime if runtime is not None else NullRuntime()
        self._clock = clock
        self._policy: DispatchPolicy = policy if policy is not None else FirstMatch()
        self.shadow_stats = ShadowStats()

    def resolve(self, event: Event) -> Binding | None:
        """The first matching binding (what :meth:`dispatch` runs under
        ``FirstMatch``); runs nothing."""
        return self.registry.resolve(event)

    def attempts(self) -> list[Attempt]:
        """The attempts this router kept in memory, oldest first."""
        return self.memory.attempts()

    async def dispatch(self, event: Event, *, trigger: str = "") -> Outcome:
        """Route *event* through the policy and return its :class:`Outcome`."""
        attempt = Attempt(
            source=self.source,
            event_id=diagnostic_id(event.id),
            trigger=trigger,
            resource_id=diagnostic_id(event.resource_id),
        )
        self._stage(attempt, "triggered")
        try:
            first = self.registry.resolve(event)
        except Exception as exc:
            return self._end(attempt, OUTCOME_FAILED, Outcome.failed(exc))
        if first is None:
            return self._end(attempt, OUTCOME_UNROUTED, Outcome.refused(NO_ROUTE))

        async def run(binding: Binding) -> Outcome:
            attempt.binding = (
                f"{attempt.binding},{binding.name}" if attempt.binding else binding.name
            )
            attempt.stages.setdefault("routed", self._clock())
            # shortcut: an in-process handler accepts by being called; a handler moved
            # out of process must report its own acceptance before this stage means more.
            attempt.stages.setdefault("accepted", self._clock())
            try:
                return await binding.handler.handle(event, self._runtime)
            except Exception as exc:
                # A handler should return Outcome.failed; one that raises is wrapped.
                return Outcome.failed(exc)

        try:
            matches = itertools.chain((first,), self._after(event, first))
            outcome = await self._policy.dispatch(matches, run)
        except asyncio.CancelledError:
            self._end(attempt, OUTCOME_CANCELLED, None)
            raise
        except Exception as exc:
            # A predicate asked past the first match, or the policy itself, raised.
            outcome = Outcome.failed(exc)
        if outcome.is_accepted:
            self._stage(attempt, "completed")
            return self._end(attempt, OUTCOME_COMPLETED, outcome)
        if outcome.is_refused:
            return self._end(attempt, OUTCOME_REFUSED, outcome)
        return self._end(attempt, OUTCOME_FAILED, outcome)

    def _after(self, event: Event, first: Binding) -> Iterator[Binding]:
        """The matches after *first*, read only when a policy asks past it."""
        rest = self.registry.iter_matching(event)
        for binding in rest:
            if binding is first:
                break
        yield from rest

    def shadow_resolve(self, event: Event) -> ShadowReading:
        """What :meth:`dispatch` would do with *event*, short of running a handler.

        Never raises; timed in ``shadow_stats``.
        """
        start = time.perf_counter_ns()
        picked: str | None
        try:
            binding = self.registry.resolve(event)
            picked = binding.name if binding is not None else ""
        except Exception:
            picked = None
            self.shadow_stats.errors += 1
            logger.warning("%s router: shadow resolve raised", self.source, exc_info=True)
        finally:
            spent = time.perf_counter_ns() - start
            self.shadow_stats.total_ns += spent
            self.shadow_stats.max_ns = max(self.shadow_stats.max_ns, spent)
        self.shadow_stats.resolved += 1
        return ShadowReading(event_id=diagnostic_id(event.id), picked=picked)

    def shadow_settle(self, reading: ShadowReading, taken: str) -> bool:
        """Whether *reading* agrees with the branch the source's own path *taken*.

        Never raises. A reading whose resolve raised is counted once, as an error.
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

    def _end(self, attempt: Attempt, outcome: str, result: Outcome | None) -> Outcome:
        attempt.outcome = outcome
        if result is not None and result.reason:
            # A reason can quote a server's text (an exception's message): the
            # record keeps the same escaped, bounded copy as the ids.
            attempt.detail = diagnostic_id(result.reason)
        self._recorder.record(attempt)
        return result  # type: ignore[return-value]
