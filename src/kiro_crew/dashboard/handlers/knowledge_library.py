"""Browsing and editing the library: namespaces, items, entities and the graph.

The source-first list view's routes (``/api/knowledge/items`` paged within a
source, ``/source-counts``), one item's read, edit, delete and content, the entity
and graph reads, and the library statistics.

Served through :mod:`kiro_crew.dashboard.handlers.knowledge`, which callers and tests import
and patch; this module never imports it.
"""

from __future__ import annotations

import asyncio
import math
from datetime import date, datetime
from functools import partial

from aiohttp import web

from kiro_crew._sqlite_compat import fts5_segment_for_index
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard.handlers._shared import (
    read_bounded_json,
    require_owner_for_dashboard_caller,
)
from kiro_crew.dashboard.handlers.knowledge_access import (
    _audited_write,
    _sel_log,
    _store,
    caller_hides_source,
    caller_scope,
    hidden_item_refusal,
    page_scope,
)
from kiro_crew.executors import run_in_embed_pool
from kiro_crew.knowledge import audience
from kiro_crew.knowledge.audience import hidden_item_sql
from kiro_crew.knowledge.retrieval import (
    DEFAULT_GRAPH_RRF_WEIGHT,
    DEFAULT_KEYWORD_RRF_WEIGHT,
    DEFAULT_SEARCH_WEIGHTS,
    SEARCH_WEIGHT_MAX,
    SEARCH_WEIGHT_MIN,
    VECTOR_RRF_WEIGHT,
    HybridRetriever,
    read_search_weights,
    vector_leg,
)
from kiro_crew.knowledge.search_preview import raw_search_weights
from kiro_crew.validation import clamp_query_offset

# ---------- Namespaces ----------


def _namespace_rows(store, scope: audience.Scope = audience.EVERYTHING) -> list:
    """Namespace item counts, in one off-loop take.

    Sync on purpose: this is a full GROUP BY over ``items``, which grows without
    bound, and the Library polls it. The caller dispatches this to a worker
    thread; ``store.db`` is thread-local, so the thread gets its own connection.
    """
    cond, params = hidden_item_sql("items", scope)
    return store.db.execute(
        "SELECT namespace, COUNT(*) as count FROM items WHERE status = 'active' "  # noqa: S608
        f"AND NOT {cond} GROUP BY namespace ORDER BY count DESC",
        params,
    ).fetchall()


async def list_namespaces(request: web.Request) -> web.Response:
    """GET /api/knowledge/namespaces -- all namespaces with item counts."""
    owner_denied = await require_owner_for_dashboard_caller(request, "knowledge.namespaces.read")
    if owner_denied is not None:
        return owner_denied
    store = _store(request)
    rows = await asyncio.to_thread(_namespace_rows, store, await caller_scope(request))
    return web.json_response(
        [{"name": r["namespace"] or "default", "count": r["count"]} for r in rows]
    )


# ---------- Items ----------


def _attach_file_paths(
    store,
    items: list[dict],
    scope_source: str | None = None,
    scope: audience.Scope = audience.EVERYTHING,
) -> None:
    """Attach _file_path to items for sub-grouping in the Sources UI.

    Folder/vault sources group by file path (from folder_file_state); the
    aggregate ``artifact`` source groups per-artifact, labelled with the
    artifact name (from artifact_item_state, falling back to the slug).

    Under a source scope the labels come from THAT source's state only: an item
    it holds by location is owned elsewhere, and the owner's file name is not
    this source's. Such an item gets this source's label when its state lists
    it, and none otherwise."""
    if scope:
        # Select readable sources before their file or artifact labels enter the page-wide map.
        audience.cite_readable_holders(store.db, items, scope)
    if scope_source and scope_source != _NO_SOURCE:
        source_ids = {scope_source}
    else:
        source_ids = {i["source_id"] for i in items if i.get("source_id")}
    if not source_ids:
        return
    ph = ",".join("?" * len(source_ids))
    folder_sids = {
        r["id"]
        for r in store.db.execute(
            f"SELECT id FROM sources WHERE id IN ({ph}) AND source_type IN ('local_folder', 'obsidian_vault')",  # noqa: S608
            list(source_ids),
        ).fetchall()
    }
    artifact_sids = {
        r["id"]
        for r in store.db.execute(
            f"SELECT id FROM sources WHERE id IN ({ph}) AND source_type = 'artifact'",  # noqa: S608
            list(source_ids),
        ).fetchall()
    }
    if not folder_sids and not artifact_sids:
        return
    # Bound here rather than at module level, so the handlers facade, which
    # serves every module-level name of this module, gains no name.
    from kiro_crew.knowledge.retrieval import _state_rows_naming

    # Build item_id -> group-label reverse map from the state rows naming this
    # page's items only, so a page costs its own rows, not the source's size.
    page_ids = [i["id"] for i in items]
    item_to_file: dict[str, str] = {}
    # Folder/vault sources: group label is the file path.
    for row, item_id in _state_rows_naming(
        store.db, "folder_file_state", ("file_path",), "file_path", list(folder_sids), page_ids
    ):
        item_to_file[item_id] = row["file_path"]
    # Aggregate artifact source: group label is the artifact name (fallback slug).
    for row, item_id in _state_rows_naming(
        store.db, "artifact_item_state", ("slug", "name"), "slug", list(artifact_sids), page_ids
    ):
        item_to_file[item_id] = row["name"] or row["slug"]
    # Attach to items
    for item in items:
        fp = item_to_file.get(item["id"])
        if fp:
            item["_file_path"] = fp


_NO_SOURCE = "__none__"

# Candidate-pool escalation for a filtered hybrid search: start here, then
# double until retrieval is exhausted (a type/status/namespace filter also stops
# once the page is filled). Capped so a pathological corpus cannot
# turn one request into an unbounded scan.
# Ids bound per `IN (...)` statement. Comfortably under the 999-variable floor
# of older SQLite builds (SQLITE_MAX_VARIABLE_NUMBER).
_SQLITE_VARIABLE_CHUNK = 500

_SCOPED_SEARCH_START = 200
_SCOPED_SEARCH_MAX = 20000


async def _scoped_search(
    retriever, q: str, limit: int, status: str | None, scope: audience.Scope
) -> list[dict]:
    """One ranked search on the embed pool, passing ``scope`` only when it filters."""
    if scope:
        return await run_in_embed_pool(retriever.search, q, limit=limit, status=status, scope=scope)
    return await run_in_embed_pool(retriever.search, q, limit=limit, status=status)


