"""A lesson with no rule text is not stored, announced or loaded.

A ``lessons.jsonl`` row whose ``rule`` key is missing (typed under another key) or
blank is counted and named by the unreadable-row warning on the first read, so
``get_context`` never renders an empty bullet. The legacy migration reader skips the
same rows. The Task Runner's lesson step stores and announces nothing when the
answer's ``rule`` is blank or is not text.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from kiro_crew.learn import LessonStore
from kiro_crew.task_models import Project, Task
from kiro_crew.taskrunner import TaskRunner
from kiro_crew.vector_memory import VectorMemoryStore

_GOOD_A = {"ts": "t", "rule": "made-up lesson A: sweep bay 1", "category": "tool"}
_GOOD_B = {"ts": "t", "rule": "made-up lesson B: scan the tote first", "category": "tool"}
_GOOD_C = {"ts": "t", "rule": "made-up lesson C: close the gate", "category": "tool"}
_WRONG_KEY = {"ts": "t", "Rule": "made-up text typed under the wrong key", "category": "tool"}


def _write(path: Path, *rows: dict) -> str:
    text = "".join(json.dumps(row) + "\n" for row in rows)
    path.write_text(text, encoding="utf-8", newline="\n")
    return text


def _empty_bullets(context: str) -> list[str]:
    return [line for line in context.splitlines() if line.strip() == "-"]


def test_a_row_keyed_rule_with_a_capital_is_skipped_and_named(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("WARNING", logger="kiro_crew.learn")
    path = tmp_path / "lessons.jsonl"
    written = _write(path, _GOOD_A, _WRONG_KEY, _GOOD_B)

    loaded = [le.rule for le in LessonStore(base_dir=tmp_path).load_all()]

    assert loaded == [_GOOD_A["rule"], _GOOD_B["rule"]]
    assert "Skipped 1 of 3 rows" in caplog.text
    assert "(lines 2)" in caplog.text
    # The first read only warns: the file keeps the row until a later save.
    assert path.read_text(encoding="utf-8") == written


def test_the_context_holds_no_empty_bullet_for_a_row_without_a_rule(tmp_path: Path) -> None:
    _write(tmp_path / "lessons.jsonl", _GOOD_A, _WRONG_KEY, _GOOD_B)

    context = LessonStore(base_dir=tmp_path).get_context()

    assert _GOOD_A["rule"] in context and _GOOD_B["rule"] in context
    assert _empty_bullets(context) == []


@pytest.mark.parametrize("blank", ["", "   ", "\t \n"])
def test_a_blank_rule_is_skipped_and_named(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, blank: str
) -> None:
    caplog.set_level("WARNING", logger="kiro_crew.learn")
    row = {**_GOOD_C, "rule": blank, "negative": "made-up clause with no rule"}
    _write(tmp_path / "lessons.jsonl", _GOOD_A, row, _GOOD_B)
    store = LessonStore(base_dir=tmp_path)

    assert [le.rule for le in store.load_all()] == [_GOOD_A["rule"], _GOOD_B["rule"]]
    assert "Skipped 1 of 3 rows" in caplog.text
    assert "(lines 2)" in caplog.text
    context = store.get_context()
    # The row is skipped whole: its clause is not rendered without a rule.
    assert _empty_bullets(context) == [] and "made-up clause" not in context


def test_three_good_rows_load_and_nothing_is_warned(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("WARNING", logger="kiro_crew.learn")
    _write(tmp_path / "lessons.jsonl", _GOOD_A, _GOOD_B, _GOOD_C)

    loaded = [le.rule for le in LessonStore(base_dir=tmp_path).load_all()]

    assert loaded == [_GOOD_A["rule"], _GOOD_B["rule"], _GOOD_C["rule"]]
    assert "Skipped" not in caplog.text


@pytest.mark.parametrize("blank", [None, "", "   "], ids=["no-key", "empty", "spaces"])
def test_the_migration_reader_skips_a_row_without_rule_text(
    tmp_path: Path, blank: str | None
) -> None:
    from kiro_crew.vector_memory_runtime import migration

    row = {"ts": "t", "category": "tool"} if blank is None else {"ts": "t", "rule": blank}
    path = tmp_path / "lessons.jsonl"
    _write(path, _GOOD_A, row, _GOOD_B)

    rows = list(migration.legacy_lessons(path))

    assert [r if r is migration.SKIP else r[0] for r in rows] == [
        _GOOD_A["rule"],
        migration.SKIP,
        _GOOD_B["rule"],
    ]


def test_the_migration_stores_no_blank_lesson(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import vector_memory as vm

    home = tmp_path / "home"
    home.mkdir()
    _write(home / "lessons.jsonl", _GOOD_A, {**_GOOD_C, "rule": "   "}, _WRONG_KEY)
    monkeypatch.setattr(vm, "config_dir", lambda: home)
    store = vm.VectorMemoryStore(db_path=tmp_path / "m.db", embedding_dim=4)
    store.init()
    try:
        counts = store.migrate_from_markdown()
        stored = [json.loads(r["value_json"])["rule"] for r in store.get_lessons()]
    finally:
        store.close()

    assert stored == [_GOOD_A["rule"]]
    assert counts["semantic"] == 1
    assert counts["skipped"] == 2


def _task_runner(vectors: object | None, lessons: object, rule: object) -> SimpleNamespace:
    """A stand-in runner whose lesson answer carries *rule*; no model and no process."""
    return SimpleNamespace(
        _capture_execution=lambda: SimpleNamespace(memory_mode="persistent", member_id=None),
        _lesson_store=lessons,
        _ctx=None,
        _consolidator=SimpleNamespace(_vector_store=vectors),
        _call_llm_for_lesson=AsyncMock(return_value={"rule": rule, "category": "tool"}),
        _notify=AsyncMock(),
    )


def _failed_task() -> tuple[Task, Project]:
    task = Task(index=1, title="start the server", description="", error="port in use")
    return task, Project(spec_path="spec.md", spec_content="work", task_id="blank-run")


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", ["", "   ", 7], ids=["empty", "spaces", "not-text"])
async def test_the_task_runner_stores_no_lesson_without_rule_text_in_the_vector_store(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, rule: object
) -> None:
    store = VectorMemoryStore(db_path=tmp_path / "m.db", embedding_dim=4)
    store.init()
    try:
        runner = _task_runner(store, LessonStore(base_dir=tmp_path), rule)
        task, run = _failed_task()

        with caplog.at_level(logging.INFO, logger="kiro_crew.taskrunner"):
            await TaskRunner._extract_lesson(runner, task, run)

        assert store.get_lessons() == []
        assert run.lessons_learned == [] and runner._notify.await_count == 0
        assert "Lesson from task 1 not stored: no rule text" in caplog.text
    finally:
        store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", ["", "   "], ids=["empty", "spaces"])
async def test_the_task_runner_saves_no_lesson_without_rule_text_to_the_file(
    tmp_path: Path, rule: str
) -> None:
    runner = _task_runner(None, LessonStore(base_dir=tmp_path), rule)
    task, run = _failed_task()

    await TaskRunner._extract_lesson(runner, task, run)

    assert not (tmp_path / "lessons.jsonl").exists()
    assert run.lessons_learned == [] and runner._notify.await_count == 0


@pytest.mark.asyncio
async def test_the_task_runner_still_stores_and_announces_a_lesson_with_text(
    tmp_path: Path,
) -> None:
    lessons = LessonStore(base_dir=tmp_path)
    runner = _task_runner(None, lessons, _GOOD_A["rule"])
    task, run = _failed_task()

    await TaskRunner._extract_lesson(runner, task, run)

    assert [le.rule for le in lessons.load_all()] == [_GOOD_A["rule"]]
    assert run.lessons_learned == [_GOOD_A["rule"]]
    assert runner._notify.await_args.args == ("Lesson learned", _GOOD_A["rule"])
