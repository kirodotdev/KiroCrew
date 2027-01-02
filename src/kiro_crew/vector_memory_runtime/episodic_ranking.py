"""Ranking an episode search from the resident set, reading rows only as far as it looks.

The resident set (``episodic_search._EpisodicScoringSet``) scores and filters every episode
without a read. Two things about an episode are not in it: whether it may be used right now
(``memory_record_meta``), and its row, whose text the diversity rerank compares. Both are read
here in slices of the ranking, best first, and a slice is read only when the rerank needs a
further row.

**Why the answer is the one of the whole pool.** The pool is the first ``_MMR_MAX_POOL``
usable rows of the ranking (the first *limit* without the rerank). A slice keeps the
usable rows of the ranking in order, so the rows read are always the head of that pool.
The rerank divides every score by the pool's highest one, which is the first usable row's. A
step of the rerank then visits rows by falling score and stops at the first one whose
relevance term alone is below the best value found: no later row can win or tie
(``text_scoring._mmr_select``). That test needs the score of the next row only, which
the ranking holds: an unusable row's score also bounds every row behind it, so the
scan may stop there without knowing that the row is unusable. Scores that are no finite
number keep this true: the ranking holds NaN last, where its relevance term stops no step
and wins none, minus infinity wins none either, and plus infinity as the highest score makes
every other relevance term zero, which stops no step, so the whole pool is read.
"""

from __future__ import annotations

from datetime import timezone
from typing import TYPE_CHECKING, Any

from kiro_crew import memory_recall_filters as recall_filters
from kiro_crew import memory_record_metadata as record_meta
from kiro_crew.vector_memory_runtime import episodic_search as _episodic_search
from kiro_crew.vector_memory_runtime import text_scoring as _text_scoring

if TYPE_CHECKING:
    from datetime import datetime

    from kiro_crew.vector_memory import VectorMemoryStore

#: Rows of the ranking the first slice holds; each further slice holds twice as many.
FIRST_READ = 64


class _Pool:
    """The usable rows of one ranking, read a slice at a time, best first."""

    def __init__(
        self,
        store: VectorMemoryStore,
        scoring: _episodic_search._EpisodicScoringSet,
        ranked: list[int],
        scores: Any,
        cosines: Any,
        size: int,
    ) -> None:
        self._store = store
        self._scoring = scoring
        self._ranked = ranked  # positions in the set, by falling score
        self._scores = scores
        self._cosines = cosines
        self._room = size  # usable rows the pool may still take
        self._read = 0  # how much of the ranking is read
        self._step = FIRST_READ
        self.rows: list[dict] = []

    def next_score(self) -> float | None:
        """A score no unread row passes, or ``None`` when the pool is complete."""
        if self._room <= 0 or self._read >= len(self._ranked):
            return None
        return float(self._scores[self._ranked[self._read]])

    def grow(self) -> None:
        """Read the next slice; it may hold no usable row."""
        part = self._ranked[self._read : self._read + self._step]
        self._read += len(part)
        self._step *= 2
        usable = self._usable(part)[: self._room]
        self._room -= len(usable)
        ids = self._scoring.ids
        bodies = self._store._get_episodic_batch([ids[i] for i in usable])
        for i in usable:
            # Absent == the row was tombstoned or removed since the set was built. It
            # keeps its place in the pool, as a hit the FAISS path cannot resolve does.
            body = bodies.get(ids[i])
            if body is not None:
                self.rows.append(
                    {**body, "score": float(self._scores[i]), "cosine_sim": float(self._cosines[i])}
                )

    def _usable(self, part: list[int]) -> list[int]:
        """The rows of *part* whose metadata does not keep them out of a search now."""
        from kiro_crew import vector_memory as vm  # circular import: the facade imports this module

        scoring = self._scoring
        # A row with no identity has no metadata to block it and stays ranked.
        records = [record_meta.record_identity_or_none("episode", scoring.ids[i]) for i in part]
        written = None
        if recall_filters.timed_filters() is not None:  # the set dates every row it ranks
            written = {
                record: vm.datetime.fromtimestamp(float(scoring.created_ts[i]), timezone.utc)
                for i, record in zip(part, records)
                if record is not None
            }
        blocked = self._store._ineligible_ids([r for r in records if r is not None], written)
        return [i for i, record in zip(part, records) if record is None or record not in blocked]


