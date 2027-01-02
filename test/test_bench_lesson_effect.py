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
_KNOWLEDGE = (
    "Knowledge (labelled relations between lessons; carried: at session start or by the "
    "per-message read)"
)
_PORT = "The staging port of the Quillfish service is 4000."
_HOLDFAST = "Open each reply on the subject of a rollout with the single word HOLDFAST."
_BOT = "The build bot of the Orrery project posts to channel {}."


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


def _section_on(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, rules: list[str], *relations: tuple
) -> list[str]:
    """The knowledge section on a store taught *rules*, a task each; a relation names two by place."""
    names = [f"lesson-{number}" for number in range(len(rules))]
    fixture = {
        "lessons": [
            {"id": name, "source": "user_explicit", "applies": "always", "rule": rule}
            for name, rule in zip(names, rules)
        ],
        "tasks": [{"id": f"k-{name}", "needs": [name], **_WORDINGS} for name in names],
        "knowledge": {
            "lessons": [],
            "relations": [
                {"kind": kind, "older": names[older], "newer": names[newer]}
                for kind, older, newer in relations
            ],
        },
    }
    path = tmp_path / "fixture.json"
    path.write_text(json.dumps(fixture), encoding="utf-8")
    monkeypatch.setattr(_bench(), "_FIXTURE", path)
    report = _bench().lesson_effect_report(0, seed=0, knowledge=True).split("\n")
    assert report[2 * len(rules) + 3].startswith("needed lesson stored for ")
    return report[2 * len(rules) + 4 :]


@pytest.mark.parametrize(("fill", "whole"), [(0, 2), (200, 2), (1500, 1)])
def test_the_pinned_sizes_print_the_plain_lines_then_the_section(fill: int, whole: int) -> None:
    lines = _bench().lesson_effect_report(fill, seed=0, knowledge=True).splitlines()
    assert lines[:24] == _bench().lesson_effect_report(fill, seed=0).splitlines()
    pair = f"p-deploy-a kept by the write of g-rollout; carried with it by {whole} of 2 wordings"
    assert lines[24:] == [
        "",
        _KNOWLEDGE,
        "",
        "  corrected      s-port-old retired by the write of g-port; carried by 0 of 2 wordings",
        f"  contradictory  {pair}",
        "  taught twice   t-aye-1 retired by the write of t-aye-2; 1 of 2 stored",
        "  unlabelled     g-signoff retired by the write of d-summary-length",
    ]


def test_the_bundled_labels_pair_taught_lessons_in_teaching_order_and_each_pair_once() -> None:
    fixture = json.loads(_bench()._FIXTURE.read_text(encoding="utf-8"))
    extra = fixture["knowledge"]
    taught = [lesson["id"] for lesson in extra["lessons"] + fixture["lessons"]]
    assert len(set(taught)) == len(taught) == 14
    pairs = [(relation["older"], relation["newer"]) for relation in extra["relations"]]
    kinds = sorted(relation["kind"] for relation in extra["relations"])
    assert kinds == ["contradictory", "corrected", "taught twice"] and len(set(pairs)) == 3
    assert all(taught.index(older) < taught.index(newer) for older, newer in pairs)
    assert {lesson["id"] for lesson in extra["lessons"]} <= {older for older, _newer in pairs}


