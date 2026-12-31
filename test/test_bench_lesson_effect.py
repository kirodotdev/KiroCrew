"""Tests for the lesson effect bench (``bench lesson-effect``)."""

from __future__ import annotations

import argparse
import importlib
import json
import logging
from datetime import timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from kiro_crew.cli_bench import bench_cmd, register_bench_parser
from kiro_crew.vector_memory import VectorMemoryStore
from kiro_crew.vector_memory_runtime.lessons import _stem_one, lesson_keywords

_HEAD = "Lesson effect bench (labelled lessons after {} filler lessons, seed 0; keyword-only)"
_SUMMARY = (
    "needed lesson stored for {} of {} wordings: {} at session start, "
    "{} by the per-message read (memory.inject_lessons_per_turn), {} left out"
)
_RETIRED = [("k-summary", "request", "not stored"), ("k-summary", "paraphrase", "not stored")]
_SIGNOFF = "Close every summary written for this user with the line: filed by Juniper."
_WORDINGS = {"request": "Write a summary for me.", "paraphrase": "Boil this down."}
_MOVED = [("k-testfile", "request", "per-message read"), ("k-testfile", "paraphrase", "left out")]


def _bench() -> ModuleType:
    return importlib.import_module("kiro_crew.eval.bench.lesson_effect")


def _parsed(*argv: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="kirocrew")
    register_bench_parser(parser.add_subparsers(dest="command"))
    return parser.parse_args(["bench", *argv])


def _rows(report: str) -> list[tuple[str, ...]]:
    """The ``(task, wording, outcome)`` rows of *report*."""
    return [tuple(line.split(None, 2)) for line in report.splitlines() if line.startswith("  ")]


def _stems(text: str) -> set[str]:
    return {_stem_one(word) for word in lesson_keywords(text.lower())}


def _reading(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, lessons: list, tasks: list
) -> ModuleType:
    """The bench, reading *lessons* and *tasks* in place of the bundled file."""
    path = tmp_path / "fixture.json"
    path.write_text(json.dumps({"lessons": lessons, "tasks": tasks}), encoding="utf-8")
    monkeypatch.setattr(_bench(), "_FIXTURE", path)
    return _bench()


def _report_on(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *lessons: tuple[str, str]) -> str:
    """The report on a store taught *lessons*, ``(rule, applies)`` each, with one task per lesson."""
    names = [f"lesson-{number}" for number in range(len(lessons))]
    taught = [
        {"id": name, "source": "user_explicit", "applies": applies, "rule": rule}
        for name, (rule, applies) in zip(names, lessons)
    ]
    tasks = [{"id": f"k-{name}", "needs": [name], **_WORDINGS} for name in names]
    return _reading(monkeypatch, tmp_path, taught, tasks).lesson_effect_report(0, seed=0)


def test_the_bundled_file_names_each_lesson_once_and_words_each_paraphrase_apart() -> None:
    fixture = json.loads(_bench()._FIXTURE.read_text(encoding="utf-8"))
    rules = {lesson["id"]: lesson["rule"] for lesson in fixture["lessons"]}
    assert len(rules) == len(fixture["lessons"]) == 12
    assert len({task["id"] for task in fixture["tasks"]}) == len(fixture["tasks"]) == 10
    for task in fixture["tasks"]:
        assert set(task["needs"]) <= set(rules), task["id"]
        needed = set().union(*(_stems(rules[name]) for name in task["needs"]))
        assert needed & _stems(task["request"]), task["id"]
        assert not needed & _stems(task["paraphrase"]), task["id"]


@pytest.mark.parametrize(
    ("fill", "counts", "moved"),
    [(0, (18, 0, 0), []), (200, (18, 0, 0), []), (1500, (16, 1, 1), _MOVED)],
)
def test_the_summary_rows_are_pinned(fill: int, counts: tuple[int, ...], moved: list) -> None:
    lines = _bench().lesson_effect_report(fill, seed=0).splitlines()
    edges = (lines[0], lines[1], lines[-2], lines[-1])
    assert edges == (_HEAD.format(fill), "", "", _SUMMARY.format(18, 20, *counts))
    rows = _rows("\n".join(lines))
    assert (len(lines), len(rows)) == (24, 20)
    assert [row for row in rows if row[2] != "at session start"] == moved + _RETIRED


