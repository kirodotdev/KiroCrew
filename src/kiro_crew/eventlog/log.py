"""One member's append-only log, stored as a ``member``-kind crew log.

This module is an ADAPTER, not a log implementation. The bytes, the locking, the
durability and the repair all belong to :mod:`kiro_crew.crew_log.store`, which
already owns them for the ``crew`` and ``session`` kinds::

    <data home>/crew-log/members/<store name>/log.jsonl

A member's log is a third KIND there rather than a second mechanism beside it.
That is the whole point of this file being thin: the ``crew-log`` root is masked
from the sandbox and fenced against the agent file tools (``security/paths_lists.py``,
``sandbox_leaves.py``, ``sandbox_precreate.py``), named at the root so every kind
inherits it. A per-member log
stored anywhere else would need its own fence entry, and the next log added would
miss it the same way -- an append-only record the agent can rewrite is not an
append-only record, and that property has to hold by WHERE THE FILE LIVES rather
than by someone remembering to list it.

One translation lives here and nowhere else, so nothing above this layer changes:

**Contributed event types.** A crew log keeps exactly one guest TYPE namespace,
``app:<name>/<action>``, and grants it to the ``member`` kind. The contribution
protocol spells the same thing ``<app>/<action>``. The stored form takes the
``app:`` prefix so the log's own ownership rule decides the write, and the read
gives the protocol spelling back, so an app's declared ``contributions.events``
and every frame carrying them are untouched.
"""

from __future__ import annotations

import time
from bisect import bisect_right
from collections import deque
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kiro_crew.crew_log.checkpoint import (
    PrefixWitness,
    prefix_admit,
    prefix_unchanged,
    prefix_witness,
)
from kiro_crew.crew_log.errors import (
    CODE_ALREADY_EXISTS,
    CODE_ALREADY_OWNED,
    CODE_BAD_DATA,
    CODE_NO_LEDGER,
    CrewLogError,
    IndeterminateAppend,
)
from kiro_crew.crew_log.schema import APP_SOURCE_PREFIX, KIND_MEMBER
from kiro_crew.crew_log.store import CrewLog, crew_log_path, segment_first_seqs
from kiro_crew.eventlog.types import (
    Event,
    is_contributed_event_type,
    is_known_event_type,
)

if TYPE_CHECKING:
    from kiro_crew.projection import Admit

#: The fixed emitter for every built-in event. These facts are observed BY the
#: gateway about the member, never written by the member itself, which is why the
#: ``member`` kind takes no ``crew:`` guest at all.
_BUILTIN_SRC = "gateway"

#: How long an append waits out another PROCESS's write lease before giving up,
#: and how the wait is spaced. Short because the holder is short: the lease is
#: released within the append that took it, so the wait is for one append to
#: finish, never for a process to exit. Bounded because the caller above is a
#: best-effort hook on a serving path -- a wedged peer must cost this event, not
#: the queue behind it.
APPEND_CONTENTION_SECONDS = 2.0
APPEND_CONTENTION_FIRST_DELAY = 0.01
APPEND_CONTENTION_MAX_DELAY = 0.2

#: How many of the NEWEST events one instance keeps in memory. A member log has no
#: compaction and no rotation, so its length is a function of how long the member
#: has existed, and a cold roster read loads one per member -- so what is retained
#: has to be bounded independently of the file. Sized for the reads served off the
#: tail (a history page, the newest seq) rather than for the whole history, which
#: the store pages and streams instead.
MAX_RETAINED_EVENTS = 5000

#: ``(size, mtime_ns, ctime_ns, inode)`` of a log file: what :meth:`MemberLog._stat` reads.
_Stat = tuple[int, int, int, int]


class LogCorrupt(Exception):
    """A committed region of a member log is unreadable.

    Kept as this module's own exception because its callers catch it by name. It
    now wraps the refusal the crew log store raises rather than detecting
    corruption here: a gap or an unparseable committed line is that layer's
    judgement to make, and making it twice is how two answers drift apart.
    """

    def __init__(self, path: Path, line_no: int, detail: str) -> None:
        self.path = path
        self.line_no = line_no
        super().__init__(f"{path}: line {line_no}: {detail}")


