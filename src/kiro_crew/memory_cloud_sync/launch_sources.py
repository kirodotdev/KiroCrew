"""Account-scoped discovery and authorization for creation-time import."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any, TypeVar

from kiro_crew.memory_cloud_sync import cloud, control, records, service
from kiro_crew.memory_cloud_sync.restore_remote import RestoreRemote, safe_label

_T = TypeVar("_T")
IN_PROGRESS = "in_progress"
SHARED_CREW = "shared_crew"
NOT_SIGNED_IN = "not_signed_in"
SIGN_IN_CHANGED = "sign_in_changed"
UNAVAILABLE = "unavailable"
INVALID_INSTANCE = "invalid_instance"
NO_INSTANCES = "no_instances"
SYNC_OFF = control.OFF_SETTING
SYNC_FORBIDDEN = control.OFF_POLICY


class LoadRefused(Exception):
    """The home or the caller's choice does not allow a load. Carries a code, no text."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _controls(audit_tool: str = "") -> str:
    """This Crew's own controls (:mod:`.control`) as a load's refusal code, or ``""``."""
    return _control_code(control.refusal(audit_tool=audit_tool))


def _control_code(refused: str) -> str:
    """The load's code for an answer of :func:`.control.refusal`."""
    return UNAVAILABLE if refused == control.UNREADABLE else refused


def _account_refusal(audit_tool: str) -> str:
    from kiro_crew import workload_identity

    if service._shared_crew():
        return SHARED_CREW
    if workload_identity.active():
        return NOT_SIGNED_IN
    # Before the sign-in is read or anything is listed: a Crew whose owner or
    # administrator turned account memory sync off asks the Kiro service nothing.
    return _controls(audit_tool)


def _as_owner(
    action: Callable[[], _T], expected: str | None = None, *, wait: bool = True
) -> tuple[str, _T]:
    """Run *action* under the vault's sign-out lock, for a completed, usable sign-in.

    The terminal restore's own check and its own vault, so both read one sign-in.
    Blocking. A refusal carries a code and no text. With ``wait=False`` a lock that
    somebody else holds refuses with ``in_progress`` at once.
    """
    from kiro_crew import cli_setup_restore as owner_terminal
    from kiro_crew.auth.store import TokenStoreError

    try:
        return owner_terminal._as_signed_in_owner(
            owner_terminal.default_token_store(), action, expected, wait=wait
        )
    except owner_terminal._Refused as refusal:
        code = refusal.code if refusal.code in (SIGN_IN_CHANGED, IN_PROGRESS) else NOT_SIGNED_IN
        raise LoadRefused(code) from None
    except TokenStoreError:
        # The vault could not be locked or read. Nothing about the sign-in is known.
        raise LoadRefused(UNAVAILABLE) from None


async def _pinned_login(audit_tool: str = "") -> tuple[str, RestoreRemote]:
    """One captured credential, and the sign-in generation it belongs to.

    Each request the credential then sends asks this Crew's own controls again
    (:func:`.cloud.still_allowed`); *audit_tool* names the caller in a refusal's record.
    """
    from kiro_crew.memory_cloud_sync.restore import _login

    generation, _ = await asyncio.to_thread(_as_owner, lambda: None)
    remote = await _login()
    remote.audit_tool = audit_tool
    # A sign-out or another sign-in during the capture is another person's credential.
    await asyncio.to_thread(_as_owner, lambda: None, generation)
    return generation, remote


def _source_entries(
    catalog: dict[str, tuple[str, int | None]], exclude: str | None = None
) -> tuple[list[dict[str, Any]], str]:
    ordered = sorted(catalog.items(), key=lambda pair: (-(pair[1][1] or 0), pair[0]))
    found = [
        {"id": instance_id, "name": safe_label(label), "synced_at": synced_at}
        for instance_id, (label, synced_at) in ordered
        if instance_id != exclude
    ]
    return found, "" if found else NO_INSTANCES


async def _launch_catalog() -> tuple[str, RestoreRemote, dict[str, tuple[str, int | None]]]:
    # The parent is not the destination. Neither its local restore state nor its
    # own registration excludes an account source from a new Crew's catalog.
    audit = "memory_cloud_restore_launch"
    reason = await asyncio.to_thread(_account_refusal, audit)
    if reason:
        raise LoadRefused(reason)
    generation, remote = await _pinned_login(audit)
    return generation, remote, await remote.catalog()


async def launch_sources() -> tuple[list[dict[str, Any]], str]:
    """List the pinned parent's account catalog without probing destination state."""
    try:
        generation, _, catalog = await _launch_catalog()
        await asyncio.to_thread(_as_owner, lambda: None, generation)
    except LoadRefused as refusal:
        return [], refusal.code
    except cloud.SyncRefused as refusal:
        return [], _control_code(refusal.kind)
    return _source_entries(catalog)


async def launch_source_owner(source_id: str) -> str:
    """Reauthorize a launch selection and return its portable KMS owner binding."""
    if not records.is_instance_id(source_id):
        raise LoadRefused(INVALID_INSTANCE)
    try:
        generation, remote, catalog = await _launch_catalog()
        if source_id not in catalog:
            raise LoadRefused(INVALID_INSTANCE)
        # GetMemory supplies the service-verified account binding; neither a UI
        # selection nor a host-local sign-in generation is portable to another Crew.
        owner = await remote.registered_owner(source_id)
        await asyncio.to_thread(_as_owner, lambda: None, generation)
        return owner
    except cloud.SyncRefused as refusal:
        raise LoadRefused(_control_code(refusal.kind)) from None
