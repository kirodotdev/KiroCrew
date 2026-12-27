"""One sync pass for one Crew instance: take the removals down, send the memory up.

The local stores stay the memory Crew reads and writes. A pass makes the instance's
cloud namespace hold what the stores hold, and applies one kind of change the other
way: a memory the person deleted in Kiro Files.

1. **Read** every saved item of every sent store once, each with its digest. Only
   kinds with both ways back are read and sent (:mod:`.kinds`): the ones a delete in
   Kiro Files can be applied to here and a restore can rebuild.
2. **Pull removals.** Every record id the cloud lists as removed since the stored
   cursor deletes the local item paired with it, changed here or not: the person
   deleted it. A document or history day the store holds with nothing in it
   (:attr:`.local.LocalItem.vacant`) has nothing left to delete, so the removal is
   settled and text saved there afterwards is a new memory. Nothing else comes
   down: a record the cloud lists as written is this instance's own write coming
   back. A listing from the start (the first one, or
   after the cloud dropped the cursor) names no removal, and a record just sent may
   not be in it yet, so absence from it deletes nothing by itself: each sent record
   the listing does not name is asked for by id, and only one the cloud answers as
   deleted is taken as removed. The cursor is kept only once every such record was
   asked for (:data:`MAX_LIVE_CHECKS_PER_PASS` a pass).
3. **Push.** An item with no row, or whose digest moved, is sent unless its cloud
   removal is still pending here. A missing item deletes its paired cloud record
   only if the item's own included store holds its SQLite tombstone.

Removals come first, so an item the person deleted is not sent back as a change.

**A deleted record id is never taken again by the cloud.** A put that answers a
conflict asks whether the id is still live. Live means another write landed at the
same time; the item is sent again next pass. Not live means the record was deleted:

* the item was paired with it: the person deleted it and the removal has not been
  listed yet, so the removal is noted and the next pull deletes the item here, as the
  listing would have;
* the item was saved again here after Crew itself deleted an earlier one (the state
  holds that dead generation): it goes out under the next generation;
* the state knows nothing of the id (it was lost): the pass cannot tell a deletion by
  the person from one of its own, so the item is held, neither sent nor deleted.

A pass that would delete most of what it has sent (:data:`MASS_DELETE_MIN` and more
than half) holds those deletions and reports them even when it has tombstone evidence.
The same hold, with the same bounds, covers the removals a pass takes down: when the
account names that many of the sent records as removed, no local item is deleted, the
pairings stay (``pending_cloud_removal``) and the count is reported
(:attr:`PassResult.removals_held`), so a wrong listing cannot empty the stores. A full
listing is checked across passes before any of its removals are applied. The
owner applies them (:func:`apply_held_removals`); a later pass does when they are at
most half of what was sent, and an item the owner deletes here settles its own.
The owner's action names the batch it was shown (:func:`held_batch`), so removals
held since are not applied with it.

A cleared document or history day keeps its id, and text saved there afterwards is
a new memory. Its removal is therefore saved as applied before the pass goes on: a
pass that stopped with it unsaved would clear the new text on its next run.

The pass saves its state after the pull and as it pushes. It stops at the first
answer that says nothing more will be taken now (:data:`.cloud.STOPPING_KINDS`) and
raises it; what was done is saved.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace

from kiro_crew.memory_cloud_sync import kinds, records
from kiro_crew.memory_cloud_sync.cloud import (
    KIND_CONFLICT,
    KIND_GONE,
    KIND_INVALID,
    CloudError,
    CloudMemory,
)
from kiro_crew.memory_cloud_sync.local import LocalItem, LocalMemory
from kiro_crew.memory_cloud_sync.state import DEAD, HELD, LIVE, ListingCheck, Row, SyncState

logger = logging.getLogger("kiro_crew.memory_cloud_sync")

#: Cloud writes one pass makes at most; the rest wait for the next pass.
MAX_WRITES_PER_PASS = 500
#: Seconds between two cloud writes, under the service's per-person rate.
WRITE_PAUSE_SECS = 0.2
#: Writes sent or removals applied between two saves of the state.
SAVE_EVERY = 50
#: A pass holds its deletions when it would delete at least this many records and
#: more than :data:`MASS_DELETE_SHARE` of the records it has sent.
MASS_DELETE_MIN = 20
MASS_DELETE_SHARE = 0.5
#: Sent records one pass asks the cloud about by id, after a listing from the start.
MAX_LIVE_CHECKS_PER_PASS = 200
#: Generations tried for one item in one pass.
MAX_GENERATION_TRIES = 3

# A HELD row retains the pairing until Crew can apply the person's cloud removal.
_OUTBOUND_DELETE = "pending_outbound_delete"
_PENDING_REMOVAL = "pending_cloud_removal"

Sleep = Callable[[float], Awaitable[None]]


@dataclass
class PassResult:
    """What one pass did, in counts. Never memory text."""

    #: Records written and deleted in the cloud.
    pushed: int = 0
    pushed_removed: int = 0
    #: Local items deleted because the person deleted them in Kiro Files.
    removed_here: int = 0
    #: Items that could not be sent as they are, by reason.
    held: dict[str, int] = field(default_factory=dict)
    #: Deletions a pass held back because they were most of what it had sent.
    deletions_held: int = 0
    #: Removals the account names that a pass did not apply here, for the same reason.
    removals_held: int = 0
    #: Names the removals kept for the owner (:func:`held_batch`); ``""`` for none.
    removals_batch: str = ""
    #: The whole namespace was listed (first pass, or the cloud dropped the cursor).
    full_listing: bool = False
    #: Writes left for the next pass.
    pending: int = 0
    #: Items read from the stores.
    items: int = 0

    @property
    def changed_cloud(self) -> bool:
        return bool(self.pushed or self.pushed_removed)

    def to_json(self) -> dict[str, object]:
        return dict(self.__dict__)


def _count(table: dict[str, int], reason: str) -> None:
    table[reason] = table.get(reason, 0) + 1


def _held_rows(state: SyncState) -> list[Row]:
    return [
        row for row in state.rows.values() if row.status == HELD and row.reason == _PENDING_REMOVAL
    ]


def held_batch(state: SyncState) -> str:
    """A name for the exact removals *state* keeps for the owner; ``""`` for none.

    A digest of their record ids, never an id or text. The owner's action carries the
    name it was shown, and is refused when the kept removals are not those.
    """
    ids = sorted(row.record_id for row in _held_rows(state))
    return hashlib.sha256("\n".join(ids).encode("utf-8")).hexdigest()[:32] if ids else ""


def _keeps_its_id(entry: LocalItem) -> bool:
    """Whether a delete leaves the item's id in use: a document or a history day."""
    return kinds.classify(entry.item.kind, entry.item.id) in kinds.MARKDOWN


