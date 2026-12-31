"""The V2 member database: provisioning, admission identity, history and consolidation.

``create_member_database`` provisions a member file exclusively,
``read_member_database_identity`` and ``_member_identity`` validate one, and
``open_member_database`` and ``declared_store`` open a store bound to that identity. The
database also carries the member's history and its FTS projection (``append_history``,
``read_history_entries``, ``read_editable_history``, ``replace_today_history``,
``search_memory``, ``rebuild_memory_index``), the consolidation receipt and the atomic
publication of one extracted span (``consolidation_receipt``, ``apply_consolidation``), and
owner-selected seeding (``seed_item_if_absent``).

This SQL names relations only the crew lineage has (``memory_items``, ``memory_history``,
``memory_fts``, ``memory_consolidations``), which the composition contract keeps out of
``vector_memory_runtime``, so the module lives beside the facade.
:mod:`kiro_crew.vector_memory` re-exports every module-level name here. The functions are
bound on ``VectorMemoryStore`` as the class attributes of the same name and take the store
as ``self``. Store fields read: ``_db_lock``, ``_lineage``, ``_epi_rel`` and ``_epi_guard``;
``_member_store`` sets ``_member_identity`` and ``_memory_store_name`` on a new store.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import stat
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING

from kiro_crew import memory_lesson_dedup as lesson_dedup
from kiro_crew import memory_record_metadata as record_meta
from kiro_crew import memory_record_position as record_position
from kiro_crew import memory_schema, memory_stores, memory_v2, platform_compat, sqlite_wal
from kiro_crew.lesson_validation import (
    contains_volatile_lesson_fact,
    extracted_lesson_applies,
    oversized_lesson_reason,
    utf8_encodable,
)
from kiro_crew.memory_kind_routing import (
    KindRouting,
    capture_prior_in_transaction,
    record_kind_routing_in_transaction,
)
from kiro_crew.owner_only_files import owner_only_opener
from kiro_crew.project_scope import canonical_scope, scope_is_admissible
from kiro_crew.sqlite_uri import read_only_uri
from kiro_crew.validation import normalize_lesson_category
from kiro_crew.vector_memory_constants import (
    _MAX_EPISODIC_PER_CONSOLIDATION,
    _MAX_LESSONS_PER_CONSOLIDATION,
    _MAX_SEMANTIC_PER_CONSOLIDATION,
)
from kiro_crew.vector_memory_runtime import bulk_ingest as _bulk_ingest
from kiro_crew.vector_memory_runtime import embedding_repair as _embedding_repair

if TYPE_CHECKING:
    from collections.abc import Mapping
    from typing import Callable

    from kiro_crew._sqlite_compat import sqlite3
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.vector_memory import VectorMemoryStore

# The store's own logger: callers and tests filter on it by name.
logger = logging.getLogger("kiro_crew.vector_memory")


def consolidation_source_digest(messages: list[dict]) -> str:
    """Fingerprint an exact transcript prefix without retaining another copy."""
    # A transcript row can hold a lone surrogate (half of an emoji's pair, kept by the
    # JSON round trip). Strict UTF-8 refuses it, so it is hashed as it is; text that
    # encodes under strict UTF-8 gives the same bytes either way.
    encoded = json.dumps(
        messages, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
    ).encode("utf-8", "surrogatepass")
    return hashlib.sha256(encoded).hexdigest()


def _member_identity(db: sqlite3.Connection) -> tuple[str, str]:
    """Validate an existing database without repairing it."""
    identity = _identity_row(db)
    if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
        raise ValueError("Member memory database integrity check failed")
    _probe_tables(db)
    return identity


def _identity_row(db: sqlite3.Connection) -> tuple[str, str]:
    """The ``member_database`` row's member and store ids; a missing or old row raises."""
    row = db.execute(
        "SELECT format_version, member_id, store_id FROM member_database WHERE singleton=1"
    ).fetchone()
    if row is None or row[0] != memory_schema.MEMBER_DATABASE_FORMAT or not row[1] or not row[2]:
        raise ValueError("Unsupported or incomplete member memory database")
    return str(row[1]), str(row[2])


def _probe_tables(db: sqlite3.Connection) -> None:
    """Read zero rows of every table the store needs, so a missing one raises."""
    for table in (
        "memory_items",
        "memory_record_meta",
        "memory_revisions",
        "memory_history",
        "memory_consolidations",
        "memory_fts",
    ):
        db.execute(f"SELECT * FROM {table} LIMIT 0")
    db.execute(
        "SELECT source_id,source_total,source_count,source_digest,receipt_json,created_at "
        "FROM memory_consolidations LIMIT 0"
    )


#: ``resolved path -> (file stamp, identity, stamp of the last full check, its
#: _now() start)`` for files that passed every check. The two stamps differ once a
#: WAL-only lookup moved the first; that lookup never moves the time.
_IDENTITY_CACHE: dict[Path, tuple[tuple, tuple[str, str], tuple, float]] = {}
#: Damage made while a store is in use shows within this long.
_FULL_CHECK_MAX_AGE_SECS = 60.0
#: Stores whose expired full check one lookup is running now.
_CLAIMS: set[Path] = set()
#: Guards ``_CLAIMS`` and writes to ``_IDENTITY_CACHE``; never held during a check.
_CLAIM_LOCK = threading.Lock()
#: Failed full checks of any store, so a pass or a shortcut that started before one
#: is not kept. One number, not one per store: a failure is rare, and its only cost
#: is one more full check for a lookup that was running at that moment.
_FAILED_CHECKS = 0
_now = time.monotonic
#: Member stores per host are few; past this many the cache starts over.
_IDENTITY_CACHE_MAX = 1024
#: Each retained identity string is bounded independently of the entry count.
_IDENTITY_CACHE_MAX_CHARS = 256


