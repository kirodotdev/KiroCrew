"""An instance's own memory as a sync pass reads it.

A pass reads a bounded inventory from each store the instance sends: the rows of the
store's index through Crew's own memory provider
(:data:`kiro_crew.memory_provider.builtin.BUILTIN`), the adapter the owner's item
routes, moves and exports use, and the store's Markdown layer (its two documents and
its history days) through the store's own guarded reader. Each item comes with its
store's label and, for a lesson or a fact, the value the store holds for it, so the
cloud record can carry what a reader needs to rebuild the row. :mod:`.kinds` decides
which of the items a store lists are sent.

A pass only reads. It never adds, changes or deletes local memory, whatever the
account holds or lacks: this module has no write.
"""

from __future__ import annotations

import asyncio
import json
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Any, Protocol

from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.memory_cloud_sync import kinds
from kiro_crew.memory_cloud_sync.records import GLOBAL_STORE
from kiro_crew.memory_provider.contract import (
    MemoryItem,
    ProviderScope,
    ProviderUnavailable,
)

#: Provider pages read from each store before giving the other stores a turn.
_PAGES_PER_STORE = 8

#: Ids one tombstone lookup binds, below the 999 variables an older SQLite accepts.
_TOMBSTONE_BATCH = 500

# Where the index keeps the tombstone of a row Crew itself removed.
_TOMBSTONES = kinds.handlers(
    "tombstone",
    {
        kinds.TOMBSTONE_SEMANTIC: "SELECT is_deleted FROM semantic_memory WHERE key = probe.k",
        kinds.TOMBSTONE_EPISODIC: ("SELECT is_deleted FROM episodic_memories WHERE id = probe.k"),
    },
)


#: The columns of a lesson or fact row its item is built from, in every lineage.
_NATIVE_COLUMNS = ("key", "value_json", "confidence", "source", "created_at", "updated_at")
#: What a private store's fact row adds to them. Its lesson listing reads neither.
_FACT_COLUMNS = ("session_key", "derived_from")


@dataclass(frozen=True)
class _SemanticRow:
    """One live lesson or fact row as a single read of the index saw it."""

    native: dict[str, Any]
    fact_columns: dict[str, Any]
    #: The recall policy and facets that belong to the row, as record metadata.
    details: dict[str, str]

    @property
    def value(self) -> str:
        """The value JSON the store holds for the row."""
        value: str = self.native["value_json"]
        return value

    def item(self, *, lesson: bool) -> MemoryItem | None:
        """The row as the provider lists it; ``None`` for a lesson it cannot read.

        Built by the provider's own row readers, which a restore also uses to check a
        record, so the text a record carries is the text of the value it carries.
        """
        from kiro_crew.memory_provider import builtin

        if lesson:
            return builtin._lesson_item(dict(self.native))
        return builtin._fact_item({**self.native, **self.fact_columns})


@dataclass(frozen=True)
class LocalItem:
    """One saved item of one store of the instance."""

    #: The store's label (:func:`.records.store_label`).
    store: str
    item: MemoryItem
    #: The value JSON the store holds for a lesson or a fact; ``""`` for any other item.
    value: str = ""

    @property
    def local_id(self) -> str:
        """The item's id within the instance: its store and its id in that store."""
        return f"{self.store}|{self.item.id}"


class LocalMemory(Protocol):
    """What a pass needs of the instance's memory."""

    async def items(self) -> list[LocalItem]:
        """The inventory slice of each included store."""
        ...

    async def confirmed_deletions(self, missing: set[str]) -> set[str]:
        """Local ids in *missing* with a tombstone in their own included store."""
        ...


