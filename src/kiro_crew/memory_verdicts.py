"""What agents said about a memory after they used it: the ``memory_verdicts`` table.

``memory_rate`` (``mcp_tools/learn.py``, through ``POST /api/memory/rate``) is the
only writer. Recall, a session-start block, the Memory page and every other read
never write here, so no retrieval can turn into a verdict
(``docs/request-for-change/rfc-recall-reinforces.md``, sections 2, 3 and 5).

One row per memory, keyed like ``memory_usage``: ``memory_items.id`` on a Bot's
store, an episode's id or ``key:<key>`` for a fact or lesson on the Global store.
A row belongs to one version of the memory: ``rev`` is the store's content hash of
the row (``memory_record_metadata.content_hash``) and its accepted-revision count
(``memory_record_meta.revision``) when the verdict was written. An edit changes it,
even one that restores an earlier value, and a row whose ``rev`` is not the current
one reads as no verdict and is started again from zero by the next write.

One verdict per memory per UTC day, whatever the number of sessions, with one
exception: a ``wrong`` after the same day's ``helped`` replaces it.

Phase 1 ranks nothing by this table: no recall score reads it. Like
``memory_usage`` it is derived, created on its first write, and a store without
it reads as one with no verdicts.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from kiro_crew.vector_memory import VectorMemoryStore

TABLE: Final = "memory_verdicts"
HELPED: Final = "helped"
WRONG: Final = "wrong"
VERDICTS: Final = (HELPED, WRONG)
#: Days after which a verdict counts half (RFC section 4). A module constant, never config.
HALF_LIFE_DAYS: Final = 60.0

#: What a rating did, as the tool's one-line answer names it.
RATED: Final = "rated"
CHANGED: Final = "changed to wrong"
ALREADY: Final = "already rated today"
NOT_FOUND: Final = "no such memory"
STALE: Final = "changed since you read it"
#: Hex characters of the version a recall line shows after an id (``[memory:<id>@ab12]``).
VERSION_CHARS: Final = 4
SAME_MEMORY: Final = "the same memory"

#: The hint a ``memory_recall`` reply with a rateable row carries (RFC section 3).
RATE_HINT: Final = (
    'After you use a row: memory_rate(id, "helped"), or "wrong" with replaced_by, '
    "in your next tool step."
)

# A rowid table on purpose, as ``memory_usage``: ``snapshot_redact`` cannot prove a
# WITHOUT ROWID table clean and would drop the whole database from an outbound copy.
_SCHEMA_SQL: Final = (
    "CREATE TABLE IF NOT EXISTS memory_verdicts ("
    "ident TEXT PRIMARY KEY, rev TEXT NOT NULL, helped REAL NOT NULL, wrong REAL NOT NULL, "
    "at TEXT NOT NULL, helped_n INTEGER NOT NULL, last_helped_at TEXT, prev_helped_at TEXT, "
    "last_verdict TEXT NOT NULL, last_day TEXT NOT NULL, replaced_by TEXT)"
)
_COLUMNS: Final = (
    "ident",
    "rev",
    "helped",
    "wrong",
    "at",
    "helped_n",
    "last_helped_at",
    "prev_helped_at",
    "last_verdict",
    "last_day",
    "replaced_by",
)
_UPSERT_SQL: Final = (
    f"INSERT OR REPLACE INTO memory_verdicts ({', '.join(_COLUMNS)}) "
    f"VALUES ({', '.join('?' for _ in _COLUMNS)})"
)
#: The kinds a pinned label ``<kind> <id>`` names (``pinned_memory._label``).
_PIN_KINDS: Final = ("fact", "directive", "episode")
_PIN_STARTER_TAG: Final = ", from your starter"


def show_hint(session_key: str) -> bool:
    """Whether *session_key*'s ``memory_recall`` replies carry :data:`RATE_HINT`.

    Half of all sessions do, chosen by a hash of the key, so the hint's effect is
    measured rather than assumed (RFC section 9, measure 1). Nothing is stored: a
    reader recomputes the half from the key.
    """
    return hashlib.sha256(session_key.encode("utf-8")).digest()[0] % 2 == 0


@dataclass(frozen=True)
class Target:
    """One live memory a rating names: its table key and its current version."""

    ident: str
    rev: str
    #: What recall shows after the id (:func:`version`).
    shown: str = ""


def _exists(db: Any) -> bool:
    return (
        db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (TABLE,)).fetchone()
        is not None
    )


def _candidates(raw: str) -> list[tuple[str, str]]:
    """``(kind, id)`` pairs *raw* may name, most specific first; kind ``""`` is unknown.

    Accepts every form an agent is shown: ``[memory:<id>]``, ``<id>``,
    ``key:<key>`` and a pinned label ``<kind> <id>``, bracketed as the pin list and
    the pinned block print it (``[fact <id>]``) or not.
    """
    text = raw.strip()
    if text.startswith("[memory:") and text.endswith("]"):
        text = text[len("[memory:") : -1].strip()
    elif text.startswith("[") and text.endswith("]"):
        text = text[1:-1].strip()
    text = text.removesuffix(_PIN_STARTER_TAG).strip()
    kind, _, rest = text.partition(" ")
    if kind in _PIN_KINDS and rest.strip():
        record = rest.strip()
        if kind == "episode":
            return [("episode", record)]
        return [("semantic", record.removeprefix("key:"))]
    if not text or any(ch.isspace() for ch in text):
        return []
    if text.startswith("key:"):
        return [("semantic", text.removeprefix("key:"))]
    return [("episode", text), ("semantic", text)]


def _live_row(store: Any, kind: str, record: str) -> tuple[str, dict] | None:
    """``(ident, row)`` of the live memory *kind*/*record* names in *store*, or None."""
    from kiro_crew import memory_schema

    ident = record if kind == "episode" else f"key:{record}"
    if store._lineage == memory_schema.LINEAGE_CREW:
        want = "kind = 'episode'" if kind == "episode" else "kind <> 'episode'"
        cursor = store.db.execute(
            f"SELECT * FROM memory_items WHERE id = ? AND is_deleted = 0 AND {want}", (ident,)
        )
    elif kind == "episode":
        cursor = store.db.execute(
            "SELECT * FROM episodic_memories WHERE id = ? AND is_deleted = 0", (record,)
        )
    else:
        cursor = store.db.execute(
            "SELECT * FROM semantic_memory WHERE key = ? AND is_deleted = 0", (record,)
        )
    row = cursor.fetchone()
    if row is None:
        return None
    return ident, dict(zip((column[0] for column in cursor.description), row))


def _rev(store: Any, ident: str, row: dict) -> str:
    """The memory's version: its content hash and its accepted-revision count.

    The hash is blind to vectors and use; the count moves on every accepted edit,
    so an edit that restores an earlier value is still a new version.
    """
    from kiro_crew._sqlite_compat import sqlite3
    from kiro_crew.memory_record_metadata import content_hash

    try:
        found = store.db.execute(
            "SELECT revision FROM memory_record_meta WHERE record_id = ?", (ident,)
        ).fetchone()
    except sqlite3.OperationalError as exc:
        # A store opened by an older binary may have no metadata table yet.
        if "no such table" not in str(exc):
            raise
        found = None
    return f"{content_hash(row)}:{found[0] if found else 0}"


#: The store's own random key for versions. It never leaves the store's database: a
#: reply carries only the keyed hash, so a version says nothing about the value, the
#: parts of it a reply redacts included.
_KEY_SQL: Final = (
    "CREATE TABLE IF NOT EXISTS memory_verdict_key (id INTEGER PRIMARY KEY CHECK (id = 1), "
    "key BLOB NOT NULL)"
)
#: The attribute a store object keeps its key under once read; it never changes.
_KEY_ATTR: Final = "_memory_verdict_key"


def strip_key(db: Any) -> None:
    """Drop the version key from a copy that leaves the host, inside the caller's
    transaction. Without it the copy shows ids without a version, which still rate."""
    db.execute("DROP TABLE IF EXISTS memory_verdict_key")


def ensure_key(store: Any) -> None:
    """Give *store* its version key if it has none. Blocking.

    Reads first, so a store that has its key writes nothing. The one write rolls
    back on any failure (a busy or read-only store), so the shared connection is
    never left inside a transaction; the store then shows ids without a version.
    """
    if key(store) is not None:
        return
    with store._db_lock:
        db = store.db
        # The first check gives up on a busy lock; now that it is held, read again.
        if key(store, db) is not None:
            return
        try:
            db.execute(_KEY_SQL)
            db.execute(
                "INSERT OR IGNORE INTO memory_verdict_key (id, key) VALUES (1, ?)",
                (secrets.token_bytes(32),),
            )
            db.commit()
        except BaseException:
            db.rollback()
            raise
        key(store, db)


def key(store: Any, db: Any = None) -> bytes | None:
    """*store*'s version key, or None while it has none. Read once per store object.

    *db* is a connection the caller already reads on (a recall's snapshot, or the
    store's own under ``_db_lock``); without one the store's is used if its lock is
    free at once, else None.
    """
    found = getattr(store, _KEY_ATTR, None)
    if isinstance(found, bytes):
        return found
    from kiro_crew._sqlite_compat import sqlite3

    def read(conn: Any) -> Any:
        try:
            return conn.execute("SELECT key FROM memory_verdict_key WHERE id = 1").fetchone()
        except sqlite3.OperationalError as exc:
            # Only a store that has no key yet; a read cut off at its deadline still raises.
            if "no such table" not in str(exc):
                raise
            return None

    if db is not None:
        row = read(db)
    else:
        # Never waits for a writer: a recall must answer within its deadline. While
        # another thread holds the lock this reply shows bare ids, which still rate.
        lock = store._db_lock
        if not lock.acquire(blocking=False):
            return None
        try:
            row = read(store.db)
        finally:
            lock.release()
    if row is None:
        return None
    secret = bytes(row[0])
    setattr(store, _KEY_ATTR, secret)
    return secret


def version(row: Any, secret: bytes | None) -> str:
    """The short version recall shows for *row*: a keyed hash of its value, or ``""``.

    Read from the same row recall shows, a fact's ``value_json`` or an episode's
    ``text``, so the line an agent reads and its version cannot come from two
    reads. Keyed with the store's own *secret*, so it carries no bits of the value.
    An edit of the value changes it, except once in 65,536 edits. ``""`` (no
    version shown) while the store has no key.
    """
    if not isinstance(row, dict) or not secret:
        return ""
    value = row.get("value_json")
    text = f"f\0{value}" if isinstance(value, str) else f"e\0{row.get('text') or ''}"
    digest = hmac.new(secret, text.encode("utf-8"), hashlib.sha256).hexdigest()
    return digest[:VERSION_CHARS]


def split_version(raw: str) -> tuple[str, str | None]:
    """*raw* without a trailing ``@<version>``, and that version, or *raw* and None."""
    text = raw.strip()
    closing = text.endswith("]")
    body = text[:-1] if closing else text
    head, at, tail = body.rpartition("@")
    tail = tail.lower()
    if at and len(tail) == VERSION_CHARS and all(c in "0123456789abcdef" for c in tail):
        return head + ("]" if closing else ""), tail
    return text, None


def find(store: Any, raw: Any) -> Target | None:
    """The live memory *raw* names in *store*, or None. The caller holds ``_db_lock``."""
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 600:
        return None
    for kind, record in _candidates(raw):
        if not record:
            continue
        found = _live_row(store, kind, record)
        if found is not None:
            return Target(
                found[0], _rev(store, found[0], found[1]), version(found[1], key(store, store.db))
            )
    return None


def _current(store: Any, ident: str) -> str | None:
    """The current ``rev`` of the live memory under table key *ident*, or None."""
    if ident.startswith("key:"):
        found = _live_row(store, "semantic", ident.removeprefix("key:"))
    else:
        found = _live_row(store, "episode", ident)
    return None if found is None else _rev(store, ident, found[1])


def _parse(stamp: Any) -> datetime | None:
    if not isinstance(stamp, str) or not stamp:
        return None
    try:
        value = datetime.fromisoformat(stamp)
    except ValueError:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _decay(since: Any, now: datetime) -> float:
    """The factor a sum written at *since* keeps at *now*; days clamped at 0."""
    then = _parse(since)
    if then is None:
        return 1.0
    days = max(0.0, (now - then).total_seconds() / 86400.0)
    return 0.5 ** (days / HALF_LIFE_DAYS)


def _row(db: Any, ident: str) -> dict | None:
    cursor = db.execute(
        f"SELECT {', '.join(_COLUMNS)} FROM memory_verdicts WHERE ident = ?", (ident,)
    )
    found = cursor.fetchone()
    return None if found is None else dict(zip(_COLUMNS, found))


def _apply(
    db: Any, target: Target, verdict: str, now: datetime, replaced_by: str | None = None
) -> str:
    """Write *verdict* on *target* inside the caller's transaction; the outcome."""
    today = now.date().isoformat()
    stamp = now.isoformat()
    old = _row(db, target.ident)
    if old is None or old["rev"] != target.rev:
        # No row yet, or one about another version of the memory: start from zero.
        old = {
            "helped": 0.0,
            "wrong": 0.0,
            "at": stamp,
            "helped_n": 0,
            "last_helped_at": None,
            "prev_helped_at": None,
            "last_verdict": "",
            "last_day": "",
        }
    helped, wrong = float(old["helped"]), float(old["wrong"])
    helped_n = int(old["helped_n"])
    last_helped_at, prev_helped_at = old["last_helped_at"], old["prev_helped_at"]
    outcome = RATED
    if old["last_day"] > today:
        # A clock that went back: the row already holds a later day's verdict.
        return ALREADY
    if old["last_day"] == today:
        if not (verdict == WRONG and old["last_verdict"] == HELPED):
            return ALREADY
        # The same day's helped is taken back: it was the row's one write today,
        # added to the sums as of ``at``.
        helped = max(0.0, helped - 1.0)
        helped_n = max(0, helped_n - 1)
        last_helped_at, prev_helped_at = prev_helped_at, None
        outcome = CHANGED
    keep = _decay(old["at"], now)
    helped, wrong = helped * keep, wrong * keep
    if verdict == HELPED:
        helped += 1.0
        helped_n += 1
        prev_helped_at, last_helped_at = last_helped_at, stamp
    else:
        wrong += 1.0
    db.execute(
        _UPSERT_SQL,
        (
            target.ident,
            target.rev,
            helped,
            wrong,
            stamp,
            helped_n,
            last_helped_at,
            prev_helped_at,
            verdict,
            today,
            replaced_by if verdict == WRONG else None,
        ),
    )
    return outcome


def rate(
    store: VectorMemoryStore,
    raw_id: Any,
    verdict: str,
    replaced_by: Any = None,
    *,
    now: datetime | None = None,
) -> dict[str, str]:
    """Record one verdict on the memory *raw_id* names, in one ``BEGIN IMMEDIATE``.

    Returns ``{"outcome": ...}`` (:data:`RATED`, :data:`CHANGED`, :data:`ALREADY`,
    :data:`NOT_FOUND`, or :data:`STALE` when *raw_id* carries a version recall
    showed before the value changed) and, for a ``wrong`` naming *replaced_by*,
    ``"replaced_by"`` (one of the same, :data:`STALE` included):
    what the named memory's counted ``helped`` did, or why it was not counted. The
    ``wrong`` itself is recorded either way. Blocking.
    """
    if verdict not in VERDICTS:
        raise ValueError("verdict must be helped or wrong")
    with store._db_lock:
        # At the store's own synchronous level: a rating the tool acknowledged survives
        # a power cut like any other memory write.
        return _rate_locked(store, store.db, raw_id, verdict, replaced_by, now)


def _resolve(store: Any, raw: Any) -> tuple[Target | None, str | None]:
    """The memory *raw* names and the ``@<version>`` it was read at, if it carries one.

    A key holds no ``@`` (``[a-z][a-z0-9_.]*``) and an episode id is a uuid, so a
    trailing ``@`` and four hex characters can only be a version.
    """
    if not isinstance(raw, str):
        return None, None
    bare, seen = split_version(raw)
    return find(store, bare), seen


def _rate_locked(
    store: Any, db: Any, raw_id: Any, verdict: str, replaced_by: Any, now: datetime | None
) -> dict[str, str]:
    """:func:`rate`'s one transaction; the caller holds ``_db_lock``."""
    named = verdict == WRONG and replaced_by not in (None, "")
    db.execute("BEGIN IMMEDIATE")
    # The day is read once the write transaction is held, so a call that waited for
    # the lock across UTC midnight counts on the day it writes.
    now = now or datetime.now(timezone.utc)
    try:
        target, seen = _resolve(store, raw_id)
        if target is None:
            db.rollback()
            return {"outcome": NOT_FOUND}
        if seen is not None and seen != target.shown:
            # The memory was edited after the agent read it: the verdict was about
            # a value the store has since replaced.
            db.rollback()
            return {"outcome": STALE}
        other: Target | None = None
        pointer = ""
        if named:
            other, other_seen = _resolve(store, replaced_by)
            if other is None:
                pointer = NOT_FOUND
            elif other_seen is not None and other_seen != other.shown:
                other, pointer = None, STALE
            elif other.ident == target.ident:
                other, pointer = None, SAME_MEMORY
        if not _exists(db):
            db.execute(_SCHEMA_SQL)
        outcome = _apply(db, target, verdict, now, other.ident if other else None)
        if other is not None and outcome != ALREADY:
            # The named memory holds the current value: it counts one helped
            # (RFC section 13.1), under its own daily cap.
            pointer = _apply(db, other, HELPED, now)
        db.commit()
    except BaseException:
        db.rollback()
        raise
    answer = {"outcome": outcome}
    if named and outcome != ALREADY:
        answer["replaced_by"] = pointer
    return answer


def read(
    store: VectorMemoryStore, idents: Any, *, now: datetime | None = None
) -> dict[str, dict[str, Any]]:
    """``ident -> verdict fields`` for each of *idents* with a verdict on its current version.

    The sums are decayed to *now*. A row about an older version of the memory, or
    about a memory that is deleted, reads as none. Blocking.
    """
    now = now or datetime.now(timezone.utc)
    wanted = list(dict.fromkeys(i for i in idents if isinstance(i, str) and i))
    out: dict[str, dict[str, Any]] = {}
    if not wanted:
        return out
    with store._db_lock:
        if not _exists(store.db):
            return out
        for ident in wanted:
            row = _row(store.db, ident)
            if row is None or _current(store, ident) != row["rev"]:
                continue
            keep = _decay(row["at"], now)
            out[ident] = {
                "helped": round(float(row["helped"]) * keep, 4),
                "wrong": round(float(row["wrong"]) * keep, 4),
                "helped_n": int(row["helped_n"]),
                "last_helped_at": row["last_helped_at"] or "",
                "last_verdict": row["last_verdict"],
                "last_day": row["last_day"],
                "replaced_by": row["replaced_by"] or "",
            }
    return out
