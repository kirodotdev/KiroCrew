"""Where a write of a carried fold lands once its slot may have moved on.

A slot's newest unit carries the slot's fold state (``session/carried``), and the fold
replaces whatever the older units gave it with that state. A write that names an older
unit AFTER such a carry would read wrongly either way: its entry sits in a unit the carry
already replaced, so it is lost, or that unit is published as the unit that recorded
last, so an unpinned read folds it AFTER the carry and lays its whole history over the
state the carry already holds.

So every writer that appends such an entry into a unit it resolved before its job runs
decides the unit in that job: the ledger writer (``session_ledger.record_update``,
through ``emit_surfaces.on_ledger_recorded``), the work board's (``emit_surfaces.on_work_recorded``, whose unit
the report route resolves off the writer), the board relay's (``work_relay._queue_run``,
whose unit its consumer thread resolves), the crew panel's
(``emit_surfaces.on_panel_published``), the dashboard's (``emit_surfaces._append_dashboard``,
whose unit the record and write routes resolve through ``_newest_unit`` and the crewmate
feed through its session, and ``emit_surfaces.on_object_observed``, which goes through the
same helper). The job asks :func:`hand_to_carrier`, appends,
and publishes the unit order (where the fold keeps one) for the unit the entry landed in.
It runs in the named unit's bucket, and the writer holds one slot's units to one lane
(``writer_groups``), which is where the successor's carry is committed too
(``emit_session._write_carries``, which calls :func:`note_carried` before it publishes
the carrier's order). So the carry lands wholly before the job or wholly after it.
Before, the job finds it and hands itself to the slot's newest unit, which asks again.
After, the carry reads the entry: the older unit's tail moved since the carry's fold read
it, so the carry folds again. A unit headed with a raw caller key an older build wrote
(``slack:<ts>``, ``cron:<id>``) is folded by the ledger carry of the slot the gateway
names from that key (``session_ledger.ledger_aliases``), so its job is decided on that
slot's lane (:func:`_joining_slot`) and its ledger write is handed to that slot's newest
unit once one of the slot's units carried the ledger, the same way. A carry an earlier
process wrote is read off the later unit's log, and the lookup reads the store once and
strictly (:func:`carrier_after`), so neither a restart nor a failed read answers "no
carry". A job the writer did not hold on its slot's lane (its key forgotten, evicted or
never noted when the bucket was claimed) asks the writer's hold, not the key map, so it
notes the slot whose lane decides it and queues itself again on that lane
(:func:`hand_to_carrier`), carrying the caller's drop hook, where it was in its bucket:
ahead of every job queued after it, so a later write of the same unit never lands first
(``CrewLogWriter._run_continuing``). Every hand-over carries that hook, so a follow-on the
writer gives up on still tells the caller. Nothing compares a clock, and nothing guesses
which entry is whose: a ledger job hands its caller a :class:`Receipt` naming the unit and
seq the entry landed at.

Which entry types hand over, by the folds :func:`folds_fed_by` reads off the registry:

* Hand over, because each feeds a slot-keyed carried fold and its writer names a unit
  before the job runs: ``ledger/recorded`` (``ledger``); ``work/recorded`` and the relay's ``work/charged`` copies (``work``,
  ``workstreams``, the work tree, the worker rows); ``panel/published`` (``panel``); and
  ``dashboard/agentic_value``, ``agentic_refused``, ``custom_value``, ``custom_failed``,
  ``goal_recorded`` and ``waiting_changed`` (``agentic``, ``mistakes``, ``custom``,
  ``goal``, ``waiting``); and ``object/observed`` (``objects``). ``dashboard/stale_wake``
  shares the dashboard's helper, so it follows the carry too, though it feeds ``status``
  alone.
* Never handed over, and kept by the sweep instead: ``session/adopted``,
  ``session/released`` and ``session/spawned`` append where their writer named, and a
  ``superseded`` unit that holds one is kept (``store_retention._still_expired``), since
  the tree, the created-session roster and the ownership checks read it.
* Never carried, and never handed over: a retired type's entry
  (``entry_types.RETIRED_SESSION_ENTRY_TYPES``), which no writer appends now and the app
  that owned it reads back through the legacy read, and an app's own
  ``app:<name>/<action>`` guest entry (``emit_surfaces.on_app_recorded``), which the app
  reads back itself and its writer appends where it named. No fold reads either. So a
  unit holding one is never closed ``superseded`` and the sweep keeps one that gains a
  guest entry after its close (``store_retention.uncarried_entry_types``).
* Stay in their own unit by design: ``turn/*``, ``message/*``, ``tool/*``, the rest of
  ``session/*`` and the rest of a turn's record are the session's own transcript, written
  into its own unit by the live session, and a live turn of an older unit stands the
  carry down. ``card/*``, ``guide/*`` and ``dashboard/instance_changed`` feed only the
  carried ``status`` fold, and only its
  entry count and last time: the gone-row decision it is carried for (the lifecycle, an
  open turn, the last turn's stop reason, ``projection_side_panel._status_step``) never
  moves on them.
"""

