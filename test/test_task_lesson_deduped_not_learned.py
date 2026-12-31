"""A Task Runner lesson the store declined is not reported as learned.

``_extract_lesson`` distills a lesson from a task that failed after several attempts
and writes it with ``write_lesson``. A ``deduped`` outcome means nothing was written:
a stored lesson already covers the rule, or outranks it, and the submitted text is
not in the store. The run does not list that text under "Lessons Learned", and the
person gets no "Lesson learned" notice naming it. A refused write keeps its own
line (``test_taskrunner_coverage.py::test_a_refused_lesson_is_logged_with_its_reason``).
"""

from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.task_models import Project, Task
from kiro_crew.taskrunner import TaskRunner
from kiro_crew.vector_memory import LessonWriteOutcome, VectorMemoryStore

STORED = "Always pin the test port with --port and wait for the server to listen"
EXTRACTED = "pin the test port with --port"  # contained in STORED: the store dedupes it


def _global_runner(store: VectorMemoryStore, rule: str) -> SimpleNamespace:
    return SimpleNamespace(
        _capture_execution=lambda: SimpleNamespace(memory_mode="persistent", member_id=None),
        # The JSONL store the runner also holds; the vector store above it wins.
        _lesson_store=MagicMock(),
        _ctx=None,
        _consolidator=SimpleNamespace(_vector_store=store),
        _call_llm_for_lesson=AsyncMock(return_value={"rule": rule, "category": "tool"}),
        _notify=AsyncMock(),
    )


def _private_runner(store: VectorMemoryStore, rule: str) -> SimpleNamespace:
    execution = SimpleNamespace(
        memory_mode="persistent",
        member_id="alice",
        store=SimpleNamespace(legacy_name="member-alice"),
    )
    global_store = MagicMock()
    return SimpleNamespace(
        _capture_execution=lambda: execution,
        _lesson_store=MagicMock(),
        _ctx=SimpleNamespace(ensure_store=AsyncMock(return_value=store)),
        _bind_run_execution=AsyncMock(),
        _consolidator=SimpleNamespace(_vector_store=global_store),
        _call_llm_for_lesson=AsyncMock(return_value={"rule": rule, "category": "tool"}),
        _notify=AsyncMock(),
    )


def _run() -> Project:
    return Project(spec_path="spec.md", spec_content="work", task_id="dedup-run")


def _store(tmp_path) -> VectorMemoryStore:
    store = VectorMemoryStore(db_path=tmp_path / "m.db", embedding_dim=4)
    store.init()
    assert store.write_lesson(STORED, "tool").outcome is LessonWriteOutcome.INSERTED
    # What the store answers for the extracted rule: a stored lesson covers it.
    probe = store.write_lesson(EXTRACTED, "tool", None, "task_runner")
    assert probe.outcome is LessonWriteOutcome.DEDUPED
    return store


def _runner_lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "kiro_crew.taskrunner"]


@pytest.mark.asyncio
@pytest.mark.parametrize("branch", ["global", "private"])
async def test_a_deduped_task_lesson_is_not_listed_or_announced(tmp_path, caplog, branch) -> None:
    store = _store(tmp_path)
    try:
        make = _global_runner if branch == "global" else _private_runner
        runner, run = make(store, EXTRACTED), _run()
        task = Task(index=1, title="start the server", description="", error="port in use")

        with caplog.at_level(logging.INFO, logger="kiro_crew.taskrunner"):
            await TaskRunner._extract_lesson(runner, task, run)

        rules = [row["value_json"] for row in store.get_lessons()]
        assert len(rules) == 1 and STORED in rules[0], "the store must be unchanged"
        assert run.lessons_learned == [], "a declined lesson is listed as learned"
        assert runner._notify.await_count == 0, "a declined lesson is announced as learned"
        lines = _runner_lines(caplog)
        assert any(line.startswith("Lesson from task 1 not stored: ") for line in lines)
        assert not any(EXTRACTED in line for line in lines), "the rule text reaches the log"
        if branch == "private":
            runner._consolidator._vector_store.write_lesson.assert_not_called()
    finally:
        store.close()


@pytest.mark.asyncio
async def test_an_inserted_task_lesson_is_still_listed_and_announced(tmp_path) -> None:
    store = VectorMemoryStore(db_path=tmp_path / "m.db", embedding_dim=4)
    store.init()
    try:
        rule = "Quote every shell argument you interpolate"
        runner, run = _global_runner(store, rule), _run()
        task = Task(index=1, title="build", description="", error="word splitting")

        await TaskRunner._extract_lesson(runner, task, run)

        assert run.lessons_learned == [rule]
        assert runner._notify.await_count == 1
        assert runner._notify.await_args.args == ("Lesson learned", rule)
    finally:
        store.close()
