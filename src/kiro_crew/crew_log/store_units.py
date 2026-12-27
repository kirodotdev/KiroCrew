"""Finding units on disk and proving which unit a directory holds.

A unit is identified by its header, read from disk and accepted only when the id it stores
folds back to its directory (``_proved_header``, ``_unit_header_object``). The header reads
(``unit_header_slot``, ``unit_header_created_at``, ``unit_opened_previous``,
``unit_opened_session_key``), the listings
(``unit_ids``, ``unit_dirs``, ``unit_dir_for``, ``unprovable_session_units``) and the slot
index rest on that proof. The slot index says which session units each slot ran under
(``session_units_by_slot``, ``session_units_for_slot``); it is cached in ``_slot_index``
against a fingerprint of the root, and in strict mode a child that holds entries but cannot
be proved is refused.

A decision that must read the store once (the late-write hand-over, the slot carry's fold
and its commit check) holds one strict listing for its whole span (:func:`held_listing`):
inside it :func:`session_units_by_slot` answers with that listing, and each listed session
unit's header and opening are read at most once, strictly, so no fact of the decision
rests on a second look at the store or on a read that failed.
"""

from __future__ import annotations

import errno
import os
import stat
import threading
import time
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from kiro_crew.crew_log.errors import CODE_BAD_HEADER, CrewLogError
from kiro_crew.crew_log.schema import KIND_SESSION, require_kind
from kiro_crew.crew_log.store_paths import (
    _checked_crew_log_root,
    _segment_first_seq,
    crew_log_dir,
)
from kiro_crew.crew_log.store_segment_reads import (
    _has_content,
    _parses_to_object,
    _read_header_line,
    read_head,
)
from kiro_crew.session_ledger import _store_name, is_link


class _HeldListing:
    """One decision's strict listing, and the headers and openings read under it."""

    __slots__ = ("by_slot", "listed", "headers", "openings", "segments", "recorded")

    def __init__(self, by_slot: "dict[str, tuple[str, ...]]") -> None:
        self.by_slot = by_slot
        self.listed = frozenset(unit for units in by_slot.values() for unit in units)
        self.headers: "dict[str, dict[str, Any]]" = {}
        self.openings: "dict[str, tuple[bool, dict[str, Any] | None]]" = {}
        #: Each listed unit's segments when a read under this listing first reached it.
        self.segments: "dict[str, frozenset[tuple[Path, int]]]" = {}
        #: Units explicitly recorded for a decision that reads their whole slots.
        self.recorded: "set[str]" = set()


#: The strict listing the running decision holds (:func:`held_listing`), or None outside
#: one. A context variable, so it is the holding thread's alone.
_HELD_LISTING: "ContextVar[_HeldListing | None]" = ContextVar("crew_log_held_listing", default=None)


@contextmanager
def held_listing(*, record_units: "Collection[str]" = ()) -> "Iterator[dict[str, tuple[str, ...]]]":
    """Hold ONE strict slot listing for a decision, and yield it.

    Inside, :func:`session_units_by_slot` (strict or not) answers with this listing and
    lists nothing, and a listed session unit's header (:func:`_unit_header_object`) and
    opening (:func:`_opening_data`) are read once and kept: a header that will not prove
    again, or an opening that will not read, raises ``CrewLogError`` naming the unit
    instead of answering "cannot prove". So every fact the decision reads is one store's,
    and a read that failed is never taken as an answer. A session root that does not exist
    holds no unit, the empty listing; any other failure of the strict listing raises at
    entry. A nested entry takes a listing of its own and gives the outer one back on exit.
    Units the listing does not name are read as they are outside.

    The listing leaves out a child whose header READ and does not prove, and a link
    (``omit_disproved``): no reader lists it under any slot, so no decision held here can
    rest on it, and one such stray must not refuse every slot's hand-over and carry for
    as long as it exists. A child whose header could not be read is still refused. Every
    holder only decides whether a write, a carry or a chat's delete goes ahead; nothing it
    lists is removed on its word (retention, ``retention_joins``, and the delete's removal,
    ``slot_teardown``, each read a listing of their own).

    With *record_units*, the named slots' units are recorded as the listing is taken, so
    retention that starts before a read reaches one still counts as the unit leaving
    (:func:`_listed_unit_lost`). :func:`record_held_listing_slots` can replace that scope
    after discovery adds slots. A unit verified to hold no segment content is left out of
    this holder's private map, so cached empty residue cannot enter ordering or opening;
    a unit observed with content stays recorded. The cost is one directory read per unit
    in the named slots, and the only one this listing makes of that unit's folder: every
    later check stats what it recorded. Other holders record a unit only when a read
    first reaches it.
    """
    token = _HELD_LISTING.set(None)
    try:
        try:
            by_slot = session_units_by_slot(strict=True, omit_disproved=True)
        except FileNotFoundError:
            by_slot = {}
        held = _HeldListing(by_slot)
        _HELD_LISTING.set(held)
        if record_units:
            record_held_listing_slots(record_units)
        yield held.by_slot
    finally:
        _HELD_LISTING.reset(token)


def record_held_listing_slots(slots: "Collection[str]") -> None:
    """Record only *slots*' units under the current held listing.

    Replaces the recording scope, including units reached lazily while discovering the
    slots. Units already recorded in a prior scope are not scanned again. Empty residue,
    judged from the recorded segments, is removed from the held slot map before a fold
    can order or open it.
    """
    held = _HELD_LISTING.get()
    if held is None:
        raise RuntimeError("record_held_listing_slots requires a held listing")
    selected = {unit_id for slot in slots for unit_id in held.by_slot.get(slot, ())}
    held.segments = {
        unit_id: segments for unit_id, segments in held.segments.items() if unit_id in selected
    }
    held.recorded.intersection_update(selected)
    empty: set[str] = set()
    for unit_id in selected - held.recorded:
        _listed_unit_lost(KIND_SESSION, unit_id)
        if _recorded_no_segment(unit_id) and not _listed_unit_lost(KIND_SESSION, unit_id):
            empty.add(unit_id)
            held.segments.pop(unit_id, None)
        held.recorded.add(unit_id)
    if empty:
        held.by_slot = {
            slot: tuple(unit for unit in units if unit not in empty)
            for slot, units in held.by_slot.items()
        }
        held.by_slot = {slot: units for slot, units in held.by_slot.items() if units}
        held.listed = frozenset(unit for units in held.by_slot.values() for unit in units)


#: True while a write destination is being chosen (:func:`destination_reads`).
_DESTINATION_READS: "ContextVar[bool]" = ContextVar("crew_log_destination_reads", default=False)


@contextmanager
def destination_reads() -> "Iterator[None]":
    """Inside, no slot-index read takes a map that is not yet confirmed.

    Entered by every lookup that names the unit a write lands in
    (``session_ledger.newest_work_unit``, ``session_ledger.work_crew_log_units``), so a
    report, steer or relay never files into a unit chosen from the no-wait map, whoever
    calls them, and by the work-ledger rebuild, which rewrites a board from what it
    reads. Nothing else changes: a non-strict read here waits and lists as it would
    with no unconfirmed map cached, and its failures read as they do outside.
    """
    token = _DESTINATION_READS.set(True)
    try:
        yield
    finally:
        _DESTINATION_READS.reset(token)