from __future__ import annotations

import functools
import logging
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterable
from typing import Final

logger = logging.getLogger(__name__)

#: Most ``(data home, slot, unit)`` records remembered, the oldest forgotten first: the
#: bound ``writer_groups.UNIT_SLOTS_LIMIT`` puts on the units the writer keys by slot.
CARRIERS_LIMIT: Final[int] = 4096

#: ``(data home, slot, unit)`` -> what *unit* is known to have carried for *slot* (fold
#: names), and whether its log was read for a carry an earlier
#: process wrote (:func:`_read_carries`). A carry this process commits is noted on the
#: slot's lane (:func:`note_carried`); a read is merged in, so neither undoes the other.
#: A read unit is not read again: whatever it carries after the read, this process wrote
#: and noted.
_CARRIES: "OrderedDict[tuple[str, str, str], tuple[frozenset[str], bool]]" = OrderedDict()
_UNKNOWN: "Final[tuple[frozenset[str], bool]]" = (frozenset(), False)
_guard = threading.Lock()

#: The bytes a raw record must hold before :func:`_read_carries` parses it: a fold's
#: carry. A line is written compactly (``schema.serialize``), so the marker is exactly
#: these bytes.
_CARRY_NEEDLE: Final[bytes] = b'"session/carried"'


class CarrierUnreadable(OSError):
    """Whether a later unit carried past a write could not be proven: the listing is
    incomplete, a read it rests on failed, or the job was not held on its slot's lane.

    An ``OSError`` and not a ``CrewLogError``, so the writer job that asked keeps its entry
    and is retried, and a job it gives up on runs its drop hooks: a lookup that could not
    be proven is never answered as "no carry", which would land the write in a unit the
    carry has replaced.
    """


class Receipt:
    """Where one ledger write landed, settled once by the writer job that made it.

    ``unit`` is the unit the entry is in (the slot's newest one when the job redirected
    it), ``seq`` its position there, and ``landed`` whether the append returned. Until it
    is settled, ``landed`` is False: an entry still queued or dropped is not in the file.
    Settled on the writer thread, read by the caller once :meth:`wait` (or a writer
    flush) returns.
    """

    __slots__ = ("unit", "seq", "landed", "_done", "_lock")

    def __init__(self, unit: str) -> None:
        self.unit = unit
        self.seq = 0
        self.landed = False
        self._done = threading.Event()
        self._lock = threading.Lock()

    def settle(self, unit: str, seq: int, *, landed: bool) -> None:
        """Record the outcome. Only the first call counts."""
        with self._lock:
            if self._done.is_set():
                return
            self.unit = unit
            self.seq = seq
            self.landed = landed
            self._done.set()

    @property
    def settled(self) -> bool:
        """Whether the job has said what became of the entry."""
        return self._done.is_set()

    def wait(self, timeout: "float | None") -> bool:
        """Wait at most *timeout* seconds for the outcome; True once it is settled."""
        return self._done.wait(timeout)


def note_carried(slot: str, unit: str, folds: "Iterable[str]") -> None:
    """Remember that *unit*'s carry of each of *folds* for *slot* has landed.

    Called by the carry on the slot's lane, right after its group commit and before the
    carrier's order is published, so a writer job on the same lane that runs after it
    finds it.
    """
    if not slot or not unit:
        return
    _remember(slot, unit, frozenset(folds), read=False)


