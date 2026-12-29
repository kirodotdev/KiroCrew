"""The search behind the ``local_knowledge_search`` tool, as the gateway runs it.

The tool's MCP server asks ``POST /api/knowledge/agent-search``; the gateway runs
this module on its own store and its one embedding model, so no MCP server process
loads a model of its own. :func:`answer` splits the work around the query embed
so that only the embed holds an embed-pool slot: :func:`prepare` and
:func:`search` are plain SQL and ranking, run on a thread.

Rows are returned unredacted, as the remote-search route returns them; the tool
redacts the text it renders.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from kiro_crew.executors import EmbedAdmissionTimeout, run_in_embed_pool
from kiro_crew.knowledge.audience import Scope
from kiro_crew.knowledge.retrieval import HybridRetriever, vector_leg

logger = logging.getLogger(__name__)

#: A fused row scoring under this is noise: the tool never renders it.
MIN_CONFIDENCE_SCORE = 0.012

#: How long a search waits to enter the embed pool. Well under the tool's own
#: 60 s wait, so a search queued past it answers from keyword and graph matches
#: (with the tool's "keyword results only" note) and no embed runs for a caller
#: that has given up; the rest of the 60 s is the embed's own.
EMBED_ADMISSION_SECS = 30.0


async def answer(
    store: Any,
    embedder: Any,
    query: str,
    limit: int,
    *,
    source_id: str | None,
    namespace: str | None,
    scope: Scope,
) -> dict[str, Any]:
    """The route's answer: ``{"results": [...], "available": bool}``, or
    ``{"code": "unknown_source", "results": []}``.

    Only the query embed holds an embed-pool slot. The SQL, the ranking and the
    Bedrock leg run on a thread of their own, so a queue for the model never holds
    up the rest of the gateway's embed work behind plain reads.
    """
    query = normalized_query(query)
    available = embedder is not None and await embedder.is_available_async()
    embed_fn, embed_sig = vector_leg(embedder if available else None)
    plan = await asyncio.to_thread(
        prepare,
        store,
        query,
        source_id=source_id,
        namespace=namespace,
        scope=scope,
        embed_sig=embed_sig,
    )
    if plan.get("code") == "unknown_source":
        return {"code": "unknown_source", "results": []}
    query_vec = None
    if plan.get("embed") and embed_fn is not None:
        try:
            query_vec = await run_in_embed_pool(
                embed_fn, query, _admission_timeout=EMBED_ADMISSION_SECS
            )
        except EmbedAdmissionTimeout:
            # The model stayed busy past the wait: answer without the vector leg.
            available, embed_sig = False, None
    results = await asyncio.to_thread(
        search,
        store,
        query,
        limit,
        source_id=source_id,
        namespace=namespace,
        scope=scope,
        query_vec=query_vec,
        embed_sig=embed_sig,
    )
    return {"results": results, "available": available}


def normalized_query(query: str) -> str:
    """The query as every leg of the search reads it (see ``HybridRetriever.search``)."""
    return query.encode("utf-8", "replace").decode("utf-8")


def prepare(
    store: Any,
    query: str,
    *,
    source_id: str | None,
    namespace: str | None,
    scope: Scope,
    embed_sig: str | None,
) -> dict[str, Any]:
    """What the search needs before it runs: ``{"code": "unknown_source"}``, or
    ``{"embed": bool}`` -- whether the query embed can change the answer.

    A source the reader may not read answers like one that does not exist, so its
    id tells nothing. With no stored vector in the search's scopes the vector leg
    is empty, so the query is not embedded (an empty library answers without one).
    """
    if source_id is not None:
        row = store.db.execute("SELECT 1 FROM sources WHERE id = ?", (source_id,)).fetchone()
        if row is None or scope.hides_source(store.db, source_id):
            return {"code": "unknown_source"}
    if embed_sig is None or not query.strip():
        return {"embed": False}
    retriever = HybridRetriever(store, embedder=lambda _q: None, embed_sig=embed_sig)
    return {"embed": retriever.has_vector_candidates(source_id, namespace)}


def search(
    store: Any,
    query: str,
    limit: int,
    *,
    source_id: str | None,
    namespace: str | None,
    scope: Scope,
    query_vec: list[float] | None,
    embed_sig: str | None,
) -> list[dict]:
    """The ranked rows the tool renders: local legs, the score floor, then the
    Bedrock leg interleaved by rank.

    *query_vec* is the query's embedding, made by the caller in its embed slot, or
    ``None`` with *embed_sig* ``None`` when the vector leg is off. The Bedrock leg
    runs here, under its own bound and failing open to local results; it is
    skipped under a namespace, which no remote hit can fall inside.
    """
    # No vector computed (nothing to compare it with when ``prepare`` looked, or no
    # model): no vector leg, rather than one whose embed answers nothing.
    embedder = (lambda _q: query_vec) if embed_sig is not None and query_vec is not None else None
    retriever = HybridRetriever(store, embedder=embedder, embed_sig=embed_sig)
    results = retriever.search(
        query, limit=limit, source_id=source_id, namespace=namespace, scope=scope
    )
    results = [r for r in results if r.get("score", 0) >= MIN_CONFIDENCE_SCORE]
    if namespace is not None:
        return results
    try:
        has_remote = (
            store.db.execute(
                "SELECT 1 FROM sources WHERE source_type = 'bedrock_kb' LIMIT 1"
            ).fetchone()
            is not None
        )
    except Exception:
        has_remote = False
    if not has_remote:
        return results
    from kiro_crew.knowledge.connectors import bedrock_kb

    try:
        remote = bedrock_kb.search_remote_sources_bounded(store, query, limit, source_id=source_id)
    except Exception as exc:
        logger.info("agent search: remote leg failed open: %s", exc.__class__.__name__)
        remote = []
    remote = [r for r in remote if isinstance(r, dict)]
    return bedrock_kb.merge_by_rank(results, remote, limit) if remote else results