def _stored_type(type_: str) -> str:
    """The spelling the crew log stores for *type_*.

    A contributed ``<app>/<action>`` becomes ``app:<app>/<action>``; a built-in
    type is already a domain the ``member`` kind owns and is returned unchanged.
    """
    if is_contributed_event_type(type_):
        return APP_SOURCE_PREFIX + type_
    return type_


def _wire_type(stored: str) -> str:
    """The protocol spelling for a *stored* type -- the inverse of :func:`_stored_type`."""
    if stored.startswith(APP_SOURCE_PREFIX):
        return stored[len(APP_SOURCE_PREFIX) :]
    return stored


def _src_for(stored_type: str) -> str:
    """The emitter to record for *stored_type*.

    A guest type carries its app's identity in the type itself, and the crew log
    requires the two to agree -- an ``app:<name>`` emitter may write only under its
    own ``app:<name>/`` prefix -- so the emitter is DERIVED here instead of being
    passed in. A caller that could name a different app than the type it is writing
    would be a caller that can attribute an entry to somebody else.
    """
    if stored_type.startswith(APP_SOURCE_PREFIX):
        domain = stored_type.split("/", 1)[0]
        return domain
    return _BUILTIN_SRC


def _as_event(entry: Any) -> Event:
    """One crew log entry as this surface's :class:`Event`."""
    return {
        "type": _wire_type(entry.type),
        "seq": entry.seq,
        "time": entry.time,
        "data": entry.data,
    }


