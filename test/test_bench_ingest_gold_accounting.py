"""The ingest report's written / dropped / dropped-gold counts describe the store
as the ingest leaves it, for the queries retrieval scores.

Two ways the counts can disagree with what retrieval can reach:

* ``write_episodic`` can answer True and remove an EARLIER live row in the same
  call: a near-duplicate (cosine above ``dedup_threshold``) more than 1.2x longer
  than the row it matches merges by tombstoning that row, and at ``episodic_max``
  the V1 cap tombstones the lowest-importance, oldest row before it inserts. Such a
  fragment is dropped, and a gold turn among them is dropped gold.
* retrieval scores only ``BenchQuery.scorable_retrieval`` queries, so a refused
  turn that only an unanswerable query names bounds no recall the report publishes.

Real stores in ``tmp_path`` and LoCoMo-shaped synthetic instances; FAISS is the
exact inner-product stand-in the store's own dedup tests use.
"""

from __future__ import annotations

import itertools
import math
from pathlib import Path

import pytest
from test_episodic_dedup_after_faiss_index_drop import _Faiss

from kiro_crew import vector_memory as vm
from kiro_crew.eval.bench.corpus import (
    CAT_ADVERSARIAL,
    CAT_SINGLE_HOP,
    BenchInstance,
    BenchQuery,
    BenchSession,
    BenchTurn,
    Corpus,
)
from kiro_crew.eval.bench.ingest import IngestConfig, ingest_instance
from kiro_crew.eval.bench.run import run_retrieval
from kiro_crew.eval.bench.toy_embedder import TOY_EMBEDDER_ID, toy_embed_fn

GREETING = "Morning! Nice to catch up with you again."
SHORT = "Ana: Morning! Nice to catch you."
LONG = "Ana: Morning, Ben! So nice to catch up again, how was the trip to the coast?"
OTHER = "Ben: I repainted the back fence over the weekend."
COSINE = 0.95  # above the default dedup threshold (0.88)
NEAR = [COSINE, math.sqrt(1 - COSINE**2), 0.0]


def _turn(turn_id: str, text: str) -> BenchTurn:
    speaker, _, said = text.partition(": ")
    return BenchTurn(turn_id=turn_id, session_id=turn_id[1], speaker=speaker, text=said)


def _query(gold_turn: str, *, unanswerable: bool, session_only: bool = False) -> BenchQuery:
    """*session_only*: gold names the turn's session but no turn, as LongMemEval's
    ``answer_session_ids`` can."""
    return BenchQuery(
        query_id=f"q-{gold_turn}-{unanswerable}",
        question="What did Ana say first?",
        category=CAT_ADVERSARIAL if unanswerable else CAT_SINGLE_HOP,
        raw_category="5" if unanswerable else "1",
        unanswerable=unanswerable,
        gold_session_ids=(gold_turn[1],),
        gold_turn_ids=() if session_only else (gold_turn,),
    )


def _instance(s1: list[BenchTurn], s2: list[BenchTurn], *queries: BenchQuery) -> BenchInstance:
    stamps = ("2:10 pm on 3 March, 2024", "9:45 am on 21 March, 2024")
    sessions = (BenchSession(s[0].session_id, tuple(s), when) for s, when in zip((s1, s2), stamps))
    return BenchInstance("conv-x", tuple(sessions), queries)


def _refused_repeat(granularity: str, *queries: BenchQuery) -> BenchInstance:
    """D2:1 repeats D1:1, so the store's text-prefix dedup refuses it (in session
    mode the whole second session repeats the first)."""
    s1 = [_turn("D1:1", f"Ana: {GREETING}"), _turn("D1:2", OTHER)]
    tail = OTHER if granularity == "session" else "Ben: The library opens late on Thursdays."
    return _instance(s1, [_turn("D2:1", f"Ana: {GREETING}"), _turn("D2:2", tail)], *queries)


@pytest.mark.parametrize("granularity", ["turn", "session"])
@pytest.mark.parametrize("also_scored", [False, True])
def test_a_refused_turn_is_dropped_gold_only_for_a_scored_query(
    tmp_path: Path, granularity: str, also_scored: bool
) -> None:
    """Only an unanswerable query names D2:1: refused, but no scored recall needs it.
    Left alone: a scored query naming it too keeps it in ``dropped_gold``."""
    scored = _query("D2:1" if also_scored else "D1:2", unanswerable=False)
    loaded = ingest_instance(
        _refused_repeat(granularity, _query("D2:1", unanswerable=True), scored),
        db_path=tmp_path / "s.db",
        embed_fn=toy_embed_fn(),
        config=IngestConfig(granularity=granularity, timeline="now"),  # type: ignore[arg-type]
    )
    try:
        r = loaded.report
        assert (r.attempted, r.written, r.dropped_fragments) == (
            (4, 3, 1) if granularity == "turn" else (2, 1, 1)
        )
        assert r.dropped_gold == (("D2:1",) if also_scored else ())
        assert bool(r.recall_ceiling_note) is also_scored
    finally:
        loaded.close()


def test_the_run_names_no_ceiling_for_an_unscored_query(tmp_path: Path) -> None:
    result = run_retrieval(
        Corpus(
            "locomo",
            "shape",
            (
                _refused_repeat(
                    "turn", _query("D2:1", unanswerable=True), _query("D1:2", unanswerable=False)
                ),
            ),
        ),
        ingest_config=IngestConfig(timeline="now"),
        embed_fn=toy_embed_fn(),
        embedder_id=TOY_EMBEDDER_ID,
        store_root=tmp_path,
    )
    assert (result.metrics.scored_queries, result.metrics.unanswerable_queries) == (1, 1)
    assert result.to_json()["ingest_totals"]["dropped_gold"] == 0  # type: ignore[index]
    assert not [w for w in result.warnings if "gold fragment(s) were refused" in w]


