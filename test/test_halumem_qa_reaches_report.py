"""HaluMem's question answers reach the report (not only its extraction score).

A HaluMem user's questions are read, judged and paid for in answer mode. Each one has
to land in a report dimension whose cell counts judged answers, or be named in the
run's notes when its type has no dimension; the extraction query keeps feeding M9
alone. Runs the real loader and parser, ``provider_run.run_bench`` and
``report.build`` (what the gateway's run route calls) on a small synthetic user in the
upstream ``HaluMem-Medium.jsonl`` shape, against a target that replays and returns
every message, with a reader and judge that always answer right.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from kiro_crew.eval.bench import provider_run, report
from kiro_crew.eval.bench.item_corpus import ItemCorpus
from kiro_crew.eval.bench.suites import get, halumem
from kiro_crew.eval.bench.target import Hit, TargetInfo, _BaselineBase

STAMP = "Sep 04, 2025, 18:42:18"
TYPES = (
    "Basic Fact Recall",
    "Multi-hop Inference",
    "Dynamic Update",
    "Memory Conflict",
)


def _user(types=TYPES) -> dict:
    return {
        "uuid": "u-1",
        "sessions": [
            {
                "start_time": STAMP,
                "dialogue": [
                    {"role": "user", "content": "I moved to Portland.", "timestamp": STAMP},
                    {"role": "assistant", "content": "Lovely city.", "timestamp": STAMP},
                    {"role": "user", "content": "Now I live in Seattle.", "timestamp": STAMP},
                ],
                "memory_points": [{"memory_content": "User lives in Seattle"}],
                "questions": [
                    {
                        "question": f"Question {n}?",
                        "answer": "Seattle",
                        "evidence": [{"memory_content": "User lives in Seattle"}],
                        "question_type": kind,
                    }
                    for n, kind in enumerate(types)
                ],
            }
        ],
    }


class _KeepEverything(_BaselineBase):
    """Replays into memory and returns every message: a store that misses nothing."""

    def __init__(self) -> None:
        super().__init__(TargetInfo(id="keeper", name="Keeper", ingest_modes=("replay",)))

    async def replay(self, unit, sessions):
        self._items[unit.unit_id] = [m for s in sessions for m in s.messages]
        return len(self._items[unit.unit_id])

    async def query(self, unit, text, k, as_of):
        return [Hit(None, m[1]) for m in self._items.get(unit.unit_id, [])][:k]

    async def read_back(self, unit):
        return [Hit(None, "User lives in Seattle")]


def _corpus(user: dict, monkeypatch: pytest.MonkeyPatch) -> ItemCorpus:
    """The corpus ``halumem.load`` builds from a file holding *user* as its one line."""
    monkeypatch.setattr(halumem, "load_text", lambda spec, allow_download: json.dumps(user))
    return halumem.load("medium", allow_download=False)


def _report(
    user: dict, monkeypatch: pytest.MonkeyPatch, mode: str = "answer", out: dict | None = None
) -> tuple[dict, list[dict], list[str]]:
    calls: list[str] = []

    async def model(prompt: str) -> str:
        calls.append(prompt)
        return "yes" if "reference" in prompt.lower() else "Seattle"

    suite = get("halumem")
    corpus = _corpus(user, monkeypatch)
    options = provider_run.RunOptions.from_request(
        {"suite": "halumem", "providers": ["keeper"], "k": [5], "mode": mode}
    )
    run = provider_run.BenchRun(id=provider_run.new_run_id(), options=options, caller="owner")
    targets = {"keeper": _KeepEverything()}
    run.plan = provider_run.plan(run, corpus, suite, targets)
    done = asyncio.run(
        provider_run.run_bench(run, corpus, suite, targets, reader=model, judge=model)
    )
    assert done.state == "done", done.error
    rows = provider_run.read_results(run.id)
    built = report.build(done, rows, suite={**suite.to_dict("medium"), "variant": "medium"})
    (out if out is not None else {}).update(built)
    return built["providers"][0]["dims"], rows, calls


def _answers_counted(dims: dict) -> int:
    return sum(
        int(cell.get("n") or 0)
        for cell in dims.values()
        if cell.get("metric") in ("judge_accuracy", "correct_abstain_rate")
    )


def test_every_judged_halumem_answer_is_counted_in_a_report_dimension(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dims, rows, calls = _report(_user(), monkeypatch)
    answered = [r for r in rows if r.get("correct") is not None]
    assert len(answered) == len(TYPES)
    # Paid for: one reader call and one judge call per question.
    assert len(calls) == 2 * len(TYPES)
    assert _answers_counted(dims) == len(TYPES), dims
    assert _corpus(_user(), monkeypatch).notes == ()


def test_update_and_conflict_questions_feed_the_knowledge_update_dimension(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dims, _, _ = _report(_user(), monkeypatch)
    updates = [
        t for t in TYPES if provider_run.CATEGORY_DIMS.get(halumem.QUESTION_CATEGORIES[t]) == "M4"
    ]
    assert updates
    assert dims.get("M4", {}).get("n") == len(updates), dims
    assert dims["M4"]["metric"] == "judge_accuracy"


def test_every_dimension_a_halumem_query_feeds_is_declared_by_the_suite(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, rows, _ = _report(_user(), monkeypatch)
    fed = {d for r in rows for d in r.get("dims") or [] if d not in ("M11", "M12")}
    assert fed <= set(halumem.SUITE.dims), (fed, halumem.SUITE.dims)


def test_the_extraction_query_still_feeds_write_fidelity_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dims, rows, _ = _report(_user(), monkeypatch)
    extraction = [r for r in rows if r.get("cat") == "extraction"]
    assert [r["dims"] for r in extraction] == [["M9"]]
    assert dims["M9"]["metric"] == "extraction_recall" and dims["M9"]["n"] == 1
    assert halumem.SUITE.dims[0] == "M9"


def test_a_question_without_evidence_is_still_scored_as_an_abstention(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = _user(("Basic Fact Recall", "Generalization & Application"))
    for question in user["sessions"][0]["questions"]:
        question["evidence"] = []
    unit = halumem.parse_user(user)
    assert all(q.unanswerable for q in unit.queries[1:])
    dims, _, _ = _report(user, monkeypatch)
    assert dims["M5"]["metric"] == "correct_abstain_rate" and dims["M5"]["n"] == 2
    # Scored as abstentions whatever the type, so nothing is left to name.
    assert _corpus(user, monkeypatch).notes == ()


@pytest.mark.parametrize("kind", ["Generalization & Application", "Memory Boundary", None])
def test_a_question_type_with_no_dimension_is_named_in_the_run_notes(
    monkeypatch: pytest.MonkeyPatch, kind: str | None
) -> None:
    user = _user((*TYPES, kind, kind))
    if kind is None:
        for question in user["sessions"][0]["questions"][len(TYPES) :]:
            del question["question_type"]
    built: dict = {}
    dims, rows, calls = _report(user, monkeypatch, out=built)
    # Still read and judged: no call is skipped for an unplaced type.
    assert len(calls) == 2 * (len(TYPES) + 2)
    assert _answers_counted(dims) == len(TYPES) and "M5" not in dims, dims
    shown = kind or "qa"
    [note] = _corpus(user, monkeypatch).notes
    assert repr(shown) in note and "its 2 question(s)" in note, note
    # The verdict stays in its row under no dimension, so no cell or pair scores it...
    unplaced = [r for r in rows if r.get("correct") is not None and not r["dims"]]
    assert len(unplaced) == 2, rows
    assert dims["M9"]["metric"] == "extraction_recall" and dims["M9"]["n"] == 1, dims
    # ...and the saved report and its Markdown say why.
    assert built["notes"] == [note]
    assert f"- Note: {note}" in report.markdown(built)


def test_a_retrieval_run_still_scores_only_write_fidelity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dims, _, calls = _report(_user(), monkeypatch, mode="retrieval")
    assert calls == []
    scored = {d: c for d, c in dims.items() if c.get("value") is not None}
    assert set(scored) == {"M9"}, dims
