"""Paged memory editing and atomic, signed previews for either store lineage.

The preview carries a selector and its digest, never a server-side copy of a
large collection. Applying it re-reads that exact collection inside one SQLite
write transaction. Embeddings are invalidated and rebuilt by normal backfill.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import json
import os
import re
import threading
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from kiro_crew import memory_decay, memory_record_facets, memory_record_meaning, memory_schema
from kiro_crew.memory_copy_source import snapshot as _reading

MAX_BATCH_ROWS = 10000
MAX_BATCH_BYTES = 32 * 1024 * 1024
MAX_EXPLICIT_ROWS = 500
PREVIEW_ROWS = 25
PREVIEW_TTL = 900
# Revision ids are SQLite rowids; a larger Python int cannot be bound at all.
_MAX_SQLITE_INTEGER = 2**63 - 1
_KINDS = {"all", "fact", "directive", "episode"}
_PROTECTED_FIELDS = {"repo_scope", "scope", "source", "source_ref", "derived_from", "category"}


#: The code of a box refused for naming more discs than the layout file has.
BOX_MORE_THAN_DISCS = "memory_box_more_than_discs"


class MemoryEditError(ValueError):
    def __init__(self, message: str, code: str = "invalid_memory_edit", status: int = 400):
        super().__init__(message)
        self.code = code
        self.status = status


def _json(value: Any) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def _search_text(value: Any) -> str:
    """Return a decoded value as plain text for the literal filter.

    Strings are kept as stored, so a backslash or a quote is not searched in its
    JSON-escaped form. Dict keys and leaves are joined by spaces; other scalars use JSON.
    The walk uses an explicit stack, like ``_contains_memory_search_text``, so a deeply
    nested value cannot raise ``RecursionError``.
    """
    parts: list[str] = []
    pending: list[Any] = [value]
    while pending:
        part = pending.pop()
        if isinstance(part, str):
            parts.append(part)
        elif isinstance(part, list):
            pending.extend(reversed(part))
        elif isinstance(part, dict):
            for key, item in reversed(list(part.items())):
                pending.append(item)
                pending.append(key)
        else:
            parts.append(_json(part))
    return " ".join(parts)


def _normalized(value: str) -> str:
    return unicodedata.normalize("NFKC", value).casefold()


def folded_search_text(row: Any) -> str:
    """The text of *row* a search word is looked for in, folded for comparison.

    The key, the value decoded from its JSON (an experience's text as stored), the
    tags, and the record's category, subject and predicate. *row* carries ``key``,
    ``text``, ``value_json``, ``tags`` and the three ``_m_`` metadata columns.
    """
    text = row["text"]
    if row["value_json"] is not None:
        try:
            text = _search_text(json.loads(row["value_json"]))
        except (ValueError, TypeError, RecursionError):
            pass
    searchable = f"{row['key'] or ''} {text} {row['tags']} {row['_m_category'] or ''} {row['_m_subject'] or ''} {row['_m_predicate'] or ''}"
    return _normalized(searchable)


_FILTER_KEYS = {
    *memory_record_facets.FACET_GROUPS,
    "ref",
    "conf_min",
    "conf_max",
    "since",
    "until",
    "date_field",
    "box",
    "box_layout",
    "box_kinds",
}


def _query(raw: Any) -> dict:
    """Validate a record filter: search words, one kind, and the page's facet filters.

    The facet filters are part of the query, not of the list call, so a
    "select all matching" edit reaches exactly the rows the filtered list shows.
    """
    if not isinstance(raw, dict) or set(raw) - {"q", "kind", "filters", "meaning"}:
        raise MemoryEditError("Invalid memory filter.")
    filters = raw.get("filters", {})
    if not isinstance(filters, dict) or set(filters) - _FILTER_KEYS:
        raise MemoryEditError("Invalid memory filter.")
    # A box over a search by meaning (the graph's box): only a copy of the box takes it,
    # resolved once to the ids the graph lights (memory_copy_source.plan).
    if "meaning" in raw and (
        raw["meaning"] is not True or not raw.get("q") or "box" not in filters
    ):
        raise MemoryEditError("Invalid memory filter.")
    query, kind = raw.get("q", ""), raw.get("kind", "all")
    if (
        not isinstance(query, str)
        or len(query) > 2000
        or not isinstance(kind, str)
        or kind not in _KINDS
    ):
        raise MemoryEditError("Use a valid kind and a query up to 2000 characters.")
    try:
        filters = memory_record_facets.parse_filters(filters)
    except memory_record_facets.FacetError as exc:
        raise MemoryEditError(str(exc)) from None
    result: dict[str, Any] = {"q": query.strip(), "kind": kind}
    if raw.get("meaning") is True:
        result["meaning"] = True
    if filters:
        result["filters"] = filters
    return result


def _with_box(store: Any, filters: dict, q: str = "", *, meaning: bool = False) -> dict:
    """*filters* with a memory graph ``box`` resolved against *store*'s layout.

    With search words *q*, the box takes only the matches the graph lights
    (``memory_graph_selection.lit``), so the graph's count, the list it hands off
    to and a copy of it name the same rows. With *meaning*, those are the matches
    of the same words searched by meaning, as the graph lights them then.
    """
    if "box" not in filters:
        return filters
    from kiro_crew import memory_graph_forgotten, memory_graph_selection
    from kiro_crew.memory_graph_service import graph_for
    from kiro_crew.memory_graph_sidecar import MoreBoxesThanDiscs, TooManyDiscs

    graph = graph_for(Path(store._db_path))
    kinds = filters.get("box_kinds") or None
    # Read before the layout lock: a reader that holds the store's lock takes this
    # one, so the store's lock is never taken under it.
    if not q:
        scores = None
    elif meaning:
        scores = matching_scores(store, {"q": q}, meaning=True)[0]
    else:
        scores = _word_matches(store, q)
    shown = memory_graph_selection.lit(graph, scores, kinds) if scores is not None else None

    def ids(boxes: Any, kinds: Any) -> list[str]:
        # A row the store forgot that the catch-up has not removed yet is not in
        # the box: no count, list or copy takes it. Read before the box, so a pass
        # that removes it in between has removed it from the box too.
        gone = memory_graph_forgotten.forgotten_in(graph)
        # The revision check and the id read are one read under the layout
        # file's lock, which an adoption and every batch of placements take: no
        # other layout can be read than the one the box was drawn on.
        try:
            found = graph.sidecar.ids_at_revision(
                str(filters.get("box_layout")), [tuple(b) for b in boxes], kinds or None
            )
        except MoreBoxesThanDiscs:
            raise MemoryEditError("Invalid memory filter.", BOX_MORE_THAN_DISCS) from None
        except TooManyDiscs:
            raise MemoryEditError("Invalid memory filter.") from None
        if found is None:
            raise MemoryEditError(
                "The graph changed since this box was drawn. Draw it again.",
                "stale_memory_box",
                409,
            )
        return [i for i in found if i not in gone]

    resolved = memory_record_facets.resolve_box(filters, ids)
    if shown is not None:
        inside = resolved[memory_record_facets.BOX_IDS]
        resolved = {**resolved, memory_record_facets.BOX_IDS: inside & shown}
    return resolved


def _word_matches(store: Any, q: str) -> dict[str, float]:
    """Every row search words *q* match, of any kind, as the graph search scores
    them (each 1.0); the same set :func:`matching_scores` returns with no filter."""
    with _page_pass(store) as reader:
        return {
            summary["id"]: 1.0
            for summary in _cached_summaries(store, reader, {"q": q, "kind": "all"})
            if isinstance(summary["id"], str) and summary["id"]
        }


def _identity(item: Any, *, revision: bool = False) -> tuple[str, str]:
    if not isinstance(item, dict):
        raise MemoryEditError("A memory selection must contain record identities.")
    kind, record_id = item.get("kind"), item.get("id")
    if (
        not isinstance(kind, str)
        or kind not in _KINDS - {"all"}
        or not isinstance(record_id, str)
        or not 1 <= len(record_id) <= 512
    ):
        raise MemoryEditError("Invalid memory identity.")
    if revision and (not isinstance(item.get("revision"), str) or len(item["revision"]) != 64):
        raise MemoryEditError("Refresh memories before selecting them.")
    return kind, record_id


def _selection(raw: Any) -> dict:
    if not isinstance(raw, dict):
        raise MemoryEditError("Select memories to edit.")
    if set(raw) == {"items"}:
        items = raw["items"]
        if not isinstance(items, list) or not 1 <= len(items) <= MAX_EXPLICIT_ROWS:
            raise MemoryEditError("Select 1–500 records, or use all matching memories.")
        identities = [_identity(item, revision=True) for item in items]
        if len(set(identities)) != len(identities):
            raise MemoryEditError("A memory cannot be selected twice.")
        return {
            "items": [
                {"kind": item["kind"], "id": item["id"], "revision": item["revision"]}
                for item in items
            ]
        }
    if "query" in raw and not set(raw) - {"query", "exclude"}:
        excluded = raw.get("exclude", [])
        if not isinstance(excluded, list) or len(excluded) > MAX_EXPLICIT_ROWS:
            raise MemoryEditError("Exclude at most 500 records, or narrow the filter.")
        return {
            "query": _query(raw["query"]),
            "exclude": [dict(zip(("kind", "id"), _identity(item))) for item in excluded],
        }
    raise MemoryEditError("Select explicit records or all matching memories.")


def _operation(raw: Any) -> dict:
    if not isinstance(raw, dict):
        raise MemoryEditError("Choose an editing operation.")
    mode = raw.get("type")
    if mode == "forget" and set(raw) == {"type"}:
        return raw
    if mode == "set" and set(raw) in ({"type", "value"}, {"type", "text"}):
        try:
            _json(raw)
        except (TypeError, ValueError):
            raise MemoryEditError("Memory content must be valid finite JSON.") from None
        return raw
    if mode == "replace_text" and not set(raw) - {"type", "find", "replacement", "match_case"}:
        find, replacement = raw.get("find"), raw.get("replacement")
        if (
            not isinstance(find, str)
            or not 1 <= len(find) <= 2000
            or not isinstance(replacement, str)
            or len(replacement) > 2000
            or not isinstance(raw.get("match_case", False), bool)
        ):
            raise MemoryEditError(
                "Provide literal find and replacement text of at most 2000 characters."
            )
        return {
            "type": mode,
            "find": find,
            "replacement": replacement,
            "match_case": raw.get("match_case", False),
        }
    if mode == "restore" and set(raw) == {"type", "revision_id"}:
        revision_id = raw["revision_id"]
        if (
            isinstance(revision_id, bool)
            or not isinstance(revision_id, int)
            or not 1 <= revision_id <= _MAX_SQLITE_INTEGER
        ):
            raise MemoryEditError("Choose a saved version to restore.")
        return raw
    raise MemoryEditError("Unsupported editing operation.")


def _record(row: Any, facets: dict | None = None) -> dict:
    """*row* with its revision hash, which also covers *facets*, axes the record does not carry."""
    value = dict(row)
    value["revision"] = hashlib.sha256(_json({**value, **(facets or {})}).encode()).hexdigest()
    return value


def _rows(
    store: Any,
    query: dict,
    identities: list[tuple[str, str]] | None = None,
    *,
    page: range | set[int] | None = None,
    summaries: bool = False,
    now: datetime | None = None,
    window: tuple[str, int, int] | None = None,
    deleted: bool = False,
    reviewable: bool = False,
):
    """Yield every record *query* matches, in ``kind, id`` order.

    A query by meaning is not read here: a bulk edit acts on rows, and over a
    meaning search the page lets a person pick only the rows it shows.

    *now* is the clock strength is read on; a caller that also refreshes cached
    summaries passes its own, so the list and its rows agree.

    *window* ``(table, after, upto)`` (summaries only) reads just the rows whose
    rowid lies in ``(after, upto]`` of one physical table (``items`` on the crew
    lineage, ``semantic`` or ``episodic`` on v1), in rowid order, and each summary
    carries its ``rowid``: a copy job steps through its source this way, so one
    step never reads past its window. With *deleted*, forgotten rows are read
    instead of live ones. With *reviewable*, a forgotten fact or lesson that
    holds a pending proposal is read too, marked ``removed`` (its summary too),
    so the owner can review that proposal.

    With *summaries*, each match is yielded as a light summary instead (kind, id,
    facets, dates, confidence, importance and the search match score) and no
    record is assembled. The query's facet filters are NOT applied then: the
    caller counts facets over every search match and filters itself.

    With *page*, only the matches whose position is in it are assembled; each
    other match is yielded as ``None`` (``False`` for a ``removed`` one), so a
    caller that pages still counts them. A match outside the page skips its
    fingerprint and its metadata read, and with no search term it skips its decoded
    value too, since nothing but the kind decides it. That keeps a page's cost near
    the page, not the store.
    """
    if query.get("meaning"):
        raise MemoryEditError("Invalid memory filter.")
    from kiro_crew.memory_record_metadata import (
        binary_columns,
        get_record_metadata,
        record_identity_or_none,
    )

    # A UNION over the compatibility relations preserves both physical schemas.
    # No vector column is read; row width and Python memory remain bounded.
    sem_ids = [record_id for kind, record_id in identities or [] if kind != "episode"]
    epi_ids = [record_id for kind, record_id in identities or [] if kind == "episode"]

    def clause(column: str, values: list[str]) -> str:
        if identities is None:
            return ""
        return f" AND {column} IN ({','.join('?' for _ in values)})" if values else " AND 0"

    if window is not None and (not summaries or identities is not None):
        raise ValueError("a rowid window reads summaries of a whole range only")
    crew = store._lineage == memory_schema.LINEAGE_CREW
    live = "is_deleted = 1" if deleted else "is_deleted = 0"
    tokens = _normalized(query["q"]).split()
    # One clock for the pass, so every row's strength is read on the same day.
    now = now or datetime.now(timezone.utc)
    decays = memory_decay.applies(store)
    if window is not None and crew:
        # The crew views have no rowid, and filtering them by one would scan every
        # row of a kind: the window reads its rows from memory_items by rowid, in
        # the columns the two views give the UNION below (memory_schema.CREW_SCHEMA_SQL).
        sql = (
            "SELECT CASE WHEN kind = 'episode' THEN 'episode' "
            "WHEN key LIKE 'lesson.%' THEN 'directive' ELSE 'fact' END AS kind, "
            "CASE WHEN kind = 'episode' THEN id ELSE key END AS id, "
            "CASE WHEN kind = 'episode' THEN NULL ELSE key END AS key, "
            "CASE WHEN kind = 'episode' THEN NULL ELSE value_json END AS value_json, "
            "CASE WHEN kind = 'episode' THEN text ELSE value_json END AS text, "
            "CASE WHEN kind = 'episode' THEN '' ELSE source END AS source, created_at, "
            "CASE WHEN kind = 'episode' THEN created_at ELSE updated_at END AS updated_at, "
            "CASE WHEN kind = 'episode' THEN tags ELSE '' END AS tags, "
            "CASE WHEN kind = 'episode' THEN importance ELSE confidence END AS importance "
            f"FROM memory_items WHERE rowid > ? AND rowid <= ? AND {live}"
        )
        sem_params: list = [window[1], window[2]]
        epi_params: list = []
    else:
        # A v1 window restricts the one branch of its table in SQL.
        rowid_column = sem_window = epi_window = sem_removed = epi_removed = ""
        sem_live = live
        if reviewable:
            sem_removed, epi_removed = ", is_deleted AS _removed", ", 0 AS _removed"
            sem_live = (
                f"({live} OR EXISTS (SELECT 1 FROM memory_revisions r JOIN memory_record_meta m "
                "ON m.record_id = r.record_id AND m.revision = r.base_revision "
                "WHERE r.status = 'conflict' AND r.record_id = CASE "
                "WHEN substr(semantic_memory.key, 1, 4) = 'key:' THEN semantic_memory.key "
                "ELSE 'key:' || semantic_memory.key END))"
            )
        if window is not None:
            rowid_column = ", rowid AS _rowid"
            sem_window = " AND rowid > ? AND rowid <= ?" if window[0] == "semantic" else " AND 0"
            epi_window = " AND rowid > ? AND rowid <= ?" if window[0] == "episodic" else " AND 0"
        sql = (
            "SELECT CASE WHEN key LIKE 'lesson.%' THEN 'directive' ELSE 'fact' END AS kind, "
            "key AS id, key, value_json, value_json AS text, source, created_at, updated_at, '' AS tags, "
            f"confidence AS importance{rowid_column}{sem_removed} FROM semantic_memory "
            f"WHERE {sem_live}{clause('key', sem_ids)}{sem_window} UNION ALL "
            "SELECT 'episode', id, NULL, NULL, text, '', created_at, created_at, tags, importance"
            f"{rowid_column}{epi_removed} FROM episodic_memories "
            f"WHERE {live}{clause('id', epi_ids)}{epi_window}"
        )
        span: list = [window[1], window[2]] if window is not None else []
        sem_params = sem_ids + (span if window is not None and window[0] == "semantic" else [])
        epi_params = epi_ids + (span if window is not None and window[0] == "episodic" else [])
    # A search matches on three metadata fields too. One join reads them for every
    # row; a query per row cost most of a searched listing. The join key is
    # record_identity_or_none in SQL: no metadata for a NULL, empty or non-text id.
    search_meta, search_join = "", ""
    if tokens or summaries or query.get("filters"):
        search_meta = (
            ", m.category AS _m_category, m.subject AS _m_subject, m.predicate AS _m_predicate"
            ", m.revision AS _m_revision, m.updated_at AS _m_updated, m.source_ref AS _m_source_ref"
        )
        search_join = (
            " LEFT JOIN memory_record_meta m ON m.record_id = CASE"
            " WHEN typeof(b.id) <> 'text' OR b.id = '' THEN NULL"
            " WHEN b.kind = 'episode' OR substr(b.id, 1, 4) = 'key:' THEN b.id"
            " ELSE 'key:' || b.id END"
        )
    if crew:
        # Only a window reads the rowid: it is not part of a record, or of its revision.
        order, rowid = (
            ("p.rowid", ", p.rowid AS _rowid") if window is not None else ("b.kind,b.id", "")
        )
        sql = (
            f"SELECT b.*, p.derived_from, p.source AS _source, p.updated_at AS _updated, "
            f"p.surface AS _surface, p.crew AS _crew, p.scope AS _scope, "
            f"p.session_key AS _session_key{rowid}{search_meta} "
            f"FROM ({sql}) b JOIN memory_items p ON p.id = "
            f"CASE WHEN b.kind='episode' THEN b.id ELSE 'key:' || b.id END{search_join} ORDER BY {order}"
        )
    else:
        order = "b._rowid" if window is not None else "b.kind,b.id"
        sql = f"SELECT b.*, '' AS derived_from{search_meta} FROM ({sql}) b{search_join} ORDER BY {order}"
    cursor = _scan(
        store, sql, sem_params + epi_params, packable=identities is None and window is None
    )
    filters: dict = _with_box(store, query.get("filters") or {}, query.get("q") or "")
    matched = -1
    try:
        for row in cursor:
            if binary_columns(row):
                # Edited by hand to hold a BLOB where text belongs: the record is
                # JSON, which has no form for bytes, and an edit could not journal
                # it, so it is left out as the journal leaves it out.
                continue
            if identities is not None and (row["kind"], row["id"]) not in identities:
                continue
            if query["kind"] != "all" and row["kind"] != query["kind"]:
                continue
            folded = ""
            # A summary carries the search text too, so the page can search a loaded store itself.
            if tokens or summaries:
                folded = folded_search_text(row)
                if tokens and not all(token in folded for token in tokens):
                    continue
            if summaries or filters:
                summary = _summary(store, row, tokens, folded, now if decays else None)
                if reviewable and row["_removed"]:
                    summary["removed"] = True
                if window is not None:
                    summary["rowid"] = row["_rowid"]
                if window is not None or deleted:
                    # When the record last changed: a copy counts a forget made after its Start.
                    summary["meta_updated_at"] = row["_m_updated"] or ""
                if summaries:
                    yield summary
                    continue
                if not memory_record_facets.matches(summary, filters):
                    continue
            matched += 1
            if page is not None and matched not in page:
                yield False if reviewable and row["_removed"] else None
                continue
            record_id = record_identity_or_none(row["kind"], row["id"])
            meta = get_record_metadata(store.db, record_id) if record_id is not None else {}
            record = dict(row)
            if record.pop("_removed", 0):
                record["removed"] = True
            for column in (
                "_m_category",
                "_m_subject",
                "_m_predicate",
                "_m_revision",
                "_m_updated",
                "_m_source_ref",
            ):
                record.pop(column, None)
            # A facet stamp can change these without touching the value or updated_at,
            # so the revision covers them; the record itself does not carry them.
            facets = {
                column: record.pop(column)
                for column in ("_surface", "_crew", "_scope", "_session_key")
                if column in record
            }
            record["source"] = record.pop("_source", record["source"] or meta.get("source_ref", ""))
            record["updated_at"] = record.pop("_updated", record["updated_at"])
            if not crew and row["kind"] == "episode" and meta.get("revision", 0) > 1:
                record["updated_at"] = meta.get("updated_at", record["updated_at"])
            record["metadata"] = meta
            record["email_addresses"] = meta.get("email_addresses", [])
            assembled = _record(record, facets)
            # After the revision hash: strength moves with the day, the record does not.
            if decays and row["kind"] == "episode":
                assembled["decay"] = memory_decay.record_decay(store, row, now)
            yield assembled
    finally:
        cursor.close()


#: Packing rows needs ``ORDER BY`` inside an aggregate (3.44); 3.44's aggregate
#: ``ORDER BY`` could also drop a JSON value's subtype, fixed in 3.45.
_PACKED_ROWS_MIN_SQLITE = (3, 45, 0)
#: Rows per SQLite step when packed.
_PACKED_ROWS_CHUNK = 2000
#: A scan where any _SCAN_PROBE_ROWS rows in a row took _SCAN_SLOW_SECS or longer
#: reads the rest packed. Unloaded, those rows take under 10 ms with the caller's
#: work; while other threads hold the GIL they take over half a second.
_SCAN_PROBE_ROWS = 256
_SCAN_SLOW_SECS = 0.1


def _scan(store: Any, sql: str, params: list, *, packable: bool):
    """The rows of *sql*, from a cursor, or packed once the cursor proves slow.

    A cursor gives the GIL away and takes it back for every row. While other threads
    keep the GIL busy, as during a gateway's first minutes, each take waits out the
    interpreter's switch interval: 23,000 rows took 57 s instead of 0.9 s. When a
    block of rows shows that wait, the rest come packed (:func:`_packed_rows`), which
    pays it once per chunk. Every block is timed, not only the first, because the
    other threads can start mid-scan. An unloaded scan stays on the cursor, which is
    faster.
    It switches only inside the caller's open transaction (``_read_snapshot``): a
    cursor's own implicit snapshot can end with its last row, and the packed rows
    must be numbered in the snapshot the cursor read.
    """
    cursor = store.db.execute(sql, params)
    try:
        started = time.monotonic()
        for read, row in enumerate(cursor, 1):
            yield row
            if not packable or read % _SCAN_PROBE_ROWS:
                continue
            now = time.monotonic()
            if store.db.in_transaction and now - started >= _SCAN_SLOW_SECS:
                rest = _packed_rows(store, sql, params, skip=read)
                if rest is not None:
                    cursor.close()
                    yield from rest
                    return
                # This SQLite or these rows cannot be packed; do not ask again.
                packable = False
            started = now
    finally:
        cursor.close()


def _packed_rows(store: Any, sql: str, params: list, *, skip: int = 0) -> Any:
    """The rows of *sql* after the first *skip*, as dicts, _PACKED_ROWS_CHUNK rows per
    SQLite step, or ``None`` when this SQLite cannot pack them.

    Each step returns a chunk of rows as one JSON array. A REAL travels as
    ``%!.17g`` text, which round-trips exactly where SQLite's JSON and plain
    ``%.17g`` may round (``importance`` is the only REAL column the query reads); a
    ``text`` equal to ``value_json`` is sent once. Every chunk is fetched before the
    first row is yielded, so any SQLite error (an older library, a BLOB, which JSON
    cannot hold, in any chunk) returns ``None`` instead of escaping mid-scan.
    """
    from kiro_crew import _sqlite_compat

    if _sqlite_compat.sqlite3.sqlite_version_info < _PACKED_ROWS_MIN_SQLITE:
        return None
    # The window numbers the rows in the cursor's own order, so the outer sort goes.
    unordered = sql.removesuffix(" ORDER BY b.kind,b.id")
    try:
        shape = store.db.execute(f"SELECT * FROM ({unordered}) LIMIT 0", params)
        columns = [d[0] for d in shape.description]
        shape.close()
        values = []
        for column in columns:
            value = f'"{column}"'
            if column == "text":
                value = (
                    'CASE WHEN "value_json" IS NULL OR "text" IS NOT "value_json" '
                    'THEN "text" END'
                )
            elif column == "importance":
                value = (
                    "CASE WHEN typeof(importance) = 'real' "
                    "THEN printf('%!.17g', importance) ELSE importance END"
                )
            values.append(value)
        cursor = store.db.execute(
            # Plain text joined into one array: no step depends on a JSON subtype.
            f"SELECT '[' || group_concat(json_array({', '.join(values)}), ',' ORDER BY n) || ']'"
            " FROM ("
            f"SELECT *, row_number() OVER (ORDER BY kind, id) - 1 AS n FROM ({unordered})"
            f") WHERE n >= ? GROUP BY n / {_PACKED_ROWS_CHUNK} ORDER BY n / {_PACKED_ROWS_CHUNK}",
            [*params, skip],
        )
        try:
            chunks = [chunk for (chunk,) in cursor.fetchall()]
        finally:
            cursor.close()
    except _sqlite_compat.sqlite3.Error:
        return None
    return _unpack_rows(chunks, columns)


def _unpack_rows(chunks: list[str], columns: list[str]):
    real_at = columns.index("importance") if "importance" in columns else None
    text_at = columns.index("text") if "text" in columns else None
    value_at = columns.index("value_json") if "value_json" in columns else None
    while chunks:
        for row in json.loads(chunks.pop(0)):
            if real_at is not None and isinstance(row[real_at], str):
                row[real_at] = float(row[real_at])
            if text_at is not None and value_at is not None and row[text_at] is None:
                row[text_at] = row[value_at]
            yield dict(zip(columns, row))


def _summary(
    store: Any, row: Any, tokens: list[str], folded: str, now: datetime | None = None
) -> dict:
    """The light form of one row that the record list sorts, filters and counts.

    With *now*, a V1 store's experience also carries its strength on that day, and
    the terms ``memory_decay.refresh`` recomputes it from on a later day.
    """
    kind = row["kind"]
    # The same source the assembled record reports: the item's on the crew lineage,
    # else the row's own, else the metadata's source reference.
    if "_source" in row.keys():
        source = row["_source"]
    else:
        source = row["source"] or row["_m_source_ref"] or ""
    updated = row["_updated"] if "_updated" in row.keys() else row["updated_at"]
    if (
        store._lineage != memory_schema.LINEAGE_CREW
        and kind == "episode"
        and (row["_m_revision"] or 0) > 1
    ):
        updated = row["_m_updated"] or updated
    score = row["importance"]
    summary = {
        "kind": kind,
        "id": row["id"],
        "key": row["key"] or "",
        "created_at": row["created_at"] or "",
        "updated_at": updated or "",
        "confidence": score if kind != "episode" and score is not None else None,
        "importance": score if kind == "episode" and score is not None else None,
        "strength": None,
        "match": memory_record_facets.match_score(tokens, _normalized(row["key"] or ""), folded),
        "ref": memory_record_facets.record_ref(kind, row["id"]),
        "facets": memory_record_facets.summary_facets(
            kind,
            row["value_json"],
            row["tags"],
            source,
            # Where a row came from: stamped on the crew lineage only.
            surface=row["_surface"] if "_surface" in row.keys() else None,
            crew=row["_crew"] if "_crew" in row.keys() else None,
        ),
    }
    if now is not None and kind == "episode":
        summary[memory_decay.TERMS] = memory_decay.summary_terms(store, row)
        memory_decay.refresh([summary], now)
    return summary


@contextlib.contextmanager
def _read_snapshot(store: Any):
    """Hold one SQLite read transaction for the block, unless one is already open."""
    started = not store.db.in_transaction
    if started:
        store.db.execute("BEGIN")
    try:
        yield
    finally:
        if started and store.db.in_transaction:
            store.db.rollback()


# The summaries of a store's last few searches, reused while the store is unchanged.
# A filter click, a sort or the next page then skips the pass over every row.
_SUMMARY_CACHE: dict[tuple, tuple[tuple, list[dict], int]] = {}
_SUMMARY_CACHE_SIZE = 4
# Characters kept across those entries, every field counted: a larger store is
# summarized on every read instead.
_SUMMARY_CACHE_CHARS = 32_000_000
# Requests for different stores run at once on worker threads, one page pass per
# store at a time (_page_pass); this one guards the module caches they share.
_CACHE_LOCK = threading.Lock()
# One Memory page pass per store file at a time: two side by side only slow each
# other down, as they share the interpreter. Writes and recalls wait for neither.
_PASS_LOCKS: dict[str, threading.RLock] = {}  # process-cache-ok: unheld locks, no state


@contextlib.contextmanager
def _page_pass(store: Any) -> Iterator[Any]:
    """:func:`_reading` of *store*, once any other page pass on its file has finished.

    Under the store lock it does not wait: a pass waiting there for one that waits
    for the lock would never finish."""
    if store._db_lock.held_by_current_thread():
        with _reading(store) as reader:
            yield reader
        return
    with _CACHE_LOCK:
        turn = _PASS_LOCKS.setdefault(str(getattr(store, "_db_path", "")), threading.RLock())
    with turn, _reading(store) as reader:
        yield reader


# Facet counts per store snapshot, kind and filter set. Each entry holds the summary
# list it was counted from, so a write, which builds a new list, is always a miss.
_FACET_CACHE: dict[tuple, tuple[list[dict], dict]] = {}
_FACET_CACHE_SIZE = 32


def _cached_facets(everything: list[dict], filters: dict, kind: str, bands: int = 0) -> dict:
    """Facet counts over *everything*, reused while the list, its strength *bands*
    (``memory_decay.refresh``'s digest) and the ids a box resolved to are unchanged."""
    shown = {k: v for k, v in filters.items() if k != memory_record_facets.BOX_IDS}
    # A rebuilt layout can move rows across the same box with no store write.
    boxed = filters.get(memory_record_facets.BOX_IDS)
    box_digest = (
        hashlib.sha256("\0".join(sorted(boxed)).encode()).hexdigest() if boxed is not None else ""
    )
    key = (id(everything), kind, json.dumps(shown, sort_keys=True), bands, box_digest)
    with _CACHE_LOCK:
        hit = _FACET_CACHE.get(key)
        if hit is not None and hit[0] is everything:
            return hit[1]
    counts = memory_record_facets.count_facets(everything, filters, kind)
    with _CACHE_LOCK:
        # Counts of a summary list the summary cache has let go are dropped with
        # it, so no superseded copy of a store outlives its own cache entry.
        live = {id(entry[1]) for entry in _SUMMARY_CACHE.values()}
        for stale in [k for k, v in _FACET_CACHE.items() if id(v[0]) not in live]:
            del _FACET_CACHE[stale]
        if id(everything) not in live:
            return counts
        while len(_FACET_CACHE) >= _FACET_CACHE_SIZE:
            _FACET_CACHE.pop(next(iter(_FACET_CACHE)))
        _FACET_CACHE[key] = (everything, counts)
    return counts


def _changes(store: Any) -> tuple[int, int]:
    """The store connection's change count and ``data_version``: either moves on a commit."""
    return store.db.total_changes, store.db.execute("PRAGMA data_version").fetchone()[0]


def _cached_summaries(
    store: Any, reader: Any, base: dict, *, reviewable: bool = False
) -> list[dict]:
    """Every search match as a summary, numbered by its position in the match order.

    Read on *reader*, a snapshot of *store* from :func:`_reading` that has not read
    yet, with :func:`_rows`' *reviewable*. The fingerprint is the store connection's
    :func:`_changes`, so any write to the store is a miss. It is read before and
    after the snapshot starts; a commit between the two leaves this pass uncached.
    """
    path = str(getattr(store, "_db_path", ""))
    key = (id(store.db), path, base["q"], reviewable)
    # The files' stat too: a store reopened on a restored file starts its counters again.
    files: list[tuple[int, int, int] | None] = []
    for name in (path, f"{path}-wal"):
        try:
            stat = os.stat(name)
            files.append((stat.st_ino, stat.st_mtime_ns, stat.st_size))
        except OSError:
            files.append(None)
    with store._db_lock:
        changes = _changes(store)
        reader.db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchall()
        settled = _changes(store) == changes
    fingerprint = (
        # The fade rates a summary's strength terms were read with: a rate
        # reloaded from config is a miss. (Age is not: list_records refreshes it.)
        getattr(store, "_decay_default", None),
        tuple(sorted(getattr(store, "_decay_by_tag", {}).items())),
        *changes,
        *files,
    )
    with _CACHE_LOCK:
        hit = _SUMMARY_CACHE.get(key)
    if settled and hit is not None and hit[0] == fingerprint:
        return hit[1]
    everything = list(_rows(reader, base, summaries=True, reviewable=reviewable))
    # A summary's position in the match order addresses it for assembly, so a
    # legacy row with a NULL id, which no id lookup can find, still comes back.
    for position, summary in enumerate(everything):
        summary["position"] = position
    size = sum(map(len, map(repr, everything)))
    with _CACHE_LOCK:
        _SUMMARY_CACHE.pop(key, None)
        if not settled or size > _SUMMARY_CACHE_CHARS:
            return everything
        while (
            len(_SUMMARY_CACHE) >= _SUMMARY_CACHE_SIZE
            or size + sum(entry[2] for entry in _SUMMARY_CACHE.values()) > _SUMMARY_CACHE_CHARS
        ):
            _SUMMARY_CACHE.pop(next(iter(_SUMMARY_CACHE)))
        _SUMMARY_CACHE[key] = (fingerprint, everything, size)
    return everything


def matching_scores(
    store: Any, query: dict, *, meaning: bool = False
) -> tuple[dict[str, float], bool]:
    """Every live row :func:`list_records` lists for *query*, by id, with its score.

    The same query, matcher, cut-off and filters as the list, across all pages,
    so the memory graph lights what the list shows in the same mode. A removed
    record the list shows for its pending proposal is not read here.
    A word match scores 1; with *meaning*, a row scores its meaning ``match``.
    The bool reports whether meaning ran.
    Both modes read the cached light summaries, so no full record is built under the lock.
    """
    query = _query(query)
    if not query["q"]:
        raise MemoryEditError("Search needs search words.")
    vector = _meaning_vector(store, query["q"]) if meaning else None
    filters = _with_box(store, query.get("filters", {}), query["q"], meaning=meaning)
    with _page_pass(store) as reader:
        base = {"q": "" if meaning else query["q"], "kind": "all"}
        everything = _cached_summaries(store, reader, base)
        # The strength filter reads today's band, as the list does.
        memory_decay.refresh(everything, datetime.now(timezone.utc))
        _strong, listed, _hidden = _listed(reader, everything, vector, query, filters, weak=False)
    ids = [s for s in listed if isinstance(s["id"], str) and s["id"]]
    if not meaning:
        return {s["id"]: 1.0 for s in ids}, False
    return {s["id"]: s["match"] for s in ids}, True


def _meaning_vector(store: Any, words: str) -> list[float]:
    try:
        # Model inference, outside the store lock.
        return memory_record_meaning.embed_query(store, words)
    except memory_record_meaning.MeaningUnavailable:
        raise MemoryEditError(
            "Search by meaning needs the embedding model, which is not ready. Search by words instead.",
            code="meaning_unavailable",
            status=409,
        ) from None


def _listed(
    store: Any,
    everything: list[dict],
    vector: list[float] | None,
    query: dict,
    filters: dict,
    *,
    weak: bool,
) -> tuple[list[dict], list[dict], int]:
    """``(everything, listed, hidden)``: the rows of *everything* the list shows.

    With a meaning *vector*, *everything* becomes scored copies, cut at
    ``MEANING_CUTOFF`` unless *weak*, and *hidden* counts the listed kind's rows
    the cut left out. Called inside the read snapshot.
    """
    hidden = 0
    if vector is not None:
        # Copies: these match scores answer this question, not the cached pass.
        everything = [dict(summary) for summary in everything]
        scores = memory_record_meaning.score_rows(store, vector)
        for summary in everything:
            summary["match"] = memory_record_meaning.summary_score(scores, summary)
        if not weak:
            strong = [s for s in everything if s["match"] >= memory_record_meaning.MEANING_CUTOFF]
            hidden = sum(
                1
                for s in everything
                if s["match"] < memory_record_meaning.MEANING_CUTOFF
                and (query["kind"] == "all" or s["kind"] == query["kind"])
                and memory_record_facets.matches(s, filters)
            )
            everything = strong
    listed = [
        summary
        for summary in everything
        if (query["kind"] == "all" or summary["kind"] == query["kind"])
        and memory_record_facets.matches(summary, filters)
    ]
    return everything, listed, hidden


def list_records(
    store: Any,
    query: dict,
    *,
    limit: int = 50,
    offset: int = 0,
    sort: str | None = None,
    descending: bool = True,
    facets: bool = False,
    meaning: bool = False,
    weak: bool = False,
    reviewable: bool = False,
) -> dict:
    """One page of records, in ``kind, id`` order unless *sort* names another.

    *sort* is one of ``memory_record_facets.SORTS``; ``match`` needs search words.
    With *facets*, the body also carries ``facets``: per group, how many rows each
    value would list (see ``memory_record_facets.count_facets``), cached until the
    store next changes.

    With *meaning*, the search words are not matched as words: every record is
    ranked by how close its stored vector is to theirs (``memory_record_meaning``),
    each entry carries that score as ``match``, and rows under
    ``MEANING_CUTOFF`` are left out and counted in ``hidden`` unless *weak*.

    With *reviewable*, the list also holds the forgotten records :func:`_rows` reads then,
    and ``removed`` counts how many of ``total`` they are.
    """
    query = _query(query)
    if isinstance(limit, bool) or isinstance(offset, bool) or not 1 <= limit <= 100 or offset < 0:
        raise MemoryEditError("Use a page size of 1–100 and a non-negative offset.")
    if sort is not None and sort not in memory_record_facets.SORTS:
        raise MemoryEditError(
            "Sort by updated, created, confidence, importance, strength, key or match."
        )
    if (sort == "match" or meaning) and not query["q"]:
        raise MemoryEditError("Best match needs search words.")
    vector = None
    if meaning:
        sort, descending = "match", True
        vector = _meaning_vector(store, query["q"])
    if sort is None and not facets:
        entries, total, removed = [], 0, 0
        # One snapshot, so a scan that switches to packed reads sees the rows it started on.
        with _page_pass(store) as reader:
            for row in _rows(
                reader, query, page=range(offset, offset + limit), reviewable=reviewable
            ):
                if row:
                    _conflict_count(reader, row)
                    entries.append(row)
                if row is False or row and row.get("removed"):
                    removed += 1
                total += 1
        page = {"entries": entries, "total": total, "has_more": total > offset + limit}
        return {**page, "removed": removed} if reviewable else page
    filters = _with_box(store, query.get("filters", {}), query.get("q") or "", meaning=meaning)
    with _page_pass(store) as reader:
        # One light pass over every search match, then only the page is assembled.
        # Both passes read one snapshot, so a position names the same row in each.
        base = {"q": "" if meaning else query["q"], "kind": "all"}
        # Numbered before the meaning cut-off drops rows, so a position still names the row.
        everything = _cached_summaries(store, reader, base, reviewable=reviewable)
        # A cached row ages without a write: its strength and band are read for now.
        now = datetime.now(timezone.utc)
        bands = memory_decay.refresh(everything, now)
        everything, listed, hidden = _listed(reader, everything, vector, query, filters, weak=weak)
        if sort is not None:
            memory_record_facets.order(listed, sort, descending)
        window = listed[offset : offset + limit]
        positions = {summary["position"] for summary in window}
        assembled = {}
        if window and all(isinstance(s["id"], str) and s["id"] for s in window):
            # Every row has an id, so the page is read by id, not by a pass over the store.
            at = {(s["kind"], s["id"]): s["position"] for s in window}
            for row in _rows(reader, base, list(at), now=now, reviewable=reviewable):
                _conflict_count(reader, row)
                assembled[at[(row["kind"], row["id"])]] = row
        elif positions:
            rows = _rows(reader, base, page=positions, now=now, reviewable=reviewable)
            for position, row in enumerate(rows):
                if row:
                    _conflict_count(reader, row)
                    assembled[position] = row
        entries = []
        for listed_summary in window:
            row = assembled.get(listed_summary["position"])
            if row is not None:
                if sort == "match":
                    row["match"] = listed_summary["match"]
                entries.append(row)
    body: dict[str, Any] = {
        "entries": entries,
        "total": len(listed),
        "has_more": len(listed) > offset + limit,
    }
    if reviewable:
        body["removed"] = sum(1 for summary in listed if summary.get("removed"))
    if meaning:
        body["hidden"] = hidden
    if facets and memory_decay.applies(store):
        body["decay"] = memory_decay.store_decay(store)
    if facets:
        # A meaning search ranks a fresh copy each time: nothing to reuse.
        body["facets"] = (
            _cached_facets(everything, filters, query["kind"], bands)
            if vector is None
            else memory_record_facets.count_facets(everything, filters, query["kind"])
        )
    return body


def _conflict_count(store: Any, row: dict) -> None:
    metadata = row["metadata"]
    count = store.db.execute(
        "SELECT COUNT(*) FROM memory_revisions WHERE record_id = ? AND status = 'conflict' AND base_revision = ?",
        (metadata.get("record_id", ""), metadata.get("revision", 0)),
    ).fetchone()[0]
    metadata["pending_conflicts"] = count


def _check_selection_size(matched: int, size: int) -> None:
    if matched > MAX_BATCH_ROWS or size > MAX_BATCH_BYTES:
        raise MemoryEditError(
            "Narrow this selection to at most 10,000 memories and 32 MiB of content.",
            "memory_selection_too_large",
            413,
        )


def refresh_records(
    store: Any, items: Any = None, *, selection: Any = None, reviewable: bool = False
) -> dict:
    if selection is not None:
        selected = _selection(selection)
        if items is not None or "query" not in selected:
            raise MemoryEditError("Refresh explicit identities or one matching query.")
        excluded = {(item["kind"], item["id"]) for item in selected["exclude"]}
        matched, size = 0, 0
        with store._db_lock:
            for row in _rows(store, selected["query"]):
                if (row["kind"], row["id"]) in excluded:
                    continue
                matched += 1
                size += len(_json(row).encode())
                _check_selection_size(matched, size)
        return {"matched_count": matched}
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_EXPLICIT_ROWS:
        raise MemoryEditError("Select 1–500 record identities to refresh.")
    identities = list(dict.fromkeys(_identity(item) for item in items))
    with store._db_lock:
        entries = list(_rows(store, _query({}), identities, reviewable=reviewable))
        for row in entries:
            _conflict_count(store, row)
    found = {(row["kind"], row["id"]) for row in entries}
    return {
        "entries": entries,
        "missing": [
            {"kind": kind, "id": record_id}
            for kind, record_id in identities
            if (kind, record_id) not in found
        ],
    }


def record_history(store: Any, item: dict, *, limit: int = 25, offset: int = 0) -> dict:
    from kiro_crew.memory_record_metadata import get_record_metadata, record_id_for

    kind, identity = _identity(item)
    if not 1 <= limit <= 100 or offset < 0:
        raise MemoryEditError("Use a page size of 1–100 and a non-negative offset.")
    record_id = record_id_for(kind, identity)
    with store._db_lock:
        metadata = get_record_metadata(store.db, record_id)
        if not metadata or metadata["kind"] != kind:
            raise MemoryEditError(
                "This memory has no available history.", "memory_record_missing", 404
            )
        rows = store.db.execute(
            "SELECT * FROM memory_revisions WHERE record_id = ? ORDER BY id DESC LIMIT ? OFFSET ?",
            (record_id, limit + 1, offset),
        ).fetchall()
    return {
        "entries": [dict(row) for row in rows[:limit]],
        "has_more": len(rows) > limit,
        "current_revision": metadata["revision"],
    }


def _replace(value: Any, pattern: re.Pattern, replacement: str) -> Any:
    if isinstance(value, str):
        return pattern.sub(lambda _: replacement, value)
    if isinstance(value, list):
        return [_replace(item, pattern, replacement) for item in value]
    if isinstance(value, dict):
        return {
            key: item if key in _PROTECTED_FIELDS else _replace(item, pattern, replacement)
            for key, item in value.items()
        }
    return value


def _require_editable_record(store: Any, before: dict, *, episode: bool) -> None:
    """Refuse a whole-value replacement when the content behind it cannot be shown exactly.

    A ``set`` replaces the record's value with text the browser drafted, and the browser
    drafts from what the records API returned. That response is display-safe: a credential
    is a tag, and a payload this scan cannot certify is a marker. Accepting the draft back
    writes the display form into the store, so the original content is gone and the loss
    shows nowhere, because every surface reads through the same scrub.

    The test is whether the stored source survives the scrub unchanged. When it does, the
    draft and the source are the same text and the write is faithful. When it does not, the
    draft is a view, and a view is not a value. The whole-document editor holds the same
    bar, so the two editors agree on which content is read-only.

    A PENDING PROPOSAL is a second source the same draft can come from. Reviewing one offers
    to load it into the editor, and that offer is built from the history response, which is
    scrubbed like every other. So a proposal the scrub transformed is a view too, and
    accepting it would store the view while the record's own value -- possibly clean, and so
    passing the test above -- says nothing about it. The proposals this bar reads are the
    ones the resolution bookkeeping already reads: pending against this record's revision.

    ``replace`` needs no such bar: it rewrites the stored value server side and only the
    matched span changes, so display text never reaches the store.
    """
    # circular import: the handler package reaches this module, so importing the shared
    # scrubber at module scope would close the loop. Deferred to the one call that needs it.
    from kiro_crew.dashboard.handlers._shared import _redact_memory_field

    source = before["text"] if episode else before["value_json"]
    if _redact_memory_field(source) != source:
        raise MemoryEditError(
            "Sensitive values are hidden in this record, so its content is read-only. "
            "Use find and replace to change it.",
            "memory_record_redacted",
            409,
        )
    metadata = before.get("metadata") or {}
    record_id = metadata.get("record_id")
    if not record_id:
        return
    rows = store.db.execute(
        "SELECT after_json FROM memory_revisions WHERE record_id = ? AND status = 'conflict' "
        "AND base_revision = ?",
        (record_id, metadata.get("revision", 0)),
    ).fetchall()
    for row in rows:
        proposed = row["after_json"]
        if proposed and _redact_memory_field(proposed) != proposed:
            raise MemoryEditError(
                "A pending proposal on this record hides sensitive values, so it cannot be "
                "accepted as text. Use find and replace to change the record.",
                "memory_proposal_redacted",
                409,
            )


def _require_identity_free(store: Any, record_id: str) -> None:
    """Refuse to bring back a removed fact or lesson whose identity another active one holds.

    The store keeps one active fact or lesson per scope, subject and predicate when both
    are set (``idx_memory_fact_identity``), so the write would fail on that index;
    ``identity_key`` finds that holder, and this names the conflict at preview instead.
    """
    from kiro_crew.memory_record_metadata import identity_key

    meta = store.db.execute(
        "SELECT scope, subject, predicate FROM memory_record_meta WHERE record_id = ?",
        (record_id,),
    ).fetchone()
    key = record_id.removeprefix("key:")
    if meta and identity_key(store.db, key, dict(meta)) != key:
        raise MemoryEditError(
            "Another memory now holds the same subject and predicate, so this one cannot "
            "come back. "
            "Edit or forget that memory instead.",
            "memory_identity_taken",
            409,
        )


def _same_value(a: object, b: object) -> bool:
    """JSON equality as a browser reads numbers (14 is 14.0), booleans kept apart."""
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        try:
            return float(a) == float(b)
        except OverflowError:
            return a == b
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same_value(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(map(_same_value, a, b))
    return type(a) is type(b) and a == b


def _is_shown_form(before: dict, new_value: object, *, episode: bool) -> bool:
    """Whether the submitted value is the stored value's display form, unchanged.

    Keeping the current value is offered as a way to close a pending proposal, and the
    browser spells it by submitting the record body it was shown. On a record the scrub
    rewrites, that body is the display form, so the submission is neither an edit nor a
    faithful copy: the user asked for no change at all.

    Answering yes here means the write carries no content, so the caller leaves the stored
    value alone -- which both preserves it and lets the resolution bookkeeping close the
    conflict. Numbers compare as the browser read them, so ``14.0`` sent back as ``14`` is a
    yes on every record: the page cannot send the stored spelling back.
    """
    from kiro_crew.dashboard.handlers._shared import _redact_memory_field

    source = before["text"] if episode else before["value_json"]
    shown = _redact_memory_field(source)
    if episode:
        return new_value == shown
    try:
        return _same_value(new_value, json.loads(shown))
    except ValueError:
        return False


def _restored_value(store: Any, before: dict, revision_id: int) -> object:
    """Read a version's content from the journal, never from the browser.

    The history the browser shows is scrubbed, so a value copied from it could be a
    display form. Reading the stored snapshot here keeps a restore faithful. A live
    record reads an accepted version. A removed record reads only a proposal still
    pending against its revision, and that restore brings the record back (a lesson as
    stored); a live record takes its proposal through a ``set``, and no earlier version
    brings a removed record back.
    """
    metadata = before.get("metadata") or {}
    params: tuple = (revision_id, metadata.get("record_id") or "")
    status = "status = 'accepted'"
    if before.get("removed"):
        status = "status = 'conflict' AND base_revision = ?"
        params += (metadata.get("revision", 0),)
    row = store.db.execute(
        "SELECT after_json FROM memory_revisions WHERE id = ? AND record_id = ? "
        f"AND after_json IS NOT NULL AND {status}",
        params,
    ).fetchone()
    if row is None:
        raise MemoryEditError(
            "That version is no longer kept for this memory. Refresh the history.",
            "memory_revision_missing",
            404,
        )
    saved = json.loads(row["after_json"])
    if before["kind"] == "episode":
        return saved.get("text")
    try:
        value = json.loads(saved.get("value_json"))
        # An old snapshot can hold NaN or Infinity, which the edit path cannot
        # write back, or a value nested past the interpreter's limit, which neither
        # reads nor writes. Refuse it here as unreadable instead of crashing later.
        _json(value)
        return value
    except (TypeError, ValueError, RecursionError):
        raise MemoryEditError(
            "That version cannot be restored.", "memory_revision_unreadable", 409
        ) from None


def _after(store: Any, before: dict, operation: dict) -> dict | None:
    from kiro_crew.vector_memory import _contains_injection

    mode = operation["type"]
    if mode == "forget":
        return None
    after = dict(before)
    episode = before["kind"] == "episode"
    value = before["text"] if episode else json.loads(before["value_json"])
    if not episode:
        # The stored value can hold NaN or Infinity (an imported fact) that
        # ``json.loads`` reads back as a float but ``_json`` (allow_nan=False)
        # cannot write: every path below re-serializes ``value`` through it, so
        # refuse the edit here with a clean 409 instead of raising ValueError into
        # a 500. The snapshot-restore read guards the same way.
        try:
            _json(value)
        except (TypeError, ValueError):
            raise MemoryEditError(
                "This record's stored value is not valid JSON (it holds NaN or "
                "Infinity) and cannot be edited. Delete it and recreate it.",
                "memory_record_unreadable",
                409,
            ) from None
    if mode in {"set", "restore"}:
        removed = bool(before.get("removed"))
        if mode == "restore":
            new_value = _restored_value(store, before, operation["revision_id"])
            if removed and before["kind"] == "directive":
                # The stored lesson comes back whole: its NOT clause, tier, writer and every key.
                new_value = value
        else:
            field = "text" if episode else "value"
            if field not in operation:
                raise MemoryEditError(f"This record requires {field}.")
            new_value = operation[field]
            # Before the protected fields: the shown form can carry a redacted one.
            if _is_shown_form(before, new_value, episode=episode):
                return after
        old_protected = (
            {key: value[key] for key in _PROTECTED_FIELDS if key in value}
            if isinstance(value, dict)
            else {}
        )
        new_protected = (
            {key: new_value[key] for key in _PROTECTED_FIELDS if key in new_value}
            if isinstance(new_value, dict)
            else {}
        )
        if old_protected != new_protected:
            raise MemoryEditError(
                "Identity, scope and provenance cannot be changed in the content editor."
            )
        if mode == "set":
            if removed:
                # Only its proposal brings a removed record back: a set of anything but
                # its shown value would write it live.
                raise MemoryEditError(
                    "This memory was removed, and that is not its value. "
                    "Use its proposal to bring it back.",
                    "memory_record_removed",
                    409,
                )
            _require_editable_record(store, before, episode=episode)
    else:
        pattern = re.compile(re.escape(operation["find"]), 0 if operation["match_case"] else re.I)
        new_value = _replace(value, pattern, operation["replacement"])
    # JSON booleans and numbers are distinct, even though Python considers
    # True == 1 (also inside nested dictionaries/lists). On a removed record the
    # write brings it back, so it is a change even with the same value.
    if _json(new_value) == _json(value) and not before.get("removed"):
        return after
    after.pop("removed", None)
    if episode:
        if (
            not isinstance(new_value, str)
            or not 10 <= len(new_value.strip()) <= 2000
            or _contains_injection(new_value)
        ):
            raise MemoryEditError(
                "Episode text must contain 10–2000 characters and no blocked instruction markers.",
                status=422,
            )
        after["text"] = new_value.strip()
    else:
        error = store.validate_semantic(before["key"], new_value, 1.0, "user_explicit")
        if error:
            raise MemoryEditError(error[1], status=422)
        after["value_json"] = _json(new_value)
        after["text"] = after["value_json"]
    if mode == "restore":
        after["_restore"] = True
    return after


def _collect(store: Any, selection: dict, operation: dict) -> tuple[str, int, list]:
    from kiro_crew.memory_record_metadata import record_identity_or_none

    if operation["type"] == "restore" and len(selection.get("items", [])) != 1:
        raise MemoryEditError("Restoring a version requires exactly one memory.")
    explicit = {(item["kind"], item["id"]): item["revision"] for item in selection.get("items", [])}
    excluded = {(item["kind"], item["id"]) for item in selection.get("exclude", [])}
    query = selection.get("query", _query({}))
    digest = hashlib.sha256()
    matched, size, changes = 0, 0, []
    # A removed record is reached by naming it (its review), never by a whole-search edit.
    explicit_ids = list(explicit) if explicit else None
    for before in _rows(store, query, explicit_ids, reviewable=bool(explicit)):
        identity = before["kind"], before["id"]
        if record_identity_or_none(before["kind"], before["id"]) is None:
            # A legacy row whose identity is NULL or empty stays visible in the
            # read-only list but cannot be edited: _write looks it up by that
            # identity, and WHERE id = NULL matches nothing. Skipping it here
            # keeps the batch applicable instead of failing the whole apply.
            continue
        if (explicit and identity not in explicit) or identity in excluded:
            continue
        if explicit and explicit[identity] != before["revision"]:
            raise MemoryEditError(
                "A selected memory changed. Refresh and preview again.", "stale_memory_preview", 409
            )
        matched += 1
        size += len(_json(before).encode())
        _check_selection_size(matched, size)
        digest.update(_json((identity, before["revision"])).encode())
        if before.get("removed") and operation["type"] in {"forget", "replace_text"}:
            # Listed for its pending proposal: only a single-record review changes it.
            continue
        after = _after(store, before, operation)
        # A restore of a removed record closes every proposal pending on it, as a set does.
        if operation["type"] == "set" or before.get("removed"):
            pending = store.db.execute(
                "SELECT id FROM memory_revisions WHERE record_id = ? AND status = 'conflict' "
                "AND base_revision = ? ORDER BY id",
                (before["metadata"]["record_id"], before["metadata"]["revision"]),
            ).fetchall()
            # A proposal arriving after review must not be silently dismissed.
            digest.update(_json([row["id"] for row in pending]).encode())
            # How many proposals a removed record's review closes, for the page to check.
            if before.get("removed"):
                before["metadata"]["pending_conflicts"] = len(pending)
            if operation["type"] == "set" and pending and after == before:
                after = dict(after, _resolution=True)
        if before.get("removed") and after is not None and not after.get("_resolution"):
            _require_identity_free(store, before["metadata"]["record_id"])
        if after != before:
            changes.append((before, after))
    if explicit and matched != len(explicit):
        raise MemoryEditError(
            "A selected memory is no longer active. Refresh and preview again.",
            "stale_memory_preview",
            409,
        )
    if operation["type"] in {"set", "restore"} and matched != 1:
        raise MemoryEditError("Single-record correction requires exactly one memory.")
    return digest.hexdigest(), matched, changes


def _encode(payload: dict, secret: bytes) -> str:
    data = base64.urlsafe_b64encode(_json(payload).encode()).rstrip(b"=")
    signature = hmac.new(secret, data, hashlib.sha256).hexdigest().encode()
    return (data + b"." + signature).decode()


def _preview_offset(value: Any) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < 0
        or value >= MAX_BATCH_ROWS
        or value % PREVIEW_ROWS
    ):
        raise MemoryEditError(
            "Preview offset must identify a 25-record page.",
            "invalid_memory_preview_offset",
            400,
        )
    return value


def _operation_label(after: dict | None) -> str:
    """Name what one change does: drop the record, review its pending proposals
    without touching the content, bring back a saved version, or replace the content."""
    if after is None:
        return "forget"
    if after.get("_resolution"):
        return "resolve"
    if after.get("_restore"):
        return "restore"
    return "correct"


def _preview_response(
    token: str,
    expires: int,
    matched: int,
    changes: list,
    offset: int,
) -> dict:
    return {
        "preview_id": token,
        "expires_at": datetime.fromtimestamp(expires, timezone.utc).isoformat(),
        "matched_count": matched,
        "changed_count": len(changes),
        "unchanged_count": matched - len(changes),
        "entries": [
            {
                "before": before,
                "after": (
                    {
                        key: value
                        for key, value in after.items()
                        if key not in {"_resolution", "_restore"}
                    }
                    if after is not None
                    else None
                ),
                "operation": _operation_label(after),
            }
            for before, after in changes[offset : offset + PREVIEW_ROWS]
        ],
        "preview_offset": offset,
        "preview_limit": PREVIEW_ROWS,
        "preview_has_more": offset + PREVIEW_ROWS < len(changes),
        "warnings": [],
    }


def preview_edit(store: Any, store_name: str, secret: bytes, body: dict) -> dict:
    paging = "preview_id" in body
    if paging:
        if set(body) - {"store", "preview_id", "offset"}:
            raise MemoryEditError(
                "Preview pages use only the signed preview and page offset.",
                "invalid_memory_preview_page",
                400,
            )
        payload = _decode(body.get("preview_id"), secret, store_name)
        selection, operation = payload["selection"], payload["operation"]
        offset = _preview_offset(body.get("offset"))
    else:
        selection, operation = _selection(body.get("selection")), _operation(body.get("operation"))
        offset = 0
    with store._db_lock:
        digest, matched, changes = _collect(store, selection, operation)
    if paging:
        if digest != payload["digest"]:
            raise MemoryEditError(
                "The matching memories changed. Review a fresh preview before applying.",
                "stale_memory_preview",
                409,
            )
        if offset and offset >= len(changes):
            raise MemoryEditError(
                "That preview page does not exist.",
                "invalid_memory_preview_offset",
                400,
            )
        token, expires = body["preview_id"], payload["expires"]
    else:
        expires = int(time.time()) + PREVIEW_TTL
        token = _encode(
            {
                "store": store_name,
                "selection": selection,
                "operation": operation,
                "digest": digest,
                "expires": expires,
            },
            secret,
        )
    return _preview_response(token, expires, matched, changes, offset)


def _decode(token: Any, secret: bytes, store_name: str) -> dict:
    try:
        if not isinstance(token, str) or len(token) > 256000:
            raise ValueError()
        data, signature = token.encode().rsplit(b".", 1)
        if not hmac.compare_digest(
            hmac.new(secret, data, hashlib.sha256).hexdigest().encode(), signature
        ):
            raise ValueError()
        payload = json.loads(base64.urlsafe_b64decode(data + b"=" * (-len(data) % 4)))
        if payload["store"] != store_name:
            raise ValueError()
    except (ValueError, TypeError, KeyError):
        raise MemoryEditError(
            "This preview is invalid. Generate a new preview.", "invalid_memory_preview", 400
        ) from None
    if payload["expires"] < time.time():
        raise MemoryEditError(
            "This preview expired. Preview your edits again.", "expired_memory_preview", 409
        )
    return payload


def _write(store: Any, before: dict, after: dict | None, now: str) -> None:
    from kiro_crew.memory_record_metadata import sync_record
    from kiro_crew.vector_memory import _lesson_scope

    episode = before["kind"] == "episode"
    lineage = store._lineage
    relation = (
        memory_schema.episodic_relation(lineage)
        if episode
        else memory_schema.semantic_relation(lineage)
    )
    guard = (
        memory_schema.episodic_guard(lineage) if episode else memory_schema.semantic_guard(lineage)
    )
    identity = "id" if episode else "key"
    record_id = before["id"]
    crew = lineage == memory_schema.LINEAGE_CREW
    read_relation = "episodic_memories" if episode else "semantic_memory"
    physical_before = dict(
        store.db.execute(
            f"SELECT * FROM {read_relation} WHERE {identity} = ?", (record_id,)
        ).fetchone()
    )
    resolving = bool(after and after.get("_resolution"))
    if resolving:
        pass  # Explicit review preserves the current content, source and embedding.
    elif after is None:
        store.db.execute(
            f"UPDATE {relation} SET is_deleted = 1 WHERE {identity} = ?{guard}", (record_id,)
        )
    elif episode:
        extra = ", source = 'user_explicit', updated_at = ?" if crew else ""
        params: tuple = (after["text"], now, record_id) if crew else (after["text"], record_id)
        store.db.execute(
            f"UPDATE {relation} SET text = ?, embedding = NULL{extra} WHERE id = ?{guard}", params
        )
    else:
        extra = ", text = ?" if crew else ""
        params = (after["value_json"], now)
        if crew:
            params += (after["value_json"],)
        if crew and physical_before["is_deleted"]:
            # As _SEMANTIC_UPSERT_CREW does: a row brought back keeps none of the
            # forgotten row's attribution, and this owner write stamps none but the
            # scope axis a lesson's repo_scope projects, as write_lesson stamps it.
            extra += ", scope = ?, surface = '', crew = '', session_key = '', derived_from = ''"
            lesson = record_id.startswith("lesson.")
            scope = _lesson_scope(json.loads(after["value_json"])) if lesson else None
            params += (scope or "",)
        # An owner write: it also brings back a removed record (one reached for review).
        store.db.execute(
            f"UPDATE {relation} SET value_json = ?, confidence = 1.0, source = 'user_explicit', "
            f"updated_at = ?, embedding = NULL, is_deleted = 0{extra} WHERE key = ?{guard}",
            params + (record_id,),
        )
    operation = _operation_label(after)
    # The events log spells a dropped record "delete"; the revision history
    # spells the same change "forget".
    event_type = "delete" if after is None else operation
    store.db.execute(
        "INSERT INTO memory_events (event_type, memory_type, memory_key, old_value, new_value, source, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            event_type,
            "episodic" if episode else "semantic",
            record_id,
            before["text"],
            after["text"] if after else None,
            "user_explicit",
            now,
        ),
    )
    physical_after = dict(
        store.db.execute(
            f"SELECT * FROM {read_relation} WHERE {identity} = ?", (record_id,)
        ).fetchone()
    )
    sync_record(
        store.db,
        kind=before["kind"],
        record_id=record_id,
        before=physical_before,
        after=physical_after,
        source="user_explicit",
        now=now,
        operation=operation,
        force_revision=resolving,
        limit_v1_history=store.algorithm_version == "v1",
    )


def apply_edit(store: Any, store_name: str, secret: bytes, token: Any) -> dict:
    payload = _decode(token, secret, store_name)
    receipt_key = "bulk_edit_receipt:" + hashlib.sha256(token.encode()).hexdigest()
    with store._db_lock:
        store.db.execute("BEGIN IMMEDIATE")
        try:
            receipt = store.db.execute(
                "SELECT value FROM memory_meta WHERE key = ?", (receipt_key,)
            ).fetchone()
            if receipt is not None:
                store.db.rollback()
                return json.loads(receipt["value"])
            digest, _, changes = _collect(store, payload["selection"], payload["operation"])
            if digest != payload["digest"]:
                raise MemoryEditError(
                    "The matching memories changed. Review a fresh preview before applying.",
                    "stale_memory_preview",
                    409,
                )
            now = datetime.now(timezone.utc).isoformat()
            for before, after in changes:
                _write(store, before, after, now)
            result = {"ok": True, "changed_count": len(changes)}
            store.db.execute(
                "INSERT INTO memory_meta (key, value, updated_at) VALUES (?, ?, ?)",
                (receipt_key, _json(result), now),
            )
            cutoff = datetime.fromtimestamp(time.time() - PREVIEW_TTL, timezone.utc).isoformat()
            store.db.execute(
                "DELETE FROM memory_meta WHERE key GLOB 'bulk_edit_receipt:*' AND updated_at < ?",
                (cutoff,),
            )
            store.db.commit()
        except Exception:
            store.db.rollback()
            raise
        if any(
            before["kind"] == "episode" and not (after and after.get("_resolution"))
            for before, after in changes
        ):
            store.invalidate_episode_content()
        if any(
            before["kind"] != "episode" and not (after and after.get("_resolution"))
            for before, after in changes
        ):
            # A fact/directive edit runs UPDATE semantic_memory on this store's
            # own connection, which never moves data_version and does not bump
            # the write-time generation, so the resident scoring snapshot must
            # be dropped here or it keeps ranking the stale/tombstoned row.
            store.invalidate_semantic_content()
    return result
