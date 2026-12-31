"""Deterministic benchmark of whether the lesson a request needs reaches its prompt.

``bench lesson-budget`` counts what the session-start block carries on a store that keeps every
lesson as written. This harness measures the steps around that count: a later write can retire
a lesson, and a request can fail to bring a stored one in. A throwaway ``VectorMemoryStore`` is
taught *fill* filler lessons (``lesson_budget.synthetic_lessons``) and then, in file order
through ``write_lesson``, the made-up lessons of ``data/lesson_effect_v1.json``: the rules its
tasks need, one of them taught twice in other words, and last a rule on the subject of a needed
one, which retires it. The labelled lessons are therefore the store's newest rows. The
filler is mostly made-up words: it presses on the budget and seldom outranks a labelled lesson,
so a store of ordinary sentences is a harder case. Each task names the lessons it needs and has
a ``request`` that shares a keyword with its lesson and a ``paraphrase`` that shares none.

Each wording is taken as the first message of a session and gets one outcome:

* ``not stored``: no live row holds a lesson the task needs;
* ``at session start``: the session-start block built for the message carries one;
* ``per-message read``: that block carries none, and the per-message read
  (``memory.inject_lessons_per_turn``, off by default) adds one;
* ``left out``: a needed lesson is stored and neither path carries it.

A lesson is its store key: placement is read from the ids the session-start render records
(``injection_receipts.collect``) and the keys the per-message read returns, never from text. A
task that names two lessons needs either one. No embedder is set, so ranking is keyword-only.
"""

from __future__ import annotations

import json
import logging
import tempfile
from collections import Counter
from datetime import timedelta
from pathlib import Path

from kiro_crew import injection_receipts
from kiro_crew.eval.bench import lesson_budget as _budget
from kiro_crew.eval.bench.lesson_recall import _FIRST_RULE_WRITTEN_AT, _store_clock_at
from kiro_crew.vector_memory import VectorMemoryStore, _lesson_key
from kiro_crew.vector_memory import logger as _store_log

_FIXTURE = Path(__file__).resolve().parent / "data" / "lesson_effect_v1.json"
_NOT_STORED = "not stored"
_AT_START = "at session start"
_PER_MESSAGE = "per-message read"
_LEFT_OUT = "left out"
#: The receipt kinds of the two lesson tiers a session-start block renders.
_TIERS = (injection_receipts.LESSONS, injection_receipts.FINDINGS)


def _outcome(store: VectorMemoryStore, needed: set[str], message: str) -> str:
    """What *message* gets as a session's first message, for the live lesson keys *needed*."""
    if not needed:
        return _NOT_STORED
    with injection_receipts.collect() as receipt:
        block = _budget._startup_block(store, message)
    if needed & {key for tier in _TIERS for key in receipt.get(tier, {"ids": ()})["ids"]}:
        return _AT_START
    if needed & {key for key, _text in _budget._turn_read(store, message, block)}:
        return _PER_MESSAGE
    return _LEFT_OUT


def lesson_effect_report(fill: int, *, seed: int) -> str:
    """Teach a throwaway store *fill* filler lessons, then the labelled ones, and report each task."""
    fixture = json.loads(_FIXTURE.read_text(encoding="utf-8"))
    key_of = {lesson["id"]: _lesson_key(lesson["rule"]) for lesson in fixture["lessons"]}
    lines = [
        f"Lesson effect bench (labelled lessons after {fill} filler lessons, seed {seed}; "
        "keyword-only)",
        "",
    ]
    count: Counter[str] = Counter()
    with tempfile.TemporaryDirectory(prefix="lesson_effect_") as tmp, _budget._reads_in_process():
        store = VectorMemoryStore(db_path=Path(tmp) / "memory.db")
        try:
            store.init()
            _budget._write(store, _budget.synthetic_lessons(fill, seed))
            level = _store_log.level
            # A made-up lesson retired here is the bench's subject, not a warning for the log.
            _store_log.setLevel(logging.ERROR)
            try:
                for index, lesson in enumerate(fixture["lessons"], start=fill):
                    with _store_clock_at(_FIRST_RULE_WRITTEN_AT + timedelta(microseconds=index)):
                        store.write_lesson(
                            lesson["rule"], source=lesson["source"], applies=lesson["applies"]
                        )
            finally:
                _store_log.setLevel(level)
            live = {row["key"] for row in store.get_lessons()}
            for task in fixture["tasks"]:
                needed = {key_of[name] for name in task["needs"]} & live
                for wording in ("request", "paraphrase"):
                    outcome = _outcome(store, needed, task[wording])
                    count[outcome] += 1
                    lines.append(f"  {task['id']:<11} {wording:<11} {outcome}")
        finally:
            # Closed before the folder is removed: an open SQLite handle makes that fail on Windows.
            store.close()
    wordings = sum(count.values())
    lines += [
        "",
        f"needed lesson stored for {wordings - count[_NOT_STORED]} of {wordings} wordings: "
        f"{count[_AT_START]} at session start, {count[_PER_MESSAGE]} by the per-message read "
        f"(memory.inject_lessons_per_turn), {count[_LEFT_OUT]} left out",
    ]
    return "\n".join(lines)