def listing_held(unit_id: str = "") -> bool:
    """Whether a decision holds a listing here; with *unit_id*, one that names that unit."""
    held = _HELD_LISTING.get()
    if held is None:
        return False
    return not unit_id or unit_id in held.listed


def _held_for(kind: str, unit_id: str) -> "_HeldListing | None":
    """The held listing when it names session unit *unit_id*, else None."""
    held = _HELD_LISTING.get()
    if held is None or kind != KIND_SESSION or unit_id not in held.listed:
        return None
    return held


class ListedUnitUnreadable(CrewLogError):
    """A unit a held listing names is leaving or has left: the store changed under the decision.

    Its own type so a holder can tell the store moving under it (retry on a fresh
    listing) from a store it cannot read at all (permission, I/O), which stays a plain
    ``CrewLogError`` or ``OSError``.
    """


def _unread_listed(
    unit_id: str, what: str, cause: "BaseException | None" = None
) -> "CrewLogError | OSError":
    """The refusal for a listed unit whose *what* will not read again under a held listing.

    ``ListedUnitUnreadable`` when the read met the unit changing: a file or the unit
    itself missing (retention unlinks segments in place, then the directory), or the
    unit failing its own proof (a link, no segment, a header naming another unit). A read
    that met any other operating-system error (permission, I/O) or the store's own
    refusal keeps it. A read that reported only "cannot prove" asks the unit once, so
    an unreadable unit is told apart from a vanishing one.
    """
    failure = cause
    if failure is None:
        try:
            os.listdir(_checked_crew_log_root(KIND_SESSION) / _store_name(unit_id))
        except (CrewLogError, OSError) as probe:
            failure = probe
    if isinstance(failure, CrewLogError) or (
        # No errno marks the reads' own refusals; ENOENT and ENOTDIR a unit leaving.
        isinstance(failure, OSError)
        and failure.errno not in (None, errno.ENOENT, errno.ENOTDIR)
    ):
        return failure
    return ListedUnitUnreadable(
        f"session crew log {unit_id!r}: its {what} will not read again, so the listing "
        "this decision holds cannot be relied on",
        code=CODE_BAD_HEADER,
        field="id",
    )


def _listed_unit_lost(kind: str, unit_id: str, *, unreadable_raises: bool = False) -> bool:
    """Whether retention has taken part of listed unit *unit_id* since a read reached it.

    Under a held listing that names the unit, the first call (which can be made as the
    listing is taken, :func:`held_listing`) records the unit's directory and segments,
    each by name and inode, from the one read of its folder this listing makes. Every
    later call answers whether anything recorded has gone since, from a ``stat`` of each
    recorded path, so the number of folder reads stays one per unit however often the
    decision asks. An inode as well as a name, so a unit removed and made again under the
    listing counts as lost. Retention removes a whole unit, segment by segment in
    directory order and then the directory, so any loss is the unit leaving and the
    decision should list again. A segment that appears after the record (a writer
    rolling) is not a loss and is not recorded: retention takes only a unit closed for
    good, which no writer rolls, and it takes every segment it listed, recorded ones
    included. A layout that stays as it was keeps its own error, so a rebuild is never
    told to retry a store that will read the same way next time. With *unreadable_raises*,
    a recorded path that will not stat now (a permission, an I/O error) raises that error
    instead of reading as unchanged, for a check after which nothing reads the unit
    again. False outside such a listing.
    """
    held = _held_for(kind, unit_id)
    if held is None:
        return False
    directory = crew_log_dir(kind, unit_id)
    seen = held.segments.get(unit_id)
    if seen is None:
        now: "set[tuple[Path, int]]" = set()
        try:
            now.add((directory, os.stat(directory).st_ino))
            # The unit's one folder read under this listing, with the inodes it carries.
            with os.scandir(directory) as entries:
                for entry in entries:
                    if _segment_first_seq(Path(entry.name)) is not None:
                        now.add((directory / entry.name, entry.inode()))
        except FileNotFoundError:
            pass  # gone, or part of it went as it was read: nothing more to lose
        except OSError:
            # Not readable now (a permission, an I/O error): that is never a loss, and the
            # read reports it itself rather than being told to rebuild again.
            return False
        held.segments[unit_id] = frozenset(now)
        return not directory.is_dir()
    # shortcut: a unit removed and made again under one listing can reuse the freed
    # inodes and read as unchanged; unit ids are fresh per ACP session, so a gateway does
    # not make one again. Add the change time to the key if ids are ever reused.
    # ``lstat``, as the folder read records each entry: a segment that is a link is
    # compared as the link it was listed as, not as the file it points at.
    for path, inode in seen:
        try:
            if os.lstat(path).st_ino != inode:
                return True
        except (FileNotFoundError, NotADirectoryError):
            return True
        except OSError:
            if unreadable_raises:
                raise
            return False  # not readable now: never a loss, as above
    return not directory.is_dir()


def _recorded_no_segment(unit_id: str) -> bool:
    """Whether held-listing unit *unit_id* is a real folder whose recorded segments hold
    no content: :func:`_holds_no_segment` over the one folder read
    :func:`_listed_unit_lost` recorded, so asking costs no second read of the folder.
    False when nothing was recorded (the folder would not read)."""
    held = _HELD_LISTING.get()
    recorded = held.segments.get(unit_id) if held is not None else None
    if recorded is None:
        return False
    directory = crew_log_dir(KIND_SESSION, unit_id)
    try:
        if is_link(directory) or not directory.is_dir():
            return False
        return not any(_has_content(path) for path, _inode in recorded if path != directory)
    except OSError:
        return False


def recorded_segment_paths(kind: str, unit_id: str) -> "list[Path] | None":
    """The segments the held listing recorded for *unit_id*, oldest first, or None.

    Only for a unit recorded for a read of its whole slot (:func:`record_held_listing_slots`):
    that decision's reads of the unit's segment names, header and opening take them from
    the one folder read the record made, so it lists each such folder once. A segment a
    writer rolls after the record is not among them, so those reads see the unit as it
    stood when it was recorded; a recorded segment that has gone since fails its read,
    and the unit reads as lost (:func:`_listed_unit_lost`). Only the board rebuild
    records units, and it only reads them, so no append is aimed by a record. None
    outside such a listing, for a unit it did not record, and for one whose folder would
    not read.
    """
    held = _held_for(kind, unit_id)
    if held is None or unit_id not in held.recorded:
        return None
    recorded = held.segments.get(unit_id)
    if recorded is None:
        return None
    found = sorted(
        (first, path)
        for path, _inode in recorded
        if (first := _segment_first_seq(path)) is not None
    )
    return [path for _first, path in found]


