"""A subscriber on the crew-log bus: the ``work`` fold moved -> fire its conductor's loop.

THREE TRIGGERS, EACH A WORKER THAT SPOKE OR COULD NOT. A conductor is pulled forward when
the ``work`` fold advances on the crew-log bus -- a worker's ``work/recorded`` report
landed and was folded -- and only when that report's status is one the conductor must
act on (:func:`~kiro_crew.work_vocab.wake_statuses`: ``done``, ``blocked``,
``question``, and ``reply`` while ``work_ledger.remote_dispatch`` is on) or when the
report added a ``deliverable`` row, whatever its status, which always waits out the
batch window (:meth:`_Registry.note_seqs`). And it is pulled forward when a worker's
``work_report`` / ``work_brief`` call never reached the ledger because the harness could not deliver it
(:func:`wake_for_undelivered_report`, :mod:`kiro_crew.work_ledger_undelivered`): the
worker meant to say something, and the conductor would otherwise hear nothing at all.
The same push follows a worker's turn that ended in an error before its prompt reached
the agent (:func:`kiro_crew.undelivered_call_watch.worker_turn_not_started`): it had no
way to say anything.
Nothing else here wakes anybody.

WHY NOT A TURN END OR A CLOSE. Both were triggers once, on the reading that a worker's
turn ending means it has a result. It does not: a worker that stopped to wait, that
produced nothing, or that simply reported ``progress`` ends its turn identically, and
each such push buys a cycle the gate answers quiet. So the contract is the other way
round -- a worker states why it stopped, through ``work_report``, and a turn that ends
with no report wakes nobody. A worker that crashed or went silent is still found, by the
item's own ``stale`` and ``orphaned`` flags on the conductor's patrol tick, which is also
the only thing that ever covered a worker whose process died with its slot still open.
A close carried no statement either, so it went with the turn end rather than keeping a
second gate that would have to stay in step with this one.

A PERSON'S STOP OR CLOSE IS A STATEMENT, and it is not the worker's: nothing will report
for that worker. It uses the push of an undelivered report (:mod:`kiro_crew.worker_ended`),
and the stall wake names it. A stop or close by an agent, an app or the gateway does not.

ONE HOST TRIGGER. A change of the host's combined memory-and-disk posture pulls every
watched board forward too (:func:`wake_for_posture_change`,
``docs/request-for-change/rfc-host-memory-guard.md`` §5.2); the tick's probe reads the
live posture and decides the wake, so this path also decides nothing.

A FURTHER TRIGGER IS STILL LIKELY (an item's acceptance promoted by a human, say), and
this module is where it goes: finding the conductor's loop, checking it is the right kind
and still active, and firing it is the part no trigger should own a copy of.

WHAT THE PUSH IS. :meth:`AutoNudgeService.fire_now`, and nothing else. It re-arms the
loop's own timer, so the cycle runs inside the ordinary ``_timer`` body -- the stop
sentinel, the cycle cap, the runtime budget, the approval stall and the probe gate all
apply exactly as on a scheduled tick. So this module moves a DEADLINE and decides
nothing: whether a turn is spent is still the gate's answer, read under the conductor's
own identity. The worker gains no handle on its conductor and sends it no payload.

REPORTS ARRIVING TOGETHER SHARE ONE TURN. The arm is one WINDOW ahead
(:func:`wake_batch_secs`), not at once, and a report landing while that window is open
rides the tick already armed instead of arming a second one. The tick reads the ledger
when it runs, so it sees every report that reached it, and the probe folds all of them
into one delivered wake. A conductor whose workers finish together is therefore woken
once and told about all of them, rather than once per report for a board each turn
re-reads whole. The window only ever moves WHEN a report is read: whatever misses the
tick is read by the next one, and the loop's own scheduled tick reads the ledger
regardless. A report from the only item that can still report waits out no window
(:meth:`_Registry.reports_alone`): nobody is left to share the turn with.

WHAT IT KNOWS, AND WHERE FROM. Only what the ``work`` fold's rendered board says. A
:class:`~kiro_crew.crew_log.bus.FoldAdvanced` for ``(slot, <board>, "work")`` carries the
whole board: each item's ``last_report_at`` and its status. The event's ``key`` IS the
conductor's slot, because a worker's ``work/recorded`` entry names the conductor's board
(:func:`~kiro_crew.crew_log.projection._work_bind_slot`), so the bus side reads no
binding file and this module reads no store at all. What one event does not say is WHICH
item moved, so the :class:`_Registry` keeps the previous board's ``last_report_at`` per
item and diffs: an item whose stamp changed is a worker that reported; a board whose
stamps are all unchanged moved on a conductor's own write (``create``, ``bind``,
``decide``, ``close``) and pushes nothing, which is also what keeps a nested conductor's
own bookkeeping from spending its PARENT's budget.

WHAT A FAILURE COSTS. Nothing that needs recovering. ``fire_now`` refuses with 404 (the
loop is not registered), 409 (not active) or 409 (mid-fire); each is logged at DEBUG and
dropped, because the conductor's scheduled tick runs the identical gate over the
identical store a cadence later and sees the same ledger. A bus event is not retained
either (:mod:`kiro_crew.crew_log.bus` says why), so this module never retries: the tick
is the fallback, and a push is only ever an early one.

ONE SUBSCRIPTION PER WATCHED BOARD. Each board whose conductor has an active work-ledger
loop gets its own keyed subscription, ``(slot, <board>, "work")``, joined with
``baseline=True`` (:func:`_join`): the bus hands it the board as it stands, then only
newer revisions. That baseline is the board's first sight, so the first report after a
restart or a loop just armed is diffed against the board as it stood. The
subscriptions follow the service's loop table (:func:`install`,
:func:`sync_subscriptions`): a board is disposed the moment its loop ends, and all of
them when the service stops.

TWO SIDES OF THE EVENT LOOP. The bus fans out on the eager fold worker's thread, so
:func:`_observe_event` does nothing there but copy the board's stamps out of the event
and hand them to the service's loop; the registry and the loop table are read and written
ON that loop only.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import os
import time
from typing import Any, Callable

from kiro_crew import ledger_wake, work_preview
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.work_vocab import (
    WORK_FOLD_NAME,
    WORK_REMOTE_DISPATCH_STATUSES,
    wake_statuses,
)

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------- #
# The registry: what the ``work`` fold last said about each board
# --------------------------------------------------------------------------- #


class _Registry:
    """Per board, each item's report stamp as the ``work`` fold last rendered it.

    LOOP-CONFINED: every method is called on the service's event loop, from the coroutine
    the bus subscriber schedules there. That is what lets it consult the loop table
    without a lock of its own and keep its bound honest.

    THE BOUND. A board is retained only while its conductor has an active work-ledger
    loop (:func:`work_ledger_loop_id`). An event for a board nobody is watching is read
    and dropped, and every observation and every subscription sync ends with a sweep
    (:meth:`sweep`) that drops each retained board whose loop has since ended -- a
    conductor whose last ``close`` was folded while its loop still ran, and whose loop
    then reached its cap, leaves on that loop-table change rather than on a further
    write to its own. So the table holds at most the boards of the loops active at the
    last sweep, which the service bounds, and the service's ``stop`` clears it outright.
    Items per board are bounded by the fold itself (``WORK_ITEM_LIMIT``).

    ``live`` holds, per board, the ids of the items a report can still come from
    (:func:`_board_live`). It sits beside the stamps under the same bound: a board
    leaves both tables together.
    """

    def __init__(self) -> None:
        self.boards: "dict[str, dict[str, str]]" = {}
        self.live: "dict[str, set[str]]" = {}
        self.seqs: "dict[str, dict[str, int]]" = {}

    def forget(self, board: str) -> None:
        self.boards.pop(board, None)
        self.live.pop(board, None)
        self.seqs.pop(board, None)

    def note_seqs(
        self, board: str, seqs: "dict[str, int]", order: "list[str] | None"
    ) -> "list[str]":
        """Record each item's newest deliverable ``seq``; the items whose ``seq`` rose.

        Compared against the last recorded number, not the newest report's stamp, so a
        plain report folded into the same publication cannot hide a new row. With
        nothing held for *board* this is first sight: it records and names nothing.
        *order* as for :meth:`note_live`: ``None`` is the whole board, a list a delta.
        """
        held = self.seqs.get(board)
        if held is None:
            if order is None:
                self.seqs[board] = dict(seqs)
            return []
        named = None if order is None else set(order)
        kept = held if named is None else {i: n for i, n in held.items() if i in named}
        risen = [item_id for item_id, seq in seqs.items() if seq > kept.get(item_id, 0)]
        self.seqs[board] = dict(seqs) if order is None else {**kept, **seqs}
        return risen

    def note_live(self, board: str, flags: "dict[str, bool]", order: "list[str] | None") -> None:
        """Record which of *board*'s items can still report.

        *flags* maps each item the news carried to whether a report can still come from
        it. With *order* ``None`` the news is the whole board and replaces what was held.
        With an *order* it is a delta: the changed items are updated and the held set is
        cut to the ids the board still names. A delta with nothing held records nothing,
        because it does not say what the items it left out are; the next whole board does.
        """
        if order is None:
            self.live[board] = {item_id for item_id, on in flags.items() if on}
            return
        held = self.live.get(board)
        if held is None:
            return
        named = set(order)
        kept = {item_id for item_id in held if item_id in named and item_id not in flags}
        kept.update(item_id for item_id, on in flags.items() if on and item_id in named)
        self.live[board] = kept

    def reports_alone(self, board: str, item_id: str) -> bool:
        """Whether *item_id* is the only item on *board* a report can still come from.

        ``False`` for a board whose items were never recorded: with nothing known, a
        second worker may be about to report, and the window is what batches it.
        """
        live = self.live.get(board)
        return live is not None and not (live - {item_id})

    def observe(self, board: str, items: "list[_Item]") -> "tuple[bool, list[tuple[str, str]]]":
        """Record *items* for *board*.

        Returns ``(first_sight, reported)``: whether this is the first board this process
        has seen for *board*, and the ``(item_id, status)`` of each item whose stamp moved
        since the previous observation. On first sight ``reported`` is empty by
        construction -- there is nothing to diff against -- and the caller decides what
        that costs.

        The STATUS travels with the id because it is what the caller gates on, and the
        event already carries it. Reading it back from the store instead would mean a
        file read per moved item on the service's loop, and would read whatever landed
        AFTER this revision rather than the report this observation is about.
        """
        previous = self.boards.get(board)
        first = previous is None
        stamps: dict[str, str] = {}
        reported: list[tuple[str, str]] = []
        for item_id, stamp, status in items:
            if not item_id:
                continue
            stamps[item_id] = stamp
            if previous is not None and stamp and previous.get(item_id) != stamp:
                reported.append((item_id, status))
        self.boards[board] = stamps
        return first, reported

    def observe_delta(
        self, board: str, changed: "list[_Item]", order: "list[str]"
    ) -> "tuple[bool, list[tuple[str, str]]]":
        """Record a ``work`` DELTA for *board*: the *changed* items and the ids in *order*.

        The same answer :meth:`observe` gives for the whole render the delta leads to.
        An item the delta does not send rendered exactly as before, so its stamp is the
        one already held; a held id *order* does not name is gone from the board. So only
        the changed items are stamped, and the rest of the table is the held one cut to
        *order*. With nothing held for *board* this is first sight, as for a whole value,
        and the items the delta did not send are learned as their own changes arrive.
        """
        previous = self.boards.get(board)
        first = previous is None
        held = previous or {}
        stamps = {item_id: held[item_id] for item_id in order if item_id in held}
        reported: list[tuple[str, str]] = []
        for item_id, stamp, status in changed:
            if not item_id:
                continue
            stamps[item_id] = stamp
            if not first and stamp and held.get(item_id) != stamp:
                reported.append((item_id, status))
        self.boards[board] = stamps
        return first, reported

    def sweep(self, watched: "Callable[[str], bool]") -> None:
        """Forget every retained board for which *watched* answers ``False``."""
        for board in [b for b in self.boards if not watched(b)]:
            self.forget(board)


_registry = _Registry()


#: One rendered item as the registry reads it: ``(item_id, report stamp, status)``,
#: the status ``""`` when the newest report repeats the one before (:func:`_repeats_status`).
_Item = tuple[str, str, str]


def _board_items(value: Any) -> "list[_Item]":
    """The registry's view of each item of a rendered board.

    Tolerant of shape: a missing or oddly typed field reads as ``""``, because a render the fold produced is the contract and a field
    this module cannot read is a reason to push less, never to raise on the fold worker's
    thread.

    THE STAMP is :func:`_report_stamp`: ``last_report_at`` joined with a digest of what
    the report wrote, so two reports in one second still differ when either changed
    anything.
    """
    items = value.get("items") if isinstance(value, dict) else None
    out: "list[_Item]" = []
    if not isinstance(items, list):
        return out
    for item in items:
        if not isinstance(item, dict):
            continue
        item_id = item.get("item_id")
        status = item.get("status")
        stamp = _report_stamp(item)
        if _repeats_status(item) or not isinstance(status, str):
            status = ""
        out.append((item_id if isinstance(item_id, str) else "", stamp, status))
    return out


def _board_seqs(value: Any) -> "dict[str, int]":
    """Per item of a rendered board, its newest deliverable ``seq`` (``0`` for none).

    Tolerant of shape for the reason :func:`_board_items` is.
    """
    items = value.get("items") if isinstance(value, dict) else None
    out: "dict[str, int]" = {}
    if not isinstance(items, list):
        return out
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("item_id"), str):
            continue
        rows = item.get("deliverables")
        newest = rows[0] if isinstance(rows, list) and rows else None
        seq = newest.get("seq") if isinstance(newest, dict) else 0
        out[item["item_id"]] = seq if isinstance(seq, int) and not isinstance(seq, bool) else 0
    return out


def _repeats_status(item: "dict[str, Any]") -> bool:
    """Whether *item*'s newest report says the same status as the event before it.

    Such a report pushes nothing (:func:`~kiro_crew.ledger_wake.repeats_status`); its
    status is read as ``""``, which no wake status matches.
    """
    events = item.get("events")
    if not isinstance(events, list):
        return False
    rows = [event for event in events if isinstance(event, dict)]
    for index in range(len(rows) - 1, 0, -1):
        if rows[index].get("kind") == "report":
            before = rows[index - 1]
            if runtime_fabric_on():
                from kiro_crew.ledger_wake_fabric import repeats_status  # noqa: PLC0415

                now = rows[index]
                return repeats_status(
                    before.get("kind"),
                    before.get("status"),
                    now.get("status"),
                    now.get("text"),
                    before.get("text"),
                )
            return ledger_wake.repeats_status(
                before.get("kind"), before.get("status"), rows[index].get("status")
            )
    return False


def _board_live(value: Any) -> "dict[str, bool]":
    """Per item of a rendered board, whether a report can still come from it.

    An item is live while it is open and bound to a worker: a closed item's worker has
    no report channel left, and an item nobody was dispatched to has no worker.
    Tolerant of shape for the reason :func:`_board_items` is.
    """
    items = value.get("items") if isinstance(value, dict) else None
    out: "dict[str, bool]" = {}
    if not isinstance(items, list):
        return out
    for item in items:
        if not isinstance(item, dict):
            continue
        item_id = item.get("item_id")
        if isinstance(item_id, str) and item_id:
            out[item_id] = item.get("state") == "open" and bool(item.get("worker_session_key"))
    return out


#: The item fields a worker's ``report`` writes, besides its stamp. The fold's own list
#: is ``projection._WORK_WORKER_FIELDS``; ``test_conductor_wake`` pins the two equal.
_REPORT_FIELDS = ("status", "summary", "artifacts", "pr")


def _report_stamp(item: "dict[str, Any]") -> str:
    """What a worker's report moves on *item*, as one comparable string; ``""`` if never.

    ``last_report_at`` alone has whole-second resolution, and a report event's id is
    content-addressed, so two reports in one second can share both. The digest of every
    field a report writes, plus the newest report event's id, moves whenever a report
    changed anything; a report identical in every field carries no news to push.
    """
    stamp = item.get("last_report_at")
    if not isinstance(stamp, str) or not stamp:
        return ""
    newest = ""
    events = item.get("events")
    if isinstance(events, list):
        for event in events:
            if isinstance(event, dict) and event.get("kind") == "report":
                event_id = event.get("id")
                if isinstance(event_id, str):
                    newest = event_id
    # ``deliverables`` too: a report that only adds a file must still move the stamp.
    fields = [item.get(name) for name in _REPORT_FIELDS] + [item.get("deliverables"), newest]
    blob = json.dumps(fields, sort_keys=True, default=str, separators=(",", ":"))
    return f"{stamp}|{hashlib.sha256(blob.encode()).hexdigest()[:16]}"


def _event_news(event: Any) -> "tuple[list[_Item] | None, list[str] | None]":
    """``(items, order)`` for :func:`_observe_board` out of one ``work`` event.

    A ``delta`` the bus handed over is on the revision this subscriber took last (the
    bus relabels any other as ``snapshot_needed``), so its changed items and its
    ``order`` are the whole news. Anything else is read whole from the value it carries,
    and an event carrying none (``snapshot_needed`` once the whole value stops riding
    along) answers ``(None, None)``: read the board.
    """
    carried, value, order = _event_board(event)
    return (_board_items(value), order) if carried else (None, None)


def _event_seqs(event: Any) -> "dict[str, int] | None":
    """:func:`_board_seqs` for the items one ``work`` event carries; ``None`` if none."""
    carried, value, _order = _event_board(event)
    return _board_seqs(value) if carried else None


def _event_live(event: Any) -> "dict[str, bool] | None":
    """:func:`_board_live` for the items one ``work`` event carries; ``None`` if none."""
    carried, value, _order = _event_board(event)
    return _board_live(value) if carried else None


def _event_board(event: Any) -> "tuple[bool, Any, list[str] | None]":
    """``(carried, board, order)``: the items one ``work`` event carries, as a board.

    A delta carries its changed items and the ids the board now holds. A whole value
    carries itself, with *order* ``None``. An event carrying neither answers
    ``(False, None, None)``.
    """
    if getattr(event, "kind", "value") == "delta":
        ops = getattr(event, "delta", None)
        header = ops.get("header") if isinstance(ops, dict) else None
        changed = ops.get("items") if isinstance(ops, dict) else None
        order = header.get("order") if isinstance(header, dict) else None
        if isinstance(changed, dict) and isinstance(order, list):
            ids = [item_id for item_id in order if isinstance(item_id, str)]
            return True, {"items": list(changed.values())}, ids
    value = getattr(event, "value", None)
    if getattr(event, "kind", "value") != "value" and not (isinstance(value, dict) and value):
        return False, None, None
    return True, value, None


def _read_board(board: str) -> "tuple[bool, Any]":
    """``(ready, board)`` read through the fold read path. Blocking.

    Never cold: a board with no warm cell and no savepoint is folded by one background
    prime, whose publish reaches this module anyway.
    """
    from kiro_crew.crew_log import projection

    try:
        folded = projection.read_slot_projection(board, WORK_FOLD_NAME, cold=False)
    except Exception:
        logger.debug("conductor wake: could not read board %s for a snapshot", board)
        return False, None
    return True, getattr(folded, "value", None)


def _watched(svc: Any) -> "Callable[[str], bool]":
    """The sweep predicate: whether *board*'s conductor has an active work-ledger loop."""
    return lambda board: bool(work_ledger_loop_id(svc, board))


