"""Bounded, opt-in embedding/rerank execution for configured model endpoints.

This is NOT a chat model adapter or a persistent vector database. Inputs are
explicit text snippets from a Crew-authorized tool call. Each request uses a
configured provider/model and the host tool permission boundary; no implicit
workspace scan, remote discovery or background indexing is performed.
"""
from __future__ import annotations

import json
import math
import urllib.request
from typing import Any, Callable

from ...resource_contracts import ModelSpec, ProviderSpec
from ...config import KiroByoConfig
from ...providers.base import ProviderError
from ...providers.http_sse import standard_json_headers
from ...specialized_transport import specialist_endpoint, read_json_response
from ...specialist_router import specialist_candidates, choose_task_specialist, SpecialistCoolingDown


class RetrievalError(RuntimeError):
    pass


def _finite_number(value: Any) -> float | None:
    """Validate untrusted JSON numbers without overflowing int-to-float conversion."""
    if type(value) not in (int, float):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def retrieval_models(config: KiroByoConfig, kind: str) -> list[tuple[ProviderSpec, ModelSpec]]:
    """Shared task/adapter gate; unmatched protocols are catalogue-only."""
    return specialist_candidates(config, kind)


def has_retrieval_models(config: KiroByoConfig) -> bool:
    return bool(retrieval_models(config, "embedding") or retrieval_models(config, "rerank"))


def _choose(config: KiroByoConfig, kind: str, choice: str, *,
            pack: str = "", policy: str = "", skipped_stages: dict[str, str] | None = None) -> tuple[ProviderSpec, ModelSpec, dict] | None:
    if not retrieval_models(config, kind) and not choice:
        return None
    try:
        return choose_task_specialist(config, kind, model=choice, pack=pack, policy=policy)
    except SpecialistCoolingDown as exc:
        # Auto may plan a smaller operation before any paid dispatch. Explicit
        # modes and explicit model pins never silently change the requested plan.
        if skipped_stages is not None and not choice:
            skipped_stages[kind] = "connection_cooldown"
            return None
        raise RetrievalError(f"{kind} specialist temporarily cooling down") from exc
    except ValueError as exc:
        raise RetrievalError(f"{kind} model is not enabled/compatible in the current connection: {choice}") from exc
    except RuntimeError as exc:
        raise RetrievalError(f"{kind} selection policy is unavailable") from exc


def _endpoint(provider: ProviderSpec, kind: str) -> str:
    try:
        return specialist_endpoint(provider, "embeddings" if kind == "embedding" else "rerank",
                                   cohere_v2=kind == "rerank" and provider.type == "cohere-v2")
    except ProviderError as exc:
        raise RetrievalError("invalid configured retrieval endpoint") from exc


