"""The slot-detail read carries the running turn's reasoning as ``thinking``."""

from __future__ import annotations

import asyncio

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state
from test_dashboard_chat import TestRunChatTransientRetry as _TransientSuite

from kiro_crew.context_management import STREAMING_TEXT_MAX_CHARS
from kiro_crew.dashboard.live_thinking import flush_live_thinking, note_live_thinking
from kiro_crew.testing.synthetic_credentials import aws_secret


async def _detail(state, slot_key: str) -> dict:
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.get(f"/api/chat/slots/{slot_key}")
        assert resp.status == 200
        return await resp.json()


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    return _make_state(tmp_path)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("turn_runs", "text", "sent"),
    [
        (True, "reading the config first", "reading the config "),
        (True, "", None),
        (False, "reading the config first", None),
    ],
    ids=["running-with-reasoning", "running-without", "idle-with-leftover"],
)
async def test_the_read_carries_reasoning_only_while_its_turn_runs(state, turn_runs, text, sent):
    slot = state.get_or_create_slot("s1")
    note_live_thinking(slot, text)
    flush_live_thinking(slot)
    turn = asyncio.get_running_loop().create_future()
    if turn_runs:
        slot.task = turn
    try:
        body = await _detail(state, "s1")
    finally:
        turn.cancel()
    assert body.get("thinking") == sent


@pytest.mark.asyncio
async def test_a_turn_waiting_for_admission_sends_no_reasoning(state):
    slot = state.get_or_create_slot("s1")
    note_live_thinking(slot, "the previous turn's reasoning")
    slot._turn_admission_reserved = True

    body = await _detail(state, "s1")

    assert body["running"] is True
    assert "thinking" not in body


def test_the_reasoning_keeps_its_newest_text_within_the_bound(state):
    slot = state.get_or_create_slot("s1")
    for i in range(STREAMING_TEXT_MAX_CHARS // 1000 + 5):
        note_live_thinking(slot, f"{i:04d} " + "x" * 994 + ".")
    flush_live_thinking(slot)

    live = slot._live_thinking
    assert len(live.text) <= STREAMING_TEXT_MAX_CHARS
    assert (live.text + live.stream.held).endswith(f"{i:04d} " + "x" * 994 + ".")


def test_the_redacted_reasoning_is_bounded_after_redaction(state):
    slot = state.get_or_create_slot("s1")
    credential = aws_secret(seed=61)
    suffix = "x" * (STREAMING_TEXT_MAX_CHARS - 21 - len(credential) - 1) + "."

    note_live_thinking(slot, f"SecretAccessKey = {credential} {suffix}")
    flush_live_thinking(slot)

    live = slot._live_thinking
    combined = live.text + live.stream.held
    assert len(live.text) <= STREAMING_TEXT_MAX_CHARS
    assert credential not in combined
    assert combined.endswith(suffix)


def test_the_redacted_reasoning_hides_a_credential_split_across_frames(state):
    slot = state.get_or_create_slot("s1")
    credential = aws_secret(seed=67)

    note_live_thinking(slot, "SecretAccessKey = " + credential[:17])
    note_live_thinking(slot, credential[17:] + " visible tail")
    flush_live_thinking(slot)

    live = slot._live_thinking
    assert credential not in live.text
    assert (live.text + live.stream.held).endswith(" visible tail")


def test_a_thinking_boundary_keeps_the_label_for_the_next_credential(state):
    slot = state.get_or_create_slot("s1")
    credential = aws_secret(seed=69)

    note_live_thinking(slot, "Using SecretAccessKey = ")
    flush_live_thinking(slot)
    note_live_thinking(slot, credential + " visible tail")
    flush_live_thinking(slot)

    assert credential not in slot._live_thinking.text


@pytest.mark.asyncio
async def test_a_turn_keeps_its_streamed_reasoning_and_drops_it_when_it_ends(tmp_path, monkeypatch):
    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.providers.base import (
        EVENT_COMPLETE,
        EVENT_TEXT_CHUNK,
        EVENT_THINKING_CHUNK,
        LLMEvent,
    )

    reasoning = "let me look at the failing test before I change anything in the fixture"
    seen_mid_turn: list[tuple[str, str]] = []
    state = _TransientSuite._make_state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("s1")
    slot._titled = True
    note_live_thinking(slot, "an earlier turn's reasoning")

    async def _stream(msg):
        yield LLMEvent(kind=EVENT_THINKING_CHUNK, text=reasoning)
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="done")
        live = slot._live_thinking
        seen_mid_turn.append((live.text, live.stream.held))
        yield LLMEvent(kind=EVENT_COMPLETE)

    _TransientSuite._wire_sessions(state, _TransientSuite._client(_stream))
    await _run_chat(state, slot, "hello")
    await _TransientSuite._drain_bg(state)

    assert len(seen_mid_turn) == 1
    assert "".join(seen_mid_turn[0]) == reasoning
    assert slot._live_thinking.text == ""
    assert slot._live_thinking.stream.held == ""


@pytest.mark.asyncio
async def test_run_chat_redacts_a_credential_across_a_tool_boundary_after_the_label_is_capped(
    tmp_path, monkeypatch
):
    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.providers.base import (
        EVENT_COMPLETE,
        EVENT_TEXT_CHUNK,
        EVENT_THINKING_CHUNK,
        EVENT_TOOL_CALL,
        LLMEvent,
    )

    credential = aws_secret(seed=71)
    label = "Using SecretAccessKey = "
    kept = STREAMING_TEXT_MAX_CHARS - 20
    tail = (" visible." * (kept // len(" visible.") + 1))[: kept - len(credential)]
    seen_mid_turn: list[tuple[str, str]] = []
    state = _TransientSuite._make_state(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("s1")
    slot._titled = True

    async def _stream(msg):
        yield LLMEvent(kind=EVENT_THINKING_CHUNK, text=label)
        yield LLMEvent(
            kind=EVENT_TOOL_CALL,
            tool_call_id="tool-1",
            title="Read",
            tool_input="{}",
        )
        yield LLMEvent(kind=EVENT_THINKING_CHUNK, text=credential + tail)
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="done")
        live = slot._live_thinking
        seen_mid_turn.append((live.text, live.stream.held))
        yield LLMEvent(kind=EVENT_COMPLETE)

    _TransientSuite._wire_sessions(state, _TransientSuite._client(_stream))
    await _run_chat(state, slot, "hello")
    await _TransientSuite._drain_bg(state)

    assert len(seen_mid_turn) == 1
    text, _held = seen_mid_turn[0]
    assert credential not in text
    assert len(text) <= STREAMING_TEXT_MAX_CHARS