def _file_stamp(path: Path) -> tuple:
    """The database file's and its WAL's stat identity; any write or replacement moves it.

    ctime is included because a write cannot set it back, so a damaged file that
    kept its size and mtime still shows. A missing WAL and an empty one hold no
    frames and stamp the same, because opening a WAL database creates an empty one.
    The WAL's stamp also holds its header salts (:func:`_wal_salts`).
    """
    wal = path.with_name(path.name + "-wal")
    # Salts before the stat. A reset between the two pairs old salts with the new
    # size, so that one lookup may take the shortcut, but the next one reads the new
    # salts and runs the full check, and a full check that saw a reset is not kept.
    salts = _wal_salts(wal)
    stamps: list[tuple | None] = []
    for candidate in (path, wal):
        try:
            st = candidate.stat()
        except FileNotFoundError:
            stamps.append(None)
            continue
        if candidate is wal and st.st_size == 0:
            stamps.append(None)
            continue
        stamp = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
        stamps.append(stamp + (salts,) if candidate is wal else stamp)
    return tuple(stamps)


def _wal_salts(wal: Path) -> bytes | None:
    """The WAL header's salt-1 and salt-2 (bytes 16-23), or ``None`` when unreadable.

    SQLite changes both salts when it starts the WAL over, and a frame counts only
    when its salts match the header (sqlite.org/fileformat2.html, sections 4.1 and
    4.4), so the same salts mean the same WAL generation. Only the ``-wal`` file
    is opened: SQLite keeps no lock on it (its WAL locks are on ``-shm`` and its
    file locks on ``memory.db``, sqlite.org/walformat.html section 2.3). Never
    open and close ``memory.db`` itself here: on POSIX, closing any descriptor of
    a file drops every lock this process's SQLite connections hold on it
    (sqlite.org/howtocorrupt.html section 2.2). A Windows sharing error is
    ``None`` too, which runs the full check. A ``-wal`` that is not a regular file
    is ``None`` as well; it is opened without blocking, so a FIFO there cannot hang.
    """
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(wal, flags)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        header = os.read(fd, 24)
    except OSError:
        return None
    finally:
        os.close(fd)
    return header[16:24] if len(header) == 24 else None


def _only_the_wal_grew(old: tuple, new: tuple) -> bool:
    """Whether *new* differs from *old* only by frames appended to the same WAL.

    ``memory.db`` itself must stamp the same (a checkpoint writes it, a copy or a
    restore replaces it), and the WAL must be the same file (dev, inode) and not
    smaller, with the same header salts. No WAL before and one now, or a WAL gone,
    shrunk, replaced, started over or with unreadable salts, is a different file
    state. The same size counts: SQLite never shrinks the WAL while a connection
    stays open, so after a checkpoint the next generation writes from the start of
    a file already at its high-water size, with new salts once and then the same
    ones. Bytes rewritten in place at the same size or larger pass here; the full
    check at least every ``_FULL_CHECK_MAX_AGE_SECS`` finds them.
    """
    if new == old or new[0] is None or new[0] != old[0]:
        return False
    old_wal, new_wal = old[1], new[1]
    if old_wal is None or new_wal is None or new_wal[5] is None:
        return False
    return new_wal[:2] == old_wal[:2] and new_wal[2] >= old_wal[2] and new_wal[5] == old_wal[5]


def read_member_database_identity(path: Path, *, full: bool = False) -> tuple[str, str]:
    """Inspect only an existing file; missing and old-format files are errors.

    The full check (``PRAGMA quick_check`` reads every page) is cached per file
    stamp when both identity strings fit ``_IDENTITY_CACHE_MAX_CHARS``. Longer
    identities are returned uncached. The answer is kept while the database and
    its WAL keep the same device, inode, size, mtime and ctime. A replaced,
    rewritten or damaged file moves the stamp and is checked again. Only a file
    that passed is kept, so a failure raises again on every call. A missing file
    raises before the cache is read.

    When only the WAL grew since the kept pass (:func:`_only_the_wal_grew`: every
    commit appends to it), the identity row and the table probes run but not
    ``quick_check``: ``memory.db`` itself is unchanged and the WAL is the same
    generation. SQLite checks WAL frame checksums only when it rebuilds the WAL
    index, so frame bytes rewritten in place by an outside tool are not caught
    until the next checkpoint or full check. ``full=True`` is for a caller that decides
    about a copy, a backup, a restore or an adoption: it skips that shortcut and
    reuses only a pass whose full check saw this very stamp, so any move of either
    file since the last full check runs it again.

    A kept pass also expires ``_FULL_CHECK_MAX_AGE_SECS`` after its full check
    started. The first lookup after that claims the store and runs the full check;
    other lookups take the shortcut until it ends. ``full=True`` never waits on or
    takes the claim. A failed full check drops the kept pass, so every later lookup
    runs the full check and raises.
    """
    resolved = Path(path).resolve()
    before = _file_stamp(resolved)
    with _CLAIM_LOCK:
        kept = _IDENTITY_CACHE.get(resolved) if before[0] is not None else None
        failures = _FAILED_CHECKS
    if full:
        if kept is not None and kept[2] == before:
            return kept[1]
        return _checked_identity(resolved, before)
    if kept is None or not (kept[0] == before or _only_the_wal_grew(kept[0], before)):
        return _checked_identity(resolved, before)
    claimed = _now() - kept[3] >= _FULL_CHECK_MAX_AGE_SECS and _claim(resolved, kept)
    try:
        if not claimed:
            if kept[0] == before:
                return kept[1]
            identity = _probed_identity(resolved)
            with _CLAIM_LOCK:
                # A full check that failed while this one probed: run the full check.
                passed = identity == kept[1] and _FAILED_CHECKS == failures
                if passed and _IDENTITY_CACHE.get(resolved) is kept:
                    _IDENTITY_CACHE[resolved] = (before, identity, kept[2], kept[3])
            if passed:
                return identity
        return _checked_identity(resolved, before)
    finally:
        if claimed:
            with _CLAIM_LOCK:
                _CLAIMS.discard(resolved)


def _claim(resolved: Path, kept: tuple) -> bool:
    """Take the expired store's full check, unless another lookup runs it or ran it.

    A kept pass that is no longer the cache entry was replaced by a newer check, or
    dropped by a failed one (which the caller sees in ``_FAILED_CHECKS``).
    """
    with _CLAIM_LOCK:
        if resolved in _CLAIMS or _IDENTITY_CACHE.get(resolved) is not kept:
            return False
        _CLAIMS.add(resolved)
        return True


