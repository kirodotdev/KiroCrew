"""Observe one conductor's work ledger: the domain half of the wake gate.

A conductor today re-reads its ledger on a timer and spends a model turn to find
out that nothing moved. This probe answers *what does the ledger look like right
now* so :mod:`kiro_crew.irq` can decide, and a tick where no worker said anything
the conductor must act on costs no turn at all.

The split is deliberate and matches :mod:`kiro_crew.probes.gh_pr`. Everything
generic -- state persistence, epoch reset, time-bounded dedupe, the coalescing
window, the consecutive-failure backstop -- is the kernel's. Every POLICY
question -- which statuses need the conductor, which event kinds a worker can
even write, how many wakes one item may cause -- lives in
:mod:`kiro_crew.ledger_wake` as pure functions. What is left here is the reading
itself, which is the only part that needs a disk.

Three facts this probe cannot read for itself and takes as values instead:

* ``worker_running`` -- whether the worker's session owns proven current or
  queued work: a turn, or work that outlives it such as a running or queued
  sub-agent, a workflow, synthesis, preparation or compaction (the gateway binds
  ``session_activity.session_work_pending``). That lives in the dashboard's
  in-process state, which a probe running on a worker thread has no handle on, so
  the driver injects a resolver.
* ``worker_closed`` -- whether that slot is GONE. Same table, same reason, and a
  separate question: "not running" is true of a worker thinking between turns as
  well as of one that ended, which is why ``is_stale`` makes the first wait out a
  window and lets the second skip it.
* ``worker_looping`` -- whether the worker's own session holds an active loop that
  will wake it. That lives in the AutoNudge service's loop table, not in the
  ledger, so the driver injects a resolver for it too.

All three default to ``False`` rather than to nothing. For ``worker_running`` and
``worker_looping`` that is the safe direction: "not running" and "not looping" can
only make the gate LOUDER (a stall wake the conductor did not need costs one turn),
never quieter about a worker that stopped, and the opposite default would turn a
missing handle into a watch that never reports a stalled worker, which is the
failure this gate exists to remove. ``worker_closed`` is the other way round:
``True`` is the answer that flags, so "not closed" is the default that cannot invent
a stall, and a worker that is gone is judged as a quiet one (see
:func:`_always_open`).
"""

from __future__ import annotations

import dataclasses
import json
import logging
import threading
import time
from collections import OrderedDict
from datetime import datetime
from typing import Any, Callable, Protocol

from kiro_crew import irq, ledger_wake, work_ledger, work_preview, worker_ended
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.probes import ledger_floor_check
from kiro_crew.session_ledger_layout import ledger_key
from kiro_crew.work_vocab import (
    WORK_BLOCKED_REASONS,
    WORK_REASON_STATUSES,
    WORK_REMOTE_DISPATCH_STATUSES,
    ask_is_current,
)

logger = logging.getLogger(__name__)

#: Events read per item to date its ask record: the Board's own tail size.
_ASK_TAIL = 20

#: This probe's subject kind. ``probes/__init__`` imports this module only inside
#: ``build``, which keeps the ledger store off the gateway boot path, so it spells the
#: kind a second time as its own literal (``WORK_LEDGER``) rather than importing this
#: one; the two must stay equal.
WORK_LEDGER_KIND = "work-ledger"

#: Events read per item per tick. The kernel masks a repeat by key, so the tail
#: only has to be long enough that a BURST between two ticks is not missed: a
#: worker that reports ``blocked`` and then ``progress`` before the next tick must
#: still wake its conductor on the ``blocked``. Reading only the newest event
#: would drop exactly that transition. Matches the kernel's own list bound.
_EVENT_TAIL = 8

#: Prefix for a report wake's dedupe key. The rest of the key is the event's
#: content-addressed id, so the key is unique to one line in one item's log.
_REPORT_KEY = "report"

#: Prefix for a silence wake's dedupe key.
_STALL_KEY = "stall"

#: Prefix for a host posture-change wake's dedupe key (rfc-host-memory-guard.md §5.2).
_POSTURE_KEY = "posture"

#: Prefixes for a same-level worsening wake and a worker growth wake (same budget).
_WORSE_KEY = "worse"
_GROWTH_KEY = "growth"

#: Prefix for an undelivered-report wake's dedupe key
#: (:mod:`kiro_crew.work_ledger_undelivered`).
_UNDELIVERED_KEY = "undelivered"

#: Prefix for a pending acceptance's recheck wake (``pending_wake_at``).
_RECHECK_KEY = "recheck"

#: Prefix for a reported-deliverable wake. The token carries the newest row's ``seq``.
_DELIVERABLE_KEY = "deliverable"

#: The one terminal item state that means the item's bar was MET. The other two
#: (``rejected``, ``abandoned``) close an item without meeting it, so a ledger is
#: only a success when every item ended in THIS state. Pinned against
#: :data:`~kiro_crew.work_ledger.TERMINAL_ITEM_STATES` by a test, because a rename
#: there would otherwise make every finished ledger read as a failure in silence.
ACCEPTED_STATE = "accepted"

#: Key of the TERMINAL for "every item is closed, and every item's bar was met"
#: (:func:`_finished`). The one end of this watch that counts as a success.
ACCEPTED_KEY = "all-accepted"

#: Key of the TERMINAL for "every item is closed, and at least one was NOT
#: accepted" (rejected or abandoned).
CLOSED_KEY = "all-closed"

#: The rate-file entry the "every item is closed" wake is charged to. Not an item
#: id (those start ``it_``), so it shares no budget or seen set with a real item.
_ALL_CLOSED_ENTRY = "_all_closed"

#: :attr:`WorkLedgerProbe.revision` for a ledger that was read but holds no worker
#: report yet. Not empty, because empty means "not known" to the gate.
_NO_REPORTS = "no-reports"


def _finished(items: list[work_ledger.WorkItem]) -> irq.Observation:
    """The TERMINAL that ends a finished board's patrol: accepted, or closed short."""
    accepted = sum(1 for item in items if item.state == ACCEPTED_STATE)
    if accepted == len(items):
        key, said = ACCEPTED_KEY, f"every item is closed and accepted ({len(items)} total)"
    else:
        key, said = CLOSED_KEY, f"every item is closed, {accepted} accepted of {len(items)}"
    return irq.Observation(
        key, irq.Severity.TERMINAL, f"[work-ledger] {said}; the gateway ended the patrol."
    )


def _is_channel_conductor(conductor_key: str) -> bool:
    """Whether *conductor_key* names a messaging-channel session, not a dashboard slot."""
    from kiro_crew.autonudge_service.model import is_channel_key

    return is_channel_key(conductor_key)


def _always_idle(_session_key: str) -> bool:
    """Default liveness resolver: nothing is running.

    Not ``True``: an unknown liveness must not be able to SUPPRESS a stall wake.
    See the module docstring for the full argument. On a board whose every item is
    closed it ends the watch at once; a next item's bind arms a new patrol.
    """
    return False


