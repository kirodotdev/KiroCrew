"""What one machine remembers about one store's sync.

One JSON file per namespace under :func:`kiro_crew.config.loader_locations.memory_cloud_sync_dir`:
the listing cursor, the sign-in the state belongs to, and one row per cloud record
this machine has seen or sent. A row pairs the record with the local item that holds
it and keeps two digests (:func:`.records.fingerprint`): the local item's when the
two were last made equal, and the record's as last listed or sent. A pass sends an
item whose digest moved and applies a record whose digest moved; it never compares
the two digests with each other, because the store may keep an item in a slightly
different form than the record carries (a default category, a new local id).

Rows hold ids and digests, never memory text. The directory is READONLY in the
sandbox: a row decides which local item a listed removal deletes and which cloud
record a missing local item deletes, so a writable copy would let an agent have a
pass delete memory of its choosing.

A state is loaded whole, changed in memory and saved whole (atomically), off the
event loop. A pass that stops before a save repeats work the next pass finds done.

**Removals taken down, and the one place they are kept.** A *pending removal* is a
row that is ``HELD`` with the reason :data:`PENDING_REMOVAL`; it stays paired with
its local item. There are two kinds, told apart by :attr:`Row.confirmed`:

* **Confirmed**: the account said the record is removed. A listing named it
  removed, a request for it by id was answered as deleted, or a ``DeleteMemory``
  this instance sent for it was acknowledged (:meth:`SyncState.defer_removal`).
* **Intended**: an erase is about to delete the record and the account has not said
  so yet (:meth:`SyncState.intend_removal`). An intention is not a removal. It
  becomes confirmed in one of the three ways above and in no other.

Pending removals gather here across passes (a listing checked in parts, a put the
account answered as deleted) and nothing is deleted locally while a listing is
incomplete. A complete set is judged once (:func:`.engine.over_brake`), every
pending removal counted, intended ones too: below the brake its confirmed members
are applied; at or over it, it becomes **the held batch** (:class:`HeldBatch`) and
nothing is deleted. The held batch is this file's ``held_batch`` and nothing about
it is kept anywhere else: its members are the pending removals, so a removal noted
while a batch is held is a member at once, and its id (:meth:`SyncState.held_id`)
and counts are computed from the rows whenever they are read. An erase sets it,
with the records it is about to delete as intended members, before its first delete
in the account (:mod:`.erase`). The owner applies it
(:func:`.engine.apply_held_removals`), naming the id shown. Every complete pass
judges it again with its members and the sent count as they are then, and applies
it once it is below the brake. Whichever of the three applies it, only confirmed
members are deleted; an intended member stays as it is.

**When an erase is in progress.** From the write in which one of its steps answers
that more is left (:attr:`SyncState.erase_more_at`) until the next step's first
write, and for at most :data:`ERASE_NEXT_STEP_SECS`. A step holds the lock passes
hold, so no pass runs during one. An erase is *stopped* in every other case: its
last step answered ``stopped`` or ``done``, was killed before it answered, or no
next step began in time. A step that begins marks the records it will delete as
intended again, so an erase that is run again holds them again.

**How a member leaves.** Its item is deleted here (by one of the three ways, or by
the owner on this machine). Or, at a complete listing with no erase in progress: an
intended member always leaves, since the account did not say it is removed, and a
confirmed one leaves when a listing from the start shows its record live. A member
that leaves is an ordinary sent record again. While an erase is in progress no
member leaves that way: its next step would only mark it again.

**Invariant.** A local item is deleted only if the account confirmed its record
removed (:attr:`Row.confirmed`), and (a) it belongs to a complete judged batch
below the brake, (b) it belongs to the held batch whose id the owner confirmed, or
(c) it belongs to the held batch at a complete pass where that same persisted batch
is below the brake. Every step toward one of them is one atomic write of this file
(temporary file, fsync, rename), and the judgment is written before the first
delete it allows, so a stop between any two writes leaves a state the same rules
read: a pending removal is judged again, a held batch is still held, and an
acknowledgement that was not written is learned again from the next listing.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

logger = logging.getLogger("kiro_crew.memory_cloud_sync")

STATE_VERSION = 1
#: The local item named by ``local_id`` holds this record.
LIVE = "live"
#: The record was deleted (here or on another machine). Its id is never sent again.
DEAD = "dead"
#: The cloud holds the record and this store keeps no item for it: the store
#: already held the same memory in its own words, or refused the record.
UNPAIRED = "unpaired"
#: The local item named by ``local_id`` could not be sent as it is.
HELD = "held"
STATUSES = frozenset((LIVE, DEAD, UNPAIRED, HELD))
#: The reason of a ``HELD`` row whose record the account removed: a pending removal.
PENDING_REMOVAL = "pending_cloud_removal"
#: What made a batch held: a pass judged the removals it was listed, or an erase began.
SOURCE_LISTING = "listing"
SOURCE_ERASE = "erase"
SOURCES = frozenset((SOURCE_LISTING, SOURCE_ERASE))
#: Seconds an erase whose step answered that more is left counts as in progress.
#: The caller asks for the next step at once, and one step is given under two
#: minutes; past this the erase is taken as stopped.
ERASE_NEXT_STEP_SECS = 600.0


@dataclass
class Row:
    """One cloud record as this machine knows it."""

    record_id: str
    status: str
    #: The item id on the machine that first sent the record; ``""`` when unknown.
    origin_id: str = ""
    generation: int = 0
    #: The local item that holds the record (``LIVE``) or waits to be sent (``HELD``).
    local_id: str = ""
    local_fp: str = ""
    record_fp: str = ""
    #: Why an ``UNPAIRED`` or ``HELD`` row is what it is; a short code, never text.
    reason: str = ""
    #: The digest of a document or history day a pending removal is about to clear,
    #: written before the clear. Such an item keeps its id, so after a stop anything
    #: with another digest was saved since and is not cleared again.
    clearing: str = ""
    #: Of a pending removal: the account said the record is removed. ``False`` for
    #: one an erase only intends to delete, which never deletes the item here.
    confirmed: bool = False

    @property
    def pending_removal(self) -> bool:
        return self.status == HELD and self.reason == PENDING_REMOVAL


@dataclass
class ListingCheck:
    """One full listing's target cursor and the live record IDs still to verify."""

    cursor: str | None
    remaining: list[str]