def refuse_lost_listed_units() -> None:
    """Raise ``ListedUnitUnreadable`` when any unit recorded under the held listing lost a file.

    The last check of a decision that read the whole store: a unit whose files go after a
    read finished with it is caught here, before the decision acts on what it read. It
    stats each recorded path and lists no unit's folder. A recorded path that will not
    stat raises its ``OSError``: the unit cannot be shown unchanged, and no later read
    reports it.
    """
    held = _HELD_LISTING.get()
    for unit_id in sorted(held.segments) if held is not None else ():
        if _listed_unit_lost(KIND_SESSION, unit_id, unreadable_raises=True):
            raise _unread_listed(unit_id, "log")


def _unit_header_object(kind: str, unit_id: str) -> "dict[str, Any] | None":
    """*unit_id*'s header line, parsed FROM DISK, or None when it cannot be proved.

    An independent second answer to "whose crew log is this", for a caller that
    reached the unit id through a channel it does not fully trust. The header is
    written once by the emitter at creation and never rewritten, and it is inside
    the fenced crew log tree, so it does not move when a mapping does.

    None for every reason a caller must not proceed on: no directory, no segment,
    an unreadable or unparseable header, or a header whose own id does not fold
    back to this directory (the same refusal the sweep makes, since a directory
    carrying another unit's id would answer for that other unit). None is "cannot
    prove", never "that field is absent", so a reader that requires a match
    refuses rather than guessing.

    Read-only: it takes no lease and writes nothing. A concurrent append cannot
    change a header, so what it reports stands for as long as that file lives.

    Under a held listing (:func:`held_listing`) a session unit that listing names is read
    once and its header kept, and one that cannot be proved raises ``CrewLogError``.
    """
    require_kind(kind)
    held = _held_for(kind, unit_id)
    if held is None:
        return _read_unit_header(kind, unit_id)
    parsed = held.headers.get(unit_id)
    if parsed is None:
        parsed = _read_unit_header(kind, unit_id)
        if parsed is None:
            # The header read keeps no cause; the opening's read of the same segment
            # raises the one it meets, so a fault no retry clears keeps its own type.
            _read_opening(kind, unit_id, strict=True)
            raise _unread_listed(unit_id, "header")
        held.headers[unit_id] = parsed
    return parsed


def _read_unit_header(kind: str, unit_id: str) -> "dict[str, Any] | None":
    """:func:`_unit_header_object`'s read of the disk."""
    try:
        named = _checked_crew_log_root(kind) / _store_name(unit_id)
        if is_link(named):
            return None
        directory = crew_log_dir(kind, unit_id)
    except (CrewLogError, OSError):
        return None
    listed = recorded_segment_paths(kind, unit_id)
    return _proved_header(directory) if listed is None else _proved_header(directory, listed=listed)


def _proved_header(
    directory: Path, *, listed: "list[Path] | None" = None
) -> "dict[str, Any] | None":
    """*directory*'s header, but only when the header's own id folds back to it.

    The half of :func:`unit_header_slot` that a caller which reached a store by
    PATH can use -- the slot scan walks the kind root and never learns an id until
    it reads one. Every reason to refuse is the same: a linked directory (it names
    somewhere else), a store with no segment, an unreadable or unparseable header,
    or a header whose ``id`` does not fold to this directory's name, which would
    make this store answer for a different unit.

    ``None`` is "cannot prove", never "no such field", so a caller that needs a
    value refuses rather than guessing. Read-only: it takes no lease. *listed* is the
    directory's segments as a held listing recorded them (:func:`recorded_segment_paths`),
    read instead of listing the directory again.
    """
    try:
        if is_link(directory):
            return None
        segments = [
            (first, child)
            for child in (directory.iterdir() if listed is None else listed)
            if (first := _segment_first_seq(child)) is not None
        ]
    except OSError:
        return None
    if not segments:
        return None
    segments.sort(key=lambda pair: pair[0])
    try:
        raw_header = _read_header_line(segments[0][1])
        if raw_header is None:
            return None
        parsed = _parses_to_object(raw_header)
    except (OSError, ValueError):
        return None
    if not parsed:
        return None
    own_id = parsed.get("id")
    if not isinstance(own_id, str) or not own_id or _store_name(own_id) != directory.name:
        return None
    return parsed


def unit_header_slot(kind: str, unit_id: str) -> "str | None":
    """The slot recorded in *unit_id*'s HEADER, or None when it cannot be proved."""
    parsed = _unit_header_object(kind, unit_id)
    if parsed is None:
        return None
    slot = parsed.get("slot")
    return slot if isinstance(slot, str) and slot else None


def unprovable_session_units() -> int:
    """How many session-kind units under the root have a header that cannot be proved.

    A slot-keyed fold reaches its units through their headers, so a unit this
    cannot read is a unit no fold will see; a caller that must know its fold was
    complete asks this first. The session tree's checkpoint folder sits beside the
    units and is not one, so it is skipped by name, as the tree's own seed skips it.
    """
    # circular import: the checkpoint module imports the store facade this owner feeds.
    from kiro_crew.crew_log.checkpoint import CHECKPOINT_DIR

    try:
        root = _checked_crew_log_root(KIND_SESSION)
        names = sorted(child.name for child in root.iterdir() if child.name != CHECKPOINT_DIR)
    except (CrewLogError, OSError):
        return 0
    return sum(1 for name in names if _unprovable_unit(root / name))


def _unit_directory_absent(directory: Path) -> bool:
    """Whether *directory* can be proved absent without hiding a stat failure."""
    try:
        os.lstat(directory)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False
    return False


def _unit_segments(directory: Path) -> "frozenset[tuple[str, int]] | None":
    """*directory*'s segments by name and inode, or ``None`` when it will not list."""
    try:
        with os.scandir(directory) as entries:
            return frozenset(
                (entry.name, entry.inode())
                for entry in entries
                if _segment_first_seq(Path(entry.name)) is not None
            )
    except OSError:
        return None


def _unprovable_unit(directory: Path) -> bool:
    """Whether *directory* is a unit whose header does not prove and that holds content.

    ``create`` makes the folder and publishes the header as a second step, and retention
    removes the folder last, so a unit met as either runs can look headerless for a
    moment. A folder that is gone, holds no content, proves when asked again, or whose
    segments changed while it was asked (retention removes them one at a time, header
    segment first) is the store changing, not a unit no fold will see, and does not count.
    """
    if _proved_header(directory) is not None:
        return False
    before = _unit_segments(directory)
    return (
        not _holds_no_segment(directory)
        and _proved_header(directory) is None
        and not _holds_no_segment(directory)
        and not _unit_directory_absent(directory)
        and _unit_segments(directory) == before
    )


def _holds_no_segment(directory: Path) -> bool:
    """Whether *directory* is a real folder holding no segment with content.

    What a removal leaves when it stops after the segments (its ``rmdir`` failed, or a
    lock was opened again after it): residue that holds no record, so no fold can miss
    anything by leaving it out. A folder that will not list, or a link, is not known
    to hold nothing, so it answers False.
    """
    try:
        if is_link(directory) or not directory.is_dir():
            return False
        return not any(
            _segment_first_seq(child) is not None and _has_content(child)
            for child in directory.iterdir()
        )
    except OSError:
        return False


