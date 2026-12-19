"""MemoryAgentBench's EventQA rows are reported as recall, not as knowledge update.

EventQA asks what happened in a long story fed chunk by chunk; nothing in it is
superseded. FactConsolidation is MemoryAgentBench's conflict test: its single-hop rows
feed Knowledge update (M4) and its multi-hop rows M2. Runs the real ``mab.parse_row``,
``provider_run.run_bench`` and ``report.build`` (what the gateway's run route calls) on
small synthetic rows in the upstream Parquet row shape, with the recency baseline and
a reader that answers right. No ``pyarrow`` is needed: the rows are handed to the
parser directly, as ``mab.load`` does after reading the file.
"""

from __future__ import annotations

import asyncio

import pytest

from kiro_crew.eval.bench import provider_run, report
from kiro_crew.eval.bench.item_corpus import ItemCorpus
from kiro_crew.eval.bench.suites import get, mab, registry
from kiro_crew.eval.bench.target import RecencyBaseline

STORY = "Chapter one. Mara found a brass key under the mill. " * 3
EVENTQA = {
    "context": STORY,
    "questions": ["What did Mara find under the mill?", "Where was the key?"],
    "answers": [["a brass key"], ["under the mill"]],
    "metadata": {"source": "eventqa_131072"},
}
FC_SH = {
    "context": "Facts:\n0. A is in X.\n1. A is in Y.",
    "questions": ["Where is A?"],
    "answers": [["Y"]],
    "metadata": {"source": "factconsolidation_sh_6k"},
}
FC_MH = {**FC_SH, "metadata": {"source": "factconsolidation_mh_6k"}}


def _report(
    row: dict, variant: str, *, as_of: bool = True, keeps_origin: bool = True
) -> tuple[dict, list[dict]]:
    async def reader(prompt: str) -> str:
        return "a brass key under the mill, Y"

    suite = get("mab")
    corpus = ItemCorpus("mab", variant, (mab.parse_row(row, variant.partition("@")[0], 0),))
    options = provider_run.RunOptions.from_request(
        {"suite": "mab", "providers": ["baseline:recency"], "k": [5], "mode": "answer"}
    )
    run = provider_run.BenchRun(id=provider_run.new_run_id(), options=options, caller="owner")
    target = RecencyBaseline()
    target.info.as_of = as_of
    target.info.keeps_origin = keeps_origin
    targets = {"baseline:recency": target}
    run.plan = provider_run.plan(run, corpus, suite, targets)
    done = asyncio.run(provider_run.run_bench(run, corpus, suite, targets, reader=reader))
    assert done.state == "done", done.error
    rows = provider_run.read_results(run.id)
    built = report.build(done, rows, suite={**suite.to_dict(variant), "variant": variant})
    # The plan and the report list the dimensions this variant measures, as its cells do.
    assert run.plan["suite"]["dims"] == built["suite"]["dims"] == list(suite.dims_of(variant))
    return built["providers"][0]["dims"], rows


def _judged(dims: dict) -> dict[str, int]:
    return {d: c["n"] for d, c in dims.items() if c.get("metric") == "judge_accuracy"}


def test_eventqa_answers_are_not_reported_as_knowledge_update() -> None:
    dims, _ = _report(EVENTQA, "eventqa")
    assert "M4" not in _judged(dims), dims
    assert _judged(dims) == {"M1": len(EVENTQA["questions"])}, dims


def test_every_dimension_an_eventqa_query_feeds_is_declared_by_the_suite() -> None:
    _, rows = _report(EVENTQA, "eventqa")
    fed = {d for r in rows for d in r.get("dims") or [] if d not in ("M11", "M12")}
    assert fed == {"M1"} and fed <= set(mab.SUITE.dims_of("eventqa")), fed


def test_single_hop_fact_consolidation_still_feeds_knowledge_update() -> None:
    dims, rows = _report(FC_SH, "fc_sh")
    assert _judged(dims) == {"M4": 1}, dims
    assert [r["cat"] for r in rows if r.get("correct") is not None] == ["knowledge_update"]


def test_multi_hop_fact_consolidation_still_feeds_multi_hop() -> None:
    dims, rows = _report(FC_MH, "fc_mh")
    assert _judged(dims) == {"M2": 1}, dims
    assert [r["cat"] for r in rows if r.get("correct") is not None] == ["multi_hop"]


@pytest.mark.parametrize("variant", ["eventqa", "eventqa@131072"])
def test_eventqa_carries_no_as_of_caveat_for_a_provider_without_as_of(variant: str) -> None:
    dims, _ = _report(EVENTQA, variant, as_of=False)
    assert set(dims) == {"M1"}, dims
    assert "note" not in dims["M1"], dims


def test_eventqa_recall_keeps_the_origin_ids_note_its_suite_gives_every_answer_dim() -> None:
    dims, _ = _report(EVENTQA, "eventqa", keeps_origin=False)
    fc_dims, _ = _report(FC_SH, "fc_sh", keeps_origin=False)
    assert set(dims) == {"M1"}, dims
    assert dims["M1"]["note"] == fc_dims["M4"]["note"], (dims, fc_dims)


@pytest.mark.parametrize("variant, row, fed", [("fc_sh", FC_SH, "M4"), ("fc_mh", FC_MH, "M2")])
def test_fact_consolidation_reports_only_the_dimension_it_feeds(
    variant: str, row: dict, fed: str
) -> None:
    dims, _ = _report(row, variant)
    assert set(dims) == {fed}, dims


@pytest.mark.parametrize("variant, row", [("fc_sh", FC_SH), ("fc_mh", FC_MH)])
def test_fact_consolidation_keeps_its_n_a_notes_for_a_limited_provider(
    variant: str, row: dict
) -> None:
    dims, _ = _report(row, variant, as_of=False, keeps_origin=False)
    # M2 and M4 each carry a value or an n/a reason, and M1 never appears.
    assert set(dims) == {"M2", "M4"}, dims
    assert all(cell.get("note") or cell.get("reason") for cell in dims.values()), dims


def test_only_memoryagentbench_sets_dimensions_per_variant() -> None:
    for suite in registry().values():
        for variant in suite.variants:
            measured = suite.dims_of(variant)
            if suite.id != "mab":
                assert measured == suite.dims, (suite.id, variant)
    assert mab.SUITE.dims_of("eventqa") == ("M1",)
    # FactConsolidation keeps the suite's own dims, which the plan and the report list.
    assert mab.SUITE.dims_of("fc_sh") == mab.SUITE.dims_of("fc_mh") == mab.SUITE.dims
