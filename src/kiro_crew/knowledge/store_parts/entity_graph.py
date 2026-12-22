"""The entity graph: entity, relation and mention rows, and the graph held in memory.

``SimpleDiGraph`` is the small directed graph the store keeps in memory, with its own
lock so a worker thread can walk it while the loop thread changes it. The methods
load it on first read, rebuild it from the tables and publish it with one reference
swap, write entities, relations and mentions, add aliases to an entity, look an
entity up by name or alias, drop entities nothing references, and walk a node's
neighbourhood. The neighbourhood walk the search uses reads the relation
table through its indexes, so a search never materialises the graph; only the
dashboard's graph views do.

A function here whose first parameter is ``self`` is a ``KnowledgeStore`` method:
the class binds it under the same name in ``knowledge/store.py``, so it reads the
store's fields and calls its sibling methods through ``self``.

The ``KnowledgeStore`` fields this module uses. Writes: ``_graph``, ``_graph_loaded``.
Reads: ``_graph_lock``.
"""

from __future__ import annotations

import json
import logging
import threading
from collections import defaultdict
from datetime import datetime
from typing import TYPE_CHECKING
from uuid import uuid4

from kiro_crew import _sqlite_compat
from kiro_crew.knowledge.audience import (
    EVERYTHING,
    Scope,
    entity_mention_sql,
    entity_text_sql,
    text_writer_audiences,
)

if TYPE_CHECKING:
    from kiro_crew.knowledge.store import KnowledgeStore

logger = logging.getLogger("kiro_crew.knowledge.store")

#: The most aliases one entity keeps (``add_entity_aliases`` enforces it) and the
#: longest alias kept (ingestion's ``_coerce_aliases`` truncates to it).
MAX_ENTITY_ALIASES = 10
MAX_ENTITY_ALIAS_LEN = 200

#: The index over ``entity_aliases.alias_key``. It is created only after the table
#: has been filled from every entity row, so its presence is what tells
#: ``find_entity`` the initial fill completed. Current writers maintain it;
#: writes by a downgraded binary are not detected by this marker.
ENTITY_ALIAS_INDEX = "idx_entity_aliases_key"


