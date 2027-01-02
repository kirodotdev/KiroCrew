"""Which knowledge sources a reader may see: Global ones, and one bot's own.

Every source has an audience, stored in ``sources.audience``: NULL (or empty)
means Global, the library every bot reads, which is what every source made
before this column was. A bot's member id means that source is for that bot
alone. The gateway indexes every source into the one store; this module answers,
at query time, which items a given reader may get back.

This module is the ONE place the rule lives. Every read of the library that a
bot or an app can reach takes a :class:`Scope` and asks this module what the
scope leaves out: items (:func:`hidden_item_sql`), entities and their own text
(:func:`visible_entities`, :func:`readable_entity`), relations
(:func:`readable_relation_rows`, :func:`readable_edges`), the source a row cites
(:func:`cite_readable_holders`), an export (:func:`scoped_bundle`), whom a
collapse would publish to (:func:`holder_audiences`) and whether an ingest may
share another source's copy (:func:`may_share_holder`). A caller never carries a
list of hidden source ids of its own: the hidden sources are a subquery of the
very statement that reads, so a source made for one bot a moment ago is hidden
from every other reader by the next statement, and a library with no bot's
source yet still filters.

An item is HIDDEN from a reader when every source that holds it is a source the
reader may not read. "Holds" is the store's own membership rule: ownership
(``items.source_id``) or a location (``source_locations``), so a document the
dedup sweep collapsed into another bot's copy stays visible to both bots it was
given to, and a document that is also in a Global source stays visible to all.
An item with no holder at all is Global, as it always was.

The reader comes from the caller's own identity (see
``dashboard.handlers.knowledge_access.knowledge_reader``), never from an argument
the agent passes.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from kiro_crew._sqlite_compat import sqlite3

#: The word a person and an agent read for the audience every bot shares. The
#: Memory page names its shared store the same way.
GLOBAL_LABEL = "Global"


@dataclass(frozen=True)
class KnowledgeReader:
    """Who is reading: the owner (everything), or Global plus one bot's own.

    ``member_id`` None with ``owner`` False reads Global only: an app, a chat
    that is not a bot's, or a caller whose identity could not be proven.
    """

    owner: bool = False
    member_id: str | None = None


OWNER = KnowledgeReader(owner=True)
GLOBAL_ONLY = KnowledgeReader()


def bot_member_id(value: object) -> str | None:
    """*value* as a bot's member id: a non-empty ``str``, else None (no bot).

    The store's column holds strings, so a number or a list from a hand-edited
    config would never match a row; it reads as no bot instead.
    """
    return value if isinstance(value, str) and value else None


def for_member(member_id: str | None) -> KnowledgeReader:
    """The reader for one bot, or Global only when there is no bot."""
    member_id = bot_member_id(member_id)
    return KnowledgeReader(member_id=member_id) if member_id else GLOBAL_ONLY


#: The Auto-added rows' scheme (``agent_source.AGENT_SOURCE_URI``).
_AGENT_URI = "agent://"

#: Scheme of an uploaded document's row.
UPLOAD_URI = "upload://"

#: The two address spaces that belong to one bot: its Auto-added row
#: (``agent://bot/<member>``) and its uploads (``upload://bot/<member>/<name>``).
_BOT_URI_PREFIXES = (f"{_AGENT_URI}bot/", f"{UPLOAD_URI}bot/")

#: Where a Global upload goes when its name would land in a bot's space.
_GLOBAL_UPLOAD_ESCAPE = f"{UPLOAD_URI}global/"


def upload_uri(filename: str, member_id: str | None) -> str:
    """The row uri of an upload for one bot, or for Global.

    The one place these are made. A bot's upload lives under its own space; a
    Global one never does, whatever its name: a name that would start with
    ``bot/`` (or with the escape itself) goes under ``upload://global/``, so a
    Global row can never sit at a bot's own address.
    """
    if member_id:
        return f"{UPLOAD_URI}bot/{member_id}/{filename}"
    if filename.startswith(("bot/", "global/")):
        return f"{_GLOBAL_UPLOAD_ESCAPE}{filename}"
    return f"{UPLOAD_URI}{filename}"


def reserved_audience(uri: str) -> tuple[bool, str | None]:
    """``(True, owner)`` for an address only *owner* may hold, else ``(False, None)``.

    The Global Auto-added row (``agent://``) is Global's; ``agent://bot/<m>``
    and ``upload://bot/<m>/…`` are bot *m*'s (an empty *m* is nobody's).
    """
    if uri == _AGENT_URI:
        return True, None
    for prefix in _BOT_URI_PREFIXES:
        if uri.startswith(prefix):
            return True, uri[len(prefix) :].split("/", 1)[0]
    return False, None


def outside_reserved_space(uri: str, audience: str | None) -> str:
    """*uri* when *audience* may hold it, else an address of that audience's own.

    A row restored at another reader's reserved address keeps its documents and
    its audience under an upload address made the way an upload's is, so it
    never sits where that reader's next add looks.
    """
    reserved, owner = reserved_audience(uri)
    if not reserved or (owner or None) == (audience or None) and owner != "":
        return uri
    name = uri[len(UPLOAD_URI) :] if uri.startswith(UPLOAD_URI) else uri.replace("://", "/", 1)
    return upload_uri(name, audience)


def normalize_audience(value: object) -> str | None:
    """The stored form of an audience: None for Global, else the member id."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def may_read_source(reader: KnowledgeReader, audience: object) -> bool:
    """Whether *reader* may read a source whose ``sources.audience`` is *audience*."""
    stored = normalize_audience(audience)
    return reader.owner or stored is None or stored == reader.member_id


@dataclass(frozen=True)
class Scope:
    """What one read leaves out: the caller's boundary, and the owner page's picker.

    ``reader`` is the boundary: a bot reads Global plus its own, an app Global
    only, the owner everything. ``view`` is the owner page's audience picker,
    a view and not a boundary: unset shows every source, ``(True, None)`` the
    Global ones, ``(True, member_id)`` one bot's own and nothing else.

    A scope is false when it leaves nothing out, which only the owner's
    unfiltered page is. Every other scope filters, even on a library where no
    source is for one bot yet.
    """

    reader: KnowledgeReader = OWNER
    view: tuple[bool, str | None] | None = None

    def __bool__(self) -> bool:
        return not self.reader.owner or self.view is not None

    @property
    def boundary(self) -> bool:
        """Whether the caller may not read everything (a bot or an app)."""
        return not self.reader.owner

    def with_view(self, member_id: str | None) -> Scope:
        """This scope narrowed to the page's picker: Global (None) or one bot."""
        return Scope(reader=self.reader, view=(True, member_id))

    def sources_sql(self) -> tuple[str, list[Any]]:
        """A ``SELECT id FROM sources`` of the sources this scope leaves out."""
        preds: list[str] = []
        params: list[Any] = []
        if not self.reader.owner:
            preds.append("(audience IS NOT NULL AND audience != '' AND audience IS NOT ?)")
            params.append(self.reader.member_id)
        if self.view is not None:
            preds.append("(COALESCE(audience, '') IS NOT ?)")
            params.append(self.view[1] or "")
        if not preds:
            return "SELECT id FROM sources WHERE 0", []
        # SQLite resolves the first column named audience: the stored value on
        # current schemas, or NULL (Global) on a read-only pre-migration library.
        sources = "(SELECT sources.*, NULL AS audience FROM sources)"
        return f"SELECT id FROM {sources} WHERE " + " OR ".join(preds), params

    def source_ids(self, db: sqlite3.Connection) -> frozenset[str]:
        """The ids of the sources this scope leaves out, read now."""
        if not self:
            return frozenset()
        sql, params = self.sources_sql()
        try:
            return frozenset(row[0] for row in db.execute(sql, params).fetchall())
        except sqlite3.OperationalError as exc:
            # A library before the audience column (opened read-only, so not
            # migrated) has no source for one bot: nothing is hidden.
            if "no such column" in str(exc):
                return frozenset()
            raise

    def hides_source(self, db: sqlite3.Connection, source_id: str | None) -> bool:
        """Whether *source_id* names a source this scope leaves out."""
        if not self or not source_id:
            return False
        sql, params = self.sources_sql()
        return (
            db.execute(
                f"SELECT 1 FROM ({sql}) WHERE id = ?", [*params, source_id]
            ).fetchone()  # noqa: S608
            is not None
        )


#: The owner's page with no picker: nothing left out.
EVERYTHING = Scope()


def scope_for(reader: KnowledgeReader) -> Scope:
    """The boundary scope of *reader*, with no page picker."""
    return Scope(reader=reader)


def source_audiences(db: sqlite3.Connection) -> dict[str, str | None]:
    """Every source id and its audience (None for Global); empty before migration."""
    try:
        rows = db.execute("SELECT id, audience FROM sources").fetchall()
    except sqlite3.OperationalError as exc:
        if "no such column" in str(exc):
            return {}
        raise
    return {row[0]: normalize_audience(row[1]) for row in rows}


def any_bot_source(db: sqlite3.Connection) -> bool:
    """Whether any source is for one bot; False before migration."""
    try:
        return (
            db.execute(
                "SELECT 1 FROM sources WHERE audience IS NOT NULL AND audience != '' LIMIT 1"
            ).fetchone()
            is not None
        )
    except sqlite3.OperationalError as exc:
        if "no such column" in str(exc):
            return False
        raise


def hidden_item_sql(alias: str, scope: Scope) -> tuple[str, list[Any]]:
    """A SQL condition true for an item of *alias* that every holder hides.

    *alias* names the ``items`` row in the caller's query (a fixed identifier,
    never input). The hidden sources are a subquery of the same statement.
    Returns ``("0", [])`` for a scope that leaves nothing out.
    """
    if not scope:
        return "0", []
    sub, sub_params = scope.sources_sql()
    # An owner that is no source at all (NULL, or a row since deleted) counts as
    # no owner: the item is then hidden when its only holders are hidden. The
    # IS NOT NULL keeps a NULL owner's ``IN`` from making the whole condition
    # NULL, which ``NOT`` would read as hidden. An item with no holder at all is
    # Global, so the picker's one-bot view, which hides Global, hides it too.
    bot_view = scope.view is not None and bool(scope.view[1])
    holderless = (
        ""
        if bot_view
        else f" AND EXISTS (SELECT 1 FROM source_locations hl WHERE hl.item_id = {alias}.id)"
    )
    sql = (
        f"((({alias}.source_id IS NOT NULL AND {alias}.source_id IN ({sub})) OR (({alias}.source_id IS NULL OR NOT EXISTS ("
        f"SELECT 1 FROM sources os WHERE os.id = {alias}.source_id)){holderless})) "
        f"AND NOT EXISTS (SELECT 1 FROM source_locations vl "
        f"WHERE vl.item_id = {alias}.id AND vl.source_id NOT IN ({sub})))"
    )
    return sql, [*sub_params, *sub_params]


def hidden_item_ids(db: sqlite3.Connection, scope: Scope) -> frozenset[str]:
    """Every item id that *scope* hides, by the rule in the module docstring."""
    if not scope:
        return frozenset()
    cond, params = hidden_item_sql("i", scope)
    rows = db.execute(f"SELECT i.id FROM items i WHERE {cond}", params).fetchall()  # noqa: S608
    return frozenset(row[0] for row in rows)


def readable_totals(db: sqlite3.Connection, scope: Scope) -> dict[str, int]:
    """Active items and documents *scope* may read, and how many no registered source owns.

    Counted by holder, the rule :func:`hidden_item_sql` states: an item a
    hidden source owns but a readable source also holds is counted. A
    document is ``(source_id, content_hash)``, as ``aggregate_stats`` counts it.
    """
    cond, params = hidden_item_sql("i", scope)
    unowned = (
        "(i.source_id IS NULL OR NOT EXISTS (SELECT 1 FROM sources s WHERE s.id = i.source_id))"
    )
    doc = (
        "CASE WHEN i.content_hash IS NOT NULL AND i.content_hash != '' "
        "THEN COALESCE(i.source_id, '') || char(31) || i.content_hash END"
    )
    row = db.execute(
        f"SELECT COUNT(*), COUNT(DISTINCT {doc}), "  # noqa: S608 -- fixed SQL text
        f"COALESCE(SUM(CASE WHEN {unowned} THEN 1 ELSE 0 END), 0), "
        f"COUNT(DISTINCT CASE WHEN {unowned} THEN {doc} END) "
        f"FROM items i WHERE i.status = 'active' AND NOT {cond}",
        params,
    ).fetchone()
    return {
        "items": int(row[0]),
        "documents": int(row[1]),
        "unowned_items": int(row[2]),
        "unowned_documents": int(row[3]),
    }


def item_is_hidden(db: sqlite3.Connection, item_id: str, scope: Scope) -> bool:
    """Whether *item_id* exists and every holder of it is one *scope* leaves out."""
    if not scope or not db.execute("SELECT 1 FROM items WHERE id = ?", (item_id,)).fetchone():
        return False
    return item_id not in visible_ids_among(db, [item_id], scope)


def visible_ids_among(db: sqlite3.Connection, item_ids: list[str], scope: Scope) -> set[str]:
    """The ids of *item_ids* that *scope* leaves visible (absent ids drop out)."""
    if not item_ids:
        return set()
    cond, params = hidden_item_sql("i", scope)
    visible: set[str] = set()
    for start in range(0, len(item_ids), _ID_CHUNK):
        chunk = item_ids[start : start + _ID_CHUNK]
        marks = ",".join("?" * len(chunk))
        visible.update(
            row[0]
            for row in db.execute(
                f"SELECT i.id FROM items i WHERE i.id IN ({marks}) AND NOT {cond}",  # noqa: S608
                [*chunk, *params],
            ).fetchall()
        )
    return visible


def readable_holders(
    db: sqlite3.Connection, item_ids: list[str], scope: Scope
) -> dict[str, str | None]:
    """For each of *item_ids* owned by a hidden source: the first readable holder.

    A row stays visible because some readable source holds it (a location), but
    its owner may be a source for another bot. Citing that owner would name the
    other bot's source, so the row cites this holder instead (None when there is
    none). Items whose owner is readable are not in the result.
    """
    if not scope or not item_ids:
        return {}
    sub, sub_params = scope.sources_sql()
    out: dict[str, str | None] = {}
    for start in range(0, len(item_ids), _ID_CHUNK):
        chunk = item_ids[start : start + _ID_CHUNK]
        marks = ",".join("?" * len(chunk))
        rows = db.execute(
            f"SELECT i.id, (SELECT sl.source_id FROM source_locations sl "  # noqa: S608
            f"WHERE sl.item_id = i.id AND sl.source_id NOT IN ({sub}) ORDER BY sl.id LIMIT 1) "
            f"FROM items i WHERE i.id IN ({marks}) AND i.source_id IN ({sub})",
            [*sub_params, *chunk, *sub_params],
        ).fetchall()
        out.update({row[0]: row[1] for row in rows})
    return out


def _has_text_writers(db: sqlite3.Connection) -> bool:
    """Whether the library records entity text writers (a read-only old one may not)."""
    return (
        db.execute(
            "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'entity_text_writers'"
        ).fetchone()
        is not None
    )


#: The writer audience recorded when a document's holder cannot be read: no
#: bounded reader matches it, so such text reads as hidden to every bot and app.
UNKNOWN_WRITER = "\x00unknown"


def text_writer_audiences(db: sqlite3.Connection, item_id: str) -> set[str]:
    """The audiences to record for document *item_id* as a writer of entity text.

    ``''`` (Global) only for a stored item with a Global holder, or with no
    holder at all. A missing item, or a holder whose source row is gone, is
    :data:`UNKNOWN_WRITER`: nothing records the item's audience, so its
    text stays hidden from bounded readers.
    """
    row = db.execute("SELECT source_id FROM items WHERE id = ?", (item_id,)).fetchone()
    if row is None:
        return {UNKNOWN_WRITER}
    holders = [row[0]] if row[0] else []
    holders += [
        r[0]
        for r in db.execute(
            "SELECT source_id FROM source_locations WHERE item_id = ?", (item_id,)
        ).fetchall()
    ]
    writers: set[str] = set()
    for source_id in holders:
        source = db.execute("SELECT audience FROM sources WHERE id = ?", (source_id,)).fetchone()
        writers.add(UNKNOWN_WRITER if source is None else normalize_audience(source[0]) or "")
    return {""} if not holders or "" in writers else writers


def entity_text_sql(db: sqlite3.Connection, scope: Scope) -> tuple[str, list[Any]]:
    """Whether *scope* may read every audience that wrote entity ``e``'s own text.

    The one rule for an entity's description and aliases, beside "no hidden
    document mentions it": an entity row is shared, and the document that wrote
    its text may be another bot's, still stored or since deleted. Entities with
    no recorded writer (written before this table) pass. The owner reads
    everything.
    """
    if not scope.boundary or not _has_text_writers(db):
        return "1", []
    return (
        "NOT EXISTS (SELECT 1 FROM entity_text_writers w "
        "WHERE w.entity_id = e.id AND w.audience NOT IN ('', ?))",
        [scope.reader.member_id or ""],
    )


def visible_entities(db: sqlite3.Connection, scope: Scope) -> dict[str, bool]:
    """Entities *scope* may see, each with whether its own text is readable too.

    An entity is a name read out of a document, so one known only from hidden
    documents is hidden with them. An entity row is shared: a hidden document
    may have written its description and aliases first. So when any hidden
    document mentions the entity, or *scope* may not read every document that
    wrote its text (:func:`entity_text_sql`), only its name and type are
    readable (False).
    """
    cond, params = hidden_item_sql("i", scope)
    text, text_params = entity_text_sql(db, scope)
    rows = db.execute(
        f"SELECT m.entity_id, MAX(NOT {cond}), MAX({cond}), "  # noqa: S608
        f"(SELECT {text} FROM entities e WHERE e.id = m.entity_id) FROM mentions m "
        "JOIN items i ON i.id = m.item_id GROUP BY m.entity_id",
        [*params, *params, *text_params],
    ).fetchall()
    return {row[0]: not row[2] and bool(row[3]) for row in rows if row[1]}


def visible_entity_ids(db: sqlite3.Connection, scope: Scope) -> set[str]:
    """The ids of :func:`visible_entities`."""
    return set(visible_entities(db, scope))


def readable_entity(entity: dict, clean: bool, scope: Scope) -> dict:
    """*entity* as *scope* may read it: without its own text unless *clean*."""
    if clean or not scope.boundary:
        return entity
    out = dict(entity)
    if "description" in out:
        out["description"] = None
    if "aliases" in out:
        out["aliases"] = [] if isinstance(out["aliases"], list) else "[]"
    return out


def readable_relation_rows(
    db: sqlite3.Connection, scope: Scope, entity_ids: set[str] | None = None
) -> list[dict]:
    """The relation rows *scope* may read, oldest first.

    Both ends must be readable entities, and the relation must have been read
    out of a readable document (or out of none, as an imported or legacy row).
    """
    if entity_ids is None:
        entity_ids = visible_entity_ids(db, scope) if scope else None
    rows = [
        dict(r)
        for r in db.execute(
            "SELECT id, source_id, target_id, relation_type, weight, source_item_id "
            "FROM entity_relations ORDER BY rowid"
        ).fetchall()
    ]
    if not scope:
        return rows
    assert entity_ids is not None
    candidates = [r for r in rows if r["source_id"] in entity_ids and r["target_id"] in entity_ids]
    readable = visible_ids_among(
        db, sorted({r["source_item_id"] for r in candidates if r["source_item_id"]}), scope
    )
    return [r for r in candidates if not r["source_item_id"] or r["source_item_id"] in readable]


def readable_edges(
    db: sqlite3.Connection, scope: Scope, node_ids: set[str], entity_ids: set[str] | None = None
) -> list[dict]:
    """The graph edges among *node_ids* built from readable relation rows only.

    The store's graph keeps one edge per (source, target), the last relation
    written. That edge may be another bot's relation, so a scoped graph is built
    here from the rows *scope* may read, the last readable one per pair.
    """
    edges: dict[tuple[str, str], dict] = {}
    for r in readable_relation_rows(db, scope, entity_ids):
        if r["source_id"] in node_ids and r["target_id"] in node_ids:
            edges[(r["source_id"], r["target_id"])] = {
                "source": r["source_id"],
                "target": r["target_id"],
                "type": r["relation_type"],
                "weight": r["weight"],
            }
    return list(edges.values())


def readable_adjacency(
    db: sqlite3.Connection, scope: Scope, entity_ids: set[str] | None = None
) -> dict[str, set[str]]:
    """Each entity's neighbours over the relation rows *scope* may read, both ways.

    The store's graph also holds relations read out of hidden documents, so a
    scoped walk or degree is taken from this instead of from that graph.
    """
    adjacency: dict[str, set[str]] = {}
    for r in readable_relation_rows(db, scope, entity_ids):
        adjacency.setdefault(r["source_id"], set()).add(r["target_id"])
        adjacency.setdefault(r["target_id"], set()).add(r["source_id"])
    return adjacency


def entity_mention_sql(scope: Scope, *, alias: bool = False) -> tuple[str, list[Any]]:
    """Whether entity ``e`` has a readable mention and, for an alias, no hidden mention."""
    hidden, params = hidden_item_sql("i", scope)
    mention = "SELECT 1 FROM mentions m JOIN items i ON i.id = m.item_id WHERE m.entity_id = e.id"
    visible = f"EXISTS ({mention} AND NOT {hidden})"
    if alias:
        return f"{visible} AND NOT EXISTS ({mention} AND {hidden})", [*params, *params]
    return visible, params


def visible_among_entities(
    db: sqlite3.Connection, entity_ids: Iterable[str], scope: Scope
) -> set[str]:
    """The ids of *entity_ids* some document *scope* may read mentions.

    Through the ``mentions(entity_id, item_id)`` index, so it reads only the
    mentions of the ids asked about, not the whole table.
    """
    ids = sorted(set(entity_ids))
    if not scope:
        return set(ids)
    cond, params = entity_mention_sql(scope)
    seen: set[str] = set()
    for start in range(0, len(ids), _ID_CHUNK):
        chunk = ids[start : start + _ID_CHUNK]
        marks = ",".join("?" * len(chunk))
        seen.update(
            row[0]
            for row in db.execute(
                f"SELECT e.id FROM entities e WHERE e.id IN ({marks}) AND {cond}",  # noqa: S608
                [*chunk, *params],
            ).fetchall()
        )
    return seen


def readable_walk(
    db: sqlite3.Connection, scope: Scope, start: Iterable[str], depth: int
) -> set[str]:
    """Every readable entity within *depth* readable relations of *start*, *start* included.

    The indexed walk ``get_neighbors`` does, one hop at a time through the
    ``source_id`` and ``target_id`` indexes, keeping a relation only when
    :func:`readable_relation_rows` would: both ends readable, and read out of a
    readable document or none. *start* ids that are not readable drop out.
    """
    visited: set[str] = set()
    frontier = visible_among_entities(db, start, scope)
    for _ in range(depth):
        if not frontier:
            break
        ids = sorted(frontier)
        rows: list[tuple[str, str, str | None]] = []
        for begin in range(0, len(ids), _ID_CHUNK):
            chunk = ids[begin : begin + _ID_CHUNK]
            marks = ",".join("?" * len(chunk))
            rows.extend(
                db.execute(
                    f"SELECT source_id, target_id, source_item_id FROM entity_relations "  # noqa: S608
                    f"WHERE source_id IN ({marks}) UNION ALL "
                    f"SELECT source_id, target_id, source_item_id FROM entity_relations "
                    f"WHERE target_id IN ({marks})",
                    [*chunk, *chunk],
                ).fetchall()
            )
        readable_items = visible_ids_among(db, sorted({r[2] for r in rows if r[2]}), scope)
        reached = {
            (r[1] if r[0] in frontier else r[0]) for r in rows if not r[2] or r[2] in readable_items
        }
        visited |= frontier
        frontier = visible_among_entities(db, reached - visited, scope)
    return visited | frontier


def scoped_bundle(
    db: sqlite3.Connection, bundle: dict, scope: Scope, state_tables: Iterable[str] = ()
) -> dict:
    """*bundle* (an export) as *scope* may read it; *state_tables* are keyed by source.

    Items every holder of which is hidden go, with their mentions, locations,
    relations and state rows; the hidden sources go; a kept item a hidden source
    owns is re-owned by a readable holder the bundle carries, so the bundle
    still imports; an entity stays only when a carried mention names it, and
    keeps its own text, with its writer audiences, only when *scope* may read it.
    """
    if not scope:
        return bundle
    hidden = scope.source_ids(db)
    item_ids = [i["id"] for i in bundle.get("items", []) if isinstance(i.get("id"), str)]
    keep = visible_ids_among(db, item_ids, scope)
    holders = readable_holders(db, sorted(keep), scope)
    out = dict(bundle)
    out["sources"] = [s for s in bundle.get("sources", []) if s.get("id") not in hidden]
    carried = {s.get("id") for s in out["sources"]}
    items = []
    for item in bundle.get("items", []):
        if item.get("id") not in keep:
            continue
        if item.get("source_id") in hidden:
            holder = holders.get(item["id"])
            item = {**item, "source_id": holder if holder in carried else None}
        items.append(item)
    out["items"] = items
    out["mentions"] = [m for m in bundle.get("mentions", []) if m.get("item_id") in keep]
    out["source_locations"] = [
        loc
        for loc in bundle.get("source_locations", [])
        if loc.get("item_id") in keep and loc.get("source_id") not in hidden
    ]
    named = {m.get("entity_id") for m in out["mentions"]}
    clean = visible_entities(db, scope)
    out["entities"] = [
        readable_entity(e, clean.get(e.get("id"), False), scope)
        for e in bundle.get("entities", [])
        if e.get("id") in named
    ]
    if "entity_text_writers" in bundle:
        # Writer audiences only of entities whose text this export keeps: they
        # are what any later restore reads that text by.
        kept_text = {
            e.get("id") for e in out["entities"] if clean.get(e.get("id")) or not scope.boundary
        }
        out["entity_text_writers"] = [
            w for w in bundle["entity_text_writers"] if w.get("entity_id") in kept_text
        ]
    out["relations"] = [
        r
        for r in bundle.get("relations", [])
        if r.get("source_id") in named
        and r.get("target_id") in named
        and (r.get("source_item_id") is None or r.get("source_item_id") in keep)
    ]
    for table in state_tables:
        if table in bundle:
            out[table] = [r for r in bundle[table] if r.get("source_id") not in hidden]
    return out


def holder_audiences(db: sqlite3.Connection, item_ids: list[str]) -> frozenset[str | None]:
    """The audiences of every source that holds any of *item_ids* (None is Global).

    A dedup collapse hands the winner to every holder of the loser, owner and
    locations alike, so two documents may collapse only when this set is the
    same for both: otherwise the collapse would widen who reads the winner.
    """
    audiences: set[str | None] = set()
    for start in range(0, len(item_ids), _ID_CHUNK):
        chunk = item_ids[start : start + _ID_CHUNK]
        marks = ",".join("?" * len(chunk))
        try:
            rows = db.execute(
                "SELECT s.audience FROM sources s WHERE s.id IN ("  # noqa: S608
                f"SELECT source_id FROM items WHERE id IN ({marks}) "
                f"UNION SELECT source_id FROM source_locations WHERE item_id IN ({marks}))",
                [*chunk, *chunk],
            ).fetchall()
        except sqlite3.OperationalError as exc:
            if "no such column" in str(exc):
                return frozenset()
            raise
        audiences.update(normalize_audience(row[0]) for row in rows)
    return frozenset(audiences)


def may_share_holder(db: sqlite3.Connection, item_ids: list[str], source_id: str | None) -> bool:
    """Whether *source_id* may become one more holder of *item_ids*.

    Only when every holder they have now is for the same audience as
    *source_id*: a holder from another audience would make the items, and what
    their owner wrote on them (title, summary, tags), readable to readers of
    *source_id* that may not read that owner. A duplicate from another audience
    keeps a holder row of its own instead.
    """
    if not item_ids:
        return True
    try:
        row = db.execute("SELECT audience FROM sources WHERE id = ?", (source_id,)).fetchone()
    except sqlite3.OperationalError as exc:
        if "no such column" in str(exc):
            return True
        raise
    own = normalize_audience(row[0]) if row is not None else None
    return holder_audiences(db, item_ids) <= {own}


def document_readers(db: sqlite3.Connection, item_id: str) -> list[Scope]:
    """The narrowest readers of one document: Global only, or each bot that holds it.

    A document any Global source holds, or none does, is read by every reader,
    so Global only stands for them all; a bot's own document by that bot.
    """
    audiences = holder_audiences(db, [item_id])
    if not audiences or None in audiences:
        return [scope_for(GLOBAL_ONLY)]
    return [scope_for(for_member(a)) for a in sorted(a for a in audiences if a)]


def entity_readable_by_all(
    db: sqlite3.Connection, entity_id: str, scopes: list[Scope], *, text: bool = False
) -> bool:
    """Whether every one of *scopes* already reads entity *entity_id* through a document.

    With *text*, each must read the entity's own text (its aliases) too.

    A document's mention may join an entity by one of its aliases only then: the
    join would show every reader of the document that entity's name, which a
    document for another audience gave it.
    """
    if db.execute("SELECT 1 FROM mentions WHERE entity_id = ?", (entity_id,)).fetchone() is None:
        # No document names it yet: only a writer outside Global keeps it apart.
        return not _has_text_writers(db) or (
            db.execute(
                "SELECT 1 FROM entity_text_writers WHERE entity_id = ? AND audience != ''",
                (entity_id,),
            ).fetchone()
            is None
        )
    if not text:
        return all(entity_id in visible_among_entities(db, [entity_id], s) for s in scopes)
    for scope in scopes:
        mention, params = entity_mention_sql(scope, alias=True)
        own_text, text_params = entity_text_sql(db, scope)
        row = db.execute(
            f"SELECT 1 FROM entities e WHERE e.id = ? AND {mention} AND {own_text}",  # noqa: S608
            [entity_id, *params, *text_params],
        ).fetchone()
        if row is None:
            return False
    return True


def mention_readers(db: sqlite3.Connection, entity_id: str) -> list[Scope]:
    """The narrowest readers of every document that mentions *entity_id*."""
    audiences: set[str | None] = set()
    for (item_id,) in db.execute("SELECT item_id FROM mentions WHERE entity_id = ?", (entity_id,)):
        holders = holder_audiences(db, [item_id])
        audiences.update({None} if not holders or None in holders else holders)
    if None in audiences:
        return [scope_for(GLOBAL_ONLY)]
    return [scope_for(for_member(a)) for a in sorted(a for a in audiences if a)]


def cite_readable_holders(
    db: sqlite3.Connection, rows: list[dict], scope: Scope, key: str = "source_id"
) -> None:
    """Point each of *rows* whose owner *scope* hides at a readable holder, or at nothing.

    The one step every reader that returns item rows takes: a row stays visible
    because some readable source holds it, but its owner may be a source for
    another bot, whose id and file path are not this reader's to see. ``key``
    names the row's owner field; the row's ``_file_path`` goes with the owner.
    """
    holders = readable_holders(db, [r["id"] for r in rows if r.get("id")], scope)
    for row in rows:
        if row.get("id") in holders:
            row[key] = holders[row["id"]]
            row.pop("_file_path", None)


def scoped_item_rows(
    db: sqlite3.Connection, rows: list[dict], scope: Scope, key: str = "source_id"
) -> list[dict]:
    """*rows* (item rows) that *scope* may see, each citing a readable owner.

    :func:`visible_ids_among`, then :func:`cite_readable_holders`. Rows of the
    owner's unfiltered page come back unchanged.
    """
    if not scope:
        return rows
    visible = visible_ids_among(db, [r["id"] for r in rows if r.get("id")], scope)
    kept = [r for r in rows if r.get("id") in visible]
    cite_readable_holders(db, kept, scope, key)
    return kept


#: Ids per ``IN (...)``; each statement also binds the scope's parameters.
_ID_CHUNK = 400
