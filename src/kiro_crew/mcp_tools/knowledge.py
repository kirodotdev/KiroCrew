"""The the knowledge library tools: what they advertise and what they do.

``schemas()`` returns the ADVERTISEMENT half of each tool -- its name, the
model-facing description, and the JSON Schema a call is validated against.
``HANDLERS`` maps each of those names to the function that runs it. Both halves
of a tool live here so its contract and its behavior are read together, and
``test_mcp_tool_registry`` fails if one arrives without the other.

Handlers reach this server's shared plumbing as attributes of ``mcp_core`` --
``mcp_core._post``, the identity resolvers, the governance vets. That is
deliberate rather than untidy: an attribute lookup resolves at CALL time, so a
test that rebinds one on the module still intercepts the handler. Importing
those names directly here would bind them at import time and silently escape
every existing patch site.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from kiro_crew import mcp_core
from kiro_crew.knowledge import audience as knowledge_audience
from kiro_crew.knowledge import store as knowledge_store
from kiro_crew.mcp_tools.catalog.knowledge import schemas  # noqa: F401
from kiro_crew.validation import (
    KNOWLEDGE_ADD_DOCUMENT_SCHEMA,
    KNOWLEDGE_DEDUP_SCHEMA,
    KNOWLEDGE_LIST_SOURCES_SCHEMA,
    KNOWLEDGE_REMOVE_SOURCE_SCHEMA,
    LOCAL_KNOWLEDGE_SEARCH_SCHEMA,
    validate_tool_args,
)


#: The rename route's cap on a source name.
_NAME_MAX = 200


def _one_line(value: object) -> str:
    """A stored name or label as one bounded listing line.

    An imported bundle sets these names with no line or length rule, and a line
    break in one would start a line that reads as another row of this answer.
    """
    text = " ".join(str(value).split())
    return text if len(text) <= _NAME_MAX else text[: _NAME_MAX - 1] + "…"


def _fetch_remote_results(query: str, limit: int, source_id: str | None) -> list[dict]:
    """The Bedrock remote leg, via the gateway's internal route.

    Runs in the GATEWAY process because this MCP server is sandboxed and the
    sandbox seals ``aws_service_consent.json`` with an inode-pinning
    self-bind: a host-side consent withdrawal (atomic rename) never becomes
    visible in here, so an in-process consent read could keep authorizing
    paid retrievals after the operator withdrew. Dialled through
    :func:`mcp_core._post` — the shared gateway chokepoint every other MCP
    tool uses — which owns target resolution, per-generation secret
    handling, and the moved-gateway replay. Fail-OPEN to [] on any
    transport or error payload — the remote leg's standing contract.
    """
    try:
        payload = mcp_core._post(
            "/api/knowledge/remote-search",
            {"query": query, "limit": limit, "source_id": source_id},
            timeout=10.0,
        )
    except Exception:
        return []
    if not isinstance(payload, dict) or payload.get("error"):
        return []
    results = payload.get("results")
    return [r for r in results if isinstance(r, dict)] if isinstance(results, list) else []


def _caller_scope(db: Any) -> knowledge_audience.Scope:
    """What this caller may not read: every leg of its search, and its counts.

    The gateway names the calling bot from the session it can vouch for
    (``GET /api/knowledge/agent-scope``), never from an argument. A library
    where no source is for one bot yet does not ask: the caller reads Global
    only, which is all such a library holds, and a source made for any bot a
    moment later is then hidden from it too. When the gateway cannot answer, the
    caller reads Global only. Each statement of the search reads the hidden
    sources itself (``knowledge/audience.py``).
    """
    if not knowledge_audience.any_bot_source(db):
        return knowledge_audience.scope_for(knowledge_audience.GLOBAL_ONLY)
    member = None
    try:
        payload = mcp_core._get("/api/knowledge/agent-scope", timeout=10.0)
    except Exception:
        payload = None
    if isinstance(payload, dict) and not payload.get("error"):
        named = payload.get("member")
        member = named if isinstance(named, str) and named else None
    return knowledge_audience.scope_for(knowledge_audience.for_member(member))


def _caller_may_change() -> bool:
    """Whether the gateway says this caller may change the library (``may_change``
    from ``GET /api/knowledge/agent-scope``). Asked on every delete, even of a
    library with no bot's source, and false when the gateway cannot answer."""
    try:
        payload = mcp_core._get("/api/knowledge/agent-scope", timeout=10.0)
    except Exception:
        return False
    return isinstance(payload, dict) and payload.get("may_change") is True


