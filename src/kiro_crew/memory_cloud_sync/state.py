"""What one machine remembers about one store's sync.

One JSON file per namespace under :func:`kiro_crew.config.loader_locations.memory_cloud_sync_dir`:
the listing cursor, the sign-in the state belongs to, and one row per cloud record
this machine has sent. A row pairs the record with the local item that holds it and
keeps the item's digest (:func:`.records.fingerprint`) as it was last sent. A pass
sends an item whose digest moved.

Rows hold ids and digests, never memory text. The directory is READONLY in the
sandbox: a row decides which cloud record a missing local item deletes and which
local items are not sent again, so a writable copy would let an agent have a pass
delete account records of its choosing.

A state is loaded whole, changed in memory and saved whole (atomically), off the
event loop. A pass that stops before a save repeats work the next pass finds done.

**A record the account removed.** The person deleted it in Kiro Files, or the owner
chose to delete this Crew's account memory when removing it (:mod:`.erase`). Its
row becomes ``HELD`` with the reason :data:`REMOVED_IN_ACCOUNT`
(:meth:`SyncState.note_removed`) and stays paired with its local item. That is all
a removal does here: the item stays in its store as it is, and no pass sends an
item whose row says so, edited since or not. Nothing in this file ever makes a
pass delete, clear or rewrite local memory.
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

from kiro_crew.memory_cloud_sync import records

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
#: The reason of a ``HELD`` row whose record the account removed. Its local item
#: stays as it is and is not sent again.
REMOVED_IN_ACCOUNT = "removed_in_account"
#: What a state file written before this rule calls a removal the account named.
#: Such a row deleted the item then; read now, it is :data:`REMOVED_IN_ACCOUNT`.
_EARLIER_REMOVAL = "pending_cloud_removal"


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

    @property
    def removed_in_account(self) -> bool:
        return self.status == HELD and self.reason == REMOVED_IN_ACCOUNT


@dataclass
class ListingCheck:
    """One full listing's target cursor and the live record IDs still to verify."""

    cursor: str | None
    remaining: list[str]


#: Paired-record checkpoints examined per round, below SQLite's bind limit.
DELETE_CHECK_BATCH = 500


@dataclass
class DeletionCheck:
    """A sweep of the append-only record order. Keep only one batch of candidates."""

    end: int
    offset: int = 0
    gone: int = 0
    candidates: list[str] = field(default_factory=list)

    @classmethod
    def read(cls, raw: Any, rows: dict[str, Row]) -> DeletionCheck:
        if isinstance(raw, dict):
            end, offset, gone = (raw.get(k) for k in ("end", "offset", "gone"))
            candidates = raw.get("candidates")
            if (
                type(end) is int
                and type(offset) is int
                and type(gone) is int
                and 0 <= gone <= offset <= end <= len(rows)
                and isinstance(candidates, list)
                and len(candidates) <= min(gone, DELETE_CHECK_BATCH)
                and all(isinstance(key, str) and key in rows for key in candidates)
            ):
                return cls(end, offset, gone, candidates)
        raise ValueError("the sync state holds an invalid deletion check")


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

    deletion_check: DeletionCheck | None = None
    live_count: int = field(default=0, init=False)
    _order: list[str] = field(default_factory=list, init=False, repr=False)

    inventory_cursors: dict[str, str] = field(default_factory=dict)

    #: Labels reserved before their first possible cloud write in this namespace.
    private_stores: set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        for row in self.rows.values():
            self._order.append(row.record_id)
            self.live_count += row.status == LIVE
            if row.local_id and row.status in (LIVE, HELD):
                self._by_local[row.local_id] = row.record_id

    def record_page(self, start: int, stop: int) -> list[Row]:
        return [self.rows[key] for key in self._order[start:stop]]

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
        if previous is None:
            self._order.append(row.record_id)
        self.live_count += int(row.status == LIVE) - int(
            previous is not None and previous.status == LIVE
        )
        self.rows[row.record_id] = row
        if row.local_id and row.status in (LIVE, HELD):
            other = self._by_local.get(row.local_id)
            if other and other != row.record_id and other in self.rows:
                # One local item holds one record: the older pairing is let go.
                self.rows[other].local_id = ""
                if self.rows[other].status in (LIVE, HELD):
                    self.live_count -= self.rows[other].status == LIVE
                    self.rows[other].status = UNPAIRED
                    self.rows[other].reason = "repaired"
            self._by_local[row.local_id] = row.record_id

    def note_removed(self, record_id: str) -> None:
        """Note that the account removed the live record *record_id*.

        The local item is not touched. Its row keeps the pairing, so the item is not
        sent again.
        """
        row = self.rows.get(record_id)
        if row is not None and row.status == LIVE:
            self.put(replace(row, status=HELD, reason=REMOVED_IN_ACCOUNT))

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
        self.inventory_cursors.clear()
        self.private_stores.clear()
        self.cursor = None
        self.listing_check = None
        self.deletion_check = None
        self._order.clear()
        self.live_count = 0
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
        body["private_stores"] = sorted(self.private_stores)
        if self.inventory_cursors:
            body["inventory_cursors"] = self.inventory_cursors
        if self.deletion_check is not None:
            body["deletion_check"] = asdict(self.deletion_check)
        if self.listing_check is not None:
            body["listing_check"] = asdict(self.listing_check)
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

    reason = text("reason")
    if status == HELD and reason == _EARLIER_REMOVAL:
        # Confirmed: the account said the record is removed. Otherwise an erase only
        # meant to delete it, and the account still holds it.
        if raw.get("confirmed") is True:
            reason = REMOVED_IN_ACCOUNT
        else:
            status, reason = LIVE, ""
    return Row(
        record_id=record_id,
        status=status,
        origin_id=text("origin_id"),
        generation=generation,
        local_id=text("local_id"),
        local_fp=text("local_fp"),
        record_fp=text("record_fp"),
        reason=reason,
    )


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
    if "private_stores" in raw:
        saved_labels = raw["private_stores"]
        if not isinstance(saved_labels, list) or not all(
            isinstance(label, str) and label.startswith(records.MEMBER_STORE_PREFIX)
            for label in saved_labels
        ):
            raise ValueError("the sync state holds invalid private store reservations")
        private_stores = set(saved_labels)
    else:
        # Older checkpoints kept store labels in their paired and original item IDs.
        private_stores = {
            item_id.partition("|")[0]
            for row in rows.values()
            for item_id in (row.local_id, row.origin_id)
            if item_id.startswith(records.MEMBER_STORE_PREFIX)
        }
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
    inventory = raw.get("inventory_cursors", {})
    if not isinstance(inventory, dict) or not all(isinstance(c, str) for c in inventory.values()):
        raise ValueError("the sync state holds invalid inventory cursors")
    cursor = raw.get("cursor")
    sign_in = raw.get("sign_in")
    return SyncState(
        path,
        sign_in=sign_in if isinstance(sign_in, str) else "",
        cursor=cursor if isinstance(cursor, str) and cursor else None,
        rows=rows,
        listing_check=check,
        deletion_check=(
            DeletionCheck.read(raw["deletion_check"], rows) if "deletion_check" in raw else None
        ),
        inventory_cursors=inventory,
        private_stores=private_stores,
    )
