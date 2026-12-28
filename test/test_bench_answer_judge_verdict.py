"""A judge's "yes" in Markdown bold, in quotes, or after the prompt's own label is yes.

The judge is a chat agent that may bold its one-word reply or echo the prompt's label.
A reply main reads as no (a quoted, negated or mentioned yes) still reads no.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from named_cases_helpers import named_cases

from kiro_crew.eval.bench.answer import Budget, answer_query
from kiro_crew.eval.bench.item_corpus import ItemQuery
from kiro_crew.eval.bench.target import Hit

_QUERY = ItemQuery("q1", "Where does the user live?", gold_answer="Lisbon")
_RUBRIC_QUERY = ItemQuery(
    "q2",
    "Where does the user live?",
    gold_answer="Lisbon",
    extra=(("rubric", json.dumps(["Names Lisbon"])),),
)


def _verdict(reply: str, *, scorer: str = "retrieval", query: ItemQuery = _QUERY):
    prompts: list[str] = []

    async def reader(prompt: str) -> str:
        prompts.append(prompt)
        return "The user lives in Lisbon."

    async def judge(prompt: str) -> str:
        prompts.append(prompt)
        return reply

    answered = asyncio.run(
        answer_query(
            query,
            [Hit("a", "The user lives in Lisbon.")],
            scorer=scorer,
            reader=reader,
            judge=judge,
            budget=Budget(10),
            budget_chars=2_000,
        )
    )
    assert len(prompts) == 2
    return answered


_MARKED_UP_YES = named_cases(
    "test_a_marked_up_yes_is_correct",
    "reply",
    [
        "**Yes**",
        "**yes**",
        "*Yes*",
        '"Yes"',
        "`yes`",
        "\u201cYes\u201d",
        "_yes_",
        "__Yes__",
        "**_yes_**",
        "\u2018yes\u2019.",
    ],
)
_YES_AFTER_THE_JUDGE_LABEL = named_cases(
    "test_a_yes_after_the_judge_label_is_correct",
    "reply",
    [
        "Correct: yes",
        "Correct (yes or no): Yes",
        "**Correct:** yes",
        "**Correct**: yes",
        "`Correct`: **Yes.**",
        "correct: YES.",
        "**Correct** (yes or no): Yes",
        '"Correct": Yes',
        "__Correct__ (yes or no): Yes",
    ],
)
_PLAIN_YES = named_cases(
    "test_a_plain_yes_is_unchanged", "reply", ["yes", "Yes", "Yes.", "YES", "  yes, it matches"]
)


@pytest.mark.parametrize("reply", [*_MARKED_UP_YES, *_YES_AFTER_THE_JUDGE_LABEL, *_PLAIN_YES])
def test_a_marked_up_labelled_or_plain_yes_is_correct(reply: str) -> None:
    assert _verdict(reply).correct is True


@pytest.mark.parametrize(
    "reply",
    [
        "Meets the rubric: yes",
        "Meets the rubric (yes or no): **Yes**",
        "**Meets the rubric**: yes",
        "Meets the rubric: _yes_",
        "**Meets the rubric** (yes or no): Yes",
    ],
)
def test_a_yes_after_the_rubric_label_is_correct(reply: str) -> None:
    assert _verdict(reply, scorer="rubric", query=_RUBRIC_QUERY).correct is True


@pytest.mark.parametrize(
    "reply",
    [
        "no",
        "No.",
        "**No**",
        '"No"',
        "Correct: no",
        "Correct (yes or no): No",
        "**Correct** (yes or no): No",
        "**Correct:** no",
        "No, yes would be wrong here.",
        "Not yes",
        "The answer is wrong; yes is not deserved.",
        "",
        "Correct: Yesterday's city is not the current one, so no.",
        "**Yesterday** is not the answer; no.",
        "'yes' is wrong; no",
        '"Yes" would be wrong. No.',
        "\u201cYes\u201d is not deserved: no.",
        '"Correct: yes" would need it to name Lisbon; it does not. Correct: no',
        "`Correct: yes` is wrong here. No.",
        "\u201cCorrect: yes\u201d is not deserved. No.",
        "**Yes** is not deserved. No.",
        "*Yes* would be wrong; no.",
        "Correct: yes is not deserved; no",
        "Correct: yes or no? No.",
        "**Yes.** The answer is wrong.",
        "Correct: yes, but the city is wrong",
    ],
)
def test_a_no_stays_no(reply: str) -> None:
    assert _verdict(reply).correct is False


@pytest.mark.parametrize(
    "reply", ["Meets the rubric: no", "**No**", "'Meets the rubric: yes' does not apply. No."]
)
def test_a_rubric_no_stays_no(reply: str) -> None:
    assert _verdict(reply, scorer="rubric", query=_RUBRIC_QUERY).correct is False