# Appended when the embedding model cannot serve this search, so the caller
# knows meaning-based (and CJK) matches were not tried.
_KEYWORD_ONLY_NOTE = " (vector path unavailable; keyword results only)"

#: Bound on the ``knowledge_add_document`` ingest POST: chunking, extraction and
#: embedding of one document. A synchronous call on the pooled backend's worker,
#: so it stays well under ``mcp_gateway.backend.PROGRESS_WEDGE_CEILING_SECS``
#: (``test_mcp_gateway_inflight_report.py`` pins the relation).
_ADD_DOCUMENT_TIMEOUT_SECS = 180.0

_MIN_CONFIDENCE_SCORE = 0.012


def local_knowledge_search(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, LOCAL_KNOWLEDGE_SEARCH_SCHEMA)
    query = args["query"]
    limit = args.get("limit", 3)
    source_id = args.get("source_id") or None
    namespace = args.get("namespace") or None

    db_path = Path(mcp_core.config_dir()) / "workspace" / "knowledge" / "knowledge.db"
    if not db_path.exists():
        mcp_core.sel().log_tool_invocation(
            session_key=mcp_core._resolve_session_key(),
            source="mcp",
            tool_name="local_knowledge_search",
            outcome="not_configured",
        )
        return "Knowledge Library is not configured. Ingest documents via the dashboard first."

    # Reuse a cached store + embedder across calls; rebuilt only when the
    # knowledge DB (or its -wal) or config.json changes (see
    # _get_knowledge_search). Avoids the per-call schema/migrate/graph-load
    # and the embedder availability probe.
    cfg_path = Path(mcp_core.config_dir()) / "config.json"
    store, embedder = mcp_core._get_knowledge_search(db_path, cfg_path)
    try:
        return _search(store, embedder, query, limit, source_id, namespace)
    finally:
        # Each call runs on a thread of its own and nothing else closes this thread's
        # connection. The garbage collector's close keeps the -wal only where the
        # driver has the keep_wal_on_close option; KnowledgeStore.close also keeps it
        # on a driver without it.
        store.close()