def _connect_read_only(resolved: Path) -> sqlite3.Connection:
    from kiro_crew import vector_memory as vm  # circular import: the facade imports this module

    return vm.sqlite3.connect(read_only_uri(resolved), uri=True)


def _probed_identity(resolved: Path) -> tuple[str, str]:
    """The identity row and the table probes, without ``quick_check``."""
    db = _connect_read_only(resolved)
    try:
        identity = _identity_row(db)
        _probe_tables(db)
    finally:
        db.close()
    return identity


def _checked_identity(resolved: Path, before: tuple) -> tuple[str, str]:
    """Run the full check and keep a pass; a failure drops the kept pass and raises."""
    global _FAILED_CHECKS
    started = _now()
    with _CLAIM_LOCK:
        failures = _FAILED_CHECKS
    try:
        db = _connect_read_only(resolved)
        try:
            identity = _member_identity(db)
        finally:
            db.close()
    except BaseException:
        with _CLAIM_LOCK:
            _IDENTITY_CACHE.pop(resolved, None)
            _FAILED_CHECKS += 1
        raise
    if any(len(value) > _IDENTITY_CACHE_MAX_CHARS for value in identity):
        return identity
    # Kept only when nothing but WAL frames was written while it was checked.
    after = _file_stamp(resolved)
    if before[0] is not None and (after == before or _only_the_wal_grew(before, after)):
        with _CLAIM_LOCK:
            # A check that failed after this one started saw newer bytes: keep nothing.
            if _FAILED_CHECKS != failures:
                return identity
            if len(_IDENTITY_CACHE) >= _IDENTITY_CACHE_MAX:
                _IDENTITY_CACHE.clear()
            _IDENTITY_CACHE[resolved] = (before, identity, before, started)
    return identity


def create_member_database(path: Path, *, member_id: str, store_id: str) -> None:
    """Provision one new database exclusively; never overwrite existing bytes."""

    from kiro_crew import vector_memory as vm  # circular import: the facade imports this module

    _now_iso = vm._now_iso
    sqlite3 = vm.sqlite3

    if not member_id or not store_id or store_id == "default":
        raise ValueError("A member and store identity are required")
    path = Path(path)
    platform_compat.make_owner_only_dir(path.parent)
    # Exclusive creation prevents both clobbering data and concurrent provisioning,
    # and the 0600 creation mode means the reservation is never readable by others.
    with open(path, "xb", opener=owner_only_opener):
        pass
    platform_compat.restrict_to_owner(path)  # lockdown-ok: empty reservation; SQLite writes follow
    db = sqlite3.connect(path, isolation_level=None)
    try:
        sqlite_wal.enable_wal(db, timeout_secs=5.0)
        db.executescript(
            "BEGIN IMMEDIATE;" + memory_schema.CREW_SCHEMA_SQL + memory_schema.MEMBER_SCHEMA_SQL
        )
        db.execute(memory_schema.MEMBER_FTS_PATH_INDEX_SQL)
        record_meta.ensure_schema(db)
        now = _now_iso()
        db.execute("CREATE TABLE schema_version (version INTEGER PRIMARY KEY, applied_at TEXT)")
        db.execute(
            "INSERT INTO schema_version VALUES (?,?)", (memory_schema.CREW_SCHEMA_VERSION, now)
        )
        db.execute(
            "INSERT INTO member_database VALUES (1,?,?,?)",
            (memory_schema.MEMBER_DATABASE_FORMAT, member_id, store_id),
        )
        db.executemany(
            "INSERT INTO memory_meta (key,value,updated_at) VALUES (?,?,?)",
            ((memory_schema.LINEAGE_META_KEY, memory_schema.LINEAGE_CREW, now),),
        )
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def open_member_database(
    path: Path, *, member_id: str, store_id: str, **vector_options
) -> "VectorMemoryStore":
    """Open a canonically admitted member store without creating or migrating it.

    A store made before ``memory_schema.MEMBER_FTS_PATH_INDEX_SQL`` gains that index
    once, and one made before incarnation tokens gains their table once. The file
    keeps its journal mode.
    """
    store = _member_store(path, member_id=member_id, store_id=store_id, **vector_options)
    store.init()
    return store


def _member_store(
    path: Path, *, member_id: str, store_id: str, **vector_options
) -> "VectorMemoryStore":
    """A member store bound to its canonical identity, not yet opened."""

    from kiro_crew import vector_memory as vm  # circular import: the facade imports this module

    VectorMemoryStore = vm.VectorMemoryStore

    store = VectorMemoryStore(path, **vector_options)
    store._member_identity = (member_id, store_id)
    store._memory_store_name = store_id
    return store


def declared_store(
    path: Path, *, store_id: str, config: KiroCrewConfig, **vector_options
) -> "VectorMemoryStore":
    """The store *store_id* declares, bound the way its declaration says, NOT yet opened.

    A declared V2 store is bound to its canonical member identity, so ``init()``
    admits it through the ``mode=rw`` identity check :func:`open_member_database`
    takes and never creates or migrates it. Every other declaration gets the V1
    store, whose ``init()`` refuses a member file. That is the one choice every
    opener of a NAMED store has to make. A caller making it by hand has to know
    that a member store must not be opened with a bare ``init()``, which raises
    "Private memory requires canonical member admission" on every V2 file.

    Returned unopened, so a caller holds the handle before ``init()`` runs and
    can close it on any path out of the open (a cancellation, the CLI's settlement
    of a database it created). *config* is the loaded config, read for the
    declaration and passed on as the store's own ``config=``.

    The global store is V1 whatever its entry says, as it is to
    :func:`kiro_crew.memory_stores.memory_store_version`, so a hand-edited
    ``default`` record cannot route the operator's own memory through member
    admission.
    """

    from kiro_crew import vector_memory as vm  # circular import: the facade imports this module

    VectorMemoryStore = vm.VectorMemoryStore

    declaration = config.memory_stores.get(store_id)
    if (
        memory_stores.named_store_or_empty(store_id)
        and declaration is not None
        and declaration.memory_version == 2
    ):
        return _member_store(
            path,
            member_id=declaration.owner_member_id,
            store_id=store_id,
            config=config,
            **vector_options,
        )
    return VectorMemoryStore(path, config=config, **vector_options)


