"""Copy jobs: one record per press of "Copy to…", kept in the TARGET store.

A job copies a selection of memories from one store into a bot's memory. The
gateway's scheduler (``dashboard.memory_copy_scheduler``) moves it on in small
steps with no page open, to the end; a page only sends Start and Undo and
reads views. Every decision is one guarded write in the target store, so a
lost reply, a second tab, a second process or a gateway crash all come down to
which version committed.

* **Start** (:func:`start`) records the selection, not its rows, in ONE target
  write transaction: the job row with its plan, and its press. It does not
  read, count or sort the source. A "select all matching" selection keeps its
  query and the source's cutoff (``memory_copy_source.pin``: per physical
  table, the rowid range there at Start), so memories added after Start are
  not part of the copy. Hand picks, and a graph box (frozen into ids at Start,
  so a later relayout cannot change it), are kept as a list instead. The press
  is idempotent by the client's action id.
* **A step** (:func:`advance`, :func:`undo_group`) names the job and its
  version *V*. A copy step is given the source rows it takes (read before any
  target transaction opens); then one short target write transaction, begun
  without waiting for another process's lock, checks the phase, *V*, the
  cursor and the store's copy epoch, writes each copy with its receipt (the
  revision hash plus the four facet columns the hash leaves out), moves the
  cursor and the counts on the job row, bumps *V* and commits once. A row that
  fails rolls back to its own SAVEPOINT and counts as failed; a retryable
  SQLite error rolls the whole step back.
* **Undo** names the job's *run* and the store's copy epoch the page showed, so
  a running copy can be undone too: the undo takes over (a new run), no copy
  step writes after it, and it removes what this copy wrote and nothing a
  writer changed since. A copy or an undo the system cannot take further ends
  (``ended`` / ``undo_ended``) with its reason and keeps Undo for what is left.
* **The copy epoch** (``memory_meta`` key ``copy_epoch``) is one value per
  target store that :func:`hold_file` changes on a backup restore and on a
  bot delete, ending every running job there. Every step checks it, and an
  Undo that names an older epoch is refused with the current view.
* **Actions** are computed on every read (:func:`view_actions`) from the job
  and the current check the caller passes (owner binding, V2 target,
  provider), so a page is never offered an Undo the server would refuse.

Every count lives on the job row and moves in the step that settles it, so a
status read costs the same whatever the copy's size.

Tables (additive, created by the first admitted :func:`start`; a build that
predates them opens the store and never reads them). None is ``WITHOUT
ROWID``: the outbound snapshot redactor drops a whole database holding a
table it cannot address by rowid.

* ``memory_copy_jobs``: one row per job: its plan, cursor and counts.
* ``memory_copy_job_slices``: a named selection's list, ``SLICE_IDS`` per row.
* ``memory_copy_job_items``: one row per copy the job made: its identity and
  receipt (revision and facets), plus the undo's outcome for it.
* ``memory_copy_job_actions``: every action id a Start accepted. Never pruned,
  so replaying a press whose job was pruned is refused instead of copying
  again. shortcut: one small row per press, never pruned; prune by age if a
  store ever holds very many.
* ``memory_copy_job_pairs``: the last number given to a copy of each
  (source, target), so a pair's numbering survives retention.

At most one job per (source, target) is running or undoing; a new copy of
that pair is refused until it finishes. Retention: Start deletes the
finished jobs of the same pair, except the latest one and any that still
holds copies an undo could remove.
"""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

from kiro_crew import memory_schema
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.memory_paths import database_writer

#: Ids one slice row of a named selection holds.
SLICE_IDS = 2000
#: The ``memory_meta`` keys of the store's copy epoch and why it last changed.
EPOCH_KEY = "copy_epoch"
EPOCH_REASON_KEY = "copy_epoch_reason"
#: The facet columns ``memory_edit._record``'s hash leaves out, kept with each
#: receipt so an undo keeps a copy whose facets were re-stamped since.
FACETS = ("surface", "crew", "scope", "session_key")
#: Seconds between two drops of a target's recall caches while a job writes to
#: it. A recall in between may miss a just-copied row (it has no vector yet) or
#: still rank a just-undone one; every job's end drops them at once.
CACHE_DROP_SECS = 30.0

LIVE_PHASES = ("running", "undoing")
#: ``ended`` / ``undo_ended``: a copy or an undo the system could not take to
#: its end, with ``reason``. Like done and undone they offer Undo for what is left.
FINISHED_PHASES = ("done", "undone", "ended", "undo_ended")
#: ``running`` / ``undoing`` -> the phase a stop with a reason ends it in.
_END_SQL = "CASE phase WHEN 'running' THEN 'ended' ELSE 'undo_ended' END"
#: Why a job ended before its end (``reason``).
#: ``bot_deleted`` and ``restored`` are set only by :func:`hold_file`.
REASONS = (
    "source_gone",
    "source_unavailable",
    "source_restored",
    "target_unavailable",
    "provider_active",
    "bot_deleted",
    "restored",
    "disk_full",
    "repeated_error",
)
#: A step's outcome per row, as the job row counts it.
OUTCOMES = ("copied", "existing", "kept_own", "deleted", "failed")

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS memory_copy_jobs ("
    "job_id TEXT PRIMARY KEY, action_id TEXT NOT NULL UNIQUE, request_digest TEXT NOT NULL, "
    "source_store TEXT NOT NULL, target_store TEXT NOT NULL, phase TEXT NOT NULL, "
    "version INTEGER NOT NULL DEFAULT 0, run INTEGER NOT NULL DEFAULT 1, reason TEXT, "
    "copy_reason TEXT, seq INTEGER, revision INTEGER NOT NULL DEFAULT 0, epoch TEXT, "
    "plan_json TEXT NOT NULL, cursor_json TEXT NOT NULL, "
    "span INTEGER NOT NULL DEFAULT 0, checked INTEGER NOT NULL DEFAULT 0, "
    "copied INTEGER NOT NULL DEFAULT 0, existing INTEGER NOT NULL DEFAULT 0, "
    "kept_own INTEGER NOT NULL DEFAULT 0, deleted INTEGER NOT NULL DEFAULT 0, "
    "failed INTEGER NOT NULL DEFAULT 0, "
    "undo_forgot INTEGER NOT NULL DEFAULT 0, undo_kept INTEGER NOT NULL DEFAULT 0, "
    "undo_absent INTEGER NOT NULL DEFAULT 0, undo_unchecked INTEGER NOT NULL DEFAULT 0, "
    "started_at TEXT NOT NULL, updated_at TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS memory_copy_job_slices ("
    "job_id TEXT NOT NULL, slice INTEGER NOT NULL, ids_json TEXT NOT NULL, "
    "PRIMARY KEY (job_id, slice))",
    "CREATE TABLE IF NOT EXISTS memory_copy_job_items ("
    "job_id TEXT NOT NULL, kind TEXT NOT NULL, id TEXT NOT NULL, "
    "copy_id TEXT NOT NULL, revision TEXT NOT NULL, "
    "undo TEXT, surface TEXT, crew TEXT, scope TEXT, session_key TEXT, "
    "PRIMARY KEY (job_id, kind, id))",
    # The copies no undo has reached yet, in undo order: each undo step reads
    # its next rows from here instead of stepping past every row done before.
    "CREATE INDEX IF NOT EXISTS memory_copy_job_items_undo_left "
    "ON memory_copy_job_items (job_id, kind, id) WHERE undo IS NULL",
    "CREATE TABLE IF NOT EXISTS memory_copy_job_actions ("
    "action_id TEXT PRIMARY KEY, request_digest TEXT NOT NULL, job_id TEXT NOT NULL, "
    "created_at TEXT NOT NULL)",
    # Who sent a job a ``memory.send`` card started: written with the job, read
    # once when it ends to tell the receiving bot (``told`` set in that read).
    "CREATE TABLE IF NOT EXISTS memory_copy_job_notes ("
    "job_id TEXT PRIMARY KEY, card_id TEXT NOT NULL, to_member TEXT NOT NULL, "
    "sender TEXT NOT NULL, told INTEGER NOT NULL DEFAULT 0)",
    "CREATE TABLE IF NOT EXISTS memory_copy_job_pairs ("
    "source_store TEXT NOT NULL, target_store TEXT NOT NULL, last_seq INTEGER NOT NULL, "
    "PRIMARY KEY (source_store, target_store))",
    # One running or undoing job per pair.
    "CREATE UNIQUE INDEX IF NOT EXISTS memory_copy_jobs_open_v3 "
    "ON memory_copy_jobs (source_store, target_store) "
    "WHERE phase IN ('running', 'undoing')",
)
#: Indexes on a target's ``memory_items`` that keep each copied episode's two
#: lookups (a copy of the same source episode; an episode with the same text)
#: from scanning every episode, which made a copy's cost grow with the square
#: of its size. Built by :func:`ensure_target_indexes` before a job's first
#: step, never inside Start. The text index serves the store's own exact-text
#: dedup (``text = ?``) too.
_TARGET_INDEXES = (
    (
        "idx_mi_copy_origin",
        "CREATE INDEX IF NOT EXISTS idx_mi_copy_origin ON memory_items "
        "(kind, json_extract(derived_from, '$.item_id')) "
        "WHERE kind = 'episode' AND json_valid(derived_from)",
    ),
    (
        "idx_mi_episode_text",
        "CREATE INDEX IF NOT EXISTS idx_mi_episode_text ON memory_items "
        "(kind, is_deleted, text) WHERE kind = 'episode'",
    ),
)

