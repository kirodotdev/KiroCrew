"""The SQLite provider, for one host. Keep the file on a local disk.

One write transaction holds each permission check together with the change it
guards, so processes that share the file agree.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from .api import EVENT_MAX_BYTES, Fault

_APPLICATION_ID = 0x4B43494E  # "KCIN"
#: ``major * 100 + minor``. This build opens every minor of its major: a later one may
#: add tables and nullable columns, so an older build still works on its file.
_VERSION = 100
_LEASE_MAX_SECS = 3600
#: How long a finished row is kept, so a sender's late repeat finds it.
_KEEP_DONE_SECS = 14 * 86400
_REASON_MAX = 200
_PARKED_SHOWN = 100
_SCHEMA = (
    """CREATE TABLE inbox (
         address TEXT PRIMARY KEY, owner TEXT NOT NULL, name TEXT NOT NULL,
         UNIQUE(owner, name))""",
    """CREATE TABLE delivery (
         seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE,
         address TEXT NOT NULL REFERENCES inbox, sender TEXT NOT NULL,
         dedupe TEXT NOT NULL, digest TEXT NOT NULL, payload TEXT,
         created REAL NOT NULL, attempt INTEGER NOT NULL DEFAULT 0,
         lease TEXT, until REAL NOT NULL DEFAULT 0,
         reason TEXT, parked REAL, done REAL,
         UNIQUE(address, sender, dedupe))""",
    "CREATE INDEX waiting ON delivery(address, seq) WHERE done IS NULL AND parked IS NULL",
    "CREATE INDEX finished ON delivery(done) WHERE done IS NOT NULL",
)


def _check_version(db: sqlite3.Connection) -> None:
    app = db.execute("PRAGMA application_id").fetchone()[0]
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if app != _APPLICATION_ID or version // 100 != _VERSION // 100:
        raise Fault("incompatible_database")


def _text(value: object) -> str:
    """*value* as a usable name: not blank, no NUL, at most 512 bytes."""
    try:
        if (
            isinstance(value, str)
            and value.strip()
            and "\0" not in value
            and len(value.encode()) <= 512
        ):
            return value
    except UnicodeError:
        pass
    raise Fault("invalid")


def _reason(value: object) -> str:
    if not isinstance(value, str):
        raise Fault("invalid")
    return value.encode("utf-8", "replace").decode()[:_REASON_MAX]


def _event_json(event: object) -> str:
    if (
        not isinstance(event, dict)
        or set(event) != {"id", "type", "data"}
        or not isinstance(event["data"], dict)
    ):
        raise Fault("invalid")
    _text(event["id"])
    _text(event["type"])
    try:
        raw = json.dumps(
            event, sort_keys=True, allow_nan=False, ensure_ascii=False, separators=(",", ":")
        )
        size = len(raw.encode())
        # Refuses what JSON would change on the way, such as a key that is no string.
        same = json.loads(raw) == event
    except (ValueError, TypeError, RecursionError) as exc:
        raise Fault("invalid") from exc
    if not same:
        raise Fault("invalid")
    if size > EVENT_MAX_BYTES:
        raise Fault("too_large")
    return raw


class SqliteStore:
    """Only trusted code on this host may pick the account: see :meth:`for_account`."""

    def __init__(self, path: Path, *, clock: Callable[[], float] = time.time):
        self.path = path.absolute()
        self.clock = clock
        # SQLite hands its write lock to whichever caller polls at the right moment,
        # so under load one thread can wait until its timeout. This lock takes turns.
        self._turn = threading.Lock()
        self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        try:
            os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError:
            if self.path.stat().st_size:
                # Judged without opening it for writing: another program's file stays as it is.
                self._probe()
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if not self.path.stat().st_size:
                for statement in _SCHEMA:
                    db.execute(statement)
                db.execute(f"PRAGMA application_id={_APPLICATION_ID}")
                db.execute(f"PRAGMA user_version={_VERSION}")
            _check_version(db)

    def _connect(self, mode: str = "mode=rw") -> sqlite3.Connection:
        # Never ``rwc``: a file that went away must not come back empty.
        return sqlite3.connect(f"{self.path.as_uri()}?{mode}", uri=True, timeout=3)

    def _probe(self) -> None:
        try:
            with closing(self._connect("mode=ro&immutable=1")) as db:
                _check_version(db)
        except sqlite3.DatabaseError as exc:
            raise Fault("incompatible_database") from exc

    @contextmanager
    def transaction(self, *, write: bool = True) -> Iterator[sqlite3.Connection]:
        with self._turn, closing(self._connect()) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            # Read each time: a newer build may have upgraded the file meanwhile.
            _check_version(db)
            yield db

    def for_account(self, account: str) -> Account:
        """The provider as *account*. Never let a remote caller choose the name."""
        return Account(self, _text(account))


class Account:
    """:class:`.api.Port` for one account of a :class:`SqliteStore`."""

    def __init__(self, store: SqliteStore, account: str):
        self._store = store
        self._account = account

    def _own(self, db: sqlite3.Connection, address: str) -> None:
        # The same answer for another account's inbox and for none.
        if not db.execute(
            "SELECT 1 FROM inbox WHERE address=? AND owner=?", (_text(address), self._account)
        ).fetchone():
            raise Fault("forbidden")

    def ensure(self, *, key: str) -> dict:
        with self._store.transaction() as db:
            db.execute(
                "INSERT OR IGNORE INTO inbox(address, owner, name) VALUES(?,?,?)",
                (secrets.token_hex(24), self._account, _text(key)),
            )
            row = db.execute(
                "SELECT address FROM inbox WHERE owner=? AND name=?", (self._account, key)
            ).fetchone()
            return {"address": row["address"], "key": key}

    def send(self, *, address: str, event: dict) -> dict:
        raw = _event_json(event)
        digest = hashlib.sha256(raw.encode()).hexdigest()
        now = self._store.clock()
        with self._store.transaction() as db:
            self._own(db, address)
            old = db.execute(
                "SELECT id, digest FROM delivery WHERE address=? AND sender=? AND dedupe=?",
                (address, self._account, event["id"]),
            ).fetchone()
            if old:
                if old["digest"] != digest:
                    raise Fault("conflict")
                return {"delivery_id": old["id"]}
            db.execute(
                """DELETE FROM delivery WHERE seq IN
                     (SELECT seq FROM delivery WHERE done < ? ORDER BY done LIMIT 100)""",
                (now - _KEEP_DONE_SECS,),
            )
            delivery_id = secrets.token_hex(24)
            db.execute(
                """INSERT INTO delivery(id, address, sender, dedupe, digest, payload, created)
                   VALUES(?,?,?,?,?,?,?)""",
                (delivery_id, address, self._account, event["id"], digest, raw, now),
            )
            return {"delivery_id": delivery_id}

    def claim(self, *, address: str, lease_seconds: int = 60) -> dict | None:
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= _LEASE_MAX_SECS:
            raise Fault("invalid")
        with self._store.transaction() as db:
            self._own(db, address)
            row = db.execute(
                """SELECT id, sender, payload, attempt, until FROM delivery
                   WHERE address=? AND done IS NULL AND parked IS NULL ORDER BY seq LIMIT 1""",
                (address,),
            ).fetchone()
            now = self._store.clock()
            # A lease further ahead than any lease lasts means the clock was set back.
            if row is None or now < row["until"] <= now + _LEASE_MAX_SECS:
                return None
            lease = secrets.token_hex(24)
            db.execute(
                "UPDATE delivery SET lease=?, until=? WHERE id=?",
                (lease, now + lease_seconds, row["id"]),
            )
            return {
                "delivery_id": row["id"],
                "lease": lease,
                "sender": row["sender"],
                "event": json.loads(row["payload"]),
                "attempt": row["attempt"] + 1,
            }

    def _settle(
        self,
        delivery_id: str,
        lease: str,
        *,
        reason: str | None = None,
        failed: bool = False,
        parked: bool = False,
        done: bool = False,
    ) -> None:
        """End *lease* on its row, which must be this account's, with one outcome."""
        now = self._store.clock()
        with self._store.transaction() as db:
            if not db.execute(
                """UPDATE delivery SET lease=NULL, until=0, reason=?, attempt=attempt+?,
                     parked=?, done=?, payload=CASE WHEN ? THEN NULL ELSE payload END
                   WHERE id=? AND lease=?
                     AND address IN (SELECT address FROM inbox WHERE owner=?)""",
                (
                    reason,
                    int(failed or parked),
                    now if parked else None,
                    now if done else None,
                    done,
                    _text(delivery_id),
                    _text(lease),
                    self._account,
                ),
            ).rowcount:
                raise Fault("stale_lease")

    def ack(self, *, delivery_id: str, lease: str) -> None:
        self._settle(delivery_id, lease, done=True)

    def release(self, *, delivery_id: str, lease: str, reason: str, failed: bool = False) -> None:
        self._settle(delivery_id, lease, reason=_reason(reason), failed=failed is True)

    def park(self, *, delivery_id: str, lease: str, reason: str) -> None:
        self._settle(delivery_id, lease, reason=_reason(reason), parked=True)

    def requeue(self, *, delivery_id: str) -> None:
        with self._store.transaction() as db:
            if not db.execute(
                """UPDATE delivery SET parked=NULL, reason=NULL, attempt=0
                   WHERE id=? AND parked IS NOT NULL
                     AND address IN (SELECT address FROM inbox WHERE owner=?)""",
                (_text(delivery_id), self._account),
            ).rowcount:
                raise Fault("not_parked")

    def backlog(self) -> dict:
        inboxes = []
        with self._store.transaction(write=False) as db:
            for box in db.execute(
                """SELECT i.address, i.name, count(d.id) AS pending, count(d.parked) AS parked
                   FROM inbox i LEFT JOIN delivery d ON d.address=i.address AND d.done IS NULL
                   WHERE i.owner=? GROUP BY i.address ORDER BY i.name""",
                (self._account,),
            ).fetchall():
                first = db.execute(
                    """SELECT id, sender, created, attempt, reason FROM delivery
                       WHERE address=? AND done IS NULL AND parked IS NULL
                       ORDER BY seq LIMIT 1""",
                    (box["address"],),
                ).fetchone()
                parked = db.execute(
                    """SELECT id, sender, created, attempt, reason FROM delivery
                       WHERE address=? AND parked IS NOT NULL ORDER BY seq LIMIT ?""",
                    (box["address"], _PARKED_SHOWN),
                ).fetchall()
                inboxes.append(
                    {
                        "address": box["address"],
                        "key": box["name"],
                        "waiting": box["pending"] - box["parked"],
                        "first": dict(first) if first else None,
                        "parked": box["parked"],
                        "parked_rows": [dict(row) for row in parked],
                    }
                )
        return {"account": self._account, "inboxes": inboxes}
