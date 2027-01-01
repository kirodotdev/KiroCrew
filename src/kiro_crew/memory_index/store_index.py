"""One memory store's index: built in the background, kept fresh from the change log.

This is the part every backend shares, and where the guarantees live:

- **Fresh.** Before a search, the changes the store's change log holds past the
  backend's ``applied_seq`` are read back from the store and applied, so a
  write from any process is searchable at the next query. Past
  :data:`CATCH_UP_MAX` changes the index is rebuilt instead, and the caller
  scans until it is.
- **Never a deleted memory.** A search answers candidate *identities* only. The
  caller reads those rows from the store with its own ``is_deleted = 0`` guard.
- **Build, then swap.** A rebuild reads one snapshot of the store on a
  background thread and swaps in only when it finished; until then the caller
  scans as it does without an index.
- **One embedding space.** A build records the store's embedding signature; a
  store whose signature changed rebuilds.

``memory.index.mode`` decides whether any of it runs: ``on`` (the config default)
answers from the index whenever it is ready, ``off`` never builds and keeps no
change log, ``shadow`` builds and compares the index's candidates with the scan's
answer without changing it. A store opened without settings reads ``off``.

**Follower.** A store opened with ``_index_follower`` set (a recall-pool child,
:mod:`kiro_crew.recall_pool_v2`) never writes the store or the index directory for
its index: it does not take the directory, install, trim or strip the change log.
It opens the generation the owner saved read-only (``local.open_saved``: the vector
file memory-mapped, so every follower shares those pages) and keeps the changes
since that save in memory, caught up from the log the owner keeps; when nothing
usable is saved, or the log does not reach back to the save, it builds its own
index in memory. With no log installed it scans. The owner saves its vectors
before it trims the log, so the saved file always covers what the log dropped.
"""

from __future__ import annotations

import logging
import math
import struct
import threading
import time
import unicodedata
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from kiro_crew import _sqlite_compat, memory_v2
from kiro_crew.memory_index import changelog
from kiro_crew.memory_index.build_child import CHILD_TIMEOUT_SECS
from kiro_crew.memory_index.contract import (
    EmbeddingSpace,
    IndexDoc,
    IndexQuery,
    MemoryIndex,
    MemoryIndexError,
    StoreRef,
)
from kiro_crew.memory_index.registry import create_index_backend, missing_dependency

if TYPE_CHECKING:
    from kiro_crew.vector_memory import VectorMemoryStore

logger = logging.getLogger(__name__)

INDEX_MODES: Final = ("off", "shadow", "on")
#: Names the text a doc's words are cut from (:func:`fact_search_text`) and how
#: ``memory_v2.terms`` cuts it. A build records it, so one whose words were cut
#: another way rebuilds. ``w3``: an Indic word is kept whole across its vowel signs
#: and counts from three code points.
DOC_WORDS: Final = "w3"
#: Changes applied in line before a search; more than this rebuilds instead.
CATCH_UP_MAX: Final = 2000
#: Applied log rows a catch-up lets pile up before it trims them, so one write
#: transaction covers many recalls instead of one each.
TRIM_EVERY: Final = 256
#: Vector candidates asked of the backend first; deepened (x4 each time, up to
#: :data:`VECTOR_K_MAX`) until the ranking cannot reach past the last one.
VECTOR_K: Final = 256
VECTOR_K_MAX: Final = 16384
#: Term candidates per search; a search that fills it hands back to the scan.
TERMS_K: Final = 4096
#: How far below the admission floor the vector side still reads: the index's
#: i8 scalars move a cosine by up to about this much, and recall re-scores every
#: candidate from the store's float32 vector.
FLOOR_MARGIN: Final = 0.02
#: How often a follower holding its own build looks for the owner's save.
SAVED_PROBE_SECS: Final = 5.0
#: Longest a follower waits for the owner's first save before it builds its own.
OWNER_SAVE_WAIT_SECS: Final = 60.0
_EMBED_SIG_KEY: Final = "embedding_space_sig"
#: The store connection's own busy timeout (``vector_memory_lifecycle._BUSY_TIMEOUT_MS``),
#: put back after the change-log install's no-wait attempt.
_STORE_BUSY_TIMEOUT_MS: Final = 5000
_INDEX_DIR_SUFFIX: Final = ".index"

