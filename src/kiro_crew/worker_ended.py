"""A person stopped or closed a conductor's worker: the ledger reads it at once.

A worker that is not running reads as at work until the quiet window ends
(``work_ledger.is_stale``), because a silent worker may only be between turns. A
person's Stop or close leaves no such doubt, so it is noted here (:func:`note`) and the
window is skipped (:func:`by_person`). Its conductor is told
(``undelivered_call_watch.tell_person_ended``), and the stall wake says who ended the
work, since a conductor that reads only "idle" would start the stopped work again.

The note ends when the worker's next turn starts (:func:`forget`). In memory: after a gateway restart
the window decides again. A stop or close by an agent, an app or the idle sweep is not
noted, and neither is a session that is nobody's worker.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final
from uuid import uuid4

from kiro_crew.session_ledger_layout import ledger_key

STOPPED: Final = "stopped"
CLOSED: Final = "closed"

#: Said in the wake itself, so the conductor reads it when it acts on the stall.
ASK_FIRST: Final = "(ask that person before you send this work again)"

#: Notes kept, the oldest dropped first: a worker whose item closed leaves its own behind.
_MAX_NOTES = 512


@dataclass(eq=False)
class Ended:
    """How a person ended a worker's run."""

    how: str
    #: Tells this Stop from the next. Not a time: two can fall in one clock tick.
    event_id: str
    #: The item it worked on, once read: a later item of the same worker is not this one.
    item_id: str = ""

    @property
    def field(self) -> str:
        """``stopped_by=person`` or ``closed_by=person``, as the wake spells it."""
        return f"{self.how}_by=person"


_ended: dict[str, Ended] = {}


def note(worker_key: str, how: str) -> Ended:
    """Note that a person ended *worker_key*'s run. ON THE LOOP, before the stop awaits."""
    key = ledger_key(worker_key)
    _ended.pop(key, None)
    while len(_ended) >= _MAX_NOTES:
        del _ended[next(iter(_ended))]
    ended = _ended[key] = Ended(how, uuid4().hex)
    return ended


def forget(worker_key: str, ended: Ended | None = None) -> None:
    """Drop *worker_key*'s note, or only *ended* when given: a newer one stays."""
    key = ledger_key(worker_key)
    if ended is None or _ended.get(key) is ended:
        _ended.pop(key, None)


def by_person(item: Any) -> Ended | None:
    """The person's Stop or close *item*'s worker has not run since, or ``None``."""
    if item.worker_instance_id or not item.worker_session_key:
        return None  # A peer's session key names nothing here.
    ended = current(item.worker_session_key)
    return ended if ended is not None and ended.item_id in ("", item.item_id) else None


def current(worker_key: str) -> Ended | None:
    """*worker_key*'s note while it stands."""
    return _ended.get(ledger_key(worker_key))