def clear() -> None:
    """Forget every carrier. For ``emit.reset_caches``, which stands in for a restart."""
    with _guard:
        _CARRIES.clear()


def carrier_after(slot: str, unit_id: str, *folds: str) -> str:
    """The slot's newest unit when the slot moved past *unit_id* for any of *folds*, else ``""``.

    *folds* are carried fold names. Each branch, in the order asked, the cheapest first:

    * When *unit_id* is headed with a raw caller key and *folds* name the ledger, the
      newest unit of the slot whose ledger carry joins it (:func:`_joining_slot`) once
      one of that slot's units carried the ledger, known here or read off its log as
      below. Every unit of that slot folds after the raw-key units in its ledger join
      (``session_ledger._joined_units``), so all of them are later than *unit_id*.
    * ``""`` when *unit_id* is the slot's newest unit, the ordinary writer: the
      succession is cached and no log is opened. The slot is the one the listing files
      *unit_id* under, whatever *slot* the caller passed; ``""`` when no slot does, or
      there is no session root.
    * The newest unit when a unit AFTER *unit_id* in the succession is known to have
      carried one of *folds*: its carry was committed in this process
      (:func:`note_carried`), or its log was read here before. No log is opened.
    * The newest unit when *unit_id* is already closed ``superseded``: its successor
      carried every fold it held, and retention may collect it. A tail read.
    * The newest unit when a later unit's log, read once per process
      (:func:`_read_carries`), holds a carry an earlier process wrote: a
      ``session/carried`` for the slot naming one of *folds*. A restart
      forgets this process's notes, and a unit a session-map key still maps is never
      closed, so this read is what finds such a carry then. What it finds is noted, so
      the next write hits the branch above.
    * ``""`` when no later unit carried yet (a carry still to land reads the unit's
      entries when it does): the write then goes where it always went.

    Raises :class:`CarrierUnreadable` when the answer cannot be proven: the session root
    cannot be listed, a crew log anywhere in it holds entries whose header could not be
    read (it may be this slot's carrier), or a read the answer rests on fails -- a listed
    unit's header or opening, a later unit's carry, the named unit's close. Every fact is
    read from one strict snapshot of the store (``store.held_listing``), so the slot, its
    units, their order and the carriers are one store's. While such a crew log exists,
    every slot's hand-over is retried and then reported not landed; transcripts and other
    entries still land. A crew log whose header READ and does not prove (a copied or
    renamed directory, a link) refuses nothing: no listing ever names it, so it is no
    slot's carrier.

    Exact on the slot's lane, where the writer job asks it: the read there sees all of
    the carry's one group commit or none of it. Asked off the lane it is a first guess
    the job asks again.
    """
    return _carrier_after(slot, unit_id, folds)[0]


def _carrier_after(slot: str, unit_id: str, folds: "Iterable[str]") -> "tuple[str, str]":
    """:func:`carrier_after`'s answer, and the slot whose lane decides it.

    That slot is the one the listing files *unit_id* under, or for a unit headed with a
    raw caller key the slot whose ledger carry joins it (:func:`_joining_slot`).
    """
    if not unit_id:
        return "", ""
    lane = ""
    try:
        from kiro_crew.crew_log import projection, store
        from kiro_crew.session_ledger import _FOLD_NAME as ledger_fold

        with store.held_listing() as index:
            if unit_id not in index.get(slot, ()):
                slot = next((key for key, units in index.items() if unit_id in units), "")
            if not slot:
                return "", ""
            lane = _joining_slot(slot) or slot
            wanted = frozenset(folds)
            if lane != slot and ledger_fold in wanted:
                joining = projection.units_in_succession(lane)
                ledger = frozenset((ledger_fold,))
                if joining and (
                    _known_carrier(lane, joining, ledger) or _read_carrier(lane, joining, ledger)
                ):
                    return joining[-1], lane
            units = projection.units_in_succession(slot)
            if unit_id not in units or units[-1] == unit_id:
                return "", lane
            later = units[units.index(unit_id) + 1 :]
            if (
                _known_carrier(slot, later, wanted)
                or _closed_superseded(unit_id)
                or _read_carrier(slot, later, wanted)
            ):
                return units[-1], lane
    except CarrierUnreadable:
        raise
    except Exception as exc:
        # Rendered to text: a kept traceback keeps this frame, and a crew log handle bound in it.
        # Converted, never passed on: a ``CrewLogError`` reaching the writer is a refusal,
        # which it drops at once.
        from kiro_crew.crew_log.store import log_exception_text

        log_exception_text(
            logger,
            logging.DEBUG,
            "crew log %s: could not tell whether slot %s moved on",
            unit_id,
            slot,
        )
        raise CarrierUnreadable(
            f"could not tell whether slot {slot} moved past {unit_id}: {exc}"
        ) from None
    return "", lane