def _write_history(self: VectorMemoryStore, day: str, content: str) -> None:
    """Publish current history and its search projection; caller owns transaction."""

    from kiro_crew import vector_memory as vm  # circular import: the facade imports this module

    _now_iso = vm._now_iso

    from kiro_crew.hooks import FileTooLargeError
    from kiro_crew.memory import MemoryStore

    max_bytes = MemoryStore._HISTORY_SNAPSHOT_MAX_BYTES
    if len(content.encode("utf-8")) > max_bytes:
        raise FileTooLargeError(f"Member history exceeds the {max_bytes}-byte write limit")
    with self._db_lock:
        row = self.db.execute("SELECT revision FROM memory_history WHERE day=?", (day,)).fetchone()
        revision = (row[0] if row else 0) + 1
        now = _now_iso()
        self.db.execute(
            "INSERT INTO memory_history VALUES (?,?,?,?) ON CONFLICT(day) DO UPDATE SET "
            "content=excluded.content,revision=excluded.revision,updated_at=excluded.updated_at",
            (day, content, revision, now),
        )
        # By rowid through memory_schema.MEMBER_FTS_PATH_INDEX_SQL: `path` is UNINDEXED.
        self.db.execute(
            "DELETE FROM memory_fts WHERE rowid IN (SELECT id FROM memory_fts_content WHERE c0=?)",
            (f"history:{day}",),
        )
        self.db.execute(
            "INSERT INTO memory_fts(path,content) VALUES (?,?)", (f"history:{day}", content)
        )


def _append_history(self: VectorMemoryStore, entry: str) -> None:
    from kiro_crew import vector_memory as vm  # circular import: the facade imports this module
    from kiro_crew.memory import memory_zone

    datetime = vm.datetime

    # The callers hold the write transaction, so this reads only the zone already
    # published: each caller finds it once before taking the lock, where finding it
    # can read the host's zone files.
    zone = memory_zone(refresh=False)
    with self._db_lock:
        now = datetime.now(zone).astimezone(zone)
        day = now.date().isoformat()
        row = self.db.execute("SELECT content FROM memory_history WHERE day=?", (day,)).fetchone()
        content = row[0] if row else f"# {day}\n"
        content += f"\n#### {now.strftime('%H:%M %Z')}\n{entry.strip()}\n"
        self._write_history(day, content)


def append_history(self: VectorMemoryStore, entry: str) -> None:
    if self.algorithm_version != "v2":
        raise ValueError("Database history requires member memory")
    from kiro_crew.memory import memory_zone

    memory_zone()  # Before the lock: see _append_history.
    with self._db_lock:
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self._append_history(entry)
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise


def read_history_entries(
    self: VectorMemoryStore,
    *,
    since: str | None = None,
    limit: int = 366,
    max_bytes: int = 8 * 1024 * 1024,
) -> list[dict]:
    from kiro_crew.hooks import FileTooLargeError

    with self._db_lock:
        rows = self.db.execute(
            # Guard the projection in SQLite, before a text value crosses into
            # Python. BLOB length counts UTF-8 bytes, including embedded NULs.
            "SELECT day,CASE WHEN length(CAST(content AS BLOB))<=? THEN content END AS content,"
            "length(CAST(content AS BLOB)) AS content_bytes,updated_at "
            "FROM memory_history WHERE (? IS NULL OR day>=?) "
            "ORDER BY day DESC LIMIT ?",
            (max_bytes, since, since, limit),
        )
        result: list[dict] = []
        size = 0
        for row in rows:
            if row["content"] is None:
                raise FileTooLargeError(f"Member history exceeds the {max_bytes}-byte read limit")
            if size + row["content_bytes"] > max_bytes:
                break
            size += row["content_bytes"]
            result.append(
                {
                    "date": row["day"],
                    "path": f"history:{row['day']}",
                    "content": row["content"],
                    "updated_at": row["updated_at"],
                }
            )
        return list(reversed(result))


def _read_editable_history_for_day(self: VectorMemoryStore, day: str) -> str:
    from kiro_crew.hooks import FileTooLargeError
    from kiro_crew.memory import MemoryStore

    max_bytes = MemoryStore._HISTORY_SNAPSHOT_MAX_BYTES
    with self._db_lock:
        row = self.db.execute(
            "SELECT CASE WHEN length(CAST(content AS BLOB))<=? THEN content END "
            "FROM memory_history WHERE day=?",
            (max_bytes, day),
        ).fetchone()
        if row is not None and row[0] is None:
            raise FileTooLargeError(f"Member history exceeds the {max_bytes}-byte read limit")
        return row[0] if row else ""


def read_editable_history(self: VectorMemoryStore) -> str:
    from kiro_crew import vector_memory as vm  # circular import: the facade imports this module
    from kiro_crew.memory import memory_zone

    datetime = vm.datetime

    zone = memory_zone()
    day = datetime.now(zone).astimezone(zone).date().isoformat()
    with self._db_lock:
        return self._read_editable_history_for_day(day)


def replace_today_history(
    self: VectorMemoryStore,
    content: str,
    *,
    expected_baseline: str,
    validate_current: Callable[[str], None],
) -> bool:
    from kiro_crew import vector_memory as vm  # circular import: the facade imports this module
    from kiro_crew.memory import memory_zone

    datetime = vm.datetime

    zone = memory_zone()
    day = datetime.now(zone).astimezone(zone).date().isoformat()
    with self._db_lock:
        self.db.execute("BEGIN IMMEDIATE")
        try:
            current = self._read_editable_history_for_day(day)
            validate_current(current)
            if current != expected_baseline:
                self.db.rollback()
                return False
            self._write_history(day, content)
            self.db.commit()
            return True
        except BaseException:
            self.db.rollback()
            raise


