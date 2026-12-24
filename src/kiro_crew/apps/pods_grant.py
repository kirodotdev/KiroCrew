"""``permissions.pods`` (App Kit level 79): shown at install, held back on an update.

An app that declares it may read a running pod's API and write to its chats as the pod's
owner (so an agent drives them, YOLO included, with no owner click per write) and, for the
owner's own request, hand the owner a pod sign-in token, through ``ctx.pods``
(``apps/pods_sdk.py``), each only for a pod on this host pinned to the checkout the app
names. On a Linux host where pods are detached processes (no ``systemd --user``) it may
also start, restart and delete such a pod through ``ctx.pods.cli`` (level 107). The trust
prompt shows the declaration, an install approves it, and an update that adds it waits for
the owner (the reading is ``flag_grant.FlagGrant``'s, which every ``permissions`` flag
grant shares). Every call through the seam reads it again.

The family has two entries. :data:`GRANT_ENTRY` covers the reads, the writes and the
sign-in token, :data:`LIFECYCLE_ENTRY` the pod CLI calls. A manifest that declares the flag
declares both. An install approves the second only when its trust card listed it and the
owner's click sent it back (:func:`without_unshown_lifecycle`); an approval stored before
level 107 holds only the first, so ``ctx.pods.cli`` refuses it as ``not_approved`` and the
app's page offers the second for approval, with the text that names the new verbs, while
the reads and writes go on.

Kept apart from the seam so the app list and the grant registry import nothing of it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from kiro_crew.apps.flag_grant import FlagGrant

#: The grant family in the app's approved-grants file.
GRANT_FAMILY = "pods"
#: The entry for the reads and the sign-in token (level 79).
GRANT_ENTRY = "pinnedCheckouts"
#: The entry for ``ctx.pods.cli``'s start, restart and delete (level 107).
LIFECYCLE_ENTRY = "detachedLifecycle"
#: Every entry a declaration of the flag declares, in the order they are stored.
GRANT_ENTRIES = (GRANT_ENTRY, LIFECYCLE_ENTRY)


@dataclass(frozen=True)
class _PodsGrant(FlagGrant):
    """The ``pods`` flag: both entries declared, approved only while both are."""

    def entries(self, permissions: Any) -> dict[str, list[str]]:
        return {self.family: list(GRANT_ENTRIES) if self.declares(permissions) else []}

    def row(self, name: str, manifest: Any) -> dict[str, Any]:
        row = super().row(name, manifest)
        if not row or not row[self.row_key]["approved"]:
            return row
        if PODS_LIFECYCLE.row(name, manifest).get(self.row_key, {}).get("approved"):
            return row
        if not lifecycle_needed():
            return row
        return {self.row_key: {"approved": False, "staged": True}}


#: The reads and the sign-in token (:meth:`FlagGrant.refusal` reads :data:`GRANT_ENTRY`).
PODS = _PodsGrant(GRANT_FAMILY, GRANT_ENTRY, "podsGrant")
#: ``ctx.pods.cli`` (:meth:`FlagGrant.refusal` reads :data:`LIFECYCLE_ENTRY`).
PODS_LIFECYCLE = FlagGrant(GRANT_FAMILY, LIFECYCLE_ENTRY, "podsGrant")


def lifecycle_needed() -> bool:
    """Whether :data:`LIFECYCLE_ENTRY` can be used on this host, so a missing one waits.

    It gates only ``ctx.pods.cli``, which runs only where pods are detached processes
    (``pods_cli.required()``); elsewhere an approval that lacks it is complete. A
    backend that cannot be read answers ``True``, so the entry still waits.
    """
    from kiro_crew.apps import pods_cli  # noqa: PLC0415

    try:
        return pods_cli.required()
    except Exception:  # noqa: BLE001 - an unknown backend asks rather than hides
        return True


def without_unneeded_lifecycle(held: dict[str, list[str]]) -> dict[str, list[str]]:
    """*held* (entries waiting for the owner) less :data:`LIFECYCLE_ENTRY` where it is
    not :func:`lifecycle_needed`, so the app list, the API field, an update's widening
    check and the app page agree on what waits."""
    entries = held.get(GRANT_FAMILY) or []
    if LIFECYCLE_ENTRY not in entries or lifecycle_needed():
        return held
    return {**held, GRANT_FAMILY: [e for e in entries if e != LIFECYCLE_ENTRY]}


def without_unshown_lifecycle(grants: dict[str, list[str]], shown: Any) -> dict[str, list[str]]:
    """*grants* less :data:`LIFECYCLE_ENTRY` unless *shown* names it under the family.

    *shown* is what the owner's trust card listed and sent back
    (``builtin_owner_held.card_consent``), or ``None`` where no card was shown.
    """
    entries = grants.get(GRANT_FAMILY) or []
    if LIFECYCLE_ENTRY not in entries:
        return grants
    named = shown.get(GRANT_FAMILY) if isinstance(shown, Mapping) else None
    if isinstance(named, list) and LIFECYCLE_ENTRY in named:
        return grants
    return {**grants, GRANT_FAMILY: [e for e in entries if e != LIFECYCLE_ENTRY]}


def pods_grant_entries(permissions: Any) -> dict[str, list[str]]:
    """The :data:`GRANT_FAMILY` entries a manifest's ``permissions`` declare."""
    return PODS.entries(permissions)


def pods_grant_row(name: str, manifest: Any) -> dict[str, Any]:
    """The ``podsGrant`` key of an app row, absent when it is undeclared.

    ``staged`` while either entry waits for the owner, so the page offers the one an
    approval from before level 107 does not hold; for the lifecycle entry only where
    ``pods_cli.required()`` is true, since ``ctx.pods.cli`` runs nowhere else.
    """
    return PODS.row(name, manifest)


__all__ = [
    "GRANT_ENTRIES",
    "GRANT_ENTRY",
    "GRANT_FAMILY",
    "LIFECYCLE_ENTRY",
    "PODS",
    "PODS_LIFECYCLE",
    "lifecycle_needed",
    "pods_grant_entries",
    "pods_grant_row",
    "without_unneeded_lifecycle",
    "without_unshown_lifecycle",
]