def _joining_slot(header: str) -> str:
    """The slot whose ledger carry joins the units headed with *header*, or ``""``.

    ``""`` unless *header* is a raw caller key (it holds a ``:``, which no slot name this
    build opens does). Then the last name ``session_ledger._slots_named_for`` gives, which
    is the slot the gateway runs that conversation in: a ``cron:<id>`` key's ``cron-<id>``
    tab (its filename fold ``cron_<id>`` names no slot, ``dashboard_slot_key``) and any
    other key's filename fold. That slot's ledger carry folds these units
    (``session_ledger.ledger_aliases``) and is committed on its lane, so a write into
    one of them is decided there. Derived from the header alone, so the lane is the same
    before that slot has a unit and after.
    """
    if ":" not in header:
        return ""
    from kiro_crew.session_ledger import _slots_named_for

    return _slots_named_for(header)[-1]


def note_writer_slot(unit: str) -> None:
    """Note *unit*'s writer key from its header: for a unit this process holds no key for.

    The header's slot, or for a raw caller key the slot joining it (:func:`_joining_slot`),
    which is the lane :func:`hand_to_carrier` asks for. The writer keeps the key a queued
    job was admitted under for as long as the unit owes work, so a raw key noted here
    would keep the job, and the copy it queues onto the joining lane, off that lane.
    """
    from kiro_crew import session_ledger
    from kiro_crew.crew_log import writer_groups

    header = session_ledger.canonical_slot("", unit)
    writer_groups.note_unit_slot(unit, _joining_slot(header) or header)


@functools.lru_cache(maxsize=None)
def folds_fed_by(entry_type: str) -> "tuple[str, ...]":
    """Every carried fold an *entry_type* entry can move, by the fold registry's own sets.

    A ``work/recorded`` entry moves the board's ``work`` and ``workstreams`` folds, the
    work tree, the worker rows and ``status``; ``work/charged`` moves ``workstreams`` and
    ``status``. Read off each fold's ``affects`` (``_Fold.touched_by_type``) rather than
    listed here, so a fold that starts reading the type is asked about the day it does.
    Cached: the registry is built at import and never changes.
    """
    from kiro_crew.crew_log import projection

    return tuple(
        name
        for name in sorted(projection.CARRIED_FOLD_NAMES)
        if projection._FOLDS[name].touched_by_type(entry_type)
    )


