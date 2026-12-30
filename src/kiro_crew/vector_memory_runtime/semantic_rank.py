"""Rank a resident V1 scoring set against one query with array arithmetic.

``semantic_candidates_v1`` scores every active fact on each context build. Its
per-row loop costs a few microseconds a row under the GIL, which on a store of
tens of thousands of facts is most of a turn's memory build and serializes
concurrent builds on one interpreter. This module computes the same scores for
the whole set at once, and can leave each result row unbuilt until a caller
reads it (:class:`RankedRows`).

Every value it returns equals what the loop returns, bit for bit and in the same
order:

- the keyword count is ``3 * |query & key terms| + |query & value terms|``, the
  sum ``_semantic_row_score`` takes, read from the term index for a row whose
  key text the index holds and tokenized the loop's way for one it does not;
- ``_keyword_score`` and ``_hybrid_score`` are the same IEEE operations applied
  elementwise, with no fused multiply-add and no reordering;
- the order is ``(-score, updated_at, key)``: ``np.lexsort`` on the negated
  scores and on a rank of ``(updated_at, key)`` computed once per set.

:func:`rank_resident` returns ``None`` when it cannot promise that, and the
caller then runs the loop.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from typing import TYPE_CHECKING, Any, overload

from kiro_crew import memory_record_metadata as record_meta
from kiro_crew.vector_memory_runtime import text_scoring as _text_scoring

if TYPE_CHECKING:
    from kiro_crew.vector_memory import VectorMemoryStore

#: ``scoring.derived`` entries this module keeps; each is a pure function of the
#: set's immutable rows (and, for the key-text misses, of the identities checked).
_TIE_RANK = "v1_tie_rank"
_RECORD_IDS = "v1_record_ids"
_ROW_KEYS = "v1_row_keys"
_KEY_TEXT_MISSES = "v1_key_text_misses"


def _tie_rank(scoring: Any, rows: list, np: Any):
    """Each row's position in ``(updated_at, key)`` order, or ``None`` if unorderable.

    A store with a NULL ``updated_at`` beside a text one cannot be ordered by the
    loop's sort key either; the loop then raises only on a tie, so this rung
    leaves such a set to it rather than raise where the loop would not.
    """
    held = scoring.derived.get(_TIE_RANK)
    if held is None:
        try:
            order = sorted(range(len(rows)), key=lambda i: (rows[i]["updated_at"], rows[i]["key"]))
        except TypeError:
            held = False
        else:
            held = np.empty(len(rows), dtype=np.int64)
            held[np.asarray(order, dtype=np.int64)] = np.arange(len(rows), dtype=np.int64)
        scoring.derived[_TIE_RANK] = held
    return None if held is False else held


def _record_ids(scoring: Any, rows: list) -> tuple:
    """Each row's eligibility record id, as the loop derives it from the key."""
    held = scoring.derived.get(_RECORD_IDS)
    if held is None:
        held = tuple(record_meta.record_identity_or_none("fact", raw["key"]) for raw in rows)
        scoring.derived[_RECORD_IDS] = held
    return held


def _key_text(store: VectorMemoryStore, key: str, identity: dict | None) -> str:
    label = key if identity is None else store._fact_label({"key": key, "identity": identity})
    return label.replace("_", " ").replace(".", " ")


def _row_identities(scoring: Any, rows: list, identities: dict) -> dict:
    """The entries of *identities* whose key is one of the set's rows.

    *identities* also holds lessons and facts the set does not rank, and only a
    row's own entry changes its key text. A row key with no entry is absent here,
    so an entry that appears for it later makes this dict differ.
    """
    keys = scoring.derived.get(_ROW_KEYS)
    if keys is None:
        keys = frozenset(raw["key"] for raw in rows)
        scoring.derived[_ROW_KEYS] = keys
    return {key: identity for key, identity in identities.items() if key in keys}


def _key_text_misses(
    store: VectorMemoryStore, scoring: Any, rows: list, key_texts: tuple, identities: dict
) -> tuple[int, ...]:
    """Rows whose key text under *identities* differs from the one the index holds.

    The loop compares every row's key text with the indexed one on each call. The
    answer depends only on the set, its index and the rows' own identities, so it
    is kept with a copy of those identities and reused while they are equal. Each
    identity dict is copied as well, because rows hand those dicts on.
    """
    own = _row_identities(scoring, rows, identities)
    held = scoring.derived.get(_KEY_TEXT_MISSES)
    if held is not None and held[0] is key_texts and held[1] == own:
        return held[2]
    misses = tuple(
        i
        for i, raw in enumerate(rows)
        if key_texts[i] != _key_text(store, raw["key"], own.get(raw["key"]))
    )
    snapshot = {key: dict(identity) for key, identity in own.items()}
    scoring.derived[_KEY_TEXT_MISSES] = (key_texts, snapshot, misses)
    return misses


