"""Adapt an existing service callable to the ``Handler`` protocol.

The old services stay as they are; each is wrapped once at boot so the router
sees only ``Handler``. The wrapped callable receives the event's payload value
named *arg* and its return value becomes ``Outcome.accepted``; an exception it
raises becomes ``Outcome.failed`` (the same object, so ``unwrap`` re-raises it).
Cancellation propagates.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from kiro_crew.event_core.envelope import Event
from kiro_crew.event_core.outcome import Outcome
from kiro_crew.event_core.ports import RuntimePort

#: ``Outcome.reason`` when an inbound handler held its event (it returned ``False``).
HELD = "held"


class CallableHandler:
    """A ``Handler`` over ``run(event.payload[arg])``.

    *false_refuses*: an inbound handler answers ``False`` when it held the event (no
    turn started; the source keeps its cursor and retries). That ``False`` becomes
    ``Outcome.refused(HELD)`` so the attempt is not recorded as completed.
    """

    def __init__(
        self,
        name: str,
        run: Callable[[Any], Awaitable[Any]],
        *,
        arg: str,
        false_refuses: bool = False,
    ) -> None:
        self.name = name
        self._run = run
        self._arg = arg
        self._false_refuses = false_refuses

    async def handle(self, event: Event, runtime: RuntimePort) -> Outcome:
        try:
            result = await self._run(event.payload[self._arg])
        except Exception as exc:
            return Outcome.failed(exc)
        if self._false_refuses and result is False:
            return Outcome.refused(HELD)
        return Outcome.accepted(result)