def search_memory(self: VectorMemoryStore, query: str, *, limit: int = 5) -> list[dict]:
    from kiro_crew._sqlite_compat import fts5_quote_tokens

    match = " ".join(fts5_quote_tokens(query))
    if not match:
        return []
    with self._db_lock:
        rows = self.db.execute(
            "SELECT path,snippet(memory_fts,1,'>>>','<<<','...',32) AS snippet,rank "
            "FROM memory_fts WHERE memory_fts MATCH ? ORDER BY rank",
            (match,),
        )
        result = []
        for row in rows:
            metadata = record_meta.get_record_metadata(self.db, row["path"])
            if metadata and not record_meta.eligible(metadata):
                continue
            result.append(dict(row))
            if len(result) >= limit:
                break
        return result


def rebuild_memory_index(self: VectorMemoryStore) -> int:
    with self._db_lock, self.db:
        self.db.execute("DELETE FROM memory_fts")
        items = self.db.execute(
            "SELECT id,kind=?,COALESCE(key,''),text FROM memory_items WHERE is_deleted=0",
            (memory_schema.KIND_EPISODE,),
        )
        # A fact's or rule's text is its value_json: index it as sync_record does.
        self.db.executemany(
            "INSERT INTO memory_fts(path,content) VALUES (?,?)",
            (
                (item_id, f"{key} {text if episode else memory_v2.visible_text(text)}")
                for item_id, episode, key, text in items
            ),
        )
        self.db.execute(
            "INSERT INTO memory_fts(path,content) SELECT 'history:'||day,content FROM memory_history"
        )
        return self.db.execute("SELECT COUNT(*) FROM memory_fts").fetchone()[0]


def consolidation_receipt(self: VectorMemoryStore, source_id: str) -> dict | None:
    """Read a committed source span before repeating an extraction."""
    with self._db_lock:
        row = self.db.execute(
            "SELECT source_total,source_count,source_digest,receipt_json "
            "FROM memory_consolidations WHERE source_id=?",
            (source_id,),
        ).fetchone()
        return (
            {
                "source_total": row[0],
                "source_count": row[1],
                "source_digest": row[2],
                "receipt": json.loads(row[3]),
            }
            if row
            else None
        )


def _member_consolidation_confidence(item: dict) -> float | None:
    """The confidence :func:`apply_consolidation` validates *item* at, or ``None`` if it skips.

    It skips a confidence ``float()`` cannot read or that is not finite. A number
    outside ``0..1``, an integer too large for a float included, is clamped into range
    with a warning by the memory import bound (``bulk_ingest._import_confidence``), so
    the fact is kept and the pass never raises. The consolidation size screen
    (``history_consolidation_memory._refuse_oversized_semantic``) reads the same answer.
    """
    raw = item.get("confidence", 0.5)
    try:
        if not math.isfinite(float(raw)):
            return None
    except OverflowError:
        pass  # an integer too large for a float: the bound clamps it to 1.0
    except (TypeError, ValueError):
        return None
    # Every value left is a number or numeric text, so the replacement is never used.
    return _bulk_ingest._import_confidence(raw, 0.5, writer="member consolidation")


def _member_consolidation_metadata(item: dict) -> tuple[dict, list[str]]:
    """The metadata :func:`apply_consolidation` writes *item* with, and the names it drops.

    Raises ``ValueError`` where that writer skips the item and counts it in the receipt's
    ``metadata_rejected``: metadata that is not an object, or a known field with an
    invalid value. The consolidation size screen
    (``history_consolidation_memory._refuse_oversized_semantic``) asks the same question,
    so it never refuses for size an item this writer skips for its metadata.
    """
    return record_meta.normalize_extracted_metadata(item.get("metadata"))


