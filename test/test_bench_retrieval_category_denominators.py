"""A per-category mean must carry its own denominator, as the session block does.

``_metric_block`` scores a cut-off only on queries whose window exposed k distinct
sessions, and ``aggregate`` publishes that count for the whole run
(``session_measurable``). Each category block carries the same count for its own
queries (``measurable@<k>``), and the markdown category table prints it, so a
category whose @5 stands on 1 of its 3 queries does not read like one that stands
on all of them.

Counted, never timed: the tests count queries per category and cut-off, on small
synthetic fixtures.
"""

from __future__ import annotations

from pathlib import Path

from kiro_crew.eval.bench.corpus import (
    CAT_MULTI_HOP,
    CAT_SINGLE_HOP,
    BenchInstance,
    BenchQuery,
    BenchSession,
    BenchTurn,
    Corpus,
)
from kiro_crew.eval.bench.ingest import IngestConfig
from kiro_crew.eval.bench.retrieval import QueryRetrieval, RetrievalConfig, aggregate
from kiro_crew.eval.bench.run import ABSENT, RunResult, format_report, run_retrieval
from kiro_crew.eval.bench.toy_embedder import TOY_EMBEDDER_ID, toy_embed_fn

WIDE = tuple(f"s{i}" for i in range(6))


def _qr(qid: str, category: str, sessions: tuple[str, ...]) -> QueryRetrieval:
    return QueryRetrieval(
        query_id=qid,
        category=category,
        raw_category="",
        unanswerable=False,
        gold_session_ids=("s0",),
        gold_turn_ids=(),
        retrieved_session_ids=sessions,
        retrieved_turn_ids=(),
    )


def _results() -> list[QueryRetrieval]:
    # single_hop: 3 queries, only one window exposed 5 sessions.
    # multi_hop: 3 queries, every window exposed 6.
    return [
        _qr("sh1", CAT_SINGLE_HOP, ("s0",)),
        _qr("sh2", CAT_SINGLE_HOP, ("s0", "s1")),
        _qr("sh3", CAT_SINGLE_HOP, WIDE),
        _qr("mh1", CAT_MULTI_HOP, WIDE),
        _qr("mh2", CAT_MULTI_HOP, WIDE),
        _qr("mh3", CAT_MULTI_HOP, WIDE),
    ]


def _table_rows(text: str, heading: str) -> dict[str, list[str]]:
    """The markdown table under ``heading``, as first cell -> the other cells."""
    lines = text.split(f"{heading}\n", 1)[1].splitlines()
    end = lines.index("") if "" in lines else len(lines)
    rows = [line for line in lines[:end] if "---" not in line]
    cells = [[c.strip() for c in row.strip("|").split("|")] for row in rows]
    return {row[0]: row[1:] for row in cells}


def _category_rows(text: str) -> dict[str, list[str]]:
    return _table_rows(text, "## By category (session-level, k=5)")


def _report(agg) -> RunResult:  # noqa: ANN001 - RetrievalAggregate
    return RunResult(
        corpus_name="toy",
        corpus_variant="v0",
        corpus_fingerprint="0" * 64,
        instances=1,
        sessions=6,
        turns=6,
        queries=6,
        ingest={"granularity": "turn", "timeline": "now"},
        retrieval={"mmr": True},
        backend="sqlite_cosine",
        embedder=TOY_EMBEDDER_ID,
        metrics=agg,
    )


def test_each_category_counts_the_queries_its_cut_offs_stand_on() -> None:
    agg = aggregate(_results(), k_values=(1, 5))
    single = agg.by_category[CAT_SINGLE_HOP]
    multi = agg.by_category[CAT_MULTI_HOP]

    assert single.get("measurable@1") == 3
    assert single.get("measurable@5") == 1  # 1 of 3, and the mean below is over it alone
    assert multi.get("measurable@1") == 3
    assert multi.get("measurable@5") == 3
    # The categories partition the run, so their counts add up to the run's.
    for k in (1, 5):
        total = sum(blk[f"measurable@{k}"] for blk in agg.by_category.values())
        assert total == agg.session_measurable[k]


def test_the_markdown_category_table_prints_each_count() -> None:
    agg = aggregate(_results(), k_values=(1, 5))
    rows = _category_rows(format_report(_report(agg)))

    assert rows["category"] == ["queries", "recall_all@5", "ndcg@5"]
    assert rows[CAT_SINGLE_HOP] == ["1", "1.000", "1.000"]
    assert rows[CAT_MULTI_HOP] == ["3", "1.000", "1.000"]


def test_the_metrics_themselves_are_unchanged() -> None:
    """The counts are added; every metric value and the run blocks stay as they were."""
    agg = aggregate(_results(), k_values=(1, 5))
    assert agg.session_measurable == {1: 6, 5: 4}
    assert agg.session["recall_all@5"] == 1.0
    single = agg.by_category[CAT_SINGLE_HOP]
    assert {k: v for k, v in single.items() if not k.startswith("measurable@")} == {
        "recall_all@1": 1.0,
        "recall_any@1": 1.0,
        "recall_micro@1": 1.0,
        "ndcg@1": 1.0,
        "recall_all@5": 1.0,
        "recall_any@5": 1.0,
        "recall_micro@5": 1.0,
        "ndcg@5": 1.0,
    }
    text = format_report(_report(agg))
    session = _table_rows(text, "## session-level")
    assert session["k"] == ["queries", "recall_all", "recall_any", "recall_micro", "ndcg"]
    assert session["5"] == ["4", "1.000", "1.000", "1.000", "1.000"]


def test_a_category_measurable_for_nobody_still_renders_absent(tmp_path: Path) -> None:
    """A category whose @5 stood on no query keeps the `—` cell and its note, and says 0."""
    sessions = tuple(
        BenchSession(f"s{i}", (BenchTurn(f"s{i}#t0", f"s{i}", "Alice", text),))
        for i, text in enumerate(
            (
                "we finally booked the scuba diving lessons in Malta for June",
                "the espresso machine needs a replacement pressure gasket",
                "planting heirloom tomatoes along the south balcony railing",
            )
        )
    )
    corpus = Corpus(
        "toy",
        "v0",
        (
            BenchInstance(
                "i1",
                sessions,
                (
                    BenchQuery(
                        query_id="q1",
                        question="where were the scuba diving lessons booked?",
                        category=CAT_SINGLE_HOP,
                        gold_session_ids=("s0",),
                        gold_turn_ids=("s0#t0",),
                    ),
                ),
            ),
        ),
    )
    result = run_retrieval(
        corpus,
        ingest_config=IngestConfig(timeline="now"),
        retrieval_config=RetrievalConfig(k_values=(1, 5)),
        embed_fn=toy_embed_fn(),
        embedder_id=TOY_EMBEDDER_ID,
        store_root=tmp_path,
    )
    block = result.to_json()["metrics"]["by_category"][CAT_SINGLE_HOP]
    assert block.get("measurable@1") == 1
    assert block.get("measurable@5") == 0  # three sessions cannot fill a top 5
    assert "recall_all@5" not in block
    text = format_report(result)
    assert _category_rows(text)[CAT_SINGLE_HOP] == ["0", ABSENT, ABSENT]
    assert "measurable for no query in that category" in text
