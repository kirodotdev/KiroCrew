"""On-demand recall: one bounded evidence payload over the selected store.

``recall`` embeds the question at most once, then reads facts, episodes and
lessons with that single result under the store lock; a vector space that
changed in between discards the partial answer and retries lexically without a
second inference. ``recall_once`` fits the evidence into the character cap,
lets the ``memory.recall`` decision hook narrow the episodes the budget chose,
and renders the payload from the evidence it selected.
"""

from __future__ import annotations

import dataclasses
import logging
from typing import TYPE_CHECKING, Callable

from kiro_crew import memory_recall_filters as recall_filters
from kiro_crew import memory_usage, memory_v2
from kiro_crew.embeddings import PRIORITY_INTERACTIVE, enter_work_phase
from kiro_crew.vector_memory_runtime import embedding as _embedding
from kiro_crew.vector_memory_runtime import episodic_search as _episodic_search
from kiro_crew.vector_memory_runtime import lessons as _lessons
from kiro_crew.vector_memory_runtime.embedding import _RecallQuery, _RecallSpaceChanged

if TYPE_CHECKING:
    from pathlib import Path

    from kiro_crew.memory_recall_filters import RecallFilters
    from kiro_crew.vector_memory import VectorMemoryStore

# The store's own logger: callers and tests filter on it by name.
logger = logging.getLogger("kiro_crew.vector_memory")


def _kept_episodes(
    results: list[dict],
    keep: Callable[[list[dict]], list[dict] | None] | None,
) -> list[dict]:
    """*results* narrowed by *keep*, or *results* unchanged.

    Every unusable answer keeps the full result: ``None`` (no decision), a raise, a
    non-sequence, and a row the search did not produce. The last one matters most -- a
    hook may REMOVE entries and nothing else, so an answer carrying an unknown row is
    treated as unusable rather than returned, and a recall can never hand back a memory
    its own search did not rank.

    Identity, not equality, is what membership is judged on: two distinct episodes
    can hold equal dicts, and a membership test by value would let one answer
    admit the other.

    Ranked order is preserved: the walk is over *results*, so a hook's own ordering is
    discarded. A keep/drop answer says nothing about rank.
    """
    if keep is None:
        return results
    try:
        narrowed = keep(list(results))
    except Exception:
        logger.debug("Episodic keep hook failed; injecting the similarity result")
        return results
    if narrowed is None:
        return results
    if not isinstance(narrowed, list):
        logger.debug(
            "Episodic keep hook returned %s; injecting the similarity result", type(narrowed)
        )
        return results
    offered = {id(row) for row in results}
    if any(id(row) not in offered for row in narrowed):
        logger.debug("Episodic keep hook named a row this search did not rank; injecting it whole")
        return results
    # Ranked order is the search's, so the hook's own ordering is discarded: it
    # answered a keep/drop question, which says nothing about rank.
    chosen = {id(row) for row in narrowed}
    return [row for row in results if id(row) in chosen]


def get_context_preview(store: VectorMemoryStore, query_text: str = "") -> dict:
    """Preview what would be injected into context (for debugging).

    Reports the UNSCOPED view and takes no ``project_dir``: its callers, the
    dashboard's context-preview and observability endpoints, have no project to
    pass, and a knob nobody turns still has to be read and trusted by whoever
    comes next.
    """
    if store.algorithm_version == "v2":
        return store.recall(query_text)
    semantic = store.get_semantic_context(query_text=query_text)
    episodic = store.get_episodic_context(query_text=query_text)
    lessons = store.get_lessons_context(query_text=query_text)
    return {
        "semantic_chars": len(semantic),
        "episodic_chars": len(episodic),
        "lessons_chars": len(lessons),
        "total_chars": len(semantic) + len(episodic) + len(lessons),
        "semantic_preview": semantic[:500],
        "episodic_preview": episodic[:500],
        "lessons_count": len(store.get_lessons()),
    }


def check_recall_query(store: VectorMemoryStore, query: _RecallQuery | None) -> None:
    """Called under the store lock before a read and before publication."""
    if query is not None and query.generation is not None:
        from kiro_crew import embeddings

        if (
            store.embed_fn is embeddings.make_sync_embed_fn()
            and embeddings.store_embedding_space_is_stale(store)
        ):
            raise _RecallSpaceChanged
        if (
            query.generation != store._space_generation
            or query.signature != store.recorded_embedding_space()
            or not store._embedding_current(query.vector)
        ):
            raise _RecallSpaceChanged