def _always_open(_session_key: str) -> bool:
    """Default close resolver: nothing is closed.

    Not ``True``, and the reason is the opposite side of :func:`_always_idle`'s. This
    input only ever makes the gate flag MORE or SOONER -- it skips the staleness window
    for an item that has reported, flags a reported ``blocked`` / ``question`` item at
    once, and outranks an active loop -- so answering ``True`` without a handle on the
    slot table would flag an item the moment its worker reported ``progress``: a wake
    per item for a worker that is simply still working. ``False`` falls back to
    measuring the window.
    """
    return False


def _never_looping(_session_key: str) -> bool:
    """Default loop resolver: no worker holds an active loop.

    Not ``True``, for :func:`_always_idle`'s reason: this input only ever SUPPRESSES a
    stall wake, so an unknown answer must not be able to.
    """
    return False


def _repeats_status(previous: Any, event: Any) -> bool:
    """``ledger_wake.repeats_status`` for two events; with the runtime fabric on, a
    gateway death report never repeats (``ledger_wake_fabric.repeats_status``)."""
    if runtime_fabric_on():
        from kiro_crew.ledger_wake_fabric import repeats_status  # noqa: PLC0415 -- on only

        return repeats_status(
            previous.kind, previous.status, event.status, event.text, previous.text
        )
    return ledger_wake.repeats_status(previous.kind, previous.status, event.status)


class WakeBudget(Protocol):
    """Where a probe's wake budget and seen sets live: :mod:`kiro_crew.ledger_wake`'s calls."""

    def already_woke(
        self, conductor_key: str, item_id: str, token: str, *, watcher: str = ""
    ) -> bool: ...

    def within_rate_limit(
        self, conductor_key: str, item_id: str, *, now: float | None = None
    ) -> bool: ...

    def note_wake(
        self,
        conductor_key: str,
        item_id: str,
        *,
        token: str = "",
        replaces: str = "",
        watcher: str = "",
        cause: str = "",
        delivered: int = 0,
        now: float | None = None,
    ) -> bool: ...

    def delivered_seq(self, conductor_key: str, item_id: str, *, watcher: str = "") -> int: ...

    def forget_items(self, conductor_key: str, item_ids: list[str]) -> bool: ...