#: The cached slot map, the root identity it was built from, and the children that
#: scan could NOT prove. Replaced WHOLE, so a reader loads one reference and sees
#: either the old triple or the new one. Rebuilds take ``_SLOT_INDEX_BUILD`` one at a
#: time, so callers that miss together share one scan. ``None`` means nothing is cached.
_slot_index: "tuple[tuple[Any, ...], dict[str, tuple[str, ...]], tuple[str, ...]] | None" = None

#: ``[0]`` is ``(stat, triple, first_listed_ns, verified)`` for the ``_slot_index``
#: triple, or None. *stat* is the root stat taken just before the listing that produced
#: *triple*; *first_listed_ns* is the monotonic time the first listing under that stat
#: COMPLETED; *verified* says a second listing, whose stat was taken at least
#: :data:`_RACY_WINDOW_NS` after that completion, saw the same stat and the same names.
#: A verified record is served without a listing. An unverified one is served only to a
#: non-strict read, and only when it was listed after this process's latest unit change
#: (:data:`_SLOT_INDEX_LISTED`, :func:`session_units_by_slot`). Tied to the triple by
#: identity, so a triple written any other way -- a rebuild, a test planting one -- is
#: never served on a stat it was not built under. A
#: one-slot list mutated in place, never rebound, so the store facade can bind the same
#: object (``_slot_index`` is the one rebound global).
_SLOT_INDEX_TRUST: "list[tuple[tuple[Any, ...] | None, object, int, bool] | None]" = [None]

#: How long after the first listing under a stat the confirming listing must wait. A
#: filesystem stamps a change with a clock that ticks coarser than a listing takes (a
#: kernel tick on ext4 and xfs, 2 s on FAT), so a create landing in the same tick as the
#: listed state can leave mtime, ctime and link count all equal. Every such create
#: happens within one tick of the first listing, so a second listing taken a full window
#: later sees it by name. After that, a change can only stamp a later tick than the one
#: the stat holds, so an equal stat means an equal directory. Only the root's own stamps
#: are compared with each other; the local clock measures elapsed time and is never
#: compared with a filesystem stamp, so a data home whose server clock is off this
#: host's is handled the same way. This is git's "racily clean" rule without its clock
#: comparison.
_RACY_WINDOW_NS = 2_000_000_000

#: ``[0]`` is ``(root identity, {name: (slot, unit id, createdAt order) or None}, map)``
#: from the last full listing: every child whose header was proved, None for one that
#: names no slot, and the ``_slot_index`` triple that listing built. Unproven children
#: are absent, so the next listing reads them again. A one-slot list mutated in place,
#: like :data:`_SLOT_INDEX_TRUST`.
_PROVED_ROWS: (
    "list[tuple[tuple[Any, ...], dict[str, tuple[str, str, int] | None], object] | None]"
) = [None]

#: Held while :func:`session_units_by_slot` lists the root and reads headers, so callers
#: that miss the cache together share one listing. The O(1) cache hit never takes it.
_SLOT_INDEX_BUILD = threading.Lock()

#: The runtime fabric's shared listings (``fabric_store_units.shared_listing``): how
#: many started and finished, whether one is running, and the latest one's outcome.
#: Guarded by :data:`_SLOT_SCAN_DONE`. Unused with the fabric off.
_SLOT_SCAN_STATE: "dict[str, Any]" = {"started": 0, "done": 0, "running": False, "outcome": None}
_SLOT_SCAN_DONE = threading.Condition()

#: ``[0]`` counts the times this process added a unit to a kind root or took one out of
#: it (:func:`_note_local_unit_change`). A create can leave the root's stat equal inside
#: one timestamp tick, so an unverified map whose listing began before this process's own
#: latest change is never served: the process's next read lists and sees its change.
_LOCAL_UNIT_CHANGES: "list[int]" = [0]
_LOCAL_UNIT_CHANGE_LOCK = threading.Lock()

#: ``[0]`` is ``(triple, local changes)`` for the ``_slot_index`` triple, saved by the
#: listing that built or matched it: the value of :data:`_LOCAL_UNIT_CHANGES` when that
#: listing began. A listing that fails saves nothing here.
_SLOT_INDEX_LISTED: "list[tuple[object, int] | None]" = [None]


def _note_local_unit_change() -> None:
    """Record that this process added a unit to a kind root or took one out of it."""
    with _LOCAL_UNIT_CHANGE_LOCK:
        _LOCAL_UNIT_CHANGES[0] += 1


def _monotonic_ns() -> int:
    """The local elapsed-time clock the confirming listing waits on."""
    return time.monotonic_ns()


def _root_stat_key(root: Path) -> "tuple[Any, ...] | None":
    """The root's identity, change stamps and link count, from one ``stat``.

    None when the root will not stat.
    """
    try:
        stat = root.stat()
    except OSError:
        return None
    return (
        str(root),
        stat.st_dev,
        stat.st_ino,
        stat.st_mtime_ns,
        stat.st_ctime_ns,
        stat.st_nlink,
        stat.st_size,
    )


def _next_trust(
    stat_key: "tuple[Any, ...] | None", triple: object, started_ns: int, done_ns: int
) -> "tuple[tuple[Any, ...] | None, object, int, bool] | None":
    """The trust record after a listing under *stat_key* produced *triple*.

    *started_ns* is read before this call's stat and *done_ns* after its listing. A
    listing under the same stat as a record for the same triple confirms it when its stat
    was taken a full window after that record's first listing COMPLETED, so a stall
    anywhere inside either call cannot shrink the gap between the two looks. Any other
    listing starts a new, unconfirmed record stamped with its own completion.
    """
    if stat_key is None:
        return None
    held = _SLOT_INDEX_TRUST[0]
    if held is not None and held[0] == stat_key and held[1] is triple:
        confirmed = held[3] or started_ns - held[2] >= _RACY_WINDOW_NS
        return (stat_key, triple, held[2], confirmed)
    return (stat_key, triple, done_ns, False)


def _slot_root_fingerprint(root: Path, names: "list[str]") -> "tuple[Any, ...]":
    """What must be unchanged for a cached slot map to still be current.

    A unit's slot NEVER changes -- the header is written once and never rewritten
    -- so the only thing that can invalidate the map is a unit appearing or
    disappearing, and both rename an entry in this directory.

    The NAMES are in the key, not just how many there are. A count plus an mtime
    cannot tell one set of children from another: a purge and a create landing inside
    one mtime granularity tick leave the count equal and the mtime unmoved, and the
    replacement unit's record would then stay invisible for as long as the directory
    sat still. The names are already read to do the scan, so carrying them costs the
    comparison and nothing else. The root's device and inode are in the key too, so a
    different data home (a pod, a test) never reads another one's map.
    """
    try:
        stat = root.stat()
    except OSError:
        return (str(root), None, None, tuple(names))
    return (str(root), stat.st_dev, stat.st_ino, stat.st_mtime_ns, tuple(names))