def _embed(near: bool):
    """SHORT and LONG are near-duplicates only when *near*; everything else is apart."""

    def embed(text: str) -> list[float]:
        if LONG in text:
            return NEAR if near else [0.0, 1.0, 0.0]
        return [1.0, 0.0, 0.0] if SHORT in text else [0.0, 0.0, 1.0]

    return embed


# (case, granularity, episodic_max, near-duplicate, swap the sessions, D2:1 repeats
#  D1:1, gold query kind) -> (attempted, written, dropped_fragments, dropped_gold,
#  live ids)
EVICTIONS = {
    "merged-away": (
        "turn",
        10_000,
        True,
        False,
        False,
        "scored",
        (3, 2, 1, ("D1:1",), {"D1:2", "D2:1"}),
    ),
    "capped-turn": (
        "turn",
        2,
        False,
        False,
        False,
        "scored",
        (3, 2, 1, ("D1:1",), {"D1:2", "D2:1"}),
    ),
    "capped-session": ("session", 1, False, False, False, "scored", (2, 1, 1, ("D1:1",), {"2"})),
    "capped-session-gold": ("session", 1, False, False, False, "session", (2, 1, 1, ("1",), {"2"})),
    "reinserted": ("turn", 1, False, False, True, "scored", (3, 1, 2, ("D1:1",), {"D2:1"})),
    "merged-unscored": (
        "turn",
        10_000,
        True,
        True,
        False,
        "unanswerable",
        (3, 2, 1, (), {"D1:2", "D2:1"}),
    ),
    # Left alone: main counts these right.
    "kept-distinct": (
        "turn",
        10_000,
        False,
        False,
        False,
        "scored",
        (3, 3, 0, (), {"D1:1", "D1:2", "D2:1"}),
    ),
    "shorter-refused": (
        "turn",
        10_000,
        True,
        True,
        False,
        "scored",
        (3, 2, 1, ("D1:1",), {"D1:2", "D2:1"}),
    ),
    "repeat-refused": (
        "turn",
        10_000,
        False,
        False,
        True,
        "scored",
        (3, 2, 1, (), {"D1:1", "D1:2"}),
    ),
}


@pytest.mark.parametrize("case", list(EVICTIONS))
def test_a_fragment_the_store_no_longer_holds_is_dropped(
    tmp_path: Path, monkeypatch, case: str
) -> None:
    granularity, cap, near, swap, repeat, kind, expected = EVICTIONS[case]
    if near:
        monkeypatch.setattr(vm, "faiss", _Faiss, raising=False)
        monkeypatch.setattr(vm, "_HAS_FAISS", True)
    # The cap evicts the oldest of equal-importance rows, so write order must be
    # the stamp order whatever the wall clock does.
    ticks = itertools.count()
    monkeypatch.setattr(vm, "_now_iso", lambda: f"2024-01-01T00:00:{next(ticks):02d}+00:00")
    s1 = [_turn("D1:1", SHORT), _turn("D1:2", OTHER)]
    s2 = [_turn("D2:1", SHORT if repeat else LONG)]
    query = _query("D1:1", unanswerable=kind == "unanswerable", session_only=kind == "session")
    inst = _instance(*((s2, s1) if swap else (s1, s2)), query)
    loaded = ingest_instance(
        inst,
        db_path=tmp_path / "s.db",
        embed_fn=_embed(near),
        config=IngestConfig(granularity=granularity, episodic_max=cap),  # type: ignore[arg-type]
    )
    try:
        r = loaded.report
        got = (
            r.attempted,
            r.written,
            r.dropped_fragments,
            r.dropped_gold,
            set(loaded.text_to_turn.values()),
        )
        assert got == expected
        assert all(loaded.store.has_episodic_text(text) for text in loaded.text_to_turn)
    finally:
        loaded.close()


@pytest.mark.parametrize(
    "granularity, lone, expected",
    [
        ("turn", True, (2, 1, ("1",))),
        ("session", True, (1, 1, ("1",))),
        # Left alone: the gold session keeps a live fragment.
        ("turn", False, (2, 1, ())),
    ],
)
def test_a_session_only_gold_session_left_with_no_fragment_is_dropped_gold(
    tmp_path: Path, monkeypatch, granularity: str, lone: bool, expected: tuple
) -> None:
    """A scored query names session 1 but no turn; a longer near-duplicate from the
    distractor session merges over session 1's only fragment."""
    monkeypatch.setattr(vm, "faiss", _Faiss, raising=False)
    monkeypatch.setattr(vm, "_HAS_FAISS", True)
    s1 = [_turn("D1:1", SHORT)] + ([] if lone else [_turn("D1:2", OTHER)])
    s2 = [_turn("D2:1", LONG)] + ([_turn("D2:2", OTHER)] if lone else [])
    query = _query("D1:1", unanswerable=False, session_only=True)
    loaded = ingest_instance(
        _instance(s1, s2, query),
        db_path=tmp_path / "s.db",
        embed_fn=_embed(True),
        config=IngestConfig(granularity=granularity),  # type: ignore[arg-type]
    )
    try:
        r = loaded.report
        assert (r.written, r.dropped_fragments, r.dropped_gold) == expected
        assert bool(r.recall_ceiling_note) is lone
    finally:
        loaded.close()
