"""A call budget that runs out part-way through a unit keeps the rows that unit answered.

``max_llm_calls`` ends a run for good (``budget_exhausted``; a resume refuses it), so
rows the cut unit already paid reader and judge calls for are never asked again. They
must land in the results the report is built from, and the run must say the unit was
cut. Counts judge calls against judged result rows; no clock, no network.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from kiro_crew.eval.bench import provider_run, report
from kiro_crew.eval.bench.item_corpus import BenchItem, ItemCorpus, ItemQuery, ItemUnit
from kiro_crew.eval.bench.suites import get
from kiro_crew.eval.bench.target import RecencyBaseline

SUITE = get("longmemeval")  # retrieval scorer with a judge: two calls per answerable query
T0 = 1_690_000_000.0
QUERIES = 4
PID = "baseline:recency"


def _unit(name: str) -> ItemUnit:
    items = tuple(
        BenchItem(f"t{n}", f"Fact number {n} about Alice's dog Biscuit.", at=T0 + n)
        for n in range(QUERIES)
    )
    queries = tuple(
        ItemQuery(f"{name}q{n}", f"What is fact {n}?", "single_hop", (f"t{n}",), gold_answer="x")
        for n in range(QUERIES)
    )
    return ItemUnit(name, items, queries)


def _run(units: int, max_calls: int, mode: str = "answer", target=None, providers=(PID,)):
    options = provider_run.RunOptions.from_request(
        {
            "suite": "tiny",
            "providers": list(providers),
            "k": [1, 5],
            "limit_instances": None,
            "mode": mode,
            "max_llm_calls": max_calls,
        }
    )
    run = provider_run.BenchRun(id=provider_run.new_run_id(), options=options, caller="owner")
    corpus = ItemCorpus("tiny", "v", tuple(_unit(f"u{n}") for n in range(units)))
    judged: list[str] = []

    async def reader(prompt: str) -> str:
        return "x"

    async def judge(prompt: str) -> str:
        judged.append(prompt)
        return "yes"

    done = asyncio.run(
        provider_run.run_bench(
            run,
            corpus,
            SUITE,
            {p: target or RecencyBaseline() for p in providers},
            reader=reader,
            judge=judge,
        )
    )
    return done, corpus, judged


@pytest.mark.parametrize(
    ("units", "max_calls", "mode"),
    [
        (2, 13, "answer"),  # one whole unit, then two answered queries of the second
        (1, 6, "answer"),  # the budget runs out inside the only unit
        (2, 13, "both"),  # retrieval scores ride on the same rows
    ],
)
def test_rows_answered_before_the_budget_ran_out_are_kept(units, max_calls, mode) -> None:
    done, corpus, judged = _run(units, max_calls, mode)
    assert done.state == "budget_exhausted"
    assert done.llm_calls == max_calls
    rows = provider_run.read_results(done.id)
    judged_rows = [r for r in rows if r.get("correct") is not None]
    # Every judge verdict the run paid for is a scored row in its results.
    assert len(judged_rows) == len(judged)
    raw = [r["q"] for r in provider_run._read_lines(done.id, ".results.jsonl")]
    assert len(raw) == len(set(raw))  # no row written twice
    # Ids and scores only: no memory or query text reaches the results or the report.
    texts = [
        t for u in corpus.units for t in [*(i.text for i in u.items), *(q.text for q in u.queries)]
    ]
    cut = corpus.units[len(judged) // QUERIES]
    assert any(
        w.startswith("baseline:recency:") and cut.unit_id in w and "budget" in w
        for w in done.warnings
    ), done.warnings
    built = report.build(done, rows, suite=SUITE.to_dict())
    written = json.dumps([rows, built, done.warnings])
    assert not [t for t in texts if t in written]
    m1 = built["providers"][0]["dims"]["M1"]
    assert m1["n"] == len(judged)
    if mode == "both":
        assert m1["retrieval"]["n"] == len(judged)


def test_a_run_that_finishes_within_its_budget_is_unchanged() -> None:
    done, _corpus, judged = _run(2, 100)
    assert done.state == "done" and len(judged) == 2 * QUERIES
    rows = provider_run.read_results(done.id)
    assert len([r for r in rows if r.get("correct") is not None]) == 2 * QUERIES
    assert len([r for r in rows if r.get("cat") == "ingest"]) == 2
    assert not [w for w in done.warnings if "budget" in w]
    assert done.progress["baseline:recency"]["done"] == 2


def test_a_cut_unit_is_not_counted_done_and_writes_no_ingest_row() -> None:
    done, _corpus, _judged = _run(2, 13)
    rows = provider_run.read_results(done.id)
    assert [r["q"] for r in rows if r.get("cat") == "ingest"] == ["u0:ingest"]
    assert done.progress["baseline:recency"]["done"] == 1
    assert done.checkpoint == {"provider": 0, "unit": 1}


class _ResetFails(RecencyBaseline):
    async def reset(self, unit: ItemUnit) -> bool:
        await super().reset(unit)
        raise OSError("reset failed")


def test_a_failed_reset_after_the_cut_still_keeps_the_answered_rows() -> None:
    done, _corpus, judged = _run(1, 6, target=_ResetFails())
    assert done.state == "failed"
    rows = provider_run.read_results(done.id)
    assert len([r for r in rows if r.get("correct") is not None]) == len(judged)


@pytest.mark.parametrize("planned_na", [False, True])
def test_a_provider_the_budget_stop_never_reached_says_so_in_the_report(planned_na: bool) -> None:
    later = "baseline:recency-2"
    done, _corpus, _judged = _run(2, 13, providers=(PID, later))
    assert done.state == "budget_exhausted"
    rows = provider_run.read_results(done.id)
    assert not [r for r in rows if r.get("provider") == later]
    if planned_na:
        # A planned "cannot measure" reason gives way: it is not why this provider has no value.
        done.plan = {"providers": [{"id": later, "name": later, "na": {"M1": "keeps no origin"}}]}
    built = report.build(done, rows, suite=SUITE.to_dict())
    first, second = built["providers"]
    assert "not_run" not in first and second["not_run"] == report.NOT_RUN
    assert first["dims"] and set(second["dims"]) == set(first["dims"])
    assert {cell["reason"] for cell in second["dims"].values()} == {report.NOT_RUN}
    assert f"{later}: {report.NOT_RUN}" in second["warnings"]
    assert f"{later}: {report.NOT_RUN}" in built["warnings"]
    text = report.markdown(built)
    assert f"n/a ({report.NOT_RUN})" in text and "n/a ()" not in text


def test_a_run_within_its_budget_marks_no_provider_not_run() -> None:
    done, _corpus, _judged = _run(1, 100, providers=(PID, "baseline:recency-2"))
    built = report.build(done, provider_run.read_results(done.id), suite=SUITE.to_dict())
    assert done.state == "done"
    assert not [p for p in built["providers"] if "not_run" in p]
    assert "not run" not in report.markdown(built)
