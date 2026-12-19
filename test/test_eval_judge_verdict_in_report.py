"""``kirocrew eval --judge``: the saved report keeps each judge verdict.

``_judge_results`` records each judge assertion's PASS or FAIL and keeps the verdict
the terminal prints (``<score>/5 — <reason>``, the reason redacted) as that
assertion's note, so the Markdown report the run saves (``format_results`` →
``write_eval_artifacts``) tells a 3/5 from a 5/5, and a judge's 1/5 from an unreadable
reply and from a judge call that raised. A judge call that raised is noted by its
exception class only. Each case drives the real ``LLMJudge`` over a scripted provider.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kiro_crew.acp.types import AcpEvent
from kiro_crew.cli_commands_eval import _judge_results, write_eval_artifacts
from kiro_crew.eval.judge import LLMJudge
from kiro_crew.eval.runner import (
    TURN_ERRORED_NOTE,
    ScenarioResult,
    SessionResult,
    TurnResult,
    format_results,
)
from kiro_crew.eval.scenario import Assertion, AssertionType, Scenario, Session, Turn
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK
from kiro_crew.testing.synthetic_credentials import github_classic


class _ScriptedJudge:
    """A judge provider that replays one reply per prompt (or raises)."""

    def __init__(self, replies: list[str | Exception]) -> None:
        self._replies = list(replies)

    async def start(self) -> None:
        pass

    async def shutdown(self) -> None:
        pass

    async def stream(self, message: str, **_kw: object):
        reply = self._replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text=reply)
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")


def _judge_assertion(value: str) -> Assertion:
    return Assertion(type=AssertionType.JUDGE, value=value)


def _turn(*assertions: Assertion, notes: list[str] | None = None, error: str = "") -> TurnResult:
    return TurnResult(
        user_message="What is my favorite language?",
        agent_response="Rust.",
        assertion_results=[(a, not error) for a in assertions],
        assertion_notes=notes if notes is not None else [""] * len(assertions),
        error=error,
    )


async def _judged_report(
    turns: list[TurnResult], replies: list[str | Exception], tmp_path: Path
) -> str:
    """Judge *turns*, save the run's report as ``kirocrew eval`` does, and read it back."""
    scenario = Scenario(
        name="recall",
        description="recall a fact",
        sessions=[Session(name="s", turns=[Turn(user="q") for _ in turns])],
    )
    result = ScenarioResult(name="recall", sessions=[SessionResult(name="s", turns=turns)])
    judge = LLMJudge(provider_factory=lambda _key, **_kw: _ScriptedJudge(replies))
    await judge.start()
    try:
        await _judge_results(judge, [scenario], [result])
    finally:
        await judge.shutdown()
    md_path, _ = write_eval_artifacts(tmp_path, "20261219_000000", format_results([result]), {})
    return md_path.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_report_tells_a_3_of_5_from_a_5_of_5(tmp_path: Path) -> None:
    turns = [_turn(_judge_assertion("names Rust")), _turn(_judge_assertion("names the project"))]
    report = await _judged_report(
        turns,
        ['{"score": 3, "reason": "hedged first"}', '{"score": 5, "reason": "exact"}'],
        tmp_path,
    )
    assert "PASS judge: `names Rust` (judge 3.0/5 — hedged first)" in report
    assert "PASS judge: `names the project` (judge 5.0/5 — exact)" in report


@pytest.mark.asyncio
async def test_report_tells_a_low_score_from_an_unreadable_reply_and_a_raise(
    tmp_path: Path,
) -> None:
    turns = [_turn(_judge_assertion(v)) for v in ("low", "unreadable", "raised")]
    report = await _judged_report(
        turns,
        [
            '{"score": 1, "reason": "wrong language"}',
            "I would give this 4 out of 5",
            RuntimeError("judge offline at host x"),
        ],
        tmp_path,
    )
    assert "FAIL judge: `low` (judge 1.0/5 — wrong language)" in report
    assert (
        "FAIL judge: `unreadable` (judge 0/5 — parse_error: I would give this 4 out of 5)" in report
    )
    assert "FAIL judge: `raised` (judge failed: RuntimeError)" in report
    assert "judge offline" not in report


@pytest.mark.asyncio
async def test_the_saved_reason_is_the_redacted_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    token = github_classic()
    turns = [_turn(_judge_assertion("names Rust"))]
    report = await _judged_report(
        turns, ['{"score": 4, "reason": "it echoed ' + token + '"}'], tmp_path
    )
    printed = capsys.readouterr().out
    assert token not in report
    assert token not in printed
    shown = printed.split("Judge: ", 1)[1].splitlines()[0]
    assert f"PASS judge: `names Rust` (judge {shown})" in report


@pytest.mark.asyncio
async def test_other_assertions_and_an_errored_turn_keep_their_notes(tmp_path: Path) -> None:
    contains = Assertion(type=AssertionType.CONTAINS, value="rust")
    tool = Assertion(type=AssertionType.TOOL_CALLED, value="read_file")
    judged = _turn(contains, tool, _judge_assertion("names Rust"), notes=["", "no tool named", ""])
    errored = _turn(_judge_assertion("errored"), notes=[TURN_ERRORED_NOTE], error="boom")
    report = await _judged_report([judged, errored], ['{"score": 4, "reason": "fine"}'], tmp_path)
    assert judged.assertion_notes == ["", "no tool named", "judge 4.0/5 — fine"]
    assert errored.assertion_notes == [TURN_ERRORED_NOTE]
    assert "PASS contains: `rust`\n" in report
    assert f"FAIL judge: `errored` ({TURN_ERRORED_NOTE})" in report


@pytest.mark.asyncio
async def test_a_turn_built_without_notes_gets_its_judge_note(tmp_path: Path) -> None:
    """A ``TurnResult`` built with the default empty notes list still records it."""
    contains = Assertion(type=AssertionType.CONTAINS, value="rust")
    judged = TurnResult(
        user_message="q",
        agent_response="Rust.",
        assertion_results=[(contains, True), (_judge_assertion("names Rust"), True)],
    )
    report = await _judged_report([judged], ['{"score": 2, "reason": "vague"}'], tmp_path)
    assert judged.assertion_notes == ["", "judge 2.0/5 — vague"]
    assert "FAIL judge: `names Rust` (judge 2.0/5 — vague)" in report