def hand_to_carrier(
    slot: str,
    unit: str,
    folds: "Iterable[str]",
    land: "Callable[..., None]",
    what: str,
    on_drop: "Callable[[], None] | None" = None,
    *,
    requeued: bool = False,
) -> bool:
    """Hand ``land(newer)`` to the slot's newest unit when it carried one of *folds* past *unit*.

    *folds* are the carried folds the entry feeds.
    From the writer job that was about to append into *unit*, on the slot's lane (the
    writer thread, or the caller's under the writer's inline claim; the module docstring
    says why that lane decides). True when the job was handed on: the caller then appends
    nothing, and the follow-on job, in the newer unit's own bucket, runs *land* there,
    which asks again. False when the entry belongs in *unit* (:func:`carrier_after`
    answered ``""``). The slot is the one the listing files *unit* under, or for a unit
    headed with a raw caller key the slot whose ledger carry joins it
    (:func:`_joining_slot`), and the newer unit is noted under it for the writer first, so
    its bucket is held to the same lane.

    The answer is exact only on the slot's lane, so the job asks the writer's own hold
    (``writer_groups.held_on_slot_lane``), never the key map: a key forgotten between the
    submit and the claim, and noted again before this runs, leaves the map saying "keyed"
    of a bucket the writer claimed alone. A job not held on its slot's lane notes the slot
    and queues ``land(unit, requeued=True)``, which the writer puts where this job was,
    ahead of every job queued after it, and claims on that lane, where it asks again. A requeued job still not held there raises :class:`CarrierUnreadable`, so
    the writer retries it and reports it not landed once it gives up; it never decides off
    the lane. A slot the key will not take (over the writer's key limits) has no lane, and
    no carry is ever committed for it (``emit_session._write_carries`` stands down on the
    same check), so the job decides where it is.

    *on_drop* is the follow-on's drop hook: the writer runs it once if it gives that job
    up for good, since the job that handed the entry on has finished and its own hooks
    tell nothing. Raises :class:`CarrierUnreadable` when :func:`carrier_after` could not
    prove either answer: the job is retried, and one the writer gives up on is reported as
    not landed.
    """
    newer, indexed = _carrier_after(slot, unit, tuple(folds))
    from kiro_crew.crew_log import writer_groups
    from kiro_crew.crew_log.emit_runtime import _hand_over
    from kiro_crew.crew_log.writer import WriteJob

    if indexed and not writer_groups.held_on_slot_lane(unit, indexed):
        if writer_groups.slot_of(unit) != indexed:
            writer_groups.note_unit_slot(unit, indexed)
        if writer_groups.slot_of(unit) == indexed:
            if requeued:
                raise CarrierUnreadable(
                    f"crew log {unit}: the writer did not hold it to slot {indexed}'s lane"
                )
            follow_on = functools.partial(land, unit, requeued=True)
            _hand_over(unit, WriteJob.follow_on(follow_on, what, on_drop))
            return True
    if not newer or newer == unit:
        return False
    if not writer_groups.known(newer):
        writer_groups.note_unit_slot(newer, indexed)
    follow_on = functools.partial(land, newer)
    _hand_over(newer, WriteJob.follow_on(follow_on, what, on_drop))
    return True


def _remember(slot: str, unit: str, carried: "frozenset[str]", *, read: bool) -> None:
    """Merge *carried* into what *unit* is known to have carried for *slot*; mark it *read*."""
    key = (_home(), slot, unit)
    with _guard:
        held, was_read = _CARRIES.get(key, _UNKNOWN)
        _CARRIES[key] = (held | carried, was_read or read)
        _CARRIES.move_to_end(key)
        while len(_CARRIES) > CARRIERS_LIMIT:
            _CARRIES.popitem(last=False)


def _known_carrier(slot: str, later: "tuple[str, ...]", wanted: "frozenset[str]") -> bool:
    """Whether one of *later* is known here to have carried one of *wanted*. Opens no log."""
    home = _home()
    with _guard:
        return any(_CARRIES.get((home, slot, unit), _UNKNOWN)[0] & wanted for unit in later)


def _read_carrier(slot: str, later: "tuple[str, ...]", wanted: "frozenset[str]") -> bool:
    """Whether one of *later* holds a carry of one of *wanted* on disk, reading each unread one.

    Newest first, and a unit is read once per process (:data:`_CARRIES`): the first read
    after a restart pays for it, and every write after that hits :func:`_known_carrier`.
    A unit whose read failed raises :class:`CarrierUnreadable` and is left unread, so it
    is read again when the job is retried: an unproven unit is never skipped as "no carry".
    """
    home = _home()
    for unit in reversed(later):
        with _guard:
            read = _CARRIES.get((home, slot, unit), _UNKNOWN)[1]
        if read:
            continue
        carried = _read_carries(slot, unit)
        if carried is None:
            continue
        _remember(slot, unit, carried, read=True)
        if carried & wanted:
            return True
    return False