def test_one_seed_prints_the_same_bytes_and_another_changes_only_the_filler(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bench = _bench()
    drawn: list[tuple[int, int]] = []
    draw, clock, stamps = bench._budget.synthetic_lessons, bench._store_clock_at, []
    write, wrote = bench._budget._write, []
    monkeypatch.setattr(bench._budget, "synthetic_lessons", lambda *a: drawn.append(a) or draw(*a))
    monkeypatch.setattr(bench._budget, "_write", lambda s, f: wrote.append(f) or write(s, f))
    monkeypatch.setattr(bench, "_store_clock_at", lambda at: stamps.append(at) or clock(at))
    first = bench.lesson_effect_report(200, seed=0)
    assert bench.lesson_effect_report(200, seed=0) == first
    other = bench.lesson_effect_report(200, seed=1)
    assert other != first and other == first.replace("seed 0", "seed 1")
    assert drawn == [(200, 0), (200, 0), (200, 1)] and wrote == [draw(*a) for a in drawn]
    newest = [bench._FIRST_RULE_WRITTEN_AT + timedelta(microseconds=200 + n) for n in range(12)]
    assert stamps == newest * 3


def test_the_labelled_lessons_are_newer_than_the_filler(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """With no word shared, age orders the rules: the inferred tier keeps the labelled rule."""
    fixture = json.loads(_bench()._FIXTURE.read_text(encoding="utf-8"))
    fixture["tasks"][2]["paraphrase"] = "Glorp vantic brimzo quendle."
    bench = _reading(monkeypatch, tmp_path, fixture["lessons"], fixture["tasks"])
    report = bench.lesson_effect_report(400, seed=0)
    assert ("k-testfile", "paraphrase", "at session start") in _rows(report)


def test_a_later_rule_that_carries_a_lessons_words_is_not_counted_as_that_lesson(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The later rule carries most of the first one's words, and the store retires the first."""
    carrier = "Keep every summary written for this user under 40 words, as Juniper asked."
    store_log = logging.getLogger("kiro_crew.vector_memory")
    with caplog.at_level(logging.WARNING, logger=store_log.name):
        report = _report_on(monkeypatch, tmp_path, (_SIGNOFF, "always"), (carrier, "always"))
        assert "Lesson supersede" not in caplog.text and store_log.level == logging.WARNING
    assert [row[2] for row in _rows(report)] == ["not stored"] * 2 + ["at session start"] * 2
    assert report.splitlines()[-1] == _SUMMARY.format(2, 4, 2, 0, 0)


@pytest.mark.parametrize("applies", ["always", "on_topic"])
def test_a_store_that_holds_only_the_needed_lesson_places_it(
    applies: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    report = _report_on(monkeypatch, tmp_path, (_SIGNOFF, applies))
    assert [row[2] for row in _rows(report)] == ["at session start"] * 2


def test_a_refused_write_closes_the_store_and_puts_the_log_level_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store_log = logging.getLogger("kiro_crew.vector_memory")
    level, close, closed = store_log.level, VectorMemoryStore.close, []
    monkeypatch.setattr(VectorMemoryStore, "close", lambda store: closed.append(close(store)))
    with pytest.raises(ValueError):
        _report_on(monkeypatch, tmp_path, (_SIGNOFF, "sometimes"))
    assert closed == [None] and store_log.level == level


def test_the_per_message_read_gets_the_block_and_the_caps(monkeypatch: pytest.MonkeyPatch) -> None:
    budget, asked = _bench()._budget, []
    store = SimpleNamespace(turn_lessons=lambda _message, **caps: asked.append(caps) or [])
    assert budget._turn_read(store, "a message", "a block") == []
    assert asked[0].pop("shown").__self__.startup_block == "a block" and asked.pop() == dict(
        max_rows=budget._admission._TURN_LESSONS_MAX,
        max_chars=budget._admission._TURN_LESSONS_CHARS,
        render_lesson=budget._markers._scrub_turn_lesson,
    )
    monkeypatch.setattr(budget, "_startup_block", lambda _store, message: f"block of {message}")
    monkeypatch.setattr(budget, "_turn_read", lambda _store, *given: asked.append(given) or [])
    assert _bench().lesson_effect_report(0, seed=0).endswith(" 18 left out")
    assert len(asked) == 18 and all(block == f"block of {message}" for message, block in asked)


def test_the_action_is_listed_and_prints_the_report(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        _parsed("--help")
    assert "lesson-effect" in capsys.readouterr().out
    assert bench_cmd(argparse.Namespace(bench_action=None)) == 2
    usage = capsys.readouterr().err
    assert usage.startswith("usage: kirocrew bench {list,") and ",lesson-effect,session-" in usage
    assert bench_cmd(argparse.Namespace(bench_action="lesson-effects")) == 2
    assert capsys.readouterr().err == "unknown bench action: lesson-effects\n"

    assert bench_cmd(_parsed("lesson-effect", "--fill", "5", "--seed", "3")) == 0
    assert capsys.readouterr().out == _bench().lesson_effect_report(5, seed=3) + "\n"
    assert bench_cmd(_parsed("lesson-effect")) == 0
    assert capsys.readouterr().out == _bench().lesson_effect_report(0, seed=0) + "\n"
    with pytest.raises(SystemExit) as refused:
        _parsed("lesson-effect", "--fill", "-1")
    assert refused.value.code == 2


def test_the_lesson_budget_action_and_its_per_message_line_are_untouched(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert not hasattr(_parsed("lesson-budget"), "fill")
    assert bench_cmd(_parsed("lesson-budget", "--size", "200")) == 0
    assert "per_message    5 of 5 (user-taught 0 of 0, inferred 5 of 5)" in capsys.readouterr().out
