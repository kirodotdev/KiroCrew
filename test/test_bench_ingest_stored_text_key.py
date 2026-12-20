"""A fragment with whitespace at either end must stay attributable to its turn.

``write_episodic`` stores ``text.strip()``, and every reader of
``IngestedInstance.text_to_turn`` looks a row up by the text the store returns
(``retrieve_for_query``, ``ScratchBuiltinTarget.read_back`` and ``forget``). The map
is keyed on the text as stored, so a turn or item whose text begins or ends with a
space or a newline is attributed like any other: its hit is not an
``unattributed_hits``, the builtin bench target returns it, and ``forget`` finds its
row. MemoryAgentBench EventQA cuts its story into fixed 2 000-character chunks, so
any chunk whose cut lands on whitespace is such an item.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from kiro_crew.eval.bench.corpus import (
    CAT_SINGLE_HOP,
    BenchInstance,
    BenchQuery,
    BenchSession,
    BenchTurn,
)
from kiro_crew.eval.bench.ingest import IngestConfig, ingest_instance
from kiro_crew.eval.bench.item_corpus import BenchItem, ItemUnit
from kiro_crew.eval.bench.retrieval import RetrievalConfig, retrieve_for_query
from kiro_crew.eval.bench.target_builtin import ScratchBuiltinTarget
from kiro_crew.eval.bench.toy_embedder import toy_embed_fn

EMBED = toy_embed_fn()
GOLD = "The orchestra rehearsal moved to the old library hall on Thursday evening."
OTHER = "Our neighbour repaired the blue bicycle with a borrowed wrench."
DISTRACTOR = "The bakery on the corner sold out of rye bread by noon."


def _instance(gold_text: str) -> tuple[BenchInstance, BenchQuery]:
    query = BenchQuery(
        query_id="q1",
        question="Where did the orchestra rehearsal move to?",
        category=CAT_SINGLE_HOP,
        raw_category="2",
        gold_session_ids=("s1",),
        gold_turn_ids=("D1:1",),
    )
    s1 = BenchSession(
        "s1",
        (
            BenchTurn(turn_id="D1:1", session_id="s1", speaker="Ana", text=gold_text),
            BenchTurn(turn_id="D1:2", session_id="s1", speaker="Ben", text=OTHER),
        ),
        "1:56 pm on 8 May, 2023",
    )
    s2 = BenchSession(
        "s2",
        (BenchTurn(turn_id="D2:1", session_id="s2", speaker="Ben", text=DISTRACTOR),),
        "1:14 pm on 25 May, 2023",
    )
    return BenchInstance("conv-x", (s1, s2), (query,)), query


def _ranked_turns(tmp_path: Path, gold_text: str, name: str, **cfg) -> tuple[tuple[str, ...], int]:
    inst, query = _instance(gold_text)
    loaded = ingest_instance(
        inst, db_path=tmp_path / f"{name}.db", embed_fn=EMBED, config=IngestConfig(**cfg)
    )
    try:
        got = retrieve_for_query(loaded, query, embed_fn=EMBED, config=RetrievalConfig())
        return got.retrieved_turn_ids, got.unattributed_hits
    finally:
        loaded.close()


def test_a_gold_turn_with_a_trailing_space_is_attributed(tmp_path: Path) -> None:
    turns, unattributed = _ranked_turns(tmp_path, GOLD + " ", "trail")
    assert "D1:1" in turns, f"the stored gold row was never attributed: {turns}"
    assert unattributed == 0


def test_a_gold_turn_with_a_leading_newline_is_attributed_without_a_prefix(
    tmp_path: Path,
) -> None:
    turns, unattributed = _ranked_turns(tmp_path, "\n" + GOLD, "lead", speaker_prefix=False)
    assert "D1:1" in turns
    assert unattributed == 0


def test_a_turn_without_edge_whitespace_ranks_as_before(tmp_path: Path) -> None:
    """Left alone: the common case already matched, and still does."""
    turns, unattributed = _ranked_turns(tmp_path, GOLD, "plain")
    assert turns[0] == "D1:1"
    assert unattributed == 0


def test_session_granularity_is_left_alone(tmp_path: Path) -> None:
    """Left alone: the map carries session ids there and is not used for turns."""
    inst, _query = _instance(GOLD + " ")
    loaded = ingest_instance(
        inst,
        db_path=tmp_path / "sess.db",
        embed_fn=EMBED,
        config=IngestConfig(granularity="session", timeline="now"),
    )
    try:
        assert (loaded.report.attempted, loaded.report.written) == (2, 2)
        assert sorted(loaded.text_to_turn.values()) == ["s1", "s2"]
        assert loaded.turn_attribution is False
    finally:
        loaded.close()


def test_a_padded_repeat_of_a_turn_is_still_one_dropped_fragment(tmp_path: Path) -> None:
    """Left alone: the store refuses the repeat, the report counts it, the first id holds."""
    inst = BenchInstance(
        "rep",
        (
            BenchSession(
                "s1",
                (
                    BenchTurn(turn_id="t1", session_id="s1", speaker="", text=GOLD),
                    BenchTurn(turn_id="t2", session_id="s1", speaker="", text=GOLD + "  "),
                ),
            ),
        ),
        (),
    )
    loaded = ingest_instance(
        inst,
        db_path=tmp_path / "rep.db",
        embed_fn=EMBED,
        config=IngestConfig(timeline="now", speaker_prefix=False),
    )
    try:
        r = loaded.report
        assert (r.attempted, r.written, r.dropped_fragments) == (2, 1, 1)
        assert list(loaded.text_to_turn.values()) == ["t1"]
    finally:
        loaded.close()


def _chunks() -> ItemUnit:
    # EventQA's shape: a story cut every N characters, so a cut can land on a space.
    items = (
        BenchItem(
            "c0",
            "A lighthouse keeper counted seven ships before the fog came in.",
            at=0.0,
            session_id="story",
        ),
        BenchItem(
            "c1",
            " The keeper's daughter painted the stairs a pale shade of green.",
            at=1.0,
            session_id="story",
        ),
        BenchItem(
            "c2",
            "Every winter the harbour froze and the ferries stayed tied up.\n",
            at=2.0,
            session_id="story",
        ),
    )
    return ItemUnit("mab-eventqa-0", items, ())


def test_the_builtin_target_returns_and_forgets_a_chunk_cut_at_a_space(tmp_path: Path) -> None:
    unit = _chunks()
    target = ScratchBuiltinTarget(tmp_path / "stores", embed_fn=EMBED)

    async def run() -> tuple[list[str | None], list[str | None], int]:
        await target.prepare(unit)
        try:
            await target.write(unit, unit.items)
            top = [
                (await target.query(unit, item.text, 1, None) or [None])[0] for item in unit.items
            ]
            top_ids = [h.origin_id if h is not None else None for h in top]
            back = sorted(h.origin_id or "" for h in await target.read_back(unit))
            gone = await target.forget(unit, ["c1", "c2"])
        finally:
            await target.reset(unit)
        return top_ids, back, gone

    top_ids, back, gone = asyncio.run(run())
    assert top_ids == ["c0", "c1", "c2"], "a chunk the store holds must be returnable"
    assert back == ["c0", "c1", "c2"]
    assert gone == 2, "forget must find the rows of chunks cut at whitespace"
