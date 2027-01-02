"""Which of a session's job notices the next turn its engine starts will tell of.

KAS starts a turn of its own for a job's notice, and that turn's ``turn_start`` names no
reason. Its rows do: a notice's row says a turn follows, now or once the running turn has
ended. So a session keeps each notice from its row until something settles it, and any
other frame in between leaves it as it is. KAS sends state between a row and its turn (the
end of the turn that was running, its usage, the context size, the focus), and none of
that says the turn is not coming.

A notice is one of two kinds:

* **told**: KAS holds the session for this notice and starts its turn next. The row had no
  ``bufferOnly``, or KAS cleared the notice from its buffer after a turn that did not fail.
  The next ``turn_start`` settles it.
* **held**: KAS holds it for the running turn (``bufferOnly``, or Kiro Crew's note on a
  job it stops, ``dashboard.background_stop_notices``). A turn that reads it
  settles it, and a failed turn's end does too, since KAS starts no turn after one. When
  the turn ends any other way with the notice unread, KAS starts a turn for it.

So an engine-started turn is a job's wake when a told notice waits, or a held one waits and
the last turn ended without failing. With none, it is another turn of the engine's, such as
a Kiro Workflows step on the chat's session.

One per session, kept by ``agent_sdk.background_tasks`` (``_Session.pending``). It keeps no
text: ``agent_sdk.held_job_notices`` does that. Not thread-safe: event loop only.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass

logger = logging.getLogger(__name__)

#: Most notices, and most reads that came before their row, kept for one session
#: (``held_job_notices`` keeps as many). Past it a new one is dropped and counted: a turn
#: tells of every notice that waits, so it is still the job's wake, named after the oldest.
NOTICES_MAX = 100

#: Notices and reads dropped past :data:`NOTICES_MAX` since the gateway started.
_dropped = 0

_UNKNOWN, _RUNNING, _ENDED, _FAILED = "unknown", "running", "ended", "failed"


@dataclass
class PendingNotice:
    """One notice whose turn has not started."""

    #: The job it tells of; None when only its text names it (Kiro Crew's note on a stop).
    job_id: str | None
    #: It tells of no job's end: a check-in, or Kiro Crew's note on a job it stops.
    check_in: bool = False
    #: KAS holds it for the running turn.
    held: bool = False


class PendingWakes:
    """The notices of one session that a turn is still to tell of, oldest first."""

    def __init__(self) -> None:
        self._notices: dict[str, PendingNotice] = {}
        #: What the last turn read with no row seen for it: a read can come first.
        self._read: set[str] = set()
        self._turn = _UNKNOWN

    def add(self, key: str, notice: PendingNotice) -> bool:
        """A notice's row arrived; whether it is kept (:data:`NOTICES_MAX`). *key* is its id,
        or its job's when it has none."""
        if key in self._notices or len(self._notices) < NOTICES_MAX:
            self._notices[key] = notice
            return True
        _count_drop()
        return False

    def note_queued(self, notice_id: str) -> None:
        """KAS queued Kiro Crew's note *notice_id* on a job it stops, for the running turn.
        It queues one in an idle session too, and starts no turn for it there. A session
        whose first job this turn started has seen no ``turn_start``: its turn runs."""
        if self._turn in (_RUNNING, _UNKNOWN):
            self.add(notice_id, PendingNotice(None, check_in=True, held=True))

    @property
    def waiting(self) -> bool:
        """Whether a notice waits for a turn to tell of it."""
        return bool(self._notices)

    @property
    def last_turn_failed(self) -> bool | None:
        """Whether the last turn failed; None while one runs, or when none was seen."""
        return {_FAILED: True, _ENDED: False}.get(self._turn)

    def take_read(self, notice_id: str | None) -> bool:
        """Whether the last turn read *notice_id*, whose row comes only now. The read is
        settled by it, and makes room for another."""
        if notice_id not in self._read:
            return False
        self._read.discard(notice_id)
        return True

    def note_read(self, notice_id: str) -> None:
        """The running turn read *notice_id*."""
        if self._notices.pop(notice_id, None) is not None:
            return
        if len(self._read) < NOTICES_MAX:
            self._read.add(notice_id)
        else:
            _count_drop()

    def note_cleared(self, notice_ids: Iterable[str]) -> None:
        """KAS cleared *notice_ids* from its buffer: after a turn that did not fail, its
        next turn tells of them, and reports no read of them. It clears one a turn did
        read, too, and starts no turn for that."""
        for notice_id in notice_ids:
            notice = self._notices.get(notice_id)
            if notice is None:
                continue
            if self._turn == _ENDED:
                notice.held = False
            else:
                del self._notices[notice_id]

    def note_turn_end(self, *, failed: bool) -> None:
        """A turn ended. KAS starts no turn for what a *failed* one left unread."""
        self._turn = _FAILED if failed else _ENDED
        if failed:
            self._drop(held=True)

    def note_turn_start(self, *, prompt: bool) -> list[PendingNotice]:
        """A turn started: the notices whose wake it is, none for a *prompt*'s turn or one
        no notice waits for.

        That turn tells of them all. The first names it: the oldest job's end, which is
        what a reader waits for, before any check-in. A held notice stays until this turn
        reads it.
        """
        waiting = [n for n in self._notices.values() if not n.held or self._turn == _ENDED]
        self._drop(held=False)
        self._read.clear()
        self._turn = _RUNNING
        return [] if prompt else sorted(waiting, key=lambda n: n.check_in)

    def _drop(self, *, held: bool) -> None:
        self._notices = {k: n for k, n in self._notices.items() if n.held is not held}


def _count_drop() -> None:
    """Count one dropped past :data:`NOTICES_MAX`; say so each time the total doubles."""
    global _dropped
    _dropped += 1
    if _dropped & (_dropped - 1) == 0:
        logger.warning(
            "Dropped job notices past %d in one session, %d so far: a turn that tells of "
            "one names an older job",
            NOTICES_MAX,
            _dropped,
        )


__all__ = ["NOTICES_MAX", "PendingNotice", "PendingWakes"]