def _diverse(pool: _Pool, limit: int) -> list[dict]:
    """``_mmr_rerank`` of the whole *pool*, which grows only when a step needs a next row."""
    while not pool.rows and pool.next_score() is not None:
        pool.grow()
    if not pool.rows:
        return []
    lam = _text_scoring._MMR_LAMBDA
    highest = pool.rows[0]["score"]
    if highest <= 0:
        highest = 1.0
    bounds: list[float] = []

    def take() -> bool:
        """Give the rerank the rows read since; whether there were any."""
        known = len(bounds)
        bounds.extend(lam * (row["score"] / highest) for row in pool.rows[known:])
        return len(bounds) > known

    def more(best: float) -> bool:
        while True:
            score = pool.next_score()
            if score is None or lam * (score / highest) < best:
                return False
            pool.grow()
            if take():
                return True

    take()
    chosen = _text_scoring._mmr_select(
        bounds, lambda i: pool.rows[i]["text"], limit=limit, lam=lam, more=more
    )
    return [pool.rows[i] for i in chosen]


def rank_from_scoring_set(
    store: VectorMemoryStore,
    scoring: _episodic_search._EpisodicScoringSet,
    q: list[float],
    limit: int,
    mmr: bool,
    tag_filter: list[str] | None,
    relevance_filter: bool,
    now: datetime,
    *,
    instructed: bool = False,
    above_cosine: float | None = None,
) -> list[dict]:
    """Score, filter and rank from the resident set; read the rows the answer needs.

    The filters run across the FULL population before ``limit``, exactly as
    the per-call path does, which is why ``tags``, ``importance``,
    ``created_at`` and the text length are in the set: a tag matching few
    rows, a relevance gate admitting few, or an ``above_cosine`` line few
    rows clear, must still return those rows rather than whatever happened to
    fall inside a top-k window.
    """
    from kiro_crew import vector_memory as vm  # circular import: the facade imports this module

    np = vm.np
    sims = np.asarray(scoring.matrix @ np.asarray(q, dtype=np.float32), dtype=np.float64)
    # The relevance gate and the emitted candidate both read the ROUNDED
    # cosine, so round once and use that value for both.
    sims_rounded = np.round(sims, 4)

    keep = np.ones(len(scoring.ids), dtype=bool)
    if tag_filter:
        wanted = {t.lower() for t in tag_filter}
        keep &= np.fromiter(
            (bool(ts & wanted) for ts in scoring.tag_sets),
            dtype=bool,
            count=len(scoring.ids),
        )
    if relevance_filter:
        short, long = (
            (
                _episodic_search._EPISODIC_INSTRUCTED_RELEVANCE_THRESHOLD,
                _episodic_search._EPISODIC_INSTRUCTED_LONG_TEXT_THRESHOLD,
            )
            if instructed
            else (
                _episodic_search._EPISODIC_RELEVANCE_THRESHOLD,
                _episodic_search._EPISODIC_LONG_TEXT_THRESHOLD,
            )
        )
        is_long = scoring.text_lens > _episodic_search._EPISODIC_LONG_TEXT_CHARS
        keep &= sims_rounded >= np.where(is_long, long, short)
    if above_cosine is not None:
        keep &= sims_rounded > above_cosine

    surviving = np.flatnonzero(keep)
    if surviving.size == 0:
        return []
    # max(0, timedelta.days): a whole-day floor, and never negative for a row
    # stamped in the future.
    days_old = np.maximum(0.0, np.floor((now.timestamp() - scoring.created_ts) / 86400.0))
    scores = np.round(
        _episodic_search.recall_score(
            sims, scoring.importance, scoring.decay_rates, days_old, exp=np.exp
        ),
        4,
    )
    # Stable descending sort matches list.sort(key=score, reverse=True), which
    # leaves rows of equal score in population order.
    ranked = surviving[np.argsort(-scores[surviving], kind="stable")].tolist()
    size = _text_scoring._MMR_MAX_POOL if mmr else limit
    pool = _Pool(store, scoring, ranked, scores, sims_rounded, size)
    if mmr:
        result = _diverse(pool, limit)
    else:
        while pool.next_score() is not None:
            pool.grow()
        result = pool.rows
    store._touch_last_accessed([c["id"] for c in result])
    return result