@dataclass
class HeldBatch:
    """That the pending removals are held for the owner. They are its members."""

    created_at: float
    source: str


@dataclass
class SyncState:
    """One namespace's state. Use :func:`load` and :meth:`save`."""

    path: Path
    #: The vault's sign-in generation the rows and cursor belong to.
    sign_in: str = ""
    cursor: str | None = None
    rows: dict[str, Row] = field(default_factory=dict)
    _by_local: dict[str, str] = field(default_factory=dict, repr=False)

    listing_check: ListingCheck | None = None
    held_batch: HeldBatch | None = None
    #: When an erase step last answered that more is left; ``None`` once a step
    #: began after it or the erase ended.
    erase_more_at: float | None = None

    def __post_init__(self) -> None:
        self._by_local = {
            row.local_id: row.record_id
            for row in self.rows.values()
            if row.local_id and row.status in (LIVE, HELD)
        }

    def get(self, record_id: str) -> Row | None:
        return self.rows.get(record_id)

    def for_local(self, local_id: str) -> Row | None:
        """The ``LIVE`` or ``HELD`` row of the local item *local_id*."""
        record_id = self._by_local.get(local_id)
        return self.rows.get(record_id) if record_id else None

    def put(self, row: Row) -> None:
        """Store *row*, replacing the row of its record and unpairing its local item's old row."""
        previous = self.rows.get(row.record_id)
        if previous is not None and self._by_local.get(previous.local_id) == row.record_id:
            del self._by_local[previous.local_id]
        self.rows[row.record_id] = row
        if row.local_id and row.status in (LIVE, HELD):
            other = self._by_local.get(row.local_id)
            if other and other != row.record_id and other in self.rows:
                # One local item holds one record: the older pairing is let go.
                self.rows[other].local_id = ""
                if self.rows[other].status in (LIVE, HELD):
                    self.rows[other].status = UNPAIRED
                    self.rows[other].reason = "repaired"
            self._by_local[row.local_id] = row.record_id
        if (
            self.held_batch is not None
            and previous is not None
            and previous.pending_removal
            and not row.pending_removal
            and not self.pending_removals()
        ):
            self.held_batch = None  # its last member left

    # ── removals taken down ─────────────────────────────────────────────────

    def pending_removals(self) -> list[Row]:
        """Rows whose record the account removed and whose item is still paired."""
        return [row for row in self.rows.values() if row.pending_removal]

    def defer_removal(self, record_id: str) -> None:
        """Note that the account said the record *record_id* is removed; nothing is deleted.

        Call it only for the account's own word: a listing that names the record
        removed, a request by id answered as deleted, or an acknowledged
        ``DeleteMemory``. An intended removal of the record becomes confirmed.
        """
        row = self.rows.get(record_id)
        if row is None:
            return
        if row.status == LIVE:
            self.put(replace(row, status=HELD, reason=PENDING_REMOVAL, clearing="", confirmed=True))
        elif row.pending_removal and not row.confirmed:
            self.put(replace(row, confirmed=True))

    def intend_removal(self, record_id: str) -> None:
        """Note that an erase is about to delete the live record *record_id*.

        The account has said nothing yet, so this never deletes the item here.
        """
        row = self.rows.get(record_id)
        if row is not None and row.status == LIVE:
            self.put(
                replace(row, status=HELD, reason=PENDING_REMOVAL, clearing="", confirmed=False)
            )

    def release_removal(self, record_id: str) -> None:
        """The record is live after all: its pending removal is dropped."""
        row = self.rows.get(record_id)
        if row is not None and row.pending_removal:
            self.put(replace(row, status=LIVE, reason="", clearing="", confirmed=False))

    def erase_in_progress(self, now: float) -> bool:
        """Whether an erase step answered that more is left, recently enough to wait for the next."""
        at = self.erase_more_at
        return at is not None and 0 <= now - at < ERASE_NEXT_STEP_SECS

    def settle_removal(self, record_id: str) -> None:
        """The record is gone here as well: its id is dead and never sent again."""
        row = self.rows.get(record_id)
        if row is not None:
            self.put(Row(row.record_id, DEAD, origin_id=row.origin_id, generation=row.generation))

    def hold(self, source: str, now: float) -> None:
        """Hold every pending removal for the owner. A batch already held keeps its date."""
        if not self.pending_removals():
            return
        created = self.held_batch.created_at if self.held_batch is not None else now
        self.held_batch = HeldBatch(created, source)

    def held_rows(self) -> list[Row]:
        """The held batch's members; none when no batch is held."""
        return self.pending_removals() if self.held_batch is not None else []

    def held_id(self) -> str:
        """A name for exactly the held members and what holds them; ``""`` for none.

        A digest of their record ids, their pairings and which of them the account
        confirmed, never an id or text. It changes whenever a member joins or
        leaves or is confirmed, so the owner's answer to one batch never applies
        another, and never deletes a member that was not confirmed when it was shown.
        """
        members = sorted(
            f"{row.record_id}\0{row.local_id}\0{int(row.confirmed)}" for row in self.held_rows()
        )
        if not members or self.held_batch is None:
            return ""
        named = "\n".join([self.held_batch.source, *members])
        return hashlib.sha256(named.encode("utf-8")).hexdigest()[:32]

    def live_rows(self) -> list[Row]:
        return [row for row in self.rows.values() if row.status == LIVE]

    def next_generation(self, origin_id: str) -> int:
        """The generation a new record of *origin_id* takes: one past its newest dead one."""
        dead = [
            row.generation
            for row in self.rows.values()
            if row.status == DEAD and row.origin_id == origin_id
        ]
        return max(dead) + 1 if dead else 0

    def reset(self, sign_in: str) -> None:
        """Forget everything: the state now belongs to the sign-in *sign_in*."""
        self.sign_in = sign_in
        self.cursor = None
        self.listing_check = None
        self.held_batch = None
        self.erase_more_at = None
        self.rows = {}
        self._by_local = {}

    def save(self) -> None:
        """Write the state atomically, owner-only."""
        from kiro_crew.atomic_write import atomic_write

        body = {
            "version": STATE_VERSION,
            "sign_in": self.sign_in,
            "cursor": self.cursor,
            "rows": [asdict(row) for row in self.rows.values()],
        }
        if self.listing_check is not None:
            body["listing_check"] = asdict(self.listing_check)
        if self.held_batch is not None:
            body["held_batch"] = {
                "id": self.held_id(),
                "record_ids": sorted(row.record_id for row in self.held_rows()),
                **asdict(self.held_batch),
            }
        if self.erase_more_at is not None:
            body["erase_more_at"] = self.erase_more_at
        from kiro_crew import platform_compat

        platform_compat.make_owner_only_dir(self.path.parent)
        atomic_write(self.path, json.dumps(body, separators=(",", ":")), fsync=True, mode=0o600)