def _search(
    store: Any, embedder: Any, query: str, limit: int, source_id: str | None, namespace: str | None
) -> str:
    # The query is caller-supplied free text and SEL is persisted and
    # dashboard-readable, so redact it before any audit write (mirrors
    # knowledge_add_document's audit_title). The search itself keeps the
    # raw query.
    from kiro_crew.security import redact

    audit_query = redact(query)
    scope = _caller_scope(store.db)

    if source_id is not None:
        # An unknown source would silently degrade the seed legs to empty; tell
        # the caller which tool discovers valid IDs instead of raising. Another
        # bot's source answers the same way, so its id tells nothing.
        row = store.db.execute("SELECT 1 FROM sources WHERE id = ?", (source_id,)).fetchone()
        if row is None or scope.hides_source(store.db, source_id):
            mcp_core.sel().log_tool_invocation(
                session_key=mcp_core._resolve_session_key(),
                source="mcp",
                tool_name="local_knowledge_search",
                outcome="unknown_source",
                metadata={"query": audit_query},
            )
            message = (
                f"No knowledge source with id {source_id!r}. "
                "Call knowledge_list_sources to see the valid source IDs."
            )
            # The id is caller-supplied free text echoed back into chat.
            from kiro_crew.security import redact

            message = redact(message)
            return message

    available = bool(embedder) and embedder.is_available()
    embed_fn, embed_sig = mcp_core.vector_leg(embedder if available else None)
    retriever = mcp_core.HybridRetriever(store, embedder=embed_fn, embed_sig=embed_sig)

    results = retriever.search(
        query, limit=limit, source_id=source_id, namespace=namespace, scope=scope
    )

    results = [r for r in results if r.get("score", 0) >= _MIN_CONFIDENCE_SCORE]

    # Remote leg: registered bedrock_kb sources are queried live (they hold
    # no local items) under a hard timeout and fail OPEN -- local results
    # stand alone when the remote side is slow, broken, or absent. The leg
    # runs THROUGH THE GATEWAY, not in-process: this MCP server is sandboxed,
    # and the sandbox seals the consent store with a file-level self-bind
    # that PINS THE INODE -- a host-side withdrawal (atomic rename) would be
    # invisible here, so an in-process consent read could authorize paid
    # calls after consent was withdrawn. The gateway reads the live store.
    # Fast path first: the sources TABLE is not consent data and this
    # process already holds the store, so the common no-bedrock install
    # skips the loopback hop entirely.
    has_remote = False
    try:
        has_remote = (
            store.db.execute(
                "SELECT 1 FROM sources WHERE source_type = 'bedrock_kb' LIMIT 1"
            ).fetchone()
            is not None
        )
    except Exception:
        has_remote = False
    # A namespace scope is an intersection over ``items.namespace``, and a
    # bedrock_kb source holds no items (the store refuses them), so no remote
    # hit can fall inside any namespace: the leg is skipped and the search
    # answers from local results alone. A source_id scope keeps the leg --
    # the gateway route applies that filter to the remote rows itself.
    remote = (
        _fetch_remote_results(query, limit, source_id) if has_remote and namespace is None else []
    )
    if remote:
        from kiro_crew.knowledge.connectors import bedrock_kb

        results = bedrock_kb.merge_by_rank(results, remote, limit)

    if not results:
        mcp_core.sel().log_tool_invocation(
            session_key=mcp_core._resolve_session_key(),
            source="mcp",
            tool_name="local_knowledge_search",
            outcome="no_results",
            metadata={"query": audit_query},
        )
        return "No relevant knowledge found." + ("" if available else _KEYWORD_ONLY_NOTE)

    # Format output. Source identity (source_type/source_name/source_uri)
    # and the per-document locator (file_path for folders, artifact_slug +
    # artifact_name for artifacts) are attached by HybridRetriever
    # (_attach_citation_sources).
    lines = [
        "\U0001f4da Knowledge Library "
        "(supplementary reference \u2014 extract only what's relevant to the question):"
        + ("" if available else _KEYWORD_ONLY_NOTE)
    ]
    for r in results:
        title = r.get("title") or "(untitled)"
        source_type = r.get("source_type") or ""
        artifact_slug = r.get("artifact_slug")
        artifact_name = r.get("artifact_name")
        # Document identity shown before the section. For artifacts this is
        # the artifact's own name -- the aggregate "Artifacts" source name
        # carries no information; for every other type it's the source name.
        if source_type == "artifact":
            source = artifact_name or r.get("source_name") or artifact_slug or ""
        else:
            source = r.get("source_name") or ""
        content = r.get("content", "")
        lines.append("\n---")
        lines.append(f"## {title}")
        if source:
            # Citation: [type] name, then section + line range when present.
            cite = "**Source:**"
            if source_type:
                cite += f" [{source_type}]"
            cite += f" {_one_line(source)}"
            section = r.get("section_title")
            if section:
                cite += f" \u2014 {_one_line(section)}"
            chunk_range = r.get("chunk_range")
            if chunk_range:
                cite += f" (lines {chunk_range})"
            lines.append(cite)
            # The most specific locator the source type affords, mirroring
            # the folder File: line.
            file_path = r.get("file_path")
            uri = r.get("source_uri") or ""
            if file_path:
                lines.append(f"**File:** {file_path}")
            elif artifact_slug:
                lines.append(f"**Artifact:** {artifact_slug}")
            elif uri:
                lines.append(f"**Link:** {uri}")
        lines.append(f"\n{content}")

    output = "\n".join(lines)
    from kiro_crew.security import redact

    output = redact(output)
    mcp_core.sel().log_tool_invocation(
        session_key=mcp_core._resolve_session_key(),
        source="mcp",
        tool_name="local_knowledge_search",
        outcome="success",
        metadata={"query": audit_query, "result_count": len(results)},
    )
    return output


