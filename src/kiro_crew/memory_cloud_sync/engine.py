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

A pass that would delete most of what it has sent (:func:`over_brake`:
:data:`MASS_DELETE_MIN` and more than half) holds those deletions and reports them
even when it has tombstone evidence.

The same brake covers the removals a pass takes down, and :mod:`.state` says where
they are kept. A removal the account names is noted as pending and deletes nothing
by itself. A pass judges them only when its listing is complete, all of them
together, the held batch's members included and whether or not their items were
read this pass, against what was sent: the live rows and the pending ones, which
only this instance's own accepted writes add to. At or over the brake they are the
held batch and nothing is deleted, so a wrong listing cannot empty the stores.
Below it they are applied, whether a batch was held or not: a held batch that is
at most half of what was sent by then is applied by the pass that judges it so, as
it is on disk after that judgment. The owner applies a held batch at any time
(:func:`apply_held_removals`), naming the batch shown
(:meth:`.state.SyncState.held_id`).

**Only what the account confirmed is deleted.** A removal an erase intends
(:meth:`.state.SyncState.intend_removal`) counts in the judgment and is never
applied, by a pass or by the owner: :func:`_delete_here` deletes for a row only
when the account said its record is removed (:attr:`.state.Row.confirmed`). A
complete listing with no erase in progress
(:meth:`.state.SyncState.erase_in_progress`) lets every intended member go, and a
listing from the start lets go a member whose record it shows live; while an erase
is in progress its members stay, since its next step marks them again.

A cleared document or history day keeps its id, and text saved there afterwards is
a new memory. The digest about to be cleared is therefore saved before the clear and
the removal right after it: after a stop, text with another digest was saved since,
and the removal is settled without clearing it.

The pass saves its state after the pull and as it pushes. It stops at the first
answer that says nothing more will be taken now (:data:`.cloud.STOPPING_KINDS`) and
raises it; what was done is saved.
"""

from __future__ import annotations

import asyncio
import logging
import time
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
from kiro_crew.memory_cloud_sync.state import (
    DEAD,
    HELD,
    LIVE,
    PENDING_REMOVAL,
    SOURCE_LISTING,
    ListingCheck,
    Row,
    SyncState,
)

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

# A HELD row keeps the pairing until the delete Crew sent is known to have landed.
_OUTBOUND_DELETE = "pending_outbound_delete"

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
    #: Removals the account names that are still pending here when the pass ends:
    #: held for the owner, or waiting for a listing to be complete.
    removals_held: int = 0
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


class HeldRemovalsChanged(Exception):
    """The held batch is not the one the owner was shown."""


def _keeps_its_id(entry: LocalItem) -> bool:
    """Whether a delete leaves the item's id in use: a document or a history day."""
    return kinds.classify(entry.item.kind, entry.item.id) in kinds.MARKDOWN


