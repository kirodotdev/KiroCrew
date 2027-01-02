"""``permissions.webhookConnections`` (App Kit level 112): shown at install, held back on an update.

An app that declares it may make webhook connections to its own Bots and chats through
``ctx.webhook_connections`` (``apps/webhook_connections_sdk.py``). The trust prompt shows
the declaration, an install approves it, and an update that adds it waits for the owner
(the reading is ``flag_grant.FlagGrant``'s, which every ``permissions`` flag grant
shares). Every call through the seam reads it again.

It is not ``permissions.webhookSource``, which lets an app take requests on a route of its
own. Kept apart from the seam so the app list and the grant registry import nothing of it.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.apps.flag_grant import FlagGrant

#: The grant family in the app's approved-grants file, and its one entry.
GRANT_FAMILY = "webhookConnections"
GRANT_ENTRY = "ownTargets"

WEBHOOK_CONNECTIONS = FlagGrant(GRANT_FAMILY, GRANT_ENTRY, "webhookConnectionsGrant")


def webhook_connections_grant_entries(permissions: Any) -> dict[str, list[str]]:
    """The :data:`GRANT_FAMILY` entries a manifest's ``permissions`` declare."""
    return WEBHOOK_CONNECTIONS.entries(permissions)


def webhook_connections_grant_row(name: str, manifest: Any) -> dict[str, Any]:
    """The ``webhookConnectionsGrant`` key of an app row, absent when it is undeclared."""
    return WEBHOOK_CONNECTIONS.row(name, manifest)


__all__ = [
    "GRANT_ENTRY",
    "GRANT_FAMILY",
    "WEBHOOK_CONNECTIONS",
    "webhook_connections_grant_entries",
    "webhook_connections_grant_row",
]
