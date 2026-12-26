"""A mid-turn compaction keeps the reply after an earlier deferred cut was paid.

A tool call or approval prompt that lands inside an open construct (a code
fence, an options line) defers its segment cut and records the open segment in
``turn._deferred_cut_text``. Once the construct closes, the next cut
(``turn_reply_seams._cut_segment``) saves that segment. A real ``completed``
compaction terminal then finalizes the text streamed before it only when that
text starts with the recorded segment (``session_events._on_compaction_status``),
so a record that outlives its saved segment makes the terminal reset the reply
instead of saving it.

Driven through the real ``_run_chat`` (``turn_harness.run_turn``).
"""

from __future__ import annotations

import pytest
from turn_harness import APPROVED, SlotSpec, TurnScript, run_turn

from kiro_crew.acp.types import (
    EVENT_COMPACTION_STATUS,
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    STOP_REASON_END_TURN,
    AcpEvent,
)

_ANSWER = "The script printed 1, so the build is green."
_AFTER = "Nothing is pending; I already answered."
_SLOT = SlotSpec(rows=[("user", "earlier"), ("assistant", "earlier answer")])

#: Assembled from a fragment: a whole marker literal in a test file is a live UI
#: control marker (see test_segment_cut_constructs.py).
_OPEN_OPTIONS = "[" + "OPTIONS:"


def _text(text: str) -> AcpEvent:
    return AcpEvent(kind=EVENT_TEXT_CHUNK, text=text)


def _tool(tcid: str) -> AcpEvent:
    return AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id=tcid, title="read_file", tool_kind="read")


def _approval() -> AcpEvent:
    return AcpEvent(
        kind=EVENT_PERMISSION_REQUEST, request_id="req-1", title="fs_write", tool_kind="edit"
    )


_COMPACT_THEN_END = (
    _text(_ANSWER),
    AcpEvent(kind=EVENT_COMPACTION_STATUS, text="started"),
    AcpEvent(kind=EVENT_COMPACTION_STATUS, text="completed", title="summary"),
    _text(_AFTER),
    AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
)

_FENCE = ("Here is the script:\n```python\nprint(1)\n", "```\nRunning it now.")
_OPTIONS = ("Pick one:\n\n" + _OPEN_OPTIONS + " Ship it | Wait a", " day]\n")


async def _run(head, answers=None):
    record = await run_turn(
        TurnScript(events=[*head, *_COMPACT_THEN_END], answers=answers or {}), slot=_SLOT
    )
    assert record.stop_reason == STOP_REASON_END_TURN
    saved = [str(row.get("content")) for row in record.rows("assistant")]
    stranded = [row for row in record.window if row.get("role") == "chunk"]
    return saved, stranded


@pytest.mark.asyncio
@pytest.mark.parametrize(("opened", "closed"), [_FENCE, _OPTIONS], ids=["code-fence", "options"])
async def test_reply_kept_after_a_deferred_cut_paid_at_a_tool_call(opened, closed):
    # t1 lands inside the open construct (cut deferred); t2 pays the cut.
    saved, stranded = await _run([_text(opened), _tool("t1"), _text(closed), _tool("t2")])
    assert sum(_ANSWER in text for text in saved) == 1, saved
    assert any(_AFTER in text for text in saved), saved
    assert stranded == []


@pytest.mark.asyncio
async def test_reply_kept_after_a_deferred_cut_paid_at_an_approval_prompt():
    opened, closed = _FENCE
    saved, stranded = await _run(
        [_text(opened), _tool("t1"), _text(closed), _approval()], answers={"req-1": APPROVED}
    )
    assert sum(_ANSWER in text for text in saved) == 1, saved
    assert any(_AFTER in text for text in saved), saved
    assert stranded == []


@pytest.mark.asyncio
async def test_control_reply_kept_with_no_earlier_deferral():
    saved, stranded = await _run(
        [_text("Reading the script."), _tool("t1"), _text("Running it now."), _tool("t2")]
    )
    assert sum(_ANSWER in text for text in saved) == 1, saved
    assert stranded == []