def _post(provider: ProviderSpec, kind: str, model: ModelSpec, payload: dict[str, Any], *,
          opener: Callable[..., Any] | None = None) -> dict[str, Any]:
    headers = standard_json_headers(provider)
    headers["Accept"] = "application/json"
    request = urllib.request.Request(
        _endpoint(provider, kind),
        json.dumps({"model": model.wire_model_id, **payload}, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    return read_json_response(request, timeout=min(30.0, max(2.0, provider.timeout_seconds)),
                              max_bytes=4 * 1024 * 1024, label=kind,
                              error_type=RetrievalError, opener=opener, health_provider=provider)


def _embedding_scores(provider: ProviderSpec, model: ModelSpec, query: str, documents: list[str], *,
                      opener: Callable[..., Any] | None = None) -> list[float]:
    payload = _post(provider, "embedding", model, {"input": [query, *documents], "encoding_format": "float"}, opener=opener)
    data = payload.get("data")
    if not isinstance(data, list) or len(data) != len(documents) + 1:
        raise RetrievalError("embedding response count mismatch")
    vectors: list[list[float | int] | None] = [None] * len(data)
    for row in data:
        if not isinstance(row, dict) or type(row.get("index")) is not int:
            raise RetrievalError("invalid embedding row index")
        idx = row["index"]
        vec = row.get("embedding")
        if idx < 0 or idx >= len(vectors) or vectors[idx] is not None or not isinstance(vec, list) or not vec or len(vec) > 16384:
            raise RetrievalError("invalid or duplicate embedding vector")
        if any(_finite_number(value) is None for value in vec):
            raise RetrievalError("non-finite embedding vector")
        # JSON is request-local. Reuse its lists; convert numbers at arithmetic
        # sites to preserve the original floating-point semantics.
        vectors[idx] = vec
    if any(vec is None for vec in vectors):
        raise RetrievalError("missing embedding vector")
    query_vec = vectors[0]
    assert query_vec is not None
    norm_q = math.sqrt(sum(float(value) * float(value) for value in query_vec))
    if not norm_q or not math.isfinite(norm_q):
        raise RetrievalError("empty query embedding")
    scores: list[float] = []
    for doc_vec in vectors[1:]:
        assert doc_vec is not None
        if len(doc_vec) != len(query_vec):
            raise RetrievalError("embedding dimension mismatch")
        norm_d = math.sqrt(sum(float(value) * float(value) for value in doc_vec))
        if not norm_d or not math.isfinite(norm_d):
            raise RetrievalError("empty document embedding")
        scores.append(round(max(-1.0, min(1.0, sum(float(a) * float(b) for a, b in zip(query_vec, doc_vec)) / (norm_q * norm_d))), 6))
    return scores


def _rerank_scores(provider: ProviderSpec, model: ModelSpec, query: str, documents: list[str], *,
                   opener: Callable[..., Any] | None = None) -> list[tuple[int, float]]:
    payload = _post(provider, "rerank", model, {"query": query, "documents": documents, "top_n": len(documents)}, opener=opener)
    results = payload.get("results")
    if not isinstance(results, list) or len(results) != len(documents):
        # We asked the provider for top_n=len(documents). Returning fewer
        # silently drops candidates and can falsely satisfy caller top_n.
        # A paid request is not replayed after this validation failure.
        raise RetrievalError("rerank response count mismatch")
    ranked: list[tuple[int, float]] = []
    seen: set[int] = set()
    for row in results:
        if not isinstance(row, dict):
            raise RetrievalError("invalid rerank result")
        index, score = row.get("index"), row.get("relevance_score")
        if type(index) is not int or not (0 <= index < len(documents)) or index in seen:
            raise RetrievalError("invalid rerank index")
        finite_score = _finite_number(score)
        if finite_score is None:
            raise RetrievalError("invalid rerank score")
        seen.add(index)
        ranked.append((index, finite_score))
    return sorted(ranked, key=lambda row: (-row[1], row[0]))


def semantic_search(config: KiroByoConfig, query: str, documents: list[str], *,
                    mode: str = "auto", top_n: int = 5,
                    embedding_model: str = "", rerank_model: str = "",
                    opener: Callable[..., Any] | None = None,
                    pack: str = "", policy: str = "") -> dict[str, Any]:
    if mode not in {"auto", "embedding", "rerank", "hybrid"}:
        raise RetrievalError("unknown retrieval mode")
    if not isinstance(query, str) or not query.strip() or len(query) > 1000:
        raise RetrievalError("query must contain 1-1000 characters")
    if not isinstance(documents, list) or not (1 <= len(documents) <= 20) or any(
        not isinstance(doc, str) or not doc.strip() or len(doc) > 4000 for doc in documents
    ):
        raise RetrievalError("documents must contain 1-20 text snippets (1-4000 chars each)")
    if type(top_n) is not int or not 1 <= top_n <= 10:
        raise RetrievalError("top_n must be between 1 and 10")
    top_n = min(top_n, len(documents))
    skipped_stages: dict[str, str] = {}
    auto_skip = skipped_stages if mode == "auto" else None
    embed = _choose(config, "embedding", embedding_model, pack=pack, policy=policy, skipped_stages=auto_skip) if mode in {"auto", "embedding", "hybrid"} else None
    rerank = _choose(config, "rerank", rerank_model, pack=pack, policy=policy, skipped_stages=auto_skip) if mode in {"auto", "rerank", "hybrid"} else None
    if mode in {"embedding", "hybrid"} and embed is None or mode in {"rerank", "hybrid"} and rerank is None:
        raise RetrievalError("required specialized model is not configured")
    if embed is None and rerank is None:
        if skipped_stages:
            raise RetrievalError("no eligible retrieval model (connection cooldown); request not sent")
        raise RetrievalError("no configured embedding/rerank model; add one through the provider and ability drawer")
    scores = _embedding_scores(*embed[:2], query, documents, opener=opener) if embed else None
    shortlist = sorted(range(len(documents)), key=lambda idx: (-scores[idx], idx)) if scores is not None else list(range(len(documents)))
    # Hybrid reranks the 12 embedding-selected snippets. Rerank-only must
    # rank all explicitly approved snippets (at most 20), not a biased prefix.
    if rerank is not None:
        if scores is not None:
            shortlist = shortlist[:12]
        reranked = _rerank_scores(*rerank[:2], query, [documents[idx] for idx in shortlist], opener=opener)
        chosen = [(shortlist[idx], score) for idx, score in reranked[:top_n]]
    else:
        chosen = [(idx, scores[idx]) for idx in shortlist[:top_n]]
    return {
        "method": "embedding+rerank" if embed and rerank else "embedding" if embed else "rerank",
        "embedding_model": embed[1].key if embed else None,
        "embedding_route": embed[2] if embed else None,
        "rerank_model": rerank[1].key if rerank else None,
        "rerank_route": rerank[2] if rerank else None,
        "score_kind": "rerank_relevance" if rerank else "cosine_similarity",
        "results": [{"index": idx, "score": round(score, 6), "text": documents[idx]} for idx, score in chosen],
        "source": "explicit_tool_documents_only",
        "persisted": False,
        **({"skipped_stages": skipped_stages} if skipped_stages else {}),
    }
