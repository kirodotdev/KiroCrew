"""Which knowledge sources a reader may see: Global ones, and one bot's own.

Every source has an audience, stored in ``sources.audience``: NULL (or empty)
means Global, the library every bot reads, which is what every source made
before this column was. A bot's member id means that source is for that bot
alone. The gateway indexes every source into the one store; this module answers,
at query time, which items a given reader may get back.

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

from dataclasses import dataclass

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


def for_member(member_id: str | None) -> KnowledgeReader:
    """The reader for one bot, or Global only when there is no bot."""
    return KnowledgeReader(member_id=member_id) if member_id else GLOBAL_ONLY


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


def hidden_source_ids(db: sqlite3.Connection, reader: KnowledgeReader) -> tuple[str, ...]:
    """The ids of the sources *reader* may not read, sorted.

    Empty for the owner, and empty on every library where no source is for one
    bot, so those searches add no filter at all.
    """
    if reader.owner:
        return ()
    try:
        rows = db.execute(
            "SELECT id FROM sources WHERE audience IS NOT NULL AND audience != '' "
            "AND audience IS NOT ? ORDER BY id",
            (reader.member_id,),
        ).fetchall()
    except sqlite3.OperationalError as exc:
        # A library no gateway has migrated yet has no audience column, so no
        # source in it is for one bot.
        if "no such column" in str(exc):
            return ()
        raise
    return tuple(row[0] for row in rows)


def view_hidden_sources(db: sqlite3.Connection, member_id: str | None) -> tuple[str, ...]:
    """The sources the owner's page leaves out when it shows one audience.

    ``member_id`` None shows the Global sources; a member id shows that bot's
    own sources and nothing else. A view, not a boundary: only the owner reads
    the page, and the owner may read every source.
    """
    rows = db.execute("SELECT id, audience FROM sources ORDER BY id").fetchall()
    return tuple(row[0] for row in rows if normalize_audience(row[1]) != member_id)


def source_audiences(db: sqlite3.Connection) -> dict[str, str | None]:
    """Every source id and its audience (None for Global); empty before migration."""
    try:
        rows = db.execute("SELECT id, audience FROM sources").fetchall()
    except sqlite3.OperationalError as exc:
        if "no such column" in str(exc):
            return {}
        raise
    return {row[0]: normalize_audience(row[1]) for row in rows}


def hidden_item_sql(alias: str, hidden_sources: tuple[str, ...]) -> tuple[str, list[str]]:
    """A SQL condition true for an item of *alias* that every holder hides.

    *alias* names the ``items`` row in the caller's query (a fixed identifier,
    never input). Returns ``("0", [])`` when nothing is hidden.
    """
    if not hidden_sources:
        return "0", []
    marks = ",".join("?" * len(hidden_sources))
    # An owner that is no source at all (NULL, or a row since deleted) counts as
    # no owner: the item is then hidden when its only holders are hidden.
    sql = (
        f"(({alias}.source_id IN ({marks}) OR (({alias}.source_id IS NULL OR NOT EXISTS ("
        f"SELECT 1 FROM sources os WHERE os.id = {alias}.source_id)) AND EXISTS ("
        f"SELECT 1 FROM source_locations hl WHERE hl.item_id = {alias}.id))) "
        f"AND NOT EXISTS (SELECT 1 FROM source_locations vl "
        f"WHERE vl.item_id = {alias}.id AND vl.source_id NOT IN ({marks})))"
    )
    return sql, [*hidden_sources, *hidden_sources]


def hidden_item_ids(db: sqlite3.Connection, hidden_sources: tuple[str, ...]) -> frozenset[str]:
    """Every item id that *hidden_sources* hide, by the rule in the module docstring."""
    if not hidden_sources:
        return frozenset()
    cond, params = hidden_item_sql("i", hidden_sources)
    rows = db.execute(f"SELECT i.id FROM items i WHERE {cond}", params).fetchall()  # noqa: S608
    return frozenset(row[0] for row in rows)
