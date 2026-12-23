"""Outcome recorders: where attempt records go (``ports.OutcomeRecorder``)."""

from __future__ import annotations

import logging
from collections import deque
from collections.abc import Iterable
from typing import Any

logger = logging.getLogger(__name__)

#: Attempts a :class:`MemoryRecorder` keeps, newest last.
ATTEMPT_HISTORY = 64


class MemoryRecorder:
    """A bounded in-memory ring of attempts (no store)."""

    def __init__(self, maxlen: int = ATTEMPT_HISTORY) -> None:
        self._attempts: deque[Any] = deque(maxlen=maxlen)

    def record(self, attempt: Any) -> None:
        self._attempts.append(attempt)

    def attempts(self) -> list[Any]:
        return list(self._attempts)


class LogRecorder:
    """Each attempt as one info log line.

    Only a dispatch writes one, and only ``routing.core`` on dispatches, so a
    gateway with the core off logs nothing new.
    """

    def record(self, attempt: Any) -> None:
        logger.info(
            "%s router: %s %s (%s) via %s -> %s %s",
            getattr(attempt, "source", "?"),
            getattr(attempt, "trigger", "") or "event",
            getattr(attempt, "event_id", ""),
            getattr(attempt, "resource_id", "") or "-",
            getattr(attempt, "binding", "") or "-",
            getattr(attempt, "outcome", ""),
            getattr(attempt, "detail", ""),
        )


class FanoutRecorder:
    """Every attempt to each of *recorders*; one failing recorder never stops the rest."""

    def __init__(self, recorders: Iterable[Any]) -> None:
        self._recorders = tuple(recorders)

    def record(self, attempt: Any) -> None:
        for recorder in self._recorders:
            try:
                recorder.record(attempt)
            except Exception:
                logger.debug("outcome recorder %r failed", recorder, exc_info=True)