class WorkLedgerProbe(irq.Probe):
    """Watch one conductor's work ledger.

    Args:
        worker_running: ``session_key -> owns proven current or queued session
            work`` (a turn is one kind). Defaults to :func:`_always_idle`.
        worker_closed: ``session_key -> its slot is gone``. Defaults to
            :func:`_always_open`, so a build with no resolver never skips the
            staleness window.
        worker_looping: ``session_key -> its session holds an active loop``.
            Defaults to :func:`_never_looping`, which never suppresses a flag.
        worker_loop_held: ``session_key -> its session holds an active loop that
            cannot fire``, which voids a ``wake_at``. Defaults to never.
        worker_background: ``session_key -> seconds since its harness last launched
            background work, or None``. Read only for the stall wake's text, never to
            decide whether it fires. Defaults to none.
        budget: where the wake budget and the seen sets live (:class:`WakeBudget`).
            Defaults to :mod:`kiro_crew.ledger_wake`, the one budget every real watch
            shares. A reader that must not
            spend it (the Event side's shadow, :mod:`kiro_crew.events.ledger_source`)
            passes its own.
    """

    def __init__(
        self,
        *,
        worker_running: Callable[[str], bool] | None = None,
        worker_closed: Callable[[str], bool] | None = None,
        worker_looping: Callable[[str], bool] | None = None,
        worker_loop_held: Callable[[str], bool] | None = None,
        worker_background: Callable[[str], float | None] | None = None,
        budget: WakeBudget | None = None,
    ) -> None:
        self._budget: WakeBudget = ledger_wake if budget is None else budget
        self._worker_running = worker_running or _always_idle
        self._worker_background = worker_background
        self._worker_closed = worker_closed or _always_open
        self._worker_looping = worker_looping or _never_looping
        self._worker_loop_held = worker_loop_held or _never_looping
        self._conductor = ""
        #: The polling driver's identity, read off the ctx each tick. The seen set
        #: is kept per driver; see ``ledger_wake._MAX_WATCHERS_PER_ITEM``.
        self._watcher = ""
        #: Wakes this tick may still raise; reset by each ``observe``.
        self._room = irq._MAX_LIST
        #: A digest of each item's worker-owned report fields (``last_report_at``,
        #: ``last_report_status``, ``summary``), read on the last successful observation, or
        #: ``None`` when nothing was read. The AutoNudge
        #: gate lengthens a work-ledger watch's quiet floor while it matches the one
        #: its last turn was delivered at. Only worker reports count: the
        #: conductor's own writes (a verdict, a dispatch) are things it already
        #: knows, and counting them would spend the next floor turn reading them
        #: back. A ledger read with no worker report yet still gets a token, so an
        #: early, quiet board is recognised as unchanged too.
        self.revision: str | None = None
        #: The store key and ``change_mark`` the last board read was taken at, or
        #: ``None``. A driver ending the watch on a finished board compares the mark
        #: with the key's mark then: a write since (the next item's create or bind)
        #: keeps the watch.
        self.board_mark: tuple[str, int] | None = None

    # -- Probe contract ---------------------------------------------------

    def tuning(self) -> dict[str, float]:
        """No coalescing window: every fresh wake in a tick is delivered at once.

        A report is complete the moment it is written, so the kernel's default
        floor would only hold it back. The observations are WAKE rather than
        IMMEDIATE because the kernel delivers an IMMEDIATE on its own and masks
        only that one key: a tick that finds two workers' reports would deliver
        the first and leave the second to wake the conductor again later for news
        the first turn already read off the board. With the window at zero the
        kernel folds every fresh WAKE of the tick into one delivery and masks them
        all together.
        """
        return {"coalesce_secs": 0}

    def identity(self, ctx: object) -> tuple[str, str]:
        """``("work-ledger", <conductor session key>)``, parsed from the message.

        Raises :class:`ValueError` for a message that can never become valid. The
        kernel converts that to ``Done``: a watch whose subject is unnameable
        cannot self-heal, and retrying it every interval is a crash loop wearing a
        schedule.
        """
        self._conductor = _conductor_key(getattr(ctx, "message", ""))
        return (WORK_LEDGER_KIND, self._conductor)

    def observe(self, ctx: object) -> irq.Tick:
        """One bounded read of the conductor's items, classified.

        Never raises for an expected failure. An unreadable ledger returns
        ``fetch_ok=False``, which the kernel turns into a BLIND skip and
        :func:`kiro_crew.irq.poll` into ``FALLBACK`` -- the driver then keeps the
        timer it already had. That is the one answer a missing read is entitled
        to: ``QUIET`` would assert "nothing changed" about a ledger this tick
        never saw, which is how a broken read becomes an indefinitely silent
        watch.
        """
        key = self._conductor or _conductor_key(getattr(ctx, "message", ""))
        self._watcher = str(getattr(getattr(ctx, "job", None), "id", "") or "")
        # The kernel names at most ``irq._MAX_LIST`` briefs per wake and masks every
        # one it was handed, so a wake past that would charge items it never names.
        # Past the room, ``_spend`` leaves the rest uncharged for the next tick.
        self._room = irq._MAX_LIST
        read = _read_board(key)
        if read is None:
            # No ledger, or one that could not be read. Deliberately NOT the same
            # answer as "a ledger with no items": a conductor that has not opened
            # one yet is indistinguishable from a torn read at this layer, and the
            # cheap failure is to keep firing on the existing timer.
            return irq.Tick(fetch_ok=False, detail="work ledger unreadable")
        items, all_readable, tails = read.items, read.all_readable, read.tails
        self.board_mark = (key, read.mark)
        # Open items only: a closed item never wakes again, and every observation
        # this probe raises is ``ResetsOn.NEVER``, which an epoch reset keeps.
        newest = {item_id: events[-1].id for item_id, events in tails.items() if events}
        epoch = ledger_wake.revision(newest)
        self.revision = worker_report_revision(items)

        # A closed item never wakes again, so its seen set has nothing left to
        # suppress. Dropping it here is what keeps that set bounded by the item's
        # life rather than by the ledger's.
        closed = [item.item_id for item in items if item.is_terminal]
        if closed:
            self._budget.forget_items(key, closed)

        if items and all_readable and len(closed) == len(items):
            # Every item closed. The conductor sends its final report in the turn
            # that closes the last item, and opens the next item in that same turn
            # when the goal goes on. So while that turn runs or is queued the tick
            # stays quiet, and once it is over with no new item the watch ENDS: a
            # wake would only buy a turn to stop the loop. A next round dispatched
            # later is patrolled again by its bind (``conductor_patrol``) or the
            # conductor's own ``monitor_start``. Requires at least one item, so an
            # empty ledger (a watch armed before the first item) says nothing.
            #
            # A channel conductor (Slack, Discord) keeps the one "every item is
            # closed" wake and stops the loop itself: the liveness resolver reads
            # dashboard slots only, and a channel terminal settles through an owed
            # turn whose awaited settlement a concurrent bind could race.
            if _is_channel_conductor(key):
                return irq.Tick(
                    epoch=epoch,
                    observations=self._all_closed(key, items)
                    + self._posture_observations(key, items),
                )
            if self._worker_running(key):
                return irq.Tick(epoch=epoch, observations=self._posture_observations(key, items))
            return irq.Tick(epoch=epoch, observations=[_finished(items)])

        observations: list[irq.Observation] = self._posture_observations(key, items)
        if runtime_fabric_on():
            from kiro_crew.undelivered_look_fabric import Listed  # noqa: PLC0415 -- on only

            self._listed: Any = Listed()
        for item in items:
            if item.is_terminal:
                continue
            observations.extend(self._item_observations(key, item, tails.get(item.item_id, [])))
        # ``pending`` stays 0. It is what the coalescing window waits to drain, and
        # an item still being worked on never drains -- modelling work-in-progress
        # as pending would hold a ``question`` wake for the window's hard cap while
        # the worker it blocks waits for the answer.
        return irq.Tick(epoch=epoch, observations=observations)

    def board_moved_since_read(self) -> bool:
        """Whether the store was written here since the last board read, or no read is
        recorded. In memory, no file read, so a driver can ask with no await between
        the answer and what it does on it."""
        if self.board_mark is None:
            return True
        key, mark = self.board_mark
        return work_ledger.change_mark(key) != mark

    def wake_suffix(self) -> str:
        """Said once per wake, not once per item."""
        return (
            "The work-ledger watch stays armed. Read the items with work_ledger_read "
            "before acting: this text names what changed, not the whole board."
        )

    # -- internals --------------------------------------------------------

    def _all_closed(
        self, conductor_key: str, items: list[work_ledger.WorkItem]
    ) -> list[irq.Observation]:
        """The one wake for a board whose every item is closed, or nothing.

        The token is a digest of the items' ids and states, so the same closed
        board wakes once, and a different one (a new item that has since closed)
        wakes once more. It is charged to its own entry in the rate file, so it
        never spends a real item's budget.

        A closed item ended accepted, rejected or abandoned, and only the first
        met its bar, so the text says how many were accepted.
        """
        token = ledger_wake.revision({item.item_id: item.state for item in items})
        accepted = sum(1 for item in items if item.state == ACCEPTED_STATE)
        finished_well = accepted == len(items)
        prefix = ACCEPTED_KEY if finished_well else CLOSED_KEY
        if not self._spend(
            conductor_key, _ALL_CLOSED_ENTRY, f"{prefix}:{token}", replaces=f"{prefix}:"
        ):
            return []
        detail = (
            f"[work-ledger wake] every item is closed and accepted ({len(items)} total)"
            if finished_well
            else f"[work-ledger wake] every item is closed, {accepted} accepted of {len(items)}"
        )
        return [
            irq.Observation(
                f"{prefix}:{token}",
                irq.Severity.WAKE,
                detail + ". The watch stays armed: create the next item, or call autonudge_stop "
                "if the goal is done.",
                irq.ResetsOn.NEVER,
            )
        ]

    def _posture_observations(
        self, conductor_key: str, items: list[work_ledger.WorkItem]
    ) -> list[irq.Observation]:
        """Host wakes: a posture change, a further fall at the same level, a worker's growth.

        rfc-host-memory-guard.md §5.2. The posture is read live from the gateway's
        notifier, never from a record file. The seen set keeps one ``posture:<level>``
        token per watcher (``replaces``), so a repeat of the level wakes nobody and a
        new level wakes once. With no level seen yet, ``ample`` is the baseline and
        wakes nobody. A same-level step of decline (``worsened``, rfc-resource-control.md
        §4.2) wakes once per token and is charged to the posture rate entry like a
        level change. That hourly budget is one wake per patrol tick, so it caps a
        flapping value's cost without quieting it; the notifier's step reference,
        which a recovery never raises, is what keeps a swing from re-waking. A growth
        step of one open item's worker tree (``worker_growth``, §4.3) wakes once per
        step and is charged to THAT item's budget.
        """
        from kiro_crew.conductor_wake import POSTURE_ITEM
        from kiro_crew.notifications import resource_pressure

        current = resource_pressure.current_posture()
        if current is None:
            return []
        level, reading = current
        found: list[irq.Observation] = []

        def wake(token: str, replaces: str, brief: str, entry: str = POSTURE_ITEM) -> None:
            if self._spend(conductor_key, entry, token, replaces=replaces):
                # Unique per wake: the kernel masks a key for ``realert_secs``, and
                # tight -> ample -> tight inside that window is two changes.
                found.append(
                    irq.Observation(
                        # The entry too: two workers' growth in one tick share a stamp.
                        f"{entry}:{token}:{time.time():.3f}",
                        irq.Severity.WAKE,
                        f"[work-ledger wake] {brief}",
                        irq.ResetsOn.NEVER,
                    )
                )

        if level != "ample" or any(
            self._budget.already_woke(
                conductor_key, POSTURE_ITEM, f"{_POSTURE_KEY}:{other}", watcher=self._watcher
            )
            for other in ("tight", "critical")
        ):
            wake(
                f"{_POSTURE_KEY}:{level}",
                f"{_POSTURE_KEY}:",
                f"host posture is {level} ({reading})",
            )
        worse = resource_pressure.worsened()
        if worse is not None and level != "ample":
            wake(f"{_WORSE_KEY}:{worse[0]}", f"{_WORSE_KEY}:", worse[1])
        growth = resource_pressure.worker_growth()
        for item in items:
            step = growth.get(ledger_key(item.worker_session_key or ""))
            # A remote worker's key names a peer's session, never a local tree.
            if item.is_terminal or not item.worker_session_key or item.worker_instance_id:
                continue
            if step is None:
                continue
            stamp, size_mb, share, grown_mb = step
            if grown_mb > 0:
                text = (
                    f"worker {item.item_id} grew to {size_mb / 1024:.1f} GB ({share:.0f}% of "
                    f"RAM; +{grown_mb / 1024:.1f} GB since the last wake)"
                )
            else:
                text = f"worker {item.item_id} holds {size_mb / 1024:.1f} GB ({share:.0f}% of RAM)"
            wake(f"{_GROWTH_KEY}:{stamp}", f"{_GROWTH_KEY}:", text, entry=item.item_id)
        return found

    def _item_observations(
        self,
        conductor_key: str,
        item: work_ledger.WorkItem,
        events: list[work_ledger.WorkEvent],
    ) -> list[irq.Observation]:
        """Everything about one open item that needs the conductor.

        Every observation here is ``WAKE``, and :meth:`tuning` sets the coalescing
        window to zero, so no ``WAKE`` waits out the kernel's default floor
        (``irq.DEFAULT_COALESCE_SECS``): every fresh one in a tick is delivered at
        once, in one delivery, and masked together. A report is complete the moment
        it is written, and a stall is a decision already made, so waiting would
        observe nothing further. ``WAKE`` rather than ``IMMEDIATE`` is what lets two
        reports found in one tick share that delivery; see :meth:`tuning`. These
        keys never recur anyway.
        """
        found: list[irq.Observation] = []
        remote_dispatch: bool | None = None
        # A tail longer than ``_EVENT_TAIL`` carries one extra, oldest event that is
        # only the next one's predecessor, never a wake of its own.
        first = 1 if len(events) > _EVENT_TAIL else 0
        newest_report = max(
            (i for i, e in enumerate(events) if (e.kind or "").strip() == "report"), default=-1
        )
        for index in range(first, len(events)):
            event = events[index]
            previous = events[index - 1] if index else None
            prior = ledger_wake.previous_report(events, index)
            cause = ""
            if prior is not None and ledger_wake.repeats_wait(
                prior.status, prior.text, event.status, event.text
            ):
                # The same wait as the worker's report before it, even with the
                # conductor's own decide between them. Only the newest report's
                # reason is known (the item's), so it alone is checked against the
                # cause last delivered: a new reason is news.
                if index != newest_report or self._budget.already_woke(
                    conductor_key,
                    item.item_id,
                    ledger_wake.cause_token(event.status, item.reason),
                    watcher=self._watcher,
                ):
                    continue
            elif previous is not None and _repeats_status(previous, event):
                # Same status as the report just before: the conductor already woke
                # on that one (``ledger_wake.repeats_status``).
                continue
            if index == newest_report and (event.status or "").strip() in ("blocked", "question"):
                cause = ledger_wake.cause_token(event.status, item.reason)
            if remote_dispatch is None and (event.status or "").strip() in (
                WORK_REMOTE_DISPATCH_STATUSES
            ):
                # Only a preview status pays for the switch's config read.
                remote_dispatch = work_preview.remote_dispatch()
            if not ledger_wake.is_actionable_event(
                event.kind, event.status, remote_dispatch=bool(remote_dispatch)
            ):
                continue
            # Keyed on the event's content-addressed id, which is why these never
            # reset on a revision: the key already cannot recur, and clearing it
            # when some OTHER item reports would re-fire a wake this one already
            # delivered.
            if not self._spend(conductor_key, item.item_id, event.id, cause=cause):
                continue
            found.append(
                irq.Observation(
                    f"{_REPORT_KEY}:{event.id}",
                    irq.Severity.WAKE,
                    ledger_wake.wake_brief(
                        item_id=item.item_id,
                        status=event.status or "",
                    ),
                    irq.ResetsOn.NEVER,
                )
            )

        undelivered = (self._listed if runtime_fabric_on() else work_ledger).read_undelivered(
            conductor_key, item
        )
        if undelivered is not None:
            # The worker tried to report and the harness never delivered the call, so
            # there is no report event to wake on and the silence would otherwise read
            # as a stall. Keyed on the failed call's own stamp: a second failure later
            # is news, a re-read of the same one is not.
            token = f"{_UNDELIVERED_KEY}:{undelivered['at']}"
            if self._spend(conductor_key, item.item_id, token, replaces=f"{_UNDELIVERED_KEY}:"):
                found.append(
                    irq.Observation(
                        f"{_UNDELIVERED_KEY}:{item.item_id}:{undelivered['at']}",
                        irq.Severity.WAKE,
                        ledger_wake.undelivered_wake_brief(
                            item_id=item.item_id, tool=undelivered["tool"]
                        ),
                        irq.ResetsOn.NEVER,
                    )
                )

        found.extend(self._deliverable_observations(conductor_key, item))

        if work_ledger.is_recheck_due(item):
            # The conductor's ``pending`` verdict named when to look again. Keyed on that
            # time: a re-read never wakes twice, a later verdict with a new time can.
            token = f"{_RECHECK_KEY}:{item.pending_wake_at}"
            if self._spend(conductor_key, item.item_id, token, replaces=f"{_RECHECK_KEY}:"):
                found.append(
                    irq.Observation(
                        f"{_RECHECK_KEY}:{item.item_id}:{item.pending_wake_at}",
                        irq.Severity.WAKE,
                        ledger_wake.recheck_brief(item_id=item.item_id),
                        irq.ResetsOn.NEVER,
                    )
                )

        running, closed, looping, held = work_ledger.item_liveness(
            conductor_key,
            item,
            running=self._worker_running,
            closed=self._worker_closed,
            looping=self._worker_looping,
            held=self._worker_loop_held,
        )
        # An open ``ask`` record says the conductor is waiting on a person for this
        # item, so its silence is not the worker's to explain. The board's own
        # ``stale`` flag is left alone, and a closed worker session still raises.
        waits_on_person = bool(item.ask) and not closed
        not_started = (self._listed if runtime_fabric_on() else work_ledger).not_started_at(
            conductor_key, item
        )
        if not waits_on_person and work_ledger.is_stale(
            item,
            worker_running=running,
            worker_closed=closed,
            worker_looping=looping,
            worker_loop_held=held,
            not_started=bool(not_started),
        ):
            # The whole liveness conjunction is ``is_stale``'s, not this module's:
            # quiet past the window -- or the worker's session gone, which needs no
            # window -- AND the worker not running AND its last word still leaving the
            # move with it. Restating any part of it here would be a second copy of a
            # shipped rule. The token is the stall's episode
            # (``ledger_wake.stall_episode``), not the last report's stamp: a
            # ``progress`` that keeps the status is not a second stall.
            episode = ledger_wake.stall_episode(
                item,
                events,
                closed=closed,
                handed_back=work_ledger._decided_after_report(item),
            )
            ended = worker_ended.by_person(item)
            if ended is not None:
                # Each Stop or close is its own stall, with its own words.
                episode = f"{episode}:{ended.event_id}"
            if not_started:
                # Each failed start is its own stall: the conductor may have retried it.
                episode = f"{episode}:{not_started}"
            token = f"{_STALL_KEY}:{episode}"
            if self._spend(conductor_key, item.item_id, token, replaces=f"{_STALL_KEY}:"):
                found.append(
                    irq.Observation(
                        # The episode, not the report stamp: the kernel masks a key
                        # for ``realert_secs``, so a re-armed stall needs a new one.
                        f"{_STALL_KEY}:{item.item_id}:{episode}",
                        irq.Severity.WAKE,
                        ledger_wake.stall_brief(
                            item_id=item.item_id,
                            status=item.status,
                            closed=closed,
                            not_started=bool(not_started),
                            background_launch_secs=self._background_secs(item, closed),
                            ended_by_person=ended.field if ended is not None else "",
                        ),
                        irq.ResetsOn.NEVER,
                    )
                )
        return found

    def _deliverable_observations(
        self, conductor_key: str, item: work_ledger.WorkItem
    ) -> list[irq.Observation]:
        """One wake for the deliverables reported since the last one, whatever the status.

        Keyed on the newest row's ``seq``, so a re-read never wakes twice and the next
        file does. Several rows that landed before this tick share one wake: the push
        holds such a report for the batch window (``conductor_wake._fire``). The brief
        names counts and ``seq`` numbers only; the paths are read from the item.
        """
        rows = item.deliverables
        if not rows:
            return []
        newest = rows[0]["seq"]
        prefix = f"{_DELIVERABLE_KEY}:"
        last = self._budget.delivered_seq(conductor_key, item.item_id, watcher=self._watcher)
        if newest <= last:
            return []
        fresh = [row["seq"] for row in rows if row["seq"] > last]
        if not self._spend(
            conductor_key, item.item_id, f"{prefix}{newest}", replaces=prefix, delivered=newest
        ):
            return []
        return [
            irq.Observation(
                f"{_DELIVERABLE_KEY}:{item.item_id}:{newest}",
                irq.Severity.WAKE,
                ledger_wake.deliverable_brief(
                    item_id=item.item_id,
                    new=len(fresh),
                    first_seq=min(fresh),
                    not_held=(newest - last) - len(fresh),
                    last_seq=newest,
                    status=item.status or "",
                ),
                irq.ResetsOn.NEVER,
            )
        ]

    def _background_secs(self, item: work_ledger.WorkItem, closed: bool) -> float | None:
        """The stall text's background-launch age for a local, open worker, or None.

        A remote item's key names nothing in this gateway, and a closed session has
        no harness left to ask. A resolver that raises answers None: this is text,
        and a read must not fail the tick.
        """
        key = item.worker_session_key or ""
        if self._worker_background is None or closed or item.worker_instance_id or not key:
            return None
        try:
            secs = self._worker_background(key)
        except Exception:
            return None
        if isinstance(secs, bool) or not isinstance(secs, (int, float)):
            return None
        return float(secs)

    def _spend(
        self,
        conductor_key: str,
        item_id: str,
        token: str,
        *,
        replaces: str = "",
        cause: str = "",
        delivered: int = 0,
    ) -> bool:
        """Whether this item may wake now, charging the budget if it does.

        A *token* that already woke the conductor never wakes it again while the item
        is open. The kernel masks its key for ``realert_secs`` only,
        and this probe re-reads the same events and the same silence on every tick, so
        the kernel cannot be the dedupe here.

        The same check is what makes the budget count DISTINCT wakes: a re-read never
        reaches it, so an unchanged fact cannot burn the hour's allowance and swallow
        a genuinely new report on the same item.

        A charge that does not persist refuses the wake. The alternative reads as the
        safer one and is not: an unwritable rate file leaves every later tick reading
        an unspent budget, so waking anyway removes the ceiling entirely rather than
        costing one extra wake. Refusing costs the conductor its event-driven wakes
        while the file cannot be written, and its plain timer still runs the goal.
        """
        if self._budget.already_woke(conductor_key, item_id, token, watcher=self._watcher):
            return False
        if self._room <= 0:
            return False
        if not self._budget.within_rate_limit(conductor_key, item_id):
            logger.debug(
                "work-ledger probe: item %s is over its wake budget; folding forward",
                item_id,
            )
            return False
        if not self._budget.note_wake(
            conductor_key,
            item_id,
            token=token,
            replaces=replaces,
            watcher=self._watcher,
            cause=cause,
            delivered=delivered,
        ):
            logger.warning(
                "work-ledger probe: item %s's wake could not be charged; folding "
                "forward rather than waking uncounted",
                item_id,
            )
            return False
        self._room -= 1
        return True