def apply_consolidation(
    self: VectorMemoryStore,
    *,
    source_id: str,
    session_key: str,
    source_total: int,
    result: dict,
    snapshot: dict,
    messages: list[dict],
    facets: memory_schema.MemoryFacets | None = None,
    kind_routing: KindRouting | None = None,
    lesson_dedup_mode: str = "off",
) -> dict:
    """Publish one extracted span, its provenance and retry receipt atomically.

    Embeddings remain NULL until the writer's maintenance sweep. No provider,
    transcript or filesystem operation takes place inside this transaction.
    After the commit the rows it wrote are queued for that sweep
    (``embedding_repair.queue_fresh_vectors``), so they get their vector ahead
    of any backlog instead of waiting their turn behind it.

    *kind_routing* is the ``route_consolidation_by_kind`` answer for this
    *result*; its bounded log is written inside the same transaction, so a
    replayed span (which returns the stored receipt) logs nothing twice.

    *lesson_dedup_mode* is ``memory.member_lesson_dedup``
    (:mod:`kiro_crew.memory_lesson_dedup`): under ``enforce`` a lesson that is a
    textual copy of a live one is counted and not written, and every new lesson
    row is queued for the vector step the embedding backfill runs.

    *session_key* and the first and last rows of *messages* are stored as each
    written record's position (:mod:`kiro_crew.memory_record_position`), in a
    savepoint of this transaction, so ``memory_recall`` ``open`` can find the
    span again. A position write SQLite refuses is rolled back alone: the span's
    records and receipt still commit, without a position.
    """

    from kiro_crew import vector_memory as vm  # circular import: the facade imports this module
    from kiro_crew.consolidation_semantic_shape import read_delete_flags

    _EPISODIC_TEXT_MAX = vm._EPISODIC_TEXT_MAX
    _EPISODIC_TEXT_MIN = vm._EPISODIC_TEXT_MIN
    _contains_injection = vm._contains_injection
    _lesson_key = vm._lesson_key
    _now_iso = vm._now_iso
    uuid4 = vm.uuid4

    if self.algorithm_version != "v2" or not source_id:
        raise ValueError("Consolidation requires a member database and stable source id")
    if type(source_total) is not int or source_total < len(messages):
        raise ValueError("Consolidation source total cannot precede its message count")
    result = read_delete_flags(result, vm.logger)
    source_count = len(messages)
    source_digest = consolidation_source_digest(messages)
    source = f"consolidation:{session_key}"
    receipt: dict = {"source_id": source_id, "semantic": 0, "episodic": 0, "lessons": 0}
    from kiro_crew.memory import memory_zone

    memory_zone()  # Before the lock: see _append_history.
    # Model metadata the schema cannot take: unknown field names dropped from
    # facts that still land, and facts skipped for an invalid known field.
    fields_dropped = metadata_rejected = 0
    dedup = lesson_dedup.DedupLog(lesson_dedup_mode)
    new_lessons: list[str] = []
    fresh: dict[str, list[str]] = {"fact": [], "episode": [], "directive": []}
    with self._db_lock:
        self.db.execute("BEGIN IMMEDIATE")
        try:
            previous = self.db.execute(
                "SELECT source_total,source_count,source_digest,receipt_json "
                "FROM memory_consolidations WHERE source_id=?",
                (source_id,),
            ).fetchone()
            if previous:
                if tuple(previous[:3]) != (source_total, source_count, source_digest):
                    raise ValueError("Consolidation source identity changed")
                self.db.rollback()
                return json.loads(previous[3])
            if kind_routing is not None:
                # What the store held before this span writes, read for the log only.
                kind_routing = capture_prior_in_transaction(self.db, kind_routing)
            semantic = result.get("semantic")
            for item in (semantic if isinstance(semantic, list) else [])[
                :_MAX_SEMANTIC_PER_CONSOLIDATION
            ]:
                if not isinstance(item, dict) or not isinstance(item.get("key"), str):
                    continue
                key = item["key"]
                if item.get("delete"):
                    before = self.db.execute(
                        "SELECT * FROM semantic_memory WHERE key=? AND is_deleted=0", (key,)
                    ).fetchone()
                    if before:
                        record_meta.propose_conflict(
                            self.db,
                            kind="fact",
                            record_id=key,
                            before=dict(before),
                            after=dict(before, is_deleted=1),
                            source=source,
                            operation="forget",
                        )
                    continue
                confidence = _member_consolidation_confidence(item)
                if confidence is None or item.get("value") is None:
                    continue
                value = item["value"]
                if self.validate_semantic(key, value, confidence, source) is not None:
                    continue
                # One item's metadata decides that item only: a raise here
                # would roll back the whole span, and every retry re-bills the
                # extraction that produced it.
                try:
                    metadata, dropped = _member_consolidation_metadata(item)
                except ValueError as exc:
                    metadata_rejected += 1
                    # The reason names the field, never its untrusted value.
                    logger.warning(
                        "Member consolidation of %s skipped %r: invalid metadata: %s",
                        session_key,
                        key,
                        exc,
                    )
                    continue
                if dropped:
                    fields_dropped += len(dropped)
                    logger.warning(
                        "Member consolidation of %s dropped unknown metadata field(s) %s "
                        "from %r; the fact keeps its known fields",
                        session_key,
                        record_meta.describe_fields(dropped),
                        key,
                    )
                metadata.setdefault("source_ref", source_id)
                # Same identity resolution as set_semantic: a fact already
                # held by another key (or written earlier in this batch)
                # updates that key instead of inserting a duplicate holder.
                key = record_meta.identity_key(self.db, key, metadata)
                evidence = record_meta.verified_correction(
                    key=key,
                    before=snapshot.get(key, {}),
                    value=value,
                    quote=item.get("correction_quote"),
                    messages=messages,
                    session_key=session_key,
                )
                reaffirmed: list[str] = []
                rejection = self._write_semantic(
                    key,
                    json.dumps(value, ensure_ascii=False),
                    confidence,
                    source,
                    metadata=metadata,
                    expected_revision=evidence.revision if evidence else None,
                    correction=evidence,
                    _consolidation=True,
                    _reaffirmed=reaffirmed,
                )
                if not rejection and not reaffirmed:
                    receipt["semantic"] += 1
                    fresh["fact"].append(key)
                    if facets:
                        self.db.execute(
                            memory_schema.FACET_STAMP_SQL,
                            memory_schema.facet_stamp_params(f"key:{key}", facets),
                        )
            episodes = result.get("episodic")
            for item in (episodes if isinstance(episodes, list) else [])[
                :_MAX_EPISODIC_PER_CONSOLIDATION
            ]:
                if not isinstance(item, dict) or not isinstance(item.get("text"), str):
                    continue
                text = item["text"].strip()
                tags = item.get("tags", [])
                try:
                    importance = float(item.get("importance", 0.5))
                except (TypeError, ValueError):
                    continue
                # A lone surrogate is JSON-legal but not UTF-8 encodable: the
                # lookup below binds the text, and a raise there would roll back
                # the whole span, so the item is skipped instead.
                if (
                    not _EPISODIC_TEXT_MIN <= len(text) <= _EPISODIC_TEXT_MAX
                    or not utf8_encodable(text)
                    or _contains_injection(text)
                    or not isinstance(tags, list)
                    or any(not isinstance(tag, str) for tag in tags)
                    or not math.isfinite(importance)
                    or not 0 <= importance <= 1
                ):
                    continue
                if self.db.execute(
                    "SELECT 1 FROM episodic_memories WHERE text=? AND is_deleted=0", (text,)
                ).fetchone():
                    continue
                item_id = str(uuid4())
                self.db.execute(
                    memory_schema.episodic_insert(self._lineage),
                    memory_schema.episodic_insert_params(
                        self._lineage,
                        item_id,
                        session_key,
                        text,
                        None,
                        json.dumps([tag.strip().lower()[:50] for tag in tags[:10] if tag.strip()]),
                        importance,
                        _now_iso(),
                        source,
                    ),
                )
                self._record_mutation(
                    "episode",
                    item_id,
                    None,
                    source,
                    metadata={"source_ref": source_id},
                    operation="create",
                )
                if facets:
                    self.db.execute(
                        memory_schema.FACET_STAMP_SQL,
                        memory_schema.facet_stamp_params(item_id, facets),
                    )
                receipt["episodic"] += 1
                fresh["episode"].append(item_id)
            lessons = result.get("lessons")
            for item in (lessons if isinstance(lessons, list) else [])[
                :_MAX_LESSONS_PER_CONSOLIDATION
            ]:
                if (
                    not isinstance(item, dict)
                    or not isinstance(item.get("rule"), str)
                    or not item["rule"].strip()
                ):
                    continue
                rule = item["rule"].strip()
                negative = item.get("negative")
                negative = negative.strip() or None if isinstance(negative, str) else None
                raw_scope = item.get("repo_scope")
                if raw_scope is not None and (
                    not isinstance(raw_scope, str)
                    or raw_scope.strip()
                    and not scope_is_admissible(raw_scope)
                ):
                    continue
                scope = canonical_scope(raw_scope)
                if contains_volatile_lesson_fact(rule, negative) or oversized_lesson_reason(
                    rule, negative
                ):
                    continue
                # A lone surrogate is JSON-legal but not UTF-8 encodable, and
                # ``_lesson_key`` hashes rule plus scope via ``str.encode()``; a
                # raise here would abort the pass and roll back the whole
                # transaction, so skip the item instead.
                if not utf8_encodable(rule) or (scope is not None and not utf8_encodable(scope)):
                    continue
                key = _lesson_key(rule, scope)
                value = {
                    "rule": rule,
                    "negative": negative,
                    "category": normalize_lesson_category(
                        item.get("category", "knowledge"), strict=True
                    ),
                }
                if scope:
                    value["repo_scope"] = scope
                # The authored startup tier, same contract as write_lesson:
                # absent when unstated, never ``null``. Same policy as the
                # consolidator's own _save_lessons (extracted_lesson_applies).
                applies = extracted_lesson_applies(item.get("applies"), logger)
                if applies:
                    value["applies"] = applies
                if self.validate_semantic(key, value, 0.9, source) is not None:
                    continue
                leader = None
                if dedup.mode != lesson_dedup.MODE_OFF:
                    leader = lesson_dedup.text_leader_in_transaction(self, key, value)
                    if leader is not None:
                        dedup.fold(lesson_dedup.STEP_TEXT)
                        receipt["lessons_merged"] = receipt.get("lessons_merged", 0) + 1
                        continue
                existed = (
                    self.db.execute(
                        "SELECT 1 FROM semantic_memory WHERE key=? AND is_deleted=0", (key,)
                    ).fetchone()
                    if dedup.mode != lesson_dedup.MODE_OFF
                    else None
                )
                reaffirmed_lesson: list[str] = []
                if (
                    not self._write_semantic(
                        key,
                        json.dumps(value, ensure_ascii=False),
                        0.9,
                        source,
                        metadata={"source_ref": source_id},
                        _consolidation=True,
                        _reaffirmed=reaffirmed_lesson,
                    )
                    and not reaffirmed_lesson
                ):
                    receipt["lessons"] += 1
                    fresh["directive"].append(key)
                    if existed is None and dedup.mode != lesson_dedup.MODE_OFF:
                        new_lessons.append(key)
                    if facets:
                        self.db.execute(
                            memory_schema.FACET_STAMP_SQL,
                            memory_schema.facet_stamp_params(f"key:{key}", facets),
                        )
            entry = result.get("history_entry")
            # The history line is stored as text too: one that is not UTF-8
            # encodable is left out, as a blank one is, and the span applies.
            if isinstance(entry, str) and entry.strip() and utf8_encodable(entry):
                self._append_history(entry)
            # Present only when nonzero, so a clean span's receipt keeps its shape.
            if fields_dropped:
                receipt["metadata_fields_dropped"] = fields_dropped
            if metadata_rejected:
                receipt["metadata_rejected"] = metadata_rejected
            if kind_routing is not None:
                record_kind_routing_in_transaction(self, kind_routing, source)
            if dedup.mode != lesson_dedup.MODE_OFF:
                dedup.count("lessons", receipt["lessons"] + receipt.get("lessons_merged", 0))
                lesson_dedup.remember_pending_in_transaction(self.db, new_lessons)
                lesson_dedup.record_in_transaction(self.db, dedup)
            record_position.record_in_transaction(
                self.db,
                record_position.span_position(session_key=session_key, messages=messages),
                [f"key:{key}" for key in fresh["fact"] + fresh["directive"]] + fresh["episode"],
                _now_iso(),
            )
            self.db.execute(
                "INSERT INTO memory_consolidations VALUES (?,?,?,?,?,?)",
                (
                    source_id,
                    source_total,
                    source_count,
                    source_digest,
                    json.dumps(receipt),
                    _now_iso(),
                ),
            )
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
    self._invalidate_episodic_scoring()
    for kind, identities in fresh.items():
        _embedding_repair.queue_fresh_vectors(self, kind, identities)
    return receipt


