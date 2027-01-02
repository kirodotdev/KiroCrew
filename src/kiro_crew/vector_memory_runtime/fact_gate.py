"""The facts block's relevance gate, decided for every row of a large resident set at once.

``memory_relevance_rule.fact_admitted`` decides one fact: the request's terms against the
terms of the fact's text (``memory_v2.lexical_evidence``), or the cosine against a floor
that depends on whether the text is long (``memory_v2.cosine_floor``). Called per row it
reads, decodes and looks up every fact again for each request. Everything it reads of a
fact is a pure function of the fact's key text and value, so :class:`GateIndex` keeps the
terms of every row as ids in one :class:`~term_index.RowTermIndex` and answers the same
two tests as arrays.

The row's text is ``memory_relevance_rule.fact_text``: its key text (the label with ``_``
and ``.`` read as spaces) and the visible text of its value. Whether that text is long is
kept as one more term, :data:`_LONG`, so it travels with the row's terms through a patch
and a rebuild. ``memory_v2.terms`` never returns a term with a control character, so no
request and no value can hold it.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING, Any

from kiro_crew import memory_v2
from kiro_crew.vector_memory_runtime import term_index as _term_index

if TYPE_CHECKING:
    from kiro_crew.vector_memory_runtime.semantic import _SemanticScoringSet

#: The term of every row whose text is longer than ``memory_v2.LONG_TEXT_CHARS``.
_LONG = "\x00long"

#: An index with the texts it was built from, for a later build to copy terms from.
_Seed = tuple[_term_index.RowTermIndex, Iterable[tuple[str, str]]]


def _gate_terms(pair: tuple[str, str]) -> Iterable[str]:
    """What the gate reads of the row with this key text and stored value."""
    key_text, value_json = pair
    text = f"{key_text} {memory_v2.visible_text(value_json)}"
    found = memory_v2.terms(text)
    return found | {_LONG} if len(text) > memory_v2.LONG_TEXT_CHARS else found


class GateIndex:
    """The gate's view of the rows of one resident set, in row order."""

    __slots__ = ("_np", "_key_texts", "_index", "_long")

    def __init__(self, np: Any, key_texts: Sequence[str], index: _term_index.RowTermIndex):
        self._np = np
        self._key_texts = key_texts
        self._index = index
        self._long: Any = None

    @classmethod
    def build(
        cls,
        np: Any,
        key_texts: Sequence[str],
        rows: Sequence[dict[str, Any]],
        previous: _Seed | None = None,
    ) -> GateIndex | None:
        """Index *rows* under *key_texts*, or ``None`` past the term index's own bound."""
        pairs = [(text, row["value_json"]) for text, row in zip(key_texts, rows)]
        index = _term_index.RowTermIndex.build(
            pairs, np, previous, tokens=_gate_terms, texts_per_row=1
        )
        return None if index is None else cls(np, key_texts, index)

    def seed(self, rows: Sequence[dict[str, Any]]) -> _Seed:
        """This index and the texts of its *rows*, for :meth:`build`."""
        values = tuple(row["value_json"] for row in rows)
        return self._index, zip(self._key_texts, values)

    def patched(
        self, out: int | None, key_texts: Sequence[str], added: dict[str, Any] | None
    ) -> GateIndex | None:
        """The index without row *out* and with *added* at its end; *key_texts* is the result's."""
        new = [] if added is None else [(key_texts[-1], added["value_json"])]
        index = self._index.patched(out, new)
        return None if index is None else GateIndex(self._np, key_texts, index)

    def lexical(self, request_terms: frozenset[str]) -> Any:
        """Per row, the third value of ``memory_v2.lexical_evidence`` for *request_terms*."""
        wanted = len(request_terms)
        if not wanted:
            return self._np.zeros(len(self._key_texts), dtype=bool)
        matched = self._index.counts(request_terms).counts
        return (matched >= min(2, wanted)) & (matched / wanted >= 0.5)

    def floors(self, *, instructed: bool) -> Any:
        """Per row, ``memory_v2.cosine_floor`` of its text."""
        if self._long is None:
            self._long = self._index.counts((_LONG,)).counts > 0
        long_text = "x" * (memory_v2.LONG_TEXT_CHARS + 1)
        return self._np.where(
            self._long,
            memory_v2.cosine_floor(long_text, instructed=instructed),
            memory_v2.cosine_floor("", instructed=instructed),
        )


def resident_gate(
    np: Any, scoring: _SemanticScoringSet, key_texts: Sequence[str]
) -> GateIndex | None:
    """The set's gate index, built on first use and kept with the set.

    *key_texts* are the ones of the set's term index. ``None`` for a set that serves one
    call only, where reading the few matching rows costs less than indexing them all, and
    past the index's bound.
    """
    derived = scoring.derived
    if "used_bytes" not in derived:
        return None
    if "gate" not in derived:
        with derived.setdefault("gate_lock", threading.Lock()):
            if "gate" not in derived:
                seed = derived.pop("gate_seed", None)
                derived["gate"] = GateIndex.build(np, key_texts, scoring.rows, previous=seed)
    return derived["gate"]


def seed_from(scoring: _SemanticScoringSet | None) -> _Seed | None:
    """The gate index of *scoring*, a set about to be replaced, for the next one to reuse."""
    gate = None if scoring is None else scoring.derived.get("gate")
    return None if scoring is None or gate is None else gate.seed(scoring.rows)