def session_units_for_slot(slot: str, *, strict: bool = False) -> "tuple[str, ...]":
    """Every session crew log whose HEADER names *slot*, oldest unit first.

    The slot-keyed read path. A slot owns one ACP session id AT A TIME rather than
    for its whole life -- a reset, an agent or model switch and a provider swap all
    cold-start a new id -- so one slot's history is spread across a unit per id it
    ran under, and a fold that answers for the SLOT has to join them. The header is
    what says which slot a unit belongs to: written once at create, never
    rewritten, and inside the fenced tree, so it does not move when a mapping does.
    A unit whose header cannot be PROVED to be its own is left out rather than
    attributed to a slot it may not belong to (see :func:`_proved_header`).

    *strict* is for a caller that VALIDATES against the listing rather than reading
    it, and it refuses on both ways the listing can come back incomplete: a scan that
    could not be made at all, and a child that cannot be proved while already holding
    entries (:func:`_unproven_holding_content`). Without it a read takes the shorter
    listing, which is the right answer for a read -- it says nothing false about what
    it could see -- and the wrong one for a write, which would validate against a
    record missing whatever that unit recorded.

    Ordered by the header's ``createdAt``, then by unit id so a tie is stable.
    That is the order the units were opened in, and therefore the order their
    entries happened in -- a fold applies a later update over an earlier one, so
    reversing it would let a retired session's state win over the live one.

    The per-unit header reads are CACHED against the root's identity, so a reader
    that folds on every loop cycle pays one scan per change to the set of units
    rather than one per read.
    """
    if not slot:
        return ()
    return session_units_by_slot(strict=strict).get(slot, ())


def session_units_by_slot(
    *, strict: bool = False, omit_disproved: bool = False
) -> "dict[str, tuple[str, ...]]":
    """Every session crew log with a provable slot-naming header, grouped by slot.

    The index :func:`session_units_for_slot` looks one slot up in; a caller that
    must look ACROSS slots (a rebuild searching every other slot's units for entries
    naming its board) reads the whole map once instead of scanning per slot. Same
    order within a slot, same cache, same treatment of unprovable children.

    *strict* carries the validating caller's contract down to the scan that decides
    it, because the refusal belongs where the incompleteness is seen rather than
    where the listing is used. It means the same thing either way in: a scan that
    could not be made at all, and a child that cannot be proved while already
    holding entries, are both refused instead of being answered with a listing that
    is quietly short.

    *omit_disproved*, with *strict*, still leaves out a child whose header READ and does
    not prove, and a link (:func:`_header_disproved`): no reader can ever list it, so a
    listing without it is complete. One that could not be read is still refused.

    Inside a held listing (:func:`held_listing`) it answers with that listing, whatever
    *strict* says, and lists nothing.
    """
    held = _HELD_LISTING.get()
    if held is not None:
        return held.by_slot
    try:
        root = _checked_crew_log_root(KIND_SESSION)
    except (CrewLogError, OSError):
        if strict:
            raise
        return {}
    may_lag = not strict and not _DESTINATION_READS.get()

    def servable(
        stat_key: "tuple[Any, ...] | None",
    ) -> "tuple[tuple[Any, ...], bool] | None":
        """The cached map and whether it is verified, when this read may take it; else None.

        A map is servable when a listing under *stat_key* built it and nothing it could
        not prove has since become provable. A verified map is servable to every caller.
        An unverified one only to a non-strict caller choosing no write destination
        (:func:`destination_reads`), and only when its listing began after this
        process's latest unit change, so a process always sees its own creates and
        removals.
        """
        cached = _slot_index
        trust = _SLOT_INDEX_TRUST[0]
        if (
            cached is None
            or trust is None
            or trust[1] is not cached
            or stat_key is None
            or trust[0] != stat_key
            or _any_now_provable(root, cached[2])
        ):
            return None
        if trust[3]:
            return cached, True
        saved = _SLOT_INDEX_LISTED[0]
        if (
            may_lag
            and saved is not None
            and saved[0] is cached
            and saved[1] == _LOCAL_UNIT_CHANGES[0]
        ):
            return cached, False
        return None

    # The O(1) answer. One ``stat`` of the root, compared with the stat the cached map
    # was listed and confirmed under; equal means no unit has appeared or disappeared
    # since, in this process or any other (see ``_RACY_WINDOW_NS``), so the listing and
    # its sort are skipped. Children the map could not prove are still re-checked: a
    # header published inside an existing directory does not touch the root's stat.
    now_ns = _monotonic_ns()
    stat_key = _root_stat_key(root)
    found = servable(stat_key)
    if found is not None and found[1]:
        if strict:
            _refuse_unprovable_unit(root, found[0][2], omit_disproved=omit_disproved)
        return found[0][1]
    # Imported here, not at module level: the store facade serves every name an owner
    # binds, and the switch is not one of its names.
    from kiro_crew.edition_locks import runtime_fabric_on

    if runtime_fabric_on():
        from kiro_crew.crew_log.fabric_store_units import shared_listing

        lagging = found[0][1] if found is not None else None
        return shared_listing(root, strict=strict, omit_disproved=omit_disproved, lagging=lagging)
    # An unverified map this read may take. If the lock is free, this read lists, which
    # confirms the map once the racy window has passed. If another caller holds it, this
    # read takes the map rather than queueing: it can differ from the root only by units
    # another process created or removed inside the stat's own timestamp tick, and the
    # next uncontended call lists.
    if found is not None:
        if not _SLOT_INDEX_BUILD.acquire(blocking=False):
            return found[0][1]
        try:
            return _list_slot_index(root, stat_key, now_ns, strict=False)
        finally:
            _SLOT_INDEX_BUILD.release()
    # One listing at a time: at startup many pool threads ask at once, and N parallel
    # full scans cost each of them about N times one scan, all of it holding the GIL. A
    # read that waited asks again under the stat it now reads, so readers that waited
    # behind one listing take its map rather than listing once more each.
    with _SLOT_INDEX_BUILD:
        if not strict:
            now_ns = _monotonic_ns()
            stat_key = _root_stat_key(root)
            found = servable(stat_key)
            if found is not None:
                return found[0][1]
        return _list_slot_index(
            root, stat_key, now_ns, strict=strict, omit_disproved=omit_disproved
        )


