"""Import in the newly provisioned EC2 service home, while its gateway is stopped."""

from __future__ import annotations

import asyncio
import os
import stat
import sys

from kiro_crew.gateway_lock import GatewayLock
from kiro_crew.memory_cloud_sync import cloud, instance, records, restore_live, service
from kiro_crew.platform import boot_platform


def _selection() -> tuple[str, str]:
    # Only SSM's privileged supervisor supplies this input. A CLI/agent process
    # cannot authorize itself with an argv flag, environment variable or file.
    fd = sys.stdin.fileno()
    info = os.fstat(fd)
    if not (
        os.geteuid() != 0
        and info.st_uid == 0
        and stat.S_ISFIFO(info.st_mode)
        and os.readlink(f"/proc/self/fd/{fd}").startswith("pipe:[")
    ):
        raise ValueError
    source, _, owner = sys.stdin.buffer.read(98).decode("ascii").partition(":")
    if not records.is_instance_id(source) or not records.is_owner_binding(owner):
        raise ValueError
    return source, owner


async def _stage(source: str, owner: str) -> str:
    # GatewayLock excludes boot and its migration worker for this whole import.
    reason = restore_live.availability(False, audit_tool=restore_live.AUDIT_LOAD)
    if reason:
        raise restore_live.LoadRefused(reason)
    generation, remote = await restore_live._pinned_login(restore_live.AUDIT_LOAD)
    if await remote.registered_owner(source) != owner:
        raise cloud.CloudError("Restore", cloud.KIND_ACCOUNT_UNVERIFIED)

    # The gateway's first scheduled upload may not have registered this fresh
    # home yet. Run only registration, never a memory sync or upload pass.
    own = instance.recorded(service._dir())
    if own is None or own.first_sign_in:
        session = await cloud.UploadSession.from_login()
        restore_live._as_owner(lambda: None, generation)
        own = instance.load_or_create(
            service._dir(), credential_pin=session.credential_pin, sign_in=generation
        )
        if own.id == source or own.source_id:
            raise ValueError
        registry = cloud.CloudMemory(records.INSTANCES_NAMESPACE, session.call)
        await service._verify_registration(own, generation, session, registry, {}, initial=True)
    own = restore_live._registered(source)
    if own.owner_binding != owner or await remote.registered_owner(own.id) != owner:
        raise cloud.CloudError("Restore", cloud.KIND_ACCOUNT_UNVERIFIED)
    await restore_live._staged(source, own, generation, remote)
    return own.id


def _import(source: str, owner: str) -> None:
    boot_platform(restore_live._load_config())
    with GatewayLock(service._dir().parent) as lock:
        destination = asyncio.run(_stage(source, owner))
        restore_live.activate_pending(lock)
        # activate_pending records many refusals instead of raising. Only the
        # fsynced active generation, bound to this exact registration, is success.
        receipt = restore_live.read_record()
        if (
            receipt.get("state"),
            receipt.get("source_id"),
            receipt.get("owner"),
            receipt.get("destination"),
        ) != (restore_live.STATE_LOADED, source, owner, destination):
            raise ValueError


if __name__ == "__main__":
    try:
        _import(*_selection())
        from kiro_crew.cloud.launch_memory_import import _DONE

        print(_DONE)
    except Exception:
        sys.exit(1)  # No credential, upstream text, role, path or memory in SSM output.
