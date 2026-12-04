"""``permissions.unattended`` (App Kit level 44): shown at install, held back on an update.

An app that declares it may run a pooled agent task unattended
(``ctx.turns.pool().run(..., unattended=True)``, ``apps/agent_turn_unattended.py``): a
permission request that the task's allowlist names, whose every path is inside the app's
own work dir and that ``POLICY ∩ PROFILE`` does not deny is approved without asking, and
every other one is refused, never asked. The trust prompt shows the declaration, an
install approves it, and an update that adds it waits for the owner (the reading is
``flag_grant.FlagGrant``'s, which every ``permissions`` flag grant shares). Every
unattended task reads it again before it starts.

Kept apart from the seam so the app list and the grant registry import nothing of it.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.apps.flag_grant import FlagGrant

#: The grant family in the app's approved-grants file, and its one entry.
GRANT_FAMILY = "unattended"
GRANT_ENTRY = "ownAgentTurns"

UNATTENDED = FlagGrant(GRANT_FAMILY, GRANT_ENTRY, "unattendedGrant")


def unattended_grant_entries(permissions: Any) -> dict[str, list[str]]:
    """The :data:`GRANT_FAMILY` entries a manifest's ``permissions`` declare."""
    return UNATTENDED.entries(permissions)


def unattended_grant_row(name: str, manifest: Any) -> dict[str, Any]:
    """The ``unattendedGrant`` key of an app row, absent when it is undeclared."""
    return UNATTENDED.row(name, manifest)


__all__ = [
    "GRANT_ENTRY",
    "GRANT_FAMILY",
    "UNATTENDED",
    "unattended_grant_entries",
    "unattended_grant_row",
]