#: Time the search after the query embed keeps for itself: the embed stops waiting
#: this long before the caller's deadline, and the recall ranks by words alone.
#: Measured, not guessed: on CI (run 53140262853, a 22,200-row member store, 20
#: recalls at once during a cold start) the search after the embed took p95 2.34 s
#: and at most 3.36 s for the recalls the index answered.
SEARCH_RESERVE_SECS = 2.5

#: The agent's note on a recall whose embed ran out of time (``recall_notice``).
WORDS_ONLY_NOTICE = (
    "Search by meaning was busy, so these results match by words only. "
    "Search again in a moment, or try other words."
)


def _embed_query(store: VectorMemoryStore, query_text: str) -> tuple[list[float] | None, bool]:
    """The query vector, and whether the embed ran out of time for it.

    The wait is bounded by the caller's ``embedding_work`` deadline minus
    :data:`SEARCH_RESERVE_SECS`, on a copy of the same work (same cancellation and
    phases), so a queued embed that runs late leaves the queue and the recall
    answers by words inside the deadline. An embed the model already started runs
    to its end: native inference cannot stop. A late vector the model still
    returns goes to the embed cache, so the next recall of the words finds it.
    """
    from kiro_crew.embeddings import embedding_work

    work = embedding_work.get()
    if work is None:
        return store._try_embed(query_text, PRIORITY_INTERACTIVE, query=True), False
    bounded = dataclasses.replace(work, deadline=work.deadline - SEARCH_RESERVE_SECS)
    token = embedding_work.set(bounded)
    try:
        vector = store._try_embed(query_text, PRIORITY_INTERACTIVE, query=True)
    finally:
        embedding_work.reset(token)
    return vector, vector is None and bounded.expired()


def recall(
    store: VectorMemoryStore,
    query_text: str,
    *,
    cap: int = 3000,
    project_dir: str | Path | None = None,
    keep: Callable[[list[dict]], list[dict] | None] | None = None,
    conversation_id: str = "",
    session_affinity: float = 0.0,
    recency_boost: float = 0.0,
    filters: RecallFilters | None = None,
) -> dict:
    """Compute once; discard mixed-space results and retry keyword-only once.

    *keep*, when given, may narrow the recalled EPISODES before they are returned;
    it returns ``None`` to keep every one. It is the seam the ``memory.recall``
    decision point attaches to (``decisions/points/memory_recall.py``), reached
    through the ``memory_recall`` tool, and it is a callable rather than a filtered
    list so this method still owns the search: a hook that raises, returns a
    non-list, or names rows this search did not produce leaves the recall result
    exactly as it is.
    """
    enter_work_phase("search")
    with store._db_lock:
        generation = store._space_generation
        signature = store.recorded_embedding_space()
    enter_work_phase("embed")
    vector, late = (
        _embed_query(store, query_text)
        if query_text.strip() and cap > 0 and store.embed_fn
        else (None, False)
    )
    enter_work_phase("search")

    def attempt(query: _RecallQuery) -> dict:
        # Each attempt reads eligibility afresh and shares those reads only within itself.
        with recall_filters.eligibility_share(store):
            return store._recall_once(
                query_text,
                cap=cap,
                project_dir=project_dir,
                query=query,
                keep=keep,
                conversation_id=conversation_id,
                session_affinity=session_affinity,
                recency_boost=recency_boost,
            )

    try:
        result = attempt(_RecallQuery(vector, generation, signature, filters))
    except _RecallSpaceChanged:
        # No inference on the retry, even when the first inference failed.
        # Keyword ranking cannot mix vector spaces during another switch.
        result = attempt(_RecallQuery(None, None, None, filters))
    if late:
        from kiro_crew.memory_recall import add_recall_notice

        add_recall_notice(result, WORDS_ONLY_NOTICE)
    return result


def _versioned(evidence: dict, row: dict, secret: bytes | None) -> dict:
    """*evidence* with the version of *row*'s value, which its context line shows.

    Set before the line is sized, so the budget counts the ``@<version>``.
    """
    from kiro_crew.memory_verdicts import version

    shown = version(row, secret)
    if shown:
        evidence["version"] = shown
    return evidence