#: How long an unchanged board read may be served again without reading the store.
#: Only a backstop: a store write in this process moves ``change_mark``, and one in
#: another process renames a file into the directory and moves its mtime. This bounds
#: an edit that does neither (a file rewritten in place by hand). Six patrol ticks.
_REUSE_MAX_AGE_SECS = 1800.0

#: A read is kept for reuse only when the store's directories last changed at least
#: this long before it started. A write in the same mtime tick as the stat would
#: otherwise leave the mtime unmoved and be missed (git's "racy" rule).
_RACY_SECS = 2.0

#: Boards whose last read is kept, oldest read dropped first, and the items
#: all kept reads may hold together. The same budgets as the store's listing memo
#: (``work_ledger_store._LISTING_MEMO_BOARDS`` / ``_LISTING_MEMO_ITEMS``): a board too
#: big for that memo is not kept here either.
_KEPT_BOARDS = 256
_KEPT_ITEMS = 10_000


@dataclasses.dataclass(frozen=True)
class _BoardRead:
    """One read of a board. Shared between ticks: callers must not mutate it."""

    items: list[work_ledger.WorkItem]
    all_readable: bool
    #: Each OPEN item's event tail, by item id.
    tails: dict[str, list[work_ledger.WorkEvent]]
    mark: int
    signature: tuple[int, int]
    read_at: float