async def _search_until_exhausted(
    retriever, q: str, limit: int, status: str | None, scope: audience.Scope = audience.EVERYTHING
) -> list[dict]:
    """Retrieve hybrid-search candidates until the retriever runs out.

    A source scope is applied *after* ranking, so a fixed window can hide every
    matching item behind higher-ranked hits from other sources. Growing the
    window until the retriever returns fewer rows than requested means the
    caller has seen the whole ranking, so its filtered count is the true total.
    ``status`` is passed to the retriever (``None`` searches every status).
    """
    want = max(limit * 3, _SCOPED_SEARCH_START)
    results: list[dict] = []
    while True:
        results = await _scoped_search(retriever, q, want, status, scope)
        # Short read means the ranking is exhausted; nothing further to fetch.
        if len(results) < want or want >= _SCOPED_SEARCH_MAX:
            return results
        want = min(want * 2, _SCOPED_SEARCH_MAX)


#: An item a source holds: it owns it, or it is a location of it after a
#: duplicate collapse (`source_locations`). Binds the source id twice. The
#: same union `source_counts` counts, so a source's list matches its badge.
#: One rowid set built through the two source indexes, so the count and the
#: page read the source's own rows: an `i.source_id = ? OR EXISTS (...)` test
#: scans every item in the library.
_HELD_BY_SOURCE = (
    "i.rowid IN (SELECT rowid FROM items WHERE source_id = ? "
    "UNION SELECT it.rowid FROM source_locations sl JOIN items it ON it.id = sl.item_id "
    "WHERE sl.source_id = ?)"
)


def _located_item_ids(store, source_id: str) -> frozenset[str]:
    """Ids of the items `source_id` holds by location rather than ownership."""
    rows = store.db.execute(
        "SELECT item_id FROM source_locations WHERE source_id = ?", (source_id,)
    ).fetchall()
    return frozenset(r["item_id"] for r in rows)


def _matches_source(item: dict, source_id: str, located: frozenset[str] = frozenset()) -> bool:
    """True when `source_id` holds `item`: it owns it, or `item` is in `located`
    (the items the source is a location of). The `__none__` sentinel matches
    items with no source (NULL or empty string), mirroring how the list view
    groups sourceless items into a single 'No source' bucket."""
    own = item.get("source_id")
    if source_id == _NO_SOURCE:
        return not own
    return own == source_id or item.get("id") in located


def _load_items_by_id(store, item_ids: list[str]) -> dict[str, dict]:
    """Batch-load and serialize items by id, keyed by id.

    Chunked because a source-scoped hybrid search escalates its candidate pool:
    binding 20k ids into a single `IN (...)` exceeds SQLITE_MAX_VARIABLE_NUMBER
    (999 on older builds) and fails the request with "too many SQL variables".

    Runs off the event loop: both the SELECT and the per-row serialization can be
    large enough to stall the gateway if run inline.
    """
    out: dict[str, dict] = {}
    for start in range(0, len(item_ids), _SQLITE_VARIABLE_CHUNK):
        chunk = item_ids[start : start + _SQLITE_VARIABLE_CHUNK]
        placeholders = ",".join("?" * len(chunk))
        rows = store.db.execute(
            f"SELECT * FROM items WHERE id IN ({placeholders})",  # noqa: S608
            chunk,
        ).fetchall()
        for row in rows:
            out[row["id"]] = store._serialize_item(row)
    return out


# The list's orders. The default groups by source; a date order sorts by the day
# the item was added (``created_at``), as the instant the stamp names, so a stamp
# written while the local clock repeats an hour still sorts after the earlier one.
# ``julianday`` rounds a fraction to milliseconds, so it reads the stamp without
# its ``.ffffff`` (an exact second, offset applied) and the six digits order inside
# that second. A stamp with no offset, written by an older build, is local time,
# so ``'utc'`` converts it. Each ends on the rowid, so rows that tie keep one order
# whatever plan SQLite picks and page edges stay stable.
_HAS_FRACTION = "substr(i.created_at, 20, 1) = '.'"
_ADDED_SECOND = (
    "julianday(substr(i.created_at, 1, 19) || CASE WHEN "
    f"{_HAS_FRACTION} THEN substr(i.created_at, 27) ELSE substr(i.created_at, 20) END, "
    "CASE WHEN substr(i.created_at, 20) GLOB '*[-+Z]*' THEN '+0 days' ELSE 'utc' END)"
)
_ADDED_MICROS = f"CASE WHEN {_HAS_FRACTION} THEN substr(i.created_at, 21, 6) ELSE '000000' END"
_SOURCE_ORDER = "s.updated_at DESC, i.chunk_index ASC, i.rowid ASC"
_DATE_ORDER = {
    "newest": f"{_ADDED_SECOND} DESC, {_ADDED_MICROS} DESC, i.rowid DESC",
    "oldest": f"{_ADDED_SECOND} ASC, {_ADDED_MICROS} ASC, i.rowid ASC",
}


def _added_instant(item: dict) -> float:
    """The instant an item's ``created_at`` names, the key ``_DATE_ORDER`` sorts by.

    A stamp with no offset, written by an older build, reads as local time, as
    ``_ADDED_SECOND`` reads it; an unreadable one sorts first, as SQL's NULL does.
    """
    try:
        return datetime.fromisoformat(item.get("created_at") or "").timestamp()
    except (TypeError, ValueError, OverflowError, OSError):
        return float("-inf")


def _is_day(value: str) -> bool:
    """True for a calendar day spelled ``YYYY-MM-DD``, the prefix ``created_at`` carries."""
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _added_within(item: dict, added_from: str, added_to: str) -> bool:
    """True when the item's added day is inside the inclusive range (an empty bound is open)."""
    day = (item.get("created_at") or "")[:10]
    return (not added_from or day >= added_from) and (not added_to or day <= added_to)


def _items_page(
    store,
    where_clause: str,
    params: list,
    limit: int,
    offset: int,
    order_by: str,
    scope_source: str | None = None,
    scope: audience.Scope = audience.EVERYTHING,
) -> tuple[int, list[dict]]:
    """One page of the item listing, with its total, in one off-loop take.

    Sync on purpose: an unscoped COUNT is a full scan over ``items``, which
    grows without bound, and ``_attach_file_paths`` adds two more queries plus
    the row serialization. The total and the page are separate reads on an autocommit
    connection, so a concurrent insert can make the total disagree with the rows
    by one page-worth; one take removes the suspensions between them, not the
    disagreement. The caller dispatches this to a worker thread; ``store.db``
    is thread-local, so the thread gets its own connection.
    """
    total = store.db.execute(
        f"SELECT COUNT(*) FROM items i WHERE {where_clause}", params  # noqa: S608
    ).fetchone()[0]
    rows = store.db.execute(
        f"SELECT i.* FROM items i LEFT JOIN sources s ON i.source_id = s.id WHERE {where_clause} ORDER BY {order_by} LIMIT ? OFFSET ?",  # noqa: S608, E501
        [*params, limit, offset],
    ).fetchall()
    items = [store._serialize_item(r) for r in rows]
    _attach_file_paths(store, items, scope_source, scope)
    return total, items


