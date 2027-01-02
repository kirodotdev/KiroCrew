"""`kirocrew bench compare -k N` where N is a cut-off the runs never computed.

`bench retrieval` computes a fixed set of cut-offs (`DEFAULT_K_VALUES`) and records
them in the report as `config.retrieval.k_values`. Asked for another one (`-k 2`,
`-k 4`, `-k 15`), `bench compare` refuses with no number, and the reason it gives is
the true one: the runs did not compute that cut-off, and these are the ones they did.
A re-run computes the same cut-offs, so "Re-run both arms with the current harness"
is kept for the reports it can help: a stale or damaged one. The reports are real
ones, saved by `bench retrieval` itself.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from kiro_crew import cli_bench
from kiro_crew.eval.bench.corpus import (
    CAT_SINGLE_HOP,
    BenchInstance,
    BenchQuery,
    BenchSession,
    BenchTurn,
    Corpus,
)
from kiro_crew.eval.bench.retrieval import DEFAULT_K_VALUES

STALE_ADVICE = "Re-run both arms with the current harness"


def _tiny_corpus() -> Corpus:
    return Corpus(
        "toy",
        "v0",
        (
            BenchInstance(
                "i1",
                (
                    BenchSession("s1", (BenchTurn("s1#t0", "s1", "Alice", "the blue mat"),)),
                    BenchSession("s2", (BenchTurn("s2#t0", "s2", "Alice", "a green park"),)),
                ),
                (
                    BenchQuery(
                        query_id="q1",
                        question="blue mat",
                        category=CAT_SINGLE_HOP,
                        gold_session_ids=("s1",),
                    ),
                ),
            ),
        ),
    )


def _parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="kirocrew")
    cli_bench.register_bench_parser(root.add_subparsers(dest="command"))
    return root


def _run(argv: list[str]) -> int:
    return cli_bench.bench_cmd(_parser().parse_args(argv))


@pytest.fixture()
def pair(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """An A/B pair saved by `bench retrieval`, as the design note's recipe makes it."""
    monkeypatch.setattr(cli_bench, "_load_corpus", lambda key: _tiny_corpus())  # noqa: ARG005
    out = tmp_path / "bench_results"
    argv = ["bench", "retrieval", "locomo10", "--toy-embedder", "--timeline", "now"]
    for stem in ("before", "after"):
        assert _run([*argv, "--out-dir", str(out), "--stem", stem]) == 0
    return out / "before.json", out / "after.json"


def _compare(pair: tuple[Path, Path], k: int, capsys: pytest.CaptureFixture[str]):
    capsys.readouterr()
    rc = _run(["bench", "compare", str(pair[0]), str(pair[1]), "-k", str(k)])
    return rc, capsys.readouterr()


@pytest.mark.parametrize("k", [2, 4, 15, 50])
def test_an_uncomputed_cutoff_names_the_computed_ones(
    pair: tuple[Path, Path], k: int, capsys: pytest.CaptureFixture[str]
) -> None:
    assert k not in DEFAULT_K_VALUES
    saved = json.loads(pair[0].read_text(encoding="utf-8"))
    assert saved["config"]["retrieval"]["k_values"] == list(DEFAULT_K_VALUES)

    rc, cap = _compare(pair, k, capsys)

    assert rc == 0  # unchanged: a refusal inside the report, as every compare refusal
    assert f"## session-level @{k} — not comparable" in cap.out
    assert "No delta is reported." in cap.out
    # The true reason, and the way forward, instead of a re-run that cannot help.
    assert STALE_ADVICE not in cap.out
    computed = ", ".join(str(v) for v in DEFAULT_K_VALUES)
    note = f"- @{k} is not a cut-off these runs computed; they computed k = {computed}. "
    assert f"{note}Pass one of those with -k.\n" in cap.out
    assert "| metric" not in cap.out


# ── Inputs the change leaves alone ──────────────────────────────────────────


def test_a_computed_measurable_cutoff_still_prints_its_delta(
    pair: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    assert 1 in DEFAULT_K_VALUES
    rc, cap = _compare(pair, 1, capsys)
    assert rc == 0
    assert "## session-level @1  (1 queries in each arm)" in cap.out
    assert "| recall_all@1" in cap.out


@pytest.mark.parametrize(
    "k_values",
    [None, "1,3,5", [1, "2", 5], [1, True, 5], [1, 2.5, 5], [0, 1, 5], []],
    ids=["absent", "not-a-list", "string-entry", "bool-entry", "float-entry", "zero", "empty"],
)
def test_a_report_without_usable_k_values_keeps_the_stale_report_reason(
    pair: tuple[Path, Path], tmp_path: Path, k_values, capsys: pytest.CaptureFixture[str]
) -> None:
    """A report from an older harness, or edited by hand, still reads as stale."""
    paths = []
    for src in pair:
        saved = json.loads(src.read_text(encoding="utf-8"))
        if k_values is None:
            del saved["config"]["retrieval"]["k_values"]
        else:
            saved["config"]["retrieval"]["k_values"] = k_values
        dst = tmp_path / f"edited_{src.name}"
        dst.write_text(json.dumps(saved), encoding="utf-8")
        paths.append(dst)

    rc, cap = _compare((paths[0], paths[1]), 2, capsys)
    assert rc == 0
    assert STALE_ADVICE in cap.out


@pytest.mark.parametrize(
    "k, values",  # each report's count for @k (None drops it), or its whole count map
    [(3, (None, None)), (2, (1, None)), (2, ("bad", "bad")), (2, ({}, {})), (2, ({"99": 1},) * 2)],
    ids=["computed-count-dropped", "one-sided", "unusable", "no-counts", "other-counts-only"],
)
def test_a_damaged_count_keeps_the_stale_report_reason(
    pair: tuple[Path, Path], tmp_path: Path, k: int, values, capsys: pytest.CaptureFixture[str]
) -> None:
    assert 3 in DEFAULT_K_VALUES and 2 not in DEFAULT_K_VALUES
    paths = []
    for src, value in zip(pair, values):
        saved = json.loads(src.read_text(encoding="utf-8"))
        counts = saved["metrics"]["session_measurable"]
        counts.pop(str(k), None)
        if isinstance(value, dict):  # the report's whole set of per-cut-off counts
            counts.clear()
            counts.update(value)
        elif value is not None:
            counts[str(k)] = value
        dst = tmp_path / f"edited_{src.name}"
        dst.write_text(json.dumps(saved), encoding="utf-8")
        paths.append(dst)

    rc, cap = _compare((paths[0], paths[1]), k, capsys)
    assert rc == 0
    assert STALE_ADVICE in cap.out
    assert "is not a cut-off these runs computed" not in cap.out
