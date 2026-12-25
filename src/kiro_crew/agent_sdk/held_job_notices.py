"""The job-end notices KAS holds for a session's running turn, until the turn reads them.

A job that ends while its session is mid-turn is not told at once. KAS writes the
notice's row (``_meta.kiro.notification`` with ``bufferOnly``) and the running turn
reads it at its next model call, which KAS reports with a ``steering_injected`` frame
naming the notice. A `wait` call holds the turn between two model calls, so a notice
that arrives during one stays unread until the sleep is over. The keepalive route reads
this record to end such a sleep (``end_wait_reason: job_end``,
``dashboard/handlers/sessions_parts/live_turn.py``).

``acp.kas_background_jobs.observe_frame`` writes it from the session's frames. Keyed by
ACP session id. Thread-safe.

It keeps as many sessions, and as many notices for one session, as the job store keeps
sessions and jobs (``background_tasks.MAX_SESSIONS``, ``MAX_TASKS_PER_SESSION``), and
only ids the job store would keep (``background_tasks.plain_id``). A notice past a bound
is dropped, counted and logged, and the sleep it would have ended runs to its own end.
"""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict

from kiro_crew.agent_sdk.background_tasks import MAX_SESSIONS, MAX_TASKS_PER_SESSION, plain_id

logger = logging.getLogger(__name__)

#: Most sessions kept; past it the one written longest ago is dropped.
SESSIONS_MAX = MAX_SESSIONS
#: Most notices kept for one session; past it the oldest is dropped.
NOTICES_MAX = MAX_TASKS_PER_SESSION

_LOCK = threading.Lock()
#: ACP session id -> id of a notice its turn has not read -> the ``wait_id`` of the sleep
#: it ended, ``""`` while it ended none.
_HELD: OrderedDict[str, OrderedDict[str, str]] = OrderedDict()
#: Notices dropped since the gateway started, by cause: ``session`` (its session's
#: record went past :data:`SESSIONS_MAX`), ``notice`` (past :data:`NOTICES_MAX`) and
#: ``id`` (an id the job store would not keep).
_DROPPED: dict[str, int] = {"session": 0, "notice": 0, "id": 0}


def _count_drop(cause: str, notices: int) -> tuple[str, int] | None:
    """Count *notices* dropped for *cause*; the total to log when it passed a power of two.

    Called under :data:`_LOCK`. The first drop of a cause is logged, and then each time
    its total doubles, so a run of drops is said out loud without one line per drop.
    """
    before = _DROPPED[cause]
    after = before + notices
    _DROPPED[cause] = after
    return (cause, after) if after.bit_length() > before.bit_length() else None


def note_held(session_id: str, notice_id: object) -> None:
    """KAS holds the job-end notice *notice_id* for *session_id*'s running turn.

    An id the job store would not keep (missing, not a string, too long or not
    printable) is not kept either, and is counted.
    """
    said: list[tuple[str, int] | None] = []
    with _LOCK:
        session, notice = plain_id(session_id), plain_id(notice_id)
        if session is None or notice is None:
            said.append(_count_drop("id", 1))
        else:
            notices = _HELD.pop(session, None) or OrderedDict()
            notices.setdefault(notice, "")
            while len(notices) > NOTICES_MAX:
                notices.popitem(last=False)
                said.append(_count_drop("notice", 1))
            _HELD[session] = notices
            while len(_HELD) > SESSIONS_MAX:
                said.append(_count_drop("session", len(_HELD.popitem(last=False)[1])))
    for cause, total in filter(None, said):
        logger.warning(
            "Dropped held job notices past a bound (cause: %s), %d so far: a wait one of "
            "them would have ended runs to its own end",
            cause,
            total,
        )


def note_read(session_id: str, notice_id: str) -> None:
    """*session_id*'s turn read the notice *notice_id*."""
    with _LOCK:
        notices = _HELD.get(session_id)
        if notices is None:
            return
        notices.pop(notice_id, None)
        if not notices:
            del _HELD[session_id]


def note_turn_boundary(session_id: str) -> None:
    """*session_id*'s turn ended or a new one started: a notice no turn read is KAS's.

    A new turn drops it too, since KAS can exit before a turn's end frame and the session
    can come back under the same id: its next turn's sleep is not for that notice.
    """
    with _LOCK:
        _HELD.pop(session_id, None)


def take_for_wait(session_id: str, wait_id: str) -> bool:
    """Whether the sleep *wait_id* ends for a notice held for *session_id*; each ends one.

    A notice that ended no sleep yet ends this one, and every such notice is marked as
    this sleep's, so a `wait` the model calls before its next model call sleeps until
    another job ends. The sleep a notice ended is told again when it asks again: the
    reply that ended it did not reach it.
    """
    if not wait_id:
        return False
    with _LOCK:
        notices = _HELD.get(session_id)
        if not notices:
            return False
        if wait_id in notices.values():
            return True
        if all(notices.values()):
            return False
        for notice_id, ended in notices.items():
            if not ended:
                notices[notice_id] = wait_id
        return True


__all__ = [
    "NOTICES_MAX",
    "SESSIONS_MAX",
    "note_held",
    "note_read",
    "note_turn_boundary",
    "take_for_wait",
]
