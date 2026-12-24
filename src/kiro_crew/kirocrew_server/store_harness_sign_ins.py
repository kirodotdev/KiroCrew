"""Records for each member's harness sign-ins: one sealed environment per harness.

* ``member_harness_sign_ins``: what a member's agent harness signs in with when it
  runs on this server's runners (:mod:`kiro_crew.kirocrew_server.harness_sign_ins`).
  One row per member and harness: the environment as sealed JSON
  (:class:`~kiro_crew.kirocrew_server.secret_box.SecretBox`, under a context naming
  both), the variable names and a hint of each value's last characters. The plain
  values never reach this table, a log or an answer.

Mixed into :class:`~kiro_crew.kirocrew_server.store.Store`; every method runs under
the store's lock like the rest of it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Optional

if TYPE_CHECKING:
    import sqlite3

HARNESS_SIGN_INS_SCHEMA = """
CREATE TABLE IF NOT EXISTS member_harness_sign_ins (
    member_id TEXT NOT NULL REFERENCES members (id) ON DELETE CASCADE,
    harness TEXT NOT NULL,
    sealed TEXT NOT NULL,
    names_json TEXT NOT NULL DEFAULT '{}',
    updated_at REAL NOT NULL,
    PRIMARY KEY (member_id, harness)
);
"""


@dataclass(frozen=True)
class HarnessSignIn:
    """One harness's stored sign-in: its variable names with hints, and the sealed values."""

    member_id: str
    harness: str
    sealed: str
    #: Variable name to the hint of its value (its last characters, or "").
    hints: dict[str, str]
    updated_at: float

    def __repr__(self) -> str:
        return f"<HarnessSignIn {self.harness} of {self.member_id}>"

    def to_public(self) -> dict[str, Any]:
        return {
            "harness": self.harness,
            "variables": [{"name": n, "hint": h or None} for n, h in sorted(self.hints.items())],
            "updated_at": self.updated_at,
        }


def _sign_in(row: Any) -> HarnessSignIn:
    try:
        hints = json.loads(row["names_json"])
    except (ValueError, TypeError):
        hints = {}
    if not isinstance(hints, dict):
        hints = {}
    return HarnessSignIn(
        row["member_id"],
        row["harness"],
        row["sealed"],
        {str(k): str(v) for k, v in hints.items()},
        row["updated_at"],
    )


class HarnessSignInRecords:
    if TYPE_CHECKING:
        clock: Callable[[], float]

        def _one(self, sql: str, args: tuple[Any, ...] = ()) -> Optional[sqlite3.Row]: ...

        def _all(self, sql: str, args: tuple[Any, ...] = ()) -> list[sqlite3.Row]: ...

        def _run(self, sql: str, args: tuple[Any, ...] = ()) -> int: ...

    def harness_sign_in(self, member_id: str, harness: str) -> Optional[HarnessSignIn]:
        row = self._one(
            "SELECT * FROM member_harness_sign_ins WHERE member_id = ? AND harness = ?",
            (member_id, harness),
        )
        return _sign_in(row) if row is not None else None

    def harness_sign_ins(self, member_id: str) -> list[HarnessSignIn]:
        rows = self._all(
            "SELECT * FROM member_harness_sign_ins WHERE member_id = ? ORDER BY harness",
            (member_id,),
        )
        return [_sign_in(r) for r in rows]

    def set_harness_sign_in(
        self, member_id: str, harness: str, sealed: str, hints: dict[str, str]
    ) -> HarnessSignIn:
        now = self.clock()
        self._run(
            "INSERT OR REPLACE INTO member_harness_sign_ins"
            " (member_id, harness, sealed, names_json, updated_at) VALUES (?, ?, ?, ?, ?)",
            (member_id, harness, sealed, json.dumps(hints, sort_keys=True), now),
        )
        return HarnessSignIn(member_id, harness, sealed, dict(hints), now)

    def delete_harness_sign_in(self, member_id: str, harness: str) -> bool:
        return (
            self._run(
                "DELETE FROM member_harness_sign_ins WHERE member_id = ? AND harness = ?",
                (member_id, harness),
            )
            > 0
        )


__all__ = ["HARNESS_SIGN_INS_SCHEMA", "HarnessSignIn", "HarnessSignInRecords"]
