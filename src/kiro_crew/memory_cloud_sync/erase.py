"""Delete this instance's memory from the Kiro account, when its owner asks for it.

The owner removes this Crew from another Crew's list and chooses to delete its
memory from the account. The Crew that is removed does the deleting itself: it
knows its instance id and holds its own Kiro sign-in, so no credential and no
memory crosses the connection between the two machines.

:func:`erase_step` is one bounded step, and the caller repeats it until it answers
``done``. A step lists the instance's namespace and deletes at most
:data:`STEP_DELETES` of the records listed, paced as a pass paces its writes
(:data:`.engine.WRITE_PAUSE_SECS`). It holds the lock rounds hold, so a pass never
sends while a step deletes. A step keeps no state of its own: the listing names
only records the account still holds, so a step repeated after a failure deletes
what is left.

Only the instance's memory records are deleted. Its registration stays, so the
instance is still listed in Kiro Files, with no memory. Nothing is changed on this
machine: the sync state and the stores are as they were. To a later pass these are
deletions the person made in the account, and it treats them as it treats any
other (:mod:`.engine`): they are every record this home sent, so a pass holds them
when there are :data:`.engine.MASS_DELETE_MIN` or more and the memory stays here;
fewer than that, and each local item paired with a deleted record is deleted here
too.

**Who may be asked.** The installed security policy is asked before anything is
read or sent, and again before each request (:func:`.control.policy_forbids`). The
owner's setting ``memory.cloud_sync_enabled`` is not asked: it says whether this
Crew sends its memory up, and an owner who turned that off may still delete the
copy the account already holds. The records deleted are the ones of the instance
this home registered, and only for the sign-in the service confirms as its owner.
"""

from __future__ import annotations

import asyncio
from typing import Any

from kiro_crew.memory_cloud_sync import control
from kiro_crew.memory_cloud_sync import instance as sync_instance_id
from kiro_crew.memory_cloud_sync import records
from kiro_crew.memory_cloud_sync.cloud import (
    KIND_ACCOUNT_UNVERIFIED,
    KIND_SIGN_IN,
    KIND_UNAVAILABLE,
    CloudError,
    CloudMemory,
    SyncRefused,
    UploadSession,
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


class _EraseSession(UploadSession):
    """A sign-in pinned for an erase: it reads and deletes, and never writes a record."""

    operations = frozenset(("GetMemory", "DeleteMemory", "ListMemoryChanges"))

    async def allowed(self, operation: str) -> None:
        if await asyncio.to_thread(control.policy_forbids, audit_tool=AUDIT_ERASE):
            raise SyncRefused(operation, control.OFF_POLICY)


def _answer(state: str, deleted: int = 0, remaining: int = 0, reason: str = "") -> dict[str, Any]:
    return {"state": state, "deleted": deleted, "remaining": remaining, "reason": reason}


async def erase_step(*, sleep: Sleep = asyncio.sleep) -> dict[str, Any]:
    """Delete up to :data:`STEP_DELETES` records of this instance's namespace.

    Answers ``state`` (:data:`DONE`, :data:`MORE` or :data:`STOPPED`), ``deleted``
    (records this step deleted), ``remaining`` (records listed and not deleted yet)
    and ``reason`` (set when stopped: a :mod:`.control` refusal, a
    :class:`.cloud.CloudError` kind or :data:`REASON_LOCAL`). A home that never
    finished a registration sent no memory, so its answer is :data:`DONE`.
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
        if instance is None or instance.owner_binding is None:
            # Items are sent only after the service confirmed the registration's owner.
            return _answer(DONE)
        deleted = 0
        try:
            if await asyncio.to_thread(service._sign_in) is None:
                raise CloudError("EraseLogin", KIND_SIGN_IN)
            session = await _EraseSession.from_login()
            registry = CloudMemory(records.INSTANCES_NAMESPACE, session.call)
            # The namespace is named by the id alone, and every account has one of
            # that name. Only the account that owns this registration is emptied.
            if (await registry.registration(instance.id)).owner_binding != instance.owner_binding:
                raise CloudError("EraseLogin", KIND_ACCOUNT_UNVERIFIED)
            cloud = CloudMemory(records.namespace_for_instance(instance.id), session.call)
            listed = (await cloud.list_changes(None)).written
            for record_id in listed[:STEP_DELETES]:
                await sleep(WRITE_PAUSE_SECS)
                await cloud.delete(record_id)
                deleted += 1
        except CloudError as exc:
            return _answer(STOPPED, deleted, reason=exc.kind or KIND_UNAVAILABLE)
        remaining = len(listed) - deleted
        return _answer(MORE if remaining else DONE, deleted, remaining)