async def list_items(request: web.Request) -> web.Response:
    """GET /api/knowledge/items -- list/search with pagination."""
    owner_denied = await require_owner_for_dashboard_caller(request, "knowledge.items.read")
    if owner_denied is not None:
        return owner_denied
    store = _store(request)
    q = request.query.get("q")
    item_type = request.query.get("type")
    status = request.query.get("status")
    namespace = request.query.get("namespace")
    # Scope the page to a single source. The list view pages *within* a source
    # group, so its pager math must see that source's total, not the global one.
    # The sentinel "__none__" selects items with no source at all.
    source_id = request.query.get("source_id")
    sort = request.query.get("sort") or ""
    added_from = request.query.get("added_from") or ""
    added_to = request.query.get("added_to") or ""
    try:
        page = max(1, int(request.query.get("page", 1)))
        limit = min(100, max(1, int(request.query.get("limit", 20))))
    except ValueError:
        return web.json_response({"error": "invalid page/limit"}, status=400)
    if (sort and sort not in _DATE_ORDER) or not all(
        _is_day(d) for d in (added_from, added_to) if d
    ):
        return web.json_response(
            {"error": "invalid sort/added_from/added_to", "code": "invalid_query_params"},
            status=400,
        )
    # The audience picker: Global, one bot's own, or (absent) every source.
    view, view_refusal = await page_scope(request)
    if view_refusal is not None:
        return view_refusal
    caller_view = await caller_scope(request)
    if source_id and await caller_hides_source(request, source_id):
        return web.json_response({"items": [], "total": 0, "page": page, "limit": limit})

    if q:
        # Use hybrid search: FTS5 keyword + graph traversal + optional vector + RRF fusion.
        # The availability probe and retriever.search (its blocking query embed)
        # both occupy the shared in-process model — run off-loop, mirroring
        # search_for_context in ``knowledge_agent_context``.
        weights = read_search_weights(await asyncio.to_thread(KiroCrewConfig.load))
        embedder = request.app.get("knowledge_embedder")
        if weights[2] > 0.0 and embedder is not None:
            available = await embedder.is_available_async()
            embed_fn, embed_sig = vector_leg(embedder if available else None)
        else:
            embed_fn, embed_sig = None, None
        retriever = (
            HybridRetriever(store, embedder=embed_fn, embed_sig=embed_sig)
            if weights == DEFAULT_SEARCH_WEIGHTS
            else HybridRetriever(store, embedder=embed_fn, embed_sig=embed_sig, weights=weights)
        )
        # mc-embed bulkhead: the search's query embed blocks on the shared model.
        # The retriever ranks globally, so post-retrieval filtering can discard
        # an unbounded share of any fixed window: if enough higher-ranked hits
        # belong to other sources, a scoped search would report zero matches and
        # later pages could never reach the real ones. Under a source scope,
        # escalate the candidate pool until retrieval is exhausted (it returns
        # fewer rows than asked for), which makes the scoped total exact.
        offset = (page - 1) * limit
        located: frozenset[str] = frozenset()
        if source_id and source_id != _NO_SOURCE:
            located = await asyncio.to_thread(_located_item_ids, store, source_id)

        async def _ranked_matches(results: list[dict]) -> list[dict]:
            # Batch fetch all candidate items (avoid N+1). The candidate pool
            # can escalate, so this query and the row serialization can both be
            # large: run them in a worker thread rather than on the event loop.
            # `store.db` is a thread-local property, so the thread gets its own
            # connection.
            result_ids = [r["id"] for r in results]
            items_by_id = await asyncio.to_thread(_load_items_by_id, store, result_ids)
            matches = []
            for r in results:
                item = items_by_id.get(r["id"])
                if not item:
                    continue
                if status and item.get("status") != status:
                    continue
                if item_type and item.get("item_type") != item_type:
                    continue
                if namespace and item.get("namespace") != namespace:
                    continue
                if source_id and not _matches_source(item, source_id, located):
                    continue
                if not _added_within(item, added_from, added_to):
                    continue
                item["_score"] = r["score"]
                item["_match_type"] = r["match_type"]
                matches.append(item)
            return matches

        # The status filter goes into retrieval too, so every leg ranks only
        # that status, and "All statuses" (no status) searches every status.
        # Agent search keeps the retriever's "active" default.
        search_status = status or None
        if source_id:
            filtered = await _ranked_matches(
                await _search_until_exhausted(retriever, q, limit, search_status, view)
            )
        else:
            # type/status/namespace are post-ranking filters too, but the
            # dashboard sends status=active on every search, so exhausting the
            # ranking for them would make every search pay the full escalation.
            # Start from the cheap limit * 3 window and widen it only while the
            # filter leaves the requested page short and retrieval still has
            # rows: a narrow filter finds its matches, and a filter most hits
            # pass costs one retriever call, as an unfiltered search does.
            want = limit * 3
            # A date order re-sorts the whole window, so its size must not
            # depend on the page asked for, or pages would slice different orders.
            need = want if sort else max(want, offset + limit)
            narrowed = bool(item_type or status or namespace or added_from or added_to)
            while True:
                results = await _scoped_search(retriever, q, want, search_status, view)
                filtered = await _ranked_matches(results)
                if (
                    not narrowed
                    or len(filtered) >= need
                    or len(results) < want
                    or want >= _SCOPED_SEARCH_MAX
                ):
                    break
                want = min(max(want * 2, _SCOPED_SEARCH_START), _SCOPED_SEARCH_MAX)
        if sort:
            # Stable, so items added at the same moment keep their relevance order.
            filtered.sort(key=_added_instant, reverse=sort == "newest")
        total = len(filtered)
        items = filtered[offset : offset + limit]
        await asyncio.to_thread(_attach_file_paths, store, items, source_id, caller_view)
        return web.json_response({"items": items, "total": total, "page": page, "limit": limit})
    else:
        where: list[str] = ["1=1"]
        params: list[object] = []
        if item_type:
            where.append("i.item_type = ?")
            params.append(item_type)
        if status:
            where.append("i.status = ?")
            params.append(status)
        if namespace:
            where.append("i.namespace = ?")
            params.append(namespace)
        if source_id == _NO_SOURCE:
            where.append("(i.source_id IS NULL OR i.source_id = '')")
        elif source_id:
            # What the source HOLDS, as `source_counts` counts it: owned items
            # plus items it is a location of after a duplicate collapse.
            where.append(_HELD_BY_SOURCE)
            params.extend((source_id, source_id))
        if added_from:
            where.append("substr(i.created_at, 1, 10) >= ?")
            params.append(added_from)
        if added_to:
            where.append("substr(i.created_at, 1, 10) <= ?")
            params.append(added_to)
        if view:
            hidden_sql, hidden_params = hidden_item_sql("i", view)
            where.append(f"NOT {hidden_sql}")
            params.extend(hidden_params)
        where_clause = " AND ".join(where)
        # The derived offset is bound as a SQLite parameter below, so it takes
        # the same ceiling every offset-binding route applies; the search branch
        # above slices a Python list and needs none.
        offset = clamp_query_offset((page - 1) * limit)
        total, items = await asyncio.to_thread(
            _items_page,
            store,
            where_clause,
            params,
            limit,
            offset,
            _DATE_ORDER.get(sort, _SOURCE_ORDER),
            source_id,
            caller_view,
        )
        return web.json_response({"items": items, "total": total, "page": page, "limit": limit})