class _Pass:
    def __init__(
        self,
        local: LocalMemory,
        cloud: CloudMemory,
        state: SyncState,
        *,
        sleep: Sleep,
        max_writes: int,
    ) -> None:
        self.local = local
        self.cloud = cloud
        self.state = state
        self.sleep = sleep
        self.writes_left = max_writes
        self.result = PassResult()
        self.entries: dict[str, LocalItem] = {}
        self.digests: dict[str, str] = {}
        self.tombstones: set[str] = set()
        #: Documents and history days the stores hold with nothing saved in them.
        self.vacant: set[str] = set()
        self._unsaved = 0

    async def _save(self, *, force: bool = False) -> None:
        self._unsaved += 1
        if force or self._unsaved >= SAVE_EVERY:
            await asyncio.to_thread(self.state.save)
            self._unsaved = 0

    def hold(self, entry: LocalItem) -> None:
        self.entries[entry.local_id] = entry
        self.digests[entry.local_id] = records.fingerprint(entry.item, entry.value)

    def _drop(self, local_id: str) -> None:
        self.entries.pop(local_id, None)
        self.digests.pop(local_id, None)

    # ── pull: removals only ──────────────────────────────────────────────────

    async def pull(self) -> None:
        check = self.state.listing_check
        if check is None:
            cursor = self.state.cursor
            try:
                listing = await self.cloud.list_changes(cursor)
            except CloudError as exc:
                if exc.kind != KIND_GONE or cursor is None:
                    raise
                logger.info("cloud sync %s: the cursor is no longer kept", self.cloud.namespace)
                cursor = None
                listing = await self.cloud.list_changes(None)
            for record_id in listing.removed:
                self._defer_removal(record_id)
            if cursor is None:
                listed = set(listing.written)
                unlisted = (
                    r.record_id for r in self.state.live_rows() if r.record_id not in listed
                )
                check = ListingCheck(listing.cursor, sorted(unlisted, reverse=True))
                self.state.listing_check = check
            elif listing.cursor:
                self.state.cursor = listing.cursor
        if check is not None:
            self.result.full_listing = True
            await self._check_unlisted(check)
            if not check.remaining:
                self.state.cursor = check.cursor
                self.state.listing_check = None
        # Commit the cursor and the removals it covers together. A store that is
        # absent or cannot delete an item does not hold up the rest of the feed.
        await self._save(force=True)
        pending = _held_rows(self.state)
        sent = len(self.state.live_rows()) + len(pending)
        # Only a removal whose item is still here deletes anything.
        deletes = sum(1 for row in pending if row.local_id in self.entries)
        if self.state.listing_check is not None:
            # Report confirmed removals only. Neither threshold can be evaluated
            # from a prefix (even when every individual chunk is below the minimum).
            self.result.removals_held = deletes
            return
        hold = deletes >= MASS_DELETE_MIN and deletes > sent * MASS_DELETE_SHARE
        if hold:
            self.result.removals_held = deletes
            logger.warning(
                "cloud sync %s: the account lists %d of %d sent items as removed; "
                "they are kept on this instance",
                self.cloud.namespace,
                deletes,
                sent,
            )
        for row in pending:
            if hold and row.local_id in self.entries:
                continue
            await self._apply_removal(row)

    async def _check_unlisted(self, check: ListingCheck) -> None:
        """Drain one bounded chunk. Never consume the ID of an unanswered request."""
        for _ in range(min(MAX_LIVE_CHECKS_PER_PASS, len(check.remaining))):
            record_id = check.remaining[-1]
            row = self.state.get(record_id)
            if row is not None and row.status == LIVE:
                await self.sleep(WRITE_PAUSE_SECS)
                if not await self.cloud.is_live(record_id):
                    self._defer_removal(record_id)
            check.remaining.pop()
            await self._save()

    def _defer_removal(self, record_id: str) -> None:
        row = self.state.get(record_id)
        if row is not None and row.reason == _OUTBOUND_DELETE:
            self.state.put(
                Row(row.record_id, DEAD, origin_id=row.origin_id, generation=row.generation)
            )
        elif row is not None and row.status == LIVE:
            self.state.put(replace(row, status=HELD, reason=_PENDING_REMOVAL))

    async def _apply_removal(self, row: Row) -> None:
        entry = self.entries.get(row.local_id)
        if entry is None:
            if row.local_id not in self.tombstones and row.local_id not in self.vacant:
                return  # Missing from a listing does not prove it is gone.
        else:
            if not await self.local.delete(entry):
                return  # Keep the pairing even if the item changes before the next pass.
            self.result.removed_here += 1
            self._drop(row.local_id)
        self.state.put(Row(row.record_id, DEAD, origin_id=row.origin_id, generation=row.generation))
        await self._save(force=entry is not None and _keeps_its_id(entry))

    # ── push ─────────────────────────────────────────────────────────────────

    async def _spend_write(self) -> bool:
        """Take one write from the pass's allowance; False when it is used up."""
        if self.writes_left <= 0:
            self.result.pending += 1
            return False
        self.writes_left -= 1
        await self.sleep(WRITE_PAUSE_SECS)
        return True

    async def push(self) -> None:
        await self._push_deletions()
        for local_id in sorted(self.entries):
            await self._push_item(local_id)
        await self._save(force=True)

    async def _push_deletions(self) -> None:
        live = self.state.live_rows()
        gone = [row for row in live if row.local_id in self.tombstones]
        if len(gone) >= MASS_DELETE_MIN and len(gone) > len(live) * MASS_DELETE_SHARE:
            self.result.deletions_held = len(gone)
            logger.warning(
                "cloud sync %s: %d of %d sent items are gone from this instance; "
                "their cloud records are kept",
                self.cloud.namespace,
                len(gone),
                len(live),
            )
            gone = []
        intents = [row for row in self.state.rows.values() if row.reason == _OUTBOUND_DELETE]
        for row in intents + gone:
            if not await self._spend_write():
                continue
            if row.reason != _OUTBOUND_DELETE:
                self.state.put(replace(row, status=HELD, reason=_OUTBOUND_DELETE))
                await self._save(force=True)
            await self.cloud.delete(row.record_id)
            self.state.put(
                Row(row.record_id, DEAD, origin_id=row.origin_id, generation=row.generation)
            )
            self.result.pushed_removed += 1
            await self._save()

    async def _push_item(self, local_id: str) -> None:
        entry = self.entries.get(local_id)
        if entry is None:
            return  # deleted earlier in this push, for a record the person deleted
        digest = self.digests[local_id]
        row = self.state.for_local(local_id)
        if row is not None and (
            row.reason in (_OUTBOUND_DELETE, _PENDING_REMOVAL) or row.local_fp == digest
        ):
            return
        if self.writes_left <= 0:
            # Nothing more is sent this pass, so nothing is built for it either.
            self.result.pending += 1
            return
        sent = records.outbound(entry.item, entry.value)
        for _attempt in range(MAX_GENERATION_TRIES):
            if row is not None:
                record_id, generation = row.record_id, row.generation
            else:
                generation = self.state.next_generation(local_id)
                record_id = records.remote_id(entry.store, entry.item.id, generation)
            try:
                payload = records.put_input(
                    self.cloud.namespace, record_id, entry.store, entry.item.id, sent
                )
            except records.Unsendable as exc:
                self._hold_back(record_id, generation, local_id, digest, exc.reason)
                return
            if not await self._spend_write():
                return
            try:
                await self.cloud.put(payload)
            except CloudError as exc:
                if exc.kind == KIND_INVALID:
                    self._hold_back(record_id, generation, local_id, digest, "refused")
                    return
                if exc.kind != KIND_CONFLICT:
                    raise
                if await self.cloud.is_live(record_id):
                    return  # another write of it landed just now; the next pass sends
                if row is not None and row.status == LIVE:
                    # Sent before, and deleted in the cloud since: the person's delete.
                    # The next pull applies it with every other removal, under the
                    # hold; applied here one by one, no count could stop a wrong
                    # answer to every put from emptying the stores.
                    self._defer_removal(record_id)
                    return
                if row is None and generation > 0:
                    # Saved again here after an earlier one was deleted, and that
                    # generation is dead too: try the one after it.
                    self.state.put(Row(record_id, DEAD, origin_id=local_id, generation=generation))
                    continue
                # The state does not know this id, and the cloud holds it deleted:
                # the person's delete or an old one of Crew's own. Neither is told
                # apart here, so the item is not sent and not deleted.
                self._hold_back(record_id, generation, local_id, digest, "deleted_in_cloud")
                return
            self.state.put(
                Row(
                    record_id,
                    LIVE,
                    origin_id=local_id,
                    generation=generation,
                    local_id=local_id,
                    local_fp=digest,
                )
            )
            self.result.pushed += 1
            await self._save()
            return
        self._hold_back(record_id, generation, local_id, digest, "id_taken")

    def _hold_back(
        self, record_id: str, generation: int, local_id: str, digest: str, reason: str
    ) -> None:
        """Note that the item cannot be sent as it is, so it is not tried again until it changes."""
        _count(self.result.held, reason)
        existing = self.state.get(record_id)
        if existing is not None and existing.status == LIVE:
            # The record holds an earlier form of the item; only the digest moves.
            self.state.put(replace(existing, local_fp=digest, reason=reason))
            return
        self.state.put(
            Row(
                record_id,
                HELD,
                origin_id=local_id,
                generation=generation,
                local_id=local_id,
                local_fp=digest,
                reason=reason,
            )
        )


