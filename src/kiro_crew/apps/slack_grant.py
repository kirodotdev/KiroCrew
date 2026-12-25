"""``permissions.slack`` (App Kit level 50): shown at install, held back on an update.

An app that declares it may post and edit its own messages in a Slack channel the owner
configured for Kiro Crew, and reply under a thread it started, through ``ctx.slack``
(``apps/slack_sdk.py``). The trust prompt shows the declaration, an install
approves it, and an update that adds it waits for the owner (the reading is
``flag_grant.FlagGrant``'s, which every ``permissions`` flag grant shares). Every call
through the seam reads it again.

Kept apart from the seam so the app list and the grant registry import nothing of it.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.apps.flag_grant import FlagGrant

#: The grant family in the app's approved-grants file, and its one entry.
GRANT_FAMILY = "slack"
GRANT_ENTRY = "configuredChannels"

SLACK = FlagGrant(GRANT_FAMILY, GRANT_ENTRY, "slackGrant")


def slack_grant_entries(permissions: Any) -> dict[str, list[str]]:
    """The :data:`GRANT_FAMILY` entries a manifest's ``permissions`` declare."""
    return SLACK.entries(permissions)


def slack_grant_row(name: str, manifest: Any) -> dict[str, Any]:
    """The ``slackGrant`` key of an app row, absent when it is undeclared."""
    return SLACK.row(name, manifest)


__all__ = [
    "GRANT_ENTRY",
    "GRANT_FAMILY",
    "SLACK",
    "slack_grant_entries",
    "slack_grant_row",
]