_BOARD_READS: OrderedDict[str, _BoardRead] = OrderedDict()
_BOARD_READS_LOCK = threading.Lock()


def _read_board(key: str) -> _BoardRead | None:
    """*key*'s items and each open item's event tail, or ``None`` for no readable ledger.

    Serves the last read again while nothing could have written the store since:
    the same ``change_mark`` (every write here), the same directory mtimes (a file
    renamed in by another process), and younger than :data:`_REUSE_MAX_AGE_SECS`.
    Liveness, undelivered reports and staleness are not part of it; the caller
    still judges those every tick.
    """
    started = time.time()
    mark = work_ledger.change_mark(key)
    signature: tuple[int, int] | None
    try:
        items_dir = work_ledger.items_dir(key)
        signature = (items_dir.parent.stat().st_mtime_ns, items_dir.stat().st_mtime_ns)
    except OSError:
        items_dir, signature = None, None
    slot = str(items_dir) if items_dir is not None else ""
    with _BOARD_READS_LOCK:
        kept = _BOARD_READS.get(slot)
    if (
        kept is not None
        and kept.mark == mark
        and kept.signature == signature
        and 0 <= started - kept.read_at < _REUSE_MAX_AGE_SECS
    ):
        return kept

    # After the stat, not before: a listing that joins a walk begun earlier gets that
    # walk's result, which can predate a write by another process the stat already
    # saw. With no walk in flight now, any walk this read leads or joins began after
    # the stat. ``work_ledger_store.list_work_items`` keys its walks the same way.
    with work_ledger._LISTINGS_LOCK:
        fresh_walk = slot not in work_ledger._LISTINGS
    if work_ledger.read_conductor(key) is None:
        with _BOARD_READS_LOCK:
            _BOARD_READS.pop(slot, None)
        return None
    items = work_ledger.list_work_items(key)
    # How many item files EXIST, against how many were readable. ``list_work_items``
    # skips a torn file so one bad item cannot hide the rest, which is right for a
    # board and wrong for the "every item is closed" wake: if the only OPEN item
    # is the unreadable one, every item this tick can see is closed, and the
    # wake would tell the conductor its board is done while work is still live.
    try:
        stored = sum(1 for _ in (items_dir or work_ledger.items_dir(key)).glob("it_*.json"))
    except OSError:
        stored = len(items)
    tails = {
        # One event past the tail, read only as the oldest event's predecessor:
        # without it a repeat rolling into the oldest slot reads as news.
        item.item_id: work_ledger.read_events(key, item.item_id, limit=_EVENT_TAIL + 1)
        for item in items
        if not item.is_terminal
    }
    read = _BoardRead(items, stored <= len(items), tails, mark, signature or (0, 0), started)
    # An item file the listing could not read once is retried next tick rather than
    # kept missing, and so is an empty tail: every item's log starts with its ``create`` event, so an empty
    # one is a read that failed (``read_events`` answers ``[]`` for an I/O error).
    # An empty listing is not kept either: it is also what a failed scan returns,
    # and an empty board costs little to read again.
    keep = (
        fresh_walk
        and bool(items)
        and read.all_readable
        and all(tails.values())
        and signature is not None
        and started - max(signature) / 1e9 >= _RACY_SECS
    )
    with _BOARD_READS_LOCK:
        _BOARD_READS.pop(slot, None)
        if keep and len(items) <= _KEPT_ITEMS:
            _BOARD_READS[slot] = read
            kept_items = sum(len(r.items) for r in _BOARD_READS.values())
            while len(_BOARD_READS) > _KEPT_BOARDS or kept_items > _KEPT_ITEMS:
                kept_items -= len(_BOARD_READS.popitem(last=False)[1].items)
    return read


