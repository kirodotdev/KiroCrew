"""A lesson rule made of blank lines is checked in milliseconds at the length cap.

``_BEHAVIORAL_MODEL_PIN_RE`` must not put a bare ``\\s*`` right after a boundary group whose
alternatives already end in a whitespace quantifier. Each newline of a run would start a
scan that splits the rest of the run between the two quantifiers in every way, which is
cubic in the run length: a rule at the 500-character cap holds the event loop for
seconds, because ``re`` holds the GIL for the whole of one match.

A search is one C call, so no clock or instruction count sees its backtracking (see
testing-conventions, "Returns at once is a claim about waits"). The guard reads the
pattern's parse instead: no unbounded whitespace repeat may directly follow an item that
can itself end in one.
"""

from __future__ import annotations

import pytest

from kiro_crew.constants import MAX_SHORT_STRING
from kiro_crew.lesson_validation import (
    _BEHAVIORAL_MODEL_PIN_RE,
    contains_volatile_lesson_fact,
    oversized_lesson_reason,
)

try:
    from re import _constants, _parser
except ImportError:  # Python 3.10
    import sre_constants as _constants  # type: ignore[no-redef]
    import sre_parse as _parser  # type: ignore[no-redef]

_REPEATS = (_constants.MAX_REPEAT, _constants.MIN_REPEAT)
_WHITESPACE_CLASS = [(_constants.IN, [(_constants.CATEGORY, _constants.CATEGORY_SPACE)])]


def _is_whitespace_run(item) -> bool:
    """An unbounded ``\\s*`` or ``\\s+``."""
    op, av = item
    return op in _REPEATS and av[1] == _constants.MAXREPEAT and list(av[2]) == _WHITESPACE_CLASS


def _can_end_in_whitespace_run(item) -> bool:
    """Whether some match of *item* can end in an unbounded whitespace run."""
    op, av = item
    if _is_whitespace_run(item):
        return True
    if op == _constants.SUBPATTERN:
        return bool(av[3]) and _can_end_in_whitespace_run(list(av[3])[-1])
    if op == _constants.BRANCH:
        return any(branch and _can_end_in_whitespace_run(list(branch)[-1]) for branch in av[1])
    return False


def _adjacent_whitespace_runs(pattern: str) -> list[str]:
    """Each place an unbounded whitespace run directly follows an item that can end in one."""
    found: list[str] = []

    def walk(items) -> None:
        items = list(items)
        for before, after in zip(items, items[1:]):
            if _is_whitespace_run(after) and _can_end_in_whitespace_run(before):
                found.append(f"{before[0]} then a whitespace run")
        for op, av in items:
            if op == _constants.SUBPATTERN:
                walk(av[3])
            elif op == _constants.BRANCH:
                for branch in av[1]:
                    walk(branch)
            elif op in _REPEATS:
                walk(av[2])

    walk(_parser.parse(pattern))
    return found


@pytest.mark.parametrize(
    "pattern",
    [r"(?:^|a\s*|\n\s*)\s*b", r"(?:^|a\s+)\s*b", r"\s*\s*b", r"(?:x(?:y|\s*))\s+b"],
)
def test_the_guard_reads_each_shape_that_splits_a_run(pattern: str) -> None:
    assert _adjacent_whitespace_runs(pattern)


@pytest.mark.parametrize("pattern", [r"(?:^\s*|a\s*|\n\s*)b", r"(?:a\s*)c\s*b", r"\s*b\s*"])
def test_the_guard_passes_a_run_that_has_one_quantifier(pattern: str) -> None:
    assert not _adjacent_whitespace_runs(pattern)


def test_the_model_pin_pattern_has_no_adjacent_whitespace_runs() -> None:
    assert _adjacent_whitespace_runs(_BEHAVIORAL_MODEL_PIN_RE.pattern) == [], (
        "two adjacent whitespace quantifiers split one run n ways at each of n starts: "
        "cubic in the run length"
    )


@pytest.mark.parametrize(
    ("lead", "tail", "volatile"),
    [
        pytest.param("a", "use x", False, id="no-model-id-after-the-run"),
        pytest.param("", "use x", False, id="run-from-the-start"),
        pytest.param("a", "Use gpt-5.6-sol", True, id="a-model-pin-after-the-run-is-found"),
        pytest.param("", "Use gpt-5.6-sol", True, id="a-model-pin-after-a-leading-run-is-found"),
    ],
)
def test_a_cap_length_run_of_newlines_keeps_its_verdict(
    lead: str, tail: str, volatile: bool
) -> None:
    rule = lead + "\n" * (MAX_SHORT_STRING - len(lead) - len(tail)) + tail

    assert len(rule) == MAX_SHORT_STRING
    assert oversized_lesson_reason(rule) is None, "the shape must pass the cap check"
    assert contains_volatile_lesson_fact(rule) is volatile


def test_the_rewrite_matches_what_the_bare_quantifier_matched() -> None:
    pattern = _BEHAVIORAL_MODEL_PIN_RE
    for text in (
        "  Use gpt-5.6-sol",
        "Start.   for X,  use gpt-5.6-sol",
        "完了。Use gpt-5.6-sol",
        "line\n \n  please do use gpt-5.6-sol",
    ):
        assert pattern.search(text), text
    assert not pattern.search("a" + "\n" * 40 + "use x")