def _parse_preview_weight(raw: object, name: str, default: float) -> float:
    if raw is None:
        return default
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        raise TypeError(f"{name} must be a number")
    try:
        val = float(raw)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{name} must be a number") from exc
    if not math.isfinite(val):
        raise ValueError(f"{name} must be finite")
    if val < SEARCH_WEIGHT_MIN or val > SEARCH_WEIGHT_MAX:
        raise ValueError(f"{name} must be between {SEARCH_WEIGHT_MIN} and {SEARCH_WEIGHT_MAX}")
    return val


_PREVIEW_SEARCH_MAX_BYTES = 16_384


async def preview_search(request: web.Request) -> web.Response:
    """POST /api/knowledge/search/preview — compare baseline vs draft RRF weights."""
    denied = await require_owner_for_dashboard_caller(request, "knowledge.search.preview")
    if denied is not None:
        return denied
    body, err = await read_bounded_json(request, max_bytes=_PREVIEW_SEARCH_MAX_BYTES)
    if err is not None:
        return err
    if not isinstance(body, dict):
        return web.json_response(
            {"error": "JSON object required", "code": "invalid_json_object"}, status=400
        )
    query = str(body.get("query") or "").strip()
    if not query:
        return web.json_response(
            {"error": "query is required", "code": "missing_query"}, status=400
        )
    raw_limit = body.get("limit", 10)
    if isinstance(raw_limit, bool) or not isinstance(raw_limit, int):
        return web.json_response(
            {"error": "limit must be an integer", "code": "invalid_limit"}, status=400
        )
    limit = max(1, min(50, raw_limit))
    raw_weights = body.get("weights")
    if raw_weights is None:
        raw_weights = {}
    if not isinstance(raw_weights, dict):
        return web.json_response(
            {"error": "weights must be an object", "code": "invalid_weights"}, status=400
        )
    cfg = await asyncio.to_thread(KiroCrewConfig.load)
    base_raw = raw_search_weights(cfg)
    try:
        kw_w = _parse_preview_weight(raw_weights.get("keyword"), "keyword", base_raw[0])
        gr_w = _parse_preview_weight(raw_weights.get("graph"), "graph", base_raw[1])
        vec_w = _parse_preview_weight(raw_weights.get("semantic"), "semantic", base_raw[2])
    except (TypeError, ValueError) as exc:
        return web.json_response({"error": str(exc), "code": "invalid_search_weight"}, status=400)
    if kw_w + gr_w + vec_w <= 0.0:
        return web.json_response(
            {
                "error": "at least one search weight must be greater than 0",
                "code": "all_search_weights_zero",
            },
            status=400,
        )
    store = _store(request)
    embedder = request.app.get("knowledge_embedder")
    needs_vector = base_raw[2] > 0.0 or vec_w > 0.0
    available = needs_vector and bool(embedder) and await embedder.is_available_async()
    scope, view_refusal = await page_scope(request)
    if view_refusal is not None:
        return view_refusal

    def _run_preview() -> dict:
        embed_fn, embed_sig = vector_leg(embedder) if available else (None, None)
        retriever = HybridRetriever(
            store, embedder=embed_fn, embed_sig=embed_sig, weights=base_raw
        )
        return retriever.preview_search(
            query,
            limit=limit,
            status="active",
            scope=scope,
            baseline_weights=base_raw,
            proposed_weights=(kw_w, gr_w, vec_w),
        )

    result = await run_in_embed_pool(_run_preview)
    result["defaults"] = {
        "keyword": DEFAULT_KEYWORD_RRF_WEIGHT,
        "graph": DEFAULT_GRAPH_RRF_WEIGHT,
        "semantic": VECTOR_RRF_WEIGHT,
    }
    return web.json_response(result)


def _item_detail(store, item_id: str) -> dict | None:
    """One item with its entities, relations and locations, in one off-loop take.

    ``None`` when the item is absent, which is how the handler answers 404.

    Sync on purpose: the queries fan out per mentioned entity -- one lookup and
    one relations statement each -- so a contended connection multiplies
    its busy wait by the item's entity count. The caller dispatches this to a
    worker thread; ``store.db`` is thread-local, so the thread gets its own
    connection.
    """
    item = store.get_item(item_id)
    if not item:
        return None

    mentions = store.db.execute(
        "SELECT entity_id, context FROM mentions WHERE item_id = ?", (item_id,)
    ).fetchall()
    entity_ids = [m["entity_id"] for m in mentions]
    entities = []
    for eid in entity_ids:
        row = store.db.execute("SELECT * FROM entities WHERE id = ?", (eid,)).fetchone()
        if row:
            entities.append(dict(row))

    relations = []
    seen_ids = set()
    for eid in entity_ids:
        # Both ends' names come with the relation, so a hub entity's thousands of
        # relations cost one statement, not two name lookups each.
        for row in store.db.execute(
            "SELECT r.*, src.name AS source_name, tgt.name AS target_name "
            "FROM entity_relations r "
            "LEFT JOIN entities src ON src.id = r.source_id "
            "LEFT JOIN entities tgt ON tgt.id = r.target_id "
            "WHERE r.source_id = ? OR r.target_id = ?",
            (eid, eid),
        ):
            r = dict(row)
            if r["id"] not in seen_ids:
                seen_ids.add(r["id"])
                # entities.name is NOT NULL, so a null name means the end has no
                # entity row; it is shown by its id.
                if r["source_name"] is None:
                    r["source_name"] = r["source_id"]
                if r["target_name"] is None:
                    r["target_name"] = r["target_id"]
                relations.append(r)

    locations = [
        dict(r)
        for r in store.db.execute(
            "SELECT sl.*, s.name AS source_name, s.source_type FROM source_locations sl "
            "LEFT JOIN sources s ON s.id = sl.source_id WHERE sl.item_id = ?",
            (item_id,),
        )
    ]
    # Each citation names its document: the file (or artifact) of that location's
    # own source, so a chunk with no section title is not shown by a source id.
    # One lookup per distinct source; a source holds an item's file once.
    label_by_source: dict[str, str] = {}
    for sid in {loc["source_id"] for loc in locations}:
        probe = {"id": item_id, "source_id": sid}
        _attach_file_paths(store, [probe], sid)
        if probe.get("_file_path"):
            label_by_source[sid] = probe["_file_path"]
    for loc in locations:
        if loc["source_id"] in label_by_source:
            # An artifact's label is a display name, not a path: a "/" in it is text.
            key = "artifact_name" if loc["source_type"] == "artifact" else "file_path"
            loc[key] = label_by_source[loc["source_id"]]

    return {**item, "entities": entities, "relations": relations, "source_locations": locations}