def board_change_mark(conductor_key: str) -> int:
    """The store's in-process change mark for *conductor_key*'s board: moves on every
    write here. In memory, no file read."""
    return work_ledger.change_mark(conductor_key)


def ledger_gone(conductor_key: str) -> bool:
    """Whether *conductor_key* holds no readable work ledger. Blocking file read."""
    return work_ledger.read_conductor(conductor_key) is None


def event_statuses(conductor_key: str, item_id: str) -> dict[str, str]:
    """*item_id*'s recent event ids and their statuses, the tail this probe reads.
    Read-only; ``{}`` on any doubt."""
    try:
        events = work_ledger.read_events(conductor_key, item_id, limit=_EVENT_TAIL + 1)
    except Exception:  # noqa: BLE001 - a lookup for a label must not fail its caller
        return {}
    return {str(e.id): str(e.status or "") for e in events}


def has_open_items(conductor_key: str) -> bool:
    """Whether *conductor_key*'s ledger holds at least one non-terminal item.

    What the AutoNudge timer asks before it lets a spent cycle cap or runtime
    budget end a work-ledger watch. Positive evidence only: an unreadable ledger,
    or a torn item file ``list_work_items`` skips, answers False, so doubt leaves
    the loop's own bound in force rather than lifting it, because doubt must not
    keep a watch running past its bound. Read-only; blocking file
    reads, so call it off the event loop.
    """
    try:
        return any(not item.is_terminal for item in work_ledger.list_work_items(conductor_key))
    except Exception:  # noqa: BLE001 - a read fault must leave the bound in force
        logger.debug("work-ledger probe: open-items read failed for %s", conductor_key)
        return False


def last_activity_ts(conductor_key: str, *, not_after: float | None = None) -> float | None:
    """When *conductor_key*'s ledger last moved, as epoch seconds, or ``None``.

    The newest event across every item, open or closed. Every item write appends
    exactly one event (a report, a create, a bind, a decide, a verdict, a close, a
    person's steer), so this is the ledger's last activity. What the AutoNudge timer
    measures a work-ledger watch's runaway backstop from. A stamp later than
    *not_after* is skipped, so one untrusted stamp cannot hide the others. ``None``
    when no event stamp could be read; the caller then keeps the loop's age as the
    measure, so doubt never keeps a watch running longer than it would have run
    before. Read-only; blocking file reads, so call it off the event loop.
    """
    try:
        newest: float | None = None
        for item in work_ledger.list_work_items(conductor_key):
            for event in work_ledger.read_events(conductor_key, item.item_id):
                stamp = work_ledger.parse_stamp(event.ts)
                if stamp is None or (not_after is not None and stamp.timestamp() > not_after):
                    continue
                if newest is None or stamp.timestamp() > newest:
                    newest = stamp.timestamp()
        return newest
    except Exception:  # noqa: BLE001 - a read fault leaves the age as the measure
        logger.debug("work-ledger probe: last-activity read failed for %s", conductor_key)
        return None