def _list_slot_index(
    root: Path,
    stat_key: "tuple[Any, ...] | None",
    now_ns: int,
    *,
    strict: bool,
    omit_disproved: bool = False,
) -> "dict[str, tuple[str, ...]]":
    """The listing half of :func:`session_units_by_slot`, run under ``_SLOT_INDEX_BUILD``."""
    global _slot_index
    local_changes = _LOCAL_UNIT_CHANGES[0]
    try:
        names = sorted(os.listdir(root))
        listed_ns = _monotonic_ns()
    except OSError:
        # No store, or one that could not be scanned. A read takes the empty listing;
        # a caller that would VALIDATE against the listing passes ``strict`` and gets
        # the failure instead, because an empty listing taken for a scan that failed
        # would let it validate against a record that is not there.
        if strict:
            raise
        return {}
    fingerprint = _slot_root_fingerprint(root, names)
    cached = _slot_index
    if cached is not None and cached[0] == fingerprint and not _any_now_provable(root, cached[2]):
        _SLOT_INDEX_TRUST[0] = _next_trust(stat_key, cached, now_ns, listed_ns)
        _SLOT_INDEX_LISTED[0] = (cached, local_changes)
        if strict:
            _refuse_unprovable_unit(root, cached[2], omit_disproved=omit_disproved)
        return cached[1]
    rows: "dict[str, list[tuple[int, str]]]" = {}
    unproven: list[str] = []
    # Headers proved by the previous listing of this same root are reused, so a rebuild
    # reads only the units that are new since then. A header is written once
    # and never rewritten, and a unit's directory name folds from its id, so a name seen
    # in both listings is the same unit with the same header. Names that left the listing
    # are dropped from the memo, so a purged unit recreated later is read again.
    # shortcut: a purge AND re-create of the same unit id between two listings, never seen
    # absent, keeps the old header; unit ids are fresh per ACP session, so this does not
    # happen in a gateway. Key the memo on each directory's inode if that ever changes.
    # Reused only while the map it was built with is still the cached one, so a caller
    # that drops ``_slot_index`` to force a fresh scan gets every header read again.
    root_id = fingerprint[:3]
    held_memo = _PROVED_ROWS[0]
    prior = (
        held_memo[1]
        if held_memo is not None and held_memo[0] == root_id and held_memo[2] is _slot_index
        else {}
    )
    memo: "dict[str, tuple[str, str, int] | None]" = {}
    for name in names:
        if name in prior:
            row = prior[name]
            memo[name] = row
            if row is not None:
                rows.setdefault(row[0], []).append((row[2], row[1]))
            continue
        parsed = _proved_header(root / name)
        if parsed is None:
            # Kept, not forgotten. ``create`` makes the directory and PUBLISHES the
            # header as a second step, so a scan landing inside that window sees a
            # store with nothing to prove -- and the header then arrives INSIDE the
            # directory, which does not touch the root's mtime or child count. The
            # fingerprint alone would therefore stay valid over a map that is
            # missing a real unit, and the miss would outlive the window until some
            # unrelated child churn happened to invalidate it. Naming the
            # unprovable children is what bounds that: a cache hit re-checks just
            # those, which is nothing at all in the ordinary case.
            unproven.append(name)
            continue
        unit_slot = parsed.get("slot")
        unit_id = parsed.get("id")
        if not isinstance(unit_slot, str) or not unit_slot or not isinstance(unit_id, str):
            # Provable as a store but not attributable to a slot -- a session that
            # never ran on one. It is not a pending unit and cannot become one: the
            # header is written once. So it is not re-checked.
            memo[name] = None
            continue
        created = parsed.get("createdAt")
        # A header with no usable ``createdAt`` still belongs to the slot, and
        # dropping it would silently lose that unit's updates. It sorts FIRST, the
        # position that lets any dated unit's later state win over it.
        order = created if isinstance(created, int) and not isinstance(created, bool) else 0
        memo[name] = (unit_slot, unit_id, order)
        rows.setdefault(unit_slot, []).append((order, unit_id))
    by_slot = {key: tuple(unit for _order, unit in sorted(found)) for key, found in rows.items()}
    built = (fingerprint, by_slot, tuple(unproven))
    _PROVED_ROWS[0] = (root_id, memo, built)
    _slot_index = built
    _SLOT_INDEX_TRUST[0] = _next_trust(stat_key, built, now_ns, listed_ns)
    _SLOT_INDEX_LISTED[0] = (built, local_changes)
    if strict:
        _refuse_unprovable_unit(root, tuple(unproven), omit_disproved=omit_disproved)
    return by_slot


def _unproven_holding_content(
    root: Path, unproven: "tuple[str, ...]", *, omit_disproved: bool = False
) -> "str | None":
    """The first child that cannot be proved AND already holds log content.

    What the strict listing needs beyond the scan. A child ``_proved_header`` could
    not prove is one of two different things, and only one of them is safe to leave
    out of the listing:

    * ``create`` has made the directory and not yet published the header. It holds no
      entries at all, so a listing without it is missing nothing that could be folded.
    * an established unit whose header will not read right now -- a transient
      ``OSError``, a link at the name, a segment that will not parse. It may hold any
      number of entries, so a caller that VALIDATES against the listing (the crew
      ledger's one-editor rule) would pass against a record missing them.

    "Holds content" is the same test ``create`` itself applies: the header is
    published atomically, so a partial one never reaches the name, and a zero-byte
    file "carries no header and no entries". A directory that will not answer at all
    is reported rather than guessed about -- whether it holds entries is exactly what
    could not be established. A child that is not a directory (a stray file such as
    ``.DS_Store``) cannot hold a unit and is skipped, as is one that is gone; one whose
    kind cannot be told is reported. With *omit_disproved*, so is a link, which no listing
    reads through, and one whose header read and does not prove (:func:`_header_disproved`),
    and nothing else.
    """
    for name in unproven:
        directory = root / name
        if is_link(directory):
            if omit_disproved:
                continue
            return name
        try:
            if not stat.S_ISDIR(os.lstat(directory).st_mode):
                continue
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            return name
        try:
            segments = [
                child for child in directory.iterdir() if _segment_first_seq(child) is not None
            ]
        except OSError:
            return name
        if any(_has_content(segment) for segment in segments):
            if omit_disproved and _header_disproved(directory):
                continue
            return name
    return None


def _header_disproved(directory: Path) -> bool:
    """Whether *directory*'s header READ and does not prove, so no listing will name it.

    The header is written once, published whole and never rewritten, so a line 1 that
    read and is not a JSON object, or whose ``id`` does not fold back to this directory
    (:func:`_proved_header`), stays that way. A link at the name is never read through,
    so no listing names it either. Everything else answers False: a lookup, a listing or
    a line-1 read that raised, a line 1 that did not read whole, and a header that proves
    now. Those are reads that did not settle the question.
    """
    try:
        if is_link(directory):
            return True
        segments = [
            (first, child)
            for child in directory.iterdir()
            if (first := _segment_first_seq(child)) is not None
        ]
        if not segments:
            return False
        raw_header = _read_header_line(min(segments, key=lambda pair: pair[0])[1])
    except OSError:
        return False
    if raw_header is None:
        return False
    parsed = _parses_to_object(raw_header)
    if not parsed:
        return True
    own_id = parsed.get("id")
    return not isinstance(own_id, str) or not own_id or _store_name(own_id) != directory.name