async def get_item(request: web.Request) -> web.Response:
    """GET /api/knowledge/items/{id} -- single item with entities, relations, source_locations."""
    owner_denied = await require_owner_for_dashboard_caller(request, "knowledge.item.read")
    if owner_denied is not None:
        return owner_denied
    if (unseen := await hidden_item_refusal(request, request.match_info["id"])) is not None:
        return unseen
    store = _store(request)
    detail = await asyncio.to_thread(_item_detail, store, request.match_info["id"])
    if detail is None:
        return web.json_response({"error": "not found", "code": "not_found"}, status=404)
    scope = await caller_scope(request)
    if scope:
        detail = await asyncio.to_thread(_readable_detail, store, detail, scope)
    return web.json_response(detail)


def _encodable(value) -> bool:
    """True when every string in ``value`` (a list or dict walked) is valid UTF-8."""
    if isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            return False
        return True
    if isinstance(value, dict):
        return all(_encodable(k) and _encodable(v) for k, v in value.items())
    if isinstance(value, list):
        return all(_encodable(v) for v in value)
    return True


def _readable_detail(store, detail: dict, scope: audience.Scope) -> dict:
    """*detail* without what another bot's documents put there.

    An entity, a relation and a holder stay only when the reader may see them
    (``knowledge/audience.py``), and an entity keeps its own text only when no
    hidden document mentions it.
    """
    entities = audience.visible_entities(store.db, scope)
    relations = {r["id"] for r in audience.readable_relation_rows(store.db, scope, set(entities))}
    hidden = scope.source_ids(store.db)
    cited = {"id": detail["id"], "source_id": detail.get("source_id")}
    audience.cite_readable_holders(store.db, [cited], scope)
    return {
        **detail,
        "source_id": cited["source_id"],
        "entities": [
            audience.readable_entity(e, entities[e["id"]], scope)
            for e in detail["entities"]
            if e["id"] in entities
        ],
        "relations": [r for r in detail["relations"] if r["id"] in relations],
        "source_locations": [
            loc for loc in detail["source_locations"] if loc["source_id"] not in hidden
        ],
    }


async def update_item(request: web.Request) -> web.Response:
    """PATCH /api/knowledge/items/{id} -- update fields."""
    owner_denied = await require_owner_for_dashboard_caller(request, "knowledge.item.update")
    if owner_denied is not None:
        return owner_denied
    if (unseen := await hidden_item_refusal(request, request.match_info["id"])) is not None:
        return unseen
    store = _store(request)
    item_id = request.match_info["id"]
    if not await asyncio.to_thread(store.get_item, item_id):
        return web.json_response({"error": "not found", "code": "not_found"}, status=404)
    body, body_err = await read_bounded_json(request, max_bytes=None)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    allowed = {"tags", "item_type", "status", "title", "summary", "namespace"}
    fields = {k: v for k, v in body.items() if k in allowed}
    # ``title`` and ``item_type`` are NOT NULL columns; a null there means "no
    # change", not a write the store would refuse with an integrity error.
    for column in ("title", "item_type"):
        if column in fields and fields[column] is None:
            del fields[column]
    if not fields:
        return web.json_response({"error": "no valid fields"}, status=400)
    # JSON allows escaped lone surrogates; UTF-8 does not, and SQLite binds a
    # string as UTF-8. A list or dict is stored as UTF-8 JSON too, so every
    # string inside it is checked as well.
    for column, value in fields.items():
        if not _encodable(value):
            return web.json_response(
                {
                    "error": f"{column} contains characters that cannot be encoded",
                    "code": "text_not_encodable",
                },
                status=400,
            )
    await _audited_write(
        partial(store.update_item, item_id, **fields),
        event="item.update",
        fields={"item_id": item_id, "fields": list(fields)},
    )
    return web.json_response({"ok": True})


async def delete_item(request: web.Request) -> web.Response:
    """DELETE /api/knowledge/items/{id}."""
    owner_denied = await require_owner_for_dashboard_caller(request, "knowledge.item.delete")
    if owner_denied is not None:
        return owner_denied
    if (unseen := await hidden_item_refusal(request, request.match_info["id"])) is not None:
        return unseen
    store = _store(request)
    item_id = request.match_info["id"]
    item = await asyncio.to_thread(store.get_item, item_id)
    if not item:
        return web.json_response({"error": "not found", "code": "not_found"}, status=404)

    # BEGIN IMMEDIATE takes the write lock eagerly (busy_timeout 10s, so a
    # concurrent writer can park this call for that long) and the delete
    # scales with the library -- never on the event loop.
    # The SEL record rides in the same worker as the commit: a client
    # disconnect cancels this coroutine at the await, and a cancellation
    # landing after the worker committed must not skip the audit line. The
    # worker thread runs to completion regardless, and SEL writes are
    # lock-guarded, so emitting from it is safe.
    def _delete_and_audit() -> None:
        store.delete_item(item_id)
        _sel_log("item.delete", item_id=item_id)

    await asyncio.to_thread(_delete_and_audit)
    # A now-empty source is reclaimed by the store's own orphan rule on the next
    # open, which checks the document-state tables, in-flight jobs and the location
    # table first. Deleting the row here instead raises on the foreign keys those
    # tables hold -- after the item delete has already committed -- and drops a
    # source that still holds documents by location.
    return web.json_response({"ok": True})


async def get_item_content(request: web.Request) -> web.Response:
    """GET /api/knowledge/items/{id}/content -- plain text for clipboard."""
    owner_denied = await require_owner_for_dashboard_caller(request, "knowledge.item.content.read")
    if owner_denied is not None:
        return owner_denied
    unseen = await hidden_item_refusal(
        request, request.match_info["id"], absent=lambda: web.Response(text="not found", status=404)
    )
    if unseen is not None:
        return unseen
    store = _store(request)
    item = await asyncio.to_thread(store.get_item, request.match_info["id"])
    if not item:
        return web.Response(text="not found", status=404)
    return web.Response(text=item["content"], content_type="text/plain")


# ---------- Entities ----------


def _entity_list_rows(store, where_clause: str, params: list) -> list:
    """The entity listing, in one off-loop take.

    Sync on purpose: an unanchored ``name LIKE '%q%'`` is a full scan over
    ``entities``, which grows without bound. The caller dispatches this to a
    worker thread; ``store.db`` is thread-local, so the thread gets its own
    connection.
    """
    return store.db.execute(
        f"SELECT * FROM entities WHERE {where_clause} ORDER BY name LIMIT ?", params
    ).fetchall()  # noqa: S608


