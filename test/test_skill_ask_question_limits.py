"""A skill that states how many options or questions ``ask_question`` takes states the real bound.

``find-sources`` tells an agent not to use ``ask_question`` for a ten-entry pick
because "it takes four options at most". The card's bounds live in code
(``_ASK_MAX_OPTIONS`` and ``_ASK_MAX_QUESTIONS``), so a number written into a skill
drifts the moment the code changes, and an agent then plans around a bound the
tool does not have. This scans every packaged skill's markdown for a sentence that
names ``ask_question`` and a limit ("at most N options", "up to N questions") and
compares the number with the code.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

import kiro_crew
from kiro_crew.validation_parts.ask_question_card import _ASK_MAX_OPTIONS, _ASK_MAX_QUESTIONS

PKG = Path(kiro_crew.__file__).resolve().parent
ROOTS = [PKG / "builtin_skills", PKG / "deploy" / "skills"]
ROOTS += sorted((PKG / "apps" / "builtins").glob("*/skills"))

_WORDS = ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")
_NUMBER = {w: i for i, w in enumerate(_WORDS, start=1)}
_COUNT = re.compile(
    r"\b(?P<n>" + "|".join(_WORDS) + r"|\d+)\b[^.\n]{0,25}?\b(?P<kind>option|question)s?\b",
    re.I,
)
_LIMIT_CUE = re.compile(r"\b(at most|up to|no more than|max(imum)?|limit(ed)?|cap(ped)?)\b", re.I)

BOUND = {"option": _ASK_MAX_OPTIONS, "question": _ASK_MAX_QUESTIONS}

# Shrink-only: (repo-relative file, stated count) pairs that are wrong on main
# today. Correcting the skill text means deleting its row.
STALE_BASELINE = frozenset({("builtin_skills/find-sources/SKILL.md", "four option")})


def _sentences(text: str) -> list[str]:
    flat = " ".join(text.split())
    return re.split(r"(?<=[.!?])\s+", flat)


def _stated_bounds(text: str) -> list[tuple[str, int, str]]:
    """(``n kind`` as written, the number, the kind) for each limit claim on ``ask_question``."""
    found: list[tuple[str, int, str]] = []
    for sentence in _sentences(text):
        if "ask_question" not in sentence or not _LIMIT_CUE.search(sentence):
            continue
        for m in _COUNT.finditer(sentence):
            raw = m.group("n").lower()
            n = int(raw) if raw.isdigit() else _NUMBER[raw]
            kind = m.group("kind").lower()
            found.append((f"{raw} {kind}", n, kind))
    return found


def _wrong_bounds() -> set[tuple[str, str]]:
    wrong: set[tuple[str, str]] = set()
    for root in ROOTS:
        for path in sorted(root.rglob("*.md")):
            rel = path.relative_to(PKG).as_posix()
            for written, n, kind in _stated_bounds(path.read_text(encoding="utf-8")):
                if n != BOUND[kind]:
                    wrong.add((rel, written))
    return wrong


def test_skills_state_the_ask_question_bounds_the_code_enforces() -> None:
    wrong = _wrong_bounds()
    new = sorted(wrong - STALE_BASELINE)
    assert not new, (
        f"a skill states an ask_question bound the code does not have (options: "
        f"{_ASK_MAX_OPTIONS}, questions: {_ASK_MAX_QUESTIONS} in "
        f"validation_parts/ask_question_card.py): {new}"
    )
    fixed = sorted(STALE_BASELINE - wrong)
    assert not fixed, f"now matches the code; delete from STALE_BASELINE: {fixed}"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "Do not use `ask_question` here: it takes four options at most.",
            [("four option", 4, "option")],
        ),
        ("`ask_question` shows up to 4 questions.", [("4 question", 4, "question")]),
        ("Use `ask_question` with three options for the pick.", []),
        ("It takes four options at most.", []),
    ],
)
def test_stated_bounds(text: str, expected: list[tuple[str, int, str]]) -> None:
    assert _stated_bounds(text) == expected
