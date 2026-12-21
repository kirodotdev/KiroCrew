"""An abstention written with a typographic apostrophe is still an abstention.

READER_PROMPT asks for exactly "I don't know."; a model or smart-quote layer that
writes U+2019, U+2018 or U+02BC gives the same words, so it scores abstained.
"""

from __future__ import annotations

import asyncio

import pytest

from kiro_crew.eval.bench.answer import Budget, answer_query
from kiro_crew.eval.bench.item_corpus import ItemQuery
from kiro_crew.eval.bench.target import Hit


def _answer(reply: str, query: ItemQuery, scorer: str = "retrieval"):
    calls: list[str] = []

    async def reader(prompt: str) -> str:
        calls.append(prompt)
        return reply

    async def judge(prompt: str) -> str:
        calls.append(prompt)
        return "no"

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
    return answered, calls


_UNANSWERABLE = ItemQuery("q_abs", "What is the user's dog called?", unanswerable=True)


@pytest.mark.parametrize(
    "reply",
    ["I don\u2019t know.", "I don\u2019t know", "I don\u2018t know.", "I don\u02bct know."],
)
def test_a_typographic_apostrophe_abstention_scores_abstained(reply: str) -> None:
    answered, calls = _answer(reply, _UNANSWERABLE)
    assert answered.abstained is True
    assert answered.correct is True
    assert len(calls) == 1


@pytest.mark.parametrize("reply", ["I don't know.", "i don't know", "I DON'T KNOW."])
def test_the_straight_apostrophe_abstention_is_unchanged(reply: str) -> None:
    answered, _ = _answer(reply, _UNANSWERABLE)
    assert answered.abstained is True and answered.correct is True


@pytest.mark.parametrize(
    "reply", ["The dog is called Rex.", "I don\u2019t know, but probably Rex.", "I know."]
)
def test_an_answer_is_still_not_an_abstention(reply: str) -> None:
    answered, _ = _answer(reply, _UNANSWERABLE)
    assert answered.abstained is False and answered.correct is False


def test_an_answerable_query_records_the_typographic_abstention() -> None:
    query = ItemQuery("q1", "Where does the user live?", gold_answer="Lisbon")
    answered, calls = _answer("I don\u2019t know.", query)
    assert answered.abstained is True
    # Still judged: an abstention on an answerable query is graded by the judge.
    assert answered.correct is False and len(calls) == 2
