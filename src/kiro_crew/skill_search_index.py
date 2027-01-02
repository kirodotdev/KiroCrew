"""Persistent term index for ``skill_search`` — body discovery without the disk.

``SkillsLoader.search_skills`` scores a query against each skill's key, name and
description, and consults the skill BODY only when that metadata misses entirely.
Read straight from the files, that fallback costs one file read per skill, so the
query that needs the body MOST — one whose words appear in no metadata — is the
one that reads every ``SKILL.md`` on the machine, at a cost that grows with total
body bytes rather than with the number of matches.

This module stores each unconfined skill's term VOCABULARY (the distinct tokens of
its body, from the same tokenizer the query goes through) in one SQLite file beside
the usage ledger, and answers "which skills carry a term starting with X" from an
index. The cost then follows the query.

Two boundaries are deliberate:

* **Confined project bodies are never indexed.** A project skill is read through
  the descriptor-pinned reader under a byte cap, and its text belongs to that
  checkout; copying its terms into a home-level database would outlive the grant
  and expose them to a session that never opened the project. Those skills keep
  the read-at-search path.
* **Prefix, not free substring.** A stored term matches a query term that is a
  prefix of it, so ``deploy`` still reaches a body that says ``deployment``. A
  query term sitting strictly INSIDE a body word stops matching — the query is
  tokenized the same way, so a term that is neither a whole word nor a word's
  start is rare, and the range scan this buys is what removes the corpus-sized
  cost.

Best effort throughout: an unusable database (read-only home, a lock held past the
timeout, a corrupt file) makes every method return ``None`` so the caller keeps its
own file-reading fallback. An unconfined body above the index ceiling also declines
the current sync, preserving the legacy full-body search instead of indexing a
misleading prefix. Indexed bodies pass through the repository's descriptor-pinned,
no-link reader before their terms can reach SQLite. Nothing here is durable state —
deleting the file costs one re-index.

The same file also stores the **catalog snapshot**: which skills a given root set
enumerated to. That is what lets a fresh process answer a turn without walking the
tree, and it is why a snapshot records only what EXISTS — never who may read it, and
never what a file CONTAINED. Mapping scope, disabled apps, project consent and
``repo_scope`` are re-evaluated live on top of a served snapshot, metadata freshness
is still decided by a live stat against ``skill_metadata``, and every body still goes
through the descriptor-pinned no-link reader. So a stored row can neither widen what
an agent reaches nor vouch for bytes that changed since; the worst it can do is name
a file whose own read then refuses it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import threading
import time
from pathlib import Path
from typing import Callable, Iterable, NamedTuple, Sequence

from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.hooks import FileTooLargeError, safe_read_file_bytes_nolink
from kiro_crew.memory_recall import recall_terms
from kiro_crew.owner_only_files import mkdirs_owner_only, prepare_owner_only_sqlite
from kiro_crew.sqlite_wal import enable_wal

logger = logging.getLogger(__name__)

#: Co-located with ``skill_usage.json`` in the Kiro Crew home, so runtime state
#: travels together and a home copy carries a warm index.
SKILL_SEARCH_INDEX_FILENAME = "skill_search_index.sqlite3"

#: Bumped when the table shape or the derived metadata changes (6: HTML marker;
#: 7: SKILL.md bytes decode as utf-8-sig, so a byte-order-marked file's stored
#: frontmatter-less row must not be served against its unchanged fingerprint;
#: 8: body rows are keyed by path, not skill key, and a stored catalog keeps
#: every extra root's copy of a key);
#: a mismatch drops and rebuilds, because every row is derived data one read regenerates.
_SCHEMA_VERSION = 8

#: Another process may be indexing the same skill. Wait briefly, then give up and
#: let the caller read files this once rather than block a chat turn on a lock.
_BUSY_TIMEOUT_SECS = 2.0

#: Cap on the ``-wal`` file a checkpoint leaves behind. In WAL mode SQLite reuses
#: the log file after a checkpoint instead of shrinking it, so on one long-lived
#: connection the file stays at the largest transaction it ever held (10 MB beside
#: an 18 MB index was measured) until the process exits. With
#: ``journal_size_limit`` set, the log is truncated to this size each time it is
#: reset after a checkpoint. That is the same automatic checkpoint that already
#: runs, so no write waits on a reader and readers stay non-blocking.
_WAL_SIZE_LIMIT_BYTES = 4 * 1024 * 1024

#: Above this size, decline the index for the current search so the caller uses
#: the legacy full-body reader. Indexing only a prefix would silently hide terms
#: later in an otherwise valid global skill.
_MAX_INDEXED_BODY_BYTES = 1_000_000

#: Ceilings on what a stored CATALOG may claim. The index is an agent-writable
#: crew-home leaf, so its row count and field widths are adversary-controlled, and
#: `catalog_snapshot` materializes every row it is handed — an unbounded table
#: would be an out-of-memory crash on every load, with no self-correcting path.
#: Both are far above any real install (a 5,000-skill tree stores 5,000 rows, and a
#: skill path is a filesystem path) and far below anything that threatens the
#: process, so a snapshot past either is a corrupt or hostile table rather than a
#: large one. Exceeding a ceiling rejects the WHOLE snapshot instead of dropping
#: rows: a truncated catalog would be served as if it were complete.
_MAX_CATALOG_ROWS = 100_000
_MAX_CATALOG_FIELD_CHARS = 4_096

#: Metadata rows one prune pass reads per lock hold; with the field ceiling above,
#: this bounds what a pass holds however many rows the agent-writable table carries.
_PRUNE_BATCH_ROWS = 500

#: Byte ceiling on a path or fingerprint the prune reads. 4,096 bytes is Linux's
#: PATH_MAX, and a fingerprint is a few dozen bytes.
_MAX_PRUNE_FIELD_BYTES = 4_096


def _decoded_field(raw: object) -> str | None:
    """*raw* stored bytes as text, or ``None`` when they are not a usable path field."""
    if not isinstance(raw, bytes):
        return None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return None if "\x00" in text else text


def _confirmed_absent(path: str | None) -> bool:
    """True only when a stat of *path* reports no such file.

    ``None`` (a path its screen refused) and every error other than absence,
    such as a permission or I/O failure, answer False, so the row is kept.
    """
    if path is None:
        return False
    try:
        os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except (OSError, ValueError):
        return False
    return False


def _json_text(value: object) -> str:
    """*value* as the one argument of a ``json_each`` statement.

    Characters stay as they are: a name SQLite cannot hold (a lone surrogate from a file
    name that is not UTF-8) is refused when the argument is bound, as a field bound on its
    own is, and is never stored as other bytes.
    """
    return json.dumps(value, ensure_ascii=False)


#: Lone surrogates cannot be encoded, so an increment that lands in that block
#: skips past it to the first scalar value above.
_SURROGATE_START = 0xD800
_SURROGATE_END = 0xDFFF

_DDL = """
CREATE TABLE IF NOT EXISTS skill_index_schema (
    version INTEGER NOT NULL,
    tokenizer TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS skill_body (
    key TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS skill_term (
    term TEXT NOT NULL,
    key TEXT NOT NULL,
    PRIMARY KEY (term, key)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS skill_metadata (
    path TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL,
    metadata TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS skill_meta_term (
    term TEXT NOT NULL,
    path TEXT NOT NULL,
    PRIMARY KEY (term, path)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS skill_meta_term_path ON skill_meta_term(path);
CREATE TABLE IF NOT EXISTS skill_catalog_scope (
    scope TEXT PRIMARY KEY,
    built_at REAL NOT NULL,
    epoch INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS skill_catalog (
    scope TEXT NOT NULL,
    ordinal INTEGER NOT NULL,
    key TEXT NOT NULL,
    path TEXT NOT NULL,
    confine_root TEXT NOT NULL,
    PRIMARY KEY (scope, ordinal)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS skill_catalog_epoch (
    id INTEGER PRIMARY KEY CHECK (id = 0),
    epoch INTEGER NOT NULL
);
INSERT OR IGNORE INTO skill_catalog_epoch (id, epoch) VALUES (0, 0);
"""

_DROP = """
DROP TABLE IF EXISTS skill_catalog;
DROP TABLE IF EXISTS skill_catalog_scope;
DROP TABLE IF EXISTS skill_catalog_epoch;
DROP TABLE IF EXISTS skill_term;
DROP TABLE IF EXISTS skill_metadata;
DROP TABLE IF EXISTS skill_meta_term;
DROP TABLE IF EXISTS skill_body;
DROP TABLE IF EXISTS skill_index_schema;
"""

#: Exercises the tokenizer decisions a stored term depends on: case folding,
#: punctuation and separator handling, digits, a minimum length, a hyphenated
#: compound, an accent, a non-Latin script and words with a vowel sign either side
#: of their three-code-point floor. Changing any of them changes this string's
#: tokens, which is exactly when stored terms stop matching new queries.
_TOKENIZER_PROBE = "Rollback the CI-2 deploy_now; a Ärger 数据 डेटा कैश है x ab abc."


def tokenizer_signature() -> str:
    """Fingerprint of the TOKENIZER, so a change to it invalidates the index.

    ``recall_terms`` is shared, evolving code. Stored terms are its output, so a
    change in how it splits or normalizes silently leaves rows that fail to match a
    new query — a miss, not an error, and therefore invisible. Deriving the
    signature from the tokenizer's ANSWER on a fixed probe means no future editor
    has to remember to bump anything: the rebuild follows from the behaviour change
    itself.

    Source hashing was rejected: a comment or rename would discard every row for
    no behavioural reason.
    """
    terms = recall_terms(_TOKENIZER_PROBE)
    joined = "\u0000".join(sorted(terms))
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:16]


def prefix_upper_bound(term: str) -> str | None:
    """Exclusive upper bound of the range of strings starting with *term*.

    Increments the last code point, which is above every string starting with
    *term* in code-point order AND in the UTF-8 byte order a BINARY-collated
    index compares. Appending a high sentinel does NOT hold: ``\\uffff`` encodes
    as ``EF BF BF`` while an astral character starts at ``F0``, so a stored term
    like ``𠀀𠀁`` sorted ABOVE ``𠀀\\uffff`` and its own prefix missed it.

    ``None`` means no bound is representable — the last code point is already the
    maximum — and the caller then scans from the lower bound alone.
    """
    if not term:
        return None
    last = ord(term[-1]) + 1
    if _SURROGATE_START <= last <= _SURROGATE_END:
        last = _SURROGATE_END + 1
    if last > 0x10FFFF:
        return None
    return term[:-1] + chr(last)


def _is_transient(exc: BaseException) -> bool:
    """Is *exc* a database that is merely BUSY rather than unusable?

    Another process holding the write lock past the two-second timeout says
    nothing about this file's health, so latching on it would turn one unlucky
    moment into a process-lifetime downgrade to reading every body. SQLite
    reports both as ``OperationalError``; only the lock wording is transient.
    """
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    text = str(exc).lower()
    return "locked" in text or "busy" in text


def body_fingerprint(path: str | Path) -> str | None:
    """Cheap body-file identity for staleness checks.

    Device, inode and change time distinguish a same-path replacement even when
    it preserves modification time and byte size. Reading a digest here would
    defeat the warm-index path by reading every body before deciding whether it
    changed. An unreadable path returns ``None``, which the caller treats as
    "cannot index this one".
    """
    try:
        stat = Path(path).stat()
    except OSError:
        return None
    return f"{stat.st_dev}:{stat.st_ino}:{stat.st_ctime_ns}:" f"{stat.st_mtime_ns}:{stat.st_size}"


class SyncOutcome(NamedTuple):
    """What one :meth:`SkillSearchIndex.sync` call left for its caller.

    ``deferred`` is every row id this index declined to answer for, which the caller
    reads directly. ``pending`` is the subset left unread only because the call's
    work budget ran out, so an answer built from it may be missing matches.

    Returned rather than stored on the index: one index serves every concurrent
    search in the gateway, so a field set by one call would be read by another.
    """

    deferred: frozenset[str]
    pending: frozenset[str]


def _coerce_epoch(value: object) -> int | None:
    """*value* as an invalidation epoch, or ``None`` unless it is a SQLite INTEGER.

    The index is an agent-writable crew-home leaf, so a stored epoch can be any
    SQLite value, and anything else is "no usable epoch", which the caller answers
    by walking. A REAL, TEXT or BLOB is never an exact integer epoch, whatever the
    column's INTEGER affinity: SQLite keeps a fractional REAL (``1.5``) and one
    outside the 64-bit range as REAL, and an infinite one cannot become an
    ``int`` at all.
    """
    return value if type(value) is int else None


#: The epoch a drop writes: always a 64-bit INTEGER, never the one it replaces.
#: One above the current value below the top of the range. Otherwise (a value an
#: agent wrote, or the top, where ``+ 1`` would make a REAL) one above the scope
#: epochs below ``top - 1``, so at most ``top - 1`` and never the top a walk or
#: snapshot may hold. A scope epoch other than the current one was hand-written,
#: and matching it gives an agent nothing it could not write directly, since the
#: rows are vetted at read.
_BUMP_EPOCH_SQL = (
    "UPDATE skill_catalog_epoch SET epoch = CASE "
    "WHEN typeof(epoch) = 'integer' AND epoch < 9223372036854775807 THEN epoch + 1 "
    "ELSE (SELECT COALESCE(MAX(epoch), 0) + 1 FROM skill_catalog_scope "
    "WHERE typeof(epoch) = 'integer' AND epoch < 9223372036854775806) END WHERE id = 0"
)


def _rollback_quietly(db: sqlite3.Connection) -> None:
    """Roll back *db*'s open transaction, if any; a failure to do so is not raised."""
    if db.in_transaction:
        try:
            db.rollback()
        except sqlite3.Error:
            pass


def _drop_stored_catalog(db: sqlite3.Connection) -> None:
    """Bump the epoch and forget every stored enumeration, inside the caller's transaction."""
    db.execute(_BUMP_EPOCH_SQL)
    db.execute("DELETE FROM skill_catalog")
    db.execute("DELETE FROM skill_catalog_scope")


class CatalogSnapshot(NamedTuple):
    """One scope's stored enumeration, read in a single transaction.

    *epoch* is the invalidation epoch that transaction saw. A caller that adopts
    the rows later compares it with :meth:`SkillSearchIndex.catalog_epoch` to learn
    whether a :meth:`SkillSearchIndex.drop_catalog`, from any connection, has
    committed since the read.
    """

    rows: list[tuple[str, str, str]]
    built_at: float
    epoch: int


class SkillSearchIndex:
    """Term vocabulary per skill key, persisted in one SQLite file.

    One connection serves every caller, guarded by a lock, and opened with
    ``check_same_thread=False``. A skill search runs off the gateway event loop —
    the dashboard route hands it to a thread, the MCP tool runs in its own
    subprocess — so two searches legitimately arrive on different threads. A
    thread-bound connection would raise there, and because an exception latches
    this index unusable, ONE such call would drop every later search back to
    reading files for the life of the process.
    """

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._conn: sqlite3.Connection | None = None
        self._unusable = False
        # Re-entrant: the public methods take it and then call _db(), which takes
        # it again. SQLite serializes writers anyway; this serializes the shared
        # connection object, which is what check_same_thread=False stops policing.
        self._lock = threading.RLock()
        self._epoch_warned = False
        # (connection, data_version, rows) from the last metadata_snapshot read.
        # See metadata_snapshot for what invalidates it.
        self._metadata_memo: tuple[sqlite3.Connection, int, dict[str, tuple[str, dict]]] | None = (
            None
        )

    # ── connection ──

    def close(self) -> None:
        """Close this process's SQLite handle; safe to call more than once."""
        with self._lock:
            conn, self._conn = self._conn, None
            self._unusable = True
            self._metadata_memo = None
            if conn is not None:
                conn.close()

    def _db(self) -> sqlite3.Connection | None:
        """The open connection, or ``None`` once this index is unusable.

        A failure latches -- retrying a broken database on every search would pay
        the same exception and log line per call -- EXCEPT a busy or locked one,
        which says only that a neighbour held the write lock longer than the
        timeout. Latching on that would spend the rest of the process reading
        every body over one contended moment.
        """
        with self._lock:
            if self._unusable:
                return None
            if self._conn is not None:
                if self._conn.in_transaction:
                    # Every method finishes its own transaction before it returns
                    # the lock, so one still open here was left by a failure. A
                    # BEGIN inside it would fail, turning each later read, store
                    # and drop into a silent no-op pinned to its stale view.
                    logger.warning("skill-search-index: rolling back a transaction left open")
                    _rollback_quietly(self._conn)
                return self._conn
            try:
                mkdirs_owner_only(self._path.parent)
                prepare_owner_only_sqlite(self._path)
                conn = sqlite3.connect(
                    str(self._path), timeout=_BUSY_TIMEOUT_SECS, check_same_thread=False
                )
                # WAL so a reader is never blocked by the indexing writer; NORMAL
                # because a lost commit only costs a re-index.
                enable_wal(conn, timeout_secs=_BUSY_TIMEOUT_SECS)
                conn.execute("PRAGMA synchronous=NORMAL")
                # Per connection, not stored in the file, so every opener sets it.
                conn.execute(f"PRAGMA journal_size_limit={_WAL_SIZE_LIMIT_BYTES}")
                conn.executescript(_DDL)
                signature = tokenizer_signature()
                row = conn.execute("SELECT version, tokenizer FROM skill_index_schema").fetchone()
                if row is None:
                    conn.execute(
                        "INSERT INTO skill_index_schema (version, tokenizer) VALUES (?, ?)",
                        (_SCHEMA_VERSION, signature),
                    )
                elif (
                    type(row[0]) is not int or row[0] != _SCHEMA_VERSION or str(row[1]) != signature
                ):
                    # A tokenizer change is as invalidating as a schema change:
                    # stored terms are its output, so old rows would simply stop
                    # matching new queries with no error to notice. A version that
                    # is not an INTEGER is a mismatch too, compared by type first:
                    # the file is agent-writable, and a REAL past the 64-bit range
                    # (or an infinite one) raises OverflowError out of int(), so it
                    # is rebuilt like any other mismatch rather than disabling
                    # the index for good.
                    conn.executescript(_DROP)
                    conn.executescript(_DDL)
                    conn.execute(
                        "INSERT INTO skill_index_schema (version, tokenizer) VALUES (?, ?)",
                        (_SCHEMA_VERSION, signature),
                    )
                conn.commit()
            except (sqlite3.Error, OSError, ValueError) as exc:
                logger.warning(
                    "skill-search-index: unusable at %s; search falls back to reading bodies",
                    self._path,
                    exc_info=True,
                )
                if not _is_transient(exc):
                    self._unusable = True
                return None
            self._conn = conn
            return conn

    # ── writing ──

    def metadata_snapshot(self) -> dict[str, tuple[str, dict]]:
        """One bulk read of derived global metadata; project grants never enter it.

        Every ``list_skills`` call (so every chat turn) asks for this, and the
        table holds a row per skill file ever indexed. Each row's ``sqlite3`` step
        releases the GIL, so beside a busy thread a full read costs seconds. The
        rows are therefore kept from the last read and served again while nothing
        has written the table: ``PRAGMA data_version`` moves when another
        connection (any process) commits, and this connection's two writers,
        :meth:`store_metadata` and :meth:`prune_missing_metadata`, drop the memo. An unchanged table costs one
        pragma instead of a row read per skill. Callers get fresh dicts each time,
        as before, so mutating a result cannot reach the memo.
        """
        with self._lock:
            db = self._db()
            if db is None:
                return {}
            try:
                version = db.execute("PRAGMA data_version").fetchone()[0]
                memo = self._metadata_memo
                if memo is not None and memo[0] is db and memo[1] == version:
                    result = memo[2]
                else:
                    self._metadata_memo = None
                    result = {}
                    for path, fingerprint, raw in db.execute(
                        "SELECT path, fingerprint, metadata FROM skill_metadata"
                    ):
                        meta = json.loads(raw)
                        if isinstance(meta, dict) and all(
                            isinstance(k, str) and isinstance(v, str) for k, v in meta.items()
                        ):
                            result[path] = (fingerprint, meta)
                    self._metadata_memo = (db, version, result)
                return {path: (fp, dict(meta)) for path, (fp, meta) in result.items()}
            # RecursionError: the file is agent-writable, and a deeply nested cell
            # exceeds the decoder's depth rather than its grammar.
            except (sqlite3.Error, ValueError, RecursionError):
                return {}

    def store_metadata(self, rows: Sequence[tuple[str, str, dict]]) -> bool:
        """Publish only metadata parsed from the caller's safely admitted bytes.

        A whole set takes three statements, each fed one JSON argument
        (``json_each``). Every ``sqlite3`` step gives up the interpreter lock, and a
        turn beside a busy thread waits up to one switch interval to get it back, so a
        statement per row and per word would wait thousands of times in the listing
        after an update or a restored home. A path given twice keeps its last row, its
        metadata and its words alike.
        """
        if not rows:
            return True
        stored = {
            path: (fingerprint, json.dumps(meta, ensure_ascii=False))
            for path, fingerprint, meta in rows
        }
        words = {
            path: sorted(
                recall_terms(
                    f"{meta.get('_catalog_key', '')} {meta.get('name', '')} "
                    f"{meta.get('description', '')}".lower()
                )
            )
            for path, _fingerprint, meta in rows
        }
        with self._lock:
            # This connection's own commits do not move its data_version.
            self._metadata_memo = None
            db = self._db()
            if db is None:
                return False
            try:
                db.execute(
                    "INSERT OR REPLACE INTO skill_metadata(path, fingerprint, metadata) "
                    "SELECT json_extract(value, '$[0]'), json_extract(value, '$[1]'), "
                    "json_extract(value, '$[2]') FROM json_each(?)",
                    (_json_text([(path, *row) for path, row in stored.items()]),),
                )
                db.execute(
                    "DELETE FROM skill_meta_term WHERE path IN (SELECT value FROM json_each(?))",
                    (_json_text(list(stored)),),
                )
                db.execute(
                    "INSERT OR IGNORE INTO skill_meta_term(term, path) "
                    "SELECT word.value, json_extract(listed.value, '$[0]') "
                    "FROM json_each(?) AS listed, json_each(listed.value, '$[1]') AS word",
                    (_json_text(list(words.items())),),
                )
                db.commit()
                return True
            except (sqlite3.Error, OSError):
                _rollback_quietly(db)
                logger.debug("skill-search-index: metadata persistence unavailable", exc_info=True)
                return False

    def prune_missing_metadata(self, screen: Callable[[str], str | None]) -> int:
        """Delete screened metadata rows whose skill file is gone; return how many went.

        ``skill_metadata`` is a path-keyed parse cache and :meth:`store_metadata`
        adds to it, so without this a deleted or archived skill's row, and its
        ``skill_meta_term`` rows, stay for good. Called after a catalog rebuild has
        published. A row is pruned when its file is missing, never because this
        walk did not list it: one index file is shared by loaders with different
        roots and project scopes, and one scope's walk must not evict another's
        rows.

        Agents can write this file, so a row is only a claim. *screen* maps a
        row's path to the path that may be probed, or ``None`` to leave the row
        alone; only that returned path is stat'ed. A row is deleted only when the
        stat reports the file absent (``FileNotFoundError`` or
        ``NotADirectoryError``). Any other error keeps it, so a skill behind a
        permission or I/O failure stays cached.

        Each batch is a window of at most :data:`_PRUNE_BATCH_ROWS` rows by rowid,
        cut before any field is checked, so a run of rejected rows cannot widen
        it. Inside the window SQL returns no field for a row whose path or
        fingerprint is not text of at most
        :data:`_MAX_PRUNE_FIELD_BYTES` bytes, measured on the stored bytes (a NUL
        does not end the count), and hands the rest back as bytes. Each row is then
        decoded on its own, and a row that is not valid UTF-8 or holds a NUL is
        skipped while the sweep goes on. So neither the row count nor a field
        width decides how much one pass holds. The
        stats run outside the lock, so a listing is not held up behind them.
        The delete therefore names the fingerprint read with the row, and a row a
        listing rewrote in between keeps its new value.
        """
        pruned = 0
        after: int | None = 0
        while after is not None:
            count, after = self.prune_metadata_batch(screen, after)
            pruned += count
        return pruned

    def prune_metadata_batch(
        self, screen: Callable[[str], str | None], after: int
    ) -> tuple[int, int | None]:
        """One :meth:`prune_missing_metadata` batch of rows past rowid *after*.

        Returns how many rows went and the rowid the next batch starts after, or
        ``None`` once no rows are left or the database cannot be read.
        """
        with self._lock:
            db = self._db()
            if db is None:
                return 0, None
            try:
                # The window is cut by rowid BEFORE any field is checked, so one
                # batch touches at most _PRUNE_BATCH_ROWS rows however many fail.
                batch = db.execute(
                    "SELECT rid, CASE WHEN ok THEN CAST(path AS BLOB) END, "
                    "CASE WHEN ok THEN CAST(fingerprint AS BLOB) END FROM ("
                    "SELECT rid, path, fingerprint, "
                    "typeof(path) = 'text' AND length(CAST(path AS BLOB)) <= ? "
                    "AND typeof(fingerprint) = 'text' "
                    "AND length(CAST(fingerprint AS BLOB)) <= ? AS ok FROM ("
                    "SELECT rowid AS rid, path, fingerprint FROM skill_metadata "
                    "WHERE rowid > ? ORDER BY rowid LIMIT ?))",
                    (_MAX_PRUNE_FIELD_BYTES, _MAX_PRUNE_FIELD_BYTES, after, _PRUNE_BATCH_ROWS),
                ).fetchall()
            except (sqlite3.Error, OverflowError):
                return 0, None
            finally:
                _rollback_quietly(db)
        if not batch:
            return 0, None
        gone = []
        for _, raw_path, raw_fingerprint in batch:
            path = _decoded_field(raw_path)
            fingerprint = _decoded_field(raw_fingerprint)
            if path is None or fingerprint is None:
                continue
            if _confirmed_absent(screen(path)):
                gone.append((path, fingerprint))
        pruned = self._delete_metadata_rows(gone) if gone else 0
        return pruned, (batch[-1][0] if len(batch) == _PRUNE_BATCH_ROWS else None)

    def _delete_metadata_rows(self, rows: Sequence[tuple[str, str]]) -> int:
        """Delete each ``(path, fingerprint)`` row still holding that fingerprint."""
        with self._lock:
            db = self._db()
            if db is None:
                return 0
            try:
                pruned = 0
                for path, fingerprint in rows:
                    cursor = db.execute(
                        "DELETE FROM skill_metadata WHERE path = ? AND fingerprint IS ?",
                        (path, fingerprint),
                    )
                    if cursor.rowcount:
                        db.execute("DELETE FROM skill_meta_term WHERE path = ?", (path,))
                        pruned += 1
                db.commit()
                if pruned:
                    self._metadata_memo = None
                return pruned
            except (sqlite3.Error, OSError):
                _rollback_quietly(db)
                logger.debug("skill-search-index: metadata prune unavailable", exc_info=True)
                return 0

    def metadata_matches(self, terms: Iterable[str]) -> dict[str, set[str]] | None:
        """Lookup metadata candidates through term ranges, without scanning rows."""
        with self._lock:
            db = self._db()
            if db is None:
                return None
            found: dict[str, set[str]] = {}
            try:
                for term in terms:
                    upper = prefix_upper_bound(term)
                    if upper is None:
                        rows = db.execute(
                            "SELECT DISTINCT path FROM skill_meta_term WHERE term >= ?", (term,)
                        )
                    else:
                        rows = db.execute(
                            "SELECT DISTINCT path FROM skill_meta_term WHERE term >= ? AND term < ?",
                            (term, upper),
                        )
                    for (path,) in rows:
                        found.setdefault(path, set()).add(term)
                return found
            except sqlite3.Error:
                return None

    # ── catalog snapshot ──

    def catalog_epoch(self) -> int | None:
        """The current invalidation epoch, or ``None`` when unreadable.

        A catalog build reads this BEFORE it walks and hands it back to
        :meth:`store_catalog`, which refuses a write whose epoch has moved. That
        is what stops a walk already in flight in one process from republishing a
        pre-mutation enumeration over an invalidation another process just made —
        an in-process generation counter cannot see that.
        """
        with self._lock:
            db = self._db()
            if db is None:
                return None
            try:
                row = db.execute("SELECT epoch FROM skill_catalog_epoch WHERE id = 0").fetchone()
            except sqlite3.Error:
                return None
            return self._valid_epoch(row[0]) if row is not None else None

    def _valid_epoch(self, value: object) -> int | None:
        """:func:`_coerce_epoch`, warning once per handle about an unusable value."""
        epoch = _coerce_epoch(value)
        if epoch is None and not self._epoch_warned:
            self._epoch_warned = True
            logger.warning(
                "skill-search-index: the catalog epoch is not a finite integer; "
                "the stored catalog is ignored until a drop resets it"
            )
        return epoch

    def catalog_snapshot(self, scope: str) -> CatalogSnapshot | None:
        """The stored enumeration for *scope*, the wall clock it was built at, and the epoch.

        ``None`` means there is nothing to serve — an unusable database, or a
        scope this machine has never enumerated — and the caller must then build
        the list itself. A scope that WAS enumerated and found nothing returns an
        empty row list, which is a different answer: a machine with no skills
        must not be re-walked on every turn just because the answer is nothing.

        Rows come back in stored ``ordinal`` order because enumeration order IS
        precedence: the first key wins, so a re-ordered snapshot could hand a
        caller a different file for the same skill name than the walk would.

        A table past ``_MAX_CATALOG_ROWS``, or carrying a field wider than
        ``_MAX_CATALOG_FIELD_CHARS``, is rejected WHOLE and answers ``None`` — the
        caller then walks. This file is an agent-writable crew-home leaf, so those
        are adversary-controlled numbers, and materializing an unbounded table would
        be an out-of-memory crash on every load; dropping only the offending rows
        would instead serve a truncated catalog as though it were complete.

        The scope row and its rows are read in ONE transaction. As separate
        statements, a :meth:`drop_catalog` committed by another connection between
        them would answer the scope's ``built_at`` with no rows, which a caller
        adopts as a complete, empty catalog. The epoch returned is the one
        :meth:`store_catalog` wrote into the scope row, in its own transaction, so
        it is the epoch these exact rows were stored under.
        """
        with self._lock:
            db = self._db()
            if db is None:
                return None
            try:
                db.execute("BEGIN")
                scope_row = db.execute(
                    "SELECT built_at, epoch FROM skill_catalog_scope WHERE scope = ?", (scope,)
                ).fetchone()
                if scope_row is None:
                    return None
                epoch = self._valid_epoch(scope_row[1])
                built_at = float(scope_row[0])
                if epoch is None or not math.isfinite(built_at):
                    return None
                rows = [
                    (str(key), str(path), str(confine_root))
                    for key, path, confine_root in db.execute(
                        "SELECT key, path, confine_root FROM skill_catalog "
                        "WHERE scope = ? ORDER BY ordinal LIMIT ?",
                        (scope, _MAX_CATALOG_ROWS + 1),
                    )
                ]
                if len(rows) > _MAX_CATALOG_ROWS:
                    logger.warning(
                        "skill-search-index: refusing a catalog of more than %d rows",
                        _MAX_CATALOG_ROWS,
                    )
                    return None
                if any(len(field) > _MAX_CATALOG_FIELD_CHARS for row in rows for field in row):
                    logger.warning("skill-search-index: refusing a catalog row field over cap")
                    return None
                return CatalogSnapshot(rows, built_at, epoch)
            except (sqlite3.Error, ValueError, TypeError, MemoryError):
                return None
            finally:
                # Read-only, so ending it by rollback discards nothing; it releases
                # the WAL read mark the transaction holds.
                _rollback_quietly(db)

    def store_catalog(
        self,
        scope: str,
        rows: Sequence[tuple[str, str, str]],
        *,
        epoch: int | None,
        drop_first: bool = False,
    ) -> str:
        """Replace *scope*'s stored enumeration with *rows*, in one transaction.

        Rows are ``(key, path, confine_root)``, where ``confine_root`` carries the
        empty string when the row is unconfined. Replacing rather than merging is
        deliberate: a merge keeps a row for a skill the walk does not find, and a
        deleted skill must not stay discoverable.

        *epoch* is the value :meth:`catalog_epoch` returned before the walk began.

        Three outcomes, and the caller must tell them apart because they mean
        opposite things about the rows it holds:

        ``"stored"``
            the rows are durable.
        ``"stale"``
            the epoch moved, so the rows describe the tree as it was before a
            mutation somebody has already recorded. The caller must NOT serve them.
        ``"unavailable"``
            there is no usable database (a read-only home, a corrupt file, an epoch
            that could not be read). The rows are fine; only persistence is missing,
            so refusing to serve them would make every turn re-walk instead.

        The epoch check runs inside an ``IMMEDIATE`` transaction, so the write lock
        is held before it is read. ``self._lock`` serializes this process only; a
        deferred transaction would leave the check and the insert open to another
        process's :meth:`drop_catalog` landing between them, which is exactly the
        stale republish the epoch exists to stop.

        *drop_first* lands a :meth:`drop_catalog` an earlier invalidation could not
        commit, in this SAME transaction and after the epoch check, so the rows are
        stored under the epoch the drop moves to. As a separate write before the
        store, the drop would refuse this walk's own rows; after it, the drop would
        delete them.
        """
        if epoch is None:
            return "unavailable"
        with self._lock:
            db = self._db()
            if db is None:
                return "unavailable"
            try:
                db.execute("BEGIN IMMEDIATE")
                current = db.execute(
                    "SELECT epoch FROM skill_catalog_epoch WHERE id = 0"
                ).fetchone()
                if current is None or _coerce_epoch(current[0]) != epoch:
                    db.rollback()
                    return "stale"
                if drop_first:
                    _drop_stored_catalog(db)
                    epoch = db.execute(
                        "SELECT epoch FROM skill_catalog_epoch WHERE id = 0"
                    ).fetchone()[0]
                db.execute("DELETE FROM skill_catalog WHERE scope = ?", (scope,))
                db.executemany(
                    "INSERT INTO skill_catalog(scope, ordinal, key, path, confine_root) "
                    "VALUES (?, ?, ?, ?, ?)",
                    [
                        (scope, ordinal, key, path, confine_root)
                        for ordinal, (key, path, confine_root) in enumerate(rows)
                    ],
                )
                db.execute(
                    "INSERT INTO skill_catalog_scope (scope, built_at, epoch) VALUES (?, ?, ?) "
                    "ON CONFLICT(scope) DO UPDATE SET built_at = excluded.built_at, "
                    "epoch = excluded.epoch",
                    (scope, time.time(), epoch),
                )
                db.commit()
                return "stored"
            # OverflowError: a value that does not bind. The transaction is open, so
            # it must be rolled back here like any other failure, never left holding
            # the write lock.
            except (sqlite3.Error, OSError, ValueError, TypeError, OverflowError):
                _rollback_quietly(db)
                logger.debug("skill-search-index: catalog persistence unavailable", exc_info=True)
                return "unavailable"

    def drop_catalog(self) -> bool:
        """Forget every stored enumeration and bump the epoch; ``True`` once committed.

        Called when a skill is created, updated or deleted. It clears ALL scopes
        rather than the mutating one: a scope is derived from a root set plus a
        project key, and one skills root is shared by every scope that includes
        it, so narrowing the delete would leave a stale row under a neighbouring
        scope. The whole table is derived data one walk regenerates, which is why
        the cheap answer is also the correct one.

        The epoch bump is the other half, and it is not optional: without it a
        walk that started before this call would store its pre-mutation rows
        afterwards and silently undo the invalidation for every later process. It
        shares one ``IMMEDIATE`` transaction with the delete so a concurrent
        :meth:`store_catalog` cannot land between the two.

        ``False`` means the stored rows may still be there: no usable database,
        or a neighbour held the write lock past the busy timeout. The caller must
        then stop trusting what :meth:`catalog_snapshot` serves, since nothing
        recorded the invalidation for it. The wait is the connection's own busy
        timeout: this runs under ``self._lock``, so a longer one would stall every
        reader of this handle for as long.

        An epoch that is not a 64-bit INTEGER, or is the largest one, is reset (see
        ``_BUMP_EPOCH_SQL``), so a tampered value heals on the next drop instead of
        surviving it.
        """
        with self._lock:
            db = self._db()
            if db is None:
                return False
            try:
                db.execute("BEGIN IMMEDIATE")
                _drop_stored_catalog(db)
                db.commit()
                return True
            except (sqlite3.Error, OSError):
                _rollback_quietly(db)
                logger.debug("skill-search-index: catalog invalidation failed", exc_info=True)
                return False

    def sync(
        self,
        rows: Sequence[tuple[str, str, str]],
        *,
        live_keys: Iterable[str] | None = None,
        budget_seconds: float | None = None,
        canonical_roots: dict[str, str] | None = None,
    ) -> SyncOutcome | None:
        """Bring the index up to date for *rows* of ``(row_id, path, fingerprint)``.

        A row id is opaque here; the body index uses the path. Only a row whose
        stored fingerprint differs is re-read, so a warm index costs one small
        query. Returns ``None`` when the database is unusable --
        the signal the caller needs to read every body itself -- and otherwise a
        :class:`SyncOutcome` naming the row ids this index declines to answer
        for, which the caller reads directly, and which of those the budget left
        unread. Both sets are normally empty.

        Declining PER ROW rather than for the whole call is deliberate: one
        pathological body would otherwise send an entire catalog back to reading
        files on every search, which is the cost this index exists to remove.

        *live_keys*, when given, is the full set of row ids currently visible to
        the caller; skill keys here would prune every path-keyed body row. It
        prunes rows for skills that are gone, which is space only:
        scoring maps hits onto keys the caller already holds, so a stale row is
        inert either way.
        """
        with self._lock:
            return self._sync_locked(rows, live_keys, budget_seconds, canonical_roots)

    def _sync_locked(
        self,
        rows: Sequence[tuple[str, str, str]],
        live_keys: Iterable[str] | None,
        budget_seconds: float | None = None,
        canonical_roots: dict[str, str] | None = None,
    ) -> SyncOutcome | None:
        """``sync`` with the connection lock already held."""
        db = self._db()
        if db is None:
            return None
        deferred: set[str] = set()
        pending: set[str] = set()
        deadline = time.monotonic() + budget_seconds if budget_seconds is not None else None
        # Rolled back in the `finally` whichever way this fails: the writes open an
        # implicit transaction, and one left open holds the write lock and fails
        # every later explicit transaction on the shared connection.
        try:
            stored = dict(db.execute("SELECT key, fingerprint FROM skill_body").fetchall())
            for key, path, fingerprint in rows:
                if stored.get(key) == fingerprint:
                    continue
                if deadline is not None and time.monotonic() >= deadline:
                    pending.add(key)
                    deferred.add(key)
                    continue
                root = (canonical_roots or {}).get(key)
                terms = (
                    self._read_terms(path, canonical_root=root) if root else self._read_terms(path)
                )
                if terms is None:
                    # Either the hardened reader refused these bytes or the body is
                    # past the index ceiling. Drop the old vocabulary so a stale
                    # body stays unsearchable, store no fingerprint so the next
                    # search retries, and hand the key back for a direct read --
                    # the caller's reader decides, so this file is no less
                    # searchable than it was before an index existed.
                    db.execute("DELETE FROM skill_term WHERE key = ?", (key,))
                    db.execute("DELETE FROM skill_body WHERE key = ?", (key,))
                    deferred.add(key)
                    continue
                db.execute("DELETE FROM skill_term WHERE key = ?", (key,))
                db.executemany(
                    "INSERT OR IGNORE INTO skill_term (term, key) VALUES (?, ?)",
                    [(term, key) for term in terms],
                )
                db.execute(
                    "INSERT INTO skill_body (key, fingerprint) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET fingerprint = excluded.fingerprint",
                    (key, fingerprint),
                )
            if live_keys is not None:
                live = set(live_keys)
                gone = [key for key in stored if key not in live]
                if gone:
                    db.executemany("DELETE FROM skill_term WHERE key = ?", [(k,) for k in gone])
                    db.executemany("DELETE FROM skill_body WHERE key = ?", [(k,) for k in gone])
            db.commit()
            return SyncOutcome(frozenset(deferred), frozenset(pending))
        except (sqlite3.Error, OSError) as exc:
            logger.warning(
                "skill-search-index: sync failed; search falls back to reading bodies",
                exc_info=True,
            )
            if not _is_transient(exc):
                self._unusable = True
            return None
        finally:
            _rollback_quietly(db)

    def _read_terms(
        self, path: str | Path, *, canonical_root: str | None = None
    ) -> frozenset[str] | None:
        """Tokenize one body file, or ``None`` when this index will not answer for it.

        Bytes reach SQLite only through the repository's descriptor-pinned no-link
        reader, so a link, a hardlinked inode, a non-regular file, a sensitive
        target or a file swapped between validation and open cannot put terms in
        the database. A body past the index ceiling is refused for the same
        reason a prefix would be wrong: a term after the cut would read as absent.

        Both answers mean "ask the caller to read this one", never "this body has
        no terms" -- the distinction the caller needs to keep a file the reader
        declines exactly as searchable as it was before.
        """
        try:
            raw = safe_read_file_bytes_nolink(
                str(path),
                max_bytes=_MAX_INDEXED_BODY_BYTES,
                within_root=canonical_root,
                within_root_is_canonical=canonical_root is not None,
            )
        except FileTooLargeError:
            return None
        if raw is None:
            return None
        text = raw.decode("utf-8", errors="replace")
        return recall_terms(text.lower())

    # ── reading ──

    def body_hits(self, keys: Sequence[str], terms: Iterable[str]) -> dict[str, int] | None:
        """How many of *terms* each key in *keys* carries in its body.

        One prefix range scan per term, counting a term once per key — the same
        quantity the file-reading path produced by asking whether each query term
        appears in the body at all. ``None`` means the database is unusable.
        """
        with self._lock:
            return self._body_hits_locked(keys, terms)

    def body_matches(self, keys: Sequence[str], terms: Iterable[str]) -> dict[str, set[str]] | None:
        """Return term identities so coverage and rarity share one index snapshot."""
        with self._lock:
            found: dict[str, set[str]] = {}
            for term in terms:
                hits = self._body_hits_locked(keys, [term])
                if hits is None:
                    return None
                for key in hits:
                    found.setdefault(key, set()).add(term)
            return found

    def _body_hits_locked(self, keys: Sequence[str], terms: Iterable[str]) -> dict[str, int] | None:
        """``body_hits`` with the connection lock already held."""
        db = self._db()
        if db is None:
            return None
        wanted = set(keys)
        hits: dict[str, int] = {}
        if not wanted:
            return hits
        try:
            for term in terms:
                if not term:
                    continue
                upper = prefix_upper_bound(term)
                if upper is None:
                    rows = db.execute(
                        "SELECT DISTINCT key FROM skill_term WHERE term >= ?", (term,)
                    ).fetchall()
                else:
                    rows = db.execute(
                        "SELECT DISTINCT key FROM skill_term WHERE term >= ? AND term < ?",
                        (term, upper),
                    ).fetchall()
                for (key,) in rows:
                    if key in wanted:
                        hits[key] = hits.get(key, 0) + 1
        except (sqlite3.Error, OSError) as exc:
            logger.warning(
                "skill-search-index: lookup failed; search falls back to reading bodies",
                exc_info=True,
            )
            if not _is_transient(exc):
                self._unusable = True
            return None
        return hits