def _refuse_unprovable_unit(
    root: Path, unproven: "tuple[str, ...]", *, omit_disproved: bool = False
) -> None:
    """Raise when a strict listing cannot account for a child that holds entries.

    A child whose header proves by now was a unit ``create`` published while the scan
    read it, and a child gone by now, or whose segments changed while it was checked, was
    a unit retention is removing: either way the store changed under the decision and a
    fresh listing reads it (:class:`ListedUnitUnreadable`).
    A child still there and still unproven stays a plain refusal.
    """
    blocked = _unproven_holding_content(root, unproven, omit_disproved=omit_disproved)
    if blocked is None:
        return
    directory = root / blocked
    before = _unit_segments(directory)
    if (
        _proved_header(directory) is not None
        or _holds_no_segment(directory)
        or _unit_directory_absent(directory)
        or _unit_segments(directory) != before
    ):
        raise ListedUnitUnreadable(
            f"session crew log {blocked!r} changed while the listing read it, so "
            "the listing this decision holds cannot be relied on",
            code=CODE_BAD_HEADER,
            field="id",
        )
    raise CrewLogError(
        f"session crew log {blocked!r} holds entries its header cannot prove, "
        "so the listing is incomplete",
        code=CODE_BAD_HEADER,
        field="id",
    )


def _any_now_provable(root: Path, unproven: "tuple[str, ...]") -> bool:
    """Whether any child the last scan could not prove has since become a unit.

    The cache's second condition. The root fingerprint sees a child appear or
    disappear; it does NOT see a header published inside a directory that already
    existed, which is exactly what ``create`` does after its ``mkdir``. Re-checking
    the named children closes that window with work proportional to how many were
    unprovable -- normally none, so a cache hit stays a dictionary lookup.

    A child that is permanently unprovable (a stray directory, a link) is re-checked
    on every hit and never proves, which costs one header read per hit and is the
    price of never serving a stale map.
    """
    return any(_proved_header(root / name) is not None for name in unproven)


def unit_dir_for(kind: str, unit_id: str) -> "Path | None":
    """The unit directory for *unit_id* under *kind*'s root, or None.

    One ``stat``, no read. For the one reader that must find NAMED units ahead
    of the store's order (the session tree admits the live sessions' logs first,
    :mod:`kiro_crew.crew_log.session_tree`). None for an absent directory, a linked entry
    (it answers for a directory outside the tree), a root the store refuses
    (:func:`_checked_crew_log_root`) and an id that cannot be named; a caller
    reads None as "nothing to read here", never as an error.
    """
    require_kind(kind)
    try:
        named = _checked_crew_log_root(kind) / _store_name(unit_id)
        if is_link(named) or not named.is_dir():
            return None
        return named
    except (CrewLogError, OSError):
        return None


def unit_dirs(
    kind: str, *, limit: int, exclude: "Collection[str]" = ()
) -> tuple[list[Path], bool, bool]:
    """Up to *limit* unit directories under *kind*'s root, in the directory's own
    order, whether at least one more exists, and whether the listing FAILED.
    ``([], False, False)`` when there are none. A directory whose name is in
    *exclude* is neither listed nor counted: the caller already holds it.

    The enumeration for the one reader that looks ACROSS units (the session
    tree, :mod:`kiro_crew.crew_log.session_tree`). Bounded in WORK, not only in what it
    retains: the listing stops as soon as *limit* candidates are in hand and one
    more has been seen, so a root holding a million unit directories costs the
    caller *limit* + 1 candidate checks and never a walk of the million. The
    price is that nothing is said about how many more there are -- only THAT
    there are -- and that the admitted set follows the directory's iteration
    order rather than the names: for the tree that is the right trade, since
    the live sessions' logs are admitted by name ahead of this listing and the
    closed sessions' logs it lists do not decide anything a row on screen shows.

    An absent root lists nothing and is NOT a fault: a store with no root for
    this kind holds no units, and an answer without them is the whole truth. A
    root the store refuses, and one whose listing raises, both set the third
    value: those roots hold units this call cannot prove, and the difference
    between "none" and "none I could read" is the difference between a complete
    answer and a confident wrong one. The fault is reported from the read that
    failed rather than left to a caller's second look, which cannot see a
    failure that surfaced PART WAY through -- ``iterdir`` yields as it goes, so
    an error after the first entry escapes any probe that draws one entry and
    stops. Whatever was already in hand is returned WITH the fault rather than
    discarded: those directories were read, and the flag says the answer is
    short. A linked entry is skipped for the reason :func:`unit_header_slot`
    skips one -- it answers for a directory outside the tree.
    """
    excluded = frozenset(exclude)
    kept: list[Path] = []
    try:
        root = _checked_crew_log_root(kind)
        if not root.is_dir():
            return [], False, False
        for child in root.iterdir():
            if child.name in excluded or is_link(child) or not child.is_dir():
                continue
            if len(kept) >= max(0, limit):
                # One past the limit is all the caller needs to know.
                return kept, True, False
            kept.append(child)
    except (CrewLogError, OSError):
        return kept, False, True
    return kept, False, False


def unit_header_created_at(kind: str, unit_id: str) -> "int | None":
    """*unit_id*'s creation stamp, read from the header ON DISK, or None.

    The stamp is written once at create and never rewritten, so it separates a
    RECREATED log from the one a reader started on -- including a recreation that
    landed on the freed inode, where device and inode alone report the two files as
    one. A caller holding an open handle cannot get this from the handle itself:
    that header was parsed when the handle was opened, so it describes the file
    that existed then and keeps answering for it after the file is replaced.

    None for a header that cannot be proved, and for a stamp that is absent or not
    an integer. None never matches a recorded identity, so an unprovable header
    costs a rebuild instead of licensing a reuse.
    """
    parsed = _unit_header_object(kind, unit_id)
    if parsed is None:
        return None
    created_at = parsed.get("createdAt")
    if not isinstance(created_at, int) or isinstance(created_at, bool):
        return None
    return created_at


def unit_ids(kind: str) -> list[str]:
    """Every unit id of *kind* that proves its own identity, sorted.

    The directory name is the readable-plus-digest fold and the fold is not
    reversible, so the id cannot be read off the listing -- it comes from each
    unit's HEADER, and only when that header's id folds back to the directory it
    was found in. That is the same refusal :func:`unit_header_slot` makes, for the
    same reason: a directory carrying another unit's id would otherwise be
    enumerated as that other unit.

    A directory that cannot be proved is SKIPPED rather than raising, because a
    caller listing units wants the ones it can act on -- one unreadable unit must
    not make the roster unlistable. An absent root is an empty list, not an error.
    """
    require_kind(kind)
    try:
        root = _checked_crew_log_root(kind)
        children = sorted(root.iterdir())
    except (CrewLogError, OSError):
        return []
    out: list[str] = []
    for child in children:
        try:
            if is_link(child) or not child.is_dir():
                continue
            segments = [
                (first, grandchild)
                for grandchild in child.iterdir()
                if (first := _segment_first_seq(grandchild)) is not None
            ]
            if not segments:
                continue
            segments.sort(key=lambda pair: pair[0])
            raw_header = _read_header_line(segments[0][1])
            if raw_header is None:
                continue
            parsed = _parses_to_object(raw_header)
        except (OSError, ValueError):
            continue
        if not parsed:
            continue
        own_id = parsed.get("id")
        if not isinstance(own_id, str) or not own_id:
            continue
        if _store_name(own_id) != child.name:
            continue
        out.append(own_id)
    return sorted(out)


