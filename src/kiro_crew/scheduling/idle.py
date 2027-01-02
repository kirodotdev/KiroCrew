"""Quiet-time schedules: ``schedule(idle_seconds=N)``.

The timing rules of today's ``monitor_start`` loops (``autonudge_service/timers.py``), on the
second cron engine. A quiet-time schedule is an ``every`` job of that engine (no other form
makes one), and these rules decide when its event may start its turn:

* Its deadline is N seconds after the end of the last turn it started (NU-A1), or the
  engine's own due time before its first. The end is kept on disk, so a restart resumes the
  same deadline (NU-A2), and the engine fires an overdue job once, never once per missed
  interval: one wake at most for the time the gateway was off.
* Any turn of the chat holds it, a person's above all (NU-A7): the event waits in the inbox,
  never lost and never twice. A deadline still ahead when that turn ends comes at its time
  (NU-A2); one that passed during it comes :data:`AFTER_TURN_SECS` after it (NU-A8). The
  wait is never longer than N from now, so a clock jump cannot park it (NU-A17).
* A send the inbox refused is tried again after :func:`backoff` and spends no wake (NU-A9).
  Only a wake whose turn ran counts toward :data:`MAX_WAKES` (NU-A33).
* Its own turn ends, and only then does the full N start again: a chat cannot loop on itself
  faster than once per N. A loop nobody stops ends after :data:`MAX_WAKES` wakes or
  :data:`MAX_RUNTIME_SECS` (counted once it woke the chat), today's ``max_cycles`` and
  ``max_runtime_secs`` defaults. At the limit the loop ends at once.
* A signed wake of a loop that ended, by its limit or by ``cancel``, is dropped, also one
  already waiting in the inbox: as when a nudge loop is stopped today. A one-time or cron
  schedule keeps its rule: its last event still comes once. Its event id says it is a
  quiet-time one (:data:`ID_PREFIX`), under the signature. While the job store cannot be
  read, the wake is held, never dropped.

Nothing here runs or is written until a quiet-time schedule has woken its chat once.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

logger = logging.getLogger(__name__)

#: How long after a turn that ran past the deadline the wake comes (``_OVERDUE_REARM_SECS``).
AFTER_TURN_SECS = 10.0
#: The bounds of N: today's ``idle_secs`` clamp (NU-A31).
SOONEST_SECS = 15
LATEST_SECS = 86400
#: When a loop nobody stops ends: today's ``max_cycles`` and ``max_runtime_secs`` defaults.
MAX_WAKES = 24
MAX_RUNTIME_SECS = 14400
#: The retry of a refused send: 15 s doubling to 300 s, never past N (``_REARM_*``).
BACKOFF_SECS = 15
BACKOFF_MAX_SECS = 300
FILE_NAME = "idle.json"
#: How a quiet-time job's event id begins (``chat_wakes._prefix_of`` has them all).
ID_PREFIX = "schq_"
#: Year 2286: past it a stored end is not an epoch in seconds.
_LATEST_EPOCH = 1e10


def deadline(end: float, every: float, due: float) -> float:
    """When the next wake of a schedule with interval *every* is due: *every* after the
    *end* of the last turn it started, else *due*, the time the engine fired it."""
    return end + every if end else due


def release(at: float, quiet_since: float | None, now: float, every: float) -> float:
    """When an event whose deadline is *at* may start, in a chat whose last turn ended at
    *quiet_since* (None: none was seen end). Pure."""
    if quiet_since is not None and quiet_since >= at:
        at = quiet_since + AFTER_TURN_SECS
    return min(at, now + every)


def spent(wakes: int, created: float, now: float) -> bool:
    """Whether a loop that woke its chat *wakes* times since *created* ends now. The time
    limit counts only once it woke the chat, so a quiet time longer than it still wakes
    once."""
    return wakes >= MAX_WAKES or (wakes > 0 and now - created >= MAX_RUNTIME_SECS)


def backoff(tries: int, every: float) -> float:
    """How long to wait after the *tries*-th refused send in a row (0 first)."""
    return float(min(BACKOFF_SECS << min(tries, 16), BACKOFF_MAX_SECS, every))


def job_of(event_id: object) -> str | None:
    """The quiet-time job an event id names (``schq_<job>_<occurrence>``), or None. The id is
    under the event's signature, so only a signed event's answer counts."""
    if not isinstance(event_id, str) or not event_id.startswith(ID_PREFIX):
        return None
    job, _, occurrence = event_id[len(ID_PREFIX) :].rpartition("_")
    return job if job and occurrence.isdigit() else None


class IdleRows:
    """Per quiet-time job: when the last turn it started ended, and how many wakes ran.

    Kept in :data:`FILE_NAME` beside the schedules' store, as ``{job: {"end", "wakes"}}``.
    A job with no row has run no wake yet. Anything unreadable is no row, so its next
    deadline is the engine's."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self.rows: dict[str, dict[str, float]] = {}

    def load(self) -> None:
        """Blocking."""
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            logger.warning("quiet-time schedules: %s is unreadable; deadlines restart", self._path)
            return
        if not isinstance(data, dict):
            return
        for job, row in data.items():
            if not isinstance(row, dict):
                continue
            end, wakes = row.get("end"), row.get("wakes")
            # An epoch in seconds a date can show; anything else is no row.
            if (
                isinstance(end, (int, float))
                and 0 <= end < _LATEST_EPOCH
                and isinstance(wakes, int)
            ):
                self.rows[str(job)] = {"end": float(end), "wakes": wakes}

    def save(self) -> None:
        """Blocking. Writes nothing while there is nothing and no file."""
        from kiro_crew.atomic_write import atomic_write

        if not self.rows and not self._path.exists():
            return
        atomic_write(self._path, json.dumps(self.rows, sort_keys=True), restrict_to_owner=True)

    def end(self, job: str) -> float:
        return self.rows.get(job, {}).get("end", 0.0)

    def wakes(self, job: str) -> int:
        return int(self.rows.get(job, {}).get("wakes", 0))

    def ended(self, job: str, at: float) -> int:
        """A wake of *job* ran, and its turn ended *at*: how many wakes ran now."""
        wakes = self.wakes(job) + 1
        self.rows[job] = {"end": float(at), "wakes": wakes}
        return wakes

    def forget(self, job: str) -> bool:
        return self.rows.pop(job, None) is not None
