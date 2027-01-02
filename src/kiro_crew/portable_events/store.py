"""The SQLite provider, for one host. Keep the file on a local disk.

One write transaction holds each permission check together with the change it
guards, so processes that share the file agree.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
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
#: What one account may keep, so that it cannot fill the disk for the others.
INBOXES_MAX = 1000
UNREAD_MAX_BYTES = 64 << 20
#: Counted for each unread row beside its event: its ids, its sender and its reason.
_ROW_BYTES = 1024
#: How long a finished row is kept, and how many, so a sender's late repeat finds it.
_KEEP_DONE_SECS = 14 * 86400
FINISHED_MAX = 50_000
_REASON_MAX = 200
#: Inboxes and parked rows in one page of a backlog, two at least. The longest page is 1 MB.
_PAGE_ROWS = 100
_CURSOR = re.compile(r"([0-9a-f]{48}):([0-9]{1,18})")
_SCHEMA = (
    # What the account keeps: bytes of unread rows, and the number of finished ones.
    """CREATE TABLE account (
         name TEXT PRIMARY KEY, unread INTEGER NOT NULL DEFAULT 0,
         finished INTEGER NOT NULL DEFAULT 0)""",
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
    "CREATE INDEX parked ON delivery(address, seq) WHERE parked IS NOT NULL",
    # Only an inbox's own account sends to it, so the sender is the account.
    "CREATE INDEX finished ON delivery(sender, done) WHERE done IS NOT NULL",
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


def _shown(row: sqlite3.Row) -> dict:
    return {key: row[key] for key in ("id", "sender", "created", "attempt", "reason")}


class SqliteStore:
    """Only trusted code on this host may pick the account: see :meth:`for_account`."""

    def __init__(self, path: Path, *, clock: Callable[[], float] = time.time):
        self.path = path.absolute()
        self.clock = clock
        # SQLite hands its write lock to whichever caller polls at the right moment,
        # so under load one thread can wait until its timeout. This lock takes turns.
        self._turn = threading.Lock()
        self.path.parent.mkdir(mode=0o700, exist_ok=True)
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
        # Under SQLite's lock, not ``immutable``: that reads without it, so a second first
        # start read the file while the first was still writing it, and took it for another
        # program's. A crashed writer's journal is the one case a read-only connection
        # cannot get past: the file is then judged as it stands, and the read-write open
        # after the probe rolls the journal back.
        try:
            self._check("mode=ro")
        except sqlite3.DatabaseError as exc:
            code = getattr(exc, "sqlite_errorcode", None) or 0
            if code & 0xFF == sqlite3.SQLITE_BUSY:
                raise
            if code != sqlite3.SQLITE_READONLY_ROLLBACK:
                raise Fault("incompatible_database") from exc
            try:
                self._check("mode=ro&immutable=1")
            except sqlite3.DatabaseError as again:
                raise Fault("incompatible_database") from again

    def _check(self, mode: str) -> None:
        with closing(self._connect(mode)) as db:
            _check_version(db)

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
            row = db.execute(
                "SELECT address FROM inbox WHERE owner=? AND name=?", (self._account, _text(key))
            ).fetchone()
            if row:
                return {"address": row["address"], "key": key}
            held = db.execute("SELECT count(*) FROM inbox WHERE owner=?", (self._account,))
            if held.fetchone()[0] >= INBOXES_MAX:
                raise Fault("full")
            address = secrets.token_hex(24)
            db.execute("INSERT OR IGNORE INTO account(name) VALUES(?)", (self._account,))
            db.execute(
                "INSERT INTO inbox(address, owner, name) VALUES(?,?,?)",
                (address, self._account, key),
            )
            return {"address": address, "key": key}

    def send(self, *, address: str, event: dict) -> dict:
        raw = _event_json(event)
        digest = hashlib.sha256(raw.encode()).hexdigest()
        size = len(raw.encode()) + _ROW_BYTES
        now = self._store.clock()
        with self._store.transaction() as db:
            self._own(db, address)
            old = db.execute(
                """SELECT seq, id, digest, done FROM delivery
                   WHERE address=? AND sender=? AND dedupe=?""",
                (address, self._account, event["id"]),
            ).fetchone()
            if old and old["done"] is not None and old["done"] < now - _KEEP_DONE_SECS:
                # Kept longer than promised, because nothing was finished since.
                self._drop(db, [old["seq"]])
            elif old:
                if old["digest"] != digest:
                    raise Fault("conflict")
                return {"delivery_id": old["id"]}
            if not db.execute(
                "UPDATE account SET unread=unread+? WHERE name=? AND unread+?<=?",
                (size, self._account, size, UNREAD_MAX_BYTES),
            ).rowcount:
                raise Fault("full")
            self._forget(db, now)
            delivery_id = secrets.token_hex(24)
            db.execute(
                """INSERT INTO delivery(id, address, sender, dedupe, digest, payload, created)
                   VALUES(?,?,?,?,?,?,?)""",
                (delivery_id, address, self._account, event["id"], digest, raw, now),
            )
            return {"delivery_id": delivery_id}

    def _forget(self, db: sqlite3.Connection, now: float) -> None:
        """Drop this account's oldest finished rows: those past their time or number."""
        over = db.execute(
            "SELECT finished-? FROM account WHERE name=?", (FINISHED_MAX, self._account)
        ).fetchone()[0]
        oldest = db.execute(
            """SELECT seq, done FROM delivery WHERE sender=? AND done IS NOT NULL
               ORDER BY done LIMIT 100""",
            (self._account,),
        ).fetchall()
        self._drop(
            db,
            [
                row["seq"]
                for n, row in enumerate(oldest)
                if n < over or row["done"] < now - _KEEP_DONE_SECS
            ],
        )

    def _drop(self, db: sqlite3.Connection, gone: list[int]) -> None:
        """Remove these finished rows of this account."""
        db.executemany("DELETE FROM delivery WHERE seq=?", [(seq,) for seq in gone])
        db.execute(
            "UPDATE account SET finished=finished-? WHERE name=?", (len(gone), self._account)
        )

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
            if done:
                # Later than each finished before it, also when the clock was set back:
                # the oldest is the first to be forgotten.
                last = db.execute(
                    "SELECT max(done) FROM delivery WHERE sender=? AND done IS NOT NULL",
                    (self._account,),
                ).fetchone()[0]
                now = max(now, math.nextafter(last or 0.0, math.inf))
                # Before the event goes. A stale lease takes this back with the rest.
                db.execute(
                    """UPDATE account SET finished=finished+1, unread=unread-?-coalesce(
                         (SELECT length(CAST(payload AS BLOB)) FROM delivery WHERE id=?), 0)
                       WHERE name=?""",
                    (_ROW_BYTES, _text(delivery_id), self._account),
                )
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
            if done:
                self._forget(db, now)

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

    def forget(self, *, address: str) -> None:
        with self._store.transaction() as db:
            self._own(db, address)
            if db.execute(
                "SELECT 1 FROM delivery WHERE address=? AND done IS NULL LIMIT 1", (address,)
            ).fetchone():
                raise Fault("busy")
            done = db.execute("SELECT seq FROM delivery WHERE address=?", (address,)).fetchall()
            self._drop(db, [row["seq"] for row in done])
            db.execute("DELETE FROM inbox WHERE address=?", (address,))

    def backlog(self, *, address: str | None = None, after: str | None = None) -> dict:
        at, seq = "", 0
        if after is not None:
            found = _CURSOR.fullmatch(after) if isinstance(after, str) else None
            if not found:
                raise Fault("invalid")
            at, seq = found[1], int(found[2])
        columns = "seq, id, sender, created, attempt, reason"
        inboxes: list[dict] = []
        left, cursor = _PAGE_ROWS, None
        with self._store.transaction(write=False) as db:
            if address is not None:
                self._own(db, address)
            for box in db.execute(
                """SELECT address, name FROM inbox
                   WHERE owner=? AND address>=? AND address=coalesce(?, address)
                   ORDER BY address LIMIT ?""",
                (self._account, at, address, _PAGE_ROWS + 1),
            ).fetchall():
                here = box["address"]
                since = seq if here == at else 0
                if left <= 0:
                    cursor = f"{here}:0"
                    break
                left -= 1
                waiting = "FROM delivery WHERE address=? AND done IS NULL AND parked IS NULL"
                parked = "FROM delivery WHERE address=? AND parked IS NOT NULL"
                first = db.execute(
                    f"SELECT {columns} {waiting} ORDER BY seq LIMIT 1", (here,)
                ).fetchone()
                rows = db.execute(
                    f"SELECT {columns} {parked} AND seq>? ORDER BY seq LIMIT ?",
                    (here, since, left + 1),
                ).fetchall()
                shown = rows[:left]
                left -= len(shown)
                inboxes.append(
                    {
                        "address": here,
                        "key": box["name"],
                        "waiting": db.execute(f"SELECT count(*) {waiting}", (here,)).fetchone()[0],
                        "first": _shown(first) if first else None,
                        "parked": db.execute(f"SELECT count(*) {parked}", (here,)).fetchone()[0],
                        "parked_rows": [_shown(row) for row in shown],
                    }
                )
                if len(rows) > len(shown):
                    cursor = f"{here}:{shown[-1]['seq'] if shown else since}"
                    break
            used = db.execute(
                "SELECT unread FROM account WHERE name=?", (self._account,)
            ).fetchone()
        return {
            "account": self._account,
            "used_bytes": used["unread"] if used else 0,
            "limit_bytes": UNREAD_MAX_BYTES,
            "inboxes": inboxes,
            "next": cursor,
        }
