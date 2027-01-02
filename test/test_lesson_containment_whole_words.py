"""``write_lesson``'s substring dedup reads a rule as contained only where it stands as whole words.

Two lessons can share a run of characters without one restating the other: "use uv" sits
inside "reuse uvicorn". Such a pair is left to the keyword and cosine rules, in both
directions of the substring test. Every lesson here is made up, and each test runs against
a fresh SQLite file under ``tmp_path`` with a lookup embedder, so a pair's cosine is chosen.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from vector_memory_coverage_helpers import _DIM, _lesson_texts, _store

from kiro_crew.vector_memory import LessonWriteOutcome

UV_SHORT = "Use uv"
UV_LONG = "Reuse uvicorn workers for the API server"
GO_SHORT = "go"
GO_LONG = "Pango rendering is pinned to version 1.50 for the Gopher theme"
LINT_SHORT = "Run lint"
LINT_LONG = "Rerun linting after every rebase"


def _axis(index: int) -> list[float]:
    """A basis vector: two different axes have cosine 0."""
    vec = [0.0] * _DIM
    vec[index] = 1.0
    return vec


def _beside_axis_zero(cosine: float) -> list[float]:
    """A unit vector at *cosine* to ``_axis(0)``."""
    return [cosine, (1 - cosine**2) ** 0.5] + [0.0] * (_DIM - 2)


class _TextVectors:
    """An embedder that answers each known text with its listed vector."""

    def __init__(self, table: dict[str, list[float]]) -> None:
        self.table = table

    def __call__(self, text: str) -> list[float] | None:
        return list(self.table[text])


def _write_pair(tmp_path: Path, first: tuple, second: tuple, second_vector: list[float]):
    """Store *first*, then write *second*; each is ``(text, source)`` or ``(text, source, applies)``."""
    store = _store(tmp_path)
    store.embed_fn = _TextVectors({first[0]: _axis(0), second[0]: second_vector})
    assert store.write_lesson(first[0], source=first[1], applies=(first[2:] or (None,))[0])
    result = store.write_lesson(second[0], source=second[1], applies=(second[2:] or (None,))[0])
    return store, result


@pytest.mark.parametrize(
    ("stored", "written"),
    [
        ((UV_SHORT, "user_explicit"), (UV_LONG, "user_explicit")),
        ((UV_SHORT, "consolidation"), (UV_LONG, "consolidation")),
        ((GO_SHORT, "consolidation"), (GO_LONG, "user_explicit")),
        ((LINT_SHORT, "user_explicit"), (LINT_LONG, "user_explicit")),
    ],
)
def test_a_stored_lesson_inside_a_word_of_a_new_one_is_kept(
    tmp_path: Path, stored: tuple, written: tuple
) -> None:
    """A write does not retire a stored rule that sits only inside one of its words.

    The vectors are orthogonal and the keyword sets share nothing, so no other rule
    claims the pair either: both lessons are stored and nothing is superseded.
    """
    store, result = _write_pair(tmp_path, stored, written, _axis(1))
    assert result.outcome is LessonWriteOutcome.INSERTED
    assert result.reason is None
    assert result.superseded == ()
    assert sorted(_lesson_texts(store)) == sorted([stored[0], written[0]])


@pytest.mark.parametrize(
    ("stored", "written"),
    [
        ((UV_LONG, "consolidation"), (UV_SHORT, "user_explicit")),
        ((UV_LONG, "user_explicit"), (UV_SHORT, "user_explicit")),
        ((GO_LONG, "consolidation"), (GO_SHORT, "user_explicit")),
        ((UV_LONG, "user_explicit"), (UV_SHORT, "consolidation")),
        ((LINT_LONG, "consolidation"), (LINT_SHORT, "consolidation")),
    ],
)
def test_a_new_lesson_inside_a_word_of_a_stored_one_is_stored(
    tmp_path: Path, stored: tuple, written: tuple
) -> None:
    """A stored rule does not cover a write that sits only inside one of its words."""
    store, result = _write_pair(tmp_path, stored, written, _axis(1))
    assert result.outcome is LessonWriteOutcome.INSERTED
    assert result.reason is None
    assert result.superseded == ()
    assert sorted(_lesson_texts(store)) == sorted([stored[0], written[0]])


WHOLE_WORD_PAIRS = [
    (UV_SHORT, "Always use uv for Python installs"),
    # Quotes and brackets end a word.
    (UV_SHORT, 'Prefer "use uv" over pip installs'),
    (UV_SHORT, "Pin versions (use uv)"),
    # Inside a word first, whole words later: every occurrence is tried.
    (UV_SHORT, "Reuse uvicorn workers and use uv for installs"),
    # Text with no spaces between words: a CJK neighbour ends a word.
    ("使用uv", "请始终使用uv安装依赖"),
]


@pytest.mark.parametrize(("shorter", "longer"), WHOLE_WORD_PAIRS)
def test_a_write_that_holds_a_stored_rule_as_whole_words_retires_it(
    tmp_path: Path, shorter: str, longer: str
) -> None:
    """Longer wins where the stored rule stands in the write as words."""
    store, result = _write_pair(
        tmp_path, (shorter, "user_explicit"), (longer, "user_explicit"), _axis(1)
    )
    assert result.outcome is LessonWriteOutcome.INSERTED
    assert result.superseded == (shorter,)
    assert _lesson_texts(store) == [longer]


@pytest.mark.parametrize(("shorter", "longer"), WHOLE_WORD_PAIRS)
@pytest.mark.parametrize("cosine", [0.0, 0.95])
def test_a_write_that_stands_as_whole_words_in_a_stored_rule_is_covered(
    tmp_path: Path, shorter: str, longer: str, cosine: float
) -> None:
    """The scan declines it as covered, whatever the pair's cosine.

    The write is a consolidation one over a person's rule, so the cosine pre-pass runs
    first; it leaves a row that holds the write as words to the scan.
    """
    store, result = _write_pair(
        tmp_path,
        (longer, "user_explicit"),
        (shorter, "consolidation"),
        _beside_axis_zero(cosine),
    )
    assert result.outcome is LessonWriteOutcome.DEDUPED
    assert result.reason == "substring_covered"
    assert result.winner == longer
    assert _lesson_texts(store) == [longer]


def test_a_near_duplicate_inside_a_word_of_a_persons_rule_is_declined_by_cosine(
    tmp_path: Path,
) -> None:
    """Not covered is not skipped: the cosine pre-pass compares the pair.

    "use tab" ends inside "tabs", so the person's rule does not cover the consolidation
    write as text; at cosine 0.95 it is a near-duplicate of a row that outranks it.
    """
    store, result = _write_pair(
        tmp_path,
        ("Always use tabs", "user_explicit"),
        ("Use tab", "consolidation"),
        _beside_axis_zero(0.95),
    )
    assert result.outcome is LessonWriteOutcome.DEDUPED
    assert result.reason == "semantic_similarity"
    assert result.winner == "Always use tabs"
    assert _lesson_texts(store) == ["Always use tabs"]


@pytest.mark.parametrize(
    ("stored", "written", "vector"),
    [
        # Cosine above 0.85: the newer of two near-duplicates wins.
        ("Use tab", "Always use tabs", _beside_axis_zero(0.95)),
        # Half the keywords shared ("config" of "config", "lint" / "linting").
        ("Config lint", "Config linting", _axis(1)),
    ],
)
def test_a_stored_rule_inside_a_word_is_retired_by_the_cosine_and_keyword_rules(
    tmp_path: Path, stored: str, written: str, vector: list[float]
) -> None:
    """A reworded lesson that inflects the stored rule's last word replaces it."""
    store, result = _write_pair(
        tmp_path, (stored, "consolidation"), (written, "consolidation"), vector
    )
    assert result.outcome is LessonWriteOutcome.INSERTED
    assert result.superseded == (stored,)
    assert _lesson_texts(store) == [written]


@pytest.mark.parametrize("finding", [UV_LONG, "Always use uv for Python installs"])
def test_a_standing_write_that_an_on_topic_row_holds_is_stored_beside_it(
    tmp_path: Path, finding: str
) -> None:
    """The cosine pre-pass leaves this pair to the scan, which declines nothing here.

    A standing rule that an ``on_topic`` finding contains is stored beside the finding,
    because the finding arrives only on its topic. That holds for a write the finding
    holds inside a word and for one it holds as whole words, a near-duplicate by cosine
    included.
    """
    store, result = _write_pair(
        tmp_path,
        (finding, "user_explicit", "on_topic"),
        (UV_SHORT, "consolidation", "always"),
        _beside_axis_zero(0.95),
    )
    assert result.outcome is LessonWriteOutcome.INSERTED
    assert result.superseded == ()
    assert sorted(_lesson_texts(store)) == sorted([finding, UV_SHORT])