async def _observe_board(
    svc: Any,
    board: str,
    items: "list[_Item] | None",
    order: "list[str] | None" = None,
    live: "dict[str, bool] | None" = None,
    seqs: "dict[str, int] | None" = None,
) -> None:
    """Fold *board*'s latest stamps into the registry and fire for what moved.

    ON THE EVENT LOOP. A board whose conductor has no active work-ledger loop is dropped
    from the registry and its subscription disposed rather than recorded -- nothing can be
    fired for it -- and every other retained board is swept against the loop table at the
    same time, which is what keeps the registry at the size of the live loop table
    (:class:`_Registry`).

    FIRST SIGHT records and fires nothing. It is the join's baseline: the board as it
    stood when the subscription began, which says nothing new. What landed before it is
    the loop's own tick's to read -- at boot ``start`` already arms every work-ledger loop
    at delay zero for exactly that, and a push into that tick would buy a second cycle
    at its tail, one more against ``max_cycles`` and the quiet streak. A board with no
    fold revision yet delivers no baseline, so its first push is first sight too; that
    is a board whose first entry is the conductor's own ``goal`` or ``create``, since a
    worker report needs a ``bind`` on the board before it.

    A MOVED STAMP IS NOT ENOUGH. Only a report whose status is in
    :func:`~kiro_crew.work_vocab.wake_statuses` is pushed for, because that set is
    exactly what the conductor's own gate will act on: a ``progress`` report -- which is
    also what a worker writes when it parks itself in a wait -- advances the board and is
    read on the loop's next scheduled tick, and pulling that tick forward
    would buy a cycle the gate then answers quiet. Those quiet cycles are not free: each
    runs the probe, counts against ``max_cycles``, and advances the quiet streak whose
    floor delivers a turn anyway. A report that repeats the status of the event
    right before it pushes nothing either (:func:`_repeats_status`): the probe
    raises no wake for it, so the tick would answer quiet.

    THREE SHAPES OF NEWS. *items* with *order* ``None`` is the whole board. *items*
    with an *order* is a ``work`` delta: only the changed items, and the ids the board
    now holds (:meth:`_Registry.observe_delta`). *items* ``None`` is a
    ``snapshot_needed`` that carried no whole value: the board is read here, off the
    loop, and observed whole; a board that is not ready yet is skipped and the next
    publish brings it.

    *live* is :func:`_board_live` for the same news. It is recorded before anything
    fires, so the push a report causes already knows who else can still report.

    *seqs* is :func:`_board_seqs` for the same news. An item whose newest deliverable
    ``seq`` rose is pushed for whatever its status, always through the batch window.
    """
    _registry.sweep(_watched(svc))
    if not work_ledger_loop_id(svc, board):
        _drop(board)
        return
    if items is None:
        ready, value = await asyncio.to_thread(_read_board, board)
        if not ready:
            return
        items, order, live = _board_items(value), None, _board_live(value)
        seqs = _board_seqs(value)
    if live is not None:
        _registry.note_live(board, live, order)
    if order is not None:
        _first, reported = _registry.observe_delta(board, items, order)
    else:
        _first, reported = _registry.observe(board, items)
    risen = _registry.note_seqs(board, seqs, order) if seqs is not None else []
    for item_id in risen:
        # Always through the window, even for the only item that can still report:
        # a worker saving several files back to back is then heard once.
        await _fire(svc, board, item_id, batch=True)
    remote_dispatch: bool | None = None
    for item_id, status in reported:
        if item_id in risen:
            # Pushed once above, through the window; a second push would cut it short.
            continue
        if remote_dispatch is None and status.strip() in WORK_REMOTE_DISPATCH_STATUSES:
            # Only a preview status pays for the config read, and off the loop: it is
            # file I/O, and every other report decides without it.
            remote_dispatch = await asyncio.to_thread(work_preview.remote_dispatch)
        if status.strip() not in wake_statuses(bool(remote_dispatch)):
            continue
        await _fire(svc, board, item_id)


