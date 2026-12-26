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
_VERSION = 101
_LEASE_MAX_SECS = 3600
#: How far ahead the time of a message may be.
AHEAD_MAX_SECS = 366 * 86400
#: What one account may keep, so that it cannot fill the disk for the others.
INBOXES_MAX = 1000
#: The same for a gateway that makes one inbox for each of its own chats with a wake: a
#: person's chats bound their number, and an empty one is one small row.
CHAT_INBOXES_MAX = 100_000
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
#: What each minor adds to the one before. ``_SCHEMA`` stays that of version 100.
_UPGRADES = {
    101: (
        # Messages that wait for their time. Apart from ``delivery``: a build of version
        # 100 would hand one over at once.
        """CREATE TABLE timer (
             seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE,
             address TEXT NOT NULL REFERENCES inbox, sender TEXT NOT NULL,
             dedupe TEXT NOT NULL, digest TEXT NOT NULL, payload TEXT NOT NULL,
             created REAL NOT NULL, due REAL NOT NULL,
             UNIQUE(address, sender, dedupe))""",
        "CREATE INDEX due ON timer(address, due, seq)",
        "ALTER TABLE delivery ADD COLUMN due REAL",
        # A page of the backlog must not sort every inbox of the account.
        "CREATE INDEX place ON inbox(owner, address)",
    )
}


#: For a row with an ``address``: its inbox is this account's. One look, however many
#: inboxes the account has.
_MINE = "?=(SELECT owner FROM inbox WHERE inbox.address=row.address)"
#: Before the event id of a second event with that id. No sender's id holds a NUL.
_SECOND = "\0"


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


def _time(value: object, now: float) -> float:
    """*value* as a time a message may wait for: seconds since 1970."""
    if type(value) not in (int, float):
        raise Fault("invalid")
    try:
        at = float(value)  # type: ignore[arg-type]
    except OverflowError as exc:
        raise Fault("invalid") from exc
    if not 0 <= at <= now + AHEAD_MAX_SECS:
        raise Fault("invalid")
    return at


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


def _digest(said: str) -> str:
    return hashlib.sha256(said.encode()).hexdigest()


def _size(payload: str) -> int:
    """What an unread event counts towards its account's room."""
    return len(payload.encode()) + _ROW_BYTES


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
                db.execute("PRAGMA user_version=100")
            _check_version(db)
            for version, statements in _UPGRADES.items():
                if db.execute("PRAGMA user_version").fetchone()[0] < version:
                    for statement in statements:
                        db.execute(statement)
                    db.execute(f"PRAGMA user_version={version}")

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

    def for_account(self, account: str, *, own_chats: bool = False) -> Account:
        """The provider as *account*. With *own_chats* the caller is a gateway that makes an
        inbox for each of its chats. Never let a remote caller choose either."""
        return Account(self, _text(account), own_chats)