async def _delete_here(local: LocalMemory, state: SyncState, row: Row, entry: LocalItem) -> bool:
    """Delete the item the pending removal *row* pairs and settle it; whether it was deleted.

    The one place a removal taken down deletes anything, and only for a record the
    account confirmed removed: an intended removal deletes nothing. A store that
    refuses keeps the pairing. For an item that keeps its id, the digest about to be
    cleared is on disk before the clear and the settled row right after it.
    """
    if not (row.pending_removal and row.confirmed):
        return False
    keeps_id = _keeps_its_id(entry)
    if keeps_id:
        digest = records.fingerprint(entry.item, entry.value)
        if row.clearing and row.clearing != digest:
            # Cleared before a stop; what is there now was saved since.
            state.settle_removal(row.record_id)
            await asyncio.to_thread(state.save)
            return False
        if not row.clearing:
            row = replace(row, clearing=digest)
            state.put(row)
            await asyncio.to_thread(state.save)
    if not await local.delete(entry):
        if keeps_id:
            state.put(replace(row, clearing=""))
        return False
    state.settle_removal(row.record_id)
    if keeps_id:
        await asyncio.to_thread(state.save)
    return True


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
        #: An erase is between two of its steps: no member leaves the batch.
        self.erasing = state.erase_in_progress(time.time())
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
                for row in self.state.pending_removals():
                    if row.record_id in listed and not self.erasing:
                        self.state.release_removal(row.record_id)
                unlisted = (
                    row.record_id
                    for row in (*self.state.live_rows(), *self.state.pending_removals())
                    if row.record_id not in listed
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
        self._settle_gone()
        complete = self.state.listing_check is None
        if complete and not self.erasing:
            # The account was asked for everything and did not say these are
            # removed: what an erase that stopped intended is not a removal.
            for row in self.state.pending_removals():
                if not row.confirmed:
                    self.state.release_removal(row.record_id)
        pending = self.state.pending_removals()
        sent = len(self.state.live_rows()) + len(pending)
        # Every pending removal is judged, read this pass or not: a store left out
        # of this pass does not make the rest of its batch a small one.
        deletes = len(pending)
        held = complete and over_brake(deletes, sent)
        if held:
            if self.state.held_batch is None:
                self.state.hold(SOURCE_LISTING, time.time())
            logger.warning(
                "cloud sync %s: the account lists %d of %d sent items as removed; "
                "they are kept on this instance",
                self.cloud.namespace,
                deletes,
                sent,
            )
        # One write: the cursor, the removals it covers and whether they are held.
        # Nothing is deleted before it, and a prefix of a listing deletes nothing.
        await self._save(force=True)
        if not complete or held:
            return
        # Below the brake as judged just now and as written: a batch held until
        # this pass is applied as that write holds it, member by member. Only its
        # confirmed members are deleted (:func:`_delete_here`).
        for row in pending:
            await self._apply_removal(row)

    def _settle_gone(self) -> None:
        """A pending removal whose item is gone here, or was cleared before a stop, is done."""
        for row in self.state.pending_removals():
            if row.local_id not in self.entries:
                # Missing from a read does not prove it is gone; a tombstone does.
                if row.local_id in self.tombstones or row.local_id in self.vacant:
                    if row.confirmed:
                        self.state.settle_removal(row.record_id)
                    else:
                        # The account still holds the record: it is a sent record
                        # whose item is gone, and the push deletes it there.
                        self.state.release_removal(row.record_id)
            elif row.clearing and row.clearing != self.digests[row.local_id]:
                self.state.settle_removal(row.record_id)

    async def _check_unlisted(self, check: ListingCheck) -> None:
        """Drain one bounded chunk. Never consume the ID of an unanswered request."""
        for _ in range(min(MAX_LIVE_CHECKS_PER_PASS, len(check.remaining))):
            record_id = check.remaining[-1]
            row = self.state.get(record_id)
            if row is not None and (row.status == LIVE or row.pending_removal):
                await self.sleep(WRITE_PAUSE_SECS)
                if not await self.cloud.is_live(record_id):
                    self._defer_removal(record_id)
                elif not self.erasing:
                    self.state.release_removal(record_id)
            check.remaining.pop()
            await self._save()

    def _defer_removal(self, record_id: str) -> None:
        row = self.state.get(record_id)
        if row is not None and row.reason == _OUTBOUND_DELETE:
            self.state.settle_removal(record_id)
        else:
            self.state.defer_removal(record_id)

    async def _apply_removal(self, row: Row) -> None:
        entry = self.entries.get(row.local_id)
        if entry is None:
            return  # Not read this pass (its store is left out): the pairing waits.
        if await _delete_here(self.local, self.state, row, entry):
            self.result.removed_here += 1
            self._drop(row.local_id)
            await self._save()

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
        if over_brake(len(gone), len(live)):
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
            row.reason in (_OUTBOUND_DELETE, PENDING_REMOVAL) or row.local_fp == digest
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
        if (row.status == LIVE or row.pending_removal) and row.local_id not in run.entries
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
    run.result.removals_held = len(state.pending_removals())
    return run.result


async def apply_held_removals(local: LocalMemory, state: SyncState, batch: str) -> int:
    """Delete here the items of the held batch named *batch*; how many were deleted.

    The owner's answer to a held batch. *batch*
    is the id the owner was shown; when *state* holds another batch, or none,
    nothing is deleted and :class:`HeldRemovalsChanged` is raised. It asks the cloud
    nothing: the members' rows name the items. Only members the account confirmed
    removed are deleted. A member an erase only intends to delete, one whose item is
    not read (its store is left out) and one whose store refuses the delete stay
    held.
    """
    if not batch or batch != state.held_id():
        raise HeldRemovalsChanged
    entries = {entry.local_id: entry for entry in await local.items() if not entry.vacant}
    applied = 0
    try:
        for row in state.held_rows():
            entry = entries.get(row.local_id)
            if entry is not None and await _delete_here(local, state, row, entry):
                applied += 1
    finally:
        await asyncio.shield(asyncio.to_thread(state.save))
    return applied
