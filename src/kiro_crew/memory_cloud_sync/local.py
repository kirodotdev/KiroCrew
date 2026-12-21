"""An instance's own memory as a sync pass reads it, and the one write a pass makes.

A pass reads every saved item of every store the instance sends: the rows of the
store's index through Crew's own memory provider
(:data:`kiro_crew.memory_provider.builtin.BUILTIN`), the adapter the owner's item
routes, moves and exports use, and the store's Markdown layer (its two documents and
its history days) through the store's own guarded reader. Each item comes with its
store's label and, for a lesson or a fact, the value the store holds for it, so the
cloud record can carry what a reader needs to rebuild the row. :mod:`.kinds` decides
which of the items a store lists are sent.

A pass never adds memory. Its one write is a delete: an item the person deleted in
Kiro Files is deleted here, the way its kind says (:attr:`.kinds.Kind.delete`). A row
of the index is deleted by its id, as the owner's own delete route does it. A Markdown
document has no row to delete, so the store's document writer leaves it blank; a
history day is emptied.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Any, Protocol

from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.memory_cloud_sync import kinds
from kiro_crew.memory_cloud_sync.records import GLOBAL_STORE
from kiro_crew.memory_provider.contract import (
    MemoryItem,
    ProviderError,
    ProviderScope,
    ProviderUnavailable,
)

logger = logging.getLogger("kiro_crew.memory_cloud_sync")

# Where the index keeps the tombstone of a row Crew itself removed.
_TOMBSTONES = kinds.handlers(
    "tombstone",
    {
        kinds.TOMBSTONE_SEMANTIC: "SELECT 1 FROM semantic_memory WHERE key = ? AND is_deleted = 1",
        kinds.TOMBSTONE_EPISODIC: (
            "SELECT 1 FROM episodic_memories WHERE id = ? AND is_deleted = 1"
        ),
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
    #: The store was read and holds this document or history day with nothing saved in
    #: it. A vacant item is never sent. It tells a pass that a removal the cloud lists
    #: for it has nothing left to delete, so text saved there later is a new memory.
    vacant: bool = False

    @property
    def local_id(self) -> str:
        """The item's id within the instance: its store and its id in that store."""
        return f"{self.store}|{self.item.id}"


class LocalMemory(Protocol):
    """What a pass needs of the instance's memory."""

    async def items(self) -> list[LocalItem]:
        """Every saved item of a sent kind, of every store, and each vacant one."""
        ...

    async def confirmed_deletions(self, missing: set[str]) -> set[str]:
        """Local ids in *missing* with a tombstone in their own included store."""
        ...

    async def delete(self, entry: LocalItem) -> bool:
        """Delete the item; False when the store kept it or did not hold it."""
        ...


