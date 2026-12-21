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
        questions_user=0,
        reached_user={path: 0 for path in bench.PATHS},
    )


def test_each_path_counts_user_taught_and_inferred_rules_apart() -> None:
    """On 400 lessons the user-taught rules fill the rule block, so it holds no inferred rule.

    The block built for a first message then holds each user-taught rule the message names and no
    inferred one, while the per-message read and the recall call bring back both kinds. One count
    for both kinds would be the share of user-taught rules in the sample.
    """
    bench = _bench()
    report = bench.run_lesson_budget(400, seed=0)
    inferred = report.questions - report.questions_user

    assert report.rules_inferred[0] == 0
    assert report.questions_user > 0 and inferred > 0, "the sample must hold both kinds"
    assert report.reached_user["first_message"] == report.questions_user
    assert report.reached["first_message"] == report.questions_user, "no inferred rule came back"
    for path in ("per_message", "recall"):
        assert report.reached[path] == report.questions
        assert report.reached_user[path] == report.questions_user
    assert (
        f"brought back by first_message  {report.questions_user} of {report.questions}"
        f" (user-taught {report.questions_user} of {report.questions_user},"
        f" inferred 0 of {inferred})"
    ) in bench.format_lesson_budget_report([report])


def test_a_path_that_brings_nothing_back_counts_no_user_taught_rule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The user-taught count is of the rules a path brought back, not of the ones it was asked."""
    from kiro_crew.vector_memory import VectorMemoryStore

    bench = _bench()
    monkeypatch.setattr(VectorMemoryStore, "recall", lambda self, *_args, **_kwargs: {})
    report = bench.run_lesson_budget(400, seed=0)

    assert report.questions_user > 0
    assert report.reached["recall"] == 0
    assert report.reached_user["recall"] == 0
    assert report.reached_user["per_message"] == report.questions_user


def test_the_same_seed_gives_the_same_report() -> None:
    bench = _bench()
    first, again = bench.run_lesson_budget(200, seed=0), bench.run_lesson_budget(200, seed=0)
    assert again == first
    assert bench.format_lesson_budget_report([again]) == bench.format_lesson_budget_report([first])
    assert bench.synthetic_lessons(50, 0) != bench.synthetic_lessons(50, 1)


def test_a_tag_is_never_a_word_of_another_lesson() -> None:
    lessons = _bench().synthetic_lessons(2000, 0)
    tags = {les.tag for les in lessons}
    for les in lessons:
        text = f"{les.rule} {les.negative} {les.question}".translate(str.maketrans(",.?", "   "))
        assert tags.intersection(text.split()) == {les.tag}


def test_no_read_of_the_temp_store_goes_to_a_pool_child(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew import recall_pool

    bench = _bench()
    offloads: list[str] = []

    def _offload(store, kind, args):
        offloads.append(kind)
        return None

    monkeypatch.setattr(recall_pool, "pool_enabled", lambda: True)
    monkeypatch.setattr(recall_pool, "offload", _offload)
    assert bench.run_lesson_budget(200, seed=0).reached["recall"] == 5
    assert offloads == []
    assert recall_pool.offload is _offload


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
    assert "brought back by recall         5 of 5 (user-taught 0 of 0, inferred 5 of 5)" in out
    assert "topic_index" not in out

    seeded = _parser().parse_args(["bench", "lesson-budget", "--size", "200", "--seed", "1"])
    assert bench_cmd(seeded) == 0
    assert "STORE 200 lessons (seed 1):" in capsys.readouterr().out
