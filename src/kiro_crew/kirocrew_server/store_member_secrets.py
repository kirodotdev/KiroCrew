"""Records for each member's secrets: one sealed set of fields per secret.

* ``member_secrets``: a secret a member keeps on the server for their chats
  (:mod:`kiro_crew.kirocrew_server.member_secrets`). The row holds the whole set of
  fields sealed (:class:`~kiro_crew.kirocrew_server.secret_box.SecretBox`, under a
  context naming the member and the secret), the fields that are not secret in
  the clear, and a hint of each one that is. A secret value never reaches this
  table unsealed, a log or an answer.

Mixed into :class:`~kiro_crew.kirocrew_server.store.Store`; every method runs under
the store's lock like the rest of it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Optional

if TYPE_CHECKING:
    import sqlite3

MEMBER_SECRETS_SCHEMA = """
CREATE TABLE IF NOT EXISTS member_secrets (
    id TEXT PRIMARY KEY,
    member_id TEXT NOT NULL REFERENCES members (id) ON DELETE CASCADE,
    name TEXT NOT NULL COLLATE NOCASE,
    kind TEXT NOT NULL,
    mount INTEGER NOT NULL DEFAULT 1,
    fields_json TEXT NOT NULL DEFAULT '{}',
    hints_json TEXT NOT NULL DEFAULT '{}',
    sealed TEXT NOT NULL,
    size INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE (member_id, name)
);
"""


@dataclass(frozen=True)
class MemberSecret:
    id: str
    member_id: str
    name: str
    kind: str
    #: Whether the member's chats get it; off keeps it stored only.
    mount: bool
    #: The fields that are not secret, and a hint of each one that is.
    fields: dict[str, str]
    hints: dict[str, str]
    sealed: str = field(repr=False)
    #: How many characters its fields hold.
    size: int
    created_at: float
    updated_at: float


def _texts(raw: Any) -> dict[str, str]:
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return {str(k): str(v) for k, v in value.items()} if isinstance(value, dict) else {}


def _secret(row: Any) -> MemberSecret:
    return MemberSecret(
        id=row["id"],
        member_id=row["member_id"],
        name=row["name"],
        kind=row["kind"],
        mount=bool(row["mount"]),
        fields=_texts(row["fields_json"]),
        hints=_texts(row["hints_json"]),
        sealed=row["sealed"],
        size=row["size"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


class MemberSecretRecords:
    if TYPE_CHECKING:
        clock: Callable[[], float]

        def _one(self, sql: str, args: tuple[Any, ...] = ()) -> Optional[sqlite3.Row]: ...

        def _all(self, sql: str, args: tuple[Any, ...] = ()) -> list[sqlite3.Row]: ...

        def _run(self, sql: str, args: tuple[Any, ...] = ()) -> int: ...

    def member_secrets(self, member_id: str) -> list[MemberSecret]:
        rows = self._all(
            "SELECT * FROM member_secrets WHERE member_id = ? ORDER BY name, id", (member_id,)
        )
        return [_secret(r) for r in rows]

    def member_secret(self, member_id: str, secret_id: str) -> Optional[MemberSecret]:
        """``member_id``'s own secret; anyone else's id reads as none."""
        row = self._one(
            "SELECT * FROM member_secrets WHERE member_id = ? AND id = ?", (member_id, secret_id)
        )
        return _secret(row) if row is not None else None

    def put_member_secret(self, secret: MemberSecret) -> None:
        """Insert ``secret``, or replace the one with its id."""
        self._run(
            "INSERT INTO member_secrets (id, member_id, name, kind, mount, fields_json,"
            " hints_json, sealed, size, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (id) DO UPDATE SET name = excluded.name, mount = excluded.mount,"
            " fields_json = excluded.fields_json, hints_json = excluded.hints_json,"
            " sealed = excluded.sealed, size = excluded.size, updated_at = excluded.updated_at",
            (
                secret.id,
                secret.member_id,
                secret.name,
                secret.kind,
                int(secret.mount),
                json.dumps(secret.fields, sort_keys=True),
                json.dumps(secret.hints, sort_keys=True),
                secret.sealed,
                secret.size,
                secret.created_at,
                secret.updated_at,
            ),
        )

    def delete_member_secret(self, member_id: str, secret_id: str) -> bool:
        return (
            self._run(
                "DELETE FROM member_secrets WHERE member_id = ? AND id = ?", (member_id, secret_id)
            )
            > 0
        )


__all__ = ["MEMBER_SECRETS_SCHEMA", "MemberSecret", "MemberSecretRecords"]