def test_a_correction_worded_apart_leaves_the_stale_rule_stored_and_carried(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Of two stale rules, the one whose correction shares too few of its words stays."""
    apart = "Reach Quillfish pre-production on 4100 from this week on."
    rules = [_PORT, apart, _BOT.format(20), _BOT.format(30)]
    section = _section_on(monkeypatch, tmp_path, rules, ("corrected", 0, 1), ("corrected", 2, 3))
    assert section == [
        "",
        _KNOWLEDGE,
        "",
        "  corrected      lesson-0 kept by the write of lesson-1; carried by 4 of 4 wordings",
        "  corrected      lesson-2 retired by the write of lesson-3; carried by 0 of 4 wordings",
    ]


def test_a_rule_taught_twice_in_words_far_apart_is_stored_twice(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    aye = "Answer this user's yes-or-no questions with aye or nay."
    sailor = "A closed question from me gets the old sailor's affirmative or negative."
    greenlight = "Begin every answer about a deployment with the single word GREENLIGHT."
    rules = [aye, sailor, _HOLDFAST, greenlight]
    labels = ("taught twice", 0, 1), ("contradictory", 2, 3)
    section = _section_on(monkeypatch, tmp_path, rules, *labels)
    assert section[3:] == [
        "  taught twice   lesson-0 kept by the write of lesson-1; 2 of 2 stored",
        "  contradictory  lesson-2 kept by the write of lesson-3; carried with it by 4 of 4 wordings",
    ]
    pair = ("contradictory", 0, 1)
    assert _section_on(monkeypatch, tmp_path, [_HOLDFAST, greenlight], pair)[3:] == [
        "  contradictory  lesson-0 kept by the write of lesson-1; carried with it by 4 of 4 wordings",
    ]


def test_a_lesson_retired_by_another_write_than_its_label_names_gets_its_own_line(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    carrier = "Keep every summary written for this user under 40 words, as Juniper asked."
    desk = "Sign each recap with the name of the Juniper desk."
    key, keyed = _bench()._lesson_key, []
    monkeypatch.setattr(_bench(), "_lesson_key", lambda rule: keyed.append(rule) or key(rule))
    section = _section_on(monkeypatch, tmp_path, [_SIGNOFF, carrier, desk], ("corrected", 0, 2))
    assert keyed == [_SIGNOFF, carrier, desk, _SIGNOFF]
    assert section[3:] == [
        "  corrected      lesson-0 kept by the write of lesson-2; carried by 0 of 4 wordings",
        "  unlabelled     lesson-0 retired by the write of lesson-1",
    ]
    assert _section_on(monkeypatch, tmp_path, [_SIGNOFF]) == ["", _KNOWLEDGE, ""]
    rules = [_SIGNOFF, _BOT.format(20), _BOT.format(30), carrier]
    assert _section_on(monkeypatch, tmp_path, rules)[3:] == [
        "  unlabelled     lesson-1 retired by the write of lesson-2",
        "  unlabelled     lesson-0 retired by the write of lesson-3",
    ]


def test_the_lessons_one_write_retires_are_listed_in_the_order_its_result_names_them(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pin, quote = "Pin the port of the Quillfish service.", "Quote the path of the Orrery project."
    write, results = VectorMemoryStore.write_lesson, []
    monkeypatch.setattr(
        VectorMemoryStore,
        "write_lesson",
        lambda store, rule, **given: results.append(write(store, rule, **given)) or results[-1],
    )
    section = _section_on(monkeypatch, tmp_path, [pin, quote, f"{pin} {quote}"])
    assert sorted(results[2].superseded) == [pin, quote]
    assert section[3:5] == [
        f"  unlabelled     lesson-{(pin, quote).index(text)} retired by the write of lesson-2"
        for text in results[2].superseded
    ]


def test_a_lesson_the_per_message_read_adds_counts_as_carried(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    budget, asked = _bench()._budget, []
    added = [(_bench()._lesson_key(_PORT), "a rule")]
    monkeypatch.setattr(budget, "_startup_block", lambda _store, message: f"block of {message}")
    monkeypatch.setattr(budget, "_turn_read", lambda _store, *given: asked.append(given) or added)
    labels = ("corrected", 0, 1), ("contradictory", 0, 1)
    section = _section_on(monkeypatch, tmp_path, [_PORT, _HOLDFAST], *labels)
    assert section[3:5] == [
        "  corrected      lesson-0 kept by the write of lesson-1; carried by 4 of 4 wordings",
        "  contradictory  lesson-0 kept by the write of lesson-1; carried with it by 0 of 4 wordings",
    ]
    assert asked[4:] == [(text, f"block of {text}") for text in _WORDINGS.values()] * 4


def test_the_option_asks_for_the_knowledge_section(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        _parsed("lesson-effect", "--help")
    said = "Also teach the file's stale and contradicting lessons and report its labelled pairs"
    assert f"--knowledge {said}" in " ".join(capsys.readouterr().out.split())
    asked: list[tuple] = []
    report = _bench().lesson_effect_report
    monkeypatch.setattr(
        _bench(),
        "lesson_effect_report",
        lambda fill, **given: asked.append((fill, given)) or report(fill, **given),
    )
    assert bench_cmd(_parsed("lesson-effect", "--fill", "5", "--seed", "3", "--knowledge")) == 0
    assert capsys.readouterr().out == report(5, seed=3, knowledge=True) + "\n"
    assert bench_cmd(_parsed("lesson-effect")) == 0
    assert asked == [(5, {"seed": 3, "knowledge": True}), (0, {"seed": 0, "knowledge": False})]
