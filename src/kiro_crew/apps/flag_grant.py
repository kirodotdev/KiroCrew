"""A ``permissions`` flag that is an approved grant: shown at install, held back on an update.

A flag such as ``permissions.members`` or ``permissions.unattended`` is the literal
``true`` in the manifest and one entry of a grant family of the app's approved-grants
file. The trust prompt shows it before an install, so an install approves it with the
rest of what it shows; an update or a re-registration that ADDS it is held back until the
owner approves it on the app's page, like a new API path. Each family is registered
explicit-only in ``apps/point_grants.py``, so a stored set from before the family existed
approves none of it.

:meth:`FlagGrant.refusal` is the reading every use of a flag asks, in this order: the
live manifest must declare it, the approved set must hold it, and the owner's enable
must stand, read from the sandbox-sealed marker (``host_exec_grants.host_exec_granted``),
never from ``installed.json``. Anything unreadable refuses.

Kept apart from the seams that use a flag, so the app list and the grant registry import
nothing of them. Nothing here names an app.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

#: :meth:`FlagGrant.refusal` when the live manifest does not declare the flag.
NOT_DECLARED = "not_declared"
#: :meth:`FlagGrant.refusal` when the owner has not approved it (an update that added it).
NOT_APPROVED = "not_approved"
#: :meth:`FlagGrant.refusal` when the owner's enable marker is absent or unreadable.
NOT_ENABLED = "not_enabled"


@dataclass(frozen=True)
class FlagGrant:
    """One ``permissions.<family>`` flag, its grant entry and its key on an app row."""

    #: The manifest key under ``permissions`` and the approved-grants family.
    family: str
    #: The family's one entry.
    entry: str
    #: The app row key the detail page reads (``{"approved", "staged"}``).
    row_key: str

    def declares(self, permissions: Any) -> bool:
        """Whether a manifest's ``permissions`` (parsed or a raw dict) declare the flag."""
        if isinstance(permissions, dict):
            return permissions.get(self.family) is True
        return getattr(permissions, self.family, False) is True

    def entries(self, permissions: Any) -> dict[str, list[str]]:
        """The family's entries a manifest's ``permissions`` declare."""
        return {self.family: [self.entry] if self.declares(permissions) else []}

    def approved(self, app: str) -> bool:
        """Whether *app*'s approved-grants set holds the entry, read fresh. Blocking.

        An install approves it; an update that added it waits for the owner. Callers check
        the live manifest's declaration first, as every staged grant's reader does.
        """
        from kiro_crew.apps.manager import staged_app_grants  # noqa: PLC0415 - circular

        return self.entry in staged_app_grants(app, self.family, lambda: [self.entry])

    def row(self, name: str, manifest: Any) -> dict[str, Any]:
        """The :attr:`row_key` of an app row, absent when the flag is undeclared.

        ``approved`` is whether the owner's approved set holds it; ``staged`` the
        opposite, which the detail page offers for approval.
        """
        permissions = (
            manifest.get("permissions")
            if isinstance(manifest, dict)
            else getattr(manifest, "permissions", None)
        )
        if not self.declares(permissions):
            return {}
        try:
            approved = self.approved(name)
        except Exception:  # noqa: BLE001 - an unreadable approval is not an approval
            # A constant line: nothing read from the approval store reaches the plain log.
            logger.warning("an app's flag grant could not be read; it reads as not approved")
            approved = False
        return {self.row_key: {"approved": approved, "staged": not approved}}

    @staticmethod
    def waiting_detail(app: str) -> str:
        """Where the owner approves a :data:`NOT_APPROVED` flag, for the refusal's detail.

        A refusal reaches an agent's tool result or the app's own page, neither of
        which shows the approval, so it names the page that does.
        """
        return f"approve it on /apps/detail/{app}"

    def refusal(self, app: str) -> str:
        """Why *app* may not use the flag now, or ``""``. Blocking; fails closed.

        The live manifest first (:data:`NOT_DECLARED`), then the owner's approval
        (:data:`NOT_APPROVED`), then the owner's sealed enable marker
        (:data:`NOT_ENABLED`). A grant that cannot be read is :data:`NOT_ENABLED`.
        """
        try:
            from kiro_crew.apps import host_exec_grants  # noqa: PLC0415 - circular
            from kiro_crew.apps.manager import get_app_manifest  # noqa: PLC0415 - circular

            manifest = get_app_manifest(app)
            if manifest is None or not self.declares(manifest.permissions):
                return NOT_DECLARED
            if not self.approved(app):
                return NOT_APPROVED
            return "" if host_exec_grants.host_exec_granted(app) else NOT_ENABLED
        except Exception:  # noqa: BLE001 - an unreadable grant is no grant
            # A constant line: the caller's denial row names the app and the refusal.
            logger.warning("an app's flag grant could not be read; it is refused")
            return NOT_ENABLED


__all__ = ["NOT_APPROVED", "NOT_DECLARED", "NOT_ENABLED", "FlagGrant"]
