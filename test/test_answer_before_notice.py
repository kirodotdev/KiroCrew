"""An answer stays marked as one when its turn goes on to a notice about side work.

Kiro Agent gives a running turn the notices about work beside it (a workflow's step or
end, a background job's end) once the text before them is complete. That text is the
answer to the person, and what follows is about the notice, so the answer's row carries
``meta.answer_before_notice`` and the page keeps it out of the fold. Driven through the
real ``_run_chat`` (``turn_harness.run_turn``).
"""

from __future__ import annotations

import pytest
from test_kas_display_mapping import _handle, _update
from test_nothing_to_do_directive import _core_call, _result
from turn_harness import SlotSpec, TurnScript, run_turn

from kiro_crew.acp.types import (
    EVENT_COMPACTION_STATUS,
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    STOP_REASON_END_TURN,
    AcpEvent,
)
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

_ANSWER = "A lighthouse warns ships of rocks."
_REPORT = "Step a of the workflow is done."
_SLOT = SlotSpec(rows=[("user", "earlier"), ("assistant", "earlier answer")])


def _text(text: str) -> AcpEvent:
    return AcpEvent(kind=EVENT_TEXT_CHUNK, text=text)


def _read(message_id: str | None = "notify-toolu_01") -> AcpEvent:
    """What a turn is told when the agent reads a message in the middle of it."""
    kiro = {"kind": "steering_injected", "messageId": message_id, "content": "done"}
    frame = {"sessionUpdate": "session_info_update", "_meta": {"kiro": kiro}}
    (event,) = _update(_handle(ACP_BACKEND_KAS), frame)
    return event


async def _rows(*steps) -> list[tuple[str, bool]]:
    """The turn's saved replies, each with whether it is marked as an answer."""
    end = AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)
    record = await run_turn(TurnScript(events=[*steps, end]), slot=_SLOT)
    assert record.stop_reason == STOP_REASON_END_TURN
    return [
        (row["content"], (row.get("meta") or {}).get("answer_before_notice") is True)
        for row in record.rows("assistant")
        if row["content"] != "earlier answer"
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "message_id",
    [
        "notify-toolu_01",
        "notify-wf-c210a3d4-478d-4f83-8d92-c2b56c4ecd5b",
        "notify-job-toolu_01",
    ],
    ids=["workflow-step", "workflow-end", "background-job"],
)
async def test_the_text_before_a_notice_is_marked_as_the_answer(message_id):
    rows = await _rows(_text(_ANSWER), _read(message_id), _text(_REPORT))
    assert rows == [(_ANSWER, True), (_REPORT, False)]


@pytest.mark.asyncio
async def test_it_is_marked_when_the_agent_looks_at_the_run_first():
    rows = await _rows(
        _text(_ANSWER),
        _read(),
        _core_call("inspect_workflow", "tc-1"),
        _result("done", "tc-1"),
        _text(_REPORT),
    )
    assert rows == [(_ANSWER, True), (_REPORT, False)]


@pytest.mark.asyncio
async def test_a_message_read_after_the_notice_leaves_the_mark():
    rows = await _rows(_text(_ANSWER), _read(), _read("steer-2"), _text(_REPORT))
    assert rows == [(_ANSWER, True), (_REPORT, False)]


@pytest.mark.asyncio
async def test_it_is_marked_when_a_compaction_saves_it():
    compacted = AcpEvent(kind=EVENT_COMPACTION_STATUS, text="completed")
    rows = await _rows(_text(_ANSWER), _read(), compacted, _text(_REPORT))
    assert (_ANSWER, True) in rows and (_REPORT, False) in rows


@pytest.mark.asyncio
async def test_text_before_a_tool_call_is_not_an_answer():
    rows = await _rows(
        _text("Let me look."),
        _core_call("inspect_workflow", "tc-1"),
        _result("done", "tc-1"),
        _read(),
        _text(_REPORT),
    )
    assert rows == [("Let me look.", False), (_REPORT, False)]


@pytest.mark.asyncio
@pytest.mark.parametrize("message_id", ["steer-2", None], ids=["steer", "no-id"])
async def test_a_message_from_a_person_marks_nothing(message_id):
    rows = await _rows(_text(_ANSWER), _read(message_id), _text(_REPORT))
    assert rows == [(_ANSWER, False), (_REPORT, False)]