# One background build at a time per process, across stores: a build is CPU-heavy
# and must not take several cores from live turns.
_build_slot = threading.BoundedSemaphore(1)


@dataclass(frozen=True)
class IndexSettings:
    mode: str = "off"
    backend: str = "local"
    exact_rows: int = 20_000


def settings_from(memory_cfg: object) -> IndexSettings:
    """``memory.index`` as the store reads it; anything unreadable is ``off``."""
    section = getattr(memory_cfg, "index", None)
    mode = getattr(section, "mode", "off")
    backend = getattr(section, "backend", "local")
    exact_rows = getattr(section, "exact_rows", 20_000)
    return IndexSettings(
        mode=mode if mode in INDEX_MODES else "off",
        backend=backend if isinstance(backend, str) and backend else "local",
        exact_rows=(
            exact_rows
            if isinstance(exact_rows, int) and not isinstance(exact_rows, bool)
            else 20_000
        ),
    )


def _normalized(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def _unit(blob: bytes | None, dim: int) -> bytes | None:
    if not blob or len(blob) != dim * 4:
        return None
    values = struct.unpack(f"{dim}f", blob)
    norm = math.sqrt(sum(v * v for v in values))
    if not norm or not math.isfinite(norm):
        return None
    return struct.pack(f"{dim}f", *(v / norm for v in values))


def fact_search_text(key: str, value_json: str, identity: dict | None) -> str:
    """The text V2 fact admission reads for a row: its label and visible value."""
    details = ", ".join(
        str(identity[field])
        for field in ("subject", "predicate", "scope")
        if identity and identity.get(field)
    )
    label = f"{key} ({details})" if details else key
    return f"{label.replace('.', ' ').replace('_', ' ')} {memory_v2.visible_text(value_json)}"


def semantic_kind(key: str) -> str:
    if key.startswith("lesson."):
        return "directive"
    return "pref" if key.startswith("pref.") else "fact"


def _semantic_doc(row: Any, identity: dict | None, dim: int) -> IndexDoc:
    text = fact_search_text(row["key"], row["value_json"], identity)
    kind = semantic_kind(row["key"])
    return IndexDoc(
        ("semantic", row["key"]),
        kind,
        _unit(row["embedding"], dim),
        _normalized(text),
        " ".join(sorted(memory_v2.terms(text))),
        {"kind": kind, "rel": "semantic"},
    )


def _episode_doc(row: Any, dim: int) -> IndexDoc:
    text = str(row["text"])
    return IndexDoc(
        ("episodic", row["id"]),
        "episode",
        _unit(row["embedding"], dim),
        _normalized(text),
        " ".join(sorted(memory_v2.terms(text))),
        {"kind": "episode", "rel": "episodic"},
    )


def _identities(db: Any, keys: list[str] | None) -> dict[str, dict]:
    sql = (
        "SELECT record_id, subject, predicate, scope FROM memory_record_meta "
        "WHERE kind IN ('fact','directive') AND (subject != '' OR predicate != '')"
    )
    params: list[str] = []
    if keys is not None:
        if not keys:
            return {}
        sql += f" AND record_id IN ({', '.join('?' for _ in keys)})"
        params = [f"key:{key}" for key in keys]
    try:
        rows = db.execute(sql, params).fetchall()
    except Exception:  # a file with no record metadata yet carries no identities
        return {}
    return {
        row[0].removeprefix("key:"): {"subject": row[1], "predicate": row[2], "scope": row[3]}
        for row in rows
    }


class StoreIndex:
    """The index of one ``VectorMemoryStore``; created by :func:`index_for`."""

    def __init__(self, store: VectorMemoryStore, settings: IndexSettings) -> None:
        self._store = store
        self.settings = settings
        # The store's own lock, not a second one: recall already holds it when it
        # asks for candidates, and two locks taken in either order would deadlock.
        self._lock = store._db_lock
        self._backend: MemoryIndex | None = None
        self._ready = False
        self._building = False
        self._failed = ""
        self._open_failed = False
        #: :data:`_backend_installs` when the open failed: a later install retries it.
        self._open_failed_at = 0
        self._owner_fd: int | None = None
        self._log_reinstalled = False
        self._closed = False
        self._trimmed_seq = 0
        self._space = self._current_space()
        #: Build in a spawned child (its own interpreter lock) when the backend can
        #: adopt a generation written elsewhere; otherwise on this thread.
        self.in_child = True
        #: Read-only on the store: see "Follower" in the module docstring.
        self.follower = bool(getattr(store, "_index_follower", False))
        #: A follower that built its own index looks for the owner's save at most
        #: this often, and keeps the save it found for the next build.
        self._saved_probe_at = 0.0
        self._saved: Any = None
        #: Bound the wait for a child independently of the caller's deadline.
        self.child_timeout = CHILD_TIMEOUT_SECS
        #: ``shadow`` comparisons: kind -> [rows checked, rows the index missed].
        self.shadow: dict[str, list[int]] = {}
        #: Searches handed back to the scan because a limit was reached, per kind.
        self.fallbacks: dict[str, int] = {}

    def record_shadow(self, kind: str, checked: int, missed: int) -> None:
        with self._lock:
            totals = self.shadow.setdefault(kind, [0, 0])
            totals[0] += checked
            totals[1] += missed

    # -- setup ------------------------------------------------------------

    def _current_space(self) -> EmbeddingSpace:
        from kiro_crew import embeddings_shared

        store = self._store
        recorded = store._read_meta(_EMBED_SIG_KEY) if hasattr(store, "_read_meta") else None
        signature = recorded or embeddings_shared.default_embedding_space_signature()
        with store._db_lock:
            log_id = changelog.log_id(store.db) if store.db is not None else ""
        # The log's install id is part of what a build covers: a log another
        # process stripped and reinstalled restarts its counter, and a build made
        # against the old log must not read as current against the new one.
        return EmbeddingSpace(
            signature=f"{signature}:{store._embedding_dim}:{log_id}:{DOC_WORDS}",
            dim=store._embedding_dim,
        )

    def _index_dir(self) -> str | None:
        if self.follower:
            return None
        path = getattr(self._store, "_db_path", None)
        return str(path) + _INDEX_DIR_SUFFIX if path else None

    def _ensure_log(self) -> bool:
        store = self._store
        with store._db_lock:
            if changelog.is_installed(store.db, store._lineage):
                return True
            if self.follower:
                return False  # the owner installs it; until then this process scans
            if store.db.in_transaction:
                return False  # never install inside, or roll back, someone else's write
            # This runs on a recall's path, so it never waits for another
            # connection's write lock: a busy store scans now and installs the log on a
            # later recall.
            store.db.execute("PRAGMA busy_timeout=0")
            try:
                store.db.execute("BEGIN IMMEDIATE")
            except Exception:
                logger.debug("memory index: change log install skipped (store busy)", exc_info=True)
                return False
            finally:
                store.db.execute(f"PRAGMA busy_timeout={_STORE_BUSY_TIMEOUT_MS}")
            try:
                changelog.install(store.db, store._lineage)
                store.db.execute("COMMIT")
            except Exception:
                _sqlite_compat.rollback_if_open(store.db)
                logger.warning("memory index: could not install the change log", exc_info=True)
                return False
            # Writes made while no log existed reached no index: whatever build is
            # on disk is not to be trusted, however its seqs compare. The new log's
            # id is part of the space, so builds from here on carry it.
            self._ready = False
            self._log_reinstalled = True
            self._space = self._current_space()
            self._drop_backend()
        return True

    def _dependency_missing(self) -> bool:
        """Whether the backend cannot open here; marks the open failed when so.

        Checked before the change log is installed, so a host without the backend's
        package never writes to the store for an index it cannot open. Logged once
        per store, as a failed open is, and retried after an install
        (:func:`note_backend_installed`).
        """
        # Read before the probe: an install that finishes during it must still
        # read as newer than this failure, so the next recall retries the open.
        installs = _backend_installs
        missing = missing_dependency(self.settings.backend)
        if not missing:
            return False
        self._failed = missing
        self._open_failed = True
        self._open_failed_at = installs
        logger.info("memory index: %s; recall scans this store", missing)
        return True

    def _strip_log_now(self) -> None:
        """Strip a change log an earlier run installed, never waiting for the write lock.

        For the owner of a store whose backend cannot open: nothing would trim the log,
        and every write would grow it. Creates nothing.
        shortcut: a busy store keeps its log until the next start or install retries
        the open; retry on later recalls if a log left that way is seen to grow.
        """
        if self.follower:
            return  # the owner's index reads this log; only the owner strips it
        # Every statement on the store's shared connection runs under its lock; the
        # caller (``_usable``) holds it already, and the lock is reentrant.
        with self._store._db_lock:
            db = self._store.db
            if not changelog.is_present(db):
                return
            db.execute("PRAGMA busy_timeout=0")
            try:
                changelog.strip_now(db)
            finally:
                db.execute(f"PRAGMA busy_timeout={_STORE_BUSY_TIMEOUT_MS}")

    def _drop_backend(self) -> None:
        """Forget the open backend and close it, best effort: a derived index that
        fails to close is rebuilt, never allowed to fail the store."""
        backend, self._backend = self._backend, None
        if backend is not None:
            try:
                backend.close()
            except Exception:
                logger.warning("memory index: backend close failed", exc_info=True)

    def _own_index_dir(self) -> bool:
        """Take the index directory's owner lock, once. One process keeps a store's
        index on disk; any other process opening the same store scans instead."""
        directory = self._index_dir()
        if directory is None or self._owner_fd is not None:
            return True
        import os

        from kiro_crew.owner_only_files import mkdirs_owner_only, owner_only_opener
        from kiro_crew.platform_lock_compat import try_acquire_lock

        try:
            mkdirs_owner_only(directory)
            fd = owner_only_opener(os.path.join(directory, "owner.lock"), os.O_RDWR | os.O_CREAT)
        except OSError:
            logger.warning("memory index: cannot open %s", directory, exc_info=True)
            return False
        if not try_acquire_lock(fd, exclusive=True):
            os.close(fd)
            self._failed = "another process owns this store's index"
            return False
        self._owner_fd = fd
        return True

    def _open_backend(self) -> MemoryIndex | None:
        if self._backend is not None:
            return self._backend
        if self._open_failed:
            return None
        if not self._own_index_dir():
            return None
        # Read before the open, for the reason _dependency_missing gives.
        installs = _backend_installs
        try:
            backend = create_index_backend(self.settings.backend)
            backend.open(
                StoreRef(
                    store_id=str(getattr(self._store, "_db_path", "")), index_dir=self._index_dir()
                ),
                self._space,
                {"exact_rows": self.settings.exact_rows},
            )
        except Exception as exc:
            self._failed = f"{type(exc).__name__}: {exc}"
            self._open_failed = True
            self._open_failed_at = installs
            logger.warning(
                "memory index: backend %r did not open",
                self.settings.backend,
                # A missing dependency is one line, not a traceback per store.
                exc_info=not isinstance(exc, MemoryIndexError),
            )
            # This process owns the index, so nothing else reads the log: drop it
            # rather than let every write grow it with no index to trim it.
            if not self.follower:
                with self._store._db_lock:
                    changelog.strip_now(self._store.db)
            return None
        self._backend = backend
        status = backend.status()
        self._ready = (
            status.state == "ready"
            and status.space_signature == self._space.signature
            and not self._log_reinstalled
        )
        return backend

    # -- freshness --------------------------------------------------------

    def _docs_for(
        self, changes: list[tuple[int, str, str]]
    ) -> tuple[list[IndexDoc], list[tuple[str, str]]]:
        store = self._store
        dim = store._embedding_dim
        keys = sorted({ident for _seq, rel, ident in changes if rel == "semantic"})
        ids = sorted({ident for _seq, rel, ident in changes if rel == "episodic"})
        live: list[IndexDoc] = []
        seen: set[tuple[str, str]] = set()
        with store._db_lock:
            identities = _identities(store.db, keys)
            for start in range(0, len(keys), 500):
                chunk = keys[start : start + 500]
                marks = ", ".join("?" for _ in chunk)
                for row in store.db.execute(
                    f"SELECT key, value_json, embedding FROM semantic_memory WHERE is_deleted = 0 AND key IN ({marks})",
                    chunk,
                ):
                    live.append(_semantic_doc(row, identities.get(row["key"]), dim))
                    seen.add(("semantic", row["key"]))
            for start in range(0, len(ids), 500):
                chunk = ids[start : start + 500]
                marks = ", ".join("?" for _ in chunk)
                for row in store.db.execute(
                    f"SELECT id, text, embedding FROM episodic_memories WHERE is_deleted = 0 AND id IN ({marks})",
                    chunk,
                ):
                    live.append(_episode_doc(row, dim))
                    seen.add(("episodic", row["id"]))
        gone = [("semantic", key) for key in keys if ("semantic", key) not in seen]
        gone += [("episodic", i) for i in ids if ("episodic", i) not in seen]
        return live, gone

    def _catch_up(self, backend: MemoryIndex) -> bool:
        """Apply logged changes the backend has not seen. False: too many, rebuild."""
        if self.follower and self._own_build(backend) and self._found_owner_save():
            return False  # rebuild: the next build swaps the owner's save in
        store = self._store
        applied = backend.status().applied_seq
        with store._db_lock:
            current = changelog.current_seq(store.db)
            if current < applied:
                return False  # the log was recreated under this index: rebuild
            if current == applied:
                return True
            oldest = changelog.oldest_seq(store.db)
            if oldest and oldest > applied + 1:
                return False  # trimmed past what this index saw
            changes = changelog.changes_after(store.db, applied, CATCH_UP_MAX + 1)
        if len(changes) > CATCH_UP_MAX:
            return False
        if self.follower and _overlay_size(backend) + len(changes) > CATCH_UP_MAX:
            return False  # reopen the owner's newer save rather than hold every change
        if not changes or changes[0][0] != applied + 1:
            # Seqs are gapless, so a missing first row was trimmed by the owner
            # before this index saw it (a follower lags the owner): rebuild.
            return False
        live, gone = self._docs_for(changes)
        last = changes[-1][0] if changes else current
        # Only the last write advances the seq: when an earlier one lands and a
        # later one fails, the saved seq still says those changes are pending,
        # so the next catch-up applies them all again (both writes are idempotent).
        backend.remove(gone, seq=applied if live else last)
        if live:
            backend.upsert(live, seq=last)
        # Rows the backend has applied are never read again: a reopened index that
        # lags them rebuilds from the store, not from the log.
        if last - self._trimmed_seq >= TRIM_EVERY:
            self._trim(last)
        return True

    def _rebuilt(self, backend: MemoryIndex) -> Any:
        """A finished build, from a child process when the backend can adopt one."""
        from kiro_crew.memory_index.local import LocalIndex

        store = self._store
        if self.follower and isinstance(backend, LocalIndex):
            saved, self._saved = self._saved, None
            if saved is None:
                saved = self._await_owner_save()
            if saved is not None:
                return saved
        if isinstance(backend, LocalIndex) and backend.index_root is not None and self.in_child:
            from kiro_crew.memory_index.build_child import run_build_in_child

            root = backend.index_root
            built = run_build_in_child(
                str(store._db_path),
                str(root),
                self._space.signature,
                self._space.dim,
                timeout=self.child_timeout,
            )
            if built is not None:
                return backend.adopt(built[0], build_seq=built[1])
        docs, seq = snapshot_docs(str(store._db_path), store._embedding_dim)
        return backend.rebuild(iter(docs), build_seq=seq)

    def _owner_saved(self) -> Any:
        """A follower's build: the owner's saved generation opened read-only
        (``local.open_saved``), when the change log still holds every change since
        it was saved. ``None``: build from the store instead."""
        from kiro_crew.memory_index.local import open_saved

        path = getattr(self._store, "_db_path", None)
        if not path:
            return None
        handle = open_saved(str(path) + _INDEX_DIR_SUFFIX, self._space)
        if handle is None:
            return None
        seq = handle.build_seq  # type: ignore[attr-defined]
        store = self._store
        with store._db_lock:
            current = changelog.current_seq(store.db)
            oldest = changelog.oldest_seq(store.db)
        if current < seq or (oldest and oldest > seq + 1) or current - seq > CATCH_UP_MAX:
            handle.gen.close()  # type: ignore[attr-defined]
            return None
        return handle

    def _await_owner_save(self) -> Any:
        """The owner's save, waiting up to :data:`OWNER_SAVE_WAIT_SECS` while the
        owner has an index directory but no usable save yet (its first build is
        running): building a second copy here would hold that memory twice."""
        import os

        path = getattr(self._store, "_db_path", None)
        if os.name == "nt":
            return None  # Windows readers build their own (``local.open_saved``)
        root = str(path) + _INDEX_DIR_SUFFIX if path else ""
        deadline = time.monotonic() + OWNER_SAVE_WAIT_SECS
        while True:
            saved = self._owner_saved()
            if saved is not None or self._closed or not root or _has_saved_vectors(root):
                # A save that exists but was refused (another space, a log that does
                # not reach back to it) does not change by waiting.
                return saved
            if not os.path.isfile(os.path.join(root, "current")):
                return None
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.25)  # flake-ok: polls for another process's build, bounded

    @staticmethod
    def _own_build(backend: MemoryIndex) -> bool:
        """Whether *backend* holds an index built in this process (not a save it reads)."""
        from kiro_crew.memory_index.local import LocalIndex

        return isinstance(backend, LocalIndex) and not backend.reads_saved()

    def _found_owner_save(self) -> bool:
        """A follower that built its own index (the owner had saved none yet) finds
        the owner's save once one appears, checked every :data:`SAVED_PROBE_SECS`."""
        now = time.monotonic()
        if self._saved is not None:
            return True
        if now - self._saved_probe_at < SAVED_PROBE_SECS:
            return False
        self._saved_probe_at = now
        self._saved = self._owner_saved()
        return self._saved is not None

    def _build(self) -> None:
        try:
            with _build_slot:
                with self._lock:
                    # A store closed while this build waited for the slot keeps no
                    # index: reopening here would take an owner lock nobody frees.
                    backend = None if self._closed else self._open_backend()
                if backend is None:
                    return
                probe_t0 = time.monotonic()
                logger.warning("PROBE index build start follower=%s", self.follower)
                handle = self._rebuilt(backend)
                seq = handle.build_seq  # type: ignore[attr-defined]
                with self._lock:
                    if self._backend is not backend or self._closed:
                        _discard(backend, handle)  # closed or replaced while it ran
                        return
                    backend.swap(handle)
                    self._catch_up(backend)
                    self._ready = True
                    logger.warning(
                        "PROBE index ready follower=%s build_ms=%.0f",
                        self.follower,
                        (time.monotonic() - probe_t0) * 1000,
                    )
                    self._log_reinstalled = False
                    self._failed = ""
                self._trim(seq)
        except Exception as exc:
            self._failed = f"{type(exc).__name__}: {exc}"
            logger.warning("memory index: build failed", exc_info=True)
        finally:
            with self._lock:
                self._building = False

    def _trim(self, upto: int) -> None:
        if self.follower:
            return  # the owner trims what its own index applied
        from kiro_crew.memory_index.local import LocalIndex

        backend = self._backend
        if isinstance(backend, LocalIndex):
            # A follower reads the saved generation and catches up from the log, so
            # the saved vectors must cover what the trim drops.
            try:
                backend.save_saved_vectors()
            except Exception:
                logger.debug(
                    "memory index: vector save before trim failed; keeping the log", exc_info=True
                )
                return
        store = self._store
        with store._db_lock:
            if store.db.in_transaction:
                return  # a caller's open transaction is not this trim's to end
            try:
                store.db.execute("BEGIN IMMEDIATE")
                changelog.trim(store.db, upto)
                store.db.execute("COMMIT")
                self._trimmed_seq = max(self._trimmed_seq, upto)
            except Exception:
                if store.db.in_transaction:
                    store.db.execute("ROLLBACK")
                logger.debug("memory index: log trim skipped", exc_info=True)

    def _schedule_build(self) -> None:
        with self._lock:
            if self._building:
                return
            self._building = True
            self._ready = False
        threading.Thread(target=self._build, name="memory-index-build", daemon=True).start()

    # -- searching --------------------------------------------------------

    def _usable(self) -> MemoryIndex | None:
        """The backend when it can answer now; otherwise schedule what it needs."""
        if self.settings.mode == "off":
            return None
        with self._lock:
            if self._closed:
                return None
            if self._space != self._current_space():
                self._space = self._current_space()
                self._drop_backend()
                self._ready = False
            if self._building:
                return None
            if self._open_failed and self._open_failed_at != _backend_installs:
                # A dependency was installed since the open failed: try it once more.
                self._open_failed = False
                self._failed = ""
            if self._open_failed:
                return None  # no log either: an index that cannot open must not grow one
            try:
                # Only the owner reads and trims the log, so only the owner installs
                # it: a second process on the store scans and leaves the file alone.
                if not self._own_index_dir():
                    return None
                if self._backend is None and self._dependency_missing():
                    self._strip_log_now()
                    return None
                if not self._ensure_log():
                    return None
                backend = self._open_backend()
                if backend is None:
                    return None
                caught_up = self._ready and self._catch_up(backend)
            except Exception:
                # A full disk or a damaged index must not fail recall: scan, and
                # rebuild on the next search.
                logger.warning("memory index: catch-up failed; scanning", exc_info=True)
                self._ready = False
                return None
            if not caught_up:
                self._schedule_build()
                return None
            return backend

    def candidates(
        self,
        kind: str,
        query_text: str,
        query_vector: list[float] | None,
        *,
        min_match: int,
        floor: float,
    ) -> set[str] | None:
        """Every identity of *kind* (``semantic`` or ``episodic``) the caller could
        admit, or ``None`` when the index cannot say and the caller must scan.

        That is every row holding *min_match* query terms (exact), and every row
        whose cosine reaches *floor*: the vector search deepens until its last
        hit is under it. Below ``memory.index.exact_rows`` vectors that search
        compares every vector, so the set is exact; above it the backend searches
        an approximate graph and can miss a row near the floor, which ``shadow``
        counts before ``on`` is used. Either side running into its limit answers
        ``None``: a cut-off candidate set would silently change what recall returns.
        """
        backend = self._usable()
        if backend is None:
            return None
        rel = "semantic" if kind == "semantic" else "episodic"
        filters = {"rel": rel}
        found: set[str] = set()
        try:
            with self._lock:
                if query_vector is not None and len(query_vector) == self._space.dim:
                    blob = _unit(
                        struct.pack(f"{len(query_vector)}f", *query_vector), self._space.dim
                    )
                    if blob is not None:
                        nearest = _vector_candidates(backend, blob, filters, floor)
                        if nearest is None:
                            self.record_fallback(kind)
                            return None
                        found.update(nearest)
                terms = sorted(memory_v2.terms(query_text))
                if terms:
                    query = IndexQuery(
                        "terms",
                        TERMS_K,
                        text=" ".join(terms),
                        filters=filters,
                        min_match=min(min_match, len(terms)),
                    )
                    hits = backend.search(query)
                    if len(hits) >= TERMS_K:
                        self.record_fallback(kind)
                        return None
                    found.update(hit.ident[1] for hit in hits)
        except Exception:
            logger.warning("memory index: search failed; scanning", exc_info=True)
            return None
        return found

    def warm_state(self) -> str:
        """``ready`` when a search now is answered by the index (caught up first),
        ``building`` while a build runs (one is started if needed), ``scan`` when
        this process cannot use an index (it did not open, or no change log)."""
        if self._usable() is not None:
            return "ready"
        with self._lock:
            return "building" if self._building else "scan"

    def record_fallback(self, kind: str) -> None:
        """Count a search the index handed back to the scan."""
        self.fallbacks[kind] = self.fallbacks.get(kind, 0) + 1

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._ready = False
            saved, self._saved = self._saved, None
            if saved is not None:
                saved.gen.close()
            try:
                self._drop_backend()
            finally:
                # Released even when the backend fails to close, so the next
                # handle on this store can own the index.
                if self._owner_fd is not None:
                    import os

                    from kiro_crew.platform_lock_compat import release_lock

                    release_lock(self._owner_fd)
                    os.close(self._owner_fd)
                    self._owner_fd = None


