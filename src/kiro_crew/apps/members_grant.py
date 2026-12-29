"""``permissions.members`` as an approved grant: shown at install, held back on an update.

The trust prompt shows the grant before an install, so an install approves it with the
rest of what it shows. An update or a re-registration that ADDS it is held back until the
owner approves it on the app's page, like a new API path: it is a grant family of the
app's approved-grants file (:data:`GRANT_FAMILY`), registered explicit-only, so a stored
set from before the family existed approves none of it. ``ctx.members`` reads the
approval on every call (:func:`members_approved`, from ``app_members_sdk.grant_refusal``).
The reading is ``flag_grant.FlagGrant``'s, which every ``permissions`` flag grant shares.

Kept apart from ``app_members_sdk`` so the app list and the grant registry import nothing
of the seam itself.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.apps.flag_grant import FlagGrant

#: The grant family in the app's approved-grants file, and its one entry.
GRANT_FAMILY = "members"
GRANT_ENTRY = "ownBots"
MEMBERS_GRANT_FAMILIES = (GRANT_FAMILY,)

MEMBERS = FlagGrant(GRANT_FAMILY, GRANT_ENTRY, "membersGrant")


def members_grant_entries(permissions: Any) -> dict[str, list[str]]:
    """The :data:`GRANT_FAMILY` entries a manifest's ``permissions`` declare."""
    return MEMBERS.entries(permissions)


def members_approved(app: str) -> bool:
    """Whether *app*'s approved-grants set holds the grant, read fresh. Blocking."""
    return MEMBERS.approved(app)


def members_grant_row(name: str, manifest: Any) -> dict[str, Any]:
    """The ``membersGrant`` key of an app row, absent when it is undeclared."""
    return MEMBERS.row(name, manifest)


__all__ = [
    "GRANT_ENTRY",
    "GRANT_FAMILY",
    "MEMBERS",
    "MEMBERS_GRANT_FAMILIES",
    "members_approved",
    "members_grant_entries",
    "members_grant_row",
]
