"""One session's job notices the engine sent and its agent has not read yet.

KAS tells an agent about a background job (its end, or a check-in on a silent one) with
a notice, and reads it out one of three ways:

* the session is idle: the notice opens a turn of its own (:attr:`JobNotes.waking`);
* the session is busy: the notice is buffered (:attr:`JobNotes.owed`) and the running
  turn reads it at its next model call, which KAS announces per notice;
* the running turn stops before that call: KAS starts a turn for every buffered notice.

A turn that ends in an error is the one hole: KAS drops the buffered notices and starts
nothing, so the agent never hears of the job. A notice KAS announced as read is lost the
same way when the model call that carried it is the one that failed, so it counts as heard
only once the model answered. :meth:`JobNotes.missed` names the jobs of lost notices.

Pure state, fed by ``agent_sdk.background_tasks``; the frames are read in
``acp.kas_background_jobs``.
"""

from __future__ import annotations

import time
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from typing import TypeVar

_T = TypeVar("_T")

#: The most unread notices kept per session and state; past it the oldest is forgotten.
_UNREAD_MAX = 256


@dataclass(frozen=True)
class _Note:
    id: str
    task_id: str
    #: It tells the job's end; else it is a check-in, which nobody misses.
    ended: bool
    #: A parked ``wait`` was ended for it, so it ends no other.
    ended_wait: bool = False