def _nothing_to_refuse(_text: str) -> None:
    """The check a blank profile needs: it holds nothing the profile limits could refuse."""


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

    def _semantic_rows(self) -> dict[str, _SemanticRow]:
        """Every live lesson and fact row, each read whole by one statement.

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
            f"ON m.record_id='key:' || s.key WHERE s.is_deleted=0{condition}",
            (),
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
        """The missing items whose kind keeps a tombstone, and whose tombstone is there."""
        vectors = self._vectors()
        deleted: set[str] = set()
        for item_id in item_ids:
            kind = kinds.of_id(item_id)
            if kind is None or kind.tombstone is None:
                continue  # A missing file or an empty document is not proof of a deletion.
            row = vectors._fetch_one_locked(_TOMBSTONES[kind.tombstone], (kind.key(item_id),))
            if row is not None:
                deleted.add(item_id)
        return deleted

    async def items(self) -> list[LocalItem]:
        from kiro_crew.memory_cloud_sync.restore_episode import local_episodes
        from kiro_crew.memory_provider.builtin import BUILTIN
        from kiro_crew.memory_provider.migration import iter_items

        rows = await asyncio.to_thread(self._semantic_rows)
        episodes = await asyncio.to_thread(lambda: local_episodes(self._vectors()))
        found: list[LocalItem] = []
        async for item in iter_items(BUILTIN, self._scope):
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
        found.extend(await asyncio.to_thread(self._markdown))
        return found

    def _markdown(self) -> list[LocalItem]:
        """The store's two documents and its history days, from one guarded read.

        The read is the owner dashboard's (no path outside the store). For a private
        store it includes the two profile documents the provider leaves out of its own
        listing. A document or a day the store holds with nothing in it is returned
        vacant.
        """
        from kiro_crew.memory_provider.builtin import _document_items

        snapshot = self._memory().markdown_snapshot()
        found: dict[str, LocalItem] = {}
        for item in _document_items(snapshot):
            kind = kinds.classify(item.kind, item.id)
            if kind is None or not kind.sent or kind not in kinds.MARKDOWN:
                continue
            vacant = kind is kinds.DOCUMENT and kinds.is_blank_document(
                self._private, kind.key(item.id), item.text
            )
            found[item.id] = LocalItem(self.label, item, vacant=vacant)
        held = [f"doc:{name}" for name in kinds.DOCUMENT_NAMES]
        held += [f"doc:history.{day.get('date')}" for day in snapshot.get("history") or []]
        for item_id in held:
            kind = kinds.of_id(item_id)
            if kind is None or not kind.sent or kind not in kinds.MARKDOWN or item_id in found:
                continue
            (item_kind,) = kind.item_kinds
            empty = MemoryItem(id=item_id, kind=item_kind, text="")
            found[item_id] = LocalItem(self.label, empty, vacant=True)
        return list(found.values())

    async def delete(self, item: MemoryItem) -> bool:
        """Apply here a delete made in Kiro Files, the way the item's kind says."""
        kind = kinds.classify(item.kind, item.id)
        if kind is None or kind.delete is None or not kind.sent:
            return False
        return await _DELETES[kind.delete](self, item.id, kind.key(item.id))

    async def _delete_by_id(self, item_id: str, _key: str) -> bool:
        from kiro_crew.memory_provider.builtin import BUILTIN

        try:
            result = await BUILTIN.delete(self._scope, item_id)
        except ProviderError:
            # The store did not delete it: the item stays, and so does its record's pairing.
            return False
        return result.outcome == "deleted"

    async def _delete_document(self, _item_id: str, name: str) -> bool:
        return await asyncio.to_thread(self._kept_writing, self._write_blank_document, name)

    async def _delete_history_day(self, _item_id: str, day: str) -> bool:
        return await asyncio.to_thread(self._kept_writing, self._empty_history_day, day)

    @staticmethod
    def _kept_writing(write: Callable[[str], None], key: str) -> bool:
        try:
            write(key)
        except OSError as exc:
            # The store refused the write: the text stays, and so does its record's
            # pairing. The type only: a message can carry a path.
            logger.warning(
                "cloud sync: a deleted memory could not be cleared here (%s)", type(exc).__name__
            )
            return False
        return True

    def _write_blank_document(self, name: str) -> None:
        """Leave the document *name* as a store with nothing saved in it holds it.

        The store's own document writers do the write, so the file, its search index
        and its lock are handled as for the owner's own Save.
        """
        memory = self._memory()
        blank = kinds.blank_documents(self._private, name)[0]
        if self._private:
            memory.write_private_profile_validated(f"{name}.md", blank, _nothing_to_refuse)
        elif name == "preferences":
            memory.write_preferences(blank)
        else:
            memory.write_projects(blank)

    def _empty_history_day(self, day: str) -> None:
        """Empty the history of *day*, keeping the day so a later entry starts it again.

        The store has no single operation for a day that is not today, so this takes
        the steps its own history writers take: the same admission and lock, the same
        write, the same search index update.
        """
        from kiro_crew.memory_paths import store_admission

        memory = self._memory()
        with store_admission(memory, writer=True):
            if self._private:
                vectors = self._vectors()
                with vectors._db_lock:
                    vectors.db.execute("BEGIN IMMEDIATE")
                    try:
                        vectors._write_history(day, "")
                        vectors.db.commit()
                    except BaseException:
                        vectors.db.rollback()
                        raise
                return
            path = memory._history_dir / f"{day}.md"
            with memory._writer_lock(memory._history_dir):
                if memory._files.exists(path):
                    memory._atomic_write_text(path, "")
                    memory._index_file(path, "")
            memory._invalidate_history_cache()


_Delete = Callable[[StoreLocal, str, str], Awaitable[bool]]
_DELETES: Mapping[str, _Delete] = kinds.handlers(
    "delete",
    {
        kinds.DELETE_BY_ID: StoreLocal._delete_by_id,
        kinds.DELETE_DOCUMENT: StoreLocal._delete_document,
        kinds.DELETE_HISTORY_DAY: StoreLocal._delete_history_day,
    },
)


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
            return False if store is None else await store.delete(entry.item)