# --------------------------------------------------------------------------- #
# The bus subscriptions: one per board an active work-ledger loop watches
# --------------------------------------------------------------------------- #


class _Subscriptions:
    """Per watched board, the disposer of its keyed bus subscription.

    LOOP-CONFINED, like :class:`_Registry`, and bounded by the same predicate: a board
    holds a subscription only while its conductor has an active work-ledger loop
    (:func:`work_ledger_loop_id`). ``joining`` holds the boards whose subscribe is in
    flight -- the baseline read is file I/O, so it runs off the loop -- and
    ``generation`` is bumped by :func:`dispose_all`, so a join that completes after the
    service stopped disposes what it got instead of keeping it.
    """

    def __init__(self) -> None:
        self.live: "dict[str, Callable[[], None]]" = {}
        self.joining: "dict[str, asyncio.Task[None]]" = {}
        self.generation = 0


_subscriptions = _Subscriptions()


def _watched_boards(svc: Any) -> "set[str]":
    """Every board whose conductor has an active work-ledger loop on *svc*. ON THE LOOP."""
    lister = getattr(svc, "list_all", None)
    if not callable(lister):
        return set()
    try:
        loops = list(lister())
    except Exception:  # pragma: no cover - a loop-table read must not fail a trigger
        return set()
    boards = {str(getattr(loop, "slot_key", "") or "") for loop in loops}
    return {board for board in boards if board and work_ledger_loop_id(svc, board)}