async def sync_instance(
    local: LocalMemory,
    cloud: CloudMemory,
    state: SyncState,
    *,
    sleep: Sleep = asyncio.sleep,
    max_writes: int = MAX_WRITES_PER_PASS,
) -> PassResult:
    """Run one pass for the instance *local* against its namespace *cloud*.

    Raises :class:`.cloud.CloudError` when the cloud stops taking calls; the state
    holds what the pass did up to then.
    """
    run = _Pass(local, cloud, state, sleep=sleep, max_writes=max_writes)
    for entry in await local.items():
        if entry.vacant:
            run.vacant.add(entry.local_id)
        else:
            run.hold(entry)
    run.result.items = len(run.entries)
    missing = {
        row.local_id
        for row in state.rows.values()
        if (row.status == LIVE or row.reason == _PENDING_REMOVAL)
        and row.local_id not in run.entries
    }
    run.tombstones = await local.confirmed_deletions(missing)
    try:
        await run.pull()
        await run.push()
    except BaseException:
        # Whatever was applied or sent is on disk before the failure is reported,
        # so the next pass does not send or take it twice.
        await asyncio.shield(asyncio.to_thread(state.save))
        raise
    return run.result


async def apply_held_removals(local: LocalMemory, state: SyncState) -> int:
    """Delete here each item whose removal a pass held; how many were deleted.

    The owner's answer to :attr:`PassResult.removals_held`, and the only thing that
    applies held removals while they are most of what was sent. It asks the cloud
    nothing: the pairings a pass kept name the items. One whose item is not read (its
    store is left out, or the item is already gone) or whose store refuses the delete
    keeps its pairing for the next pass.
    """
    entries = {entry.local_id: entry for entry in await local.items() if not entry.vacant}
    applied = 0
    try:
        for row in _held_rows(state):
            entry = entries.get(row.local_id)
            if entry is None or not await local.delete(entry):
                continue
            state.put(Row(row.record_id, DEAD, origin_id=row.origin_id, generation=row.generation))
            applied += 1
            if _keeps_its_id(entry):
                await asyncio.to_thread(state.save)
    finally:
        await asyncio.shield(asyncio.to_thread(state.save))
    return applied
