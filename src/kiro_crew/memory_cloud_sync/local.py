"""An instance's own memory as a sync pass reads it, and the one write a pass makes.

A pass reads every saved item of every store the instance sends, through Crew's own
memory provider (:data:`kiro_crew.memory_provider.builtin.BUILTIN`), the adapter the
owner's item routes, moves and exports use. Each item comes with its store's label
and, for a lesson or a fact, the value the store holds for it, so the cloud record
can carry what a reader needs to rebuild the row.

A pass never adds or changes local memory. Its one write is a delete: an item the
person deleted in Kiro Files is deleted here, by its id, the way the owner's own
delete route does it.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Any, Protocol

from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.memory_cloud_sync.records import GLOBAL_STORE, SYNC_KINDS
from kiro_crew.memory_provider.contract import (
    MemoryItem,
    ProviderError,
    ProviderScope,
    ProviderUnavailable,
)

logger = logging.getLogger("kiro_crew.memory_cloud_sync")

_KEYED_PREFIXES = ("lesson:", "fact:")
_JSONL_PREFIX = "lesson:jsonl."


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
        """Every saved item of a sent kind, of every store."""
        ...

    async def confirmed_deletions(self, missing: set[str]) -> set[str]:
        """Local ids in *missing* with a tombstone in their own included store."""
        ...

    async def delete(self, entry: LocalItem) -> bool:
        """Delete the item; False when the store kept it or did not hold it."""
        ...


class StoreLocal:
    """One store (``""`` for the global store) through Crew's own provider."""

    def __init__(self, store: str, label: str, member_id: str | None = None) -> None:
        self.store = store
        self.label = label
        self._scope = ProviderScope(
            store_id=store or "default",
            member_id=member_id or None,
            memory_mode="persistent",
            session_id="cloud-sync",
            principal="cloud-sync",
        )

    def _vectors(self) -> Any:
        from kiro_crew.context import ContextBuilder

        memory = ContextBuilder.get_memory_for(memory_store=self.store or None)
        vectors: Any = getattr(memory, "vector_store", None)
        if vectors is None:
            raise ProviderUnavailable("Crew's memory index is not ready")
        return vectors

    def _values(self) -> dict[str, tuple[str, dict[str, str]]]:
        """Read current native semantic values and the recall policy that belongs to them."""
        from kiro_crew import memory_record_metadata

        vectors = self._vectors()
        private = vectors.algorithm_version == "v2"
        columns = memory_record_metadata._FIELDS
        policy = ",".join("m." + k + " AS meta_" + k for k in columns)
        table = "memory_items" if private else "semantic_memory"
        axes = ("scope", "surface", "crew", "session_key", "derived_from") if private else ()
        extra = "".join(", s." + k for k in axes)
        condition = " AND s.kind IN ('fact','directive')" if private else ""
        rows = vectors._fetch_all_locked(
            f"SELECT s.key,s.value_json,{policy}{extra} FROM {table} s LEFT JOIN memory_record_meta m "
            f"ON m.record_id='key:' || s.key WHERE s.is_deleted=0{condition}",
            (),
        )
        values = {}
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
            values[row["key"]] = row["value_json"], details
        return values

    def confirmed_deletions(self, item_ids: set[str]) -> set[str]:
        """Check missing SQLite-backed items by key. File-backed items have no tombstone."""
        vectors = self._vectors()
        deleted: set[str] = set()
        for item_id in item_ids:
            kind, _, key = item_id.partition(":")
            if not key or item_id.startswith(_JSONL_PREFIX):
                continue
            if kind == "episode":
                sql = "SELECT 1 FROM episodic_memories WHERE id = ? AND is_deleted = 1"
            elif (kind == "lesson" and key.startswith("lesson.")) or (
                kind == "fact" and not key.startswith("lesson.")
            ):
                sql = "SELECT 1 FROM semantic_memory WHERE key = ? AND is_deleted = 1"
            else:
                continue
            if vectors._fetch_one_locked(sql, (key,)) is not None:
                deleted.add(item_id)
        return deleted

    async def items(self) -> list[LocalItem]:
        from kiro_crew.memory_cloud_sync.restore_episode import local_episodes
        from kiro_crew.memory_provider.builtin import BUILTIN
        from kiro_crew.memory_provider.migration import iter_items

        values = await asyncio.to_thread(self._values)
        episodes = await asyncio.to_thread(lambda: local_episodes(self._vectors()))
        found: list[LocalItem] = []
        async for item in iter_items(BUILTIN, self._scope):
            if item.kind not in SYNC_KINDS:
                continue
            if item.kind == "episode":
                episode = episodes.get(item.id)
                if episode is None:
                    raise ProviderUnavailable("Episode inventory changed; retry the pass")
                item = episode
            value = ""
            if item.id.startswith(_KEYED_PREFIXES) and not item.id.startswith(_JSONL_PREFIX):
                stored = values.get(item.id.split(":", 1)[1])
                if not stored:
                    raise ProviderUnavailable("Semantic inventory changed; retry the pass")
                value, details = stored
                item = replace(item, meta={**item.meta, **details})
            found.append(LocalItem(self.label, item, value))
        if self.store and self.label.startswith("member:"):
            # The provider deliberately omits manual member anchors from provider moves.
            # The owner snapshot includes the two known memory documents only, through
            # the same guarded file reader as the owner dashboard (no external paths).
            from kiro_crew.context import ContextBuilder
            from kiro_crew.memory_provider.builtin import _document_items

            mem = await asyncio.to_thread(ContextBuilder.get_memory_for, memory_store=self.store)
            snapshot = await asyncio.to_thread(mem.markdown_snapshot)
            found.extend(
                LocalItem(self.label, doc)
                for doc in _document_items(
                    {k: snapshot.get(k) for k in ("preferences", "projects")}
                )
            )
        return found

    async def delete(self, item_id: str) -> bool:
        from kiro_crew.memory_provider.builtin import BUILTIN

        try:
            result = await BUILTIN.delete(self._scope, item_id)
        except ProviderError:
            # A Markdown document has no delete here: it stays, and so does its record's pairing.
            return False
        return result.outcome == "deleted"


@contextmanager
def _index_access() -> Iterator[None]:
    """Report an unreadable database to the service as a failed local pass."""
    try:
        yield
    except sqlite3.Error:
        raise ProviderUnavailable("Crew's memory index is unavailable") from None


class InstanceLocal:
    """Every store the instance sends, as one memory."""

    def __init__(self, stores: list[StoreLocal]) -> None:
        self._stores = {store.label: store for store in stores}

    @property
    def labels(self) -> list[str]:
        return sorted(self._stores)

    async def items(self) -> list[LocalItem]:
        found: list[LocalItem] = []
        with _index_access():
            for label in sorted(self._stores, key=lambda name: (name != GLOBAL_STORE, name)):
                found.extend(await self._stores[label].items())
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

    async def delete(self, entry: LocalItem) -> bool:
        store = self._stores.get(entry.store)
        with _index_access():
            return False if store is None else await store.delete(entry.item.id)