def _partial_note(resp: dict[str, Any]) -> str:
    """What an add's reply says when the stored copy lacks the document's end, else ``""``."""
    total = resp.get("document_lines")
    if not total:
        return ""
    # Whole lines only: a cut inside a line leaves that line's start stored too.
    lines = resp.get("indexed_lines") or 0
    kept = f"the first {lines} of its {total} lines are" if lines else "the start of its text is"
    return (
        f" Only {kept} stored in full; the document's end was left out and is NOT searchable. "
        f"To cover the end, add it as separate smaller documents, each with its own source_uri."
    )


def knowledge_add_document(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, KNOWLEDGE_ADD_DOCUMENT_SCHEMA)
    title = args["title"]
    content = args.get("content", "")
    if not content.strip():
        return "Provide the document text as content."
    # Routed through the gateway, not the store: ingestion needs the chunker,
    # extraction pool and embedder, and only the gateway holds them.
    resp = mcp_core._post(
        "/api/knowledge/agent-document",
        {
            "title": title,
            "content": content,
            "reason": args.get("reason", ""),
            "source_uri": args.get("source_uri", ""),
        },
        timeout=_ADD_DOCUMENT_TIMEOUT_SECS,
    )
    # The title arrives straight from the tool call, so it reaches the audit
    # log before the server-side redaction the document body gets. SEL is
    # persisted and readable, so redact it here.
    from kiro_crew.security import redact

    audit_title = redact(title)
    if resp.get("error"):
        mcp_core.sel().log_tool_invocation(
            session_key=mcp_core._resolve_session_key(),
            source="mcp",
            tool_name="knowledge_add_document",
            outcome="error",
            metadata={"title": audit_title},
        )
        return f"Could not add the document: {resp['error']}"
    add_status = str(resp.get("status") or "")
    mcp_core.sel().log_tool_invocation(
        session_key=mcp_core._resolve_session_key(),
        source="mcp",
        tool_name="knowledge_add_document",
        outcome=add_status,
        metadata={"title": audit_title, "items": resp.get("items", 0)},
    )
    if add_status == "duplicate":
        return (
            f"Already in the knowledge library, nothing added "
            f"({resp.get('reason', 'duplicate content')}).{_partial_note(resp)}"
        )
    if add_status == "deferred":
        # The cross-file import budget refused this add, and the route reports that
        # as a 200 with no `error` key -- so without this branch it would fall into
        # the success line below and tell the agent a document that was never
        # written is searchable. Nothing was stored, and the reason carries the
        # budget, window and spend the agent needs to decide whether to wait.
        return (
            f"Not added -- the knowledge import budget deferred it "
            f"({resp.get('reason', 'import budget exhausted')}). Nothing was "
            f"stored and it is NOT searchable. Retry once the window clears, or "
            f"ask the operator to raise knowledge.import_chunk_budget."
        )
    # audit_title, not title: a document name is caller-supplied and free-form
    # enough to carry a credential, and this string is rendered into chat and
    # persisted in the transcript -- a wider audience than the audit log that
    # already takes the redacted form. Redaction is a no-op for an ordinary name.
    added = f"Added {audit_title!r} to the knowledge library ({resp.get('items', 0)} chunk(s))."
    return added + (_partial_note(resp) or " It is now searchable via local_knowledge_search.")


