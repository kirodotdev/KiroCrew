"""The narrow interfaces the core is built from (dependency inversion).

The router, registry, scheduler adapters and watch controller depend on these
protocols only. The gateway wires real implementations in at boot; tests wire
fakes. Nothing here imports a service, the gateway, the dashboard or a Bot.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from kiro_crew.event_core.envelope import Event
from kiro_crew.event_core.outcome import Outcome

if TYPE_CHECKING:
    from kiro_crew.event_core.registry import Binding


@runtime_checkable
class LoopDrivesQuery(Protocol):
    """Whether an active watch will bring *session_key* back to work by itself.

    The runtime asks this before starting an unattended turn; the watch
    controller answers it. Neither imports the other.
    """

    def drives(self, session_key: str) -> bool: ...


@runtime_checkable
class RuntimePort(Protocol):
    """What a handler may ask of the runtime: nothing more."""

    def loop_drives(self, session_key: str) -> bool: ...

    def admission_open(self) -> bool: ...

    def now(self) -> float: ...


@runtime_checkable
class Handler(Protocol):
    """One receiver. ``handle`` returns an :class:`Outcome`; cancellation propagates."""

    name: str

    async def handle(self, event: Event, runtime: RuntimePort) -> Outcome: ...


@runtime_checkable
class OutcomeRecorder(Protocol):
    """Where attempt records go (memory, log, later a ledger)."""

    def record(self, attempt: object) -> None: ...


@runtime_checkable
class DueSink(Protocol):
    """What a scheduler hands each due occurrence to."""

    def __call__(self, event: Event) -> None: ...


@runtime_checkable
class BusyPolicy(Protocol):
    """What a scheduled wake does when its target is busy (a strategy).

    ``next_due(due, now, interval)`` answers when to try again: the next
    occurrence (skip) or soon, keeping the deadline (defer).
    """

    @property
    def name(self) -> str: ...

    def next_due(self, due: float, now: float, interval: float) -> float: ...


@runtime_checkable
class DispatchPolicy(Protocol):
    """Which of an event's matching bindings run, and what the dispatch answers (a strategy).

    ``dispatch(matches, run)`` gets the matching bindings in registry order, lazily
    (a predicate is asked only when the policy takes the next match; there is at
    least one), and ``run(binding)``, which awaits that binding's handler, records
    it on the attempt and returns its :class:`Outcome` (a raising handler comes
    back as ``Outcome.failed``; cancellation propagates). It returns the
    dispatch's :class:`Outcome`.

    First match (``policies.FirstMatch``) is the current default policy, not a
    system constraint: a fan-out policy that runs every match can be added later
    with no change to this interface or the router.
    """

    async def dispatch(
        self,
        matches: Iterator[Binding],
        run: Callable[[Binding], Awaitable[Outcome]],
    ) -> Outcome: ...
