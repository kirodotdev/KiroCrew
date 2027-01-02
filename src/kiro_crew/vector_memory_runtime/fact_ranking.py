"""Ranks the facts of a large resident set for one question.

The V1 score of a fact (``text_scoring._semantic_row_score``) is::

    0.6 * max(0, cosine) + 0.4 * min((3*k + v) / 10, 1)      with a question vector
    min((3*k + v) / 10, 1)                                   without one

with ``k`` and ``v`` the number of question words in the fact's key and value. Scoring
every fact in Python for each question costs more than everything else a session start
does. :class:`FactRanking` does the same float64 operations for all facts at once: ``k``
and ``v`` come from the term index, which counts the sets the formula intersects, and the
cosines from :meth:`~fact_vectors.FactVectors.cosines`.

All but a few facts rank too low to be read, so only the head is put in order. ``worst`` is
the ``count``-th best score. The rows with a score of at least ``worst`` are exactly the
head of the full ranking, its last tie included, and sorting them by (score,
``updated_at``, key) orders them as the full sort does. When more rows are asked for, a
longer head is sorted.

Filters are decided before the cut, for every row: the relevance gate (:mod:`fact_gate`)
and the one that leaves preferences out. Eligibility and a recall's time filters are checked
by the caller on the rows it reads, in rank order, and a row they refuse gives its place to
the next one, as it does on the full list.

A fact whose label changed after it was indexed (its recorded identity was edited) is
scored from the label it has now, with the functions that score a single row.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any, NamedTuple

from kiro_crew import memory_relevance_rule as _relevance_rule
from kiro_crew.vector_memory_runtime import fact_gate as _fact_gate
from kiro_crew.vector_memory_runtime import term_index as _term_index
from kiro_crew.vector_memory_runtime import text_scoring as _text_scoring

if TYPE_CHECKING:
    from kiro_crew.vector_memory import VectorMemoryStore
    from kiro_crew.vector_memory_runtime.semantic import _SemanticScoringSet

_PREFERENCE = "pref."


class Question(NamedTuple):
    """What the V1 policy reads of a question."""

    #: The question's words with their stems.
    words: set[str]
    #: Its embedding, ``None`` when it has none (keyword score alone).
    vector: list[float] | None
    #: Whether the vector carries the embedding model's query instruction.
    instructed: bool


#: A row whose label changed since it was indexed: its label, and that label's terms.
_Relabelled = dict[int, tuple[str, frozenset[str]]]


def label_words(label: str) -> str:
    """A fact label as its words: ``_`` and ``.`` read as spaces."""
    return label.replace("_", " ").replace(".", " ")


def relabelled_rows(
    store: VectorMemoryStore,
    scoring: _SemanticScoringSet,
    key_texts: tuple[str, ...],
    identities: dict[str, dict],
) -> _Relabelled:
    """The rows whose label is not the one *key_texts* was made from.

    Only a key with an identity, now or when it was indexed, can differ. Kept on the set
    for as long as *identities* is the same object.
    """
    derived = scoring.derived
    held = derived.get("relabelled")
    if held is not None and held[0] is identities:
        return held[1]
    asked = identities.keys() | derived.get("labelled", frozenset())
    found: _Relabelled = {}
    if asked:
        for i, row in enumerate(scoring.rows):
            key = str(row["key"])
            if key in asked:
                label = store._fact_label({"key": key, "identity": identities.get(key, {})})
                words = label_words(label)
                if words != key_texts[i]:
                    found[i] = (label, _text_scoring._row_stem_tokens_uncached(words))
    derived["relabelled"] = (identities, found)
    return found


def preference_rows(np: Any, scoring: _SemanticScoringSet) -> Any:
    """Per row, whether it is a ``pref.`` row. Kept on the set."""
    held = scoring.derived.get("preference_rows")
    if held is None:
        rows = scoring.rows
        held = np.fromiter((is_preference(row) for row in rows), dtype=bool, count=len(rows))
        scoring.derived["preference_rows"] = held
    return held


def is_preference(row: dict[str, Any]) -> bool:
    return str(row["key"]).startswith(_PREFERENCE)


class FactRanking:
    """The facts of one resident set in V1 order for one question, ordered on demand.

    The filters (:meth:`keep_admitted`, :meth:`drop_preferences`) are applied before the
    first row is read.
    """

    def __init__(
        self,
        store: VectorMemoryStore,
        scoring: _SemanticScoringSet,
        term_index: tuple[_term_index.RowTermIndex, tuple[str, ...]],
        identities: dict[str, dict],
        question: Question,
        np: Any,
    ) -> None:
        assert scoring.vectors is not None
        index, key_texts = term_index
        self._store = store
        self._np = np
        self._scoring = scoring
        self._identities = identities
        self._question = question
        self._key_texts = key_texts
        self._relabelled = relabelled_rows(store, scoring, key_texts, identities)
        count = len(scoring.rows)

        self._hits = index.counts(question.words)
        per_text = self._hits.counts.reshape(count, 2)
        overlap = 3 * per_text[:, 0] + per_text[:, 1]
        for row, (_label, words) in self._relabelled.items():
            overlap[row] = 3 * len(question.words & words) + per_text[row, 1]
        keyword = np.minimum(overlap / 10.0, 1.0)
        #: The clamped cosine of each row, 0.0 without a question vector, and its score.
        self._cosine = np.zeros(count, dtype=np.float64)
        self._score = keyword
        if question.vector is not None:
            cosine = scoring.vectors.cosines(np.arange(count), question.vector)
            # ``max(0.0, cosine)``: a cosine that is not a number gives 0.0 as well.
            self._cosine = np.where(cosine > 0.0, cosine, 0.0)
            self._score = (
                _text_scoring._SEMANTIC_VECTOR_WEIGHT * self._cosine
                + _text_scoring._SEMANTIC_KEYWORD_WEIGHT * keyword
            )
        #: Per row, whether it can still be part of the answer.
        self._keep = self._score > 0
        #: The same as row numbers, set when the first row is read.
        self._open: Any = None
        #: The head of the ranking found so far, whether it is all of it, and how many of
        #: its rows :meth:`read` has handed out.
        self._ranked: list[int] = []
        self._complete = False
        self._taken = 0

    def drop_preferences(self) -> None:
        """Leave the ``pref.`` rows out."""
        assert self._open is None
        self._keep &= ~preference_rows(self._np, self._scoring)

    def keep_admitted(self, terms: frozenset[str]) -> None:
        """Leave out the facts ``memory_relevance_rule.fact_admitted`` refuses for *terms*.

        A ``pref.`` row is not asked. Without a gate index each remaining row is read by
        itself.
        """
        assert self._open is None
        np, question = self._np, self._question
        gate = _fact_gate.resident_gate(np, self._scoring, self._key_texts)
        asked = self._keep & ~preference_rows(np, self._scoring)
        if gate is None:
            alone = np.flatnonzero(asked)
            admitted = np.zeros(len(asked), dtype=bool)
        else:
            admitted = gate.lexical(terms)
            if question.vector is not None:
                floors = gate.floors(instructed=question.instructed)
                admitted |= np.isfinite(self._cosine) & (self._cosine >= floors)
            alone = np.fromiter(self._relabelled, dtype=np.int64, count=len(self._relabelled))
            alone = alone[asked[alone]]
        for row in alone.tolist():
            admitted[row] = self._admitted_alone(terms, row)
        self._keep &= admitted | ~asked

    def _admitted_alone(self, terms: frozenset[str], row: int) -> bool:
        """The gate's answer for one row under the label it has now."""
        raw = self._scoring.rows[row]
        identity = self._identities.get(str(raw["key"]), {})
        label = self._store._fact_label({"key": raw["key"], "identity": identity})
        return _relevance_rule.fact_admitted(
            terms,
            _relevance_rule.fact_text(label, str(raw["value_json"])),
            float(self._cosine[row]) if self._question.vector is not None else None,
            instructed=self._question.instructed,
        )

    def _rank(self, count: int) -> None:
        """Order at least the first *count* rows, or every row there is."""
        np, head = self._np, self._open_rows()
        self._complete = count >= len(head)
        if not self._complete:
            scores = self._score[head]
            worst = np.partition(scores, len(head) - count)[len(head) - count]
            head = head[scores >= worst]
        held = self._scoring.rows
        self._ranked = [
            row
            for _score, row in sorted(
                zip(self._score[head].tolist(), head.tolist()),
                key=lambda item: (-item[0], held[item[1]]["updated_at"], held[item[1]]["key"]),
            )
        ]

    def _open_rows(self) -> Any:
        if self._open is None:
            self._open = self._np.flatnonzero(self._keep)
        return self._open

    def positions(self, start: int = 0, stop: int | None = None) -> list[int]:
        """The row numbers at ranks *start* up to *stop*, or to the end."""
        goal = len(self._open_rows()) if stop is None else stop
        while len(self._ranked) < goal and not self._complete:
            self._rank(max(goal, 2 * len(self._ranked)))
        return self._ranked[start:stop]

    def row(self, position: int) -> dict[str, Any]:
        """A copy of the row at *position* with its identity, its stored vector left out."""
        row: dict[str, Any] = dict(self._scoring.rows[position])
        identity = self._identities.get(row["key"])
        if identity is not None:
            row["identity"] = dict(identity)
        return row

    def evidence(self, position: int) -> dict[str, Any]:
        """Why the row at *position*, one of :meth:`positions`, matched."""
        words = self._question.words
        relabelled = self._relabelled.get(position)
        in_key = self._hits.matched(2 * position) if relabelled is None else words & relabelled[1]
        return {
            "reason": "v1_hybrid_match",
            "score": float(self._score[position]),
            "matched_terms": sorted(in_key | self._hits.matched(2 * position + 1)),
            "cosine": float(self._cosine[position]) if self._question.vector is not None else None,
            "query_instructed": self._question.instructed,
        }

    def read(self, size: int, *, evidence: bool = True) -> list[dict[str, Any]]:
        """The next *size* rows, best first: fewer at the end of the ranking, then none."""
        taken = self.positions(self._taken, self._taken + size)
        self._taken += len(taken)
        rows = [self.row(position) for position in taken]
        if evidence:
            for position, row in zip(taken, rows):
                row["retrieval"] = self.evidence(position)
        return rows

    def keep_unread(self, wanted: Callable[[dict[str, Any]], bool]) -> None:
        """Leave out the rows :meth:`read` has not handed out yet and *wanted* refuses.

        The rows that stay keep their order, which depends on each row alone.
        """
        rows = self._scoring.rows
        handed_out = set(self._ranked[: self._taken])
        left = [
            row for row in self._open_rows().tolist() if row not in handed_out and wanted(rows[row])
        ]
        self._open = self._np.array(left, dtype=self._np.int64)
        self._ranked, self._taken, self._complete = [], 0, False
