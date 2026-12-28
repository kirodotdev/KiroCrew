"""A Regenerate of a reply with a tool call between two texts keeps every version.

Such a turn leaves one assistant row per text. The next Regenerate stashes the
versions from the turn's LAST reply row (``chat_regenerate``), the version
switch finds the last row that has them, and the dashboard hosts the version
pager and the turn footer on the last text row. So the committed swap
(``chat_turn.regenerate_swap.settle_regenerate``) must put the versions on that
row: put on the first text row, they are dropped by the next Regenerate.

Driven through the real endpoint and turn runner, with the provider stream
scripted. Counts versions, never time.
"""

from __future__ import annotations

import asyncio

import pytest
from test_regenerate_swap import _disk_rows, _regenerate_through_the_runner, _run_chat_state

from kiro_crew.dashboard.chat import _save_slot_to_history
from kiro_crew.providers.base import (
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
    LLMEvent,
)


def _text_tool_text(first: str, second: str, call_id: str) -> list[LLMEvent]:
    return [
        LLMEvent(kind=EVENT_TEXT_CHUNK, text=first),
        LLMEvent(
            kind=EVENT_TOOL_CALL,
            title="Reading notes",
            tool_kind="read",
            tool_input="{}",
            tool_call_id=call_id,
            tool_name="fs_read",
            tool_identity_trusted=True,
        ),
        LLMEvent(kind=EVENT_TOOL_RESULT, tool_call_id=call_id, tool_output="ok", tool_final=True),
        LLMEvent(kind=EVENT_TEXT_CHUNK, text=second),
        LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
    ]


def _one_text(text: str) -> list[LLMEvent]:
    return [
        LLMEvent(kind=EVENT_TEXT_CHUNK, text=text),
        LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
    ]


def _versions(row: dict) -> list[str]:
    return [v.get("content") for v in row.get("variants") or []]


async def _chat_with_one_reply(tmp_path, monkeypatch):
    state = _run_chat_state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("s1")
    slot._titled = True
    slot.append("user", "summarise my notes")
    slot.append("assistant", "first answer")
    slot.drain()
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    return state, slot


@pytest.mark.asyncio
async def test_the_versions_go_on_the_last_text_of_a_tool_using_reply(tmp_path, monkeypatch):
    state, slot = await _chat_with_one_reply(tmp_path, monkeypatch)

    await _regenerate_through_the_runner(
        state, slot, _text_tool_text("Let me read them.", "second answer", "r1")
    )

    replies = [m for m in slot.messages if m.get("role") == "assistant"]
    assert [m["content"] for m in replies] == ["Let me read them.", "second answer"]
    # The last text row hosts the version pager, the footer and the next press.
    assert _versions(replies[-1]) == ["first answer", "second answer"]
    assert sum(1 for m in replies if m.get("variants")) == 1


@pytest.mark.asyncio
async def test_a_second_regenerate_keeps_the_first_version(tmp_path, monkeypatch):
    state, slot = await _chat_with_one_reply(tmp_path, monkeypatch)

    await _regenerate_through_the_runner(
        state, slot, _text_tool_text("Let me read them.", "second answer", "r1")
    )
    await _regenerate_through_the_runner(state, slot, _one_text("third answer"))

    (reply,) = [m for m in slot.messages if m.get("role") == "assistant"]
    assert _versions(reply) == ["first answer", "second answer", "third answer"]
    (stored,) = [m for m in _disk_rows(state, slot) if m.get("role") == "assistant"]
    assert len(stored.get("variants") or []) == 3
    assert _versions(stored) == ["first answer", "second answer", "third answer"]


@pytest.mark.asyncio
async def test_three_regenerates_of_tool_using_replies_keep_every_version(tmp_path, monkeypatch):
    state, slot = await _chat_with_one_reply(tmp_path, monkeypatch)

    for n in range(2, 5):
        await _regenerate_through_the_runner(
            state, slot, _text_tool_text(f"Reading, try {n}.", f"answer {n}", f"r{n}")
        )

    replies = [m for m in slot.messages if m.get("role") == "assistant"]
    assert _versions(replies[-1]) == ["first answer", "answer 2", "answer 3", "answer 4"]