def worker_report_revision(items: list[work_ledger.WorkItem]) -> str:
    """A digest of each item's newest WORKER report: the one rule both readers share.

    The quiet floor (:attr:`WorkLedgerProbe.revision`) and the person-wait hold
    (:func:`person_wait_fingerprint`) both ask "has a worker said anything since the
    conductor last looked?", so both read this. Worker-owned fields only, not the
    event tail: the conductor's own writes are things it already knows, and eight of
    them would push the newest report out of a tail. Every report moves
    ``last_report_at``, so a report that repeats the last one still counts. A ledger
    with no report yet answers :data:`_NO_REPORTS`, never empty.
    """
    newest_report: dict[str, str] = {}
    for item in items:
        if item.last_report_at:
            newest_report[item.item_id] = json.dumps(
                [item.last_report_at, item.last_report_status, item.summary], default=str
            )
    return ledger_wake.revision(newest_report) or _NO_REPORTS


def person_wait_fingerprint(
    conductor_key: str, *, worker_closed: Callable[[str], bool] | None = None
) -> str | None:
    """The ledger's fingerprint when every open item waits on a person, else ``None``.

    What the AutoNudge timer asks before a work-ledger watch spends a turn: an open
    item that is ``blocked`` or ``question`` with a ``reason`` of ``approval`` or
    ``needs_human``, or a ``human_approval`` bar with no worker step left
    (:func:`_awaits_approval_answer`), cannot move until someone acts, and when every
    open item is one, the patrol has nothing to read that its last turn did not. The
    fingerprint IS :func:`worker_report_revision`, the digest the quiet floor uses, so
    a worker's report -- even one that stays blocked, because ``last_report_at`` moves
    -- changes it and the conductor's own writes do not. The timer holds only while it equals the
    copy taken at the loop's last delivered turn (``ledger_seen_fp``), which the timer
    keeps apart from the floor's ``ledger_delivered_revision`` because the two are
    forgotten at different times: the hold's copy is read at the top of the tick and
    cleared when a cycle never starts, fails, or a person presses Nudge.

    An item whose worker session is gone (*worker_closed*) is not a wait on a person:
    nobody is left to answer its approval, so the patrol must run and the probe's
    stall wake must reach the conductor. A ``human_approval`` bar with no worker step
    left is the exception: the person answers it, not the worker. A worker's
    ``work_report`` / ``work_brief`` that never reached the ledger
    (:func:`kiro_crew.work_ledger.read_undelivered`) moves no report field, so its
    record is folded into the fingerprint: each new failure releases the hold once,
    for the probe's undelivered wake.

    Positive evidence only, like :func:`has_open_items`: no open item, a torn item
    file, an unreadable header or a read that raises all answer ``None``, so doubt
    leaves the loop firing as it always has. Blocking file reads; call it off-loop.
    """
    try:
        record = work_ledger.read_conductor(conductor_key)
        if record is None:
            return None
        items = work_ledger.list_work_items(conductor_key)
        stored = sum(1 for _ in work_ledger.items_dir(conductor_key).glob("it_*.json"))
        if stored > len(items):
            return None
        open_items = [item for item in items if not item.is_terminal]
        if not open_items:
            return None
        if not all(_holds_as_person_wait(item) for item in open_items):
            return None
        remote = [item for item in open_items if item.worker_instance_id]
        if remote and not (
            work_preview.remote_dispatch()
            and all(work_ledger.remote_pull_fresh(conductor_key, item) for item in remote)
        ):
            # A remote worker's reports reach this board through the pull the
            # patrol tick runs before this read (``remote_puller.pull_on_patrol``).
            # While its last pull is fresh the fields here stand for the peer's and
            # a new report moves the fingerprint like a local one. A stale, failed
            # or missing pull, or the switch off (no pull), could hold the patrol
            # past the report that moves the item, so the patrol runs instead: the
            # liveness fallback.
            return None
        closed = worker_closed or _always_open
        if any(
            not _awaits_approval_answer(item) and _worker_gone(conductor_key, item, closed)
            for item in open_items
        ):
            return None
        # A worker whose report the harness never delivered has news the report
        # fields do not carry, so its record joins the fingerprint: a new failure
        # releases the hold for the tick that brings it, and the patrol holds again
        # once that turn has seen it.
        undelivered: dict[str, str] = {}
        for item in open_items:
            lost = work_ledger.read_undelivered(conductor_key, item)
            if lost is not None:
                undelivered[item.item_id] = lost["at"]
        revision = worker_report_revision(items)
        if undelivered:
            revision = f"{revision}|undelivered:{ledger_wake.revision(undelivered)}"
        # The host posture is news no report carries either (rfc-host-memory-guard.md
        # §5.2): a level change, a further fall at the level, or an open item's
        # worker growth step releases the hold for the tick that wakes on it.
        from kiro_crew.notifications import resource_pressure

        posture = resource_pressure.current_posture()
        if posture is None:
            return revision
        growth = resource_pressure.worker_growth()
        steps = {
            item.item_id: growth[key][0]
            for item in open_items
            if not item.worker_instance_id
            and (key := ledger_key(item.worker_session_key or "")) in growth
        }
        worse = resource_pressure.worsened()
        revision = f"{revision}|posture:{posture[0]}:{worse[0] if worse else ''}"
        return f"{revision}|growth:{ledger_wake.revision(steps)}" if steps else revision
    except Exception:  # noqa: BLE001 - a read fault must never hold a patrol
        logger.debug("work-ledger probe: person-wait read failed for %s", conductor_key)
        return None


def _awaits_approval_answer(item: work_ledger.WorkItem) -> bool:
    """Whether *item* is a ``human_approval`` bar with no worker step left: its worker
    reported ``done``, or no worker was ever bound or reported, and no verdict other
    than ``pending`` is recorded. Only the person's answer moves it, so it waits on
    the person whatever its worker's session does (``accept_eval`` reads it
    ``pending`` until then). A worker still at work is not this: its own next report,
    or its stall, is what the patrol watches for. Nor is a bar with a ``pass`` or
    ``fail`` verdict: the person answered, and closing it or sending the worker back
    is the conductor's next turn."""
    if item.acceptance.get("kind") != "human_approval":
        return False
    if item.verdict not in (None, "pending"):
        return False
    if item.status == "done":
        return True
    return item.status is None and not item.worker_session_key and not item.worker_instance_id


