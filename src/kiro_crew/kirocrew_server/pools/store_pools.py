"""Records for runner pools: pools, who may use them, their tokens and leases.

* ``pools``: a named group of runners with its settings (:mod:`.model`).
* ``pool_members``: who may place leases on a pool, as members or groups (the
  share shape); a pool with ``everyone`` set admits every active member.
* ``pool_tokens``: an admin-minted ``enroll`` token (reusable, expiring,
  revocable) that registers runners into one pool, or a ``scale`` token an
  autoscaler reads the pool's demand with. Stored as digests.
* ``runner_leases``: one request for a runner: a ``workspace`` (a chat) or an
  ``aux`` lease (a step an agent borrows a runner for), from
  ``waiting`` to ``ended`` or ``failed``. ``balance`` marks one asked through a
  compute group: it is placed where the most capacity is free
  (``placement.plan_balanced``), then and at every later try by the sweep.
* ``lease_waits``: how long each placed lease waited, for the typical wait a
  picker shows and the metrics export.

Runners gain their pool, their facts, a previous token digest that stays valid
for a short overlap after a rotation, and whether they are draining or
ephemeral. Mixed into :class:`~kiro_crew.kirocrew_server.store.Store`; every method
runs under the store's lock like the rest of it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Iterable, Optional

from kiro_crew.kirocrew_server import ids
from kiro_crew.kirocrew_server.pools import desktop_pool, static_pool
from kiro_crew.kirocrew_server.pools.store_metrics import bump_in, observe_wait_in
from kiro_crew.kirocrew_server.store_runners import TOKEN_UNUSED

if TYPE_CHECKING:
    import sqlite3

    from kiro_crew.kirocrew_server.store import Member, _Transaction

POOLS_SCHEMA = """
CREATE TABLE IF NOT EXISTS pools (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    settings_json TEXT NOT NULL DEFAULT '{}',
    cursor INTEGER NOT NULL DEFAULT -1,
    created_by TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS pool_members (
    pool_id TEXT NOT NULL REFERENCES pools (id) ON DELETE CASCADE,
    grantee_type TEXT NOT NULL,
    grantee TEXT NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (pool_id, grantee_type, grantee)
);
CREATE TABLE IF NOT EXISTS pool_tokens (
    id TEXT PRIMARY KEY,
    pool_id TEXT NOT NULL REFERENCES pools (id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    digest TEXT NOT NULL UNIQUE,
    labels_json TEXT NOT NULL DEFAULT '[]',
    created_by TEXT NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    revoked_at REAL NOT NULL DEFAULT 0,
    last_used_at REAL NOT NULL DEFAULT 0,
    uses INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS pool_tokens_pool ON pool_tokens (pool_id, kind);
CREATE TABLE IF NOT EXISTS runner_leases (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    pool_id TEXT NOT NULL DEFAULT '',
    pools_json TEXT NOT NULL DEFAULT '[]',
    requires_json TEXT NOT NULL DEFAULT '{}',
    class_key TEXT NOT NULL DEFAULT 'any',
    parent_id TEXT NOT NULL DEFAULT '',
    label TEXT NOT NULL DEFAULT '',
    runner_id TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    hold_minutes INTEGER NOT NULL DEFAULT 0,
    hold_until REAL NOT NULL DEFAULT 0,
    idle_minutes INTEGER NOT NULL DEFAULT 0,
    exec_digest TEXT NOT NULL DEFAULT '',
    requested_at REAL NOT NULL,
    started_at REAL NOT NULL DEFAULT 0,
    last_active_at REAL NOT NULL DEFAULT 0,
    ended_at REAL NOT NULL DEFAULT 0,
    end_reason TEXT NOT NULL DEFAULT '',
    snapshot_id TEXT NOT NULL DEFAULT '',
    parked_until REAL NOT NULL DEFAULT 0,
    balance INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS runner_leases_state ON runner_leases (state, pool_id);
CREATE INDEX IF NOT EXISTS runner_leases_owner ON runner_leases (owner_id, state);
CREATE INDEX IF NOT EXISTS runner_leases_runner ON runner_leases (runner_id, state);
CREATE INDEX IF NOT EXISTS runner_leases_parent ON runner_leases (parent_id);
CREATE TABLE IF NOT EXISTS lease_waits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pool_id TEXT NOT NULL,
    class_key TEXT NOT NULL,
    kind TEXT NOT NULL,
    waited REAL NOT NULL,
    at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS lease_waits_at ON lease_waits (pool_id, at);
CREATE TABLE IF NOT EXISTS lease_snapshots (
    id TEXT PRIMARY KEY,
    lease_id TEXT NOT NULL,
    state TEXT NOT NULL,
    key_sealed TEXT NOT NULL,
    size INTEGER NOT NULL DEFAULT 0,
    sha256 TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    ready_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS lease_snapshots_lease ON lease_snapshots (lease_id);
CREATE TABLE IF NOT EXISTS lease_execs (
    id TEXT PRIMARY KEY,
    lease_id TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    command TEXT NOT NULL,
    timeout REAL NOT NULL,
    work_id INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL,
    exit_code INTEGER,
    output TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    finished_at REAL NOT NULL DEFAULT 0,
    upload_id TEXT NOT NULL DEFAULT '',
    collect TEXT NOT NULL DEFAULT '',
    collected_bytes INTEGER NOT NULL DEFAULT -1
);
CREATE INDEX IF NOT EXISTS lease_execs_lease ON lease_execs (lease_id, created_at);
"""
TOKEN_ENROLL = "enroll"
TOKEN_SCALE = "scale"
TOKEN_KINDS = (TOKEN_ENROLL, TOKEN_SCALE)
#: Live tokens one pool may hold of each kind.
MAX_POOL_TOKENS = 16

LEASE_WORKSPACE = "workspace"
LEASE_AUX = "aux"
LEASE_KINDS = (LEASE_WORKSPACE, LEASE_AUX)

LEASE_WAITING = "waiting"
LEASE_STARTING = "starting"
LEASE_ACTIVE = "active"
LEASE_HELD = "held"
#: Its runner is packing the workspace into a snapshot.
LEASE_SAVING = "saving"
#: On no runner: only its snapshot, restored when it resumes.
LEASE_PARKED = "parked"
LEASE_ENDED = "ended"
LEASE_FAILED = "failed"
LEASE_STATES = (
    LEASE_WAITING,
    LEASE_STARTING,
    LEASE_ACTIVE,
    LEASE_HELD,
    LEASE_SAVING,
    LEASE_PARKED,
    LEASE_ENDED,
    LEASE_FAILED,
)
#: States not over yet: waiting for, on, or parked off a runner.
LEASE_LIVE = (
    LEASE_WAITING,
    LEASE_STARTING,
    LEASE_ACTIVE,
    LEASE_HELD,
    LEASE_SAVING,
    LEASE_PARKED,
)
#: States placed on a runner.
LEASE_PLACED = (LEASE_STARTING, LEASE_ACTIVE, LEASE_HELD, LEASE_SAVING)

_LEASE_FIELDS = {
    "pool_id",
    "runner_id",
    "state",
    "detail",
    "hold_minutes",
    "hold_until",
    "idle_minutes",
    "exec_digest",
    "started_at",
    "last_active_at",
    "ended_at",
    "end_reason",
    "label",
    "snapshot_id",
    "parked_until",
    "requested_at",
}
#: Waits kept for the typical-wait figure and the metrics: a day of them.
WAIT_KEEP_SECONDS = 86400.0


def _loads(text: str, default: Any) -> Any:
    from kiro_crew.kirocrew_server.store import _loads as loads

    return loads(text, default)


@dataclass(frozen=True)
class Pool:
    id: str
    name: str
    settings: dict[str, Any] = field(compare=False)
    cursor: int
    created_by: str
    created_at: float
    updated_at: float


@dataclass(frozen=True)
class PoolMember:
    grantee_type: str
    grantee: str
    created_at: float


@dataclass(frozen=True)
class PoolToken:
    id: str
    pool_id: str
    kind: str
    name: str
    labels: tuple[str, ...]
    created_by: str
    created_at: float
    expires_at: float
    revoked_at: float
    last_used_at: float
    uses: int

    def live(self, now: float) -> bool:
        return not self.revoked_at and self.expires_at > now

    def to_public(self, now: float) -> dict[str, Any]:
        return {
            "id": self.id,
            "pool_id": self.pool_id,
            "kind": self.kind,
            "name": self.name,
            "labels": list(self.labels),
            "created_by": self.created_by,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "revoked_at": self.revoked_at or None,
            "last_used_at": self.last_used_at or None,
            "uses": self.uses,
            "live": self.live(now),
        }


@dataclass(frozen=True)
class RunnerLease:
    id: str
    kind: str
    owner_id: str
    pool_id: str
    pools: tuple[str, ...]
    requires: dict[str, Any] = field(compare=False)
    class_key: str = "any"
    parent_id: str = ""
    label: str = ""
    runner_id: str = ""
    state: str = LEASE_WAITING
    detail: str = ""
    hold_minutes: int = 0
    hold_until: float = 0
    idle_minutes: int = 0
    exec_digest: str = field(default="", repr=False)
    requested_at: float = 0
    started_at: float = 0
    last_active_at: float = 0
    ended_at: float = 0
    end_reason: str = ""
    snapshot_id: str = ""
    #: While ``parked``, when its snapshot is deleted and the lease ends.
    parked_until: float = 0
    #: Asked through a compute group: placed where the most capacity is free.
    balance: bool = False

    @property
    def live(self) -> bool:
        return self.state in LEASE_LIVE

    @property
    def needs_secret(self) -> bool:
        """Handed out with a secret, which working in it takes (``lease_access``)."""
        return bool(self.exec_digest)

    def to_public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "needs_secret": self.needs_secret,
            "owner_id": self.owner_id,
            "pool_id": self.pool_id or None,
            "pools": list(self.pools),
            "requires": self.requires,
            "parent_id": self.parent_id or None,
            "label": self.label,
            "runner_id": self.runner_id or None,
            "state": self.state,
            "detail": self.detail,
            "hold_minutes": self.hold_minutes,
            "hold_until": self.hold_until or None,
            "idle_minutes": self.idle_minutes,
            "requested_at": self.requested_at,
            "started_at": self.started_at or None,
            "last_active_at": self.last_active_at or None,
            "ended_at": self.ended_at or None,
            "end_reason": self.end_reason or None,
            "has_snapshot": bool(self.snapshot_id),
            "parked_until": self.parked_until or None,
        }


def _pool(row: sqlite3.Row) -> Pool:
    return Pool(
        id=row["id"],
        name=row["name"],
        settings=_loads(row["settings_json"], {}),
        cursor=row["cursor"],
        created_by=row["created_by"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _token(row: sqlite3.Row) -> PoolToken:
    return PoolToken(
        id=row["id"],
        pool_id=row["pool_id"],
        kind=row["kind"],
        name=row["name"],
        labels=tuple(str(x) for x in _loads(row["labels_json"], [])),
        created_by=row["created_by"],
        created_at=row["created_at"],
        expires_at=row["expires_at"],
        revoked_at=row["revoked_at"],
        last_used_at=row["last_used_at"],
        uses=row["uses"],
    )


def _lease(row: sqlite3.Row) -> RunnerLease:
    return RunnerLease(
        id=row["id"],
        kind=row["kind"],
        owner_id=row["owner_id"],
        pool_id=row["pool_id"],
        pools=tuple(str(x) for x in _loads(row["pools_json"], [])),
        requires=_loads(row["requires_json"], {}),
        class_key=row["class_key"],
        parent_id=row["parent_id"],
        label=row["label"],
        runner_id=row["runner_id"],
        state=row["state"],
        detail=row["detail"],
        hold_minutes=row["hold_minutes"],
        hold_until=row["hold_until"],
        idle_minutes=row["idle_minutes"],
        exec_digest=row["exec_digest"],
        requested_at=row["requested_at"],
        started_at=row["started_at"],
        last_active_at=row["last_active_at"],
        ended_at=row["ended_at"],
        end_reason=row["end_reason"],
        snapshot_id=row["snapshot_id"],
        parked_until=row["parked_until"],
        balance=bool(row["balance"]),
    )


class PoolRecords:
    if TYPE_CHECKING:
        clock: Callable[[], float]

        def _tx(self) -> _Transaction: ...

        def _run(self, sql: str, args: tuple[Any, ...] = ()) -> int: ...

        def _one(self, sql: str, args: tuple[Any, ...] = ()) -> Optional[sqlite3.Row]: ...

        def _all(self, sql: str, args: tuple[Any, ...] = ()) -> list[sqlite3.Row]: ...

    # -- pools ---------------------------------------------------------------------------
    def create_pool(self, name: str, settings: dict[str, Any], created_by: str) -> Pool:
        from kiro_crew.kirocrew_server.store import StoreError

        pool_id = ids.new_pool_id()
        now = self.clock()
        with self._tx() as db:
            if db.execute("SELECT 1 FROM pools WHERE name = ?", (name,)).fetchone():
                raise StoreError("name_taken", f"A pool named {name} already exists.")
            db.execute(
                "INSERT INTO pools (id, name, settings_json, created_by, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (pool_id, name, json.dumps(settings, sort_keys=True), created_by, now, now),
            )
            row = db.execute("SELECT * FROM pools WHERE id = ?", (pool_id,)).fetchone()
        return _pool(row)

    def pool(self, pool_id: str) -> Optional[Pool]:
        row = self._one("SELECT * FROM pools WHERE id = ?", (pool_id,))
        return _pool(row) if row else None

    def pools(self) -> list[Pool]:
        return [_pool(r) for r in self._all("SELECT * FROM pools ORDER BY name, id")]

    def update_pool(
        self,
        pool_id: str,
        *,
        name: Optional[str] = None,
        settings: Optional[dict[str, Any]] = None,
    ) -> Optional[Pool]:
        from kiro_crew.kirocrew_server.store import StoreError

        with self._tx() as db:
            if name is not None:
                taken = db.execute(
                    "SELECT 1 FROM pools WHERE name = ? AND id != ?", (name, pool_id)
                ).fetchone()
                if taken:
                    raise StoreError("name_taken", f"A pool named {name} already exists.")
                db.execute("UPDATE pools SET name = ? WHERE id = ?", (name, pool_id))
            if settings is not None:
                db.execute(
                    "UPDATE pools SET settings_json = ? WHERE id = ?",
                    (json.dumps(settings, sort_keys=True), pool_id),
                )
            db.execute("UPDATE pools SET updated_at = ? WHERE id = ?", (self.clock(), pool_id))
            row = db.execute("SELECT * FROM pools WHERE id = ?", (pool_id,)).fetchone()
        return _pool(row) if row else None

    def set_pool_cursor(self, pool_id: str, cursor: int) -> None:
        self._run("UPDATE pools SET cursor = ? WHERE id = ?", (cursor, pool_id))

    def static_pool_id(self) -> Optional[str]:
        """The static runners' pool (:mod:`.static_pool`), or None before it is made."""
        with self._tx() as db:
            return static_pool.static_pool_id(db)

    def ensure_static_pool(self) -> str:
        """Make the static runners' pool when missing and adopt the runners in none."""
        with self._tx() as db:
            return static_pool.ensure_static_pool(db, self.clock())

    def desktop_pool_id(self) -> Optional[str]:
        """The desktops' pool (:mod:`.desktop_pool`), or None before it is made."""
        with self._tx() as db:
            return desktop_pool.desktop_pool_id(db)

    def delete_pool(self, pool_id: str) -> bool:
        """Remove an empty pool; :class:`StoreError` while it has runners or live leases."""
        from kiro_crew.kirocrew_server.store import StoreError

        live = ",".join("?" * len(LEASE_LIVE))
        with self._tx() as db:
            if static_pool.static_pool_id(db) == pool_id:
                raise StoreError(
                    "static_pool",
                    "This is the pool every hand-registered runner serves; it cannot be removed.",
                )
            if desktop_pool.desktop_pool_id(db) == pool_id:
                raise StoreError(
                    "desktop_pool",
                    "This is the pool members' own desktops serve; it cannot be removed."
                    " Narrow who may use it instead.",
                )
            runners = db.execute(
                "SELECT COUNT(*) AS n FROM runners WHERE pool_id = ?", (pool_id,)
            ).fetchone()["n"]
            leases = db.execute(
                f"SELECT COUNT(*) AS n FROM runner_leases WHERE state IN ({live})"
                " AND (pool_id = ? OR (pool_id = '' AND EXISTS (SELECT 1 FROM"
                " json_each(pools_json) WHERE value = ?)))",
                (*LEASE_LIVE, pool_id, pool_id),
            ).fetchone()["n"]
            if runners or leases:
                raise StoreError(
                    "pool_in_use",
                    f"This pool still has {runners} runner(s) and {leases} lease(s)."
                    " Remove its runners and end its leases first.",
                )
            return db.execute("DELETE FROM pools WHERE id = ?", (pool_id,)).rowcount > 0

    # -- members -------------------------------------------------------------------------
    def pool_members(self, pool_id: str) -> list[PoolMember]:
        return [
            PoolMember(r["grantee_type"], r["grantee"], r["created_at"])
            for r in self._all(
                "SELECT * FROM pool_members WHERE pool_id = ? ORDER BY grantee_type, grantee",
                (pool_id,),
            )
        ]

    def set_pool_members(self, pool_id: str, members: Iterable[tuple[str, str]]) -> None:
        """Replace who may use the pool with ``members`` (``(type, grantee)`` pairs)."""
        now = self.clock()
        wanted = sorted(set(members))
        with self._tx() as db:
            db.execute("DELETE FROM pool_members WHERE pool_id = ?", (pool_id,))
            db.executemany(
                "INSERT INTO pool_members (pool_id, grantee_type, grantee, created_at)"
                " VALUES (?, ?, ?, ?)",
                [(pool_id, kind, grantee, now) for kind, grantee in wanted],
            )

    def pool_ids_for(self, member: Member) -> set[str]:
        """The pools ``member`` is named in, directly or through a group."""
        from kiro_crew.kirocrew_server.store import GRANTEE_GROUP, GRANTEE_MEMBER

        groups = list(member.group_keys)
        marks = ",".join("?" * len(groups))
        group_clause = f" OR (grantee_type = ? AND grantee IN ({marks}))" if groups else ""
        args: tuple[Any, ...] = (GRANTEE_MEMBER, member.id)
        if groups:
            args += (GRANTEE_GROUP, *groups)
        rows = self._all(
            "SELECT DISTINCT pool_id FROM pool_members WHERE (grantee_type = ? AND grantee = ?)"
            + group_clause,
            args,
        )
        return {str(r["pool_id"]) for r in rows}

    # -- tokens --------------------------------------------------------------------------
    def create_pool_token(
        self,
        pool_id: str,
        kind: str,
        *,
        name: str,
        labels: tuple[str, ...],
        ttl: float,
        created_by: str,
    ) -> tuple[PoolToken, str]:
        """Mint an enroll or scale token for the pool; the secret is shown once."""
        from kiro_crew.kirocrew_server.store import StoreError

        prefix = (
            ids.POOL_ENROLL_TOKEN_PREFIX if kind == TOKEN_ENROLL else ids.POOL_SCALE_TOKEN_PREFIX
        )
        secret = ids.new_secret(prefix)
        token_id = ids.new_token_id()
        now = self.clock()
        with self._tx() as db:
            live = db.execute(
                "SELECT COUNT(*) AS n FROM pool_tokens WHERE pool_id = ? AND kind = ?"
                " AND revoked_at = 0 AND expires_at > ?",
                (pool_id, kind, now),
            ).fetchone()["n"]
            if live >= MAX_POOL_TOKENS:
                raise StoreError(
                    "too_many_tokens",
                    f"A pool holds at most {MAX_POOL_TOKENS} live {kind} tokens. Revoke one first.",
                )
            db.execute(
                "INSERT INTO pool_tokens (id, pool_id, kind, name, digest, labels_json,"
                " created_by, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    token_id,
                    pool_id,
                    kind,
                    name,
                    ids.secret_digest(secret),
                    json.dumps(sorted(set(labels))),
                    created_by,
                    now,
                    now + ttl,
                ),
            )
            row = db.execute("SELECT * FROM pool_tokens WHERE id = ?", (token_id,)).fetchone()
        return _token(row), secret

    def pool_tokens(self, pool_id: str) -> list[PoolToken]:
        return [
            _token(r)
            for r in self._all(
                "SELECT * FROM pool_tokens WHERE pool_id = ? ORDER BY created_at DESC, id",
                (pool_id,),
            )
        ]

    def pool_token(self, token_id: str) -> Optional[PoolToken]:
        row = self._one("SELECT * FROM pool_tokens WHERE id = ?", (token_id,))
        return _token(row) if row else None

    def use_pool_token(self, secret: str, kind: str) -> Optional[PoolToken]:
        """The live token of ``kind`` whose secret is ``secret``, counting the use."""
        now = self.clock()
        digest = ids.secret_digest(secret)
        with self._tx() as db:
            row = db.execute(
                "SELECT * FROM pool_tokens WHERE digest = ? AND kind = ? AND revoked_at = 0"
                " AND expires_at > ?",
                (digest, kind, now),
            ).fetchone()
            if row is None:
                return None
            db.execute(
                "UPDATE pool_tokens SET uses = uses + 1, last_used_at = ? WHERE id = ?",
                (now, row["id"]),
            )
            row = db.execute("SELECT * FROM pool_tokens WHERE id = ?", (row["id"],)).fetchone()
        return _token(row)

    def revoke_pool_token(self, token_id: str, *, runners: bool = False) -> int:
        """Revoke a token; with ``runners``, also every runner it enrolled. Runners cut off."""
        now = self.clock()
        with self._tx() as db:
            found = db.execute(
                "UPDATE pool_tokens SET revoked_at = ? WHERE id = ? AND revoked_at = 0",
                (now, token_id),
            ).rowcount
            cut = 0
            if runners:
                cut = db.execute(
                    "UPDATE runners SET status = 'revoked', prev_digest = '', prev_until = 0"
                    " WHERE token_id = ? AND status = 'active'",
                    (token_id,),
                ).rowcount
        return cut if runners else found

    # -- runners -------------------------------------------------------------------------
    def enroll_runner(
        self,
        token: PoolToken,
        *,
        name: str,
        labels: tuple[str, ...],
        capacity: int,
        facts: dict[str, Any],
        info: dict[str, Any],
        ephemeral: bool,
    ) -> tuple[str, str]:
        """Register a runner into the token's pool; its id and its own token, shown once.

        Every label it names must be one the token grants, as with a one-time
        registration token, since a label narrows whose leases it is sent.
        """
        from kiro_crew.kirocrew_server.store import StoreError

        extra = set(labels) - set(token.labels)
        if extra:
            raise StoreError(
                "labels_not_allowed",
                "the enrollment token does not grant the labels " + ", ".join(sorted(extra)),
            )
        secret = ids.new_secret(ids.RUNNER_TOKEN_PREFIX)
        runner_id = ids.new_runner_id()
        now = self.clock()
        self._run(
            "INSERT INTO runners (id, name, labels_json, digest, capacity, info_json,"
            " created_at, last_seen_at, pool_id, facts_json, token_id, ephemeral, rotated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                runner_id,
                name,
                json.dumps(sorted(set(labels) or set(token.labels))),
                ids.secret_digest(secret),
                1 if ephemeral else capacity,
                json.dumps(info, sort_keys=True),
                now,
                now,
                token.pool_id,
                json.dumps(facts, sort_keys=True),
                token.id,
                1 if ephemeral else 0,
                now,
            ),
        )
        return runner_id, secret

    def rotate_runner_token(self, runner_id: str) -> str:
        """A new token for the runner.

        The one it uses now keeps working until the new one is first used
        (``runner_for_token``): the answer that carries it may never arrive, and a
        runner left without a token would lose its leases. One never used is replaced.
        """
        secret = ids.new_secret(ids.RUNNER_TOKEN_PREFIX)
        now = self.clock()
        with self._tx() as db:
            db.execute(
                "UPDATE runners SET prev_digest = CASE WHEN prev_until = ? THEN prev_digest"
                " ELSE digest END, prev_until = ?, digest = ?, rotated_at = ? WHERE id = ?",
                (TOKEN_UNUSED, TOKEN_UNUSED, ids.secret_digest(secret), now, runner_id),
            )
            row = db.execute("SELECT pool_id FROM runners WHERE id = ?", (runner_id,)).fetchone()
            bump_in(db, "pcs_runner_token_rotations_total", str(row["pool_id"]) if row else "")
        return secret

    def set_runner_facts(self, runner_id: str, facts: dict[str, Any]) -> None:
        self._run(
            "UPDATE runners SET facts_json = ? WHERE id = ?",
            (json.dumps(facts, sort_keys=True), runner_id),
        )

    def set_runner_draining(self, runner_id: str, draining: bool) -> bool:
        return (
            self._run(
                "UPDATE runners SET draining = ? WHERE id = ?", (1 if draining else 0, runner_id)
            )
            > 0
        )

    # -- leases --------------------------------------------------------------------------
    def create_lease(
        self,
        *,
        kind: str,
        owner_id: str,
        pools: tuple[str, ...],
        requires: dict[str, Any],
        class_key: str,
        parent_id: str = "",
        label: str = "",
        hold_minutes: int = 0,
        idle_minutes: int = 0,
        exec_secret: str = "",
        balance: bool = False,
    ) -> RunnerLease:
        lease_id = ids.new_lease_id()
        now = self.clock()
        self._run(
            "INSERT INTO runner_leases (id, kind, owner_id, pools_json, requires_json, class_key,"
            " parent_id, label, state, hold_minutes, idle_minutes, exec_digest,"
            " requested_at, last_active_at, balance)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                lease_id,
                kind,
                owner_id,
                json.dumps(list(pools)),
                json.dumps(requires, sort_keys=True),
                class_key,
                parent_id,
                label,
                LEASE_WAITING,
                hold_minutes,
                idle_minutes,
                ids.secret_digest(exec_secret) if exec_secret else "",
                now,
                now,
                int(balance),
            ),
        )
        created = self.runner_lease(lease_id)
        assert created is not None
        return created

    def runner_lease(self, lease_id: str) -> Optional[RunnerLease]:
        row = self._one("SELECT * FROM runner_leases WHERE id = ?", (lease_id,))
        return _lease(row) if row else None

    def runner_leases(
        self,
        *,
        owner_id: Optional[str] = None,
        pool_id: Optional[str] = None,
        runner_id: Optional[str] = None,
        parent_id: Optional[str] = None,
        states: Iterable[str] = LEASE_LIVE,
        limit: int = 500,
    ) -> list[RunnerLease]:
        wanted = tuple(states)
        where = [f"state IN ({','.join('?' * len(wanted))})"]
        args: list[Any] = list(wanted)
        for column, value in (
            ("owner_id", owner_id),
            ("pool_id", pool_id),
            ("runner_id", runner_id),
            ("parent_id", parent_id),
        ):
            if value is not None:
                where.append(f"{column} = ?")
                args.append(value)
        rows = self._all(
            "SELECT * FROM runner_leases WHERE "
            + " AND ".join(where)
            + " ORDER BY requested_at, id LIMIT ?",
            (*args, limit),
        )
        return [_lease(r) for r in rows]

    def update_lease(
        self, lease_id: str, *, expect: Iterable[str] = (), **fields: Any
    ) -> Optional[RunnerLease]:
        """Set ``fields``; with ``expect``, only while the lease is in one of those states.

        ``None`` when the lease is gone or has left the expected states, so two
        writers racing on one lease cannot both move it.
        """
        bad = set(fields) - _LEASE_FIELDS
        if bad:
            raise ValueError(f"not a lease field: {', '.join(sorted(bad))}")
        expected = tuple(expect)
        sets = ", ".join(f"{k} = ?" for k in fields)
        guard = f" AND state IN ({','.join('?' * len(expected))})" if expected else ""
        changed = self._run(
            f"UPDATE runner_leases SET {sets} WHERE id = ?{guard}",
            (*fields.values(), lease_id, *expected),
        )
        return self.runner_lease(lease_id) if changed else None

    def give_back_lease_time(self, db: sqlite3.Connection, seconds: float) -> None:
        """Move every live lease's clocks on by ``seconds`` no server ran, in ``db``'s
        transaction: the end of a hold, of a parked lease, and the idle limit's start."""
        db.execute(
            "UPDATE runner_leases SET"
            " hold_until = CASE WHEN hold_until > 0 THEN hold_until + ? ELSE 0 END,"
            " parked_until = CASE WHEN parked_until > 0 THEN parked_until + ? ELSE 0 END,"
            " last_active_at = MIN(last_active_at + ?, MAX(last_active_at, ?))"
            f" WHERE state IN ({', '.join('?' * len(LEASE_LIVE))})",
            (seconds, seconds, seconds, self.clock(), *LEASE_LIVE),
        )

    def lease_counts(self) -> dict[str, dict[str, int]]:
        """Live leases by pool and state; a waiting lease counts under each pool it asked."""
        out: dict[str, dict[str, int]] = {}
        placed = ",".join("?" * len(LEASE_PLACED))
        for row in self._all(
            f"SELECT pool_id, state, COUNT(*) AS n FROM runner_leases WHERE state IN ({placed})"
            " GROUP BY pool_id, state",
            LEASE_PLACED,
        ):
            out.setdefault(str(row["pool_id"]), {})[str(row["state"])] = int(row["n"])
        for row in self._all(
            "SELECT j.value AS pool_id, COUNT(*) AS n FROM runner_leases l,"
            " json_each(l.pools_json) j WHERE l.state = ? GROUP BY j.value",
            (LEASE_WAITING,),
        ):
            out.setdefault(str(row["pool_id"]), {})[LEASE_WAITING] = int(row["n"])
        return out

    def waiting_on(self, pool_ids: Iterable[str]) -> int:
        """Leases waiting for a runner of any of ``pool_ids``, each counted once."""
        wanted = sorted(set(pool_ids))
        if not wanted:
            return 0
        marks = ",".join("?" * len(wanted))
        row = self._one(
            "SELECT COUNT(DISTINCT l.id) AS n FROM runner_leases l, json_each(l.pools_json) j"
            f" WHERE l.state = ? AND j.value IN ({marks})",
            (LEASE_WAITING, *wanted),
        )
        return int(row["n"]) if row else 0

    def runner_lease_load(self) -> dict[str, int]:
        """Leases each runner holds now (placed and not ended)."""
        placed = ",".join("?" * len(LEASE_PLACED))
        rows = self._all(
            f"SELECT runner_id, COUNT(*) AS n FROM runner_leases WHERE state IN ({placed})"
            " AND runner_id != '' GROUP BY runner_id",
            LEASE_PLACED,
        )
        return {str(r["runner_id"]): int(r["n"]) for r in rows}

    def person_lease_load(self, owner_id: str) -> dict[str, dict[str, int]]:
        """The owner's placed leases by pool and kind, and their holds."""
        out: dict[str, dict[str, int]] = {}
        placed = ",".join("?" * len(LEASE_PLACED))
        for row in self._all(
            f"SELECT pool_id, kind, state, COUNT(*) AS n FROM runner_leases WHERE owner_id = ?"
            f" AND state IN ({placed}) GROUP BY pool_id, kind, state",
            (owner_id, *LEASE_PLACED),
        ):
            slot = out.setdefault(str(row["pool_id"]), {})
            slot[str(row["kind"])] = slot.get(str(row["kind"]), 0) + int(row["n"])
            slot["all"] = slot.get("all", 0) + int(row["n"])
            if row["state"] == LEASE_HELD:
                slot["held"] = slot.get("held", 0) + int(row["n"])
        return out

    def record_wait(self, pool_id: str, class_key: str, kind: str, waited: float) -> None:
        now = self.clock()
        with self._tx() as db:
            db.execute(
                "INSERT INTO lease_waits (pool_id, class_key, kind, waited, at)"
                " VALUES (?, ?, ?, ?, ?)",
                (pool_id, class_key, kind, max(0.0, waited), now),
            )
            db.execute("DELETE FROM lease_waits WHERE at < ?", (now - WAIT_KEEP_SECONDS,))
            observe_wait_in(db, pool_id, max(0.0, waited))

    def waits_since(self, since: float) -> list[tuple[str, str, str, float]]:
        return [
            (str(r["pool_id"]), str(r["class_key"]), str(r["kind"]), float(r["waited"]))
            for r in self._all(
                "SELECT pool_id, class_key, kind, waited FROM lease_waits WHERE at >= ?"
                " ORDER BY id",
                (since,),
            )
        ]