class Account:
    """:class:`.api.Port` for one account of a :class:`SqliteStore`."""

    def __init__(self, store: SqliteStore, account: str, own_chats: bool):
        self._store = store
        self._account = account
        self._own_chats = own_chats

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
            if held.fetchone()[0] >= (CHAT_INBOXES_MAX if self._own_chats else INBOXES_MAX):
                raise Fault("full")
            address = secrets.token_hex(24)
            db.execute("INSERT OR IGNORE INTO account(name) VALUES(?)", (self._account,))
            db.execute(
                "INSERT INTO inbox(address, owner, name) VALUES(?,?,?)",
                (address, self._account, key),
            )
            return {"address": address, "key": key}

    def send(self, *, address: str, event: dict, at: float | None = None) -> dict:
        raw = _event_json(event)
        now = self._store.clock()
        due = None if at is None else _time(at, now)
        said = raw if due is None else f"{raw}@{due!r}"
        digest = _digest(said)
        size = _size(raw)
        with self._store.transaction() as db:
            self._own(db, address)
            mine = "WHERE address=? AND sender=? AND dedupe"
            named = (address, self._account, event["id"])
            known = {}
            for old in db.execute(
                f"""SELECT seq, id, digest, done FROM delivery {mine} IN (?,?)
                    UNION ALL SELECT NULL, id, digest, NULL FROM timer {mine} IN (?,?)""",
                (*named, _SECOND + event["id"]) * 2,
            ).fetchall():
                if old["done"] is not None and old["done"] < now - _KEEP_DONE_SECS:
                    # Kept longer than promised, because nothing was finished since.
                    self._drop(db, [old["seq"]])
                else:
                    known[old["digest"]] = old["id"]
            if digest in known:
                return {"delivery_id": known[digest]}
            if known:
                raise Fault("conflict")
            if not db.execute(
                "UPDATE account SET unread=unread+? WHERE name=? AND unread+?<=?",
                (size, self._account, size, UNREAD_MAX_BYTES),
            ).rowcount:
                raise Fault("full")
            self._forget(db, now)
            delivery_id = secrets.token_hex(24)
            row = (delivery_id, address, self._account, event["id"], digest, raw, now)
            columns = "id, address, sender, dedupe, digest, payload, created"
            if due is None:
                db.execute(f"INSERT INTO delivery({columns}) VALUES(?,?,?,?,?,?,?)", row)
            else:
                db.execute(
                    f"INSERT INTO timer({columns}, due) VALUES(?,?,?,?,?,?,?,?)", (*row, due)
                )
            return {"delivery_id": delivery_id}

    def _move_due(self, db: sqlite3.Connection, address: str, now: float) -> None:
        """Put the messages of *address* whose time has come behind those that wait."""
        columns = "id, address, sender, dedupe, digest, payload, created, due"
        for row in db.execute(
            f"SELECT {columns} FROM timer WHERE address=? AND due<=? ORDER BY due, seq LIMIT 100",
            (address, now),
        ).fetchall():
            values = list(row)
            if db.execute(
                "SELECT 1 FROM delivery WHERE address=? AND sender=? AND dedupe=?",
                (row["address"], row["sender"], row["dedupe"]),
            ).fetchone():
                # A build of version 100 took this event id meanwhile: it sees no timers.
                # Both were accepted, so both are handed over.
                values[3] = _SECOND + row["dedupe"]
            db.execute(f"INSERT INTO delivery({columns}) VALUES(?,?,?,?,?,?,?,?)", values)
            db.execute("DELETE FROM timer WHERE id=?", (row["id"],))

    def _free(self, db: sqlite3.Connection, payload: str) -> None:
        db.execute(
            "UPDATE account SET unread=unread-? WHERE name=?", (_size(payload), self._account)
        )

    def cancel(self, *, delivery_id: str) -> None:
        mine = f"id=? AND {_MINE}"
        named = (_text(delivery_id), self._account)
        with self._store.transaction() as db:
            row = db.execute(f"SELECT payload FROM timer AS row WHERE {mine}", named).fetchone()
            if row is None:
                moved = db.execute(f"SELECT 1 FROM delivery AS row WHERE {mine}", named).fetchone()
                raise Fault("already_delivered" if moved else "not_waiting")
            self._free(db, row["payload"])
            db.execute("DELETE FROM timer WHERE id=?", (delivery_id,))

    def timers(self, *, address: str, after: str | None = None) -> dict:
        since = 0
        if after is not None:
            if not isinstance(after, str) or not re.fullmatch(r"[0-9]{1,18}", after):
                raise Fault("invalid")
            since = int(after)
        with self._store.transaction(write=False) as db:
            self._own(db, address)
            rows = db.execute(
                """SELECT seq, id, payload, created, due FROM timer
                   WHERE address=? AND seq>? ORDER BY seq LIMIT ?""",
                (address, since, _PAGE_ROWS + 1),
            ).fetchall()
        shown = rows[:_PAGE_ROWS]
        return {
            "timers": [
                {
                    "delivery_id": row["id"],
                    "event": json.loads(row["payload"]),
                    "created": row["created"],
                    "due": row["due"],
                }
                for row in shown
            ],
            "next": str(shown[-1]["seq"]) if len(rows) > len(shown) else None,
        }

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
            now = self._store.clock()
            self._move_due(db, address, now)
            row = db.execute(
                """SELECT id, sender, payload, attempt, until, due FROM delivery
                   WHERE address=? AND done IS NULL AND parked IS NULL ORDER BY seq LIMIT 1""",
                (address,),
            ).fetchone()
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
                "due": row["due"],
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
                f"""UPDATE delivery AS row SET lease=NULL, until=0, reason=?, attempt=attempt+?,
                     parked=?, done=?, payload=CASE WHEN ? THEN NULL ELSE payload END
                   WHERE id=? AND lease=?
                     AND {_MINE}""",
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

    def release(
        self, *, delivery_id: str, lease: str, reason: str, failed: bool = False, later: float = 0
    ) -> None:
        if not later:
            return self._settle(delivery_id, lease, reason=_reason(reason), failed=failed is True)
        now = self._store.clock()
        due = _time(later, 0) + now
        columns = "id, address, sender, dedupe, digest, payload, created"
        named = (_text(delivery_id), _text(lease), self._account)
        with self._store.transaction() as db:
            row = db.execute(
                f"SELECT {columns} FROM delivery AS row WHERE id=? AND lease=? AND {_MINE}", named
            ).fetchone()
            if row is None:
                raise Fault("stale_lease")
            values = [*row, due]
            if db.execute(
                "SELECT 1 FROM timer WHERE address=? AND sender=? AND dedupe=?",
                (row["address"], row["sender"], row["dedupe"]),
            ).fetchone():
                values[3] = _SECOND + row["dedupe"]  # As in :meth:`_move_due`.
            db.execute(f"INSERT INTO timer({columns}, due) VALUES(?,?,?,?,?,?,?,?)", values)
            db.execute("DELETE FROM delivery WHERE id=?", (delivery_id,))

    def park(self, *, delivery_id: str, lease: str, reason: str) -> None:
        self._settle(delivery_id, lease, reason=_reason(reason), parked=True)

    def requeue(self, *, delivery_id: str) -> None:
        with self._store.transaction() as db:
            if not db.execute(
                f"""UPDATE delivery AS row SET parked=NULL, reason=NULL, attempt=0
                   WHERE id=? AND parked IS NOT NULL
                     AND {_MINE}""",
                (_text(delivery_id), self._account),
            ).rowcount:
                raise Fault("not_parked")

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
            which, place = (">=", at) if address is None else ("=", address)
            for box in db.execute(
                f"""SELECT address, name FROM inbox WHERE owner=? AND address{which}?
                    ORDER BY address LIMIT ?""",
                (self._account, place, _PAGE_ROWS + 1),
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
                        "scheduled": db.execute(
                            "SELECT count(*) FROM timer WHERE address=?", (here,)
                        ).fetchone()[0],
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
            "timed": True,  # Absent from the first release, which knows no times.
        }
