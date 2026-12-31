"""The clock the idle sweep reads for one session, and the summary it writes.

``session_cleanup`` imports :func:`last_activity` under its old name, so callers
and tests keep using ``kiro_crew.session_cleanup._last_activity``.
"""

from __future__ import annotations

import contextlib
import contextvars
import logging
from typing import Any, Iterator, Protocol

from kiro_crew.metrics.usage_attrs import TRIGGER_USER, current_trigger

_RELEASE_ENDS_NO_TURN: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "kirocrew_release_ends_no_turn", default=False
)


class _IdleClockEntry(Protocol):
    last_used: float
    provider: Any


def last_activity(session: _IdleClockEntry, timeout_secs: int) -> float:
    """Backend frames grant at most one extra idle window.

    Passive traffic is not proof of finite work. Capping its contribution keeps
    a looping backend from retaining an unlocked session indefinitely.
    """
    at = getattr(getattr(session, "provider", None), "session_activity_at", None)
    if isinstance(at, (int, float)) and not isinstance(at, bool):
        return max(session.last_used, min(at, session.last_used + timeout_secs))
    return session.last_used


def turn_was_automated() -> bool:
    """Whether the turn running in this context declared a starter that is not a person.

    The turn entry points declare their trigger (``metrics.usage_attrs``); a
    person's send is ``user``. A context that declared none is not judged
    automated, so a session it releases keeps the ordinary idle timeout.
    """
    trigger = current_trigger()
    return trigger is not None and trigger != TRIGGER_USER


@contextlib.contextmanager
def releasing_without_a_turn() -> Iterator[None]:
    """Mark the next release made inside this block as ending no turn.

    Such a release (the eager start's release of a session it found already
    created) leaves ``last_turn_automated`` as the last turn set it, whatever
    trigger its context inherited.
    """
    token = _RELEASE_ENDS_NO_TURN.set(True)
    try:
        yield
    finally:
        _RELEASE_ENDS_NO_TURN.reset(token)


def release_ends_a_turn() -> bool:
    """False for the first release inside :func:`releasing_without_a_turn`.

    The read clears the flag, so the opt-out covers that one release only: the
    observers and queue drains it schedules copy the context after this, and the
    turns they run stamp the mark as usual.
    """
    if not _RELEASE_ENDS_NO_TURN.get():
        return True
    _RELEASE_ENDS_NO_TURN.set(False)
    return False


def idle_limit(session: object, timeout_secs: int, automated_timeout_secs: int) -> int:
    """The idle timeout the sweep applies to *session*.

    ``session.automated_idle_timeout_secs`` applies only to a session whose last
    turn was automated, and only when it is shorter than ``timeout_secs``: it
    never lengthens a hold. 0 turns it off.

    A session an explicit ``/new`` superseded and no turn has used since
    (``_Session.superseded_at``) gets no idle grace: its chat moved on. One left for a
    new desktop agent chat gets ``superseded_grace_secs`` at most.
    """
    limit = timeout_secs
    if getattr(session, "last_turn_automated", False) is True:
        if isinstance(automated_timeout_secs, int) and 0 < automated_timeout_secs < timeout_secs:
            limit = automated_timeout_secs
    superseded_at = getattr(session, "superseded_at", None)
    if isinstance(superseded_at, float) and superseded_at >= getattr(session, "last_used", 0.0):
        return min(limit, getattr(session, "superseded_grace_secs", 0))
    return limit


_NAMED_KEPT = 10  # keys the summary names; each kept one also has its own INFO line


class SweepTally:
    """What one idle sweep did to its candidates, for its one summary line.

    The sweep walks its candidates through :meth:`walk`, so a candidate counts as
    judged only once the loop moves past it, and a raise or a cancel leaves the key
    it was on as in flight, never as kept.
    """

    def __init__(self) -> None:
        self._candidates: list[tuple[str, bool, Any]] = []
        self._checked = 0
        self.judged: list[str] = []
        self.ended: list[str] = []  # the candidates whose reset succeeded
        self.in_flight: str | None = None

    def walk(
        self, candidates: list[tuple[str, bool, Any]], checked: int
    ) -> Iterator[tuple[str, bool, Any]]:
        self._candidates, self._checked = candidates, checked
        for candidate in self._candidates:
            self.in_flight = candidate[0]
            yield candidate
            self.judged.append(candidate[0])
            self.in_flight = None

    def log(self, logger: logging.Logger) -> None:
        """Written after the guards ran: only the resets that succeeded count as expired.

        WARNING when one ended or the sweep stopped part way, INFO when a guard kept
        every candidate it judged, DEBUG with the plain line when none was found.
        """
        checked = self._checked
        if not self._candidates:
            if checked:
                logger.debug("Idle sweep: %d checked, 0 expired", checked)
            return
        gone = set(self.ended)
        kept = [key for key in self.judged if key not in gone]
        line = "Idle sweep: %d checked, %d expired"
        args: list[object] = [checked, len(self.ended)]
        if kept:
            more = ", ..." if len(kept) > _NAMED_KEPT else ""
            line += ", %d kept running (%s%s)"
            args += [len(kept), ", ".join(kept[:_NAMED_KEPT]), more]
        if self.in_flight is not None:
            line += ", stopped at %s with %d not reached"
            args += [self.in_flight, len(self._candidates) - len(self.judged) - 1]
        level = logging.INFO if not self.ended and self.in_flight is None else logging.WARNING
        logger.log(level, line, *args)