def _drop(board: str) -> None:
    """Dispose *board*'s subscription and forget what the registry held for it."""
    dispose = _subscriptions.live.pop(board, None)
    if dispose is not None:
        dispose()
    _registry.forget(board)


def sync_subscriptions(svc: Any) -> None:
    """Make the bus subscriptions match *svc*'s active work-ledger loops.

    ON THE EVENT LOOP, and cheap: one walk of the loop table. A board whose loop ended
    is disposed at once; a board whose loop is new gets a join task (:func:`_join`),
    held in ``_subscriptions.joining`` until it lands. A board already joining is not
    joined twice.

    Called from the service's own lifecycle -- its ``start``, and every loop-table change
    it emits (:func:`install`) -- so a subscription lives exactly as long as the loop
    that can be fired for it.
    """
    watched = _watched_boards(svc)
    for board in [b for b in _subscriptions.live if b not in watched]:
        _drop(board)
    _registry.sweep(lambda board: board in watched)
    for board in sorted(watched):
        if board in _subscriptions.live:
            continue
        task = _subscriptions.joining.get(board)
        if task is None or task.done():
            _subscriptions.joining[board] = asyncio.get_running_loop().create_task(
                _join(svc, board, _subscriptions.generation)
            )


async def _join(svc: Any, board: str, generation: int) -> None:
    """Subscribe to *board*'s ``work`` fold with a baseline, and keep the disposer.

    The subscription is KEYED -- ``(slot, board, "work")`` -- so a publish about any
    other board or fold never reaches this module. ``baseline=True`` hands the callback
    the board as the fold renders it now before any pushed event; the bus registers
    first, reads second, and holds what arrives in between, so no write is lost to the
    join. That baseline is this board's FIRST SIGHT in the registry
    (:func:`_observe_board`), and the deliveries it schedules are awaited here, so the
    join ends only once that first sight is recorded.

    The subscribe runs on a worker thread because the baseline read is file I/O and the
    bus requires a baseline caller off the event loop. A failed read leaves no
    subscription behind (the bus disposes it before raising) and is logged at DEBUG: the
    next loop-table change joins again, and the loop's own tick
    reads the ledger meanwhile.
    """
    from kiro_crew.crew_log import bus

    joined: "list[Any]" = []
    collecting = True

    def _on_event(event: Any) -> None:
        # The bus's thread: the fold worker, or this join's own worker for the baseline.
        future = _observe_event(event)
        if collecting and future is not None:
            joined.append(future)

    try:
        dispose = await asyncio.to_thread(
            bus.subscribe,
            bus.FOLD_ADVANCED,
            _on_event,
            scope=bus.SCOPE_SLOT,
            key=board,
            fold=WORK_FOLD_NAME,
            baseline=True,
        )
    except Exception:
        logger.debug("conductor wake: could not subscribe to board %s", board)
        return
    finally:
        if _subscriptions.joining.get(board) is asyncio.current_task():
            del _subscriptions.joining[board]
    collecting = False
    if (
        generation != _subscriptions.generation
        or board in _subscriptions.live
        or not work_ledger_loop_id(svc, board)
    ):
        dispose()
        return
    _subscriptions.live[board] = dispose
    for future in joined:
        try:
            await asyncio.wrap_future(future)
        except Exception:  # pragma: no cover - already logged by ``_observe_event``
            pass