def _row(raw: Any) -> Row | None:
    if not isinstance(raw, dict):
        return None
    record_id = raw.get("record_id")
    status = raw.get("status")
    generation = raw.get("generation")
    if not isinstance(record_id, str) or not record_id or status not in STATUSES:
        return None
    if isinstance(generation, bool) or not isinstance(generation, int) or generation < 0:
        return None

    def text(name: str) -> str:
        value = raw.get(name)
        return value if isinstance(value, str) else ""

    confirmed = raw.get("confirmed", False)
    if not isinstance(confirmed, bool):
        return None
    pending = status == HELD and raw.get("reason") == PENDING_REMOVAL
    return Row(
        record_id=record_id,
        status=status,
        origin_id=text("origin_id"),
        generation=generation,
        local_id=text("local_id"),
        local_fp=text("local_fp"),
        record_fp=text("record_fp"),
        reason=text("reason"),
        clearing=text("clearing"),
        # Only a pending removal carries it; one stored without it is not confirmed.
        confirmed=confirmed and pending,
    )


def _held_batch(raw: Any, rows: dict[str, Row]) -> HeldBatch:
    """The stored batch, only when it names exactly the pending removals of *rows*."""
    created = raw.get("created_at") if isinstance(raw, dict) else None
    if (
        not isinstance(raw, dict)
        or isinstance(created, bool)
        or not isinstance(created, (int, float))
        or raw.get("source") not in SOURCES
    ):
        raise ValueError("the sync state holds an invalid held batch")
    members = sorted(row.record_id for row in rows.values() if row.pending_removal)
    if not members or raw.get("record_ids") != members:
        # Rows and batch are written together; a file where they differ was not
        # written by a save, and which items it would delete cannot be told.
        raise ValueError("the sync state holds an invalid held batch")
    return HeldBatch(float(created), raw["source"])