def _utf8(text: str) -> bool:
    """Whether SQLite can bind *text*. A lone surrogate (``"\\ud800"`` in JSON) cannot."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def index_entity_aliases(db, entity_id: str, aliases: list, *, replace: bool = True) -> None:
    """Write ``entity_aliases`` rows for one entity: one per distinct casefolded string alias.

    Every writer of ``entities.aliases`` calls this in the same transaction as
    its write -- ``add_entity``, ``add_entity_aliases``, ``import_bundle`` and the
    one-time fill -- because the key is ``str.casefold()``, which SQL cannot
    compute, so no trigger can keep it. (Deleting an entity needs no caller: the
    ``entity_aliases_del`` trigger drops its rows.) ``replace`` first drops the
    entity's existing rows. Non-string elements, and strings SQLite cannot
    bind (a lone surrogate a JSON escape can carry), index nothing, so they never
    fail the write they ride on.
    """
    if replace:
        db.execute("DELETE FROM entity_aliases WHERE entity_id = ?", (entity_id,))
    keys = dict.fromkeys(a.casefold() for a in aliases if isinstance(a, str) and _utf8(a))
    if keys:
        db.executemany(
            "INSERT INTO entity_aliases (alias_key, entity_id) VALUES (?, ?)",
            [(key, entity_id) for key in keys],
        )


class _NodeView:
    """Minimal node-attribute view supporting get, subscript, iteration, and len."""

    def __init__(self, data: dict[str, dict], lock: "threading.RLock | None" = None):
        self._data = data
        self._lock = lock

    def get(self, nid: str, default: dict | None = None) -> dict:
        return self._data.get(nid, default if default is not None else {})

    def __getitem__(self, nid: str) -> dict:
        return self._data[nid]

    def __contains__(self, nid: str) -> bool:
        return nid in self._data

    def __iter__(self):
        # Snapshot under the lock: a concurrent add_node/clear on the loop
        # thread must not mutate the dict while an mc-embed reader iterates it
        # ("dictionary changed size during iteration").
        if self._lock is not None:
            with self._lock:
                return iter(list(self._data))
        return iter(list(self._data))

    def __len__(self) -> int:
        return len(self._data)


class _EdgeView:
    """Minimal edge view supporting iteration and subscript access."""

    def __init__(self, fwd: dict[str, dict[str, dict]], lock: "threading.RLock | None" = None):
        self._fwd = fwd
        self._lock = lock

    def __getitem__(self, key: tuple[str, str]) -> dict:
        u, v = key
        return self._fwd[u][v]

    def __call__(self, *, data: bool = False):  # noqa: ARG002
        # Materialize a snapshot under the lock before yielding — see _NodeView.
        if self._lock is not None:
            with self._lock:
                snapshot = [
                    (u, v, attrs)
                    for u, targets in self._fwd.items()
                    for v, attrs in targets.items()
                ]
        else:
            snapshot = [
                (u, v, attrs) for u, targets in self._fwd.items() for v, attrs in targets.items()
            ]
        yield from snapshot


class SimpleDiGraph:
    """Minimal directed graph replacing networkx.DiGraph for the subset of API we use."""

    def __init__(self) -> None:
        # Guards the three dicts: the loop thread mutates the graph while
        # HybridRetriever.search() walks it on an mc-embed thread, which would
        # otherwise raise "dictionary changed size during iteration".
        # Re-entrant because one op (e.g. get_neighbors) takes it repeatedly.
        self._lock = threading.RLock()
        self._node_attrs: dict[str, dict] = {}
        self._fwd: dict[str, dict[str, dict]] = defaultdict(dict)
        self._rev: dict[str, dict[str, dict]] = defaultdict(dict)
        self.nodes = _NodeView(self._node_attrs, self._lock)
        self.edges = _EdgeView(self._fwd, self._lock)

    def clear(self) -> None:
        with self._lock:
            self._node_attrs.clear()
            self._fwd.clear()
            self._rev.clear()

    def add_node(self, nid: str, **attrs: object) -> None:
        with self._lock:
            self._node_attrs[nid] = attrs

    def add_edge(self, u: str, v: str, **attrs: object) -> None:
        with self._lock:
            self._fwd[u][v] = attrs
            self._rev[v][u] = attrs

    def has_edge(self, u: str, v: str) -> bool:
        with self._lock:
            return v in self._fwd.get(u, {})

    def has_node(self, nid: str) -> bool:
        with self._lock:
            return nid in self._node_attrs

    def degree(self, nid: str) -> int:
        with self._lock:
            return len(self._fwd.get(nid, {})) + len(self._rev.get(nid, {}))

    def successors(self, nid: str):
        # Snapshot the neighbor keys under the lock so the caller can iterate
        # freely while the loop thread mutates the graph (see __init__).
        with self._lock:
            return iter(list(self._fwd.get(nid, {})))

    def predecessors(self, nid: str):
        with self._lock:
            return iter(list(self._rev.get(nid, {})))


def _prune_orphan_entities(self: KnowledgeStore) -> None:
    """Delete entities nothing references any more -- no mention, no relation.

    Every path that removes items or a source has to run this, because an
    entity is only reachable through the rows those paths delete. It takes no
    transaction of its own -- each call site is already inside an open write
    transaction -- and it does not reload the in-memory graph, which the sweep
    can leave holding dropped entities; that stays with whoever owns the
    transaction.
    """
    self.db.execute("""
            DELETE FROM entities WHERE id NOT IN (SELECT entity_id FROM mentions)
            AND id NOT IN (SELECT source_id FROM entity_relations)
            AND id NOT IN (SELECT target_id FROM entity_relations)
        """)


def ensure_graph_loaded(self: KnowledgeStore) -> SimpleDiGraph:
    """Materialise the entity graph if no reader has done so yet, and return it.

    Graph readers (``get_entity_graph``, ``get_full_graph``) call this from a
    worker via ``asyncio.to_thread``. It is not run in ``__init__`` because the
    work scales with ``entities`` + ``entity_relations`` and would stall boot,
    and it must not run on the loop, where the loop-stall watchdog can
    hard-exit the gateway. ``allow_on_loop()`` is for constructor setup only.

    The first caller takes the lock and loads; concurrent readers wait.

    A reader must use the returned graph rather than re-read :attr:`graph`:
    a later :func:`mark_graph_stale` would make that re-read rebuild on the
    caller's thread. The fast path returns a graph only when it is still the
    published one, so it never returns an empty placeholder.
    """
    graph = self._graph
    if self._graph_loaded and self._graph is graph:
        return graph
    with self._graph_lock:
        if not self._graph_loaded:
            self._load_graph()
        return self._graph


def _load_graph(self: KnowledgeStore):
    """Rebuild the in-memory graph from the tables, atomically.

    Takes ``_graph_lock`` around the WHOLE rebuild: mutation-refresh sites
    hold no lock, and two concurrent rebuilds could leave wrong rows under a
    ``_graph_loaded`` flag that never gets rescanned. The SELECTs run after
    acquisition, so the last rebuild reads the freshest state.

    The graph is built fresh and published with one reference swap, so a
    reader holding the old object never sees it torn. Multi-step readers
    (``get_entity_subgraph``, ``get_neighbors``, the graph handlers) pin one
    reference for their whole read.

    This never takes SQLite's writer lock (refresh sites call it after their
    COMMIT), so unlike ``_fts_lock`` there is no lock order to invert.
    """
    with self._graph_lock:
        rebuilt = SimpleDiGraph()
        for row in self.db.execute("SELECT id, name, entity_type FROM entities"):
            rebuilt.add_node(row["id"], name=row["name"], entity_type=row["entity_type"])
        for row in self.db.execute(
            "SELECT id, source_id, target_id, relation_type, weight FROM entity_relations"
        ):
            rebuilt.add_edge(
                row["source_id"],
                row["target_id"],
                id=row["id"],
                relation_type=row["relation_type"],
                weight=row["weight"],
            )
        # Single-reference publish. A reader that captured the previous
        # ``self._graph`` keeps iterating that complete object; readers after
        # this point see ``rebuilt``. Neither ever observes a half-built graph.
        self._graph = rebuilt
        # Truthful bookkeeping for the refresh call sites too: after any
        # rebuild the graph IS materialised, so a later first-touch must not
        # scan again. Set inside the lock, so no reader can observe the flag
        # True over a half-rebuilt graph.
        self._graph_loaded = True


def mark_graph_stale(self: KnowledgeStore) -> None:
    """Drop the in-memory graph after a delete; its next reader rebuilds it.

    Rebuilding here would make an artifact sync or the orphan sweep at boot
    hold every entity and relation in memory (~110 MiB on a 59k-entity
    library) for a graph nobody asked for. Readers go
    through :meth:`ensure_graph_loaded`, which rebuilds from the tables on first
    use. Taken under ``_graph_lock`` so a rebuild in progress finishes before
    the flag drops; a reader already iterating the old graph keeps that object.
    The flag drops BEFORE the empty graph is published: the lock-free fast path
    of :meth:`ensure_graph_loaded` reads the graph first and the flag second, so
    it can see the old complete graph but never the empty placeholder as loaded.
    """
    with self._graph_lock:
        self._graph_loaded = False
        self._graph = SimpleDiGraph()


def reload_graph(self: KnowledgeStore) -> None:
    """Invalidate the in-memory entity graph after a delete made in a transaction.

    For a caller that ran :meth:`delete_items_batch_in_txn` and therefore owes
    what :meth:`delete_items_batch` does for it: :meth:`mark_graph_stale`, so the
    next reader rebuilds from the tables.
    """
    self.mark_graph_stale()


def record_text_writer(db, entity_id: str, item_id: str | None) -> None:
    """Record whose document *item_id* is, as a writer of *entity_id*'s description or aliases.

    ``knowledge/audience.py`` shows that text to a bot or an app only when it may
    read every recorded audience. Called in the same transaction as the text.
    """
    if item_id:
        for writer in text_writer_audiences(db, item_id):
            db.execute(
                "INSERT OR IGNORE INTO entity_text_writers (entity_id, audience) VALUES (?, ?)",
                (entity_id, writer),
            )


def add_entity(
    self: KnowledgeStore, name, entity_type, description=None, aliases=None, item_id=None
) -> str:
    eid = str(uuid4())
    now = datetime.now().isoformat()
    # The entity row and its alias rows land together or not at all: an entity
    # committed without them would be unreachable by alias once the index is
    # in use. A savepoint, so this nests inside a caller's open transaction too.
    self.db.execute("SAVEPOINT add_entity")
    try:
        self.db.execute(
            "INSERT INTO entities (id, name, entity_type, description, aliases, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (eid, name, entity_type, description, json.dumps(aliases or []), now, now),
        )
        index_entity_aliases(self.db, eid, aliases or [], replace=False)
        if description or aliases:
            record_text_writer(self.db, eid, item_id)
    except BaseException:
        # On a full disk or an I/O error SQLite may have ended the transaction
        # itself, and the savepoint with it: undoing it then would raise "no such
        # savepoint" in place of the error that names the cause.
        if self.db.in_transaction:
            self.db.execute("ROLLBACK TO add_entity")
            self.db.execute("RELEASE add_entity")
        raise
    # Hold ``_graph_lock`` across BOTH the commit and the in-memory add, as one
    # critical section. ``_load_graph`` and ``mark_graph_stale`` -- which the
    # import and the delete / merge paths run after their own COMMIT -- take this
    # same lock for their whole swap, so serializing commit+add here means a
    # concurrent swap can never land BETWEEN this commit and this add. Without
    # that, a source deletion that removes this entity's rows could swap in the
    # window, and this late add would re-inject the deleted entity into the
    # published graph when SQLite has already dropped it. Whichever of the two paths
    # acquires last leaves the in-memory graph agreeing with the committed rows.
    with self._graph_lock:
        self.db.execute("RELEASE add_entity")
        self.db.commit()
        self._graph.add_node(eid, name=name, entity_type=entity_type)
    return eid


def _stored_aliases(entity_id: str, text: object) -> list[str]:
    """The persisted ``entities.aliases`` of one row, as a list of strings.

    Every in-tree writer stores a JSON array of strings (``add_entity`` dumps a
    list, ``import_bundle`` validates with ``_validated_aliases``), so any other
    shape is an invariant violation and raises rather than being repaired here.
    """
    if text in (None, ""):
        return []
    try:
        parsed = json.loads(text)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        parsed = None
    if not isinstance(parsed, list) or not all(isinstance(a, str) for a in parsed):
        raise ValueError(
            f"add_entity_aliases: entity {entity_id!r} has aliases that are not a "
            "JSON array of strings (invariant violation)"
        )
    return parsed


def add_entity_aliases(
    self: KnowledgeStore, entity_id: str, new_aliases: list[str], item_id: str | None = None
) -> None:
    """Add alias spellings to an existing entity, in one write transaction.

    Callers (ingestion's ``_store_entities``) pass a list already stripped,
    redacted, truncated to ``MAX_ENTITY_ALIAS_LEN`` and de-duplicated by
    ``_coerce_aliases``. This method enforces only what needs the stored row:

    * an alias equal to the entity's canonical name (casefold) is dropped;
    * an alias already stored, or already accepted in this call (casefold), is
      dropped;
    * the stored total never exceeds ``MAX_ENTITY_ALIASES``. Aliases past the
      cap are discarded and counted, and when any were discarded ONE warning is
      logged for the call -- including for an entity that was already full, so
      a saturated entity is never silent.

    The row is written only when an alias was accepted; the first spelling
    seen is the one kept. ``index_entity_aliases`` follows the write in the
    same transaction, and the in-memory graph holds no aliases, so
    no graph reload is owed. A missing entity or a stored value that is not an
    array of strings raises (the caller just resolved this id), and any error
    rolls the transaction back.
    """
    self.db.execute("BEGIN IMMEDIATE")
    try:
        row = self.db.execute(
            "SELECT name, aliases FROM entities WHERE id = ?", (entity_id,)
        ).fetchone()
        if row is None:
            raise ValueError(
                f"add_entity_aliases: entity {entity_id!r} not found "
                "(concurrency or invariant violation)"
            )
        canonical = row["name"]
        persisted = _stored_aliases(entity_id, row["aliases"])
        seen = {a.casefold() for a in persisted}
        seen.add(canonical.casefold())
        room = max(0, MAX_ENTITY_ALIASES - len(persisted))
        accepted: list[str] = []
        overflow = 0
        for alias in new_aliases:
            cf = alias.casefold()
            if cf in seen:
                continue
            if len(accepted) >= room:
                overflow += 1
                continue
            accepted.append(alias)
            seen.add(cf)
        if overflow:
            logger.warning(
                "add_entity_aliases: %d alias(es) discarded for entity %r "
                "(MAX_ENTITY_ALIASES=%d reached)",
                overflow,
                entity_id,
                MAX_ENTITY_ALIASES,
            )
        if accepted:
            self.db.execute(
                "UPDATE entities SET aliases = ?, updated_at = ? WHERE id = ?",
                (json.dumps(persisted + accepted), datetime.now().isoformat(), entity_id),
            )
            index_entity_aliases(self.db, entity_id, persisted + accepted)
            record_text_writer(self.db, entity_id, item_id)
        self.db.execute("COMMIT")
    except BaseException:
        _sqlite_compat.rollback_if_open(self.db)
        raise


def entity_alias_index_ready(self: KnowledgeStore) -> bool:
    """Whether the initial alias fill completed and its lookup index exists.

    A metadata read: true once ``_ensure_entity_alias_index`` has filled the
    table and created its index. This is not a freshness check for writes made
    by an older binary that does not maintain ``entity_aliases``.
    """
    return (
        self.db.execute(
            "SELECT 1 FROM sqlite_schema WHERE type = 'index' AND name = ?",
            (ENTITY_ALIAS_INDEX,),
        ).fetchone()
        is not None
    )


def find_entity(self: KnowledgeStore, name, *, scope: Scope = EVERYTHING):
    """Resolve an entity; scoped searches need only its readable identity fields."""

    def gate(*, alias=False):
        if not scope.boundary:
            return "", []
        hidden, source_params = scope.sources_sql()
        visible, mention_params = entity_mention_sql(scope, alias=alias)
        # The uncorrelated branch skips mention reads when no source is hidden.
        # Keep it in the lookup statement so a new private source cannot race it.
        gated = f" AND (NOT EXISTS ({hidden}) OR ({visible}))"
        if not alias:
            return gated, [*source_params, *mention_params]
        # An alias is the entity's own text: outside the branch above, since its
        # writer may be a deleted source's document when no source is hidden now.
        text, text_params = entity_text_sql(self.db, scope)
        return f"{gated} AND {text}", [*source_params, *mention_params, *text_params]

    fields = "e.id, e.name, e.entity_type" if scope.boundary else "e.*"
    condition, params = gate()
    for predicate in ("name = ?", "LOWER(name) = LOWER(?)"):
        row = self.db.execute(
            f"SELECT {fields} FROM entities e WHERE {predicate}{condition} LIMIT 1",  # noqa: S608
            [name, *params],
        ).fetchone()
        if row:
            return dict(row)
    # Graph search calls this for every word, word pair and CJK sub-run, so
    # once the alias index is built this is one indexed probe. The key is
    # ``str.casefold()``, so an alias matches across Unicode case (``MÜNCHEN``,
    # ``Straße``/``STRASSE``) as the scan below does; every alias writer keeps
    # it current through ``index_entity_aliases``.
    name_cf = name.casefold()
    condition, params = gate(alias=True)
    if self.entity_alias_index_ready():
        row = self.db.execute(
            f"SELECT {fields} FROM entity_aliases a JOIN entities e ON e.id = a.entity_id "  # noqa: S608
            f"WHERE a.alias_key = ?{condition} ORDER BY e.rowid LIMIT 1",
            [name_cf, *params],
        ).fetchone()
        return dict(row) if row else None
    # Until the post-bind build has run on a library that predates the index:
    # scan the rows that can carry an alias. '' and '[]' (the column default)
    # parse to no aliases, so filtering them in SQL returns the same row
    # while sparing a json.loads per entity. The predicate is the partial
    # index idx_entities_with_aliases word for word, so the read walks only
    # the alias-bearing rows instead of all 59k entities (~25 ms per missed
    # query term), and reads (rowid, aliases) from the index alone. The
    # index returns them in alias order; sorting by rowid restores the table
    # scan's order, so the first match, and the first malformed row to
    # raise, are the ones the scan met first.
    candidates = sorted(
        self.db.execute(
            "SELECT e.rowid, e.aliases FROM entities e "  # noqa: S608
            f"WHERE aliases IS NOT NULL AND aliases NOT IN ('', '[]'){condition}",
            params,
        ).fetchall(),
        key=lambda row: row[0],
    )
    for rowid, raw in candidates:
        aliases = json.loads(raw) if raw else []
        if any(isinstance(a, str) and a.casefold() == name_cf for a in aliases):
            # A rowid is not stable: the table has no AUTOINCREMENT, so a row
            # deleted between the two reads can be reused by an unrelated
            # entity. Re-reading by rowid AND the aliases just matched returns
            # only the row that carries them; a replaced row is skipped.
            row = self.db.execute(
                f"SELECT {fields} FROM entities e WHERE e.rowid = ? AND aliases = ?{condition}",  # noqa: S608
                [rowid, raw, *params],
            ).fetchone()
            if row:
                return dict(row)
    return None


def entity_identity_candidates(
    self: KnowledgeStore, name: str, aliases: list[str], *, canonical_only: bool = False
):
    """Yield canonical priority, then every direct alias bridge for ingestion.

    Retrieval's first-match policy is unsuitable for irreversible identity
    decisions. Both bridge routes expose all targets so the caller can reject
    ambiguity, independent of row order or extracted alias order. Canonical
    comparisons retain the existing exact/SQLite LOWER semantics.
    """
    row = self.db.execute("SELECT * FROM entities WHERE name = ?", (name,)).fetchone()
    if row is None:
        row = self.db.execute(
            "SELECT * FROM entities WHERE LOWER(name) = LOWER(?)", (name,)
        ).fetchone()
    if row is not None:
        yield dict(row), 1, name
        return
    if canonical_only:
        return

    if self.entity_alias_index_ready():
        for row in self.db.execute(
            "SELECT e.* FROM entity_aliases a JOIN entities e ON e.id = a.entity_id "
            "WHERE a.alias_key = ?",
            (name.casefold(),),
        ):
            yield dict(row), 2, name
    else:
        # Before the post-bind build, read the authoritative aliases column.
        # No rowid re-read is needed: each candidate and its aliases share one row.
        for row in self.db.execute(
            "SELECT * FROM entities " "WHERE aliases IS NOT NULL AND aliases NOT IN ('', '[]')"
        ):
            stored = json.loads(row["aliases"])
            if isinstance(stored, list) and any(
                isinstance(a, str) and a.casefold() == name.casefold() for a in stored
            ):
                yield dict(row), 2, name

    if aliases:
        # Ingestion bounds aliases to MAX_ENTITY_ALIASES; one indexed canonical
        # query replaces a separate broad retrieval lookup for each spelling.
        marks = ",".join("LOWER(?)" for _ in aliases)
        alias_spellings = {alias.casefold(): alias for alias in aliases}
        for row in self.db.execute(
            f"SELECT * FROM entities WHERE LOWER(name) IN ({marks})", aliases  # noqa: S608
        ):
            bridge = alias_spellings.get(row["name"].casefold())
            if bridge is not None:
                yield dict(row), 3, bridge


def _string_aliases(text: object) -> list[str]:
    """The string elements of a stored alias list; a damaged legacy value has none.

    Libraries that predate the writer validation can hold either shape, which the
    alias fill tolerates too (``_ensure_entity_alias_index``).
    """
    try:
        parsed = json.loads(text) if text else []  # type: ignore[arg-type]
    except (TypeError, ValueError, RecursionError):
        return []
    return [a for a in parsed if isinstance(a, str)] if isinstance(parsed, list) else []


def split_entity_candidates(self: KnowledgeStore):
    """Yield ``(keeper, target, bridge)`` for every stored alias naming another entity.

    The keeper carries ``bridge`` as an alias and the target's canonical name
    equals it under ``str.casefold()``, the key ``entity_aliases`` holds. Yields
    nothing until the alias fill has completed, since a partial table could hide
    a second entity claiming the same name. Ordered by the keeper's row. Each
    entity carries its stored ``aliases``.
    """
    if not self.entity_alias_index_ready():
        return
    self.db.create_function("casefold", 1, str.casefold, deterministic=True)
    rows = self.db.execute(
        "SELECT a.alias_key, k.id AS keep_id, k.name AS keep_name, "
        "k.entity_type AS keep_type, k.aliases AS keep_aliases, m.id AS target_id, "
        "m.name AS target_name, m.entity_type AS target_type, m.aliases AS target_aliases "
        "FROM entities m JOIN entity_aliases a ON a.alias_key = casefold(m.name) "
        "AND a.entity_id <> m.id JOIN entities k ON k.id = a.entity_id "
        "ORDER BY k.rowid, m.rowid"
    ).fetchall()
    for row in rows:
        keep_aliases = _string_aliases(row["keep_aliases"])
        keeper = {
            "id": row["keep_id"],
            "name": row["keep_name"],
            "entity_type": row["keep_type"],
            "aliases": keep_aliases,
        }
        target = {
            "id": row["target_id"],
            "name": row["target_name"],
            "entity_type": row["target_type"],
            "aliases": _string_aliases(row["target_aliases"]),
        }
        for alias in keep_aliases:
            if alias.casefold() == row["alias_key"]:
                yield keeper, target, alias
                break


def merge_entities(self: KnowledgeStore, keep_id, merge_id):
    """Fold ``merge_id`` into ``keep_id`` in one write transaction, then mark the graph stale.

    Relations and mentions move to the kept entity, which also keeps the merged
    row's description after its own, and the merged row is deleted (its alias
    rows go with it, by trigger). The graph is marked stale
    rather than rebuilt, as a delete does, so a boot-time sweep that merges
    never holds the whole graph in memory.
    """
    self.db.execute("BEGIN IMMEDIATE")
    try:
        kept, merged = self.db.execute(
            "SELECT k.description, m.description FROM entities k, entities m "
            "WHERE k.id = ? AND m.id = ?",
            (keep_id, merge_id),
        ).fetchone()
        if merged and merged != kept:
            self.db.execute(
                "UPDATE entities SET description = ? WHERE id = ?",
                (f"{kept}\n{merged}" if kept else merged, keep_id),
            )
        self.db.execute(
            "UPDATE entity_relations SET source_id = ? WHERE source_id = ?", (keep_id, merge_id)
        )
        self.db.execute(
            "UPDATE entity_relations SET target_id = ? WHERE target_id = ?", (keep_id, merge_id)
        )
        # Remove self-loops created by the merge
        self.db.execute(
            "DELETE FROM entity_relations WHERE source_id = ? AND target_id = ?",
            (keep_id, keep_id),
        )
        # Delete mentions that would conflict, then update the rest
        self.db.execute(
            "DELETE FROM mentions WHERE entity_id = ? AND item_id IN (SELECT item_id FROM mentions WHERE entity_id = ?)",
            (merge_id, keep_id),
        )
        self.db.execute(
            "UPDATE mentions SET entity_id = ? WHERE entity_id = ?", (keep_id, merge_id)
        )
        # The kept row now carries the merged row's description: its writers too.
        self.db.execute(
            "INSERT OR IGNORE INTO entity_text_writers (entity_id, audience) "
            "SELECT ?, audience FROM entity_text_writers WHERE entity_id = ?",
            (keep_id, merge_id),
        )
        self.db.execute("DELETE FROM entities WHERE id = ?", (merge_id,))
        self.db.execute("COMMIT")
    except BaseException:
        _sqlite_compat.rollback_if_open(self.db)
        raise
    self.mark_graph_stale()


def add_entity_relation(
    self: KnowledgeStore,
    source_id,
    target_id,
    relation_type,
    description=None,
    weight=1.0,
    source_item_id=None,
) -> str:
    rid = str(uuid4())
    now = datetime.now().isoformat()
    self.db.execute(
        "INSERT INTO entity_relations (id, source_id, target_id, relation_type, description, weight, source_item_id, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (rid, source_id, target_id, relation_type, description, weight, source_item_id, now),
    )
    # Hold ``_graph_lock`` across commit + add, one critical section -- see
    # add_entity. This closes the delete-then-restore race: a source deletion
    # whose rebuild+swap would otherwise land between this commit and this add
    # cannot interleave, so this edge is never re-injected after its row is gone.
    with self._graph_lock:
        self.db.commit()
        self._graph.add_edge(
            source_id, target_id, id=rid, relation_type=relation_type, weight=weight
        )
    return rid


def add_mention(self: KnowledgeStore, item_id, entity_id, context=None):
    now = datetime.now().isoformat()
    self.db.execute(
        "INSERT OR IGNORE INTO mentions (item_id, entity_id, context, created_at) VALUES (?, ?, ?, ?)",
        (item_id, entity_id, context, now),
    )
    self.db.commit()


#: Ids per ``IN (...)`` in a neighbourhood read. Each statement binds a chunk
#: twice, which stays under SQLite's default limit of 999 variables.
_NEIGHBOR_CHUNK = 400


def _adjacent_entities(db, ids) -> set[str]:
    """Every entity one relation away from any of ``ids``, in either direction."""
    ids = list(ids)
    out: set[str] = set()
    for start in range(0, len(ids), _NEIGHBOR_CHUNK):
        chunk = ids[start : start + _NEIGHBOR_CHUNK]
        marks = ",".join("?" * len(chunk))
        for row in db.execute(
            f"SELECT target_id FROM entity_relations WHERE source_id IN ({marks}) "  # noqa: S608
            f"UNION SELECT source_id FROM entity_relations WHERE target_id IN ({marks})",
            (*chunk, *chunk),
        ):
            out.add(row[0])
    return out


def get_neighbors(self: KnowledgeStore, entity_id, depth=1) -> list:
    """Entities within ``depth`` relations of ``entity_id``, in either direction.

    Read from ``entity_relations`` through its ``source_id`` and ``target_id``
    indexes, one statement per hop and chunk, not from the in-memory graph:
    the search's graph leg calls this, and materialising the whole graph for
    it held every entity and relation for the life of the gateway and made the
    first search after start wait for a full scan of both tables. The walk is
    the same breadth-first walk over the committed rows the graph is built
    from, so it returns the same entities.
    """
    visited: set[str] = set()
    frontier = {entity_id}
    for _ in range(depth):
        next_frontier = {
            n for n in _adjacent_entities(self.db, frontier) if n not in visited and n != entity_id
        }
        visited |= frontier
        frontier = next_frontier
    visited |= frontier
    visited.discard(entity_id)
    attrs: dict[str, tuple] = {}
    ids = list(visited)
    for start in range(0, len(ids), _NEIGHBOR_CHUNK):
        chunk = ids[start : start + _NEIGHBOR_CHUNK]
        marks = ",".join("?" * len(chunk))
        for row in self.db.execute(
            f"SELECT id, name, entity_type FROM entities WHERE id IN ({marks})",  # noqa: S608
            chunk,
        ):
            attrs[row[0]] = (row[1], row[2])
    result = []
    for nid in visited:
        name, entity_type = attrs.get(nid, (None, None))
        result.append({"id": nid, "name": name, "entity_type": entity_type})
    return result


def get_entity_subgraph(self: KnowledgeStore, entity_id, depth=2) -> dict | None:
    """The D3-shaped subgraph around ``entity_id``, or ``None`` if absent.

    Pins ONE graph reference for the whole read and does the existence check
    against it, so the check and the traversal see the same snapshot -- a
    rebuild swapping in a fresh graph between them cannot let an entity pass
    the check on the old graph and be walked on the new one, returning a
    degenerate ``name: None`` subgraph instead of ``None``. The
    ``get_entity_graph`` handler relies on this ``None`` to answer 404.
    """
    graph = self.graph
    if not graph.has_node(entity_id):
        return None
    visited = set()
    frontier = {entity_id}
    for _ in range(depth):
        next_frontier = set()
        for nid in frontier:
            for neighbor in graph.successors(nid):
                next_frontier.add(neighbor)
            for neighbor in graph.predecessors(nid):
                next_frontier.add(neighbor)
        visited |= frontier
        frontier = next_frontier - visited
    visited |= frontier
    nodes = []
    for nid in visited:
        data = graph.nodes.get(nid, {})
        nodes.append({"id": nid, "name": data.get("name"), "type": data.get("entity_type")})
    edges = []
    for u, v, data in graph.edges(data=True):
        if u in visited and v in visited:
            edges.append(
                {
                    "source": u,
                    "target": v,
                    "type": data.get("relation_type"),
                    "weight": data.get("weight"),
                }
            )
    return {"nodes": nodes, "edges": edges}