def install(svc: Any) -> None:
    """Follow *svc*'s loop table: subscribe now, and again on every change it emits.

    Called from :meth:`AutoNudgeService.start`, the owner of the loops this module fires
    -- the bus's rule is that a consumer subscribes where its state exists. The service's
    observer list has no removal, so the observer is attached once per service object;
    a restart of the same object re-uses it.
    """
    if not getattr(svc, "_conductor_wake_installed", False):
        svc.subscribe(lambda _event, _loop: _on_loop_table_change(svc))
        svc._conductor_wake_installed = True
    sync_subscriptions(svc)


def _on_loop_table_change(svc: Any) -> None:
    """Service observer: a loop was added, updated, removed or expired.

    Only on the service's own loop and only for the live instance: the observer is
    called synchronously wherever the service emits, and both tables this touches are
    loop-confined.
    """
    from kiro_crew import autonudge

    if autonudge.get_instance() is not svc:
        return
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        return
    if running is not _service_loop(svc):
        return
    sync_subscriptions(svc)


def _observe_event(event: Any) -> "Any | None":
    """Schedule *event*'s board observation on the service loop. The future, or ``None``.

    ON THE BUS'S THREAD, so it owes the bus contract: no real work here. It reads three
    fields and the item stamps out of the event, then schedules :func:`_observe_board`
    on the service's loop and returns without waiting. The subscription is keyed, so
    only this board's ``work`` events arrive; the scope and fold are still checked,
    because a check costs one comparison and a wrong event must cost a push, not a fire.

    Never raises: the bus would log and carry on, but the fold worker's thread is not the
    place to find out.
    """
    try:
        if getattr(event, "scope", "") != "slot" or getattr(event, "fold", "") != WORK_FOLD_NAME:
            return None
        board = str(getattr(event, "key", "") or "")
        if not board:
            return None
        items, order = _event_news(event)
        live = _event_live(event)
        seqs = _event_seqs(event)
        from kiro_crew import autonudge

        svc = autonudge.get_instance()
        if svc is None:
            return None
        running = _service_loop(svc)
        if running is None:
            return None
        future = asyncio.run_coroutine_threadsafe(
            _observe_board(svc, board, items, order, live, seqs), running
        )
    except Exception:  # pragma: no cover - the fold worker must not see this
        logger.debug("conductor wake: could not schedule a board observation")
        return None

    def _note(done: "Any") -> None:
        try:
            done.result()
        except Exception:  # pragma: no cover - already logged inside ``_fire``
            logger.debug("conductor wake: scheduled board observation failed for %s", board)

    future.add_done_callback(_note)
    return future


def dispose_all() -> None:
    """Dispose every subscription and forget every board.

    Called by the service's ``stop``: the loops the two tables are bounded by are gone
    with it. A join still in flight sees the bumped generation and disposes what it gets.
    """
    _subscriptions.generation += 1
    for board in list(_subscriptions.live):
        _drop(board)
    _subscriptions.joining.clear()
    _registry.boards.clear()
    _registry.live.clear()
    _registry.seqs.clear()


def reset_for_tests() -> None:
    """:func:`dispose_all`. A TEST SEAM, named as one, so a case's subscriptions and
    boards never answer the next case."""
    dispose_all()


#: Pull-forwards one work item may buy its conductor's loop in an hour.
#:
#: Not the same bound as ``ledger_wake.MAX_WAKES_PER_ITEM_PER_HOUR``, which the probe
#: applies to WAKES -- turns spent on an item's news. This one bounds TICKS: a push that
#: the gate answers quiet spends no wake, so the wake cap never sees it, yet each quiet
#: tick still runs the probe and can still advance the quiet streak whose floor delivers a
#: turn anyway. A worker writing ``progress`` in a loop would otherwise buy its conductor
#: a floor turn every ``_MAX_QUIET_STREAK`` writes, with nothing capping the rate.
#:
#: A FIRST GUESS, not a derived number: it is the bar the pod QA harness measures
#: against. Every waking report arms a tick unless the push coalesces into one already
#: armed (:func:`_admit`). Only the push is
#: capped. The write still lands, and the loop's own scheduled tick still reads it, so
#: an item over its cap is heard at the patrol cadence instead of at once.
ITEM_PULLS_PER_HOUR = 12

