"""``permissions.skills: "own"`` (App Kit level 105): shown at install, held back on an update.

An app that declares it may write skills of its own, each held for the owner's approval
(``apps/app_owned_skills.py``). The trust prompt shows the declaration, an install
approves it, and an update or a re-registration that adds it waits for the owner (the
reading is ``flag_grant.FlagGrant``'s, which every ``permissions`` flag grant shares).
Every call reads it again.

Unlike the other flags its one granting value is the string ``"own"``, never ``true``.

Kept apart from the store so the app list and the grant registry import nothing of it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from kiro_crew.apps.flag_grant import FlagGrant

#: The grant family in the app's approved-grants file, and its one entry, which is also
#: the only value of ``permissions.skills`` that grants anything.
GRANT_FAMILY = "skills"
GRANT_ENTRY = "own"


@dataclass(frozen=True)
class _OwnSkillsGrant(FlagGrant):
    """A :class:`FlagGrant` declared by the string :data:`GRANT_ENTRY`."""

    def declares(self, permissions: Any) -> bool:
        """Whether ``permissions.skills`` is exactly ``"own"``."""
        if isinstance(permissions, dict):
            return permissions.get(self.family) == self.entry
        return getattr(permissions, self.family, "") == self.entry


SKILLS = _OwnSkillsGrant(GRANT_FAMILY, GRANT_ENTRY, "skillsGrant")


def skills_grant_entries(permissions: Any) -> dict[str, list[str]]:
    """The :data:`GRANT_FAMILY` entries a manifest's ``permissions`` declare."""
    return SKILLS.entries(permissions)


def skills_grant_row(name: str, manifest: Any) -> dict[str, Any]:
    """The ``skillsGrant`` key of an app row, absent when it is undeclared."""
    return SKILLS.row(name, manifest)


__all__ = [
    "GRANT_ENTRY",
    "GRANT_FAMILY",
    "SKILLS",
    "skills_grant_entries",
    "skills_grant_row",
]
