"""Compact row-term index for the resident semantic scoring set.

The V1 fact ranking intersects the query's terms with every row's key and value
terms. Held as one ``frozenset`` per text, those terms cost ~2.7 KiB of set table
per text on a real store (19,056 texts, 52 MiB of tables), so the row-term memo
hit its 64 MiB budget at ~60% of the rows and every context build re-stemmed
the rest. Here each text's terms are ids into one shared vocabulary, stored back
to back in a single ``uint32`` array: the same store fits in ~11 MiB, and a query
finds every text's matched terms with one ``numpy.isin`` instead of one Python
set intersection per text.

A text's terms are what the index's *tokens* function returns for it, by default
``text_scoring._row_stem_tokens_uncached``, so a matched-term set read from here
equals the set intersection it replaces. *tokens* returns distinct terms and must be a
pure function of the text: the terms of a text met again are copied, not computed again.
A "text" can be any hashable value *tokens* accepts.
"""

from __future__ import annotations

from array import array
from collections.abc import Callable, Hashable, Iterable, Iterator
from typing import Any

from kiro_crew.vector_memory_runtime import text_scoring as _text_scoring

#: Term ids the index may hold (4 bytes each). Past it the scoring set keeps
#: the per-text memo path, which bounds itself in bytes.
MAX_TERM_IDS = 16 * 1024 * 1024

#: Distinct terms :meth:`RowTermIndex.patched` may add to the vocabulary beyond what
#: the last full build held, or as many again as that build held if more. Terms no
#: surviving text carries stay in the shared vocabulary, so past this bound the
#: index is dropped and rebuilt from the live texts, which keeps only the terms in use.
VOCAB_GROWTH_SLACK = 65536


Tokens = Callable[[Any], Iterable[str]]


class RowTermIndex:
    """Terms of a fixed sequence of texts, as ids into one vocabulary.

    A row owns *texts_per_row* consecutive texts: two (key, value) for the fact score.
    """

    __slots__ = (
        "_vocab",
        "_terms",
        "_flat",
        "_offsets",
        "_np",
        "_built_vocab",
        "_tokens",
        "_texts_per_row",
    )

    def __init__(
        self,
        vocab,
        terms,
        flat,
        offsets,
        np: Any,
        built_vocab: int | None = None,
        tokens: Tokens | None = None,
        texts_per_row: int = 2,
    ):
        self._tokens = tokens
        self._texts_per_row = texts_per_row
        self._vocab = vocab
        self._terms = terms
        self._flat = flat
        self._offsets = offsets
        self._np = np
        # Vocabulary size at the last full build; patches grow it from there.
        self._built_vocab = len(terms) if built_vocab is None else built_vocab

    @classmethod
    def build(
        cls,
        texts: Iterable[Hashable],
        np: Any,
        previous: tuple[RowTermIndex, Iterable[Hashable]] | None = None,
        *,
        tokens: Tokens | None = None,
        texts_per_row: int = 2,
    ) -> RowTermIndex | None:
        """Index *texts* by position, or ``None`` past :data:`MAX_TERM_IDS` terms.

        The texts themselves are not kept: only their term ids are.

        *previous* is an earlier index with the texts it indexed, in order. A text
        it holds takes that index's term ids instead of being stemmed again: a
        text's terms are a pure function of the text, so the result is the one a
        build from scratch gives. The vocabulary starts as a copy of the earlier
        one, so it also carries terms no text holds any more; once it has grown
        past the bound :meth:`patched` applies, the build starts over without
        *previous*.
        """
        texts = list(texts)
        vocab: dict[str, int] = {}
        terms: list[str] = []
        known: dict[Hashable, tuple[int, int]] = {}
        old: RowTermIndex | None = None
        if previous is not None:
            old, old_texts = previous
            vocab, terms = dict(old._vocab), list(old._terms)
            bounds = old._offsets.tolist()
            known = {text: (bounds[i], bounds[i + 1]) for i, text in enumerate(old_texts)}
        # Raw machine arrays while building: a list would hold a million int
        # objects until the end, and the heap they grow is not handed back.
        flat = array("I")
        offsets = array("q", [0])
        stems: Tokens = tokens or _text_scoring._row_stem_tokens_uncached
        for text in texts:
            span = known.get(text)
            if old is not None and span is not None:
                flat.frombytes(old._flat[span[0] : span[1]].tobytes())
            else:
                for term in stems(text):
                    term_id = vocab.get(term)
                    if term_id is None:
                        term_id = vocab[term] = len(terms)
                        terms.append(term)
                    flat.append(term_id)
            offsets.append(len(flat))
            if len(flat) > MAX_TERM_IDS:
                return None
        built_vocab = None
        if old is not None:
            built_vocab = old._built_vocab
            if len(terms) > built_vocab + max(VOCAB_GROWTH_SLACK, built_vocab):
                return cls.build(texts, np, tokens=tokens, texts_per_row=texts_per_row)
        return cls(
            vocab,
            terms,
            np.frombuffer(flat, dtype=np.uint32),
            np.frombuffer(offsets, dtype=np.int64),
            np,
            built_vocab,
            tokens,
            texts_per_row,
        )

    def patched(self, drop_row: int | None, new_texts: Iterable[Hashable]) -> RowTermIndex | None:
        """A copy without row *drop_row*'s texts and with *new_texts* appended.

        Row ``r`` owns the ``texts_per_row`` texts from ``texts_per_row * r`` on, so
        dropping a row removes those and shifts every later text down. *new_texts* are indexed
        after the surviving ones, exactly as :meth:`build` would index them at the
        end of the sequence. The vocabulary is shared with this index and only
        ever grows: an id no surviving text carries is never matched. ``None``
        past :data:`MAX_TERM_IDS` terms, as :meth:`build` answers, and ``None`` once the
        vocabulary has grown past :data:`VOCAB_GROWTH_SLACK` since the last full build.
        """
        np = self._np
        flat, offsets = self._flat, self._offsets
        if drop_row is not None:
            owned = self._texts_per_row
            first = owned * drop_row
            lo, hi = int(offsets[first]), int(offsets[first + owned])
            flat = np.concatenate([flat[:lo], flat[hi:]])
            offsets = np.concatenate(
                [offsets[: first + 1], offsets[first + owned + 1 :] - (hi - lo)]
            )
        vocab, terms = self._vocab, self._terms
        tail = array("I")
        tail_offsets = array("q")
        stems: Tokens = self._tokens or _text_scoring._row_stem_tokens_uncached
        base = len(flat)
        for text in new_texts:
            for term in stems(text):
                term_id = vocab.get(term)
                if term_id is None:
                    term_id = vocab[term] = len(terms)
                    terms.append(term)
                tail.append(term_id)
            tail_offsets.append(base + len(tail))
        if base + len(tail) > MAX_TERM_IDS:
            return None
        if len(terms) > self._built_vocab + max(VOCAB_GROWTH_SLACK, self._built_vocab):
            return None
        if tail_offsets:
            flat = np.concatenate([flat, np.frombuffer(tail, dtype=np.uint32)])
            offsets = np.concatenate([offsets, np.frombuffer(tail_offsets, dtype=np.int64)])
        return RowTermIndex(
            vocab,
            terms,
            flat.astype(np.uint32, copy=False),
            offsets.astype(np.int64, copy=False),
            np,
            self._built_vocab,
            self._tokens,
            self._texts_per_row,
        )

    def query(self, query_terms: set[str]) -> QueryHits:
        """Every text's overlap with *query_terms*."""
        np = self._np
        wanted = [self._vocab[t] for t in query_terms if t in self._vocab]
        hits: dict[int, set[str]] = {}
        if wanted:
            positions = np.flatnonzero(np.isin(self._flat, np.asarray(wanted, dtype=np.uint32)))
            owners = np.searchsorted(self._offsets, positions, side="right") - 1
            terms = self._terms
            for owner, term_id in zip(owners.tolist(), self._flat[positions].tolist()):
                hits.setdefault(owner, set()).add(terms[term_id])
        return QueryHits(hits)

    def counts(self, query_terms: Iterable[str]) -> TermCounts:
        """How many of *query_terms* each text holds, without a Python step per hit.

        The array form of :meth:`query` for a caller that ranks every text and needs the
        matched terms of a few.
        """
        np = self._np
        ids = [self._vocab[t] for t in query_terms if t in self._vocab]
        # A patch of a later set can be adding terms to the shared vocabulary right now.
        wanted = np.zeros(max([len(self._terms), *(i + 1 for i in ids)]), dtype=bool)
        wanted[ids] = True
        # The lookup widens each id to a machine word, so it runs over a slice at a time.
        found = [
            np.flatnonzero(wanted[self._flat[start : start + _LOOKUP_IDS]]) + start
            for start in range(0, len(self._flat), _LOOKUP_IDS)
        ]
        positions = np.concatenate(found) if found else np.zeros(0, dtype=np.int64)
        owners = np.searchsorted(self._offsets, positions, side="right") - 1
        return TermCounts(
            np.bincount(owners, minlength=len(self._offsets) - 1),
            owners,
            self._flat[positions],
            self._terms,
        )