#: A ``memory_items`` row a copy job's undo forgot and nothing wrote since: still
#: forgotten, and its ``$.undone`` mark is the record revision that forget wrote.
#: Only such a row may be copied again over; any later write to the record (a
#: restore, an edit, the owner's own forget) moves the revision and voids it.
UNDONE_TOMBSTONE = (
    "is_deleted = 1 AND json_valid(derived_from) "
    "AND json_extract(derived_from, '$.undone') = "
    "(SELECT m.revision FROM memory_record_meta m WHERE m.record_id = memory_items.id)"
)

#: SQLite primary result codes that a later try can get past (BUSY, LOCKED,
#: IOERR, FULL): the work rolls back and stays pending instead of failing.
_RETRYABLE_CODES = {5, 6, 10, 13}
_BUSY_CODES = {5, 6}
_RETRYABLE_TEXT = (
    "database is locked",
    "database is busy",
    "disk i/o error",
    "database or disk is full",
)


class CopyJobError(ValueError):
    """A job request the record refuses, with a stable code and HTTP status.

    *job* is the job the refusal is about (the open one of the pair, or the
    job a stale command named), so the page re-renders it with its actions.
    *epoch* is the store's current copy epoch, for a refusal that names it.
    """

    def __init__(
        self,
        message: str,
        code: str,
        status: int = 409,
        job: dict | None = None,
        epoch: str | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.status = status
        self.job = job
        self.epoch = epoch


class StoreBusy(Exception):
    """Another writer holds the store's write lock, so the step did not begin."""


def _code(exc: BaseException) -> int | None:
    code = getattr(exc, "sqlite_errorcode", None)
    return code & 0xFF if isinstance(code, int) else None


def retryable(exc: BaseException) -> bool:
    """Whether *exc* is an SQLite error a later try can get past (busy, locked, I/O, full)."""
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    if _code(exc) in _RETRYABLE_CODES:
        return True
    return any(text in str(exc).lower() for text in _RETRYABLE_TEXT)


def busy(exc: BaseException) -> bool:
    """Whether *exc* only says another writer holds the lock: never a failed try."""
    if isinstance(exc, StoreBusy):
        return True
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    if _code(exc) in _BUSY_CODES:
        return True
    text = str(exc).lower()
    return "database is locked" in text or "database is busy" in text


def disk_full(exc: BaseException) -> bool:
    """Whether *exc* is SQLite's full disk (``SQLITE_FULL``)."""
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    return _code(exc) == 13 or "database or disk is full" in str(exc).lower()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def digest(source: str, selection: Any = None, items: list | None = None) -> str:
    """The request a Start names: the same action id must name the same request."""
    body = {"source": source, "selection": selection, "items": items}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


# ── schema ────────────────────────────────────────────────────────────────────


def _has(db: Any, kind: str, name: str) -> bool:
    return (
        db.execute(
            "SELECT 1 FROM sqlite_schema WHERE type = ? AND name = ?", (kind, name)
        ).fetchone()
        is not None
    )


def _has_table(db: Any, name: str) -> bool:
    return _has(db, "table", name)


def _read_epoch(db: Any) -> str:
    """The store's copy epoch, ``''`` when it has none yet (or no ``memory_meta``)."""
    if not _has_table(db, "memory_meta"):
        return ""
    row = db.execute("SELECT value FROM memory_meta WHERE key = ?", (EPOCH_KEY,)).fetchone()
    return row[0] if row else ""


def _write_epoch(db: Any, reason: str | None) -> str:
    """A new copy epoch (and why). Caller holds a write transaction."""
    db.execute(memory_schema.MEMORY_META_SQL)
    epoch, stamp = uuid.uuid4().hex, _now()
    rows = [(EPOCH_KEY, epoch, stamp)]
    if reason is not None:
        rows.append((EPOCH_REASON_KEY, reason, stamp))
    db.executemany(
        "INSERT INTO memory_meta (key, value, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT (key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        rows,
    )
    return epoch


def _ensure_epoch(db: Any) -> str:
    """The store's copy epoch, made now when it has none. Caller holds a write transaction."""
    return _read_epoch(db) or _write_epoch(db, None)


def migrate(db: Any) -> None:
    """Create *db*'s job tables in one committed transaction (tests and tools).

    Additive and idempotent: a build without copy jobs opens the store and
    never reads them. The product makes them only inside an admitted :func:`start`.
    """
    db.execute("BEGIN IMMEDIATE")
    try:
        _create_schema(db)
        db.commit()
    except Exception:
        if db.in_transaction:
            db.rollback()
        raise


def _create_schema(db: Any) -> None:
    """The job tables. Small and empty: cheap inside Start's own transaction."""
    for statement in _SCHEMA:
        db.execute(statement)


def ensure_schema(store: Any) -> None:
    """:func:`migrate` the store's connection, once per open store (tests and tools)."""
    if getattr(store, "_copy_jobs_migrated", False):
        return
    with store._db_lock:
        migrate(store.db)
    store._copy_jobs_migrated = True


def ensure_target_indexes(store: Any) -> bool:
    """Build the target's episode lookup indexes when it lacks them; ``True`` when built now.

    The scheduler calls this before a job's first step, off Start and off the
    event loop. On a store that already has them it only reads the schema. The
    first build reads every episode once under the write lock (measured for a
    smaller index: 0.52 s at 250,000 episodes), once per store.
    """
    if getattr(store, "_copy_indexes_ready", False):
        return False
    if store._lineage != memory_schema.LINEAGE_CREW:
        store._copy_indexes_ready = True
        return False
    with store._db_lock:
        db = store.db
        missing = [sql for name, sql in _TARGET_INDEXES if not _has(db, "index", name)]
        if missing:
            db.execute("BEGIN IMMEDIATE")
            try:
                for statement in missing:
                    db.execute(statement)
                db.commit()
            except Exception:
                if db.in_transaction:
                    db.rollback()
                raise
    store._copy_indexes_ready = True
    return bool(missing)


def _next_seq(db: Any, source: str, target: str) -> int:
    """The next number of a copy from *source* to *target*. Caller holds a write transaction."""
    row = db.execute(
        "SELECT last_seq FROM memory_copy_job_pairs WHERE source_store = ? AND target_store = ?",
        (source, target),
    ).fetchone()
    top = db.execute(
        "SELECT max(seq) FROM memory_copy_jobs WHERE source_store = ? AND target_store = ?",
        (source, target),
    ).fetchone()[0]
    number = max(row[0] if row else 0, top or 0) + 1
    db.execute(
        "INSERT INTO memory_copy_job_pairs (source_store, target_store, last_seq) "
        "VALUES (?, ?, ?) ON CONFLICT (source_store, target_store) "
        "DO UPDATE SET last_seq = excluded.last_seq",
        (source, target, number),
    )
    return number


def _present(db: Any) -> bool:
    """Whether *db* holds the job tables (a store that has been migrated)."""
    return _has_table(db, "memory_copy_jobs")


@contextmanager
def _reading(store: Any) -> Iterator[Any]:
    """One read snapshot, on a pooled read-only connection when the store has one.

    A pooled reader never waits for the store's writer lock, so a page's poll
    does not queue behind a step the scheduler is committing.
    """
    from kiro_crew import memory_edit as edit

    readers = getattr(store, "_readers", None)
    conn = readers.checkout() if readers is not None and readers.enabled else None
    if conn is None or readers is None:
        with store._db_lock, edit._read_snapshot(store):
            yield store.db
        return
    broken = True
    try:
        conn.execute("BEGIN")
        try:
            yield conn
        finally:
            conn.rollback()
        broken = False
    finally:
        readers.checkin(conn, broken=broken)


def _begin_now(db: Any) -> None:
    """``BEGIN IMMEDIATE`` without waiting: another process's write lock raises :class:`StoreBusy`.

    The scheduler holds the store's in-process lock while it begins, so a
    wait here would hold that bot's own turns too.
    """
    timeout = db.execute("PRAGMA busy_timeout").fetchone()[0]
    db.execute("PRAGMA busy_timeout=0")
    try:
        db.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError as exc:
        if busy(exc):
            raise StoreBusy(str(exc)) from exc
        raise
    finally:
        db.execute(f"PRAGMA busy_timeout={int(timeout)}")


@contextmanager
def _writing(store: Any) -> Iterator[Any]:
    """One ``BEGIN IMMEDIATE`` on the store's connection under its lock; commits on success."""
    db = store.db
    with store._db_lock:
        db.execute("BEGIN IMMEDIATE")
        try:
            yield db
            if db.in_transaction:
                db.commit()
        except Exception:
            if db.in_transaction:
                db.rollback()
            raise


# ── views and actions ─────────────────────────────────────────────────────────


#: ``check(source_or_None) -> reason | None``: the caller's live check of
#: whether a copy (with its source) or an undo (``None``) could run now.
Check = Callable[[str | None], str | None]


def removable(phase: str, undo: dict) -> int:
    """How many copies an Undo from *phase* would reach: the ones no undo reached
    yet, and after an undo the ones it could not check (they are tried again)."""
    return undo["left"] + (undo["unchecked"] if phase in ("undone", "undo_ended") else 0)


def view_actions(job: dict, *, check: Check | None, pair_busy: bool) -> list[str]:
    """The buttons that would succeed if pressed now: ``["undo"]`` or none.

    Undo stops a running copy and forgets what it made, or forgets what a
    finished job (done, undone, ended) made and still holds, unchanged since.
    *check* is the live check (``None`` means no route can open the store: no
    action), and *pair_busy* is True while another job of the same pair runs
    (the undo would hit the one-running-per-pair index).
    """
    if check is None or check(None) is not None:
        return []
    if job["phase"] == "running":
        return ["undo"]
    if job["phase"] not in FINISHED_PHASES or pair_busy:
        return []
    return ["undo"] if removable(job["phase"], job["undo"]) else []


_STATES = {
    "running": "copying",
    "undoing": "undoing",
    "done": "done",
    "undone": "undone",
    "ended": "ended",
    "undo_ended": "ended",
}


def _undo_counts(job: dict) -> dict:
    reached = job["undo_forgot"] + job["undo_kept"] + job["undo_absent"] + job["undo_unchecked"]
    return {
        "forgot": job["undo_forgot"],
        "kept": job["undo_kept"],
        "absent": job["undo_absent"],
        "unchecked": job["undo_unchecked"],
        "left": job["copied"] - reached,
    }


def _view(
    row: Any, *, epoch: str, check: Check | None, busy: dict, unbound: str | None = None
) -> dict:
    """A job as the page reads it, from its row alone.

    *unbound* is why Undo is off when no check can run (a store no bot binds)."""
    job = dict(row)
    plan = json.loads(job["plan_json"])
    undo = _undo_counts(job)
    span, checked = job["span"], job["checked"]
    view = {
        "job_id": job["job_id"],
        "action_id": job["action_id"],
        "source_store": job["source_store"],
        "target_store": job["target_store"],
        "phase": job["phase"],
        "reason": job.get("reason"),
        # Why the copy itself ended before its end, kept once an undo starts.
        "copy_reason": (
            job.get("copy_reason") if job["phase"] in ("undoing", "undone", "undo_ended") else None
        ),
        "epoch": job.get("epoch"),
        "store_epoch": epoch,
        "version": job["version"],
        "run": job["run"],
        "seq": job["seq"],
        "revision": job["revision"],
        # How far the copy got through what it reads: rowids of its cutoff
        # range, or entries of a named list. Not a count of memories.
        "checked": checked,
        "span": span,
        "percent": min(100, checked * 100 // span) if span else 100,
        # A "select all matching" copy reads only what was there at Start.
        "cutoff": plan["mode"] == "rows",
        "copied": job["copied"],
        "existing": job["existing"],
        "kept_own": job["kept_own"],
        "deleted": job["deleted"],
        "failed": job["failed"],
        "undo": undo,
        "started_at": job["started_at"],
        "updated_at": job["updated_at"],
    }
    pair = (job["source_store"], job["target_store"])
    pair_busy = any(other != job["job_id"] for other in busy.get(pair, ())) if busy else False
    # Why Undo is missing from a finished job that still holds copies: the
    # target cannot be written now (a provider, a memory no bot uses).
    blocked = None
    if job["phase"] in FINISHED_PHASES and removable(job["phase"], undo):
        blocked = check(None) if check is not None else unbound
    view["blocked"] = blocked
    view["pair_busy"] = pair_busy
    view["state"] = _STATES[job["phase"]]
    view["actions"] = view_actions(view, check=check, pair_busy=pair_busy)
    return view


def _busy_pairs(db: Any) -> dict:
    """``{(source, target): {job_id, ...}}`` of every running or undoing job."""
    out: dict = {}
    for job_id, source, target in db.execute(
        "SELECT job_id, source_store, target_store FROM memory_copy_jobs "
        "WHERE phase IN ('running', 'undoing')"
    ).fetchall():
        out.setdefault((source, target), set()).add(job_id)
    return out


def _views(db: Any, rows: list, check: Check | None, unbound: str | None = None) -> list[dict]:
    epoch, live = _read_epoch(db), _busy_pairs(db)
    return [_view(row, epoch=epoch, check=check, busy=live, unbound=unbound) for row in rows]


def store_epoch(store: Any) -> str:
    """The store's current copy epoch (``''`` before the first copy). Reads only."""
    with _reading(store) as db:
        return _read_epoch(db)


def get(store: Any, job_id: str, check: Check | None = None) -> dict | None:
    with _reading(store) as db:
        if not _present(db):
            return None
        row = db.execute("SELECT * FROM memory_copy_jobs WHERE job_id = ?", (job_id,)).fetchone()
        return None if row is None else _views(db, [row], check)[0]


def jobs(store: Any, *, source: str | None = None, check: Check | None = None) -> list[dict]:
    """Every job this store keeps (from *source* only, when given), newest first."""
    with _reading(store) as db:
        if not _present(db):
            return []
        where, params = ("WHERE source_store = ? ", (source,)) if source is not None else ("", ())
        rows = db.execute(
            f"SELECT * FROM memory_copy_jobs {where}ORDER BY updated_at DESC, job_id", params
        ).fetchall()
        return _views(db, rows, check)


def header(store: Any, job_id: str) -> dict | None:
    """The job's own row with its plan and cursor decoded (what the scheduler reads)."""
    with _reading(store) as db:
        if not _present(db):
            return None
        row = db.execute("SELECT * FROM memory_copy_jobs WHERE job_id = ?", (job_id,)).fetchone()
        if row is None:
            return None
        head = dict(row)
        head["plan"] = json.loads(head.pop("plan_json"))
        head["cursor"] = json.loads(head.pop("cursor_json"))
        return {**head, "store_epoch": _read_epoch(db)}


def _require_header(store: Any, job_id: str) -> dict:
    found = header(store, job_id)
    if found is None:
        raise CopyJobError("This copy is not kept.", "copy_job_not_found", 404)
    return found


def _open_file(db_path: Path) -> Any:
    from kiro_crew.sqlite_uri import read_only_uri

    conn = sqlite3.connect(read_only_uri(db_path.resolve()), uri=True, timeout=1)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=1")
    return conn


def headers(db_path: Path) -> list[dict]:
    """The job headers in the store file at *db_path*, read-only, without opening the store.

    The scheduler's discovery. Returns ``[]`` for a file that is absent or
    holds no jobs of this shape.
    """
    if not db_path.is_file():
        return []
    conn = _open_file(db_path)
    try:
        if not _has_table(conn, "memory_copy_jobs"):
            return []
        return [
            dict(row)
            for row in conn.execute(
                "SELECT job_id, source_store, phase, run, updated_at FROM memory_copy_jobs"
            ).fetchall()
        ]
    finally:
        conn.close()


def jobs_in_file(db_path: Path, source: str | None = None) -> list[dict]:
    """The views of the jobs in a store file no route may open (a deleted bot's kept
    memory), read-only. They offer no action: nothing can run there."""
    if not db_path.is_file():
        return []
    conn = _open_file(db_path)
    try:
        if not _present(conn):
            return []
        conn.execute("BEGIN")
        where, params = ("WHERE source_store = ? ", (source,)) if source is not None else ("", ())
        rows = conn.execute(
            f"SELECT * FROM memory_copy_jobs {where}ORDER BY updated_at DESC, job_id", params
        ).fetchall()
        # Its copies stay until a new bot takes over that memory; Undo comes back then.
        return _views(conn, rows, None, unbound="bot_deleted")
    finally:
        conn.close()


# ── Start ─────────────────────────────────────────────────────────────────────


def _known_press(db: Any, action_id: str, request_digest: str) -> Any:
    """The job row a press already made, or ``None`` for a new press. Refuses a
    reused or pruned action id. Caller holds a transaction."""
    found = db.execute(
        "SELECT * FROM memory_copy_jobs WHERE action_id = ?", (action_id,)
    ).fetchone()
    action = db.execute(
        "SELECT request_digest FROM memory_copy_job_actions WHERE action_id = ?", (action_id,)
    ).fetchone()
    digests = {row["request_digest"] for row in (found, action) if row is not None}
    if digests - {request_digest}:
        raise CopyJobError(
            "This copy request reuses another copy's action id.", "copy_job_action_reused", 400
        )
    if found is None and action is not None:
        raise CopyJobError(
            "This copy finished earlier and is no longer kept, so it was not started again. "
            "Select the memories and copy again to start a new copy.",
            "copy_job_action_pruned",
        )
    return found


def find_press(
    store: Any, action_id: str, request_digest: str, check: Check | None = None
) -> dict | None:
    """The job a press already made, before anything reads the source. Reads only.

    Returns ``None`` for a new press; refuses a reused or pruned action id.
    So a retried press (a lost reply, a second tab) is answered even when the
    source is gone since.
    """
    with _reading(store) as db:
        if not _present(db):
            # A store that never held a copy knows no press, and a read never
            # creates the tables: only an admitted Start does (:func:`start`).
            return None
        found = _known_press(db, action_id, request_digest)
        return None if found is None else _views(db, [found], check)[0]


def _write_slices(db: Any, job_id: str, entries: list) -> None:
    db.executemany(
        "INSERT INTO memory_copy_job_slices (job_id, slice, ids_json) VALUES (?, ?, ?)",
        [
            (
                job_id,
                number,
                json.dumps(entries[offset : offset + SLICE_IDS], separators=(",", ":")),
            )
            for number, offset in enumerate(range(0, len(entries), SLICE_IDS))
        ],
    )


def _prune(db: Any, source: str, target: str) -> None:
    """Retention: the latest finished job of the pair stays, and so does any that
    still holds copies an undo could remove; others go. Press records stay."""
    keep = db.execute(
        "SELECT job_id FROM memory_copy_jobs WHERE source_store = ? AND target_store = ? "
        f"AND phase IN {FINISHED_PHASES} ORDER BY updated_at DESC, job_id DESC LIMIT 1",
        (source, target),
    ).fetchone()
    for (old,) in db.execute(
        "SELECT job_id FROM memory_copy_jobs j WHERE source_store = ? AND target_store = ? "
        f"AND phase IN {FINISHED_PHASES} AND job_id <> ? "
        "AND NOT EXISTS (SELECT 1 FROM memory_copy_job_items i "
        "WHERE i.job_id = j.job_id AND (i.undo IS NULL OR i.undo = 'unchecked'))",
        (source, target, keep[0] if keep else ""),
    ).fetchall():
        for table in ("memory_copy_job_items", "memory_copy_job_slices", "memory_copy_jobs"):
            db.execute(f"DELETE FROM {table} WHERE job_id = ?", (old,))


def rows_plan(query: dict, exclude: list, cutoff: dict, now: str) -> tuple[dict, dict, int]:
    """A "select all matching" job's plan, first cursor and span.

    *cutoff* is ``memory_copy_source.pin``'s answer: every table's range is
    read from just above its *lo* up to its *hi*.
    """
    plan = {"mode": "rows", "query": query, "exclude": exclude, "now": now, "cutoff": cutoff}
    tables = cutoff["tables"]
    cursor = {name: table["lo"] for name, table in tables.items()}
    span = sum(table["hi"] - table["lo"] for table in tables.values())
    return plan, cursor, span


def named_plan(query: dict | None, exclude: list, total: int, now: str) -> tuple[dict, dict, int]:
    """A named job's plan (hand picks: no query; a frozen box: its query), cursor and span."""
    plan = {"mode": "named", "query": query, "exclude": exclude, "now": now}
    return plan, {"named": 0}, total


def start(
    store: Any,
    *,
    source: str,
    target: str,
    action_id: str,
    request_digest: str,
    plan: tuple[dict, dict, int],
    entries: list | None = None,
    epoch: str,
    check: Check | None = None,
    note: dict | None = None,
) -> dict:
    """Admit one press: the job and its press in ONE transaction, reading no source row.

    *note* (``card_id``, ``to``, ``sender``) is written with the job when a
    ``memory.send`` card's Send started it (:func:`take_note`).

    *plan* is :func:`rows_plan` or :func:`named_plan`'s answer; *entries* is a
    named plan's list (``[kind | None, id]``). A source with nothing in range
    is refused. The same press seen before returns its job unchanged. *epoch*
    is the store's copy epoch the page saw: a press that names another one
    (the store was restored or its bot deleted since) is refused with the
    current epoch. While another job of the pair runs or undoes, the press is
    refused with that job.
    """
    body, cursor, span = plan
    if span <= 0:
        raise CopyJobError(
            "Nothing in the source matches this selection now, so nothing was copied.",
            "copy_nothing_matched",
        )
    job_id = uuid.uuid4().hex
    with _writing(store) as db:
        # The tables are made in this same transaction, so a press refused
        # below (a running pair, a changed epoch) rolls them back too.
        _create_schema(db)
        found = _known_press(db, action_id, request_digest)
        if found is not None:
            return _views(db, [found], check)[0]
        # The running copy of the pair first: a second tab that read the same
        # epoch before the first copy made one is shown that copy, not "changed".
        other = db.execute(
            "SELECT * FROM memory_copy_jobs WHERE source_store = ? AND target_store = ? "
            f"AND phase IN {LIVE_PHASES}",
            (source, target),
        ).fetchone()
        if other is not None:
            raise CopyJobError(
                "Another copy from this memory to that bot is still running.",
                "copy_job_unfinished",
                job=_views(db, [other], check)[0],
            )
        current = _read_epoch(db)
        if epoch != current:
            raise CopyJobError(
                "This memory changed since the page loaded it. Nothing was copied.",
                "copy_epoch_changed",
                epoch=current,
            )
        current = _ensure_epoch(db)
        _prune(db, source, target)
        stamp = body["now"]
        db.execute(
            "INSERT INTO memory_copy_jobs (job_id, action_id, request_digest, source_store, "
            "target_store, phase, version, started_at, updated_at, run, seq, revision, "
            "plan_json, cursor_json, span, epoch) "
            "VALUES (?, ?, ?, ?, ?, 'running', 1, ?, ?, 1, ?, 1, ?, ?, ?, ?)",
            (
                job_id,
                action_id,
                request_digest,
                source,
                target,
                stamp,
                stamp,
                _next_seq(db, source, target),
                json.dumps(body, separators=(",", ":"), ensure_ascii=False),
                json.dumps(cursor, separators=(",", ":")),
                span,
                current,
            ),
        )
        if entries:
            _write_slices(db, job_id, entries)
        db.execute(
            "INSERT INTO memory_copy_job_actions (action_id, request_digest, job_id, created_at) "
            "VALUES (?, ?, ?, ?)",
            (action_id, request_digest, job_id, stamp),
        )
        if note is not None:
            db.execute(
                "INSERT INTO memory_copy_job_notes (job_id, card_id, to_member, sender) "
                "VALUES (?, ?, ?, ?)",
                (job_id, str(note["card_id"]), str(note["to"]), str(note["sender"])),
            )
        row = db.execute("SELECT * FROM memory_copy_jobs WHERE job_id = ?", (job_id,)).fetchone()
        return _views(db, [row], check)[0]


def take_note(store: Any, job_id: str) -> dict | None:
    """The sender note of *job_id* not yet told, marked told in the same write; else ``None``."""
    with _writing(store) as db:
        if not _has_table(db, "memory_copy_job_notes"):
            return None
        row = db.execute(
            "SELECT card_id, to_member, sender FROM memory_copy_job_notes "
            "WHERE job_id = ? AND told = 0",
            (job_id,),
        ).fetchone()
        if row is None:
            return None
        db.execute("UPDATE memory_copy_job_notes SET told = 1 WHERE job_id = ?", (job_id,))
        return {"card_id": row[0], "to": row[1], "sender": row[2]}


def note_card(store: Any, job_id: str) -> str | None:
    """The card id of *job_id*'s sender note, told or not; ``None`` without one. Read-only."""
    with _reading(store) as db:
        if not _has_table(db, "memory_copy_job_notes"):
            return None
        row = db.execute(
            "SELECT card_id FROM memory_copy_job_notes WHERE job_id = ?", (job_id,)
        ).fetchone()
        return None if row is None else str(row[0])


def ended_sends(db_path: Path) -> list[dict]:
    """Every finished job in the file at *db_path* that a ``memory.send`` card started. Read-only.

    Each row carries what settles its card (``memory_send_notice.send_end``): the
    phase, the copy's failed rows and reason, the undo counts, the run and the
    store's copy epoch. Whatever ended the job (the scheduler, a hold, a restore
    or a bot delete at startup, an Undo from the Memory page), its card is
    settled from this. The store is not opened, so a store no route may open is
    read too.
    """
    if not db_path.is_file():
        return []
    conn = _open_file(db_path)
    try:
        if not _has_table(conn, "memory_copy_jobs") or not _has_table(
            conn, "memory_copy_job_notes"
        ):
            return []
        epoch = _read_epoch(conn)
        return [
            {**dict(row), "store_epoch": epoch}
            for row in conn.execute(
                "SELECT j.job_id, j.target_store, j.phase, j.run, j.failed, j.reason, "
                "j.copied, j.undo_forgot, j.undo_kept, j.undo_absent, j.undo_unchecked, "
                "n.card_id FROM memory_copy_jobs j "
                "JOIN memory_copy_job_notes n ON n.job_id = j.job_id "
                f"WHERE j.phase IN {FINISHED_PHASES}"
            ).fetchall()
        ]
    finally:
        conn.close()


def undo_left(job: dict) -> int:
    """How many of *job*'s copies an Undo did not reach or could not check (its row)."""
    return removable(job["phase"], _undo_counts(job))


#: Every copy a job made, with the receipt an undo checks it against.
_ITEMS_SQL = (
    "SELECT kind, id, copy_id, revision, surface, crew, scope, session_key "
    "FROM memory_copy_job_items WHERE job_id = ?"
)


def live_copies(store: Any, job_id: str, *, as_written: bool = True) -> int:
    """How many of *job_id*'s copies are in *store* now, by default as the job wrote them.

    A copy an undo forgot, one deleted since, and one edited since are not
    counted: the same check an undo makes before it forgets a copy. With
    ``as_written=False`` a copy edited since counts too, known by the job its
    provenance names (:func:`_copied_by`): an undo keeps it (``kept``). A row
    written at the same key after the copy was deleted is the receiver's own.
    """
    from kiro_crew import memory_edit as edit

    with store._db_lock, edit._read_snapshot(store):
        db = store.db
        if not _has_table(db, "memory_copy_job_items"):
            return 0
        wrote = {(r["kind"], r["copy_id"]): r for r in db.execute(_ITEMS_SQL, (job_id,))}
        if not wrote:
            return 0
        rows = edit._rows(store, edit._query({}), list(wrote))
        return sum(
            1
            for row in rows
            if (row["kind"], row["id"]) in wrote
            and (
                (not as_written and _copied_by(row, job_id))
                or _unchanged(store, row, wrote[(row["kind"], row["id"])])
            )
        )


def _copied_by(row: Any, job_id: str) -> bool:
    """Whether *row*'s provenance names copy job *job_id*, edited since or not.

    The crew lineage keeps a copy's provenance on its row (``derived_from``): an
    edit or a restore leaves it, and a fact written again at a deleted key no
    longer names this job. Off that lineage the row carries none, so only a copy
    as the job wrote it is known there.
    """
    try:
        origin = json.loads(row["derived_from"] or "null")
    except (TypeError, ValueError):
        return False
    return isinstance(origin, dict) and origin.get("copy_job") == job_id


# ── Undo ──────────────────────────────────────────────────────────────────────

_SET = "version = version + 1, revision = revision + 1, updated_at = ?"


def _pair_busy(store: Any, job_id: str, check: Check | None) -> CopyJobError:
    with _reading(store) as db:
        row = db.execute("SELECT * FROM memory_copy_jobs WHERE job_id = ?", (job_id,)).fetchone()
        other = db.execute(
            "SELECT * FROM memory_copy_jobs WHERE source_store = ? AND target_store = ? "
            f"AND phase IN {LIVE_PHASES}",
            (row["source_store"], row["target_store"]),
        ).fetchone()
        view = _views(db, [other], check)[0] if other is not None else None
    return CopyJobError(
        "Another copy from this memory to that bot is still running.",
        "copy_job_unfinished",
        job=view,
    )


def start_undo(store: Any, job_id: str, run: int, epoch: str, check: Check | None = None) -> dict:
    """Forget the job's unchanged copies, from the *run* the page showed.

    From a running copy (it stops: no step of it writes after this commits) or
    a finished job (done, undone or ended) that still holds copies; after an
    undo, the copies it could not check are tried again. Named by run, not by
    the version every step moves, so an Undo pressed while the copy runs is not
    refused for the steps committed since the page read it. A job whose run
    moved on (an Undo already began) starts nothing (``stale``). The start
    begins a new run.
    """
    _require_header(store, job_id)  # also: a store with no job tables has no such job
    try:
        with _writing(store) as db:
            row = db.execute(
                "SELECT * FROM memory_copy_jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
            if row is None:
                raise CopyJobError("This copy is not kept.", "copy_job_not_found", 404)
            if epoch != _read_epoch(db):
                raise CopyJobError(
                    "This memory changed since the page loaded it, so nothing changed.",
                    "copy_epoch_changed",
                    job=_views(db, [row], check)[0],
                    epoch=_read_epoch(db),
                )
            if row["run"] != run or row["phase"] not in ("running", *FINISHED_PHASES):
                return {**_views(db, [row], check)[0], "stale": True}
            retried = 0
            if row["phase"] in ("undone", "undo_ended"):
                retried = db.execute(
                    "UPDATE memory_copy_job_items SET undo = NULL "
                    "WHERE job_id = ? AND undo = 'unchecked'",
                    (job_id,),
                ).rowcount
            # ``reason`` is why the current phase ended; the copy's own end stays.
            db.execute(
                "UPDATE memory_copy_jobs SET phase = 'undoing', "
                "copy_reason = CASE WHEN phase = 'ended' THEN reason ELSE copy_reason END, "
                f"undo_unchecked = undo_unchecked - ?, reason = NULL, run = run + 1, {_SET} "
                "WHERE job_id = ?",
                (retried, _now(), job_id),
            )
            row = db.execute(
                "SELECT * FROM memory_copy_jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
            return _views(db, [row], check)[0]
    except sqlite3.IntegrityError:
        raise _pair_busy(store, job_id, check) from None


# ── the scheduler's own stops ─────────────────────────────────────────────────


def end_run(store: Any, job_id: str, run: int, reason: str) -> dict:
    """The scheduler's end of a job it cannot take further: only on the *run* it was trying.

    A copy becomes ``ended``, an undo ``undo_ended``, with *reason*; both keep
    Undo for what is left. Named by run, not version, because a step may have
    committed meanwhile; an Undo pressed since began a newer run, which this
    never ends. Returns the header with ``stale`` when nothing moved.
    """
    if reason not in REASONS:
        raise ValueError(f"unknown stop reason {reason!r}")
    _require_header(store, job_id)
    with _writing(store) as db:
        moved = db.execute(
            f"UPDATE memory_copy_jobs SET phase = {_END_SQL}, {_SET}, reason = ? "
            "WHERE job_id = ? AND run = ? AND phase IN ('running', 'undoing')",
            (_now(), reason, job_id, run),
        ).rowcount
    drop_caches(store, force=True)
    head = _require_header(store, job_id)
    return {**head, "stale": True} if moved != 1 else head


@database_writer
def end_run_in_file(db_path: Path, job_id: str, run: int, reason: str) -> dict:
    """:func:`end_run` on a store file no route may open (no living bot binds it now)."""
    if reason not in REASONS:
        raise ValueError(f"unknown stop reason {reason!r}")
    # A connect would create an empty store file where none exists.
    if not db_path.is_file():
        raise CopyJobError("This copy is not kept.", "copy_job_not_found", 404)
    conn = sqlite3.connect(str(db_path), timeout=5)
    try:
        conn.row_factory = sqlite3.Row
        if not _has_table(conn, "memory_copy_jobs"):
            raise CopyJobError("This copy is not kept.", "copy_job_not_found", 404)
        conn.execute("BEGIN IMMEDIATE")
        try:
            moved = conn.execute(
                f"UPDATE memory_copy_jobs SET phase = {_END_SQL}, {_SET}, reason = ? "
                "WHERE job_id = ? AND run = ? AND phase IN ('running', 'undoing')",
                (_now(), reason, job_id, run),
            ).rowcount
            row = conn.execute(
                "SELECT phase FROM memory_copy_jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
            conn.commit()
        except Exception:
            if conn.in_transaction:
                conn.rollback()
            raise
        if row is None:
            raise CopyJobError("This copy is not kept.", "copy_job_not_found", 404)
        return {"job_id": job_id, "phase": row["phase"], "stale": moved != 1}
    finally:
        conn.close()


@database_writer
def hold_file(db_path: Path, reason: str) -> int:
    """A restore or a bot delete: give the store file at *db_path* a new copy epoch.

    In one transaction: a new ``copy_epoch`` (and why), and every running copy
    or undo ended with *reason* and a new run, keeping Undo for what is left.
    An Undo a page sent before names the old epoch and is refused. Never
    creates a store file. Returns how many jobs it ended. Restore runs it at
    startup, with the store closed in every process; delete waits up to 5 s
    for the store's write lock, far above one step's.
    """
    if reason not in ("bot_deleted", "restored"):
        raise ValueError(f"unknown epoch reason {reason!r}")
    if not db_path.is_file():
        return 0
    conn = sqlite3.connect(str(db_path), timeout=5)
    try:
        if not _has_table(conn, "memory_meta") and not _has_table(conn, "memory_copy_jobs"):
            return 0  # Not a memory store this build knows: nothing to fence.
        conn.execute("BEGIN IMMEDIATE")
        try:
            _write_epoch(conn, reason)
            moved = 0
            if _has_table(conn, "memory_copy_jobs"):
                moved = conn.execute(
                    f"UPDATE memory_copy_jobs SET phase = {_END_SQL}, reason = ?, "
                    f"run = run + 1, {_SET} WHERE phase IN ('running', 'undoing')",
                    (reason, _now()),
                ).rowcount
            conn.commit()
        except Exception:
            if conn.in_transaction:
                conn.rollback()
            raise
        return moved
    finally:
        conn.close()


# ── steps ─────────────────────────────────────────────────────────────────────


def _group_fatal(db: Any, exc: BaseException) -> bool:
    """Whether *exc* ends the whole step, not just its row."""
    if not db.in_transaction:
        return True  # SQLite already rolled the transaction back (an I/O error does this).
    return retryable(exc)


def _item_id(kind: str, copy_id: str) -> str:
    return copy_id if kind == "episode" else memory_schema.semantic_item_id(copy_id)


def _facets(store: Any, kind: str, copy_id: str) -> tuple | None:
    """The copy's four unhashed facet columns as stored now; ``None`` off the crew lineage."""
    if store._lineage != memory_schema.LINEAGE_CREW:
        return None
    row = store.db.execute(
        f"SELECT {', '.join(FACETS)} FROM memory_items WHERE id = ?", (_item_id(kind, copy_id),)
    ).fetchone()
    return None if row is None else tuple(row)


def named_entries(store: Any, job: dict, limit: int) -> list:
    """The next *limit* entries of a named job's list, from its cursor (reads only)."""
    at = job["cursor"]["named"]
    number, offset = divmod(at, SLICE_IDS)
    with _reading(store) as db:
        rows = db.execute(
            "SELECT ids_json FROM memory_copy_job_slices WHERE job_id = ? AND slice >= ? "
            "ORDER BY slice LIMIT 2",
            (job["job_id"], number),
        ).fetchall()
    entries = [entry for (ids,) in rows for entry in json.loads(ids)]
    return entries[offset : offset + limit]


def drop_caches(store: Any, *, episodes: bool = False, semantic: bool = False, force: bool = False):
    """Drop the store's recall caches a job's writes made stale: at most every
    ``CACHE_DROP_SECS``, and at once with *force* (a job's end).

    Dropping them on every step made nearly every recall during a copy rebuild
    its scoring set from every episode.
    """
    pending = getattr(store, "_copy_stale", None) or set()
    if episodes:
        pending.add("episodes")
    if semantic:
        pending.add("semantic")
    store._copy_stale = pending
    if not pending:
        return
    now = time.monotonic()
    if not force and now - getattr(store, "_copy_dropped_at", 0.0) < CACHE_DROP_SECS:
        return
    if "episodes" in pending:
        store.invalidate_episode_content()
    if "semantic" in pending:
        # This connection's own writes do not move data_version, so the
        # resident scoring snapshot is dropped here, as the bulk edit does.
        store.invalidate_semantic_content()
    store._copy_stale = set()
    store._copy_dropped_at = now


def _run_after(after: list) -> None:
    for step in after:
        # Audit and per-key cache work only: the copies are committed either way.
        try:
            step()
        except Exception:  # noqa: BLE001 - best effort, as the store's own event log is
            pass


#: A step's plan: the rows to copy, where the cursor ends, how far that is, and
#: how many selected rows were forgotten at the source after Start.
Step = dict
#: An outcome of copying one row: ``{"state": one of OUTCOMES}``.
Outcome = dict


def advance(
    store: Any,
    job_id: str,
    version: int,
    *,
    step: Step,
    read_row: Callable[[str, str], Any],
    copy_row: Callable[[str, str, Any, list, Callable[[str, str, str], None]], Outcome],
) -> dict:
    """Write one copy step, if *version* and the cursor are still the job's.

    *step* is ``{"from": cursor, "rows": [(kind, id)], "cursor": cursor,
    "checked": n, "deleted": n}``, chosen from the source by the caller from
    the cursor it read (``from``). *read_row* reads one source row with no
    target transaction open; *copy_row* writes it inside the step's
    transaction. A stale version, a moved cursor or a changed epoch writes
    nothing and returns the header with ``stale``. Another writer's lock
    raises :class:`StoreBusy` before anything is written. The header carries
    ``held``: the seconds the step held the write lock.
    """
    payloads = [(kind, identity, read_row(kind, identity)) for kind, identity in step["rows"]]
    after: list[Callable[[], None]] = []
    counts = dict.fromkeys(OUTCOMES, 0)
    counts["deleted"] = step["deleted"]
    episodes = semantic = False
    db = store.db
    with store._db_lock:
        _begin_now(db)
        began = time.monotonic()
        try:
            row = db.execute(
                "SELECT * FROM memory_copy_jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
            if (
                row is None
                or row["phase"] != "running"
                or row["version"] != version
                or json.loads(row["cursor_json"]) != step["from"]
                or row["epoch"] != _read_epoch(db)
            ):
                db.rollback()
                return {**_require_header(store, job_id), "stale": True}
            for kind, identity, payload in payloads:
                receipt: dict[str, str] = {}

                def on_receipt(_kind: str, copy_id: str, revision: str) -> None:
                    receipt.update(copy_id=copy_id, revision=revision)

                db.execute("SAVEPOINT memory_copy_row")
                try:
                    outcome = copy_row(kind, identity, payload, after, on_receipt)
                    if outcome["state"] == "copied" and not receipt:
                        raise RuntimeError("a copy without its undo receipt")
                    if outcome["state"] == "copied":
                        db.execute(
                            "INSERT INTO memory_copy_job_items (job_id, kind, id, copy_id, "
                            "revision, surface, crew, scope, session_key) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (
                                job_id,
                                kind,
                                identity,
                                receipt["copy_id"],
                                receipt["revision"],
                                *(_facets(store, kind, receipt["copy_id"]) or (None,) * 4),
                            ),
                        )
                    db.execute("RELEASE memory_copy_row")
                except Exception as exc:
                    if _group_fatal(db, exc):
                        raise
                    db.execute("ROLLBACK TO memory_copy_row")
                    db.execute("RELEASE memory_copy_row")
                    outcome = {"state": "failed"}
                counts[outcome["state"]] += 1
                if outcome["state"] == "copied":
                    episodes = episodes or kind == "episode"
                    semantic = semantic or kind != "episode"
            done = step["checked"] >= row["span"]
            db.execute(
                "UPDATE memory_copy_jobs SET cursor_json = ?, checked = ?, "
                "copied = copied + ?, existing = existing + ?, kept_own = kept_own + ?, "
                "deleted = deleted + ?, failed = failed + ?, "
                f"phase = CASE WHEN ? THEN 'done' ELSE phase END, {_SET} WHERE job_id = ?",
                (
                    json.dumps(step["cursor"], separators=(",", ":")),
                    step["checked"],
                    *(counts[name] for name in OUTCOMES),
                    1 if done else 0,
                    _now(),
                    job_id,
                ),
            )
            db.commit()
            held = time.monotonic() - began
        except Exception:
            if db.in_transaction:
                db.rollback()
            raise
    _run_after(after)
    drop_caches(store, episodes=episodes, semantic=semantic, force=done)
    return {**_require_header(store, job_id), "held": held}


def _current_rows(store: Any, wrote: dict, outcome: dict) -> list[dict]:
    """The copies' rows as they are now, for the undo's revision check.

    When the read fails on one row, each copy is read alone and a copy that
    cannot be read is marked ``unchecked`` and left in place. A retryable
    SQLite error is raised, so the step rolls back and stays pending.
    """
    from kiro_crew import memory_edit as edit

    if not wrote:
        return []
    try:
        rows = list(edit._rows(store, edit._query({}), list(wrote)))
    except Exception as exc:
        if retryable(exc) or not store.db.in_transaction:
            raise
        rows = []
        for identity in wrote:
            try:
                rows.extend(edit._rows(store, edit._query({}), [identity]))
            except Exception as one:
                if retryable(one) or not store.db.in_transaction:
                    raise
                outcome[identity] = "unchecked"
    return [row for row in rows if (row["kind"], row["id"]) in wrote]


def _unchanged(store: Any, before: dict, receipt: Any) -> bool:
    """Whether the copy is still what this job wrote: same revision hash and the
    same four facet columns the hash leaves out."""
    if before["revision"] != receipt["revision"]:
        return False
    stored = tuple(receipt[name] for name in FACETS)
    if all(value is None for value in stored):
        # A receipt off the crew lineage, which has no facet columns: the hash alone.
        return True
    return _facets(store, before["kind"], before["id"]) == stored


#: The next copies no undo reached, read from the partial index that holds only
#: those, so step N of a large undo does not step past the N-1 steps before it.
_UNDO_LEFT_SQL = (
    "SELECT kind, id, copy_id, revision, surface, crew, scope, session_key "
    "FROM memory_copy_job_items INDEXED BY memory_copy_job_items_undo_left "
    "WHERE job_id = ? AND undo IS NULL ORDER BY kind, id LIMIT ?"
)


def undo_group(store: Any, job_id: str, version: int, limit: int) -> dict:
    """Forget the next *limit* of an undoing job's unchanged copies, at *version*.

    A copy changed since it was copied (its revision hash, or any of its four
    facet columns) stays (``kept``); one already gone counts as ``absent``.
    The step's forgets, outcomes and counts commit together; the last step
    marks the job undone. Returns the job's header with ``held``.
    """
    from kiro_crew import memory_edit as edit

    db = store.db
    episodes = semantic = False
    with store._db_lock:
        _begin_now(db)
        began = time.monotonic()
        try:
            row = db.execute(
                "SELECT * FROM memory_copy_jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
            if row is None or row["version"] != version or row["phase"] != "undoing":
                db.rollback()
                return {**_require_header(store, job_id), "stale": True}
            receipts = db.execute(_UNDO_LEFT_SQL, (job_id, limit + 1)).fetchall()
            step, more = receipts[:limit], len(receipts) > limit
            wrote = {(item["kind"], item["copy_id"]): item for item in step}
            outcome = {key: "absent" for key in wrote}
            stamp = _now()
            for before in _current_rows(store, wrote, outcome):
                identity = before["kind"], before["id"]
                if not _unchanged(store, before, wrote[identity]):
                    outcome[identity] = "kept"
                    continue
                db.execute("SAVEPOINT memory_copy_undo_row")
                try:
                    edit._write(store, before, None, stamp)
                    if store._lineage == memory_schema.LINEAGE_CREW:
                        # Marked with the record revision this forget wrote, so
                        # copying it again imports it only while that forget is
                        # the row's last write (UNDONE_TOMBSTONE): a restore, an
                        # edit or the owner's own forget moves the revision.
                        db.execute(
                            "UPDATE memory_items SET derived_from = "
                            "json_set(derived_from, '$.undone', "
                            "(SELECT m.revision FROM memory_record_meta m "
                            "WHERE m.record_id = memory_items.id)) "
                            "WHERE id = ? AND json_valid(derived_from)",
                            (_item_id(before["kind"], before["id"]),),
                        )
                    db.execute("RELEASE memory_copy_undo_row")
                except Exception as exc:
                    if _group_fatal(db, exc):
                        raise
                    db.execute("ROLLBACK TO memory_copy_undo_row")
                    db.execute("RELEASE memory_copy_undo_row")
                    outcome[identity] = "unchecked"
                    continue
                outcome[identity] = "forgot"
                episodes = episodes or before["kind"] == "episode"
                semantic = semantic or before["kind"] != "episode"
            db.executemany(
                "UPDATE memory_copy_job_items SET undo = ? WHERE job_id = ? AND kind = ? AND id = ?",
                [(outcome[key], job_id, item["kind"], item["id"]) for key, item in wrote.items()],
            )
            tally = {name: 0 for name in ("forgot", "kept", "absent", "unchecked")}
            for value in outcome.values():
                tally[value] += 1
            db.execute(
                "UPDATE memory_copy_jobs SET undo_forgot = undo_forgot + ?, "
                "undo_kept = undo_kept + ?, undo_absent = undo_absent + ?, "
                "undo_unchecked = undo_unchecked + ?, "
                f"phase = CASE WHEN ? THEN phase ELSE 'undone' END, {_SET} WHERE job_id = ?",
                (
                    tally["forgot"],
                    tally["kept"],
                    tally["absent"],
                    tally["unchecked"],
                    1 if more else 0,
                    stamp,
                    job_id,
                ),
            )
            db.commit()
            held = time.monotonic() - began
        except Exception:
            if db.in_transaction:
                db.rollback()
            raise
    drop_caches(store, episodes=episodes, semantic=semantic, force=not more)
    return {**_require_header(store, job_id), "held": held}
