"""Delete this instance's memory from the Kiro account, when its owner asks for it.

The owner removes this Crew from another Crew's list and chooses to delete its
memory from the account. The Crew that is removed does the deleting itself: it
knows its instance id and holds its own Kiro sign-in, so no credential and no
memory crosses the connection between the two machines.

:func:`erase_step` is one bounded step, and the caller repeats it until it answers
``done``. A step lists the instance's namespace and deletes at most
:data:`STEP_DELETES` of the records listed, paced as a pass paces its writes
(:data:`.engine.WRITE_PAUSE_SECS`). It holds the lock rounds hold, so a pass never
sends while a step deletes. The registration stays. A completed erase observed an
empty live listing; it does not fence future writes.

**What it means for the memory on this machine.** An erase deletes every record this
Crew sent, so to this Crew it is a set of removals judged by the brake every removal
taken down is judged by (:func:`.engine.over_brake`). Before its first delete, each
step judges the records this home has paired: at or over the brake they all become
the held batch, in one write of the sync state (:mod:`.state`), each as a removal
the erase *intends*. That alone deletes nothing here, ever. A member becomes a
removal the account *confirmed* when its ``DeleteMemory`` is acknowledged, which
the step writes before it sends the next one, or when a later listing names it
removed (a reply that was lost). The owner applies the batch on this Crew, or a
later pass does once it is at most half of what the Crew has sent by then, as for
any held batch, and either deletes only confirmed members. Fewer than the brake are
not held, and the next passes delete them here as the account confirms them.

A step that answers :data:`MORE` records when it did
(:attr:`.state.SyncState.erase_more_at`), and until the next step begins, for at
most :data:`.state.ERASE_NEXT_STEP_SECS`, the erase is in progress and a pass
between two steps leaves the batch whole. An erase that stopped (an answer of
:data:`STOPPED`, a step that was killed, a caller that did not ask again) leaves
intended members the account never deleted. The next complete listing lets them
go, and they are ordinary sent records again. Running the erase again marks them
again.

**Who may be asked.** The installed security policy is asked before anything is
read or sent, and again before each request (:func:`.control.policy_forbids`). The
owner's setting ``memory.cloud_sync_enabled`` is not asked: it says whether this
Crew sends its memory up, and an owner who turned that off may still delete the
copy the account already holds. The records deleted are the ones of the instance
this home registered, and only for the sign-in the service confirms as its owner.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from kiro_crew.memory_cloud_sync import control
from kiro_crew.memory_cloud_sync import instance as sync_instance_id
from kiro_crew.memory_cloud_sync import records
from kiro_crew.memory_cloud_sync import state as sync_state
from kiro_crew.memory_cloud_sync.cloud import (
    KIND_ACCOUNT_UNVERIFIED,
    KIND_INVALID,
    KIND_SIGN_IN,
    KIND_UNAVAILABLE,
    MAX_LIST_PAGES,
    CloudError,
    CloudMemory,
    SyncRefused,
    UploadSession,
)
from kiro_crew.memory_cloud_sync.engine import WRITE_PAUSE_SECS, Sleep, over_brake

#: The name a refused erase is written under in the security event log.
AUDIT_ERASE = "memory_cloud_erase"
#: Records one step deletes at most; the caller asks again for the rest.
STEP_DELETES = 50

#: Every record of the namespace is deleted.
DONE = "done"
#: The step deleted its share and records are left: ask again.
MORE = "more"
#: The step ended early. ``reason`` says why; ``deleted`` is what it deleted first.
STOPPED = "stopped"

#: This home's instance record or sync directory could not be read.
REASON_LOCAL = "local"


class _EraseSession(UploadSession):
    """A sign-in pinned for an erase: it reads and deletes, and never writes a record."""

    operations = frozenset(("GetMemory", "DeleteMemory", "ListMemories"))

    async def allowed(self, operation: str) -> None:
        if await asyncio.to_thread(control.policy_forbids, audit_tool=AUDIT_ERASE):
            raise SyncRefused(operation, control.OFF_POLICY)


class _EraseMemory(CloudMemory):
    async def live_ids(self) -> list[str]:
        """Fully enumerate before deleting. A malformed or partial list proves nothing."""
        page_size = 100  # ListMemories maximum
        payload: dict[str, Any] = {"namespace": self.namespace, "maxResults": page_size}
        ids: dict[str, None] = {}
        tokens: set[str] = set()
        for _ in range(MAX_LIST_PAGES):
            page = await self._send("ListMemories", payload)
            rows = page.get("memories")
            if not isinstance(rows, list) or len(rows) > page_size:
                raise CloudError("ListMemories", KIND_INVALID)
            for row in rows:
                rid = row.get("memoryId") if isinstance(row, dict) else None
                if (
                    not records.is_remote_id(rid)
                    or row.get("namespace") != self.namespace
                    or row.get("status") != "active"
                    or rid in ids
                ):
                    raise CloudError("ListMemories", KIND_INVALID)
                ids[rid] = None
            if "nextToken" not in page:
                return list(ids)
            token = page["nextToken"]
            if not isinstance(token, str) or not 0 < len(token) <= 4096 or token in tokens:
                raise CloudError("ListMemories", KIND_INVALID)
            tokens.add(token)
            payload["nextToken"] = token
        raise CloudError("ListMemories", KIND_UNAVAILABLE)


class _Ledger:
    """What one erase step writes in the sync state at *path*.

    The state is read when the step has something to write and saved after each
    change, so a step killed at any point leaves what the account acknowledged up
    to its last write, and no mark that the erase is still in progress.
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._state: sync_state.SyncState | None = None

    def _load(self) -> sync_state.SyncState:
        if self._state is None:
            self._state = sync_state.load(self._path)
        return self._state

    def begin(self) -> None:
        """Hold what the state has paired, when an erase of it is over the brake.

        Every paired record is about to be deleted in the account, so they are all
        of what was sent. A batch already held takes them in whatever their
        number. They are intended removals: the account has deleted nothing yet.
        The mark of an earlier step is cleared in the same write.
        """
        state = self._load()
        changed = state.erase_more_at is not None
        state.erase_more_at = None
        paired = [
            row
            for row in state.rows.values()
            if row.local_id and (row.status == sync_state.LIVE or row.pending_removal)
        ]
        if state.held_batch is not None or over_brake(len(paired), len(paired)):
            for row in paired:
                if row.status == sync_state.LIVE:
                    state.intend_removal(row.record_id)
                    changed = True
            held = state.held_batch
            state.hold(sync_state.SOURCE_ERASE, time.time())
            changed = changed or state.held_batch != held
        if changed:
            state.save()

    def acknowledged(self, record_id: str) -> None:
        """The account answered the delete of *record_id*: its removal is confirmed."""
        state = self._load()
        row = state.get(record_id)
        if row is not None and (
            row.status == sync_state.LIVE or (row.pending_removal and not row.confirmed)
        ):
            state.defer_removal(record_id)
            state.save()

    def end(self, more: bool) -> None:
        """Record whether the erase goes on: only an answer of :data:`MORE` says it does."""
        if self._state is None and not self._path.exists():
            return  # nothing was sent from this home, and nothing is written for it
        state = self._load()
        mark = time.time() if more else None
        if state.erase_more_at != mark:
            state.erase_more_at = mark
            state.save()