def _read_carries(slot: str, unit: str) -> "frozenset[str] | None":
    """What *unit*'s log holds of a carry for *slot*, read off the file; ``None`` when unread.

    The folds its ``session/carried`` entries for *slot* name. A unit holds at most one
    carry (the slot carry runs for a unit when it is created), and
    ``emit_session._write_carries`` appends it in ONE group commit. So the segments are read
    oldest first and the read stops at the first record after that run; a unit holding none
    is read through once. A raw record without the marker is skipped unparsed, so a message
    body costs no parse. ``None`` for a unit whose directory does not exist, which carried
    nothing. Raises :class:`CarrierUnreadable` when the read failed: that proves nothing,
    and is never read as "no carry".
    """
    from kiro_crew.crew_log import store
    from kiro_crew.crew_log.errors import CrewLogError
    from kiro_crew.crew_log.schema import KIND_SESSION, MAX_ENTRY_BYTES
    from kiro_crew.jsonl_util import UnreadableRecord, strict_raw_records

    found: set[str] = set()
    in_run = False
    try:
        directory = store.crew_log_dir(KIND_SESSION, unit)
        children = list(directory.iterdir())
    except FileNotFoundError:
        return None
    except (OSError, ValueError, CrewLogError) as exc:
        raise CarrierUnreadable(
            f"crew log {unit}: its carry for slot {slot} could not be read: {exc}"
        ) from None
    try:
        segments = sorted(
            (
                (first, child)
                for child in children
                if (first := store._segment_first_seq(child)) is not None
            ),
            key=lambda pair: pair[0],
        )
        for _first, child in segments:
            with open(child, "rb") as handle:
                for raw in strict_raw_records(handle, child, cap=MAX_ENTRY_BYTES):
                    keys = _carry_keys(raw, slot)
                    if keys is None:
                        if in_run:
                            return frozenset(found)
                        continue
                    in_run = True
                    found |= keys
    except (OSError, ValueError, UnreadableRecord):
        store.log_exception_text(
            logger,
            logging.DEBUG,
            "crew log %s: its carry for slot %s could not be read",
            unit,
            slot,
        )
        raise CarrierUnreadable(f"crew log {unit}: its carry for slot {slot} could not be read")
    return frozenset(found)


def _carry_keys(raw: bytes, slot: str) -> "frozenset[str] | None":
    """The keys one raw record adds when it is part of a carry, ``None`` when it is not."""
    if _CARRY_NEEDLE not in raw:
        return None
    from kiro_crew.crew_log import store
    from kiro_crew.crew_log.entry_types import SLOT_CARRY_ENTRY_TYPE
    from kiro_crew.crew_log.schema import Entry

    parsed = store._parses_to_object(raw.strip())
    entry = Entry.from_dict(parsed) if parsed is not None else None
    if entry is None:
        return None
    data = entry.data
    if entry.type == SLOT_CARRY_ENTRY_TYPE:
        fold = data.get("fold")
        if data.get("slot") == slot and isinstance(fold, str) and fold:
            # A carry also answers for the folds it names blank: a later carry resumes from it
            # and does not read the unit a late write for one of them would land in.
            blank = data.get("blank")
            named = (
                {name for name in blank if isinstance(name, str)}
                if isinstance(blank, list)
                else set()
            )
            return frozenset({fold, *named})
        return frozenset()
    return None


def _closed_superseded(unit_id: str) -> bool:
    """Whether *unit_id*'s newest lifecycle entry is a ``superseded`` close. A tail read.

    ``False`` for a unit whose directory does not exist. Raises :class:`CarrierUnreadable`
    when the tail could not be read: a failed read is never "not superseded".
    """
    from kiro_crew.crew_log.entry_types import SUPERSEDED_CLOSE_REASON
    from kiro_crew.crew_log.errors import CrewLogError
    from kiro_crew.crew_log.schema import KIND_SESSION
    from kiro_crew.crew_log.store import _newest_close, crew_log_dir

    try:
        closed = _newest_close(crew_log_dir(KIND_SESSION, unit_id), strict=True)
    except FileNotFoundError:
        return False
    except (OSError, ValueError, CrewLogError) as exc:
        raise CarrierUnreadable(f"crew log {unit_id}: its close could not be read: {exc}") from None
    return closed is not None and closed.data.get("reason") == SUPERSEDED_CLOSE_REASON


def _home() -> str:
    from kiro_crew.config.paths import data_home

    return str(data_home())
