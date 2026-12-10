"""Tests for the lesson budget bench (``bench lesson-budget``)."""

from __future__ import annotations

import argparse
import importlib
import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

from kiro_crew.cli_bench import bench_cmd, register_bench_parser

_MODULE = "kiro_crew.eval.bench.lesson_budget"


def _bench() -> ModuleType:
    assert importlib.util.find_spec(_MODULE) is not None, f"{_MODULE} is missing"
    return importlib.import_module(_MODULE)


def test_the_200_lesson_store_report_is_pinned() -> None:
    bench = _bench()
    assert bench.run_lesson_budget(200, seed=0) == bench.LessonBudgetReport(
        size=200,
        seed=0,
        rules_user=(67, 67),
        rules_inferred=(19, 24),
        findings=(3, 109),
        startup_chars=38535,
        questions=5,
        reached={path: 5 for path in bench.PATHS},
    )


def test_the_same_seed_gives_the_same_report() -> None:
    bench = _bench()
    first, again = bench.run_lesson_budget(200, seed=0), bench.run_lesson_budget(200, seed=0)
    assert again == first
    assert bench.format_lesson_budget_report([again]) == bench.format_lesson_budget_report([first])


def test_a_tag_is_never_a_word_of_another_lesson() -> None:
    lessons = _bench().synthetic_lessons(2000, 0)
    tags = {les.tag for les in lessons}
    for les in lessons:
        text = f"{les.rule} {les.negative} {les.question}".translate(str.maketrans(",.?", "   "))
        assert tags.intersection(text.split()) == {les.tag}


def test_the_topic_index_read_stays_out_of_the_recall_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew import memory_lesson_topic_index, recall_pool

    bench, unobserved = _bench(), memory_lesson_topic_index.render
    offloads: list[bool] = []

    def _offload(store, kind, args):
        offloads.append(memory_lesson_topic_index.render is unobserved)
        return None

    monkeypatch.setattr(recall_pool, "pool_enabled", lambda: True)
    monkeypatch.setattr(recall_pool, "offload", _offload)
    assert bench.run_lesson_budget(200, seed=0).reached["topic_index"] == 5
    assert offloads and all(offloads)
    assert recall_pool.pool_enabled() is True


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="kirocrew")
    register_bench_parser(parser.add_subparsers(dest="command"))
    return parser


def test_the_action_is_listed_and_runs_from_the_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KIROCREW_HOME", str(home / ".kiro" / "crew"))
    with pytest.raises(SystemExit):
        _parser().parse_args(["bench", "--help"])
    assert "lesson-budget" in capsys.readouterr().out

    args = _parser().parse_args(["bench", "lesson-budget", "--size", "200"])
    assert bench_cmd(args) == 0
    out = capsys.readouterr().out
    assert "STORE 200 lessons (seed 0):" in out
    assert "standing rules, inferred     19 of 24" in out
    assert "brought back by recall         5 of 5" in out