def load(path: Path) -> SyncState:
    """The state stored at *path*; an empty one when there is none.

    Raises ``ValueError`` for a file that is there and cannot be read as a state:
    starting empty over it would send every item again and forget every deletion.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return SyncState(path)
    except OSError as exc:
        raise ValueError(f"the sync state could not be read ({type(exc).__name__})") from None
    try:
        raw = json.loads(text)
    except ValueError:
        raise ValueError("the sync state is not JSON") from None
    if not isinstance(raw, dict) or raw.get("version") != STATE_VERSION:
        raise ValueError("the sync state has an unknown version")
    listed = raw.get("rows")
    if not isinstance(listed, list):
        raise ValueError("the sync state has no rows")
    rows: dict[str, Row] = {}
    for entry in listed:
        row = _row(entry)
        if row is None:
            raise ValueError("the sync state holds a row that cannot be read")
        rows[row.record_id] = row
    check = None
    if "listing_check" in raw:
        saved = raw["listing_check"]
        if not isinstance(saved, dict) or "cursor" not in saved:
            raise ValueError("the sync state holds an invalid listing check")
        target = saved["cursor"]
        remaining = saved.get("remaining")
        if (
            (target is not None and (not isinstance(target, str) or not target))
            or not isinstance(remaining, list)
            or not all(isinstance(rid, str) and rid in rows for rid in remaining)
            or len(set(remaining)) != len(remaining)
        ):
            raise ValueError("the sync state holds an invalid listing check")
        check = ListingCheck(target, remaining)
    cursor = raw.get("cursor")
    sign_in = raw.get("sign_in")
    more_at = raw.get("erase_more_at")
    if more_at is not None and (isinstance(more_at, bool) or not isinstance(more_at, (int, float))):
        raise ValueError("the sync state holds an invalid erase mark")
    return SyncState(
        path,
        sign_in=sign_in if isinstance(sign_in, str) else "",
        cursor=cursor if isinstance(cursor, str) and cursor else None,
        rows=rows,
        listing_check=check,
        held_batch=_held_batch(raw["held_batch"], rows) if "held_batch" in raw else None,
        erase_more_at=float(more_at) if more_at is not None else None,
    )
