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
import collections
import logging
import threading
from typing import Any

from kiro_crew.embeddings import EmbeddingQueueBusy, on_queue_seat_freed, watch_queue_refusal
from kiro_crew.executors import EmbedAdmissionTimeout, run_in_embed_pool
from kiro_crew.knowledge.audience import Scope
from kiro_crew.knowledge.embedder import embedder_signature
from kiro_crew.knowledge.retrieval import HybridRetriever

logger = logging.getLogger(__name__)

#: A fused row scoring under this is noise: the tool never renders it.
MIN_CONFIDENCE_SCORE = 0.012

#: How long a search waits to enter the embed pool. Well under the tool's own
#: 60 s wait, so a search queued past it answers from keyword and graph matches
#: (with the tool's "keyword results only" note) and no embed runs for a caller
#: that has given up; the rest of the 60 s is the embed's own.
EMBED_ADMISSION_SECS = 30.0

#: How long, in all, a search waits for a place in the model's queue when the
#: queue refused its embed for being full (``EmbeddingQueueBusy``). Twenty searches
#: at once take about 20 x 110 ms on a 4-core host; a search still without a place
#: after this answers from keyword and graph matches, with the tool's note.
QUEUE_WAIT_SECS = 5.0

#: A safety net only: the first search in the line tries again after this even when
#: no wake came (a backend that refuses without telling when a place frees).
QUEUE_RETRY_SECS = 1.0


class _Line:
    """Searches the model's queue turned away, first come first served.

    A waiter is a future on its search's event loop: it holds no thread and no
    embed-pool slot, and any number can wait, each for at most QUEUE_WAIT_SECS.
    The model's worker calls :meth:`seat_freed` (``queue_seat_freed``) each time
    a job leaves its queue; that wakes the first waiter, which tries again. Other
    callers (recall, saves, the fill loop) never join the line: they meet the full
    queue as before.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._waiters: collections.deque[asyncio.Future] = collections.deque()
        #: Counts freed places, so a place freed between a refusal and the join
        #: is not missed: the join sees the count moved and tries again at once.
        self.freed = 0

    def busy(self) -> bool:
        with self._lock:
            return bool(self._waiters)

    def join(self, waiter: asyncio.Future, freed_before: int, *, front: bool) -> bool:
        """Queue *waiter*; False (not queued) when a place freed since *freed_before*."""
        with self._lock:
            if self.freed != freed_before:
                return False
            if front:
                self._waiters.appendleft(waiter)
            else:
                self._waiters.append(waiter)
            return True

    def leave(self, waiter: asyncio.Future) -> None:
        """Take *waiter* out; a wake it was given and did not use goes to the next."""
        with self._lock:
            try:
                self._waiters.remove(waiter)
                return
            except ValueError:
                pass
        if waiter.done() and not waiter.cancelled():
            self.seat_freed()

    def first(self, waiter: asyncio.Future) -> bool:
        with self._lock:
            return bool(self._waiters) and self._waiters[0] is waiter

    def seat_freed(self) -> None:
        """Wake the first waiter. Runs on any thread."""
        with self._lock:
            self.freed += 1
            waiter = self._waiters.popleft() if self._waiters else None
        if waiter is not None:
            waiter.get_loop().call_soon_threadsafe(self._wake, waiter)

    def _wake(self, waiter: asyncio.Future) -> None:
        if waiter.done():
            self.seat_freed()  # its search left meanwhile: the place goes to the next
        else:
            waiter.set_result(None)


_line = _Line()
on_queue_seat_freed(lambda: _line.seat_freed())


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

    Nothing here runs on the event loop but the awaits. The embedding space's
    signature is read on a thread, without a model load; the source and the
    stored vectors are checked before the model is touched; and only when there
    are vectors to score does one embed-pool call, under one admission wait, both
    ask whether the model can embed and embed the query. The SQL, the ranking and
    the Bedrock leg run on a thread of their own.
    """
    query = normalized_query(query)
    embed_sig = None
    if embedder is not None:
        embed_sig = await asyncio.to_thread(embedder_signature, embedder)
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
    if embedder is None:
        available = False
    elif plan.get("embed"):
        available, query_vec = await _embed_query(embedder, query, embed_sig)
    else:
        # Nothing to score: the model is not asked, so it is not loaded either.
        available = await asyncio.to_thread(known_availability, embedder)
    results = await asyncio.to_thread(
        search,
        store,
        query,
        limit,
        source_id=source_id,
        namespace=namespace,
        scope=scope,
        query_vec=query_vec,
        embed_sig=embed_sig if query_vec is not None else None,
    )
    return {"results": results, "available": available}