async def list_entities(request: web.Request) -> web.Response:
    """GET /api/knowledge/entities."""
    owner_denied = await require_owner_for_dashboard_caller(request, "knowledge.entities.read")
    if owner_denied is not None:
        return owner_denied
    store = _store(request)
    etype = request.query.get("type")
    q = request.query.get("q")
    try:
        limit = min(500, max(1, int(request.query.get("limit", 100) or 100)))
    except ValueError:
        return web.json_response({"error": "invalid limit"}, status=400)

    where: list[str] = ["1=1"]
    params: list[object] = []
    if etype:
        where.append("entity_type = ?")
        params.append(etype)
    if q:
        where.append("name LIKE ?")
        params.append(f"%{q}%")
    scope = await caller_scope(request)
    if scope:
        # An entity known only from documents this caller may not read is hidden too.
        cond, hidden_params = hidden_item_sql("i", scope)
        where.append(
            "EXISTS (SELECT 1 FROM mentions m JOIN items i ON i.id = m.item_id "
            f"WHERE m.entity_id = entities.id AND NOT {cond})"
        )
        params.extend(hidden_params)
    params.append(limit)
    rows = await asyncio.to_thread(_entity_list_rows, store, " AND ".join(where), params)
    if not scope:
        return web.json_response([dict(r) for r in rows])
    clean = await asyncio.to_thread(lambda: audience.visible_entities(store.db, scope))
    return web.json_response(
        [audience.readable_entity(dict(r), clean.get(r["id"], False), scope) for r in rows]
    )


async def get_entity_graph(request: web.Request) -> web.Response:
    """GET /api/knowledge/entities/{id}/graph -- D3-compatible subgraph."""
    owner_denied = await require_owner_for_dashboard_caller(request, "knowledge.entity.graph.read")
    if owner_denied is not None:
        return owner_denied
    store = _store(request)
    entity_id = request.match_info["id"]
    try:
        depth = min(5, max(1, int(request.query.get("depth", 2) or 2)))
    except ValueError:
        return web.json_response({"error": "invalid depth"}, status=400)
    # Materialise the graph off-loop before touching it. The store defers the
    # load to its first reader, and every `.graph` read below runs on
    # the event loop, where the loop-stall watchdog is armed -- so the scan has
    # to happen on a worker thread, the same way this module already offloads
    # the store's SQL.
    # The whole read runs on a worker: a delete on another thread can mark the
    # graph stale at any moment, and the next `.graph` read would then rebuild
    # wherever it runs. get_entity_subgraph pins one graph reference internally
    # and does the existence check against it, so the 404 decision and the walk
    # read the SAME snapshot; it returns None when the entity is absent.
    result = await asyncio.to_thread(store.get_entity_subgraph, entity_id, depth)
    scope = await caller_scope(request)
    if result is not None and scope:
        result = await asyncio.to_thread(_graph_within, store, result, entity_id, scope, depth)
    if result is None:
        return web.json_response({"error": "entity not found"}, status=404)
    return web.json_response(result)


def _graph_within(
    store, graph: dict, entity_id: str, scope: audience.Scope, depth: int = 2
) -> dict | None:
    """The nodes of *graph* that readable relations reach within *depth*, and their edges.

    The walk follows readable relation rows only, so a node that only a hidden
    relation links in is left out. None when *entity_id* itself is not
    readable, so it answers as absent.
    """
    seen = audience.visible_entity_ids(store.db, scope)
    if entity_id not in seen:
        return None
    reach = audience.readable_walk(store.db, scope, {entity_id}, depth)
    nodes = [n for n in graph["nodes"] if n["id"] in reach]
    node_ids = {n["id"] for n in nodes}
    return {"nodes": nodes, "edges": audience.readable_edges(store.db, scope, node_ids, seen)}


async def get_entity_items(request: web.Request) -> web.Response:
    """GET /api/knowledge/entities/by-name/{name}/items -- items containing entity."""
    owner_denied = await require_owner_for_dashboard_caller(request, "knowledge.entity.items.read")
    if owner_denied is not None:
        return owner_denied
    store = _store(request)
    name = request.match_info["name"]
    scope = await caller_scope(request)

    def read() -> list[dict]:
        items = [store._serialize_item(r) for r in _entity_items_rows(store, name, scope)]
        # The query already left hidden items out; this rewrites each citation.
        items = audience.scoped_item_rows(store.db, items, scope)
        # Each with its file (``_file_path``), so the graph's list names the document by it.
        _attach_file_paths(store, items, scope=scope)
        return items

    return web.json_response(await asyncio.to_thread(read))


def _entity_items_rows(store, name: str, scope: audience.Scope = audience.EVERYTHING) -> list:
    """FTS lookup for an entity name. Runs on a worker thread, never the loop.

    Off-loop for two reasons: a legacy database migrates its FTS index on first
    read (`ensure_fts_index_current`), which is data-scaled, and the query itself
    is sqlite I/O.

    The name is matched as ONE FTS5 phrase over the segmented text, which is what
    an entity name is -- a contiguous string, not a bag of words. For a name with
    no CJK this is byte-identical to quoting the name directly, so a multi-word
    ASCII entity ("New York") still requires those words adjacent rather than
    merely both present. For a CJK name the segmentation makes the phrase address
    the individual characters the index stores, which quoting the whole run
    cannot.

    *scope* is applied in the query, before the ``LIMIT``, so newer hidden items
    cannot use up the 50 and leave a readable match out.
    """
    store.ensure_fts_index_current()
    segmented = fts5_segment_for_index(name).strip()
    if not segmented:
        return []
    phrase = '"' + segmented.replace('"', '""') + '"'
    hidden_sql, hidden_params = audience.hidden_item_sql("i", scope)
    return store.db.execute(
        "SELECT i.* FROM items i JOIN items_fts f ON i.rowid = f.rowid "
        f"WHERE items_fts MATCH ? AND i.status = 'active' AND NOT {hidden_sql} "  # noqa: S608
        "ORDER BY i.updated_at DESC LIMIT 50",
        (phrase, *hidden_params),
    ).fetchall()


