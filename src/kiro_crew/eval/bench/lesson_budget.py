"""Deterministic benchmark of what the session-start lesson budget leaves out.

``bench lesson-recall`` scores how lessons are ranked. This harness measures the
budget around that ranking: on a seeded synthetic store it counts the standing
rules and the findings the session-start block carries, the characters that
block holds, and, for questions that each name one standing rule the block left
out, which recovery path brings that rule back.

The store is a throwaway ``VectorMemoryStore`` filled through ``write_lesson``,
each row dated by ``lesson_recall._store_clock_at``. No embedder is set, so every
row is stored without a vector, ranking is keyword-only, the topic index groups
rules by category and is read outside any recall pool child, and a seed gives the same numbers.
The production functions it drives:

* the session-start block: ``VectorMemoryStore.get_lessons_context`` with
  ``background=True`` and the caps ``context_assembly.budget`` resolves (``lessons``,
  ``lessons_startup``, ``lesson_experience``; ``protected_context`` as the hard cap),
  under the shipped defaults of ``memory.rule_authority_order``,
  ``memory.lesson_fold`` and ``memory.relevance_rule``, with an empty first message;
* the first message: the same call with the question as ``query_text``;
* the per-message read (``memory.inject_lessons_per_turn`` on):
  ``VectorMemoryStore.turn_lessons`` with ``store_admission``'s row and character
  bounds, its turn-lesson scrub, and a ``_ShownLessons`` record holding the
  session-start block;
* the topic index (``memory.lesson_topic_index`` set to ``enforce``): the
  session-start call again; a rule counts when a topic the index names holds it,
  read from what ``memory_lesson_topic_index.render`` returns;
* the recall call: ``VectorMemoryStore.recall`` with the ``memory_recall`` cap of
  3,000 characters.

A rule counts as present in a text when its unique tag word is. Findings are
the ``on_topic`` tier; a user-taught rule has ``source`` ``user_explicit`` and an
inferred one ``consolidation``.
"""

from __future__ import annotations

import random
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Iterator

from kiro_crew import memory_lesson_topic_index as _topic_index
from kiro_crew import recall_pool as _recall_pool
from kiro_crew.config.fields import field_default
from kiro_crew.config.memory_sections import MemoryConfig
from kiro_crew.context_assembly import budget as _budgets
from kiro_crew.context_assembly import markers as _markers
from kiro_crew.context_assembly import store_admission as _admission
from kiro_crew.eval.bench.lesson_recall import (
    _FIRST_RULE_WRITTEN_AT,
    _store_clock_at,
    _stored_rule_text,
)
from kiro_crew.vector_memory import LessonWriteOutcome, VectorMemoryStore

DEFAULT_SIZES: tuple[int, ...] = (200, 2000)
DEFAULT_QUESTIONS = 20
#: The ``memory_recall`` tool's default cap.
RECALL_CAP = 3000
#: The window the caps are resolved for; only ``protected_context`` reads it.
_WINDOW_TOKENS = 200_000
#: Share of lessons that are standing rules, and of those the share user-taught.
_STANDING_SHARE, _USER_TAUGHT_SHARE = 0.5, 0.6
_FILLER_WORDS = 20
PATHS: tuple[str, ...] = ("first_message", "per_message", "topic_index", "recall")

_SYLLABLES = (
    "zor vek plin tash mur quet bral dov fen grix hal isk jorn kel lum nar osk pryd "
    "rask sul trev ulm vaud wex yarn brim clov drax elth gorv"
).split()
_TOPICS = tuple(
    "branch rebase worktree,fixture snapshot harness,migration schema index,pipeline runner "
    "artifact,endpoint payload header,timezone calendar cutoff,token vault rotation".split(",")
)
_VERBS = ("Check", "Pin", "Back up", "Quote", "Rebuild", "Record", "Validate", "Test")
_EVENTS = ("a push", "a deploy", "a release", "a merge", "a rollback", "a rerun")


@dataclass(frozen=True)
class _Lesson:
    tag: str
    rule: str
    negative: str | None
    category: str
    standing: bool
    user_taught: bool
    question: str


def _word(rng: random.Random) -> str:
    return "".join(rng.choice(_SYLLABLES) for _ in range(4))


def synthetic_lessons(size: int, seed: int) -> list[_Lesson]:
    """*size* made-up lessons. Twenty filler words keep any two far under ``write_lesson``'s
    50% overlap; a tag opens with ``x``, which no syllable does, so it is never a filler word."""
    rng = random.Random(seed)
    tags: set[str] = set()
    out: list[_Lesson] = []
    while len(out) < size:
        tag = "x" + _word(rng)
        if tag in tags:
            continue
        tags.add(tag)
        words = [_word(rng) for _ in range(_FILLER_WORDS)]
        topic_index = rng.randrange(len(_TOPICS))
        event = rng.choice(_EVENTS)
        standing = rng.random() < _STANDING_SHARE
        rule = (
            f"{rng.choice(_VERBS)} the {tag} {_TOPICS[topic_index]} step before {event}, "
            f"then {' '.join(words)}."
        )
        negative = f"skip the {tag} check because {words[0]} passed" if rng.random() < 0.7 else None
        out.append(
            _Lesson(
                tag=tag,
                rule=rule,
                negative=negative,
                category=f"topic{topic_index}",
                standing=standing,
                user_taught=standing and rng.random() < _USER_TAUGHT_SHARE,
                question=f"Before {event}, what about {tag} with {words[0]} and {words[1]}?",
            )
        )
    return out


@dataclass
class LessonBudgetReport:
    size: int
    seed: int
    rules_user: tuple[int, int] = (0, 0)
    rules_inferred: tuple[int, int] = (0, 0)
    findings: tuple[int, int] = (0, 0)
    startup_chars: int = 0
    questions: int = 0
    reached: dict[str, int] = field(default_factory=lambda: dict.fromkeys(PATHS, 0))