@dataclass
class JobNotes:
    """The unread notices of one session, and whether a turn runs there now."""

    #: The notice whose own turn starts next: KAS sent it to an idle session.
    waking: _Note | None = None
    #: Buffered notices no model call has read, oldest first, by notice id.
    owed: OrderedDict[str, _Note] = field(default_factory=OrderedDict)
    #: Notices an errored turn left unread: KAS dropped them and starts nothing for them.
    dropped: OrderedDict[str, _Note] = field(default_factory=OrderedDict)
    #: The notices the running turn was started with, until its model answers or it ends.
    taken: list[_Note] = field(default_factory=list)
    #: Buffered notices the running turn's latest model call carries, until it answers.
    asked: list[_Note] = field(default_factory=list)
    #: Ids KAS said the running turn reads before it sent their row (it writes the row to
    #: disk first), and whether the model answered since.
    early: OrderedDict[str, bool] = field(default_factory=OrderedDict)
    #: The ``wait`` that last ended for a job.
    ended_wait_id: str = ""
    #: The jobs whose end the agent was told, newest last.
    heard: OrderedDict[str, None] = field(default_factory=OrderedDict)
    #: When the session was last seen going idle or getting a notice while idle
    #: (monotonic); None while a turn runs.
    idle_since: float | None = field(default_factory=time.monotonic)

    @property
    def pending(self) -> bool:
        """Whether the agent may still have to be told of a job's end."""
        return any(n.ended for n in (*self._unread(), *self.taken, *self.asked))

    def arrived(self, note_id: str, task_id: str, *, buffered: bool, ended: bool) -> None:
        """KAS sent a notice, *buffered* for a running turn or about to open its own."""
        note = _Note(note_id, task_id, ended)
        answered = self.early.pop(note_id, None)
        if answered is not None:
            if answered:
                self._hear(note)
            else:
                self.asked.append(note)
            return
        if buffered:
            _keep(self.owed, note)
        else:
            if self.waking is not None:
                _keep(self.owed, self.waking)
            self.waking = note
        if self.idle_since is not None:
            self.idle_since = time.monotonic()

    def read(self, note_id: str) -> None:
        """KAS put this notice into the running turn's next model call."""
        note = self.owed.pop(note_id, None) or self.dropped.pop(note_id, None)
        if note is not None:
            self.asked.append(note)
        else:
            _bounded(self.early, note_id, False)

    def answered(self) -> None:
        """The model wrote or called something: it has read what its turn and call carried."""
        for note in (*self.taken, *self.asked):
            self._hear(note)
        self.taken, self.asked = [], []
        for note_id in self.early:
            self.early[note_id] = True

    def end_wait(self, wait_id: str) -> bool:
        """Whether the parked ``wait`` *wait_id* should end for a job's end; each ends one.

        A ``wait`` that was told so asks no more. One that asks again did not get the
        reply (the gateway answered too late), so it is told again.

        A sleep keeps the turn's next model call, and with it a buffered notice, from
        happening. KAS sends a dropped notice no more, so the reply that ends the sleep is
        what tells the agent: it counts as heard once the model answered.
        """
        if wait_id and wait_id == self.ended_wait_id:
            return True
        dropped = [n for n in self.dropped.values() if n.ended]
        owed = [n for n in self.owed.values() if n.ended and not n.ended_wait]
        for note in dropped:
            del self.dropped[note.id]
        self.asked.extend(dropped)
        for note in owed:
            self.owed[note.id] = replace(note, ended_wait=True)
        if not dropped and not owed:
            return False
        self.ended_wait_id = wait_id
        return True

    def prompt_started(self) -> None:
        """A prompt's turn started. A notice about to open its own turn is buffered for it."""
        self.idle_since = None
        self.taken = []
        self.asked = []
        self.early.clear()
        if self.waking is not None:
            _keep(self.owed, self.waking)
            self.waking = None

    def engine_turn_started(self, grace: float) -> tuple[str, bool] | None:
        """A turn no prompt asked for started: ``(job, ended)`` it is for, or None if no job's.

        *ended* is False when it only checks in on a job that still runs.

        It is a job's only while a notice waits for one, at most *grace* seconds into an
        idle session: a turn for something else (a Kiro Workflows step's) must not pass
        for a job's.
        """
        idle, self.idle_since = self.idle_since, None
        self.asked = []
        self.early.clear()
        waking = [self.waking] if self.waking is not None else []
        self.waking = None
        if idle is not None and time.monotonic() - idle >= grace:
            for note in (*waking, *self.owed.values()):
                _keep(self.dropped, note)
            self.owed.clear()
            self.taken = []
        elif waking:
            self.taken = waking
        else:
            # KAS delivers everything it still held in this one turn.
            self.taken = list(self.owed.values())
            self.owed.clear()
        if not self.taken:
            return None
        first = next((n for n in self.taken if n.ended), self.taken[0])
        return first.task_id, first.ended

    def turn_ended(self, *, failed: bool) -> None:
        """The running turn ended; *failed* in an error, so no notice it still held was read."""
        taken, self.taken, self.asked = [*self.taken, *self.asked], [], []
        self.early.clear()
        if failed:
            for note in (*taken, *self.owed.values()):
                _keep(self.dropped, note)
            self.owed.clear()
        else:
            for note in taken:
                self._hear(note)
        self.idle_since = time.monotonic()

    def missed(self, now: float, grace: float) -> list[str]:
        """The jobs whose end nobody will tell the agent, *grace* seconds into an idle session."""
        if self.idle_since is None or now - self.idle_since < grace:
            return []
        return self.unread_ends()

    def unread_ends(self) -> list[str]:
        """The jobs whose end the engine has a notice for that the agent has not read."""
        return [n.task_id for n in self._unread() if n.ended]

    def told(self) -> None:
        """Kiro Crew told the agent itself, or the engine that held the notices is gone."""
        self.waking = None
        self.owed.clear()
        self.dropped.clear()
        self.taken = []
        self.asked = []
        self.early.clear()

    def _hear(self, note: _Note) -> None:
        if note.ended:
            _bounded(self.heard, note.task_id, None)

    def _unread(self) -> list[_Note]:
        waking = [self.waking] if self.waking is not None else []
        return [*self.dropped.values(), *waking, *self.owed.values()]


def _keep(notes: OrderedDict[str, _Note], note: _Note) -> None:
    _bounded(notes, note.id, note)


def _bounded(store: OrderedDict[str, _T], key: str, value: _T) -> None:
    store[key] = value
    while len(store) > _UNREAD_MAX:
        store.popitem(last=False)