#: The window :data:`ITEM_PULLS_PER_HOUR` counts over, in seconds.
_ITEM_WINDOW_SECS = 3600.0


#: How long a work-ledger wake window stays open, in seconds.
#:
#: WHAT IT BUYS. The first waking report arms a tick this far ahead instead of at once,
#: and every report that lands before that tick starts rides it: the tick reads the
#: ledger when it RUNS, so a report that arrived after the arm is as visible to it as
#: the one that armed it, and the probe folds every fresh report of a tick into one
#: delivered wake (``probes.work_ledger.WorkLedgerProbe.tuning`` sets the kernel's
#: coalescing floor to zero for exactly that). Several workers finishing together
#: therefore cost their conductor ONE turn naming all of them instead of one turn each.
#:
#: WHO DOES NOT WAIT IT OUT. A report from the only item that can still report
#: (:meth:`_Registry.reports_alone`): no second report can arrive to share the turn, so
#: its tick is armed at once. That is every hand-off of a conductor that runs its items
#: one after another.
#:
#: WHAT IT COSTS. The window IS the added latency of a report that waits it out, so it
#: is kept inside the seconds-scale latency
#: ``docs/request-for-change/rfc-crew-log-wake.md`` promises for a ``question``: ten
#: seconds batches workers that finish together while a lone report still reaches its
#: conductor in seconds.
#:
#: TEN SECONDS IS A STARTING VALUE WITH NO MEASURED BASIS. Nothing here is derived from a
#: distribution of inter-report gaps, because none has been measured. It is the smallest
#: window that can batch at all, chosen so the cost of being wrong is one isolated
#: report waiting ten seconds rather than a minute. Tune it against observed burst
#: spacing: a window shorter than the gap between two workers' reports batches nothing,
#: and a longer one buys fewer turns at a latency every isolated report pays.
#:
#: NOTHING IS LOST AT ANY VALUE. A report that misses the tick entirely (it landed while
#: the tick was running) is the ``defer_if_firing`` path's, whose tail arms at delay zero
#: and reads the ledger again; and the loop's own scheduled tick reads the same ledger
#: regardless. The window moves WHEN a report is read, never WHETHER.
DEFAULT_WAKE_BATCH_SECS = 10.0

#: Environment override for :data:`DEFAULT_WAKE_BATCH_SECS`. ``0`` turns the window
#: off: a waking report's push carries no delay instead of one window, which is what
#: an operator who wants the lowest latency over the fewest turns should reach for.
WAKE_BATCH_ENV = "KIROCREW_WORK_LEDGER_WAKE_BATCH_SECS"


def wake_batch_secs() -> float:
    """:data:`DEFAULT_WAKE_BATCH_SECS`, or the override in :data:`WAKE_BATCH_ENV`.

    Read per push rather than at import, so an operator changing the value does not have
    to restart the gateway to see it, and so a test can set it without reloading this
    module.

    GUARDED PARSE, and NaN is rejected by name. ``float("nan")`` parses happily and then
    loses every comparison, so it would be neither disabled (``nan <= 0`` is False) nor
    clamped (``min(nan, x)`` is nan), and ``asyncio.sleep(nan)`` returns at once -- a
    window that silently disables itself while reading as configured. Malformed input
    falls back to the default; a negative value reads as the explicit opt-out zero.
    """
    raw = os.environ.get(WAKE_BATCH_ENV)
    if raw is None or not raw.strip():
        return DEFAULT_WAKE_BATCH_SECS
    try:
        value = float(raw)
    except (TypeError, ValueError):
        logger.debug("conductor wake: %s is not a number; using the default window", WAKE_BATCH_ENV)
        return DEFAULT_WAKE_BATCH_SECS
    if math.isnan(value):
        logger.debug("conductor wake: %s is NaN; using the default window", WAKE_BATCH_ENV)
        return DEFAULT_WAKE_BATCH_SECS
    return max(value, 0.0)


def _window_open(svc: Any, loop_id: str) -> bool:
    """Whether a pushed tick for *loop_id* is armed, LIVE, and has not started yet.

    THE BATCH, read off state the service already keeps rather than a second table of
    this module's own. ``_pushed_ticks`` holds a loop from the moment a push arms its
    tick until that tick's body begins, and both edges are the ones a batch needs: an
    arm of any kind clears the mark (``_arm_timer``) so it never names a timer the arm
    replaced, and the tick clears it as it starts, so a report arriving from then on is
    news that tick may not see and is free to arm the next window.

    THE MARK ALONE IS NOT ENOUGH, and the timer table is the other half of the answer. A
    CANCEL retires the timer task and leaves the mark standing (``_cancel_timer`` drops
    the wake and floor-tick claims, not this one), and a user message in the watched
    session cancels exactly that way. Were the mark read on its own, every report
    arriving before that user's turn ends would join a window nothing will ever close --
    each would arm nothing and wait out the loop's whole cadence, which is the one thing
    a batch must not cost. ``_cancel_timer`` POPS the task, so a live entry in
    ``_timers`` is the authoritative answer to "is the armed tick still coming"; a report
    that finds none arms a window of its own.

    Both tables are read with an EMPTY default rather than a branch of their own. The
    service always defines both, so a missing one is reachable only from a stand-in, and
    empty is the answer that needs no special case: it is what the service itself holds
    when no tick is armed, and it makes the push louder (one tick per report) rather than
    folding a report into a window nothing would close.
    """
    if loop_id not in getattr(svc, "_pushed_ticks", ()):
        return False
    armed = getattr(svc, "_timers", {}).get(loop_id)
    return armed is not None and not armed.done()