def _present(lesson: _Lesson, text: str) -> bool:
    return f" {lesson.tag} " in text


def _shown_and_total(lessons: list[_Lesson], text: str) -> tuple[int, int]:
    return sum(_present(les, text) for les in lessons), len(lessons)


@contextmanager
def _reads_in_process() -> Iterator[None]:
    """Keep every read of the temporary store in this process.

    A recall pool child would open the store's database and keep it open: the
    ``render`` observed below would not be the one that ran, and the temporary
    folder could not be removed while the child holds the file.
    """
    offload = _recall_pool.offload
    _recall_pool.offload = lambda *_args, **_kwargs: None
    try:
        yield
    finally:
        _recall_pool.offload = offload


@contextmanager
def _topic_keys_named() -> Iterator[set[str]]:
    """Collect the topic keys ``render`` names."""
    named: set[str] = set()
    original = _topic_index.render

    def _render(*args, **kwargs):
        index, shown = original(*args, **kwargs)
        for topic in shown:
            named.update(topic.keys)
        return index, shown

    _topic_index.render = _render
    try:
        yield named
    finally:
        _topic_index.render = original


def _startup_block(store: VectorMemoryStore, query_text: str, topic_index: str = "off") -> str:
    caps = _budgets._resolve_caps_cached(_WINDOW_TOKENS)
    return store.get_lessons_context(
        query_text=query_text,
        cap=caps.lessons,
        background=True,
        hard_cap=caps.protected_context,
        directive_budget=caps.lessons_startup,
        experience_budget=caps.lesson_experience,
        authority_order=field_default(MemoryConfig, "rule_authority_order"),
        lesson_fold=field_default(MemoryConfig, "lesson_fold"),
        relevance_rule=field_default(MemoryConfig, "relevance_rule"),
        lesson_topic_index=topic_index,
    )


def _write(store: VectorMemoryStore, lessons: list[_Lesson]) -> dict[str, _Lesson]:
    """Write every lesson; return ``{stored key: lesson}``, refusing a merged write."""
    for index, les in enumerate(lessons):
        with _store_clock_at(_FIRST_RULE_WRITTEN_AT + timedelta(microseconds=index)):
            result = store.write_lesson(
                les.rule,
                category=les.category,
                negative=les.negative,
                source="user_explicit" if les.user_taught else "consolidation",
                applies="always" if les.standing else "on_topic",
            )
        if result.outcome is not LessonWriteOutcome.INSERTED or result.superseded:
            raise RuntimeError(f"synthetic lesson {index} was not stored as written")
    by_rule = {les.rule: les for les in lessons}
    return {row["key"]: by_rule[_stored_rule_text(row)] for row in store.get_lessons()}


def run_lesson_budget(
    size: int, *, seed: int = 0, questions: int = DEFAULT_QUESTIONS
) -> LessonBudgetReport:
    """Build a *size*-lesson store from *seed* and measure the budget on it."""
    lessons = synthetic_lessons(size, seed)
    report = LessonBudgetReport(size=size, seed=seed)
    with tempfile.TemporaryDirectory(prefix="lesson_budget_") as tmp, _reads_in_process():
        store = VectorMemoryStore(db_path=Path(tmp) / "memory.db")
        try:
            store.init()
            by_key = _write(store, lessons)
            base = _startup_block(store, "")
            report.startup_chars = len(base)
            user = [les for les in lessons if les.user_taught]
            inferred = [les for les in lessons if les.standing and not les.user_taught]
            report.rules_user = _shown_and_total(user, base)
            report.rules_inferred = _shown_and_total(inferred, base)
            report.findings = _shown_and_total([les for les in lessons if not les.standing], base)
            with _topic_keys_named() as named:
                _startup_block(store, "", topic_index="enforce")
            indexed = {by_key[key].tag for key in named if key in by_key}
            left_out = [les for les in lessons if les.standing and not _present(les, base)]
            sample = random.Random(seed).sample(left_out, min(questions, len(left_out)))
            report.questions = len(sample)
            for les in sample:
                turn = store.turn_lessons(
                    les.question,
                    shown=_admission._ShownLessons(base).shown,
                    max_rows=_admission._TURN_LESSONS_MAX,
                    max_chars=_admission._TURN_LESSONS_CHARS,
                    render_lesson=_markers._scrub_turn_lesson,
                )
                recalled = store.recall(les.question, cap=RECALL_CAP)
                hits = {
                    "first_message": _present(les, _startup_block(store, les.question)),
                    "per_message": any(_present(les, f" {text} ") for _key, text in turn),
                    "topic_index": les.tag in indexed,
                    "recall": _present(les, recalled.get("lessons_context") or ""),
                }
                for path, hit in hits.items():
                    report.reached[path] += int(hit)
        finally:
            store.close()
    return report


def format_lesson_budget_report(reports: list[LessonBudgetReport]) -> str:
    lines = ["Lesson budget bench (synthetic store, keyword-only)", ""]
    for r in reports:
        lines.append(f"STORE {r.size} lessons (seed {r.seed}):")
        counts = (
            ("standing rules, user-taught", r.rules_user),
            ("standing rules, inferred", r.rules_inferred),
            ("findings", r.findings),
        )
        lines.extend(f"  {label:<28} {shown} of {total}" for label, (shown, total) in counts)
        lines.append(f"  session-start chars          {r.startup_chars}")
        lines.append(f"  questions on left-out rules  {r.questions}")
        for path in PATHS:
            lines.append(f"    brought back by {path:<14} {r.reached[path]} of {r.questions}")
        lines.append("")
    return "\n".join(lines).rstrip("\n")
