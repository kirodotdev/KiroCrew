"""Records for registered runners and the work the server queues for them.

* ``registration_tokens``: one-time tokens an admin mints; a runner spends one to
  register and gets its own runner token, kept only as a digest.
* ``runners``: each registered runner, its labels, capacity and last report, and
  the settings an admin gave it (``settings_json``: the isolations it is offered
  for; :mod:`~kiro_crew.kirocrew_server.pools.runner_settings` reads them).
* A *desktop runner* (``owner_id`` set) is a member's own connected desktop
  client offering to run that member's work: it serves the desktops' pool
  (:mod:`~kiro_crew.kirocrew_server.pools.desktop_pool`) and only its member's
  leases.
* ``runner_work``: a lease's work queued for a runner (``lease_start``,
  ``lease_exec``, ...), claimed by its poll and settled by its report.

Mixed into :class:`~kiro_crew.kirocrew_server.store.Store`; every method runs under
the store's lock like the rest of it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Iterable, Optional

from kiro_crew.kirocrew_server import ids
from kiro_crew.kirocrew_server.pools import desktop_pool, static_pool

if TYPE_CHECKING:
    import sqlite3

    from kiro_crew.kirocrew_server.store import _Transaction

#: ``owner_id`` is the member a desktop runner belongs to (``''`` for every other
#: runner); ``retiring`` marks one that takes no new lease and is told to exit
#: (``cleanup.retire_runners``): once idle its token stops working.
RUNNERS_SCHEMA = """
CREATE TABLE IF NOT EXISTS runners (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    labels_json TEXT NOT NULL DEFAULT '[]',
    digest TEXT NOT NULL UNIQUE,
    capacity INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'active',
    info_json TEXT NOT NULL DEFAULT '{}',
    settings_json TEXT NOT NULL DEFAULT '{}',
    facts_json TEXT NOT NULL DEFAULT '{}',
    pool_id TEXT NOT NULL DEFAULT '',
    owner_id TEXT NOT NULL DEFAULT '',
    token_id TEXT NOT NULL DEFAULT '',
    prev_digest TEXT NOT NULL DEFAULT '',
    prev_until REAL NOT NULL DEFAULT 0,
    rotated_at REAL NOT NULL DEFAULT 0,
    draining INTEGER NOT NULL DEFAULT 0,
    ephemeral INTEGER NOT NULL DEFAULT 0,
    retiring INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    last_seen_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS runners_pool ON runners (pool_id);
CREATE INDEX IF NOT EXISTS runners_prev_digest ON runners (prev_digest);
CREATE TABLE IF NOT EXISTS registration_tokens (
    digest TEXT PRIMARY KEY,
    created_by TEXT NOT NULL,
    labels_json TEXT NOT NULL DEFAULT '[]',
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    used_at REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS runner_work (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    runner_id TEXT NOT NULL REFERENCES runners (id) ON DELETE CASCADE,
    lease_id TEXT NOT NULL,
    action TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    state TEXT NOT NULL DEFAULT 'queued',
    created_at REAL NOT NULL,
    claimed_at REAL NOT NULL DEFAULT 0,
    claims INTEGER NOT NULL DEFAULT 0,
    result_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS runner_work_queue ON runner_work (runner_id, state);
CREATE INDEX IF NOT EXISTS runner_work_lease ON runner_work (lease_id, id);
"""
#: The status of a runner retired once idle: its token refused, its row kept
#: a while so the scaler can end the machine it ran on.
STATUS_RETIRED = "retired"
_LOST_DETAIL = "the runner took this work and never reported back"


def _loads(text: str, default: Any) -> Any:
    from kiro_crew.kirocrew_server.store import _loads as loads

    return loads(text, default)


#: How long a rotated-out runner token works once the new one was used, and what stands
#: for its end (``prev_until``) while the new one was not.
TOKEN_OVERLAP_SECONDS = 60.0
TOKEN_UNUSED = -1.0


@dataclass(frozen=True)
class Runner:
    id: str
    name: str
    labels: tuple[str, ...]
    capacity: int
    status: str
    info: dict[str, Any] = field(compare=False)
    created_at: float
    last_seen_at: float
    #: The pool it enrolled into (``""`` for a runner registered with a one-time
    #: token, outside any pool), what it reports it is, and the enrollment token.
    pool_id: str = ""
    facts: dict[str, Any] = field(default_factory=dict, compare=False)
    token_id: str = ""
    #: Takes no new lease; its live ones finish (a scale-in or a SIGTERM).
    draining: bool = False
    #: Holds one lease, keeps its token in memory and exits when it ends.
    ephemeral: bool = False
    rotated_at: float = 0
    #: What an admin set on this runner (``runner_settings``); never what it reports.
    settings: dict[str, Any] = field(default_factory=dict, compare=False)
    #: The member whose own desktop this is; it takes only their leases.
    owner_id: str = ""
    #: Told to exit once idle, after a lease ended in a pool that retires runners.
    retiring: bool = False
    #: Its token was rotated and it has not used the new one.
    token_unused: bool = False

    @property
    def desktop(self) -> bool:
        return bool(self.owner_id)

    def to_public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "labels": list(self.labels),
            "capacity": self.capacity,
            "status": self.status,
            "info": self.info,
            "created_at": self.created_at,
            "last_seen_at": self.last_seen_at or None,
            "pool_id": self.pool_id or None,
            "facts": self.facts,
            "draining": self.draining,
            "ephemeral": self.ephemeral,
            "rotated_at": self.rotated_at or None,
            "settings": self.settings,
            "owner_id": self.owner_id or None,
            "retiring": self.retiring,
        }


@dataclass(frozen=True)
class RunnerWork:
    id: int
    runner_id: str
    lease_id: str
    action: str
    payload: dict[str, Any] = field(compare=False)
    state: str
    created_at: float
    claimed_at: float
    result: dict[str, Any] = field(compare=False)
    #: How many polls this item was handed to.
    claims: int = 0


def _runner(row: sqlite3.Row) -> Runner:
    return Runner(
        id=row["id"],
        name=row["name"],
        labels=tuple(str(x) for x in _loads(row["labels_json"], [])),
        capacity=row["capacity"],
        status=row["status"],
        info=_loads(row["info_json"], {}),
        created_at=row["created_at"],
        last_seen_at=row["last_seen_at"],
        pool_id=row["pool_id"],
        facts=_loads(row["facts_json"], {}),
        token_id=row["token_id"],
        draining=bool(row["draining"]),
        ephemeral=bool(row["ephemeral"]),
        rotated_at=row["rotated_at"],
        settings=_loads(row["settings_json"], {}),
        owner_id=row["owner_id"],
        retiring=bool(row["retiring"]),
        token_unused=row["prev_until"] == TOKEN_UNUSED,
    )


def _work(row: sqlite3.Row) -> RunnerWork:
    return RunnerWork(
        id=row["id"],
        runner_id=row["runner_id"],
        lease_id=row["lease_id"],
        action=row["action"],
        payload=_loads(row["payload_json"], {}),
        state=row["state"],
        created_at=row["created_at"],
        claimed_at=row["claimed_at"],
        result=_loads(row["result_json"], {}),
        claims=row["claims"],
    )


class RunnerRecords:
    if TYPE_CHECKING:
        clock: Callable[[], float]

        def _tx(self) -> _Transaction: ...

        def _run(self, sql: str, args: tuple[Any, ...] = ()) -> int: ...

        def _one(self, sql: str, args: tuple[Any, ...] = ()) -> Optional[sqlite3.Row]: ...

        def _all(self, sql: str, args: tuple[Any, ...] = ()) -> list[sqlite3.Row]: ...

    def create_registration_token(
        self, created_by: str, labels: tuple[str, ...], ttl: float
    ) -> str:
        token = ids.new_secret(ids.REGISTRATION_TOKEN_PREFIX)
        now = self.clock()
        self._run(
            "INSERT INTO registration_tokens (digest, created_by, labels_json, created_at,"
            " expires_at) VALUES (?, ?, ?, ?, ?)",
            (ids.secret_digest(token), created_by, json.dumps(list(labels)), now, now + ttl),
        )
        return token

    def register_runner(
        self,
        registration_token: str,
        *,
        name: str,
        labels: tuple[str, ...],
        capacity: int,
        info: dict[str, Any],
    ) -> tuple[Runner, str]:
        """Spend a registration token on a new runner; its own token, shown once.

        The runner holds ``labels`` when it names some, else the token's; every
        label it names must be one the token grants.
        """
        from kiro_crew.kirocrew_server.store import StoreError

        digest = ids.secret_digest(registration_token)
        now = self.clock()
        secret = ids.new_secret(ids.RUNNER_TOKEN_PREFIX)
        runner_id = ids.new_runner_id()
        with self._tx() as db:
            row = db.execute(
                "SELECT * FROM registration_tokens WHERE digest = ? AND used_at = 0"
                " AND expires_at > ?",
                (digest, now),
            ).fetchone()
            if row is None:
                raise StoreError("registration_refused", "the registration token is not valid")
            # The token's labels are what an admin granted: a runner takes them, or
            # names some of them, never one more.
            granted = {str(x) for x in _loads(row["labels_json"], [])}
            extra = set(labels) - granted
            if extra:
                raise StoreError(
                    "labels_not_allowed",
                    "the registration token does not grant the labels " + ", ".join(sorted(extra)),
                )
            db.execute("UPDATE registration_tokens SET used_at = ? WHERE digest = ?", (now, digest))
            merged = sorted(set(labels) or granted)
            # A hand-registered runner serves the static runners' pool's leases.
            pool_id = static_pool.ensure_static_pool(db, now)
            db.execute(
                "INSERT INTO runners (id, name, labels_json, digest, capacity, info_json,"
                " created_at, last_seen_at, pool_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    runner_id,
                    name,
                    json.dumps(merged),
                    ids.secret_digest(secret),
                    capacity,
                    json.dumps(info, sort_keys=True),
                    now,
                    now,
                    pool_id,
                ),
            )
            created = db.execute("SELECT * FROM runners WHERE id = ?", (runner_id,)).fetchone()
        return _runner(created), secret

    def register_desktop_runner(
        self,
        owner_id: str,
        *,
        name: str,
        capacity: int,
        facts: dict[str, Any],
        info: dict[str, Any],
        limit: int,
    ) -> tuple[Runner, str]:
        """Register ``owner_id``'s own desktop in the desktops' pool; its token, shown once.

        A desktop registering again under a name it already holds replaces that
        runner (a reinstall, a lost token), so the member never collects stale
        rows; :class:`StoreError` ``desktop_limit`` past ``limit`` desktops.
        """
        from kiro_crew.kirocrew_server.store import StoreError

        now = self.clock()
        secret = ids.new_secret(ids.RUNNER_TOKEN_PREFIX)
        runner_id = ids.new_runner_id()
        with self._tx() as db:
            pool_id = desktop_pool.ensure_desktop_pool(db, now)
            db.execute("DELETE FROM runners WHERE owner_id = ? AND name = ?", (owner_id, name))
            held = db.execute(
                "SELECT COUNT(*) AS n FROM runners WHERE owner_id = ? AND status = 'active'",
                (owner_id,),
            ).fetchone()["n"]
            if held >= limit:
                raise StoreError(
                    "desktop_limit",
                    f"You already run work on {held} desktop(s), the most one person may."
                    " Turn it off on one of them first.",
                )
            db.execute(
                "INSERT INTO runners (id, name, labels_json, digest, capacity, info_json,"
                " created_at, last_seen_at, pool_id, facts_json, rotated_at, owner_id)"
                " VALUES (?, ?, '[]', ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    runner_id,
                    name,
                    ids.secret_digest(secret),
                    capacity,
                    json.dumps(info, sort_keys=True),
                    now,
                    now,
                    pool_id,
                    json.dumps(facts, sort_keys=True),
                    now,
                    owner_id,
                ),
            )
            created = db.execute("SELECT * FROM runners WHERE id = ?", (runner_id,)).fetchone()
        return _runner(created), secret

    def desktop_runners(self, owner_id: str) -> list[Runner]:
        """``owner_id``'s registered desktops."""
        return [
            _runner(r)
            for r in self._all(
                "SELECT * FROM runners WHERE owner_id = ? ORDER BY name", (owner_id,)
            )
        ]

    def runner_for_token(self, secret: str) -> Optional[Runner]:
        """The active runner ``secret`` names: its current token, or the one before it
        until that was used and for :data:`TOKEN_OVERLAP_SECONDS` more."""
        digest = ids.secret_digest(secret)
        row = self._one(
            "SELECT * FROM runners WHERE status = 'active' AND (digest = ?"
            " OR (prev_digest = ? AND (prev_until > ? OR prev_until = ?)))",
            (digest, digest, self.clock(), TOKEN_UNUSED),
        )
        if row is not None and row["digest"] == digest and row["prev_until"] == TOKEN_UNUSED:
            until = self.clock() + TOKEN_OVERLAP_SECONDS
            self._run(
                "UPDATE runners SET prev_until = ? WHERE id = ? AND digest = ?",
                (until, row["id"], digest),
            )
        return _runner(row) if row else None

    def runner(self, runner_id: str) -> Optional[Runner]:
        row = self._one("SELECT * FROM runners WHERE id = ?", (runner_id,))
        return _runner(row) if row else None

    def runners(self) -> list[Runner]:
        return [_runner(r) for r in self._all("SELECT * FROM runners ORDER BY name")]

    def runner_seen(self, runner_id: str, info: Optional[dict[str, Any]] = None) -> None:
        """Mark the runner seen and keep what it says about itself."""
        if info is None:
            self._run("UPDATE runners SET last_seen_at = ? WHERE id = ?", (self.clock(), runner_id))
        else:
            self._run(
                "UPDATE runners SET last_seen_at = ?, info_json = ? WHERE id = ?",
                (self.clock(), json.dumps(info, sort_keys=True), runner_id),
            )

    def update_runner(
        self,
        runner_id: str,
        *,
        name: Optional[str] = None,
        capacity: Optional[int] = None,
        settings: Optional[dict[str, Any]] = None,
        labels: Optional[tuple[str, ...]] = None,
    ) -> Optional[Runner]:
        """Apply an admin's change to a runner; the runner after it, or None when gone.

        ``settings`` keys are merged into the stored ones (a ``None`` value removes
        its key), so one change never drops another setting.
        """
        with self._tx() as db:
            row = db.execute("SELECT * FROM runners WHERE id = ?", (runner_id,)).fetchone()
            if row is None:
                return None
            if name is not None:
                db.execute("UPDATE runners SET name = ? WHERE id = ?", (name, runner_id))
            if capacity is not None:
                db.execute("UPDATE runners SET capacity = ? WHERE id = ?", (capacity, runner_id))
            if labels is not None:
                db.execute(
                    "UPDATE runners SET labels_json = ? WHERE id = ?",
                    (json.dumps(sorted(labels)), runner_id),
                )
            if settings is not None:
                merged = dict(_loads(row["settings_json"], {}))
                for key, value in settings.items():
                    if value is None:
                        merged.pop(key, None)
                    else:
                        merged[key] = value
                db.execute(
                    "UPDATE runners SET settings_json = ? WHERE id = ?",
                    (json.dumps(merged, sort_keys=True), runner_id),
                )
            updated = db.execute("SELECT * FROM runners WHERE id = ?", (runner_id,)).fetchone()
        return _runner(updated)

    def delete_runner(self, runner_id: str) -> bool:
        return self._run("DELETE FROM runners WHERE id = ?", (runner_id,)) > 0

    def set_runner_retiring(self, runner_id: str) -> bool:
        """Take no new lease on the runner and tell it to exit once its leases end."""
        return (
            self._run(
                "UPDATE runners SET retiring = 1, draining = 1 WHERE id = ? AND status = 'active'",
                (runner_id,),
            )
            > 0
        )

    def retire_runner(self, runner_id: str) -> bool:
        """A retiring runner gone idle: its token (and a rotation's old one) stops working."""
        return (
            self._run(
                "UPDATE runners SET status = ?, prev_digest = '', prev_until = 0"
                " WHERE id = ? AND status = 'active' AND retiring = 1",
                (STATUS_RETIRED, runner_id),
            )
            > 0
        )

    def runners_with_open_work(self) -> set[str]:
        """Runners with work queued or claimed and not yet reported."""
        return {
            str(r["runner_id"])
            for r in self._all(
                "SELECT DISTINCT runner_id FROM runner_work WHERE state IN ('queued', 'claimed')"
            )
        }

    def enqueue_work(
        self,
        runner_id: str,
        lease_id: str,
        action: str,
        payload: dict[str, Any],
        *,
        supersede: bool = True,
    ) -> int:
        """Queue ``action`` for the lease ``lease_id``; an earlier queued item for it is superseded.

        ``supersede=False`` queues beside what is queued (a lease's commands).
        """
        with self._tx() as db:
            if supersede:
                db.execute(
                    "UPDATE runner_work SET state = 'failed',"
                    ' result_json = \'{"error":"superseded"}\''
                    " WHERE lease_id = ? AND state = 'queued'",
                    (lease_id,),
                )
            cursor = db.execute(
                "INSERT INTO runner_work (runner_id, lease_id, action, payload_json, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (runner_id, lease_id, action, json.dumps(payload, sort_keys=True), self.clock()),
            )
            work_id = int(cursor.lastrowid or 0)
        return work_id

    def claim_work(self, runner_id: str, limit: int = 10) -> list[RunnerWork]:
        now = self.clock()
        with self._tx() as db:
            rows = db.execute(
                "SELECT * FROM runner_work WHERE runner_id = ? AND state = 'queued'"
                " ORDER BY id LIMIT ?",
                (runner_id, limit),
            ).fetchall()
            for row in rows:
                db.execute(
                    "UPDATE runner_work SET state = 'claimed', claimed_at = ?,"
                    " claims = claims + 1 WHERE id = ?",
                    (now, row["id"]),
                )
            claimed = [
                db.execute("SELECT * FROM runner_work WHERE id = ?", (r["id"],)).fetchone()
                for r in rows
            ]
        return [_work(r) for r in claimed]

    def reclaim_lost_work(
        self,
        runner_id: str,
        claimed_before: float,
        max_claims: int,
        working: Iterable[int] = (),
    ) -> list[RunnerWork]:
        """Put back the work ``runner_id`` claimed before ``claimed_before`` and never
        reported; the items that failed instead.

        A runner reports what it did before it polls again, so work it still holds
        claimed when its next poll begins was lost on the way (the poll answer
        dropped, the runner killed). Each item goes back to the queue, or fails
        with ``lost`` once it was handed out ``max_claims`` times.
        An item in ``working`` is one the runner says it is still doing (a lease's
        command running in the background): it stays claimed.
        """
        with self._tx() as db:
            busy = set(working)
            rows = [
                row
                for row in db.execute(
                    "SELECT * FROM runner_work WHERE runner_id = ? AND state = 'claimed'"
                    " AND claimed_at < ? ORDER BY id",
                    (runner_id, claimed_before),
                ).fetchall()
                if row["id"] not in busy
            ]
            failed: list[int] = []
            for row in rows:
                if row["claims"] >= max_claims:
                    failed.append(row["id"])
                    db.execute(
                        "UPDATE runner_work SET state = 'failed', result_json = ? WHERE id = ?",
                        (json.dumps({"error": "lost", "detail": _LOST_DETAIL}), row["id"]),
                    )
                else:
                    db.execute("UPDATE runner_work SET state = 'queued' WHERE id = ?", (row["id"],))
            done = [
                db.execute("SELECT * FROM runner_work WHERE id = ?", (i,)).fetchone()
                for i in failed
            ]
        return [_work(r) for r in done]

    def drop_work(self, lease_id: str, actions: Iterable[str]) -> None:
        """Give up the open work of these ``actions`` for the lease ``lease_id``, which is off
        its runner: neither done late nor, once reported late, taken for its next runner's."""
        wanted = tuple(actions)
        marks = ", ".join("?" for _ in wanted)
        self._run(
            "UPDATE runner_work SET state = 'failed', result_json = '{\"error\":\"superseded\"}'"
            f" WHERE lease_id = ? AND state IN ('queued', 'claimed') AND action IN ({marks})",
            (lease_id, *wanted),
        )

    def finish_work(
        self, runner_id: str, work_id: int, ok: bool, result: dict[str, Any]
    ) -> Optional[RunnerWork]:
        with self._tx() as db:
            row = db.execute(
                "SELECT * FROM runner_work WHERE id = ? AND runner_id = ? AND state = 'claimed'",
                (work_id, runner_id),
            ).fetchone()
            if row is None:
                return None
            db.execute(
                "UPDATE runner_work SET state = ?, result_json = ? WHERE id = ?",
                ("done" if ok else "failed", json.dumps(result, sort_keys=True), work_id),
            )
            updated = db.execute("SELECT * FROM runner_work WHERE id = ?", (work_id,)).fetchone()
        return _work(updated)
