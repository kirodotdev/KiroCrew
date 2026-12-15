"""A worker's report carries the answer it wrote before its last tool call.

A tool boundary flushes the text written so far into a reply row and empties
``turn.assistant_text``. A worker that writes its answer and then calls one more
tool (``nothing_to_do``, a ledger report, a file read) therefore ends on an empty
trailing segment. These drive a real turn through ``turn_harness.run_turn`` and
check what reaches the wake path and the Bot's report prompt.
"""

from __future__ import annotations

from typing import Any

import pytest
from turn_harness import TurnScript, run_turn

from kiro_crew import crewmate_prompts, session_directive
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
    STOP_REASON_END_TURN,
    AcpEvent,
)
from kiro_crew.dashboard import mate_thread_wakes

ANSWER = "Fixed the parser; PR #321 is open and CI is green."


def _text(text: str) -> AcpEvent:
    return AcpEvent(kind=EVENT_TEXT_CHUNK, text=text)


def _end() -> AcpEvent:
    return AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)


def _tool(call_id: str, *, quiet: bool = False) -> list[AcpEvent]:
    if quiet:
        marker = session_directive.encode("nothing_to_do", {}, "Quiet end requested.")
        call = AcpEvent(
            kind=EVENT_TOOL_CALL,
            tool_call_id=call_id,
            title="nothing_to_do",
            tool_name="nothing_to_do",
            mcp_server_name=session_directive.CORE_MCP_SERVER,
        )
        output = marker
    else:
        call = AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id=call_id, title="Read notes.md")
        output = "ok"
    result = AcpEvent(
        kind=EVENT_TOOL_RESULT, tool_call_id=call_id, tool_output=output, tool_final=True
    )
    return [call, result]


async def _wake_reply(events: list[AcpEvent], monkeypatch) -> tuple[Any, bool]:
    from kiro_crew.dashboard import chat_runner

    seen: list[tuple[Any, bool]] = []
    monkeypatch.setattr(
        chat_runner,
        "_note_mate_wakes",
        lambda _st, _s, reply, *, quiet_end, answered=False: seen.append((reply, quiet_end)),
    )
    await run_turn(TurnScript(events=events, message="do the task", user_row=False))
    [only] = seen
    return only


def _prompt(reply: Any) -> str:
    return mate_thread_wakes.report_prompt(
        [{"key": "chat-1", "title": "worker", "reply": reply or "", "turns": 1}]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("quiet", [False, True], ids=["then-a-tool", "then-nothing_to_do"])
async def test_an_answer_followed_by_a_tool_call_reaches_the_report(monkeypatch, quiet):
    events = [_text("Looking at the parser."), *_tool("tc-1"), _text(ANSWER)]
    events += [*_tool("tc-2", quiet=quiet), _end()]

    reply, quiet_end = await _wake_reply(events, monkeypatch)

    assert quiet_end is False
    assert (reply or "").count(ANSWER) == 1
    prompt = _prompt(reply)
    assert ANSWER in prompt
    assert crewmate_prompts.text("worker_report.no_reply") not in prompt


@pytest.mark.asyncio
async def test_a_steering_ack_after_the_last_tool_call_does_not_hide_the_answer(monkeypatch):
    events = [_text("Looking at the parser."), *_tool("tc-1"), _text(ANSWER)]
    events += [*_tool("tc-2"), _text("[STEERING steer-0a1b: noted]"), _end()]

    reply, _quiet = await _wake_reply(events, monkeypatch)

    assert (reply or "").count(ANSWER) == 1
    assert "[STEERING" not in (reply or "")


@pytest.mark.asyncio
async def test_text_after_the_last_tool_call_is_reported_as_before(monkeypatch):
    events = [_text("Looking at the parser."), *_tool("tc-1"), _text(ANSWER), _end()]

    reply, _quiet = await _wake_reply(events, monkeypatch)

    assert (reply or "").strip() == ANSWER


@pytest.mark.asyncio
async def test_a_quiet_end_with_no_text_still_reports_nothing(monkeypatch):
    reply, quiet_end = await _wake_reply([*_tool("tc-1", quiet=True), _end()], monkeypatch)

    assert quiet_end is True
    assert not (reply or "").strip()
