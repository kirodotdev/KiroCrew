"""``permissions.pullRequests`` (App Kit level 97): shown at install, held back on an update.

An app that declares it may read a pull request, and its checks, through ``ctx.source``
(``apps/source_sdk.py``), served by the dashboard's own provider cache under the owner's
code site sign-in. The trust prompt shows the declaration, an install approves it, and
an update that adds it waits for the owner (the reading is ``flag_grant.FlagGrant``'s,
which every ``permissions`` flag grant shares). Every call through the seam reads it
again.

Kept apart from the seam so the app list and the grant registry import nothing of it.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.apps.flag_grant import FlagGrant

#: The grant family in the app's approved-grants file, and its one entry.
GRANT_FAMILY = "pullRequests"
GRANT_ENTRY = "read"

PULL_REQUESTS = FlagGrant(GRANT_FAMILY, GRANT_ENTRY, "pullRequestsGrant")


def pull_requests_grant_entries(permissions: Any) -> dict[str, list[str]]:
    """The :data:`GRANT_FAMILY` entries a manifest's ``permissions`` declare."""
    return PULL_REQUESTS.entries(permissions)


def pull_requests_grant_row(name: str, manifest: Any) -> dict[str, Any]:
    """The ``pullRequestsGrant`` key of an app row, absent when it is undeclared."""
    return PULL_REQUESTS.row(name, manifest)


__all__ = [
    "GRANT_ENTRY",
    "GRANT_FAMILY",
    "PULL_REQUESTS",
    "pull_requests_grant_entries",
    "pull_requests_grant_row",
]
