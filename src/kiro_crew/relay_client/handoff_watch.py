"""Notice a host connection that stays up while the Crew's own web server does not answer.

A failed hand-off ends only its own stream, so a Crew whose loopback listener has
gone away keeps its relay connection, keeps renewing its host token and answers
every viewer request with ``crew_unreachable``, for as long as the connection
lasts. :class:`HandoffWatch` counts consecutive hand-offs that failed on this
side of the loopback hop, and once there are :data:`HANDOFF_FAILURE_THRESHOLD`
of them checks the listener itself. A listener that does not answer ends the
connection, so the client's reconnect path registers the Crew again and binds the
hand-off afresh; one that answers resets the count.

A refused access token is not counted: it is about the viewer, and the Crew's web
server is fine.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Awaitable, Callable, Optional

from kiro_crew.relay_client.ingress import (
    IngressForbidden,
    IngressUnavailable,
    IngressUnreachable,
)

logger = logging.getLogger(__name__)

#: Consecutive local hand-off failures on one connection before the listener is checked.
HANDOFF_FAILURE_THRESHOLD = 10
#: The shortest gap between two checks of the listener on one connection.
HANDOFF_PROBE_INTERVAL_SECONDS = 30.0
#: How long one check waits for the listener to accept a connection.
HANDOFF_PROBE_TIMEOUT_SECONDS = 3.0

#: Returns why the hand-off cannot work, or ``None`` when the listener answered.
Probe = Callable[[], Awaitable[Optional[str]]]
#: Ends the host connection, given why.
OnDead = Callable[[str], Awaitable[None]]


class HandoffWatch:
    """Count one host connection's failed hand-offs and act on a run of them."""

    def __init__(
        self,
        *,
        probe: Probe,
        on_dead: OnDead,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._probe = probe
        self._on_dead = on_dead
        self._monotonic = monotonic
        #: Consecutive hand-offs that failed on this side since the last success.
        self.failures = 0
        self._last_probe: Optional[float] = None
        self._task: Optional[asyncio.Task[None]] = None

    def record(self, exc: Optional[BaseException]) -> None:
        """Note one hand-off: ``None`` when the web server answered, else why it failed."""
        if exc is None:
            self.failures = 0
            return
        if isinstance(exc, IngressForbidden) or not isinstance(
            exc, (IngressUnreachable, IngressUnavailable)
        ):
            return
        self.failures += 1
        if self.failures < HANDOFF_FAILURE_THRESHOLD:
            return
        if self._task is not None and not self._task.done():
            return
        now = self._monotonic()
        if self._last_probe is not None and now - self._last_probe < HANDOFF_PROBE_INTERVAL_SECONDS:
            return
        self._last_probe = now
        self._task = asyncio.create_task(self._check(), name="relay-handoff-probe")

    async def _check(self) -> None:
        failures = self.failures
        try:
            reason = await self._probe()
        except Exception:
            logger.warning("the relay hand-off check failed", exc_info=True)
            return
        if reason is None:
            logger.info(
                "relay hand-off failed %d times in a row, but the Crew's web server "
                "answered a check; counting again",
                failures,
            )
            self.failures = 0
            return
        logger.warning(
            "relay hand-off failed %d times in a row and %s; "
            "closing the relay connection so it registers again",
            failures,
            reason,
        )
        await self._on_dead(reason)

    def cancel(self) -> None:
        """Stop a check still in flight: the connection is ending."""
        if self._task is not None and not self._task.done():
            self._task.cancel()