def _admit(svc: Any, loop_id: str, item_id: str, now: float) -> bool:
    """Whether *item_id* may pull *loop_id* forward now, recording it when it may.

    CALL ON THE EVENT LOOP: it reads and writes the service's own tables.

    A push that would buy NOTHING is admitted and not counted, so the cap measures
    pull-forwards rather than writes. Two such states exist: a pushed tick already armed
    and not yet started (it has not read the ledger, so it will see this write), and a
    cycle in flight that already holds a deferred pull-forward (its tail runs one tick
    for every write that landed during it). Counting those would let two reports that
    land in one window spend two of the budget on one tick.

    A service without the tables -- a test stub -- is not capped. An item id of ``""``
    is not capped either: every caller resolves one from the rendered board, so an empty
    one means an item this module cannot attribute, and dropping its push would turn a
    lookup gap into a lost wake.
    """
    counts = getattr(svc, "_pull_forward_counts", None)
    if counts is None or not item_id:
        return True
    pending = getattr(svc, "_pushed_ticks", ())
    firing = getattr(svc, "_firing", ())
    deferred = getattr(svc, "_pulled_forward", ())
    if loop_id in pending or (loop_id in firing and loop_id in deferred):
        return True
    # Not counted either: a loop backing off after failed cycles refuses the push
    # (``fire_now``) and reads the write at its own tick. Empty with the fabric off.
    if loop_id in getattr(svc, "_ledger_backoff_paid", ()) and loop_id not in firing:
        return True
    per_loop = counts.setdefault(loop_id, {})
    recent = [t for t in per_loop.get(item_id, ()) if now - t < _ITEM_WINDOW_SECS]
    capped: "set[tuple[str, str]]" = getattr(svc, "_pull_forward_capped", set())
    pair = (loop_id, item_id)
    if len(recent) >= ITEM_PULLS_PER_HOUR:
        per_loop[item_id] = recent
        if pair not in capped:
            capped.add(pair)
            logger.info(
                "conductor wake: item %s reached %d pull-forwards of loop %s within an "
                "hour -- its further writes wait for the loop's scheduled tick",
                item_id,
                ITEM_PULLS_PER_HOUR,
                loop_id,
            )
        return False
    recent.append(now)
    per_loop[item_id] = recent
    capped.discard(pair)
    # A finished item leaves both tables through this sweep, which every counted admit
    # runs over the loop's items: it prunes each item with no pull-forward inside the
    # last ``_ITEM_WINDOW_SECS``, which would otherwise stay for the life of the loop
    # (``max_cycles = 0`` outlives the gateway). The persisted half of this population is
    # capped at ``ledger_wake._MAX_TRACKED_ITEMS`` items; this half is bounded by that
    # window instead, at most ``ITEM_PULLS_PER_HOUR`` stamps per item.
    _evict_stale(per_loop, capped, loop_id, now)
    return True


def _evict_stale(
    per_loop: "dict[str, list[float]]",
    capped: "set[tuple[str, str]]",
    loop_id: str,
    now: float,
) -> None:
    """Drop every item id whose pull-forward window has fully aged out.

    ``_admit`` is called only when a write lands for an item, so an item that opened,
    was pulled forward, then stopped writing (its ``it_<hex>`` id retired when its work
    closed) would keep an aged-out stamp list -- and its ``capped`` pair -- for the life
    of the loop, which ``model.max_cycles = 0`` lets outlive the gateway. The only other
    release is ``mutations.remove_sync`` at loop teardown. Sweeping the sibling items on
    each counted admit bounds the nested table at the count of items with a LIVE
    pull-forward, satisfying ``a-bound-bounds-every-field-it-retains``; the bound is by
    age, unlike the persisted half's ``ledger_wake._MAX_TRACKED_ITEMS`` count cap.
    """
    stale = [
        key
        for key, stamps in per_loop.items()
        if not any(now - t < _ITEM_WINDOW_SECS for t in stamps)
    ]
    for key in stale:
        per_loop.pop(key, None)
        capped.discard((loop_id, key))


def work_ledger_loop_id(svc: Any, conductor_slot_key: str) -> str:
    """The id of *conductor_slot_key*'s ACTIVE work-ledger loop, or ``""``.

    CALL ON THE EVENT LOOP. ``get_by_slot`` walks the service's live loop table, which
    the loop's own coroutines mutate; reading it from another thread could observe a
    resize mid-walk.

    Three conditions, and each rejects a real state rather than a hypothetical one. No
    loop at all is the common case (a conductor that armed nothing). An inactive loop has
    reached one of its own bounds, and ``fire_now`` refuses it anyway -- answering ``""``
    here keeps that refusal out of the log where it would read as a fault. And a loop
    whose monitor is some OTHER kind is watching something else entirely: firing it would
    spend a turn of a budget armed for a pull request on news about a ledger it does not
    observe.
    """
    if svc is None or not conductor_slot_key:
        return ""
    from kiro_crew import probes

    getter = getattr(svc, "get_by_slot", None)
    if not callable(getter):
        return ""
    try:
        loop = getter(conductor_slot_key)
    except Exception:  # pragma: no cover - a loop-table read must not fail a trigger
        logger.debug("conductor wake: loop lookup failed for %s", conductor_slot_key)
        return ""
    if loop is None or not getattr(loop, "active", False):
        return ""
    monitor = getattr(loop, "monitor", None)
    if monitor is None or str(getattr(monitor, "kind", "")) != probes.WORK_LEDGER:
        return ""
    # A record this gateway cannot interpret is refused here as well, and for the reason
    # ``_arm_from_deadline`` refuses it: ``fire_now`` arms through ``_arm_timer``, which
    # carries no version test of its own, so a push would deliver an unattended turn under
    # a policy written by a newer gateway. The row's stored ``active`` intent is left
    # alone -- it belongs to that gateway and must survive the downgrade; what this
    # withholds is only the pull-forward.
    from kiro_crew.monitoring.models import MONITOR_STATE_VERSION

    if getattr(monitor, "version", None) != MONITOR_STATE_VERSION:
        logger.debug(
            "conductor wake: not pulling loop %s forward -- its monitor record is "
            "version %s and this gateway implements %s",
            getattr(loop, "id", "?"),
            getattr(monitor, "version", None),
            MONITOR_STATE_VERSION,
        )
        return ""
    return str(getattr(loop, "id", "") or "")