def _related_items(
    store, item_id: str, limit: int, scope: audience.Scope = audience.EVERYTHING
) -> list[dict]:
    """Items sharing entities with *item_id*, in one off-loop take.

    Sync on purpose: the ranking is a GROUP BY over the ``items``/``mentions``
    join, both of which grow without bound. One take keeps the two queries on
    one connection with no suspension between them -- not in one transaction,
    since the connection is autocommit, so a mention deleted between them just
    drops out of the ranking. The caller dispatches this to a worker thread;
    ``store.db`` is thread-local, so the thread gets its own connection.

    *scope* is applied in the query, before the ``LIMIT``, so a caller gets
    *limit* items it may read rather than fewer.
    """
    # Find entities mentioned in this item
    entity_ids = [
        r["entity_id"]
        for r in store.db.execute(
            "SELECT entity_id FROM mentions WHERE item_id = ?", (item_id,)
        ).fetchall()
    ]
    if not entity_ids:
        return []

    # Find other items that mention the same entities, ranked by overlap count
    placeholders = ",".join("?" * len(entity_ids))
    hidden_sql, hidden_params = hidden_item_sql("i", scope)
    rows = store.db.execute(
        f"SELECT i.*, COUNT(DISTINCT m.entity_id) as shared_entities "  # noqa: S608
        f"FROM items i JOIN mentions m ON i.id = m.item_id "
        f"WHERE m.entity_id IN ({placeholders}) AND i.id != ? AND i.status = 'active' "
        f"AND NOT {hidden_sql} "
        f"GROUP BY i.id ORDER BY shared_entities DESC LIMIT ?",
        [*entity_ids, item_id, *hidden_params, limit],
    ).fetchall()
    return [{**store._serialize_item(r), "shared_entities": r["shared_entities"]} for r in rows]


async def get_related_items(request: web.Request) -> web.Response:
    """GET /api/knowledge/items/{id}/related -- items sharing entities with given item."""
    owner_denied = await require_owner_for_dashboard_caller(request, "knowledge.item.related.read")
    if owner_denied is not None:
        return owner_denied
    if (unseen := await hidden_item_refusal(request, request.match_info["id"])) is not None:
        return unseen
    store = _store(request)
    item_id = request.match_info["id"]
    try:
        limit = min(20, max(1, int(request.query.get("limit", 8) or 8)))
    except ValueError:
        return web.json_response({"error": "invalid limit"}, status=400)

    # The page's audience picker narrows this list as it does /items, so a
    # document opened while one bot is picked lists only what that view shows.
    scope, view_refusal = await page_scope(request)
    if view_refusal is not None:
        return view_refusal
    items = await asyncio.to_thread(_related_items, store, item_id, limit, scope)
    if scope:
        items = await asyncio.to_thread(lambda: audience.scoped_item_rows(store.db, items, scope))
    return web.json_response(items)


async def get_full_graph(request: web.Request) -> web.Response:
    """GET /api/knowledge/graph -- full entity graph (top N by connections).

    Optional query params:
      limit: max nodes (1-200, default 100)
      source_id: comma-separated source IDs to filter entities by. When set,
        only entities mentioned in items belonging to those sources are included.
    """
    owner_denied = await require_owner_for_dashboard_caller(request, "knowledge.graph.read")
    if owner_denied is not None:
        return owner_denied
    store = _store(request)
    try:
        limit = min(200, max(1, int(request.query.get("limit", 100) or 100)))
    except ValueError:
        return web.json_response({"error": "invalid limit"}, status=400)

    # Materialise the graph off-loop before any `.graph` read below. The store
    # defers the load to its first reader; this handler already offloads its SQL
    # for the same reason, and an inline graph read would stall the event loop.
    #
    # Pin the graph the worker saw loaded and use it for every read below.
    # Re-reading ``store.graph`` here could find it marked stale by a delete on
    # another thread and rebuild on the event loop; and ``_load_graph`` publishes
    # a rebuilt graph by swapping ``store._graph``, so re-reading at each step
    # (degree ranking, then per-node attribute reads, then edges) could mix an
    # old and a new graph. One capture means this response is a single snapshot.
    graph = await asyncio.to_thread(store.ensure_graph_loaded)

    # Source filter: restrict to entities mentioned in items from specific sources
    source_id_param = request.query.get("source_id", "").strip()
    scope = await caller_scope(request)
    if source_id_param:
        hidden_set = await asyncio.to_thread(lambda: scope.source_ids(store.db))
        source_ids = [
            s.strip()
            for s in source_id_param.split(",")
            if s.strip() and s.strip() not in hidden_set
        ]
        if not source_ids:
            return web.json_response({"nodes": [], "edges": []})
        placeholders = ",".join("?" * len(source_ids))
        # Find entity IDs mentioned in items belonging to the given sources.
        # Items belong to a source via items.source_id (ownership) OR via
        # source_locations.source_id (deduplication — item survives in another
        # source after a duplicate collapse). One rowid set built through the
        # two source indexes, with the status test outside it: an OR, or the
        # status test inside the set, lets SQLite drive the join from
        # idx_items_status and read every active item of the library.
        rows = await asyncio.to_thread(
            lambda: store.db.execute(
                f"SELECT DISTINCT m.entity_id FROM mentions m "  # noqa: S608
                f"JOIN items i ON m.item_id = i.id "
                f"WHERE i.status = 'active' AND i.rowid IN ("
                f"  SELECT rowid FROM items WHERE source_id IN ({placeholders})"
                f"  UNION SELECT it.rowid FROM source_locations sl"
                f"  JOIN items it ON it.id = sl.item_id"
                f"  WHERE sl.source_id IN ({placeholders})"
                f")",
                source_ids + source_ids,
            ).fetchall()
        )
        allowed_entities = {row["entity_id"] for row in rows}
        if not allowed_entities:
            return web.json_response({"nodes": [], "edges": []})
        # Rank allowed entities by degree, take top N
        nodes_by_degree = sorted(
            allowed_entities,
            key=lambda n: graph.degree(n) if graph.has_node(n) else 0,
            reverse=True,
        )[:limit]
    else:
        nodes_by_degree = sorted(graph.nodes, key=lambda n: graph.degree(n), reverse=True)[:limit]

    seen: set[str] | None = None
    if scope:
        # Only entities some readable document mentions, ranked the same way.
        # Ranked by readable relations only: a hidden relation must not lift a node.
        seen = await asyncio.to_thread(lambda: audience.visible_entity_ids(store.db, scope))
        adjacency = await asyncio.to_thread(
            lambda: audience.readable_adjacency(store.db, scope, seen)
        )
        pool = allowed_entities if source_id_param else set(graph.nodes)
        nodes_by_degree = sorted(
            (n for n in pool if n in seen),
            key=lambda n: len(adjacency.get(n, ())),
            reverse=True,
        )[:limit]
    if not nodes_by_degree:
        return web.json_response({"nodes": [], "edges": []})
    node_set = set(nodes_by_degree)
    nodes = [
        {"id": n, "name": graph.nodes[n].get("name"), "type": graph.nodes[n].get("entity_type")}
        for n in node_set
        if graph.has_node(n)
    ]
    if seen is not None:
        # The graph keeps one edge per pair, possibly another bot's relation, so
        # a scoped caller's edges are built from the rows it may read.
        edges = await asyncio.to_thread(
            lambda: audience.readable_edges(store.db, scope, node_set, seen)
        )
        return web.json_response({"nodes": nodes, "edges": edges})
    edges = [
        {"source": u, "target": v, "type": d.get("relation_type"), "weight": d.get("weight")}
        for u, v, d in graph.edges(data=True)
        if u in node_set and v in node_set
    ]
    return web.json_response({"nodes": nodes, "edges": edges})