def knowledge_dedup(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, KNOWLEDGE_DEDUP_SCHEMA)
    apply = bool(args.get("apply", False))
    db_path = Path(mcp_core.config_dir()) / "workspace" / "knowledge" / "knowledge.db"
    if not db_path.exists():
        mcp_core.sel().log_tool_invocation(
            session_key=mcp_core._resolve_session_key(),
            source="mcp",
            tool_name="knowledge_dedup",
            outcome="not_configured",
        )
        return "Knowledge Library is not configured. Ingest documents via the dashboard first."
    if apply and not _caller_may_change():
        mcp_core.sel().log_tool_invocation(
            session_key=mcp_core._resolve_session_key(),
            source="mcp",
            tool_name="knowledge_dedup",
            outcome="denied",
            metadata={"apply": True},
        )
        return (
            "Not deleted -- this conversation may not change the knowledge library "
            "(an app's grant that only reads the Bot's memory, or the gateway could "
            "not say). Run knowledge_dedup without apply to see the duplicates."
        )
    store = mcp_core.KnowledgeStore(str(db_path))
    try:
        # Only documents this caller may read are paired, so a bot neither
        # names nor deletes another bot's documents.
        results = mcp_core.dedup_sweep(store, apply=apply, scope=_caller_scope(store.db))
    finally:
        store.close()
    mcp_core.sel().log_tool_invocation(
        session_key=mcp_core._resolve_session_key(),
        source="mcp",
        tool_name="knowledge_dedup",
        outcome="applied" if apply else "preview",
        metadata={"duplicate_count": len(results), "apply": apply},
    )
    if not results:
        return "No cross-source duplicate documents found."
    mode = "Deleted" if apply else "Would delete (dry run; set apply=true to delete)"
    lines = [f"{mode} — {len(results)} duplicate document(s):"]
    for r in results:
        lines.append(
            f"- {_one_line(r['loser'])} ({r['items_deleted']} chunks) -> kept "
            f"{_one_line(r['winner'])} [{r['reason']}]"
        )
    output = "\n".join(lines)
    from kiro_crew.security import redact

    output = redact(output)
    return output


# Active items per source. The two membership legs (ownership, and location
# for a dedup survivor) are UNIONed into (source, item) pairs and joined to
# ``sources`` once, so an item held both ways counts once and the cost is
# linear. An ``OR i.id IN (SELECT ... WHERE sl.source_id = s.id)`` inside the
# JOIN would be correlated: SQLite re-runs it per (source, item) pair, which
# never returns on a 76k-item library and wedges the shared MCP backend.
_SOURCE_COUNTS_SQL = (
    "SELECT s.id, s.name, COUNT(m.item_id) AS item_count "
    "FROM sources s LEFT JOIN ("
    "  SELECT source_id AS sid, id AS item_id FROM items"
    "   WHERE status = 'active' AND source_id IS NOT NULL"
    "  UNION"
    "  SELECT sl.source_id AS sid, sl.item_id FROM source_locations sl"
    "   JOIN items i ON i.id = sl.item_id AND i.status = 'active'"
    ") m ON m.sid = s.id GROUP BY s.id, s.name ORDER BY s.name"
)


