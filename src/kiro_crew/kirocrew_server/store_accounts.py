"""Records for local password accounts: the people an admin creates on this server.

A local account is a member like any other (provider ``local``, issuer
``local``, subject the username), so roles, status, sessions, shares and the
audit log treat it the same as a person from an identity provider. What it adds
is its credential, in ``local_accounts``: the username, an optional email it may
also sign in with, and the password's scrypt hash
(:mod:`~kiro_crew.kirocrew_server.passwords`), empty until the person sets one.

A password is set through a one-time link (``password_links``, stored as a
digest, 72 hours): an admin creating an account or resetting one gets the link
to hand over, and following it lets the person choose their password. A reset
also clears the old password and ends the person's sessions at once.

Mixed into :class:`~kiro_crew.kirocrew_server.store.Store`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Optional

from kiro_crew.kirocrew_server import ids
from kiro_crew.kirocrew_server.config import LOCAL_PROVIDER_ID

if TYPE_CHECKING:
    import sqlite3

    from kiro_crew.kirocrew_server.store import Member, _Transaction

ACCOUNTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS local_accounts (
    member_id TEXT PRIMARY KEY REFERENCES members (id) ON DELETE CASCADE,
    username TEXT NOT NULL UNIQUE,
    email TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    created_by TEXT NOT NULL,
    password_set_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS local_accounts_email ON local_accounts (email);
CREATE TABLE IF NOT EXISTS password_links (
    digest TEXT PRIMARY KEY,
    member_id TEXT NOT NULL REFERENCES members (id) ON DELETE CASCADE,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL
);
"""
LOCAL_PROVIDER = LOCAL_PROVIDER_ID
LOCAL_ISSUER = "local"
PASSWORD_LINK_SECONDS = 72 * 3600
USERNAME_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
_EMAIL_RE = re.compile(r"[^@\s]{1,64}@[^@\s]{1,189}")


def normalize_username(value: str) -> str:
    return value.strip().lower()


def valid_username(value: str) -> bool:
    return bool(USERNAME_RE.fullmatch(value))


def valid_email(value: str) -> bool:
    return bool(_EMAIL_RE.fullmatch(value)) and not any(ord(c) < 33 for c in value)


@dataclass(frozen=True)
class LocalAccount:
    member_id: str
    username: str
    email: str
    has_password: bool
    created_at: float
    created_by: str
    password_set_at: float

    def to_public(self) -> dict[str, Any]:
        return {
            "member_id": self.member_id,
            "username": self.username,
            "email": self.email,
            "has_password": self.has_password,
            "created_at": self.created_at,
            "password_set_at": self.password_set_at or None,
        }


def _account(row: sqlite3.Row) -> LocalAccount:
    return LocalAccount(
        member_id=row["member_id"],
        username=row["username"],
        email=row["email"],
        has_password=bool(row["password_hash"]),
        created_at=row["created_at"],
        created_by=row["created_by"],
        password_set_at=row["password_set_at"],
    )