def rank_resident(
    store: VectorMemoryStore,
    scoring: Any,
    rows: list,
    indexed: tuple,
    hits: Any,
    query_words: set[str],
    cosines: Any,
    *,
    query_has_vector: bool,
    instructed: bool,
    identities: dict,
    row_tokens: Callable[[str], frozenset[str]],
    value_text: Callable[[object], str],
    np: Any,
    lazy: bool = False,
) -> list[dict] | RankedRows | None:
    """The V1 candidates of a resident set, scored and ordered as the loop does.

    *hits* is the query's :class:`~term_index.QueryArrays`. *cosines* is the
    array of raw row cosines, or ``None`` when the query has no usable vector
    (every row's vector term is then 0.0, as the loop's scorer gives). With
    *lazy* the rows come as :class:`RankedRows`, built as they are read; without
    it, as a list. Returns ``None`` when the set cannot be ordered here.
    """
    n = len(rows)
    key_texts = indexed[1]
    if len(key_texts) != n or (cosines is not None and len(cosines) != n):
        # Row i's texts are the index's 2i and 2i + 1. A set and index whose
        # lengths disagree get whatever the loop does with them.
        return None
    rank = _tie_rank(scoring, rows, np)
    if rank is None:
        return None
    misses = _key_text_misses(store, scoring, rows, key_texts, identities)

    # Keyword overlap per row. The index's matched terms are already the query's,
    # so their counts are the intersections the loop takes. A row whose key text
    # the index does not hold is counted the loop's way instead.
    counts = hits.row_sums(n)
    if len(counts) != n:
        return None
    miss_terms: dict[int, frozenset[str] | set[str]] = {}
    for i in misses:
        raw = rows[i]
        key = raw["key"]
        identity = identities.get(key)
        label = key if identity is None else store._fact_label({"key": key, "identity": identity})
        key_words = _text_scoring._semantic_key_words(label, row_tokens)
        val_words = row_tokens(value_text(raw["value_json"]))
        counts[i] = 3 * len(query_words & key_words) + len(query_words & val_words)
        miss_terms[i] = query_words & (key_words | val_words)

    # _keyword_score, _hybrid_score and the loop's max(0.0, cosine), elementwise.
    keyword = np.where(counts > 0, np.minimum(counts / 10.0, 1.0), 0.0)
    if cosines is None:
        vector = np.zeros(n, dtype=np.float64)
    else:
        vector = np.where(cosines > 0.0, cosines, 0.0)
    if query_has_vector:
        score = (
            _text_scoring._SEMANTIC_VECTOR_WEIGHT * vector
            + _text_scoring._SEMANTIC_KEYWORD_WEIGHT * keyword
        )
    else:
        # No query vector: every row's vector term is 0.0, so _hybrid_score keeps
        # the unweighted keyword score.
        score = keyword
    positive = np.flatnonzero(score > 0)

    record_ids = _record_ids(scoring, rows)
    positive_list = positive.tolist()
    scored_ids = [record_ids[i] for i in positive_list]
    blocked = store._ineligible_ids([rid for rid in scored_ids if rid is not None])
    if blocked:
        positive = np.asarray(
            [i for i, rid in zip(positive_list, scored_ids) if rid is None or rid not in blocked],
            dtype=np.int64,
        )
    order = positive[np.lexsort((rank[positive], -score[positive]))]

    def build(i: int) -> dict:
        raw = rows[i]
        key = raw["key"]
        if i in miss_terms:
            terms: Any = miss_terms[i]
        else:
            terms = hits.matched(2 * i) | hits.matched(2 * i + 1)
        # Copy only the rows returned: a resident row is shared state.
        r = dict(raw)
        identity = identities.get(key)
        if identity is not None:
            r["identity"] = identity
        r["retrieval"] = {
            "reason": "v1_hybrid_match",
            "score": float(score[i]),
            "matched_terms": sorted(terms),
            "cosine": float(vector[i]) if query_has_vector else None,
            "query_instructed": instructed,
        }
        return r

    ranked = RankedRows(order.tolist(), build)
    return ranked if lazy else list(ranked)


class RankedRows(Sequence):
    """Ranked candidate rows, each built the first time it is read.

    A context build reads the top of the ranking until its budget is spent, so
    most of a large store's scored rows are never read; building one costs a dict
    copy and its retrieval record. The order and every score are fixed when this
    is made, and a built row is kept, so reading a row twice returns the same dict
    and a caller's edit to it stays, as with a list. It compares equal to the list
    of its rows.
    """

    __slots__ = ("_order", "_build", "_built")

    def __init__(self, order: list[int], build: Callable[[int], dict]):
        self._order = order
        self._build = build
        self._built: dict[int, dict] = {}

    def __len__(self) -> int:
        return len(self._order)

    def _row(self, position: int) -> dict:
        row = self._built.get(position)
        if row is None:
            row = self._built[position] = self._build(self._order[position])
        return row

    @overload
    def __getitem__(self, index: int) -> dict: ...

    @overload
    def __getitem__(self, index: slice) -> list[dict]: ...

    def __getitem__(self, index: int | slice) -> dict | list[dict]:
        if isinstance(index, slice):
            return [self._row(p) for p in range(*index.indices(len(self._order)))]
        position = index + len(self._order) if index < 0 else index
        if not 0 <= position < len(self._order):
            raise IndexError("ranked row index out of range")
        return self._row(position)

    def __iter__(self) -> Iterator[dict]:
        for position in range(len(self._order)):
            yield self._row(position)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, (list, RankedRows)):
            return list(self) == list(other)
        return NotImplemented

    __hash__ = None  # type: ignore[assignment]  # mutable rows, as a list

    def __repr__(self) -> str:
        return f"RankedRows({len(self._order)} rows)"
