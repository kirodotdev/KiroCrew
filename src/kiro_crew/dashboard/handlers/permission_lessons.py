"""The owner's saved lessons, read and removed for the one-time move of permission lessons.

``slack.permission_move`` turns old permission lessons into roles and lines. It needs
two things from the lesson store, and both go through the store calls the lesson
routes already make (``handlers/cron_lessons.py``), for the owner's global store only:

* :func:`owner_lessons` reads each lesson's text, source and writer stamp from the
  store, as ``GET /api/lessons`` does. The move never takes a lesson's text from the
  agent.
* :func:`remove_owner_lesson` removes one lesson by its whole text and scope, and
  only while a stored lesson still has that text: one row in either tier, in the
  vector tier by its key and only while its stored JSON is the one just read.

Both are blocking store reads; call them off the event loop. Neither tells the
dashboard to refresh its lessons: that push belongs on the event loop, and the
caller makes it (``slack.permission_move.remove_lessons``).
"""

from __future__ import annotations

import logging
from typing import Any, NamedTuple

from kiro_crew.lesson_events import LESSON_REMOVED, LESSON_SOURCE_USER, emit_lessons_changed
from kiro_crew.lesson_value_decode import UNREADABLE, decode_lesson_value
from kiro_crew.shared_crew.memory_changes import stamp_of

logger = logging.getLogger(__name__)


class OwnerLesson(NamedTuple):
    """One stored lesson, as the store holds it."""

    #: The whole lesson as it is shown: the rule, and its NOT-clause when it has one.
    text: str
    #: What the store's exact remove compares: the shown text in the vector tier,
    #: the rule alone in the JSONL tier.
    selector: str
    repo_scope: str | None
    #: The row's source name; ``""`` where the tier keeps none.
    source: str
    #: The writer stamp (``written_by``), or ``None``.
    written_by: dict[str, str] | None
    #: The vector row's memory key (``lesson.<hash>``), or ``""``.
    key: str
    #: The vector row's stored JSON, which the remove compares; ``""`` in the JSONL tier.
    body: str = ""


def _vector_tier(state: Any) -> tuple[Any, bool]:
    """The global vector store, and whether it is the tier lessons are read from.

    The rule ``DELETE /api/lessons`` uses: the vector tier when it holds lessons or
    is the V2 store, else the JSONL file.
    """
    from kiro_crew.dashboard.handlers._shared import _get_memory

    vs = _get_memory(state).vector_store
    if vs is None:
        return None, False
    return vs, bool(vs.get_lessons(1)) or vs.algorithm_version == "v2"


def _jsonl_text(row: Any) -> str:
    """A JSONL row's whole text as it is shown: the rule, and its NOT-clause if any."""
    from kiro_crew.vector_memory_runtime.lessons import _LESSON_NEGATIVE_SEP

    if not isinstance(row.rule, str) or not row.rule.strip():
        return ""
    if isinstance(row.negative, str) and row.negative.strip():
        return f"{row.rule.strip()}{_LESSON_NEGATIVE_SEP}{row.negative.strip()}"
    return row.rule.strip()


def _remove_jsonl_row(state: Any, lesson: OwnerLesson) -> bool:
    """Remove the one JSONL row that is *lesson*, whole text and scope.

    Not the store's remove by rule: that takes every row with the rule, also one
    with another NOT-clause that no card showed.
    """
    for row in state.lessons.load_all():
        if _jsonl_text(row) == lesson.text and row.repo_scope == lesson.repo_scope:
            return bool(state.lessons.remove_row(row))
    return False


def owner_lessons(state: Any) -> list[OwnerLesson] | None:
    """Every lesson in the owner's global store, or ``None`` when it cannot be read here.

    ``None`` when a memory provider keeps the lessons in place of Crew's own store,
    and on any store error: the move then makes no card.
    """
    try:
        from kiro_crew.memory_provider.chokepoints import session_route

        if session_route(None, None).replaces:
            return None
        vs, vector = _vector_tier(state)
        if vector:
            from kiro_crew.vector_memory import _lesson_display_text
            from kiro_crew.vector_memory_runtime.lessons import _lesson_scope

            found = []
            for row in vs.get_lessons():
                decoded = decode_lesson_value(row["value_json"])
                if decoded is UNREADABLE:
                    continue
                text = _lesson_display_text(decoded)
                if not text:
                    continue
                stamp = decoded.get("written_by") if isinstance(decoded, dict) else None
                found.append(
                    OwnerLesson(
                        text,
                        text,
                        _lesson_scope(decoded),
                        str(row.get("source") or ""),
                        stamp_of(stamp),
                        str(row.get("key") or ""),
                        row["value_json"],
                    )
                )
            return found
        return [
            OwnerLesson(_jsonl_text(le), le.rule, le.repo_scope, "", stamp_of(le.written_by), "")
            for le in state.lessons.load_all()
            if _jsonl_text(le)
        ]
    except Exception:
        logger.warning("the owner's lessons could not be read for the move", exc_info=True)
        return None


def remove_owner_lesson(state: Any, lesson: OwnerLesson) -> bool:
    """Remove *lesson* from the owner's global store if its text is still stored.

    The whole text and the lesson's own scope, so a longer rule that contains it, a
    same-rule lesson with another NOT-clause and a same-text lesson of another scope
    stay. ``False`` when no stored lesson has that text any more, or nothing was removed.
    """
    try:
        same = (lesson.text, lesson.selector, lesson.repo_scope, lesson.key)
        now = next(
            (
                le
                for le in owner_lessons(state) or []
                if (le.text, le.selector, le.repo_scope, le.key) == same
            ),
            None,
        )
        if now is None:
            return False
        vs, vector = _vector_tier(state)
        if vector:
            # That one row, by its key, and only while its stored JSON is what was
            # just read: a clause saved between the read and this delete keeps the
            # lesson, and a row that differs only in case is not taken with it. A
            # refused delete ends here: the lesson was read from this tier, so
            # removing a JSONL copy would report a lesson gone that is still served.
            removed = bool(vs.delete_semantic(now.key, "user_explicit", expect_value_json=now.body))
        else:
            removed = _remove_jsonl_row(state, lesson)
    except Exception:
        logger.warning("a moved lesson could not be removed", exc_info=True)
        return False
    if removed:
        emit_lessons_changed(LESSON_REMOVED, LESSON_SOURCE_USER)
    return removed
