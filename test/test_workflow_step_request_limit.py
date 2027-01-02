"""A workflow step that Kiro's per-user limit refuses after output goes on by itself.

A step makes many model calls, and Kiro can refuse any of them. While the request limit
gate paces that limit, ``stream_and_collect`` sends the step's own session a continue, so
the step keeps what it did and still answers. Both executors (``build_agent_fn`` and
``agent_pool._run_step``) run here with the real ``stream_and_collect`` over a scripted
session. The backoff is 0, and no clock is read.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import kiro_crew.workflows.agent_exec as agent_exec
import kiro_crew.workflows.agent_pool as agent_pool
from kiro_crew.acp.client import AcpError
from kiro_crew.acp.types import STOP_REASON_TOOL_STALL, AcpPromptStats
from kiro_crew.agent_sdk.drivers.acp_vocab import (
    EVENT_COMPLETE,
    EVENT_SUBAGENT_LIST,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
)
from kiro_crew.llm_helpers import TRANSIENT_RETRIES, provider_last_turn_usage
from kiro_crew.providers import LLMEvent
from kiro_crew.subagent import _TRANSIENT_CONTINUE_MSG

_CAP = agent_exec._MAX_TURNS_PER_STEP
_TASK = "count the files"
_END = LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")


def _text(text: str) -> LLMEvent:
    return LLMEvent(kind=EVENT_TEXT_CHUNK, text=text)


def _tools(count: int) -> list[LLMEvent]:
    return [
        LLMEvent(kind=EVENT_TOOL_CALL, tool_call_id=f"t{i}", title="read") for i in range(count)
    ]


def _refused() -> AcpError:
    err = AcpError("Kiro is limiting how fast you can send requests.")
    err.transient = err.throttle = err.user_rate_limit = True
    return err


class _Session:
    """Answers each prompt with the next script; an exception in a script ends the prompt.
    Every prompt is billed 1 credit on stats of its own, as the session handle does."""

    def __init__(self, *scripts: list[Any]) -> None:
        self.scripts = list(scripts)
        self.prompts: list[str] = []
        self.discarded = 0
        self.last_prompt_stats = AcpPromptStats()

    async def stream(self, message: str):
        self.prompts.append(message)
        self.last_prompt_stats = AcpPromptStats()
        self.last_prompt_stats.credits = 1.0
        for item in self.scripts.pop(0):
            if isinstance(item, Exception):
                raise item
            yield item

    async def discard_unanswered_prompt(self) -> bool:
        self.discarded += 1
        return True

    async def cancel(self) -> None:
        pass


class _Sessions:
    def __init__(self, session: _Session) -> None:
        self.session = session

    async def get_or_create(self, key, **kw):
        return self.session, False, False

    def release(self, key, *, cleanup=False):
        pass


async def _acquire(sessions, key, **kw):
    return await sessions.get_or_create(key)


async def _per_call(session: _Session) -> str:
    return await agent_exec.build_agent_fn(_Sessions(session), run_id="wf_limit")(_TASK, {})


async def _pooled(session: _Session) -> str:
    return await agent_pool._run_step(session, _TASK, key="wf-pool:wf_limit:0")


@pytest.fixture(params=[_per_call, _pooled], ids=["per-call", "pooled"])
def step(request, monkeypatch):
    """One executor's step. The gate paces Kiro's limit, and nothing leaves the test."""
    monkeypatch.setattr(
        "kiro_crew.agent_sdk.request_limit.paces",
        lambda exc: getattr(exc, "user_rate_limit", False),
    )
    for name in ("throttle_retry_delay", "transient_retry_delay"):
        monkeypatch.setattr(f"kiro_crew.llm_helpers.{name}", lambda *_a: 0.0)
    turn_stream = "kiro_crew.llm_helpers_parts.turn_stream"
    with (
        patch("kiro_crew.llm_helpers._sel", return_value=MagicMock()),
        patch(f"{turn_stream}.fire_tool_hooks", AsyncMock()),
        patch(f"{turn_stream}.get_global_hook_store", MagicMock()),
        patch.object(agent_exec, "persist_step_usage_row", AsyncMock()),
        patch("kiro_crew.messaging.identity.publish_turn_identity", AsyncMock()),
        patch.object(agent_exec, "acquire_step_session", _acquire),
    ):
        yield request.param


@pytest.mark.asyncio
async def test_a_step_refused_after_output_again_and_again_still_answers(step) -> None:
    session = _Session(
        [_text('{"files": '), _refused()],
        [*_tools(1), _refused()],
        *[[_refused()] for _ in range(TRANSIENT_RETRIES)],
        [_text("3"), _refused()],
        [_text("}"), *_tools(1), _refused()],
        [_text("| File |\n|---|\n"), *_tools(1), _refused()],
        [_text("| a.py |"), *_tools(1), _refused()],
        [_text("\n| b.py |"), _END],
    )

    # What the prompts said reads as one reply: a cut inside a value stays inside it, and
    # what follows a tool call is a message of its own, as in a step that was not refused:
    # a blank line parts them, unless a line already ends there, as in a table.
    assert await step(session) == '{"files": 3}\n\n| File |\n|---|\n| a.py |\n| b.py |'
    refused = 6 + TRANSIENT_RETRIES
    assert session.prompts == [_TASK, *[_TRANSIENT_CONTINUE_MSG] * refused]
    # A continue that brought nothing is taken back before the next one.
    assert session.discarded == TRANSIENT_RETRIES
    assert provider_last_turn_usage(session).credits == pytest.approx(1.0 + refused)


@pytest.mark.asyncio
async def test_a_step_whose_continues_bring_nothing_fails(step) -> None:
    session = _Session([_text("I'll start. "), _refused()], *[[_refused()] for _ in range(9)])

    with pytest.raises(AcpError, match="limiting how fast"):
        await step(session)
    # The task, its continue, and TRANSIENT_RETRIES more. The task is never sent again.
    assert session.prompts == [_TASK, *[_TRANSIENT_CONTINUE_MSG] * (1 + TRANSIENT_RETRIES)]


@pytest.mark.asyncio
async def test_only_the_limit_the_gate_paces_continues_a_step(step, monkeypatch) -> None:
    server_error = AcpError("Internal server error")
    server_error.transient = True
    session = _Session([_text("I'll start. "), server_error])
    with pytest.raises(AcpError, match="Internal server error"):
        await step(session)
    assert session.prompts == [_TASK]

    # Also after a continue: the step's text makes it a turn with output.
    session = _Session([_text("I'll start. "), _refused()], [server_error], [_text("no"), _END])
    with pytest.raises(AcpError, match="Internal server error"):
        await step(session)
    assert session.prompts == [_TASK, _TRANSIENT_CONTINUE_MSG]

    monkeypatch.setattr("kiro_crew.agent_sdk.request_limit.paces", lambda exc: False)
    session = _Session([_text("I'll start. "), _refused()])
    with pytest.raises(AcpError, match="limiting how fast"):
        await step(session)
    assert session.prompts == [_TASK]


@pytest.mark.asyncio
async def test_a_step_that_started_a_native_sub_agent_never_gets_its_task_again(step) -> None:
    """The dispatch is neither text nor a tool call, and the child works already."""
    child = LLMEvent(kind=EVENT_SUBAGENT_LIST, subagents=[{"sessionId": "c1"}])
    session = _Session([child, _refused()], [_text("done"), _END])

    assert await step(session) == "done"
    assert session.prompts == [_TASK, _TRANSIENT_CONTINUE_MSG]
    assert session.discarded == 0


@pytest.mark.asyncio
async def test_a_refused_timeout_notice_is_sent_again_as_it_was(step) -> None:
    """It names the call that timed out; the plain continue would say nothing of it."""
    stall = LLMEvent(
        kind=EVENT_COMPLETE,
        stop_reason=STOP_REASON_TOOL_STALL,
        title="Editing notes.md",
        text="silence_timer=builtin: no frame for this call in 301s (bound 300s)",
    )
    session = _Session(
        [_text("Editing."), *_tools(1), stall],
        [_refused()],
        [_text("Written again"), _refused()],
        [_text("."), _END],
    )

    assert await step(session) == "Editing.\n\nWritten again."
    task, notice, again, last = session.prompts
    assert (task, last) == (_TASK, _TRANSIENT_CONTINUE_MSG)
    assert notice == again and "Editing notes.md" in notice
    assert session.discarded == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("over", [0, 1])
async def test_the_tool_call_cap_counts_on_through_a_continue(step, over) -> None:
    """A refusal gives a step in a tool loop no new allowance of tool calls."""
    session = _Session([*_tools(_CAP - 10), _refused()], [*_tools(10 + over), _text("done"), _END])

    if not over:
        assert await step(session) == "done"
        return
    with pytest.raises(RuntimeError, match=r"incomplete \(max_turn_requests\)"):
        await step(session)
