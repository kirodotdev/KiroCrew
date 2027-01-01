"""The ``local`` backend: usearch for vectors, SQLite FTS5 for words.

Everything lives in one generation directory under ``StoreRef.index_dir``:

- ``words.db``: a ``docs`` table (one row per document: ident, kind, the term
  string, the filters as JSON) and one FTS5 index over the ``memory_v2.terms``
  string (``words_terms``, ``detail=none``, ``columnsize=0``) whose
  ``fts5vocab`` table gives each term's document count. The memory text itself
  is not stored: recall reads rows from the store.
- ``vectors.usearch``: an HNSW index (cosine, :data:`VECTOR_DTYPE` scalars) keyed
  by ``docs.n``. Recall re-scores every candidate from the store's own float32
  vector, so the index's coarser scalars only choose candidates.

Substring search (``trigram``) is not served here yet: no caller of this backend
asks for it, and it would roughly double ``words.db``.

``current`` names the live generation. A rebuild writes a new generation beside
it and ``swap`` repoints ``current`` with one atomic rename, so a reader opens
either the old generation or the new one, never a mix. The vector file is saved
on ``swap`` and ``close``; a generation whose saved vectors lag its words is
reported ``stale``, and the caller rebuilds.

With no ``index_dir`` everything stays in memory (tests, conformance).
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import threading
import uuid
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, ClassVar

import numpy as np

from kiro_crew import platform_compat
from kiro_crew._sqlite_compat import resolve_sqlite3
from kiro_crew.atomic_write import atomic_write, replace_with_retry
from kiro_crew.memory_index.contract import (
    CAP_FILTERS,
    CAP_TERMS,
    CAP_VECTOR,
    BuildHandle,
    EmbeddingSpace,
    Hit,
    Ident,
    IndexDoc,
    IndexQuery,
    IndexStatus,
    MemoryIndexError,
    StoreRef,
)

logger = logging.getLogger(__name__)
sqlite3 = resolve_sqlite3()

FORMAT_VERSION = 2
#: Below this many vectors a vector search is exact; ``config["exact_rows"]`` overrides it.
DEFAULT_EXACT_ROWS = 20_000
#: Scalar type of the stored vectors, and the HNSW graph's connectivity (M).
VECTOR_DTYPE = "i8"
CONNECTIVITY = 16
#: How much of a saved words database a read-only reader maps (see ``_Generation``).
_READ_ONLY_MMAP_BYTES = 256 * 1024 * 1024

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS docs (n INTEGER PRIMARY KEY, rel TEXT NOT NULL, ident TEXT NOT NULL, "
    "kind TEXT NOT NULL, terms TEXT NOT NULL, filters TEXT NOT NULL, "
    "has_vector INTEGER NOT NULL, UNIQUE (rel, ident))",
    "CREATE VIRTUAL TABLE IF NOT EXISTS words_terms USING fts5(terms, content='docs', "
    "content_rowid='n', detail='none', columnsize=0, tokenize='ascii')",
    "CREATE VIRTUAL TABLE IF NOT EXISTS words_vocab USING fts5vocab(words_terms, 'row')",
    "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
)


def _usearch_missing() -> str:
    """``""`` when usearch can be imported here, else the reason (no import is run)."""
    import importlib.util

    if importlib.util.find_spec("usearch") is not None:
        return ""
    return "usearch is not installed (the memory-index extra)"


def _usearch() -> Any:
    try:
        from usearch.index import Index  # deferred: a native module, imported on first use
    except ImportError as exc:
        from kiro_crew.extras import install_hint

        raise MemoryIndexError(
            "The local memory index needs the memory-index extra. "
            f"Install its dependency with: {install_hint('memory-index')}"
        ) from exc
    return Index


def _quote(token: str) -> str:
    return '"' + token.replace('"', '""') + '"'


class _Generation:
    """One open generation: the words database and the vector index.

    *read_only* opens another process's saved generation without writing it: the
    words database through a ``mode=ro`` connection and the vectors memory-mapped
    (``view=True``), so every process reading it shares those pages. Its writes go
    to :attr:`overlay` instead (see :func:`_put`), and its seqs to :attr:`_own_meta`.
    """

    def __init__(
        self, path: Path | None, space: EmbeddingSpace, *, read_only: bool = False
    ) -> None:
        index_cls = _usearch()
        self.path = path
        self.space = space
        #: Docs written to a read-only generation, by identity; ``None`` marks a removal.
        #: Each shadows the saved doc of that identity. ``None`` on a writable one.
        self.overlay: dict[Ident, IndexDoc | None] | None = None
        self._own_meta: dict[str, str] = {}
        #: The last vector search and the docs it named (see :func:`_nearest`).
        #: Every write goes through _put or _drop, which clear it.
        self.nearest: tuple[tuple[bytes, int, bool], _Nearest] | None = None
        #: Every doc with a vector, by its ``n``: its identity and filters, read from
        #: ``docs`` by the first vector search (see :func:`_vector_docs`) instead of
        #: once per search. _put and _drop keep it, as they keep the vectors.
        self.vector_docs: dict[int, tuple[Ident, dict]] | None = None
        if read_only:
            assert path is not None
            from kiro_crew.sqlite_uri import read_only_uri

            self.overlay = {}
            self.db = sqlite3.connect(
                read_only_uri(path / "words.db"), uri=True, check_same_thread=False
            )
            self.db.row_factory = sqlite3.Row
            # Pages are read through a shared mapping rather than copied into this
            # connection's own cache.
            self.db.execute(f"PRAGMA mmap_size={_READ_ONLY_MMAP_BYTES}")
            # Read the seq the saved vectors cover before the vectors: a save that
            # lands in between leaves a newer file, and replaying changes it already
            # holds into the overlay is harmless.
            self._own_meta = {"applied_seq": self.meta("vectors_seq", "")}
            saved = path / "vectors.usearch"
            self.vectors_missing = not saved.exists()
            #: ``None`` only when the file is gone (``open_saved`` then refuses it).
            self.vectors: Any = (
                None if self.vectors_missing else index_cls.restore(str(saved), view=True)
            )
            return
        if path is not None:
            from kiro_crew.owner_only_files import prepare_owner_only_sqlite

            # The term strings are derived from memories: owner-only, like the store.
            prepare_owner_only_sqlite(path / "words.db")
        self.db = sqlite3.connect(
            str(path / "words.db") if path else ":memory:", check_same_thread=False
        )
        self.db.row_factory = sqlite3.Row
        for statement in _SCHEMA:
            self.db.execute(statement)
        self.db.commit()
        vectors = path / "vectors.usearch" if path else None
        #: A built generation whose vector file is gone: its words alone would
        #: read ready and drop every memory recall admits by cosine only.
        self.vectors_missing = bool(
            vectors is not None and not vectors.exists() and self.meta("space_signature")
        )
        if vectors is not None and vectors.exists():
            self.vectors = index_cls.restore(str(vectors))
        else:
            self.vectors = index_cls(
                ndim=space.dim, metric="cos", dtype=VECTOR_DTYPE, connectivity=CONNECTIVITY
            )

    def meta(self, key: str, default: str = "") -> str:
        if key in self._own_meta:
            return self._own_meta[key]
        row = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return str(row[0]) if row else default

    def set_meta(self, **values: object) -> None:
        if self.overlay is not None:
            self._own_meta.update((key, str(value)) for key, value in values.items())
            return
        self.db.executemany(
            "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
            [(key, str(value)) for key, value in values.items()],
        )

    def vector_count(self) -> int:
        saved = len(self.vectors) if self.vectors is not None else 0
        if self.overlay is None:
            return saved
        return saved + sum(1 for doc in self.overlay.values() if doc and doc.vector)

    def save_vectors(self) -> None:
        if self.overlay is not None:
            return  # another process's generation: never written here
        if self.path is not None:
            partial = self.path / "vectors.usearch.partial"
            self.vectors.save(str(partial))
            from kiro_crew.owner_only_files import restrict_file_to_owner_soft

            restrict_file_to_owner_soft(partial)
            replace_with_retry(partial, self.path / "vectors.usearch")
        self.set_meta(vectors_seq=self.meta("applied_seq", "0"))
        self.db.commit()

    def close(self) -> None:
        self.db.close()


def _check_doc(doc: IndexDoc, space: EmbeddingSpace) -> None:
    if not isinstance(doc, IndexDoc):
        raise MemoryIndexError("upsert takes IndexDoc values")
    if doc.vector is not None:
        if len(doc.vector) != space.dim * 4:
            raise MemoryIndexError(f"{doc.ident!r} has a vector of the wrong dimension")
        if not np.isfinite(np.frombuffer(doc.vector, dtype=np.float32)).all():
            raise MemoryIndexError(f"{doc.ident!r} has a non-finite vector")


#: Keys and distances of one vector search, and each named doc's identity and filters.
_Nearest = tuple[list[int], list[float], dict[int, tuple[Ident, dict]]]
#: The largest search :func:`_nearest` keeps: the first depth recall asks for
#: (``store_index.VECTOR_K`` 256, x4 for a filtered search).
_NEAREST_KEEP_MAX = 1024


def _nearest(gen: _Generation, vector: bytes, count: int, exact: bool) -> _Nearest:
    """The *count* nearest vectors to *vector*, with their docs, read once.

    One recall searches facts and then episodes with the same vector and count,
    each filtering the same hits by ``rel``, so the second search reuses the
    first's answer. Kept until the next write to *gen*.
    """
    key = (vector, count, exact)
    if gen.nearest is not None and gen.nearest[0] == key:
        return gen.nearest[1]
    query = np.frombuffer(vector, dtype=np.float32)
    keys: list[int] = []
    distances: list[float] = []
    if gen.vectors is not None and len(gen.vectors):
        found = gen.vectors.search(query, count, exact=exact)
        keys = [int(n) for n in found.keys]
        distances = [float(d) for d in found.distances]
    docs: dict[int, tuple[Ident, dict]] = {}
    known = _vector_docs(gen)
    for n in keys:
        hit = known.get(n)
        if hit is None:
            continue
        if gen.overlay is not None and hit[0] in gen.overlay:
            continue  # written since the saved vectors: the overlay answers for it
        docs[n] = hit
    if gen.overlay:
        # Every overlay vector is compared (the overlay holds the few docs written
        # since the save), under keys no saved doc has.
        for index, doc in enumerate(gen.overlay.values()):
            if doc is None or doc.vector is None:
                continue
            n = -1 - index
            keys.append(n)
            distances.append(
                1.0 - float(np.dot(query, np.frombuffer(doc.vector, dtype=np.float32)))
            )
            docs[n] = (doc.ident, dict(doc.filters))
        # Rank saved and overlay hits together and keep *count*, so far overlay docs
        # never stand in for nearer saved ones and stop a deepening search early.
        ranked = sorted(zip(distances, keys))[:count]
        distances = [distance for distance, _n in ranked]
        keys = [n for _distance, n in ranked]
    result = (keys, distances, docs)
    # A deepened search can name every row; keeping that would hold it until the next write.
    gen.nearest = (key, result) if count <= _NEAREST_KEEP_MAX else None
    return result


def _vector_docs(gen: _Generation) -> dict[int, tuple[Ident, dict]]:
    """*gen*'s docs that have a vector, read once (:attr:`_Generation.vector_docs`).

    A read-only generation's ``docs`` are the saved ones; what changed since is in
    its overlay, which :func:`_nearest` still checks on every search.
    """
    if gen.vector_docs is None:
        # Docs share a handful of distinct filters and two relation names: one object
        # each keeps the map at a few hundred bytes a doc. Nothing changes them.
        filters: dict[str, dict] = {}
        rels: dict[str, str] = {}
        kept: dict[int, tuple[Ident, dict]] = {}
        for n, rel, ident, raw in gen.db.execute(
            "SELECT n, rel, ident, filters FROM docs WHERE has_vector"
        ):
            decoded = filters.get(raw)
            if decoded is None:
                decoded = filters[raw] = json.loads(raw)
            kept[int(n)] = ((rels.setdefault(rel, rel), ident), decoded)
        gen.vector_docs = kept
    return gen.vector_docs


def _drop(gen: _Generation, ident: Ident) -> None:
    gen.nearest = None
    if gen.overlay is not None:
        gen.overlay[ident] = None
        return
    row = gen.db.execute(
        "SELECT n, terms, has_vector FROM docs WHERE rel = ? AND ident = ?", ident
    ).fetchone()
    if row is None:
        return
    gen.db.execute(
        "INSERT INTO words_terms (words_terms, rowid, terms) VALUES ('delete', ?, ?)",
        (row["n"], row["terms"]),
    )
    gen.db.execute("DELETE FROM docs WHERE n = ?", (row["n"],))
    if gen.vector_docs is not None:
        gen.vector_docs.pop(int(row["n"]), None)
    if row["has_vector"] and row["n"] in gen.vectors:
        gen.vectors.remove(row["n"])


def _put(gen: _Generation, doc: IndexDoc) -> None:
    _drop(gen, doc.ident)  # also clears gen.nearest
    if gen.overlay is not None:
        gen.overlay[doc.ident] = doc
        return
    filters = json.dumps(dict(doc.filters), sort_keys=True)
    cursor = gen.db.execute(
        "INSERT INTO docs (rel, ident, kind, terms, filters, has_vector) VALUES (?, ?, ?, ?, ?, ?)",
        (doc.ident[0], doc.ident[1], doc.kind, doc.terms, filters, int(doc.vector is not None)),
    )
    n = int(cursor.lastrowid or 0)
    gen.db.execute("INSERT INTO words_terms (rowid, terms) VALUES (?, ?)", (n, doc.terms))
    if doc.vector is not None:
        gen.vectors.add(n, np.frombuffer(doc.vector, dtype=np.float32))
        if gen.vector_docs is not None:
            # The same decode a search after a restart reads back from ``docs``.
            gen.vector_docs[n] = ((doc.ident[0], doc.ident[1]), json.loads(filters))


def _build_generation(
    root: Path | None,
    space: EmbeddingSpace,
    source: Iterable[IndexDoc],
    build_seq: int,
    pause: Any = None,
) -> tuple[_Generation, str | None]:
    """Write a complete generation (under *root*, or in memory) and return it open."""
    name = None
    path = None
    if root is not None:
        name = f"gen-{uuid.uuid4().hex}"
        path = root / name
        platform_compat.make_owner_only_dir(path, parents=False, exist_ok=False)
    gen = _Generation(path, space)
    try:
        for count, doc in enumerate(source, 1):
            _check_doc(doc, space)
            _put(gen, doc)
            if count % 512 == 0:
                gen.db.commit()
                if pause is not None:
                    pause()  # arm d: between steps, after a commit, no lock held
        if pause is not None:
            pause()
        gen.db.execute("INSERT INTO words_terms (words_terms) VALUES ('optimize')")
        gen.set_meta(
            built_seq=build_seq,
            applied_seq=build_seq,
            space_signature=space.signature,
            format_version=FORMAT_VERSION,
        )
        gen.save_vectors()
    except BaseException:
        gen.close()
        if path is not None:
            _remove_generation(root, path)
        raise
    return gen, name


_GENERATION_NAME = re.compile(r"gen-[0-9a-f]{32}")


def _is_generation_name(name: str) -> bool:
    """A name this module wrote (``gen-`` and a uuid4 hex), never a path."""
    return _GENERATION_NAME.fullmatch(name) is not None


def _remove_generation(root: Path | None, path: Path) -> None:
    """Delete one generation directory, and only one: a real ``gen-<hex>``
    directory directly under *root*, never through a link."""
    if (
        root is None
        or path.parent != root
        or not _is_generation_name(path.name)
        or path.is_symlink()
    ):
        logger.warning("memory index: refusing to delete %s (not a generation of %s)", path, root)
        return
    shutil.rmtree(path, ignore_errors=True)


def build_generation(
    root: str,
    space: EmbeddingSpace,
    source: Iterable[IndexDoc],
    build_seq: int,
    pause: Any = None,
) -> str:
    """Write a generation under *root* and close it; the owner adopts it by name.

    For a build in another process: it never touches ``current`` or the live
    generation, so only the process holding the index swaps.
    """
    gen, name = _build_generation(Path(root), space, source, build_seq, pause)
    gen.close()
    assert name is not None
    return name


class _LocalBuild(BuildHandle):
    def __init__(self, gen: _Generation, name: str | None, build_seq: int) -> None:
        self.gen = gen
        self.name = name
        self.build_seq = build_seq


def open_saved(index_dir: str, space: EmbeddingSpace) -> BuildHandle | None:
    """The generation another process saved under *index_dir*, opened read-only
    for an in-memory index (one opened with no ``index_dir``) to ``swap`` in.

    For a process that reads a store whose index another process owns (a recall
    child): every such process maps the same saved pages instead of building and
    holding its own copy. Its ``build_seq`` is the seq the saved vectors cover;
    the caller catches up from the change log, and its writes stay in memory.
    ``None`` when nothing usable is saved there (none yet, another space or
    format, the vectors missing): the caller builds its own.
    """
    import os

    if os.name == "nt":
        # shortcut: Windows cannot replace a file another process maps, so the owner's
        # next save would fail while a reader holds it; readers there build their own.
        return None
    root = Path(index_dir)
    try:
        pointer = root / "current"
        name = pointer.read_text(encoding="utf-8").strip() if pointer.is_file() else ""
        path = root / name
        if not _is_generation_name(name) or path.is_symlink() or not path.is_dir():
            return None
        if not (path / "words.db").is_file():
            return None
        gen = _Generation(path, space, read_only=True)
    except (OSError, sqlite3.Error, RuntimeError, ValueError):
        logger.debug("memory index: no saved generation to read in %s", index_dir, exc_info=True)
        return None
    try:
        seq = gen.meta("applied_seq")
        usable = (
            not gen.vectors_missing
            and seq.isdigit()
            and gen.meta("space_signature") == space.signature
            and gen.meta("format_version") == str(FORMAT_VERSION)
            and gen.vectors.ndim == space.dim
        )
    except (sqlite3.Error, AttributeError):
        usable = False
    if not usable:
        gen.close()
        return None
    return _LocalBuild(gen, None, int(seq))


class LocalIndex:
    name: ClassVar[str] = "local"
    capabilities: ClassVar[frozenset[str]] = frozenset({CAP_VECTOR, CAP_TERMS, CAP_FILTERS})

    @staticmethod
    def missing_dependency() -> str:
        """Why this backend cannot open here, or ``""``; see ``registry.missing_dependency``."""
        return _usearch_missing()

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._gen: _Generation | None = None
        self._root: Path | None = None
        self._space: EmbeddingSpace | None = None
        self._exact_rows = DEFAULT_EXACT_ROWS
        # Set at open when the saved vectors lag the saved words (a crash between
        # saves); cleared by the next swap.
        self._opened_stale = False

    # -- lifecycle --------------------------------------------------------

    def open(self, store: StoreRef, space: EmbeddingSpace, config: Mapping[str, object]) -> None:
        exact_rows = config.get("exact_rows", DEFAULT_EXACT_ROWS)
        if isinstance(exact_rows, int) and not isinstance(exact_rows, bool) and exact_rows >= 0:
            self._exact_rows = exact_rows
        with self._lock:
            self._space = space
            self._root = Path(store.index_dir) if store.index_dir else None
            if self._root is not None:
                from kiro_crew.owner_only_files import mkdirs_owner_only

                mkdirs_owner_only(self._root)
            self._gen = self._open_current()
            self._drop_other_generations()
            self._opened_stale = self._gen.vectors_missing or (
                self._gen.path is not None
                and self._gen.meta("vectors_seq", self._gen.meta("applied_seq", "0"))
                != self._gen.meta("applied_seq", "0")
            )

    def _open_current(self) -> _Generation:
        assert self._space is not None
        if self._root is None:
            return _Generation(None, self._space)
        pointer = self._root / "current"
        name = pointer.read_text(encoding="utf-8").strip() if pointer.exists() else ""
        if name and not _is_generation_name(name):
            # The pointer is a file in the data home that the gateway trusts; a
            # name that is not one of ours never becomes a path it writes or deletes.
            logger.warning("memory index pointer names no generation; starting empty")
            name = ""
        if not name:
            name = f"gen-{uuid.uuid4().hex}"
            platform_compat.make_owner_only_dir(self._root / name, parents=False, exist_ok=False)
            self._point_at(name)
        try:
            return _Generation(self._root / name, self._space)
        except (sqlite3.DatabaseError, RuntimeError, OSError, ValueError):
            logger.warning(
                "memory index generation %s is unreadable; starting empty", name, exc_info=True
            )
            fresh = f"gen-{uuid.uuid4().hex}"
            platform_compat.make_owner_only_dir(self._root / fresh, parents=False, exist_ok=False)
            self._point_at(fresh)
            return _Generation(self._root / fresh, self._space)

    def _drop_other_generations(self) -> None:
        """Delete generations ``current`` does not name: builds a crash or a closed
        store left behind. Only the index's owner opens it, so none is in use."""
        if self._root is None or self._gen is None or self._gen.path is None:
            return
        for entry in self._root.iterdir():
            if entry.is_dir() and _is_generation_name(entry.name) and entry != self._gen.path:
                _remove_generation(self._root, entry)

    def _point_at(self, name: str) -> None:
        assert self._root is not None
        atomic_write(self._root / "current", name)

    def _require(self) -> tuple[_Generation, EmbeddingSpace]:
        if self._gen is None or self._space is None:
            raise MemoryIndexError("open the index before using it")
        return self._gen, self._space

    def close(self) -> None:
        with self._lock:
            if self._gen is not None:
                try:
                    # Opened stale: the vectors in memory lag the saved words, so
                    # saving them would mark them current. Only a rebuild's swap
                    # clears the flag.
                    if not self._opened_stale:
                        self._gen.save_vectors()
                except (OSError, RuntimeError, sqlite3.Error):
                    # Best effort: unsaved vectors leave vectors_seq behind the
                    # words, so the next open reads stale and rebuilds.
                    logger.warning("memory index: saving vectors failed", exc_info=True)
                finally:
                    self._gen.close()
            self._gen = None

    # -- writes -----------------------------------------------------------

    def upsert(self, docs: Sequence[IndexDoc], *, seq: int) -> None:
        with self._lock:
            gen, space = self._require()
            for doc in docs:
                _check_doc(doc, space)
            for doc in docs:
                _put(gen, doc)
            gen.set_meta(applied_seq=max(int(gen.meta("applied_seq", "0")), seq))
            gen.db.commit()

    def remove(self, idents: Sequence[Ident], *, seq: int) -> None:
        with self._lock:
            gen, _space = self._require()
            for ident in idents:
                _drop(gen, ident)
            gen.set_meta(applied_seq=max(int(gen.meta("applied_seq", "0")), seq))
            gen.db.commit()

    def rebuild(self, source: Iterable[IndexDoc], *, build_seq: int) -> BuildHandle:
        with self._lock:
            _gen, space = self._require()
            root = self._root
        gen, name = _build_generation(root, space, source, build_seq)
        return _LocalBuild(gen, name, build_seq)

    @property
    def index_root(self) -> Path | None:
        """The directory generations live in, or ``None`` when kept in memory."""
        return self._root

    def discard(self, handle: BuildHandle) -> None:
        """Close a build that will not be swapped in and delete its generation."""
        if not isinstance(handle, _LocalBuild):
            return
        handle.gen.close()
        if handle.gen.path is not None and handle.gen.overlay is None:
            _remove_generation(self._root, handle.gen.path)

    def adopt(self, name: str, *, build_seq: int) -> BuildHandle:
        """A build another process wrote with :func:`build_generation`, ready to ``swap``."""
        with self._lock:
            _gen, space = self._require()
            root = self._root
        if root is None or not _is_generation_name(name):
            raise MemoryIndexError("adopt takes a generation name under this index")
        gen = _Generation(root / name, space)
        if (
            int(gen.meta("built_seq", "-1")) != build_seq
            or gen.meta("space_signature") != space.signature
            or gen.vectors_missing
        ):
            gen.close()
            raise MemoryIndexError("that generation is not the build it was said to be")
        return _LocalBuild(gen, name, build_seq)

    def reads_saved(self) -> bool:
        """Whether the open generation is another process's save (:func:`open_saved`)."""
        with self._lock:
            return self._gen is not None and self._gen.overlay is not None

    def overlay_size(self) -> int:
        """Docs written to a read-only generation (:func:`open_saved`); 0 otherwise."""
        with self._lock:
            gen = self._gen
            return len(gen.overlay) if gen is not None and gen.overlay is not None else 0

    def save_saved_vectors(self) -> None:
        """Save the vectors when the saved file lags the applied changes, so a
        process reading the saved generation (:func:`open_saved`) can catch up from
        the change log the owner is about to trim."""
        with self._lock:
            gen = self._gen
            if gen is None or gen.path is None or gen.overlay is not None or self._opened_stale:
                return
            if gen.meta("vectors_seq") != gen.meta("applied_seq", "0"):
                gen.save_vectors()

    def swap(self, handle: BuildHandle) -> None:
        if not isinstance(handle, _LocalBuild):
            raise MemoryIndexError("swap takes a build this backend made")
        with self._lock:
            old = self._gen
            old_path = old.path if old else None
            if self._root is not None and handle.name is not None:
                self._point_at(handle.name)
            self._gen = handle.gen
            self._opened_stale = False
            if old is not None:
                old.close()
            if (
                old_path is not None
                and old_path != handle.gen.path
                and old is not None
                and old.overlay is None  # another process's save is never deleted here
            ):
                _remove_generation(self._root, old_path)

    # -- reads ------------------------------------------------------------

    def status(self) -> IndexStatus:
        with self._lock:
            if self._gen is None:
                return IndexStatus(self.name, "missing", 0, 0, 0, "", FORMAT_VERSION, "not open")
            gen = self._gen
            built = int(gen.meta("built_seq", "0"))
            applied = int(gen.meta("applied_seq", "0"))
            signature = gen.meta("space_signature", "")
            rows = int(gen.db.execute("SELECT count(*) FROM docs").fetchone()[0])
            if self._opened_stale:
                state, detail = "stale", "the saved vectors lag the words; rebuild"
            elif signature and gen.meta("format_version", "0") != str(FORMAT_VERSION):
                state, detail = "stale", "built with another index format; rebuild"
            elif signature and self._space is not None and signature != self._space.signature:
                state, detail = "stale", "built for another embedding space"
            elif not signature:
                state, detail = "missing", "never built"
            else:
                state, detail = "ready", ""
            return IndexStatus(self.name, state, built, applied, rows, signature, FORMAT_VERSION, detail)  # type: ignore[arg-type]

    def search(self, query: IndexQuery) -> list[Hit]:
        with self._lock:
            gen, space = self._require()
            if query.mode == "vector":
                return self._vector(gen, space, query)
            if query.mode == "terms":
                return self._terms(gen, query)
            raise MemoryIndexError("the local backend does not serve substring search")

    def _filtered(
        self, gen: _Generation, ns: list[int], filters: Mapping[str, str]
    ) -> dict[int, Any]:
        if not ns:
            return {}
        rows: dict[int, Any] = {}
        for start in range(0, len(ns), 500):
            chunk = ns[start : start + 500]
            marks = ", ".join("?" for _ in chunk)
            for row in gen.db.execute(
                f"SELECT n, rel, ident, terms, filters FROM docs WHERE n IN ({marks})", chunk
            ):
                if filters:
                    held = json.loads(row["filters"])
                    if any(held.get(key) != value for key, value in filters.items()):
                        continue
                rows[int(row["n"])] = row
        return rows

    def _vector(self, gen: _Generation, space: EmbeddingSpace, query: IndexQuery) -> list[Hit]:
        assert query.vector is not None
        if len(query.vector) != space.dim * 4:
            raise MemoryIndexError("the query vector has the wrong dimension")
        total = gen.vector_count()
        if total == 0:
            return []
        exact = total < self._exact_rows
        filters = query.filters
        want = query.k
        while True:
            count = min(total, want * 4 if filters else want)
            keys, distances, docs = _nearest(gen, query.vector, count, exact)
            hits = [
                (1.0 - distance, docs[key][0])
                for key, distance in zip(keys, distances)
                if key in docs
                and not (filters and any(docs[key][1].get(f) != v for f, v in filters.items()))
            ]
            if len(hits) >= query.k or count >= total:
                break
            want *= 4
        hits.sort(key=lambda hit: (-hit[0], hit[1]))
        return [Hit(ident, score) for score, ident in hits[: query.k]]

    def _document_counts(self, gen: _Generation, terms: list[str]) -> dict[str, int]:
        counts = {term: 0 for term in terms}
        for start in range(0, len(terms), 500):
            chunk = terms[start : start + 500]
            marks = ", ".join("?" for _ in chunk)
            for term, doc in gen.db.execute(
                f"SELECT term, doc FROM words_vocab WHERE term IN ({marks})", chunk
            ):
                counts[str(term)] = int(doc)
        return counts

    def _terms(self, gen: _Generation, query: IndexQuery) -> list[Hit]:
        assert query.text is not None
        wanted = sorted(set(query.text.split()))
        counts = self._document_counts(gen, wanted)
        # A document holding min_match of the |Q| terms holds at least one of the
        # |Q| - min_match + 1 rarest ones, so only those are looked up.
        probe = sorted(wanted, key=lambda term: (counts[term], term))[
            : len(wanted) - query.min_match + 1
        ]
        probe = [term for term in probe if counts[term]]
        wanted_set = set(wanted)
        hits = []
        if probe:
            ns = self._match(gen, "words_terms", " OR ".join(_quote(term) for term in probe), probe)
            for row in self._filtered(gen, ns, query.filters).values():
                ident = (row["rel"], row["ident"])
                if gen.overlay is not None and ident in gen.overlay:
                    continue  # written since the saved generation: the overlay answers for it
                matched = len(wanted_set & set(str(row["terms"]).split()))
                if matched >= query.min_match:
                    hits.append((float(matched), ident))
        for doc in (gen.overlay or {}).values():
            if doc is None or any(doc.filters.get(f) != v for f, v in query.filters.items()):
                continue
            matched = len(wanted_set & set(doc.terms.split()))
            if matched >= query.min_match:
                hits.append((float(matched), doc.ident))
        hits.sort(key=lambda hit: (-hit[0], hit[1]))
        return [Hit(ident, score) for score, ident in hits[: query.k]]

    @staticmethod
    def _match(gen: _Generation, table: str, expression: str, tokens: list[str]) -> list[int]:
        try:
            return [
                int(row[0])
                for row in gen.db.execute(
                    f"SELECT rowid FROM {table} WHERE {table} MATCH ?", (expression,)
                )
            ]
        except sqlite3.OperationalError:
            # A token the tokenizer splits in two reads as a phrase, which a
            # detail=none table refuses. shortcut: fall back to reading the term
            # strings; it scans the documents, so it is reported. Upgrade path: a
            # custom tokenizer that keeps memory_v2.terms tokens whole.
            logger.warning("memory index: %s MATCH refused %r; scanning", table, tokens)
            wanted = set(tokens)
            found = []
            for n, value in gen.db.execute("SELECT n, terms FROM docs"):
                if wanted & set(str(value).split()):
                    found.append(int(n))
            return found