def knowledge_list_sources(name: str, args: dict[str, Any]) -> str:
    validate_tool_args(args, KNOWLEDGE_LIST_SOURCES_SCHEMA)
    db_path = Path(mcp_core.config_dir()) / "workspace" / "knowledge" / "knowledge.db"
    if not db_path.exists():
        mcp_core.sel().log_tool_invocation(
            session_key=mcp_core._resolve_session_key(),
            source="mcp",
            tool_name="knowledge_list_sources",
            outcome="not_configured",
        )
        return "Knowledge Library is not configured. Ingest documents via the dashboard first."
    # The file is opened read-only (SQLite mode=ro), NOT through the cached
    # search store: that cache is built by the migrating constructor, whose
    # orphan sweep deletes itemless source rows -- a write a tool advertised as
    # "only counts" must not make. The trade is that a library behind this
    # schema is reported, not repaired here.
    store = mcp_core.KnowledgeStore.open_read_only(str(db_path))
    try:
        # Count active items only — superseded/deduped copies would overstate
        # how much a source_id scope is likely to surface. Membership matches the
        # retriever's scoped seed queries: ownership (items.source_id) OR location
        # (source_locations, for items surviving a cross-source dedup collapse).
        rows = store.db.execute(_SOURCE_COUNTS_SQL).fetchall()
        stats = store.aggregate_stats()
        scope = _caller_scope(store.db)
        hidden = scope.source_ids(store.db)
        readable = knowledge_audience.readable_totals(store.db, scope) if hidden else None
        audiences = knowledge_audience.source_audiences(store.db)
    except knowledge_store.sqlite3.OperationalError as exc:
        if "no such" not in str(exc):
            raise
        mcp_core.sel().log_tool_invocation(
            session_key=mcp_core._resolve_session_key(),
            source="mcp",
            tool_name="knowledge_list_sources",
            outcome="schema_behind",
        )
        return (
            f"Knowledge database is behind this schema ({exc}). This tool opens it "
            "read-only and does not migrate; start the gateway or run "
            "`kirocrew knowledge dedup --apply` once to migrate it, then retry."
        )
    finally:
        store.db.close()
    if hidden and readable is not None:
        # Another bot's sources are left out, and so is their size. The totals
        # count the items this caller may read, by holder: an item a hidden
        # source owns but a readable source holds is in them.
        rows = [row for row in rows if row["id"] not in hidden]
        per_source = [
            s for s in stats.per_source if s.source_id is not None and s.source_id not in hidden
        ]
        if readable["unowned_items"]:
            per_source.append(
                knowledge_store.SourceContentStats(
                    source_id=None,
                    name="(no source)",
                    documents=readable["unowned_documents"],
                    items=readable["unowned_items"],
                )
            )
        stats = knowledge_store.ContentStats(
            sources=len(rows),
            documents=readable["documents"],
            items=readable["items"],
            per_source=tuple(per_source),
        )
    mcp_core.sel().log_tool_invocation(
        session_key=mcp_core._resolve_session_key(),
        source="mcp",
        tool_name="knowledge_list_sources",
        outcome="success",
        metadata={
            "source_count": len(rows),
            "documents": stats.documents,
            "items": stats.items,
        },
    )
    totals = (
        f"Knowledge library: {stats.sources} source(s), "
        f"{stats.documents} document(s), {stats.items} item(s)."
    )
    if not rows:
        return f"{totals}\nThe knowledge library has no sources yet."
    lines = [totals, f"Sources ({len(rows)}):"]
    for row in rows:
        # A source for one bot says so; only that bot (and the owner) sees it.
        own = " [this bot only]" if audiences.get(row["id"]) else ""
        name = _one_line(row["name"])
        lines.append(f"- {name} — id: {row['id']} ({row['item_count']} item(s)){own}")
    # The lines and the total answer different questions, so each gap between
    # them is named WITH its count rather than left for the reader to guess at.
    # A per-source count is scope membership -- what a search scoped to that
    # source_id reaches: ownership OR location -- so an item located under one
    # source but owned by another is on two lines. The total counts each item
    # once, and an item owned by no registered source is in it but on no line.
    # Each caveat is spent only when this library is actually in that state.
    unowned = sum(s.items for s in stats.per_source if s.source_id is None)
    if unowned:
        lines.append(
            f"{unowned} item(s) are owned by no registered source: the total counts "
            "them, the lines above do not, and no source_id scope reaches them."
        )
    shared = sum(int(row["item_count"]) for row in rows) - (stats.items - unowned)
    if shared > 0:
        lines.append(
            f"The lines above count {shared} more membership(s) than the items they "
            "own: an item surviving a cross-source dedup collapse stays in both "
            "sources' search scope and is counted on each of their lines."
        )
    output = "\n".join(lines)
    from kiro_crew.security import redact

    output = redact(output)
    return output


def knowledge_remove_source(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, KNOWLEDGE_REMOVE_SOURCE_SCHEMA)
    # The gateway decides, from this caller's own session, whether the source
    # is this bot's to remove, and does the delete.
    resp = mcp_core._post(
        "/api/knowledge/agent-remove-source", {"source_id": args["source_id"]}, timeout=60.0
    )
    from kiro_crew.security import redact

    error = resp.get("error") if isinstance(resp, dict) else "no answer from the gateway"
    mcp_core.sel().log_tool_invocation(
        session_key=mcp_core._resolve_session_key(),
        source="mcp",
        tool_name="knowledge_remove_source",
        outcome="error" if error else "deleted",
    )
    if error:
        return redact(f"Could not remove the source: {error}")
    return redact(f"Removed the source {resp.get('name', '')!r} and its documents.")


HANDLERS: dict[str, Callable[[str, dict[str, Any]], str]] = {
    "local_knowledge_search": local_knowledge_search,
    "knowledge_add_document": knowledge_add_document,
    "knowledge_dedup": knowledge_dedup,
    "knowledge_list_sources": knowledge_list_sources,
    "knowledge_remove_source": knowledge_remove_source,
}