def recall_once(
    store: VectorMemoryStore,
    query_text: str,
    *,
    cap: int,
    project_dir: str | Path | None,
    query: _RecallQuery,
    keep: Callable[[list[dict]], list[dict] | None] | None = None,
    conversation_id: str = "",
    session_affinity: float = 0.0,
    recency_boost: float = 0.0,
) -> dict:
    """Bounded on-demand member context with the evidence actually selected.

    Reads only this store, using its existing V1 or V2 ranking policy.
    """
    from kiro_crew import memory_recall
    from kiro_crew.memory_recall import (
        bound_recall_payload,
        context_line_head,
        recall_evidence,
        v2_operating_point,
    )

    filters = query.filters

    def retrieval(facts: list[dict], episodes: list[dict]) -> dict:
        evidence: dict = {"facts": facts, "episodes": episodes}
        if filters is not None:
            evidence["filters"] = filters.describe()
        if store.algorithm_version == "v2":
            evidence["operating_point"] = v2_operating_point(
                store.recorded_embedding_space(),
                embed_fn=store.embed_fn,
                instructed=_embedding.query_is_instructed(query.vector),
            )
        return evidence

    cap = min(max(0, int(cap)), 12000)
    if not query_text.strip() or cap == 0:
        return {
            "algorithm_version": store.algorithm_version,
            "policy_revision": store.policy_revision,
            "semantic_context": "",
            "episodic_context": "",
            "lessons_context": "",
            "retrieval": retrieval([], []),
            "semantic_chars": 0,
            "episodic_chars": 0,
            "lessons_chars": 0,
            "total_chars": 0,
            "semantic_preview": "",
            "episodic_preview": "",
            "lessons_count": 0,
        }
    query_embedding = query.vector
    # Embed the original question once; lexical scoring uses its topic
    # terms so CJK question endings cannot suppress known facts.
    terms = memory_recall.recall_terms(query_text)
    # The V1 fact scan and lesson ranking fold stored text with ``str.lower()``
    # and V1's keyword episode search with SQLite ``LIKE``, so a word those folds
    # spell apart from its term ("Straße") would never match itself there. Those
    # three also get each such word as the question spells it, after every term,
    # so a five-word keyword window still holds the same terms.
    # shortcut: once a question has five or more terms that window holds no
    # spelling, so there V1's keyword episode search still misses such a word;
    # upgrade if that search reads more words or folds case itself.
    # Those three start from the alphanumeric split and its spellings: V1's fact scan
    # and the lesson ranking cut the terms again with ``\w``, which leaves a whole
    # Indic word as single letters.
    spellings = memory_recall.recall_spellings(query_text, marked_words=False)
    split_terms = memory_recall.recall_terms(query_text, marked_words=False)
    query_text = " ".join(sorted(terms))
    spelled_text = " ".join(
        [*sorted(split_terms), *sorted(word for words in spellings.values() for word in words)]
    )
    with recall_filters.as_of_scope(filters):
        if filters is not None and not filters.wants("fact"):
            facts = []
        elif store.algorithm_version == "v2":
            facts = store._semantic_candidates_v2(query_text, recall_query=query)
            if not query_text:
                # A question with no recall term is still a request, but an empty
                # term string is the fact read's no-request path, which keeps every
                # fact: keep only the ones its evidence admits.
                facts = [fact for fact in facts if fact["retrieval"]["admitted"]]
        else:
            facts = store._semantic_candidates_v1(spelled_text, recall_query=query)
        # A date filter narrows a ranked list, so look further down it first.
        episodic_limit = store._episodic_limit * (4 if filters is not None and filters.timed else 1)
        episodes = (
            []
            if filters is not None and not filters.wants("episode")
            else store.search_episodic(
                query_embedding=query_embedding,
                query_text=query_text if store.algorithm_version == "v2" else spelled_text,
                limit=episodic_limit,
                relevance_filter=True,
                recall_query=query,
                conversation_id=conversation_id,
                session_affinity=session_affinity,
                recency_boost=recency_boost,
            )
        )
    if filters is not None and filters.timed:
        facts = recall_filters.narrow(store, facts, "fact", filters)
        episodes = recall_filters.narrow(store, episodes, "episode", filters)[
            : store._episodic_limit
        ]
    for fact in facts:
        fact.setdefault("id", f"key:{fact['key']}")
        fact.pop("embedding", None)
        fact.setdefault("retrieval", {"reason": "v1_hybrid_match"})
    for episode in episodes:
        episode.pop("embedding", None)
        episode.setdefault(
            "retrieval",
            {
                "reason": (
                    "v1_vector_match" if query_embedding is not None else "v1_keyword_match"
                ),
                "cosine": episode.get("cosine_sim"),
            },
        )

    from kiro_crew import memory_verdicts

    secret = memory_verdicts.key(store)

    def fit(rows: list[dict], budget: int, *, episodic: bool) -> tuple[int, list[dict]]:
        """Select evidence that fits *budget* chars of ``[memory:id] body`` lines.

        Returns the characters those lines consume and the selected evidence.
        ``bound_recall_payload`` renders the model-facing context from the
        evidence, so there is one formatter and the two cannot drift. Each line
        is sized with that formatter's own :func:`memory_recall.context_line`.
        """
        chosen = []
        remaining = budget
        marker = "… [truncated]"
        for row in rows:
            if episodic:
                body = row["text"][: _episodic_search.EPISODIC_BLOCK_TEXT_CHARS]
            else:
                body = f"{store._fact_label(row)}: {memory_v2.visible_json(row['value_json'])}"
            evidence = _versioned(recall_evidence(row, body, episodic=episodic), row, secret)
            line = memory_recall.context_line(evidence, episodic=episodic)
            if len(line) > remaining:
                # V2 admitted this evidence already. Preserve one bounded,
                # locatable snippet when its full text alone exceeds this
                # section's share rather than silently dropping the row.
                framing = len(context_line_head(evidence, episodic=episodic)) + 1
                available = remaining - framing
                if available < 32 or available <= len(marker):
                    continue
                if not episodic:
                    label = store._fact_label(row)[: min(96, max(8, available // 3))]
                    value = memory_v2.visible_json(row["value_json"])
                    body = f"{label}: {value}"
                body = body[: available - len(marker)] + marker
                evidence = _versioned(recall_evidence(row, body, episodic=episodic), row, secret)
                evidence["text_truncated" if episodic else "snippet_truncated"] = True
                line = memory_recall.context_line(evidence, episodic=episodic)
            chosen.append(evidence)
            remaining -= len(line)
        return budget - remaining, chosen

    # Reserve the rules budget first; context never exceeds the requested
    # cap, including wrappers. Small caps may safely return no memory.
    # Recall is the only way a private store's or a non-default workspace's
    # lessons reach the model, so they stay in the payload.
    lessons_share = cap // 3
    # The lesson block notes its rows when it renders; they count only if the
    # bounded payload below still carries the block.
    with memory_usage.collect() as lesson_uses:
        lessons = (
            ""
            if filters is not None and not filters.wants("lesson")
            else store.get_lessons_context(
                spelled_text, cap=lessons_share, project_dir=project_dir, recall_query=query
            )
        )
    # Over the share means the one top-ranked lesson alone did not fit, so it
    # is shortened behind an in-text marker rather than dropped: an empty block
    # reads the same as "no lesson matched", exactly when the best match is the
    # long one. That needs the share to hold the block's frame, the marker and
    # one character of text: 239 characters for one in-scope lesson (a cap of
    # 717), and from 295 once the counts line appears (a cap of 885), one more
    # per extra digit in the counts. A query with no recall terms orders the
    # block "most recent" instead of "most relevant", two characters shorter,
    # so that floor is 293 (a cap of 879). Below that the block is omitted.
    if len(lessons) > lessons_share:
        lessons = _lessons.truncate_explicit_lessons(lessons, lessons_share)
    remainder = cap - len(lessons)
    wrapper_size = memory_recall.CONTEXT_WRAPPER_CHARS
    semantic_chars, facts = fit(facts, max(0, remainder // 2 - wrapper_size), episodic=False)
    if semantic_chars:
        semantic_chars += wrapper_size
    _, episodes = fit(episodes, max(0, remainder - semantic_chars - wrapper_size), episodic=True)
    # The decision seam, AFTER `fit` and before the payload is rendered. The
    # ordering is the rule: `fit` is the char budget, so it decides which ranked
    # episodes this recall would return. A hook shown the pre-budget list could drop
    # a high-ranked episode and free room a lower-ranked one then fits into, which is
    # the hook WIDENING the result rather than narrowing it. Screening what `fit`
    # selected can only shrink the payload, and `bound_recall_payload` below renders
    # the contexts and char counts from the evidence, so the numbers follow.
    if keep is not None:
        enter_work_phase("decision")
        episodes = _kept_episodes(episodes, keep)
        enter_work_phase("search")
    # Contexts, char counts and previews are rendered from the evidence here.
    result = bound_recall_payload(
        {
            "algorithm_version": store.algorithm_version,
            "policy_revision": store.policy_revision,
            "lessons_context": lessons,
            "retrieval": retrieval(facts, episodes),
            # The total the lesson block's counts line uses, not every stored row.
            "lessons_count": _lessons.count_session_lessons(store, project_dir),
        },
        context_cap=cap,
    )
    with store._db_lock:
        store._check_recall_query(query)
    if store.algorithm_version == "v2":
        # Noted only now: a space change above discards this answer for a retry,
        # and only the rows the bounded payload returns were used.
        evidence = result.get("retrieval") or {}
        rows = [*(evidence.get("facts") or ()), *(evidence.get("episodes") or ())]
        store._touch_last_accessed([row["id"] for row in rows if row.get("id")])
        if result.get("lessons_context"):
            memory_usage.replay(lesson_uses)
    return result
