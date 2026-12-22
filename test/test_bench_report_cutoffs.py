"""The markdown report prints every cut-off the run computed.

`RetrievalConfig` defaults to ``DEFAULT_K_VALUES`` ("Reported cut-offs"), `aggregate`
computes each of them and the JSON report carries each of them, so the markdown that
`format_report` returns (and `write_report` saves, and `kirocrew bench retrieval`
prints) has a row for each one some query could measure, and names in its "omitted"
line each one no query could measure. An explicit ``k_values`` argument still picks
the rows.
"""

from __future__ import annotations

from pathlib import Path

from kiro_crew.eval.bench.corpus import CAT_SINGLE_HOP
from kiro_crew.eval.bench.retrieval import (
    DEFAULT_K_VALUES,
    QueryRetrieval,
    RetrievalConfig,
    aggregate,
)
from kiro_crew.eval.bench.run import RunResult, format_report, write_report

# 12 distinct sessions and 20 distinct turns in each query's window: the shape a
# 20-fragment window takes on a LoCoMo-sized conversation, where session @20 is
# observable for nobody and turn @20 for every query.
_SESSIONS = 12
_TURNS = 20


def _qr(
    qid: str, *, turns: int = _TURNS, gold_turns: tuple[str, ...] = ("s0#t0",)
) -> QueryRetrieval:
    return QueryRetrieval(
        query_id=qid,
        category=CAT_SINGLE_HOP,
        raw_category="1",
        unanswerable=False,
        gold_session_ids=("s0",),
        gold_turn_ids=gold_turns,
        retrieved_session_ids=tuple(f"s{i}" for i in range(_SESSIONS)),
        retrieved_turn_ids=tuple(f"s{i % _SESSIONS}#t{i}" for i in range(turns)),
    )


def _outcome(
    k_values: tuple[int, ...] = DEFAULT_K_VALUES,
    *,
    results: list[QueryRetrieval] | None = None,
) -> RunResult:
    scored = [_qr("q1"), _qr("q2")] if results is None else results
    metrics = aggregate(scored, k_values=k_values, turn_attribution=True)
    return RunResult(
        corpus_name="toy",
        corpus_variant="v",
        corpus_fingerprint="f" * 64,
        instances=1,
        sessions=_SESSIONS,
        turns=_TURNS,
        queries=len(scored),
        ingest={"granularity": "turn", "timeline": "now"},
        retrieval=RetrievalConfig(k_values=k_values).describe(),
        backend="sqlite_cosine",
        embedder="toy",
        metrics=metrics,
        environment={},
    )


def _rows(text: str, level: str) -> list[int]:
    block = text.split(f"## {level}-level", 1)[1].split("\n\n", 1)[0]
    return [int(line.split("|")[1]) for line in block.splitlines()[3:]]


def _omitted(text: str) -> list[str]:
    return [line for line in text.splitlines() if " omitted: " in line]


def test_every_computed_cutoff_gets_a_row_or_an_omitted_line(tmp_path: Path) -> None:
    outcome = _outcome()
    session, turn = outcome.metrics.session_measurable, outcome.metrics.turn_measurable
    measured_s = [k for k in DEFAULT_K_VALUES if session[k] > 0]
    unmeasured_s = [k for k in DEFAULT_K_VALUES if session[k] == 0]
    # The fixture really holds an unmeasurable session cut-off and a full turn set.
    assert unmeasured_s and all(turn[k] > 0 for k in DEFAULT_K_VALUES)

    text = format_report(outcome)

    assert _rows(text, "session") == measured_s
    assert _rows(text, "turn") == list(DEFAULT_K_VALUES)
    omitted = _omitted(text)
    assert len(omitted) == 1
    assert omitted[0].startswith(f"k = {', '.join(map(str, unmeasured_s))} omitted: ")
    assert "distinct sessions" in omitted[0]
    # The saved markdown is the same text.
    md, _json = write_report(outcome, tmp_path, stem="run")
    assert md.read_text(encoding="utf-8") == text


def test_a_turn_cutoff_measurable_for_nobody_is_named_at_turn_level() -> None:
    window = 8
    text = format_report(_outcome(results=[_qr("q1", turns=window), _qr("q2", turns=window)]))
    beyond = ", ".join(str(k) for k in DEFAULT_K_VALUES if k > window)
    assert beyond
    assert _rows(text, "turn") == [k for k in DEFAULT_K_VALUES if k <= window]
    assert any(
        line.startswith(f"k = {beyond} omitted: ") and "distinct turns" in line
        for line in _omitted(text)
    )


def test_a_wide_window_without_gold_does_not_make_the_window_reason_false() -> None:
    """q2 retrieves every turn but has no gold turn, so turn @20 is measurable for nobody."""
    outcome = _outcome(results=[_qr("q1", turns=8), _qr("q2", turns=_TURNS, gold_turns=())])
    beyond = [k for k in DEFAULT_K_VALUES if k > 8]
    assert beyond and all(outcome.metrics.turn_measurable[k] == 0 for k in beyond)
    turn_block = format_report(outcome).split("## turn-level", 1)[1].split("\n## ", 1)[0]
    assert _omitted(turn_block) == [
        f"k = {', '.join(map(str, beyond))} omitted: no query with a gold turn had that "
        "many distinct turns in its retrieval window, so the cut-off is bounded by the "
        "window rather than by the ranker. Enlarging the window would change what MMR "
        "reranks and measure a different configuration."
    ]


def test_a_run_with_its_own_cutoffs_prints_those() -> None:
    text = format_report(_outcome((1, 3, 5)))
    assert _rows(text, "session") == [1, 3, 5]
    assert _rows(text, "turn") == [1, 3, 5]
    assert not _omitted(text)


def test_an_explicit_k_values_argument_picks_the_rows() -> None:
    text = format_report(_outcome(), k_values=(1, 5))
    assert _rows(text, "session") == [1, 5]
    assert _rows(text, "turn") == [1, 5]
    assert not _omitted(text)


def test_no_scorable_query_prints_no_table() -> None:
    text = format_report(_outcome(results=[]))
    assert "-level" not in text
    assert not _omitted(text)


def test_a_level_with_no_measurable_cutoff_names_them_without_the_window_reason() -> None:
    """Scored queries with no gold turn: every turn cut-off is measurable for nobody."""
    outcome = _outcome(results=[_qr("q1", gold_turns=()), _qr("q2", gold_turns=())])
    assert not outcome.metrics.turn and set(outcome.metrics.turn_measurable.values()) == {0}

    text = format_report(outcome)

    turn_block = text.split("## turn-level", 1)[1].split("\n## ", 1)[0]
    assert "| k " not in turn_block
    ks = ", ".join(map(str, sorted(outcome.metrics.turn_measurable)))
    first = min(outcome.metrics.turn_measurable)
    assert _omitted(turn_block) == [
        f"k = {ks} omitted: every scored query has no gold turn or fewer than "
        f"{first} distinct turns in its retrieval window."
    ]
    # The session level still prints its rows, and an explicit k_values keeps the
    # level out as before.
    assert _rows(text, "session")
    assert "## turn-level" not in format_report(outcome, k_values=(1, 5))