def _has_saved_vectors(index_dir: str) -> bool:
    """Whether the generation ``current`` names under *index_dir* has its vectors
    saved; one that has not is still being built by its owner."""
    import os

    try:
        with open(os.path.join(index_dir, "current"), encoding="utf-8") as pointer:
            name = pointer.read().strip()
    except OSError:
        return False
    from kiro_crew.memory_index.local import _is_generation_name

    return _is_generation_name(name) and os.path.isfile(
        os.path.join(index_dir, name, "vectors.usearch")
    )


def _overlay_size(backend: MemoryIndex) -> int:
    """Docs a read-only saved generation holds in memory (``local.open_saved``)."""
    from kiro_crew.memory_index.local import LocalIndex

    return backend.overlay_size() if isinstance(backend, LocalIndex) else 0


def _discard(backend: MemoryIndex, handle: Any) -> None:
    """Drop a finished build that will never be swapped in."""
    from kiro_crew.memory_index.local import LocalIndex

    if isinstance(backend, LocalIndex):
        backend.discard(handle)


def snapshot_docs(db_path: str, dim: int) -> tuple[list[IndexDoc], int]:
    """Every live memory of the store at *db_path* as a document, and the log seq
    the snapshot covers.

    Read through its own read-only connection in one read transaction, so a
    build neither holds the store's lock nor blocks its writers, and the seq and
    the rows describe the same instant.
    """
    from pathlib import Path

    from kiro_crew._sqlite_compat import resolve_sqlite3
    from kiro_crew.sqlite_uri import read_only_uri

    sqlite3 = resolve_sqlite3()
    conn = sqlite3.connect(read_only_uri(Path(db_path)), uri=True, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    docs: list[IndexDoc] = []
    try:
        conn.execute("BEGIN")
        seq = changelog.current_seq(conn)
        identities = _identities(conn, None)
        for row in conn.execute(
            "SELECT key, value_json, embedding FROM semantic_memory WHERE is_deleted = 0"
        ):
            docs.append(_semantic_doc(row, identities.get(row["key"]), dim))
        for row in conn.execute(
            "SELECT id, text, embedding FROM episodic_memories WHERE is_deleted = 0"
        ):
            docs.append(_episode_doc(row, dim))
        conn.execute("COMMIT")
    finally:
        conn.close()
    return docs, seq


def _vector_candidates(
    backend: MemoryIndex, blob: bytes, filters: dict, floor: float
) -> list[str] | None:
    """Every vector at or above *floor* (with a margin for the index's coarser
    scalars), or ``None`` past :data:`VECTOR_K_MAX` hits."""
    k = VECTOR_K
    while True:
        hits = backend.search(IndexQuery("vector", k, vector=blob, filters=filters))
        if len(hits) < k or hits[-1].score < floor - FLOOR_MARGIN:
            return [hit.ident[1] for hit in hits]
        if k >= VECTOR_K_MAX:
            return None
        k *= 4


#: How many times this process installed a backend dependency. A store whose
#: index failed to open before the latest install opens it again.
_backend_installs = 0


def note_backend_installed() -> None:
    """A backend dependency was just installed (``memory_index_install``)."""
    global _backend_installs
    _backend_installs += 1


def index_log_unwanted(store: VectorMemoryStore) -> bool:
    """A store built from config with ``memory.index.mode: off`` that still holds
    the change log: nothing trims it any more, so ``init()`` strips it. A store
    opened with no config must not strip the log another process relies on."""
    settings = getattr(store, "_index_settings", None)
    if getattr(store, "_index_follower", False):
        return False
    return settings is not None and settings.mode == "off" and changelog.is_present(store.db)


def index_for(store: VectorMemoryStore) -> StoreIndex | None:
    """The store's index when ``memory.index.mode`` is not ``off``."""
    with store._db_lock:
        settings: IndexSettings = getattr(store, "_index_settings", IndexSettings())
        current: StoreIndex | None = getattr(store, "_memory_index", None)
        if settings.mode == "off":
            if current is not None:
                current.close()
                store._memory_index = None
                # Switched off while running: nothing trims the log from here on.
                # An index turned back on reinstalls it and rebuilds.
                if not current.follower:
                    changelog.strip_now(store.db)
            return None
        if (
            current is None
            or current.settings.backend != settings.backend
            or current.settings.exact_rows != settings.exact_rows
        ):
            if current is not None:
                current.close()
            current = StoreIndex(store, settings)
            store._memory_index = current
        current.settings = settings
        return current
