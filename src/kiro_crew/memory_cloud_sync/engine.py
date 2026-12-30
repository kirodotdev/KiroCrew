"""One sync pass for one Crew instance: send the memory up, note what the account removed.

The local stores stay the memory Crew reads and writes, and a pass only reads them.
A pass makes the instance's cloud namespace hold what the stores hold. Nothing comes
down to the stores: **a pass never adds, changes, clears or deletes local memory**,
whatever the account holds or lacks.

1. **Read** every saved item of every sent store once, each with its digest. Only
   kinds a restore can rebuild are read and sent (:mod:`.kinds`).
2. **Pull removals.** Every record id the cloud lists as removed since the stored
   cursor is noted in the state as removed in the account
   (:meth:`.state.SyncState.note_removed`): the person deleted it in Kiro Files, or
   an erase the owner asked for deleted it (:mod:`.erase`). The item it was paired
   with stays in its store as it is. A listing from the start (the first one, or
   after the cloud dropped the cursor) names no removal, and a record just sent may
   not be in it yet, so absence from it says nothing by itself: each sent record the
   listing does not name is asked for by id, and only one the cloud answers as
   deleted is noted. The cursor is kept only once every such record was asked for
   (:data:`MAX_LIVE_CHECKS_PER_PASS` a pass).
3. **Push.** An item with no row, or whose digest moved, is sent, unless its row
   says the account removed its record: that item is not sent again, edited since
   or not. A missing item deletes its paired cloud record only if the item's own
   included store holds its SQLite tombstone.

Removals come first, so an item whose record the person deleted is not sent back.

**A deleted record id is never taken again by the cloud.** A put that answers a
conflict asks whether the id is still live. Live means another write landed at the
same time; the item is sent again next pass. Not live means the record was deleted:

* the item was paired with it: the person deleted it and the removal has not been
  listed yet, so it is noted as the listing would have noted it;
* the item was saved again here after Crew itself deleted an earlier one (the state
  holds that dead generation): it goes out under the next generation;
* the state knows nothing of the id (it was lost): the pass cannot tell a deletion by
  the person from one of its own, so the item is held and not sent.

A pass that would delete in the account most of what it has sent (:func:`over_brake`:
:data:`MASS_DELETE_MIN` and more than half) holds those deletions and reports them
even when it has tombstone evidence: a store that was replaced or restored looks
like that.

The pass saves its state after the pull and as it pushes. It stops at the first
answer that says nothing more will be taken now (:data:`.cloud.STOPPING_KINDS`) and
raises it; what was done is saved.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace

from kiro_crew.memory_cloud_sync import records
from kiro_crew.memory_cloud_sync.cloud import (
    KIND_CONFLICT,
    KIND_GONE,
    KIND_INVALID,
    CloudError,
    CloudMemory,
)
from kiro_crew.memory_cloud_sync.local import LocalItem, LocalMemory
from kiro_crew.memory_cloud_sync.state import (
    DEAD,
    DELETE_CHECK_BATCH,
    HELD,
    LIVE,
    REMOVED_IN_ACCOUNT,
    DeletionCheck,
    ListingCheck,
    Row,
    SyncState,
)

logger = logging.getLogger("kiro_crew.memory_cloud_sync")

#: Cloud writes one pass makes at most; the rest wait for the next pass.
MAX_WRITES_PER_PASS = 500
#: Seconds between two cloud writes, under the service's per-person rate.
WRITE_PAUSE_SECS = 0.2
#: Writes sent between two saves of the state.
SAVE_EVERY = 50
#: A pass holds the deletions it would send when they are at least this many records
#: and more than :data:`MASS_DELETE_SHARE` of the records it has sent.
MASS_DELETE_MIN = 20
MASS_DELETE_SHARE = 0.5
#: Sent records one pass asks the cloud about by id, after a listing from the start.
MAX_LIVE_CHECKS_PER_PASS = 200
#: Generations tried for one item in one pass.
MAX_GENERATION_TRIES = 3

# A HELD row keeps the pairing until the delete Crew sent is known to have landed.
_OUTBOUND_DELETE = "pending_outbound_delete"

Sleep = Callable[[float], Awaitable[None]]


@dataclass
class PassResult:
    """What one pass did, in counts. Never memory text."""

    #: Records written and deleted in the cloud.
    pushed: int = 0
    pushed_removed: int = 0
    #: Records the account removed that this pass noted. Their items stay here.
    removed_in_account: int = 0
    #: Items that could not be sent as they are, by reason.
    held: dict[str, int] = field(default_factory=dict)
    #: Deletions a pass held back because they were most of what it had sent.
    deletions_held: int = 0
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


def over_brake(deletes: int, sent: int) -> bool:
    """Whether deleting *deletes* of the *sent* records is held: many, and most of them."""
    return deletes >= MASS_DELETE_MIN and deletes > sent * MASS_DELETE_SHARE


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
        self.intents: list[Row] = []
        self.deletions: list[Row] = []
        self.gone = 0
        self._unsaved = 0

    async def _save(self, *, force: bool = False) -> None:
        self._unsaved += 1
        if force or self._unsaved >= SAVE_EVERY:
            await asyncio.to_thread(self.state.save)
            self._unsaved = 0

    def hold(self, entry: LocalItem) -> None:
        self.entries[entry.local_id] = entry
        self.digests[entry.local_id] = records.fingerprint(entry.item, entry.value)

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
                self._note_removed(record_id)
            if cursor is None:
                listed = set(listing.written)
                unlisted = (
                    row.record_id for row in self.state.live_rows() if row.record_id not in listed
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
        # Reserve nonempty stores before any put: a lost reply must not leave a
        # cloud record whose label can be displaced by a later configuration.
        self.state.private_stores.update(
            entry.store for entry in self.entries.values() if entry.store != records.GLOBAL_STORE
        )
        # One write: the reservations, cursor and the removals it covers.
        await self._save(force=True)

    async def _check_unlisted(self, check: ListingCheck) -> None:
        """Drain one bounded chunk. Never consume the ID of an unanswered request."""
        for _ in range(min(MAX_LIVE_CHECKS_PER_PASS, len(check.remaining))):
            record_id = check.remaining[-1]
            row = self.state.get(record_id)
            if row is not None and row.status == LIVE:
                await self.sleep(WRITE_PAUSE_SECS)
                if not await self.cloud.is_live(record_id):
                    self._note_removed(record_id)
            check.remaining.pop()
            await self._save()

    def _note_removed(self, record_id: str) -> None:
        """The account says *record_id* is removed. Nothing here is deleted for it."""
        row = self.state.get(record_id)
        if row is None:
            return
        if row.reason == _OUTBOUND_DELETE:
            # The delete this instance sent landed: the item is gone here already.
            self.state.put(Row(record_id, DEAD, origin_id=row.origin_id, generation=row.generation))
        elif row.status == LIVE:
            self.state.note_removed(record_id)
            self.result.removed_in_account += 1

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

    async def check_deletions(self) -> None:
        check = self.state.deletion_check or DeletionCheck(len(self.state.rows))
        stop = min(check.end, check.offset + DELETE_CHECK_BATCH)
        page = self.state.record_page(check.offset, stop)
        live = [row for row in page if row.status == LIVE]
        missing = {row.local_id for row in live if row.local_id not in self.entries}
        confirmed = await self.local.confirmed_deletions(missing)
        candidates = [row.record_id for row in live if row.local_id in confirmed]
        self.intents = [row for row in page if row.reason == _OUTBOUND_DELETE]
        check.gone += len(candidates)
        check.candidates.extend(candidates[: DELETE_CHECK_BATCH - len(check.candidates)])
        if stop < check.end:
            check.offset = stop
            self.state.deletion_check = check
            return

        self.state.deletion_check = None
        self.gone = check.gone
        rows = [self.state.rows[key] for key in check.candidates]
        if check.offset:
            # Earlier pages may have been restored or their stores excluded since.
            confirmed = await self.local.confirmed_deletions(
                {
                    row.local_id
                    for row in rows
                    if row.status == LIVE and row.local_id not in self.entries
                }
            )
        self.deletions = [row for row in rows if row.local_id in confirmed and row.status == LIVE]
        self.gone -= len(rows) - len(self.deletions)

    async def _push_deletions(self) -> None:
        # Pull may have acknowledged a removal since the local read.
        intents = [
            row for row in self.intents if self.state.rows[row.record_id].reason == _OUTBOUND_DELETE
        ]
        gone = [row for row in self.deletions if self.state.rows[row.record_id].status == LIVE]
        count = self.gone - (len(self.deletions) - len(gone))
        if over_brake(count, self.state.live_count):
            self.result.deletions_held = count
            logger.warning(
                "cloud sync %s: holding %d deletions among %d live records",
                self.cloud.namespace,
                count,
                self.state.live_count,
            )
            gone = []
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
            return
        digest = self.digests[local_id]
        row = self.state.for_local(local_id)
        if row is not None and (
            row.reason in (_OUTBOUND_DELETE, REMOVED_IN_ACCOUNT) or row.local_fp == digest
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
                    # The item stays here and is not sent again.
                    self._note_removed(record_id)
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
        run.hold(entry)
    run.result.items = len(run.entries)
    await run.check_deletions()
    try:
        await run.pull()
        await run.push()
    except BaseException:
        # Whatever was applied or sent is on disk before the failure is reported,
        # so the next pass does not send or take it twice.
        await asyncio.shield(asyncio.to_thread(state.save))
        raise
    return run.result
