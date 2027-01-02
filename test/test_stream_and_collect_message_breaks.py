"""``stream_and_collect`` keeps what the model said before and after a tool call apart.

A schedule's result is this text, and without a break its last sentence before the call
ran into the first one after it.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from kiro_crew.acp.engine_fallback import ModelFallbackNotice
from kiro_crew.acp.types import EVENT_MODEL_FALLBACK
from kiro_crew.llm_helpers import stream_and_collect
from kiro_crew.providers.base import (
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    LLMEvent,
)

TOOL = LLMEvent(kind=EVENT_TOOL_CALL, title="read", tool_call_id="t1")


def _said(text: str) -> LLMEvent:
    return LLMEvent(kind=EVENT_TEXT_CHUNK, text=text)


async def _collect(*events: LLMEvent) -> tuple[str, str]:
    """The collected reply, and the chunks its callback was handed, joined."""

    class _Provider:
        async def stream(self, _message: str) -> AsyncIterator[LLMEvent]:
            for event in (*events, LLMEvent(kind=EVENT_COMPLETE, text="")):
                yield event

    chunks: list[str] = []
    text = await stream_and_collect(
        _Provider(),  # type: ignore[arg-type]
        "q",
        retry_transient=False,
        on_chunk=chunks.append,
    )
    return text, "".join(chunks)


@pytest.mark.parametrize(
    "events, reply",
    [
        ([_said("Both are on."), TOOL, _said("Readings:")], "Both are on.\n\nReadings:"),
        (
            [_said("Both are on."), TOOL, TOOL, _said("Read"), _said("ings:")],
            "Both are on.\n\nReadings:",
        ),
        # A line that ends already gets no second break.
        ([_said("Both are on.\n"), TOOL, _said("Readings:")], "Both are on.\nReadings:"),
        ([_said("Both are on."), TOOL, _said("\n\nReadings:")], "Both are on.\n\nReadings:"),
        # Chunks of one message, and a call with no text before it, are not touched.
        ([_said("Both are "), _said("on.")], "Both are on."),
        ([TOOL, _said("Readings:")], "Readings:"),
        ([_said("Done."), TOOL], "Done."),
    ],
)
@pytest.mark.asyncio
async def test_a_tool_call_parts_the_text_around_it(events, reply):
    assert await _collect(*events) == (reply, reply)


@pytest.mark.asyncio
async def test_the_answer_after_a_refusal_hop_is_parted_from_the_text_before_the_call():
    hop = LLMEvent(
        kind=EVENT_MODEL_FALLBACK,
        model_fallback=ModelFallbackNotice(from_model="a", to_model="b", cause="refused"),
    )
    text, _ = await _collect(_said("Both are on."), TOOL, _said("I can"), hop, _said("Readings:"))
    assert text == "Both are on.\n\nReadings:"
