"""What the store keeps, and forgets, of a member an admin disabled.

Mixed into :class:`~kiro_crew.kirocrew_server.store.Store`. ``members.disabled_at``
is when the member was disabled, 0 while they are active. A member's
harness sign-ins (:mod:`.store_harness_sign_ins`) and secrets
(:mod:`.store_member_secrets`) stay for :data:`KEPT_SECONDS`, so a member disabled by
mistake loses nothing, and are deleted after that.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Callable, Optional

if TYPE_CHECKING:
    import sqlite3

#: How long a disabled member's sign-ins and secrets are kept.
KEPT_SECONDS = 7 * 86400.0


class DisabledMemberRecords:
    """Disabled members, on the store's own connection and lock."""

    if TYPE_CHECKING:
        clock: Callable[[], float]
        _tx: Callable[[], Any]

        def _one(self, sql: str, args: tuple[Any, ...] = ()) -> Optional["sqlite3.Row"]: ...
        def _all(self, sql: str, args: tuple[Any, ...] = ()) -> list["sqlite3.Row"]: ...

    def disabled_members(self) -> dict[str, float]:
        """When each disabled member was disabled, by member id."""
        rows = self._all("SELECT id, disabled_at FROM members WHERE status = 'disabled'")
        return {str(r["id"]): float(r["disabled_at"]) for r in rows}

    def stop_asked(self, lease_id: str, action: str, member_id: str, since: float) -> bool:
        """Whether ``action`` was queued for the lease on ``member_id``'s account since."""
        rows = self._all(
            "SELECT payload_json FROM runner_work"
            " WHERE lease_id = ? AND action = ? AND created_at >= ?",
            (lease_id, action, since),
        )
        return any(json.loads(r["payload_json"]).get("member") == member_id for r in rows)

    def forget_disabled_members(self) -> list[str]:
        """Delete the sign-ins and secrets kept long enough; the members they were of."""
        before = self.clock() - KEPT_SECONDS
        forgotten: set[str] = set()
        with self._tx() as db:
            for table in ("member_harness_sign_ins", "member_secrets"):
                theirs = (
                    f"FROM {table} WHERE member_id IN"
                    " (SELECT id FROM members WHERE status = 'disabled' AND disabled_at <= ?)"
                )
                rows = db.execute(f"SELECT DISTINCT member_id {theirs}", (before,)).fetchall()
                forgotten.update(str(r["member_id"]) for r in rows)
                db.execute(f"DELETE {theirs}", (before,))
        return sorted(forgotten)


__all__ = ["DisabledMemberRecords", "KEPT_SECONDS"]