class MemberLog:
    """Append-only log for one member, backed by a ``member``-kind crew log."""

    def __init__(self, slug: str) -> None:
        self.slug = str(slug)
        self.header: dict | None = None
        self.events: list[Event] = []
        #: The oldest seq :attr:`events` still holds, or 0 when it holds every event
        #: the log has. Non-zero means the tail is a WINDOW, so a reader wanting
        #: anything below it must go to the store rather than to this list.
        self.retained_from = 0
        self._crew_log: CrewLog | None = None
        self._loaded = False
        #: The stat the loaded events were read at, or None when nothing is loaded
        #: or the read raced a write. Compared by :meth:`refresh_if_changed`.
        self._loaded_stat: _Stat | None = None
        #: Counts the whole-file loads of this instance. An adopted own append does
        #: not count, so a reader holding a value derived from the events (the
        #: service's activity index) knows the events were replaced when it moves.
        self.load_generation = 0

    @property
    def path(self) -> Path:
        """The file the crew log store keeps this member's entries in."""
        return crew_log_path(KIND_MEMBER, self.slug)

    # Lifecycle
    def create(self, name: str) -> None:
        """Materialise the log with its header, or do nothing if it exists.

        Atomicity, the private directory mode and the directory fsync are the
        store's, which does all three for every kind. ``name`` is written as the
        header's optional display name so a cold reader has one before it has
        folded anything; a later rename arrives as a ``member/config`` fact that a
        fold applies over it.
        """
        if CrewLog.exists(KIND_MEMBER, self.slug):
            return
        try:
            CrewLog.create(KIND_MEMBER, self.slug, name=name)
        except CrewLogError as exc:
            # Another writer won the race between the check and the create. The
            # store's own refusal is the authority on that, and the log it refused
            # to overwrite is the one we wanted, so this is a no-op and not a fault.
            if getattr(exc, "code", "") != CODE_ALREADY_EXISTS:
                raise
        self._loaded = False

    def load(self) -> None:
        self._loaded = False
        self._ensure_loaded()

    def close(self) -> None:
        """Release the write ownership this instance's handle holds, NOW.

        A ``MemberLog`` caches its :class:`CrewLog` in :attr:`_crew_log`, and that
        handle owns the member's write lease from its first append until it is
        dropped -- which, for an instance reachable only through a reference cycle,
        waits for the cyclic collector rather than happening at refcount zero. This
        makes the release deterministic for a caller retiring the instance (the
        event-log service dropping a cached log, a test boundary), so the descriptor
        does not linger under a directory being torn down. Harmless on a handle that
        never wrote (no lease was taken) and idempotent. The instance is left
        unloaded so a later read re-opens rather than serving a released handle.
        """
        handle = self._crew_log
        if handle is not None:
            handle.release_ownership()
        self._crew_log = None
        self._loaded = False
        self._loaded_stat = None

    def _stat(self) -> _Stat | None:
        """``(size, mtime_ns, ctime_ns, inode)`` of the log file, or None when absent.

        The change time and the inode are there for the append path: a rewrite that
        keeps the size and puts the modification time back still moves the change
        time, and a file swapped in by rename has another inode. Windows reports the
        creation time in that field, so there the change time shows nothing.
        """
        try:
            st = self.path.stat()
        except OSError:
            return None
        return (st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino)

    def refresh_if_changed(self) -> bool:
        """Reload when the file changed under us; answer whether it did.

        This process is not the log's only writer -- ``kirocrew-core`` runs as its
        own stdio subprocess and records member activity through the same service
        -- so a held instance can be arbitrarily behind the file. Reads went
        through :meth:`_ensure_loaded`, which returns the cached events as soon as
        ``_loaded`` is set, so another process's commits stayed invisible until a
        local append or a restart.

        The stat is the cheap part: an unchanged file costs one ``stat`` and no
        parse, which matters because a roster read asks this once per member. A
        changed file is reloaded whole, because the store owns the parse and a
        partial tail read would have to duplicate its framing rules.
        """
        if not self._loaded:
            return False
        if self._stat() == self._loaded_stat:
            return False
        self.load()
        return True

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        self.load_generation += 1
        # Sampled BEFORE the read and compared with a fresh sample after it. The log
        # has two writers, so a stat taken only after the parse can stamp a later
        # commit onto older events, and `refresh_if_changed` would then keep them
        # stale. When the samples differ the stamp is withheld (None), so the next
        # read reloads.
        pre_stat = self._stat()
        try:
            crew_log = CrewLog.open(KIND_MEMBER, self.slug)
        except CrewLogError as exc:
            # Absent is an answer, not a fault: the callers above treat "no log for
            # this slug" as an empty read. Any OTHER refusal is the store judging
            # the committed region unreadable, which is precisely LogCorrupt.
            if getattr(exc, "code", "") == CODE_NO_LEDGER:
                self._crew_log = None
                self.header = None
                self.events = []
                # Cleared with the events: a reload that finds the log gone must not
                # leave a window floor from the previous load standing, or every
                # later read would be sent to a store handle that is now None.
                self.retained_from = 0
                self._loaded = True
                # A log CREATED between the refused open and this point is the same
                # hazard as an append during a read: stamping the new file's state
                # against zero events would hide it. Withheld when they disagree.
                self._loaded_stat = pre_stat if self._stat() == pre_stat else None
                return
            raise LogCorrupt(self.path, 0, str(exc)) from exc
        self._crew_log = crew_log
        self.header = crew_log.header.to_dict()
        try:
            # A BOUNDED tail, not the whole history. A member log has no compaction
            # and no rotation, so its length grows for the member's life, and a cold
            # roster read asks every member for one -- so retaining the complete
            # history makes a single read's cost a function of how long the crew has
            # existed. The deque drops the oldest as it fills, so the peak is the cap
            # rather than the file: bounded ON APPEND, not by slicing a list that was
            # already built. The readers that need more than this window go to the
            # store: `history` pages through it, and `iter_events` streams it.
            kept: deque[Event] = deque(maxlen=MAX_RETAINED_EVENTS)
            seen = 0
            for entry in crew_log.iter_from(1):
                kept.append(_as_event(entry))
                seen += 1
        except CrewLogError as exc:
            raise LogCorrupt(self.path, 0, str(exc)) from exc
        self.events = list(kept)
        # The oldest seq this instance still holds, or 0 when it holds everything.
        # Consulted rather than inferred from the list's length: a log whose length
        # happens to equal the cap is NOT truncated, and treating it as truncated
        # would send every read to the store for no reason.
        self.retained_from = self.events[0]["seq"] if seen > MAX_RETAINED_EVENTS else 0
        self._loaded = True
        # Assigned only on a SUCCESSFUL parse -- a raised parse leaves the previous
        # stamp alone rather than recording a state the events do not match -- and
        # assigned the PRE-read sample, so the stamp describes the file this
        # instance actually read. Withheld when the samples disagree, per the note
        # at the top of this method.
        self._loaded_stat = pre_stat if self._stat() == pre_stat else None

    # Write
    def append(self, type: str, data: dict) -> Event:
        """Append one event and return it.

        The type check stays here because it is this surface's vocabulary: the
        crew log owns the four domains but not the built-in action names, so a
        typo'd built-in would otherwise be written as a fact nothing folds.
        """
        if not is_known_event_type(type):
            raise ValueError(f"unknown event type {type!r}")
        self._ensure_loaded()
        if self._crew_log is None:
            raise LogCorrupt(self.path, 0, "cannot append to a log with no header")
        stored = _stored_type(type)
        before = self._stat()
        entry = self._append_through_contention(stored, data)
        event = _as_event(entry)
        # Another PROCESS may have committed entries ahead of ours, and a cache grown
        # only by our own entry would hold a hole at those seqs. So the cached list
        # takes the entry only when the file proves it is the events held plus this
        # one; otherwise it is re-read from disk, which costs a parse of the whole log.
        if not self._adopt_own_append(event, before):
            self._loaded = False
            self._ensure_loaded()
        return event

    def _adopt_own_append(self, event: Event, before: _Stat | None) -> bool:
        """Add the event this instance just wrote to the retained tail; ``True`` if it did.

        A whole-log parse per append makes an append cost the member's lifetime.
        This skips the parse when the file is provably the events held followed by
        this event, and answers ``False`` (the caller reloads) otherwise. Four facts
        make the proof, each read from the file itself:

        * *before*, the stat sampled just ahead of the write, equals the stamp the
          events held were loaded at. So the file was still the one that was read:
          same inode, size, modification time and change time.
        * The newest record on disk is this event.
        * That record begins at the byte where the loaded file ended. So nothing was
          added or removed ahead of it after *before* was sampled.
        * The record before it is the newest event held. So the last record was not
          replaced by another of the same length in that window.

        The new stamp is sampled BEFORE the tail is read. A write landing after the
        sample then leaves the file unequal to the stamp, and the next
        :meth:`refresh_if_changed` reloads; sampled after, the stamp would vouch for
        a record the events held do not have.

        Not covered: an older record rewritten in place to the same length within the
        clock tick of the load stamp. Timestamps cannot see it, here or on a read. On
        Windows the same rewrite with its modification time put back is not seen
        either, at any distance in time, because no change time is reported there.

        The fresh handle replaces the cached one, as a reload does, so the write lease
        the append took is released here too.
        """
        stamp = self._loaded_stat
        if not self._loaded or stamp is None or before != stamp:
            return False
        after = self._stat()
        try:
            crew_log = CrewLog.open(KIND_MEMBER, self.slug)
            tail = crew_log.tail_records(2)
        except CrewLogError:
            return False
        if after is None or not tail or _as_event(tail[-1][0]) != event:
            return False
        if tail[-1][1] != stamp[0]:
            return False
        if self.events and (len(tail) < 2 or _as_event(tail[-2][0]) != self.events[-1]):
            return False
        # A new list, not an in-place change: a reader may still hold the old one.
        events = [*self.events, event]
        if len(events) > MAX_RETAINED_EVENTS:
            events = events[-MAX_RETAINED_EVENTS:]
            self.retained_from = events[0]["seq"]
        self.events = events
        self._crew_log = crew_log
        self.header = crew_log.header.to_dict()
        self._loaded_stat = after
        return True

    def append_if(
        self, type: str, data: dict, *, max_tail_seq: int, deadline: float | None = None
    ) -> Event | None:
        """:meth:`append`, written only while the file's tail is still *max_tail_seq*.

        The tail is read while this process owns the log and holds the per-append
        lock, so the comparison is made against the state the event will actually
        land on rather than a state that was current when the caller decided.
        ``None`` means it declined and nothing was written.

        The cache reloads on a decline too: a decline means another writer moved
        the tail past the cached list.

        *deadline* is a ``time.monotonic()`` instant shared across a caller's
        attempts. A caller that retries must pass it, or each attempt gets its own
        contention budget and the total wait (and any lock held across it)
        multiplies. Omitted, this append takes a budget of its own.
        """
        if not is_known_event_type(type):
            raise ValueError(f"unknown event type {type!r}")
        self._ensure_loaded()
        if self._crew_log is None:
            raise LogCorrupt(self.path, 0, "cannot append to a log with no header")
        stored = _stored_type(type)
        before = self._stat()
        entry = self._append_through_contention(stored, data, max_tail_seq, deadline)
        event = None if entry is None else _as_event(entry)
        # A written closer is adopted as :meth:`append` adopts its event; a decline,
        # or a file that does not prove the adoption, re-reads from disk.
        if event is None or not self._adopt_own_append(event, before):
            self._loaded = False
            self._ensure_loaded()
        return event

    def _append_through_contention(
        self,
        stored: str,
        data: dict,
        max_tail_seq: int | None = None,
        deadline: float | None = None,
    ):
        """Append, waiting out a CONTENTION refusal instead of losing the event.

        ``crew_log.lease`` takes write ownership non-blocking, so of two processes
        appending at once the second is refused ``already_owned`` and writes
        nothing. The member log has two ordinary writers (the gateway and
        ``kirocrew-core``), so the collision is routine and a lost event is a
        transition missing from history for good.

        The lease module advises reporting rather than retrying, which is right
        for a long-lived holder. Here the holder is momentary: this class releases
        the lease within the append that took it (the reload replaces the handle,
        and a test asserts no lease is held afterwards). So this waits, for a
        bounded time and only for that code.

        Retrying cannot double-write: the store refuses BEFORE it writes, and a
        refused caller has written nothing. Exhausting the budget re-raises, so the
        callers' reporting still sees the loss.
        """
        assert self._crew_log is not None
        deadline = time.monotonic() + APPEND_CONTENTION_SECONDS if deadline is None else deadline
        delay = APPEND_CONTENTION_FIRST_DELAY
        while True:
            try:
                if max_tail_seq is None:
                    return self._crew_log.append(stored, data, src=_src_for(stored))
                return self._crew_log.append_if(
                    stored, data, src=_src_for(stored), max_tail_seq=max_tail_seq
                )
            except CrewLogError as exc:
                # A refusal writes nothing, but the store may already have claimed
                # the lease for it (an entry over the size ceiling, a payload that
                # cannot be serialized). No reload replaces the handle on this exit,
                # so without this the lease would outlive the append and every other
                # process's append to this member would wait out its budget and drop.
                # A no-op on a contention refusal, where no lease was taken.
                self._crew_log.release_ownership()
                code = getattr(exc, "code", "")
                # A refused PAYLOAD raises ValueError, like the unknown-type check:
                # callers tell bad input from a server fault by exception type.
                if code == CODE_BAD_DATA:
                    raise ValueError(str(exc)) from exc
                if code != CODE_ALREADY_OWNED or time.monotonic() >= deadline:
                    raise
                time.sleep(delay)
                # Backed off rather than spun: a tight retry loop against a lock
                # held by another process burns a core to no purpose. Capped so a
                # long wait still makes several attempts.
                delay = min(delay * 2, APPEND_CONTENTION_MAX_DELAY)
            except (IndeterminateAppend, OSError):
                # The write itself failed after the claim, and nothing reloads on
                # this exit either. Another process's next append scans the tail
                # under the log's lock and truncates a torn one, so letting go is
                # safe; keeping the lease would drop its events until this
                # process next appends, with the disk healthy again.
                self._crew_log.release_ownership()
                raise

    # Read
    def history(self, before: int | None, limit: int | None) -> list[Event]:
        """Newest-first page of events with ``seq < before`` (or all).

        Answered from the retained tail only while that tail holds the whole
        window. Once the log has outgrown ``MAX_RETAINED_EVENTS`` the tail is a
        window, not the history, so a page reaching below it is read from the store
        -- whose own ``page`` is bounded by ``limit``, so the cost is the page's
        size rather than the log's length.

        A ``limit`` of None still means every event, and that is the caller's bound
        to set, not this one's: the only caller passing it reads one member's whole
        history deliberately. Streamed rather than served from the tail so the
        answer stays correct, since the tail would silently drop the oldest events.
        """
        self._ensure_loaded()
        if self._crew_log is None:
            return []
        if self.retained_from:
            if limit is not None and limit >= 0:
                page = self._crew_log.page(before, limit)
                return [_as_event(e) for e in page.entries]
            streamed = [
                _as_event(e)
                for e in self._crew_log.iter_from(1)
                if before is None or e.seq < before
            ]
            return list(reversed(streamed))
        evs = self.events
        if before is not None:
            evs = [e for e in evs if e["seq"] < before]
        newest_first = list(reversed(evs))
        if limit is not None and limit >= 0:
            return newest_first[:limit]
        return newest_first

    def iter_events(self) -> Iterator[Event]:
        """Every event, oldest first, WITHOUT retaining them.

        What a fold wants, and what a whole-list read cannot offer: a fold
        reduces, so it needs to see each event once and never needs the list. The
        retained tail cannot serve a fold either, because a fold that started above
        the tail's floor would silently skip the events below it.
        """
        self._ensure_loaded()
        if self._crew_log is None:
            return iter(())
        return (_as_event(entry) for entry in self._crew_log.iter_from(1))

    def iter_held_events_after(self, floor: int) -> Iterator[Event]:
        """Events above *floor*, oldest first, as far as this instance has loaded.

        Served from the retained tail when it holds every event above *floor*, which
        costs the events returned. A *floor* below the tail's window is streamed from
        the store instead, since the tail would drop the events below it.

        Unlike :meth:`iter_events` this does not re-read the file, so it is only for
        a caller that has just loaded or appended and wants nothing newer than that.
        """
        self._ensure_loaded()
        if self._crew_log is None:
            return iter(())
        if self.retained_from and self.retained_from > floor + 1:
            return (ev for ev in self.iter_events() if ev["seq"] > floor)
        events = self.events
        return iter(events[bisect_right(events, floor, key=lambda ev: ev["seq"]) :])

    def last_seq(self) -> int:
        """The newest event's seq, or 0 for a log with no events.

        Read off the last EVENT rather than counted from the list length: a
        damaged committed line is skipped on load (that is the store's rule, so a
        reader loses that line and not the file), and a counted cursor would then
        sit one below the real newest seq and hand a subscriber a catch-up
        position that re-delivers an event it already folded.

        0 is below the first real seq, which a crew log numbers 1, so it reads as
        "nothing yet" wherever a cursor is compared.
        """
        self._ensure_loaded()
        return self.events[-1]["seq"] if self.events else 0

    def exists(self) -> bool:
        return CrewLog.exists(KIND_MEMBER, self.slug)

    def checkpoint_identity(self) -> dict[str, Any] | None:
        """The facts that say WHICH log a savepoint belongs to, or None when absent.

        The same two facts the crew log's own savepoints compare, read through
        that module's helpers so the two answers to "is this the same log" cannot
        drift apart:

        * ``origin`` -- the file's creation identity. A member removed and recreated
          under the same slug restarts its seqs, so once the new log has grown past a
          stored watermark a seq check ALONE would pass, and the fold would resume
          state derived from an unrelated log.
        * ``first_seq`` -- the oldest surviving segment's first seq. Retention deletes
          whole segments off the front, so a cold fold folds a window while a
          savepoint still counts entries the file does not hold. The two answers
          differ, and the savepoint's is the one no reader can reproduce.

        A plain mapping because the projection kernel stores it verbatim: adding
        a third fact retires existing savepoints with no kernel change.

        ``None`` (no log, or no identity the store can answer) means fold from the
        start, which costs more and is never wrong.
        """
        self._ensure_loaded()
        handle = self._crew_log
        if handle is None:
            return None
        # Function-local: crew_log.projection imports the store and the session
        # ledger, which would widen this module's import graph for one accessor.
        from kiro_crew.crew_log.projection import log_origin

        origin = log_origin(handle)
        if origin is None:
            return None
        firsts = segment_first_seqs(KIND_MEMBER, self.slug)
        if not firsts:
            return None
        return {"origin": origin, "first_seq": firsts[0]}

    def checkpoint_admit(self, first_seq: int) -> Admit | None:
        """The live-log condition a savepoint of this log must satisfy, or None.

        :meth:`checkpoint_identity` covers what is fixed once the fold is done, and
        equality is all it can do. This covers the one fact equality cannot hold: the
        bytes a savepoint's state was folded from are still the bytes in the file.
        :meth:`last_seq` records why this log needs it -- a damaged committed line is
        skipped on load, so a reader loses that line and not the file. A cold fold
        then omits what that line contributed while a savepoint written before the
        damage keeps it, and because a resumed fold never revisits the region below
        its watermark, the two reads disagree for the life of the member rather than
        for one load. A savepoint may LAG; it may not hold a value no later read
        reproduces.

        The predicate is the crew log's own, not a second copy: it reads the digest
        helpers that live on ``CrewLog`` precisely so one mechanism serves both
        clients, and two spellings of this question would drift.

        *first_seq* is the value :meth:`checkpoint_identity` reported, which bounds how
        few raw records a prefix can hold.

        ``None`` means "do not take the shortcut", the same answer and for the same
        reason as an absent identity.
        """
        self._ensure_loaded()
        handle = self._crew_log
        if handle is None:
            return None
        return prefix_admit(handle, first_seq)

    def checkpoint_witness(self, seq: int) -> PrefixWitness | None:
        """The digest of this log's raw records through *seq*, or None.

        Read this BEFORE the fold that consumes the file, and confirm it with
        :meth:`checkpoint_prefix_unchanged` after the pass. A digest read only
        afterwards can certify bytes the pass never saw: a consumed record that
        changed in between is hashed together with state folded from its earlier
        value, and every later resume recomputes the digest from those same changed
        bytes, so the comparison passes and the state is served for the life of the
        member while disagreeing with a cold fold.

        ``None`` when *seq* is not a boundary this file resolves, which costs a
        savepoint rather than recording one nothing can check.
        """
        self._ensure_loaded()
        handle = self._crew_log
        if handle is None:
            return None
        return prefix_witness(handle, seq)

    def checkpoint_prefix_unchanged(self, witness: PrefixWitness) -> bool:
        """Whether the records *witness* covers still hash to what it recorded.

        Decode-free, and growth above the boundary is not a change: the walk stops at
        the record count the witness names. This is what a stat cannot answer -- a
        size and an mtime say the file moved, never whether the bytes already
        consumed are the same bytes.
        """
        self._ensure_loaded()
        handle = self._crew_log
        if handle is None:
            return False
        return prefix_unchanged(handle, witness)
