"""Which stored documents hold only their first part, and up to which line.

The chunker keeps at most ``MAX_CHUNKS_PER_FILE`` x ``MAX_MERGE_WIDTH`` pieces of a
document. Each stored chunk of a document cut there carries ``items.indexed_lines``
(whole lines kept) and ``items.document_lines`` (the document's last line of text);
both are NULL on every other chunk. The mark lives on the chunks, so a replace or a
delete takes it along, and a duplicate collapse leaves the surviving copy its own.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .store import _OWNERSHIP_HASH_COL

if TYPE_CHECKING:
    from .store import KnowledgeStore


def mark_partial(store: KnowledgeStore, item_id: str, partial: tuple[int, int] | None) -> None:
    """Write the chunker's ``partial`` onto a chunk just stored; None writes nothing.

    ``updated_at`` stays as it was: the edit guard reads a moved one as a user's edit.
    """
    if partial is None:
        return
    store.db.execute(
        "UPDATE items SET indexed_lines = ?, document_lines = ? WHERE id = ?", (*partial, item_id)
    )
    store.db.commit()


def partial_lines(
    store: KnowledgeStore, content_hash: str | None, source_id: str
) -> dict[str, int]:
    """``indexed_lines`` and ``document_lines`` of a cut document, else ``{}``.

    Read only from a copy *source_id* holds, its own or one it was attached to:
    another reader's copy may be cut elsewhere, and is not this caller's to know of.
    Blocking.
    """
    row = store.db.execute(
        "SELECT indexed_lines, document_lines FROM items i WHERE content_hash = ? "
        "AND document_lines IS NOT NULL AND EXISTS (SELECT 1 FROM source_locations sl "
        "WHERE sl.item_id = i.id AND sl.source_id = ?) LIMIT 1",
        (content_hash, source_id),
    ).fetchone()
    return dict(row) if row else {}


def partial_documents(store: KnowledgeStore, source_id: str) -> dict[str, dict[str, int]]:
    """The cut documents a source holds: content hash to its line figures.

    A source holds a document through ``source_locations``, so one whose copy was
    collapsed into another source's is listed too. Blocking.
    """
    # CROSS JOIN keeps the marked items, a partial index, as the outer loop.
    rows = store.db.execute(
        "SELECT DISTINCT i.content_hash, i.indexed_lines, i.document_lines "
        "FROM items i CROSS JOIN source_locations sl ON sl.item_id = i.id "
        "WHERE i.document_lines IS NOT NULL AND sl.source_id = ?",
        (source_id,),
    )
    return {r[0]: {"indexed_lines": r[1], "document_lines": r[2]} for r in rows}


#: State rows of the outer query's source that name the outer query's text.
_COPIES = " + ".join(
    f"(SELECT COUNT(*) FROM {table} WHERE source_id = h.source_id AND {column} = h.hash)"
    for table, column in _OWNERSHIP_HASH_COL.items()
)


def partial_sources(store: KnowledgeStore) -> dict[str, dict[str, int]]:
    """Per source id, how many cut documents it holds (``documents``).

    Two files of the same text are two documents. The line figures are added only
    for a source holding one document in all: beside a folder's name they would read
    as the folder's own. One statement, so a file removed meanwhile cannot split the
    answer. Blocking.
    """
    held: dict[str, list] = {}
    for row in store.db.execute(
        "SELECT h.*, CASE WHEN document_lines IS NULL THEN 0 "  # noqa: S608
        f"ELSE MAX(1, {_COPIES}) END AS copies FROM ("
        "SELECT sl.source_id, i.content_hash AS hash, MAX(i.indexed_lines) AS indexed_lines, "
        "MAX(i.document_lines) AS document_lines "
        "FROM source_locations sl JOIN items i ON i.id = sl.item_id WHERE sl.source_id IN ("
        "SELECT cut.source_id FROM items c CROSS JOIN source_locations cut "
        "ON cut.item_id = c.id WHERE c.document_lines IS NOT NULL) "
        "GROUP BY sl.source_id, i.content_hash) h"
    ):
        held.setdefault(row["source_id"], []).append(row)
    out: dict[str, dict[str, int]] = {}
    for source_id, rows in held.items():
        out[source_id] = {"documents": sum(r["copies"] for r in rows)}
        if len(rows) == 1 and rows[0]["copies"] == 1:
            out[source_id].update({k: rows[0][k] for k in ("indexed_lines", "document_lines")})
    return out
