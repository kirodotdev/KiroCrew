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

On request (``knowledge``) the lessons of the file's ``knowledge`` entry are taught before the
others, a stale rule whose correction the file holds and an inferred rule that contradicts a
user-taught one, and a section follows the summary line. The entry labels relations, each
between an ``older`` and a ``newer`` lesson. A relation's line says whether the newer lesson's
write retired the older one, read from that write's own ``LessonWriteResult.superseded``, and
counts the wordings of the tasks that need either lesson that carry the older one
(``corrected``) or both (``contradictory``), or the lessons of the two that are stored
(``taught twice``). A wording carries a lesson that its session-start block holds or its
per-message read adds. A lesson that a write retired gets a line of its own when no label pairs
it with that write's lesson.
"""

from __future__ import annotations

import json
import logging
import tempfile
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from datetime import timedelta
from pathlib import Path

from kiro_crew import injection_receipts
from kiro_crew.eval.bench import lesson_budget as _budget
from kiro_crew.eval.bench.lesson_recall import _FIRST_RULE_WRITTEN_AT, _store_clock_at
from kiro_crew.vector_memory import LessonWriteResult, VectorMemoryStore, _lesson_key
from kiro_crew.vector_memory import logger as _store_log

_FIXTURE = Path(__file__).resolve().parent / "data" / "lesson_effect_v1.json"
_NOT_STORED = "not stored"
_AT_START = "at session start"
_PER_MESSAGE = "per-message read"
_LEFT_OUT = "left out"
#: The receipt kinds of the two lesson tiers a session-start block renders.
_TIERS = (injection_receipts.LESSONS, injection_receipts.FINDINGS)
_WORDINGS = ("request", "paraphrase")
_KNOWLEDGE = (
    "Knowledge (labelled relations between lessons; carried: at session start or by the "
    "per-message read)"
)
#: What a relation's line says after its two lessons, by the relation's kind.
_TAILS = {
    "corrected": "carried by {older} of {asked} wordings",
    "contradictory": "carried with it by {whole} of {asked} wordings",
    "taught twice": "{rows} of {pair} stored",
}


def _at_start(store: VectorMemoryStore, message: str) -> tuple[set[str], str]:
    """The lesson keys the session-start block built for *message* carries, and that block."""
    with injection_receipts.collect() as receipt:
        block = _budget._startup_block(store, message)
    return {key for tier in _TIERS for key in receipt.get(tier, {"ids": ()})["ids"]}, block


def _outcome(store: VectorMemoryStore, needed: set[str], message: str) -> str:
    """What *message* gets as a session's first message, for the live lesson keys *needed*."""
    if not needed:
        return _NOT_STORED
    start, block = _at_start(store, message)
    if needed & start:
        return _AT_START
    if needed & {key for key, _text in _budget._turn_read(store, message, block)}:
        return _PER_MESSAGE
    return _LEFT_OUT


def _carried(store: VectorMemoryStore, message: str) -> set[str]:
    """The lesson keys *message* gets as a session's first message, by either path."""
    start, block = _at_start(store, message)
    return start | {key for key, _text in _budget._turn_read(store, message, block)}


def _knowledge(
    store: VectorMemoryStore,
    fixture: dict,
    key_of: dict[str, str],
    live: set[str],
    superseded: dict[str, tuple[str, ...]],
) -> list[str]:
    """The knowledge section: a line for each labelled relation and each unlabelled retirement."""
    relations = fixture["knowledge"]["relations"]
    id_of = {key: name for name, key in key_of.items()}
    retired = {
        id_of[_lesson_key(text)]: writer for writer, texts in superseded.items() for text in texts
    }
    lines = ["", _KNOWLEDGE, ""]
    for relation in relations:
        kind, older, newer = relation["kind"], relation["older"], relation["newer"]
        pair = {key_of[older], key_of[newer]}
        held = [
            _carried(store, task[wording])
            for task in fixture["tasks"]
            if {older, newer} & set(task["needs"])
            for wording in _WORDINGS
        ]
        found = {
            "older": sum(key_of[older] in keys for keys in held),
            "whole": sum(pair <= keys for keys in held),
            "asked": len(held),
            "rows": len(pair & live),
            "pair": len(pair),
        }
        verb = "retired" if retired.get(older) == newer else "kept"
        tail = _TAILS[kind].format(**found)
        lines.append(f"  {kind:<14} {older} {verb} by the write of {newer}; {tail}")
    labelled = {(relation["older"], relation["newer"]) for relation in relations}
    stray = [pair for pair in retired.items() if pair not in labelled]
    lines += [f"  {'unlabelled':<14} {old} retired by the write of {new}" for old, new in stray]
    return lines


def write_in_order(
    write: Callable[..., LessonWriteResult], lessons: Iterable[Mapping[str, str]], first: int = 0
) -> dict[str, LessonWriteResult]:
    """Hand each of *lessons* to *write*, a store's ``write_lesson``; return the results by id.

    Each write is stamped one microsecond after the last, the first one *first* microseconds
    after ``_FIRST_RULE_WRITTEN_AT`` (``_store_clock_at``), so the rows' order never depends
    on the clock. A lesson's ``source`` and ``applies`` are passed when it names them.
    """
    written: dict[str, LessonWriteResult] = {}
    for index, lesson in enumerate(lessons, start=first):
        named = {key: lesson[key] for key in ("source", "applies") if key in lesson}
        with _store_clock_at(_FIRST_RULE_WRITTEN_AT + timedelta(microseconds=index)):
            written[lesson["id"]] = write(lesson["rule"], **named)
    return written


def lesson_effect_report(fill: int, *, seed: int, knowledge: bool = False) -> str:
    """Teach a throwaway store *fill* filler lessons, then the labelled ones, and report each task.

    With *knowledge* the lessons of the file's ``knowledge`` entry are taught before the others
    and the knowledge section follows the summary line.
    """
    fixture = json.loads(_FIXTURE.read_text(encoding="utf-8"))
    taught = (fixture["knowledge"]["lessons"] if knowledge else []) + fixture["lessons"]
    key_of = {lesson["id"]: _lesson_key(lesson["rule"]) for lesson in taught}
    lines = [
        f"Lesson effect bench (labelled lessons after {fill} filler lessons, seed {seed}; "
        "keyword-only)",
        "",
    ]
    count: Counter[str] = Counter()
    superseded: dict[str, tuple[str, ...]] = {}
    section: list[str] = []
    with tempfile.TemporaryDirectory(prefix="lesson_effect_") as tmp, _budget._reads_in_process():
        store = VectorMemoryStore(db_path=Path(tmp) / "memory.db")
        try:
            store.init()
            _budget._write(store, _budget.synthetic_lessons(fill, seed))
            level = _store_log.level
            # A made-up lesson retired here is the bench's subject, not a warning for the log.
            _store_log.setLevel(logging.ERROR)
            try:
                for name, result in write_in_order(store.write_lesson, taught, fill).items():
                    superseded[name] = result.superseded
            finally:
                _store_log.setLevel(level)
            live = {row["key"] for row in store.get_lessons()}
            for task in fixture["tasks"]:
                needed = {key_of[name] for name in task["needs"]} & live
                for wording in _WORDINGS:
                    outcome = _outcome(store, needed, task[wording])
                    count[outcome] += 1
                    lines.append(f"  {task['id']:<11} {wording:<11} {outcome}")
            if knowledge:
                section = _knowledge(store, fixture, key_of, live, superseded)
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
    return "\n".join(lines + section)
