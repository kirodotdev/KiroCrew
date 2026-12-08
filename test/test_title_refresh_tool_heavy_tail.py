"""The background title prompts read conversational lines, not raw rows.

``maybe_refresh_title`` re-examines an auto title at user-turn milestones from
the LAST ``_TITLE_PROMPT_WINDOW`` messages. ``slot.messages`` interleaves one
``tool`` row per tool call with the user and assistant rows, and the prompt
builder keeps only user and assistant lines. The window must therefore be taken
over conversational rows, as "Regenerate title" (``generate_manual_title``) and
the fork pass already do; a raw tail over a tool-heavy turn holds almost no
conversation, or none.

The end-of-turn titling retry has the same gap at the head: it exists so the
model reads the assistant's answer after an on-send SKIP, and a first turn with
tool calls pushes that answer out of the first raw window.

Counts: conversational lines in the prompt, and model calls made.
"""

from __future__ import annotations

import pytest
from title_refresh_helpers import _fake_state

from kiro_crew.dashboard import chat_title
from kiro_crew.dashboard.chat_title import (
    _TITLE_ORIGIN_AUTO,
    _TITLE_PROMPT_WINDOW,
    _TITLE_REFRESH_MILESTONES,
)
from kiro_crew.dashboard.state import _ChatSlot

_MILESTONE = _TITLE_REFRESH_MILESTONES[0]


def _slot_with_tool_heavy_last_turn(tool_calls: int, *, trailing_tools: int = 0) -> _ChatSlot:
    """``_MILESTONE`` user turns; the last ran *tool_calls* tool calls before its reply.

    *trailing_tools* more tool rows follow the reply (a turn that ends on a
    tool group after its last text).
    """
    slot = _ChatSlot("chat-1-1")
    slot.messages = []
    for i in range(_MILESTONE - 1):
        slot.messages.append({"role": "user", "content": f"user request {i} about billing"})
        slot.messages.append({"role": "assistant", "content": f"assistant reply {i}"})
    slot.messages.append({"role": "user", "content": "now migrate the invoices table"})
    slot.messages.append({"role": "assistant", "content": "Looking at the schema first."})
    for i in range(tool_calls):
        slot.messages.append({"role": "tool", "content": f"call read_file schema_{i}.sql"})
    slot.messages.append({"role": "assistant", "content": "Migration written and applied."})
    for i in range(trailing_tools):
        slot.messages.append({"role": "tool", "content": f"call dashboard_write {i}"})
    slot.title = "Billing questions"
    slot._titled = True
    slot._title_origin = _TITLE_ORIGIN_AUTO
    return slot


def _capture(monkeypatch) -> list[str]:
    prompts: list[str] = []

    async def _oneliner(_sessions, prompt, **_kw):
        prompts.append(prompt)
        return "KEEP"

    async def _persist(*_a, **_kw):
        return True

    monkeypatch.setattr(chat_title, "run_bg_oneliner", _oneliner)
    monkeypatch.setattr(chat_title, "_persist_title", _persist)
    monkeypatch.setattr(chat_title, "_title_refresh_settings", lambda: (True, 0))
    monkeypatch.setattr(
        chat_title, "_title_call_settings", lambda: chat_title._UNCONFIGURED_TITLE_CALL
    )
    monkeypatch.setattr(chat_title, "user_rate_limit_pauses_background", lambda _s: False)
    return prompts


def _transcript_lines(prompt: str) -> list[str]:
    body = prompt.split("===== CONVERSATION TO NAME =====\n", 1)[1]
    body = body.split("\n===== END CONVERSATION =====", 1)[0]
    return [line for line in body.split("\n") if line.startswith(("user: ", "assistant: "))]


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_calls", [9, 12, 40])
async def test_refresh_prompt_keeps_the_last_conversational_lines(monkeypatch, tool_calls):
    prompts = _capture(monkeypatch)
    slot = _slot_with_tool_heavy_last_turn(tool_calls)
    state = _fake_state(slot)

    await chat_title.maybe_refresh_title(state, slot)

    assert len(prompts) == 1, f"refresh made {len(prompts)} model calls at milestone {_MILESTONE}"
    lines = _transcript_lines(prompts[0])
    assert len(lines) == _TITLE_PROMPT_WINDOW, (
        f"the refresh prompt held {len(lines)} conversation line(s) of the session's "
        f"last {_TITLE_PROMPT_WINDOW}, after a turn with {tool_calls} tool calls: {lines}"
    )
    assert "user: now migrate the invoices table" in lines


@pytest.mark.asyncio
async def test_refresh_is_not_spent_on_an_empty_prompt_after_a_trailing_tool_group(monkeypatch):
    prompts = _capture(monkeypatch)
    slot = _slot_with_tool_heavy_last_turn(3, trailing_tools=_TITLE_PROMPT_WINDOW)
    state = _fake_state(slot)

    await chat_title.maybe_refresh_title(state, slot)

    # The milestone is consumed either way (attempt-counted), so the one call
    # it buys must actually be made, over the conversation the session holds.
    assert slot._title_refresh_mark == _MILESTONE
    assert len(prompts) == 1, (
        f"the turn-{_MILESTONE} refresh milestone was spent with no model call: its window "
        f"held {_TITLE_PROMPT_WINDOW} tool rows and no conversation"
    )
    assert "user: now migrate the invoices table" in _transcript_lines(prompts[0])


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_calls", [9, 12])
async def test_end_of_turn_title_retry_reads_the_first_answer(monkeypatch, tool_calls):
    prompts = _capture(monkeypatch)

    async def _noop(*_a, **_kw):
        return None

    monkeypatch.setattr(chat_title, "maybe_suggest_folder", _noop)
    slot = _ChatSlot("chat-1-1")
    slot.messages = [
        {"role": "user", "content": "can you look at this for me"},
        {"role": "assistant", "content": "Checking the CI logs."},
    ]
    slot.messages += [{"role": "tool", "content": f"call read_log {i}"} for i in range(tool_calls)]
    slot.messages.append(
        {"role": "assistant", "content": "The nightly deploy job fails on an expired token."}
    )
    state = _fake_state(slot)

    await chat_title._maybe_auto_title(state, slot)

    assert len(prompts) == 1
    lines = _transcript_lines(prompts[0])
    assert "assistant: The nightly deploy job fails on an expired token." in lines, (
        f"the end-of-turn title retry after {tool_calls} tool calls read {len(lines)} "
        f"line(s) and not the answer: {lines}"
    )