async def _embed_query(embedder: Any, query: str, embed_sig: str | None) -> tuple[bool, Any]:
    """``(available, vector)``: :func:`embed_in_space` in one embed-pool slot; while
    the model's queue is full, the search waits in :class:`_Line` and tries again
    when a place frees, for :data:`QUEUE_WAIT_SECS` in all.

    A new search goes behind any search already waiting. While it waits it holds
    no pool slot and no thread, only a future on the event loop, and a cancelled
    search leaves the line. A pool still busy past its admission wait, and a model
    that is missing, failed or switched, answer at once without the vector leg.
    """
    loop = asyncio.get_running_loop()
    give_up = loop.time() + QUEUE_WAIT_SECS
    admission = EMBED_ADMISSION_SECS
    # Behind the searches already waiting, so a newcomer cannot take their place.
    wait_first = _line.busy()
    front = False
    while True:
        freed_before = _line.freed
        if not wait_first:
            try:
                return await run_in_embed_pool(
                    embed_in_space, embedder, query, embed_sig, _admission_timeout=admission
                )
            except EmbedAdmissionTimeout:
                return False, None
            except EmbeddingQueueBusy:
                front = True  # it keeps its place at the head of the line
        wait_first = False
        if not await _wait_in_line(loop, give_up, freed_before, front=front):
            return False, None
        # A retry's admission wait stays inside the queue wait's bound.
        admission = max(give_up - loop.time(), 0.001)


async def _wait_in_line(
    loop: asyncio.AbstractEventLoop, give_up: float, freed_before: int, *, front: bool
) -> bool:
    """Wait for a place; False when the queue wait ran out first."""
    waiter = loop.create_future()
    if not _line.join(waiter, freed_before, front=front):
        return loop.time() < give_up  # a place freed meanwhile: try again now

    def leave() -> None:
        # Cancelled first, so a wake already on its way finds it done and moves on.
        waiter.cancel()
        _line.leave(waiter)

    try:
        while True:
            left = give_up - loop.time()
            if left <= 0:
                leave()
                return False
            try:
                await asyncio.wait_for(asyncio.shield(waiter), min(left, QUEUE_RETRY_SECS))
                return True
            except TimeoutError:
                if _line.first(waiter):
                    leave()  # the safety net: the first tries again anyway
                    return True
    except BaseException:
        leave()
        raise


def embed_in_space(embedder: Any, query: str, embed_sig: str) -> tuple[bool, Any]:
    """``(available, vector)`` for *query*, in the space *embed_sig* names.

    Runs inside one embed-pool slot. A model that cannot embed, an embed that
    returns nothing, or a model switched to another space while the search waited
    all give ``(False, None)``: the search then answers from keyword and graph
    matches and the tool says so. An embed the model's queue refused for being full
    raises :class:`EmbeddingQueueBusy` instead, so :func:`_embed_query` can try again.
    """
    if not embedder.is_available():
        return False, None
    with watch_queue_refusal() as refused:
        vec = embedder.embed(query)
        if vec is None and refused():
            raise EmbeddingQueueBusy("embedding queue is busy")
    if vec is None or embedder_signature(embedder) != embed_sig:
        return False, None
    return True, vec


def known_availability(embedder: Any) -> bool:
    """Whether the model could embed, answered without touching it.

    For a search with no stored vector to score (see
    ``InProcessEmbedder.availability_without_load``); an embedder without that
    seam answers with its own non-loading ``is_available``.
    """
    without_load = getattr(embedder, "availability_without_load", None)
    if callable(without_load):
        return bool(without_load())
    return bool(embedder.is_available())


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
