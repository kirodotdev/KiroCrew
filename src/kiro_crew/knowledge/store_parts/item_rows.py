"""Item rows and the deletes that remove items, a source, or a source's copy of them.

An item is written with its full-text row, updated under the write lock it reads the
old row in, and deleted with its locations, mentions and relations. A delete that
names the source losing its copy detaches an item another source still holds instead
of destroying it.

A function here whose first parameter is ``self`` is a ``KnowledgeStore`` method:
the class binds it under the same name in ``knowledge/store.py``, so it reads the
store's fields and calls its sibling methods through ``self``.

The ``KnowledgeStore`` fields this module uses. Writes: none. Reads: none; every query
goes through ``self.db``.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from datetime import datetime, timezone
from typing import TYPE_CHECKING
from uuid import uuid4

from kiro_crew.knowledge.store_parts.item_ownership import _DOC_STATE_TABLES

if TYPE_CHECKING:
    from kiro_crew.knowledge.store import KnowledgeStore

# IN-list chunk size for deleting a source's items. Kept under the oldest
# SQLite's SQLITE_MAX_VARIABLE_NUMBER of 999 so no statement trips the limit.
_DELETE_IN_CHUNK = 900


def find_doc_by_content_hash(
    self: KnowledgeStore, content_hash: str, exclude_source_id: str | None = None
) -> dict | None:
    """The first document already holding this exact content, or ``None``.

    Every chunk of a document carries the document's whole-text
    ``content_hash``, so a hit means this text is already in the Library.
    Uses ``idx_items_content_hash``.

    ``exclude_source_id`` skips a source, so re-ingesting a document into the
    source that already owns it is not mistaken for a duplicate -- that is a
    content replacement and must proceed.
    """
    if not content_hash:
        return None
    sql = (
        "SELECT i.source_id, s.source_type, s.name AS source_name "
        "FROM items i JOIN sources s ON s.id = i.source_id "
        "WHERE i.content_hash = ?"
    )
    params: list[str] = [content_hash]
    if exclude_source_id:
        sql += " AND i.source_id != ?"
        params.append(exclude_source_id)
    row = self.db.execute(sql + " LIMIT 1", tuple(params)).fetchone()
    return dict(row) if row else None


def find_doc_holders_by_content_hash(
    self: KnowledgeStore, content_hash: str, exclude_source_id: str | None = None
) -> list[dict]:
    """Every source holding this exact content, first-written first.

    The rows :func:`find_doc_by_content_hash` picks its first from, one per
    source, so a caller can pass over a holder it may not attach to (another
    audience's copy) and reach the next one.
    """
    if not content_hash:
        return []
    sql = (
        "SELECT i.source_id, s.source_type, s.name AS source_name "
        "FROM items i JOIN sources s ON s.id = i.source_id "
        "WHERE i.content_hash = ?"
    )
    params: list[str] = [content_hash]
    if exclude_source_id:
        sql += " AND i.source_id != ?"
        params.append(exclude_source_id)
    sql += " GROUP BY i.source_id ORDER BY MIN(i.rowid)"
    return [dict(r) for r in self.db.execute(sql, tuple(params)).fetchall()]


def _now_stamp() -> str:
    """Local time with its offset, so the stamp names one instant even in a repeated hour.

    The first ten characters stay the local calendar day the added-day filters read.
    """
    return datetime.now(timezone.utc).astimezone().isoformat()


def add_item(
    self: KnowledgeStore,
    title,
    content,
    item_type,
    source_id=None,
    chunk_index=0,
    summary=None,
    tags=None,
    embedding=None,
    namespace="default",
    content_hash=None,
    extraction_failed=False,
) -> str:
    """Insert one chunk; ``extraction_failed`` stamps ``extraction_failed_at``.

    The stamp is written by this INSERT and by nothing after it, so it never
    moves ``updated_at``: a marked row still has ``created_at == updated_at``,
    which is how the edit guard (``delete_group_unless_edited``) tells it was
    never edited.
    """
    item_id = str(uuid4())
    now = _now_stamp()
    # ensure_ascii=False: the tags column feeds items_fts, and an escaped
    # ``\uXXXX`` tag would index as escape fragments no search can match.
    tags_json = json.dumps(tags or [], ensure_ascii=False)
    self.db.execute("BEGIN IMMEDIATE")
    try:
        # Inside the write transaction, so the type read and the insert
        # are one unit under the same lock.
        self._refuse_live_source(source_id)
        self.db.execute(
            "INSERT INTO items (id, title, content, item_type, source_id, chunk_index, namespace, summary, tags, embedding, content_hash, extraction_failed_at, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                item_id,
                title,
                content,
                item_type,
                source_id,
                chunk_index,
                namespace,
                summary,
                tags_json,
                embedding,
                content_hash,
                now if extraction_failed else None,
                now,
                now,
            ),
        )
        # Sync FTS: get the rowid of the inserted item
        rowid = self.db.execute("SELECT rowid FROM items WHERE id = ?", (item_id,)).fetchone()[0]
        self._fts_index(rowid, title, content, tags_json)
        self.db.execute("COMMIT")
    except Exception:
        self.db.execute("ROLLBACK")
        raise
    return item_id


def get_item(self: KnowledgeStore, item_id):
    row = self.db.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
    return self._serialize_item(row) if row else None


def _serialize_item(row) -> dict:
    d = dict(row)
    raw = d.get("embedding")
    if isinstance(raw, bytes):
        d["embedding"] = base64.b64encode(raw).decode("ascii")
    return d


_ITEM_COLUMNS = {
    "title",
    "content",
    "item_type",
    "summary",
    "tags",
    "embedding",
    "status",
    "namespace",
    "updated_at",
}


def update_item(self: KnowledgeStore, item_id, **fields):
    if not fields:
        return
    fields["updated_at"] = _now_stamp()
    safe = {k: v for k, v in fields.items() if k in self._ITEM_COLUMNS}
    if not safe:
        return
    cols = ", ".join(f"{k} = ?" for k in safe)
    # ensure_ascii=False for the same reason as ``add_item``: tags is indexed.
    vals = [
        json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict)) else v
        for v in safe.values()
    ]
    fts_fields = {"title", "content", "tags"} & set(fields)
    # The write lock comes first, BEFORE the old-row read, because the FTS
    # delete is built from what that read returns. Two concurrent PATCHes of
    # one item would otherwise both read the same old title, and the loser
    # would unindex terms the winner had already replaced -- leaving the item
    # searchable under a superseded title, with nothing that repairs it
    # (``ensure_fts_index_current`` re-indexes on a term-representation
    # version bump, never on content staleness). Holding the lock across the
    # read costs one indexed lookup by id, and it is the shape
    # ``merge_source_properties`` documents for the same reason.
    self.db.execute("BEGIN IMMEDIATE")
    try:
        old_row = None
        if fts_fields:
            old_row = self.db.execute(
                "SELECT rowid, title, content, tags FROM items WHERE id = ?", (item_id,)
            ).fetchone()
        self.db.execute(f"UPDATE items SET {cols} WHERE id = ?", (*vals, item_id))  # noqa: S608
        # Sync FTS: delete with OLD values, insert with NEW values
        if old_row:
            self._fts_unindex(
                old_row["rowid"], old_row["title"], old_row["content"], old_row["tags"]
            )
            new_row = self.db.execute(
                "SELECT title, content, tags FROM items WHERE id = ?", (item_id,)
            ).fetchone()
            self._fts_index(old_row["rowid"], new_row["title"], new_row["content"], new_row["tags"])
        self.db.execute("COMMIT")
    except Exception:
        self.db.execute("ROLLBACK")
        raise


def _delete_item_cascade(self: KnowledgeStore, item_id):
    """Delete item and its dependents without commit/graph reload (for batch use)."""
    row = self.db.execute(
        "SELECT rowid, title, content, tags FROM items WHERE id = ?", (item_id,)
    ).fetchone()
    if row:
        self._fts_unindex(row["rowid"], row["title"], row["content"], row["tags"])
    self.db.execute("DELETE FROM source_locations WHERE item_id = ?", (item_id,))
    self.db.execute("DELETE FROM mentions WHERE item_id = ?", (item_id,))
    self.db.execute("DELETE FROM entity_relations WHERE source_item_id = ?", (item_id,))
    self.db.execute("DELETE FROM items WHERE id = ?", (item_id,))


def delete_item(self: KnowledgeStore, item_id):
    self.db.execute("BEGIN IMMEDIATE")
    try:
        self._delete_item_cascade(item_id)
        self._prune_orphan_entities()
        self.db.execute("COMMIT")
    except Exception:
        self.db.execute("ROLLBACK")
        raise
    self.mark_graph_stale()


def delete_items_batch(
    self: KnowledgeStore, item_ids: list[str], owner_source_id: str | None = None
):
    """Delete multiple items in a single transaction with one graph reload.

    Pass *owner_source_id* when the caller means "this SOURCE's copy of these
    documents is gone" -- a folder file removed from disk, a replaced document, a
    collapsed duplicate. An item another source also holds is then DETACHED
    rather than destroyed: ownership moves to a surviving holder and only the
    calling source's location row is dropped. Without the argument the items are
    destroyed outright, which is correct only when the caller means the document
    itself is going.
    """
    if not item_ids:
        return
    self.db.execute("BEGIN IMMEDIATE")
    try:
        self.delete_items_batch_in_txn(item_ids, owner_source_id)
        self.db.execute("COMMIT")
    except Exception:
        self.db.execute("ROLLBACK")
        raise
    self.mark_graph_stale()


def delete_items_batch_in_txn(
    self: KnowledgeStore, item_ids: list[str], owner_source_id: str | None = None
):
    """The body of :meth:`delete_items_batch`, for a caller already in a write txn.

    Same semantics, minus the transaction and the graph reload, so a caller
    that must delete and then record something ATOMICALLY can put both inside
    one ``BEGIN IMMEDIATE`` -- otherwise the delete commits on its own and a
    concurrent writer can act on the gap. Such a caller owns two duties:
    commit the transaction, and call :meth:`reload_graph` afterwards, because
    the orphan sweep below drops entities the in-memory graph still holds.
    """
    for item_id in item_ids:
        if owner_source_id:
            others = self._reassignment_candidates(item_id, owner_source_id)
            if others:
                self.reassign_item_source(item_id, others[0])
                self._adopt_reassigned_item(item_id, others[0])
                self.db.execute(
                    "DELETE FROM source_locations WHERE item_id = ? AND source_id = ?",
                    (item_id, owner_source_id),
                )
                continue
        self._delete_item_cascade(item_id)
    self._prune_orphan_entities()


def items_updated_at(self: KnowledgeStore, item_ids: list[str]) -> dict[str, str]:
    """``updated_at`` of each of *item_ids* still stored, in their order."""
    stamps: dict[str, str] = {}
    for item_id in item_ids:
        row = self.db.execute("SELECT updated_at FROM items WHERE id = ?", (item_id,)).fetchone()
        if row:
            stamps[item_id] = row["updated_at"]
    return stamps


def _old_group_holds_nothing_more(
    db, old_ids: list[str], new_ids: list[str], owner_source_id: str
) -> bool:
    """Whether the new group is the old group's chunks again and the old one adds nothing.

    True only when *owner_source_id* stores every item of both groups, no item of
    either was ever edited or archived, no old item holds any extraction (a
    summary or an entity mention), and the groups match chunk for chunk: the same
    number of chunks, each with the same ``chunk_index``, ``content``, ``tags``
    and ``content_hash``. The title is left out: the extraction a re-read exists
    for writes it.

    Everything else answers False and the old group is handed over, never
    destroyed: a new item that is gone, an old one another read already handed to
    another source, one the user edited before this read, and a group chunked
    differently, whose chunks need not hold all the old ones did even under one
    ``content_hash`` (the chunker strips the text between two chunks and drops
    what lies past its cap).
    """

    def chunks(item_ids: list[str], old: bool) -> list[tuple] | None:
        rows = []
        for item_id in item_ids:
            row = db.execute(
                "SELECT i.source_id, i.chunk_index, i.content, i.tags, i.content_hash, "
                "i.created_at <> i.updated_at AS edited, (COALESCE(i.summary, '') <> '' "
                "OR EXISTS (SELECT 1 FROM mentions m WHERE m.item_id = i.id)) AS extracted "
                "FROM items i WHERE i.id = ?",
                (item_id,),
            ).fetchone()
            if row is None or row["source_id"] != owner_source_id or not row["content_hash"]:
                return None
            if row["edited"] or (old and row["extracted"]):
                return None
            rows.append(tuple(row)[1:5])
        return sorted(rows, key=lambda chunk: chunk[0] or 0)

    old_chunks = chunks(old_ids, True)
    return bool(old_chunks) and old_chunks == chunks(new_ids, False)


def delete_group_unless_edited(
    self: KnowledgeStore,
    old_stamps: dict[str, str],
    new_item_ids: list[str],
    owner_source_id: str,
    in_txn: Callable[[list[str]], None] | None = None,
) -> tuple[list[str], bool]:
    """Replace a document's old group with *new_item_ids*, unless an old item was edited.

    *old_stamps* is :meth:`items_updated_at` of the old group, read before the new
    group was written. ``update_item`` is the only writer that moves ``updated_at``
    after insert, so a changed stamp is an edit or archive made in between: then the
    old group is kept and the new one leaves this source. A duplicate gate that
    attached another source to part of the new group claimed the whole document, so
    that source is given every new item and inherits them; an unclaimed new group is
    destroyed. When the new group is the old one's chunks again, unedited, and the
    old items hold nothing more (never edited, no extraction, still this source's),
    another source's claim on the old group moves to the new one and the old group
    is destroyed: handing it over would leave two copies of one text, and dedup
    keeps a copy by file time, not by which one was extracted.
    The re-read and the delete share one write lock, so no edit lands
    between them. *in_txn* receives that group inside the same transaction, so a
    caller's ownership write commits with the replace; it must not commit, and a
    raise rolls both back. Returns the group that now holds the document and whether
    it is the old one.
    """
    self.db.execute("BEGIN IMMEDIATE")
    try:
        current = self.items_updated_at(list(old_stamps))
        kept = any(stamp != old_stamps[item_id] for item_id, stamp in current.items())
        if kept:
            claimants = {
                other
                for item_id in new_item_ids
                for other in self._reassignment_candidates(item_id, owner_source_id)
            }
            for claimant in sorted(claimants):
                for item_id in new_item_ids:
                    self.add_source_location_in_txn(item_id, claimant)
            self.delete_items_batch_in_txn(new_item_ids, owner_source_id)
        elif _old_group_holds_nothing_more(self.db, list(current), new_item_ids, owner_source_id):
            claimants = {
                other
                for item_id in current
                for other in self._reassignment_candidates(item_id, owner_source_id)
            }
            for claimant in sorted(claimants):
                for item_id in new_item_ids:
                    self.add_source_location_in_txn(item_id, claimant)
            self.delete_items_batch_in_txn(list(old_stamps))
        else:
            self.delete_items_batch_in_txn(list(old_stamps), owner_source_id)
        group = list(current) if kept else list(new_item_ids)
        if in_txn is not None:
            in_txn(group)
        self.db.execute("COMMIT")
    except BaseException:
        self.db.execute("ROLLBACK")
        raise
    self.reload_graph()
    return group, kept


def delete_source_cascade(
    self: KnowledgeStore, source_id, *, only_if=None, prune: str = "all"
) -> bool:
    """Delete a source and all its items in a single transaction (batch SQL).

    No tombstone is written. Nothing re-creates a source behind the user, so
    recording the deletion would be a write nothing reads. The ``dismissed_auto_sources`` table
    is left in place unused rather than dropped, so no schema migration rides
    along with a feature removal.

    ``only_if``, when given, is called with the source row read under the write
    lock; the delete goes ahead only when it returns True. A caller that chose
    the row from an earlier read uses it so a row a person changed in between
    (confirmed, for one) is kept. Returns whether the row was deleted.

    ``prune`` picks which orphaned entities go with it. ``"all"`` prunes every
    entity in the library that nothing references. ``"own"`` prunes only the
    entities that this source's deleted items mentioned or related, once nothing
    else references them; an entity with no mention or relation that this source
    never touched (one a bundle import brought in, say) is kept.
    """
    if prune not in ("all", "own"):
        raise ValueError(f"prune must be 'all' or 'own', not {prune!r}")
    self.db.execute("BEGIN IMMEDIATE")
    try:
        if only_if is not None:
            row = self.db.execute(
                "SELECT id, source_type, properties, sync_status FROM sources WHERE id = ?",
                (source_id,),
            ).fetchone()
            if row is None or not only_if(row):
                self.db.execute("COMMIT")
                return False
        # A document reachable from another source SURVIVES this deletion. Its
        # ownership moves to one of those sources and only this source's location
        # row is dropped; the item, its text, embedding, FTS row and graph edges
        # are untouched. Only items this source solely holds are destroyed.
        owned = [
            r["id"]
            for r in self.db.execute(
                "SELECT id FROM items WHERE source_id = ?", (source_id,)
            ).fetchall()
        ]
        doomed: list[str] = []
        for item_id in owned:
            others = self._reassignment_candidates(item_id, source_id)
            if others:
                self.reassign_item_source(item_id, others[0])
                # Same obligation as the item-level path: a recipient must never
                # own an item its own row does not name. The revive loop below
                # only reaches rows that DEFERRED to this source, and a row can
                # hold a location without ever carrying a marker -- the pre-ingest
                # gate writes exactly that shape -- so adoption belongs here too.
                self._adopt_reassigned_item(item_id, others[0])
            else:
                doomed.append(item_id)

        # This source stops being a location of everything it held, whether the
        # item survived under a new owner or is about to be deleted.
        self.db.execute("DELETE FROM source_locations WHERE source_id = ?", (source_id,))

        touched: set[str] = set()
        for start in range(0, len(doomed), _DELETE_IN_CHUNK):
            chunk = doomed[start : start + _DELETE_IN_CHUNK]
            q = ",".join("?" for _ in chunk)
            if prune == "own":
                touched.update(_entities_referenced_by(self.db, chunk))
            # FTS is external-content, so the old column values must be handed to
            # the 'delete' command BEFORE the rows go -- and only for the rows going.
            for row in self.db.execute(
                f"SELECT rowid, title, content, tags FROM items WHERE id IN ({q})",  # noqa: S608
                chunk,
            ).fetchall():
                self._fts_unindex(row["rowid"], row["title"], row["content"], row["tags"])
            self.db.execute(
                f"DELETE FROM source_locations WHERE item_id IN ({q})", chunk
            )  # noqa: S608
            self.db.execute(f"DELETE FROM mentions WHERE item_id IN ({q})", chunk)  # noqa: S608
            self.db.execute(
                f"DELETE FROM entity_relations WHERE source_item_id IN ({q})", chunk
            )  # noqa: S608
            self.db.execute(f"DELETE FROM items WHERE id IN ({q})", chunk)  # noqa: S608

        # Documents that deferred to this source need their marker cleared, or the
        # collapse outlives its reason and they stay stranded. But HOW they are
        # revived depends on whether the surviving copy just became theirs: the
        # reassignment above may have moved it into the very source that deferred
        # to this one. Marking such a row 'pending' would re-ingest a document the
        # source already owns and leave it holding two copies.
        for table, healthy in _DOC_STATE_TABLES:
            deferred = self.db.execute(
                f"SELECT source_id, content_hash, rowid FROM {table} "  # noqa: S608
                "WHERE merged_into_source_id = ?",
                (source_id,),
            ).fetchall()
            for row in deferred:
                adopted: list[str] = []
                if row["content_hash"]:
                    adopted = [
                        r["id"]
                        for r in self.db.execute(
                            "SELECT id FROM items WHERE source_id = ? AND content_hash = ?",
                            (row["source_id"], row["content_hash"]),
                        ).fetchall()
                    ]
                if adopted:
                    # The document is present and owned here now: adopt the items
                    # rather than re-ingesting. Its own items, so no foreign group.
                    # The status must be this table's own healthy value -- see
                    # _DOC_STATE_TABLES for why they are not interchangeable.
                    self.db.execute(
                        f"UPDATE {table} SET merged_into_source_id = NULL, "  # noqa: S608
                        "status = ?, item_ids = ? WHERE rowid = ?",
                        (healthy, json.dumps(adopted), row["rowid"]),
                    )
                elif table == "folder_file_state":
                    # Scan-driven: clearing the marker to 'pending' makes the next
                    # walk re-ingest the file, which is the whole point of reviving.
                    self.db.execute(
                        "UPDATE folder_file_state SET merged_into_source_id = NULL, "
                        "status = 'pending' WHERE rowid = ?",
                        (row["rowid"],),
                    )
                else:
                    # Push-driven with no scanner to revive it, and the content is
                    # genuinely gone -- so the row keeps its 'deduped' status and
                    # only loses the marker. Promoting it to 'active' while it owns
                    # nothing would make find_document_by_hash refuse a re-add of
                    # content the Library does not actually hold.
                    self.db.execute(
                        f"UPDATE {table} SET merged_into_source_id = NULL "  # noqa: S608
                        "WHERE rowid = ?",
                        (row["rowid"],),
                    )
        self.db.execute("DELETE FROM ingestion_jobs WHERE source_id = ?", (source_id,))
        self.db.execute("DELETE FROM folder_file_state WHERE source_id = ?", (source_id,))
        self.db.execute("DELETE FROM folder_include_targets WHERE source_id = ?", (source_id,))
        self.db.execute("DELETE FROM artifact_item_state WHERE source_id = ?", (source_id,))
        self.db.execute("DELETE FROM agent_item_state WHERE source_id = ?", (source_id,))
        self.db.execute("DELETE FROM agent_ingest_intent WHERE source_id = ?", (source_id,))
        self.db.execute("DELETE FROM sources WHERE id = ?", (source_id,))
        if prune == "all":
            self._prune_orphan_entities()
        else:
            _prune_entities_if_orphaned(self.db, sorted(touched))
        self.db.execute("COMMIT")
    except Exception:
        self.db.execute("ROLLBACK")
        raise
    self.mark_graph_stale()
    return True


#: Ids per ``IN (...)`` when a statement binds its chunk three times, which
#: stays under SQLite's default limit of 999 variables.
_REFERENCE_CHUNK = 300


def _entities_referenced_by(db, item_ids: list[str]) -> set[str]:
    """Entity ids that *item_ids* mention or carry a relation for."""
    out: set[str] = set()
    for start in range(0, len(item_ids), _REFERENCE_CHUNK):
        chunk = item_ids[start : start + _REFERENCE_CHUNK]
        q = ",".join("?" for _ in chunk)
        for row in db.execute(
            f"SELECT entity_id FROM mentions WHERE item_id IN ({q}) "  # noqa: S608
            f"UNION SELECT source_id FROM entity_relations WHERE source_item_id IN ({q}) "
            f"UNION SELECT target_id FROM entity_relations WHERE source_item_id IN ({q})",
            (*chunk, *chunk, *chunk),
        ):
            out.add(row[0])
    return out


def _prune_entities_if_orphaned(db, entity_ids: list[str]) -> None:
    """Delete those of *entity_ids* that no mention or relation references.

    Takes no transaction of its own; the caller holds the write transaction.
    """
    for start in range(0, len(entity_ids), _DELETE_IN_CHUNK):
        chunk = entity_ids[start : start + _DELETE_IN_CHUNK]
        q = ",".join("?" for _ in chunk)
        db.execute(
            f"DELETE FROM entities WHERE id IN ({q}) "  # noqa: S608
            "AND id NOT IN (SELECT entity_id FROM mentions) "
            "AND id NOT IN (SELECT source_id FROM entity_relations) "
            "AND id NOT IN (SELECT target_id FROM entity_relations)",
            chunk,
        )
