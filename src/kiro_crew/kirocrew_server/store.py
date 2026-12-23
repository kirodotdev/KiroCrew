"""The server's records: members, sessions, tokens, runners, pools and audit.

One SQLite database, ``<server home>/state.db``, in WAL mode, owner-only. Every
method is synchronous and short: an indexed lookup or a write of a few rows,
never a scan that grows with the number of members on a request's path. Async
callers go through :meth:`Store.call`, which runs the method right on the event
loop. In WAL mode with ``synchronous = NORMAL`` a commit appends to the WAL file
and never waits for the disk; the one step that does, the checkpoint, runs on
the :class:`Checkpointer` thread with its own connection once the server starts
it (:meth:`Store.start_checkpointer`), so the event loop never waits on an
``fsync``. Running inline is what lets one process serve thousands of runners: a
hop to a worker thread for each read costs more than the read, and under load
the worker threads queue behind the interpreter lock while the event loop works.
One lock still serializes every statement for a caller on another thread, so a
check and the write it guards (a runner lease held by another, a single-use
token) are one atomic step either way.

A second connection to the same file (the ``kirocrew server admin``
commands, which write while the server runs) can hold SQLite's write lock. The
serving connection waits at most :data:`SERVING_BUSY_SECONDS` for it, not
SQLite's usual seconds, so such a write never freezes the event loop for long;
a statement that loses raises ``sqlite3.OperationalError`` (:func:`is_busy`),
which the API answers ``503 busy``. Any other connection keeps the patient
default (:data:`BUSY_SECONDS`): the admin commands wait for the server instead.

A secret is never stored: API tokens, runner tokens, registration tokens and
session ids are kept as their SHA-256 (``ids.secret_digest``),
and a lookup is by digest. Rows carry times as UNIX seconds from the injected
clock, so a test sets time instead of sleeping.

The schema grows by :data:`MIGRATIONS`, an ordered list of steps: a database
records the number of steps it has taken (``meta.schema``), and opening it takes
the rest, each step in its own transaction. The first step is the whole schema. A
new table or column is a new step appended to the list, never an edit to a
released one. Tables that are a responsibility of their own have their own module
(:mod:`.store_settings` for saved settings, sealed secrets and the setup code;
:mod:`.store_accounts` for local password accounts; :mod:`.store_runners` for
registered runners and the work queued for them; :mod:`.store_folders` for shared
folders), mixed into :class:`Store`.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional, TypeVar

from kiro_crew.kirocrew_server import ids
from kiro_crew.kirocrew_server.config import group_key
from kiro_crew.kirocrew_server.pools.store_cloud import POOL_CLOUD_SCHEMA, CloudRecords
from kiro_crew.kirocrew_server.pools.store_compute_groups import (
    COMPUTE_GROUPS_SCHEMA,
    ComputeGroupRecords,
)
from kiro_crew.kirocrew_server.pools.store_execs import EXEC_RETENTION_SECONDS, ExecRecords
from kiro_crew.kirocrew_server.pools.store_forks import LEASE_FORKS_SCHEMA, ForkRecords
from kiro_crew.kirocrew_server.pools.store_metrics import METRICS_SCHEMA, MetricRecords
from kiro_crew.kirocrew_server.pools.store_pools import (
    POOLS_SCHEMA,
    PoolRecords,
)
from kiro_crew.kirocrew_server.pools.store_snapshots import SnapshotRecords
from kiro_crew.kirocrew_server.pools.store_suspend import SUSPENSIONS_SCHEMA, SuspensionRecords
from kiro_crew.kirocrew_server.store_accounts import ACCOUNTS_SCHEMA, AccountRecords
from kiro_crew.kirocrew_server.store_checkpoint import Checkpointer
from kiro_crew.kirocrew_server.store_disabled_members import DisabledMemberRecords
from kiro_crew.kirocrew_server.store_folder_entries import FOLDER_ENTRIES_SCHEMA, FolderEntryRecords
from kiro_crew.kirocrew_server.store_folders import (
    FOLDERS_SCHEMA,
    FolderRecords,
)
from kiro_crew.kirocrew_server.store_harness_sign_ins import (
    HARNESS_SIGN_INS_SCHEMA,
    HarnessSignInRecords,
)
from kiro_crew.kirocrew_server.store_member_groups import (
    MEMBER_GROUPS_SCHEMA,
    MemberGroupRecords,
    local_group_key,
)
from kiro_crew.kirocrew_server.store_member_secrets import (
    MEMBER_SECRETS_SCHEMA,
    MemberSecretRecords,
)
from kiro_crew.kirocrew_server.store_runners import (  # noqa: F401 (callers import them from here)
    RUNNERS_SCHEMA,
    Runner,
    RunnerRecords,
    RunnerWork,
)
from kiro_crew.kirocrew_server.store_settings import SETTINGS_SCHEMA, SettingsRecords
from kiro_crew.owner_only_files import mkdirs_owner_only, restrict_file_to_owner_soft

DB_FILE = "state.db"
#: The most audit rows one read returns.
AUDIT_PAGE_MAX = 500
#: Audit rows older than this are pruned by :meth:`Store.prune`.
AUDIT_RETENTION_SECONDS = 400 * 86400
#: Rows one :meth:`Store.prune` statement deletes at most, so a pass of upkeep
#: never holds the event loop for long; the caller repeats until it is done.
PRUNE_BATCH_ROWS = 2000
#: How often the :class:`Checkpointer` copies the WAL back into the database.
CHECKPOINT_INTERVAL_SECONDS = 1.0
#: SQLite's own default, restored when the checkpointer stops.
WAL_AUTOCHECKPOINT_PAGES = 1000
#: The WAL file is truncated back to this size after a checkpoint.
WAL_SIZE_LIMIT_BYTES = 64 * 1024 * 1024
#: The most API tokens one member holds at once.
MAX_TOKENS_PER_MEMBER = 50
#: An API token's ``last_used_at`` is written at most this often.
TOKEN_USE_RECORD_SECONDS = 60.0
#: How long a connection waits for a lock another connection holds.
BUSY_SECONDS = 30.0
#: The same wait for the server's own connection, which runs on the event loop:
#: an admin command's write takes milliseconds.
SERVING_BUSY_SECONDS = 0.1

ROLE_MEMBER = "member"
ROLE_ADMIN = "admin"
ROLES = (ROLE_MEMBER, ROLE_ADMIN)
STATUS_ACTIVE = "active"
STATUS_DISABLED = "disabled"
MEMBER_STATUSES = (STATUS_ACTIVE, STATUS_DISABLED)
GRANTEE_MEMBER = "member"
GRANTEE_GROUP = "group"
WORK_STATES = ("queued", "claimed", "done", "failed")

T = TypeVar("T")

_CORE_SCHEMA = """
CREATE TABLE IF NOT EXISTS members (
    id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    issuer TEXT NOT NULL,
    subject TEXT NOT NULL,
    email TEXT NOT NULL DEFAULT '',
    email_verified INTEGER NOT NULL DEFAULT 0,
    name TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL DEFAULT 'member',
    status TEXT NOT NULL DEFAULT 'active',
    disabled_at REAL NOT NULL DEFAULT 0,
    groups_json TEXT NOT NULL DEFAULT '[]',
    local_groups_json TEXT NOT NULL DEFAULT '[]',
    created_at REAL NOT NULL,
    last_seen_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS members_email ON members (email);
CREATE TABLE IF NOT EXISTS api_tokens (
    id TEXT PRIMARY KEY,
    member_id TEXT NOT NULL REFERENCES members (id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    digest TEXT NOT NULL UNIQUE,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL DEFAULT 0,
    last_used_at REAL NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'key',
    platform TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS web_sessions (
    digest TEXT PRIMARY KEY,
    member_id TEXT NOT NULL REFERENCES members (id) ON DELETE CASCADE,
    csrf TEXT NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS web_sessions_member ON web_sessions (member_id);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at REAL NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    target TEXT NOT NULL DEFAULT '',
    detail_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS audit_at ON audit (at);
CREATE INDEX IF NOT EXISTS audit_target ON audit (target, id);
CREATE TABLE IF NOT EXISTS leader_leases (
    name TEXT PRIMARY KEY,
    holder TEXT NOT NULL,
    expires_at REAL NOT NULL
);
"""

#: How a token was made: by the person on the Keys page, or by a client connecting.
TOKEN_SOURCE_KEY = "key"
TOKEN_SOURCE_CONNECT = "connect"

#: Every schema step, in order; a database at version N has taken the first N.
#: The first step is the whole schema: the core records, then the tables each
#: mixed-in records module owns.
MIGRATIONS: tuple[str, ...] = (
    _CORE_SCHEMA
    + SETTINGS_SCHEMA
    + ACCOUNTS_SCHEMA
    + MEMBER_GROUPS_SCHEMA
    + MEMBER_SECRETS_SCHEMA
    + HARNESS_SIGN_INS_SCHEMA
    + RUNNERS_SCHEMA
    + POOLS_SCHEMA
    + METRICS_SCHEMA
    + COMPUTE_GROUPS_SCHEMA
    + POOL_CLOUD_SCHEMA
    + SUSPENSIONS_SCHEMA
    + LEASE_FORKS_SCHEMA
    + FOLDERS_SCHEMA
    + FOLDER_ENTRIES_SCHEMA,
)
SCHEMA_VERSION = len(MIGRATIONS)


def is_busy(exc: BaseException) -> bool:
    """Whether ``exc`` is SQLite giving up on a lock another connection held."""
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    # The primary code is the low byte of an extended one (SQLITE_BUSY_SNAPSHOT).
    return exc.sqlite_errorcode & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


class StoreError(Exception):
    """A write the records refuse; ``code`` is the API's error code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


# -- records ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Member:
    id: str
    provider: str
    issuer: str
    subject: str = field(repr=False)
    email: str
    name: str
    role: str
    status: str
    groups: tuple[str, ...]
    created_at: float
    last_seen_at: float
    #: Whether the sign-in vouches for ``email``: an identity provider that said so,
    #: a SAML assertion, or an admin-set local account. An unverified one is a label
    #: the person chose, so nothing matches, shares or attributes by it.
    email_verified: bool = False
    #: The names of the groups an admin put the member in on this server
    #: (``store_member_groups``), beside the provider's ``groups``.
    local_groups: tuple[str, ...] = ()

    @property
    def verified_email(self) -> str:
        """``email`` when it is verified, else ``""``."""
        return self.email if self.email_verified else ""

    @property
    def is_admin(self) -> bool:
        return self.role == ROLE_ADMIN

    @property
    def is_active(self) -> bool:
        return self.status == STATUS_ACTIVE

    @property
    def label(self) -> str:
        return self.name or self.email or self.id

    @property
    def group_keys(self) -> tuple[str, ...]:
        """The member's groups as :func:`group_key` names them.

        The provider's groups are tied to that provider; the server's own groups
        are ``local:<name>`` (:func:`.store_member_groups.local_group_key`).
        """
        return tuple(group_key(self.provider, g) for g in self.groups) + tuple(
            local_group_key(g) for g in self.local_groups
        )

    def to_public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "email": self.email,
            "email_verified": self.email_verified,
            "name": self.name,
            "role": self.role,
            "status": self.status,
            "provider": self.provider,
            "groups": list(self.groups),
            "local_groups": list(self.local_groups),
            "created_at": self.created_at,
            "last_seen_at": self.last_seen_at,
        }


@dataclass(frozen=True)
class ApiToken:
    id: str
    member_id: str
    name: str
    created_at: float
    expires_at: float
    last_used_at: float
    #: :data:`TOKEN_SOURCE_KEY` or :data:`TOKEN_SOURCE_CONNECT`.
    source: str = TOKEN_SOURCE_KEY
    #: A connected client's operating system, or "".
    platform: str = ""

    def to_public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "created_at": self.created_at,
            "expires_at": self.expires_at or None,
            "last_used_at": self.last_used_at or None,
            "source": self.source,
            "platform": self.platform or None,
        }


@dataclass(frozen=True)
class WebSession:
    member_id: str
    csrf: str = field(repr=False)
    created_at: float
    expires_at: float


@dataclass(frozen=True)
class AuditEntry:
    id: int
    at: float
    actor: str
    action: str
    target: str
    detail: dict[str, Any] = field(compare=False)

    def to_public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "at": self.at,
            "actor": self.actor,
            "action": self.action,
            "target": self.target,
            "detail": self.detail,
        }


def _loads(text: str, default: Any) -> Any:
    try:
        value = json.loads(text)
    except ValueError:
        return default
    return value if isinstance(value, type(default)) else default


def _member(row: sqlite3.Row) -> Member:
    return Member(
        id=row["id"],
        provider=row["provider"],
        issuer=row["issuer"],
        subject=row["subject"],
        email=row["email"],
        name=row["name"],
        role=row["role"],
        status=row["status"],
        groups=tuple(str(g) for g in _loads(row["groups_json"], [])),
        created_at=row["created_at"],
        last_seen_at=row["last_seen_at"],
        email_verified=bool(row["email_verified"]),
        local_groups=tuple(str(g) for g in _loads(row["local_groups_json"], [])),
    )


class Store(
    SettingsRecords,
    AccountRecords,
    HarnessSignInRecords,
    DisabledMemberRecords,
    FolderRecords,
    FolderEntryRecords,
    RunnerRecords,
    PoolRecords,
    CloudRecords,
    ForkRecords,
    ComputeGroupRecords,
    MemberGroupRecords,
    MemberSecretRecords,
    SnapshotRecords,
    SuspensionRecords,
    ExecRecords,
    MetricRecords,
):
    """The server's database. Thread-safe; see the module docstring."""

    def __init__(
        self,
        path: Path,
        *,
        clock: Callable[[], float] = time.time,
        busy_timeout: float = BUSY_SECONDS,
    ) -> None:
        self.path = Path(path)
        self.clock = clock
        self._lock = threading.RLock()
        if str(self.path) != ":memory:":
            mkdirs_owner_only(self.path.parent)
        self._db = sqlite3.connect(
            str(self.path), check_same_thread=False, isolation_level=None, timeout=busy_timeout
        )
        self._db.row_factory = sqlite3.Row
        self._checkpointer: Optional[Checkpointer] = None
        with self._lock:
            self._db.execute("PRAGMA foreign_keys = ON")
            if str(self.path) != ":memory:":
                self._db.execute("PRAGMA journal_mode = WAL")
            self._db.execute("PRAGMA synchronous = NORMAL")
            self._db.execute(f"PRAGMA journal_size_limit = {WAL_SIZE_LIMIT_BYTES}")
            self._migrate()
        if str(self.path) != ":memory:":
            restrict_file_to_owner_soft(self.path)

    def _migrate(self) -> None:
        """Take every step of :data:`MIGRATIONS` the database has not taken yet."""
        db = self._db
        db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        row = db.execute("SELECT value FROM meta WHERE key = 'schema'").fetchone()
        current = int(row["value"]) if row is not None and str(row["value"]).isdigit() else 0
        if (row is not None and not str(row["value"]).isdigit()) or current > SCHEMA_VERSION:
            raise StoreError("schema", f"{self.path} has an unknown schema {row['value']}")
        for version, script in enumerate(MIGRATIONS[current:], start=current + 1):
            # executescript commits before it runs, so the step names its own
            # transaction and the version moves with the tables it describes.
            try:
                db.executescript(
                    "BEGIN IMMEDIATE;\n"
                    + script
                    + "\nINSERT OR REPLACE INTO meta (key, value)"
                    + f" VALUES ('schema', '{version}');\nCOMMIT;"
                )
            except sqlite3.Error:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    @classmethod
    def open(
        cls,
        home: Path,
        *,
        clock: Callable[[], float] = time.time,
        busy_timeout: float = BUSY_SECONDS,
    ) -> "Store":
        return cls(Path(home) / DB_FILE, clock=clock, busy_timeout=busy_timeout)

    def close(self) -> None:
        self.stop_checkpointer()
        with self._lock:
            self._db.close()

    async def call(self, method: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        """Run one of this store's methods (or a function of a few of them) now.

        Inline on the event loop, never on a thread: see the module docstring for
        why that never waits on the disk, and for the bounded wait on another
        connection's lock. ``method`` must stay short; one that scans every row
        does not belong on a request's path, and one that reads a file or opens a
        sealed secret runs with ``asyncio.to_thread`` instead.
        """
        return method(*args, **kwargs)

    def start_checkpointer(self, interval: float = CHECKPOINT_INTERVAL_SECONDS) -> None:
        """Move WAL checkpoints (the only step that syncs the disk) to their own thread."""
        if str(self.path) == ":memory:" or self._checkpointer is not None:
            return
        self._checkpointer = Checkpointer(self.path, interval)
        with self._lock:
            self._db.execute("PRAGMA wal_autocheckpoint = 0")
        self._checkpointer.start()

    def stop_checkpointer(self) -> None:
        checkpointer, self._checkpointer = self._checkpointer, None
        if checkpointer is None:
            return
        checkpointer.stop()
        with self._lock:
            self._db.execute(f"PRAGMA wal_autocheckpoint = {WAL_AUTOCHECKPOINT_PAGES}")

    # -- plumbing -------------------------------------------------------------------
    def _tx(self) -> "_Transaction":
        return _Transaction(self)

    def _one(self, sql: str, args: tuple[Any, ...] = ()) -> Optional[sqlite3.Row]:
        with self._lock:
            row: Optional[sqlite3.Row] = self._db.execute(sql, args).fetchone()
            return row

    def _all(self, sql: str, args: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return list(self._db.execute(sql, args).fetchall())

    def _run(self, sql: str, args: tuple[Any, ...] = ()) -> int:
        with self._lock:
            return int(self._db.execute(sql, args).rowcount)

    # -- members --------------------------------------------------------------------
    def upsert_member(
        self,
        *,
        provider: str,
        issuer: str,
        subject: str,
        email: str,
        name: str,
        groups: tuple[str, ...],
        make_admin: bool,
        email_verified: bool = False,
    ) -> Member:
        """Create the member a sign-in names, or refresh its labels and groups.

        ``make_admin`` promotes; it never demotes, so an admin made in the portal
        stays one when the provider's group changes. ``email_verified`` is what
        this sign-in says about ``email``, refreshed with it.
        """
        verified = 1 if email and email_verified else 0
        member_id = ids.member_id_for(provider, issuer, subject)
        now = self.clock()
        groups_json = json.dumps(sorted(set(groups)))
        with self._tx() as db:
            existing = db.execute("SELECT * FROM members WHERE id = ?", (member_id,)).fetchone()
            if existing is None:
                db.execute(
                    "INSERT INTO members (id, provider, issuer, subject, email, email_verified,"
                    " name, role, status, groups_json, created_at, last_seen_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?)",
                    (
                        member_id,
                        provider,
                        issuer,
                        subject,
                        email,
                        verified,
                        name,
                        ROLE_ADMIN if make_admin else ROLE_MEMBER,
                        groups_json,
                        now,
                        now,
                    ),
                )
            else:
                role = ROLE_ADMIN if make_admin else existing["role"]
                db.execute(
                    "UPDATE members SET email = ?, email_verified = ?, name = ?, groups_json = ?,"
                    " role = ?, last_seen_at = ? WHERE id = ?",
                    (email, verified, name, groups_json, role, now, member_id),
                )
            row = db.execute("SELECT * FROM members WHERE id = ?", (member_id,)).fetchone()
        return _member(row)

    def touch_member(self, member_id: str) -> None:
        """Record that ``member_id`` signed in now, whichever way they did."""
        self._run("UPDATE members SET last_seen_at = ? WHERE id = ?", (self.clock(), member_id))

    def member(self, member_id: str) -> Optional[Member]:
        row = self._one("SELECT * FROM members WHERE id = ?", (member_id,))
        return _member(row) if row else None

    def members(
        self, *, query: str = "", limit: int = 200, verified_email_only: bool = False
    ) -> list[Member]:
        """Members whose name or email holds ``query``; with ``verified_email_only``
        an email matches only when it is verified, as the directory people pick
        from must not find a person by an address they only claimed."""
        if query:
            like = "%" + query.replace("%", "").replace("_", "") + "%"
            email_rule = (
                "email_verified = 1 AND email LIKE ?" if verified_email_only else ("email LIKE ?")
            )
            rows = self._all(
                f"SELECT * FROM members WHERE ({email_rule}) OR name LIKE ?"
                " ORDER BY name, email LIMIT ?",
                (like, like, limit),
            )
        else:
            rows = self._all("SELECT * FROM members ORDER BY name, email LIMIT ?", (limit,))
        return [_member(r) for r in rows]

    def members_by_email(self, email: str) -> list[Member]:
        """Every member whose verified email is ``email``, compared lower-cased.

        An unverified email is a label its holder chose, so it never matches: a
        person could otherwise claim a colleague's address before they first sign in
        and receive what is shared with it.
        """
        rows = self._all(
            "SELECT * FROM members WHERE email = ? AND email_verified = 1 ORDER BY created_at",
            (email.strip().lower(),),
        )
        return [_member(r) for r in rows]

    def has_active_admin(self) -> bool:
        return (
            self._one("SELECT 1 FROM members WHERE role = 'admin' AND status = 'active' LIMIT 1")
            is not None
        )

    def member_count(self) -> int:
        row = self._one("SELECT COUNT(*) AS n FROM members")
        return int(row["n"]) if row else 0

    def set_member_role(self, member_id: str, role: str) -> Optional[Member]:
        if role not in ROLES:
            raise StoreError("invalid_role", "role must be member or admin")
        with self._tx() as db:
            if role == ROLE_MEMBER:
                admins = db.execute(
                    "SELECT COUNT(*) AS n FROM members WHERE role = 'admin' AND status = 'active'"
                    " AND id != ?",
                    (member_id,),
                ).fetchone()
                if not admins["n"]:
                    raise StoreError("last_admin", "the server must keep at least one admin")
            db.execute("UPDATE members SET role = ? WHERE id = ?", (role, member_id))
        return self.member(member_id)

    def set_member_status(self, member_id: str, status: str) -> Optional[Member]:
        if status not in MEMBER_STATUSES:
            raise StoreError("invalid_status", "status must be active or disabled")
        with self._tx() as db:
            if status == STATUS_DISABLED:
                admins = db.execute(
                    "SELECT COUNT(*) AS n FROM members WHERE role = 'admin' AND status = 'active'"
                    " AND id != ?",
                    (member_id,),
                ).fetchone()
                me = db.execute("SELECT role FROM members WHERE id = ?", (member_id,)).fetchone()
                if me is not None and me["role"] == ROLE_ADMIN and not admins["n"]:
                    raise StoreError("last_admin", "the server must keep at least one admin")
                # Every way in ends with the status: sessions now, tokens at their next use.
                db.execute("DELETE FROM web_sessions WHERE member_id = ?", (member_id,))
            disabled_at = self.clock() if status == STATUS_DISABLED else 0
            db.execute(
                "UPDATE members SET status = ?, disabled_at = ? WHERE id = ?",
                (status, disabled_at, member_id),
            )
        return self.member(member_id)

    def groups(self, *, query: str = "", limit: int = 50) -> list[str]:
        """Active members' provider groups and every group the server keeps, as keys."""
        seen: set[str] = set(self.member_group_keys())
        rows = self._all("SELECT provider, groups_json FROM members WHERE status = 'active'")
        for row in rows:
            seen.update(group_key(row["provider"], str(g)) for g in _loads(row["groups_json"], []))
        needle = query.lower()
        return sorted(g for g in seen if needle in g.lower())[:limit]

    # -- API tokens -----------------------------------------------------------------
    def create_api_token(
        self,
        member_id: str,
        name: str,
        *,
        ttl: float = 0,
        source: str = TOKEN_SOURCE_KEY,
        platform: str = "",
    ) -> tuple[ApiToken, str]:
        """A new API token for ``member_id`` and its secret, shown this once.

        Refused with ``token_limit`` when the member already holds
        :data:`MAX_TOKENS_PER_MEMBER`, counted in the same transaction as the insert.
        """
        secret = ids.new_secret(ids.API_TOKEN_PREFIX)
        token_id = ids.new_token_id()
        now = self.clock()
        expires = now + ttl if ttl else 0.0
        with self._tx() as db:
            held = db.execute(
                "SELECT COUNT(*) FROM api_tokens WHERE member_id = ?", (member_id,)
            ).fetchone()[0]
            if held >= MAX_TOKENS_PER_MEMBER:
                raise StoreError(
                    "token_limit",
                    f"Each person may hold at most {MAX_TOKENS_PER_MEMBER} tokens."
                    " Revoke one first.",
                )
            db.execute(
                "INSERT INTO api_tokens"
                " (id, member_id, name, digest, created_at, expires_at, source, platform)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    token_id,
                    member_id,
                    name,
                    ids.secret_digest(secret),
                    now,
                    expires,
                    source,
                    platform,
                ),
            )
        return ApiToken(token_id, member_id, name, now, expires, 0.0, source, platform), secret

    def api_tokens(self, member_id: str) -> list[ApiToken]:
        rows = self._all(
            "SELECT * FROM api_tokens WHERE member_id = ? ORDER BY created_at", (member_id,)
        )
        return [
            ApiToken(
                r["id"],
                r["member_id"],
                r["name"],
                r["created_at"],
                r["expires_at"],
                r["last_used_at"],
                r["source"],
                r["platform"],
            )
            for r in rows
        ]

    def member_for_api_token(self, secret: str) -> Optional[Member]:
        now = self.clock()
        digest = ids.secret_digest(secret)
        row = self._one(
            "SELECT m.*, t.last_used_at AS token_used_at FROM members m"
            " JOIN api_tokens t ON t.member_id = m.id"
            " WHERE t.digest = ? AND (t.expires_at = 0 OR t.expires_at > ?)",
            (digest, now),
        )
        if row is None:
            return None
        # A script calling every second must not cost a write each time.
        if now - row["token_used_at"] >= TOKEN_USE_RECORD_SECONDS:
            self._run("UPDATE api_tokens SET last_used_at = ? WHERE digest = ?", (now, digest))
        return _member(row)

    def delete_api_token(self, member_id: str, token_id: str) -> bool:
        return (
            self._run(
                "DELETE FROM api_tokens WHERE id = ? AND member_id = ?", (token_id, member_id)
            )
            > 0
        )

    # -- web sessions ---------------------------------------------------------------
    def create_web_session(self, member_id: str, ttl: float) -> tuple[str, WebSession]:
        session_id = ids.new_secret("")
        csrf = ids.new_secret("")
        now = self.clock()
        self._run(
            "INSERT INTO web_sessions (digest, member_id, csrf, created_at, expires_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (ids.secret_digest(session_id), member_id, csrf, now, now + ttl),
        )
        return session_id, WebSession(member_id, csrf, now, now + ttl)

    def web_session(self, session_id: str) -> Optional[WebSession]:
        row = self._one(
            "SELECT * FROM web_sessions WHERE digest = ? AND expires_at > ?",
            (ids.secret_digest(session_id), self.clock()),
        )
        if row is None:
            return None
        return WebSession(row["member_id"], row["csrf"], row["created_at"], row["expires_at"])

    def end_web_session(self, session_id: str) -> Optional[str]:
        """End one sign-in; its member id."""
        digest = ids.secret_digest(session_id)
        with self._tx() as db:
            row = db.execute(
                "SELECT member_id FROM web_sessions WHERE digest = ?", (digest,)
            ).fetchone()
            if row is None:
                return None
            db.execute("DELETE FROM web_sessions WHERE digest = ?", (digest,))
        return str(row["member_id"])

    # -- leader leases ---------------------------------------------------------------
    def hold_leader(
        self,
        name: str,
        holder: str,
        ttl: float,
        *,
        on_lapse: Optional[Callable[[sqlite3.Connection, float], None]] = None,
    ) -> bool:
        """Take or keep the lease ``name`` for ``holder``; ``False`` while another holds it.

        Lets several server processes share one database while only one of them
        runs a loop that must run once (the lease sweep). ``on_lapse`` is called
        in the same transaction with the seconds nobody held a lease that was held
        before (:mod:`.pools.leadership`).
        """
        now = self.clock()
        with self._tx() as db:
            row = db.execute(
                "SELECT holder, expires_at FROM leader_leases WHERE name = ?", (name,)
            ).fetchone()
            if row is not None and row["holder"] != holder and row["expires_at"] > now:
                return False
            if on_lapse is not None and row is not None and row["expires_at"] < now:
                on_lapse(db, now - row["expires_at"])
            db.execute(
                "INSERT INTO leader_leases (name, holder, expires_at) VALUES (?, ?, ?)"
                " ON CONFLICT (name) DO UPDATE SET holder = excluded.holder,"
                " expires_at = excluded.expires_at",
                (name, holder, now + ttl),
            )
        return True

    def release_leader(self, name: str, holder: str) -> None:
        """Let another process take ``name`` now; the row stays, to say when it was let go."""
        now = self.clock()
        self._run(
            "UPDATE leader_leases SET expires_at = ?"
            " WHERE name = ? AND holder = ? AND expires_at > ?",
            (now, name, holder, now),
        )

    # -- audit ----------------------------------------------------------------------
    def audit(self, actor: str, action: str, target: str = "", **detail: Any) -> None:
        """Record one access decision. ``detail`` never carries a secret."""
        self._run(
            "INSERT INTO audit (at, actor, action, target, detail_json) VALUES (?, ?, ?, ?, ?)",
            (self.clock(), actor, action, target, json.dumps(detail, sort_keys=True, default=str)),
        )

    def audit_entries(
        self,
        *,
        before_id: int = 0,
        limit: int = 100,
        target: str = "",
        actor: str = "",
        action_prefix: str = "",
        since: float = 0,
        until: float = 0,
    ) -> list[AuditEntry]:
        """A page of the audit log, newest first; ``action_prefix`` is e.g. ``"pool."``.

        ``since`` and ``until`` bound the entries' time (``since <= at < until``);
        zero leaves that end open.
        """
        limit = max(1, min(limit, AUDIT_PAGE_MAX))
        clauses: list[str] = []
        args: list[Any] = []
        if before_id:
            clauses.append("id < ?")
            args.append(before_id)
        if target:
            clauses.append("target = ?")
            args.append(target)
        if actor:
            clauses.append("actor = ?")
            args.append(actor)
        if action_prefix:
            clauses.append("substr(action, 1, ?) = ?")
            args.extend((len(action_prefix), action_prefix))
        if since:
            clauses.append("at >= ?")
            args.append(since)
        if until:
            clauses.append("at < ?")
            args.append(until)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = self._all(f"SELECT * FROM audit{where} ORDER BY id DESC LIMIT ?", (*args, limit))
        return [
            AuditEntry(
                r["id"], r["at"], r["actor"], r["action"], r["target"], _loads(r["detail_json"], {})
            )
            for r in rows
        ]

    # -- upkeep ---------------------------------------------------------------------
    def prune(self, batch: int = PRUNE_BATCH_ROWS) -> bool:
        """Drop expired sessions and tokens, old audit rows and finished runner work,
        and the commands of leases that ended :data:`EXEC_RETENTION_SECONDS` ago.

        Deletes at most ``batch`` rows from each table per call and returns
        whether any table had more, so upkeep calls it again (yielding in
        between) until it returns ``False``.
        """
        now = self.clock()
        lease_long_over = (
            "EXISTS (SELECT 1 FROM runner_leases l WHERE l.id = lease_id"
            " AND l.ended_at > 0 AND l.ended_at <= ?)"
        )
        expired: tuple[tuple[str, str, tuple[Any, ...]], ...] = (
            ("web_sessions", "expires_at <= ?", (now,)),
            ("password_links", "expires_at <= ?", (now,)),
            ("registration_tokens", "expires_at <= ?", (now,)),
            ("api_tokens", "expires_at != 0 AND expires_at <= ?", (now,)),
            ("audit", "at <= ?", (now - AUDIT_RETENTION_SECONDS,)),
            (
                "runner_work",
                "state IN ('done', 'failed') AND created_at <= ?",
                (now - 7 * 86400,),
            ),
            ("lease_execs", lease_long_over, (now - EXEC_RETENTION_SECONDS,)),
            # A command a lost runner never reported: its work never finishes.
            (
                "runner_work",
                f"action = 'lease_exec' AND {lease_long_over}",
                (now - EXEC_RETENTION_SECONDS,),
            ),
        )
        more = False
        with self._tx() as db:
            for table, where, args in expired:
                deleted = db.execute(
                    f"DELETE FROM {table} WHERE rowid IN"
                    f" (SELECT rowid FROM {table} WHERE {where} LIMIT ?)",
                    (*args, batch),
                ).rowcount
                more = more or deleted >= batch
        return more


class _Transaction:
    """``with store._tx() as db``: one ``BEGIN IMMEDIATE`` under the store's lock."""

    def __init__(self, store: Store) -> None:
        self._store = store

    def __enter__(self) -> sqlite3.Connection:
        self._store._lock.acquire()
        try:
            self._store._db.execute("BEGIN IMMEDIATE")
        except BaseException:
            self._store._lock.release()
            raise
        return self._store._db

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        try:
            if exc_type is None:
                self._store._db.execute("COMMIT")
            else:
                self._store._db.execute("ROLLBACK")
        finally:
            self._store._lock.release()