# ---------- Sources ----------


async def source_counts(request: web.Request) -> web.Response:
    """GET /api/knowledge/source-counts -- item count per source under the
    active type/status/namespace filters.

    The list view renders one collapsed row per source, so it needs a truthful
    per-source count *for the current filter set*. `/sources.item_count` is the
    source's unfiltered, all-namespace total and would over-report whenever a
    filter is on. Sourceless items are reported under the `__none__` key.
    """
    owner_denied = await require_owner_for_dashboard_caller(request, "knowledge.source_counts.read")
    if owner_denied is not None:
        return owner_denied
    store = _store(request)
    item_type = request.query.get("type")
    status = request.query.get("status")
    namespace = request.query.get("namespace")
    where: list[str] = ["1=1"]
    params: list[object] = []
    if item_type:
        where.append("item_type = ?")
        params.append(item_type)
    if status:
        where.append("status = ?")
        params.append(status)
    if namespace:
        where.append("namespace = ?")
        params.append(namespace)
    # Counts what each source HOLDS, not only what it owns. After a duplicate
    # collapse a source is a location of the surviving copy rather than the owner of
    # a second one, and counting owners only would report 0 for a source that still
    # holds documents -- which the list view filters out, hiding a source the user
    # cannot then see or delete. The union is over item ids, so a document held both
    # ways counts once per source and never twice.
    where_sl: list[str] = []
    for w in where:
        if "source_id" in w:
            where_sl.append(w.replace("source_id", "i.source_id"))
        elif w == "1=1":
            where_sl.append(w)  # the constant-true clause takes no table alias
        else:
            where_sl.append(f"i.{w}")
    view, view_refusal = await page_scope(request)
    if view_refusal is not None:
        return view_refusal
    if view:
        # Every bucket and the total count only the items the view shows.
        sl_sql, sl_params = hidden_item_sql("i", view)
        where_sl.append(f"NOT {sl_sql}")
        params_sl = [*params, *sl_params]
        total_sql, total_params = hidden_item_sql("items", view)
        where = [*where, f"NOT {total_sql}"]
        params = [*params, *total_params]
    else:
        params_sl = list(params)
    sql = (
        f"SELECT COALESCE(NULLIF(sid, ''), '{_NO_SOURCE}') AS sid, "  # noqa: S608
        "COUNT(DISTINCT item_id) AS cnt FROM ("
        f"  SELECT i.source_id AS sid, i.id AS item_id FROM items i WHERE {' AND '.join(where_sl)}"  # noqa: S608
        "  UNION"
        f"  SELECT sl.source_id AS sid, i.id AS item_id FROM source_locations sl"  # noqa: S608
        f"  JOIN items i ON i.id = sl.item_id WHERE {' AND '.join(where_sl)}"  # noqa: S608
        ") GROUP BY sid"
    )
    # This is a full aggregate scan over `items`, which grows without bound, so
    # unlike the point lookups elsewhere in this module it is offloaded rather
    # than run inline: blocking the event loop here would stall chat and
    # heartbeat processing on a large knowledge base.
    # The UNION repeats the filter clause, so the placeholders are bound twice.
    rows, view_hidden = await asyncio.to_thread(
        lambda: (store.db.execute(sql, params_sl + params_sl).fetchall(), view.source_ids(store.db))
    )
    # The audience picker drops the sources it leaves out.
    counts = {r["sid"]: r["cnt"] for r in rows if r["sid"] not in view_hidden}
    # NOT sum(counts.values()): a document held by two sources appears in both
    # per-source counts, so summing them would exceed the number of documents and
    # contradict the Library's own item total.
    total_row = await asyncio.to_thread(
        lambda: store.db.execute(
            f"SELECT COUNT(*) FROM items WHERE {' AND '.join(where)}", params  # noqa: S608
        ).fetchone()
    )
    return web.json_response({"counts": counts, "total": total_row[0]})


# ---------- Stats ----------


def _stats_counts(store, with_embedded: bool) -> tuple[dict, int]:
    """The corpus counters, in one off-loop take.

    Sync on purpose: every counter is an unfiltered ``COUNT(*)`` over a table
    that grows without bound, and the dashboard polls this endpoint -- so on a
    large library, taken on the loop, it is the busiest stall in the module.
    The caller dispatches this to a worker thread; ``store.db`` is thread-local,
    so the thread gets its own connection.
    """
    stats = store.get_stats()
    if not with_embedded:
        return stats, 0
    embedded = store.db.execute(
        "SELECT COUNT(*) FROM items WHERE embedding IS NOT NULL"
    ).fetchone()[0]
    return stats, embedded


def _visible_counts(store, scope: audience.Scope) -> dict:
    """The four corpus counters, counting only what this caller may read."""
    cond, params = hidden_item_sql("items", scope)
    entities = audience.visible_entity_ids(store.db, scope)
    relations = len(audience.readable_relation_rows(store.db, scope, entities))
    items = store.db.execute(
        f"SELECT COUNT(*) FROM items WHERE NOT {cond}", params  # noqa: S608
    ).fetchone()[0]
    sources = store.db.execute("SELECT COUNT(*) FROM sources").fetchone()[0] - len(
        scope.source_ids(store.db)
    )
    embedded = store.db.execute(
        f"SELECT COUNT(*) FROM items WHERE embedding IS NOT NULL AND NOT {cond}",
        params,  # noqa: S608
    ).fetchone()[0]
    return {
        "items": items,
        "entities": len(entities),
        "relations": relations,
        "sources": sources,
        "_embedded": embedded,
    }


async def get_stats(request: web.Request) -> web.Response:
    """GET /api/knowledge/stats."""
    owner_denied = await require_owner_for_dashboard_caller(request, "knowledge.stats.read")
    if owner_denied is not None:
        return owner_denied
    store = _store(request)
    embedder = request.app.get("knowledge_embedder")
    stats, embedded_count = await asyncio.to_thread(_stats_counts, store, embedder is not None)
    scope = await caller_scope(request)
    if scope:
        stats.update(await asyncio.to_thread(_visible_counts, store, scope))
        embedded_count = stats.pop("_embedded")
    if embedder:
        available = await embedder.is_available_async()
        stats["embeddings"] = {
            "enabled": True,
            "provider": "llama_cpp",
            "model": embedder.model,
            "available": available,
            "embedded_items": embedded_count,
        }
    else:
        stats["embeddings"] = {"enabled": False}
    return web.json_response(stats)