class CopyReceiptError(RuntimeError):
    """The new row's undo receipt could not be read; the insert is rolled back."""


def seed_item_if_absent(
    self: VectorMemoryStore,
    item: Mapping[str, object],
    *,
    source_store: str,
    source_id: str,
    kind: str,
    metadata: Mapping[str, str] | None = None,
    copy_job: str | None = None,
    on_receipt: "Callable[[str, str, str], None] | None" = None,
    after_commit: "list[Callable[[], None]] | None" = None,
) -> dict:
    """Explicit owner-selected copy; authorization belongs to the API caller.

    No source vector or timestamp is transplanted. Copies are new memories,
    with a durable source reference, and cannot replace or retire a target
    row. Their deferred vectors are repaired by the normal backfill sweep.
    *metadata* is the source's record-metadata fields the copy keeps (its
    category and validity window), so a fact that expired at the source does
    not return as current here.

    An imported result carries ``revision``: the bulk edit's revision token
    for the new row, read inside the transaction that inserts it. An undo
    that sends it back forgets the copy only while no writer has changed it.

    *copy_job* names the copy job this copy belongs to (``memory_copy_job``);
    the provenance carries it as ``copy_job``. *on_receipt* is called with the
    kind, the new row's identity and that revision inside the inserting
    transaction, so the job's receipt commits with the copy or not at all.
    *after_commit* means the caller holds the write transaction (a copy job's
    group): the write takes a SAVEPOINT inside it, a failure raises for the
    caller to roll that row back, and post-commit work goes on the list.
    """

    from kiro_crew import vector_memory as vm  # circular import: the facade imports this module

    _now_iso = vm._now_iso

    if self.algorithm_version != "v2":
        raise ValueError("Explicit member seeding requires a private V2 destination")
    if not source_store or not source_id or kind not in memory_schema.ALL_KINDS:
        raise ValueError("A source store, item identity and valid memory kind are required")
    provenance = json.dumps(
        {
            "store": source_store,
            "item_id": source_id,
            "kind": kind,
            "copied_at": _now_iso(),
            "source": str(item.get("source", "")),
            **({"copy_job": copy_job} if copy_job else {}),
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    facets = memory_schema.MemoryFacets(derived_from=provenance, surface="owner_seed")
    receipt: dict[str, str] = {}
    made: list[str] = []  # the new row's identity, from inside its transaction

    def capture(identity: str) -> None:
        from kiro_crew import memory_edit  # the edit module imports the store facade

        # The same token the bulk forget compares; this connection sees the
        # insert it has not committed yet. Without it a copy could never be
        # undone, so the insert is rolled back instead.
        try:
            entries = memory_edit.refresh_records(self, [{"kind": kind, "id": identity}])
        except vm.sqlite3.OperationalError as exc:
            from kiro_crew.memory_copy_job import retryable

            if retryable(exc):
                # Busy, locked or I/O: the caller's group rolls back and tries again later.
                raise
            raise CopyReceiptError(f"copy receipt for {identity} could not be read") from exc
        except (ValueError, vm.sqlite3.Error) as exc:
            raise CopyReceiptError(f"copy receipt for {identity} could not be read") from exc
        if len(entries["entries"]) != 1:
            raise CopyReceiptError(f"copy receipt for {identity} is missing")
        receipt["revision"] = entries["entries"][0]["revision"]
        made.append(identity)
        if on_receipt is not None:
            on_receipt(kind, identity, receipt["revision"])

    if kind != memory_schema.KIND_EPISODE:
        key = str(item.get("key", ""))
        try:
            value = json.loads(str(item["value_json"])) if "value_json" in item else item["value"]
        except (ValueError, TypeError, KeyError):
            return {"outcome": "rejected", "reason": "Invalid semantic value", "id": key}
        outcome = self.set_semantic_if_absent(
            key,
            value,
            1.0,
            "user_seed",
            facets=facets,
            metadata=dict(metadata or {}) or None,
            before_commit=capture,
            revive_forgotten=True,
            after_commit=after_commit,
        )
        return {"outcome": outcome, "id": memory_schema.semantic_item_id(key), **receipt}
    text = str(item.get("text", ""))
    raw_tags = item.get("tags", [])
    try:
        tags = json.loads(raw_tags) if isinstance(raw_tags, str) else raw_tags
    except ValueError:
        tags = []
    if not isinstance(tags, list):
        tags = []
    try:
        raw_importance = item.get("importance", 0.5)
        importance = float(raw_importance) if isinstance(raw_importance, (int, float, str)) else 0.5
    except (ValueError, TypeError):
        importance = 0.5
    with self._db_lock:
        # Source identity survives owner corrections and forgetting. A
        # retry must not re-import the old text after either operation. The
        # lookup by the provenance's ``item_id`` is the expression the
        # ``idx_mi_copy_origin`` index holds (``memory_copy_job``), so it does
        # not scan every earlier episode; without that index it still answers.
        from kiro_crew.memory_copy_job import UNDONE_TOMBSTONE

        revivable = (
            f"CASE WHEN {UNDONE_TOMBSTONE} THEN 1 ELSE 0 END"
            if self._lineage == memory_schema.LINEAGE_CREW
            else "0"
        )
        for previous in self.db.execute(
            f"SELECT id, derived_from, text, is_deleted, {revivable} AS undone "
            f"FROM {self._epi_rel} WHERE derived_from IS NOT NULL{self._epi_guard} "
            "AND json_valid(derived_from) AND json_extract(derived_from, '$.item_id') = ?",
            (source_id,),
        ).fetchall():
            try:
                origin = json.loads(previous["derived_from"])
            except (ValueError, TypeError):
                continue
            # A copy a copy job's undo forgot, with nothing written to it since
            # (``memory_copy_job.UNDONE_TOMBSTONE``): copying it again imports it.
            # A restored or edited one is still this source's copy: already
            # there while it holds the same text, else the target kept its own.
            if (
                isinstance(origin, dict)
                and not previous["undone"]
                and (
                    origin.get("store"),
                    origin.get("item_id"),
                    origin.get("kind"),
                )
                == (source_store, source_id, kind)
            ):
                same = not previous["is_deleted"] and previous["text"] == text.strip()
                return {"outcome": "existing" if same else "kept_own", "id": previous["id"]}
        if self.has_episodic_text(text):
            return {"outcome": "existing", "id": ""}
        written = self.write_episodic_outcome(
            text,
            tags=tags,
            importance=importance,
            source="user_seed",
            preserve_existing=True,
            defer_embedding=True,
            facets=facets,
            metadata=dict(metadata or {}) or None,
            before_commit=capture,
            after_commit=after_commit,
        )
        if written is vm.EpisodicWriteOutcome.DUPLICATE:
            # The store's own dedup matched an active episode (its text after
            # the write's normalization): the memory is already there.
            return {"outcome": "existing", "id": ""}
        if written is not vm.EpisodicWriteOutcome.WRITTEN:
            # The text itself is refused (length, injection screen); a full
            # store is v1 only, and a copy never targets one.
            return {"outcome": "rejected", "reason": f"Episode refused: {written.value}", "id": ""}
        row = self._fetch_one_locked(
            f"SELECT id, derived_from FROM {self._epi_rel} WHERE id = ?{self._epi_guard}",
            (made[0] if made else "",),
        )
        if row is None or row["derived_from"] != provenance:
            # Provenance is essential for owner-selected copies, unlike a
            # best-effort carve facet. Never report a successful untraced copy.
            # A grouped write is rolled back by its caller's SAVEPOINT instead.
            if row is not None and after_commit is None:
                self.delete_episodic(row["id"], source="seed_provenance_failed")
            raise RuntimeError("Memory copy provenance could not be saved")
    return {"outcome": "imported", "id": row["id"], **receipt}