def unit_opened_previous(kind: str, unit_id: str) -> "str | None":
    """The predecessor id *unit_id*'s own ``session/opened`` records, or None.

    The DURABLE half of the supersede edge. The emitter writes ``previous.sid`` on
    the opening entry and never rewrites it, so this answers "which crew log was
    this slot writing before" from the file rather than from a process's memory --
    which is what a caller recovering after a crash has and a caller reading its
    own live state does not need.

    Reads the OLDEST segment's SECOND line, which is where ``session/opened`` is:
    the header is line 1 and the opening entry is appended immediately after it, so
    this is O(1) whatever the crew log has grown to. A rotated log keeps its opening
    entry in the first segment, which is why the segments are ordered rather than
    the newest one read.

    None is "cannot prove", never "there is no predecessor", exactly as in
    :func:`_unit_header_object` and for the same reason: the refusals are a
    directory that is a link, a header that does not fold back to the directory
    holding it, no second line yet, a line that does not parse, a second line that
    is not a ``session/opened``, and a ``previous`` that is absent or not shaped as
    an object carrying a non-empty string ``sid``. A caller acting on this value
    must treat None as "no recovery available here" rather than as a statement that
    the crew log stands alone.

    Read-only: it takes no lease and writes nothing, so it cannot disturb a crew log
    another process is appending to.
    """
    return unit_opening(kind, unit_id)[1]


def unit_opening(kind: str, unit_id: str) -> "tuple[bool, str | None]":
    """``(landed, previous)`` for *unit_id*'s ``session/opened``.

    *landed* is True only when the unit's own proved header is followed by its
    ``session/opened`` entry, whatever that entry says about a predecessor. It is what
    tells a unit that STARTS a chain (landed, previous None) from one whose opening
    entry has not been written yet (not landed): :func:`unit_opened_previous` answers
    None for both. Both lines are written once and never rewritten, so a landed answer
    stands for as long as the file lives. *previous* is exactly
    :func:`unit_opened_previous`'s answer.
    """
    landed, data = _opening_data(kind, unit_id)
    if data is None:
        return landed, None
    previous = data.get("previous")
    if not isinstance(previous, dict):
        return True, None
    sid = previous.get("sid")
    return True, (sid if isinstance(sid, str) and sid else None)


def unit_opened_session_key(kind: str, unit_id: str) -> "str | None":
    """The session key *unit_id*'s own ``session/opened`` says its turns run under.

    The key the opener recorded beside the slot: what a turn of this unit is addressed by
    (a dashboard tab's effective session key, a channel conversation's own key), and so
    the spelling a ledger caller in this unit reads and writes under. Read from the same
    line as :func:`unit_opened_previous`, written once and never rewritten.

    ``""`` when the opening entry landed and records no key: an opener that stated none,
    or a build from before the field. None is "cannot prove", the refusals
    :func:`unit_opening` lists, with a second line that has not landed yet among them.
    """
    landed, data = _opening_data(kind, unit_id)
    if data is None:
        return "" if landed else None
    key = data.get("session_key")
    return key if isinstance(key, str) else ""


def unit_opened_minted(kind: str, unit_id: str) -> "bool | None":
    """Whether *unit_id*'s own ``session/opened`` records ``minted: true``.

    The opener's statement that the engine minted this id for this unit's own
    ``session/new`` (``kas_record_retirement``). Read from the same line as
    :func:`unit_opened_session_key`, written once and never rewritten. False when the
    opening landed without it; None is "cannot prove", the refusals :func:`unit_opening`
    lists.
    """
    landed, data = _opening_data(kind, unit_id)
    if data is None:
        return False if landed else None
    return data.get("minted") is True


def unit_opened_parent(kind: str, unit_id: str) -> "str | None":
    """The creator slot *unit_id*'s own ``session/opened`` names as its ``parent``.

    The citation the session tree reads from a unit's head
    (``session_tree.opened_record``): a parent ``slot`` on the opening entry. Read from
    the same line as :func:`unit_opened_previous`, written once and never rewritten.
    ``""`` when the second line landed and names no parent, or is another type; None is
    "cannot prove", the refusals :func:`unit_opening` lists.
    """
    landed, data = _opening_data(kind, unit_id)
    if data is None:
        return "" if landed else None
    parent = data.get("parent")
    slot = parent.get("slot") if isinstance(parent, dict) else None
    return slot if isinstance(slot, str) else ""


def _opening_data(kind: str, unit_id: str) -> "tuple[bool, dict[str, Any] | None]":
    """``(landed, data)`` of *unit_id*'s line 2 when it is its ``session/opened``.

    *data* is None when nothing landed (``landed`` False) and when the second line is
    another type (``landed`` True): :func:`unit_opening`'s two final shapes.

    Under a held listing (:func:`held_listing`) a session unit that listing names is read
    once and its answer kept, and a read that fails (an ``OSError``, a refused path, a
    header that does not prove) raises as :func:`_unread_listed` decides; a proved header with no line 2
    yet stays ``(False, None)``.
    """
    require_kind(kind)
    held = _held_for(kind, unit_id)
    if held is None:
        return _read_opening(kind, unit_id, strict=False)
    known = held.openings.get(unit_id)
    if known is None:
        known = _read_opening(kind, unit_id, strict=True)
        held.openings[unit_id] = known
    return known


def _read_opening(kind: str, unit_id: str, *, strict: bool) -> "tuple[bool, dict[str, Any] | None]":
    """:func:`_opening_data`'s read of the disk; *strict* raises where a read failed."""
    try:
        named = _checked_crew_log_root(kind) / _store_name(unit_id)
        if is_link(named):
            raise OSError(f"{named} is a link")
        directory = crew_log_dir(kind, unit_id)
        if is_link(directory):
            raise OSError(f"{directory} is a link")
        listed = recorded_segment_paths(kind, unit_id)
        segments = [
            (first, child)
            for child in (directory.iterdir() if listed is None else listed)
            if (first := _segment_first_seq(child)) is not None
        ]
        if not segments:
            raise OSError(f"{directory} holds no segment")
        segments.sort(key=lambda pair: pair[0])
        header, entry, _has_line = read_head(segments[0][1])
        own_id = header.get("id") if header is not None else None
        if not isinstance(own_id, str) or not own_id or _store_name(own_id) != directory.name:
            raise OSError(f"{directory}'s header does not prove it")
    except (CrewLogError, OSError) as exc:
        if strict:
            raise _unread_listed(unit_id, "opening", exc) from None
        return False, None
    if entry is None:
        return False, None
    # Every answer from here on is final: line 2 is written once, right after the header.
    if entry.type != "session/opened":
        return True, None
    return True, entry.data
