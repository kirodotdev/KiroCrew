"""A call budget that runs out part-way through a unit keeps the rows that unit answered.

``max_llm_calls`` ends a run for good (``budget_exhausted``; a resume refuses it), so
rows the cut unit already paid reader and judge calls for are never asked again. They
must land in the results the report is built from, and the run must say the unit was
cut. Counts judge calls against judged result rows; no clock, no network.
"""

from __future__ import annotations

import asyncio
import functools
import json
from unittest import mock

import pytest

from kiro_crew.eval.bench import provider_run, report
from kiro_crew.eval.bench.item_corpus import BenchItem, ItemCorpus, ItemQuery, ItemUnit
from kiro_crew.eval.bench.suites import get
from kiro_crew.eval.bench.target import RecencyBaseline
from kiro_crew.testing.wait import async_wait_until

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


def _new_run(max_calls: int, mode: str = "answer", providers=(PID,)) -> provider_run.BenchRun:
    request = {"suite": "tiny", "providers": list(providers), "k": [1, 5], "limit_instances": None}
    options = provider_run.RunOptions.from_request(
        request | {"mode": mode, "max_llm_calls": max_calls}
    )
    return provider_run.BenchRun(id=provider_run.new_run_id(), options=options, caller="owner")


def _run(units: int, max_calls: int, mode="answer", target=None, providers=(PID,)):
    run = _new_run(max_calls, mode, providers)
    corpus = ItemCorpus("tiny", "v", tuple(_unit(f"u{n}") for n in range(units)))
    judged: list[str] = []

    async def reader(prompt: str) -> str:
        return "x"

    async def judge(prompt: str) -> str:
        judged.append(prompt)
        return "yes"

    targets = {p: target or RecencyBaseline() for p in providers}
    done = asyncio.run(
        provider_run.run_bench(run, corpus, SUITE, targets, reader=reader, judge=judge)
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
    # Every judge verdict the run paid for is a scored row in its results.
    assert len([r for r in rows if r.get("correct") is not None]) == len(judged)
    raw = [r["q"] for r in provider_run._read_lines(done.id, ".results.jsonl")]
    assert len(raw) == len(set(raw))  # no row written twice
    # Ids and scores only: no memory or query text reaches the results or the report.
    texts = [x.text for u in corpus.units for x in (*u.items, *u.queries)]
    whole = len(judged) // QUERIES  # units answered in full before the cut one
    assert any(
        w.startswith(f"{PID}:") and corpus.units[whole].unit_id in w and "budget" in w
        for w in done.warnings
    ), done.warnings
    # A cut unit is not counted done and writes no ingest row.
    ingest = [r["q"] for r in rows if r.get("cat") == "ingest"]
    assert ingest == [f"u{n}:ingest" for n in range(whole)]
    assert done.progress[PID]["done"] == whole and done.checkpoint == {"provider": 0, "unit": whole}
    built = report.build(done, rows, suite=SUITE.to_dict())
    written = json.dumps([rows, built, done.warnings])
    assert not [t for t in texts if t in written]
    m1 = built["providers"][0]["dims"]["M1"]
    assert m1["n"] == len(judged)
    if mode == "both":
        assert m1["retrieval"]["n"] == len(judged)


def test_a_run_that_finishes_within_its_budget_is_unchanged() -> None:
    providers = (PID, "baseline:recency-2")
    done, _corpus, judged = _run(2, 100, providers=providers)
    assert done.state == "done" and len(judged) == 2 * 2 * QUERIES
    rows = provider_run.read_results(done.id)
    for pid in providers:
        mine = [r for r in rows if r.get("provider") == pid]
        assert len([r for r in mine if r.get("correct") is not None]) == 2 * QUERIES
        assert len([r for r in mine if r.get("cat") == "ingest"]) == 2
        assert done.progress[pid]["done"] == 2
    assert not [w for w in done.warnings if "budget" in w]
    built = report.build(done, rows, suite=SUITE.to_dict())
    assert not [p for p in built["providers"] if "not_run" in p]
    assert "not run" not in report.markdown(built)


class _ResetFails(RecencyBaseline):
    async def reset(self, unit: ItemUnit) -> bool:
        await super().reset(unit)
        raise OSError("reset failed")


def test_a_failed_reset_after_the_cut_still_keeps_the_answered_rows() -> None:
    done, _corpus, judged = _run(1, 6, target=_ResetFails())
    assert done.state == "failed"
    rows = provider_run.read_results(done.id)
    assert len([r for r in rows if r.get("correct") is not None]) == len(judged)


def _queue_the_cut_write(loop, waiting):
    """Queue the cut rows' write, as a busy pool would, until the run's task is cancelled."""
    real, held = loop.run_in_executor, []

    def run_in_executor(executor, func, *args):
        parts = (func.func, *func.args) if isinstance(func, functools.partial) else (func,)
        cut_rows = [p for p in parts if isinstance(p, list) and any("correct" in r for r in p)]
        if held or provider_run._append_cut not in parts or not cut_rows:
            return real(executor, func, *args)
        held.extend([loop.create_future(), func])
        waiting.set()
        return held[0]

    def free_once_cancelled(task):
        if not task.cancelling():
            loop.call_soon(free_once_cancelled, task)
        elif not held[0].cancelled():
            real(None, held[1]).add_done_callback(lambda _: held[0].set_result(None))

    loop.run_in_executor = run_in_executor
    return free_once_cancelled


@pytest.mark.parametrize("stop", ["pause", "loop shutdown"])
def test_a_stop_while_the_cut_rows_wait_for_a_worker_still_writes_them(stop: str) -> None:
    """A resume has no budget left to answer them again, so the stop lets the write land."""
    run = _new_run(6)
    corpus = ItemCorpus("tiny", "v", (_unit("u0"),))

    async def answer(prompt: str) -> str:
        return "yes"

    def bench():
        return provider_run.run_bench(
            run, corpus, SUITE, {PID: RecencyBaseline()}, reader=answer, judge=answer
        )

    async def stop_during_the_write():
        waiting = asyncio.Event()
        free_once_cancelled = _queue_the_cut_write(asyncio.get_running_loop(), waiting)
        task = asyncio.ensure_future(bench())
        await async_wait_until(lambda: waiting.is_set() or task.done())
        assert waiting.is_set(), f"the run ended ({run.state}) before it wrote the cut rows"
        free_once_cancelled(task)
        if stop == "pause":
            task.cancel()  # the gateway stopping the run's task
            await async_wait_until(task.done, describe=lambda: "the paused run never stopped")
            assert task.cancelled()
        # Otherwise asyncio.run's shutdown cancels the task still waiting on the write.

    asyncio.run(stop_during_the_write())
    # The stop ends the run where it did: paused, at the cut unit, its budget spent.
    assert run.state == "paused" and run.checkpoint == {"provider": 0, "unit": 0}
    assert run.llm_calls == 6
    judged = [r for r in provider_run.read_results(run.id) if r.get("correct") is not None]
    assert len(judged) == 3
    if stop == "loop shutdown":
        run.warnings.clear()  # a crash before the run's save: its rows landed, its warning not
    done = asyncio.run(bench())
    assert done.state == "budget_exhausted"
    assert len([r for r in provider_run.read_results(done.id) if "correct" in r]) == 3
    # The resume redoes the unit (and its reset) but keeps the first attempt and one warning.
    cut = f"{PID}: u0 cut by the call budget after 3 of {QUERIES} queries"
    assert [w for w in done.warnings if "budget" in w] == [cut]
    assert [e["op"] for e in provider_run.read_ledger(done.id)] == ["created", "reset"] * 2


def test_a_usage_row_or_a_failed_usage_write_does_not_lose_the_cut(monkeypatch) -> None:
    # A usage row alone (an attempt that never settled) is no earlier attempt.
    run, usage = _new_run(6), [{"provider": PID, "unit": "u0", "cat": "usage"}]
    provider_run._append(run.id, ".results.jsonl", usage)
    provider_run._append_cut(run, PID, _unit("u0"), [{"q": "u0q0", "correct": True}])
    assert len(provider_run._read_lines(run.id, ".results.jsonl")) == 2
    assert run.warnings == [f"{PID}: u0 cut by the call budget after 1 of {QUERIES} queries"]
    monkeypatch.setattr(provider_run, "_append_unit", mock.Mock(side_effect=OSError("disk full")))
    assert _run(1, 6)[0].state == "budget_exhausted"  # the cut unit's usage write failed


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