#: Term ids :meth:`RowTermIndex.counts` looks up at a time.
_LOOKUP_IDS = 256 * 1024

_NO_TERMS: frozenset[str] = frozenset()


class TermCounts:
    """One query's matched terms in each indexed text, as arrays.

    ``counts[t]`` is ``len(query_terms & terms_of(texts[t]))``: a text holds a term once.
    """

    __slots__ = ("counts", "_owners", "_ids", "_terms")

    def __init__(self, counts: Any, owners: Any, ids: Any, terms: list[str]):
        self.counts = counts
        self._owners = owners
        self._ids = ids
        self._terms = terms

    def matched(self, text_index: int) -> set[str]:
        """``query_terms & terms_of(texts[text_index])``."""
        first = int(self._owners.searchsorted(text_index, side="left"))
        end = first + int(self.counts[text_index])
        return {self._terms[i] for i in self._ids[first:end].tolist()}


class QueryHits:
    """One query's matched terms in each indexed text."""

    __slots__ = ("_hits",)

    def __init__(self, hits: dict[int, set[str]]):
        self._hits = hits

    def matched(self, text_index: int) -> frozenset[str] | set[str]:
        """``query_terms & terms_of(texts[text_index])``."""
        return self._hits.get(text_index, _NO_TERMS)


def seed_from(
    scoring: Any, value_text: Callable[[object], str]
) -> tuple[RowTermIndex, Iterator[str]] | None:
    """A scoring set's term index with the texts it indexed, for a rebuild to reuse.

    Another connection's commit makes the resident semantic set rebuild from the
    table; :meth:`RowTermIndex.build` then copies the ids of every text this index
    holds. Texts ``2r`` and ``2r + 1`` are row ``r``'s key text and its value read
    through *value_text*, the reader ``semantic._scoring_term_index`` indexes the
    value with. ``None`` when the set has no built index.
    """
    held = None if scoring is None else scoring.derived.get("term_index")
    if held is None:
        return None
    index, key_texts = held
    values = tuple(row["value_json"] for row in scoring.rows)
    # Read only while the build reads them, so the seed holds no copies.
    return index, (
        text for key, value in zip(key_texts, values) for text in (key, value_text(value))
    )
