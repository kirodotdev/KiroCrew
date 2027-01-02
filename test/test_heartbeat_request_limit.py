"""A heartbeat task that Kiro's per-user limit refuses after output goes on by itself."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from test_heartbeat_task_timeout import _capture_task, _make_orchestrator

import kiro_crew.slack.gateway as gw_mod
from kiro_crew.acp.client import AcpError
from kiro_crew.agent_sdk.drivers.acp_vocab import EVENT_COMPLETE, EVENT_TEXT_CHUNK, EVENT_TOOL_CALL
from kiro_crew.heartbeat import _should_keep
from kiro_crew.providers import LLMEvent
from kiro_crew.subagent import _TRANSIENT_CONTINUE_MSG


class _Session:
    """Says *opening*, runs one tool call and is refused; its next prompt says *answer*."""

    def __init__(self, opening: str, answer: str, stop: str = "end_turn") -> None:
        self.opening, self.answer, self.stop = opening, answer, stop
        self.prompts: list[str] = []

    async def stream(self, message: str):
        self.prompts.append(message)
        first = len(self.prompts) == 1
        text = self.opening if first else self.answer
        if text:
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=text)
        if first:
            yield LLMEvent(kind=EVENT_TOOL_CALL, tool_call_id="t1", title="read")
            err = AcpError("Kiro is limiting how fast you can send requests.")
            err.transient = err.throttle = err.user_rate_limit = True
            raise err
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason=self.stop)


async def _run(monkeypatch, session: _Session) -> tuple[str, str]:
    """What the task returned, and the text that was delivered."""
    monkeypatch.setattr(
        "kiro_crew.agent_sdk.request_limit.paces",
        lambda exc: getattr(exc, "user_rate_limit", False),
    )
    monkeypatch.setattr("kiro_crew.llm_helpers.transient_retry_delay", lambda *_a: 0.0)
    monkeypatch.setattr(gw_mod, "_persist_turn_row", AsyncMock())
    orch, sessions = _make_orchestrator()
    sessions.get_or_create = AsyncMock(return_value=(session, False, False))
    result = await (await _capture_task(orch))("count what waits", "")
    assert session.prompts == ["full message", _TRANSIENT_CONTINUE_MSG]
    return result, orch._deliver_result.await_args.args[2]


@pytest.mark.asyncio
@pytest.mark.parametrize("opening", ["", "I looked at build #42"])
async def test_a_task_the_limit_refuses_after_a_tool_call_goes_on(monkeypatch, opening) -> None:
    result, delivered = await _run(monkeypatch, _Session(opening, "3 pull requests wait"))

    # The call ended the first message: its number does not run into the answer's.
    before = f"{opening}\n\n" if opening else ""
    assert result == delivered == f"{before}3 pull requests wait"
    assert not _should_keep(result)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("opening", "answer", "stop", "notice"),
    [
        ("I'll count. ", "", "end_turn", "wrote no reply"),
        ("I'll count. ", " \n", "end_turn", "wrote no reply"),
        # A steering marker is taken out of the reply, not read as new text.
        ("[STEERING steer-1] ok\nI'll count. ", "", "end_turn", "wrote no reply"),
        ("I'll count. ", "", "max_turn_requests", "stopped early (max_turn_requests)"),
        ("", "", "max_turn_requests", "stopped early (max_turn_requests)"),
        ("", "", "end_turn", "wrote no reply"),
    ],
)
async def test_a_task_whose_continue_says_nothing_is_kept(
    monkeypatch, opening, answer, stop, notice
) -> None:
    """The words before the refusal are progress, not the answer."""
    result, delivered = await _run(monkeypatch, _Session(opening, answer, stop))

    assert _should_keep(result)
    assert notice in delivered
    assert ("I'll count." in delivered) is bool(opening)
    assert "STEERING" not in delivered
