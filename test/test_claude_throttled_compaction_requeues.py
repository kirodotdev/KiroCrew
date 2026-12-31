"""A throttled compaction on the claude harness re-queues the message it abandoned.

The claude adapter reports compaction as assistant text: a ``Compacting...`` chunk, then
``Compacting failed: <reason>``, each forwarded with ``control_notice`` set so no
consumer counts it as the turn's answer. The throttled-compaction replay in
``_turn_stop_recovery`` (``stop_recovery``) runs only while nothing was emitted, and the
text path flips ``_turn_emitted`` for those notice chunks too, so on claude the replay
never runs and the person's message is dropped. The test drives the real ``_run_chat``
and counts the re-queued attempts.
"""

from __future__ import annotations

import pytest
from chat_runner_coverage_helpers import (
    _complete,
    _errors,
    _quiet_sel,
    _runner_state,
    _set_stream,
    _settle,
    _slot,
)
from test_claude_compaction_notice_once import _client, _text, _turn

from kiro_crew.acp.types import (
    EVENT_COMPACTION_STATUS,
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    STOP_REASON_COMPACTION_FAILED,
)
from kiro_crew.dashboard import chat_runner
from kiro_crew.providers.acp_turns import _to_llm_event
from kiro_crew.providers.base import LLMEvent


def _claude_compaction_notices(reason: str) -> list[LLMEvent]:
    """What the claude client yields for a failed automatic compaction."""
    return [
        LLMEvent(kind=EVENT_COMPACTION_STATUS, text="started", title=""),
        LLMEvent(kind=EVENT_TEXT_CHUNK, text="Compacting...", control_notice=True),
        LLMEvent(kind=EVENT_COMPACTION_STATUS, text="failed", title=reason),
        LLMEvent(
            kind=EVENT_TEXT_CHUNK,
            text=f"\n\nCompacting failed: {reason}",
            control_notice=True,
        ),
    ]


async def _run(tmp_path, events):
    state, client = _runner_state(tmp_path)
    slot = _slot()
    client.last_compaction_transient = True
    _set_stream(client, [*events, _complete(STOP_REASON_COMPACTION_FAILED)])
    with _quiet_sel():
        await chat_runner._run_chat(state, slot, "do the thing")
    # The requeue is proven by the follow-up turn the finally dispatched from it.
    dispatched = slot.task is not None
    await _settle(slot)
    return slot, dispatched


@pytest.mark.asyncio
async def test_claude_throttled_compaction_requeues_the_abandoned_message(tmp_path):
    slot, dispatched = await _run(tmp_path, _claude_compaction_notices("429 Too Many Requests"))

    assert slot._compaction_failed_retries == 1, (
        "the throttled compaction's message was not re-queued: only the claude "
        "compaction notices streamed"
    )
    assert dispatched
    assert any("Compaction failed — retrying" in err for err in _errors(slot)), _errors(slot)


@pytest.mark.asyncio
async def test_a_compaction_after_real_text_still_gives_up(tmp_path):
    """Guard: once the model wrote its own text, a verbatim replay stays unsafe."""
    events = [
        LLMEvent(kind=EVENT_TEXT_CHUNK, text="Reading the repository now."),
        *_claude_compaction_notices("429 Too Many Requests"),
    ]
    slot, _dispatched = await _run(tmp_path, events)

    assert slot._compaction_failed_retries == 0
    assert not any("retrying" in err for err in _errors(slot)), _errors(slot)


@pytest.mark.asyncio
async def test_claude_codes_copy_of_the_reason_still_gives_up(tmp_path):
    """Guard: Claude Code writes the reason again as its command's own output. The
    chat leaves that copy out beside the failure's card, but it is text that landed,
    so no replay, as on the channels."""
    client = _client()
    await _turn(client, [_text("ok", "msg_a")])  # the session's earlier answer
    frames = [
        _text("Compacting..."),
        _text("\n\nCompacting failed: 429 Too Many Requests."),
        _text("429 Too Many Requests.", "881f0eb5-4043-4d4b-a4df-0898c8a12a10"),
    ]
    events = [_to_llm_event(e) for e in await _turn(client, frames) if e.kind != EVENT_COMPLETE]
    slot, _dispatched = await _run(tmp_path, events)

    assert slot._compaction_failed_retries == 0
    assert not any("retrying" in err for err in _errors(slot)), _errors(slot)


@pytest.mark.asyncio
async def test_a_compaction_after_a_tool_call_still_gives_up(tmp_path):
    """Guard: a dispatched tool call may have taken effect, so no replay."""
    events = [
        LLMEvent(
            kind=EVENT_TOOL_CALL, title="Write file", tool_call_id="tc-1", tool_name="fs_write"
        ),
        *_claude_compaction_notices("429 Too Many Requests"),
    ]
    slot, _dispatched = await _run(tmp_path, events)

    assert slot._compaction_failed_retries == 0
    assert not any("retrying" in err for err in _errors(slot)), _errors(slot)
