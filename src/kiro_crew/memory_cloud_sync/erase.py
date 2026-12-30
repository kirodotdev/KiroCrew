"""Delete this instance's memory from the Kiro account, when its owner asks for it.

The owner removes this Crew from another Crew's list and chooses to delete its
memory from the account. The Crew that is removed does the deleting itself: it
knows its instance id and holds its own Kiro sign-in, so no credential and no
memory crosses the connection between the two machines.

:func:`erase_step` is one bounded step, and the caller repeats it until it answers
``done``. A step lists the instance's namespace only as far as it needs to (more
records than it deletes, or the listing's end) and deletes at most
:data:`STEP_DELETES` of the records listed, paced as a pass paces its writes
(:data:`.engine.WRITE_PAUSE_SECS`). So a step costs the same however many records
the namespace holds, and a namespace of any size is emptied by repeating it. It
holds the lock rounds hold, so a pass never sends while a step deletes. The
registration stays. A completed erase observed an empty live listing; it does not
fence future writes.

**What it means for the memory on this machine: nothing.** An erase deletes account
records only. It reads and writes no memory store and no sync state here, so this
Crew keeps its local memory and goes on using it. When this Crew's own sync is on,
its next pass is told by the account that those records are removed, and notes it
(:meth:`.state.SyncState.note_removed`): their items are not sent again.

**Who may be asked.** Two things are asked before anything is read or sent, and
again before each request (:func:`_refusal`): the installed security policy
(:func:`.control.policy_forbids`), and whether this is still a personal Crew. A
Crew that became a Shared Crew keeps its owner's sign-in, and its stores hold
several people's memory; a round sends nothing from it, and an erase deletes
nothing through it. The
owner's setting ``memory.cloud_sync_enabled`` is not asked: it says whether this
Crew sends its memory up, and an owner who turned that off may still delete the
copy the account already holds. The records deleted are the ones of the instance
this home registered, and only for the sign-in the service confirms as its owner.
"""

from __future__ import annotations

import asyncio
from contextlib import aclosing
from typing import Any

from kiro_crew.memory_cloud_sync import control
from kiro_crew.memory_cloud_sync import instance as sync_instance_id
from kiro_crew.memory_cloud_sync import records
from kiro_crew.memory_cloud_sync.cloud import (
    KIND_ACCOUNT_UNVERIFIED,
    KIND_INVALID,
    KIND_SIGN_IN,
    KIND_UNAVAILABLE,
    MAX_LIST_PAGES,
    MEMORIES_PAGE_SIZE,
    CloudError,
    CloudMemory,
    SyncRefused,
    UploadSession,
    memory_pages,
)
from kiro_crew.memory_cloud_sync.engine import WRITE_PAUSE_SECS, Sleep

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
#: This Crew is a Shared Crew, or whether it is one could not be read.
REASON_SHARED = "shared_crew"

#: Record slots one listing of a step spends at most (:func:`.cloud.memory_pages`).
_LIST_SLOTS = MAX_LIST_PAGES * MEMORIES_PAGE_SIZE


async def _refusal() -> str:
    """Why this Crew deletes nothing from the account now, or ``""``."""
    from kiro_crew.memory_cloud_sync import service

    if await asyncio.to_thread(control.policy_forbids, audit_tool=AUDIT_ERASE):
        return control.OFF_POLICY
    if await asyncio.to_thread(service._shared_crew):
        return REASON_SHARED
    return ""


class _EraseSession(UploadSession):
    """A sign-in pinned for an erase: it reads and deletes, and never writes a record."""

    operations = frozenset(("GetMemory", "DeleteMemory", "ListMemories"))

    async def allowed(self, operation: str) -> None:
        refused = await _refusal()
        if refused:
            raise SyncRefused(operation, refused)


class _EraseMemory(CloudMemory):
    async def live_ids(self, enough: int) -> list[str]:
        """Ids of live records: more than *enough* of them, or all the namespace holds.

        The listing is read until it holds more than *enough* ids or ends, so an
        answer of at most *enough* ids is the whole namespace. Every row of a page
        is checked before any id of it is taken: a malformed page proves nothing.
        """
        ids: dict[str, None] = {}
        async with aclosing(memory_pages(self._send, self.namespace, slots=_LIST_SLOTS)) as pages:
            async for rows in pages:
                for row in rows:
                    rid = row.get("memoryId") if isinstance(row, dict) else None
                    # A listed row names no namespace: the listing is of the one asked
                    # for. A row that does name one must name this one.
                    if (
                        not records.is_remote_id(rid)
                        or row.get("namespace", self.namespace) != self.namespace
                        or row.get("status") != "active"
                        or rid in ids
                    ):
                        raise CloudError("ListMemories", KIND_INVALID)
                    ids[rid] = None
                if len(ids) > enough:
                    break
        return list(ids)


def _answer(state: str, deleted: int = 0, remaining: int = 0, reason: str = "") -> dict[str, Any]:
    return {"state": state, "deleted": deleted, "remaining": remaining, "reason": reason}


async def erase_step(*, sleep: Sleep = asyncio.sleep) -> dict[str, Any]:
    """Delete up to :data:`STEP_DELETES` records of this instance's namespace.

    Answers ``state`` (:data:`DONE`, :data:`MORE` or :data:`STOPPED`), ``deleted``
    (records this step deleted), ``remaining`` (records this step listed and did not
    delete; the namespace may hold more) and ``reason`` (set when stopped:
    :data:`.control.OFF_POLICY`, :data:`REASON_SHARED`, a :class:`.cloud.CloudError`
    kind or :data:`REASON_LOCAL`). A step that answers :data:`MORE` deleted at least
    one record. A home that never
    finished a registration sent no memory, so its answer is :data:`DONE`; one whose
    instance record is missing beside what an instance left is stopped.
    """
    from kiro_crew.memory_cloud_sync import service

    refused = await _refusal()
    if refused:
        return _answer(STOPPED, reason=refused)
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
            listed = await cloud.live_ids(STEP_DELETES)
            for record_id in listed[:STEP_DELETES]:
                await sleep(WRITE_PAUSE_SECS)
                await cloud.delete(record_id)
                deleted += 1
            remaining = len(listed) - deleted
            if deleted and not remaining:
                # Everything listed is deleted. Done is said by a new listing only.
                remaining = len(await cloud.live_ids(0))
        except (ValueError, OSError):
            return _answer(STOPPED, deleted, reason=REASON_LOCAL)
        except CloudError as exc:
            return _answer(STOPPED, deleted, reason=exc.kind or KIND_UNAVAILABLE)
        return _answer(MORE if remaining else DONE, deleted, remaining)