async def _fire(
    svc: Any, conductor_slot_key: str, item_id: str = "", *, batch: bool = False
) -> str:
    """Fire *conductor_slot_key*'s work-ledger loop for *item_id*. The loop id, or ``""``.

    THE BATCH. The first report arms a tick one window ahead (:func:`wake_batch_secs`)
    rather than at once; a report that arrives while that window is still open rides the
    tick already armed and arms nothing. So N workers reporting close together spend ONE
    of their conductor's turns, and that turn reads every one of their reports, because
    the tick reads the ledger when it runs. With the window at zero no report joins a
    batch: each admitted one calls ``fire_now`` with no delay. A report from the only
    item that can still report (:meth:`_Registry.reports_alone`) is armed that way too,
    unless *batch* is set: a deliverable push always waits the window, so a worker that
    saves files back to back costs one turn.

    Refused without calling ``fire_now`` once *item_id* has spent its hourly budget of
    pull-forwards on this loop (:func:`_admit`). The write still landed in the ledger and
    the loop's own tick still reads it, so a refusal here costs latency, never news.

    A refusal is DEBUG and dropped. ``fire_now``'s three refusals all describe a loop
    that either cannot or must not run now, and the scheduled tick reads the same ledger
    a cadence later -- so there is nothing for a caller to do about one, and a louder
    level would report the fallback working as a failure.
    """
    loop_id = work_ledger_loop_id(svc, conductor_slot_key)
    if not loop_id:
        return ""
    if not _admit(svc, loop_id, item_id, time.time()):
        return ""
    window = wake_batch_secs()
    if not batch and _registry.reports_alone(conductor_slot_key, item_id):
        # Nobody is left to share the turn with, so the window would only be latency.
        # Zero also skips the join below: a window an earlier report opened is replaced
        # by a tick armed now, which reads every report the later one would have.
        window = 0.0
    if window > 0 and _window_open(svc, loop_id):
        # JOINED, not dropped. The armed tick has not read the ledger yet, so this
        # report is already part of the batch it will deliver, and there is nothing to
        # arm. Arming again is what this branch exists to prevent: ``_arm_timer``
        # replaces the armed timer, so a steady stream of reports would each restart the
        # window and the batch would never be delivered at all. The loop id is returned
        # because a push that produced the tick this report rides is not a refusal.
        logger.debug(
            "conductor wake: item %s joined loop %s's open wake window",
            item_id or "?",
            loop_id,
        )
        return loop_id
    try:
        # ``defer_if_firing``: a refusal because the loop is mid-fire is the one refusal
        # worth remembering. The cycle in flight read the ledger BEFORE this write landed,
        # and the re-arm at its tail would otherwise aim at the loop's own deadline -- so
        # on the hours-long cadence this design is meant to enable, the report would wait
        # hours. With the flag, that tail arms at delay zero instead. The refusal still
        # comes back here and is still logged and dropped.
        #
        # Passed UNGUARDED, with no ``except TypeError`` for "a service build that
        # predates the flag": no such build exists, because the
        # package defines one ``fire_now`` and it ships with this caller in the same
        # commit -- so such a branch could only ever be entered by a test stub, while
        # silently retrying a genuine ``TypeError`` raised INSIDE ``fire_now``.
        _loop, reason, status = await svc.fire_now(loop_id, defer_if_firing=True, delay=window)
    except Exception:  # pragma: no cover - a push must never reach its trigger
        logger.debug("conductor wake: fire_now raised for loop %s", loop_id, exc_info=False)
        return ""
    if reason:
        logger.debug(
            "conductor wake: loop %s declined the pull-forward (%s [status %s]); "
            "its scheduled tick reads the same ledger",
            loop_id,
            reason,
            status,
        )
        return ""
    return loop_id


def wake_for_undelivered_report(conductor_slot_key: str, item_id: str) -> "Any | None":
    """Pull *conductor_slot_key*'s work-ledger tick forward: *item_id*'s worker tried to
    report and the harness never delivered the call, or its turn never started. The
    scheduled future, or ``None``.

    The second trigger the module docstring anticipates, and the same push as a
    report's: the batch window, the per-item budget and every refusal of
    :func:`_fire` apply unchanged, and the tick that runs reads the item's
    ``report_undelivered`` flag (or its failed start) off the ledger like any other fact. Without it a
    conductor on an hours-long cadence would learn hours later that the report it is
    waiting for never left the worker.

    Callable from any thread: it schedules onto the service's loop and returns
    without waiting. Never raises.
    """
    try:
        from kiro_crew import autonudge

        svc = autonudge.get_instance()
        if svc is None or not conductor_slot_key:
            return None
        running = _service_loop(svc)
        if running is None:
            return None
        return asyncio.run_coroutine_threadsafe(_fire(svc, conductor_slot_key, item_id), running)
    except Exception:  # noqa: BLE001 - a push must never reach the worker's turn
        logger.debug("conductor wake: could not schedule an undelivered-report push")
        return None


#: The item id a host posture change pulls a loop forward under. Not an item id (those
#: start ``it_``), so it spends its own hourly budget (:func:`_admit`), which also bounds
#: a posture that flaps at a threshold.
POSTURE_ITEM = "_host_posture"


async def _fire_watched(svc: Any, item_id: str) -> "list[str]":
    """Fire every watched board's work-ledger loop for *item_id*. ON THE LOOP."""
    fired = []
    for board in sorted(_watched_boards(svc)):
        loop_id = await _fire(svc, board, item_id)
        if loop_id:
            fired.append(loop_id)
    return fired


def wake_for_posture_change() -> "Any | None":
    """Pull every watching conductor's work-ledger tick forward: the host posture changed.

    The third trigger (rfc-host-memory-guard.md §5.2). Only boards with an active
    work-ledger loop are pulled (:func:`_watched_boards`). The tick's probe reads the
    live posture and wakes once per level change, so this moves a deadline and decides
    nothing. Callable from any thread; returns the scheduled future or ``None``. Never
    raises.
    """
    try:
        from kiro_crew import autonudge

        svc = autonudge.get_instance()
        if svc is None:
            return None
        running = _service_loop(svc)
        if running is None:
            return None
        return asyncio.run_coroutine_threadsafe(_fire_watched(svc, POSTURE_ITEM), running)
    except Exception:  # noqa: BLE001 - a push must never reach the notifier
        logger.debug("conductor wake: could not schedule a posture-change push")
        return None


def _service_loop(svc: Any) -> "asyncio.AbstractEventLoop | None":
    """The event loop *svc* runs its own tasks on, or ``None``.

    Taken from a task the service already owns rather than from a loop reference this
    module would have to be handed at construction: the service is built by the gateway
    and the bus fans out on the crew log's thread, so there is no one place that holds
    both. The reconciler is the right task to ask -- ``start()`` guarantees it for the
    life of a running service -- and a live timer is the fallback for the window before
    the first reconcile pass.

    A CLOSED loop answers ``None``. A singleton can outlive its loop (the service's own
    ``stop`` documents this), and scheduling onto a closed loop raises.
    """
    for task in (getattr(svc, "_reconciler", None), *list(getattr(svc, "_timers", {}).values())):
        if task is None:
            continue
        try:
            running = task.get_loop()
        except Exception:  # pragma: no cover - a task without a loop
            continue
        if running is not None and not running.is_closed():
            return running
    return None
