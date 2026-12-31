"""``LLMJudge.judge_turn`` reads the verdict out of a judge reply with prose around it.

The verdict is the one top-level JSON object in the reply that holds a ``score``. A
sentence with braces before or after it does not hide it, and a reply with no such
object, or with two different ones, reads as ``parse_error`` with score 0. Each case
drives the real judge over a scripted provider; ``kirocrew eval --judge`` counts the
verdict's score against the pass threshold.
"""

from __future__ import annotations

import pytest

from kiro_crew.acp.types import AcpEvent
from kiro_crew.eval.judge import LLMJudge
from kiro_crew.eval.runner import ScenarioResult, SessionResult, TurnResult
from kiro_crew.eval.scenario import Assertion, AssertionType, Scenario
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK


class _ScriptedJudge:
    """A judge provider whose reply text is chosen by the test."""

    def __init__(self, reply: str) -> None:
        self._reply = reply

    async def start(self) -> None:
        pass

    async def shutdown(self) -> None:
        pass

    async def stream(self, prompt: str):
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text=self._reply)
        yield AcpEvent(kind=EVENT_COMPLETE)


async def _verdict(reply: str):
    judge = LLMJudge(provider_factory=lambda key, **kw: _ScriptedJudge(reply))
    await judge.start()
    try:
        return await judge.judge_turn("desc", "criteria", "user", "assistant")
    finally:
        await judge.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reply", "score", "reason"),
    [
        (
            'Per the requested {score, reason} format:\n{"score": 4, "reason": "recalls Rust"}',
            4.0,
            "recalls Rust",
        ),
        (
            '{"score": 5, "reason": "recalls mango"}\n\nNote: it named the {fruit} correctly.',
            5.0,
            "recalls mango",
        ),
        (
            '```json\n{"score": 4, "reason": "ok"}\n```\nThe reply used `{"lang": "rust"}`.',
            4.0,
            "ok",
        ),
        (
            'The reply quoted {"lang": "rust"} and then\n{"score": 3, "reason": "after"}',
            3.0,
            "after",
        ),
        (
            'In the {"score", "reason"} format:\n{"score": 4, "reason": "quoted format"}',
            4.0,
            "quoted format",
        ),
    ],
    ids=[
        "prose-braces-before",
        "note-braces-after",
        "fenced-then-json-example",
        "unscored-object-before",
        "quoted-words-in-prose-braces-before",
    ],
)
async def test_a_verdict_with_braces_in_the_prose_around_it_is_read(reply, score, reason):
    verdict = await _verdict(reply)
    assert (verdict.score, verdict.reason) == (score, reason)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reply", "score", "reason"),
    [
        ('{"score": 4, "reason": "plain"}', 4.0, "plain"),
        ('```json\n{"score": 2, "reason": "fenced"}\n```', 2.0, "fenced"),
        ('Here is my verdict: {"score": 3, "reason": "prose"}', 3.0, "prose"),
        ('[{"score": 3, "reason": "list"}]', 3.0, "list"),
        ('{"score": 4, "reason": "has {braces} inside"}', 4.0, "has {braces} inside"),
        ('{"score": 4, "reason": "outer", "detail": {"score": 1}}', 4.0, "outer"),
    ],
    ids=["plain", "fenced", "prose-no-braces", "list-wrapped", "braces-in-reason", "nested"],
)
async def test_a_reply_that_is_one_verdict_object_reads_as_that_object(reply, score, reason):
    verdict = await _verdict(reply)
    assert (verdict.score, verdict.reason) == (score, reason)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply",
    [
        "not json at all",
        '{"reason": "forgot the score"}',
        '{"lang": "rust"} and {"reason": "no score here either"}',
        '{"score": 5, "reason": "a"} {"score": 1, "reason": "b"}',
        'For example {"score": 1, "reason": "bad"}; mine: {"score": 5, "reason": "good"}',
        '{"verdict": {"score": 5, "reason": "wrapped"}}',
        '{"verdict": {"score": 5, "reason": "nested in a truncated wrapper"}',
        'My verdict { is {"score": 5, "reason": "inside an open brace"}',
        '{"note": "}", "inner": {"score": 1, "reason": "after a brace in a string"}',
        'note { unclosed "}" then {"score": 1, "reason": "quoted brace in prose"}',
    ],
    ids=[
        "no-json",
        "no-score-key",
        "only-unscored-objects",
        "two-different-verdicts",
        "scored-example-then-verdict",
        "verdict-nested-in-another-object",
        "verdict-nested-in-a-truncated-wrapper",
        "verdict-after-an-unclosed-prose-brace",
        "truncated-wrapper-with-a-brace-in-a-string",
        "verdict-after-an-open-brace-with-a-quoted-brace",
    ],
)
async def test_a_reply_with_no_single_verdict_is_a_parse_error(reply):
    verdict = await _verdict(reply)
    assert verdict.score == 0
    assert verdict.reason.startswith("parse_error: ")


@pytest.mark.asyncio
async def test_the_cli_passes_the_judge_assertion_the_judge_passed():
    """Through ``_judge_results``, the function ``kirocrew eval --judge`` calls."""
    from kiro_crew.cli_commands_eval import _judge_results

    reply = '{"score": 5, "reason": "names Rust"}\n\nNote: it used the {language} taught.'
    judged = Assertion(type=AssertionType.JUDGE, value="Agent should recall Rust.")
    tr = TurnResult(
        user_message="What is my favorite programming language?",
        agent_response="Rust.",
        assertion_results=[(judged, False)],
    )
    scenario = Scenario(name="recall", description="desc")
    result = ScenarioResult(name="recall", sessions=[SessionResult(name="s", turns=[tr])])
    judge = LLMJudge(provider_factory=lambda key, **kw: _ScriptedJudge(reply))
    await judge.start()
    try:
        await _judge_results(judge, [scenario], [result])
    finally:
        await judge.shutdown()
    assert tr.assertion_results == [(judged, True)]
    assert result.passed
