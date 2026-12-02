"""``permissions.members`` as an approved grant: shown at install, held back on an update.

The trust prompt shows the grant before an install, so an install approves it with the
rest of what it shows. An update or a re-registration that ADDS it is held back until the
owner approves it on the app's page, like a new API path: it is a grant family of the
app's approved-grants file (:data:`GRANT_FAMILY`), registered explicit-only, so a stored
set from before the family existed approves none of it. ``ctx.members`` reads the
approval on every call (:func:`members_approved`, from ``app_members_sdk.grant_refusal``).

Kept apart from ``app_members_sdk`` so the app list and the grant registry import nothing
of the seam itself.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

#: The grant family in the app's approved-grants file, and its one entry.
GRANT_FAMILY = "members"
GRANT_ENTRY = "ownBots"
MEMBERS_GRANT_FAMILIES = (GRANT_FAMILY,)


def _declares(permissions: Any) -> bool:
    """Whether a manifest's ``permissions`` (parsed or a raw dict) declare the grant."""
    if isinstance(permissions, dict):
        return permissions.get(GRANT_FAMILY) is True
    return getattr(permissions, GRANT_FAMILY, False) is True


def members_grant_entries(permissions: Any) -> dict[str, list[str]]:
    """The :data:`GRANT_FAMILY` entries a manifest's ``permissions`` declare."""
    return {GRANT_FAMILY: [GRANT_ENTRY] if _declares(permissions) else []}


def members_approved(app: str) -> bool:
    """Whether *app*'s approved-grants set holds the grant, read fresh. Blocking.

    An install approves it; an update that added it waits for the owner. Callers check
    the live manifest's declaration first, as every staged grant's reader does.
    """
    from kiro_crew.apps.manager import staged_app_grants  # noqa: PLC0415 - circular

    return GRANT_ENTRY in staged_app_grants(app, GRANT_FAMILY, lambda: [GRANT_ENTRY])


def members_grant_row(name: str, manifest: Any) -> dict[str, Any]:
    """The ``membersGrant`` key of an app row, absent when it is undeclared.

    ``approved`` is whether the owner's approved set holds it; ``staged`` the opposite,
    which the detail page offers for approval.
    """
    permissions = (
        manifest.get("permissions")
        if isinstance(manifest, dict)
        else getattr(manifest, "permissions", None)
    )
    if not _declares(permissions):
        return {}
    try:
        approved = members_approved(name)
    except Exception as exc:  # noqa: BLE001 - an unreadable approval is not an approval
        # The app's name rides a row that also carries its grants, so only the error's
        # kind is logged.
        logger.warning(
            "an app's members grant could not be read (%s); it reads as not approved",
            type(exc).__name__,
        )
        approved = False
    return {"membersGrant": {"approved": approved, "staged": not approved}}


__all__ = [
    "GRANT_ENTRY",
    "GRANT_FAMILY",
    "MEMBERS_GRANT_FAMILIES",
    "members_approved",
    "members_grant_entries",
    "members_grant_row",
]
