"""Lazy preview ranking helpers for knowledge search weight tuning.

Kept out of ``retrieval.py`` so MCP servers that only run ``search()`` do not
load preview-only code on start-up.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

from kiro_crew.knowledge.retrieval import (
    DEFAULT_GRAPH_RRF_WEIGHT,
    DEFAULT_KEYWORD_RRF_WEIGHT,
    DEFAULT_RRF_K,
    DEFAULT_SEARCH_WEIGHT_SUM,
    DEFAULT_SEARCH_WEIGHTS,
    SEARCH_WEIGHT_MAX,
    SEARCH_WEIGHT_MIN,
    VECTOR_RRF_WEIGHT,
)

if TYPE_CHECKING:
    from kiro_crew.knowledge.audience import Scope
    from kiro_crew.knowledge.retrieval import HybridRetriever

# Match the library's default first-page search pool (limit=20, want=limit*3=60,
# per-leg fetch = want*2 = 120) so preview ranks reflect the real library order.
_PREVIEW_MIN_POOL_LIMIT = 60


def normalize_search_weights(
    weights: tuple[float, float, float] | None,
) -> tuple[float, float, float]:
    """Normalize ``(keyword, graph, semantic)`` weights to sum to ``DEFAULT_SEARCH_WEIGHT_SUM``."""
    if weights is None:
        return DEFAULT_SEARCH_WEIGHTS
    cleaned: list[float] = []
    for w in weights:
        if isinstance(w, bool):
            cleaned.append(0.0)
            continue
        try:
            f = float(w)
        except (TypeError, ValueError, OverflowError):
            cleaned.append(0.0)
            continue
        cleaned.append(0.0 if not math.isfinite(f) or f <= 0.0 else min(f, SEARCH_WEIGHT_MAX))
    total = sum(cleaned)
    if total <= 0.0:
        return DEFAULT_SEARCH_WEIGHTS
    return (
        (cleaned[0] / total) * DEFAULT_SEARCH_WEIGHT_SUM,
        (cleaned[1] / total) * DEFAULT_SEARCH_WEIGHT_SUM,
        (cleaned[2] / total) * DEFAULT_SEARCH_WEIGHT_SUM,
    )


def read_search_weights(source: Any) -> tuple[float, float, float]:
    """Read normalized ``(keyword, graph, semantic)`` weights from config or dict."""
    if isinstance(source, dict):
        sec = source.get("knowledge", {})
        if not isinstance(sec, dict):
            return DEFAULT_SEARCH_WEIGHTS
        raw = (
            sec.get("keyword_weight", DEFAULT_KEYWORD_RRF_WEIGHT),
            sec.get("graph_weight", DEFAULT_GRAPH_RRF_WEIGHT),
            sec.get("semantic_weight", VECTOR_RRF_WEIGHT),
        )
    else:
        k = getattr(source, "knowledge", source)
        raw = (
            getattr(k, "keyword_weight", DEFAULT_KEYWORD_RRF_WEIGHT),
            getattr(k, "graph_weight", DEFAULT_GRAPH_RRF_WEIGHT),
            getattr(k, "semantic_weight", VECTOR_RRF_WEIGHT),
        )
    return normalize_search_weights(raw)


def raw_search_weights(source: Any) -> tuple[float, float, float]:
    """Read unnormalized finite ``(keyword, graph, semantic)`` weights for display."""
    if isinstance(source, dict):
        section = source.get("knowledge", {})
        if not isinstance(section, dict):
            return DEFAULT_SEARCH_WEIGHTS
        vals = (
            section.get("keyword_weight", DEFAULT_KEYWORD_RRF_WEIGHT),
            section.get("graph_weight", DEFAULT_GRAPH_RRF_WEIGHT),
            section.get("semantic_weight", VECTOR_RRF_WEIGHT),
        )
    else:
        knowledge = getattr(source, "knowledge", source)
        vals = (
            getattr(knowledge, "keyword_weight", DEFAULT_KEYWORD_RRF_WEIGHT),
            getattr(knowledge, "graph_weight", DEFAULT_GRAPH_RRF_WEIGHT),
            getattr(knowledge, "semantic_weight", VECTOR_RRF_WEIGHT),
        )
    out: list[float] = []
    for default, val in zip(DEFAULT_SEARCH_WEIGHTS, vals, strict=True):
        if isinstance(val, bool):
            out.append(default)
            continue
        try:
            f = float(val)
        except (TypeError, ValueError, OverflowError):
            out.append(default)
            continue
        if not math.isfinite(f):
            out.append(default)
        else:
            out.append(max(SEARCH_WEIGHT_MIN, min(SEARCH_WEIGHT_MAX, f)))
    if sum(out) <= 0.0:
        return DEFAULT_SEARCH_WEIGHTS
    return (out[0], out[1], out[2])


def _leg_entry(rank: int | None, weight: float, total: float) -> dict | None:
    if rank is None or weight <= 0.0:
        return None
    raw = 1.0 / (DEFAULT_RRF_K + rank)
    weighted = weight * raw
    return {
        "rank": rank,
        "raw": raw,
        "weighted": weighted,
        "share": (weighted / total) if total > 0.0 else 0.0,
    }


def _attach_breakdown(
    rows: list[dict],
    kw_ranks: dict[str, int],
    gr_ranks: dict[str, int],
    vec_ranks: dict[str, int],
    weights: tuple[float, float, float],
) -> None:
    kw_w, gr_w, vec_w = weights
    for row in rows:
        item_id = row["id"]
        score = row["score"]
        row["leg_scores"] = {
            "keyword": _leg_entry(kw_ranks.get(item_id), kw_w, score),
            "graph": _leg_entry(gr_ranks.get(item_id), gr_w, score),
            "vector": _leg_entry(vec_ranks.get(item_id), vec_w, score),
        }


def _fuse_and_build(
    retriever: HybridRetriever,
    kw: list[tuple[str, int]],
    gr: list[tuple[str, int]],
    vec: list[tuple[str, int]] | None,
    *,
    limit: int,
    scope: Scope,
    weights: tuple[float, float, float],
) -> list[dict]:
    from kiro_crew.knowledge.retrieval import _CANDIDATE_IN_CHUNK

    fused = retriever._rrf_fuse(kw, gr, vec, k=DEFAULT_RRF_K, weights=weights)
    all_ids = [item_id for item_id, _ in fused]
    items_cache: dict[str, dict] = {}
    for start in range(0, len(all_ids), _CANDIDATE_IN_CHUNK):
        chunk = all_ids[start : start + _CANDIDATE_IN_CHUNK]
        placeholders = ",".join("?" * len(chunk))
        for row in retriever.store.db.execute(
            "SELECT id, title, summary, content, source_id, updated_at "
            f"FROM items WHERE id IN ({placeholders})",  # noqa: S608
            chunk,
        ).fetchall():
            items_cache[row["id"]] = dict(row)

    fused.sort(
        key=lambda item_score: (
            item_score[1],
            items_cache.get(item_score[0], {}).get("updated_at", ""),
        ),
        reverse=True,
    )
    kw_ids = {i for i, _ in kw}
    gr_ids = {i for i, _ in gr}
    vec_ids = {i for i, _ in (vec or [])}

    def _row(item_id: str, score: float) -> dict | None:
        item = items_cache.get(item_id)
        if not item:
            return None
        types = []
        if item_id in kw_ids:
            types.append("keyword")
        if item_id in gr_ids:
            types.append("graph")
        if item_id in vec_ids:
            types.append("vector")
        return {
            "id": item_id,
            "title": item["title"],
            "summary": item.get("summary"),
            "content": item["content"],
            "score": score,
            "source": item.get("source_id"),
            "match_type": "+".join(types),
        }

    picks = fused[:limit]
    if kw and weights[0] > 0.0:
        top_kw_id = kw[0][0]
        if all(item_id != top_kw_id for item_id, _ in picks):
            picks += [(i, s) for i, s in fused if i == top_kw_id]
    rows = [r for item_id, score in picks if (r := _row(item_id, score)) is not None]
    if scope:
        rows = [
            r for r in rows if not scope.hides_source(retriever.store.db, r.get("source") or "")
        ]
    return rows


def run_preview_search(
    retriever: HybridRetriever,
    query: str,
    limit: int = 10,
    source_id: str | None = None,
    namespace: str | None = None,
    status: str | None = "active",
    scope: Scope | None = None,
    *,
    baseline_weights: tuple[float, float, float] | None = None,
    proposed_weights: tuple[float, float, float] | None = None,
) -> dict:
    """Run retrieval legs once and compare baseline vs proposed weight rankings."""
    from kiro_crew.knowledge.audience import EVERYTHING

    active_scope = EVERYTHING if scope is None else scope
    query = query.encode("utf-8", "replace").decode("utf-8")
    base_norm = (
        retriever.weights
        if baseline_weights is None
        else normalize_search_weights(baseline_weights)
    )
    prop_norm = (
        base_norm if proposed_weights is None else normalize_search_weights(proposed_weights)
    )
    fetch_weights = (
        max(base_norm[0], prop_norm[0]),
        max(base_norm[1], prop_norm[1]),
        max(base_norm[2], prop_norm[2]),
    )
    pool_limit = max(limit, _PREVIEW_MIN_POOL_LIMIT)
    kw = (
        retriever._keyword_search(
            query,
            limit=pool_limit * 2,
            source_id=source_id,
            namespace=namespace,
            status=status,
            scope=active_scope,
        )
        if fetch_weights[0] > 0.0
        else []
    )
    gr = (
        retriever._graph_search(query, limit=pool_limit * 2, status=status, scope=active_scope)
        if fetch_weights[1] > 0.0
        else []
    )
    vec = (
        retriever._vector_search(
            query,
            limit=pool_limit * 2,
            source_id=source_id,
            namespace=namespace,
            status=status,
            scope=active_scope,
        )
        if fetch_weights[2] > 0.0
        else None
    )
    kw_ranks = {i: r for i, r in kw}
    gr_ranks = {i: r for i, r in gr}
    vec_ranks = {i: r for i, r in (vec or [])}

    baseline = _fuse_and_build(
        retriever,
        kw if base_norm[0] > 0.0 else [],
        gr if base_norm[1] > 0.0 else [],
        vec if base_norm[2] > 0.0 else None,
        limit=limit,
        scope=active_scope,
        weights=base_norm,
    )
    proposed = _fuse_and_build(
        retriever,
        kw if prop_norm[0] > 0.0 else [],
        gr if prop_norm[1] > 0.0 else [],
        vec if prop_norm[2] > 0.0 else None,
        limit=limit,
        scope=active_scope,
        weights=prop_norm,
    )
    _attach_breakdown(
        baseline,
        kw_ranks if base_norm[0] > 0.0 else {},
        gr_ranks if base_norm[1] > 0.0 else {},
        vec_ranks if base_norm[2] > 0.0 else {},
        base_norm,
    )
    _attach_breakdown(
        proposed,
        kw_ranks if prop_norm[0] > 0.0 else {},
        gr_ranks if prop_norm[1] > 0.0 else {},
        vec_ranks if prop_norm[2] > 0.0 else {},
        prop_norm,
    )

    base_rank = {row["id"]: idx for idx, row in enumerate(baseline, start=1)}
    prop_rank = {row["id"]: idx for idx, row in enumerate(proposed, start=1)}
    for idx, row in enumerate(baseline, start=1):
        row["rank"] = idx
        row["next_rank"] = prop_rank.get(row["id"])
    for idx, row in enumerate(proposed, start=1):
        prev = base_rank.get(row["id"])
        row["rank"] = idx
        row["baseline_rank"] = prev
        row["rank_delta"] = None if prev is None else prev - idx

    # If the vector leg was requested, None means embedding failed (unavailable),
    # whereas [] is a valid search with no matches.
    vector_available = (
        vec is not None if fetch_weights[2] > 0.0 else (retriever.embedder is not None)
    )
    return {
        "query": query,
        "baseline": baseline,
        "proposed": proposed,
        "baseline_weights": {
            "keyword": base_norm[0],
            "graph": base_norm[1],
            "semantic": base_norm[2],
        },
        "proposed_weights": {
            "keyword": prop_norm[0],
            "graph": prop_norm[1],
            "semantic": prop_norm[2],
        },
        "vector_available": vector_available,
    }
