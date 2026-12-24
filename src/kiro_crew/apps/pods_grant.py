"""``permissions.pods`` (App Kit level 79): shown at install, held back on an update.

An app that declares it may read a running pod's API and write to its chats as the pod's
owner (so an agent drives them, YOLO included, with no owner click per write) and, for the owner's own
request, hand the owner a pod sign-in token, through ``ctx.pods``
(``apps/pods_sdk.py``), each only for a pod on this host pinned to the checkout the app
names. The trust prompt shows the
declaration, an install approves it, and an update that adds it waits for the owner (the
reading is ``flag_grant.FlagGrant``'s, which every ``permissions`` flag grant shares).
Every call through the seam reads it again.

Kept apart from the seam so the app list and the grant registry import nothing of it.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.apps.flag_grant import FlagGrant

#: The grant family in the app's approved-grants file, and its one entry.
GRANT_FAMILY = "pods"
GRANT_ENTRY = "pinnedCheckouts"

PODS = FlagGrant(GRANT_FAMILY, GRANT_ENTRY, "podsGrant")


def pods_grant_entries(permissions: Any) -> dict[str, list[str]]:
    """The :data:`GRANT_FAMILY` entries a manifest's ``permissions`` declare."""
    return PODS.entries(permissions)


def pods_grant_row(name: str, manifest: Any) -> dict[str, Any]:
    """The ``podsGrant`` key of an app row, absent when it is undeclared."""
    return PODS.row(name, manifest)


__all__ = [
    "GRANT_ENTRY",
    "GRANT_FAMILY",
    "PODS",
    "pods_grant_entries",
    "pods_grant_row",
]