class StoreLocal:
    """One store (``""`` for the global store) through Crew's own provider."""

    def __init__(self, store: str, label: str, member_id: str | None = None) -> None:
        self.next_cursor: str | None = None
        self.store = store
        self.label = label
        self._scope = ProviderScope(
            store_id=store or "default",
            member_id=member_id or None,
            memory_mode="persistent",
            session_id="cloud-sync",
            principal="cloud-sync",
        )

    @property
    def _private(self) -> bool:
        """A named store a pass sends is a crewmate's private Memory V2 store."""
        return bool(self.store)

    def _memory(self) -> Any:
        from kiro_crew.context import ContextBuilder

        return ContextBuilder.get_memory_for(memory_store=self.store or None)

    def _vectors(self) -> Any:
        vectors: Any = getattr(self._memory(), "vector_store", None)
        if vectors is None:
            raise ProviderUnavailable("Crew's memory index is not ready")
        return vectors

    def _semantic_rows(self, keys: tuple[str, ...]) -> dict[str, _SemanticRow]:
        """The listed live lesson and fact rows, each read whole by one statement.

        A row gives its item, the value JSON the record carries and the recall policy
        that belongs to it, so the three cannot come from different moments of the row.
        """
        from kiro_crew import memory_record_metadata

        vectors = self._vectors()
        private = vectors.algorithm_version == "v2"
        columns = memory_record_metadata._FIELDS
        policy = ",".join("m." + k + " AS meta_" + k for k in columns)
        table = "memory_items" if private else "semantic_memory"
        axes = ("scope", "surface", "crew", "session_key", "derived_from") if private else ()
        extra = "".join(", s." + k for k in axes)
        condition = " AND s.kind IN ('fact','directive')" if private else ""
        native = ",".join("s." + k for k in _NATIVE_COLUMNS)
        rows = vectors._fetch_all_locked(
            f"SELECT {native},{policy}{extra} FROM {table} s LEFT JOIN memory_record_meta m "
            f"ON m.record_id='key:' || s.key WHERE s.is_deleted=0{condition} "
            f"AND s.key IN ({','.join('?' for _ in keys)})",
            keys,
        )
        found = {}
        for row in rows:
            details = {}
            if row["meta_status"] is not None:
                details["crew.record_meta"] = json.dumps(
                    {k: row["meta_" + k] for k in columns},
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            if private:
                details["crew.facets"] = json.dumps(
                    {k: row[k] for k in axes}, ensure_ascii=False, separators=(",", ":")
                )
            found[row["key"]] = _SemanticRow(
                {k: row[k] for k in _NATIVE_COLUMNS},
                {k: row[k] for k in _FACT_COLUMNS if k in axes},
                details,
            )
        return found

    def confirmed_deletions(self, item_ids: set[str]) -> set[str]:
        """The missing items whose kind keeps a tombstone, and whose tombstone is there.

        One statement reads up to ``_TOMBSTONE_BATCH`` ids of one tombstone table.
        """
        vectors = self._vectors()
        by_table: dict[str, dict[str, str]] = defaultdict(dict)
        for item_id in item_ids:
            kind = kinds.of_id(item_id)
            if kind is None or kind.tombstone is None:
                continue  # A missing file or an empty document is not proof of a deletion.
            by_table[kind.tombstone][kind.key(item_id)] = item_id
        deleted: set[str] = set()
        for table, ids in by_table.items():
            keys = tuple(ids)
            for start in range(0, len(keys), _TOMBSTONE_BATCH):
                batch = keys[start : start + _TOMBSTONE_BATCH]
                # Probe the unique key for each candidate; never scan the deleted index.
                values = ",".join("(?)" for _ in batch)
                rows = vectors._fetch_all_locked(
                    f"WITH probe(k) AS (VALUES {values}) "
                    f"SELECT k FROM probe WHERE ({_TOMBSTONES[table]}) = 1",
                    batch,
                )
                deleted.update(ids[row["k"]] for row in rows)
        return deleted

    async def items(self, cursor: str | None = None) -> list[LocalItem]:
        from kiro_crew.memory_provider.builtin import BUILTIN
        from kiro_crew.memory_provider.migration import iter_pages

        found: list[LocalItem] = []
        pages = 0
        async for items, self.next_cursor in iter_pages(BUILTIN, self._scope, cursor=cursor):
            found.extend(await asyncio.to_thread(self._index_items, items))
            pages += 1
            if pages == _PAGES_PER_STORE:
                break
        found.extend(await asyncio.to_thread(self._markdown))
        return found

    def _index_items(self, items: list[MemoryItem]) -> list[LocalItem]:
        from kiro_crew.memory_cloud_sync.restore_episode import local_episodes

        keys = [
            (kind, kind.key(item.id))
            for item in items
            if (kind := kinds.classify(item.kind, item.id))
        ]
        semantic = tuple(key for kind, key in keys if kind.carry == kinds.CARRY_VALUE)
        episodic = tuple(key for kind, key in keys if kind.carry == kinds.CARRY_EPISODE)
        rows = self._semantic_rows(semantic) if semantic else {}
        episodes = local_episodes(self._vectors(), episodic) if episodic else {}
        found: list[LocalItem] = []
        for item in items:
            kind = kinds.classify(item.kind, item.id)
            if kind is None or not kind.sent or kind in kinds.MARKDOWN:
                # Not a kind a pass sends; or Markdown, which is read once below.
                continue
            value = ""
            if kind.carry == kinds.CARRY_EPISODE:
                episode = episodes.get(item.id)
                if episode is None:
                    raise ProviderUnavailable("Episode inventory changed; retry the pass")
                item = episode
            elif kind.carry == kinds.CARRY_VALUE:
                # The listing says the row is there; the row read says what it holds.
                row = rows.get(kind.key(item.id))
                read = row.item(lesson=kind is kinds.LESSON) if row else None
                if row is None or read is None or kinds.classify(read.kind, read.id) is not kind:
                    raise ProviderUnavailable("Semantic inventory changed; retry the pass")
                value = row.value
                item = replace(read, meta={**read.meta, **row.details})
            found.append(LocalItem(self.label, item, value))
        return found

    def _markdown(self) -> list[LocalItem]:
        """The store's two documents and its history days, from one guarded read.

        The read is the owner dashboard's (no path outside the store). For a private
        store it includes the two profile documents the provider leaves out of its own
        listing. A document as a store with nothing saved holds it is no memory.
        """
        from kiro_crew.memory_provider.builtin import _document_items

        found: list[LocalItem] = []
        for item in _document_items(self._memory().markdown_snapshot()):
            kind = kinds.classify(item.kind, item.id)
            if kind is None or not kind.sent or kind not in kinds.MARKDOWN:
                continue
            if kind is kinds.DOCUMENT and kinds.is_blank_document(
                self._private, kind.key(item.id), item.text
            ):
                continue
            found.append(LocalItem(self.label, item))
        return found


@contextmanager
def _index_access() -> Iterator[None]:
    """Report an unreadable database to the service as a failed local pass."""
    try:
        yield
    except sqlite3.Error:
        raise ProviderUnavailable("Crew's memory index is unavailable") from None


class InstanceLocal:
    """Every store the instance sends, as one memory."""

    def __init__(self, stores: list[StoreLocal], cursors: dict[str, str] | None = None) -> None:
        self._cursors = cursors or {}
        self._stores = {store.label: store for store in stores}

    @property
    def next_cursors(self) -> dict[str, str]:
        return {
            label: store.next_cursor for label, store in self._stores.items() if store.next_cursor
        }

    @property
    def labels(self) -> list[str]:
        return sorted(self._stores)

    async def items(self) -> list[LocalItem]:
        found: list[LocalItem] = []
        with _index_access():
            for label in sorted(self._stores, key=lambda name: (name != GLOBAL_STORE, name)):
                found.extend(await self._stores[label].items(self._cursors.get(label)))
        return found

    async def confirmed_deletions(self, missing: set[str]) -> set[str]:
        by_store: dict[str, set[str]] = defaultdict(set)
        for local_id in missing:
            label, sep, item_id = local_id.partition("|")
            if sep and label in self._stores:
                by_store[label].add(item_id)
        deleted: set[str] = set()
        with _index_access():
            for label, ids in by_store.items():
                confirmed = await asyncio.to_thread(self._stores[label].confirmed_deletions, ids)
                deleted.update(f"{label}|{item_id}" for item_id in confirmed)
        return deleted