def _answer(state: str, deleted: int = 0, remaining: int = 0, reason: str = "") -> dict[str, Any]:
    return {"state": state, "deleted": deleted, "remaining": remaining, "reason": reason}


async def erase_step(*, sleep: Sleep = asyncio.sleep) -> dict[str, Any]:
    """Delete up to :data:`STEP_DELETES` records of this instance's namespace.

    Answers ``state`` (:data:`DONE`, :data:`MORE` or :data:`STOPPED`), ``deleted``
    (records this step deleted), ``remaining`` (records listed and not deleted yet)
    and ``reason`` (set when stopped: a :mod:`.control` refusal, a
    :class:`.cloud.CloudError` kind or :data:`REASON_LOCAL`). A home that never
    finished a registration sent no memory, so its answer is :data:`DONE`; one whose
    instance record is missing beside what an instance left is stopped.
    """
    from kiro_crew.memory_cloud_sync import service

    if await asyncio.to_thread(control.policy_forbids, audit_tool=AUDIT_ERASE):
        return _answer(STOPPED, reason=control.OFF_POLICY)
    async with service.store_lock():
        try:
            instance = await asyncio.to_thread(sync_instance_id.recorded, service._dir())
        except CloudError as exc:
            return _answer(STOPPED, reason=exc.kind)
        except (ValueError, OSError):
            return _answer(STOPPED, reason=REASON_LOCAL)
        if instance is None:
            if await asyncio.to_thread(sync_instance_id.claimed, service._dir()):
                # The record of an instance this home minted is missing (a partial
                # restore): what it sent cannot be named, so nothing is called done.
                return _answer(STOPPED, reason=REASON_LOCAL)
            return _answer(DONE)
        if instance.owner_binding is None or instance.source_id is not None:
            # Items are sent only after the service confirmed the registration's
            # owner. A home loaded from another one keeps its source until then.
            return _answer(DONE)
        deleted = 0
        namespace = records.namespace_for_instance(instance.id)
        ledger = _Ledger(service._dir() / f"{namespace}.json")
        try:
            if await asyncio.to_thread(service._sign_in) is None:
                raise CloudError("EraseLogin", KIND_SIGN_IN)
            session = await _EraseSession.from_login()
            registry = CloudMemory(records.INSTANCES_NAMESPACE, session.call)
            # The namespace is named by the id alone, and every account has one of
            # that name. Only the account that owns this registration is emptied.
            if (await registry.registration(instance.id)).owner_binding != instance.owner_binding:
                raise CloudError("EraseLogin", KIND_ACCOUNT_UNVERIFIED)
            cloud = _EraseMemory(namespace, session.call)
            listed = await cloud.live_ids()
            if listed:
                await asyncio.to_thread(ledger.begin)
            for record_id in listed[:STEP_DELETES]:
                await sleep(WRITE_PAUSE_SECS)
                await cloud.delete(record_id)
                deleted += 1
                await asyncio.to_thread(ledger.acknowledged, record_id)
            remaining = len(listed) - deleted
            if deleted and not remaining:
                remaining = len(await cloud.live_ids())
            await asyncio.to_thread(ledger.end, bool(remaining))
        except (ValueError, OSError):
            return _answer(STOPPED, deleted, reason=REASON_LOCAL)
        except CloudError as exc:
            await _stopped(ledger)
            return _answer(STOPPED, deleted, reason=exc.kind or KIND_UNAVAILABLE)
        return _answer(MORE if remaining else DONE, deleted, remaining)


async def _stopped(ledger: _Ledger) -> None:
    """Clear the mark of an earlier step: this erase is stopped, whatever comes next."""
    try:
        await asyncio.to_thread(ledger.end, False)
    except (ValueError, OSError):
        # The mark runs out by itself (:data:`.state.ERASE_NEXT_STEP_SECS`).
        pass