def _holds_as_person_wait(item: work_ledger.WorkItem) -> bool:
    """Whether open *item* waits on a person for the hold: a worker's ``blocked`` /
    ``question`` naming one (:data:`WORK_BLOCKED_REASONS`), or a ``human_approval``
    bar awaiting the person's answer (:func:`_awaits_approval_answer`). The ask gate
    (:func:`person_wait_asked`) still requires the conductor relayed each one."""
    if item.status in WORK_REASON_STATUSES and item.reason in WORK_BLOCKED_REASONS:
        return True
    return _awaits_approval_answer(item)


def _worker_gone(
    conductor_key: str, item: work_ledger.WorkItem, closed: Callable[[str], bool]
) -> bool:
    """Whether *item*'s worker session is gone. A remote item answers from its stored
    pull record (``remote_liveness``), never from this gateway's slot table, where
    the peer's key names nothing."""
    remote = work_ledger.remote_liveness(conductor_key, item)
    if remote is not None:
        return remote[1]
    return closed(item.worker_session_key or "")


def _conductor_key(raw: object) -> str:
    """The conductor session key named by a watch's config message."""
    text = raw if isinstance(raw, str) else ""
    try:
        config = json.loads(text) if text.strip() else None
    except ValueError as exc:
        raise ValueError(f"work-ledger watch config is not JSON: {exc}") from exc
    if not isinstance(config, dict):
        raise ValueError("work-ledger watch config must be a JSON object")
    key = str(config.get("conductor") or "").strip()
    if not key:
        raise ValueError("work-ledger watch config needs a 'conductor' session key")
    return key


def person_wait_asked(conductor_key: str) -> bool:
    """Whether the conductor relayed every open item's question with a current ``ask``.

    The person-wait hold's second half. The Board lists a person wait only with a
    current ``ask`` record (``work_vocab.ask_is_current``: no report after the newest
    ``ask`` event), so the hold does too: a question the conductor has not relayed,
    or one a newer report superseded, is still the conductor's, and holding its
    patrol would stall the crew while the Board says nothing needs the person.

    Kept apart from :func:`person_wait_fingerprint` on purpose: the fingerprint
    covers worker-owned fields only, so the conductor's own ``work_ask_record`` write
    in the relay turn does not move it, and the next tick can hold at once.
    Positive evidence only: a read that raises answers False, so doubt never holds.
    Blocking file reads; call it off-loop.
    """
    try:
        open_items = [
            item for item in work_ledger.list_work_items(conductor_key) if not item.is_terminal
        ]
        return bool(open_items) and all(
            item.ask
            and ask_is_current(
                [
                    event.to_dict()
                    for event in work_ledger.read_events(
                        conductor_key, item.item_id, limit=_ASK_TAIL
                    )
                ]
            )
            for item in open_items
        )
    except Exception:  # noqa: BLE001 - a read fault must not hold the patrol
        logger.debug("work-ledger probe: ask read failed for %s", conductor_key)
        return False


def floor_facts(
    conductor_key: str,
    *,
    ledger_idle: bool,
    running: Callable[[str], bool],
    closed: Callable[[str], bool],
    looping: Callable[[str], bool],
    held: Callable[[str], bool],
    failing: Callable[[str], bool],
    now: datetime | None = None,
) -> ledger_floor_check.FloorFacts:
    """*conductor_key*'s open items as quiet-floor check facts. BLOCKING; never raises.

    The input of :func:`kiro_crew.probes.ledger_floor_check.decide`. A read it cannot
    complete answers ``FloorFacts(error=...)``, so the floor turn is spent.
    """
    try:
        return _floor_facts(
            conductor_key,
            ledger_idle=ledger_idle,
            running=running,
            closed=closed,
            looping=looping,
            held=held,
            failing=failing,
            now=now or datetime.now().astimezone(),
        )
    except Exception as exc:  # noqa: BLE001 - a read fault must spend the turn
        logger.debug("work-ledger probe: floor facts failed for %s", conductor_key, exc_info=True)
        return ledger_floor_check.FloorFacts(
            conductor_key, ledger_idle, error=f"read failed: {type(exc).__name__}"
        )


def _floor_facts(
    conductor_key: str,
    *,
    ledger_idle: bool,
    running: Callable[[str], bool],
    closed: Callable[[str], bool],
    looping: Callable[[str], bool],
    held: Callable[[str], bool],
    failing: Callable[[str], bool],
    now: datetime,
) -> ledger_floor_check.FloorFacts:
    if not conductor_key or work_ledger.read_conductor(conductor_key) is None:
        return ledger_floor_check.FloorFacts(conductor_key, ledger_idle, error="no readable ledger")
    items = work_ledger.list_work_items(conductor_key)
    stored = sum(1 for _ in work_ledger.items_dir(conductor_key).glob("it_*.json"))
    if stored > len(items):
        # ``list_work_items`` skips a torn file; the item it hid may be the stalled one.
        return ledger_floor_check.FloorFacts(
            conductor_key, ledger_idle, error="an item file is unreadable"
        )
    conductor_alive = not closed(conductor_key)
    facts: list[ledger_floor_check.ItemFacts] = []
    for item in items:
        if item.is_terminal:
            continue
        is_running, is_closed, is_looping, is_held = work_ledger.item_liveness(
            conductor_key, item, running=running, closed=closed, looping=looping, held=held
        )
        # Same exemption as the probe's stall wake: an open ``ask`` waits on a person.
        waits_on_person = bool(item.ask) and not is_closed
        created = work_ledger.parse_stamp(item.created_at) if item.created_at else None
        facts.append(
            ledger_floor_check.ItemFacts(
                item_id=item.item_id,
                status=item.status,
                verdict=item.verdict,
                worker_owns_move=work_ledger._worker_owns_next_move(item),
                stale=not waits_on_person
                and work_ledger.is_stale(
                    item,
                    worker_running=is_running,
                    worker_closed=is_closed,
                    worker_looping=is_looping,
                    worker_loop_held=is_held,
                    not_started=bool(work_ledger.not_started_at(conductor_key, item)),
                    now=now,
                ),
                orphaned=work_ledger.is_orphaned(item, conductor_slot_exists=conductor_alive),
                pending_overdue=work_ledger.is_pending_overdue(item, now=now),
                report_undelivered=work_ledger.read_undelivered(conductor_key, item) is not None,
                budget_secs=ledger_floor_check.budget_secs(item.decision),
                elapsed_secs=(now - created).total_seconds() if created is not None else None,
                worker_running=is_running,
                worker_closed=is_closed,
                worker_looping=is_looping,
                worker_loop_held=is_held,
                # A remote worker's loops live on its peer; ``item_liveness`` already
                # answers it as not looping, so this cannot make it quieter.
                worker_loop_failing=(
                    False
                    if item.worker_instance_id
                    else bool(failing(item.worker_session_key or ""))
                ),
            )
        )
    return ledger_floor_check.FloorFacts(conductor_key, ledger_idle, tuple(facts))