class AccountRecords:
    if TYPE_CHECKING:
        clock: Callable[[], float]

        def _tx(self) -> _Transaction: ...

        def _one(self, sql: str, args: tuple[Any, ...] = ()) -> Optional[sqlite3.Row]: ...

        def _all(self, sql: str, args: tuple[Any, ...] = ()) -> list[sqlite3.Row]: ...

        def _run(self, sql: str, args: tuple[Any, ...] = ()) -> int: ...

        def member(self, member_id: str) -> Optional[Member]: ...

    def _insert_local(
        self,
        db: sqlite3.Connection,
        *,
        username: str,
        email: str,
        name: str,
        role: str,
        actor: str,
        password_hash: str,
    ) -> str:
        from kiro_crew.kirocrew_server.store import StoreError

        member_id = ids.member_id_for(LOCAL_PROVIDER, LOCAL_ISSUER, username)
        # A username never holds "@" and an email always does, so the two never collide.
        clash = db.execute(
            "SELECT 1 FROM local_accounts WHERE username = ? OR (? != '' AND email = ?)",
            (username, email, email),
        ).fetchone()
        if (
            clash is not None
            or db.execute("SELECT 1 FROM members WHERE id = ?", (member_id,)).fetchone()
        ):
            raise StoreError("account_exists", "an account with that username or email exists")
        now = self.clock()
        db.execute(
            "INSERT INTO members (id, provider, issuer, subject, email, email_verified, name,"
            " role, status, groups_json, created_at, last_seen_at) VALUES (?, ?, ?, ?, ?, ?, ?,"
            " ?, 'active', '[]', ?, 0)",
            # An admin set this email: it counts as verified.
            (
                member_id,
                LOCAL_PROVIDER,
                LOCAL_ISSUER,
                username,
                email,
                int(bool(email)),
                name,
                role,
                now,
            ),
        )
        db.execute(
            "INSERT INTO local_accounts (member_id, username, email, password_hash, created_at,"
            " created_by, password_set_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                member_id,
                username,
                email,
                password_hash,
                now,
                actor,
                now if password_hash else 0,
            ),
        )
        return member_id

    def create_local_account(
        self, *, username: str, email: str, name: str, role: str, actor: str
    ) -> tuple[Member, str]:
        """A new account with no password yet, and the one-time link token that sets it."""
        with self._tx() as db:
            member_id = self._insert_local(
                db,
                username=username,
                email=email,
                name=name,
                role=role,
                actor=actor,
                password_hash="",
            )
            token = self._new_link(db, member_id)
        member = self.member(member_id)
        assert member is not None
        return member, token

    def create_first_admin(
        self, *, username: str, email: str, name: str, password_hash: str
    ) -> Member:
        """The first administrator, only while the server has no active admin."""
        from kiro_crew.kirocrew_server.store import ROLE_ADMIN, StoreError

        with self._tx() as db:
            if db.execute(
                "SELECT 1 FROM members WHERE role = 'admin' AND status = 'active' LIMIT 1"
            ).fetchone():
                raise StoreError("already_set_up", "this server already has an administrator")
            member_id = self._insert_local(
                db,
                username=username,
                email=email,
                name=name,
                role=ROLE_ADMIN,
                actor="setup",
                password_hash=password_hash,
            )
        member = self.member(member_id)
        assert member is not None
        return member

    def local_account(self, member_id: str) -> Optional[LocalAccount]:
        row = self._one("SELECT * FROM local_accounts WHERE member_id = ?", (member_id,))
        return _account(row) if row is not None else None

    def local_accounts(self) -> list[LocalAccount]:
        return [_account(r) for r in self._all("SELECT * FROM local_accounts ORDER BY username")]

    def local_login_record(self, identifier: str) -> Optional[tuple[str, str]]:
        """``(member_id, password_hash)`` for a username or email; ``None`` when unknown."""
        key = normalize_username(identifier)
        if not key:
            return None
        row = self._one(
            "SELECT member_id, password_hash FROM local_accounts WHERE username = ?"
            " OR (email != '' AND email = ?) ORDER BY username = ? DESC LIMIT 1",
            (key, key, key),
        )
        return (str(row["member_id"]), str(row["password_hash"])) if row is not None else None

    def set_local_password(self, member_id: str, password_hash: str) -> bool:
        return (
            self._run(
                "UPDATE local_accounts SET password_hash = ?, password_set_at = ?"
                " WHERE member_id = ?",
                (password_hash, self.clock(), member_id),
            )
            > 0
        )

    def change_local_password(self, member_id: str, password_hash: str, keep_csrf: str) -> bool:
        """Set the password and end every other way in: the member's other browser
        sessions (all but the one whose CSRF value is ``keep_csrf``) and API
        tokens, any of which an attacker who knew the old password could hold."""
        with self._tx() as db:
            changed = db.execute(
                "UPDATE local_accounts SET password_hash = ?, password_set_at = ?"
                " WHERE member_id = ?",
                (password_hash, self.clock(), member_id),
            ).rowcount
            if not changed:
                return False
            db.execute(
                "DELETE FROM web_sessions WHERE member_id = ? AND csrf != ?",
                (member_id, keep_csrf),
            )
            self._end_other_access(db, member_id)
        return True

    @staticmethod
    def _end_other_access(db: sqlite3.Connection, member_id: str) -> None:
        db.execute("DELETE FROM api_tokens WHERE member_id = ?", (member_id,))

    # -- one-time password links ------------------------------------------------------
    def _new_link(self, db: sqlite3.Connection, member_id: str) -> str:
        token = ids.new_secret("")
        now = self.clock()
        db.execute("DELETE FROM password_links WHERE member_id = ?", (member_id,))
        db.execute(
            "INSERT INTO password_links (digest, member_id, created_at, expires_at)"
            " VALUES (?, ?, ?, ?)",
            (ids.secret_digest(token), member_id, now, now + PASSWORD_LINK_SECONDS),
        )
        return token

    def reset_local_account(self, member_id: str) -> Optional[str]:
        """Clear the password, end every session and API token, and mint a new link;
        ``None`` if not local. A reset follows a suspected takeover, and a token the
        taker minted would outlive every session."""
        with self._tx() as db:
            if not db.execute(
                "SELECT 1 FROM local_accounts WHERE member_id = ?", (member_id,)
            ).fetchone():
                return None
            db.execute(
                "UPDATE local_accounts SET password_hash = '', password_set_at = 0"
                " WHERE member_id = ?",
                (member_id,),
            )
            db.execute("DELETE FROM web_sessions WHERE member_id = ?", (member_id,))
            self._end_other_access(db, member_id)
            return self._new_link(db, member_id)

    def password_link_account(self, token: str) -> Optional[LocalAccount]:
        """The account a live link sets the password of, without spending it."""
        row = self._one(
            "SELECT a.* FROM password_links l JOIN local_accounts a ON a.member_id = l.member_id"
            " WHERE l.digest = ? AND l.expires_at > ?",
            (ids.secret_digest(token), self.clock()),
        )
        return _account(row) if row is not None else None

    def use_password_link(self, token: str, password_hash: str) -> Optional[str]:
        """Spend a link to set its account's password; the member id, or ``None``."""
        digest = ids.secret_digest(token)
        now = self.clock()
        with self._tx() as db:
            row = db.execute(
                "SELECT member_id FROM password_links WHERE digest = ? AND expires_at > ?",
                (digest, now),
            ).fetchone()
            if row is None:
                return None
            db.execute("DELETE FROM password_links WHERE member_id = ?", (row["member_id"],))
            db.execute(
                "UPDATE local_accounts SET password_hash = ?, password_set_at = ?"
                " WHERE member_id = ?",
                (password_hash, now, row["member_id"]),
            )
        return str(row["member_id"])

    def active_admins(self) -> list[Member]:
        from kiro_crew.kirocrew_server.store import _member

        rows = self._all("SELECT * FROM members WHERE role = 'admin' AND status = 'active'")
        return [_member(r) for r in rows]
