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


#: Idle seconds after which a person's or an app's session leaves its process: the
#: default idle timeout, so with that default such a session never leaves early.
PERSON_HIBERNATE_AFTER_SECS = 3600

#: Idle seconds after which a kept sub-agent's session leaves a process of its own. Its
#: conversation stays on disk and the next message loads it back through
#: ``session/load`` (measured: 0.04-0.05 s in the same process, 0.4 s in a new
#: one, plus the engine's start), so it holds no engine memory and no MCP servers.
#: One whose last turn declared automation leaves sooner
#: (:data:`AUTOMATED_HIBERNATE_AFTER_SECS`).
HIBERNATE_AFTER_SECS = 300

#: Idle seconds after a turn no person sent before its session leaves: short, but
#: not zero, because the clock counts backend frames only up to one window past
#: the last turn, and at zero a session whose engine still works after the turn (a
#: background shell, a KAS workflow) would be closed on the next sweep mid-work.
AUTOMATED_HIBERNATE_AFTER_SECS = 60

#: Idle seconds after which a background session on a SHARED process leaves it. There an
#: idle session holds about 4-16 MB of the engine and no MCP process of its own, while
#: leaving costs a ``session/close`` on the busy node thread (62 of them timed out
#: at 5 s in a 512-chat run) and coming back a ``session/load`` through the start
#: queues. The same window as kiro-cli's own idle session timeout.
SHARED_HIBERNATE_AFTER_SECS = 1800


def turn_waiting(owner: object, key: str) -> bool:
    """Whether *owner* names *key* as a session a turn was admitted onto but has not yet taken."""
    probe = getattr(owner, "turn_waiting", None)
    return callable(probe) and probe(key) is True


def hibernate_limit(session: object, limit: int, *, key: str = "") -> int:
    """The idle seconds after which the sweep ends *session*'s resident copy.

    Never longer than *limit* (the idle timeout already in force), and shorter only for
    a session of a harness in ``ACP_BACKENDS_IDLE_HIBERNATION``. Whether the session can
    be brought back is the caller's question (``session_hibernate.limit_for``). With the
    runtime fabric off no session hibernates: every one keeps *limit*.

    A session is background when its last turn declared a starter that is not a person,
    or when it is a sub-agent's (*key*), whose runs declare none. An app's own session is
    not, whoever started its last turn: the app is its user. The gateway's own ``_bg``
    keeps *limit*: it is no chat, so it has no expiry to defer and no return to announce.
    """
    from kiro_crew.edition_locks import runtime_fabric_on
    from kiro_crew.session_parts.policy import BACKGROUND_KEY

    if limit <= 0 or not runtime_fabric_on() or key == BACKGROUND_KEY:
        return limit
    provider = getattr(session, "provider", None)
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_IDLE_HIBERNATION

    client = getattr(provider, "_client", None)
    if getattr(client, "backend", None) not in ACP_BACKENDS_IDLE_HIBERNATION:
        return limit
    subagent = key.startswith("subagent:")
    app = getattr(provider, "owning_app", "")
    app_owned = isinstance(app, str) and bool(app) and not subagent
    automated = getattr(session, "last_turn_automated", False) is True and not app_owned
    if not automated and not subagent:
        return min(limit, PERSON_HIBERNATE_AFTER_SECS)
    if getattr(client, "_shared_runtime", False) is True:
        return min(limit, SHARED_HIBERNATE_AFTER_SECS)
    after = AUTOMATED_HIBERNATE_AFTER_SECS if automated else HIBERNATE_AFTER_SECS
    return min(limit, after)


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
